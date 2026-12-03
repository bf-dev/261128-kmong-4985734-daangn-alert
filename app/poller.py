"""The polling loop and the watchdog.

One cycle every POLL_INTERVAL seconds: every active keyword is fetched in parallel
(bounded pool), fresh unseen listings that pass the keyword's filters are sent to
Telegram, and the watchdog judges the cycle. Alerting rules:

  * an article is alerted only when its id was never alerted before (7-day seen set
    in SQLite), and its createdAt is within ALERT_MAX_AGE_MIN minutes;
  * filters (제외어 / 지역 / 가격) are applied before the id is recorded, so a
    listing rejected by one keyword can still match another;
  * an id is recorded as seen only after a successful send, so a failed send is
    retried on the next cycle instead of being lost.
"""
import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from . import artifacts, config, daangn, db, feed, state, telegram, throttle

KST = timezone(timedelta(hours=9))
_pool: ThreadPoolExecutor | None = None
_stop = threading.Event()
_send_fail_streak = 0
_attempts: dict[str, int] = {}
_device_lock = threading.Lock()
_sighted: set[str] | None = None          # article ids already in the sightings table
_sender: threading.Thread | None = None   # the previous cycle's send batch (SEND_ASYNC)

# A Telegram error that is about the destination chat, not about this listing: the bot cannot
# message the customer yet (they have not pressed 시작), the chat id is wrong, or the bot was
# blocked. Such a post is perfectly sendable, so it must NOT burn the per-article attempt budget
# and must keep retrying each cycle. Otherwise a customer who presses 시작 a few minutes after
# we switch the chat id would lose every post found in the meantime (5 attempts, ~2.5 min, then
# the article is skipped for the life of the process).
_CHAT_UNREACHABLE_MARKERS = (
    "bot can't initiate conversation",
    "chat not found",
    "bot was blocked by the user",
    "user is deactivated",
    "peer_id_invalid",
    "chat_write_forbidden",
    "have no rights to send",
    "not enough rights to send",
)


def _chat_unreachable(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _CHAT_UNREACHABLE_MARKERS)


def _send_with_rate_limit_retry(article: dict[str, Any], keyword: str, target: str | None):
    """send_alert with one Telegram 429 backoff.

    A 429 is about our pace, not about this listing, so it must never consume the listing's
    5-attempt budget or flag the bot as broken. Wait out Telegram's retry_after (capped) and
    retry once; a second 429 stops the cycle and every remaining listing stays unseen.
    """
    try:
        return telegram.send_alert(article, keyword, chat_id=target)
    except telegram.TelegramRateLimit as exc:
        STATE.telegram_rate_limited += 1
        STATE.telegram_error = str(exc)[:300]
        delay = min(max(float(exc.retry_after or 1), 1.0), config.TELEGRAM_RETRY_MAX_SEC)
        time.sleep(delay)
        return telegram.send_alert(article, keyword, chat_id=target)


class State:
    def __init__(self) -> None:
        self.started_at = db.iso()
        self.started_epoch = time.time()
        self.last_cycle_epoch: float | None = None   # monotonic-ish marker for the stall monitor
        self.cycle_started_epoch: float | None = None
        self.last_cycle_at: str | None = None
        self.last_cycle_ms: int = 0
        self.last_error: str | None = None
        self.last_error_at: str | None = None
        self.failed_cycles: int = 0
        self.cycles: int = 0
        self.last_fresh_at: str | None = None      # last time a fresh listing was in a result set
        self.last_article_at: str | None = None    # last time any article was returned
        self.last_alert_at: str | None = None
        self.alerts_total: int = 0
        self.alerts_cycle: int = 0
        self.keywords_polled: int = 0
        self.fetch_errors: int = 0
        self.schema_errors: int = 0
        self.telegram_ok: bool | None = None
        self.telegram_error: str | None = None
        self.telegram_rate_limited: int = 0   # 429s seen (retried with backoff, not an article error)
        self.empty_since: str | None = None
        self.bot_username: str | None = None
        # Rate-limit state: a Daangn throttle pause is NOT an error and must not look like one.
        self.throttled_until: str | None = None
        self.throttled_cycles: int = 0
        self.throttle_total: int = 0
        # Coverage counters since boot: listings Daangn surfaced that the keyword filter rejected,
        # listings a spelling-variant rule accepted (몽클레어 for 몽클레르), cold keyword history
        # skipped, cold candidates deferred to the next cycle by the per-cycle cap.
        self.off_keyword: int = 0
        self.matched_variant: int = 0
        self.cold_backlog: int = 0
        self.cold_deferred: int = 0
        # Region feed sweep (app/feed.py): the recency discovery path the keyword search
        # cannot provide. Counters since boot plus the live sweep position.
        self.feed_regions: int = 0          # region feed requests that succeeded
        self.feed_errors: int = 0
        self.feed_items: int = 0            # listings returned by the feed (all keywords)
        self.feed_fresh: int = 0            # of those, inside ALERT_MAX_AGE_MIN
        self.feed_matched: int = 0          # of those, named one of the customer's keywords
        self.feed_cursor: int = 0
        self.feed_last_region: str | None = None
        self.feed_regions_total: int = 0


