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
| Admin | user `admin` (exact case); the app checks kv `admin_password_hash` first, then env `ADMIN_PASSWORD_HASH`. Reset (1.7.1+): hash on main, then `ssh server-gate exec <app> python -m app.cli set-password --hash '<hash>'` (kv + state snapshot), and set the same hash in the Coolify env (`nw-deploy env --runtime-only`) so an import failure cannot lock the customer out. Never put the password in this repo. Lockout: `python -m app.cli lock-status` / `unlock-login`. |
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
- **The newest `daangn-alert-state` artifact after any boot is an EMPTY snapshot** (248 bytes,
  `keywords: []`, uploaded 1-2 s BEFORE the boot import; seen 2026-11-29T14:59:13Z). The
  safe-deploy fallback now runs `scripts/select_snapshot.py`: newest USABLE snapshot only
  (non-empty `keywords`, >= 300 bytes, matching `customer_id`), and the deploy stops with a FATAL
  message when none exists instead of booting with 0 keywords. Tests: `tests/test_snapshot_select.py`.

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

## 1.4.0 (2026-11-29) live 04:50:35Z, commit c2c0720

### 1.3.0 stall root cause (this is why the customer saw nothing for 65 min)

`app/poller.py::run_cycle` used a local variable named `pool` (a list of keywords), which shadowed
the module-level `pool()` that owns the `ThreadPoolExecutor`. Every cycle after the first one raised
`TypeError: 'list' object is not callable` before fetching, so no cycle ever completed and no alert
went out for 65 minutes (2026-11-29 02:2x to 03:3x). **`/healthz` kept answering 200 the whole
time** because it only reported process liveness, not cycle freshness: the poller thread was alive
and crashing in a loop while gunicorn served the health endpoint. The old watchdog was evaluated at
the end of a cycle, which never ran, so no incident fired either.

1.3.1 removed the shadowing. 1.4.0 fixes the two things that let a stall stay invisible.

### What changed in 1.4.0

- **Stall monitor thread** (`app/poller.py`): a dedicated daemon thread that is not the poller, so a
  stuck or crashed poller cannot silence it. It uploads an incident and (when OPS_* is set) pings
  the ops chat as soon as `now - last_cycle_at` passes `STALL_CYCLE_SEC` (240s).
- **`/healthz` answers 503** once the last cycle is older than `HEALTH_MAX_AGE_SEC` (300s)
  (`{"ok":false,"lastCycleSecondsAgo":...}`). A stale cycle is now a failed health check instead of
  a green lie. `/livez` is a new liveness probe with no cycle logic.
- **Docker `HEALTHCHECK` moved to `/livez`**, so the orchestrator restarts a wedged process but does
  not kill the app for a 5-minute index hiccup it would recover from.
- **`upsert_keyword_snapshot`** carries `id`, `created_at` and `send_count` across a deploy. Before
  this, a restored keyword came back with `send_count = 0`, which the cold-start guard read as "a
  brand new keyword" and the whole 30-min backlog was alerted (the 04:0xZ burst).
- **`COLD_WINDOW_ONLY`** (default on): a keyword that has never sent anything only alerts on
  listings created after the keyword's own `created_at`, so a fresh container or a new keyword
  cannot backfill.
- **Repost skip via `boostedAt`**: `daangn.is_repost()` drops a 끌올 listing whose
  `boostedAt - createdAt` is over `REPOST_MIN_AGE_MIN` (10 min) and marks the id seen.
- **`cli sight-stats`** reports first-appearance lag (createdAt -> the first cycle that saw the id in
  any query) and splits boosted vs plain, so "our polling is slow" can be told apart from "Daangn's
  index is slow".
- Env as deployed (`/tmp/kmong-work/4985734-daangn-alert/env.coolify`): `VARIANT_SLOTS=4`,
  `BASE_EVERY=2`, `REPOST_MIN_AGE_MIN=10`, `STALL_CYCLE_SEC=240`, `HEALTH_MAX_AGE_SEC=300`,
  `POLL_INTERVAL_SEC=30`, `FETCH_WORKERS=12`, `COLD_WINDOW_ONLY=1`, `REPOST_SKIP=1`.
- Tests: 27 (`python -m unittest discover -s tests`), including the stall monitor, the 503 path, the
  state round-trip that keeps `id/created_at/send_count`, the cold-start cutoff and the repost skip.

### Verified 2026-11-29 06:12-06:20Z (task 98fe94d9, read-only)

- `/healthz`: `version 1.4.0, ok true, keywords 18, lastCycleSecondsAgo 10-71, lastError null`,
  cycles 84 -> 90 in six minutes; `/livez` `{"ok":true}`.
- 86 cycles between 04:51Z and 06:13Z. Gap median 59s, p90 83s, **max 119s**, zero gaps over 240s,
  so no stall. 552 alerts in the 120-min window, 552 sent, 0 errors, 0 duplicate article ids, 0
  alerts older than 30 min at send time.
- **No boot burst.** First 10 minutes after boot (04:47:55-04:57:55Z): 36 alerts, all 36 from
  listings created 04:44:23-04:53:31Z (all within 10 min of boot; nothing older was replayed). The
  steady-state rate is about 46 alerts per 10 min, so 36 is below normal, not a backlog replay.
- **send_count carried across the deploy, no reset** (05:18Z snapshot -> 06:13Z): 고야드 10->10,
  보테가 16->20, 발렌시아가 25->33, 몽클레르 19->28, 프라다 43->63, 다미아니 0->2, 샤넬 72->112,
  루이비통 51->69, 에르메스 39->51, 디올 62->94, 구찌 58->84, 셀린느 16->25, 로에베 4->8,
  마르니 1->3, 생로랑 24->31, 펜디 11->17, 버버리 84->135, 발렌시아 4->4.

### Measured 1.4.0 lag (alerts sent after 04:55Z, first sighting from the live DB)

Pulled the live sqlite read-only (`ssh server-gate exec <app> cat /app/data/alert.db` + `-wal`) and
joined alerts to sightings. n=356, **median 208.9s, p90 463.1s, p95 521.5s, max 605.0s, min 14.9s**,
within 120s 27.0%, **within 180s 43.3%**, within 300s 68.0%, duplicate ids 0.

- Baseline 1.3.1 (same method, 04:37Z export): n=233, median 267.9s, p90 784.9s, p95 1102s,
  35.6% within 3 min. 1.4.0 is -22% median, -53% p95, +7.7 points within 3 min.
- **Split by via**: base query n=226 median 222.7s (40.7% within 180s), narrow variant n=130 median
  186.8s (47.7%). Deterministic, so the two numbers move together.
- **Reposts are 0% of the sample**: `boostedAt == createdAt` for all 356 (median delta 0.0s), so every
  late alert is a genuinely late first sighting in Daangn's search index, not a 끌올 replay.
- **Decomposition** (the important one): `createdAt -> first sighting in any query` median 197.7s
  (p90 443.3s); `first sighting -> Telegram send` median **12.0s** (p95 30.2s, max 37.0s). Our own
  pipeline is not the problem; discovery in Daangn's ranked window is.

### Why 3 minutes is still missed, and the one lever left (not deployed)

Probe on 2026-11-29 06:21Z for 샤넬, 9 query strings, from main:

- **An identical query returns an identical 269-id set every time** (3 fetches in a row, overlap
  269/269/269). The old note "the window rotates between polls" is wrong: repeating a query adds
  nothing. Only a NEW query string adds coverage (샤넬 vs 샤넬 가방 overlap 52/272).
- Union of base + the 4 slots we poll = 910 ids; union of all 9 windows = 1783 ids (**1.96x**).
- One query costs 2.1-3.3s. 90 queries at 12 workers = about 19-29s of fetching, and the cycle's
  median 59s includes the 30s `POLL_INTERVAL_SEC` idle.
- The newest listing inside a window was 507s to 1183s old at probe time (`new_15min` 0-5 of 270
  items). Daangn agrees that recent items rank high only sometimes, so a 100% under-3-minute
  guarantee is not reachable from our side.

Highest-impact lever, in one change: **poll all 9 distinct windows per keyword per cycle instead of
the rotating 4 plus a repeated base** (`VARIANT_SLOTS=8`, `BASE_EVERY=1`, all 8 suffixes), with
`FETCH_WORKERS` raised (12 -> 24) and `POLL_INTERVAL_SEC` cut (30 -> 10) to keep the cycle near 45s.
That is 1.96x the ids per cycle and a shorter sample interval, i.e. roughly 2.5x faster expected
discovery: the 197.7s discovery median should land near 80s, putting most alerts inside 180s. Cost:
about 162 requests per cycle (currently 72-90) against a public endpoint, so it needs a measured
before/after run, not a blind push. The tail (605s max) stays, because it is Daangn's ranking.

### Bot blocker (unchanged, see "Telegram bot")

The customer's account still cannot create a bot (CREATE_BOT_BLOCKED) and Bot API has no create
method (`createManagedBot`/`createBot` -> 404; only `getManagedBotToken` exists, and it needs a
managed bot that someone already created). There is no MTProto user session on this host
(no telethon/pyrogram, no `~/.config/matrix-cli`, no `*.session`), so a bot on our pokfulaam account
needs one human action in BotFather. Alerts still go to chat 1122174433 (`TELEGRAM_CHAT_ID`), so the
customer receives nothing yet: this is the delivery blocker, not the poller.

## 2026-11-29 06:28-06:45Z: wide-config attempt (all 9 windows, conc 24, 10s) -> Daangn 429, rolled back

Task 0a2330f3 tried the "one lever left": poll all 9 windows per keyword per cycle.

### Rate-limit probe BEFORE changing config (in-container, same fetcher + egress)

3 full passes x 162 query strings (18 kw x [base + all 8 variants]) at concurrency 24, from the app
container (`ssh server-gate exec <app> python -`): **486/486 HTTP 200, 0 x 403, 0 x 429, 0 x 5xx**,
no schema change (`buySellArticles` present every call), **no id collapse** (median ~271 ids/query,
stable across passes: 271 / 272 / 271), sustained 7.6-14.5 req/s. Per-pass wall: 21.2s / 15.2s / 11.2s;
union distinct ids per pass 27959 / 28592 / 27959. Raw: `/tmp/kmong-work/4985734-daangn-alert/probe-result.txt`.
The env vars are read from env as required: `config.VARIANT_SLOTS`/`BASE_EVERY`/`FETCH_WORKERS`/
`POLL_INTERVAL`; with `VARIANT_SLOTS=8` (pool is 8) `slots=min(8,8)=8`, so all 8 variants plus the
`BASE_EVERY=1` base = 9 windows per keyword per cycle = 162 queries.

### Wide config got rate-limited under sustained load (the probe was too short)

Deployed via `scripts/safe-deploy.sh` at 06:29-06:31Z (live env confirmed 8 / 1 / 24 / 10). It ran
healthy for ~3 minutes (cycles 13-17, 06:32-06:35Z), then **every request returned HTTP 429** (from
cycle 18, 06:35:29Z). An in-container single probe then returned `429 len=0` instantly for all queries.
So a 48-second clean probe does NOT predict sustained behaviour: Daangn rate-limits this egress after
~4 minutes of ~6 req/s.

### Why it stayed blocked (no 429 backoff) and how it cleared

The poller has no 429 backoff: each ~11s cycle re-fired all 162 queries, so the token bucket never
refilled and it spiralled. Pausing polling (`global_on=0`) cleared the 429 in **~3-4 minutes** (a
single request then returned 200 with a full payload). Short cooldown, not a permanent ban, but any
config that ever trips it will spiral until it stops hammering. `daangn.fetch_articles` raises
LoaderError on 429 and the poller simply retries next cycle. **A backoff-on-429 (or on repeated
all-failed cycles) is a prerequisite for any future rate increase and is NOT implemented.**

### Rolled back to the proven 1.4.0 config

Restored `env.coolify` exactly from `env.coolify.bak-20261129T062543Z` and redeployed via
`safe-deploy.sh`: **VARIANT_SLOTS=4, BASE_EVERY=2, FETCH_WORKERS=12, POLL_INTERVAL_SEC=30**,
STALL_CYCLE_SEC=240, HEALTH_MAX_AGE_SEC=300, APP_VERSION=1.4.0. Post-restore: 429 cleared (5/5 test
queries 200), healthz ok / livez ok, 18 keywords, `seen` 1762, 0 duplicate article ids, `lastError`
null through cycles 2-4. The ~34-alert catch-up after the ~6 min outage: every article createdAt
within 10 min of boot, 0 older than 30 min, 0 duplicates -> genuinely new posts, not an old backlog.

