# 📝 TODO

## 🐘 Remove the old PostgreSQL 15 and 16 clusters (after 2026-12-03)

On 2026-11-26 the database moved from PostgreSQL 15 to 19 (`pg_upgradecluster`).
The old clusters are kept stopped as a fallback for a week; once the bots and the daily backups look fine on 19:

1. ✅ Done on 2026-12-20: the 16 cluster was empty, and 15 was dumped to `~/pg15-final-2026-12-20.sql.gz` on the VPS
   (`pg_dumpall`, 208 KB), then both clusters were dropped.

2. ✅ Done on 2026-12-20: `postgresql-19` and `postgresql-client-19` were marked as manually installed (they were
   automatic, kept only by the `postgresql` metapackage), then the 15/16 packages and the metapackage were removed
   and purged. Without the metapackage a new major version no longer installs itself: install `postgresql-20` on purpose.

3. On the dev machine, uninstall the native PostgreSQL 17 (Windows service `postgresql-x64-17`): since 2026-11-27 the bots use
   the `dev-db` container (PostgreSQL 19, port 5433, `make db`). Check first that nothing else needs it.

## 🐳 Move PostgreSQL into Docker (maybe)

The bots run in Docker and use the host's PostgreSQL 19 through its mounted Unix socket (peer authentication).
Moving the database into a container too is optional.

* For: the version is pinned in `compose.yml` (`postgres:19`), so the same file gives an identical database in dev;
  major upgrades become "dump, change the tag, restore" instead of `pg_upgradecluster`; no more apt packages
  and extra clusters (like the 15/16 cleanup above).
* Against: it already works, and moving it is the riskiest step of the migration (the data has to move);
  the data lives in a Docker volume, so a wrong `docker compose down -v` or volume prune deletes it;
  LalaBot's `pg_dump`/`psql` would have to run through `docker exec`; one more thing that has to be up before the bots;
  minor releases come from re-pulling the image instead of unattended-upgrades.
* Decided on 2026-12-20: not now. Revisit at the PostgreSQL 20 upgrade (around autumn 2027): the data has to move
  then anyway, so dump 19 and restore it into a `postgres:20` container instead of running `pg_upgradecluster`.

## 🦭 Consider Podman Quadlet (far future, on an OS upgrade or a new VPS)

Quadlet turns a container into a plain systemd unit (`alubot.container` → `alubot.service`), so `systemctl`,
`journalctl -u`, `ExecStopPost` crash alerts with `$SERVICE_RESULT` and `Notify=true` (READY=1 and watchdog pings
from inside the container) would all work like before Docker. Revisit it when the VPS gets a new Ubuntu
(26.04+ for Podman 5.x; 22.04's Podman 3.4 has no Quadlet) or moves to another machine.

* For: one supervisor (systemd) for everything, LalaBot's `/systemctl`-style commands work unchanged;
  rootless containers; the images and Dockerfiles stay the same.
* Against: the compose files and the `docker events` crash watcher get thrown away; the AmneziaWG VPN runs in
  Docker, so either two container runtimes share the firewall rules or the VPN (the only way in) has to move too.

## 💾 Find a second place for the database backups (someday)

The daily backups only live in the Discord backups post, so losing that channel or Discord deleting attachments loses them all.
A second copy somewhere else would close that gap. Backblaze B2 refused the signup (even through a VPN), so it should be a
service I can actually register at, or one I already have: Oracle Object Storage in the VPS's account (20 GB free) is the
easiest, though it doesn't survive losing the Oracle account. The upload could be a gzipped `rclone copyto` after each
backup, keeping ~30 days.

## 🗜️ Gzip the database backups before they reach the upload limit (later)

The daily backup is a plain `.sql` dump: ~1.2 MB in November 2026, and Discord takes up to 20 MB per file from the bots.
Plain SQL compresses about 5×, so once a dump nears ~15 MB (`/db` shows the last backup's size), post it gzipped:

* Write `alubot.sql.gz` (`pg_dump ... | gzip`, or gzip the file in Python after `pg_dump`).
* `check_dump()` looks for the "dump complete" line at the end of the file: read it through `gzip.open` then.
* Restoring becomes `gunzip -c alubot.sql.gz | psql ...`: update [docs/database-commands.md](docs/database-commands.md).

## 📊 Scheduled jobs in the weekly report (maybe)

The bots now keep a history of their scheduled jobs' runs (`<schema>.scheduled_job_runs`, 90 days), and `/jobs` already
shows the last 24 hours. The weekly `/report` could add a line per bot: reminders sent, birthdays congratulated,
failures and given-up ones over the week, from `outcome` counts grouped by `kind`. Same `psql` approach as `/jobs`.

## 🎡 TASKS FOR ALL MY BOTS (ALUBOT IREBOT LALABOT DOTA2BOT SHARED)

* [ ] Docs: dev-docs folder maybe with some GitHub pages that explain how everything works (for 4 bots and shared utils)
* [ ] Review everything and file by file
