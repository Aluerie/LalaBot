#!/bin/sh
# Copyright (C) 2020-present, Irene Adler 💜 (@Aluerie).
# Licensed under MPL-2.0, see the LICENSE file for details.
# Post a Discord webhook alert when the ngrok tunnel is down: IreBot's public URL (Twitch's EventSub calls, its web
# pages) goes through it to IreBot's port 4343. ngrok is the host's ngrok.service (Restart=always), so a crash heals by
# itself; this catches a tunnel that stays down: a stopped service, a rejected authtoken, ngrok's own outage.
# Run every 5 minutes by vps-resources.timer. It alerts once the tunnel was down on two checks in a row (so not for
# a restart of ngrok), reminds every REMIND_SECONDS while it lasts, and posts once it's back.

# LalaBot's git-ignored state/ folder (see state/README.md)
WEBHOOK_URL_FILE=/home/ubuntu/LalaBot/state/alert-webhook-url
STATE_DIR=/home/ubuntu/LalaBot/state/ngrok
# The ngrok agent's local API, which lists its tunnels
API_URL=http://127.0.0.1:4040/api/tunnels
# Less than the timer's 5 minutes, so the second failed check in a row alerts
DOWN_SECONDS=240
REMIND_SECONDS=21600
# Who the alert shows as in Discord: one of the senders in ext/utils/alerts.py, as JSON fields
SENDER='"username": "LalaBot · Crashes", "avatar_url": "https://raw.githubusercontent.com/Aluerie/LalaBot/main/assets/avatars/ambulance.png"'

[ -r "$WEBHOOK_URL_FILE" ] || exit 0
mkdir -p "$STATE_DIR"
NOW=$(date +%s)
DOWN_SINCE_FILE="$STATE_DIR/down-since"
ALERTED_FILE="$STATE_DIR/alerted"

post() {
    curl -fsS -m 10 -o /dev/null -H "Content-Type: application/json" -d "{$SENDER, \"content\": \"$1\"}" "$(cat "$WEBHOOK_URL_FILE")"
}

# the public URL of the first https tunnel, or nothing when the agent doesn't answer or has none
tunnel=$(curl -s -m 5 "$API_URL" | grep -o '"public_url":"https://[^"]*"' | head -n 1 | cut -d '"' -f 4)

if [ -n "$tunnel" ]; then
    rm -f "$DOWN_SINCE_FILE"
    if [ -e "$ALERTED_FILE" ]; then
        post "✅ The ngrok tunnel is back: <$tunnel>" && rm -f "$ALERTED_FILE"
    fi
    exit
fi

[ -r "$DOWN_SINCE_FILE" ] || echo "$NOW" > "$DOWN_SINCE_FILE"
read -r down_since < "$DOWN_SINCE_FILE"
[ $((NOW - down_since)) -ge "$DOWN_SECONDS" ] || exit 0
last_sent=0
[ -r "$ALERTED_FILE" ] && read -r last_sent < "$ALERTED_FILE"
[ $((NOW - last_sent)) -ge "$REMIND_SECONDS" ] || exit 0
post "<@&1116171071528374394> 🌐 The ngrok tunnel is down (for $(((NOW - down_since) / 60)) min), so IreBot's public URL doesn't work. ngrok.service is $(systemctl is-active ngrok): \`journalctl -u ngrok -e\`" \
    && echo "$NOW" > "$ALERTED_FILE"
