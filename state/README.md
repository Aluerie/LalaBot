# 🗃️ state

Everything LalaBot and its scripts keep on the VPS that isn't code: two secrets, and what the alerts remember.
It's all in this one folder, `~/LalaBot/state/`, so nothing lives elsewhere in the home folder.
Git ignores everything here except this README. In dev the folder stays almost empty.

## 🔐 Secrets

Never in git, readable only by `ubuntu`.

| File | What | Written by |
| --- | --- | --- |
| `alert-webhook-url` | the Discord webhook every alert posts to (#🦄errors) | `/alertwebhook`, which keeps the previous one as `alert-webhook-url.old` |
| `monitoring-healthcheck-url` | the "VPS monitoring" check on healthchecks.io | by hand, once |

They're files, not lines in `.env`, because `make scp` replaces `.env` with the dev copy, which doesn't have them.

## 🧠 What the alerts remember

All of it can be deleted. The worst that happens is a repeated alert, or a missing "back up" message.

| File or folder | What | Written by |
| --- | --- | --- |
| `container-events.jsonl` | every Docker event of the bots' containers, about two months, for `/report` and for catching up after LalaBot's restarts | `ext/containers.py` |
| `job-alerts.json` | which scheduled-job problems were already reported, and up to when the history was checked | `ext/jobs.py` |
| `reboot.json` | only between a reboot (`/reboot` or the monthly one) and LalaBot coming back: where to post "the VPS is back up" | `ext/utils/reboot.py` |
| `notify-failure/lalabot.service` | LalaBot's own crash alert throttle (`LAST_SENT SUPPRESSED`); its modification time is the last crash | `scripts/notify_failure.sh` |
| `notify-recovery/lalabot.service` | the last LalaBot crash already announced as "back up" | `scripts/check_recoveries.sh` |
| `vps-resources/` | which disk and memory alerts are active, and when they were last sent | `scripts/check_resources.sh` |
| `vps-updates/` | since when security updates are pending and a reboot is needed (LalaBot reads the latter too), and which update alerts are active | `scripts/check_updates.sh` |
| `ngrok/` | since when the ngrok tunnel is down, and when its alert was last sent | `scripts/check_tunnel.sh` |
