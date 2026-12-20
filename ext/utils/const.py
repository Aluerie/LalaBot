# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""Constants: the bots on the VPS, Discord IDs (owner, roles, forum posts), emotes and LalaBot's state folder."""

from pathlib import Path
from typing import Literal, NamedTuple

# LalaBot's own files that aren't code: secrets and what its alerts remember. One git-ignored folder in the repo
# (on the VPS `~/LalaBot/state/`), read by the bot and the scripts; state/README.md lists what's in it.
STATE_DIR = Path(__file__).resolve().parents[2] / "state"

# Discord Message
HU_EMOTE = "<:hu:1563745689010184232>"
# Animated spinner, an application emoji, so it works in every server and DM.
LOADING_EMOTE = "<a:loading:1579346233267593216>"

# Discord Snowflakes
OWNER_ID = 312204139751014400
# The "error ping" role in my server: every alert in #errors (and the backup failure) mentions it.
ERROR_PING_ROLE_ID = 1116171071528374394
# Posts (threads) in the bot-feeds forum channel, one per bot feature that posts to Discord.
DATABASE_BACKUP_THREAD_ID = 1575256163321389096
# `None` turns the weekly post off; /report works either way.
WEEKLY_REPORT_THREAD_ID: int | None = 1575370722312720535


# VPS
class Service(NamedTuple):
    """A bot on the VPS, as ``SERVICES`` lists it."""

    emoji: str
    """Shown next to the service's name in command options and replies."""
    folder: str
    """The bot's folder on the VPS, in the home folder, named like its GitHub repository (``Aluerie/<folder>``).

    A systemd service's is its git checkout; a container's holds only its compose.yml and .env (the code is in the
    image), and its name is the compose project's.
    """
    kind: Literal["unit", "container"] = "unit"
    """How it runs on the VPS: a systemd service, or a Docker container (set up by the compose.yml in its folder)."""


# The bots on the VPS, by their systemd unit or Docker container name.
SERVICES: dict[str, Service] = {
    "alubot": Service("🦢", "AluBot", "container"),
    "dota2bot": Service("⚔️", "Dota2Bot", "container"),
    "irebot": Service("💜", "IrenesBot", "container"),
    "lalabot": Service("🖤", "LalaBot"),
}


def containers() -> list[str]:
    """The names of the bots that run as Docker containers."""
    return [name for name, service in SERVICES.items() if service.kind == "container"]


# PostgreSQL database with the data of all the bots on the VPS.
DATABASE_NAME = "alubot"
