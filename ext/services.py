# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""The owner-only commands for the bots and the VPS: start, stop, restart, status, journals, versions, reboot.

Also the buttons under the crash alerts and /status (`AlertButton`).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self, override

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from settings import env

from .utils import apt, bots, cards, const, shell, vpn
from .utils.alerts import ALERTS_WEBHOOK_URL_FILE
from .utils.healthchecks import Check, fetch_checks
from .utils.logs import prefixed_logger
from .utils.systemd import monotonic_to_unix, show_services

if TYPE_CHECKING:
    import re

    from main import LalaBot


log = prefixed_logger("🔧")

STATE_EMOJIS = {
    "active": "🟢",
    "reloading": "🟡",
    "activating": "🟡",
    "deactivating": "🟡",
    "inactive": "⚫",
    "failed": "🔴",
}


def service_choices(*, exclude: tuple[str, ...] = ()) -> list[app_commands.Choice[str]]:
    """Build the choices of a ``service`` option: every service with its emoji, minus the excluded ones."""
    return [
        app_commands.Choice(name=f"{service.emoji} {name}", value=name)
        for name, service in const.SERVICES.items()
        if name not in exclude
    ]


def label(name: str) -> str:
    """Format a service name for a Discord message, with its emoji."""
    service = const.SERVICES.get(name)
    return f"{service.emoji} **{name}**" if service else f"**{name}**"


def codeblock(text: str, limit: int = 1800) -> str:
    """Wrap the tail of ``text`` (where commands put their errors) into a Discord code block."""
    return f"```\n{text.strip()[-limit:]}\n```"


REBOOT_REQUIRED_FILE = Path("/var/run/reboot-required")
# The timer's service that runs the VPS's own checks (disk, memory, recoveries, updates); see scripts/.
MONITORING_SERVICE = "vps-resources"
# Same thresholds as scripts/check_resources.sh, which alerts on them.
DISK_MAX_USED_PERCENT = 90
MEMORY_MIN_AVAILABLE_PERCENT = 10


def gigabytes(size: float) -> str:
    """Format a size in bytes as gigabytes with one decimal."""
    return f"{size / 1024**3:.1f} GB"


async def output_of(*args: str) -> str | None:
    """Run a program and get its output, or ``None`` when it's missing or fails."""
    try:
        returncode, output = await shell.run(*args)
    except OSError, TimeoutError:
        return None
    return output if returncode == 0 else None


def resource_lines() -> list[str]:
    """Lines of /vps about uptime, load, memory and disk, read from ``/proc`` and the file system."""
    boot = round(time.time() - float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0]))
    load = os.getloadavg()
    cpus = os.cpu_count() or 1
    meminfo = {
        key: int(value.split()[0]) * 1024
        for key, value in (line.split(":", 1) for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines())
    }
    total, available = meminfo["MemTotal"], meminfo["MemAvailable"]
    memory_percent = available * 100 // total
    disk = shutil.disk_usage("/")
    disk_percent = disk.used * 100 // disk.total

    # ✅ when fine, ⚠️ when it needs a look
    load_mark = "✅" if load[1] < cpus else "⚠️"
    memory_mark = "✅" if memory_percent > MEMORY_MIN_AVAILABLE_PERCENT else "⚠️"
    disk_mark = "✅" if disk_percent < DISK_MAX_USED_PERCENT else "⚠️"
    memory = f"{gigabytes(available)} of {gigabytes(total)} available ({memory_percent}%)"
    disk_used = f"{gigabytes(disk.used)} of {gigabytes(disk.total)} used ({disk_percent}%), {gigabytes(disk.free)} free"
    return [
        f"⏱️ Up since <t:{boot}:f> (<t:{boot}:R>)",
        f"{load_mark} Load {load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f} on {cpus} cores",
        f"{memory_mark} Memory: {memory}",
        f"{disk_mark} Disk: {disk_used}",
    ]


def reboot_line() -> str:
    """Line of /vps about whether installed updates wait for a reboot, and since when."""
    if not REBOOT_REQUIRED_FILE.exists():
        return "✅ No reboot needed"
    since = round(REBOOT_REQUIRED_FILE.stat().st_mtime)
    return f"⚠️ Needs a reboot for installed updates since <t:{since}:R>"


def json_lines(output: str | None) -> list[dict[str, Any]]:
    """Parse the output of a ``--format '{{json .}}'`` Docker command: one JSON object per line."""
    return [json.loads(line) for line in (output or "").splitlines() if line.startswith("{")]