STATE = State()


def _parse_dt_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def record_sightings(keywords: list[Any], merged: dict[int, list[dict[str, Any]]], now_epoch: float) -> int:
    """Store the first cycle that saw each article id, with the age it already had.

    Written once per id, so the table stays small; used by `cli sight-stats` to separate our
    polling delay from Daangn's own index lag.
    """
    global _sighted
    if _sighted is None:
        try:
            _sighted = db.known_sighting_ids()
        except Exception:
            _sighted = set()
    by_id = {kw["id"]: kw["keyword"] for kw in keywords}
    fresh: list[str] = []
    for kid, rows_ in merged.items():
        for a in rows_:
            aid = a.get("id")
            if not aid or aid in _sighted:
                continue
            created = a.get("created_dt")
            lag = (now_epoch - created.timestamp()) if created else None
            try:
                db.record_sighting(aid, by_id.get(kid, ""), a.get("created_at"), lag, a.get("boosted_at"))
            except Exception:
                continue
            _sighted.add(aid)
            fresh.append(aid)
    return len(fresh)


def _record_feed_sighting(keywords: list[Any], article: dict[str, Any]) -> bool:
    """First sighting of a feed listing, under the keyword it actually names.

    record_sightings() files feed matches under whichever keyword comes first (every feed match is
    a candidate for every keyword), which made every feed sighting read 고야드. Late listings
    (past ALERT_MAX_AGE_MIN, inside LATE_SIGHT_MAX_MIN) are only recorded here.
    """
    global _sighted
    aid = article.get("id")
    if not aid:
        return False
    if _sighted is None:
        try:
            _sighted = db.known_sighting_ids()
        except Exception:
            _sighted = set()
    if aid in _sighted:
        return False
    name = next((kw["keyword"] for kw in keywords if daangn.match_kind(kw["keyword"], article)), "")
    if not name:
        return False
    created = article.get("created_dt")
    lag = (time.time() - created.timestamp()) if created else None
    try:
        db.record_sighting(aid, name, article.get("created_at"), lag, article.get("boosted_at"))
    except Exception:
        return False
    _sighted.add(aid)
    return True


def _iso_between(ts: str | None, minutes: int) -> bool:
    """True when ts is older than `minutes` (or missing)."""
    if not ts:
        return True
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - dt > timedelta(minutes=minutes)


def pool() -> ThreadPoolExecutor:
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=max(2, config.FETCH_WORKERS), thread_name_prefix="fetch")
    return _pool


def global_enabled() -> bool:
    return db.kv_get("global_on", "1") == "1"


def set_global(on: bool) -> None:
    db.kv_set("global_on", "1" if on else "0")


def chat_id() -> str:
    return db.kv_get("telegram_chat_id", "") or config.TELEGRAM_CHAT_ID


def touch_progress() -> None:
    """Refresh the stall heartbeat while a cycle is actively making progress.

    The stall monitor used to measure only completed cycles, so a legitimate backlog-flush
    cycle (a 210s send budget plus the fetch phase, i.e. ~245s) crossed STALL_CYCLE_SEC (240s)
    and wrote a false `loop_stalled` incident on 2026-11-29 11:14:37Z while /healthz stayed 200
    and every cycle was healthy. A flush is progress, not a stall. Touching this marker at each
    real progress point (a fetch result, a send attempt) keeps the heartbeat fresh for as long
    as the cycle is doing work; a genuinely wedged poller stops touching it and still trips
    STALL_CYCLE_SEC, and /healthz still turns 503 at HEALTH_MAX_AGE_SEC.
    """
    STATE.last_cycle_epoch = time.time()


def release_memory() -> None:
    """Hand freed heap back to the OS after a cycle.

    glibc keeps freed memory inside its malloc arenas and Python keeps freed pymalloc arenas, so
    a multi-threaded worker's RSS tracks the largest batch it ever held rather than its live
    working set. With a 384 MiB cgroup limit and a fresh process that needs only ~50 MB, the
    high-water mark was what reached the limit (measured RssAnon 285 MB). gc + malloc_trim
    returns the unused pages between cycles; called when the fetch pool is idle, so it does not
    contend with a request. `MALLOC_ARENA_MAX` (Dockerfile) bounds how many arenas can hold free
    memory in the first place.
    """
    try:
        import gc
        gc.collect()
    except Exception:
        pass
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


# --- one cycle -----------------------------------------------------------

