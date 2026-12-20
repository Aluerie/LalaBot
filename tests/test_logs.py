from __future__ import annotations

import io
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import discord
from loguru import logger

from ext.utils.logs import journal_sink, prefixed_logger
from ext.utils.shell import describe
from main import describe_interaction

if TYPE_CHECKING:
    import pytest


def test_journal_sink_prefixes_every_line_with_the_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    stderr = io.StringIO()
    monkeypatch.setattr("sys.stderr", stderr)
    sink_id = logger.add(journal_sink, format="{message}", catch=False)
    try:
        logger.warning("first\nsecond")
        logger.info("fine")
    finally:
        logger.remove(sink_id)
    assert stderr.getvalue().splitlines() == ["<4>first", "<4>second", "<6>fine"]


def test_prefixed_logger_puts_the_emoji_first() -> None:
    messages: list[str] = []
    sink_id = logger.add(messages.append, format="{message}", catch=False)
    try:
        prefixed_logger("💾").info("Backed up {}", "lalabot")
    finally:
        logger.remove(sink_id)
    assert messages == ["💾 Backed up lalabot\n"]


def test_describe_squeezes_and_cuts_long_commands() -> None:
    assert describe(("psql", "-c", "SELECT 1\n    FROM t")) == "psql -c SELECT 1 FROM t"
    long = describe(("psql", "x" * 500))
    assert len(long) == 200
    assert long.endswith("…")


def interaction(kind: discord.InteractionType, data: dict) -> MagicMock:
    mock = MagicMock()
    mock.type = kind
    mock.data = data
    return mock


def test_describe_a_slash_command_with_options() -> None:
    data = {"name": "tail", "options": [{"name": "service", "value": "alubot"}, {"name": "lines", "value": 30}]}
    assert describe_interaction(interaction(discord.InteractionType.application_command, data)) == (
        "/tail service=alubot lines=30"
    )


def test_describe_a_subcommand() -> None:
    data = {"name": "db", "options": [{"name": "size", "options": [{"name": "top", "value": 5}]}]}
    assert describe_interaction(interaction(discord.InteractionType.application_command, data)) == "/db size top=5"


def test_describe_a_button() -> None:
    data = {"custom_id": "alert:restart:alubot"}
    assert describe_interaction(interaction(discord.InteractionType.component, data)) == "component alert:restart:alubot"
