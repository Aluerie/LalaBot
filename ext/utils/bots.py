# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The bots' state, logs and controls, the same way whether a bot runs as a systemd service or a Docker container.

Docker containers are read with the `docker` CLI: LalaBot runs as `ubuntu`, which is in the `docker` group.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any

from . import const, shell
from .systemd import monotonic_to_unix, show_services

# The vocabulary of systemd's `ActiveState`, which containers are translated into too.
UP = "active"
DOWN_STATES = frozenset({"failed", "inactive"})
BUSY_STATES = frozenset({"activating", "deactivating", "reloading"})


@dataclass(frozen=True, slots=True)
class BotState:
    """Whether a bot is up, in systemd's words, for /status, the presence, /versions and /report."""

    state: str
    """systemd's ``ActiveState``: ``active``, ``activating``, ``inactive``, ``failed``, …"""
    detail: str
    """systemd's ``SubState`` (``running``), or the container's status and health (``running, healthy``)."""
    since: int | None = None
    """Unix time it got up (for notify services: reported ready; for containers: started), if it's up."""
    restarts: int = 0
    """How often systemd or Docker restarted it by itself (systemd: since the unit started; Docker: since created)."""
    revision: str | None = None
    """Containers only: the commit their image was built from (its ``REVISION_LABEL``), ``""`` without the label."""


# --- systemd ----------------------------------------------------------------------------------------------------------

UNIT_PROPERTIES = ("ActiveState", "SubState", "ActiveEnterTimestampMonotonic", "NRestarts")


def unit_state(props: dict[str, str]) -> BotState:
    """Turn ``systemctl show`` properties (``UNIT_PROPERTIES``) into a ``BotState``."""
    state = props.get("ActiveState", "?")
    since = monotonic_to_unix(props.get("ActiveEnterTimestampMonotonic", "")) if state == UP else None
    restarts = props.get("NRestarts", "0")
    return BotState(state, props.get("SubState", "?"), since, int(restarts) if restarts.isdigit() else 0)


# --- Docker -----------------------------------------------------------------------------------------------------------

# The label the bots' images carry with the commit they were built from (the Dockerfile's `GIT_COMMIT` build arg).
REVISION_LABEL = "org.opencontainers.image.revision"
# The label with the repository an image was built from (the Dockerfile's `LABEL`): tells the bots' images apart.
SOURCE_LABEL = "org.opencontainers.image.source"
# Docker's times have nanoseconds, which `datetime` can't parse: at most microseconds.
NANOSECONDS = re.compile(r"(\.\d{6})\d+")


def parse_docker_time(text: str) -> int | None:
    """Parse a time of ``docker inspect`` (``2026-12-19T11:21:18.778386667Z``) to Unix time; ``None`` for its "never"."""
    if not text or text.startswith("0001-"):
        return None
    return round(dt.datetime.fromisoformat(NANOSECONDS.sub(r"\1", text)).timestamp())


def container_state(inspect: dict[str, Any]) -> BotState:
    """Turn a container's ``docker inspect`` object into a ``BotState``, in systemd's words.

    Running counts as up only once healthy: like a notify service's ``READY=1``, the healthcheck says the bot is ready.
    A container that exited by itself with an error is ``failed``; one stopped on purpose (exit code 0) is ``inactive``.
    """
    state: dict[str, Any] = inspect.get("State", {})
    status: str = state.get("Status", "?")
    health: str | None = (state.get("Health") or {}).get("Status")
    # a container's labels include its image's
    common = {
        "restarts": int(inspect.get("RestartCount", 0)),
        "revision": ((inspect.get("Config") or {}).get("Labels") or {}).get(REVISION_LABEL, ""),
    }
    match status:
        case "running":
            detail = f"running, {health}" if health else "running"
            if health in {None, "healthy"}:
                return BotState(UP, detail, parse_docker_time(state.get("StartedAt", "")), **common)
            return BotState("failed" if health == "unhealthy" else "activating", detail, **common)
        case "restarting":
            return BotState("activating", "restarting", **common)
        case "exited" | "dead":
            code = int(state.get("ExitCode", 0))
            failed = code != 0 or state.get("OOMKilled", False)
            return BotState("failed" if failed else "inactive", f"{status}, code {code}", **common)
        case _:  # created, paused, removing
            return BotState("inactive", status, **common)


async def inspect_container(name: str) -> dict[str, Any] | None:
    """Get a container's ``docker inspect`` object, or ``None`` when there's no such container.

    Raises ``CommandFailedError`` when ``docker`` fails for another reason (e.g. the daemon is down).
    """
    command = ("docker", "inspect", "--type=container", name)
    returncode, output = await shell.run(*command)
    if returncode != 0:
        if "no such" in output.lower():
            return None
        raise shell.CommandFailedError(command, returncode, output)
    return json.loads(output)[0]


async def container_bot_state(name: str) -> BotState:
    """A container's ``BotState``; a missing container is ``inactive``."""
    inspect = await inspect_container(name)
    return container_state(inspect) if inspect is not None else BotState("inactive", "no container")


async def wait_until_up(name: str, within: float, *, interval: float = 3.0) -> BotState | None:
    """Wait until a container is healthy (``active``) or down for good, the way ``systemctl start`` waits for READY=1.

    ``docker start``/``restart`` return as soon as the process runs, long before the bot is ready.
    Returns the final state, or ``None`` when it's still starting after ``within`` seconds.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while loop.time() < deadline:
        state = await container_bot_state(name)
        if state.state == UP or state.state in DOWN_STATES:
            return state
        await asyncio.sleep(interval)
    return None


# --- both -------------------------------------------------------------------------------------------------------------


async def bot_states() -> dict[str, BotState]:
    """Get every bot's state, in the order of ``const.SERVICES``.

    Raises ``CommandFailedError`` when ``systemctl`` or ``docker`` fails.
    """
    units = [name for name, service in const.SERVICES.items() if service.kind == "unit"]
    containers = const.containers()
    unit_props = await show_services(units, UNIT_PROPERTIES)
    container_states = await asyncio.gather(*(container_bot_state(name) for name in containers))
    states = {name: unit_state(unit_props.get(name, {})) for name in units}
    states.update(zip(containers, container_states, strict=True))
    return {name: states[name] for name in const.SERVICES}


def is_container(name: str) -> bool:
    """Whether the bot runs as a Docker container (otherwise: a systemd service)."""
    service = const.SERVICES.get(name)
    return service is not None and service.kind == "container"


def journal_match(name: str) -> str:
    """The ``journalctl`` argument that selects a bot's log lines.

    Docker's journald log driver tags every line of a container with ``CONTAINER_NAME``;
    a systemd service's lines (and systemd's own about it) are found with ``--unit``.
    """
    return f"CONTAINER_NAME={name}" if is_container(name) else f"--unit={name}"
