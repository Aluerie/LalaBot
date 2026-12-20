# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""LalaBot's entry point (`python main.py`, run by lalabot.service): the bot, its command tree and its start."""

from __future__ import annotations

import asyncio
import re
from typing import Any, override

import discord
from discord import app_commands
from discord.ext import commands
from loguru import logger

from ext.utils import const
from ext.utils.alerts import ErrorAlertSink
from ext.utils.logs import prefixed_logger, setup_logging
from ext.utils.shell import run
from ext.utils.systemd import is_systemd_service, run_until_sigterm, sd_notify, watchdog_loop
from settings import env

log = prefixed_logger("🤖")

initial_extensions = (
    "ext.backup",
    "ext.cleanup",
    "ext.cmd",
    "ext.containers",
    "ext.health",
    "ext.jobs",
    "ext.presence",
    "ext.report",
    "ext.services",
)


async def last_commit() -> tuple[str, str, str]:
    """The commit LalaBot runs: its short SHA, full SHA and title."""
    _, output = await run("git", "log", "-1", "--format=%h%x1f%H%x1f%s")
    short_sha, sha, title = output.strip().split("\x1f")
    return short_sha, sha, title


def describe_interaction(interaction: discord.Interaction) -> str:
    """Say what an interaction is, for the log: ``/restart service=alubot`` or ``component alert:restart:alubot``."""
    data: dict[str, Any] = interaction.data or {}  # ty: ignore[invalid-assignment]
    if interaction.type is discord.InteractionType.application_command:
        parts = [f"/{data.get('name', '?')}"]
        options = list(data.get("options", []))
        while options:  # subcommands nest their options in theirs
            option = options.pop(0)
            if "value" in option:
                parts.append(f"{option['name']}={option['value']}")
            else:
                parts.append(option["name"])
                options[:0] = option.get("options", [])
        return " ".join(parts)
    if interaction.type is discord.InteractionType.component:
        return f"component {data.get('custom_id', '?')}"
    return interaction.type.name


async def describe_last_commit() -> str:
    """Describe the commit LalaBot runs, for Discord: its short SHA linked to GitHub, then its title."""
    short_sha, sha, title = await last_commit()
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
        if isinstance(error, app_commands.CheckFailure):
            # Someone else tried an owner-only command (`interaction_check`): nothing broke, so no log and no ping.
            text = f"{const.HU_EMOTE} Not for you."
        elif isinstance(error, app_commands.CommandSignatureMismatch):
            log.warning("Slash command {} is out of sync with Discord: {}", interaction.command, error)
            text = "This command changed since the last sync: run `@LalaBot sync` and try again."
        else:
            name = interaction.command.qualified_name if interaction.command else "?"
            log.opt(exception=error).error("Unhandled error in /{}", name)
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
            log.opt(exception=True).warning("Could not tell the user about the error in {}", interaction.command)


class LalaBot(commands.Bot):
    """The bot: loads the extensions, keeps systemd's watchdog fed and logs who used which command."""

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
        """Log the login, and announce in #spam that LalaBot is up the first time only."""
        log.info("Logged in as {}", self.user)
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
            # #spam gets the other bots' start messages too: post as LalaBot itself, with its real avatar
            avatar_url = self.user.display_avatar.url if self.user else discord.utils.MISSING
            await discord.Webhook.from_url(env.WEBHOOK_SPAM, client=self).send(
                content, username="LalaBot", avatar_url=avatar_url
            )
        except Exception:  # ruff: ignore[catch-exception-or-base-exception] - logged with its traceback, as a warning: no #errors ping
            log.opt(exception=True).warning("Failed to announce that LalaBot is ready")

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Log who did what: the trail of every slash command and button, restarts and reboots included."""
        log.info("{} ({}) used {}", interaction.user, interaction.user.id, describe_interaction(interaction))

    async def on_command(self, ctx: commands.Context[LalaBot]) -> None:
        """Log who used which `@LalaBot` command, like ``on_interaction`` does for slash commands."""
        log.info("{} ({}) used @LalaBot {}", ctx.author, ctx.author.id, ctx.message.content)

    @override
    async def setup_hook(self) -> None:
        sd_notify("READY=1")
        self.watchdog_task = asyncio.create_task(watchdog_loop())
        if is_systemd_service():
            # LalaBot's own errors (a failing loop, an unhandled command error) go to #errors, not only the journal
            logger.add(ErrorAlertSink(self), level="ERROR", format="{message}")
        try:
            short_sha, _, title = await last_commit()
            log.info("Starting on commit {} {}", short_sha, title)
        except OSError, ValueError, TimeoutError:
            log.opt(exception=True).warning("Couldn't tell which commit LalaBot runs")
        # No try/except: a broken extension should crash the bot, so the crash alert fires and systemd retries,
        # instead of LalaBot staying online (and pinging healthchecks.io) without its commands.
        for extension in initial_extensions:
            await self.load_extension(extension)
        log.info("Loaded {} extensions: {}", len(initial_extensions), ", ".join(initial_extensions))


async def run_bot() -> None:
    """Set up logging, then run LalaBot until it's stopped."""
    setup_logging(env.LOG_LEVEL)
    async with LalaBot() as bot:
        await bot.start(env.DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(run_until_sigterm(run_bot()))
