"""The newer parts of /vps, /status, /db and the weekly report, and the nightly housekeeping: each bot's use,
Docker's disk, ngrok, pending updates, healthchecks.io's view, slow queries, vacuum, the image cleanup and the VPN's
rebuild."""

from __future__ import annotations

import asyncio
import json

import discord
import pytest

from ext import cleanup
from ext.backup import DatabaseStats, db_view, slow_query_lines, vacuum_lines
from ext.cleanup import prune_command, reclaimed
from ext.report import UnitSummary, report_view
from ext.services import docker_disk_line, status_view, tunnel_line, usage_lines
from ext.utils import vpn
from ext.utils.apt import manual_updates_line, parse_upgradable, updates_lines
from ext.utils.bots import BotState
from ext.utils.cards import health_colour
from ext.utils.healthchecks import Check

# --- /vps -------------------------------------------------------------------------------------------------------------

STATS = "\n".join(
    json.dumps({"Name": name, "MemUsage": memory, "CPUPerc": cpu})
    for name, memory, cpu in (
        ("alubot", "312.4MiB / 23.4GiB", "0.42%"),
        ("irebot", "190MiB / 23.4GiB", "0.10%"),
        ("amneziawg", "5MiB / 23.4GiB", "0.00%"),  # not a bot: left out
    )
)


def test_usage_lines_show_each_bot_in_order() -> None:
    lines = usage_lines(STATS, {"lalabot": str(85 * 1024**2)})
    assert lines == [
        "### 🧮 Per bot",
        "- 🦢 alubot: 312.4MiB RAM, 0.42% CPU",
        "- ⚔️ dota2bot: not running",
        "- 💜 irebot: 190MiB RAM, 0.10% CPU",
        "- 🖤 lalabot: 85.0MiB RAM",
    ]


def test_usage_lines_when_docker_stats_failed() -> None:
    lines = usage_lines(None, {"lalabot": "[not set]"})
    assert lines[0] == "### 🧮 Per bot (`docker stats` failed)"
    assert lines[-1] == "- 🖤 lalabot: not running"


def test_docker_disk_line() -> None:
    system_df = "\n".join(
        json.dumps(row)
        for row in (
            {"Type": "Images", "Size": "7.352GB", "Reclaimable": "6.122GB (83%)"},
            {"Type": "Build Cache", "Size": "0B", "Reclaimable": "0B"},
        )
    )
    assert docker_disk_line(system_df) == "🐳 Docker images: 7.352GB, of which 6.122GB (83%) unused"
    assert docker_disk_line(None).startswith("❔")


def test_tunnel_line() -> None:
    up = {"tunnels": [{"public_url": "https://parrot.ngrok-free.app", "config": {"addr": "http://localhost:4343"}}]}
    assert tunnel_line(up) == "✅ ngrok: <https://parrot.ngrok-free.app> → `http://localhost:4343`"
    assert tunnel_line({"tunnels": []}).startswith("❌ ngrok: no tunnel")
    assert tunnel_line(None).startswith("❌ ngrok: its agent doesn't answer")


# The real output on the VPS, December 2026, with apt's warning (on stderr, which `shell.run` merges in)
UPGRADABLE = """
WARNING: apt does not have a stable CLI interface. Use with caution in scripts.

Listing...
containerd.io/jammy 2.4.3-1~ubuntu.22.04~jammy arm64 [upgradable from: 2.4.2-4~ubuntu.22.04~jammy]
docker-ce/jammy 5:29.10.2-1~ubuntu.22.04~jammy arm64 [upgradable from: 5:29.10.1-1~ubuntu.22.04~jammy]
libssl3/jammy-updates,jammy-security 3.0.2-0ubuntu1.30 arm64 [upgradable from: 3.0.2-0ubuntu1.29]
python3-pil/jammy-infra-security 9.0.1-1ubuntu0.3+esm5 arm64 [upgradable from: 9.0.1-1ubuntu0.3+esm4]
ngrok/bookworm 3.39.16 arm64 [upgradable from: 3.39.13]
tmux/jammy-updates 3.2a-4ubuntu0.4 arm64 [upgradable from: 3.2a-4ubuntu0.3]
"""


