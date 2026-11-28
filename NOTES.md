# 당근 키워드 알림 (daangn-keyword-alert)

Customer: Kmong partnerId **4985734** (파란머리타조5405), order **7764719**, 150,000 KRW,
due 2026-11-30T16:07Z. Paid 2026-11-28.
Delivers: nationwide 당근마켓 new-listing alerts for 20+ keywords to the customer's Telegram
(target 1-3 minutes), plus a login-protected web settings page.

## Live

| | |
|---|---|
| URL | https://daangn-alert.neoworks.us (no www) |
| Health | https://daangn-alert.neoworks.us/healthz (public, JSON, no auth) |
| Host | ubuntu@server (arm64, 100.80.6.63), Coolify app **kmong-4985734-daangn-alert** |
| Container | `kmong-4985734-daangn-alert`, host port `100.80.6.63:8839` -> container 8080 |
| Repo | https://github.com/bf-dev/261128-kmong-4985734-daangn-alert (**public**, see Gotchas) |
| Admin | user `admin`; the password hash is in the Coolify env (`ADMIN_PASSWORD_HASH`). The password itself is only ever given in the engineer RESULT block, never in this repo. To reset: `python -c "from werkzeug.security import generate_password_hash as g; print(g('NEW'))"` and `nw-deploy env` it. |
| Caddy | `/etc/caddy/neoworks.d/daangn-alert-4985734.caddy` (`X-Daangn-Proxy` header, origin `https://daangn-alert-4985734.46-250-255-29.nip.io`) |
| Worker | `daangn-4985734` (ops/worker in this repo), secret `ORIGIN_SECRET`, custom domain `daangn-alert.neoworks.us` |
| Secret copy | `~/.config/daangn-4985734/origin-secret` on main |

## Telegram bot (NOT yet the customer's bot)

- Managed-bot request **cr64ma6wjj** (project daangn-keyword-alert). The customer pressed the
  link but Telegram answered **CREATE_BOT_BLOCKED** on the 봇 만들기 screen (2026-11-28), so their
  account cannot create bots.