def usage_lines(stats: str | None, unit_memory: dict[str, str]) -> list[str]:
    """Lines of /vps with each bot's memory and CPU, to tell which one is eating the VPS.

    ``stats`` is ``docker stats --no-stream --format '{{json .}}'`` output (``None`` when it failed),
    ``unit_memory`` the systemd services' ``MemoryCurrent`` in bytes. systemd keeps only a service's total CPU time,
    not its current use, so a service shows its memory only. A container's CPU is in percent of one core.
    """
    containers = {data.get("Name"): data for data in json_lines(stats)}
    lines = ["### 🧮 Per bot" if stats is not None else "### 🧮 Per bot (`docker stats` failed)"]
    for name, service in const.SERVICES.items():
        if (data := containers.get(name)) is not None:
            memory = str(data.get("MemUsage", "?")).partition(" / ")[0]
            lines.append(f"- {service.emoji} {name}: {memory} RAM, {data.get('CPUPerc', '?')} CPU")
        elif (memory := unit_memory.get(name, "")).isdigit():
            lines.append(f"- {service.emoji} {name}: {int(memory) / 1024**2:.1f}MiB RAM")
        else:
            lines.append(f"- {service.emoji} {name}: not running")
    return lines


def docker_disk_line(system_df: str | None) -> str:
    """Line of /vps about the disk space of Docker's images: the bots' old ones pile up until the daily cleanup."""
    if system_df is None:
        return "❔ Docker images: `docker system df` failed"
    images = next((data for data in json_lines(system_df) if data.get("Type") == "Images"), {})
    return f"🐳 Docker images: {images.get('Size', '?')}, of which {images.get('Reclaimable', '?')} unused"


# The ngrok agent's local API. ngrok (the host's ngrok.service) forwards IreBot's public URL to its port 4343.
NGROK_API_URL = "http://127.0.0.1:4040/api/tunnels"


def tunnel_line(tunnels: dict[str, Any] | None) -> str:
    """Line of /vps about the ngrok tunnel, from its agent's ``/api/tunnels`` (``None`` when it didn't answer)."""
    if tunnels is None:
        return "❌ ngrok: its agent doesn't answer, so IreBot's public URL is down"
    public = [tunnel for tunnel in tunnels.get("tunnels", []) if str(tunnel.get("public_url", "")).startswith("https://")]
    if not public:
        return "❌ ngrok: no tunnel, so IreBot's public URL is down"
    return "✅ ngrok: " + ", ".join(
        f"<{tunnel['public_url']}> → `{(tunnel.get('config') or {}).get('addr', '?')}`" for tunnel in public
    )


async def fetch_tunnels() -> dict[str, Any] | None:
    """Ask the ngrok agent for its tunnels; ``None`` when it doesn't answer."""
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session,
            session.get(NGROK_API_URL, raise_for_status=True) as response,
        ):
            return await response.json()
    except TimeoutError, aiohttp.ClientError:
        return None


async def vps_sections() -> list[list[str]]:  # ruff: ignore[too-many-locals]
    """Collect /vps's sections: uptime, load, memory, disk; each bot's use and Docker's disk; then the system's
    updates, reboot, failed units, databases, ngrok, the VPN and monitoring.
    """
    server = ["## 🖥️ VPS", *resource_lines()]

    units = [name for name, service in const.SERVICES.items() if service.kind == "unit"]
    try:
        services = await show_services(
            [MONITORING_SERVICE, *units], ["Result", "ExecMainExitTimestampMonotonic", "MemoryCurrent"]
        )
    except shell.SHELL_ERRORS:
        services = {}
    # a task of its own: `asyncio.gather` keeps the types of at most six
    vpn_task = asyncio.create_task(vpn.vpn_lines())
    upgradable, failed_units, clusters, stats, system_df, tunnels = await asyncio.gather(
        output_of("apt", "list", "--upgradable"),
        output_of("systemctl", "--failed", "--plain", "--no-legend"),
        output_of("pg_lsclusters", "--no-header"),
        # every running container (naming a missing one would fail them all), then only the bots are picked
        output_of("docker", "stats", "--no-stream", "--format={{json .}}"),
        output_of("docker", "system", "df", "--format={{json .}}"),
        fetch_tunnels(),
    )

    per_bot = usage_lines(stats, {name: services.get(name, {}).get("MemoryCurrent", "") for name in units})
    per_bot.append(docker_disk_line(system_df))

    lines = ["### 🛠️ System"]

    if upgradable is None:
        lines.append("❔ Updates: `apt list` failed")
    else:
        lines.extend(apt.updates_lines(*apt.parse_upgradable(upgradable)))
    lines.append(reboot_line())

    if failed_units is None:
        lines.append("❔ Failed units: `systemctl --failed` failed")
    else:
        failed = [line.split()[0] for line in failed_units.splitlines() if line.strip()]
        lines.append(f"❌ Failed units: {', '.join(failed)}" if failed else "✅ No failed systemd units")

    # `pg_lsclusters` lines: version, cluster, port, status, owner, data directory, log file.
    for cluster in (clusters or "").splitlines():
        version, name, port, status, *_ = cluster.split()
        # Stopped clusters are usually old ones kept around on purpose, so they aren't a problem.
        emoji = "🐘" if status.startswith("online") else "⚫"
        lines.append(f"{emoji} PostgreSQL {version} `{name}` on port {port}: {status}")

    lines.append(tunnel_line(tunnels))
    lines.extend(await vpn_task)

    props = services.get(MONITORING_SERVICE, {})
    result = props.get("Result", "?")
    ran = monotonic_to_unix(props.get("ExecMainExitTimestampMonotonic", ""))
    when = f", last run <t:{ran}:R>" if ran else ""
    lines.append(f"{'✅' if result == 'success' else '❌'} Monitoring checks: {result}{when}")
    return [server, per_bot, lines]


