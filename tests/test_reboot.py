from __future__ import annotations

import datetime as dt
import functools
import time
from typing import TYPE_CHECKING

from ext.cleanup import REBOOT_DAY, crashed, reboot_due_since, reboot_skip_reason
from ext.utils import reboot
from ext.utils.bots import UP, BotState
from ext.utils.container_events import ContainerEvent
from ext.utils.reboot import pop_reboot_marker, reboot_packages, reboot_required_since, write_reboot_marker

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_reboot_marker_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reboot, "REBOOT_MARKER", tmp_path / "lalabot" / "reboot.json")
    assert pop_reboot_marker() is None
    before = time.time()
    write_reboot_marker(123)
    marker = pop_reboot_marker()
    assert marker is not None
    assert marker[0] == 123
    assert before <= marker[1] <= time.time()
    assert pop_reboot_marker() is None  # it's gone after being read once


def test_reboot_marker_for_the_alerts_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reboot, "REBOOT_MARKER", tmp_path / "reboot.json")
    write_reboot_marker(None)
    marker = pop_reboot_marker()
    assert marker is not None
    assert marker[0] is None


def test_broken_reboot_marker_is_ignored_and_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = tmp_path / "reboot.json"
    monkeypatch.setattr(reboot, "REBOOT_MARKER", marker)
    marker.write_text("{not json")
    assert pop_reboot_marker() is None
    assert not marker.exists()
    marker.write_text('{"channel_id": 1}')  # no time
    assert pop_reboot_marker() is None


def test_reboot_required_since(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    required, since = tmp_path / "reboot-required", tmp_path / "reboot-since"
    monkeypatch.setattr(reboot, "REBOOT_REQUIRED_FILE", required)
    monkeypatch.setattr(reboot, "REBOOT_SINCE_FILE", since)
    assert reboot_required_since() is None
    required.write_text("*** System restart required ***\n")
    assert reboot_required_since() == round(required.stat().st_mtime)  # the script hasn't noted it yet
    since.write_text("1790000000\n")
    assert reboot_required_since() == 1790000000
    required.unlink()
    assert reboot_required_since() is None  # an old note doesn't count without the file


def test_reboot_packages_drops_repeats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    packages = tmp_path / "reboot-required.pkgs"
    monkeypatch.setattr(reboot, "REBOOT_PACKAGES_FILE", packages)
    assert reboot_packages() == []
    packages.write_text("linux-base\nlinux-image-6.8.0-1020-oracle\nlinux-base\n")
    assert reboot_packages() == ["linux-base", "linux-image-6.8.0-1020-oracle"]


def at(month: int, day: int, hour: int = 3) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, tzinfo=dt.UTC)


def test_reboot_due_since() -> None:
    assert reboot_due_since(at(12, REBOOT_DAY)) == at(12, REBOOT_DAY, 0)
    assert reboot_due_since(at(12, 31)) == at(12, REBOOT_DAY, 0)
    assert reboot_due_since(at(12, 1)) == at(11, REBOOT_DAY, 0)  # still due from last month
    assert reboot_due_since(dt.datetime(2027, 1, 2, tzinfo=dt.UTC)) == at(12, REBOOT_DAY, 0)


def event(name: str, action: str, exit_code: int | None = None) -> ContainerEvent:
    return ContainerEvent(0, name, action, exit_code)


def test_crashed_counts_only_exits_by_themselves_with_an_error() -> None:
    events = [
        event("alubot", "kill"),
        event("alubot", "die", 143),  # stopped on purpose
        event("irebot", "die", 0),  # exited by itself, but cleanly
        event("dota2bot", "die", 1),  # crashed
    ]
    assert crashed(events) == {"dota2bot"}
    assert crashed([event("alubot", "kill"), event("alubot", "die", 143), event("alubot", "die", 1)]) == {"alubot"}


UP_STATES = {"alubot": BotState(UP, "running, healthy"), "lalabot": BotState(UP, "running")}
NOW = at(12, 20).timestamp()
LONG_AGO = at(11, 1).timestamp()


# All is well: a month-old update, the last boot before this month's reboot day, every bot up, no crashes.
reason = functools.partial(
    reboot_skip_reason, now=NOW, last_update=LONG_AGO, booted=LONG_AGO, states=UP_STATES, crashes=set()
)


def test_reboot_skip_reason_reboots_when_all_is_well() -> None:
    assert reason() is None


def test_reboot_skip_reason_skips() -> None:
    assert reason(booted=at(12, 16).timestamp()) == "the VPS already rebooted this month"
    assert reason(last_update=NOW - 3600) == "an update that needs it was installed less than a day ago"
    down = UP_STATES | {"alubot": BotState("failed", "running, unhealthy")}
    assert reason(states=down) == "not every bot is up (alubot: running, unhealthy)"
    assert reason(crashes={"irebot"}) == "irebot crashed in the last day"


def test_no_reboot_on_the_night_of_the_vpn_rebuild() -> None:
    # the 1st, with a reboot still due from last month: the VPN's rebuild gets the night to itself
    first = dt.datetime(2027, 1, 1, 3, tzinfo=dt.UTC).timestamp()
    assert reason(now=first, last_update=first - 2 * 86400) == "the VPN is rebuilt tonight"
    assert reason(now=first + 86400, last_update=first - 2 * 86400) is None  # the next night it happens
