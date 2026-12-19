from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, cast

import pytest

from ext.utils.alerts import MESSAGE_LIMIT, ErrorAlertHandler, format_error

if TYPE_CHECKING:
    from discord.ext import commands


def fail(exc: Exception) -> None:
    raise exc


def record(
    msg: str = "Weekly report failed", *, name: str = "ext.report", exc: Exception | None = None
) -> logging.LogRecord:
    exc_info = None
    if exc is not None:
        with pytest.raises(type(exc)) as info:  # raised, so it has a traceback
            fail(exc)
        exc_info = (info.type, info.value, info.tb)
    return logging.LogRecord(name, logging.ERROR, __file__, 1, msg, None, exc_info)


def handler(cooldown: float = 3600.0) -> ErrorAlertHandler:
    async def make() -> ErrorAlertHandler:  # ruff: ignore[unused-async] - the handler needs a running event loop
        return ErrorAlertHandler(cast("commands.Bot", None), cooldown=cooldown)

    return asyncio.run(make())


def test_without_traceback() -> None:
    text = format_error(record())
    assert text.startswith("<@&")
    assert "**LalaBot** `ext.report`: Weekly report failed" in text
    assert "```" not in text


def test_with_traceback() -> None:
    text = format_error(record(exc=ValueError("bad value")))
    assert text.endswith("ValueError: bad value\n```")
    assert "```py\nTraceback" in text


def test_long_traceback_keeps_the_end() -> None:
    text = format_error(record(exc=ValueError("x" * 5000 + " the end")))
    assert len(text) <= MESSAGE_LIMIT
    assert text.endswith(" the end\n```")
    assert "```py\n…" in text


def test_backticks_in_the_traceback_dont_close_the_block() -> None:
    text = format_error(record(exc=ValueError("```oops```")))
    body = text.split("```py\n", 1)[1]
    assert body.count("```") == 1  # only the closing one


def test_same_error_only_once_per_cooldown() -> None:
    h = handler()
    assert h.should_send(record(exc=ValueError("a")))
    assert not h.should_send(record(exc=ValueError("b")))  # same logger, message and exception type
    assert h.should_send(record(exc=TypeError("a")))
    assert h.should_send(record("Another message", exc=ValueError("a")))


def test_sends_again_after_the_cooldown() -> None:
    h = handler(cooldown=0)
    assert h.should_send(record())
    assert h.should_send(record())


def test_skips_its_own_records() -> None:
    assert not handler().should_send(record(name="ext.utils.alerts"))
