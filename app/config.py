"""Environment and constants for the 당근 keyword alert bot."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent


def _int(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        return default


DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
DB_PATH = Path(os.environ.get("DB_PATH", str(DATA_DIR / "alert.db")))

CUSTOMER_ID = os.environ.get("CUSTOMER_ID", "4985734")
APP_VERSION = os.environ.get("APP_VERSION", "1.9.5")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "https://daangn-alert.neoworks.us").rstrip("/")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD_HASH = os.environ.get("ADMIN_PASSWORD_HASH", "")
# Deploy-time state restore (scripts/safe-deploy.sh). Empty = endpoint off.
STATE_IMPORT_TOKEN = os.environ.get("STATE_IMPORT_TOKEN", "").strip()
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")

# Polling
POLL_INTERVAL = _int("POLL_INTERVAL_SEC", 30)      # seconds between cycles (measured from cycle end)
FETCH_WORKERS = _int("FETCH_WORKERS", 12)          # parallel keyword requests per cycle
# Each keyword is searched with its own text plus these suffixes. Daangn returns one ranked
# window of ~270 listings per query and ignores every filter/sort/page parameter, so a listing
# that ranks low is simply absent; a narrower query ("샤넬 가방") ranks the same listing high in
# its own window. Measured 2026-11-28: "샤넬" and "샤넬 가방" share only 49 of ~270 ids.
QUERY_SUFFIXES = [x.strip() for x in os.environ.get("QUERY_SUFFIXES", "").split(",") if x.strip()]
# Narrow-query pool. A listing only has to rank inside ONE query's ~270-item window, and narrow
# windows are far less crowded than the plain brand search, so each cycle spends most of its
# request budget here, rotating through the pool. The plain keyword query is issued every
# BASE_EVERY cycles as the catch-all for titles that fit no variant.
QUERY_VARIANTS = [x.strip() for x in os.environ.get(
    "QUERY_VARIANTS", "가방,지갑,정품,백,옷,자켓,코트,신발").split(",") if x.strip()]
VARIANT_SLOTS = _int("VARIANT_SLOTS", 5)      # variant queries per keyword per cycle
BASE_EVERY = max(1, _int("BASE_EVERY", 3))    # plain keyword query every N cycles
# One more suffix per keyword per cycle, taken from this list in turn. A listing only has to rank
# inside one query's window to be seen, so widening the vocabulary lowers the age at first sight
# without the request rate of polling every variant every cycle.
QUERY_ROTATION = [x.strip() for x in os.environ.get(
    "QUERY_ROTATION", "백,옷,자켓,코트,신발,목걸이,반지,시계,정품").split(",") if x.strip()]
FETCH_TIMEOUT = _int("FETCH_TIMEOUT_SEC", 15)

# Region feed sweep (app/feed.py). The keyword search is relevance-ranked and ignores every
# page/sort parameter (measured 2026-11-29: page/offset/cursor/sort/limit all return the same
# ~270 ids), so a new listing Daangn ranks low is never seen by keyword polling. The per-구
# buy-sell feed IS ordered by bump/creation time and returns ~270 listings (one request per
# 시군구), so a rotating sweep of one 동 per 시군구 gives a near-live nationwide stream that the
# keyword matcher filters. FEED_REGIONS_PER_CYCLE=0 disables the sweep.
# Opt-in per deployment: the live env sets FEED_ENABLED=1 (tests and a bare local run stay
# on the keyword search alone, so a unit test never reaches the network).
FEED_ENABLED = os.environ.get("FEED_ENABLED", "0") not in ("0", "false", "no")
# 1.9.3 budget (measured 2026-11-29): a cycle is
#   period = (requests_per_cycle - rate*RATE_LIMIT_BURST_SEC) / rate + POLL_INTERVAL + overhead,
# so a small per-cycle batch spends a growing share of the budget on the fixed ~18 s of sleep and
# send phase, and the feed rate falls below RATE_LIMIT_RPS. At 100 regions + 24 keyword requests
# that overhead left the country-wide revisit at 1731 s (10.5% of 동 past the 1560 s cold
# ceiling). The live env therefore runs 150 regions/cycle at 4.4 req/s (1.1 per egress, inside the
# measured 1.4/IP clean ceiling): predicted revisit ~1430-1500 s, i.e. inside the 30-minute alert
# cap with margin. Raising the batch is what converts the idle tail back into sweep capacity.
FEED_REGIONS_PER_CYCLE = _int("FEED_REGIONS_PER_CYCLE", 70)
# Yield-adaptive revisit: a region whose last feed carried >=1 brand hit comes back in ~20 min,
# >=3 in ~6 min, >=8 at the floor; a region that never does waits the ceiling. 5,119 regions with
# a 2 req/s budget is a 45-minute round robin (too slow for the 30-minute alert window), so the
# queue spends its requests where listings actually appear and the cold ceiling bounds the rest.
FEED_REVISIT_MIN_SEC = _int("FEED_REVISIT_MIN_SEC", 180)
# Cold-region ceiling. It must stay inside the alert window: a region is only re-swept every
# revisit interval, so a feed-only listing posted just after its previous sweep is first seen up
# to one interval later, and `ALERT_MAX_AGE_MIN` drops anything older than the cap. 2026-11-29
# this was 2700 s while ALERT_MAX_AGE_MIN was 30 min (1800 s): 부전제1동 was swept 17:21:13Z
# then 18:06:04Z for an article created 17:26:13Z, first seen after the cap and dropped. The
# effective value is clamped by feed_revisit_ceiling() below, so a larger setting cannot
# silently reopen that gap (it is reported through /healthz and the boot log instead).
FEED_REVISIT_MAX_SEC = _int("FEED_REVISIT_MAX_SEC", 1560)
# The region feed is served by /kr/search/buy-sell/ directly. /kr/buy-sell/ only 301s there,
# and that redirect hop is a separate CloudFront behaviour with its own WAF rule: on 2026-11-29
# external-2 and external-8 (SMILESERV) got a 0-byte 429 on /kr/buy-sell/ while the very same
# IP was served 200 by /kr/search/buy-sell/. Request the final URL, never the redirect.
FEED_URL = os.environ.get("FEED_URL", "https://www.daangn.com/kr/search/buy-sell/")
FEED_REGION_FILE = os.environ.get(
    "FEED_REGION_FILE", str(PROJECT_DIR / "app" / "data" / "regions.json"))
# Sightings carried in the state snapshot. The table holds every listing the bot ever saw
# (~40k rows after a day of nationwide feed polling), so the snapshot keeps the newest slice.
SIGHTING_EXPORT_LIMIT = _int("SIGHTING_EXPORT_LIMIT", 4000)

# Throttle control (app/throttle.py). Daangn rate-limits a single egress above a sustained
# rate between ~1.4 req/s (clean for hours) and ~6 req/s (429 on every request within 4 min).
RATE_LIMIT_RPS = _float("RATE_LIMIT_RPS", 1.6)        # average request ceiling, all queries
RATE_LIMIT_MIN_RPS = _float("RATE_LIMIT_MIN_RPS", 0.15)
RATE_LIMIT_BURST_SEC = _float("RATE_LIMIT_BURST_SEC", 40)  # burst allowance = rate * this
RATE_RECOVER_SEC = _float("RATE_RECOVER_SEC", 60)     # clean seconds before the rate recovers
HTTP_MAX_ATTEMPTS = _int("HTTP_MAX_ATTEMPTS", 3)      # 429/403: attempts per request
BACKOFF_BASE_SEC = _float("BACKOFF_BASE_SEC", 1.5)    # 1.5s, 3s, 6s (+ jitter)
BACKOFF_MAX_SEC = _float("BACKOFF_MAX_SEC", 15)
BREAKER_THRESHOLD = _int("BREAKER_THRESHOLD", 8)      # consecutive throttles before the pause
BREAKER_PAUSE_SEC = _int("BREAKER_PAUSE_SEC", 180)
# SOCKS5 endpoints to spread searches across (comma-separated URLs, credentials included).
# Strictly an env value on the deploy host, never in the repo. Empty = one direct egress.
PROXIES = [p.strip() for p in os.environ.get("PROXIES", "").split(",") if p.strip()]
# A refused egress is skipped for this long rather than pausing the whole spread.
EGRESS_COOLDOWN_SEC = _int("EGRESS_COOLDOWN_SEC", 120)
ALERT_MAX_AGE_MIN = _int("ALERT_MAX_AGE_MIN", 30)  # never alert on listings older than this
SEEN_RETENTION_DAYS = _int("SEEN_RETENTION_DAYS", 7)
ALERT_MAX_AGE_SEC = ALERT_MAX_AGE_MIN * 60
# Feed brand listings first found between ALERT_MAX_AGE_MIN and this age are recorded as late
# sightings (never alerted) so a miss audit can prove "found too late". 0 or <= the cap: off.
LATE_SIGHT_MAX_MIN = _int("LATE_SIGHT_MAX_MIN", 90)

# Margin kept between a region's revisit ceiling and the alert cap. The feed sweep is the only
# source for a listing the keyword search never ranks, so a cold region must be re-swept inside
# the window with room for a cycle or two of jitter.
FEED_REVISIT_SAFETY_SEC = _int("FEED_REVISIT_SAFETY_SEC", 240)
# Dormant tier: a region whose last feed held <= FEED_DORMANT_FRESH_MAX listings (of any kind)
# younger than the alert cap is revisited every FEED_DORMANT_REVISIT_SEC instead of the cold
# ceiling. 0 (default) or anything <= the ceiling disables it.
FEED_DORMANT_FRESH_MAX = _int("FEED_DORMANT_FRESH_MAX", 0)
FEED_DORMANT_REVISIT_SEC = _int("FEED_DORMANT_REVISIT_SEC", 0)
# Warm regions (1.9.5): a region whose feed produced a brand hit within this many seconds is never
# put on the dormant tier, whatever its last fresh count. At night (KST 03-07) almost every region's
# fresh count drops to <= FEED_DORMANT_FRESH_MAX, so 6.3-6.5k of 6,545 regions went dormant and the
# whole list ran as one round robin of 1,850-2,400 s, past the 1,800 s alert cap, Gangnam included
# (2026-12-03 audit, task 88593e70). 0 disables the exemption.
FEED_WARM_SEC = _int("FEED_WARM_SEC", 86400)


def feed_revisit_ceiling() -> int:
    """Largest revisit interval that still leaves FEED_REVISIT_SAFETY_SEC before the alert cap."""
    return max(FEED_REVISIT_MIN_SEC, ALERT_MAX_AGE_SEC - FEED_REVISIT_SAFETY_SEC)


def feed_revisit_warning() -> str | None:
    """A message when the configured ceiling would let a cold region wait past the alert cap.

    The clamp in `feed.revisit_sec` already keeps behaviour safe; this is what makes the
    misconfiguration visible (boot log + /healthz) instead of silent.
    """
    ceiling = feed_revisit_ceiling()
    if FEED_REVISIT_MAX_SEC > ceiling:
        return (f"FEED_REVISIT_MAX_SEC={FEED_REVISIT_MAX_SEC}s exceeds the safe ceiling {ceiling}s "
                f"(ALERT_MAX_AGE_MIN={ALERT_MAX_AGE_MIN} min, safety {FEED_REVISIT_SAFETY_SEC}s); "
                f"clamped so a cold region is still re-swept inside the alert window")
    return None

# Alerting guards
MAX_SENDS_PER_CYCLE = _int("MAX_SENDS_PER_CYCLE", 15)
# Pipeline the Telegram sends (1.9.4): a cycle's batch goes out on a sender thread while the next
# cycle fetches. Each send is ~2-3 s (photo download + upload), so at the daytime rate of 5-9
# alerts a minute a serial send phase held the fetch pool idle for ~20 s of every ~60 s cycle:
# measured 2026-11-30 06:20Z, 2.5 feed regions/s (0.73 req/s per egress) against 3.54 at night,
# and the national revisit drifted to 1,900 s, past the 1,800 s alert cap. The next cycle joins
# the previous batch before it picks candidates, so dedup and ordering are unchanged.
SEND_ASYNC = os.environ.get("SEND_ASYNC", "0") not in ("0", "false", "no")
# A keyword that has never sent anything only alerts on listings created after it was added, so
# adding a keyword (or restoring state on a fresh container) can never dump the existing backlog.
COLD_WINDOW_ONLY = os.environ.get("COLD_WINDOW_ONLY", "1") not in ("0", "false", "no")
# ...and at most this many the first time, newest first, so a first poll cannot post a wall of
# cards. The old COLD_START_MIN age cap (only listings first seen within 10 minutes of posting)
# is gone: on 2026-11-29 it dropped every listing a quiet brand's new keyword found 10-30 minutes
# after posting, which is most of them, so 몽클레어/우영미 took ~24 minutes to send anything while
# active keywords sent normally. ALERT_MAX_AGE_MIN (30) is the real bound, and the add-time
# cutoff above is what prevents a backlog dump.
COLD_START_MAX_SENDS = _int("COLD_START_MAX_SENDS", 3)
# Daangn's 끌올 (bump) keeps the original createdAt and sets boostedAt. A bumped listing older than
# this is a repost of an existing post, not a new one, so it is marked seen without an alert.
# The guard below matters: Daangn also stamps boostedAt on EVERY new post, equal to createdAt
# (measured 2026-11-29: 683/683 sightings first seen within 30 min had boostedAt == createdAt).
# A repost therefore needs a bump materially later than creation, or every listing found more
# than REPOST_MIN_AGE_MIN after it was posted is wrongly marked seen and never alerted.
REPOST_SKIP = os.environ.get("REPOST_SKIP", "1") not in ("0", "false", "no")
REPOST_MIN_AGE_MIN = _int("REPOST_MIN_AGE_MIN", 10)
REPOST_BUMP_MIN_SEC = _int("REPOST_BUMP_MIN_SEC", 300)  # bumpedAt - createdAt must exceed this

# Send pacing / backlog flush. Unseen listings older than ALERT_MAX_AGE_MIN are dropped forever,
# so when more than MAX_SENDS_PER_CYCLE are pending (after a chat outage, a redeploy, a throttle
# pause) one cycle drains up to BACKLOG_FLUSH_MAX_SENDS of them, oldest first, against the age
# window frozen at cycle start. Normal cycles keep the MAX_SENDS_PER_CYCLE budget.
BACKLOG_FLUSH_MAX_SENDS = _int("BACKLOG_FLUSH_MAX_SENDS", 150)
BACKLOG_FLUSH_MAX_SEC = _int("BACKLOG_FLUSH_MAX_SEC", 210)
# Telegram 429: wait at most this long for its retry_after, then resume next cycle.
TELEGRAM_RETRY_MAX_SEC = _float("TELEGRAM_RETRY_MAX_SEC", 30)

# Stall detection. The poller thread is monitored by a separate thread, because a crashed or
# hung poller stops evaluating its own watchdog (2026-11-29: 65 minutes with no cycle at all
# while /healthz kept answering 200).
STALL_CYCLE_SEC = _int("STALL_CYCLE_SEC", 240)     # cycle older than this = stalled
HEALTH_MAX_AGE_SEC = _int("HEALTH_MAX_AGE_SEC", 300)  # /healthz answers 503 past this age

# Watchdog thresholds
STALL_MINUTES = _int("STALL_MINUTES", 90)          # no fresh listing at all across keywords
EMPTY_MINUTES = _int("EMPTY_MINUTES", 15)          # every request returning zero articles
FAILED_CYCLES = _int("FAILED_CYCLES", 3)           # consecutive all-failed cycles
INCIDENT_REPEAT_MIN = _int("INCIDENT_REPEAT_MIN", 30)

# Artifacts API
ARTIFACTS_URL = os.environ.get("ARTIFACTS_URL", "https://works.insu.ng/works/api")
ARTIFACTS_ENABLED = os.environ.get("ARTIFACTS_ENABLED", "1") not in ("0", "false", "no")
SUMMARY_MINUTES = _int("SUMMARY_MINUTES", 30)      # periodic log upload

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SEARCH_URL = "https://www.daangn.com/kr/search/buy-sell/"
SEARCH_DATA_ROUTE = "routes/_buy-sell-shell"
DAANGN_ORIGIN = "https://www.daangn.com"