def test_parse_upgradable_splits_security_from_the_rest() -> None:
    security, other = parse_upgradable(UPGRADABLE)
    assert security == ["libssl3", "python3-pil"]
    assert other == ["containerd.io", "docker-ce", "ngrok", "tmux"]


def test_updates_lines() -> None:
    assert updates_lines(*parse_upgradable(UPGRADABLE)) == [
        "🔹 2 security update(s) for the daily unattended-upgrades: `libssl3`, `python3-pil`",
        (
            "📦 4 update(s) waiting for `sudo apt upgrade` (Docker's update restarts every container): "
            "`containerd.io`, `docker-ce`, `ngrok`, `tmux`"
        ),
    ]
    assert updates_lines([], []) == ["✅ No security updates pending", "✅ No updates waiting for `sudo apt upgrade`"]


def test_manual_updates_line_lists_a_dozen_names_at_most() -> None:
    line = manual_updates_line([f"lib{number}" for number in range(15)])
    assert line.startswith("📦 15 update(s) waiting for `sudo apt upgrade`: `lib0`")
    assert line.endswith("`lib11` and 3 more")
    assert "Docker" not in line


# --- /status: healthchecks.io -----------------------------------------------------------------------------------------


def test_check_from_the_api() -> None:
    check = Check.from_api({"name": "AluBot", "status": "up", "last_ping": "2026-12-20T10:00:00+00:00"})
    assert check == Check("AluBot", "up", 1797760800)
    assert check.line == "🟢 AluBot: up, last ping <t:1797760800:R>"
    assert Check.from_api({"name": "Backup", "status": "new", "last_ping": None}).line == "⚪ Backup: new, never pinged"


def status(*args: object) -> tuple[str, discord.Colour | int | None]:
    """Build /status (a view needs a running event loop) and get its texts and colour."""

    async def build() -> tuple[str, discord.Colour | int | None]:  # ruff: ignore[unused-async]
        view = status_view(*args)  # ty: ignore[invalid-argument-type]
        texts = "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))
        container = next(item for item in view.children if isinstance(item, discord.ui.Container))
        return texts, container.accent_colour

    return asyncio.run(build())


UP = {"alubot": BotState("active", "running, healthy", since=1)}


def test_status_without_an_api_key_has_no_healthchecks_section() -> None:
    texts, colour = status(UP, 100)
    assert "healthchecks.io" not in texts
    assert colour == discord.Colour.green()


def test_status_shows_the_checks_and_turns_red_when_one_is_down() -> None:
    texts, colour = status(UP, 100, [Check("AluBot", "up", 90), Check("IreBot", "down", 10)])
    assert "### 💓 healthchecks.io\n🟢 AluBot: up" in texts
    assert "🔴 IreBot: down" in texts
    assert colour == discord.Colour.red()


def test_status_says_when_healthchecks_io_is_unreachable() -> None:
    texts, colour = status(UP, 100, "❔ Couldn't reach healthchecks.io")
    assert "❔ Couldn't reach healthchecks.io" in texts
    assert colour == discord.Colour.green()  # unknown isn't down


# --- /db --------------------------------------------------------------------------------------------------------------


def test_slow_query_lines() -> None:
    assert slow_query_lines([]) == ["⏱️ Over a minute: no query or transaction"]
    lines = slow_query_lines([["alubot", "idle in transaction", "185", "select `x` from y"]])
    assert lines[1] == "- alubot idle in transaction for 3 min: `select 'x' from y`"


def test_vacuum_lines() -> None:
    assert vacuum_lines([]) == ["🧹 Vacuum backlog: none"]
    lines = vacuum_lines([["alubot.reminders", "12345", "40000", ""], ["irenesbot.tokens", "1500", "10", "1797760800"]])
    assert lines[1:] == [
        "- `alubot.reminders` 12,345 dead rows to 40,000 live, never vacuumed",
        "- `irenesbot.tokens` 1,500 dead rows to 10 live, vacuumed <t:1797760800:R>",
    ]


# --- the nightly cleanup ----------------------------------------------------------------------------------------------


def test_prune_only_touches_one_bots_old_images() -> None:
    command = prune_command("AluBot")
    assert command[:3] == ("docker", "image", "prune")
    assert "--filter=label=org.opencontainers.image.source=https://github.com/Aluerie/AluBot" in command
    assert "--filter=until=24h" in command
    assert not any("volume" in part for part in command)


