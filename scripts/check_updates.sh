#!/bin/sh
# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
# Post a Discord webhook alert when security updates or a reboot have been waiting for too long.
# unattended-upgrades installs security updates daily, so ones still pending after a week mean it's broken
# (it once failed silently for years). It doesn't reboot by itself: LalaBot does once a month (ext/cleanup.py), so a
# reboot still needed after 35 days means that didn't happen (a bot was down every night, or LalaBot itself).
# Run every 5 minutes by vps-resources.timer; reminds every REMIND_SECONDS while a problem lasts.

# LalaBot's git-ignored state/ folder (see state/README.md)
WEBHOOK_URL_FILE=/home/ubuntu/LalaBot/state/alert-webhook-url
STATE_DIR=/home/ubuntu/LalaBot/state/vps-updates
REBOOT_REQUIRED_FILE=/var/run/reboot-required
SECURITY_MAX_WAIT_SECONDS=604800
REBOOT_MAX_WAIT_SECONDS=3024000
REMIND_SECONDS=86400
# Who the alert shows as in Discord: one of the senders in ext/utils/alerts.py, as JSON fields
SENDER='"username": "LalaBot · Updates", "avatar_url": "https://raw.githubusercontent.com/Aluerie/LalaBot/main/assets/avatars/package.png"'

[ -r "$WEBHOOK_URL_FILE" ] || exit 0
mkdir -p "$STATE_DIR"
NOW=$(date +%s)

post() {
    curl -fsS -m 10 -H "Content-Type: application/json" -d "{$SENDER, \"content\": \"$1\"}" "$(cat "$WEBHOOK_URL_FILE")"
}

# waiting_since NAME IS_WAITING: print since when NAME waits (a unix time, noted in a state file the first time it's
# seen), or nothing when IS_WAITING is "no", which forgets it.
waiting_since() {
    since_file="$STATE_DIR/$1-since"
    if [ "$2" = yes ]; then
        [ -r "$since_file" ] || echo "$NOW" > "$since_file"
        cat "$since_file"
    else
        rm -f "$since_file"
    fi
}

# report NAME WAITING_SINCE MAX_WAIT ALERT RESOLVED: post ALERT (and remind) once NAME has waited for MAX_WAIT seconds,
# and RESOLVED once it's over, if it was alerted. WAITING_SINCE is a unix time, or empty when nothing waits.
report() {
    state="$STATE_DIR/$1"
    if [ -n "$2" ]; then
        [ $((NOW - $2)) -ge "$3" ] || return 0
        last_sent=0
        [ -r "$state" ] && read -r last_sent < "$state"
        if [ $((NOW - last_sent)) -ge "$REMIND_SECONDS" ]; then
            post "<@&1116171071528374394> ⚠️ $4 (for $(((NOW - $2) / 86400)) days)" && echo "$NOW" > "$state"
        fi
    elif [ -e "$state" ]; then
        post "$5" && rm -f "$state"
    fi
}

# Security updates: the package lists are refreshed daily by apt-daily.timer, so the count is at most a day old.
pending=$(apt list --upgradable 2>/dev/null | grep -c -- '-security')
since=$(waiting_since "security-updates" "$([ "$pending" -gt 0 ] && echo yes || echo no)")
report "security-updates" "$since" "$SECURITY_MAX_WAIT_SECONDS" \
    "$pending security update(s) on the VPS aren't installed: is unattended-upgrades broken?" \
    "✅ The VPS's security updates are installed."

# Reboot: the file appears when an installed update (usually a new kernel) needs one, and is gone after it.
# Its own time is the latest such update's (each one rewrites it), so the state file remembers the first.
# ext/utils/reboot.py reads that state file too, for /vps.
since=$(waiting_since "reboot" "$([ -e "$REBOOT_REQUIRED_FILE" ] && echo yes || echo no)")
report "reboot" "$since" "$REBOOT_MAX_WAIT_SECONDS" \
    "The VPS still needs a reboot to finish installing updates, the monthly one didn't happen (LalaBot's log says why): \`/reboot\`" \
    "✅ The VPS is rebooted, the updates are in use."