### Measured lag

- Wide config, the ~3 min it ran healthy (06:32-06:35Z): all catch-up of posts created in the deploy
  gap (n=26, created before polling started), so it does NOT measure fresh-post latency;
  created->first_seen median 301s there is Daangn index time for pre-existing posts.
- Restored 1.4.0 config, first ~4 min after resume: n=32, **median 231.2s, p90 478.1s, p95 497.1s,
  max 587.8s**, within 120s 21.9%, within 180s 34.4%, within 300s 71.9%; created->first_seen median
  208.3s, first_seen->send median 21.0s. Inflated by the outage catch-up; steady state reproduces the
  prior 1.4.0 (median ~208.9s, 43.3% within 180s).

### Conclusion: 3-minute median is not reachable at a sustainable rate

Widening the windows is the right discovery lever, but this single egress is throttled above a
sustained rate somewhere between ~1.4 req/s (the 1.4.0 config, clean for hours) and ~6 req/s (429
within ~4 min). Meeting 3 min needs either that rate (blocked) or an architectural change: add a
429-backoff guard first, then test a middle cadence (all 9 windows at a slower interval that keeps
the average near ~1.5-2 req/s). Future work; not shippable blind.

## 2026-11-29 06:57-08:05Z: throttle resilience (1.5.0) + proxy spread test (1.6.0) -> final 1.6.1

### Why: the wide-config 429 spiral

The 06:28Z wide attempt drew HTTP 429 on every request after ~4 min and the poller had no
429 handling, so each cycle re-fired all 162 queries, the allowance never recovered, and one
throttle burst became `all 162 search requests failed` for ~6 minutes. 1.5.0 fixes that.

### Phase 1 design (app/throttle.py, 47 tests)

- **RateLimiter** (token bucket): caps the average at `RATE_LIMIT_RPS` (default 1.6) with a
  burst allowance of `rate * RATE_LIMIT_BURST_SEC`. On a 429/403 it halves the rate and drains
  the allowance; after `RATE_RECOVER_SEC` (60s) clean it recovers 5%/success up to the base.
- **Breaker**: after `BREAKER_THRESHOLD` (8) consecutive throttled requests it pauses polling
  for `BREAKER_PAUSE_SEC` (180s). While open, `run_cycle` completes empty: the cycle clock stays
  fresh, `/healthz` answers `ok:true` with `throttled:true` and `throttledUntil`, and no
  `all requests failed` / `empty_results` incident fires. `MAX_ATTEMPTS` bounded retries
  (3) with exponential backoff + jitter, `Retry-After` honoured. A throttle is now a
  `ThrottledError`, never a generic failure.
- `/healthz` adds `throttled`, `throttledUntil`, `throttledCycles`, `ratePerSec`,
  `rateLimitBase`, `recentThrottles`, `breakerOpens`, `proxies`, `healthyEgresses`,
  `egressQuarantine`, `proxyStats`.
- Resuming after a pause is safe: `ALERT_MAX_AGE_MIN=30` plus the re-check right before send,
  so no backlog flood (verified: after the 06:28 outage every catch-up alert was <30 min old).

**Phase 1 verification (1.5.0, proven config + RATE_LIMIT_RPS=2.0, live 07:03Z):** 21 cycles
in ~21 min, 1446 requests ok / 0 errors / 0 throttles, `lastCycleSecondsAgo` <= 55 always,
127 alerts, 0 duplicate ids, 0 alerts older than 30 min, max sighting gap 126s (limit 240).
Lag n=66: median 185.8s, p90 502.3, p95 594.7, 25.8% <=120 / 48.5% <=180 / 68.2% <=300;
created->first-seen 165.8s, first-seen->send 17.0s. Fresh posts (created after boot) n=35:
median 156.9s, 62.9% <=180s.

### Phase 2: house SOCKS5 fleet survey (2026-11-29 07:05-07:29Z)

Only 4 of the 8 house nodes were reachable (external-3/4/5/7 down, as the proxies skill says).
All 4 exit in Korea. One healthy fetch: 345-361 KB, 268-278 ids.

| endpoint | egress ISP | warm seq median | 90s at ~0.3 rps | retest after cooldown |
|---|---|---|---|---|
| p1 100.106.186.29 | Amazon (Incheon) | 3.34s | 30/30 HTTP 200 | 200 |
| p2 100.95.175.9 | SMILESERV | 3.30s | 133/133 HTTP 429 | still 429 |
| p3 100.101.255.71 | SK Broadband (Seoul) | 2.93s | 28/28 HTTP 200 | 200 |
| p4 100.75.14.80 | SMILESERV | 3.26s | 133/133 HTTP 429 | still 429 |

**p2/p4 are hard-blocked by Daangn**, not cooling down: 429 at 0.1-0.8s even at <0.2 rps ten
minutes after any load. p1/p3 serve full pages. Lesson: a single sequential session is
latency-bound at ~0.25-0.35 rps (3-4s per request), so a "1.5 rps" sequential probe actually
measures ~0.3 rps; concurrency is required to reach a rate.

### Phase 3: wide config over 3 egresses (1.6.0, live 07:31:15Z)

Config: `VARIANT_SLOTS=8 BASE_EVERY=1 FETCH_WORKERS=24 POLL_INTERVAL_SEC=10 RATE_LIMIT_RPS=4.2
RATE_LIMIT_BURST_SEC=15 PROXIES=<p1>,<p3>,direct` (labels p1, p2, direct; p2 = 100.101.255.71).
162 queries/cycle, round-robin per request, 54 per egress per cycle, ~40-50s cycle.

**25+ min result: clean.** cycles 40, 5346 requests (1782 per egress), **0 x 429, 0 x 403,
0 x 5xx, 0 errors**, no quarantine, breaker 0, rate stayed 4.2, 135 alerts, 0 duplicates,
0 older than 30 min, max sighting gap 103s.

Fresh-post latency, n=136 alerts over 26 min (T0 07:31:15Z):

| metric | 1.4.0 baseline (n=356) | 1.5.0 proven cfg (n=66 / fresh 35) | 1.6.0 wide 3-egress (n=136 / fresh 110) |
|---|---|---|---|
| median | 208.9s | 185.8s / 156.9s | **201.3s / 186.7s** |
| p90 | 463.1s | 502.3 / 358.2 | 473.8 / 434.7 |
| p95 | 521.5s | 594.7 / 429.3 | 506.9 / 486.7 |
| max | 605.0s | 619.2 / 440.2 | 623.6 |
| <=120s | 27.0% | 25.8 / 37.1 | 22.1 / 25.5 |
| <=180s | 43.3% | 48.5 / 62.9 | 42.6 / 48.2 |
| <=300s | 68.0% | 68.2 / 77.1 | 69.9 / 76.4 |
| created->first-seen | 197.7s | 165.8 / 149.3 | 177.5s |
| first-seen->send | 12.0s | 17.0 / 11.0 | 9.0s |

**The median did NOT get under 180s** (186.7s on fresh posts; 48.2% <=180s). 1.96x the windows
at 3x the rate bought ~10% discovery (-20s) over the baseline, because Daangn's own index lag
(`createdAt` -> first appearance in ANY ranked window, ~150-180s) dominates. 1.4.0 and 1.5.0
sent 36-40 alerts per 10 min with zero errors; the wide config sent ~50 with zero errors, so
the extra rate buys volume coverage, not freshness.

Two design lessons from the probes:
- The first 10-min probe wedged: every 429 from the two blocked proxies halved the *global*
  rate (6 -> 0.15 in seconds), so `acquire()` starved all workers and the run never finished.
  Fixed in `3c391c5`: with more than one egress a refusal records a throttle without cutting
  the global rate, and `143a097` takes the refused egress out of the rotation for
  `EGRESS_COOLDOWN_SEC` (120s). `a6b67a1` scales the limiter to the healthy share so the
  survivors are not over-driven.
- `PROXIES` accepts a literal `direct` entry, so this host's own egress can join a spread
  next to the SOCKS endpoints. Labels are positional: with `PROXIES=<a>,<b>,direct` they are
  p1, p2, direct.

### Final config (1.6.1) and why

Reverted to the proven single-egress config: `VARIANT_SLOTS=4 BASE_EVERY=2 FETCH_WORKERS=12
POLL_INTERVAL_SEC=30 STALL_CYCLE_SEC=240 HEALTH_MAX_AGE_SEC=300 RATE_LIMIT_RPS=2.0`, no
`PROXIES`. Reasons: the wide spread was clean but ~20s better at best on fresh posts while
tripling the request load on a public endpoint and depending on two shared house proxies that
Daangn already hard-blocks at the sibling endpoints (p2/p4). The 3-minute median is not
reachable from our side; Daangn's index lag is the wall. The throttle guard is what makes the
proven config safe under any future burst: a 429 storm now pauses for 3 minutes and resumes
clean instead of going dark for 6 minutes.

If the spread is ever revisited: keep `RATE_LIMIT_RPS` = sum of each egress's proven rate
(1.4-1.5 here), expect the two SMILESERV endpoints to stay blocked, and watch
`/healthz` `proxyStats` / `egressQuarantine`. The proxy URLs (credentials included) live only
in `/tmp/kmong-work/4985734-daangn-alert/env.wide` and the Coolify runtime env, never in git.

## 2026-11-29 send-path hardening (switching the bot to the customer)

The app now runs on the customer chat id `TELEGRAM_CHAT_ID=8760309454` (customer `@abc31121`);
`OPS_TELEGRAM_CHAT_ID` stays `1122174433` so the watchdog still reaches us. Until the customer
presses 시작 the Bot API answers `400 Bad Request: chat not found`, which is expected.

Two bugs fixed in `app/poller.py` (commit e7d77a0):

- `run_cycle` did `_send_fail_streak += 1` with no `global`, so the FIRST failed Telegram send
  raised `UnboundLocalError` and killed the cycle before the error alert row was written. Adding
  `global _send_fail_streak` fixed it; before this a customer who had not pressed 시작 would have
  produced a crashing, unrecorded send loop.
- A destination-chat error no longer burns the per-article `_attempts` cap (5 attempts ≈ 2.5 min).
  Such a post stays unseen and is retried, so listings found between the chat-id switch and the
  customer pressing 시작 still go out instead of being skipped for the life of the process.
- `telegram.ok` in `/healthz` is now BOT health (getMe / 401), not the last send result: a `chat
  not found` sends the error to `telegram.error` but leaves `ok` true, so a not-yet-started chat
  does not read as "the bot is broken".

Note: a listing that is only found while the chat is unreachable can still be dropped by the
pre-existing repost rule (`REPOST_MIN_AGE_MIN`=10) if it resurfaces more than 10 min after it was
created, independent of Telegram. Bottega-style posts under that age stay pending and send.

## 1.7.0 (2026-11-29) seen-set audit + flush + Telegram 429

The exported state showed seen rows for articles whose alert never went out (chat not found
since 08:15Z). Read-only SQL on the live DB settled it: **failed sends never mark seen**. The
culprit was the repost branch:

- `seen` total 2760 (DB restored by the 08:19:09Z state import, 2332 rows carry that import
  stamp). 997 had a `status='sent'` alert row; **1763 had none** (1708 no alert row at all,
  55 had only `status='error'` rows).
- 0 seen rows existed before their article's first failed send; all 57 error+seen rows were
  seen *after* the error, i.e. by the repost branch in a later cycle.
- Root cause: Daangn stamps `boostedAt == createdAt` on **every** new post. Measured from
  `sightings`: 683/683 first seen within 30 min had `boostedAt - createdAt <= 0`, and 7483 of
  36237 rows overall. `is_repost()` only checked `boosted_at` truthiness, so every ordinary
  listing first seen more than `REPOST_MIN_AGE_MIN` (10) minutes after posting was marked seen
  and dropped unsent. 62/62 articles created 08:56-09:09Z were silently dropped this way.
- Fix: `is_repost()` now requires `boostedAt - createdAt > REPOST_BUMP_MIN_SEC` (default 300s).
  A creation-time boost is not a repost.

Also in 1.7.0:

- **Backlog flush.** When more than `MAX_SENDS_PER_CYCLE` (15) fresh unseen listings are
  pending (chat outage, redeploy, throttle pause), one cycle drains up to
  `BACKLOG_FLUSH_MAX_SENDS` (150) of them, oldest first, against the 30-minute age window
  frozen at cycle start, with a `BACKLOG_FLUSH_MAX_SEC` (210s) time guard. Normal cycles keep
  the 15 budget. This is what makes the first successful send after the customer presses
  시작 deliver the 10-30 minute backlog instead of trickling 15/cycle until it ages out.
