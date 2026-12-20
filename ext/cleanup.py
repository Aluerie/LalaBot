# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The daily cleanup of the bots' Docker images that no container uses anymore.

Every deploy pulls a new image of its bot (400-700 MB) and the old one stays behind. The deploys prune their own bot's
unused images too, but only those older than a week, so a busy day of deploys piled up 6 GB. ghcr.io keeps every
commit's image, so a rollback pulls it again: on the VPS only the images in use are needed.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import TYPE_CHECKING, override

from discord.ext import commands, tasks

from .utils import const, shell
from .utils.bots import SOURCE_LABEL
from .utils.logs import prefixed_logger
from .utils.systemd import is_systemd_service

if TYPE_CHECKING:
    from main import LalaBot


log = prefixed_logger("🧹")

# Daily, and before the bots' weekly rebuilds (Mondays from 04:17 UTC), when no deploy runs: a deploy's freshly pulled
# image is unused for the few seconds before `docker compose up` starts it.
CLEANUP_TIME = dt.time(hour=3, tzinfo=dt.UTC)
# Only images older than this, by their creation time, which is their commit's (`SOURCE_DATE_EPOCH`): a deploy of a
# recent commit is safe even outside the time above.
KEEP_HOURS = 24
RECLAIMED = re.compile(r"Total reclaimed space: (\S+)")


def prune_command(folder: str) -> tuple[str, ...]:
    """The ``docker image prune`` that removes one bot's unused images older than ``KEEP_HOURS``.

    Only the bot's own images, by their source label, like the deploys do: other images on the VPS (the VPN's,
    built on the VPS and not on any registry) must survive even while their container is gone.
    Volumes are never pruned: they hold data.
    """
    return (
        "docker",
        "image",
        "prune",
        "--all",
        "--force",
        f"--filter=until={KEEP_HOURS}h",
        f"--filter=label={SOURCE_LABEL}=https://github.com/Aluerie/{folder}",
    )


def reclaimed(output: str) -> str:
    """The space a ``docker image prune`` freed, as it says it (``1.2GB``, ``0B``)."""
    match = RECLAIMED.search(output)
    return match[1] if match else "?"


async def prune_images() -> dict[str, str]:
    """Remove every bot's unused images older than a day; returns the space freed per bot."""
    return {
        name: reclaimed(await shell.run_checked(*prune_command(service.folder), timeout=300))
        for name, service in const.SERVICES.items()
        if service.kind == "container"
    }


class Cleanup(commands.Cog):
    """Removes the bots' Docker images that no container uses anymore, every night (prod only)."""

    def __init__(self, bot: LalaBot) -> None:
        self.bot: LalaBot = bot

    @override
    async def cog_load(self) -> None:
        if is_systemd_service():
            self.daily_cleanup.start()

    @override
    async def cog_unload(self) -> None:
        self.daily_cleanup.cancel()

    @tasks.loop(time=CLEANUP_TIME)
    async def daily_cleanup(self) -> None:
        """Prune the bots' old images; /vps shows how much space the unused ones take."""
        # An exception would stop the loop for good, so log it (and #errors gets it) and try again tomorrow.
        try:
            freed = await prune_images()
        except Exception:
            log.exception("Pruning the bots' old Docker images failed")
            return
        log.info("Pruned the bots' unused images: {}", ", ".join(f"{name} {size}" for name, size in freed.items()))


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Cleanup(bot))
