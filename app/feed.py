"""Recency discovery: Daangn's per-시군구 buy-sell feed.

Why this exists (measured 2026-11-29, task cfdce8c2)
----------------------------------------------------
The keyword search (`/kr/search/buy-sell/?q=...&_data=routes/_buy-sell-shell`) is
relevance-ranked and ignores every paging/sort parameter: `page`, `pageNo`, `offset`,
`cursor`, `after`, `lastCreatedAt`, `sort`, `sortBy`, `order`, `orderBy`, `limit`, `size`
all return the identical ~270-285 id set; `category_id` is echoed in `currentFilters` but
does not change the set. So a brand-new listing that Daangn ranks low is invisible, and
28 of the customer's 30 reported listings never appeared in ANY keyword query.

The region feed (`/kr/buy-sell/`, region chosen by the `search_region` cookie, which is a
plain base64 JSON of `{"regionId","regionName","countryCode"}`) is ordered by bump/creation
time: its first items are seconds old, and one request returns ~270 listings for the whole
시군구. Sweeping one representative 동 per 시군구 therefore gives a nationwide, near-live
listing stream, which the 1.8.0 keyword matcher then filters per customer keyword.

Measured on the region feed (2026-11-29 ~14:0xZ):
  * any 동 in a 구 returns the same 구-wide set (강북구: 삼양동 and 송천동 identical items),
  * items created seconds ago are present (10 items < 10 min old in 강북구/서초구),
  * 7 of 10 fresh (<15 min) listings found by brand search appeared in their own 구 feed.
"""
import base64
import json
import re
import threading
from typing import Any

from . import config, daangn

_regions: list[dict[str, Any]] | None = None
_regions_lock = threading.Lock()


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


def pick_regions(cursor: int, count: int) -> tuple[list[dict[str, Any]], int]:
    """A rotating slice of the region list starting at `cursor`; returns (slice, next_cursor)."""
    regions = load_regions()
    if not regions or count <= 0:
        return [], cursor
    n = len(regions)
    cursor %= n
    take = min(count, n)
    out = [regions[(cursor + i) % n] for i in range(take)]
    return out, (cursor + take) % n
