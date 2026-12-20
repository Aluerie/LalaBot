# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The alerts channel (#errors): posting to it through LalaBot's alerts webhook, and sending LalaBot's own errors there."""

from __future__ import annotations

import asyncio
import time
import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord

from .const import ERROR_PING_ROLE_ID, STATE_DIR
from .logs import prefixed_logger

if TYPE_CHECKING:
    from discord.ext import commands
    from loguru import Message, Record

log = prefixed_logger("🚨")

# The alert scripts read their Discord webhook URL from this file; /alertwebhook replaces it.
ALERTS_WEBHOOK_URL_FILE = STATE_DIR / "alert-webhook-url"

MESSAGE_LIMIT = 2000


def discord_length(text: str) -> int:
    """Discord counts a message's length in UTF-16 code units, so an emoji counts twice."""
    return len(text.encode("utf-16-le")) // 2


# The repo is public, so Discord can load the avatars straight from GitHub. Discord caches an avatar by its URL:
# a redrawn image (`make avatars`) needs a new file name to show up.
AVATARS_URL = "https://raw.githubusercontent.com/Aluerie/LalaBot/main/assets/avatars/"


@dataclass(frozen=True)
class Sender:
    """Who an alert shows as in the channel: a name that says it's LalaBot's, and an avatar for the kind of alert."""

    name: str
    avatar: str  # the image's file name in assets/avatars/

    @property
    def avatar_url(self) -> str:
        return AVATARS_URL + self.avatar


# The shell scripts in scripts/ post as these too: CRASHES (notify_failure.sh, check_recoveries.sh),
# RESOURCES (check_resources.sh) and UPDATES (check_updates.sh). Each image is an emoji on LalaBot's crimson.
CRASHES = Sender("LalaBot · Crashes", "ambulance.png")  # 🚑
RESOURCES = Sender("LalaBot · Disk & RAM", "floppy-disk.png")  # 💾
UPDATES = Sender("LalaBot · Updates", "package.png")  # 📦
JOBS = Sender("LalaBot · Jobs", "spiral-calendar-pad.png")  # 🗓️
ERRORS = Sender("LalaBot · Errors", "bug.png")  # 🐛
SENDERS = (CRASHES, RESOURCES, UPDATES, JOBS, ERRORS)


async def send_alert(
    bot: commands.Bot, sender: Sender, content: str, view: discord.ui.View | None = None, *, ping: bool = False
) -> None:
    """Post to the alerts channel through the alerts' webhook (LalaBot's own, so buttons work), as ``sender``.

    ``ping`` lets the error ping role mention in ``content`` notify; otherwise mentions stay silent.
    A webhook of no application (made by hand) can't have buttons, so the alert is then sent without them.
    """
    url = ALERTS_WEBHOOK_URL_FILE.read_text(encoding="utf-8").strip()
    webhook = discord.Webhook.from_url(url, client=bot)
    error_ping = discord.AllowedMentions(roles=[discord.Object(ERROR_PING_ROLE_ID)])
    mentions = error_ping if ping else discord.AllowedMentions.none()
    name, avatar_url = sender.name, sender.avatar_url
    if view is not None:
        try:
            await webhook.send(
                content, username=name, avatar_url=avatar_url, view=view, allowed_mentions=mentions, wait=True
            )
        except ValueError, discord.HTTPException:
            log.opt(exception=True).warning("Could not send the alert with buttons, sending it without")
        else:
            return
    await webhook.send(content, username=name, avatar_url=avatar_url, allowed_mentions=mentions, wait=True)


def format_error(record: Record) -> str:
    """Format an error log record as an alert: the error ping role, the message, and the end of the traceback."""
    head = f"<@&{ERROR_PING_ROLE_ID}> ⚠️ **LalaBot** `{record['name']}`: {record['message']}"[:500]
    exception = record["exception"]
    if exception is None or exception.type is None:
        return head
    # zero-width space, so a ``` in the traceback doesn't close the code block
    lines = traceback.format_exception(exception.type, exception.value, exception.traceback)
    tb = "".join(lines).rstrip().replace("```", "`\u200b``")
    # The head has emojis (the module's prefix, ⚠️), which count twice: measure in Discord's units, not `len`.
    room = MESSAGE_LIMIT - discord_length(f"{head}\n```py\n\n```")
    if discord_length(tb) > room:
        tb = tb[-(room - 1) :]  # the end has the exception itself and the frames closest to it
        while discord_length(tb) > room - 1:
            tb = tb[1:]
        tb = "…" + tb
    return f"{head}\n```py\n{tb}\n```"


class ErrorAlertSink:
    """Loguru sink that posts ERROR records, with their traceback, to the alerts channel.

    The same error (the same log call, and exception type) is posted at most once per ``cooldown``,
    so a loop that fails every minute doesn't flood the channel. Create it inside the running event loop,
    then ``logger.add(sink, level="ERROR")``.
    """

    def __init__(self, bot: commands.Bot, *, cooldown: float = 3600.0) -> None:
        self.bot = bot
        self.cooldown = cooldown
        self.loop = asyncio.get_running_loop()
        self.last_sent: dict[tuple[str, str, int, str], float] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    def should_send(self, record: Record) -> bool:
        """Whether to post this record: not one of this module's own (no loop on a failing webhook), not on cooldown."""
        if record["name"] == __name__:
            return False
        exception = record["exception"]
        exc_type = exception.type.__name__ if exception is not None and exception.type is not None else ""
        # Where it was logged, not the message: the message differs with its arguments, the place doesn't.
        key = (record["name"] or "", record["function"], record["line"], exc_type)
        now = time.monotonic()
        last = self.last_sent.get(key)
        if last is not None and now - last < self.cooldown:
            return False
        self.last_sent[key] = now
        return True

    def __call__(self, message: Message) -> None:
        """Take a record from loguru and post it in the background, unless ``should_send`` says no."""
        record = message.record
        if not self.should_send(record):
            return
        # A sink may be called from another thread; loguru catches and prints what this raises.
        self.loop.call_soon_threadsafe(self._start_sending, format_error(record))

    def _start_sending(self, content: str) -> None:
        task = self.loop.create_task(self._send(content))
        self.tasks.add(task)  # keep a reference, or the task may be garbage collected before it's done
        task.add_done_callback(self.tasks.discard)

    async def _send(self, content: str) -> None:
        try:
            await send_alert(self.bot, ERRORS, content, ping=True)
        except Exception:
            # logged under this module's name, which the sink skips; the journal still has it
            log.exception("Could not send an error alert")
