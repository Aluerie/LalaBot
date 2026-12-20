# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
"""`/backup` and `/db`: the daily dump of the bots' database to its post in the bot-feeds forum, and its health."""

from __future__ import annotations

import asyncio
import datetime as dt
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, override

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from settings import env

from .utils import cards, const, shell
from .utils.forum import get_thread
from .utils.logs import prefixed_logger
from .utils.postgres import psql
from .utils.systemd import is_systemd_service

if TYPE_CHECKING:
    from main import LalaBot


log = prefixed_logger("💾")

# A full dump is ~1.2 MB (November 2026); far below that means something went wrong, not that the data shrank.
MIN_DUMP_BYTES = 100_000
# The last line of every complete plain-text `pg_dump` output.
DUMP_COMPLETE_MARKER = b"-- PostgreSQL database dump complete"


def check_dump(path: Path) -> None:
    """Raise ``RuntimeError`` unless the dump at ``path`` looks complete.

    Guards against posting an empty or cut-off file as a "successful" backup when ``pg_dump`` exits with 0 anyway.
    """
    size = path.stat().st_size
    if size < MIN_DUMP_BYTES:
        msg = f"The dump is only {size} bytes, expected at least {MIN_DUMP_BYTES}."
        raise RuntimeError(msg)
    with path.open("rb") as file:
        file.seek(-1024, 2)  # the end of the file is enough, and `size` is known to be bigger than this
        if DUMP_COMPLETE_MARKER not in file.read():
            msg = f"The dump ({size} bytes) doesn't end with {DUMP_COMPLETE_MARKER.decode()!r}, so it's cut off."
            raise RuntimeError(msg)


DATABASE_QUERY = """
select current_setting('server_version'),
       pg_size_pretty(pg_database_size(current_database())),
       extract(epoch from pg_postmaster_start_time())::bigint
"""
TABLES_QUERY = """
select schemaname || '.' || relname, pg_size_pretty(pg_total_relation_size(relid)), n_live_tup
from pg_stat_user_tables
order by pg_total_relation_size(relid) desc
limit 5
"""
# The total is what matters: once it reaches `max_connections`, new ones get refused.
# Per client, by `application_name` (the bots' pools set it to the bot's name), or the user when it's empty.
CONNECTIONS_QUERY = """
with connections as (
    select coalesce(nullif(application_name, ''), usename, '?') as client, state
    from pg_stat_activity
    where datname = current_database()
),
clients as (
    select client, count(*) as count from connections group by client
)
select (select count(*) from connections),
       (select count(*) from connections where state = 'active'),
       current_setting('max_connections'),
       (select string_agg(client || ' ' || count, ', ' order by count desc, client) from clients)
"""
# Queries running for over a minute, and transactions left open for over a minute: the signs of a stuck handler or
# a pool connection that was never given back. An open transaction also holds its locks and keeps vacuum from
# cleaning up after it. Only clients' connections: autovacuum workers are "active" for long too, on purpose.
SLOW_QUERY = """
select coalesce(nullif(application_name, ''), usename, '?'),
       state,
       extract(epoch from now() - coalesce(xact_start, query_start))::bigint,
       left(regexp_replace(query, '\\s+', ' ', 'g'), 60)
from pg_stat_activity
where datname = current_database() and backend_type = 'client backend' and pid <> pg_backend_pid()
  and ((state = 'active' and now() - query_start > interval '1 minute')
    or (state like 'idle in transaction%' and now() - xact_start > interval '1 minute'))
order by 3 desc
limit 3
"""
# Tables with more dead rows (left by updates and deletes) than autovacuum's default trigger (20% of the live rows):
# normal for a moment, but a table that stays here means autovacuum can't keep up or is blocked.
VACUUM_QUERY = """
select schemaname || '.' || relname, n_dead_tup, n_live_tup,
       coalesce(extract(epoch from greatest(last_vacuum, last_autovacuum))::bigint::text, '')
from pg_stat_user_tables
where n_dead_tup >= 1000 and n_dead_tup > 0.2 * n_live_tup
order by n_dead_tup desc
limit 3
"""


