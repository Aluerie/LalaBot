# 📁 Every file, one by one

What each file in the repo is for and what's inside it. For how the pieces work together, read
[code.md](code.md) first; for the system around LalaBot (Docker, healthchecks.io, the alerts), read
[how-it-works.md](how-it-works.md).

Function names are given so you can jump to them; the docstrings in the code have the details.

## 🗂️ The tree

```text
LalaBot/
├── main.py                  the bot: startup, error replies, the list of extensions
├── settings.py              .env → `env`
├── ext/                     the extensions (one cog each)
│   ├── backup.py            daily database backup, /backup, /db
│   ├── cleanup.py           nightly: prune images, VPN rebuild (1st), monthly reboot (from the 15th)
│   ├── cmd.py               slash command auto-sync, @LalaBot sync
│   ├── containers.py        the container watcher: 💥 crash alerts, ✅ back up
│   ├── health.py            LalaBot's own healthchecks.io ping
│   ├── jobs.py              /jobs, and alerts about the bots' scheduled jobs
│   ├── presence.py          the 🟢🟡🔴 status light
│   ├── report.py            the weekly report, /report
│   ├── services.py          most commands: /restart, /status, /tail, /vps, /reboot...
│   └── utils/               helpers, mostly pure functions (see below)
├── scripts/                 shell checks run by systemd (work while LalaBot is down)
├── lalabot.service          LalaBot's systemd unit
├── vps-resources.service    runs the scripts in order…
├── vps-resources.timer      …every 5 minutes
├── tests/                   pytest
├── docs/                    these docs
├── state/                   what LalaBot keeps on the VPS (git-ignored, except its README)
├── assets/avatars/          the alert senders' avatars
├── dev-db/                  the dev PostgreSQL for all the bots
└── Makefile, pyproject.toml, uv.lock, .github/, .vscode/, ...
```

---

## 🚪 Entry point

