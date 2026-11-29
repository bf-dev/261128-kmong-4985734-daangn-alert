# DEPLOYMENT — daangn-keyword-alert

server: ubuntu@server (arm64, tailnet 100.80.6.63)
coolify_app: kmong-4985734-daangn-alert
url: https://daangn-alert.neoworks.us
container: kmong-4985734-daangn-alert (host 100.80.6.63:8839 -> 8080)
repo: https://github.com/bf-dev/261128-kmong-4985734-daangn-alert (public, no secrets)

## Deploy a change

```bash
cd ~/workspace/kmong/projects/daangn-keyword-alert
scripts/safe-deploy.sh            # export state -> push -> Coolify build -> POST state back -> verify
```

Never run a bare `nw-deploy deploy` for this app: the container has no persistent volume, and a
redeploy without the state import starts with an empty database (see NOTES.md "Delivery /
persistence"). Recover a lost state with `cli state-export` from the last good container, or with
the newest usable `daangn-alert-state` artifact (non-empty keywords; `scripts/select_snapshot.py`
picks it, `artifacts-check 4985734` lists them), then
`curl -X POST https://daangn-alert.neoworks.us/api/state/import -H "X-State-Token: $(cat
~/.config/daangn-4985734/state-token)" -H 'Content-Type: application/json' --data-binary @state.json`.
`task_deploy` does not apply here either: it runs `server-deploy`, which needs a folder of this
project under `/home/ubuntu/Documents/`, and this app is built by Coolify from GitHub instead.

## Env (Coolify app env, runtime only)

`CUSTOMER_ID=4985734`, `APP_VERSION`, `PUBLIC_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
`ADMIN_USER`, `ADMIN_PASSWORD_HASH`, `SESSION_SECRET`, `DATA_DIR=/app/data`,
`POLL_INTERVAL_SEC=22`, `FETCH_WORKERS=8`, `ALERT_MAX_AGE_MIN=30`, `COLD_START_MAX_SENDS=3`, `STALL_MINUTES=90`,
`SEED_DEFAULTS=0`, `STATE_IMPORT_TOKEN` (deploy-time state restore; value in
`~/.config/daangn-4985734/state-token` and in the env file). Optional: `OPS_TELEGRAM_BOT_TOKEN`,
`OPS_TELEGRAM_CHAT_ID`.

```bash
~/workspace/scripts/nw-deploy/nw-deploy env kmong-4985734-daangn-alert \
  --file /tmp/kmong-work/4985734-daangn-alert/env.coolify --runtime-only
```

(The env file must sit in a folder of this customer: the project folder has no kmong id, so it is
kept in the task work dir. Rebuild it from `.env.example` if that dir is gone.)

## Switch to the customer's real bot

```bash
scripts/switch-bot.sh <token> 8760309454 <bot username>
```

## Logs / status

```bash
~/workspace/scripts/nw-deploy/nw-deploy status kmong-4985734-daangn-alert
~/workspace/scripts/nw-deploy/nw-deploy logs kmong-4985734-daangn-alert --lines 100
ssh server-gate logs kmong-4985734-daangn-alert --tail 80
curl -s https://daangn-alert.neoworks.us/healthz
```

## Worker / Caddy

- Caddy: `/etc/caddy/neoworks.d/daangn-alert-4985734.caddy` on main
  (`sudo nw-root caddy-site put daangn-alert-4985734 <file>`). Origin answers only with
  `X-Daangn-Proxy: <secret>`; the secret is in `~/.config/daangn-4985734/origin-secret`.
- Worker `daangn-4985734` in `ops/worker`: `set -a; . ~/.config/cloudflare/env; set +a;
  ~/.local/bin/wrangler deploy`. Custom domain attached with the Workers Domains API (already done).

## Rollback

```bash
~/workspace/scripts/nw-deploy/nw-deploy rollback kmong-4985734-daangn-alert
```
Then restore the database as safe-deploy does (steps 4-6) if the rollback image predates a schema
change; the schema is `CREATE TABLE IF NOT EXISTS` only, so older images read the same DB.

## Restart / stop

```bash
ssh server-gate restart kmong-4985734-daangn-alert
~/workspace/scripts/nw-deploy/nw-deploy stop kmong-4985734-daangn-alert
```

Never start a second copy (`docker compose up` on main, `docker run`): two pollers would double-send.
