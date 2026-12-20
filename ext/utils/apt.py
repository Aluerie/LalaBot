# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The VPS's pending package updates, from ``apt list --upgradable``, for /vps and the weekly report.

unattended-upgrades only installs security updates (Ubuntu's and Ubuntu Pro's ESM). Everything else waits for a manual
``sudo apt upgrade``: Ubuntu's ``-updates``, and the packages from other sources, like Docker and ngrok.
"""

from __future__ import annotations

# Packages whose update restarts dockerd, and with it every container: the bots and the VPN.
DOCKER_PACKAGES = frozenset({"docker-ce", "containerd.io"})
# The most package names a line lists, so it stays short in Discord.
MAX_NAMES = 12


def parse_upgradable(output: str) -> tuple[list[str], list[str]]:
    """Split ``apt list --upgradable`` output into the names of the security updates and of the other updates.

    Its lines look like ``docker-ce/jammy 5:29.10.2-1~ubuntu.22.04~jammy arm64 [upgradable from: ...]``.
    A package from a ``-security`` source (``jammy-updates,jammy-security``, ``jammy-infra-security``) is a security
    update. Other lines (``Listing...``, apt's warning on stderr about scripts) have no ``name/source`` part.
    """
    security: list[str] = []
    other: list[str] = []
    for line in output.splitlines():
        name, slash, rest = line.partition("/")
        if not slash or not name or " " in name:
            continue
        source = rest.split(" ", 1)[0]
        (security if "-security" in source else other).append(name)
    return security, other


def names(packages: list[str]) -> str:
    """List package names as code, the first ``MAX_NAMES`` of them."""
    shown = ", ".join(f"`{name}`" for name in packages[:MAX_NAMES])
    more = len(packages) - MAX_NAMES
    return f"{shown} and {more} more" if more > 0 else shown


def manual_updates_line(other: list[str]) -> str:
    """Line about the updates unattended-upgrades leaves for a manual ``sudo apt upgrade``."""
    if not other:
        return "✅ No updates waiting for `sudo apt upgrade`"
    warning = " (Docker's update restarts every container)" if DOCKER_PACKAGES.intersection(other) else ""
    return f"📦 {len(other)} update(s) waiting for `sudo apt upgrade`{warning}: {names(other)}"


def updates_lines(security: list[str], other: list[str]) -> list[str]:
    """Lines of /vps about pending updates: the security ones, then the ones for a manual upgrade."""
    # Security updates waiting for the daily unattended-upgrades run are normal, so they get an info sign only.
    if security:
        first = f"🔹 {len(security)} security update(s) for the daily unattended-upgrades: {names(security)}"
    else:
        first = "✅ No security updates pending"
    return [first, manual_updates_line(other)]