def _send_batch(batch: list[tuple[Any, dict[str, Any]]], flushing: bool,
                flush_deadline: float | None, now: datetime,
                via: dict[int, dict[str, str]], summary: dict[str, Any]) -> None:
    """Send one cycle's chosen candidates to Telegram, serially, recording each result."""
    global _send_fail_streak
    send_blocked = False
    for kw, article in batch:
        if send_blocked:
            break
        touch_progress()      # a long flush sends for minutes; keep the stall heartbeat fresh
        if flush_deadline is not None and time.monotonic() > flush_deadline:
            summary["flush_deferred"] = summary.get("flush_deferred", 0) + 1
            break
        aid = article["id"]
        # Re-check the age right before sending: a candidate found at 29 minutes must not
        # go out at 31 minutes. During a flush the reference is the cycle start, so listings
        # that were inside the window when it began are not lost mid-drain.
        if not daangn.fresh(article, config.ALERT_MAX_AGE_MIN,
                            now if flushing else datetime.now(timezone.utc)):
            continue
        with _device_lock:
            if _attempts.get(aid, 0) >= 5:
                continue
        try:
            result = _send_with_rate_limit_retry(article, kw["keyword"], chat_id())
        except telegram.TelegramRateLimit as exc:
            # Still limited after the backoff: stop this cycle and keep the rest retryable.
            STATE.telegram_ok = True            # a 429 proves the bot itself works
            STATE.telegram_error = str(exc)[:300]
            summary["send_throttled"] = summary.get("send_throttled", 0) + 1
            send_blocked = True
            break
        except Exception as exc:
            _send_fail_streak += 1
            chat_bad = _chat_unreachable(exc)
            # telegram_ok is BOT health (getMe at boot, a 401 flips it). A destination-chat error
            # (customer has not pressed 시작 yet) is recorded in telegram_error but must not read
            # as "the bot is broken" on /healthz.
            if not chat_bad:
                STATE.telegram_ok = False
            STATE.telegram_error = str(exc)[:300]
            db.bump_stat(_today(), "errors")
            if not chat_bad:
                with _device_lock:
                    _attempts[aid] = _attempts.get(aid, 0) + 1
            db.record_alert(via=via.get(kw["id"], {}).get(aid), article_id=aid, keyword_id=kw["id"], keyword=kw["keyword"],
                            title=article["title"], price=article.get("price"), region=article.get("region"),
                            article_created_at=article.get("created_at"), detected_at=db.iso(),
                            status="error", error=str(exc)[:500])
            # A dead token must not spin through every keyword every cycle.
            if _send_fail_streak >= 2:
                send_blocked = True
            continue

        _send_fail_streak = 0
        STATE.telegram_ok = True
        STATE.telegram_error = None
        detected_at: datetime = result.get("detected_at") or now
        created_dt: datetime | None = article.get("created_dt")
        lag = (detected_at - created_dt).total_seconds() if created_dt else None
        sent_at = datetime.now(timezone.utc)
        db.mark_seen(aid, kw["id"], kw["keyword"], article.get("created_at") or "")
        db.bump_send_count(kw["id"])
        db.bump_stat(_today(), "sent")
        db.record_alert(via=via.get(kw["id"], {}).get(aid), article_id=aid, keyword_id=kw["id"], keyword=kw["keyword"],
                        title=article["title"], price=article.get("price"), region=article.get("region"),
                        article_created_at=article.get("created_at"), detected_at=detected_at.isoformat(timespec="seconds"),
                        sent_at=sent_at.isoformat(timespec="seconds"), lag_seconds=lag,
                        photo=1 if result.get("photo") else 0, status="sent",
                        message_id=result.get("message_id"))
        STATE.alerts_total += 1
        STATE.alerts_cycle += 1
        STATE.last_alert_at = db.iso()
        summary["alerts"] += 1