def format_journal_entry(line: str, *, with_date: bool = False) -> str:
    """Turn one line of ``journalctl --output=json`` into a short ``HH:MM:SS message`` line (time in UTC).

    With ``with_date``, the line starts with the day too: ``DD/MM HH:MM:SS message``.
    """
    entry = json.loads(line)
    timestamp = dt.datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000, tz=dt.UTC)
    message = entry.get("MESSAGE")
    if isinstance(message, list):  # journald stores messages that aren't valid UTF-8 as a list of bytes
        message = bytes(message).decode(errors="replace")
    time_format = "%d/%m %H:%M:%S" if with_date else "%H:%M:%S"
    return f"{timestamp:{time_format}} {message or ''}"


def fit_newest(entries: list[str], budget: int = 1850) -> list[str]:
    """Take the newest lines (the end of ``entries``) that fit into ``budget`` characters together, in order.

    When even the newest line alone is too long, its start is taken.
    """
    shown: list[str] = []
    for entry in reversed(entries):
        if len(entry) + 1 > budget:
            if not shown:
                shown.append(entry[:budget])
            break
        shown.append(entry)
        budget -= len(entry) + 1
    shown.reverse()
    return shown


def journal_message(header: str, lines: list[str]) -> str:
    """A message with a header and journal lines in a code block."""
    body = "\n".join(lines).replace("```", "`\N{ZERO WIDTH SPACE}``") or "(empty)"
    # `py` highlighting mostly helps with tracebacks, which are what one usually looks for in there.
    return f"{header}\n```py\n{body}\n```"


def format_version_line(
    name: str,
    *,
    commit: str | None,
    behind: str | None,
    dirty: bool = False,
    started: int | None = None,
) -> str:
    """One line of /versions: the commit a bot runs, and whether that's what GitHub and the bot have.

    ``commit`` is ``git log -1 --format=%h%x00%ct%x00%s`` output, ``behind`` the count of commits on GitHub's ``main``
    missing from it (``None`` when GitHub couldn't be reached), ``dirty`` whether the checkout has local changes,
    ``started`` when the bot last started (only for a checkout: an image's commit is the one it runs).
    """
    if commit is None:
        return f"❔ {label(name)}: couldn't read its git checkout"
    short_hash, committed, subject = commit.strip().split("\0", 2)
    notes: list[str] = []
    if behind is None:
        notes.append("❔ couldn't reach GitHub")
    elif int(behind):
        notes.append(f"⚠️ {behind} commit(s) behind GitHub")
    if dirty:
        notes.append("✏️ has local changes")
    if started is not None and started < int(committed):
        notes.append("⚠️ started before this commit, so it runs an older version")
    mark = "✅" if not notes else "⚠️" if any(note.startswith("⚠️") for note in notes) else "❔"
    line = f"{mark} {label(name)} `{short_hash}` {subject[:70]} (<t:{committed}:R>)"
    if notes:
        line += "\n-# " + " · ".join(notes)
    return line


# Written right before /reboot reboots the VPS, so LalaBot knows after the boot where to say that it's back.
REBOOT_MARKER = const.STATE_DIR / "reboot.json"


def write_reboot_marker(channel_id: int) -> None:
    """Remember the channel /reboot was used in and the time, for the "back up" message after the boot."""
    REBOOT_MARKER.parent.mkdir(parents=True, exist_ok=True)
    REBOOT_MARKER.write_text(json.dumps({"channel_id": channel_id, "time": time.time()}))


def pop_reboot_marker() -> tuple[int, float] | None:
    """Read and delete the marker of a /reboot: the channel ID and the time of the reboot, or ``None``."""
    try:
        data = json.loads(REBOOT_MARKER.read_text())
        return int(data["channel_id"]), float(data["time"])
    except FileNotFoundError:
        return None
    except ValueError, KeyError, TypeError:
        log.opt(exception=True).warning("Ignoring a broken reboot marker")
        return None
    finally:
        REBOOT_MARKER.unlink(missing_ok=True)


