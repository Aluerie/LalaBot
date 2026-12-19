# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The alerts channel (#errors): posting to it through LalaBot's alerts webhook, and sending LalaBot's own errors there."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, override

import discord

from .const import ERROR_PING_ROLE_ID

if TYPE_CHECKING:
    from discord.ext import commands

log = logging.getLogger(__name__)

# The alert scripts read their Discord webhook URL from this file; /alertwebhook replaces it.
ALERTS_WEBHOOK_URL_FILE = Path.home() / ".config" / "failure-webhook-url"

MESSAGE_LIMIT = 2000


async def send_alert(bot: commands.Bot, content: str, view: discord.ui.View | None = None, *, ping: bool = False) -> None:
    """Post to the alerts channel through the alerts' webhook (LalaBot's own, so buttons work).

    ``ping`` lets the error ping role mention in ``content`` notify; otherwise mentions stay silent.
    A webhook of no application (made by hand) can't have buttons, so the alert is then sent without them.
    """
    url = ALERTS_WEBHOOK_URL_FILE.read_text(encoding="utf-8").strip()
    webhook = discord.Webhook.from_url(url, client=bot)
    error_ping = discord.AllowedMentions(roles=[discord.Object(ERROR_PING_ROLE_ID)])
    mentions = error_ping if ping else discord.AllowedMentions.none()
    if view is not None:
        try:
            await webhook.send(content, view=view, allowed_mentions=mentions, wait=True)
        except ValueError, discord.HTTPException:
            log.warning("Could not send the alert with buttons, sending it without", exc_info=True)
        else:
            return
    await webhook.send(content, allowed_mentions=mentions, wait=True)


def format_error(record: logging.LogRecord) -> str:
    """Format an error log record as an alert: the error ping role, the message, and the end of the traceback."""
    head = f"<@&{ERROR_PING_ROLE_ID}> ⚠️ **LalaBot** `{record.name}`: {record.getMessage()}"[:500]
    if not record.exc_info or record.exc_info[0] is None:
        return head
    # zero-width space, so a ``` in the traceback doesn't close the code block
    tb = "".join(traceback.format_exception(*record.exc_info)).rstrip().replace("```", "`\u200b``")
    room = MESSAGE_LIMIT - len(head) - len("\n```py\n\n```")
    if len(tb) > room:
        tb = "…" + tb[-(room - 1) :]  # the end has the exception itself and the frames closest to it
    return f"{head}\n```py\n{tb}\n```"


class ErrorAlertHandler(logging.Handler):
    """Logging handler that posts ERROR records, with their traceback, to the alerts channel.

    The same error (logger, message template and exception type) is posted at most once per ``cooldown``,
    so a loop that fails every minute doesn't flood the channel. Create it inside the running event loop.
    """

    def __init__(self, bot: commands.Bot, *, cooldown: float = 3600.0) -> None:
        super().__init__(logging.ERROR)
        self.bot = bot
        self.cooldown = cooldown
        self.loop = asyncio.get_running_loop()
        self.last_sent: dict[tuple[str, str, str], float] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    def should_send(self, record: logging.LogRecord) -> bool:
        """Whether to post this record: not one of this module's own (no loop on a failing webhook), not on cooldown."""
        if record.name == __name__:
            return False
        exc_type = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
        key = (record.name, str(record.msg), exc_type)
        now = time.monotonic()
        last = self.last_sent.get(key)
        if last is not None and now - last < self.cooldown:
            return False
        self.last_sent[key] = now
        return True

    @override
    def emit(self, record: logging.LogRecord) -> None:
        if not self.should_send(record):
            return
        try:
            content = format_error(record)
        except Exception:  # ruff: ignore[blind-except] - a logging handler must never raise
            self.handleError(record)
            return
        self.loop.call_soon_threadsafe(self._start_sending, content)

    def _start_sending(self, content: str) -> None:
        task = self.loop.create_task(self._send(content))
        self.tasks.add(task)  # keep a reference, or the task may be garbage collected before it's done
        task.add_done_callback(self.tasks.discard)

    async def _send(self, content: str) -> None:
        try:
            await send_alert(self.bot, content, ping=True)
        except Exception:
            # logged under this module's name, which the handler skips; the journal still has it
            log.exception("Could not send an error alert")