**[main.py](../main.py)** (185 lines): the bot itself. [code.md](code.md#-starting-up-step-by-step) walks through it.

- `initial_extensions`: the extensions to load, in order. A new `ext/*.py` must be added here
  (`tests/test_main.py` checks it).
- `LalaBot(commands.Bot)`:
  - `setup_hook()`: `READY=1`, the watchdog, the #errors log sink in prod, load the extensions;
  - `on_ready()`: "✅ LalaBot is up" in #spam, once;
  - `on_interaction()` / `on_command()`: log who used what.
- `LalaTree.on_error()`: answers a failed slash command, only to whoever used it.
  - A refused one gets "Not for you".
  - One out of sync with Discord gets "run `@LalaBot sync`".
  - Anything else gets "Something broke" with the exception, and is logged at ERROR, which posts it to #errors.
- `describe_interaction()`: turns an interaction into a log line like `/restart service=alubot` or
  `component alert:tail:irebot`.
- `last_commit()`, `describe_last_commit()`: the running commit, for the log and the #spam post.
- `run_bot()`, and `asyncio.run(run_until_sigterm(run_bot()))` at the bottom.

**[settings.py](../settings.py)**: `env`, the values of `.env` (pydantic-settings). `DISCORD_TOKEN` is required;
`HEALTHCHECK_URL`, `BACKUP_HEALTHCHECK_URL`, `HEALTHCHECKS_API_KEY`, `WEBHOOK_SPAM` and `LOG_LEVEL` are optional.
Empty values count as unset.

---

## 🧩 Extensions: [ext/](../ext/)

Each is a cog with `async def setup(bot)` at the bottom. All commands are owner-only (the cog's `interaction_check`)
and hidden from members without Manage Server. All loops run in prod only.

### 💾 [ext/backup.py](../ext/backup.py)

The database backup, and a look into the database.

- **Daily backup** (`daily_backup`, 18:05 UTC), and **`/backup`** on demand. `send_backup()` runs
  `pg_dump -f <temp file> alubot`. `check_dump()` refuses a dump under 100 KB or without the
  `-- PostgreSQL database dump complete` line at its end: `pg_dump` once "succeeded" with an empty file.
  The `.sql` then goes to the backups post in the bot-feeds forum. Last, `ping_backup_healthcheck()` pings
  healthchecks.io (`/fail` on failure). A failure also posts "❌ Daily database backup failed" with a ping.
- **`/db`**: a card, built by `db_view()` from `DatabaseStats`, with one `psql` query per part:
  - the database's size, the PostgreSQL version and its uptime (`DATABASE_QUERY`);
  - connections out of `max_connections`, ⚠️ from 80%, per bot (`CONNECTIONS_QUERY`);
  - the 5 biggest tables (`TABLES_QUERY`);
  - queries running, or transactions left open, for over a minute (`SLOW_QUERY` → `slow_query_lines()`): a stuck
    handler, or a pool connection never given back;
  - tables with more dead rows than autovacuum's trigger (`VACUUM_QUERY` → `vacuum_lines()`);
  - a link to the last backup (`last_backup_line()`).

### 🧹 [ext/cleanup.py](../ext/cleanup.py)

The nightly housekeeping, `daily_cleanup` at 03:00 UTC. Three steps, each in its own `try`, so one failing doesn't
stop the others. The walkthrough is in [how-it-works.md](how-it-works.md#-a-night-of-housekeeping).

1. **Prune** (`prune_images()`, `prune_command()`): `docker image prune --all --force` per bot, filtered to that
   bot's images (by the `org.opencontainers.image.source` label) that are older than a day. `reclaimed()` reads the
   space freed from the output.
2. **VPN rebuild**, on day `vpn.REBUILD_DAY` (the 1st). `rebuild_vpn()`:
   1. tags the running image `amneziawg:previous`;
   2. runs `docker compose build --pull --no-cache` in `~/amneziawg` and removes the build cache;
   3. if the image changed, recreates the container;
   4. checks with `vpn_is_up()` (`awg show awg0 listen-port`) and rolls back to `previous` if it fails.

   `image_id()` and `vpn_compose()` are small helpers.
3. **Monthly reboot** (`monthly_reboot()`), last, since it ends with LalaBot stopping. Due from day `REBOOT_DAY`
   (the 15th) when `/var/run/reboot-required` exists. `reboot_skip_reason()` says why not tonight:
   - already rebooted since the 15th (`reboot_due_since()`);
   - the VPN's rebuild night;
   - the update is under a day old;
   - a bot isn't up;
   - a container crashed in the last day (`crashed()`).

   It's a pure function, so `tests/test_reboot.py` covers every case.

### 🔃 [ext/cmd.py](../ext/cmd.py)

Keeping the slash commands in sync with Discord.

- `autosync()`, once after start: compares the commands in the code with Discord's copy and syncs only when something
  changed, since Discord rate-limits syncs. The comparison is in `normalized()`, `signatures()` and
  `changed_commands()`. `normalized()` keeps only the fields that matter (`COMPARED_KEYS`), because Discord adds IDs
  and versions, returns permissions as a string, and drops the emoji variation selector ("⚔️" comes back as "⚔").
- `@LalaBot sync`: the one text command. Forces a sync and says how many commands it synced, in DMs if it can't post
  in the channel.
- `on_command_error()`: replies for the text command's errors.

### 🐳 [ext/containers.py](../ext/containers.py)

The container watcher.

- `follow_events()` runs `docker events` for the bots' containers forever, and restarts it 10 s after it ends.
  `handle_line()` → `handle_event()` → every event is appended to `state/container-events.jsonl`, and fed to that
  container's `Tracker`, which says whether it was a crash.
- `alert()`: 💥 with the last 60 journal lines and 🔄📓📁 buttons. At most one per container per 30 min
  (`THROTTLE_SECONDS`); the ones in between are counted and mentioned in the next alert.
- `check_recoveries()`, every minute: "✅ `alubot` is back up" once a failed container has been healthy for 5 min
  (`STABLE_SECONDS`).
- On start (`cog_load`): trims the history to 62 days and replays it into the trackers, so a stop that began before
  LalaBot's restart isn't taken for a crash. Then it asks for the events since the last recorded one
  (`docker events --since`), so a crash while LalaBot was down still gets its alert.

The decisions themselves are in [container_events.py](#-container_eventspy).

### 🩺 [ext/health.py](../ext/health.py)

LalaBot's own dead man's switch. `ping_loop()`, every 5 min: a GET on `HEALTHCHECK_URL`, but only while connected to
Discord. That needs `is_ready()` **and** an open gateway, since `is_ready()` alone stays true while discord.py
reconnects. A failed ping is logged once, and again when it works.

### 🗓️ [ext/jobs.py](../ext/jobs.py)

The bots' scheduled jobs (reminders, birthdays...), from the `shared` scheduler's tables in each bot's schema.

- **`/jobs [upcoming]`**:
  - `fetch_jobs()` finds every schema with a `scheduled_jobs` table (`SCHEMAS_QUERY`, `checked_schemas()`), so a new
    bot shows up by itself;
  - `jobs_query()` reads them into `JobRow`s, and `runs_summary_query()` counts the last 24 hours of runs;
  - `render()` builds the layout: per bot, `schema_block()` shows the jobs per kind and the next few, then the
    problems with buttons. Orange when there are problems.
- **Problems** (`problems()` → `Problem`):
  - ⏳ overdue by 5+ min and unclaimed (the bot is down, or the handler isn't loaded);
  - 🧊 claimed for 10+ min (a hanging handler);
  - 🔁 retrying after a failure;
  - ❌ given up.
- **`JobButton`** (`jobs:<action>:<schema>:<id>`): ▶️ Retry now, 🧹 Clear, 🗑️ Delete, which asks first (`confirm`).
  `action_query()` builds the SQL. It only touches unclaimed jobs (`claimed_at is null`): a bot keeps its claimed
  jobs in memory, so changing those could make it run them twice.
- **Alerts**: `alert_about_problems()`, every 5 min, runs `check_for_problems()`.
  - It posts each *new* problem once, with a button (`is_alert_worthy()`: a retrying job only from its 2nd failure).
  - It also posts one-off jobs given up since the last check (`gave_up_query()`, from the run history).
  - What was posted, and up to when, is saved in `state/job-alerts.json` (`load_alert_state()`,
    `save_alert_state()`), and only after the post worked.
- Helpers: `ago()` ("5 min ago"), `fit()` (trim in Discord's units), `runs_line()`, `JobRow.label()`.

### 👀 [ext/presence.py](../ext/presence.py)

`update_presence()`, every minute: `bots_presence()` turns every bot's state into LalaBot's status.

| Status | When | Text |
| --- | --- | --- |
| 🟢 online | every bot is up | "🟢 All 4 bots up" |
| 🟡 idle | one is starting or stopping, none down | "🟡 3/4 up · alubot (re)starting" |
| 🔴 Do Not Disturb | one is down | "🔴 3/4 up · irebot down" |

It only sends changes, since presence updates are rate-limited.

### 📈 [ext/report.py](../ext/report.py)

The weekly report (`weekly_report`, 09:00 UTC on Mondays, to its forum post) and `/report [days]`.

- **Containers**: `summarize_container()` reads the history file.
  - `healthy` = up; `kill`, `die` or `unhealthy` = down.
  - A `die` without a `kill` = a crash; the `start` after it = an auto-restart (`count_container_events()`).
- **LalaBot**: `summarize_unit()` reads systemd's own messages about it from the journal (`journal_message()`,
  `is_up_event()`, `is_down_event()`): "Started", "Stopping", "Failed with result", "Scheduled restart job".
- Both give a `UnitSummary`: downtime, uptime %, crashes, restarts. `format_summary()` turns it into a line,
  using `format_duration()` and `plural()`.
- **VPS**: reboots from `journalctl --list-boots` (`count_boots()`).
- **Updates**: `updates_line()` lists the updates left for a manual `sudo apt upgrade`, and `vpn.check_versions()`
  says whether AmneziaWG has a newer version. So every Monday's post is also the reminder.
- `build_report()` gathers it all, and `report_view()` makes the card.

### 🔧 [ext/services.py](../ext/services.py)

The biggest file (~900 lines): most commands, and the alert buttons.

**Start, stop, restart**:

- `/restart`, `/start`, `/stop` → `send_control()` → `run_control()`: `docker <request> <bot>` (then
  `bots.wait_until_up()`, up to 10 min) or `sudo systemctl <request> lalabot`. The reply shows a live timer, then
  becomes ✅/❌ with the output.
- `/restart lalabot` (`send_restart()`) only says bye.
- `/start` and `/stop` don't offer LalaBot (`service_choices(exclude=...)`): a stopped LalaBot couldn't be started
  again from Discord.

**Looking at the bots**:

- `/status` → `status_view()`: one row per bot, from `status_line()`, with a 🔄 Restart button.
  - With `HEALTHCHECKS_API_KEY` set it adds healthchecks.io's view of every check (`healthchecks_status()`).
  - Green when everything is up, red otherwise.
- `/tail <bot> [lines]` (30 by default) → `send_tail()`: the newest journal lines as a code block (`format_journal_entry()`,
  `fit_newest()`, `journal_message()`).
- `/journal <bot> [lines]` (5000 by default) → `send_journal()`: the journal as a file.
- `/grep <bot> <pattern> [since]`: `journalctl --grep`. The newest matches go in the reply, and all of them
  (up to 1000) as a file when they don't fit.
- `/versions`: per bot, the commit it runs and whether it's behind GitHub's `main` (`version_line()`).
  - A container: the image's revision label plus GitHub's compare API (`compare_with_main()`,
    `container_version_line()`).
  - LalaBot: its checkout after `git fetch` (`format_version_line()`), with warnings about local edits, or a restart
    that's due.

**The VPS**:

- `/vps` → `vps_sections()`, as a card:
  - uptime, load, memory and disk (`resource_lines()`);
  - each bot's RAM and CPU (`usage_lines()`, from `docker stats` and systemd's `MemoryCurrent`);
  - Docker's disk use and how much of it is unused (`docker_disk_line()`);
  - updates and reboot (`apt.updates_lines()`, `reboot.reboot_line()`);
  - failed systemd units and PostgreSQL clusters;
  - the ngrok tunnel (`fetch_tunnels()`, `tunnel_line()`);
  - the VPN (`vpn.vpn_lines()`);
  - whether the last monitoring run passed.
- `/reboot` → `ConfirmReboot`: Reboot / Cancel, a minute to choose, then `reboot.reboot(channel)`. `on_ready()` posts
  "✅ The VPS is back up" from the marker after the boot.

**Alerts**:

- `/alertwebhook`: creates LalaBot's webhook in this channel and saves the URL (`save_alerts_webhook_url()`;
  the old one is kept as `.old`).
- `AlertButton` (`alert:<restart|tail|journal>:<bot>`): the buttons under crash alerts and in `/status`.

### 🗂️ [ext/\_\_init\_\_.py](../ext/__init__.py), [ext/utils/\_\_init\_\_.py](../ext/utils/__init__.py)

Empty: they make the folders packages.

---

## 🧰 Helpers: [ext/utils/](../ext/utils/)

### 🚨 [alerts.py](../ext/utils/alerts.py)

Posting to #errors.

- `ALERTS_WEBHOOK_URL_FILE`: `state/alert-webhook-url`, written by `/alertwebhook`.
- `Sender` and the five senders, each a name and avatar the webhook posts under: `CRASHES` (🚑), `RESOURCES` (💾),
  `UPDATES` (📦), `JOBS` (🗓️), `ERRORS` (🐛). `SENDERS` lists them; the shell scripts use the same names, which a test
  checks.
- `send_alert(bot, sender, content, view=None, ping=False)`: posts through the webhook, with buttons if it can and
  without them if Discord refuses. The error ping role only notifies with `ping=True`.
- `MESSAGE_LIMIT` (2000) and `discord_length()`: Discord counts UTF-16 units, so an emoji is 2.
- `ErrorAlertSink` and `format_error()`: the loguru sink that posts ERROR records with the end of the traceback,
  at most once an hour per call site and exception type ([code.md](code.md#-when-something-goes-wrong)).

### 📦 [apt.py](../ext/utils/apt.py)

The output of `apt list --upgradable`, for `/vps` and the report.

- `parse_upgradable()` splits it into security updates and the rest.
- `updates_lines()` and `manual_updates_line()` describe them; `names()` keeps the list short (12 names at most).
- `docker-ce` and `containerd.io` get a warning: upgrading them restarts Docker, so every container.

### 🤖 [bots.py](../ext/utils/bots.py)

One view of a bot's state for both kinds.

- `BotState`: up, starting, down or failed, since when, restarts, the image's commit.
- From `systemctl show` (`unit_state()`) or `docker inspect` (`container_state()`, `inspect_container()`,
  `container_bot_state()`, `parse_docker_time()`).
- `bot_states()`: every bot at once.
- `wait_until_up()`: polls until healthy, for `/restart`.
- `is_container()`; `journal_match()`, the journal filter for a bot's logs (`--unit=lalabot` or
  `CONTAINER_NAME=alubot`).
- `REVISION_LABEL`, `SOURCE_LABEL`: the image labels with the commit and the repo.

### 🖼️ [cards.py](../ext/utils/cards.py)

- `card(blocks, colour, footer)`: a Components V2 container of text blocks with separators, and an optional subtext
  footer.
- `health_colour(lines)`: red for ❌/🔴, orange for ⚠️, green otherwise.

Used by `/vps`, `/db`, `/versions` and `/report`.

### 📌 [const.py](../ext/utils/const.py)

The constants:

- `SERVICES`: each bot's emoji, folder and kind (`unit` or `container`). Adding a bot here adds it everywhere.
- `containers()`: the bots that are containers.
- `OWNER_ID`, `ERROR_PING_ROLE_ID`.
- The forum post IDs (backups, weekly report).
- `DATABASE_NAME`.
- `STATE_DIR`.
- Two custom emojis.

### 📡 [container_events.py](../ext/utils/container_events.py)

The watcher's logic, with no I/O except the history file.

- `ContainerEvent` and `parse_event()`, for one `docker events` JSON line. `ACTIONS` lists the events kept.
- **`Tracker.feed()`**: a `kill` marks a stop someone asked for; a `die` without one, with an error code or after an
  `oom`, is a crash; `unhealthy` is reported too.
- `crash_reason()` explains the exit code:
  - 70 = froze (the bots' freeze thread);
  - 137 = SIGKILL;
  - 143 = a SIGTERM that didn't come from Docker.
- `format_alert()`: the 💥 text with the newest log lines that fit. An event replayed after LalaBot's restart also
  says when it happened ("5 minutes ago").
- The history file: `append_history()`, `read_history()`, `trim_history()` (62 days), and `docker_since()`.

### 🧵 [forum.py](../ext/utils/forum.py)

`get_thread()`: a forum post by ID. Archived posts aren't in the cache, so it fetches them.

### 💓 [healthchecks.py](../ext/utils/healthchecks.py)

healthchecks.io's read-only API, for `/status`: `fetch_checks(api_key)` → `Check.from_api()` → `Check.line()`, with a
status emoji (`STATUS_EMOJIS`).

### 🪵 [logs.py](../ext/utils/logs.py)

Logging setup, a copy of `shared`'s.

- `setup_logging()`: loguru, to the terminal in dev (`DEV_FORMAT`), to the journal in prod (`JOURNAL_FORMAT`).
- `journal_sink()` / `journal_priority()`: start each line with its syslog priority (`<4>`), which journald turns into
  the entry's priority.
- `runs_under_journald()`.
- `InterceptHandler`: routes the standard `logging` (discord.py's) into loguru.
- `prefixed_logger("💾")`: a logger whose lines start with the module's emoji: 🤖 main, 💾 backup, 🧹 cleanup,
  🔃 cmd, 🐳 containers, 🩺 health, ⏰ jobs, 👀 presence, 📈 report, 🔧 services, 🔁 reboot, 🚨 alerts, 🐚 shell,
  🐧 systemd.
- `LEVELS`: the level icons and colours.

### 🐘 [postgres.py](../ext/utils/postgres.py)

`psql(query)` → rows as lists of strings: the `psql` client, tab-separated, without headers. Used by `/db` and `/jobs`.

### 🔁 [reboot.py](../ext/utils/reboot.py)

Rebooting the VPS, for `/reboot` and the monthly reboot.

- `reboot(channel_id)` writes the marker (`write_reboot_marker()`), then runs `sudo systemctl reboot`.
- `pop_reboot_marker()` reads and deletes the marker after the boot. A broken one is ignored.
- `boot_time()`.
- Pending updates:
  - `reboot_required_since()`: since when updates have waited. It's read from `check_updates.sh`'s note, since the
    file's own time is the newest update's.
  - `reboot_packages()`: which packages need it.
  - `reboot_line()`: the `/vps` line.

### 🐚 [shell.py](../ext/utils/shell.py)

Running programs:

- `run()` → (exit code, output);
- `run_checked()` → output, or `CommandFailedError`;
- `SHELL_ERRORS`;
- `child_env()` (no systemd notify variables);
- `describe()` (a short command line for the log).

[code.md](code.md#-talking-to-the-vps-programs-not-libraries) explains why.

### 🐧 [systemd.py](../ext/utils/systemd.py)

- `sd_notify()` (`READY=1`, `WATCHDOG=1`) and `watchdog_loop()`.
- `run_until_sigterm()`: a clean stop on SIGTERM.
- `is_systemd_service()`: prod or dev.
- `show_services()`: parses `systemctl show`.
- `monotonic_to_unix()`: systemd's timestamps are microseconds since boot.

### 🛡️ [vpn.py](../ext/utils/vpn.py)

The VPN (AmneziaWG, built on the VPS in `~/amneziawg`), for `/vps`, the report and the rebuild.

- `IMAGE`, `REBUILD_DAY`.
- `built_line()`: when its image was built.
- AmneziaWG versions:
  - `pinned_versions()`: the versions the Dockerfile pins (`ARG AWG_GO_VERSION=...`);
  - `newest_tag()` / `version_key()`: the repos' newest tags, from `git ls-remote --tags`, since amneziawg-go
    publishes no GitHub releases;
  - `versions_line()` / `check_versions()`: whether a newer version is out. Updating is a manual change to the
    Dockerfile.
- `vpn_lines()`: both lines, for `/vps`.

---

## 🐚 Scripts: [scripts/](../scripts/)

Plain POSIX `sh` (`dash` on Ubuntu), run by systemd as `ubuntu`, so they work while LalaBot is down. They post through
the same webhook (`state/alert-webhook-url`) under the same sender names. They keep small notes in `state/` so they
only post when something *changes*, plus timed reminders.

| Script | Run by | What |
| --- | --- | --- |
| [notify_failure.sh](../scripts/notify_failure.sh) | `ExecStopPost=` of lalabot.service | LalaBot's 💥 crash alert. Skips clean stops (`SERVICE_RESULT=success`). Throttled to one per 30 min, the rest counted. Takes the last 60 journal lines and builds the JSON with `python3` (quotes and backticks in logs are painful in `sh`). Posts with the 🔄📓📁 buttons, falling back to none |
| [check_resources.sh](../scripts/check_resources.sh) | the timer | Disk ≥ 90% used or memory ≤ 10% available: ⚠️, a reminder every 6 h, ✅ when fine again |
| [check_recoveries.sh](../scripts/check_recoveries.sh) | the timer | "✅ LalaBot is back up" after a crash, once it's been up for 5 min |
| [check_updates.sh](../scripts/check_updates.sh) | the timer | Security updates pending 7+ days, a reboot pending 35+ days: ⚠️ daily, ✅ when done. Notes when each started (`state/vps-updates/*-since`), which `reboot.py` reads |
| [check_tunnel.sh](../scripts/check_tunnel.sh) | the timer | The ngrok tunnel (IreBot's public URL), from ngrok's local API: 🌐 after 4+ min down, a reminder every 6 h, ✅ when back |
| [ping_monitoring.sh](../scripts/ping_monitoring.sh) | the timer, last | Checks the webhook still exists, then pings the "VPS monitoring" healthcheck (`/fail` with the reason if not). If any earlier script failed, this one doesn't run, and healthchecks.io alerts |
| [check_monitoring.sh](../scripts/check_monitoring.sh) | you, `make monitoring` | A ✔/✘ checklist that everything above is set up: units linked, compose settings, healthchecks, the timer, ngrok, the webhook |

## 🧾 systemd units

Linked from the repo into `/etc/systemd/system/` (`systemctl link`), so a `git pull` plus `daemon-reload` applies
changes.

- **[lalabot.service](../lalabot.service)**: `Type=notify` (waits for `READY=1`), `WatchdogSec=120`, `Restart=always`
  after 30 s, `ExecStopPost=` → `notify_failure.sh`. Runs the venv's Python directly. Setup commands are at the top.
- **[vps-resources.service](../vps-resources.service)**: a `oneshot` running the five scripts in order:
  check_resources → check_recoveries → check_updates → check_tunnel → ping_monitoring.
  A failing step skips the rest, so the monitoring ping too.
- **[vps-resources.timer](../vps-resources.timer)**: starts it 5 min after boot, then every 5 min.

---

## 🧪 Tests: [tests/](../tests/)

`uv run pytest`. Pure logic only: no Discord, no VPS.

| File | What it checks |
| --- | --- |
| [test_alerts.py](../tests/test_alerts.py) | The error alert's text: traceback trimming (emojis count twice), backticks; the once-an-hour cooldown; the scripts use the same sender names |
| [test_backup.py](../tests/test_backup.py) | `check_dump()` passes a complete dump, refuses an empty or cut-off one |
| [test_cmd.py](../tests/test_cmd.py) | Command sync: identical commands need none, changes are found |
| [test_containers.py](../tests/test_containers.py) | Parsing `docker events`; what's a crash and what's a stop; exit code meanings; the alert's text; the history file |
| [test_jobs.py](../tests/test_jobs.py) | `/jobs`: rows from `psql`, the queries, problems and which ones alert, `fit()`, the rendering, the saved alert state |
| [test_logs.py](../tests/test_logs.py) | Journal priorities, emoji prefixes, how commands and interactions are described in the log |
| [test_main.py](../tests/test_main.py) | `LalaTree.on_error`'s replies; every `ext/*.py` is in `initial_extensions` |
| [test_reboot.py](../tests/test_reboot.py) | The reboot marker; reboot-required since when, which packages; every reason the monthly reboot waits |
| [test_report.py](../tests/test_report.py) | Downtime and uptime math, crashes and restarts, boots, durations |
| [test_services.py](../tests/test_services.py) | Journal formatting, trimming the newest lines to fit, `/versions` lines |
| [test_shell.py](../tests/test_shell.py) | `CommandFailedError` keeps the output's end; `SHELL_ERRORS` doesn't catch plain `RuntimeError` |
| [test_systemd.py](../tests/test_systemd.py) | systemd timestamps; a SIGTERM ends cleanly |
| [test_vps.py](../tests/test_vps.py) | `/vps`, `/status`, `/db` and the report's newer parts: per-bot usage, Docker disk, ngrok, apt, healthchecks.io, slow queries and vacuum, card colours; the prune command; the VPN's versions, build time and rebuild (keeping and rolling back to the old image) |

---

## ⚙️ Config and tooling

| File | What |
| --- | --- |
| [pyproject.toml](../pyproject.toml) | The project: Python 3.15+, four dependencies (discord.py, aiohttp, loguru, pydantic-settings), dev tools (pytest, Ruff, ty). Ruff selects every rule with a few ignored by name, `preview = true` so `# ruff: ignore[name]` works. ty checks as Linux |
| [uv.lock](../uv.lock) | The exact versions installed, in CI and on the VPS (`uv sync --locked`) |
| [.python-version](../.python-version) | The Python version uv uses |
| [.env.example](../.env.example) | Every value `.env` can have, explained. `.env` itself is git-ignored; `make scp` copies it to the VPS |
| [.gitignore](../.gitignore) | `.env`, venvs, `__pycache__`, `dev-db/.env`, and `state/` except its README |
| [Makefile](../Makefile) | Run in dev, recipes in PowerShell. `make help` lists them: `db` / `db-down` (the dev database), `avatars`, `scp`, `monitoring`, `logs`, `status`, `restart` (the last four over SSH) |
| [.github/workflows/deploy.yml](../.github/workflows/deploy.yml) | On a push to `main`: Ruff, format, ty, pytest, importing every extension; then over SSH `git pull`, `uv sync --locked --no-dev --no-cache`, `daemon-reload`, `systemctl restart lalabot`. One deploy at a time |
| [.github/dependabot.yml](../.github/dependabot.yml) | One pull request a month with every update (Python packages and GitHub Actions). Merging it deploys |
| [.vscode/](../.vscode/) | `launch.json` (run LalaBot under the debugger), `settings.json` |
| [CLAUDE.md](../CLAUDE.md) | Short notes for AI coding assistants: the commands, the deploy, the conventions |
| [TODO.md](../TODO.md) | Ideas and chores for later, each with its reasons |
| [LICENSE](../LICENSE) | MPL-2.0 |

## 📦 Everything else

- **[README.md](../README.md)**: what LalaBot does: every command and every alert, briefly.
- **[docs/](.)**: these docs; [docs/README.md](README.md) is the index.
- **[state/](../state/)**: LalaBot's files on the VPS: the webhook URL, the event history, which alerts were sent,
  the reboot marker. Git-ignored except [state/README.md](../state/README.md), which lists them all.
- **[assets/avatars/](../assets/avatars/)**: the five senders' avatars, emojis on LalaBot's crimson. Discord loads
  them from GitHub (`AVATARS_URL`), so they must be pushed. `make avatars` redraws them.
- **[dev-db/compose.yml](../dev-db/compose.yml)**: the PostgreSQL 19 container the bots use in dev, on port 5433,
  bound to 127.0.0.1 since it holds a copy of prod. The password is in `dev-db/.env`.