def slow_query_lines(rows: list[list[str]]) -> list[str]:
    """Lines of /db about long queries and open transactions (``SLOW_QUERY`` rows)."""
    if not rows:
        return ["⏱️ Over a minute: no query or transaction"]
    lines = ["⚠️ Over a minute:"]
    for client, state, seconds, query in rows:
        code = query.replace("`", "'")  # a backtick would end the inline code
        lines.append(f"- {client} {state} for {int(seconds) // 60} min: `{code}`")
    return lines


def vacuum_lines(rows: list[list[str]]) -> list[str]:
    """Lines of /db about tables waiting for a vacuum (``VACUUM_QUERY`` rows)."""
    if not rows:
        return ["🧹 Vacuum backlog: none"]
    lines = ["🧹 Vacuum backlog:"]
    for table, dead, live, vacuumed in rows:
        when = f"vacuumed <t:{vacuumed}:R>" if vacuumed else "never vacuumed"
        lines.append(f"- `{table}` {int(dead):,} dead rows to {int(live):,} live, {when}")
    return lines


async def ping_backup_healthcheck(*, failed: bool = False) -> None:
    """Ping the healthchecks.io check of the backups: after every successful backup, or with ``/fail`` after a failed one.

    healthchecks.io then alerts when the daily backup fails or doesn't happen at all.
    Only pings when running as a systemd service, so a backup made in dev doesn't count.
    """
    if not env.BACKUP_HEALTHCHECK_URL or not is_systemd_service():
        return
    url = f"{env.BACKUP_HEALTHCHECK_URL}/fail" if failed else env.BACKUP_HEALTHCHECK_URL
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session,
            session.get(url) as response,
        ):
            response.raise_for_status()
    except TimeoutError, aiohttp.ClientError:
        log.opt(exception=True).warning("Failed to ping the backup healthcheck")