class ConfirmReboot(discord.ui.View):
    """Reboot / Cancel buttons under /reboot's question, for the owner only."""

    def __init__(self) -> None:
        super().__init__(timeout=60)
        self.message: discord.InteractionMessage | None = None

    @override
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        return interaction.user.id == const.OWNER_ID

    @override
    async def on_timeout(self) -> None:
        log.info("Not rebooting the VPS: no answer within a minute")
        if self.message is not None:
            await self.message.edit(content="⌛ Not rebooting: no answer within a minute.", view=None)

    @discord.ui.button(label="Reboot", emoji="🔁", style=discord.ButtonStyle.danger)
    async def reboot(self, interaction: discord.Interaction, _button: discord.ui.Button[ConfirmReboot]) -> None:
        """Reboot the VPS, leaving a marker so LalaBot says "back up" in this channel after the boot."""
        self.stop()
        log.info("Rebooting the VPS, as {} confirmed", interaction.user)
        await interaction.response.edit_message(content="🔁 Rebooting the VPS, back in a minute or two.", view=None)
        if interaction.channel_id is not None:
            write_reboot_marker(interaction.channel_id)
        # `systemctl reboot` only queues the reboot and returns; systemd then stops every service, LalaBot included.
        returncode, output = await shell.run("sudo", "systemctl", "reboot")
        if returncode != 0:
            log.warning("sudo systemctl reboot exited with code {}: {}", returncode, output.strip())
            pop_reboot_marker()
            await interaction.followup.send(
                f"❌ `sudo systemctl reboot` exited with code {returncode}.\n{codeblock(output)}"
            )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button[ConfirmReboot]) -> None:
        """Don't reboot, and drop the buttons."""
        self.stop()
        log.info("Not rebooting the VPS: cancelled")
        await interaction.response.edit_message(content="👌 Not rebooting.", view=None)


# How long to wait for a bot to start, restart or stop: AluBot may take up to 5 minutes to get ready
# (`TimeoutStartSec=300`, the containers' healthcheck `start-period`), and an interaction's reply can be edited
# for 15 minutes.
CONTROL_TIMEOUT = 600


async def run_control(request: Literal["restart", "stop", "start"], service: str) -> tuple[bool, str, str]:
    """Start, restart or stop a bot, and wait until it's ready or stopped.

    Returns whether it worked, how it ended (``exited with code 0 after 12 s.``) and the command's output.
    For a systemd service, ``sudo systemctl`` does the waiting: ``start``/``restart`` return once it's ready.
    For a container, ``docker start``/``restart`` return once the process runs, so this waits for the healthcheck too.
    Raises ``TimeoutError`` after ``CONTROL_TIMEOUT``; the start or stop carries on anyway.
    """
    started = time.monotonic()
    command = ("docker",) if bots.is_container(service) else ("sudo", "systemctl")
    returncode, output = await shell.run(*command, request, service, timeout=CONTROL_TIMEOUT)
    if returncode != 0 or request == "stop" or not bots.is_container(service):
        return returncode == 0, f"exited with code {returncode} after {round(time.monotonic() - started)} s.", output

    state = await bots.wait_until_up(service, CONTROL_TIMEOUT - (time.monotonic() - started))
    if state is None:
        raise TimeoutError
    took = round(time.monotonic() - started)
    if state.state == bots.UP:
        return True, f"is healthy after {took} s.", output
    return False, f"ended up {state.state} ({state.detail}) after {took} s.", output


def control_command(request: str, service: str) -> str:
    """How a start, restart or stop of a bot shows in the replies: the command it runs."""
    return f"`docker {request} {service}`" if bots.is_container(service) else f"`sudo systemctl {request} {service}`"


async def send_control(
    interaction: discord.Interaction,
    request: Literal["restart", "stop", "start"],
    service: str,
) -> None:
    """Start, restart or stop a bot, saying so right away, then edit the reply into how it went.

    Starting takes a bot a minute or more: the reply waits until it's ready.
    """
    command = control_command(request, service)
    # Discord renders the relative timestamp as "N seconds ago" and keeps it ticking, so the wait shows without edits.
    await interaction.response.send_message(f"{const.LOADING_EMOTE} {command}… started <t:{int(time.time())}:R>")
    try:
        ok, outcome, output = await run_control(request, service)
    except TimeoutError:
        # Killing `systemctl` or `docker` doesn't cancel the start or stop: systemd or Docker carries on with it.
        minutes = CONTROL_TIMEOUT // 60
        log.warning("{} {}: still going after {} min", request, service, minutes)
        await interaction.edit_original_response(content=f"⌛ {command} is still going after {minutes} min, see /status.")
        return
    if ok:
        log.info("{} {}: {}", request, service, outcome)
    else:
        log.warning("{} {}: {} {}", request, service, outcome, output.strip()[-500:])
    message = f"{'✅' if ok else '❌'} {command} {outcome}"
    if output.strip():
        message += f"\n{codeblock(output)}"
    await interaction.edit_original_response(content=message)