def run_cycle() -> dict[str, Any]:
    global _sender
    started = time.time()
    STATE.cycles += 1
    touch_progress()          # a cycle that just began is live, not stalled
    STATE.alerts_cycle = 0
    summary: dict[str, Any] = {"alerts": 0, "keywords": 0, "fetch_errors": 0, "schema_errors": 0,
                                "off_keyword": 0, "reposts": 0}

    if not global_enabled():
        STATE.last_cycle_at = db.iso()
        STATE.last_cycle_epoch = time.time()
        return summary

    keywords = db.list_keywords(active_only=True)
    STATE.keywords_polled = len(keywords)
    if not keywords:
        STATE.last_cycle_at = db.iso()
        STATE.last_cycle_epoch = time.time()
        STATE.last_cycle_ms = int((time.time() - started) * 1000)
        return summary

    # Daangn is throttling us: complete the cycle without any request. The cycle clock stays
    # fresh (so /healthz is ok, not stalled) and no incident is raised, because a rate-limit
    # pause is expected behaviour, not a site change or a dead poller.
    br = throttle.breaker()
    if br.is_open():
        summary["throttled"] = True
        STATE.throttled_cycles += 1
        STATE.throttled_until = br.until_iso()
        STATE.last_error = None
        STATE.last_cycle_at = db.iso()
        STATE.last_cycle_epoch = time.time()
        STATE.last_cycle_ms = int((time.time() - started) * 1000)
        return summary

    # One keyword -> several queries: the keyword itself plus QUERY_SUFFIXES variants. Each is a
    # separate ranked window on Daangn's side, so the union sees far more of the index; a fresh
    # listing only has to rank inside one of them.
    variant_pool = list(config.QUERY_VARIANTS) or list(config.QUERY_SUFFIXES)
    suffixes: list[str] = []
    if variant_pool:
        slots = max(1, min(config.VARIANT_SLOTS, len(variant_pool)))
        start = (STATE.cycles * slots) % len(variant_pool)
        suffixes = [variant_pool[(start + i) % len(variant_pool)] for i in range(slots)]
    # job = ("s", keyword_row, query) for a keyword search, ("f", region, None) for a feed request
    jobs: list[tuple[str, Any, str | None]] = []
    for kw in keywords:
        if STATE.cycles % config.BASE_EVERY == 0:
            jobs.append(("s", kw, kw["keyword"]))
        for suffix in suffixes:
            jobs.append(("s", kw, f'{kw["keyword"]} {suffix}'))
    # The region sweep: a yield-adaptive slice of the national 동 list (app/feed.pick_due). Its
    # listings are matched against EVERY keyword below, so the sweep cost does not grow with the
    # number of keywords (the keyword search does), which is what makes nationwide coverage fit
    # ~2 req/s. Each region's brand-hit count sets how soon it is swept again.
    feed_regions: list[dict[str, Any]] = []
    feed_stats: dict[str, Any] = {}
    if config.FEED_ENABLED and config.FEED_REGIONS_PER_CYCLE > 0:
        feed_stats = feed.load_stats()
        feed_regions = feed.pick_due(feed_stats, config.FEED_REGIONS_PER_CYCLE, time.time())
        if feed_regions:
            STATE.feed_cursor = len(feed_stats)
            STATE.feed_regions_total = len(feed.load_regions())
            jobs.extend(("f", region, None) for region in feed_regions)
    futures = [pool().submit(daangn.fetch_articles, query) if kind == "s"
               else pool().submit(feed.fetch_region, obj)
               for kind, obj, query in jobs]
    merged: dict[int, list[dict[str, Any]]] = {kw["id"]: [] for kw in keywords}
    via: dict[int, dict[str, str]] = {kw["id"]: {} for kw in keywords}
    errors: dict[int, Exception] = {}
    # Feed listings are processed and filtered as each region's page arrives; only the brand
    # matches are kept. Holding the whole batch (100 regions * ~270 listings = ~25,000 dicts,
    # ~60 MB) until the send phase is what pushed the worker against its 384 MiB cgroup limit
    # (2026-11-29, measured). Streaming keeps only the ~handful of matches and frees each page.
    feed_now = datetime.now(timezone.utc)
    feed_kept: list[dict[str, Any]] = []
    feed_kept_ids: set[str] = set()
    region_hits: dict[Any, int] = {}
    region_fresh: dict[Any, int] = {}     # listings (any) inside the alert cap, per region
    region_ok: set[Any] = set()           # regions whose feed request succeeded this cycle
    feed_items = 0
    feed_fresh = 0
    feed_matched = 0
    for i, (kind, obj, query) in enumerate(jobs):
        fut = futures[i]
        touch_progress()      # each returned result is progress; a slow fetch phase is not a stall
        try:
            rows = fut.result(timeout=config.FETCH_TIMEOUT + 20)
            if kind == "s":
                kw = obj
                seen_here = via[kw["id"]]
                for article in rows:
                    seen_here.setdefault(article.get("id"), query or "")
                merged[kw["id"]].extend(rows)
            else:
                region = obj
                rid = region.get("id")
                region_ok.add(rid)
                STATE.feed_regions += 1
                STATE.feed_items += len(rows)
                STATE.feed_last_region = f'{region.get("gu") or region.get("name")}/{region.get("name")}'
                for article in rows:
                    aid = article.get("id")
                    if not aid:
                        continue
                    feed_items += 1
                    if aid in feed_kept_ids:
                        continue      # already kept from another region's feed
                    # Only listings inside ALERT_MAX_AGE_MIN can ever be alerted, and only the
                    # brand matches can produce an alert or a lag measurement; recording every
                    # nationwide listing in sightings would bloat the DB and the snapshot.
                    if not daangn.fresh(article, config.ALERT_MAX_AGE_MIN, feed_now):
                        # Past the cap: never alerted, but a brand listing first found here is
                        # recorded as a (late) sighting, so an audit can tell "found too late"
                        # from "the feed never listed it" (2026-11-30: both looked identical).
                        if (config.LATE_SIGHT_MAX_MIN > config.ALERT_MAX_AGE_MIN
                                and daangn.fresh(article, config.LATE_SIGHT_MAX_MIN, feed_now)):
                            _record_feed_sighting(keywords, article)
                        continue
                    feed_fresh += 1
                    region_fresh[rid] = region_fresh.get(rid, 0) + 1
                    if any(daangn.match_kind(kw["keyword"], article) for kw in keywords):
                        feed_kept_ids.add(aid)
                        feed_kept.append(article)
                        region_hits[rid] = region_hits.get(rid, 0) + 1
                        feed_matched += 1
                        _record_feed_sighting(keywords, article)
        except daangn.ThrottledError as exc:
            # Rate limited, not a site change. Counted separately so a throttle burst never
            # becomes `all N search requests failed`.
            summary["throttled_requests"] = summary.get("throttled_requests", 0) + 1
            if kind == "s":
                errors[obj["id"]] = exc
            else:
                STATE.feed_errors += 1
                summary["feed_errors"] = summary.get("feed_errors", 0) + 1
        except daangn.SchemaError as exc:
            if kind == "s":
                errors[obj["id"]] = exc
            else:
                STATE.feed_errors += 1
                summary["feed_errors"] = summary.get("feed_errors", 0) + 1
            summary["schema_errors"] += 1
            STATE.last_error = f"schema: {str(exc)[:200]}"
        except Exception as exc:  # LoaderError, timeout, anything
            summary["fetch_errors"] += 1
            if kind == "s":
                errors.setdefault(obj["id"], exc)
            else:
                STATE.feed_errors += 1
                summary["feed_errors"] = summary.get("feed_errors", 0) + 1
        finally:
            futures[i] = None     # release this result list now, before the (possibly long) send phase

    # The kept feed matches are candidates for every keyword: the sweep is keyword-independent,
    # the 1.8.0 matcher already decided above which keywords a listing names.
    if feed_items:
        summary["feed_items"] = feed_items
        summary["feed_fresh"] = feed_fresh
        summary["feed_matched"] = feed_matched
        STATE.feed_fresh += feed_fresh
        STATE.feed_matched += feed_matched
        for kw in keywords:
            merged[kw["id"]].extend(feed_kept)
            seen_here = via[kw["id"]]
            for article in feed_kept:
                seen_here.setdefault(article.get("id"), "feed")
    results: list[tuple[Any, list[dict[str, Any]] | Exception]] = []
    for kw in keywords:
        rows = merged[kw["id"]]
        results.append((kw, rows if rows else errors.get(kw["id"], [])))
    if feed_regions:
        # Every swept region is stamped (a failed fetch too, so a dead region cannot hog the
        # queue); its brand-hit count is what sets its next revisit interval.
        try:
            swept_at = int(time.time())
            stamped: dict[str, Any] = {}
            for region in feed_regions:
                rid = region.get("id")
                prev = feed_stats.get(str(rid)) or {}
                # Decay by one per revisit: a 동 that produced brand listings stays warm for a
                # while even when this particular sweep caught nothing fresh (the listing it
                # produced may already be older than the 30-minute alert window).
                y = max(int(region_hits.get(rid, 0)), int(prev.get("y") or 0) - 1, 0)
                entry = {"t": swept_at, "y": y}
                # Last sweep with a brand hit: keeps the region off the dormant tier for
                # FEED_WARM_SEC (1.9.5, feed.is_warm).
                if region_hits.get(rid):
                    entry["h"] = swept_at
                elif prev.get("h"):
                    entry["h"] = prev["h"]
                if rid in region_ok:
                    # Activity of the feed itself (any listing inside the cap): drives the dormant
                    # tier. A failed fetch keeps no "f", so it is never mistaken for dormant.
                    entry["f"] = int(region_fresh.get(rid, 0))
                stamped[str(rid)] = entry
            # Re-read under the lock and write only this sweep's regions, so a state import
            # that merged a snapshot's queue during this cycle is kept (feed.merge_stats).
            with feed.STATS_LOCK:
                feed_stats = feed.load_stats()
                for rid_s, entry in stamped.items():
                    # keep a newer brand-hit time an import merged in during this cycle
                    cur_h = (feed_stats.get(rid_s) or {}).get("h") or 0
                    if cur_h > (entry.get("h") or 0):
                        entry["h"] = cur_h
                feed_stats.update(stamped)
                feed.save_stats(feed_stats)
            STATE.feed_cursor = len(feed_stats)
        except Exception:
            pass

    # First-appearance tracking: the lag from a listing's createdAt to the first cycle that saw it
    # in ANY query. This is what separates "our polling is slow" from "Daangn's index is slow".
    record_sightings(keywords, merged, time.time())

    summary["keywords"] = len(keywords)
    throttled = summary.get("throttled_requests", 0)
    if summary["fetch_errors"] == len(jobs) and not throttled:
        STATE.failed_cycles += 1
        STATE.last_error = f"all {len(jobs)} search requests failed"
        STATE.last_error_at = db.iso()
    elif throttled and summary["fetch_errors"] + throttled == len(jobs):
        # Every request was refused by the rate limiter: pause, do not report a failure.
        summary["throttled"] = True
        STATE.failed_cycles = 0
        STATE.last_error = None
        STATE.throttled_until = br.until_iso()
        STATE.throttle_total += throttled
    else:
        STATE.failed_cycles = 0
        STATE.last_error = None
        STATE.throttled_until = br.until_iso()

    # The previous cycle's sends (SEND_ASYNC) must be finished before this cycle picks its
    # candidates: a listing still in flight is not in the seen set yet and would go out twice.
    if not _join_sender():
        summary["sender_busy"] = True
        _finish_cycle(started, summary)
        return summary
    now = datetime.now(timezone.utc)
    candidates: list[tuple[Any, dict[str, Any]]] = []
    # A keyword that has never alerted anything only matches listings created after it was added,
    # so a fresh container or a new keyword cannot backfill the existing index. This is the whole
    # cold-start guard: the old extra "first seen within COLD_START_MIN minutes of posting" cap
    # also lived here, and it silently dropped most of what a new keyword found (Daangn's index
    # lag plus the rotating query variants put the first sight 5-12 minutes after posting), which
    # is why 몽클레어/우영미 sent nothing for ~24 minutes on 2026-11-29 while active keywords sent.
    cold_cutoff: dict[int, datetime | None] = {}
    for kw in keywords:
        cutoff = None
        if config.COLD_WINDOW_ONLY and not kw["send_count"]:
            cutoff = _parse_dt_iso(kw["created_at"])
        cold_cutoff[kw["id"]] = cutoff

    for kw, res in results:
        if isinstance(res, Exception):
            continue
        if res:
            STATE.last_article_at = db.iso()
            if any(daangn.fresh(a, config.ALERT_MAX_AGE_MIN, now) for a in res):
                STATE.last_fresh_at = db.iso()
        for article in res:
            if not daangn.fresh(article, config.ALERT_MAX_AGE_MIN, now):
                continue
            kind = daangn.match_kind(kw["keyword"], article)
            if not kind:
                summary["off_keyword"] = summary.get("off_keyword", 0) + 1
                STATE.off_keyword = STATE.off_keyword + 1
                continue
            if kind != "exact":
                # Daangn's fuzzy search returned a listing written in another spelling of the
                # brand (몽클레어 for 몽클레르, BVLGARI for 불가리). Counted so the coverage
                # measurement can see the filter working, not just the sends.
                summary["matched_variant"] = summary.get("matched_variant", 0) + 1
                STATE.matched_variant = STATE.matched_variant + 1
            if db.is_seen(article["id"]):
                continue
            ok, _reason = daangn.matches(kw["exclude"], kw["regions"], kw["price_min"], kw["price_max"], article)
            if not ok:
                continue
            cutoff = cold_cutoff.get(kw["id"])
            if cutoff and article["created_dt"] < cutoff:
                # Posted before the customer added this keyword: history, not a new listing.
                summary["cold_backlog"] = summary.get("cold_backlog", 0) + 1
                STATE.cold_backlog = STATE.cold_backlog + 1
                continue
            # A bumped (끌올) listing whose original post is old is a repost, not a new listing.
            if config.REPOST_SKIP and daangn.is_repost(article, now, config.REPOST_MIN_AGE_MIN,
                                                       config.REPOST_BUMP_MIN_SEC):
                db.mark_seen(article["id"], kw["id"], kw["keyword"], article.get("created_at") or "")
                summary["reposts"] = summary.get("reposts", 0) + 1
                continue
            candidates.append((kw, article))

    # Newest first: when the window holds a backlog, the freshest post wins the send budget.
    candidates.sort(key=lambda c: c[1].get("created_dt") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    # One listing can match several keywords, and the same listing is returned by several of a
    # keyword's queries, so dedupe by article id BEFORE any budget is applied: otherwise three
    # copies of one listing use up a cold keyword's whole first-cycle allowance.
    seen_ids: set[str] = set()
    unique: list[tuple[Any, dict[str, Any]]] = []
    for kw, article in candidates:
        if article["id"] in seen_ids:
            continue
        seen_ids.add(article["id"])
        unique.append((kw, article))
    candidates = unique

    # A keyword that has never sent anything is capped to COLD_START_MAX_SENDS per cycle, newest
    # first, so the first poll after it is added alerts within one cycle but cannot post a wall of
    # cards. After the first send succeeds send_count > 0 and the cap does not apply again.
    if config.COLD_WINDOW_ONLY:
        cold_left = {kw["id"]: config.COLD_START_MAX_SENDS for kw in keywords if not kw["send_count"]}
        if cold_left:
            kept = []
            for kw, article in candidates:
                left = cold_left.get(kw["id"])
                if left is None:
                    kept.append((kw, article))
                elif left > 0:
                    cold_left[kw["id"]] = left - 1
                    kept.append((kw, article))
                else:
                    summary["cold_deferred"] = summary.get("cold_deferred", 0) + 1
                    STATE.cold_deferred = STATE.cold_deferred + 1
            candidates = kept

    # A backlog (more pending listings than one cycle's send budget) builds when the customer's
    # chat is unreachable, during a redeploy or a poll pause. Unseen listings are dropped forever
    # once they age past ALERT_MAX_AGE_MIN, so drain the backlog in one cycle, oldest first,
    # against the age window as it stood when the cycle began. A normal cycle keeps the
    # MAX_SENDS_PER_CYCLE budget and newest-first order.
    flushing = len(candidates) > config.MAX_SENDS_PER_CYCLE
    if flushing:
        candidates.sort(key=lambda c: c[1].get("created_dt")
                        or datetime.max.replace(tzinfo=timezone.utc))
        send_budget = max(config.MAX_SENDS_PER_CYCLE, config.BACKLOG_FLUSH_MAX_SENDS)
        flush_deadline = time.monotonic() + config.BACKLOG_FLUSH_MAX_SEC
        summary["flush"] = len(candidates)
    else:
        send_budget = config.MAX_SENDS_PER_CYCLE
        flush_deadline = None

    # Sends run in a pipeline when SEND_ASYNC is on: this batch goes out on the sender thread
    # while the next cycle's fetch phase runs. The next cycle joins it before choosing its own
    # candidates (above), so the seen set is always current and sends stay strictly serial.
    batch = (candidates[:send_budget], flushing, flush_deadline, now, via, summary)
    if config.SEND_ASYNC and candidates:
        summary["send_queued"] = min(len(candidates), send_budget)
        _sender = threading.Thread(target=_send_batch, args=batch, name="sender", daemon=True)
        _sender.start()
    else:
        _send_batch(*batch)

    _finish_cycle(started, summary)
    return summary


def _finish_cycle(started: float, summary: dict[str, Any]) -> None:
    summary["schema_errors"] = summary["schema_errors"] or 0
    STATE.schema_errors = summary["schema_errors"]
    STATE.fetch_errors = summary["fetch_errors"]
    STATE.last_cycle_at = db.iso()
    STATE.last_cycle_epoch = time.time()
    STATE.last_cycle_ms = int((time.time() - started) * 1000)
    evaluate_watchdog(summary)


def _join_sender(timeout: float | None = None) -> bool:
    """Wait for the previous cycle's sender thread. False when it is still running."""
    global _sender
    t = _sender
    if t is None:
        return True
    if timeout is None:
        timeout = config.BACKLOG_FLUSH_MAX_SEC + 120
    t.join(timeout)
    if t.is_alive():
        return False
    _sender = None
    return True


def _today() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


# --- watchdog ------------------------------------------------------------

def _ops_alert(text: str) -> None:
    """Optional direct line to Neoworks. The Artifacts upload is the primary channel."""
    token = os.environ.get("OPS_TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("OPS_TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text[:3500]}, timeout=10)
    except requests.RequestException:
        pass


