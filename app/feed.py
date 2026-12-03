"""Recency discovery: Daangn's per-시군구 buy-sell feed.

Why this exists (measured 2026-11-29, task cfdce8c2)
----------------------------------------------------
The keyword search (`/kr/search/buy-sell/?q=...&_data=routes/_buy-sell-shell`) is
relevance-ranked and ignores every paging/sort parameter: `page`, `pageNo`, `offset`,
`cursor`, `after`, `lastCreatedAt`, `sort`, `sortBy`, `order`, `orderBy`, `limit`, `size`
all return the identical ~270-285 id set; `category_id` is echoed in `currentFilters` but
does not change the set. So a brand-new listing that Daangn ranks low is invisible, and
28 of the customer's 30 reported listings never appeared in ANY keyword query.

The region feed (`/kr/search/buy-sell/`, region chosen by the `search_region` cookie, which is
a plain base64 JSON of `{"regionId","regionName","countryCode"}`) is ordered by bump/creation
time: its first items are seconds old, and one request returns the newest ~270 listings of ONE
동 (neighborhood). Sweeping the 동 that carry the customer's brands therefore gives a near-live
listing stream, which the 1.8.0 keyword matcher then filters per keyword.

Measured on the region feed (2026-11-29 ~14:0x-14:3xZ):
  * the feed is per 동, not per 구: sibling 동 of one 구 share ~0 of their ~270 items
    (마포구 상암동/서교동 0, 강남구 역삼동/청담동 1, 수성구 범어동/신매동 6), while two
    administrative splits of one neighborhood share 95% (역삼동/역삼1동 220/266). A 구 id or a
    시 id passed as regionId is not expanded: it resolves to one 동's feed (강남구 381 == 역삼동).
  * every listing created during a 7-minute gap in 8 sampled 동 appeared in the next snapshot
    (23/23), and the newest item of a feed is typically 30-600 s old.
  * the page is not paged and carries no useful sort parameter; 270 items is the whole window,
    which in a busy 동 spans ~1.5-2 h, i.e. far more than one sweep interval.

There are 5,119 depth-3 region rows nationally (3,857 동 + 1,262 읍/면). At the measured ~2 req/s
ceiling one request per 동 is a 45-minute full sweep, and a listing first seen later than
ALERT_MAX_AGE_MIN (30 min) can never be alerted. So the sweep is a yield-adaptive queue instead
of a fixed rotation: every region is swept once (first pass), then a region whose feed carries
brand hits is revisited every few minutes while a region that never does is revisited every two
hours. That maximises the share of listings that reach an alert inside the 30-minute window at
a fixed request budget; the honest worst case for a cold 동 is FEED_REVISIT_MAX_SEC.
"""
import base64
import json
import re
import threading
from typing import Any

from . import config, daangn

_regions: list[dict[str, Any]] | None = None
_regions_lock = threading.Lock()
# Serialises every read-modify-write of the `feed_stats` kv row (the poller's end-of-sweep stamp
# and a state import), so an import that lands mid-cycle is not overwritten by the cycle's copy.
STATS_LOCK = threading.Lock()
# Queue shape at the last pick_due (for /healthz): regions on the dormant tier, warm regions
# (brand hit within FEED_WARM_SEC), and regions past the alert cap since their last sweep.
QUEUE: dict[str, int] = {}


def load_stats() -> dict[str, Any]:
    """The persisted sweep queue {region_id: {"t", "y", "f"}}; {} when missing or unreadable."""
    from . import db
    try:
        stats = json.loads(db.kv_get("feed_stats", "") or "{}")
    except (ValueError, TypeError):
        return {}
    return stats if isinstance(stats, dict) else {}


def save_stats(stats: dict[str, Any]) -> None:
    from . import db
    db.kv_set("feed_stats", json.dumps(stats, separators=(",", ":")))


def merge_stats(incoming: Any) -> int:
    """Merge a snapshot's sweep queue into the live one, keeping the newer sweep per region.

    Without this every redeploy started the sweep from scratch: on 2026-11-30 the 6,545-region
    first pass took ~32 min at ~3.4 regions/s, so the regions swept first waited past the
    1,800 s alert cap (771 active regions over 1,560 s at 07:27Z) until the pass ended.
    Returns how many region entries were taken from the snapshot.
    """
    if isinstance(incoming, str):
        try:
            incoming = json.loads(incoming)
        except ValueError:
            return 0
    if not isinstance(incoming, dict):
        return 0
    taken = 0
    with STATS_LOCK:
        cur = load_stats()
        changed = False
        for rid, entry in incoming.items():
            if not isinstance(entry, dict):
                continue
            try:
                t = float(entry.get("t") or 0)
                h = float(entry.get("h") or 0)
            except (TypeError, ValueError):
                continue
            have = cur.get(str(rid))
            have_t = float(have.get("t") or 0) if isinstance(have, dict) else 0.0
            have_h = float(have.get("h") or 0) if isinstance(have, dict) else 0.0
            if t > 0 and t > have_t:
                new = dict(entry)
                if have_h > h:
                    new["h"] = int(have_h)
                cur[str(rid)] = new
                taken += 1
                changed = True
            elif h > have_h and isinstance(have, dict):
                # The last brand-hit time is kept as the max of both sides, even when the live
                # sweep is newer: it is what keeps a warm region off the dormant tier (1.9.5).
                have["h"] = int(h)
                taken += 1
                changed = True
        if changed:
            save_stats(cur)
    return taken


def region_cookie(region_id: Any, region_name: str) -> str:
    """The value of Daangn's `search_region` cookie (base64 of a small JSON object)."""
    raw = json.dumps({"regionId": str(region_id), "regionName": region_name, "countryCode": "kr"},
                     ensure_ascii=False, separators=(",", ":"))
    return base64.b64encode(raw.encode()).decode()


