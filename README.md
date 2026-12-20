# 🤖 LalaBot

A small Discord bot that looks after my other bots on the VPS
([AluBot](https://github.com/Aluerie/AluBot), IreBot, Dota2Bot),
so I can manage them from Discord, e.g. restart one from my phone when it is broken.

## 🎮 Commands

All of them are owner-only.

Each bot runs either as a systemd service (LalaBot) or as a Docker container (AluBot, Dota2Bot, IreBot),
set by `kind` in [ext/utils/const.py](ext/utils/const.py); the commands work the same for both.

* `/restart <service>`, `/start <service>`, `/stop <service>` — run `sudo systemctl` on a bot's service,
  or `docker` on its container (and wait until its healthcheck says it's ready).
  LalaBot can only be restarted from Discord: once stopped, nothing could start it back.
* `/status` — whether each bot is running, since when, and how many times systemd or Docker auto-restarted it,
  with a 🔄 Restart button next to each bot, and healthchecks.io's view of every check
  (once `HEALTHCHECKS_API_KEY`, a read-only key, is in `.env`).
* `/tail <service> [lines]` — the latest lines of a bot's journal, right in the chat as a code block.
* `/journal <service> [lines]` — the latest lines of a bot's journal, as a file.
* `/grep <service> <pattern> [since]` — search a bot's journal, e.g. every `Traceback` of the last day;
  shows the newest matches and attaches all of them when they don't fit.
* `/versions` — the commit each bot runs (a container's: its image's revision label), and whether it's behind
  GitHub's `main`; for LalaBot also whether its checkout has local changes or it wasn't restarted since its last commit.
* `/vps` — the VPS's health: uptime, load, memory, disk, each bot's RAM and CPU, the disk space of Docker's images,
  pending updates (the security ones and, by name, the ones waiting for `sudo apt upgrade`), whether it needs a reboot, failed systemd units, PostgreSQL clusters, the ngrok tunnel,
  when the VPN's image was built and whether AmneziaWG has a newer version, and whether the monitoring checks below pass.
* `/reboot` — reboot the VPS after a confirmation button; LalaBot says when it's back and how long it took.
  It rarely needs one: the VPS reboots by itself once a month for its updates (see Housekeeping below).
* `/report [days]` — every bot's uptime, crashes and restarts, and the VPS's reboots, over the last days (7 by default),
  and the updates waiting for `sudo apt upgrade`.
  It's also posted to its forum post every Monday at 09:00 UTC, once `WEEKLY_REPORT_THREAD_ID` is set.
* `/db` — the database's size, connections, biggest tables, queries or transactions running for over a minute,
  tables waiting for a vacuum, and its last backup.
* `/jobs [upcoming]` — every bot's scheduled jobs (reminders, birthdays...): how many of each kind, the next ones,
  how the last 24 hours of runs went, and the ones with problems (stuck, overdue, retrying or given up on),
  with ▶️ Retry now, 🧹 Clear or 🗑️ Delete buttons.
  In prod, LalaBot also checks every 5 minutes and posts new problems to the VPS alerts channel, with the same buttons.
* `/alertwebhook` — create LalaBot's own webhook in the current channel and make the VPS alerts post through it.
  Only alerts through LalaBot's webhook can have working buttons (see below).
* `/backup` — back up the VPS PostgreSQL database right now.
  It also happens on its own every day at 18:05 UTC.

## 🗂️ Bot-feeds forum

Whatever LalaBot posts on its own (database backups, the weekly report) goes to a forum channel,
one post per feature, so features don't need a channel each.
Each post is created by hand, and its thread ID goes into [ext/utils/const.py](ext/utils/const.py).
LalaBot needs these permissions in the forum: View Channel, Send Messages in Posts, Attach Files
and Read Message History (`/db` looks up the last backup).

## ⚙️ Config

Copy [.env.example](.env.example) to `.env` (git-ignored) and fill in the values. `make scp` copies it to the VPS.

## 🩺 Monitoring

The full explanation, with every notification, step-by-step walkthroughs and every file, is in
[docs/how-it-works.md](docs/how-it-works.md).

A bot can't report its own crash, so the monitoring lives outside the bots it watches:

* **healthchecks.io** — every bot (AluBot, IreBot, Dota2Bot, LalaBot) pings its own check every few minutes while it's healthy.
  When pings stop (bot down, stuck, disconnected, or the whole VPS down), healthchecks.io notifies me.
  LalaBot's check URL goes into `.env` as `HEALTHCHECK_URL`.
* **systemd `ExecStopPost=`** — [scripts/notify_failure.sh](scripts/notify_failure.sh) posts to a Discord webhook
  right away whenever a service crashes, gets killed by the watchdog, or fails to start,
  with the service's last log lines (usually the traceback) in the message,
  and 🔄 Restart, 📓 Tail and 📁 Journal buttons that LalaBot handles (when the webhook is LalaBot's, from `/alertwebhook`).
  The webhook URL lives on the VPS in `~/LalaBot/state/alert-webhook-url`.
  A crash loop only posts once per 30 minutes per service, counting the failures in between.
  Once a crashed service has run steadily for 5 minutes, [scripts/check_recoveries.sh](scripts/check_recoveries.sh)
  (run by `vps-resources.timer`) posts "✅ back up", with how many more failures there were since the alert.
* **`docker events`** — the same for the bots in Docker containers, from LalaBot itself
  ([ext/containers.py](ext/containers.py)): it follows their events, posts a crash alert (with the same buttons and
  throttling) when a container exits by itself with an error, runs out of memory or turns unhealthy, and "✅ back up"
  after 5 healthy minutes. A `die` with a `kill` before it is a stop someone asked for (`docker stop`, a deploy), not
  a crash. dockerd keeps events only in memory, so LalaBot records them in `~/LalaBot/state/container-events.jsonl`
  for `/report`, and after its own restart it catches up on the events it missed.
* **systemd watchdog** — with `Type=notify` + `WatchdogSec=`, a bot whose event loop gets stuck is restarted automatically.
  A container has no watchdog: the bot's own freeze guard (`shared.runtime`) exits with code 70 instead,
  and Docker's `restart: unless-stopped` starts it again. Docker never restarts an *unhealthy* container by itself.
* **Disk space and memory** — `vps-resources.timer` runs [scripts/check_resources.sh](scripts/check_resources.sh)
  every 5 minutes, which posts to the same webhook when `/` is 90%+ full or less than 10% of RAM is available,
  reminds every 6 hours while it lasts, and posts again once it's fine.
* **The ngrok tunnel** — the same timer runs [scripts/check_tunnel.sh](scripts/check_tunnel.sh), which asks
  the ngrok agent for its tunnel (IreBot's public URL) and posts when it's been down for two checks in a row,
  reminds every 6 hours, and posts again once it's back.
* **Updates** — the same timer runs [scripts/check_updates.sh](scripts/check_updates.sh), which posts when security
  updates have been pending for a week (so unattended-upgrades is broken) or the VPS has needed a reboot for 35 days
  (so the monthly reboot below didn't happen).
  unattended-upgrades installs only security updates: Docker, ngrok and Ubuntu's other updates wait for a manual
  `sudo apt upgrade`, which the weekly report lists by name every Monday.
* **The monitoring itself** — the timer's last step, [scripts/ping_monitoring.sh](scripts/ping_monitoring.sh),
  pings a healthchecks.io check whose URL lives on the VPS in `~/LalaBot/state/monitoring-healthcheck-url`.
  A failed step skips it, and it pings `/fail` when the Discord webhook is gone, so a broken timer, check or webhook
  gets noticed. This check notifies by email or the healthchecks.io app, since the webhook may be what's broken.
* **Database backups** — after every successful backup LalaBot pings a daily healthchecks.io check
  (`BACKUP_HEALTHCHECK_URL` in `.env`), and pings its `/fail` URL when the daily backup fails.
  So healthchecks.io alerts both on a failed backup and on a day without one.
* **Housekeeping** — every night at 03:00 UTC LalaBot removes the bots' images no container uses
  that are older than a day ([ext/cleanup.py](ext/cleanup.py)); ghcr.io keeps the last 10 for a rollback.
  On the 1st of every month it also rebuilds the VPN's image (built on the VPS, so nothing else updates it) on the newest
  Alpine and Go, and goes back to the old image if the VPN doesn't come up. AmneziaWG's own versions are pinned in
  `~/amneziawg/Dockerfile`: `/vps` and the weekly report say when GitHub has a newer tag. Dependabot opens a monthly pull request
  with LalaBot's package and GitHub Actions updates.
  From the 15th of every month it reboots the VPS when installed updates (usually a new kernel) wait for a reboot,
  which unattended-upgrades never does by itself. It posts "🔁 Monthly reboot" in #errors and "✅ back" after the boot.
  It waits a night while the update is less than a day old, a bot isn't up or a container crashed in the last day,
  and tries again every night until it reboots; a `/reboot` since the 15th counts as that month's.
* **LalaBot's Discord status** — every minute LalaBot checks the bots (itself included) and shows the result
  in its status: 🟢 online "All 4 bots up", 🟡 idle while one is (re)starting, 🔴 Do Not Disturb when one is down.
* **Alert senders** — every kind of alert above posts through the webhook under its own name and avatar
  (🚑 LalaBot · Crashes, 💾 LalaBot · Disk & RAM, 📦 LalaBot · Updates, 🗓️ LalaBot · Jobs, 🐛 LalaBot · Errors),
  listed in [ext/utils/alerts.py](ext/utils/alerts.py). The avatars are emojis on LalaBot's crimson,
  in [assets/avatars/](assets/avatars) (`make avatars` redraws them).
* **Check it all** — `make monitoring` shows whether every bot and the timer above are set up on the VPS.

## 📚 Docs

[docs/](docs/README.md) explains everything in detail:

* [how-it-works.md](docs/how-it-works.md): the whole setup that keeps the bots up, every alert and where it comes from.
* [code.md](docs/code.md): how the code works, from startup to a button click.
* [files.md](docs/files.md): every file, one by one.

## 🧪 Tests

```sh
uv run pytest
```

The deploy runs them too, with Ruff and ty, before it touches the VPS.
