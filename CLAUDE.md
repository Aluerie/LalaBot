# 🤖 LalaBot

A small owner-only Discord bot (discord.py) that looks after the other bots on the VPS: restart them, read their
logs, back up the database, and alert on crashes. Every command and every alert is described in
[README.md](README.md); the full walkthrough is in [docs/how-it-works.md](docs/how-it-works.md),
the code in [docs/code.md](docs/code.md), every file in [docs/files.md](docs/files.md). Keep them true when changing things.

- `main.py` and `settings.py` are the bot, `ext/` its extensions, `ext/utils/const.py` the list of bots
  (each one a systemd service or a Docker container) and the forum thread IDs.
- `scripts/` are the shell checks that `vps-resources.timer` and systemd's `ExecStopPost=` run on the VPS.
- `assets/avatars/` are the alert senders' avatars (`make avatars`), loaded by Discord from GitHub.
- `state/` holds what LalaBot keeps on the VPS: two secrets and what the alerts remember (see its README).
- `dev-db/` is the PostgreSQL 19 container the other bots use in dev (`make db`, port 5433).

## 🛠️ Commands

- `uv run ruff check .`, `uv run ruff format --check .`, `uv run ty check` and `uv run pytest`.
  Run all of them before committing: the deploy runs them and stops on any failure.
- ty checks against Linux (`python-platform = "linux"`): LalaBot only runs on the VPS.
- `make help` lists the rest (the dev database, VPS status and logs, `make monitoring`).

## 🚀 Deploy

A push to `main` deploys (`.github/workflows/deploy.yml`): the checks above, then `git pull` and
`systemctl restart lalabot` on the VPS. LalaBot is the one bot not in Docker: it watches the containers,
so it runs as a plain systemd service. A broken commit never deploys, but a passing one goes live right away.
A new extension goes into `initial_extensions` in `main.py` (a test checks every `ext/*.py` is there).

## 📐 Conventions

- Commits use [gitmoji](https://gitmoji.dev/): a Unicode emoji, then a short imperative summary,
  e.g. `✨ Add /jobs`, `🐛 Fix the crash alert for OOM kills`.
- Slash command descriptions start with a fitting emoji (`"""📊 Show whether each bot is running..."""`),
  within Discord's 100-character limit.
- Replies that show personal data are ephemeral; shared or interactive messages stay public.
  Say "only you see it", not "private".
- Silence a ruff rule by name, not by code: `# ruff: ignore[blind-except]`, not `# noqa: BLE001`.
- Say "dev" (the dev machine) and "prod" (the VPS). Don't write "at home", and avoid "locally":
  on the VPS "local" means the VPS itself.
