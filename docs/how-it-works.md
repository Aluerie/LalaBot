# 🩺 How the bots stay up, and how I hear when they don't

This explains the whole setup behind my four bots on the VPS: what keeps them running, what notices when something breaks, every notification I can get, and what LalaBot does. The code itself is explained in [code.md](code.md), and every file in [files.md](files.md).

The bots:

| Bot | Emoji | What it is | Repo folder on the VPS | Runs as |
| --- | --- | --- | --- | --- |
| **AluBot** | 🦢 | Discord bot (discord.py) | `~/AluBot` | Docker container `alubot` |
| **Dota2Bot** | ⚔️ | Steam / Dota 2 bot (steam.py) | `~/Dota2Bot` | Docker container `dota2bot` |
| **IreBot** (IrenesBot) | 💜 | Twitch bot (twitchio) | `~/IrenesBot` | Docker container `irebot` |
| **LalaBot** | 🖤 | This repo: the Discord bot that looks after the other three | `~/LalaBot` | systemd service `lalabot.service` |

The VPS is an Oracle Cloud machine (Ubuntu 22.04, ARM, 4 cores, 24 GB). The three main bots share one PostgreSQL database, `alubot`, which runs on the VPS itself, not in Docker.

The three main bots moved from systemd to Docker in December 2026. LalaBot stays a systemd service on purpose: it's the one that watches the containers, so it shouldn't live inside the thing it watches, and it needs the host for `/reboot`, `/vps` and the journal.

---

## 🗺️ The big picture

The most important idea: **the monitoring lives outside the bots.** A bot can't reliably report its own death. A crashed process sends nothing, and a frozen one can't run its "I'm broken" code. So every kind of failure is caught by something that keeps working when the bot doesn't:

```mermaid
flowchart LR
    subgraph VPS
        bots["🦢 ⚔️ 💜 bots<br/>(Docker containers)"]
        docker["Docker<br/>restarts, healthchecks,<br/>docker events"]
        lala["🖤 LalaBot (systemd)<br/>container watcher, commands,<br/>status, reports, backups"]
        systemd["systemd<br/>runs LalaBot and the timer"]
        timer["vps-resources.timer<br/>every 5 min"]
        scripts["scripts/*.sh"]
        db[("PostgreSQL 19")]
    end
    hc["healthchecks.io<br/>(dead man's switch)"]
    discord["Discord<br/>#🦄errors"]
    me["📱 me"]

    bots -- "health file" --> docker
    docker -- "die, start, healthy…" --> lala
    lala -- "webhook: 💥 ✅ 🗓️" --> discord
    systemd --> lala
    systemd -- "LalaBot stopped:<br/>notify_failure.sh" --> scripts
    timer --> scripts
    scripts -- "webhook: 💥 ⚠️ ✅" --> discord
    bots -- "ping every 5 min<br/>while healthy" --> hc
    lala -- "ping every 5 min,<br/>daily backup ping" --> hc
    scripts -- "ping every 5 min" --> hc
    hc -- "alert when pings stop" --> discord
    hc -- "email / app" --> me
    discord --> me
    lala -- "docker, journalctl,<br/>psql, systemctl" --> docker
    bots --> db
```

There are four layers, each catching what the others can't:

1. **Docker** keeps the main bots running: it starts a bot again whenever it exits, and each bot exits by itself when it freezes. **systemd** does the same for LalaBot.
2. **Alerts**: LalaBot follows Docker's event stream and posts crash and recovery messages for the containers. For LalaBot itself and the server (disk, memory, updates), **shell scripts in [scripts/](../scripts/)** post them, run by systemd, so they work while LalaBot is down.
3. **healthchecks.io**, an outside service, catches what can't report itself. Every bot pings it every 5 minutes *only while it's actually healthy*. When the pings stop, healthchecks.io alerts me: the bot is down, stuck, disconnected, or the whole VPS is gone. This "alert when the pings stop" pattern is called a **dead man's switch**.
4. **LalaBot** is how I *act* on all of that from Discord: restart a bot, read its logs, check the VPS, reboot it. It also runs the daily database backup, the weekly report, and its status light.

### ⚡ Quick map: what breaks → what tells me

