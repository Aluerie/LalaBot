# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The nightly housekeeping on the VPS: the bots' unused Docker images, the VPN's monthly rebuild and the monthly reboot.

Every deploy pulls a new image of its bot (400-700 MB) and the old one stays behind. The deploys prune their own bot's
unused images too, but only those older than a week, so a busy day of deploys piled up 6 GB. ghcr.io keeps every
commit's image, so a rollback pulls it again: on the VPS only the images in use are needed.

The VPN (AmneziaWG) is the one image built on the VPS itself, from ``~/amneziawg`` (no registry has an arm64 one), so
nothing else ever updates it. Once a month it's rebuilt on the newest Alpine and Go base images (their tags float on
the patch version), the container is recreated, and if ``awg0`` doesn't come up the old image goes back.

unattended-upgrades installs kernel updates but never reboots. Once a month the VPS reboots by itself when updates wait
for it: a short planned outage, and a boot that's known to work, instead of a manual /reboot. It's due from the
``REBOOT_DAY`` of each month (a /reboot since then counts), and waits a night when the updates are fresh or a bot isn't
well, trying again every night until it happens. scripts/check_updates.sh alerts if it hasn't for ``35`` days.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from typing import TYPE_CHECKING, override

from discord.ext import commands, tasks

from .utils import bots, const, reboot, shell, vpn
from .utils.alerts import UPDATES, send_alert
from .utils.bots import SOURCE_LABEL
from .utils.container_events import ContainerEvent, read_history
from .utils.logs import prefixed_logger
from .utils.systemd import is_systemd_service

if TYPE_CHECKING:
    from collections.abc import Iterable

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
VPN_IMAGE = vpn.IMAGE
# The image before the last rebuild, kept for a manual rollback: `docker tag amneziawg:previous amneziawg:local`, then
# `docker compose up -d` in ~/amneziawg.
VPN_PREVIOUS_IMAGE = "amneziawg:previous"
VPN_CONTAINER = "amneziawg"
VPN_INTERFACE = "awg0"
VPN_REBUILD_DAY = vpn.REBUILD_DAY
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


# The day of the month the monthly reboot is due from: two weeks from the VPN's rebuild, so a problem after either one
# points at it. At most 28, so every month has it.
REBOOT_DAY = 15
# Updates this fresh wait a night: a chance to look at them before they're in use.
FRESH_UPDATE_SECONDS = 86400
# A container that crashed this recently: no reboot, it would make the crash harder to look into.
RECENT_CRASH_SECONDS = 86400


def reboot_due_since(now: dt.datetime) -> dt.datetime:
    """The start of the last ``REBOOT_DAY`` (this month's, or last month's before it): a boot after it is this month's."""
    start = now.replace(day=REBOOT_DAY, hour=0, minute=0, second=0, microsecond=0)
    if now >= start:
        return start
    last_month = start.replace(day=1) - dt.timedelta(days=1)
    return last_month.replace(day=REBOOT_DAY)


def crashed(events: Iterable[ContainerEvent]) -> set[str]:
    """The containers that exited by themselves with an error in ``events`` (a ``die`` with no ``kill`` before it)."""
    stopping: set[str] = set()
    result: set[str] = set()
    for event in events:
        if event.action == "kill":
            stopping.add(event.name)
        elif event.action == "die":
            if event.name not in stopping and event.exit_code:
                result.add(event.name)
            stopping.discard(event.name)
    return result


def reboot_skip_reason(
    *,
    now: float,
    last_update: float,
    booted: float,
    states: dict[str, bots.BotState],
    crashes: set[str],
) -> str | None:
    """Why the monthly reboot shouldn't happen tonight, though updates wait for it, or ``None`` when it should.

    ``last_update`` is when the latest of those updates was installed, ``booted`` the boot time, ``states`` every bot's
    state, and ``crashes`` the containers that crashed in the last ``RECENT_CRASH_SECONDS``.
    """
    if booted >= reboot_due_since(dt.datetime.fromtimestamp(now, dt.UTC)).timestamp():
        return "the VPS already rebooted this month"
    if dt.datetime.fromtimestamp(now, dt.UTC).day == VPN_REBUILD_DAY:
        # one change a night, so a problem after it points at the VPN's rebuild or at the reboot, not at both
        return "the VPN is rebuilt tonight"
    if now - last_update < FRESH_UPDATE_SECONDS:
        return "an update that needs it was installed less than a day ago"
    if down := [name for name, state in states.items() if state.state != bots.UP]:
        return f"not every bot is up ({', '.join(f'{name}: {states[name].detail}' for name in down)})"
    if crashes:
        return f"{', '.join(sorted(crashes))} crashed in the last day"
    return None


async def monthly_reboot(bot: LalaBot) -> None:
    """Reboot the VPS when it's due and nothing speaks against it (``reboot_skip_reason``), saying so in #errors."""
    now = time.time()
    required_since = reboot.reboot_required_since()
    if required_since is None:
        log.info("No monthly reboot tonight: no updates wait for a reboot")
        return
    reason = reboot_skip_reason(
        now=now,
        last_update=reboot.REBOOT_REQUIRED_FILE.stat().st_mtime,
        booted=reboot.boot_time(),
        states=await bots.bot_states(),
        crashes=crashed(read_history(since=now - RECENT_CRASH_SECONDS)),
    )
    if reason is not None:
        log.info("No monthly reboot tonight: {}", reason)
        return
    packages = reboot.reboot_packages()
    updates = f" ({', '.join(f'`{name}`' for name in packages)})" if packages else ""
    log.info("Monthly reboot for the updates waiting since {}{}", required_since, updates)
    await send_alert(bot, UPDATES, f"🔁 Monthly reboot for the updates{updates}: back in a minute or two.")
    returncode, output = await reboot.reboot(None)
    if returncode != 0:
        log.error("The monthly reboot failed: sudo systemctl reboot exited with code {}: {}", returncode, output.strip())


class Cleanup(commands.Cog):
    """Removes the bots' unused Docker images every night, rebuilds the VPN monthly, reboots monthly (prod only)."""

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
        """Prune the bots' old images (/vps shows how much space the unused ones take); the monthly VPN and reboot."""
        # An exception would stop the loop for good, so log it (and #errors gets it) and try again tomorrow.
        try:
            freed = await prune_images()
        except Exception:
            log.exception("Pruning the bots' old Docker images failed")
        else:
            log.info("Pruned the bots' unused images: {}", ", ".join(f"{name} {size}" for name, size in freed.items()))

        if dt.datetime.now(dt.UTC).day == VPN_REBUILD_DAY:
            try:
                result = await rebuild_vpn()
                log.info("The VPN's monthly rebuild: {}", result)
                if result != "unchanged":
                    # The VPN is the way into the VPS: a change to it should be seen, not only logged.
                    await send_alert(self.bot, UPDATES, f"🛡️ The VPN's monthly rebuild: {result}, `{VPN_INTERFACE}` is up.")
            except Exception:
                log.exception("The VPN's monthly rebuild (or its message) failed")

        # Last: it ends with LalaBot stopping.
        try:
            await monthly_reboot(self.bot)
        except Exception:
            log.exception("The monthly reboot failed")


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Cleanup(bot))
