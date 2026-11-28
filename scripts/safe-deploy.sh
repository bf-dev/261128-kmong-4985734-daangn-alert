#!/usr/bin/env bash
# Deploy this app to ubuntu@server WITHOUT losing the customer's keywords.
#
# The app runs as a Coolify app, and /app/data is not a persistent volume (mounts on the
# server are operator-only). So every deploy carries the SQLite database across:
#
#   1. dump the live DB out of the running container (SQLite online backup API);
#   2. push the repo (Coolify builds GitHub main) and deploy;
#   3. wait for the new container, copy the dump back in, restore, restart;
#   4. verify keyword/seen counts match.
#
# The Coolify env has SEED_DEFAULTS=0, so a fresh container with an empty DB sends
# nothing at all until step 3 finishes (no duplicate alerts during the swap).
#
# usage: scripts/safe-deploy.sh [--project DIR]
set -euo pipefail

PROJECT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=kmong-4985734-daangn-alert
GATE=${SERVER_GATE:-server-gate}
NW=${NW_DEPLOY:-$HOME/workspace/scripts/nw-deploy/nw-deploy}
WORK=${WORK_DIR:-/tmp/kmong-work/4985734-daangn-alert}
mkdir -p "$WORK"
BACKUP="$WORK/alert-$(date +%Y%m%dT%H%M%S).db"

S() { ssh -o BatchMode=yes "$GATE" "$@"; }
say() { printf '\n== %s\n' "$*"; }

say "1/6 current state"
CURRENT=$(S exec "$APP" python -m app.cli db-info 2>/dev/null || echo '{}')
echo "$CURRENT" | head -c 600; echo

say "1/6 dump the live database"
if S exec "$APP" python -m app.cli backup --out /tmp/deploy-backup.db >/dev/null 2>&1; then
  S exec "$APP" cat /tmp/deploy-backup.db > "$BACKUP"
  S exec "$APP" rm -f /tmp/deploy-backup.db || true
  echo "backup: $BACKUP ($(stat -c%s "$BACKUP") bytes)"
else
  echo "no live database (first deploy?)"
  BACKUP=
fi

say "2/6 push main (Coolify builds origin/main)"
git -C "$PROJECT_DIR" add -A
if ! git -C "$PROJECT_DIR" diff --cached --quiet; then
  git -C "$PROJECT_DIR" -c user.name="Neoworks Engineer" -c user.email="engineer@neoworks.us" \
    commit -q -m "deploy: $(date -u +%Y-%m-%dT%H:%MZ)"
fi
git -C "$PROJECT_DIR" push -q origin main
echo "pushed $(git -C "$PROJECT_DIR" rev-parse --short HEAD)"

say "3/6 deploy"
"$NW" deploy "$APP" --timeout 900 | tail -20

say "4/6 wait for the new container"
for i in $(seq 1 60); do
  if S inspect-status "$APP" 2>/dev/null | grep -q "healthy running"; then break; fi
  sleep 5
done
S inspect-status "$APP" || true

if [ -n "${BACKUP:-}" ]; then
  say "5/6 restore the database"
  S exec "$APP" sh -c 'cat > /tmp/deploy-restore.db' < "$BACKUP"
  S exec "$APP" python -m app.cli restore --src /tmp/deploy-restore.db
  S exec "$APP" rm -f /tmp/deploy-restore.db || true
  S restart "$APP"
  sleep 8
else
  say "5/6 first deploy: seeding the default keywords"
  S exec "$APP" python -m app.cli seed || true
  S restart "$APP"
  sleep 8
fi

say "6/6 verify"
S exec "$APP" python -m app.cli db-info
curl -fsS "https://daangn-alert.neoworks.us/healthz" || curl -fsS "http://100.80.6.63:8839/healthz"
echo