| What goes wrong | Who notices | What I get | Fixes itself? |
| --- | --- | --- | --- |
| A bot crashes (exception kills the process) | Docker → LalaBot's container watcher | 💥 in #🦄errors within seconds, with the traceback and buttons | ✅ Docker starts it again right away |
| A bot crash-loops | same, throttled | one 💥 per 30 min, counting the crashes in between | 🔁 keeps retrying, with growing pauses |
| A crashed bot runs steadily again | the same watcher | ✅ "back up" 5–6 min later | — |
| A bot freezes (event loop stuck) | the bot's own freeze thread, after 120 s | 💥 "froze", with every thread's stack in the log | ✅ it exits, Docker starts it again |
| A bot runs but is disconnected (Discord/Steam/Twitch/database) | healthchecks.io: the bot stops pinging | healthchecks.io alert after ~9–14 min | usually, when the library reconnects |
| LalaBot crashes or freezes | systemd (watchdog) → `notify_failure.sh` | 💥 from the script, then ✅ "back up" | ✅ systemd restarts it in 30 s |
| The whole VPS is down or offline | healthchecks.io: everything stops pinging | healthchecks.io alerts for every check | ❌ I have to look (Oracle console) |
| Disk ≥ 90% full or < 10% memory available | `check_resources.sh` | ⚠️ in #🦄errors, reminder every 6 h, ✅ when fine | ❌ |
| The ngrok tunnel (IreBot's public URL) is down for 5+ min | `check_tunnel.sh` | 🌐 in #🦄errors, reminder every 6 h, ✅ when back | usually: `ngrok.service` restarts itself |
| Security updates not installed for 7 days | `check_updates.sh` | ⚠️ daily until fixed, then ✅ | ❌ |
| VPS needs a reboot for 35 days (the monthly reboot didn't happen) | `check_updates.sh` | ⚠️ daily, then ✅ | ❌, use `/reboot` |
| The monitoring itself breaks (timer, a check, the webhook) | `ping_monitoring.sh` → healthchecks.io | email / healthchecks.io app | ❌ |
| A scheduled job (reminder, birthday…) keeps failing or is stuck | LalaBot's job check, every 5 min | 🗓️ in #🦄errors with buttons | sometimes, on the next retry |
| The daily backup fails | LalaBot | ❌ message in the backups forum post + healthchecks.io `/fail` | retries tomorrow |
| No backup happened at all (LalaBot down at 18:05) | healthchecks.io: no backup ping for 1 day + 5 h | healthchecks.io alert | ❌ |
| A deploy fails (lint, tests, the build, or the bot won't get healthy) | GitHub Actions | GitHub mobile push notification | ❌ |
| A bot logs an exception but keeps running | the bot's own error webhook (shared `ErrorNotificationManager`) | message in #🦄errors | — |
| LalaBot logs an error but keeps running (a failing loop, a broken command) | LalaBot's `ErrorAlertSink` → the alerts webhook | ⚠️ in #🦄errors with the traceback, the same error at most once an hour | — |

---

## 🧱 Background: the tools this is built on

You can skip the parts you know.

### 🐳 Docker: images, containers, compose

An **image** is a frozen copy of everything a bot needs to run: a small Debian with Python 3.15, the bot's virtual environment with its exact locked dependencies (and `shared`), and its code. A **container** is a running process started from an image, with its own view of the files. Deploying a new version means building a new image and replacing the container.

Each bot's repo has the pieces:

- **`Dockerfile`**: how the image is built. Two stages: a *builder* with uv, git and a C compiler installs the dependencies, then the final image gets only the finished venv and the code (`src/`, `migrations/`, and AluBot's `assets/`). It runs as a normal user, not root, and ends with `CMD ["python", "src/main.py"]`: the venv's Python directly, not `uv run`, so the bot itself is the main process and gets the signals.
- **`compose.yml`**: how the container runs on the VPS. Docker Compose reads it with `docker compose up -d`.
- **`compose.dev.yml`**: the changes for running it in dev (`make docker`): the test account, the dev database, no journald, never started again by itself.

The important settings in `compose.yml`:

| Setting | Meaning |
| --- | --- |
| `image: ghcr.io/aluerie/<bot>` | the image GitHub Actions built (see the deploy walkthrough); `build:` is only for `make docker` in dev |
| `container_name: alubot` | a fixed name, so commands and the journal can use it |
| `restart: unless-stopped` | whenever the bot exits (crash, freeze, reboot), Docker starts it again, except after `docker compose stop` |
| `init: true` | a tiny init process as the container's first process (PID 1), which passes signals on to the bot |
| `stop_grace_period: 30s` | how long `docker stop` waits after `SIGTERM` before it kills the bot |
| `network_mode: host` | no private Docker network: the bot sees the VPS's own network, so IreBot's port 4343 (where ngrok forwards to) and Dota2Bot's API on `127.0.0.1:8000` work as before, and no Docker firewall rules appear next to the VPN's |
| `env_file: .env` + `environment:` | the secrets from the bot's `.env` next to `compose.yml`; `environment:` overrides `DATABASE_URL` and sets `BOT_ENV=prod` |
| `user: "1001:1001"` + the `/var/run/postgresql` volume | the database through its Unix socket, as `ubuntu` (uid 1001): PostgreSQL's peer authentication checks that uid, so no password |
| `logging: driver: journald` | the bot's output goes to the systemd journal like before: `journalctl -t alubot` |

The old systemd units of the three bots are **masked** (`systemctl mask`, a link to `/dev/null`), so nothing can start a second copy next to the container: two AluBots would answer every command twice, two Dota2Bots would fight over one Steam login.

LalaBot's user (`ubuntu`) is in the `docker` group, so it runs `docker` without `sudo`.

```sh
docker ps                          # the containers, their state and health
docker restart alubot              # restart (also: start, stop)
journalctl -t alubot -e            # its log, jump to the end
journalctl -t alubot -f            # follow it live
docker inspect alubot              # everything about it, e.g. the image's commit label
```

### 🩺 The healthcheck and the health file

Docker considers a container "running" the moment its process starts. A bot isn't useful yet at that point: it still has to log in and connect. So each image has a **`HEALTHCHECK`**: a small command Docker runs inside the container every 30 s. Its answer makes the container **starting**, **healthy** or **unhealthy**.

Ours checks a file. Once a bot is ready, `shared.runtime` touches `/tmp/healthy` (`BOT_HEALTH_FILE`) every 10 s from its `watchdog_loop()`, which runs on the bot's event loop. The healthcheck passes while that file is less than 60 s old. So "healthy" means "got ready, and the event loop is still turning".

When each bot counts as ready (starts touching the file):

| Bot | When | Where |
| --- | --- | --- |
| AluBot | in `on_ready`, once logged in to Discord | `AluBot/src/core/bot.py` |
| Dota2Bot | after Steam login **and** the Dota 2 Game Coordinator is ready (~30 s+ after Steam) | `Dota2Bot/src/core/bot.py` |
| IreBot | in `event_ready`, once logged in to Twitch | `IreBot/src/core/bot.py` |

This matters for:

1. **Deploys**: `docker compose up --wait` waits until the new container is healthy, so a bot that crashes on startup or never gets ready **fails the deploy**.
2. **LalaBot's status light and `/restart`**: 🟡 while starting, 🟢 once healthy.
3. **Slow starts**: the healthcheck's *start period* (3 min, Dota2Bot 5 min for Steam) is the time a bot gets before failed checks count.

Docker never restarts an *unhealthy* container by itself (only Docker Swarm does). That's why freezes are handled by the bot itself, below.

### 🧊 Freezes: the freeze thread

A **frozen** bot is worse than a crashed one: the process is still there, so the restart policy never kicks in. Python asyncio bots freeze when something blocks the event loop (a sync call that hangs, an infinite loop).

The same `watchdog_loop()` that touches the health file also starts a **thread** that checks the loop ticked within the last 120 s. A thread keeps running while the event loop is stuck. If the loop didn't tick, the thread dumps every thread's stack into the log, so the journal shows where it froze, and ends the process with **exit code 70**. Docker then starts it again, and LalaBot's watcher posts "💥 froze".

Each image also sets `PYTHONFAULTHANDLER=1`: if the process dies of a fatal error inside a C extension (a segfault), Python writes a traceback first, instead of leaving only exit code 139.

### 🛑 Clean stops (SIGTERM)

`docker stop`, `docker restart`, a deploy's recreate and a reboot send the bot `SIGTERM`. All four bots catch it: the main bots with `shared.runtime.run_until_sigterm`, LalaBot with its own copy in [ext/utils/systemd.py](../ext/utils/systemd.py). It cancels the bot's main task, so the `async with` blocks close the Discord/Twitch/Steam connection, the web server and the database pool, and the process exits with code 0. The journal shows `Got SIGTERM, shutting down.` and `Shut down cleanly.`

Without it, Python would die on the spot: no cleanup, the Discord connection left open, a backup upload cut off midway. And as a container's main process, the bot would even ignore `SIGTERM` (PID 1 ignores signals it doesn't handle), so `docker stop` would wait the whole grace period and then kill it. `init: true` helps there too: the init process is PID 1, and the bot is a normal process under it.

IreBot's `!restart` uses this: it sends itself `SIGTERM`, shuts down cleanly, and Docker starts it again. A bot that gives up for good uses `shared.runtime.request_restart` instead, which exits with code 75: a failure, so it alerts with the log lines that explain why.

### 📡 `docker events`: telling a crash from a stop

`docker events` is a live stream of everything the Docker daemon does: a container was killed, died, started, turned healthy. LalaBot's [ext/containers.py](../ext/containers.py) follows it for the bots' containers. The trick is telling a crash from an intended stop:

- `docker stop`, `docker restart`, a deploy's recreate and Docker's own shutdown first send the container a signal, which shows up as a **`kill`** event before the **`die`**.
- A `die` **without** a `kill` before it is the bot exiting by itself. With exit code 0 that's fine (IreBot's `!restart`, say); otherwise it's a crash. After an `oom` event it was killed for using too much memory.

| Exit code | Means |
| --- | --- |
| `0` | exited normally, no alert |
| `1` | an unhandled exception (a crash) |
| `70` | the freeze thread: the event loop was stuck for 2 minutes |
| `75` | `request_restart`: the bot gave up on something and asked to be started again |
| `137` | killed with `SIGKILL` (e.g. out of memory, or `kill -9`) |
| `143` | a `SIGTERM` that didn't come from Docker |

The Docker daemon keeps its events **only in memory**, so LalaBot writes every event it sees to `~/LalaBot/state/container-events.jsonl`: the weekly report reads its up/down times from there. After LalaBot's own restart, it asks for the events since the last recorded one (`docker events --since`), so a crash while it was down still gets its alert, with the time it happened.

### ⚙️ systemd, for LalaBot and the timer

**systemd** is the Linux program that starts and supervises everything on the machine, Docker itself included. Each thing it runs is described by a **unit file**. A unit that runs a long-lived program is a **service**: here [lalabot.service](../lalabot.service).

| Line | Meaning |
| --- | --- |
| `ExecStart=/home/ubuntu/LalaBot/.venv/bin/python main.py` | the venv's Python directly, not `uv run`, so the bot itself is the main process |
| `User=ubuntu` | run as the normal user, not root |
| `Restart=always` + `RestartSec=30` | whenever the process ends, start it again after 30 s |
| `Type=notify` | LalaBot tells systemd when it's ready (`READY=1`): systemd's version of the healthcheck. `systemctl restart`, and so the deploy, waits for it. |
| `WatchdogSec=120` | LalaBot must send `WATCHDOG=1` at least every 120 s, from a task on its event loop; if it freezes, systemd kills it (`result=watchdog`): systemd's version of the freeze thread |
| `ExecStopPost=/bin/sh /home/ubuntu/LalaBot/scripts/notify_failure.sh %n` | a command to run **every time** the service stops, for any reason: the crash alert |
| `WantedBy=multi-user.target` | with `systemctl enable`, start it at boot |

**`$SERVICE_RESULT`.** systemd tells `ExecStopPost` why the service stopped: `success` (a clean stop: deploy, `/restart`, reboot), `exit-code`, `signal`, `watchdog`, `timeout`, `core-dump`, plus `EXIT_CODE` (`exited`, `killed`, `dumped`) and `EXIT_STATUS` (the code or signal). [scripts/notify_failure.sh](../scripts/notify_failure.sh) stops right away for `success`, so normal restarts never alert. The `kill`-before-`die` rule above is how LalaBot rebuilds the same distinction for containers.

**Linked, not copied.** Unit files normally live in `/etc/systemd/system/`. LalaBot's live in this repo and were installed once with `sudo systemctl link`, which puts a *symlink* there: a `git pull` updates them, and the deploy's `sudo systemctl daemon-reload` makes systemd re-read them.

**Timers.** A `.timer` unit is systemd's cron: it starts a matching `.service` on a schedule. [vps-resources.timer](../vps-resources.timer) starts [vps-resources.service](../vps-resources.service) 5 minutes after boot and then every 5 minutes. That service is `Type=oneshot` with several `ExecStart=` lines, which run **in order**; if one fails, the rest are skipped (used on purpose, see `ping_monitoring.sh`).

**The journal.** Everything a service or a container prints goes into systemd's log, the **journal**, kept on disk and capped at 4 GB (about two months). There are no `.log` files. `journalctl -u lalabot` for LalaBot, `journalctl -t alubot` for a container, or `/tail` and `/journal` in Discord.

```sh
systemctl status lalabot           # running? since when? last log lines
sudo systemctl restart lalabot     # restart (also: start, stop)
journalctl -u lalabot -e           # its log, jump to the end
journalctl -u lalabot -p warning   # only its warnings and errors
systemctl list-timers              # timers and when they run next
```

### 💓 healthchecks.io

healthchecks.io gives each "check" a secret URL. Requesting that URL is a **ping**. Each check has a **period** (how often pings are expected) and a **grace time** (extra slack). If no ping arrives within period + grace, the check goes **down** and healthchecks.io notifies me. When pings resume, it goes **up** and notifies again. Requesting `<url>/fail` marks it down immediately.

My checks:

| Check | Pinged by | Period / grace | Notifies via |
| --- | --- | --- | --- |
| AluBot, Dota2Bot, IreBot, LalaBot (one each) | each bot, every 5 min while healthy | 5 min / 9 min | webhook integration → #🦄errors |
| Database backup | LalaBot, after each daily backup (`/fail` when it fails) | 1 day / 5 h | webhook integration → #🦄errors |
| VPS monitoring | `ping_monitoring.sh`, every 5 min | 5 min / 9 min | **email / the healthchecks.io app**, since the Discord webhook may be what's broken |

So a dead bot is reported 9–14 minutes after its last good ping. The webhook integration's body mentions the **error ping** role (`<@&1116171071528374394>`), like every other alert in #🦄errors. That body lives in healthchecks.io's settings, not in this repo.

### 🪝 Discord webhooks

A **webhook** is a URL that posts a message into one channel when you send it JSON, no bot connection needed. The scripts `curl` it, and LalaBot posts its alerts through it too. The URL lives on the VPS in `~/LalaBot/state/alert-webhook-url` (one line, never in git, readable only by `ubuntu`: anyone with the URL can post into the channel).

The webhook was created **by LalaBot** with `/alertwebhook`. That matters for buttons: Discord only lets a webhook carry clickable buttons if an application owns it, and it then sends the clicks to that application. So the 💥 alerts can have 🔄 Restart / 📓 Tail / 📁 Journal buttons that LalaBot handles, even the ones a shell script posted.

Each message can also choose its own sender name and avatar, so every kind of alert posts as its own sender. Each avatar is an emoji on LalaBot's crimson, and each name starts with "LalaBot", so they stand apart from the other bots' error webhooks:

| Avatar | Sender | Posts | From |
|---|---|---|---|
| 🚑 | LalaBot · Crashes | 💥 crashed, 🌐 tunnel down, ✅ back up | `ext/containers.py`, `notify_failure.sh`, `check_recoveries.sh`, `check_tunnel.sh` |
| 💾 | LalaBot · Disk & RAM | ⚠️ low, ✅ enough again | `check_resources.sh` |
| 📦 | LalaBot · Updates | ⚠️ updates or a reboot waiting, ✅ done; 🔁 the monthly reboot, ✅ back | `check_updates.sh`, `ext/cleanup.py` |
| 🗓️ | LalaBot · Jobs | scheduled job problems | `ext/jobs.py` |
| 🐛 | LalaBot · Errors | LalaBot's own errors | `ErrorAlertSink` in `ext/utils/alerts.py` |

The senders are listed in [ext/utils/alerts.py](../ext/utils/alerts.py), and each script has its own as `SENDER=` at the top (a test checks they match). Discord loads the avatars from [assets/avatars/](../assets/avatars) on GitHub, so they show up only once they're pushed. `make avatars` redraws them; Discord caches an avatar by its URL, so a changed one needs a new file name.

---

## 🔔 Every notification, one by one

### 💥 In #🦄errors, crashes and recoveries

#### 💥 A bot crashed

> @error ping 💥 `irebot` crashed (exit code 1)

- *From:* LalaBot's [ext/containers.py](../ext/containers.py), when a container's `die` comes without a `kill` before it (see `docker events` above).
- *Contains:* what happened (the exit code table above: "crashed", "froze: its event loop was stuck for 2 minutes", "was killed with SIGKILL", "ran out of memory and got killed", or "turned unhealthy"), the bot's last log lines in a code block (usually the traceback), and the buttons **🔄 Restart**, **📓 Tail**, **📁 Journal**. When LalaBot was down at the time, it adds when it happened.
- *Throttled:* at most one per bot per 30 min. During a crash loop, the next one adds "plus N more failure(s) since the previous alert".
- *Means:* the bot died, and Docker has already started it again. Read the traceback; if it's a crash loop, fix the bug.

LalaBot's own crash comes from the script instead, in systemd's words:

> @error ping 💥 `lalabot.service` stopped: result=`exit-code` (exited 1)

- *From:* [scripts/notify_failure.sh](../scripts/notify_failure.sh), run by systemd's `ExecStopPost`. Same buttons and throttle. `result=watchdog`: it froze and was killed. `result=timeout`: it didn't get ready in time. `result=signal (killed KILL)`: something killed it.

#### ✅ A crashed bot is back up

> ✅ `irebot` is back up, running for 5 min, after 3 more failure(s) since the last alert

- *From:* LalaBot's container watcher (checks every minute), or [scripts/check_recoveries.sh](../scripts/check_recoveries.sh) for LalaBot (every 5 min).
- *Means:* a bot that crashed has now run for at least 5 minutes in a row. The "more failures" part reports the crashes the throttle hid, so I always learn the total.

### 🐚 In #🦄errors, about the server (webhook "VPS alerts")

#### 💽 Low disk space or memory

> @error ping ⚠️ The VPS is low on disk space: 91% of / is used, 4.1G free

- *From:* [scripts/check_resources.sh](../scripts/check_resources.sh), every 5 min.
- *When:* `/` is ≥ 90% full, or ≤ 10% of RAM is available. Reminds every 6 h while it lasts.
- *Then:* **✅ The VPS has enough disk space again: …** once it's fine.

#### 🌐 The ngrok tunnel is down

> @error ping 🌐 The ngrok tunnel is down (for 5 min), so IreBot's public URL doesn't work. ngrok.service is active: `journalctl -u ngrok -e`

- *From:* [scripts/check_tunnel.sh](../scripts/check_tunnel.sh), every 5 min. It asks the ngrok agent's local API (`127.0.0.1:4040/api/tunnels`) for its https tunnel.
- *When:* no tunnel on two checks in a row, so a restart of ngrok doesn't alert. Reminds every 6 h while it lasts.
- *Then:* **✅ The ngrok tunnel is back: <url>**.

#### 🔐 Security updates stuck

> @error ping ⚠️ 12 security update(s) on the VPS aren't installed: is unattended-upgrades broken? (for 8 days)

- *From:* [scripts/check_updates.sh](../scripts/check_updates.sh).
- *Why it exists:* automatic updates once failed silently for about 3 years, while their job kept reporting success.
- *When:* security updates have been pending for 7 days. Reminds daily. *Then:* ✅ "The VPS's security updates are installed."
- The bots' images get their updates separately: every deploy, and a weekly rebuild, pulls the newest Python base image.

#### 🔁 Monthly reboot

> 🔁 Monthly reboot for the updates (`linux-image-6.8.0-1020-oracle`, …): back in a minute or two.

> ✅ The VPS is back up, the reboot took 41 s.

- *From:* [ext/cleanup.py](../ext/cleanup.py), no ping: it's planned. See the nightly housekeeping below for when it runs and when it waits.

#### 🔁 Reboot needed

> @error ping ⚠️ The VPS still needs a reboot to finish installing updates, the monthly one didn't happen (LalaBot's log says why): `/reboot` (for 35 days)

- *From:* the same script. Ubuntu creates `/var/run/reboot-required` when an update (usually a new kernel) needs a reboot, and rewrites it with each such update, so the script notes when it first saw the file (`state/vps-updates/reboot-since`). The alert fires 35 days after that: the monthly reboot should have happened by then. `journalctl -u lalabot --grep "monthly reboot"` says why it didn't.
- *Fix:* `/reboot` in Discord. *Then:* ✅ "The VPS is rebooted, the updates are in use."

### 🗓️ In #🦄errors, about scheduled jobs

> 🗓️ **Scheduled job problems** (more in /jobs), then one line per problem, e.g. "🔁 … failed 2×, retrying in 5 minutes"

- *From:* LalaBot's [ext/jobs.py](../ext/jobs.py), every 5 min.
- *When:* a job of a bot's scheduler (reminders, birthdays…) is overdue, stuck, failed twice, or was given up on. Each problem is reported once while it lasts, also across LalaBot's restarts, with buttons to retry, clear or delete it.

### 💓 In #🦄errors, from healthchecks.io

#### 💓 A bot's healthcheck is down

> "AluBot is DOWN", later "AluBot is UP" (one check per bot)

- The bot stopped pinging for 9+ minutes. It's either not running, or running but unhealthy: each bot only pings when its connections work (see "What each bot's healthcheck checks" below).
- If there's no 💥 alert next to it, the process is still running and something is disconnected. `/tail <bot>` shows what.
- **All of them down at once** = the VPS itself is down or offline.

#### 💾 The backup healthcheck is down

> "Database backup is DOWN"

- Either the daily backup failed (LalaBot pinged `/fail`), or no backup happened for 26 hours (LalaBot was down at 18:05 UTC).

### 📧 By email / the healthchecks.io app

#### 🩺 The monitoring healthcheck is down

> "VPS monitoring is DOWN"

- `ping_monitoring.sh` stopped pinging, or pinged `/fail`. Possible causes:
  - the timer stopped
  - an earlier check script failed (a failing step skips the rest, including the ping)
  - the Discord webhook was deleted or its token changed (the ping body says so)
- In that state, the alerts above can't reach Discord, which is why this check notifies elsewhere.
- *Look at:* `make monitoring`, `journalctl -u vps-resources -e`.

### 💬 Elsewhere in Discord

- **LalaBot's status light**: 🟢 online "All 4 bots up", 🟡 idle "… (re)starting", 🔴 Do Not Disturb "… down". Updated every minute.
- **#spam**: "✅ … is up on `<commit>`" from each bot (and LalaBot, posting with its own name and avatar) every time it gets ready. After a deploy it confirms the new commit runs; seeing it repeatedly *without* a deploy means a bot keeps restarting.
- **Backups forum post**: a `.sql` file every day at 18:05 UTC. On failure: "❌ Daily database backup failed, see `/journal lalabot`." with a ping.
- **Weekly report forum post**: every Monday 09:00 UTC, each bot's uptime %, downtime, crashes, auto-restarts and starts over 7 days, plus VPS reboots and the updates waiting for `sudo apt upgrade`.
- **After `/reboot`**: "✅ The VPS is back up, the reboot took N s." in the channel where I ran it (after the monthly reboot: in #errors).
- **Each bot's error webhook**: exceptions that *don't* kill the bot (a failed command, a broken task) go to #🦄errors through `shared`'s `ErrorNotificationManager`, each bot through its own webhook, so the sender name tells them apart (a test bot only logs them). That's separate from this setup but covers the "running, but something inside failed" case.

### 💜 In Twitch chat

- **"I reloaded myself - commit: …"**: IreBot says this in my chat every time it gets ready, the same idea as the #spam posts.

### 📱 Outside Discord

- **GitHub mobile notifications** when a deploy fails.

---

## 🎬 What happens, step by step

### 💥 A bot crashes

Say IreBot raises an unhandled exception at 12:00:00.

1. **12:00:00** The Python process exits with code 1. The traceback is in the journal (`journalctl -t irebot`).
2. **12:00:00** The Docker daemon reports `die` with exit code 1. No `kill` came before it, so LalaBot's watcher, which follows `docker events`, knows it's a crash. It appends the event to its history file.
3. **12:00:00** The restart policy: Docker starts the container again within a fraction of a second (`start`). LalaBot's status light turns 🟡.
4. **12:00:02** LalaBot waits 2 s (journald may still be writing the last lines), takes the last 60 journal lines, and posts the 💥 alert through the webhook, with the buttons and the error ping. No alert for this bot in the last 30 min, so it isn't throttled.
5. **12:00:40** IreBot is ready again and the healthcheck says `healthy`. The status light turns 🟢.
6. **12:05–12:06** It's been healthy for 5 minutes since the crash: "✅ back up".
7. healthchecks.io probably never notices: IreBot was down for well under a minute, inside the 9-minute grace.

If I tap **🔄 Restart** on the alert: LalaBot replies "`docker restart irebot`… started 5 seconds ago" right away, behind a spinning loading emoji and with a Discord timestamp that keeps counting up, and edits it to "✅ … is healthy after 15 s." once the healthcheck passes (it waits up to 10 minutes). **📓 Tail** shows the last journal lines, **📁 Journal** sends the last 5000 lines as a file.

If LalaBot itself was down at 12:00 (a deploy, say): once it's back, it asks Docker for the events since the last one it recorded and posts the alert then, saying when the crash happened.

### 🔁 A crash loop

The bot crashes every few seconds (e.g. a missing database table on startup).

- Docker keeps starting it, with a growing pause: 100 ms, then double each time, up to a minute. The pause resets once the bot stays up for 10 s.
- The first crash alerts as above.
- Each next crash within 30 min only increments the "suppressed" counter. No message.
- After 30 min, the next crash alerts again: "…, plus 87 more failure(s) since the previous alert".
- Once I fix it and the bot stays healthy for 5 minutes: "✅ back up, after N more failure(s) since the last alert". That message also resets the counter, so the next alert doesn't count them twice.
- The weekly report shows the real total, e.g. "💥 1557 crashes".

### 🧊 A bot freezes

1. Something blocks AluBot's event loop. The bot looks alive (the process runs) but does nothing.
2. Its `watchdog_loop` task can't run: the health file stops being touched, and the healthcheck task can't ping healthchecks.io.
3. **120 s** after the last tick, the freeze thread dumps every thread's stack into the journal and exits with code 70.
4. From here it's the crash story: 💥 "froze: its event loop was stuck for 2 minutes", Docker starts it again, ✅ back up. The dumped stacks in the alert's log lines show where it hung.

(The healthcheck would call it `unhealthy` after about 2.5 minutes, which also alerts, but the freeze thread usually gets there first.) For LalaBot, systemd's watchdog does the same job: after 120 s without `WATCHDOG=1` it kills LalaBot, and the script alerts with `result=watchdog`.

### 🔌 A bot runs but is disconnected

E.g. Discord's gateway drops and the library keeps failing to reconnect, or the database stops answering.

1. The process is fine and its event loop turns, so Docker sees nothing wrong and there's no 💥.
2. The bot's healthcheck loop (every 5 min) checks its connections and **skips the ping** when one is down, logging "Healthcheck: skipping the ping, …".
3. After 9+ min without pings, healthchecks.io: "AluBot is DOWN".
4. When it reconnects, the next ping turns it "UP".

### 🌑 The whole VPS goes down

Nothing on the VPS can send anything, so the webhook alerts can't come. But every healthchecks.io check stops getting pings: within ~10–15 min, every bot, the monitoring check and later the backup check go DOWN. That pattern means "the VPS is gone". Check the Oracle Cloud console. After it boots, everything starts by itself: systemd starts Docker and LalaBot, Docker starts the containers it ran before (`unless-stopped`), and healthchecks.io reports them UP again.

### 🚀 A deploy

Pushing to `main` in a main bot's repo runs its GitHub Actions workflow, `.github/workflows/deploy.yml`:

1. **`check`**, on GitHub's machine: install the exact locked dependencies, then the linter (Ruff), the format check, the type checker (ty) and the tests (pytest, including the SQL check against a throwaway PostgreSQL); AluBot also imports every extension. A broken commit stops here.
2. **`build`**, on GitHub's ARM machine (the VPS is ARM too, so no emulation): build the image (its `commits.txt` lists the last 10 commits, for the bot's "is up" post and AluBot's `/bot source`: the image has no `.git`) and push it to **ghcr.io**, GitHub's image registry, as `ghcr.io/aluerie/<bot>:<commit>`. The packages are public, like the repos. Layers that didn't change come from GitHub's build cache.
3. **`deploy`**, over SSH on the VPS: download this commit's `compose.yml` into the bot's folder (from raw.githubusercontent.com: the folder has no checkout), `docker pull` the new image, tag it `latest` (so `latest` on the VPS is always what's deployed), then `docker compose up -d --wait`: it replaces the container and **waits until the new one is healthy**, so a bot that crashes on startup fails the deploy. Finally it removes this bot's images that are older than a week and unused; LalaBot's nightly cleanup also removes the unused ones older than a day, so a busy day of deploys doesn't leave gigabytes behind.
4. A failed job = a GitHub notification on my phone.

A deploy stops the old container with a `kill` first, so no crash alert. Only one deploy per repo runs at a time. The workflow also runs **weekly** (Monday morning), to pick up the Python base image's security updates. The image's timestamps come from the commit (`SOURCE_DATE_EPOCH`), so a rebuild with an unchanged base image gives the identical image, and the bot isn't restarted for nothing.

**Rolling back**: ghcr.io keeps every commit's image. Pull an older tag, tag it `latest`, `docker compose up -d` (the exact commands are at the top of each `compose.yml`).

**`/versions`** checks that a deploy landed: each image carries its commit as a label (`org.opencontainers.image.revision`), and LalaBot compares the running container's with GitHub's `main`.

LalaBot deploys the old way (`.github/workflows/deploy.yml`): `check`, then over SSH `git pull`, `uv sync --no-dev`, `sudo systemctl daemon-reload`, `sudo systemctl restart lalabot`, which waits for `READY=1`.

### 💾 The daily backup

1. **18:05 UTC**: LalaBot's `daily_backup` loop runs `pg_dump -f <temp file> alubot`.
2. `check_dump()` refuses dumps under 100 KB or without the line `-- PostgreSQL database dump complete` at the end. `pg_dump` has once "succeeded" with a 0-byte file.
3. The `.sql` file is posted to the backups post in the bot-feeds forum.
4. LalaBot pings the backup healthcheck. On any failure: it pings `<url>/fail` and posts "❌ Daily database backup failed" with a ping.
5. `/backup` does the same on demand (without the healthcheck ping when run in dev).

### 🌙 A night of housekeeping

Every night at **03:00 UTC** LalaBot's `daily_cleanup` loop ([ext/cleanup.py](../ext/cleanup.py)) runs three steps.
Each has its own `try`, so a failing one is logged (and posted to #errors) without stopping the next. It runs over
an hour before the Monday rebuilds (04:17 UTC), so the two never overlap.

**1. Prune the bots' old images, every night.** Every deploy and weekly rebuild pulls a new image and leaves the old
one behind. Before the first prune, 6 of the 7 GB of images were unused.

- For each container bot, LalaBot runs `docker image prune --all --force` with two filters:
  - `label=org.opencontainers.image.source=https://github.com/Aluerie/<repo>`: only that bot's images;
  - `until=24h`: only images older than a day.
- `prune` never touches an image a container uses, so the running one, and its `latest` tag, stay.
- Never touched: volumes, other images, and the VPN's image, which is built on the VPS and exists nowhere else.
- A rollback can still pull an older image: ghcr.io keeps the last 10.
- `/vps` shows how much space the unused images take between two nights.

**2. Rebuild the VPN, on the 1st of the month.** The AmneziaWG VPN (the way into the VPS from Russia) runs in a
container whose image is built *on the VPS* (`~/amneziawg`): no registry has an arm64 AmneziaWG image. So nothing
else ever updates it, and its Alpine base would slowly go stale.

1. The running image is tagged `amneziawg:previous`. Docker's containerd image store deletes an image as soon as its
   last tag moves, so without this tag the old image would be gone after the build.
2. `docker compose build --pull --no-cache`:
   - `--pull` gets the newest `alpine:3.24` and `golang:1.27-alpine3.24`, tags that float on the patch version;
   - `--no-cache` gets the newest Alpine packages.

   Then the build cache is removed (mostly the Go toolchain): the next rebuild uses `--no-cache` anyway.
3. If the image didn't change, that's it ("unchanged", only logged).
4. Otherwise `docker compose up -d` recreates the container. The tunnels drop for a few seconds; clients reconnect
   by themselves.
5. 15 s later, `awg show awg0 listen-port` must answer with a port.
   - **Yes:** 🛡️ "The VPN's monthly rebuild: rebuilt and recreated, `awg0` is up" in #errors. `previous` stays, for
     a manual rollback.
   - **No:** `previous` is tagged back as `amneziawg:local`, the container recreated from it, and the error posted
     to #errors.

The AmneziaWG versions themselves stay pinned in the Dockerfile's `ARG`s. A new version is a manual change, which
`/vps` and the weekly report point out ([ext/utils/vpn.py](../ext/utils/vpn.py) compares the pins with the repos'
newest tags).

**3. Reboot the VPS, once a month, from the 15th.** unattended-upgrades installs updates every day, kernel ones
included, but never reboots. So a new kernel waits in `/var/run/reboot-required` until someone reboots, and a VPS
that hasn't rebooted for months has never tried its pile of changes together at boot.

- From the 15th, when `/var/run/reboot-required` exists, LalaBot reboots, unless one of these says "not tonight"
  (`reboot_skip_reason()`):

  | Skip reason | Why |
  | --- | --- |
  | The VPS already booted since the last 15th | That boot (a `/reboot`, too) counts as this month's |
  | It's the VPN's rebuild night (the 1st) | One change a night: a problem after it points at one of them |
  | The newest update needing it is under a day old | A chance to look at it first. The file's own time is the newest update's |
  | A bot isn't up | Rebooting on top of a problem hides it; that bot may also be stopped on purpose |
  | A container crashed in the last day | The same: the crash should be looked into first |

- A skip is only logged (`No monthly reboot tonight: …`), and the next night tries again. If it keeps skipping,
  `check_updates.sh` alerts once a reboot has been pending for 35 days.
- When it goes ahead: "🔁 Monthly reboot for the updates (`linux-image-…`): back in a minute or two." in #errors.
  Then the same path as [`/reboot`](#-reboot): the marker file, `sudo systemctl reboot`, and "✅ The VPS is back up"
  in #errors after the boot.
- It's the last step because it ends with LalaBot stopping.

If LalaBot is down at 03:00, that night's steps are simply skipped. The prune and the reboot catch up the next night;
the VPN's rebuild waits for the next 1st.

### 🔁 `/reboot`

1. `/reboot` shows "Reboot the VPS?" with **Reboot** / **Cancel** buttons (only I can press them; they expire after a minute).
2. **Reboot**: LalaBot writes `~/LalaBot/state/reboot.json` (the channel and the time), then runs `sudo systemctl reboot` ([ext/utils/reboot.py](../ext/utils/reboot.py)).
3. systemd stops LalaBot and the Docker daemon, which stops every container cleanly (no crash alerts), reboots, and starts everything again.
4. When LalaBot is back online, it finds the marker file, posts "✅ The VPS is back up, the reboot took N s." in that channel, and deletes the file.

LalaBot stops before Docker, so its history file never sees the containers' stops during a reboot: the weekly report counts those ~40 seconds as uptime.

The monthly reboot ([ext/cleanup.py](../ext/cleanup.py)) goes the same way, with no channel in the marker: both its messages go to #errors.

---

## 🖥️ Where things are on the VPS

| Path | What |
| --- | --- |
| `~/AluBot`, `~/Dota2Bot`, `~/IrenesBot` | only `compose.yml` (the deploy updates it) and `.env`: the code is in the image. Not checkouts; the folder's name is the compose project's |
| `~/LalaBot` | LalaBot's checkout, which it runs from (its own `.venv`, installed without uv's cache so `~/.cache/uv` stays empty), and the scripts |
| `~/amneziawg` | the VPN (AmneziaWG): its `Dockerfile` and `compose.yaml`, built on the VPS, and `config/` with its keys. Rebuilt monthly by [ext/cleanup.py](../ext/cleanup.py) |
| `/etc/apt/apt.conf.d/52housekeeping` | unattended-upgrades also removes unused dependencies (old kernels it already does), and apt empties its download cache weekly. snap keeps 2 revisions per snap (`snap set system refresh.retain=2`) |
| `/etc/systemd/system/lalabot.service`, `vps-resources.{service,timer}` | symlinks to the files in `~/LalaBot` |
| `/etc/systemd/system/{alubot,dota2bot,irebot}.service` | links to `/dev/null`: the masked old units |
| `~/<Bot>/.env` | each bot's secrets, including its `HEALTHCHECK_URL`; LalaBot's also has the backup check's |
| `~/LalaBot/state/` | everything else LalaBot and its scripts keep: the alerts' webhook URL and the monitoring check's URL (secrets), the container history, which alerts were sent, the `/reboot` marker. [state/README.md](../state/README.md) lists every file |
| `/var/log/journal/` | the journal: all logs |
| `/var/run/reboot-required` | exists when installed updates need a reboot |

The `ubuntu` user can read the whole journal without `sudo` (it's in the `adm` group) and use Docker (the `docker` group). `systemctl restart/start/stop/reboot` need `sudo`; `ubuntu` has passwordless `sudo`.

---

## 📁 File by file

Every file of this repo, what it does and what's inside: [files.md](files.md).
How the code fits together (startup, commands, buttons, loops, errors): [code.md](code.md).

---

## 📁 The other bots

Each of AluBot, Dota2Bot and IreBot has the same pieces:

1. **`Dockerfile`, `compose.yml`, `compose.dev.yml`** and **`.github/workflows/deploy.yml`** in its repo (see the Docker background and the deploy walkthrough).
2. **`notify_ready()` + `watchdog_loop()`** from `shared.runtime`: the health file for Docker's healthcheck, and the freeze thread.
3. **A healthcheck loop** pinging the bot's `HEALTHCHECK_URL` (from its `.env`) every 5 min, only in prod (`BOT_ENV=prod`, set in `compose.yml`), and only when healthy.

### 🔍 What each bot's healthcheck checks

| Bot | Pings only if… | Where |
| --- | --- | --- |
| AluBot | Discord gateway connected (`ws.open`) and the database answers `SELECT 1` | `src/ext/dev/dev.py`, `healthcheck` |
| Dota2Bot | Steam socket open, the Game Coordinator ready, and the database answers. Waits for the Game Coordinator before the first check. | `src/ext/health.py` |
| IreBot | every Twitch EventSub conduit websocket connected, and the database answers | `src/ext/dev/reload.py`, `heartbeat_task` |
| LalaBot | Discord ready and the gateway connected (no database) | [ext/health.py](../ext/health.py) |

### 🧩 `shared`

The [Shared-Bot-Utilities](https://github.com/Aluerie/Shared-Bot-Utilities) repo, the `shared` package, installed from a checkout next to each bot's folder (`../Shared-Bot-Utilities`). The image build copies it in, so a change to `shared` reaches a bot with that bot's next deploy. The parts that matter here:

- `runtime.py`: `is_prod` (`BOT_ENV=prod`), `notify_ready` (the health file), `watchdog_loop` (the health file's touches and the freeze thread), `run_until_sigterm`, `request_restart`.
- `gh.py`: the commits for the "is up" posts, from the image's `commits.txt` (written by the Dockerfile's `commits` stage), or from the checkout's `.git` in dev.
- `concepts/db.py`: `create_pool(…, application_name=…)`. Each bot names its database connections, so `/db` shows them per bot. Each pool keeps 2 connections open and opens up to 10.
- `concepts/logs.py`: loguru setup. Logs go to the console only, which in Docker means the journal.
- `concepts/error_notifications.py`: `ErrorNotificationManager`, which sends exceptions to the bot's error webhook.

LalaBot doesn't use `shared`: it's a plain discord.py bot, so it stays small and independent. It copies what it needs instead: `run_until_sigterm` and the loguru setup.

---

## 🔄 From systemd to Docker: what replaced what

For reading old notes, or for LalaBot, which still runs the left column:

| systemd service | Docker container |
| --- | --- |
| `Type=notify` + `READY=1` | the image's `HEALTHCHECK` on the health file; `docker compose up --wait` waits for it |
| `WatchdogSec=120` | the bot's freeze thread exits with code 70, and Docker restarts containers that exit |
| `Restart=always` | `restart: unless-stopped` (with Docker's own growing pause between restarts) |
| `ExecStopPost=notify_failure.sh` | LalaBot's `ext/containers.py`, which follows `docker events` |
| `check_recoveries.sh` | the same cog: "✅ back up" after 5 healthy minutes |
| the journal (`-u alubot`) | the `journald` log driver: `journalctl -t alubot` or `journalctl CONTAINER_NAME=alubot` |
| systemd's messages, for `/report` | `~/LalaBot/state/container-events.jsonl`, written by the same cog |
| `sudo systemctl restart` | `docker restart` (no sudo) |
| a checkout, `git pull` + `uv sync` + `systemctl restart` | only `compose.yml` + `.env` on the VPS; an image built on GitHub, pulled from ghcr.io, `docker compose up --wait` |
| `Environment=` in the unit | `environment:` in `compose.yml` |

---

## 🧰 Cheat sheet

### 💬 From Discord (LalaBot)

| I want to… | Use |
| --- | --- |
| see if everything is up | LalaBot's status light, `/status` |
| see why a bot crashed | the 💥 alert's log lines, **📓 Tail**, `/tail <bot>` |
| find something in the logs | `/grep <bot> <pattern> [since]` |
| get the full log | **📁 Journal**, `/journal <bot> [lines]` |
| restart a bot | **🔄 Restart**, `/restart <bot>` |
| check the server | `/vps` |
| check the database | `/db` |
| check reminders, birthdays and other scheduled jobs | `/jobs` |
| check deploys landed | `/versions` |
| see the week | `/report [days]` |
| back up now | `/backup` |
| reboot the server | `/reboot` |

### 💻 From a terminal

```sh
make monitoring
```

```sh
ssh vps docker ps
```

```sh
ssh vps journalctl -t alubot -e
```

```sh
ssh vps cat LalaBot/state/container-events.jsonl
```

```sh
ssh vps journalctl -u vps-resources -e
```

To see a crash alert for real (it pings the error role; Docker restarts the bot right away). The bot's Python process is killed from outside Docker, so there's no `kill` event and it counts as a crash; `docker kill` would count as a stop:

```sh
ssh vps 'kill -9 $(docker top dota2bot -o pid,args | awk "/python src/ && !/docker-init/ {print \$1}")'
```

---

## 🤔 Why it's built this way

**What it replaced.** Until November 2026, LalaBot itself watched the other bots: every 15 minutes it checked AluBot's Discord status and IreBot's heartbeat messages, and posted into a channel. On 2026-11-25, IreBot crash-looped for about 4 hours (a missing database table, about 1,480 restarts) and I heard nothing:

- LalaBot had lost access to its alert channel on 2026-10-19, so every alert since then had failed with `403 Missing Access`, visible only in its own log.
- Its `systemctl is-active` check said IreBot was fine, because a service that keeps restarting looks active.
- The deploy reported success, because `Type=simple` counts a service as started as soon as its process exists.

Everything below follows from that.

- **Outside the bots, layered.** A bot can't report its own crash or freeze, so Docker (or systemd) handles the process, LalaBot and the scripts handle the messages, and healthchecks.io handles "nothing at all arrives". Each layer covers the blind spot of the previous one.
- **Alerts that don't need what failed.** The scripts that watch LalaBot and the server need nothing but `curl` and the network. The container alerts do need LalaBot: that's the trade-off of Docker, which has no `ExecStopPost`. It's covered from two sides: LalaBot catches up on the events it missed after a restart, and healthchecks.io reports a bot that stays down, as well as LalaBot itself being down.
- **Pings only when healthy.** A process that's running but disconnected is the hardest failure to notice. Making the ping conditional turns it into a normal "pings stopped" alert.
- **Throttling plus a recovery message.** A crash loop shouldn't flood the channel, but I still want to know how many crashes there were and when it's over.
- **Monitoring the monitoring.** Alerts that fail silently are worse than none, so the alerting path itself pings healthchecks.io, which notifies me through a different channel.
- **An explicit prod switch.** Running a bot in dev must not ping prod's healthchecks (that would hide an outage) or post backups. AluBot, Dota2Bot and IreBot check `BOT_ENV=prod`, which only their `compose.yml` sets. LalaBot uses `is_systemd_service()` (systemd sets `INVOCATION_ID` for every service).
- **Docker for the bots.** An image is the same everywhere (dev, the VPS, a rollback), carries its exact dependencies, and is built on GitHub instead of on the server. And I wanted to learn it.
- **systemd for LalaBot.** The watcher shouldn't depend on the thing it watches, and LalaBot needs the host itself: `systemctl reboot`, the journal, `apt`, the scripts' state.

## 🕳️ What's not covered

- **ngrok's side of the tunnel**: `check_tunnel.sh` sees whether the agent on the VPS has its tunnel, not whether the public URL works from outside (an outage at ngrok, or the free plan's limits). Checking that from the VPS would spend the free plan's requests every 5 minutes.
- **Twitch problems behind connected sockets**: IreBot's healthcheck only sees that its conduit websockets are connected. An expired token or a broken EventSub subscription can leave them connected while no events arrive, and nothing notices until a command or alert doesn't work.
- **Container events while both LalaBot and Docker restart**: the Docker daemon keeps events only in memory, so a crash right before a Docker restart, while LalaBot is down, is lost. healthchecks.io still reports a bot that stays down. The same goes for the containers' stops during a reboot (see `/reboot`).
- **healthchecks.io or Discord being down**: then I don't get the alerts that go through them.
- **Backups only live in Discord.** There's no second copy elsewhere.
- **PostgreSQL** runs on the VPS itself, not in Docker; moving it is an idea in TODO.md.