async def send_restart(interaction: discord.Interaction, service: str) -> None:
    """Restart a bot and reply with how it went; LalaBot itself only says bye, since it gets stopped."""
    if service == "lalabot":
        # The command below kills this very process, so there would be nobody left to send the result.
        log.info("Restarting LalaBot itself, bye")
        await interaction.response.send_message(f"🔄 Restarting {label(service)}, bye.")
        # Not awaited: systemd stops this process (and the child) on its way. `child_env`, like every other child.
        await asyncio.create_subprocess_exec("sudo", "systemctl", "restart", service, env=shell.child_env())
        return
    await send_control(interaction, "restart", service)


async def send_tail(interaction: discord.Interaction, service: str, lines: int) -> None:
    """Reply with the last ``lines`` lines of a bot's journal that fit into one message."""
    await interaction.response.defer()
    # No sudo needed: the `ubuntu` user is in the `adm` group, which may read the whole system journal.
    returncode, output = await shell.run(
        "journalctl", bots.journal_match(service), f"--lines={lines}", "--output=json", "--output-fields=MESSAGE"
    )
    if returncode != 0:
        await interaction.followup.send(f"❌ `journalctl` exited with code {returncode}.\n{codeblock(output)}")
        return
    shown = fit_newest([format_journal_entry(line) for line in output.splitlines() if line.startswith("{")])
    header = f"📓 Last {len(shown)} journal lines of {label(service)} (UTC):"
    await interaction.followup.send(journal_message(header, shown))


async def send_journal(interaction: discord.Interaction, service: str, lines: int) -> None:
    """Reply with the last ``lines`` lines of a service's journal as a file."""
    await interaction.response.defer()
    returncode, output = await shell.run("journalctl", bots.journal_match(service), f"--lines={lines}", "--no-pager")
    if returncode != 0:
        await interaction.followup.send(f"❌ `journalctl` exited with code {returncode}.\n{codeblock(output)}")
        return
    file = discord.File(io.BytesIO(output.encode()), filename=f"{service}-journal.log")
    await interaction.followup.send(file=file)


async def healthchecks_status() -> list[Check] | str | None:
    """healthchecks.io's checks for /status, the reason they couldn't be read, or ``None`` without an API key."""
    if not env.HEALTHCHECKS_API_KEY:
        return None
    try:
        return await fetch_checks(env.HEALTHCHECKS_API_KEY)
    except TimeoutError, aiohttp.ClientError:
        log.opt(exception=True).warning("Couldn't get the checks from healthchecks.io")
        return "❔ Couldn't reach healthchecks.io"


def status_line(name: str, state: bots.BotState) -> str:
    """Describe a bot for /status: its state, since when, and how often systemd or Docker auto-restarted it."""
    line = f"{STATE_EMOJIS.get(state.state, '❔')} {label(name)} {state.state} ({state.detail})"
    if state.since is not None:
        line += f" since <t:{state.since}:R>"
    if state.restarts:
        line += f", auto-restarted {state.restarts} times"
    return line


def status_view(
    services: dict[str, bots.BotState], now: int, checks: list[Check] | str | None = None
) -> discord.ui.LayoutView:
    """Build /status: a row per bot with a 🔄 Restart button next to it, green when all are up, red otherwise.

    The buttons are the crash alerts' `AlertButton`s, so they work the same way and keep working after restarts.
    ``checks`` adds healthchecks.io's view below: its checks, or why they couldn't be read (``None``: no API key).
    A check that's down makes it red too.
    """
    checks_down = isinstance(checks, list) and any(check.status == "down" for check in checks)
    all_up = all(state.state == bots.UP for state in services.values()) and not checks_down
    container = discord.ui.Container[discord.ui.LayoutView](
        accent_colour=discord.Colour.green() if all_up else discord.Colour.red()
    )
    container.add_item(discord.ui.TextDisplay("## 📊 Bots" + ("" if all_up else " · something is down")))
    for name, state in services.items():
        button = AlertButton("restart", name, label="Restart", emoji="🔄")
        # a `DynamicItem` works as an accessory, it's only typed for both view kinds instead of `LayoutView`
        container.add_item(discord.ui.Section(status_line(name, state), accessory=button))  # ty: ignore[invalid-argument-type]
    if checks is not None:
        container.add_item(discord.ui.Separator())
        lines = [check.line for check in checks] if isinstance(checks, list) else [checks]
        container.add_item(discord.ui.TextDisplay("### 💓 healthchecks.io\n" + "\n".join(lines or ["no checks"])))
    container.add_item(discord.ui.Separator())
    container.add_item(discord.ui.TextDisplay(f"-# Checked <t:{now}:R> · /vps for the server, /jobs for scheduled jobs"))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


