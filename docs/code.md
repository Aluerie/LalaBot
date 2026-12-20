# 🐍 How LalaBot's code works

[how-it-works.md](how-it-works.md) explains the *system*: what watches the bots, and which alert comes from where.
This page explains the *code*: how LalaBot starts, what happens when you type a command or press a button,
what runs in the background, and how errors travel. [files.md](files.md) then describes every file one by one.

You need some Python. You don't need to know asyncio or discord.py: the first section covers the parts used here.

---

## 🧭 The shape of it

```mermaid
flowchart TD
    main["main.py<br/>the bot, startup, error replies"]
    ext["ext/*.py<br/>9 extensions (cogs):<br/>commands, loops, buttons"]
    utils["ext/utils/*.py<br/>helpers: parsing, formatting,<br/>running programs"]
    progs["programs on the VPS<br/>docker · systemctl · journalctl<br/>psql · pg_dump · apt · git · awg"]
    web["HTTP<br/>Discord · healthchecks.io<br/>GitHub API · ngrok's local API"]
    state[("state/<br/>small files LalaBot remembers")]

    main -- "loads" --> ext
    ext -- "imports" --> utils
    utils --> progs
    ext --> progs
    ext --> web
    utils --> web
    ext --> state
```

The code has three layers, and imports only go downwards:

1. **[main.py](../main.py)** creates the bot and loads the extensions. It holds almost no logic.
2. **[ext/](../ext/)**: each extension is one area (backups, containers, jobs, ...) and is the *glue*.
   It decides *when* something happens (a command, a loop, an event) and sends the result to Discord.
3. **[ext/utils/](../ext/utils/)**: the helpers. Most are **pure functions**: text in, text out, no Discord, no
   VPS. They parse `docker events` lines and build alert texts, for example. That's what the tests test.
   `ext/utils` never imports from `ext/`.