def raise_incident(kind: str, detail: str) -> None:
    last = db.last_incident(kind)
    if last and not _iso_between(last["ts"], config.INCIDENT_REPEAT_MIN):
        return  # already reported for this window
    iid = db.add_incident(kind, detail)
    text = (f"[당근 알림 watchdog] {kind}\n"
            f"customer={config.CUSTOMER_ID} app={config.APP_VERSION} host={STATE.bot_username or '-'}\n"
            f"{detail}\n"
            f"keywords={STATE.keywords_polled} cycles={STATE.cycles} "
            f"last_cycle={STATE.last_cycle_at} last_fresh={STATE.last_fresh_at} "
            f"last_alert={STATE.last_alert_at} errors={STATE.fetch_errors}/{STATE.schema_errors}")
    artifacts.report("daangn-alert-watchdog", text)
    _ops_alert(text.replace("[당근 알림 watchdog]", "[당근 알림 봇 점검 필요]"))
    db.mark_incident_reported(iid)


def cycle_age_seconds() -> float | None:
    """Seconds since the last completed cycle (or since boot, before the first one)."""
    base = STATE.last_cycle_epoch if STATE.last_cycle_epoch is not None else STATE.started_epoch
    return time.time() - base


def monitor_stalls() -> None:
    """Independent stall watchdog.

    The cycle watchdog can only judge a cycle that finishes. On 2026-11-29 every cycle crashed
    before the end and nothing fired for 65 minutes, so this thread watches the clock instead:
    no completed cycle for STALL_CYCLE_SEC raises an incident even if the poller thread is dead,
    blocked on a socket, or looping on an exception.
    """
    while not _stop.wait(20):
        try:
            check_stall()
        except Exception:
            pass