def test_reclaimed() -> None:
    assert reclaimed("Deleted Images:\nuntagged: x\n\nTotal reclaimed space: 1.2GB\n") == "1.2GB"
    assert reclaimed("Total reclaimed space: 0B") == "0B"
    assert reclaimed("") == "?"


class FakeDocker:
    """Answers the VPN rebuild's commands like Docker's containerd image store would.

    Images by tag, and an image whose last tag moves is gone; and whether ``awg0`` comes up.
    """

    def __init__(self, *, comes_up: bool) -> None:
        self.tags = {cleanup.VPN_IMAGE: "sha256:old", cleanup.VPN_PREVIOUS_IMAGE: "sha256:older"}
        self.comes_up = comes_up
        self.running = "sha256:old"

    def find(self, image: str) -> str | None:
        """An image's ID, by tag or by ID, or ``None`` when it's gone."""
        return self.tags.get(image) or (image if image in self.tags.values() else None)

    # the same signature as `shell.run`
    async def run(self, *args: str, timeout: float = 60.0) -> tuple[int, str]:  # ruff: ignore[async-function-with-timeout]
        del timeout
        match args:
            case ("docker", "image", "inspect", _, image) | ("docker", "image", "rm", image):
                found = self.find(image)
                return (0, found) if found else (1, f"No such image: {image}")
            case ("docker", "compose", "--file", _, "build", *_):
                self.tags[cleanup.VPN_IMAGE] = "sha256:new"
            case ("docker", "compose", "--file", _, "up", *_):
                self.running = self.tags[cleanup.VPN_IMAGE]
            case ("docker", "exec", *_):
                up = self.comes_up or self.running == "sha256:old"
                return (0, "41002\n") if up else (1, "Unable to access interface: No such device")
            case ("docker", "tag", image, tag):
                found = self.find(image)
                if found is None:
                    return 1, f"No such image: {image}"
                self.tags[tag] = found
        return 0, ""

    async def run_checked(self, *args: str, timeout: float = 60.0) -> str:  # ruff: ignore[async-function-with-timeout]
        returncode, output = await self.run(*args, timeout=timeout)
        assert returncode == 0
        return output


def rebuild(monkeypatch: pytest.MonkeyPatch, docker: FakeDocker) -> str:
    """Run the VPN rebuild against a fake Docker, without the wait for the new container."""
    monkeypatch.setattr(cleanup.shell, "run", docker.run)
    monkeypatch.setattr(cleanup.shell, "run_checked", docker.run_checked)
    monkeypatch.setattr(cleanup, "VPN_START_SECONDS", 0)
    return asyncio.run(cleanup.rebuild_vpn())


