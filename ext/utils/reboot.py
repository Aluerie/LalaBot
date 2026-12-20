# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""Rebooting the VPS: whether updates wait for a reboot, the marker for the "back up" message, and the reboot itself.

Used by /reboot (`ext.services`) and the monthly reboot for updates (`ext.cleanup`).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import const, shell
from .logs import prefixed_logger

log = prefixed_logger("🔁")

# Ubuntu writes this file when an installed update (usually a new kernel) needs a reboot, rewriting it with each such
# update, and lists the packages in the second one. A reboot removes both.
REBOOT_REQUIRED_FILE = Path("/var/run/reboot-required")
REBOOT_PACKAGES_FILE = Path("/var/run/reboot-required.pkgs")
# scripts/check_updates.sh's note of when it first saw REBOOT_REQUIRED_FILE: the file's own time is the latest update's.
REBOOT_SINCE_FILE = const.STATE_DIR / "vps-updates" / "reboot-since"
# Written right before a reboot, so LalaBot knows after the boot where to say that it's back.
REBOOT_MARKER = const.STATE_DIR / "reboot.json"


def boot_time() -> float:
    """When the VPS booted, as Unix time."""
    return time.time() - float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])


def reboot_required_since() -> int | None:
    """Since when installed updates wait for a reboot (Unix time), or ``None`` when none do."""
    if not REBOOT_REQUIRED_FILE.exists():
        return None
    try:
        return int(REBOOT_SINCE_FILE.read_text(encoding="utf-8").strip())
    except OSError, ValueError:  # the script didn't see the file yet (it runs every 5 minutes)
        return round(REBOOT_REQUIRED_FILE.stat().st_mtime)


def reboot_packages() -> list[str]:
    """The packages whose updates wait for a reboot, in order and without repeats."""
    try:
        lines = REBOOT_PACKAGES_FILE.read_text(encoding="utf-8").split()
    except OSError:
        return []
    return list(dict.fromkeys(lines))


def reboot_line() -> str:
    """Line of /vps (and the reboot messages) about whether installed updates wait for a reboot, and since when."""
    since = reboot_required_since()
    if since is None:
        return "✅ No reboot needed"
    return f"⚠️ Needs a reboot for installed updates since <t:{since}:R>"


def write_reboot_marker(channel_id: int | None) -> None:
    """Remember where to say "back up" after the boot, and the time.

    ``channel_id`` is the channel /reboot was used in; ``None`` means the alerts channel (the monthly reboot).
    """
    REBOOT_MARKER.parent.mkdir(parents=True, exist_ok=True)
    REBOOT_MARKER.write_text(json.dumps({"channel_id": channel_id, "time": time.time()}))


def pop_reboot_marker() -> tuple[int | None, float] | None:
    """Read and delete the marker of a reboot: the channel ID (``None``: the alerts channel) and the time, or ``None``."""
    try:
        data = json.loads(REBOOT_MARKER.read_text())
        channel_id = data["channel_id"]
        return (None if channel_id is None else int(channel_id)), float(data["time"])
    except FileNotFoundError:
        return None
    except ValueError, KeyError, TypeError:
        log.opt(exception=True).warning("Ignoring a broken reboot marker")
        return None
    finally:
        REBOOT_MARKER.unlink(missing_ok=True)


async def reboot(channel_id: int | None) -> tuple[int, str]:
    """Leave the marker for the "back up" message in ``channel_id``, and reboot the VPS.

    ``systemctl reboot`` only queues the reboot and returns; systemd then stops every service, LalaBot included.
    Returns its exit code and output; when it fails, the marker is removed again.
    """
    write_reboot_marker(channel_id)
    returncode, output = await shell.run("sudo", "systemctl", "reboot")
    if returncode != 0:
        log.warning("sudo systemctl reboot exited with code {}: {}", returncode, output.strip())
        pop_reboot_marker()
    return returncode, output