class Backup(commands.Cog):
    """Backs up the VPS PostgreSQL database to its post in the bot-feeds forum every day.

    The daily task only runs as a systemd service, so a run in dev doesn't post backups too.
    """

    def __init__(self, bot: LalaBot) -> None:
        self.bot: LalaBot = bot

    @override
    def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        return interaction.user.id == const.OWNER_ID

    @override
    async def cog_load(self) -> None:
        if not is_systemd_service():
            log.info("Not running as a systemd service, so not backing up the database daily.")
            return
        if not env.BACKUP_HEALTHCHECK_URL:
            log.warning("BACKUP_HEALTHCHECK_URL is not set in .env, so nothing notices missing backups.")
        self.daily_backup.start()

    @override
    async def cog_unload(self) -> None:
        self.daily_backup.cancel()

    async def get_backup_thread(self) -> discord.Thread:
        """Get the backups post of the bot-feeds forum."""
        return await get_thread(self.bot, const.DATABASE_BACKUP_THREAD_ID)

    async def send_backup(self) -> None:
        """Dump the database with ``pg_dump``, send the dump to the backups post and ping the backup healthcheck."""
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f"{const.DATABASE_NAME}.sql"
            await shell.run_checked("pg_dump", "-f", str(path), const.DATABASE_NAME, timeout=300)
            check_dump(path)
            size = path.stat().st_size / 1024**2
            thread = await self.get_backup_thread()
            await thread.send(file=discord.File(path))
        log.info("Backed up {}: {:.1f} MB in {:.0f} s", const.DATABASE_NAME, size, time.monotonic() - started)
        await ping_backup_healthcheck()

    @tasks.loop(time=dt.time(hour=18, minute=5, tzinfo=dt.UTC))
    async def daily_backup(self) -> None:
        """Back up the database; a failure pings the error role in the backups post and fails the healthcheck."""
        # An exception would stop the loop for good, so report it and wait for tomorrow instead.
        try:
            await self.send_backup()
        except Exception:
            log.exception("Daily database backup failed")
            await ping_backup_healthcheck(failed=True)
            try:
                thread = await self.get_backup_thread()
                await thread.send(f"<@&{const.ERROR_PING_ROLE_ID}> ❌ Daily database backup failed, see `/journal lalabot`.")
            except Exception:
                log.exception("Failed to report the failed database backup")

    @daily_backup.before_loop
    async def before_daily_backup(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def backup(self, interaction: discord.Interaction[LalaBot]) -> None:
        """💾 Back up the database to the bot-feeds forum right now."""
        await interaction.response.defer()
        try:
            await self.send_backup()
        except Exception as error:
            log.exception("Database backup failed")
            await interaction.followup.send(f"❌ Backup failed: {error}"[:2000])
            return
        await interaction.followup.send(f"✅ Sent the backup to <#{const.DATABASE_BACKUP_THREAD_ID}>.")

    async def last_backup_line(self) -> str:
        """Describe the newest backup in the backups post: its size, age and a link to it."""
        thread = await self.get_backup_thread()
        async for message in thread.history(limit=20):
            if message.attachments:
                size = message.attachments[0].size / 1024**2
                when = f"<t:{int(message.created_at.timestamp())}:R>"
                return f"💾 Last backup: {size:.1f} MB, {when} · [open]({message.jump_url})"
        return f"⚠️ No backup among the last 20 messages of <#{const.DATABASE_BACKUP_THREAD_ID}>"

    @app_commands.command()
    @app_commands.default_permissions(manage_guild=True)
    async def db(self, interaction: discord.Interaction[LalaBot]) -> None:
        """🐘 Show the database's health: size, tables, connections, slow queries, vacuum, the last backup."""
        await interaction.response.defer()
        try:
            database, tables, connections, slow, vacuum = await asyncio.gather(
                psql(DATABASE_QUERY), psql(TABLES_QUERY), psql(CONNECTIONS_QUERY), psql(SLOW_QUERY), psql(VACUUM_QUERY)
            )
        except shell.SHELL_ERRORS as error:
            await interaction.followup.send(f"❌ Couldn't query the database: {error}"[:2000])
            return
        stats = DatabaseStats(database[0], connections[0], tables, slow, vacuum)
        await interaction.followup.send(view=db_view(stats, await self.last_backup_line(), int(time.time())))


@dataclass
class DatabaseStats:
    """The rows of /db's queries."""

    database: list[str]  # the one `DATABASE_QUERY` row
    connections: list[str]  # the one `CONNECTIONS_QUERY` row
    tables: list[list[str]]
    slow: list[list[str]]
    vacuum: list[list[str]]


def db_view(stats: DatabaseStats, backup_line: str, now: int) -> discord.ui.LayoutView:
    """Build /db: the header, the health checks (they set the colour), then the biggest tables."""
    version, size, started = stats.database
    total, active, maximum, per_client = stats.connections
    tables, slow, vacuum = stats.tables, stats.slow, stats.vacuum
    # Warn at 80%: each bot's pool holds its connections open, so the count only grows with new bots or pools.
    connections_mark = "⚠️" if int(total) * 100 >= int(maximum) * 80 else "🔌"
    # `server_version` is like "19.0 (Ubuntu 19.0-2.pgdg22.04+1)"
    header = f"## 🐘 `{const.DATABASE_NAME}`\n{size} · PostgreSQL {version.split()[0]} · up since <t:{started}:R>"
    checks = [
        f"{connections_mark} Connections: {total} of {maximum}, {active} active",
        f"-# {per_client}",
        *slow_query_lines(slow),
        *vacuum_lines(vacuum),
        backup_line,
    ]
    biggest = [
        "### 📦 Biggest tables",
        *(f"- `{name}` {table_size}, {int(rows):,} rows" for name, table_size, rows in tables),
    ]
    return cards.card([header, checks, biggest], colour=cards.health_colour(checks), footer=f"Checked <t:{now}:R>")


async def setup(bot: LalaBot) -> None:
    """Load LalaBot extension. Framework of discord.py."""
    await bot.add_cog(Backup(bot))