def check_stall() -> bool:
    """Raise a loop_stalled incident when no cycle has completed for STALL_CYCLE_SEC."""
    age = cycle_age_seconds()
    if age is None or age <= config.STALL_CYCLE_SEC:
        return False
    raise_incident(
        "loop_stalled",
        f"no cycle completed for {int(age)}s (limit {config.STALL_CYCLE_SEC}s); "
        f"last_error={STATE.last_error} failed_cycles={STATE.failed_cycles} "
        f"cycles={STATE.cycles} last_cycle={STATE.last_cycle_at}")
    return True


def evaluate_watchdog(summary: dict[str, Any]) -> None:
    # A deliberate throttle pause is expected behaviour: no incident while the breaker is open
    # (stale-data incidents would otherwise fire on every long pause).
    if throttle.breaker().is_open():
        return

    if STATE.failed_cycles >= config.FAILED_CYCLES:
        raise_incident("all_requests_failing",
                       f"{STATE.failed_cycles} consecutive cycles failed. last error: {STATE.last_error}")

    if summary.get("schema_errors"):
        raise_incident("schema_error",
                       f"{summary['schema_errors']} keyword responses did not look like the search payload; "
                       f"last error: {STATE.last_error or 'see logs'}. The site probably changed.")

    if _send_fail_streak >= 5:
        raise_incident("telegram_failing",
                       f"{_send_fail_streak} consecutive Telegram sends failed. last error: {STATE.telegram_error}")

    # Every request succeeded but returned nothing at all.
    if (STATE.keywords_polled and not summary["fetch_errors"] and STATE.last_article_at
            and _iso_between(STATE.last_article_at, config.EMPTY_MINUTES)):
        raise_incident("empty_results",
                       f"no articles returned by any keyword for more than {config.EMPTY_MINUTES} minutes")

    # Requests work, articles flow, but nothing fresh: the feed or our window is broken.
    if (STATE.keywords_polled and STATE.last_fresh_at
            and _iso_between(STATE.last_fresh_at, config.STALL_MINUTES)):
        raise_incident("no_fresh_articles",
                       f"no listing newer than {config.ALERT_MAX_AGE_MIN} min seen across "
                       f"{STATE.keywords_polled} keywords for over {config.STALL_MINUTES} minutes")