class AlertButton(
    discord.ui.DynamicItem[discord.ui.Button[discord.ui.View]],
    template=r"alert:(?P<action>restart|tail|journal):(?P<service>[a-z0-9_-]+)",
):
    """🔄 Restart, 📓 Tail and 📁 Journal buttons under the crash alerts, and the 🔄 Restart buttons of /status.

    The systemd services' alerts come from a shell script (scripts/notify_failure.sh) through LalaBot's webhook,
    so no view of LalaBot's sent these buttons; the containers' alerts (`ext.containers`) use the same webhook.
    discord.py matches clicks by their custom ID against the template instead, which keeps old alerts' buttons
    working across restarts. Only works with a webhook LalaBot created itself (/alertwebhook): Discord sends
    the clicks to the webhook's application, and doesn't allow such buttons on webhooks of no application.
    """

    def __init__(self, action: str, service: str, *, label: str | None = None, emoji: str | None = None) -> None:
        button = discord.ui.Button[discord.ui.View](
            label=label or action, emoji=emoji, custom_id=f"alert:{action}:{service}"
        )
        super().__init__(button)
        self.action: str = action
        self.service: str = service

    @classmethod
    @override
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Item[Any],
        match: re.Match[str],
        /,
    ) -> Self:
        return cls(match["action"], match["service"])

    @override
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if interaction.user.id != const.OWNER_ID:
            await interaction.response.send_message(f"{const.HU_EMOTE} Not for you.", ephemeral=True)
            return False
        if self.service not in const.SERVICES:
            await interaction.response.send_message(f"❌ Unknown service `{self.service}`.", ephemeral=True)
            return False
        return True

    @override
    async def callback(self, interaction: discord.Interaction) -> None:
        match self.action:
            case "restart":
                await send_restart(interaction, self.service)
            case "tail":
                await send_tail(interaction, self.service, 30)
            case _:
                await send_journal(interaction, self.service, 5000)


def save_alerts_webhook_url(url: str) -> None:
    """Make ``url`` the alerts' webhook, keeping the previous URL next to it as ``*.old``."""
    ALERTS_WEBHOOK_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
    if ALERTS_WEBHOOK_URL_FILE.exists():
        ALERTS_WEBHOOK_URL_FILE.replace(ALERTS_WEBHOOK_URL_FILE.with_name(ALERTS_WEBHOOK_URL_FILE.name + ".old"))
    ALERTS_WEBHOOK_URL_FILE.write_text(url + "\n")
    ALERTS_WEBHOOK_URL_FILE.chmod(0o600)


def container_version_line(name: str, revision: str | None, comparison: dict[str, Any] | None) -> str:
    """One line of /versions for a container: the commit its image was built from, and whether ``main`` has newer.

    ``revision`` is the image's commit label (``""`` without one, ``None`` when Docker couldn't be asked),
    ``comparison`` GitHub's answer to ``compare/<revision>...main`` (``None`` when GitHub couldn't be reached).
    """
    if revision is None:
        return f"❔ {label(name)}: couldn't inspect its container"
    if not revision:
        return f"❔ {label(name)}: its image has no commit label"
    if comparison is None:
        return f"❔ {label(name)} `{revision[:7]}`\n-# ❔ couldn't reach GitHub"
    commit = comparison["base_commit"]["commit"]
    committed = int(dt.datetime.fromisoformat(commit["committer"]["date"]).timestamp())
    subject = commit["message"].partition("\n")[0]
    return format_version_line(name, commit=f"{revision[:7]}\0{committed}\0{subject}", behind=str(comparison["ahead_by"]))


async def compare_with_main(repo: str, revision: str) -> dict[str, Any] | None:
    """GitHub's comparison of ``revision`` with ``main`` of the public repository ``Aluerie/<repo>``, or ``None``.

    No token: 60 requests an hour, plenty for /versions.
    """
    url = f"https://api.github.com/repos/Aluerie/{repo}/compare/{revision}...main"
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session,
            # an error status raises `aiohttp.ClientResponseError`, a `ClientError`
            session.get(url, headers={"Accept": "application/vnd.github+json"}, raise_for_status=True) as response,
        ):
            return await response.json()
    except TimeoutError, aiohttp.ClientError:
        log.opt(exception=True).warning("Couldn't get {}", url)
        return None


