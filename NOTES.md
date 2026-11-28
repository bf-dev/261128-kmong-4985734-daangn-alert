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

- Request code **cr64ma6wjj**, project daangn-keyword-alert, suggested @daangnalert_bot (managed
  bot). The customer pressed the link and Telegram answered **CREATE_BOT_BLOCKED** on the
  봇 만들기 screen (2026-11-28), so their account cannot create bots.
- Fallback (coordinator 2026-11-28): we create it on our build account **pokfulaam**
  (numeric id 1122174433, the same account that owns `@neoworks_test_260930_bot`), named
  당근 키워드 알림봇. **Blocked here**: Bot API has no create method and this lane has no
  BotFather session for that account (`~/.config/matrix-cli` is the owner's side, absent on
  nw). The 20-bot slot on pokfulaam can only be read in BotFather `/mybots`, so it cannot be
  checked from here either. Only a human in Telegram can create it; never delete a bot to make
  a slot (owner's call).
- This bot will live on **our account (pokfulaam)**: fallback after CREATE_BOT_BLOCKED on the
  customer's account, 2026-11-28. Reason: their account answered
  CREATE_BOT_BLOCKED. Record the final @username in this line once the token exists.
- Customer Telegram id **8760309454** (`@abc31121`). Alerts must go there, and the customer must
  press 시작 once before the bot can message them. Never use 1122174433 as a customer admin id.
- Until the real token exists the app runs with the **Neoworks test bot**
  `@neoworks_test_260930_bot` (token in vault `neoworks-test-bot`) into **our** chat 1122174433.
  Never leave that in production: `scripts/switch-bot.sh <token> 8760309454 <bot username>`
  sets TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID in the Coolify env, redeploys with the state carried
  across, resets the test history, and prints `https://t.me/<username>` for the customer to press
  시작. `token: botfactory registry` does not apply here: this bot is not a customer-owned
  managed bot, its token lives only in the Coolify env.

## Build / run

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
DATA_DIR=/tmp/x TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... \
  ADMIN_PASSWORD_HASH=... SESSION_SECRET=... PUBLIC_URL=http://127.0.0.1:8839 \
  .venv/bin/python -m gunicorn --workers 1 --threads 8 --bind 127.0.0.1:8839 wsgi:app
```

One gunicorn worker: the poller and the watchdog are threads inside it (never run 2 workers: two
pollers would double-send).

CLI (`ssh server-gate exec kmong-4985734-daangn-alert python -m app.cli <cmd>`): `db-info`,
`seed`, `run-once`, `send-card --keyword X`, `wait-alert`, `stats --minutes N`, `backup --out P`,
`restore --src P`, `state-export [--out P]`, `state-import <file|-> [--replace]`, `state-upload`,
`reset-customer`, `artifacts-test`, `set-chat <id>`.

Machine endpoint: `POST /api/state/import` (JSON body = a state snapshot, header `X-State-Token`,
24MB cap). Only for deploy restore; the admin UI is untouched.

Tests: `.venv/bin/python -m unittest discover -s tests` (16: parsing, filters, freshness, card,
and the import endpoint guard/import/disabled cases).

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
So a redeploy starts with an empty database. Handled like this:

- `scripts/safe-deploy.sh` is the only deploy path. It (1) runs `cli state-export` in the old
  container (plain UTF-8 JSON on stdout), (2) commits and pushes main (Coolify builds GitHub),
  (3) applies the env, (4) deploys, (5) waits for `/healthz`, (6) POSTs the snapshot to
  `https://daangn-alert.neoworks.us/api/state/import` with header `X-State-Token`
  (token: `~/.config/daangn-4985734/state-token`, also in the Coolify env as
  `STATE_IMPORT_TOKEN`; the route answers 404 when the env var is empty), (7) verifies the
  keyword, seen and alert-history counts. Proven on 2026-11-28 across real redeploys:
  18 keywords + 18 seen carried; later 18 keywords + 86 seen + 7 alert rows carried
  (`{"alerts":7,"keywords":18,"seen":86}`), so the customer's 최근 발송 list survives too.
- **The server gate cannot move data into a container.** `ssh server-gate exec` has no stdin
  (`python -` reads 0 bytes), no shell redirects (`sh -c 'cat > f'` is reduced to `cat` and only
  echoes), and drops quoting (`-c "code with spaces"` arrives split). So the earlier dump/restore
  of the SQLite file was never working, it restored an empty DB and wiped the keyword list on
  2026-11-28. Do not go back to copying files through the gate: state moves over HTTPS.
- The Worker forwards a header whitelist (`ops/worker/src/index.js`): a new internal header must
  be added there or it never reaches the app (this is why the import first answered 403).
- `SEED_DEFAULTS=0` in the Coolify env: a fresh container with an empty DB sends nothing, so the
  swap window cannot produce duplicate alerts; safe-deploy imports the real state right after.
- `app/state.py` also writes `/app/data/state.json` on every keyword change and uploads a snapshot
  to the Artifacts API (`daangn-alert-state`) every 30 min: last-resort rebuild source if a
  redeploy skipped safe-deploy (`cli state-import <file>` takes the same JSON).

If the operator ever adds a real mount (`/home/ubuntu/Documents/kmong-4985734-daangn-alert/data` ->
`/app/data`), drop the export/import steps but keep the script's push+deploy+verify.

## Watchdog (we promised to notice stalls ourselves)

`app/poller.py::evaluate_watchdog` raises an incident for: 3 consecutive all-failed cycles, any
schema error (`buySellArticles` missing / not JSON), 5 consecutive Telegram failures, all keywords
returning zero articles for 15 min, and no fresh listing across all keywords for 90 min. Each
incident is written to the `incidents` table, uploaded to the Artifacts API as
`daangn-alert-watchdog`, and (only if `OPS_TELEGRAM_BOT_TOKEN`/`OPS_TELEGRAM_CHAT_ID` are set)
sent to a Neoworks ops chat. It never messages the customer.

Artifacts sources: `daangn-alert-log` (boot + every 30 min), `daangn-alert-watchdog`,
`daangn-alert-state`, `daangn-alert-devnote`. Check: `~/workspace/scripts/artifacts-check 4985734`.
`OPS_TELEGRAM_BOT_TOKEN` / `OPS_TELEGRAM_CHAT_ID` are set to the test bot + our chat 1122174433, so an
incident also pings us on Telegram (the customer is never messaged).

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
  safe-deploy ignores nw-deploy's exit status and waits on `/healthz` itself.
- `server-gate exec` argv is split on whitespace, so no argument may contain a space. Use the
  CLI subcommands (`python -m app.cli ...`), never `python -c "..."`.

## Verified 2026-11-28 (engineer run, second pass after the state fix)

- Public page, login through the Worker, add/edit/delete keyword, price presets: screenshots in
  `/tmp/kmong-work/4985734-daangn-alert/ui-*.png` (desktop, mobile, add form, added card).
- Real detection + Telegram photo card delivered (`sendPhoto`, `photo: true`, message ids in the
  `alerts` table), lag measured from `createdAt` to send.
- Watchdog: schema branch and no-fresh branch both fired and both uploads arrived
  (`daangn-alert-watchdog` rows in `artifacts-check 4985734`).
- Live run summary: `python -m app.cli stats --minutes N` in the container (`lag_steady_state` is
  the meaningful number; a cold start reports listings that existed before the bot did).

Second pass (verifier, 2026-11-28 17:42 to 18:11 UTC, on the deployed image after the state fix):

- `/healthz` green twice: `{"ok":true,"keywords":18,"lastCycleSecondsAgo":8}` then
  `{"cycles":68,"alertsTotal":58,"lastCycleSecondsAgo":22,"lastError":null,"telegram":{"ok":true}}`.
- Settings UI through the public URL on desktop 1280x900 and mobile 390x844: renders, no horizontal
  overflow (`scrollWidth 390` at 390 wide). Screenshots in the task dir (`verify-*.png`).
- Keyword add/delete end to end in the UI: added `검증테스트` with the `10~50만원` preset (card showed
  `가격: 10만원 ~ 50만원`), count 18 -> 19, deleted it, count back to 18, `db-info` agrees.
- 28-minute live observation: 58 alerts, 58 sent, 0 errors, 0 duplicate article ids, 0 alerts older
  than 30 min at send time; lag median 315.6s / max 1794.1s, steady state (after boot) 40 sends,
  median 298.7s / max 978s. That is the real ceiling of the public feed, see "Data source".
- Artifacts: newest `daangn-alert-state` 18:08:53Z holds 18 keywords / 72 seen;
  `daangn-alert-log` summary rows arrive every 30 min with `fetch_errors=0 schema_errors=0`.

Known open item: alerts go to our test bot `@neoworks_test_260930_bot` / chat 1122174433 until the
customer's bot token exists (see "Telegram bot").
