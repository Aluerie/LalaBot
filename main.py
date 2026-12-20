# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
from __future__ import annotations

import asyncio
import logging
import re
from typing import override

import discord
from discord import app_commands
from discord.ext import commands

from ext.utils.alerts import ErrorAlertHandler
from ext.utils.shell import run
from ext.utils.systemd import is_systemd_service, run_until_sigterm, sd_notify, watchdog_loop
from settings import env

log = logging.getLogger(__name__)

initial_extensions = (
    "ext.backup",
    "ext.cmd",
    "ext.containers",
    "ext.health",
    "ext.jobs",
    "ext.presence",
    "ext.report",
    "ext.services",
)


async def describe_last_commit() -> str:
    """Describe the commit LalaBot runs, for Discord: its short SHA linked to GitHub, then its title."""
    _, last_commit = await run("git", "log", "-1", "--format=%h%x1f%H%x1f%s")
    short_sha, sha, title = last_commit.strip().split("\x1f")
    _, remote = await run("git", "remote", "get-url", "origin")
    # SSH remote, also through a host alias from ~/.ssh/config: `git@github.com:o/r`, `git@gh-alias:o/r`
    repo_url = re.sub(r"^[\w.-]+@[\w.-]+:", "https://github.com/", remote.strip()).removesuffix(".git")
    return f"[`{short_sha}`](<{repo_url}/commit/{sha}>) {title}"


class LalaTree(app_commands.CommandTree["LalaBot"]):
    """Command tree that tells the user (ephemerally) when a slash command fails, and logs the error.

    Without it, discord.py only logs the error and Discord shows "The application did not respond".
    """

    @override
    async def on_error(self, interaction: discord.Interaction[LalaBot], error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CommandSignatureMismatch):
            log.warning("Slash command %s is out of sync with Discord: %s", interaction.command, error)
            text = "This command changed since the last sync: run `@LalaBot sync` and try again."
        else:
            name = interaction.command.qualified_name if interaction.command else "?"
            log.error("Unhandled error in /%s", name, exc_info=error)
            # Most errors arrive wrapped in `CommandInvokeError`; show what the command itself raised.
            original = getattr(error, "original", error)
            details = f"{type(original).__name__}: {original}"[:1900]
            text = f"Something broke:\n```\n{details}\n```"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except discord.HTTPException:
            # E.g. the interaction expired (3 s to respond, 15 min for followups); the error is logged above anyway.
            log.warning("Could not tell the user about the error in %s", interaction.command, exc_info=True)


class LalaBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents(
            guilds=True,
            messages=True,
        )
        # LalaBot never joins voice channels: no "voice will NOT be supported" warnings on every start
        discord.VoiceClient.warn_nacl = False
        super().__init__(
            command_prefix=commands.when_mentioned,
            help_command=None,
            intents=intents,
            tree_cls=LalaTree,
            # In prod, `ext.presence` replaces it with whether the bots are up once the first check is done.
            activity=discord.CustomActivity("👀 Checking the bots…" if is_systemd_service() else "🛠️ Running in dev"),
        )
        self.watchdog_task: asyncio.Task[None] | None = None
        self.announced_ready: bool = False

    async def on_ready(self) -> None:
        log.info("Logged in as %s", self.user)
        # `on_ready` also fires after reconnects: announce only the first one
        if is_systemd_service() and not self.announced_ready:
            self.announced_ready = True
            await self.announce_ready()

    async def announce_ready(self) -> None:
        """Post to #spam that LalaBot is up, with the commit it runs, like the other bots do on start.

        Never raises: a failed announcement must not break `on_ready`.
        """
        if not env.WEBHOOK_SPAM:
            return
        try:
            content = f"✅ **LalaBot** is up on {await describe_last_commit()}"
            await discord.Webhook.from_url(env.WEBHOOK_SPAM, client=self).send(content)
        except Exception:
            log.warning("Failed to announce that LalaBot is ready", exc_info=True)

    @override
    async def setup_hook(self) -> None:
        sd_notify("READY=1")
        self.watchdog_task = asyncio.create_task(watchdog_loop())
        if is_systemd_service():
            # LalaBot's own errors (a failing loop, an unhandled command error) go to #errors, not only the journal
            logging.getLogger().addHandler(ErrorAlertHandler(self))
        # No try/except: a broken extension should crash the bot, so the crash alert fires and systemd retries,
        # instead of LalaBot staying online (and pinging healthchecks.io) without its commands.
        for extension in initial_extensions:
            await self.load_extension(extension)


async def run_bot() -> None:
    discord.utils.setup_logging()
    async with LalaBot() as bot:
        await bot.start(env.DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(run_until_sigterm(run_bot()))
