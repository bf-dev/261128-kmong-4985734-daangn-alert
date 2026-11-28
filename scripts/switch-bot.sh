#!/usr/bin/env bash
# Point the live app at the customer's own bot once its token exists.
#
#   scripts/switch-bot.sh <bot token> <customer telegram id> [bot username]
#
# Sets TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID in the Coolify app, then redeploys with
# the database carried across (scripts/safe-deploy.sh), and prints the card the
# customer must press 시작 on.
#
# Until this runs the app talks to our test bot and chat, never to the customer.
set -euo pipefail

TOKEN=${1:?bot token}
CHAT=${2:?customer telegram chat id}
BOTNAME=${3:-daangnalert_bot}
PROJECT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=kmong-4985734-daangn-alert
NW=${NW_DEPLOY:-$HOME/workspace/scripts/nw-deploy/nw-deploy}
ENVFILE=${ENVFILE:-/tmp/kmong-work/4985734-daangn-alert/env.coolify}

if ! curl -fsS --max-time 15 "https://api.telegram.org/bot$TOKEN/getMe" >/dev/null; then
  echo "that token does not answer getMe; not switching" >&2
  exit 1
fi

[ -f "$ENVFILE" ] || { echo "no $ENVFILE (the Coolify env source); rebuild it from .env.example" >&2; exit 1; }
umask 077
grep -v -E '^(TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID)=' "$ENVFILE" > "$ENVFILE.new"
printf 'TELEGRAM_BOT_TOKEN=%s\nTELEGRAM_CHAT_ID=%s\n' "$TOKEN" "$CHAT" >> "$ENVFILE.new"
mv "$ENVFILE.new" "$ENVFILE"

"$NW" env "$APP" --file "$ENVFILE" --runtime-only >/dev/null
echo "env set; redeploying with the database carried across"
"$PROJECT_DIR/scripts/safe-deploy.sh"

# Clean slate for the customer: our test-run alert history and seen set go away, so their
# page starts empty and the first 30 minutes of listings can arrive normally.
ssh -o BatchMode=yes "${SERVER_GATE:-server-gate}" exec "$APP" python -m app.cli reset-customer || true
ssh -o BatchMode=yes "${SERVER_GATE:-server-gate}" restart "$APP" || true

curl -fsS "https://daangn-alert.neoworks.us/healthz" | head -c 400; echo
echo "customer must press 시작: https://t.me/$BOTNAME"
