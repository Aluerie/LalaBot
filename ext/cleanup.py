# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The nightly housekeeping on the VPS: the bots' unused Docker images, and the VPN's monthly rebuild.

Every deploy pulls a new image of its bot (400-700 MB) and the old one stays behind. The deploys prune their own bot's
unused images too, but only those older than a week, so a busy day of deploys piled up 6 GB. ghcr.io keeps every
commit's image, so a rollback pulls it again: on the VPS only the images in use are needed.

The VPN (AmneziaWG) is the one image built on the VPS itself, from ``~/amneziawg`` (no registry has an arm64 one), so
nothing else ever updates it. Once a month it's rebuilt on the newest Alpine and Go base images (their tags float on
the patch version), the container is recreated, and if ``awg0`` doesn't come up the old image goes back.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
from typing import TYPE_CHECKING, override

from discord.ext import commands, tasks

from .utils import const, shell
from .utils.bots import SOURCE_LABEL
from .utils.logs import prefixed_logger
from .utils.systemd import is_systemd_service

if TYPE_CHECKING:
    from main import LalaBot


log = prefixed_logger("🧹")

# Daily, and before the bots' weekly rebuilds (Mondays from 04:17 UTC), when no deploy runs: a deploy's freshly pulled
# image is unused for the few seconds before `docker compose up` starts it.
CLEANUP_TIME = dt.time(hour=3, tzinfo=dt.UTC)
# Only images older than this, by their creation time, which is their commit's (`SOURCE_DATE_EPOCH`): a deploy of a
# recent commit is safe even outside the time above.
KEEP_HOURS = 24
RECLAIMED = re.compile(r"Total reclaimed space: (\S+)")


def prune_command(folder: str) -> tuple[str, ...]:
    """The ``docker image prune`` that removes one bot's unused images older than ``KEEP_HOURS``.

    Only the bot's own images, by their source label, like the deploys do: other images on the VPS (the VPN's,
    built on the VPS and not on any registry) must survive even while their container is gone.
    Volumes are never pruned: they hold data.
    """
    return (
        "docker",
        "image",
        "prune",
        "--all",
        "--force",
        f"--filter=until={KEEP_HOURS}h",
        f"--filter=label={SOURCE_LABEL}=https://github.com/Aluerie/{folder}",
    )


def reclaimed(output: str) -> str:
    """The space a ``docker image prune`` freed, as it says it (``1.2GB``, ``0B``)."""
    match = RECLAIMED.search(output)
    return match[1] if match else "?"


# The VPN: its compose project (built on the VPS, see the module's docstring), image, container and interface.
VPN_COMPOSE_FILE = "/home/ubuntu/amneziawg/compose.yaml"
VPN_IMAGE = "amneziawg:local"
# The image before the last rebuild, kept for a manual rollback: `docker tag amneziawg:previous amneziawg:local`, then
# `docker compose up -d` in ~/amneziawg.
VPN_PREVIOUS_IMAGE = "amneziawg:previous"
VPN_CONTAINER = "amneziawg"
VPN_INTERFACE = "awg0"
# The day of the month the VPN is rebuilt: recreating its container drops the tunnels for a few seconds.
VPN_REBUILD_DAY = 1
# How long the new container gets to bring its interface up before the old image goes back.
VPN_START_SECONDS = 15


def vpn_compose(*args: str) -> tuple[str, ...]:
    """A ``docker compose`` command for the VPN's project."""
    return ("docker", "compose", "--file", VPN_COMPOSE_FILE, *args)


async def image_id(image: str) -> str | None:
    """The ID of a local image, or ``None`` when there's no such image."""
    returncode, output = await shell.run("docker", "image", "inspect", "--format={{.Id}}", image)
    return output.strip() if returncode == 0 else None


async def vpn_is_up() -> bool:
    """Whether the VPN container runs and its interface listens (``awg show`` fails when the interface is missing)."""
    returncode, output = await shell.run("docker", "exec", VPN_CONTAINER, "awg", "show", VPN_INTERFACE, "listen-port")
    return returncode == 0 and output.strip().isdigit()


async def rebuild_vpn() -> str:
    """Rebuild the VPN's image on the newest base images and recreate its container; returns what happened.

    The running image is tagged ``VPN_PREVIOUS_IMAGE`` before the build: Docker's containerd image store deletes an
    image the moment its last tag moves, so after the build the old image would be gone. When the new container
    doesn't bring its interface up, the container goes back to that image, and ``RuntimeError`` says so.
    """
    old = await image_id(VPN_IMAGE)
    if old is not None:
        older = await image_id(VPN_PREVIOUS_IMAGE)
        await shell.run_checked("docker", "tag", VPN_IMAGE, VPN_PREVIOUS_IMAGE)
        if older is not None and older != old:
            # the containerd store already deleted it with its last tag; the classic store keeps it dangling
            await shell.run("docker", "image", "rm", older)
    # `--pull` gets the newest `alpine:3.24` and `golang:1.27-alpine3.24`, `--no-cache` the newest Alpine packages
    await shell.run_checked(*vpn_compose("build", "--pull", "--no-cache"), timeout=900)
    # the build's layers (the Go toolchain is most of them): the next rebuild uses `--no-cache` anyway
    await shell.run("docker", "builder", "prune", "--all", "--force", timeout=300)
    if await image_id(VPN_IMAGE) == old:
        return "unchanged"
    await shell.run_checked(*vpn_compose("up", "--detach"), timeout=120)
    await asyncio.sleep(VPN_START_SECONDS)
    if await vpn_is_up():
        return "rebuilt and recreated"
    if old is None:
        msg = "The rebuilt VPN doesn't come up, and there's no old image to go back to"
        raise RuntimeError(msg)
    await shell.run_checked("docker", "tag", VPN_PREVIOUS_IMAGE, VPN_IMAGE)
    await shell.run_checked(*vpn_compose("up", "--detach"), timeout=120)
    msg = f"The rebuilt VPN didn't bring {VPN_INTERFACE} up, so it's back on the old image (up: {await vpn_is_up()})"
    raise RuntimeError(msg)


async def prune_images() -> dict[str, str]:
    """Remove every bot's unused images older than a day; returns the space freed per bot."""
    return {
        name: reclaimed(await shell.run_checked(*prune_command(service.folder), timeout=300))
        for name, service in const.SERVICES.items()
        if service.kind == "container"
    }


class Cleanup(commands.Cog):
    """Removes the bots' unused Docker images every night, and rebuilds the VPN's image once a month (prod only)."""

    def __init__(self, bot: LalaBot) -> None:
        self.bot: LalaBot = bot

    @override
    async def cog_load(self) -> None:
        if is_systemd_service():
            self.daily_cleanup.start()

    @override
    async def cog_unload(self) -> None:
        self.daily_cleanup.cancel()

    @tasks.loop(time=CLEANUP_TIME)
    async def daily_cleanup(self) -> None:
        """Prune the bots' old images (/vps shows how much space the unused ones take); rebuild the VPN monthly."""
        # An exception would stop the loop for good, so log it (and #errors gets it) and try again tomorrow.
        try:
            freed = await prune_images()
        except Exception:
            log.exception("Pruning the bots' old Docker images failed")
        else:
            log.info("Pruned the bots' unused images: {}", ", ".join(f"{name} {size}" for name, size in freed.items()))

        if dt.datetime.now(dt.UTC).day != VPN_REBUILD_DAY:
            return
        try:
            result = await rebuild_vpn()
        except Exception:
            log.exception("The VPN's monthly rebuild failed")
        else:
            log.info("The VPN's monthly rebuild: {}", result)


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Cleanup(bot))