def test_vpn_rebuild_keeps_the_old_image_as_previous(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = FakeDocker(comes_up=True)
    assert rebuild(monkeypatch, docker) == "rebuilt and recreated"
    assert docker.tags == {cleanup.VPN_IMAGE: "sha256:new", cleanup.VPN_PREVIOUS_IMAGE: "sha256:old"}
    assert docker.running == "sha256:new"


def test_vpn_rebuild_goes_back_to_the_old_image_when_the_vpn_doesnt_come_up(monkeypatch: pytest.MonkeyPatch) -> None:
    docker = FakeDocker(comes_up=False)
    with pytest.raises(RuntimeError, match=r"back on the old image \(up: True\)"):
        rebuild(monkeypatch, docker)
    assert docker.tags[cleanup.VPN_IMAGE] == "sha256:old"
    assert docker.running == "sha256:old"


def texts_and_colour(view: discord.ui.LayoutView) -> tuple[list[str], discord.Colour | int | None]:
    """A container view's text blocks, in order, and its colour."""
    texts = [item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    container = next(item for item in view.children if isinstance(item, discord.ui.Container))
    return texts, container.accent_colour


DATABASE = ["19.0 (Ubuntu 19.0-2.pgdg22.04+1)", "12 MB", "1797760800"]
TABLES = [["alubot.emote_usage_logger", "1840 kB", "11520"]]


def test_db_puts_the_checks_before_the_tables() -> None:
    async def build() -> tuple[list[str], discord.Colour | int | None]:  # ruff: ignore[unused-async]
        stats = DatabaseStats(DATABASE, ["8", "1", "100", "alubot 2, irebot 2"], TABLES, [], [])
        return texts_and_colour(db_view(stats, "💾 Last backup: 1.2 MB", 100))

    texts, colour = asyncio.run(build())
    assert texts[0] == "## 🐘 `alubot`\n12 MB · PostgreSQL 19.0 · up since <t:1797760800:R>"
    assert texts[1].startswith("🔌 Connections: 8 of 100, 1 active\n-# alubot 2, irebot 2\n⏱️")
    assert texts[2] == "### 📦 Biggest tables\n- `alubot.emote_usage_logger` 1840 kB, 11,520 rows"
    assert texts[3] == "-# Checked <t:100:R>"
    assert colour == discord.Colour.green()


def test_db_turns_orange_near_max_connections() -> None:
    async def build() -> discord.Colour | int | None:  # ruff: ignore[unused-async]
        stats = DatabaseStats(DATABASE, ["85", "1", "100", "alubot 85"], TABLES, [], [])
        return texts_and_colour(db_view(stats, "💾 Last backup: 1.2 MB", 100))[1]

    assert asyncio.run(build()) == discord.Colour.orange()


def test_health_colour() -> None:
    assert health_colour(["✅ fine", "❔ couldn't tell"]) == discord.Colour.green()
    assert health_colour(["✅ fine", "-# ⚠️ 2 commit(s) behind GitHub"]) == discord.Colour.orange()
    assert health_colour(["⚠️ needs a reboot", "❌ ngrok: no tunnel"]) == discord.Colour.red()


def test_report_turns_orange_after_a_crash() -> None:
    async def build(crashes: int) -> tuple[list[str], discord.Colour | int | None]:  # ruff: ignore[unused-async]
        summaries = {"alubot": UnitSummary(crashes=crashes, starts=1)}
        return texts_and_colour(report_view(summaries, ["🔁 VPS reboots: 0"], since=0, now=7 * 86400))

    texts, colour = asyncio.run(build(0))
    assert texts[0] == "## 📈 The last 7 days\n<t:0:d> – <t:604800:d>"
    assert texts[1] == "🦢 **alubot** 100% up · 1 start"
    assert colour == discord.Colour.green()
    assert asyncio.run(build(1))[1] == discord.Colour.orange()


DOCKERFILE = """FROM golang:1.27-alpine3.24 AS build
ARG AWG_GO_VERSION=v3.1.20260828
ARG AWG_TOOLS_VERSION=v3.1.20260812
"""
LS_REMOTE = """b5928efb\trefs/tags/v3.1.20260828
08fe3d33\trefs/tags/v3.1.20261116
08fe3d34\trefs/tags/v3.1.20261116^{}
1b86b2ae\trefs/tags/v3.1.9
2c3d4e5f\trefs/tags/nightly
"""


def test_vpn_versions() -> None:
    pinned = vpn.pinned_versions(DOCKERFILE)
    assert pinned == {"amneziawg-go": "v3.1.20260828", "amneziawg-tools": "v3.1.20260812"}
    assert vpn.newest_tag(LS_REMOTE) == "v3.1.20261116"
    assert vpn.newest_tag("") is None

    newest = {"amneziawg-go": "v3.1.20261116", "amneziawg-tools": "v3.1.20260812"}
    assert vpn.versions_line(pinned, newest) == (
        "⬆️ AmneziaWG update(s) for `~/amneziawg/Dockerfile`: `amneziawg-go` v3.1.20260828 → v3.1.20261116"
    )
    assert vpn.versions_line(pinned, {**newest, "amneziawg-go": "v3.1.20260828"}).startswith("✅ AmneziaWG: the newest")
    assert vpn.versions_line(pinned, {**newest, "amneziawg-go": None}).startswith("❔ AmneziaWG: GitHub didn't answer")
    assert vpn.versions_line({}, {}).startswith("❔")


def test_vpn_built_line() -> None:
    line = vpn.built_line("2026-12-20T11:33:19.508061421Z\n")
    assert line == "🛡️ VPN image built <t:1797766399:R>, rebuilt on the 1st of every month"
    assert vpn.built_line(None).startswith("❔")
