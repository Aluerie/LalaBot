# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The bots' containers' lifecycle events from ``docker events``, and LalaBot's own history of them.

dockerd keeps its events only in memory (and only the last few hundred), so for /report LalaBot writes the events
it sees into a JSON-lines file; systemd services have their journal for that instead.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from .const import ERROR_PING_ROLE_ID, STATE_DIR

if TYPE_CHECKING:
    from pathlib import Path

HISTORY_FILE = STATE_DIR / "container-events.jsonl"
# About as long as the journal, which /report's systemd half reads, goes back.
HISTORY_DAYS = 62

# The `docker events` actions worth keeping, as this module names them (`health_status: healthy` → `healthy`).
ACTIONS = frozenset({"start", "healthy", "unhealthy", "kill", "oom", "die"})

# The exit code of `shared.runtime`'s freeze guard: the event loop was stuck for 120 s, so the bot exited by itself.
FREEZE_EXIT_CODE = 70
SIGKILL_EXIT_CODE = 128 + 9
SIGTERM_EXIT_CODE = 128 + 15


@dataclass(frozen=True, slots=True)
class ContainerEvent:
    """One thing that happened to a bot's container."""

    time_nano: int
    """When, in nanoseconds since the Unix epoch (Docker's own precision, so replays can skip what was seen)."""
    name: str
    """The container's name, the bot's name in ``const.SERVICES``."""
    action: str
    """One of ``ACTIONS``."""
    exit_code: int | None = None
    """For ``die``: the bot's exit code."""

    @property
    def time(self) -> float:
        """When, in seconds since the Unix epoch."""
        return self.time_nano / 1_000_000_000


def parse_event(line: str) -> ContainerEvent | None:
    """Parse a line of ``docker events --format '{{json .}}'``; ``None`` for events LalaBot doesn't care about.

    Healthchecks show up as ``exec_*`` events every 30 s, for one; those are skipped.
    """
    event: dict[str, Any] = json.loads(line)
    if event.get("Type") != "container":
        return None
    action = str(event.get("Action", "")).removeprefix("health_status: ")
    if action not in ACTIONS:
        return None
    attributes: dict[str, str] = event.get("Actor", {}).get("Attributes", {})
    exit_code = attributes.get("exitCode")
    return ContainerEvent(
        time_nano=int(event["timeNano"]),
        name=attributes.get("name", "?"),
        action=action,
        exit_code=int(exit_code) if exit_code is not None else None,
    )


def docker_since(time_nano: int) -> str:
    """Format a time for ``docker events --since``: seconds with nanoseconds after the dot."""
    return f"{time_nano // 1_000_000_000}.{time_nano % 1_000_000_000:09d}"


# --- the history file -------------------------------------------------------------------------------------------------


def append_history(event: ContainerEvent, path: Path = HISTORY_FILE) -> None:
    """Add an event to the end of the history file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(asdict(event)) + "\n")


def read_history(path: Path = HISTORY_FILE, *, since: float = 0.0) -> list[ContainerEvent]:
    """The recorded events since ``since`` (Unix time), oldest first; a broken line (say, a half-written one) is skipped."""
    if not path.exists():
        return []
    events: list[ContainerEvent] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = ContainerEvent(**json.loads(line))
        except ValueError, TypeError:
            continue
        if event.time >= since:
            events.append(event)
    return events


def trim_history(path: Path = HISTORY_FILE, *, days: int = HISTORY_DAYS) -> None:
    """Drop the events older than ``days`` days from the history file."""
    if not path.exists():
        return
    kept = read_history(path, since=time.time() - days * 86400)
    path.write_text("".join(json.dumps(asdict(event)) + "\n" for event in kept), encoding="utf-8")


# --- what an event means ----------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Tracker:
    """Follows one container's events, to tell a crash from a stop someone asked for.

    ``docker stop``/``restart``, compose's recreates and Docker's own shutdown all send a signal first (a ``kill``
    event); a ``die`` without a ``kill`` before it is the bot exiting by itself.
    """

    stopping: bool = False
    """A ``kill`` came since the last ``start``: the next ``die`` was asked for."""
    oom: bool = False
    """The kernel's out-of-memory killer hit the container since the last ``start``."""

    def feed(self, event: ContainerEvent) -> str | None:
        """Take the next event of the container; returns the alert's reason when it's a crash or the bot is unhealthy."""
        match event.action:
            case "start":
                self.stopping = self.oom = False
            case "kill":
                self.stopping = True
            case "oom":
                self.oom = True
            case "die" if not self.stopping and (self.oom or event.exit_code):
                return crash_reason(event.exit_code or 0, oom=self.oom)
            case "unhealthy":
                return "is unhealthy: its health file hasn't been touched for over a minute"
            case _:
                pass
        return None


def crash_reason(exit_code: int, *, oom: bool = False) -> str:
    """Describe why a container stopped, from its exit code (the part of the alert after the bot's name)."""
    if oom:
        return f"ran out of memory and got killed (exit code {exit_code})"
    meanings = {
        FREEZE_EXIT_CODE: "froze: its event loop was stuck for 2 minutes",
        SIGKILL_EXIT_CODE: "was killed with SIGKILL",
        SIGTERM_EXIT_CODE: "got a SIGTERM that didn't come from Docker",
    }
    return f"{meanings.get(exit_code, 'crashed')} (exit code {exit_code})"


MESSAGE_LIMIT = 2000
# An event older than this when alerted about was replayed after LalaBot's own restart: the alert says when it was.
REPLAYED_SECONDS = 60


def discord_length(text: str) -> int:
    """Discord counts a message's length in UTF-16 code units, so an emoji counts twice."""
    return len(text.encode("utf-16-le")) // 2


def format_alert(name: str, reason: str, logs: str, *, suppressed: int = 0, at: float | None = None) -> str:
    """A crash alert: the error ping role, what happened and when, then the newest log lines that fit."""
    message = f"<@&{ERROR_PING_ROLE_ID}> 💥 `{name}` {reason}"
    if at is not None and time.time() - at > REPLAYED_SECONDS:
        message += f" <t:{int(at)}:R>"
    if suppressed:
        message += f", plus {suppressed} more failure(s) since the previous alert"
    logs = logs.strip().replace("```", "`\u200b``")  # a zero-width space keeps them from closing the block

    def build(text: str) -> str:
        return f"{message}\n```py\n{text}\n```" if text else message

    while logs and discord_length(build(logs)) > MESSAGE_LIMIT:
        logs = logs.partition("\n")[2]  # drop the oldest line
    return build(logs)