def load_regions() -> list[dict[str, Any]]:
    """One representative 동 per 시군구 (built once from Daangn's own region API, committed).

    Missing or unreadable file disables the feed instead of breaking the poller.
    """
    global _regions
    with _regions_lock:
        if _regions is not None:
            return _regions
        try:
            data = json.loads(open(config.FEED_REGION_FILE, encoding="utf-8").read())
            _regions = [r for r in data if r.get("id") and r.get("name")]
        except Exception:
            _regions = []
        return _regions


def _array_after(text: str, key: str = "buySellArticles") -> list[Any]:
    """Slice out the JSON array of `key` and parse it.

    Fast path: the key after `buySellArticles` is always `productAds`, so the array ends at
    `],"productAds"`. Fallback: a string-aware bracket scan (a title may contain "]").
    """
    m = re.search(r'"%s"\s*:\s*\[' % re.escape(key), text)
    if not m:
        raise daangn.SchemaError(f"{key} missing (page shape changed)")
    start = m.end() - 1
    end = text.find('],"productAds"', start)
    if end >= 0:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            pass
    depth = 0
    in_str = False
    esc = False
    for k in range(start, len(text)):
        c = text[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:k + 1])
    raise daangn.SchemaError(f"{marker} array is not closed")


def parse_feed_html(text: str) -> list[dict[str, Any]]:
    """The listing array out of a /kr/buy-sell/ page (Remix SSR payload)."""
    arts = _array_after(text)
    return daangn.normalize_articles(arts)


def fetch_region(region: dict[str, Any], timeout: int | None = None) -> list[dict[str, Any]]:
    """One region feed request: ~270 listings of that 시군구, newest first."""
    text = daangn.fetch_text(
        config.FEED_URL,
        cookies={"search_region": region_cookie(region["id"], region["name"])},
        timeout=timeout,
    )
    return parse_feed_html(text)


def is_warm(last_hit: Any, now_ts: float | None) -> bool:
    """True when the region's feed produced a brand hit within FEED_WARM_SEC (1.9.5)."""
    if not config.FEED_WARM_SEC or not last_hit or now_ts is None:
        return False
    try:
        return now_ts - float(last_hit) <= config.FEED_WARM_SEC
    except (TypeError, ValueError):
        return False


def revisit_sec(hits: int, fresh: int | None = None, warm: bool = False) -> int:
    """How long until a region whose last feed carried `hits` brand listings is swept again.

    Every tier is clamped to config.feed_revisit_ceiling() (the alert cap minus a safety
    margin): a region swept at or past the cap can be holding a listing that was posted after
    its previous sweep and is now too old to alert, so the cold ceiling in particular must stay
    inside ALERT_MAX_AGE_MIN. Hot regions are unaffected (180 s is far below the ceiling).
    """
    if hits >= 8:
        tier = config.FEED_REVISIT_MIN_SEC
    elif hits >= 3:
        tier = max(config.FEED_REVISIT_MIN_SEC * 2, 360)
    elif hits >= 1:
        tier = 1200
    else:
        tier = config.FEED_REVISIT_MAX_SEC
        # Dormant tier (1.9.4): a 동 whose last feed carried no listing at all newer than the
        # alert cap (fresh == 0, typically a rural 면 whose newest post is hours old) is the one
        # place where a longer interval costs almost nothing, and it is what lets the complete
        # 6,545-region list fit the rate budget. Deliberately NOT clamped to the ceiling; a
        # listing found there past the cap is recorded as a late sighting (LATE_SIGHT_MAX_MIN).
        # A warm region (brand hit within FEED_WARM_SEC) never goes dormant: at night the fresh
        # count of every region drops, and Gangnam was swept at the dormant round-robin pace,
        # past the alert cap (2026-12-03).
        if (not warm and fresh is not None and fresh <= config.FEED_DORMANT_FRESH_MAX
                and config.FEED_DORMANT_REVISIT_SEC > config.feed_revisit_ceiling()):
            return config.FEED_DORMANT_REVISIT_SEC
    return min(tier, config.feed_revisit_ceiling())


def pick_due(stats: dict[str, dict], count: int, now_ts: float) -> list[dict[str, Any]]:
    """The `count` regions to sweep now, most-due first.

    `stats` is {region_id: {"t": last_swept_epoch, "y": brand hits in that feed, "f": fresh
    listings in it, "h": epoch of the last sweep with a brand hit}}. A region that
    was never swept is due immediately, so the first pass covers the whole country in list order;
    after that each region is due `revisit_sec(y)` after its last sweep, and the queue is sorted
    by due time. When nothing is due yet the soonest-due regions are swept anyway, so the sweep
    never idles.
    """
    regions = load_regions()
    if not regions or count <= 0:
        return []
    order: list[tuple[float, dict[str, Any]]] = []
    dormant = warm = late = 0
    for r in regions:
        st = stats.get(str(r["id"]))
        if not st:
            order.append((0.0, r))
        else:
            f = st.get("f")
            t = float(st.get("t") or 0)
            w = is_warm(st.get("h"), now_ts)
            rs = revisit_sec(int(st.get("y") or 0), None if f is None else int(f), w)
            warm += w
            dormant += rs > config.feed_revisit_ceiling()
            late += now_ts - t > config.ALERT_MAX_AGE_SEC
            order.append((t + rs, r))
    QUEUE.update(dormant=dormant, warm=warm, overCap=late)
    order.sort(key=lambda x: x[0])
    due = [r for due_at, r in order if due_at <= now_ts]
    return (due or [r for _, r in order])[:count]
