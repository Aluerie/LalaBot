from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ext.report import UnitSummary, summarize_container
from ext.services import container_version_line
from ext.utils.bots import UP, BotState, container_state, journal_match, parse_docker_time
from ext.utils.container_events import (
    MESSAGE_LIMIT,
    ContainerEvent,
    Tracker,
    append_history,
    discord_length,
    docker_since,
    format_alert,
    parse_event,
    read_history,
    trim_history,
)

if TYPE_CHECKING:
    from pathlib import Path

SECOND = 1_000_000_000
T0 = 1_797_678_245 * SECOND


def docker_event(action: str, offset: float = 0, **attributes: str) -> str:
    """A line of `docker events --format '{{json .}}'`, as dockerd 29 prints it (trimmed to what's read)."""
    return json.dumps({
        "Type": "container",
        "Action": action,
        "Actor": {"ID": "abc", "Attributes": {"name": "dota2bot", "image": "dota2bot", **attributes}},
        "time": (T0 + int(offset * SECOND)) // SECOND,
        "timeNano": T0 + int(offset * SECOND),
    })


def events(*lines: str) -> list[ContainerEvent]:
    return [event for line in lines if (event := parse_event(line)) is not None]


# --- docker events ----------------------------------------------------------------------------------------------------


def test_parse_event_keeps_lifecycle_and_health() -> None:
    assert parse_event(docker_event("die", exitCode="70")) == ContainerEvent(T0, "dota2bot", "die", 70)
    assert parse_event(docker_event("health_status: healthy")) == ContainerEvent(T0, "dota2bot", "healthy")


def test_parse_event_skips_healthcheck_execs_and_other_types() -> None:
    assert parse_event(docker_event("exec_start: /bin/sh -c test ...")) is None
    assert parse_event(docker_event("destroy")) is None
    assert parse_event(json.dumps({"Type": "network", "Action": "connect", "timeNano": T0})) is None


def test_docker_since_keeps_nanoseconds() -> None:
    assert docker_since(T0 + 5) == "1797678245.000000005"


# The sequences below are what dockerd sent on the VPS for a deploy's recreate and for `docker restart`.
RECREATE = (
    docker_event("kill", 0, signal="15"),
    docker_event("stop", 0.5),
    docker_event("die", 0.5, exitCode="0"),
    docker_event("destroy", 0.6),
    docker_event("start", 0.7),
    docker_event("health_status: healthy", 10),
)


def test_a_stop_someone_asked_for_is_no_crash() -> None:
    tracker = Tracker()
    assert [tracker.feed(event) for event in events(*RECREATE)] == [None, None, None, None]


def test_a_stop_killed_after_the_grace_period_is_no_crash_either() -> None:
    tracker = Tracker()
    lines = (
        docker_event("kill", 0, signal="15"),
        docker_event("kill", 30, signal="9"),
        docker_event("die", 30, exitCode="137"),
    )
    assert [tracker.feed(event) for event in events(*lines)] == [None, None, None]


def test_exiting_by_itself_with_an_error_is_a_crash() -> None:
    tracker = Tracker()
    reasons = [tracker.feed(event) for event in events(docker_event("start"), docker_event("die", 5, exitCode="1"))]
    assert reasons == [None, "crashed (exit code 1)"]


def test_the_freeze_guard_exit_code_is_explained() -> None:
    reason = Tracker().feed(ContainerEvent(T0, "dota2bot", "die", 70))
    assert reason is not None
    assert reason.startswith("froze")


def test_exiting_by_itself_cleanly_is_no_crash() -> None:
    assert Tracker().feed(ContainerEvent(T0, "dota2bot", "die", 0)) is None


def test_out_of_memory_is_a_crash_even_with_exit_code_0() -> None:
    tracker = Tracker()
    tracker.feed(ContainerEvent(T0, "dota2bot", "oom"))
    reason = tracker.feed(ContainerEvent(T0, "dota2bot", "die", 0))
    assert reason is not None
    assert "out of memory" in reason


def test_a_start_forgets_the_previous_stop() -> None:
    tracker = Tracker()
    for event in events(*RECREATE):
        tracker.feed(event)
    assert tracker.feed(ContainerEvent(T0 + 100 * SECOND, "dota2bot", "die", 1)) is not None


def test_unhealthy_alerts() -> None:
    assert Tracker().feed(ContainerEvent(T0, "dota2bot", "unhealthy")) is not None


# --- alerts -----------------------------------------------------------------------------------------------------------


def test_format_alert_keeps_the_newest_lines_that_fit() -> None:
    logs = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    alert = format_alert("dota2bot", "crashed (exit code 1)", logs)
    assert discord_length(alert) <= MESSAGE_LIMIT
    assert "line 199" in alert
    assert "line 0 " not in alert
    assert alert.startswith("<@&")


def test_format_alert_counts_the_suppressed_failures_and_escapes_code_blocks() -> None:
    alert = format_alert("dota2bot", "crashed (exit code 1)", "a ``` b", suppressed=3)
    assert "plus 3 more failure(s)" in alert
    assert "a `\u200b`` b" in alert


