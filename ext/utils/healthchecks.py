# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""healthchecks.io's own view of the checks (every bot's, the backup's, the monitoring's), for /status.

LalaBot sees the bots from inside the VPS; healthchecks.io sees whether their pings arrive, which is what alerts.
Read with a read-only API key (`HEALTHCHECKS_API_KEY`), which can't ping, pause or change anything.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Self

import aiohttp

API_URL = "https://healthchecks.io/api/v3/checks/"

STATUS_EMOJIS = {
    "up": "🟢",
    "grace": "🟡",  # late, but not down yet
    "started": "🔵",  # a run started and hasn't finished
    "down": "🔴",
    "paused": "⏸️",
    "new": "⚪",  # never pinged
}


@dataclass(frozen=True, slots=True)
class Check:
    """A healthchecks.io check, as its API describes it."""

    name: str
    status: str
    """``up``, ``grace``, ``started``, ``down``, ``paused`` or ``new``."""
    last_ping: int | None
    """Unix time of the last ping, ``None`` if it never got one."""

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Self:
        """Make a check from one entry of the API's ``checks`` list."""
        last_ping = data.get("last_ping")
        return cls(
            name=str(data.get("name") or "?"),
            status=str(data.get("status") or "?"),
            last_ping=round(dt.datetime.fromisoformat(last_ping).timestamp()) if last_ping else None,
        )

    @property
    def line(self) -> str:
        """The check for /status: its status, name and last ping."""
        ping = f", last ping <t:{self.last_ping}:R>" if self.last_ping is not None else ", never pinged"
        return f"{STATUS_EMOJIS.get(self.status, '❔')} {self.name}: {self.status}{ping}"


async def fetch_checks(api_key: str) -> list[Check]:
    """Get every check of the project the key belongs to, by name.

    Raises ``aiohttp.ClientError`` or ``TimeoutError`` when healthchecks.io can't be reached or refuses the key.
    """
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session,
        session.get(API_URL, headers={"X-Api-Key": api_key}, raise_for_status=True) as response,
    ):
        data = await response.json()
    return sorted((Check.from_api(check) for check in data.get("checks", [])), key=lambda check: check.name.lower())
