#!/bin/sh
# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
# Show, for every bot on the VPS (and the ngrok tunnel), whether its outage alerts are set up:
# a systemd service's unit is linked from the repo, uses notify + watchdog and runs the crash alert script;
# a Docker container comes from the repo's compose.yml with a healthcheck, a restart policy and journald logs
# (LalaBot's `ext.containers` posts its crash alerts); and every bot has a healthcheck URL.
# Run it on the VPS:  sh ~/LalaBot/scripts/check_monitoring.sh   (or `make monitoring` from LalaBot on the dev machine)

ok() { printf '  \033[32m✔\033[0m %s\n' "$1"; }
bad() { printf '  \033[31m✘\033[0m %s\n' "$1"; }
check() { if eval "$1"; then ok "$2"; else bad "$2"; fi; }

set -f  # the patterns below contain `*` and `[...]`, which must not expand to file names

# a container's `docker inspect` field (Go template), or nothing when there's no such container
inspect() { docker inspect --type=container -f "$2" "$1" 2>/dev/null; }

# unit or container name, kind, repo folder, file that holds HEALTHCHECK_URL, pattern of a non-empty value
# (no spaces: entries split on them)
for entry in \
    "lalabot unit LalaBot .env ^HEALTHCHECK_URL=." \
    "irebot container IrenesBot .env ^HEALTHCHECK_URL=." \
    "alubot container AluBot .env ^HEALTHCHECK_URL=." \
    "dota2bot container Dota2Bot .env ^HEALTHCHECK_URL=."; do
    set -- $entry
    name=$1 kind=$2 repo=/home/ubuntu/$3 config=/home/ubuntu/$3/$4 pattern=$5

    if [ "$kind" = unit ]; then
        printf '\n\033[35m%s\033[0m (%s)\n' "$name" "$(systemctl is-active "$name")"
        fragment=$(readlink -f "$(systemctl show -p FragmentPath --value "$name")")
        check '[ "$fragment" = "$repo/$name.service" ]' "unit file is linked from the repo ($fragment)"
        check '[ "$(systemctl show -p Type --value "$name")" = notify ]' "Type=notify"
        check '[ "$(systemctl show -p WatchdogUSec --value "$name")" != 0 ]' "watchdog is on"
        check 'systemctl show -p ExecStopPost --value "$name" | grep -q /home/ubuntu/LalaBot/scripts/notify_failure.sh' "LalaBot's crash alert script runs on stop"
    else
        printf '\n\033[35m%s\033[0m (container: %s)\n' "$name" "$(inspect "$name" '{{.State.Status}}, {{if .State.Health}}{{.State.Health.Status}}{{else}}no healthcheck{{end}}')"
        check '[ "$(inspect "$name" '"'"'{{index .Config.Labels "com.docker.compose.project.working_dir"}}'"'"')" = "$repo" ]' "started by compose from $repo"
        check '[ "$(inspect "$name" "{{.HostConfig.RestartPolicy.Name}}")" = unless-stopped ]' "restart: unless-stopped"
        check '[ -n "$(inspect "$name" "{{if .Config.Healthcheck}}yes{{end}}")" ]' "has a healthcheck"
        check '[ "$(inspect "$name" "{{.HostConfig.LogConfig.Type}}")" = journald ]' "logs go to journald (for /tail, /grep and the crash alerts)"
        check '[ "$(systemctl is-enabled "$name" 2>/dev/null)" = masked ]' "its old systemd unit is masked (can't start a second copy)"
    fi
    check 'grep -q "$pattern" "$config" 2>/dev/null' "HEALTHCHECK_URL is set in $config"
done

printf '\n\033[35mvps-resources\033[0m (disk space, memory, recovery and update alerts)\n'
fragment=$(readlink -f "$(systemctl show -p FragmentPath --value vps-resources.timer)")
check '[ "$fragment" = /home/ubuntu/LalaBot/vps-resources.timer ]' "timer is linked from the repo ($fragment)"
check '[ "$(systemctl is-active vps-resources.timer)" = active ]' "timer is running"
check '[ "$(systemctl show -p Result --value vps-resources.service)" = success ]' "last check succeeded"
check '[ -s /home/ubuntu/LalaBot/state/monitoring-healthcheck-url ]' \
    "its healthchecks.io URL is in /home/ubuntu/LalaBot/state/monitoring-healthcheck-url"

printf '\n\033[35mngrok\033[0m (the tunnel to IreBot; check_tunnel.sh alerts when it is down)\n'
check '[ "$(systemctl is-active ngrok)" = active ]' "ngrok.service is running"
check 'curl -s -m 5 http://127.0.0.1:4040/api/tunnels | grep -q "\"public_url\":\"https://"' "its tunnel is up (the agent's local API lists it)"

printf '\n\033[35mdatabase backups\033[0m (by LalaBot)\n'
check 'grep -q "^BACKUP_HEALTHCHECK_URL=." /home/ubuntu/LalaBot/.env 2>/dev/null' \
    "BACKUP_HEALTHCHECK_URL is set in /home/ubuntu/LalaBot/.env"

printf '\n\033[35mshared\033[0m\n'
check '[ -s /home/ubuntu/LalaBot/state/alert-webhook-url ]' "the alerts' webhook URL is in /home/ubuntu/LalaBot/state/alert-webhook-url"
check 'docker info >/dev/null 2>&1' "LalaBot's user may use Docker (the docker group)"
check 'command -v curl >/dev/null' "curl is installed"
echo
echo "Not checkable from here: in healthchecks.io, every bot's check needs period 5 min / grace 9 min,"
echo "the backup check period 1 day / grace 5 hours, and all of them the webhook integration for #🦄errors."
echo "The monitoring check (5 min / 9 min) also needs an email or app notification: it alerts when the webhook is gone."