LalaBot does almost everything by **running programs** (`docker inspect`, `journalctl`, `psql`...), not through Python
libraries for Docker or PostgreSQL. [Why](#-talking-to-the-vps-programs-not-libraries) is further down.

---

## 📚 The ideas you need first

### ⏳ async in one minute

LalaBot is one Python process with one thread doing all the work. It still handles a slash command, a running
backup and the container watcher "at the same time", because they're **coroutines** (`async def`). Whenever one
waits for something (`await` a network reply, a program's output, `asyncio.sleep`), the **event loop** runs the
others in the meantime.

The catch: if code *doesn't* await (a long computation, or `time.sleep`), everything else stops with it, the
connection to Discord included. That's a **frozen** event loop, and the systemd watchdog is there to catch it
([below](#-starting-up-step-by-step)).

- `asyncio.create_task(coro)` starts a coroutine in the background and returns at once.
- `asyncio.run(coro)` (once, in `main.py`) starts the event loop.

### 🧩 The discord.py pieces used

| Piece | What it is | Where |
| --- | --- | --- |
| `commands.Bot` | The bot: the connection to Discord, plus a registry of commands and listeners | `LalaBot` in main.py |
| **Extension** | A module with an `async def setup(bot)` function; `bot.load_extension("ext.jobs")` imports it and calls `setup` | every `ext/*.py` |
| **Cog** | A class grouping commands, listeners and loops. `setup` adds it with `bot.add_cog(...)`; then discord.py calls its `cog_load()`, and `cog_unload()` when it's removed | one per extension |
| **Slash command** | `@app_commands.command()` on a cog method. Its docstring is the description Discord shows, the `Parameters` section the options' help | `/restart`, `/vps`... |
| **Interaction** | One use of a slash command or a button. It must be answered **within 3 seconds** (`interaction.response.send_message` or `defer`), then can be edited or followed up for 15 minutes | every command |
| **Ephemeral** reply | A reply only the user who asked sees (`ephemeral=True`). LalaBot uses it for secrets and errors | `/alertwebhook`, error replies |
| `interaction_check` | A cog method run before every command of the cog; returning `False` refuses it. LalaBot's say "only the owner" | every cog with commands |
| `tasks.loop` | A method run on a schedule: every N minutes, or at a time of day. `.start()` / `.cancel()`; `before_loop` waits for the bot to be ready | backups, reports, checks |
| `View` + `Button` | Buttons under a message. A plain `View` lives in memory, so its buttons die with a restart or a timeout | `ConfirmReboot` (/reboot) |
| `DynamicItem` | A button found by its **custom ID** (a regex template), not by a view in memory: works on old messages, after restarts, and on messages LalaBot didn't send itself | `AlertButton`, `JobButton` |
| `LayoutView` (Components V2) | A message made of components: a coloured `Container` holding `TextDisplay` blocks, `Separator`s and `Section`s (text with a button beside it) | `/status`, `/vps`, `/db`, `/jobs`, `/report` |
| **Webhook** | A URL that posts into one channel under any name and avatar. LalaBot creates its own (`/alertwebhook`), so alerts sent through it can carry buttons | every alert |
| Text command | `@commands.command()`, used as `@LalaBot sync`. Only one is left | `ext/cmd.py` |

### 🪵 loguru

Logging uses [loguru](https://github.com/Delgan/loguru) (`logger.info("Restarted {}", name)`, with `{}` placeholders).
Each module gets its own logger from `prefixed_logger("💾")`, so every line starts with that module's emoji and the
journal is easy to scan. discord.py's own `logging` records are routed into loguru too. Details:
[the error pipeline](#-when-something-goes-wrong).

### ⚙️ Settings

[settings.py](../settings.py) reads `.env` with pydantic-settings into one object, `env` (`env.DISCORD_TOKEN`,
`env.HEALTHCHECK_URL`...). An environment variable of the same name wins over the file. Only the token is required:
without it LalaBot stops at once with a clear error. [.env.example](../.env.example) documents every value.

Values that aren't secret (the owner's ID, forum post IDs, the bots) are constants in
[ext/utils/const.py](../ext/utils/const.py) instead.

### 🏠 Dev or prod?

`is_systemd_service()` ([ext/utils/systemd.py](../ext/utils/systemd.py)) is how the code tells prod from dev. systemd
sets `INVOCATION_ID` for every service it starts, so the variable means "LalaBot runs as `lalabot.service` on the VPS".

In dev the commands work, but nothing runs on its own: no loops, no container watcher, no healthchecks.io pings, no
alerts to #errors. Otherwise a LalaBot run in dev would post duplicate alerts, and its pings could hide an outage of
the real one.

---

## 🚀 Starting up, step by step

1. systemd starts `ExecStart=/home/ubuntu/LalaBot/.venv/bin/python main.py`
   ([lalabot.service](../lalabot.service)). It's the venv's Python directly, not `uv run`, so the bot is the main
   process, and systemd's signals and exit codes are the bot's own.
2. `asyncio.run(run_until_sigterm(run_bot()))`: start the event loop, and let `SIGTERM` stop the bot cleanly
   ([stopping](#-stopping)).
3. `run_bot()`: `setup_logging()`, then `async with LalaBot() as bot: await bot.start(token)`.
4. `LalaBot.__init__`:
   - **intents** (which events Discord sends): guilds and messages only;
   - **prefix**: a mention, so the text command is `@LalaBot sync`;
   - **command tree**: `LalaTree`, which answers errors (below);
   - **status**: "👀 Checking the bots…" in prod, until `ext.presence` sets the real one; "🛠️ Running in dev" in dev.
5. discord.py logs in, then calls **`setup_hook()`**, before the gateway connection opens:
   1. `sd_notify("READY=1")`: tells systemd the start worked (the unit is `Type=notify`, so
      `systemctl restart lalabot`, and with it the deploy, waits for this);
   2. starts `watchdog_loop()`: sends `WATCHDOG=1` every 60 s (half of `WatchdogSec=120`). If the event loop freezes,
      the pings stop, and systemd kills and restarts LalaBot;
   3. in prod, adds `ErrorAlertSink` to loguru: from now on every ERROR log line is also posted to #errors;
   4. logs which commit it runs (`git log -1`);
   5. loads the 9 extensions of `initial_extensions`. Each one's `setup()` adds its cog, and `cog_load()` starts the
      cog's loops (in prod) and registers its dynamic buttons.
      There's **no try/except** here on purpose: a broken extension crashes LalaBot, so the crash alert fires and
      systemd retries. Otherwise LalaBot would stay online and keep pinging healthchecks.io without its commands.
6. The gateway connects, and Discord sends READY: **`on_ready`** runs.
   - main.py posts "✅ LalaBot is up on `<commit>`" to #spam, only on the first `on_ready`
     (it fires again after every reconnect).
   - `Services.on_ready` checks for a reboot marker and posts "✅ The VPS is back up".
   - The loops, which wait in `before_loop` for `wait_until_ready()`, start ticking.
   - `Cmd.autosync` compares the slash commands with Discord's copy and syncs if they differ.

## 🛑 Stopping

A `systemctl stop/restart lalabot` (so every deploy) sends `SIGTERM`. By default Python dies on the spot, and no
`finally` or `async with` cleanup runs. `run_until_sigterm` instead turns `SIGTERM` into a cancellation of the bot's
task: `async with LalaBot()` closes the Discord connection, and the process exits with code 0.

systemd counts that as a clean stop. [scripts/notify_failure.sh](../scripts/notify_failure.sh) still runs
(`ExecStopPost=` runs after every stop), sees `SERVICE_RESULT=success` and posts nothing.

Any other end (an exception escapes, the watchdog kills it, the kernel's out-of-memory killer) is a failure:
`notify_failure.sh` posts 💥, and systemd starts LalaBot again after 30 s (`Restart=always`, `RestartSec=30`).

---

## 💬 The life of a slash command

Take `/restart alubot`:

```mermaid
sequenceDiagram
    participant U as You (Discord)
    participant B as LalaBot
    participant D as Docker
    U->>B: /restart service=alubot
    B->>B: on_interaction logs "Aluerie (312…) used /restart service=alubot"
    B->>B: Services.interaction_check: the owner? yes
    B->>U: "⏳ docker restart alubot… started 1 second ago" (within 3 s)
    B->>D: docker restart alubot (up to 10 min)
    D-->>B: exit code 0
    loop every 3 s
        B->>D: docker inspect alubot (health)
    end
    B->>U: edits the reply: "✅ docker restart alubot is healthy after 41 s."
```

1. **Logged.** `LalaBot.on_interaction` logs who used what, for every command and button. The journal is the trail
   of every restart and reboot.
2. **Checked.** The cog's `interaction_check` lets only `OWNER_ID` through. For anyone else discord.py raises
   `CheckFailure`, and `LalaTree.on_error` answers "Not for you" (only they see it). Commands are also registered with
   `default_permissions(manage_guild=True)`, so members without Manage Server don't even see them.
3. **Answered at once.** Restarting takes longer than the 3 seconds Discord waits, so `send_control` replies right
   away with a loading emoji and `<t:…:R>`: Discord renders that timestamp as a live "N seconds ago".
4. **Done.** `run_control` runs `docker restart alubot` through `shell.run` (systemd services get
   `sudo systemctl restart`), then `bots.wait_until_up` polls `docker inspect` until the container's healthcheck says
   healthy.
5. **Reported.** The reply is edited into ✅ or ❌, with how long it took and the command's output.
6. **Errors.** Anything the command raises reaches `LalaTree.on_error`. It answers "Something broke" with the
   exception (only you see it) and logs it at ERROR level, which posts it to #errors too.

`/restart lalabot` is special: the command kills LalaBot itself, so it says "bye" first and starts
`sudo systemctl restart lalabot` without waiting.

## 🔘 The life of a button click

The buttons under a 💥 crash alert are 🔄 Restart, 📓 Tail and 📁 Journal. LalaBot didn't necessarily send that
message: LalaBot's own crash alert comes from a shell script, `notify_failure.sh`. So no `View` in LalaBot's memory
knows these buttons. Instead:

1. Every button has a **custom ID** like `alert:restart:alubot`, set by whoever sent the alert (`ext/containers.py`,
   or the script's JSON).
2. `Services.cog_load()` registers `AlertButton`, a `DynamicItem`, with the template
   `alert:(?P<action>restart|tail|journal):(?P<service>…)`.
3. On a click, discord.py matches the custom ID against the registered templates, builds an `AlertButton` from the
   match (`from_custom_id`), runs its `interaction_check` (owner, known bot), then its `callback`. The callback calls
   the same `send_restart` / `send_tail` / `send_journal` as the slash commands.

So the buttons keep working on alerts from weeks ago and after any number of restarts.

**One condition:** Discord delivers clicks to the application that owns the webhook. Buttons only work on messages sent
through a webhook LalaBot created itself, which is why `/alertwebhook` exists.

`JobButton` ([ext/jobs.py](../ext/jobs.py)) works the same way, with `jobs:<retry|clear|delete|confirm>:<schema>:<id>`.
`ConfirmReboot` (the `/reboot` question) is the opposite: a plain `View` in memory that times out after a minute, which
is right for a "are you sure?".

---

## ⏰ What runs in the background

| What | Where | When | Prod only | If it fails |
| --- | --- | --- | --- | --- |
| systemd watchdog ping | `watchdog_loop`, [systemd.py](../ext/utils/systemd.py) | every 60 s | (no-op in dev) | can't fail; stopping = systemd restarts LalaBot |
| healthchecks.io ping | `Health.ping_loop`, [health.py](../ext/health.py) | every 5 min, only while connected to Discord | ✅ | warning in the log; healthchecks.io alerts after its grace time |
| Discord status light | `Presence.update_presence`, [presence.py](../ext/presence.py) | every minute | ✅ | logged → #errors, status "❔ Can't check the bots", retried next minute |
| Container watcher | `Containers.follow_events`, [containers.py](../ext/containers.py) | always: reads `docker events` line by line | ✅ | `docker events` restarted after 10 s; one bad line costs only itself |
| "✅ back up" posts | `Containers.check_recoveries` | every minute | ✅ | retried next minute |
| Job problems → alerts | `Jobs.alert_about_problems`, [jobs.py](../ext/jobs.py) | every 5 min | ✅ | logged → #errors; nothing marked as alerted, so retried |
| Database backup | `Backup.daily_backup`, [backup.py](../ext/backup.py) | 18:05 UTC | ✅ | "❌ backup failed" in the backups post, healthchecks.io `/fail` |
| Weekly report | `Report.weekly_report`, [report.py](../ext/report.py) | 09:00 UTC, Mondays | ✅ | logged → #errors |
| Housekeeping | `Cleanup.daily_cleanup`, [cleanup.py](../ext/cleanup.py) | 03:00 UTC | ✅ | each step logged → #errors; the next step still runs |
| Slash command sync | `Cmd.autosync`, [cmd.py](../ext/cmd.py) | once, after start | no | logged; `@LalaBot sync` does it by hand |

A `tasks.loop` **stops for good** when its body raises an exception. That's why every loop body is wrapped in
`try/except Exception` with `log.exception(...)`: the error lands in the journal and in #errors, and the loop tries
again next time. Keep that pattern when adding a loop.

The loops wait for `wait_until_ready()` before their first run, so they never use Discord before it's connected.

The time-of-day loops (`time=dt.time(...)`) don't catch up: if LalaBot is down at 18:05, that day's backup is skipped.
healthchecks.io notices that (no backup ping for a day), and [how-it-works.md](how-it-works.md) lists what notices
what.

---

## 🐚 Talking to the VPS: programs, not libraries

[ext/utils/shell.py](../ext/utils/shell.py) has the two ways to run a program:

- `run(*args, timeout=60)` → `(exit code, output)`: stdout and stderr together. After the timeout the program is
  killed and `TimeoutError` raised. Used when a non-zero exit is an answer ("no such image", "unit not found").
- `run_checked(...)` → the output, or `CommandFailedError` (with the end of the output) on a non-zero exit. Used when
  a failure is an error.

`SHELL_ERRORS = (OSError, TimeoutError, CommandFailedError)` is everything either can raise: catch that tuple when a
failure should only cost one line of a reply.

Every child gets the environment minus systemd's `NOTIFY_SOCKET`/`WATCHDOG_*` (`child_env()`). Otherwise a child
could notify systemd too. Every program run is logged at DEBUG with its exit code and time (`LOG_LEVEL=DEBUG`).

**Why programs and not libraries** (docker-py, asyncpg, python-systemd):

- They're the exact commands you'd type in a terminal, so any line of a reply can be checked by hand.
- No dependencies to keep up to date: LalaBot has four (discord.py, aiohttp, loguru, pydantic-settings).
- Permissions come for free: `ubuntu` is in the `docker` and `adm` groups (Docker, the whole journal), uses
  `sudo` for `systemctl`, and `psql`/`pg_dump` log in as `ubuntu` through the Unix socket, with no password.
- Output formats are stable and machine-readable where it matters: `docker events --format={{json .}}`,
  `docker inspect` (JSON), `systemctl show` (`key=value`), `journalctl --output=json`, `psql --tuples-only --no-align`
  with tabs between the values ([postgres.py](../ext/utils/postgres.py)).

## 🌐 Talking to the internet

With aiohttp: healthchecks.io's ping URLs and its read-only API ([healthchecks.py](../ext/utils/healthchecks.py)),
GitHub's compare API for `/versions` (no token: the repos are public), and ngrok's local API
(`http://127.0.0.1:4040`). Everything else goes through Discord: discord.py for the bot, `discord.Webhook` for alerts.

---

## 🩹 When something goes wrong

```mermaid
flowchart LR
    code["log.warning(...)<br/>log.exception(...)"] --> loguru
    dpy["discord.py's own logging"] -- "InterceptHandler" --> loguru
    loguru -- "every line, with its priority" --> journal["journal<br/>journalctl -u lalabot"]
    loguru -- "ERROR and up, prod only" --> sink["ErrorAlertSink<br/>same place + exception:<br/>once an hour"]
    sink -- "🐛 LalaBot · Errors" --> errors["#🦄errors"]
```

- **Every line goes to the journal.** In prod each line starts with its syslog priority (`<4>` for a warning), which
  journald turns into the entry's priority. So `journalctl -u lalabot -p warning` shows only the problems, tracebacks
  included ([logs.py](../ext/utils/logs.py)).
- **ERROR goes to #errors too.** `ErrorAlertSink` ([alerts.py](../ext/utils/alerts.py)) posts each ERROR record with
  the end of its traceback and a ping. The same error (the same log call, and exception type) goes out at most once an
  hour, so a loop failing every minute doesn't flood the channel. Its own failures to post are only logged, so a dead
  webhook can't loop.
- **So the level is a choice:** `log.warning` = expected, journal only (a ping that timed out, a command that didn't
  finish in 10 min). `log.error`/`log.exception` = a person should look, so it pings.
- **Slash command errors** → `LalaTree.on_error`: the user gets the error (only they see it), the log gets it at ERROR.
- **`@LalaBot` text command errors** → `Cmd.on_command_error`.
- **An extension that fails to load** → LalaBot crashes → systemd → `notify_failure.sh` → 💥.
- **A frozen event loop** → no `WATCHDOG=1` for 120 s → systemd kills it → 💥, and a restart.

## 🖼️ Building messages

- **Length.** Discord's limit is 2000 characters, counted in **UTF-16 units**: an emoji like 🚑 counts as 2. Anything
  that trims text to fit uses `discord_length()` ([alerts.py](../ext/utils/alerts.py)), not `len()`.
- **Cards.** `/vps`, `/db`, `/versions` and `/report` are built with `card(blocks, colour, footer)`
  ([cards.py](../ext/utils/cards.py)): a list of text blocks with separators between them, in a container whose colour
  comes from `health_colour()`. Red when a line has ❌ or 🔴, orange for ⚠️, green otherwise. So the colour follows
  from the lines: mark a line ⚠️ and the card turns orange. `/status` and `/jobs` build their own layout, since their
  rows carry buttons.
- **Who sees it.** Replies with personal data or secrets are ephemeral (`/alertwebhook`'s answer); shared or
  interactive messages stay public, like `/status` or `/jobs`, whose mentions are silent
  (`AllowedMentions.none()`). Errors and refusals are ephemeral.
- **Alerts** go through `send_alert(bot, sender, content, view=None, ping=False)`. The **sender** (CRASHES, RESOURCES,
  UPDATES, JOBS, ERRORS) is the name and avatar the webhook posts under, so #errors shows at a glance what kind of
  alert it is. If Discord refuses the buttons, it posts again without them.
- **Notifications** (alerts) are plain `content`, never Components V2: a V2 message has no text for the phone's push
  notification.

## 🗃️ Remembering things

LalaBot keeps no database of its own. What has to survive a restart is a small file in `state/` (git-ignored):

- the webhook URL;
- the container event history (`container-events.jsonl`, 62 days, used by the report and the reboot checks);
- which job problems were already reported (`job-alerts.json`);
- the reboot marker;
- the scripts' "alert sent at" notes.

[state/README.md](../state/README.md) lists every file and who writes it.

One rule runs through all of them: **write the "sent" note only after the post worked.** Otherwise a failed post
would count as sent, and the alert would be lost.

---

## 🧪 Tests

`uv run pytest` runs [tests/](../tests/). They never touch Discord or the VPS: they test the pure functions in
`ext/utils` and the decision logic in `ext/*.py`, such as:

- what's a crash;
- when the monthly reboot waits;
- how the report adds up downtime;
- what a `/vps` line says for a given `docker stats` output;
- how an alert is trimmed.

The async glue around them (run a program, post the result) is kept thin on purpose, so there's little left
untested. A few tests build real discord.py views; those need a running event loop, so they run inside
`asyncio.run(...)`.

The deploy runs the tests with Ruff, the format check and ty, and stops on any failure. It also imports every
extension, which catches an import error the tests might miss.

---

## ➕ Recipes

**Add a bot.** One entry in `SERVICES` ([const.py](../ext/utils/const.py)): emoji, repo folder, `"container"` or
`"unit"`. Every command's choices, `/status`, the status light, the report, the container watcher, the nightly prune
and `/versions` pick it up. On the VPS it also needs its `compose.yml`, journald logging with a `tag:`, and a
healthcheck (`make monitoring` checks them).

**Add a slash command.** A method with `@app_commands.command()` in the cog it belongs to. The docstring's first line
is the description: start it with an emoji and keep it within 100 characters. The cog's `interaction_check` already
makes it owner-only. Add `@app_commands.default_permissions(manage_guild=True)` like its neighbours, so others don't
see it. It syncs by itself on the next start.

**Add an extension.** A new `ext/<name>.py` with a cog and `async def setup(bot)`, plus its name in
`initial_extensions` in main.py. A test fails if you forget the second part.

**Add a background job.** A `@tasks.loop(...)` method. `.start()` it in `cog_load` under `if is_systemd_service():`,
`.cancel()` it in `cog_unload`, add a `before_loop` that awaits `wait_until_ready()`, and wrap the body in
`try/except Exception: log.exception(...)`.

**Add an alert sender.** A `Sender(name, avatar file)` in [alerts.py](../ext/utils/alerts.py), its emoji in
`AVATAR_EMOJIS` in the Makefile, then `make avatars`. Discord caches avatars by URL, so a redrawn one needs a new file
name.