- **Telegram 429** is `telegram.TelegramRateLimit`: one `retry_after` backoff (capped by
  `TELEGRAM_RETRY_MAX_SEC`, 30s), never consumes a listing's 5-attempt budget, never flags the
  bot unhealthy, and a second 429 stops the cycle with every remaining listing still unseen.
  `/healthz` shows `telegram.rateLimited`.
- State import preserves `seen_at` instead of re-stamping every restored row at import time.
- CLI: `send-card --keyword X --chat <id>` (one-off ops proof send, does not touch
  `TELEGRAM_CHAT_ID`), `repair-seen [--apply]` (un-see never-sent, non-bumped rows still inside
  the 30-minute window; printed counts, deletes only with `--apply`).

`ssh server-gate exec` DOES accept a stdin script (`ssh server-gate exec <container> python - <
file`), which is how the read-only SQL audit was run; NOTES' older "no stdin" line applies only
to the rsync/cat data-copy path.

### 1.7.0 deployment verification (2026-11-29 ~09:54Z)

- safe-deploy: pushed `86378bc`, Coolify deployed, `/healthz` 200 `version 1.7.0`, state import
  `{"alerts":980,"keywords":18,"seen":2819}` (18 keywords kept).
- `repair-seen --apply`: scanned 1908 seen rows without a sent alert row, deleted 96 that were
  still inside the 30-minute window and were not genuine bumps; 1812 were already too old to
  send. A second dry run reports `unseen_and_fresh: 0`.
- Seen set after boot: `seen_total 2723`, `seen_max 09:44:04Z`, **`seen_after_boot 0`** over five
  cycles, while 28k sightings were recorded and 5 send attempts failed with `chat not found`
  (4 distinct articles, retried, still unseen). Before the fix the set grew ~6 rows/min with
  zero sends.
- Flush + 429 proven on the deployed image with a throwaway DATA_DIR (`sim_flush.py`): 20
  pending fresh listings -> `flush: 20`, 20 sent in one cycle, 0 error rows; a one-off 429 on
  the 3rd send was retried (`rateLimited 1`, attempts {}); a 32-minute-old listing was neither
  sent nor marked seen.
- Login: GET /login 200, POST admin 302 -> /, settings 200 (41 KB, 로그아웃, version 1.7.0).

## 2026-11-29 10:40-10:50Z: delivery prep for order 7764719 (task 697dc5a0)

Operating state at the time: 1.7.0 live, 18 keywords, TELEGRAM_CHAT_ID=8760309454 (customer,
has NOT pressed 시작), OPS_TELEGRAM_CHAT_ID=1122174433. Every send fails with
`400 Bad Request: chat not found`; last successful send 08:13:54Z, 119 error rows since
08:15:39Z, and **0 new `seen` rows in the last 30 min** (the 1.7.0 fix holds: a failed send
never marks seen). `/healthz` ok, cycles advancing, no stall, no throttle.

### Admin login and password reset

- The login form POSTs `username` + `password` to /login with no CSRF and answers 302 -> / on
  success (200 with `아이디 또는 비밀번호가 맞지 않습니다` on failure); the settings page then
  returns 200 with `로그아웃` and the version.
- The hash the app checks is `_password_hash()` in `app/web.py`: **DB kv `admin_password_hash`
  first, then the env `ADMIN_PASSWORD_HASH`**. Before this run the kv row did not exist, so the
  env hash was in use.
- Reset 2026-11-29 10:42Z: generated a 20-char random password, hashed with
  `werkzeug.security.generate_password_hash(pw, method="pbkdf2:sha256:260000")` (the same method
  the in-app change does), wrote it with a one-off `ssh server-gate exec <app> python - < script`
  call (`db.kv_set("admin_password_hash", ...)`, verified read-back), AND updated
  `ADMIN_PASSWORD_HASH` in `/tmp/kmong-work/4985734-daangn-alert/env.coolify` and applied it with
  `nw-deploy env --file ... --runtime-only` (env bulk PATCH upserts, it does not restart the app;
  healthz and the cycle counter were unchanged afterwards). Verified: old password -> rejected,
  new password -> 302 -> settings 200.
- The password value is given to the customer only (engineer RESULT -> delivery message). The
  hash is not a credential: it lives in the Coolify env and in the DB kv, and `state.export_state`
  includes kv, so safe-deploy carries the new hash across every redeploy. **Never put the password
  in this file, a commit, or a memory.**
- `ssh server-gate exec <app> python - < script.py` works for one-off in-container code (stdin
  script); arguments after `-` arrive as argv and must not contain spaces (a pbkdf2 hash has none).

### Backlog at 1.7.0 (measured, not estimated)

Probe (read-only copy of run_cycle's job fan-out: 90 queries, base + 4 rotating variants, then the
same fresh/keyword_hit/seen/matches/repost filters) at 10:39:47Z:

- **122 candidate cards pending**, created 10:09:56Z-10:38:01Z, ages 106s-1791s (max 29.9 min).
  Per keyword: 구찌 22, 버버리 21, 샤넬 17, 디올 15, 프라다 9, 에르메스 7, 루이비통 7, 발렌시아가 5,
  생로랑 5, 몽클레르 3, 펜디 3, 보테가 2, 셀린느 2, 고야드 2, 로에베 1, 발렌시아 1; 0 fetch errors.
- Normal cycle cap `MAX_SENDS_PER_CYCLE=15`; with more than 15 pending one cycle flushes up to
  `BACKLOG_FLUSH_MAX_SENDS=150` oldest-first inside a `BACKLOG_FLUSH_MAX_SEC=210` guard.
- Age: `ALERT_MAX_AGE_MIN=30`, re-checked immediately before every send (flush compares against
  the cycle-start clock). `tests/test_poller_cycle.py::test_aged_out_listing_is_not_flushed` and
  `tests/test_core.py::test_fresh_window` cover it; 58 tests pass.
- Therefore the first successful send after 시작 delivers the whole visible 30-minute window in
  one flush: about 120 cards in ~2-3 minutes at the 0.6s pacing, then the steady ~5 cards/min
  measured before the chat broke (45-61 sent per 10 min, 07:00-08:13Z).
- Risk if Telegram 429s that burst: the cycle stops after a second 429 and the rest stay
  retryable, but the oldest of them can age past 30 min before the next cycle.

### One real card sent to the ops chat (production send path)

`telegram.send_alert(article, "샤넬", chat_id="1122174433")` (the function `app/cli.py send-card`
calls) with the newest live listing at 10:40:48Z:

- message_id **3396**, photo true, chat 1122174433. Listing: 샤넬 카프스킨 화이트 블랙 스니커즈,
  1,700,000원, 삼성동, created 10:33:54Z (6 min before send), 413.9s lag.
- Confirmed the message exists and carries photo + caption + both inline buttons with
  `editMessageReplyMarkup` on that message id (ok:true, has_photo true).
- Screenshot: `/tmp/kmong-work/4985734-delivery/telegram-card-3396.png`. **It is a render of the
  exact delivered payload** (photo bytes, `build_caption` text, `build_keyboard` rows) in a
  Telegram-style phone frame, not a capture of a Telegram client: this host holds no Telegram user
  session, and the ops chat is a private chat. The API message id is the delivery proof; the PNG
  is what the customer will see.

### Artifacts API

`cli artifacts-test` inside the container at 10:44:23Z: `{"status":200,"body":
{"success":true,"data":{"id":"b0866f27-9825-48d1-803e-d19808049633","matched":true,
"customerId":"dfb4c137-b41f-4e33-a513-e34884be6c9e"}}}`. `artifacts-check 4985734` shows the row
`daangn-alert-devnote 2026-11-29T10:44:33` plus the 30-minute `daangn-alert-log` /
`daangn-alert-state` rows (newest 10:24:52Z; the state file on disk 1.39 MB at 10:24:52Z).
`cli state-upload` only queues the upload in a thread and the CLI process exits, so it is not a
reliable one-off trigger; the periodic 30-minute upload is.

### Bot status

`getChat 8760309454` still answers `400 Bad Request: chat not found` at 10:40Z: the customer has
not pressed 시작 on `https://t.me/neoworks_test_260930_bot`. `getMe` is the bot
@neoworks_test_260930_bot (id 8995903940), name 당근 키워드 알림봇. Do not change
TELEGRAM_CHAT_ID and do not "fix" the chat-not-found error: it disappears when they press 시작.
The watchdog posts a `telegram_failing` incident to the ops chat every 30 minutes while this
lasts (newest 10:29:55Z), which is expected.

## 1.7.1 (2026-11-29) admin lockout fix, DB-backed login attempts

The customer could not log into the settings page (「아이디나 비번 틀리다고 나와요!」, order 7764719).

- Reproduced from outside the container: `POST /login` `admin` + the password handed over at 10:42Z
  returned **200 with 「아이디 또는 비밀번호가 맞지 않습니다.」** (not the lockout text).
- **Not a state-import revert.** The container's PID 1 started 2026-11-29T09:54:33Z (the 1.7.0
  deploy) and did not restart after the 10:42Z reset, so the kv row written then was still live.
  `check_password_hash` returned False for that password against BOTH the kv hash and the env hash:
  the hash stored at 10:42Z was never the hash of the password the customer received.
- The env hash in the running process is the one from the 09:54Z container start: `nw-deploy env
  --runtime-only` patches the stored env but does not restart, so a later `docker exec` shows the
  old value. A *new* container gets the current stored env.
- **Login throttling was invisible and unclearable**: `app/web.py` kept failures in a module dict
  (8 per IP per 10 min), unreadable from outside the process and cleared only by a restart.
  Now in the DB: table `login_attempts(ip, ts)`; check with `cli lock-status`,
  clear with `cli unlock-login [--ip ADDR]`; a successful login clears that address's rows, and
  every failure logs `login failed ip=... attempts=n/8` in the app log.
