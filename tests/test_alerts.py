from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, cast

from loguru import logger

from ext.utils.alerts import AVATARS_URL, MESSAGE_LIMIT, SENDERS, ErrorAlertSink, discord_length, format_error

if TYPE_CHECKING:
    from discord.ext import commands
    from loguru import Message, Record


def fail(exc: Exception) -> None:
    raise exc


def record(
    msg: str = "Weekly report failed", *, name: str = "ext.report", line: int = 1, exc: Exception | None = None
) -> Record:
    """Log an error the way the bot does, and catch the record loguru makes of it."""
    messages: list[Message] = []
    sink_id = logger.add(messages.append, level="ERROR", format="{message}", catch=False)
    try:
        log = logger.patch(lambda r: r.update(name=name, line=line))
        if exc is None:
            log.error(msg)
        else:
            try:
                fail(exc)  # raised, so it has a traceback
            except Exception:
                log.exception(msg)
    finally:
        logger.remove(sink_id)
    return messages[0].record


def handler(cooldown: float = 3600.0) -> ErrorAlertSink:
    async def make() -> ErrorAlertSink:  # ruff: ignore[unused-async] - the sink needs a running event loop
        return ErrorAlertSink(cast("commands.Bot", None), cooldown=cooldown)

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
    assert discord_length(text) <= MESSAGE_LIMIT
    assert text.endswith(" the end\n```")
    assert "```py\n…" in text


def test_emojis_count_twice_when_cutting_a_traceback() -> None:
    # every LalaBot log message starts with its module's emoji, and tracebacks may hold more
    text = format_error(record("💾 Daily database backup failed", exc=ValueError("🐛" * 3000 + " the end")))
    assert discord_length(text) <= MESSAGE_LIMIT
    assert text.endswith(" the end\n```")


def test_backticks_in_the_traceback_dont_close_the_block() -> None:
    text = format_error(record(exc=ValueError("```oops```")))
    body = text.split("```py\n", 1)[1]
    assert body.count("```") == 1  # only the closing one


def test_same_error_only_once_per_cooldown() -> None:
    h = handler()
    assert h.should_send(record(exc=ValueError("a")))
    assert not h.should_send(record("Other words", exc=ValueError("b")))  # same log call and exception type
    assert h.should_send(record(exc=TypeError("a")))
    assert h.should_send(record(line=2, exc=ValueError("a")))
    assert h.should_send(record(name="ext.jobs", exc=ValueError("a")))


def test_sends_again_after_the_cooldown() -> None:
    h = handler(cooldown=0)
    assert h.should_send(record())
    assert h.should_send(record())


def test_skips_its_own_records() -> None:
    assert not handler().should_send(record(name="ext.utils.alerts"))


ROOT = Path(__file__).parent.parent


def test_senders_say_lalabot_and_have_their_avatar() -> None:
    for sender in SENDERS:
        assert sender.name.startswith("LalaBot · ")
        assert (ROOT / "assets" / "avatars" / sender.avatar).is_file()
    assert len({sender.avatar for sender in SENDERS}) == len(SENDERS)


def test_scripts_post_as_a_sender() -> None:
    for script in ("notify_failure", "check_recoveries", "check_resources", "check_updates", "check_tunnel"):
        text = (ROOT / "scripts" / f"{script}.sh").read_text(encoding="utf-8")
        found = re.search(r"^SENDER='(.+)'$", text, re.MULTILINE)
        assert found, script
        fields = json.loads("{" + found[1] + "}")
        avatar = fields["avatar_url"].removeprefix(AVATARS_URL)
        assert (fields["username"], avatar) in {(sender.name, sender.avatar) for sender in SENDERS}, script