async def version_line(name: str, service: const.Service, state: bots.BotState | None) -> str:
    """Build the /versions line of a bot.

    A container: from its image's commit label, compared with GitHub's ``main`` (its folder on the VPS has no
    checkout). A systemd service: from its git checkout, fetching GitHub's ``main`` first.
    """
    if service.kind == "container":
        revision = state.revision if state else None
        comparison = await compare_with_main(service.folder, revision) if revision else None
        return container_version_line(name, revision, comparison)
    folder = Path.home() / service.folder
    git = ("git", "-C", str(folder))
    fetched = await output_of(*git, "fetch", "--quiet", "origin", "main")
    commit, behind, status = await asyncio.gather(
        output_of(*git, "log", "-1", "--format=%h%x00%ct%x00%s"),
        output_of(*git, "rev-list", "--count", "HEAD..origin/main"),
        output_of(*git, "status", "--porcelain", "--untracked-files=no"),
    )
    return format_version_line(
        name,
        commit=commit,
        behind=behind.strip() if fetched is not None and behind is not None else None,
        dirty=bool(status and status.strip()),
        started=state.since if state else None,
    )


GREP_SINCE_CHOICES = [
    app_commands.Choice(name="last hour", value="1 hour ago"),
    app_commands.Choice(name="last 6 hours", value="6 hours ago"),
    app_commands.Choice(name="last day", value="1 day ago"),
    app_commands.Choice(name="last week", value="7 days ago"),
    app_commands.Choice(name="last 30 days", value="30 days ago"),
]
# The newest this many matches are fetched; the reply shows what fits and attaches all of them as a file.
GREP_MAX_MATCHES = 1000


