# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The heartbeat: a healthchecks.io ping every 5 minutes while LalaBot is connected, so an outage gets noticed."""

from __future__ import annotations

from typing import TYPE_CHECKING, override

import aiohttp
from discord.ext import commands, tasks

from settings import env

from .utils.logs import prefixed_logger
from .utils.systemd import is_systemd_service

if TYPE_CHECKING:
    from main import LalaBot


log = prefixed_logger("🩺")


class Health(commands.Cog):
    """Pings an external healthchecks.io check while the bot is connected to Discord.

    When the pings stop (bot down, stuck, disconnected, or the whole VPS down), healthchecks.io alerts the owner.
    Only pings when running as a systemd service, so a run in dev can't hide an outage in prod.
    """

    def __init__(self, bot: LalaBot) -> None:
        self.bot: LalaBot = bot
        self.session: aiohttp.ClientSession | None = None
        self.failing: bool = False
        """Whether the last ping failed: a failure is logged once, then its recovery, not every 5 minutes."""

    @override
    async def cog_load(self) -> None:
        if not is_systemd_service():
            log.info("Not running as a systemd service, so not pinging healthchecks.io.")
            return
        if not env.HEALTHCHECK_URL:
            log.warning("HEALTHCHECK_URL is not set in .env, so nothing reports that LalaBot is alive.")
            return
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        self.ping_loop.start()

    @override
    async def cog_unload(self) -> None:
        self.ping_loop.cancel()
        if self.session is not None:
            await self.session.close()

    @tasks.loop(minutes=5)
    async def ping_loop(self) -> None:
        """Ping healthchecks.io, but only while connected to Discord: a disconnected LalaBot should look down."""
        if not env.HEALTHCHECK_URL or self.session is None:
            return
        # `is_ready()` stays True while discord.py reconnects, so also require a live gateway connection.
        if not self.bot.is_ready() or self.bot.ws is None or not self.bot.ws.open:
            return
        try:
            async with self.session.get(env.HEALTHCHECK_URL) as response:
                response.raise_for_status()
        except TimeoutError, aiohttp.ClientError:
            if not self.failing:
                log.opt(exception=True).warning("Failed to ping healthchecks.io")
            else:
                log.opt(exception=True).debug("Failed to ping healthchecks.io again")
            self.failing = True
            return
        if self.failing:
            log.info("Pinging healthchecks.io works again")
            self.failing = False

    @ping_loop.before_loop
    async def before(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Health(bot))
