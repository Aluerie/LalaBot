# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The VPN (AmneziaWG) for /vps and the weekly report: when its image was built, and whether AmneziaWG has a new version.

Its image is built on the VPS from ``~/amneziawg`` and rebuilt monthly (`ext.cleanup`), but that only updates Alpine and
Go: the Dockerfile pins the AmneziaWG versions, so a new one is a manual change. amneziawg-go publishes tags but no
GitHub releases, so the check compares the pinned versions with the repos' newest tags (``git ls-remote``: no API limit).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import shell

if TYPE_CHECKING:
    from collections.abc import Mapping

IMAGE = "amneziawg:local"
# The day of the month `ext.cleanup` rebuilds the image: recreating its container drops the tunnels for a few seconds.
REBUILD_DAY = 1
DOCKERFILE = Path("/home/ubuntu/amneziawg/Dockerfile")
# Each AmneziaWG repo the Dockerfile builds, and the `ARG` that pins its version.
SOURCES = {"amneziawg-go": "AWG_GO_VERSION", "amneziawg-tools": "AWG_TOOLS_VERSION"}
ARG = re.compile(r"^ARG (\w+)=(\S+)", re.MULTILINE)
# A version tag: `v3.1.20261116`. Peeled refs (`v3.1.20261116^{}`) and other tags don't match.
TAG = re.compile(r"refs/tags/(v\d+(?:\.\d+)*)$", re.MULTILINE)


def version_key(tag: str) -> tuple[int, ...] | None:
    """A version tag's numbers for comparing (``v3.1.20261116`` → ``(3, 1, 20261116)``), ``None`` for other tags."""
    match = re.fullmatch(r"v(\d+(?:\.\d+)*)", tag)
    return tuple(int(part) for part in match[1].split(".")) if match else None


def pinned_versions(dockerfile: str) -> dict[str, str]:
    """The AmneziaWG version each repo is pinned to in the Dockerfile, by repo."""
    args = dict(ARG.findall(dockerfile))
    return {repo: args[arg] for repo, arg in SOURCES.items() if arg in args}


def newest_tag(ls_remote: str) -> str | None:
    """The newest version tag in ``git ls-remote --tags`` output, ``None`` when there's none."""
    tags: list[str] = TAG.findall(ls_remote)
    return max(tags, key=lambda tag: version_key(tag) or ()) if tags else None


def versions_line(pinned: Mapping[str, str], newest: Mapping[str, str | None]) -> str:
    """Line about the AmneziaWG versions: the updates GitHub has, or that the pinned ones are the newest."""
    if not pinned:
        return "❔ AmneziaWG: no versions found in `~/amneziawg/Dockerfile`"
    updates = []
    for repo, version in pinned.items():
        new = newest.get(repo)
        new_key, key = version_key(new or ""), version_key(version)
        if new_key and key and new_key > key:
            updates.append(f"`{repo}` {version} → {new}")
    if updates:
        return f"⬆️ AmneziaWG update(s) for `~/amneziawg/Dockerfile`: {', '.join(updates)}"
    unknown = [repo for repo in pinned if newest.get(repo) is None]
    if unknown:
        return f"❔ AmneziaWG: GitHub didn't answer for {', '.join(f'`{repo}`' for repo in unknown)}"
    return "✅ AmneziaWG: the newest " + ", ".join(f"`{repo}` {version}" for repo, version in pinned.items())


def built_line(created: str | None) -> str:
    """Line about when the VPN's image was built, from ``docker image inspect``'s ``Created``."""
    if not created:
        return f"❔ VPN: no `{IMAGE}` image"
    # `2026-12-20T11:33:19.508061421Z`: nanoseconds are more than `fromisoformat` takes, and seconds are enough
    built = dt.datetime.fromisoformat(created.strip()[:19]).replace(tzinfo=dt.UTC)
    return f"🛡️ VPN image built <t:{int(built.timestamp())}:R>, rebuilt on day {REBUILD_DAY} of every month"


async def output_of(*args: str) -> str | None:
    """Run a program and get its output, or ``None`` when it's missing, times out or fails."""
    try:
        returncode, output = await shell.run(*args, timeout=20)
    except OSError, TimeoutError:
        return None
    return output if returncode == 0 else None


def read_pinned_versions() -> dict[str, str]:
    """The VPS's Dockerfile's pinned AmneziaWG versions (`pinned_versions`), empty when it can't be read."""
    try:
        return pinned_versions(DOCKERFILE.read_text(encoding="utf-8"))
    except OSError:
        return {}


async def check_versions() -> str:
    """Compare the Dockerfile's pinned AmneziaWG versions with GitHub's newest tags; returns `versions_line`."""
    pinned = read_pinned_versions()
    outputs = await asyncio.gather(
        *(output_of("git", "ls-remote", "--tags", f"https://github.com/amnezia-vpn/{repo}") for repo in pinned)
    )
    newest = {repo: newest_tag(output) if output else None for repo, output in zip(pinned, outputs, strict=True)}
    return versions_line(pinned, newest)


async def vpn_lines() -> list[str]:
    """Lines of /vps about the VPN: when its image was built, and its AmneziaWG versions."""
    created, versions = await asyncio.gather(
        output_of("docker", "image", "inspect", "--format={{.Created}}", IMAGE), check_versions()
    )
    return [built_line(created), versions]
