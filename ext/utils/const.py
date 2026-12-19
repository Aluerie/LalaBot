# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
from typing import NamedTuple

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
    emoji: str
    """Shown next to the service's name in command options and replies."""
    folder: str
    """The bot's git checkout on the VPS, in the home folder."""


# systemd services on the VPS, by their unit name.
SERVICES: dict[str, Service] = {
    "alubot": Service("🦢", "AluBot"),
    "dota2bot": Service("⚔️", "Dota2Bot"),
    "irebot": Service("💜", "IrenesBot"),
    "lalabot": Service("🖤", "LalaBot"),
}
# PostgreSQL database with the data of all the bots on the VPS.
DATABASE_NAME = "alubot"
