# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The overview commands' messages (/db, /vps, /versions, /report): a container of text blocks with a health colour."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

# What a line starts with when something is wrong (❌, 🔴) or needs a look (⚠️). ❔ (couldn't tell) is neither.
RED_MARKS = ("❌", "🔴")
ORANGE_MARKS = ("⚠️",)


def health_colour(lines: Iterable[str]) -> discord.Colour:
    """Red when a line is marked ❌ or 🔴, orange when one is marked ⚠️, green otherwise.

    A line's mark is its first character after a list's ``- `` or a subtext's ``-# ``.
    """
    marks = [line.removeprefix("-# ").removeprefix("- ") for text in lines for line in text.splitlines()]
    if any(mark.startswith(RED_MARKS) for mark in marks):
        return discord.Colour.red()
    if any(mark.startswith(ORANGE_MARKS) for mark in marks):
        return discord.Colour.orange()
    return discord.Colour.green()


def card(
    blocks: Sequence[str | Sequence[str]], *, colour: discord.Colour, footer: str | None = None
) -> discord.ui.LayoutView:
    """Build a container of text ``blocks`` (a block's lines are joined) with separators between them.

    The first block is the header, usually a ``## `` title; ``footer`` goes below the last block as subtext.
    Needs a running event loop, like every view.
    """
    container = discord.ui.Container[discord.ui.LayoutView](accent_colour=colour)
    for index, block in enumerate(blocks):
        if index:
            container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(block if isinstance(block, str) else "\n".join(block)))
    if footer:
        container.add_item(discord.ui.TextDisplay(f"-# {footer}"))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view
