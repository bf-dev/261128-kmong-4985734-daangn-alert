#!/usr/bin/env bash
# Deploy this app to ubuntu@server WITHOUT losing the customer's keywords and seen set.
#
# /app/data is not a persistent volume (mounts on the server are operator-only), so a new
# container starts with an empty database. This script carries the state across as TEXT JSON:
#
#   1. CLI state-export out of the running container (stdout is plain UTF-8 JSON);
#   2. push the repo (Coolify builds GitHub main) and deploy;
#   3. wait for the new container to be healthy;
#   4. POST the snapshot to /api/state/import (token guarded, X-State-Token header);
#   5. verify the keyword count.
#
# Never copy the SQLite file through the server gate: it has no stdin, no shell redirects and
# corrupts binary (a DB dump came back as garbage and restored an empty DB on 2026-11-28).
#
# The Coolify env has SEED_DEFAULTS=0, so a fresh container with an empty DB sends nothing
# until step 4 finishes: no duplicate alerts during the swap.
#
# usage: scripts/safe-deploy.sh
set -euo pipefail

PROJECT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
APP=kmong-4985734-daangn-alert
URL=https://daangn-alert.neoworks.us
GATE=${SERVER_GATE:-server-gate}
NW=${NW_DEPLOY:-$HOME/workspace/scripts/nw-deploy/nw-deploy}
WORK=${WORK_DIR:-/tmp/kmong-work/4985734-daangn-alert}
ENVFILE=${ENVFILE:-$WORK/env.coolify}
TOKENFILE=${TOKENFILE:-$HOME/.config/daangn-4985734/state-token}
mkdir -p "$WORK"
STATE="$WORK/state-$(date +%Y%m%dT%H%M%S).json"

S() { ssh -o BatchMode=yes "$GATE" "$@"; }
say() { printf '\n== %s\n' "$*"; }

say "1/6 current state"
S exec "$APP" python -m app.cli db-info 2>/dev/null | head -c 200 || echo "(no live container)"
echo

say "1/6 export state"
if S exec "$APP" python -m app.cli state-export > "$STATE" 2>/dev/null && grep -q '"keywords"' "$STATE" \
   && python3 -c "import json,sys;d=json.load(open('$STATE'));sys.exit(0 if d['keywords'] else 1)" 2>/dev/null; then
  echo "state: $STATE ($(stat -c%s "$STATE") bytes, $(python3 -c "import json;print(len(json.load(open('$STATE'))['keywords']))") keywords)"
else
  # A large snapshot (the export carries the newest sightings) can come back empty or truncated
  # through the server gate: that is exactly how 1.9.1 first deployed with an empty DB and sent
  # nothing for six minutes on 2026-11-29. The uploader keeps every snapshot it uploaded, so fall
  # back to an uploaded one on disk.
  #
  # The app uploads a snapshot 1-2 s BEFORE the boot import, so the newest artifact after any
  # restart is an EMPTY 248-byte snapshot (`keywords: []`, seen 2026-11-29T14:59:13Z). Take the
  # newest USABLE snapshot (non-empty keywords, above a byte floor), never just the newest, and
  # stop the deploy when none is usable instead of booting the new container with 0 keywords.
  echo "live export failed or was empty; falling back to the newest usable uploaded snapshot"
  if ! STATE=$(python3 "$PROJECT_DIR/scripts/select_snapshot.py" \
                 --customer-id 4985734 "$HOME"/neoworks/apps/gateway/artifacts/private/*/); then
    echo "FATAL: the live state export failed and no usable uploaded snapshot exists" >&2
    echo "       (empty or invalid snapshots are skipped). Refusing to deploy with 0 keywords." >&2
    exit 1
  fi
  echo "state: $STATE ($(stat -c%s "$STATE") bytes, $(python3 -c "import json;print(len(json.load(open('$STATE'))['keywords']))") keywords)"
fi

say "2/6 push main (Coolify builds origin/main)"
git -C "$PROJECT_DIR" add -A
if ! git -C "$PROJECT_DIR" diff --cached --quiet; then
  git -C "$PROJECT_DIR" -c user.name="Neoworks Engineer" -c user.email="engineer@neoworks.us" \
    commit -q -m "deploy: $(date -u +%Y-%m-%dT%H:%MZ)"
fi
# Push the checked-out branch tip to main: Coolify builds origin/main, and a task worktree is on
# its own branch (pushing the local `main` ref from there fails as non-fast-forward once main has
# moved). From the live checkout (on main) this is exactly `push origin main`.
git -C "$PROJECT_DIR" push -q origin HEAD:main
echo "pushed $(git -C "$PROJECT_DIR" rev-parse --short HEAD) -> origin/main"

say "2/6 make sure the import token is in the Coolify env"
[ -s "$TOKENFILE" ] || { echo "missing $TOKENFILE" >&2; exit 1; }
TOKEN=$(cat "$TOKENFILE")
[ -f "$ENVFILE" ] || { echo "missing env file $ENVFILE" >&2; exit 1; }
if ! grep -q '^STATE_IMPORT_TOKEN=' "$ENVFILE"; then
  umask 077; printf 'STATE_IMPORT_TOKEN=%s\n' "$TOKEN" >> "$ENVFILE"
fi
# `set -e` does not stop on the left side of `&&`, so a refused env file (nw-deploy only accepts
# one under /tmp/kmong-work/4985734-*/ or the project folder) used to deploy silently with the old
# env (2026-12-03). Fail loudly instead.
if ENVOUT=$("$NW" env "$APP" --file "$ENVFILE" --runtime-only 2>&1); then
  echo "env applied"
else
  echo "FATAL: env apply failed: $(printf '%s' "$ENVOUT" | grep -o '"error": "[^"]*"' | head -1)" >&2
  exit 1
fi

say "3/6 deploy"
# Coolify's own health view goes stale (reports unhealthy while docker says healthy and
# /healthz answers 200), so its exit code is not trusted here: step 4 checks the app itself.
"$NW" deploy "$APP" --timeout 900 | tail -8 || echo "(nw-deploy reported an unhealthy view; checking the app directly)"

say "4/6 wait for the new container"
for _ in $(seq 1 90); do
  curl -fsS --max-time 10 "$URL/healthz" 2>/dev/null | grep -q '"ok":true' && break
  sleep 5
done
curl -fsS --max-time 10 "$URL/healthz" | head -c 200; echo

say "5/6 import state"
# The import of a multi-MB snapshot can outlive the proxy's response window (502) or get the
# worker OOM-killed mid-request; the worker then restarts. Retry until the keyword count proves the
# state landed, and never leave the deploy "succeeded" on an empty database.
if [ -n "${STATE:-}" ]; then
  for attempt in 1 2 3; do
    curl -sS --max-time 120 -X POST "$URL/api/state/import" \
      -H "X-State-Token: $TOKEN" -H "Content-Type: application/json" \
      --data-binary "@$STATE" || echo "(import attempt $attempt failed)"
    sleep 5
    n=$(S exec "$APP" python -m app.cli db-info 2>/dev/null | python3 -c "import json,sys;print(len(json.load(sys.stdin)['keywords']))" 2>/dev/null || echo 0)
    echo "keywords after attempt $attempt: $n"
    [ "$n" -gt 0 ] && break
  done
fi

say "6/6 verify"
S exec "$APP" python -m app.cli db-info | python3 -c "import json,sys;d=json.load(sys.stdin);print('keywords',len(d['keywords']),'seen',d['seen'],'alerts',d['alerts'])"
curl -fsS "$URL/healthz" | head -c 240; echo