- Fallback (coordinator 2026-11-28): we create it on our build account (pokfulaam). **Blocked here**:
  creating a bot needs the pokfulaam BotFather session (the owner's Telegram / the matrix bridge,
  `~/.config/matrix-cli` on the owner's side, not readable from nw). Nothing on this account can
  press 봇 만들기 for that account.
- Customer Telegram id **8760309454** (`@abc31121`). Alerts must go there, and the customer must
  press 시작 once before the bot can message them.
- Until the real token exists the app runs with the **Neoworks test bot** `@neoworks_test_260930_bot`
  (token in vault `neoworks-test-bot`) into **our** chat 1122174433. Never leave that in production:
  `scripts/switch-bot.sh <token> 8760309454 <bot username>` sets the env and redeploys with the DB
  carried across.

## Build / run

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
DATA_DIR=/tmp/x TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... \
  ADMIN_PASSWORD_HASH=... SESSION_SECRET=... PUBLIC_URL=http://127.0.0.1:8839 \
  .venv/bin/python -m gunicorn --workers 1 --threads 8 --bind 127.0.0.1:8839 wsgi:app
```

One gunicorn worker: the poller and the watchdog are threads inside it (never run 2 workers: two
pollers would double-send).

CLI (`python -m app.cli ...` in the container, `ssh server-gate exec kmong-4985734-daangn-alert
python -m app.cli <cmd>`): `db-info`, `seed`, `run-once`, `send-card --keyword X`, `wait-alert`,
`stats --minutes N`, `backup --out P`, `restore --src P`, `state-export/import/upload`,
`artifacts-test`, `set-chat`.

## Data source (verified 2026-11-28, measured again in this build)

`GET https://www.daangn.com/kr/search/buy-sell/?q=<kw>&_data=routes%2F_buy-sell-shell`, browser UA,
no login, JSON (`text/remix-deferred`), ~220-285 `buySellArticles`, nationwide by default.

- **Decode the response as UTF-8 yourself.** The content type has no charset, so `requests`'
  `r.text` is latin-1 and every Korean title comes out mojibake (`app/daangn.py` uses `r.content`).
- Results are ranked and the window rotates between polls; sort params are ignored. So: alert only
  when the id was never alerted before AND `createdAt` is recent. The seen set lives in SQLite
  (`seen`), 7-day retention, and an id is written only after a successful send.
- Public index lag measured here: 40 s to ~3.5 min after posting.
- Prices are strings (`"1000000"`), `region.name` is a 동 name (no 시/도), `thumbnail` is a webp.
- `_data` must stay a query param; the `in=` region param is ignored server-side, so there is no
  per-region fan-out.

## Alerting rules

- Cycle every ~22 s (one request per keyword, 8 in parallel), jittered, ~1 req/s.
- Filters per keyword: 제외어 (title+content), 지역 (substring of the 동 name; empty = 전국),
  price min/max on the parsed number.
- One card per listing: candidates are deduped by article id before sending, so a listing that
  matches two keywords alerts once.
- Age is re-checked immediately before send (max `ALERT_MAX_AGE_MIN`, default 30 min).
- A keyword that has never sent anything is a cold start: only listings newer than
  `COLD_START_MIN` (10 min) alert, so adding a keyword does not dump half an hour of history.
- Max 15 sends per cycle; the rest go on the next cycle.

## Delivery / persistence (read this before any redeploy)

The app is a Coolify app and `/app/data` is **not** a persistent volume: `nw-deploy mount` is
operator-only and `--docker-options` allows no mounts for nw (`none are; ask the operator (bfdev)`).
So a redeploy starts with an empty database. Handled two ways:

- `scripts/safe-deploy.sh` dumps the DB out of the live container (SQLite backup API), pushes,
  deploys, copies the dump back in, restores, restarts, and verifies the keyword/seen counts.
  **Use it instead of a bare `nw-deploy deploy`.**
- `SEED_DEFAULTS=0` in the Coolify env: a fresh container with an empty DB sends nothing, so the
  swap window cannot produce duplicate alerts. Seed explicitly (`cli seed`) after a deliberate wipe.
- `app/state.py` also writes `/app/data/state.json` on every keyword change and uploads a snapshot
  to the Artifacts API (`daangn-alert-state`) every 30 min: last-resort rebuild source.

If the operator ever adds a real mount (`/home/ubuntu/Documents/kmong-4985734-daangn-alert/data` ->
`/app/data`), delete the safe-deploy workaround from DEPLOYMENT.md but keep the script (it is
harmless: it restores what is already there).

## Watchdog (we promised to notice stalls ourselves)

`app/poller.py::evaluate_watchdog` raises an incident for: 3 consecutive all-failed cycles, any
schema error (`buySellArticles` missing / not JSON), 5 consecutive Telegram failures, all keywords
returning zero articles for 15 min, and no fresh listing across all keywords for 90 min. Each
incident is written to the `incidents` table, uploaded to the Artifacts API as
`daangn-alert-watchdog`, and (only if `OPS_TELEGRAM_BOT_TOKEN`/`OPS_TELEGRAM_CHAT_ID` are set)
sent to a Neoworks ops chat. It never messages the customer.

Artifacts sources: `daangn-alert-log` (boot + every 30 min), `daangn-alert-watchdog`,
`daangn-alert-state`, `daangn-alert-devnote`. Check: `~/workspace/scripts/artifacts-check 4985734`.

## Gotchas (each of these cost a cycle)

- **Coolify cannot clone a private repo for a new customer.** `nw-deploy --key-uuid` only accepts a
  key already used by an app of the same customer, and there was none. First deploy failed with
  `fatal: could not read Username for 'https://github.com'`. The repo was recreated **public**
  (`261128-kmong-4985734-daangn-alert`; no secret is in it: env lives only in Coolify). The old
  private `261128-kmong-4985734-daangn-keyword-alert` repo still exists unused (the token cannot
  delete it).
- **`nw-deploy env --file` must lie in a folder of the same customer**: the project folder
  `projects/daangn-keyword-alert` has no `kmong-<id>` in its name, so the env file is kept at
  `/tmp/kmong-work/4985734-daangn-alert/env.coolify`.
- **App name must be `kmong-4985734-…`** (nw-deploy rm needs it), and it must not collide with the
  folder rule above.
- Telegram photo upload needs `files={"photo": (...)}`; putting a tuple in `data=` sends a
  "web page" URL instead and the API answers `400 wrong type of the web page content`.
- `copy_text` inline buttons need Bot API 7.11+; both send paths retry without that button on a
  400 that mentions buttons.
- Coolify's own health view can sit at `running:starting` minutes after the container is healthy
  (`docker inspect` says healthy, `/healthz` 200). A deploy can therefore return
  "deployed but not healthy" while the app is fine: check `nw-deploy status` and the URL.

## Verified 2026-11-28 (engineer run)

- Public page, login through the Worker, add/edit/delete keyword, price presets: screenshots in
  `/tmp/kmong-work/4985734-daangn-alert/ui-*.png` (desktop, mobile, add form, added card).
- Real detection + Telegram photo card delivered (`sendPhoto`, `photo: true`, message ids in the
  `alerts` table), lag measured from `createdAt` to send.
- Watchdog: schema branch and no-fresh branch both fired and both uploads arrived
  (`daangn-alert-watchdog` rows in `artifacts-check 4985734`).
- Live run summary: `python -m app.cli stats --minutes N` in the container (`lag_steady_state` is
  the meaningful number; a cold start reports listings that existed before the bot did).
