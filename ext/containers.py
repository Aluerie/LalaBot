# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""Crash alerts, "back up" posts and the event history for the bots that run as Docker containers.

The containers' counterpart of scripts/notify_failure.sh (systemd's ``ExecStopPost``) and scripts/check_recoveries.sh.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, override

import discord
from discord.ext import commands, tasks

from .services import AlertButton
from .utils import bots, const, shell
from .utils.alerts import CRASHES, send_alert
from .utils.container_events import (
    ContainerEvent,
    Tracker,
    append_history,
    docker_since,
    format_alert,
    parse_event,
    read_history,
    trim_history,
)
from .utils.logs import prefixed_logger
from .utils.systemd import is_systemd_service

if TYPE_CHECKING:
    from main import LalaBot


log = prefixed_logger("🐳")

# A crash-looping bot gets one alert per this long; the next one counts the failures in between.
THROTTLE_SECONDS = 1800
# Only post "back up" after this much uptime since the last failure, so a crash loop doesn't post it on every restart.
STABLE_SECONDS = 300
# How long to wait before following `docker events` again after it ended (e.g. dockerd restarted).
RETRY_SECONDS = 10


class Containers(commands.Cog):
    """Follows ``docker events`` of the bots' containers: alerts about crashes, posts recoveries, records the history.

    Only runs as a systemd service: in dev there are no containers of the bots to follow.
    After LalaBot's own restart it asks Docker for the events since the last recorded one,
    so a crash while LalaBot was down still gets its alert (dockerd keeps the last few hundred events in memory).
    """

    def __init__(self, bot: LalaBot) -> None:
        self.bot: LalaBot = bot
        self.trackers: dict[str, Tracker] = {name: Tracker() for name in const.containers()}
        self.last_sent: dict[str, float] = {}
        self.suppressed: dict[str, int] = {}
        self.last_failure: dict[str, float] = {}
        """When each container last crashed or went unhealthy, alerted or not, until its recovery is posted."""
        self.last_seen = 0
        """The newest event's ``time_nano``: replays after a restart of ``docker events`` skip what's older."""
        self.follow_task: asyncio.Task[None] | None = None

    @override
    async def cog_load(self) -> None:
        if not is_systemd_service() or not self.trackers:
            return
        trim_history()
        history = read_history()
        # The trackers need the last kill/start before the replay: a stop that began before LalaBot's restart.
        for event in history:
            if tracker := self.trackers.get(event.name):
                tracker.feed(event)
        self.last_seen = history[-1].time_nano if history else time.time_ns()
        self.follow_task = asyncio.create_task(self.follow_events())
        self.check_recoveries.start()

    @override
    async def cog_unload(self) -> None:
        if self.follow_task is not None:
            self.follow_task.cancel()
        self.check_recoveries.cancel()

    async def follow_events(self) -> None:
        """Run ``docker events`` for the bots' containers forever, and start it again whenever it ends."""
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.run_docker_events()
            except Exception:
                log.exception("Following docker events failed")
            await asyncio.sleep(RETRY_SECONDS)

    async def run_docker_events(self) -> None:
        """Run ``docker events`` since the last seen event, handling its lines until it exits."""
        filters = [f"--filter=container={name}" for name in self.trackers]
        process = await asyncio.create_subprocess_exec(
            *("docker", "events", "--format={{json .}}", "--filter=type=container", *filters),
            f"--since={docker_since(self.last_seen)}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=shell.child_env(),
        )
        try:
            if process.stdout is None or process.stderr is None:  # never: both are pipes
                return
            async for line in process.stdout:
                await self.handle_line(line.decode(errors="replace"))
            stderr = (await process.stderr.read()).decode(errors="replace").strip()
            log.warning("docker events exited with code {}: {}", await process.wait(), stderr)
        finally:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    async def handle_line(self, line: str) -> None:
        """Handle one line of ``docker events``; a failure only costs that event, never the following."""
        try:
            event = parse_event(line)
            if event is not None and event.time_nano > self.last_seen and event.name in self.trackers:
                await self.handle_event(event)
        except Exception:
            log.exception("Failed to handle a docker event: {}", line.strip())

    async def handle_event(self, event: ContainerEvent) -> None:
        """Record an event of a bot's container, and alert when it means a crash."""
        self.last_seen = event.time_nano
        append_history(event)
        exit_code = "" if event.exit_code is None else f" (exit code {event.exit_code})"
        log.info("Container {}: {}{}", event.name, event.action, exit_code)
        if reason := self.trackers[event.name].feed(event):
            await self.alert(event, reason)

    async def alert(self, event: ContainerEvent, reason: str) -> None:
        """Post a crash alert with the container's last log lines and buttons, at most once per ``THROTTLE_SECONDS``."""
        name = event.name
        self.last_failure[name] = event.time
        if time.time() - self.last_sent.get(name, 0) < THROTTLE_SECONDS:
            self.suppressed[name] = self.suppressed.get(name, 0) + 1
            return
        # journald may still be writing the very last lines (usually the traceback that killed it)
        await asyncio.sleep(2)
        _, logs = await shell.run(
            "journalctl", bots.journal_match(name), "--lines=60", "--output=cat", "--no-pager", timeout=30
        )
        content = format_alert(name, reason, logs, suppressed=self.suppressed.get(name, 0), at=event.time)
        view = discord.ui.View(timeout=None)
        for action, label, emoji in (("restart", "Restart", "🔄"), ("tail", "Tail", "📓"), ("journal", "Journal", "📁")):
            view.add_item(AlertButton(action, name, label=label, emoji=emoji))
        await send_alert(self.bot, CRASHES, content, view, ping=True)
        log.info("Posted a crash alert for {}: {}", name, reason)
        self.last_sent[name] = time.time()
        self.suppressed[name] = 0

    @tasks.loop(minutes=1)
    async def check_recoveries(self) -> None:
        """Post "back up" for a container that failed, once it has been healthy for ``STABLE_SECONDS`` since."""
        for name, failed_at in list(self.last_failure.items()):
            try:
                state = await bots.container_bot_state(name)
            except shell.SHELL_ERRORS:
                log.opt(exception=True).warning("Couldn't check whether {} is back up", name)
                continue
            if state.state != bots.UP or state.since is None:
                continue
            up_for = time.time() - max(state.since, failed_at)
            if up_for < STABLE_SECONDS:
                continue
            message = f"✅ `{name}` is back up, running for {int(up_for // 60)} min"
            if suppressed := self.suppressed.get(name, 0):
                message += f", after {suppressed} more failure(s) since the last alert"
            try:
                await send_alert(self.bot, CRASHES, message)
            except discord.HTTPException, OSError:
                log.opt(exception=True).warning("Couldn't post that {} is back up", name)
                continue
            log.info("Posted that {} is back up", name)
            del self.last_failure[name]
            self.suppressed[name] = 0  # reported now: the next crash alert shouldn't count them again

    @check_recoveries.before_loop
    async def before_check_recoveries(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Containers(bot))