class Services(commands.Cog):
    """Owner-only commands to manage the bots (systemd services, Docker containers) on the VPS, and to check its health."""

    def __init__(self, bot: LalaBot) -> None:
        self.bot: LalaBot = bot

    @override
    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(AlertButton)

    @override
    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(AlertButton)

    @override
    def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        return interaction.user.id == const.OWNER_ID

    # --- START / STOP / RESTART ---------------------------------------------------------------------------------------

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.choices(service=service_choices())
    async def restart(self, interaction: discord.Interaction[LalaBot], service: str) -> None:
        """🔄 Restart a bot.

        Parameters
        ----------
        service
            Bot to restart.
        """
        await send_restart(interaction, service)

    # LalaBot isn't among /start and /stop choices: it's already running if it gets the command,
    # and once stopped, nobody could start it back from Discord.

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.choices(service=service_choices(exclude=("lalabot",)))
    async def start(self, interaction: discord.Interaction[LalaBot], service: str) -> None:
        """▶️ Start a stopped bot.

        Parameters
        ----------
        service
            Bot to start.
        """
        await send_control(interaction, "start", service)

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.choices(service=service_choices(exclude=("lalabot",)))
    async def stop(self, interaction: discord.Interaction[LalaBot], service: str) -> None:
        """⏹️ Stop a bot; it stays down until /start.

        Parameters
        ----------
        service
            Bot to stop.
        """
        await send_control(interaction, "stop", service)

    # --- STATUS / JOURNAL / LOGS --------------------------------------------------------------------------------------

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def status(self, interaction: discord.Interaction[LalaBot]) -> None:
        """📊 Show whether each bot is running, since when, how often it auto-restarted, and healthchecks.io."""
        await interaction.response.defer()
        try:
            services, checks = await asyncio.gather(bots.bot_states(), healthchecks_status())
        except shell.SHELL_ERRORS as error:
            await interaction.followup.send(f"❌ {codeblock(str(error))}")
            return

        await interaction.followup.send(view=status_view(services, int(time.time()), checks))

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.choices(service=service_choices())
    async def tail(
        self,
        interaction: discord.Interaction[LalaBot],
        service: str,
        lines: app_commands.Range[int, 1, 200] = 30,
    ) -> None:
        """📓 Show the last lines of a bot's journal right in the chat.

        Parameters
        ----------
        service
            Bot to show the journal of.
        lines
            How many of the latest lines to show at most; older ones are cut to fit into one message.
        """
        await send_tail(interaction, service, lines)

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.choices(service=service_choices())
    async def journal(
        self,
        interaction: discord.Interaction[LalaBot],
        service: str,
        lines: app_commands.Range[int, 1, 20_000] = 5000,
    ) -> None:
        """📁 Get the last lines of a bot's journal as a file.

        Parameters
        ----------
        service
            Bot to get the journal of.
        lines
            How many of the latest lines to get.
        """
        await send_journal(interaction, service, lines)

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.choices(service=service_choices(), since=GREP_SINCE_CHOICES)
    async def grep(
        self,
        interaction: discord.Interaction[LalaBot],
        service: str,
        pattern: app_commands.Range[str, 1, 100],
        since: str = "1 day ago",
    ) -> None:
        """🔎 Search a bot's journal, e.g. for every Traceback of the last day.

        Parameters
        ----------
        service
            Bot to search the journal of.
        pattern
            Regular expression to look for; case-insensitive unless it has uppercase letters.
        since
            How far back to search.
        """
        await interaction.response.defer()
        returncode, output = await shell.run(
            "journalctl",
            bots.journal_match(service),
            f"--grep={pattern}",
            f"--since={since}",
            f"--lines={GREP_MAX_MATCHES}",
            "--output=json",
            "--output-fields=MESSAGE",
            "--no-pager",
        )
        entries = [format_journal_entry(line, with_date=True) for line in output.splitlines() if line.startswith("{")]
        if not entries:
            # journalctl exits with 1 both when nothing matches and for errors, e.g. an invalid pattern.
            if returncode in {0, 1} and not output.strip():
                await interaction.followup.send(f"🔎 No `{pattern}` in {label(service)}'s journal since {since}.")
            else:
                await interaction.followup.send(f"❌ `journalctl` exited with code {returncode}.\n{codeblock(output)}")
            return

        shown = fit_newest(entries)
        count = f"{len(entries)}+" if len(entries) == GREP_MAX_MATCHES else str(len(entries))
        header = f"🔎 {count} lines with `{pattern}` in {label(service)}'s journal since {since}"
        header += f", the newest {len(shown)} (UTC):" if len(shown) < len(entries) else " (UTC):"
        files: list[discord.File] = []
        if len(shown) < len(entries):
            files.append(discord.File(io.BytesIO("\n".join(entries).encode()), filename=f"{service}-grep.log"))
        await interaction.followup.send(journal_message(header, shown), files=files)

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def versions(self, interaction: discord.Interaction[LalaBot]) -> None:
        """🏷️ Show the commit each bot runs, and whether it's behind GitHub or not restarted since."""
        if sys.platform != "linux":
            await interaction.response.send_message("🛠️ Running in dev, there are no deployed bots to check.")
            return
        await interaction.response.defer()
        try:
            states = await bots.bot_states()
        except shell.SHELL_ERRORS:
            states = {}
        lines = await asyncio.gather(
            *(version_line(name, service, states.get(name)) for name, service in const.SERVICES.items())
        )
        view = cards.card(
            ["## 🏷️ Versions", lines], colour=cards.health_colour(lines), footer=f"Checked <t:{int(time.time())}:R>"
        )
        await interaction.followup.send(view=view)

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def alertwebhook(self, interaction: discord.Interaction[LalaBot]) -> None:
        """🪝 Create LalaBot's own webhook in this channel and make the VPS alerts post through it, with buttons."""
        if sys.platform != "linux":
            await interaction.response.send_message("🛠️ Running in dev, the VPS's alerts aren't here.", ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("❌ Use it in a text channel.", ephemeral=True)
            return
        try:
            webhook = await channel.create_webhook(name="VPS alerts", reason="Alerts with buttons, from /alertwebhook")
        except discord.Forbidden:
            await interaction.response.send_message("❌ I need the Manage Webhooks permission here.", ephemeral=True)
            return
        save_alerts_webhook_url(webhook.url)
        log.info("The VPS alerts now post through the webhook {} in #{}", webhook.name, channel.name)
        await interaction.response.send_message(
            f"🪝 The VPS alerts now post here through **{webhook.name}**, with buttons. "
            f"The previous URL is kept in `{ALERTS_WEBHOOK_URL_FILE}.old`; "
            "its webhook can be deleted in the channel's Integrations settings.",
            ephemeral=True,
        )

    # --- VPS ----------------------------------------------------------------------------------------------------------

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def vps(self, interaction: discord.Interaction[LalaBot]) -> None:
        """🖥️ Show the VPS's health: load, RAM, disk, bots' use, updates, databases, ngrok, VPN, monitoring."""
        if sys.platform != "linux":
            await interaction.response.send_message("🛠️ Running in dev, there's no VPS to check.")
            return
        await interaction.response.defer()
        sections = await vps_sections()
        colour = cards.health_colour(line for section in sections for line in section)
        view = cards.card(sections, colour=colour, footer=f"Checked <t:{int(time.time())}:R>")
        await interaction.followup.send(view=view)

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def reboot(self, interaction: discord.Interaction[LalaBot]) -> None:
        """🔁 Reboot the VPS, after a confirmation; every bot starts again on its own."""
        if sys.platform != "linux":
            await interaction.response.send_message("🛠️ Running in dev, there's no VPS to reboot.")
            return
        view = ConfirmReboot()
        await interaction.response.send_message(
            f"🔁 Reboot the VPS? Every bot goes down for a minute or two.\n{reboot_line()}", view=view
        )
        view.message = await interaction.original_response()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Say "back up" in the channel /reboot was used in, with how long the reboot took."""
        # `on_ready` also fires after reconnects, but the marker is gone after the first time.
        if (marker := pop_reboot_marker()) is None:
            return
        channel_id, rebooted_at = marker
        log.info("The VPS is back up, the reboot took {} s", round(time.time() - rebooted_at))
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if isinstance(channel, discord.abc.Messageable):
            await channel.send(
                f"✅ The VPS is back up, the reboot took {round(time.time() - rebooted_at)} s.\n{reboot_line()}"
            )


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Services(bot))