# --- loop ----------------------------------------------------------------

def summary_text() -> str:
    return artifacts.diagnostics() + "\n" + (
        f"cycles={STATE.cycles} keywords={STATE.keywords_polled} alerts_total={STATE.alerts_total} "
        f"last_cycle={STATE.last_cycle_at} ({STATE.last_cycle_ms} ms) "
        f"last_fresh={STATE.last_fresh_at} last_alert={STATE.last_alert_at} "
        f"fetch_errors={STATE.fetch_errors} schema_errors={STATE.schema_errors} "
        f"telegram_ok={STATE.telegram_ok} telegram_error={STATE.telegram_error} "
        f"failed_cycles={STATE.failed_cycles} global_on={db.kv_get('global_on', '1')} "
        f"throttled_until={STATE.throttled_until} throttle_total={STATE.throttle_total} "
        f"rate={throttle.limiter().rate:.2f} proxies={daangn.proxy_count()} "
        f"proxy_stats={daangn.proxy_stats()} "
        f"off_keyword={STATE.off_keyword} matched_variant={STATE.matched_variant} "
        f"cold_backlog={STATE.cold_backlog} cold_deferred={STATE.cold_deferred}"
    )


def run_forever() -> None:
    last_prune = 0.0
    last_summary = 0.0
    # First cycle right away, then on the interval.
    while not _stop.is_set():
        STATE.cycle_started_epoch = time.time()
        try:
            run_cycle()
        except Exception as exc:  # never let the loop die
            STATE.last_error = f"cycle crashed: {exc.__class__.__name__}: {exc}"
            STATE.last_error_at = db.iso()
            # A crash before the request stage never touches failed_cycles, so count it here:
            # on 2026-11-29 a shadowed name crashed every cycle for 65 minutes while /healthz
            # kept answering ok and no incident was raised.
            STATE.failed_cycles += 1
            if STATE.failed_cycles >= config.FAILED_CYCLES:
                try:
                    raise_incident("cycle_crash",
                                   f"{STATE.failed_cycles} consecutive cycles crashed. last: {STATE.last_error}")
                except Exception:
                    pass
        now = time.time()
        if now - last_prune > 3600:
            try:
                db.prune_seen()
                # Sightings also grow with the region sweep (one row per brand-matching listing,
                # capped at 7 days like the seen set).
                db.prune_sightings()
            except Exception:
                pass
            last_prune = now
        if now - last_summary > config.SUMMARY_MINUTES * 60:
            try:
                artifacts.report("daangn-alert-log", summary_text())
                state.save()
                state.upload()
            except Exception:
                pass
            last_summary = now
        # Return freed heap to the OS now that the fetch pool is idle, so RSS sits at the live
        # working set instead of the high-water mark of the largest batch ever held.
        release_memory()
        delay = config.POLL_INTERVAL + random.uniform(-3, 4)
        _stop.wait(max(5, delay))


def start_background() -> None:
    artifacts.start()
    warn = config.feed_revisit_warning()
    if warn:
        # A revisit ceiling past the alert cap silently drops cold-동 listings; say it loudly at
        # boot (and /healthz exposes it) instead of letting it hide.
        print(f"config warning: {warn}", flush=True)
    try:
        me = telegram.get_me()
        STATE.bot_username = me.get("username")
        STATE.telegram_ok = True
        telegram.set_commands()
    except Exception as exc:
        STATE.telegram_ok = False
        STATE.telegram_error = f"getMe: {exc}"
    artifacts.report("daangn-alert-log", "boot\n" + summary_text()
                     + (f"\nconfig_warning: {warn}" if warn else ""))
    threading.Thread(target=monitor_stalls, name="stall-monitor", daemon=True).start()
    threading.Thread(target=run_forever, name="poller", daemon=True).start()


def stop() -> None:
    _stop.set()