# --- history ----------------------------------------------------------------------------------------------------------


def test_history_round_trip_skips_broken_lines(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    first, second = ContainerEvent(T0, "dota2bot", "start"), ContainerEvent(T0 + SECOND, "dota2bot", "die", 1)
    append_history(first, path)
    with path.open("a", encoding="utf-8") as file:
        file.write('{"time_nano": 1, "na\n')  # half-written
    append_history(second, path)
    assert read_history(path) == [first, second]
    assert read_history(path, since=second.time) == [second]


def test_trim_history_drops_old_events(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    append_history(ContainerEvent(SECOND, "dota2bot", "start"), path)  # 1970
    append_history(recent := ContainerEvent(T0, "dota2bot", "start"), path)
    trim_history(path, days=10_000)
    assert read_history(path) == [recent]


# --- state ------------------------------------------------------------------------------------------------------------


def inspect(status: str, health: str | None = None, **state: Any) -> dict[str, Any]:
    return {
        "State": {"Status": status, "StartedAt": "2026-12-19T11:21:18.778386667Z", **state}
        | ({"Health": {"Status": health}} if health else {}),
        "RestartCount": 2,
        "Config": {"Labels": {"org.opencontainers.image.revision": "50541fbabc"}},
    }


def test_parse_docker_time() -> None:
    assert parse_docker_time("2026-12-19T11:21:18.778386667Z") == 1797679279
    assert parse_docker_time("0001-01-01T00:00:00Z") is None


def test_a_healthy_container_is_active_since_its_start() -> None:
    assert container_state(inspect("running", "healthy")) == BotState(
        UP, "running, healthy", 1797679279, restarts=2, revision="50541fbabc"
    )


def test_a_starting_or_unhealthy_container_is_not_up() -> None:
    assert container_state(inspect("running", "starting")).state == "activating"
    assert container_state(inspect("running", "unhealthy")).state == "failed"
    assert container_state(inspect("restarting")).state == "activating"


def test_an_exited_container_is_failed_only_after_an_error() -> None:
    assert container_state(inspect("exited", ExitCode=1)).state == "failed"
    assert container_state(inspect("exited", ExitCode=0)).state == "inactive"


def test_journal_match() -> None:
    assert journal_match("dota2bot") == "CONTAINER_NAME=dota2bot"
    assert journal_match("lalabot") == "--unit=lalabot"


# --- report -----------------------------------------------------------------------------------------------------------

SINCE = T0 / SECOND - 1000
NOW = SINCE + 7 * 86400


def test_a_recreate_is_a_start_with_its_gap_as_downtime() -> None:
    summary = summarize_container(events(*RECREATE), since=SINCE, now=NOW, up_now=True)
    assert summary == UnitSummary(downtime=10, crashes=0, auto_restarts=0, starts=1)


def test_a_crash_and_dockers_restart() -> None:
    lines = (docker_event("die", 0, exitCode="1"), docker_event("start", 1), docker_event("health_status: healthy", 20))
    summary = summarize_container(events(*lines), since=SINCE, now=NOW, up_now=True)
    assert summary == UnitSummary(downtime=20, crashes=1, auto_restarts=1, starts=1)


def test_a_container_stopped_for_good_is_down_until_now() -> None:
    lines = (docker_event("kill", 0, signal="15"), docker_event("die", 1, exitCode="0"))
    summary = summarize_container(events(*lines), since=SINCE, now=NOW, up_now=False)
    assert summary.downtime == NOW - T0 / SECOND
    assert summary.crashes == 0


# --- /versions --------------------------------------------------------------------------------------------------------


def comparison(ahead_by: int) -> dict[str, Any]:
    """The part of GitHub's ``compare/<revision>...main`` answer that /versions reads."""
    commit = {"message": "🐳 Run the bot in Docker on the VPS\n\nDetails.", "committer": {"date": "2026-12-20T06:00:00Z"}}
    return {"ahead_by": ahead_by, "base_commit": {"commit": commit}}


def test_versions_of_an_up_to_date_container() -> None:
    line = container_version_line("dota2bot", "50541fbabc", comparison(0))
    assert line == "✅ ⚔️ **dota2bot** `50541fb` 🐳 Run the bot in Docker on the VPS (<t:1797746400:R>)"


def test_versions_of_a_container_behind_github() -> None:
    line = container_version_line("dota2bot", "50541fbabc", comparison(2))
    assert line.startswith("⚠️ ⚔️ **dota2bot** `50541fb`")
    assert line.endswith("\n-# ⚠️ 2 commit(s) behind GitHub")


def test_versions_of_a_container_without_github_or_label() -> None:
    assert container_version_line("dota2bot", "50541fbabc", None).endswith("`50541fb`\n-# ❔ couldn't reach GitHub")
    assert container_version_line("dota2bot", "", None).endswith("its image has no commit label")
    assert container_version_line("dota2bot", None, None).endswith("couldn't inspect its container")