- **Reset path is now one command**: `python -m app.cli set-password --hash '<werkzeug hash>'`.
  It writes kv `admin_password_hash` and calls `state.save()`, so the snapshot (and therefore the
  next redeploy's state import) carries the hash. Generate the hash on main, never send the
  password into the container.
- Both stores were set to the same hash this time: the kv row AND the Coolify env
  `ADMIN_PASSWORD_HASH`. The app prefers kv; the env is the fallback if a state import ever fails,
  so a redeploy can no longer lock the customer out. `tests/test_web_state.py` asserts the state
  export/import round trip keeps `admin_password_hash`, the lockout threshold and the clear-on-success,
  and that the username is exactly `admin` (case-sensitive).
- 61 tests. Version 1.7.1.

### 1.7.1 verified (2026-11-29 11:21-11:25Z, safe-deploy)

- Before: `POST /login` admin + the 10:42Z password -> 200 「아이디 또는 비밀번호가 맞지 않습니다.」.
  In the old container (PID 1 started 09:54:33Z, no restart since) `check_password_hash` was False
  for that password against BOTH kv and env hashes; kv was the effective source.
- Deploy: safe-deploy exported the state (kv `admin_password_hash` present in the snapshot), pushed
  `6784753`, Coolify built 1.7.1, import `{"alerts":989,"keywords":18,"seen":2898}`.
- After: kv hash == env hash (same pbkdf2 value), `lock-status` shows 0 attempts (the new DB plus
  an import that does not carry `login_attempts` cleared the customer's earlier failures).
- Login from outside through the Worker, twice with a logout in between: POST 302 -> /, settings
  200, `로그아웃` present, **18 kw-cards**, version 1.7.1. A wrong password still returns the
  credential error and records `login failed ip=... attempts=1/8`; `unlock-login` cleared it.
- `/healthz`: `ok true, version 1.7.1, keywords 18, lastError null, throttled false`.
- **The password survived this redeploy**, which is the proof that the export/import path carries it.

## 1.7.2 (2026-11-29) Telegram group delivery + stall-heartbeat fix

### Delivery target moved to the customer's Telegram group

- **New `TELEGRAM_CHAT_ID` = `-1005724008405`**, chat title **「키알2」**, type **supergroup**.
  The bot `@neoworks_test_260930_bot` (id 8995903940, on our build account pokfulaam) is a
  **member and then administrator** of it; the customer's two accounts are in the group.
- **Old value (for rollback): `TELEGRAM_CHAT_ID=8760309454`**, the customer `@abc31121`
  (first_name 원준햄) private chat. The customer pressed /start there at 11:08Z, so the private
  chat was reachable and receiving cards up to the 11:22:21Z container restart. Switch back only
  by editing `/tmp/kmong-work/4985734-daangn-alert/env.coolify` and running safe-deploy again.
- `OPS_TELEGRAM_CHAT_ID=1122174433` is UNCHANGED: the watchdog still reaches us, never the group.
- How the group was found (getUpdates from inside the container, token read from the env and never
  printed): `getWebhookInfo` showed **no webhook** (`url: ""`), so `getUpdates` worked directly and
  no `deleteWebhook` was needed. Pending updates (11) proved:
  - update **17262069** `my_chat_member` chat **-1005724008405** supergroup 「키알2」:
    `old_status: left -> new_status: member` (the bot was added), 2026-11-29T11:21:47Z.
  - update **17262070**: `new_chat_members` includes `[8995903940, neoworks_test_260930_bot,
    당근 키워드 알림봇]`.
  - update **17262073** `my_chat_member`: `member -> administrator` (bot promoted).
  - Four `/start@neoworks_test_260930_bot` messages in -1005724008405 (updates 17262071/072/074/075/076).
- The app never calls getUpdates (send-only), so the switch is an env change only: no webhook to
  unwind, no polling offset to manage. `chat_id()` reads kv `telegram_chat_id` first (never set
  here) then the env, so the new env value is what every send path uses.

### False `loop_stalled` fixed: the stall monitor measures progress, not only completed cycles

- Incident 2026-11-29 11:14:37Z: a backlog-flush cycle ran **245s** (BACKLOG_FLUSH_MAX_SEC=210
  send budget + the fetch phase) and wrote `loop_stalled` ("no cycle completed for 245s, limit
  240s") while `/healthz` stayed 200 and every cycle was healthy. `last_cycle_epoch` was only set
  at the END of a cycle, so a legitimate long flush looked identical to a wedged poller.
- Fix (`app/poller.py::touch_progress`): the stall heartbeat `STATE.last_cycle_epoch` is now
  refreshed at each real progress point, not just at cycle end:
  - the start of `run_cycle`,
  - every returned fetch result in the collection loop,
  - every send iteration in the (possibly long) flush loop.
  A genuinely wedged poller stops touching it and still trips `STALL_CYCLE_SEC`; `/healthz` still
  turns 503 at `HEALTH_MAX_AGE_SEC`. Config is unchanged (`STALL_CYCLE_SEC=240`,
  `HEALTH_MAX_AGE_SEC=300`), so the healthz 503 threshold keeps its margin.
- Regression test `tests/test_poller_cycle.py::SendPath20261129Test::test_long_flush_refreshes_stall_heartbeat`:
  a 20-card flush with a stale pre-cycle heartbeat advances the heartbeat between the first and
  last send and stays far below the 240s limit at the last send. 62 tests pass.
- Version **1.7.2** (`app/config.py` default and the Coolify env `APP_VERSION`).

### 1.7.2 deploy + verification (2026-11-29 12:32-12:39Z)

- Deployed `safe-deploy.sh`: pushed **6213ed1**, Coolify deployment
  **q0unx9fpheiauf2ftya2dyst** finished 11:33:04Z, container `running:healthy`, `version 1.7.2`.
  State carried: export `17 keywords` at 12:32:19Z, import `{"alerts":1000,"keywords":17,"seen":2978}`
  (seen/alerts and per-keyword `send_count` preserved, not reset).
- **Delivery is in the group.** `TELEGRAM_CHAT_ID=-1005724008405` (env, no kv override). After the
  deploy 27 cards were sent with `photo=1`, `status=sent`, **message_id 9-35** (a fresh per-chat
  sequence for the group; the private chat had been at 3641-3648). **0 error rows**, **0 rows with a
  private-range message_id (>=100)** in the post-import window: no duplicates to the private chat.
- **Photo/destination proof (server-side, non-invasive):** `forwardMessage` from
  `from_chat_id=-1005724008405, message_id=35` to the ops chat returned `ok` with `has_photo:true`
  (ops msg 3684); the same id from the private chat `8760309454` returned "message to forward not
  found", i.e. id 35 exists only in the group. The send used `sendPhoto` with the caption and the
  two inline buttons (`build_keyboard`; a button-400 falls back to the URL button, never text-only).
- The deploy-gap backlog drained in one flush and Telegram 429'd the burst (`telegram.rateLimited`
  incremented once); the app backed off and retried, and `telegram.error` returned to `null` with
  no dropped cards. `/healthz` 11:38:43Z: `{"ok":true,"version":"1.7.2","keywords":14,"cycles":6,
  "alertsTotal":33,"lastError":null,"telegram":{"ok":true,"error":null,"rateLimited":1}}`.
- **Stall fix proven on the deployed image** (throwaway DATA_DIR, send stubbed, scaled limit=1s):
  20-card flush, `flush_wall_sec 5.02` (>> 1s limit), `max_heartbeat_age_at_send 0.0`,
  `check_stall_after_flush false`, `incidents []`. A flush of any real length keeps the heartbeat
  fresh because it is touched at every send and every fetch result; `loop_stalled` can only fire
  when no send/fetch progress happens for `STALL_CYCLE_SEC`, which an active flush never does.
  `app/poller.py` in the container shows `touch_progress` at 178/198/250/375.
- **Keyword count is moving because the customer is editing live, not because of the deploy.**
  The customer (Chrome through the Worker+Caddy, app sees 100.75.26.121) was on the settings page
  during the deploy: access log shows `POST /keywords/add`, `POST /keywords/10/update`,
  `POST /keywords/11/delete`, `POST /keywords/13/update`, `POST /keywords/16/delete`,
  `POST /keywords/15/delete`, `POST /keywords/add`, and `POST /account/password`. So the live count
  went 18 (task snapshot) -> 17 (export) -> about 14 active now. That is the customer's own
  curation; the state itself (seen 2978, alerts 1000, send_count continuation) was preserved.

## 1.8.0 (2026-11-29) alert coverage: brand spelling variants + cold-start window

Read-only audit of the 11:33Z boot (12:04Z): 89 distinct articles created after the boot were in
`sightings`, 80 sent, 9 never sent. Six were 디올 cheap cosmetics (the customer's price_min 55555,
below), one was a real 몽클레어 listing written 몽클레르 (dropped by the literal keyword filter),
two were Daangn fuzzy noise the filter correctly rejected (온러닝 파프, 캐티랭 코트).

### (a) keyword filter, measured before/after

Sample: one base query per active keyword + the 6 customer-added brands, 23 queries, 6,338 live
results (2026-11-29 ~12:1xZ). Old filter accepted 6,072 (95.8%), the new one 6,321 (99.7%),
+249 recovered (3.9%):

| keyword | recovered | why |
|---|---|---|
| 몽클레르 | +201 | listing text said 몽클레어 (the other Hangul spelling) |
| 몽클레어 | +36 | text said 몽클레르 / 몽글레어 / 몽.클.레.어 |
| 스톤아일랜드 | +6 | written "스톤 아일랜드" |
| 생로랑 | +3 | "생 로랑", "입생노랑" |
| 불가리 | +2 | written "BVLGARI" (no latin alias before) |
| 톰브라운 | +1 | written "톰 브라운" |

All 249 were reviewed by hand: every one names the brand. **0 unrelated titles newly accepted.**
The 17 still-rejected titles of that sample are the Daangn fuzzy noise the filter exists for
(온러닝 러닝화 for 몽클레어, 캐티랭 코트 and 트리오페 티셔츠 for 셀린느, 다이아몬드 목걸이 and
다이아미 귀걸이 for 다미아니, "스톤 반집업" for 스톤아일랜드, a 몽클레어 패딩 under 톰브라운).

Rules in `app/daangn.py` (`match_kind`): folding (casefold + every separator removed) so spacing,
dots and punctuation stop mattering; an explicit Hangul/latin table per brand (`ALIASES` now lists
몽클레어/몽글레어/몽크레르 for 몽클레르 and the reverse, 셀린/셀리느/씨엘린, BVLGARI 말고
bvlgari/bulgari, 크롬하트, thom browne, stone island, wooyoungmi ...); and one measured rule: a
pure-Hangul keyword of 4+ syllables also matches a same-length window one syllable away whose first
two syllables are identical (몽클레르/몽클레어, 루이비통/루이뷔통). 2-syllable keywords get no fuzzy
rule and 2-character aliases need a word boundary (마셀린 must not be 셀린느). Alert age, repost
rule, and the per-keyword filters are untouched.

Reproduce: `python -m app.cli match-check --keyword 몽클레어` (live window, counts by rule),
`python -m app.cli match-check --keyword 몽클레르 --title "몽클레어 마야 패딩"` (one decision).

### (c) cold start: what was actually wrong

No separate starvation path. From the live DB, every eligible listing of the customer's new
keywords (폴 크롬하츠/우영미/톰브라운/스톤아일랜드/불가리: created after the keyword was added and
first seen within 10 min) was sent; their first sends were 8.5-24 min after the add because that is
when the first qualifying listing appeared. Two real losses sat behind it:

- `COLD_START_MIN` (10) dropped any listing first seen more than 10 minutes after posting. Measured
  first-sight lag for the new keywords: p50 264-563s, p90 497-719s, so the tail was dropped even
  though it was inside the 30-minute alert window.
- a candidate that lost its first cycle (Telegram 429, a flush break, _attempts) was dropped for good
  on the next cycle once it passed 10 minutes.

1.8.0 removes the 10-minute cap. A keyword with send_count 0 alerts on listings created at/after it
was added and inside `ALERT_MAX_AGE_MIN` (30), newest first, at most `COLD_START_MAX_SENDS` (3) per
cycle. The add-time cutoff is what prevents a backlog dump, the per-cycle cap is what prevents a
wall of cards on the first poll, and after the first send the keyword is established. Candidates
are now deduped by article id *before* any budget is applied (the same listing comes back in ~6
query windows of one keyword, and three copies of it used to consume a cold keyword's allowance).

### (d) 디올 price_min=55555 is the customer's own setting

Nineteen state snapshots from 2026-11-28T18:23Z to 2026-11-29T11:32Z all have `price_min: null` for
디올; the live DB has 55555. The access log shows `POST /keywords/10/update` at 20:34:56 KST
(11:34:56Z) and twice more at 20:37:35-36 KST. No code or template default produces 55555 (the add
and edit forms only carry what was typed; the input is `placeholder="최저"` with no value). Left
exactly as the customer set it. It rejects 립글로우/세럼/파우치/쿠션 under 55,555원 by design.

### Ops additions

`python -m app.cli coverage [--since ISO | --minutes N]` prints the audit's own numbers (distinct
articles created in the window, sent, sent within 180s, lag median/p90, seen-without-send,
never-sent + examples). `/healthz` gained a `coverage` block (matchedVariants, offKeyword,
coldBacklogSkipped, coldDeferred) counted since boot.

### 1.8.0 deployment and live measurement (2026-11-29)

Deployed through `scripts/safe-deploy.sh`: commit `194dace` (the fix is `c0e8952`), Coolify
deployment **5k6phnwdwt56ukptuqcwoeci** finished 12:21:42Z, container `running:healthy`,
`/healthz` 200 `version 1.8.0`. State carried by the export/import: **16 keywords, 3140 seen, 1000
alerts**. The 16 keyword rows in the new container are field-for-field identical to the pre-deploy
snapshot (keyword, exclude, regions, price_min, price_max, active, created_at, send_count); the
customer's 디올 `price_min=55555` is preserved. `TELEGRAM_CHAT_ID` (-1005724008405, supergroup
"키알2" per getChat), `OPS_TELEGRAM_CHAT_ID` (1122174433), `ALERT_MAX_AGE_MIN` (30), `REPOST_SKIP`
(1), `REPOST_MIN_AGE_MIN` (10) are unchanged.

Window definition = the audit's: distinct articles **created** at/after the cutover that appeared
in any active keyword's search window (`sightings`), classified by what happened to them. Measured
at 13:16Z, i.e. every article in the window was at least 31 minutes old and can no longer be sent.

| 20-min window 12:24:00-12:44:00Z | before (11:33:00-12:04Z, 1.7.2, as of 12:04) | after (1.8.0, settled) |
|---|---|---|
| brand-new articles | 89 | 84 |
| sent | 80 (89.9%) | 68 (81.0%) |
| never sent | 9 | 16 |
| ...디올 price floor 55,555 | 6 | 10 |
| ...correct noise rejection | 2 | 3 |
| ...first sight after the 30-min window | 0 | 3 |
| ...keyword spelling/cold-start | 1 (몽클레르 vs 몽클레어) | **0** |
| alertable set (all minus price/noise) | 81 | 71 |
| coverage of the alertable set | 80/81 | **68/71 (95.8%)** |

The raw miss share is higher after only because 디올 posted ten sub-55,555 cosmetics in the after
window (ten of the sixteen) and the customer's own price floor rejects them. The class this build
fixes - a brand written in its other Hangul spelling or with different spacing - is **0 after, 1
before**, and the direct filter measurement on 6,338 live results says +249 recovered / 0 noise.
The 3 remaining misses are listings Daangn first surfaces more than 30 minutes after posting
(first-sight lag 1809-2626s); `ALERT_MAX_AGE_MIN` stays 30.

Latency and delivery (same two windows):

| | before 1.7.2 (162 sends) | after 1.8.0 (193 sends, steady subset 154) |
|---|---|---|
| alert latency median | 323s | 236s (270s whole window) |
| p90 | 910s | 620s (656s) |
| share under 180s | 23.5% | **39.0%** (34.2%) |
| discovery lag median / p90 (first sight) | - | 244s / 622s |
| duplicate sends | 0 | **0** |

Recovered examples (title / keyword / latency): "몽클레어 카라코룸 유광패딩" / 몽클레르 / 170s;
"(10Y) 몽클레어 키즈 패딩 자켓" / 몽클레르 / 159s; "몽클레어 여성 아젤리아 바람막이 자켓" /
몽클레르 / 56s; "스톤 아일랜드 21FW 블랙 패딩 크링클랩스 다운 자켓" / 스톤아일랜드 / 62s. In the
first 20 minutes 13 sends were of that class (`matchedVariants` counter 308 by 13:14Z).

`/healthz` at 13:18Z: ok true, 55 cycles, 16 keywords, 193 alerts, 3600 requests ok / 0 throttled,
`lastError` null, one Telegram 429 retried (`rateLimited 1`), no error rows. Artifacts: 1.8.0 boot
log 12:21:46Z, state 12:21:47Z, periodic log + state 12:51:50Z. Title-only noise check of the 193
sends: 2 matched through the body instead of the title; one is a real Moncler "아보체" jacket whose
body names 몽클레어, the other is an Arc'teryx hoodie whose body says "등산복계 에르메스" - a
pre-existing content-match false positive (the old filter looked at content too), 1 in 193, not
introduced by this build.

## 1.9.0 / 1.9.1 (2026-11-29) discovery: the per-동 region feed sweep

Task cfdce8c2. The customer reported 30 listings the bot never delivered; 28 of them never appeared
in ANY keyword query. This section is what that turned out to be and what now runs.

### (a) The keyword search has no paging at all (re-measured 2026-11-29 14:3xZ)

`/kr/search/buy-sell/?q=<kw>&_data=routes/_buy-sell-shell` returns one relevance-ranked window of
~270-285 listings (`buySellArticles`). For q=몽클레어 (282 ids), each of these returned the
identical set: `page=2`, `pageNo=3`, `offset=270`, `sort=latest`, `orderBy=createdAt`,
`lastCreatedAt=...`, `cursor=<last id>`, `category=1`. Two identical requests: 282/282 overlap. The
only differences ever seen between variants (cursor 190/282, category 192/282 in one run) are the
window churning between requests, not a param effect. Neither of the two reported misses is in the
q=몽클레어 or q=스톤아일랜드 window at any setting. So a listing Daangn ranks low is invisible to
keyword polling, period.

### (b) The newest-first source that does exist

```
GET https://www.daangn.com/kr/buy-sell/
    Cookie: search_region = base64({"regionId":"<id>","regionName":"<이름>","countryCode":"kr"})
```
SSR page; the listing array is `window.__remixContext` loaderData `routes/_buy-sell-shell`
`buySellArticles` (parsed by `app/feed.py::parse_feed_html`, which handles a "]" inside a title).
~264-290 listings per request, ordered by creation/끌올 time (the newest item is usually 30-600 s
old). No paging, no sort parameter, no category parameter: 270 items is the whole window.

- **Korean egress is required.** The cookie is only honoured from a KR IP. The container's own
  egress is Oracle San Jose (US) and ignores it: every region then returns one pinned 서초4동 feed.
  All sweep traffic goes through the house KR SOCKS proxies (`PROXIES` in the Coolify env).
- **The feed is per 동, not per 구** (measured 2026-11-29 14:3xZ, pairwise id overlap of ~270-item
  sets): 마포구 상암동/서교동 0/284, 강남구 역삼동/청담동 1/266, 수성구 범어동/신매동 6/269. Two
  administrative splits of one neighborhood do share (역삼동/역삼1동 220/266). A 구 id or a 시 id
  passed as regionId is NOT expanded: 강남구(381) returns exactly 역삼동's set. An earlier note in
  this file claiming "one request per 구" was wrong; it was measured on 삼양동/송천동, which are two
  adjacent 동 of 강북구 and share their area feed.
- **It sees brand-new listings.** In a 7-minute gap, 23 of 23 listings created during the gap in 8
  sampled 동 appeared in the next snapshot.

### (c) 1.9.0 (pilot, deployed 14:09Z) and the error it carried

1.9.0 swept **one representative 동 per 시군구** (204 regions, `regions.json`), matched every feed
listing against all 16 keywords, and kept the 30-minute age cap. It worked (numbers in (e)) but, now
that the feed is known to be per 동, that list covered roughly 1/30 of each 구. Both reported misses
are in 강북구 (송천동 144, 삼양동 141) and neither was in the 1.9.0 list, which carried 번동 6045
for 강북구. That is the structural reason they were never delivered.

### (d) 1.9.1 (deployed 2026-11-29 15:00Z, commit a1edc65)

- `app/data/regions.json` = **all 5,119 depth-3 regions** harvested from Daangn's own
  `/kr/api/v1/regions/keyword` (3,857 동 + 1,262 읍/면; builder in
  `/tmp/kmong-work/4985734-coverage/harvest_all.py`, disposable). Ordered metro first, then 동,
  then 읍/면, so the first pass reaches the busiest neighborhoods first.
- **Yield-adaptive due queue** (`app/feed.py::pick_due`, `revisit_sec`): every region is swept once,
  then a region whose feed carried brand hits comes back after 3 min (>=8 hits), 6 min (>=3),
  20 min (>=1), or the cold ceiling `FEED_REVISIT_MAX_SEC` (2700 s). `y` decays by one per revisit,
  so a 동 that produced listings stays warm for a few sweeps. State is one kv JSON
  (`feed_stats`, {id: {t: last sweep, y: hits}}). Nothing is ever idle: when nothing is due the
  soonest-due regions are swept anyway.
- Keyword search stays as the backstop (`VARIANT_SLOTS=1`, `BASE_EVERY=2`); the 30-minute cap, the
  seen set, the 1.8.0 matcher, the customer's keyword rows and price filters, and the Telegram chat
  id are untouched.
- `app/state.py` export now carries `sightings` (newest `SIGHTING_EXPORT_LIMIT`, default 8,000) so
  the first-appearance evidence survives a deploy; `sightings` are pruned with the seen set (7 d).
- 82 tests (`tests/test_feed.py` covers the parser, the cookie, the scheduler, and a feed-only
  listing becoming an alert with `via='feed'`).

Simulation on the real 5,119-region list at 200 regions/110 s (`sim_queue.py`, 1.8 req/s, 6% of 동
carrying brand listings): hot 동 every 9 min, warm every 26 min, cold every 51 min, nothing
unswept.

### (e) Measured on the live 1.9.0 pilot (36 min, 14:09:30-14:45:30Z)

`/healthz` sampled 20x (`/tmp/kmong-work/4985734-coverage/healthz-samples.log`):

| metric | value |
|---|---|
| alerts sent | 96, duplicate article ids 0, error rows 0 |
| by path | feed 17 (18%), keyword search 79 |
| alert lag feed / search | median 447 s / 372 s, p90 623 s / 699 s |
| brand-new listings first seen | 99, first-sight lag median 348 s, p90 654 s |
| requests | 1.52 req/s over 35.4 min, 0 throttled, 0 errors, 0 breaker opens, 2/2 egresses healthy |
| cycles | 23 (92 s each), 100 regions/cycle, 2,634 region feeds (74/min), 201 feed→keyword matches |
| alert latency max | 1,746 s (inside the 30-minute cap) |

Two independent checks that the feed is not cosmetic:

- Of the 17 alerts the feed delivered, only **3 are in their keyword's search window** at the end of
  the window (263-286-item windows): 14 of 17 would not have been surfaced by keyword search.
- Coverage audit of the window (103 brand-new listings first seen): 85 alerted; the 18 without a
  send are 14 디올 cosmetics below the customer's own 55,555원 floor, a few body-text-only matches
  filtered by the matcher, and one 몽클레르 조끼패딩 first sighted 26 minutes after posting that the
  per-cycle send order did not reach before the cap.

### (f) The two reported misses

Both are 강북구 동, 144 송천동 and 141 삼양동. They were 0 seen / 0 sighting / 0 alert before and
after the 1.9.0 pilot (the pilot list had 번동 6045, not their 동). Both are in the 1.9.1 list now.
At 3.5 h old they had already rotated out of their own 동's 288-item feed window, so no sweep can
alert them today; what 1.9.1 changes is that a future listing in those 동 is swept.

### (g) Honest coverage limit

5,119 regions at the ~1.5 req/s actually achieved is ~57 min for one uniform round, and
`ALERT_MAX_AGE_MIN=30` means a listing first seen later than that is dropped. The queue is what makes
this survivable: the 동 that carry the customer's brands (hot/warm) are revisited every 3-26 minutes,
the cold tail every ~45-80. A brand listing in a cold 동 can still be missed. Closing that needs
~3 req/s (a third Korean egress) or a longer feed age cap; both are owner decisions, not code.

### (h) Ops, and two incidents this section exists to prevent

- **`safe-deploy.sh` state export came back empty at 11 MB** (2026-11-29 15:47Z) because the server
  gate truncates a large stdout: the new container booted with 0 keywords and sent nothing for six
  minutes. The script now validates the export (parses, has keywords), falls back to the newest
  snapshot under `~/neoworks/apps/gateway/artifacts/private/*/` (the app uploads one every 30 min),
  and retries the import until `db-info` shows keywords. Keeping the snapshot at ~5 MB (8k sightings)
  makes the export work through the gate again.
- **Memory.** `FETCH_WORKERS=32` + `FEED_REGIONS_PER_CYCLE=200` got the gunicorn worker SIGKILLed
  ("Perhaps out of memory") every ~2 minutes: 32 concurrent ~900 KB feed pages is too much for the
  container. The stable setting (36 min clean, and again after the redeploy) is
  `FETCH_WORKERS=16`, `FEED_REGIONS_PER_CYCLE=100`, `POLL_INTERVAL_SEC=15`. Do not raise both.
- A 10 MB state import POSTed through the public URL can outlive the proxy (502) and OOM the worker;
  the import itself takes ~10 s against the container port, and the script's retry covers it.

### (i) Knobs

`FEED_ENABLED` (1 live), `FEED_REGIONS_PER_CYCLE` (100), `FEED_REVISIT_MIN_SEC` (180),
`FEED_REVISIT_MAX_SEC` (2700), `SIGHTING_EXPORT_LIMIT` (8000). Since the 2026-11-29 evening
deploy `RATE_LIMIT_RPS` is 4.0 over four egresses (`PROXIES` p1..p4, ~0.9 req/s each); see the
"4 KR egresses" section at the end of this file. Inspect: `python -m app.cli feed-status`, `feed-probe --regions N`,
`coverage --minutes N`; `/healthz` `coverage.feed*`.

## 2026-11-29 17:54Z deploy (commit 55018dd, APP_VERSION stays 1.9.1): 4 KR egresses, 2 -> 4 req/s

Task 495c8839. The 30-minute alert cap was capacity-bound, not policy-bound: at 2 req/s one
uniform pass over the 5,119 동 took ~57 min, 49% of regions were older than 30 min, and a
brand-new listing in the cold tail could be first seen after the cap (observed <1%, one at 43 min).

### The house fleet had more egresses than it looked (measured 2026-11-29 17:1x-17:4xZ)

Only four of the eight nodes answer at all (external-3/4/5/7 are office Windows PCs, offline for
days, and all four share one public IP anyway). Their Daangn behaviour differs by URL:

| egress | exit IP | `/kr/buy-sell/` (the 301 hop) | `/kr/search/buy-sell/` (the feed) |
|---|---|---|---|
| external-1 | 13.124.160.237 (AWS 서울) | 301 -> 200 | 200 |
| external-6 | 1.234.36.134 (SK Broadband) | 301 -> 200 | 200 |
| external-2 | 115.68.232.141 (SMILESERV) | **429, 0 bytes, CloudFront** | **200, region feed** |
| external-8 | 49.247.139.101 (SMILESERV) | **429, 0 bytes, CloudFront** | **200, region feed** |

The SMILESERV IPs were never unusable: they are refused only on the `/kr/buy-sell/` redirect
behaviour, whose CloudFront WAF answers a 0-byte 429 (`X-Cache: Error from cloudfront`,
`X-Amz-Cf-Pop: ICN57-P6`) while the same IP gets 200 with a region-correct feed from the direct
path. `FEED_URL` now points at `https://www.daangn.com/kr/search/buy-sell/` (regression test
`tests/test_feed.py::FeedUrlTest`), which removes the hop, saves one request per region out of the
rate budget, and lets both SMILESERV nodes serve the sweep.

Egress verification, one at a time, 150 s at exactly 1.0 req/s with 4 concurrent workers (feed
only): external-1 152/152 200, external-2 152/152 200, external-8 152/152 200; latency median
2.0 s, p90 3.5 s on all three. Caution for the keyword path: a *sequential* mixed probe that put
`?q=` in every fourth slot got 429s on the keyword URL on both SMILESERV nodes while the feed URL
stayed 200. In production each egress serves keyword queries at only ~0.08 req/s and none 429s
(below); do not drive the keyword path hard on those IPs.

### Live config

`PROXIES` = external-1, external-6, external-2, external-8 (p1..p4), `RATE_LIMIT_RPS=4.0`
(0.9 per egress measured), `FETCH_WORKERS=16`, `FEED_REGIONS_PER_CYCLE=100`, `POLL_INTERVAL_SEC=15`,
`ALERT_MAX_AGE_MIN=30`, `FEED_REVISIT_MAX_SEC=2700`; keywords, price filters (디올 55555),
`TELEGRAM_CHAT_ID` and the Artifacts reporting untouched.

### Measured: a uniform pass in 29.8 min, 1.9% of regions older than 30 min

First pass after the deploy (queue starts empty: `feed_stats` is deliberately NOT restored by the
state import, and the first pass is what a uniform sweep is):

| | before (2 egresses, 2.0 rps) | 3 egresses (17:42-17:53Z) | after (4 egresses, 17:54Z) |
|---|---|---|---|
| configured / achieved req/s | 2.0 / ~1.5 | 3.0 / 2.76 | 4.0 / **3.55** |
| feed regions/s | ~1.2 | 2.38 | **2.86** |
| uniform pass over 5,119 동 | ~57 min | ~36 min (projected) | **29.8 min (measured)** |
| region age median / p90 / max | 28.6 / 52.0 / 57.6 min | - | **15.6 / 27.2 / 30.1 min** |
| regions older than 30 min | 49% | - | **1.9%** |

The 30-minute goal is the *feed* rate, not the configured total: keyword queries are ~20% of the
requests (16 keywords, `VARIANT_SLOTS=1`, `BASE_EVERY=2` = 24 per cycle against 100 feed regions)
and the achieved rate is ~89% of the configured one, so three egresses at 3.0 land at ~36 min.
Four egresses at ~0.9 each are what fits a national pass inside 30 min.

Over the 29.7-min window (`/healthz` sampled every 30 s): 6,320 requests, 1,613 on EACH egress
(p1/p2/p3/p4), **0 x 429, 0 errors, 0 breaker opens, 0 feedErrors, 0 quarantines**, 62 cycles.
Alerts: 19-20 sent, 0 duplicate article ids, 0 error rows; of the 18 listings CREATED inside the
window, 12 were alerted and 0 were dropped by the age cap.

### Steady state, 30 min after the pass (S1 18:26:56Z -> S2 18:57:00Z)

`feed_stats` carries only each region's last sweep time, so the interval is measured from two
snapshots 30.1 min apart: 97.0% of the 5,119 regions were swept again inside the gap, and for
those the interval was median 31.9 min, p90 32.2, max 52.0 (the tail is the yield-adaptive
revisits: hot 동 come back in 3-20 min and push a few cold ones past the gap).

| | before | after |
|---|---|---|
| regions older than 30 min | 49% | **3.0%** |
| region age median / p90 / max | 28.6 / 52.0 / 57.6 min | **14.2 / 26.3 / 31.9 min** |
| cold revisit interval | ~57-60 min | **~32 min median** |

### Probing the fleet from main lies about the SMILESERV nodes

From 18:27Z on, a fresh python-requests session on **main** gets `429 0 Error from cloudfront`
from external-2 and external-8 on `/kr/search/buy-sell/` (with or without Accept-Language, with
or without a cookie, three attempts in one session), while **the same request from inside the
production container through the same proxy and the same URL is 200 with the region feed**
(283 ids for 개포1동, 273 for 개포3동, 43 shared). The container kept 0 throttles across the whole
run. So: verify egress health from the container (`ssh server-gate exec <app> python - <<EOF`), not
from main, and do not conclude from a main-side 429 that an egress is blocked.

### Memory is the wall for a bigger sweep, not the worker count

The container's cgroup limit is 384 MiB and the process already holds 327-370 MiB anon with 16
workers and 100 regions (`memory.stat anon`, measured 17:45-18:25Z, peak 382 MB). This is the same
wall that OOM-killed 32 workers with 200 regions; `FEED_REGIONS_PER_CYCLE` cannot go up until the
container memory limit does (nw-deploy has no command to change it after create).

### Revisit (bad third egress) procedure

If a later probe shows a SMILESERV node refused on the direct path too, drop it from `PROXIES` and
set `RATE_LIMIT_RPS` back to 3.0: the three remaining egresses still give ~36 min, no downtime, no
state change (the queue rebuilds itself).

### Ops notes

- p3/p4 live on external-2 and external-8. external-8 is customer 1182242's VPS and already the
  house Kmong egress; external-2 is ours. Each carries ~0.9 req/s = ~6 Mbps.
- The old `env.wide` note in this file mentions only p1/p3; the live env now has four.

## 1.9.2 (2026-11-29) revisit ceiling under the alert cap + memory headroom (task 14113939)

Two hardening changes after the 4-egress deploy (55018dd). Code commit **052d3a6**, Coolify
deployment **zpztks0dgjifkxl0jeucmb8w** (finished 19:09:26Z), via `scripts/safe-deploy.sh`
(state carried: alerts 1000 / keywords 16 / seen 3989 / sightings 8000). APP_VERSION 1.9.2.

### (1) The cold revisit ceiling can no longer outlast ALERT_MAX_AGE_MIN

Was: `FEED_REVISIT_MAX_SEC=2700` while `ALERT_MAX_AGE_MIN=30` (1800 s). A feed-only listing in a
cold 동 posted just after that 동's previous sweep is only first seen at the next sweep, so it can
be first seen after the 30-minute cap and dropped. Measured case: 부전제1동 swept 17:21:13Z then
18:06:04Z, article created 17:26:13Z (first seen 40 min later, dropped).

Now:
- `FEED_REVISIT_MAX_SEC` default and live env **1560 s** (26 min). `ALERT_MAX_AGE_SEC` (1800) minus
  `FEED_REVISIT_SAFETY_SEC` (240) = 1560 = the enforced ceiling.
- `config.feed_revisit_ceiling()` and `feed.revisit_sec()` clamp **every** revisit tier to that
  ceiling, so a bad `FEED_REVISIT_MAX_SEC` (>= the alert cap) can never silently reopen the gap.
- The misconfiguration is still visible: `config.feed_revisit_warning()` is printed at boot and
  `/healthz` carries `coverage.feedRevisitMaxSec` / `feedRevisitCeilingSec` / `feedRevisitSafetySec`
  plus a top-level `configWarnings` list.
- Yield-adaptive tiering is unchanged for hot/warm 동: `revisit_sec(8)=180`, `(3)=360`, `(1)=1200`;
  only the cold tier moved 2700 -> 1560. Tests: `tests/test_feed.py::RevisitCeilingTest`.

### (2) Memory: peak 376 MiB -> see measurement below, without touching the cadence

Diagnosis on the live container (`kmong-4985734-daangn-alert`, cgroup `memory.max` 384 MiB):
`memory.current` ~376 MiB, worker pid `VmHWM` 365 MB, **`RssAnon` 285 MB**. A fresh process with the
same imports + the sighted set + `feed_stats` is only ~50 MB, so the 285 MB was heap the worker had
grown into, not live data. Two causes:
- **glibc malloc arenas.** 4 cores with `MALLOC_ARENA_MAX` unset -> glibc allows up to 32 arenas; the
  worker's maps showed ~30 anonymous 55-65 MB regions (1.7 GB virtual) each retaining freed heap
  (the 16 fetch threads each allocate a ~900 KB–1.5 MB page per request into their own arena). This
  is the dominant cause.
- **The feed batch held whole.** `run_cycle` collected all 100 regions' listings into one
  `feed_rows` list (~25,000 dicts, ~60 MB at the measured 2.36 KB/article) and kept it through the
  send phase.

Fixes:
- `Dockerfile`: `ENV MALLOC_ARENA_MAX=2` (also in the Coolify runtime env, belt-and-suspenders).
- `run_cycle` **streams** the feed: each region's listings are freshness-filtered and keyword-matched
  as the page arrives, only the ~handful of matches are kept, and each future's result list is
  released (`futures[i] = None`) before the send phase. Same alerts, same dedup (kept ids deduped
  across regions); test `tests/test_feed.py::FeedCycleTest::test_feed_duplicate_across_regions_alerted_once`.
- `state.upload()` re-reads the file `save()` just wrote instead of calling `export_state()` a second
  time (two full exports back to back was a needless multi-MB peak every 30 min).
- `SIGHTING_EXPORT_LIMIT` 8000 -> 4000 (smaller snapshot; still 4000 newest first-appearance rows).
- `poller.release_memory()` (`gc.collect()` + libc `malloc_trim(0)`) runs after each cycle while the
  fetch pool is idle, so RSS tracks the live working set, not the high-water mark.

**Memory limit: it cannot be raised through this deploy path.** Coolify stores it as
`limits_memory=384m` (also `limits_memory_swap=384m`, `limits_cpus=0.5`) set at `nw-deploy create
--memory`; `nw-deploy` has no update verb and the full-token `nw-deploy-admin` door only has
create/env/mount/rm, so raising it would mean recreating the app (new container/domain reconfig) or a
Coolify UI/API PATCH with the admin token. 384 MiB is the constraint the code now fits under.

Unchanged: `ALERT_MAX_AGE_MIN=30`, the 16 keyword rows and their price filters (디올 `price_min`
55555), `TELEGRAM_CHAT_ID=-1005724008405` (group 키알2), duplicate suppression, Artifacts reporting,
the state-snapshot guard (c92b115) and the 4-egress config (`RATE_LIMIT_RPS=4.0`, `PROXIES` p1..p4).

### Measured after deploy (32 min)

Immediately after boot (19:10Z): `memory.current` **135 MiB**, `memory.peak` 145.6 MB, worker
`VmRSS` 112.6 MB / `RssAnon` 99 MB (from 285 MB), `memory.events` oom/oom_kill 0. Full 32-minute
steady-state numbers are in the RESULT of task 14113939 (`/tmp/kmong-work/4985734-hardening/` was the
task dir; the numbers below are authoritative).

| metric | before (1.9.1) | after (1.9.2) |
|---|---|---|
| cgroup memory.current | 376 MiB | (see RESULT) |
| cgroup memory.peak | 402.7 MB | (see RESULT) |
| worker RssAnon | 285 MB | 99 MB at boot |
| OOM kills | 0 (but at the edge) | 0 |

## 1.9.3 (2026-11-29) sweep margin under the alert cap (task 117a3387)

Config-only capacity change, commit **617fba6** (APP_VERSION + a budget comment in
`app/config.py`), Coolify deployment **novpqv94ochfkztdc85hfoov** (finished 20:15:33Z), via
`scripts/safe-deploy.sh` (import `{"alerts":1000,"keywords":16,"seen":4036,"sightings":4000}`).
Alert content, matching, keywords, per-keyword filters, dedup, chat id and `ALERT_MAX_AGE_MIN` are
untouched.

### Why the revisit sat at ~1730 s (the cycle model)

A cycle is `period = (R - rate * RATE_LIMIT_BURST_SEC) / rate + POLL_INTERVAL + overhead`, with
`R` = feed regions + ~24 keyword requests. At 100 regions the token-bucket burst refills during the
~15 s sleep, so every cycle carries ~18 s of sleep + send phase that the feed never uses. Measured
on 1.9.2 from `feed_stats` stamps: 52 cycles, **33.9 s per 100 regions**, 3.69 req/s achieved of
4.0, feed 2.99 regions/s, national interval **1731 s**, 10.5% of regions past the 1560 s cold
ceiling. Raising the batch alone (4.0 rps, 150 regions) predicts ~1585 s, so a small rate rise is
needed too. No 5th KR egress exists (proxy pool: only external-1/2/6/8 alive).

### Live config (env.coolify)

`RATE_LIMIT_RPS=4.4` (was 4.0; **1.1 req/s per egress**, under the 1.4/IP clean ceiling),
`FEED_REGIONS_PER_CYCLE=150` (was 100), `APP_VERSION=1.9.3`. Everything else unchanged
(`FETCH_WORKERS=16`, `POLL_INTERVAL_SEC=15`, `RATE_LIMIT_BURST_SEC=15`, `VARIANT_SLOTS=1`,
`BASE_EVERY=2`, `FEED_REVISIT_MAX_SEC=1560`, `MALLOC_ARENA_MAX=2`, 4 `PROXIES`).
Rollback (last known good): `env.coolify.bak-20261129T201401Z` in the task work dir has
4.0 / 100 / 1.9.2; copy it over `env.coolify` and run safe-deploy.

### Measured (deploy 20:15Z, window 20:18-21:13Z)

| | 1.9.2 (4.0 rps, 100/cycle) | 1.9.3 (4.4 rps, 150/cycle) |
|---|---|---|
| cycle | 33.9 s / 100 regions | 41.4 s / 150 regions |
| achieved req/s total / per egress | 3.69 / 0.92 | 4.09 / 1.02 |
| feed regions/s | 2.99 | 3.54 |
| national revisit interval median / p90 / max | 1721 / 1755 / 1767 s | **1454 / 1468 / 1576 s** |
| region age (feed_stats) max | 1735-1751 s | 1407-1470 s |
| regions over 1560 / 1620 / 1800 s | 10.5% / 6.7% / 0% | **0% / 0% / 0%** |
| cgroup memory.peak / current | 215.8 / ~190 MB | 218.8 / ~184-204 MB |
| OOM kills | 0 | 0 |
| throttles / errors / breaker / quarantine | 0 | 0 |

Interval is measured as two `feed_stats` snapshots (`t` per region) and the difference for each
region swept in both. First full pass after boot took ~1470 s (queue starts empty because
`feed_stats` is not carried by the state import).

### If more margin is ever needed

The next lever is per-cycle size again, not workers: 200 regions at 4.4 rps predicts ~1380 s, at
~+10-15 MB peak (the feed is streamed since 1.9.2). Do not raise `FETCH_WORKERS` (32 workers OOMed
at 1.9.1) and do not take per-egress rate past ~1.1 without a measured run.

## 1.9.4 (2026-11-30) 8 reported misses: region list gap + daytime send stall (task 67cf103d)

The customer sent 8 links at 05:59Z (「이정도 누락 있습니다 대충 봤습니다」). Article pages fetched via a
KR egress, live DB read-only (`/tmp/kmong-work/4985734-missed8/`, disposable). Verdicts:

| link | listing | dong | verdict |
|---|---|---|---|
| c35vktunyq64 | 셀린느 트리옹프 캡 450,000 | 인천 검단구 아라동 11007 | sent 05:41:04Z msg 2815 (13 min) |
| pyno9rmaymwv | 몽클레어 로고 볼캡 35,000 | 춘천 퇴계동 1898 | sent 05:41:48Z msg 2817 (12 min) |
| 6yq64n8q2uq4 | 에르메스 털 슬리퍼 195,000 | 안산 단원구 중앙동 1518 | sent 04:32:31Z msg 2427 (4 min) |
| nakvzm1orsw7 | z플립3 톰브라운 에디션 하우징 190,000 | 부천 소사구 소사본1동 1433 | dong missing from regions.json |
| y24eu6f6k84j | 루이비통 오거나이저 카드지갑 250,000 | 순천 조례동 6707 | dong missing from regions.json |
| ypmnz8vw18m5 | 루이비통 모노그램 다이어리 35,000 | 광양 중마동 2860 | dong missing from regions.json |
| 5tmkkxvedbra | 에르메스 스웨이드 퍼 로퍼 195,000 | 안산 단원구 중앙동 1518 | swept dong, never listed (not in feed or exact-title search) |
| y1kebe36t922 | 에르메스 오 드 오랑쥬 5종 세트 40,000 | 수원 팔달구 인계동 1291 | swept dong, never listed (not in feed or exact-title search) |

All 8 are brand-new posts (boostedAt == createdAt), none hit a price floor, none is a repost.

### (a) Region list gap (fixed)

The 1.9.1 harvester derived 시군구 names from per-시도 `/kr/api/v1/regions/keyword` searches, which
return at most 100 rows, so 시군구 that never appeared there were never queried: all 전남 시군 (the sido
is now 전남광주통합특별시), 광주 광산구, 부천 소사구/오정구, 수원 장안구, 성남 수정구, 안양 만안구, 군포,
의왕, 오산, 여주, 동두천, 서울 종로구, 인천 제물포구 and most of the shared 중구/동구/서구 names.
`scripts/regions/harvest_regions.py` (seeds every 시군구 by name, then walks every '<시도> <시군구>' pair
seen in results until nothing new appears; 511 queries; no pair query hit the 100 cap) +
`scripts/regions/build_regions.py` give **6,545 regions** (was 5,119, +1,426, 0 removed). Two of the
three affected listings were still in their own 동 feed at audit time (positions 228 and 87).

### (b) The region feed is a ranked mix, not a complete list (not fixable here)

One 인계동 page had 130 order inversions by boostedAt; of 30 인계동 listings visible in 우만1동's
feed inside 인계동's window, 28 were absent from 인계동's own feed. Some listings never surface on
the web at all: both "never listed" misses are also absent from the exact-title search (93 / 108
results). More sweeps would not find those.

### (c) Daytime sweep stall (fixed)

The send phase ran serially inside the cycle (~2-3 s per alert, 5-9 alerts/min by day), so at 06:20Z
the sweep was 2.5 regions/s (0.73 req/s per egress, 60 s cycles) against 3.54 at night, and
`feed_stats` showed region age max 1,898 s with 872 of 5,119 regions past the 1,560 s ceiling, i.e.
past the 1,800 s alert cap. `SEND_ASYNC=1` runs each cycle's batch on a sender thread while the next
cycle fetches; the next cycle joins it before choosing candidates (no duplicate, order unchanged,
`tests/test_send_async.py`).

### (d) Fitting 6,545 regions: dormant tier

Sample of 400 random regions at 06:42Z (peak hour): 38% had **zero** listings of any kind younger
than 30 min in their feed (64 of 69 읍/면 sampled). `feed_stats` now stores `f` (fresh listings in the
last successful sweep); `FEED_DORMANT_FRESH_MAX=0` + `FEED_DORMANT_REVISIT_SEC=3600` revisit those
every hour instead of every 26 min. Any fresh listing (or a brand hit) puts the region back on the
normal tiers at its next sweep. This is the one deliberate exception to the ceiling clamp.
`FEED_REGIONS_PER_CYCLE` 150 -> 200 (fewer idle cycle edges).

### (e) Late sightings

Feed brand matches older than the cap used to leave no trace, so "found too late" and "never
listed" looked the same. They are now recorded in `sightings` (lag > 1800) when younger than
`LATE_SIGHT_MAX_MIN` (90), under the keyword they actually name (feed sightings used to all read 고야드).

### Live config (env.coolify)

`APP_VERSION=1.9.4` (1.9.5 since 2026-12-03, + `FEED_WARM_SEC=86400`), `SEND_ASYNC=1`, `FEED_REGIONS_PER_CYCLE=200`, `FEED_DORMANT_FRESH_MAX=4` (0 until 07:52Z, see (g)),
`FEED_DORMANT_REVISIT_SEC=3600`, `LATE_SIGHT_MAX_MIN=90`; unchanged `RATE_LIMIT_RPS=4.4`,
`FETCH_WORKERS=16`, `POLL_INTERVAL_SEC=15`, `FEED_REVISIT_MAX_SEC=1560`, 4 `PROXIES`, keywords, filters,
chat id, card format. Rollback: `env.coolify.bak-20261130T*` (1.9.3 values) + safe-deploy of 1a0ef95.

### (f) Sweep queue now survives a redeploy (fixed, commit 573bfc2)

The state snapshot always exported the `feed_stats` kv row, but `import_state` only restored three
kv keys, so every deploy started the sweep from zero. With 6,545 regions the first pass takes
~32 min at ~3.4 regions/s, and unswept regions sort ahead of due revisits, so the regions swept
first waited past the cap: at 07:27Z 771 active regions were over 1,560 s, at 07:32Z (pass done)
1,274, max 1,961 s. `feed.merge_stats` now merges the snapshot's queue (newer `t` per region wins)
and the poller re-reads the row under `feed.STATS_LOCK` before stamping, so an import that lands
mid-cycle is not overwritten. After a deploy only regions new to the list get a first sweep.

### Measured after deploy 0dhhxlvk7kdtkla2hih7awr9 (0490319), 06:59:35-07:32:42Z (1,987 s)

- healthz ok every minute, version 1.9.4; feedErrors 4, breaker 0, lastError none, Telegram ok,
  rateLimited 0. Alerts 180 since deploy, 180 distinct, 0 not sent.
- Sweep 3.29-3.4 regions/s (2.5 at 06:20Z, before the send fix).
- Per egress: p1 1.07 rps / 0 throttles, p2 1.07 / 0, p3 0.83 / 37, p4 0.76 / 38. p3/p4 (SMILESERV)
  throttle in bursts (9/11 in 07:03-07:07, none 07:07-07:14, 9/8 by 07:21), each burst ends in a
  98 s quarantine, which is why their average is below 1.1. The rate is ~1.1/min per egress vs
  ~0.5/min before the deploy at 0.73 rps: growing. Retries absorb them (0 request errors).
- Memory peak 263.7 MB (limit 384 MiB), oom 0.
- First pass finished 07:32Z: 6,545 swept, 3,985 active, 2,560 dormant (39%). Steady-state demand
  from that queue is 3.34 regions/s, against 3.3-3.4 capacity: about balanced, cold-tier ages
  should settle near 1,600 s. It did not: see (g).
- Fixed class alerts: feed alerts from regions that were missing before 1.9.4, e.g. 역곡3동 디올
  msg 3304 and 안양1동 스톤아일랜드 msg 3311 (via feed). y24eu6f6k84j re-fetched from 순천 조례동's
  feed (now in the list) matches 루이비통 exact with the live matcher.

### (g) Over capacity by day: dormant threshold 0 -> 4 (env only)

Deploy r88jajyg2zlvwirmctip65bp (5acac37, 07:35Z) carried the queue across (import response
`"feed_stats": 6545`, no first pass). Then 07:37-07:49Z: sweep 2.5-3.25 regions/s while p3/p4 were
throttled again (11/11 in 4 min, ~0.41 rps), and the active regions over 1,560 s stayed at
1,208-1,269 (max 2,101 s): demand (3.34) above capacity. p3 and p4 throttle at the SAME moments
(9/11, 9/8, 5/5, 10/9, 11/11 in the same 2-min samples): Daangn limits the SMILESERV range as a
whole, not each IP, so they behave like one ~1.5 rps egress by day.

`FEED_DORMANT_FRESH_MAX=4` (deploy b39tmmafk3j1w5tb6axk4xia, 07:52Z, env only): a zero-hit region
whose last feed held at most 4 listings younger than 30 min is revisited hourly. Model on the
08:02Z queue (demand regions/s, modeled late brand listings per hour, the model overstates brand
volume ~1.5x): k=0 3.14/0, k=1 3.05/1.1, k=2 2.96/3.0, k=3 2.88/5.7, k=4 2.81/8.7. Being over
capacity costs more: every cold active region slips together, the busiest included. Lower k when
there is more egress capacity (and only then).

Measured 07:56:29-08:17:23Z (1,254 s) after b39tmmafk3j1w5tb6axk4xia: healthz ok every minute,
1.9.4; feedErrors 1, breaker 0, lastError none; 114 alerts, distinct = total, 0 not sent; sweep
2.68 regions/s with slack; p1 0.88 rps / 0, p2 0.88 / 0, p3 0.76 / 11, p4 0.75 / 41 (0 throttles
until 08:12, then a burst); active max 1,555 s and 0 active regions over 1,560 s at 08:13Z;
dormant 4,071; memory peak 234 MB (282 MB right after the 07:35 import), oom 0. All 1,426 added
regions swept (1433, 6707, 2860 included); feed alerts from them: 역곡3동 msg 3304, 안양1동 msg
3311, 수진2동 msg 3586.

## 1.9.5 (2026-12-03) six reported misses at night + warm regions (task 88593e70)

The customer sent 2 links at 18:37Z (compared with the official app) and 4 more at ~18:46Z (numeric
dbId URLs from another paid alert room). All six were posted at KST 02:37-03:29. Article pages via a KR
egress; live DB read-only; feed and search probes 18:40-18:58Z. Scratch: `/tmp/kmong-work/4985734-missed2/`.

| link | listing | dong (region id) | created Z | verdict |
|---|---|---|---|---|
| bnkdmp5aqtb1 | [정품] 여성 톰브라운 니트 450,000 | 서초구 방배동 (6127) | 18:22:49 | not in 방배동 feed at 18:40, not in keyword or exact-title search; 방배 cluster swept 18:17 then ~18:57 |
| 4yt3tworchv2 | 루이비통 키폴 코믹스 한정판 4,000,000 | 강남구 삼성동 (6034) | 18:18:43 | swept 18:23:25 with 0 fresh listings, not in the feed at 18:40, not in search |
| 1304602984 = aa26z6n8sygr | 루이비통 LV 플라워 트랙 집업 1,600,000 | 제주 이도2동 (3823) | 18:29:06 | 이도2동 feed newest item 17:23 at 18:56: never listed |
| 1304602475 = yhxwen6awcwk | 루이비통 엠브로이더드 레인보우 맨투맨 1,650,000 | 제주 이도2동 (3823) | 18:20:55 | same seller (super7) as above, never listed |
| 1304600577 = an9qd2v7xckg | 루이비통 쁘띠뜨 부아뜨 샤포 3,100,000 | 강남구 신사동 (382) | 17:52:52 | 신사동 swept 17:54 (1.5 min after) then 18:32 (39.6 min); not in the feed at 18:56 |
| 1304599317 = 2s7qhqx1zsxd | 스톤아일랜드 패딩 블랙 M 600,000 | 대구 남구 대명10동 (740) | 17:37:47 | swept 18:08:28 (30.7 min, 41 s past the cap) and 18:45; never in the feed |

All six: brand-new (boostedAt == createdAt), Ongoing, no price floor hit, regions in regions.json, none in
seen / alerts / sightings. Late sightings record any feed brand find up to 90 min old, so none of them was in
ANY region feed we swept. That part is Daangn's web listing, not fixable from the web source.

### (a) Night-time sweep past the cap (fixed)

The dormant tier (y == 0 and f <= FEED_DORMANT_FRESH_MAX=4) uses only the LAST sweep's fresh count. At night
almost every feed has <= 4 listings younger than 30 min, so from the snapshots: 6,313-6,531 of 6,545 regions
were dormant between 18Z and 22Z (KST 03-07), Gangnam and Seocho included, and the whole list ran as one
round robin: dormant max age 1,850-2,406 s, 800-1,500 regions past 1,800 s. Region pairs above were revisited
every 38-40 min. By day the same tier holds ~4,100 regions at the hourly pace while ~2,400 active ones stay
<= 1,266 s.

Fix: `feed_stats` entries carry `h` = epoch of the last sweep whose feed had a fresh brand hit
(`poller.run_cycle`, `region_hits`). `feed.is_warm(h, now)` (FEED_WARM_SEC, default and env 86,400) keeps a
region off the dormant tier. `merge_stats` keeps max(h) on both sides, including an entry that carries only
`h` (a seed), and the poller keeps a newer `h` that an import merged in mid-cycle. `/healthz`
`coverage.feedQueue` = {dormant, warm, overCap (regions not swept for > 30 min)}, `coverage.feedWarmSec`.

Warm set seeded at deploy from the last 24 h of uploaded snapshots (any region with y > 0, h = its sweep t):
2,955 regions (서울 735, 경기 527, 부산 257, 대구 224, ...). Model at night: 2,955/1,560 + 3,590/3,600 = 2.9
regions/s against ~3.0-3.3 capacity; by day ~940 extra non-dormant regions, +0.34 regions/s. If `overCap`
climbs by day, shorten FEED_WARM_SEC (env only) before anything else.

### (b) Not listed on the web (not fixable here)

The other room's links are the numeric dbId URL, which an id-polling scraper (or the app API) produces.
`GET /kr/buy-sell/<dbId>/?_data=routes%2F_buy-sell-shell.kr.buy-sell.%24buy_sell_id` returns ~20 KB JSON
(404 for an id not used yet). dbIds are sequential: ~60-85 per minute at KST 03:00 (1304599317 @17:37:47Z ->
1304602984 @18:29:06Z) and 41,264 per hour (11.5/s) at KST 16:00 (1304270870 @07:00:01Z -> 1304312134
@08:00:04Z). Polling every id by day needs ~2.6x our whole RATE_LIMIT_RPS 4.4 (and p3/p4 throttle by day),
so it is only possible with a lot more KR egress. That is the real fix for this class if the owner wants it.

The web keyword search now returns ~56-59 items scoped to an IP-inferred `searchRegion` (목동 from one house
proxy), not 220-285 nationwide. Alerts via search stayed ~1/3 of all alerts every day this week, so this
did not change today.

### Deploy incidents (read before the next deploy)

- Editing `scripts/safe-deploy.sh` while it runs breaks bash mid-script (it reads the file as it goes): the
  1.9.5 deploy died with a syntax error after step 3 and the new container ran with 0 keywords until the
  snapshot was imported by hand ~1 min later. Never touch the script during a deploy.
- `nw-deploy env --file` only accepts a file under `/tmp/kmong-work/4985734-<name>/` or a project folder whose
  name maps to the app; `projects/daangn-keyword-alert/` does NOT (name has no customer id). The env file now
  lives in `/tmp/kmong-work/4985734-daangn-alert/env.coolify` (keys you change only: PATCH bulk upserts, it
  never removes keys). safe-deploy now stops on a refused env apply instead of deploying the old env.
- `POST /api/state/import` runs `import_state(replace=True)`: a partial payload (`"keywords": []`) DELETES all
  keywords. To merge only `feed_stats`, post it and then re-post the full snapshot, or include the keywords.
  Keyword ids and send_count survive the re-import (no cold-start dump).

## 2026-12-03 19:1x-19:5xZ: id-scan discovery feasibility (task 63629c7c, read-only, nothing deployed)

Question: can we find every new post by walking the numeric article id (what the other paid alert room's
`/kr/buy-sell/<dbId>/` links suggest), and what would it cost. Probe scripts and raw results:
`evidence/2026-12-03-idscan/` (scripts read the proxy pool and `~/.config/kmong-362959-courtauction/egress.json`
for lanes; nothing secret is stored there). All probe traffic was <= 1 req/s per line.

### (1) Fetch by id: yes, full data, including posts the web feed never lists

`GET https://www.daangn.com/kr/buy-sell/<dbId>/?_data=routes%2F_buy-sell-shell.kr.buy-sell.%24buy_sell_id`
(no redirect, no cookie) returns JSON `product` with `title, price, status, createdAt, boostedAt,
region{name1,name2,name3,dbId}, category, seller, content, images`; 20-45 KB. Unused or deleted id: `404`, 0 bytes.

- The six 12-03 misses (dbIds 1304602595 = bnkdmp5aqtb1, 1304602345 = 4yt3tworchv2, 1304602984, 1304602475,
  1304600577, 1304599317): five answer 200 with full data (Ongoing); 1304599317 (스톤아일랜드 패딩) is now 404
  (removed by the seller since). So posts that never appeared in any region feed or search ARE reachable by id.
- Brand-new posts: following the head for 200 s at KST 04:15 (`watch-night1.jsonl`), 208 of 208 consecutive ids
  became 200 within median 2.5 s, p90 7.5 s of their `createdAt` (2 polls of 404 before that on average).
  Ids are handed out a second or two out of order (20 createdAt inversions in 208), so a scanner should stay
  ~30-60 s behind the head and retry a 404 for ~2 min before skipping it.
- Which IPs work: AWS Seoul (external-1, the 362959 Lightsail lanes), SK Broadband (external-6), Cloudflare WARP
  (ICN, NRT and even SJC exits) all 200. Datacenter IPs main (Contabo JP) and the server (Oracle US) direct get
  CloudFront `429 0 bytes` immediately. SMILESERV (external-2/8) get 429 from main but 200 from inside the
  production container (same main-side lie as the feed, see above): all four production lines p1..p4 answered
  200 on this path from the container.

### (2) The id sequence: one national counter, buy-sell only, ~632k posts/day

- Global: 208 consecutive new ids spread over 15 provinces (경기 68, 서울 52, 인천 15, 충남 15, 대구 14, ...).
- No gaps at birth: 208/208 head ids were buy-sell posts. Gaps appear later as deletions: 5.8% 404 among ids
  1-5 h old (34/584), 11.7% among ids ~12 h old (14/120). So a 404 just past the head means "not created yet".
- Rate by hour (`profile24.txt`, secant search on createdAt, 12-02 19Z -> 12-03 19Z, a Wednesday):
  KST 02-06 0.75-0.97 ids/s, 07 2.9-5.0, 08 7.5, 09-21 9.3-11.8 (11 hours >= 10/s), 22 7.7, 23 5.0, 00 2.7, 01 1.6.
  Day total ~631,500 ids. Per-minute at the peak (KST 15:00-15:30, `profile-peakmin.txt`): 11.1-12.8 ids/s,
  smooth, no bursts. Night sample tonight 0.92 ids/s (KST 04:15).

### (3) Request rate and lines

Checking every new id within 3 min means the scan must keep up with the peak, sustained for hours: ~12.8 req/s
plus ~5% retries -> ~13.5 req/s minimum, ~16 req/s with headroom (weekend peaks, one line down).
Per-line rate: 1.0 req/s sustained 200 s on three lanes at once (`sus-*.json`): 0 x 429, latency median
0.4-0.5 s, ~330 kbps per line. 1 req/s was the probe ceiling (owner cap); the feed's known per-egress rate is
0.9 req/s, and a single egress on search throttled somewhere between 1.4 and 6 req/s (2026-11-29). Planning
number: 1 req/s per line -> **13 lines minimum, 16 recommended** for the id scan alone. The current 4 lines /
RATE_LIMIT_RPS 4.4 are fully used by the region sweep; on their own they could cover the id scan only KST 00-07.

Option B: the bot only alerts NEW posts (끌올 is excluded), which is exactly what the id scan sees, so the region
sweep could shrink to a backup and its 4 lines join the scan: then 9-12 extra lines instead of 13-16.

### (4) Cost and build

- Line cost: AWS Lightsail ap-northeast-2 `nano_3_0` = **$5.00/month**, 1 public IPv4, 1 TB transfer
  (`aws --profile jpdoll-kr lightsail get-bundles`, read 2026-12-03; the 362959 kapanet lanes are this bundle
  running gost SOCKS5, SERVERS.tsv rows kmong-362959-egress-1..4). Traffic per line at 1 req/s 24/7 is at most
  ~107 GB/month, far under 1 TB. 16 lines = $80/month, 12 = $60, 13 = $65. The house fleet has no spare
  (external-3/4/5/7 offline, share one IP). WARP lanes are $0 and passed 1 req/s, but WARP exits are shared
  Cloudflare IPs that collide and reroll (see the 362959 notes): fine as extra headroom, not as the base.
- Build: id cursor persisted in state, scan workers on the existing RateLimiter/egress quarantine, 404 retry
  window, JSON -> existing keyword/price filter -> alert pipeline (dedupe via seen), healthz metrics (head lag,
  ids/s, 404 share), tests; plus provisioning N Lightsail SOCKS lanes and a measured deploy. ~2 days code +
  1 day lanes/deploy/measurement = **~3 days**.
