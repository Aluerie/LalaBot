# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""Logging setup: loguru, like the other bots (``shared.concepts.logs``; LalaBot doesn't depend on shared).

LalaBot's own code logs with loguru through `prefixed_logger`, so every line names its module with an emoji.
Libraries (discord.py, aiohttp) still use the standard `logging` module: `InterceptHandler` routes their records
into loguru, so everything goes through the same sinks: the console in dev, the journal in prod,
and #errors for errors (`ext.utils.alerts.ErrorAlertSink`).
"""

from __future__ import annotations

import logging
import os
import sys
from typing import TYPE_CHECKING, Final, override

from loguru import logger

if TYPE_CHECKING:
    from loguru import Logger, Message, Record

__all__ = (
    "InterceptHandler",
    "prefixed_logger",
    "setup_logging",
)

DEV_FORMAT: Final = (
    "<white><bold>{time:HH:mm:ss DD/MM!UTC}</bold></white> {level.icon} <level>{level: <8.8}</level> "
    "<magenta>{name: <24}</magenta> <light-green>{line: <4}</light-green> <cyan>{function: <26}</cyan> {message}"
)
# No time: journald stamps every line itself.
JOURNAL_FORMAT: Final = "{level.icon} {level: <8.8} {name}:{function}:{line} {message}"

# Level name -> (colour, icon, syslog priority), the same colours and icons as the other bots.
# The icons are double-width emojis without the `U+FE0F` variation selector, so the columns stay aligned.
# The priority goes to journald as a `<N>` prefix, so `journalctl -u lalabot -p warning` shows only the problems.
LEVELS: Final[dict[str, tuple[str, str, int]]] = {
    "TRACE": ("<dim>", "🔍", 7),
    "DEBUG": ("<BLACK><bold>", "🐛", 7),
    "INFO": ("<blue><bold>", "💬", 6),
    "SUCCESS": ("<green><bold>", "✅", 5),
    "WARNING": ("<yellow><bold>", "🔶", 4),
    "ERROR": ("<red>", "❌", 3),
    "CRITICAL": ("<RED>", "💥", 2),
}


class InterceptHandler(logging.Handler):
    """Standard `logging` handler that forwards the libraries' records into loguru."""

    @override
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        def patch(loguru_record: Record) -> None:
            # Point at the library's code instead of this handler.
            loguru_record.update(name=record.name, function=record.funcName, line=record.lineno)

        exc_info = record.exc_info
        exception = exc_info if isinstance(exc_info, tuple) and exc_info[0] is not None else None
        logger.patch(patch).opt(exception=exception).log(level, record.getMessage())


def prefixed_logger(prefix: str) -> Logger:
    """Get a logger that puts ``prefix``, the module's emoji, in front of every message.

    ``log = prefixed_logger("💾")``, then ``log.info("Backed up {}", name)`` logs ``💾 Backed up …``.
    """
    return logger.patch(lambda record: record.update(message=f"{prefix} {record['message']}"))


def journal_priority(record: Record) -> int:
    """The syslog priority of a record, from its level (a custom level counts as info)."""
    return LEVELS.get(record["level"].name, ("", "", 6))[2]


def journal_sink(message: Message) -> None:
    """Write a formatted record to stderr with its priority on every line, traceback lines included.

    journald reads a ``<N>`` prefix as the line's priority and drops it from the message.
    """
    prefix = f"<{journal_priority(message.record)}>"
    sys.stderr.write("".join(f"{prefix}{line}\n" for line in str(message).rstrip("\n").splitlines()))
    sys.stderr.flush()


def runs_under_journald() -> bool:
    """Whether stderr goes to the systemd journal: systemd sets ``JOURNAL_STREAM`` then."""
    return "JOURNAL_STREAM" in os.environ


def setup_logging(level: str = "INFO") -> None:
    """Send loguru's and the libraries' records at ``level`` and above to the console, or to the journal in prod.

    The libraries' standard `logging` stays at INFO even for ``level="DEBUG"``: discord.py's debug logs
    (every gateway event) would bury LalaBot's own.
    """
    logger.remove()  # the default `stderr` sink
    for name, (colour, icon, _) in LEVELS.items():
        logger.level(name, color=colour, icon=icon)

    root = logging.getLogger()
    root.addHandler(InterceptHandler())
    root.setLevel(max(logging.INFO, logger.level(level).no))

    # `diagnose=False`: variable values in tracebacks could leak tokens and webhook URLs into the logs.
    if runs_under_journald():
        logger.add(journal_sink, level=level, format=JOURNAL_FORMAT, backtrace=False, diagnose=False)
    else:
        logger.add(sys.stderr, level=level, format=DEV_FORMAT, backtrace=True, diagnose=False)
