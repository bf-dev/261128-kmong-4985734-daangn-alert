"""당근마켓 search loader.

The public search page is a Remix app: the listing data comes from the same URL with
?_data=routes/_buy-sell-shell, which answers JSON (text/remix-deferred) with no login
and nationwide coverage (the `in=` region param is ignored by the server). Verified
2026-11-28 from our server: ~220-285 articles per query, fields id/href/title/content/
price/status/createdAt/region.name/thumbnail.

Results are ranked and rotated between polls, not newest-first, so the poller alerts
only on ids it has never alerted before AND whose createdAt is recent.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from . import config

_SESSION: requests.Session | None = None


class LoaderError(Exception):
    """Network/HTTP failure; retry next cycle."""


class SchemaError(LoaderError):
    """The response stopped looking like the search payload (site change)."""


def session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        s = requests.Session()
        s.headers.update({
            "User-Agent": config.USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        })
        _SESSION = s
    return _SESSION


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        v = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def article_key(article: dict[str, Any]) -> str:
    """Stable id: the href path without query, e.g. /kr/buy-sell/<slug>/."""
    raw = str(article.get("id") or article.get("href") or "").strip()
    return re.sub(r"[?#].*$", "", raw)


def absolute_url(article: dict[str, Any]) -> str:
    href = article_key(article)
    if not href:
        return config.DAANGN_ORIGIN
    if href.startswith("http"):
        return href
    return config.DAANGN_ORIGIN.rstrip("/") + "/" + href.lstrip("/")


def parse_price(value: Any) -> int | None:
    if value is None:
        return None
    s = re.sub(r"[^0-9]", "", str(value))
    return int(s) if s else None


def fetch_articles(keyword: str, timeout: int | None = None) -> list[dict[str, Any]]:
    """One search request. Raises LoaderError/SchemaError."""
    url = config.SEARCH_URL
    params = {"q": keyword, "_data": config.SEARCH_DATA_ROUTE}
    try:
        r = session().get(url, params=params, timeout=timeout or config.FETCH_TIMEOUT)
    except requests.RequestException as exc:
        raise LoaderError(f"request failed: {exc.__class__.__name__}") from exc
    if r.status_code == 429:
        raise LoaderError("HTTP 429 rate limited")
    if r.status_code in (403, 401):
        raise LoaderError(f"HTTP {r.status_code} blocked")
    if r.status_code != 200:
        raise LoaderError(f"HTTP {r.status_code}")
    # The response is text/remix-deferred with no charset, so requests would decode it as
    # latin-1 and mangle every Korean title. Always decode UTF-8 ourselves.
    text = r.content.decode("utf-8", errors="replace")
    if not text.strip():
        raise LoaderError("empty response body")
    try:
        payload = json.loads(text)
    except ValueError as exc:
        # A login page or a bot wall in HTML form is a site/structure change.
        raise SchemaError(f"response is not JSON (starts with {text[:60]!r})") from exc
    if not isinstance(payload, dict) or "buySellArticles" not in payload:
        keys = list(payload.keys())[:8] if isinstance(payload, dict) else type(payload).__name__
        raise SchemaError(f"buySellArticles missing (keys={keys})")
    arts = payload.get("buySellArticles")
    if not isinstance(arts, list):
        raise SchemaError(f"buySellArticles is {type(arts).__name__}, not a list")
    out: list[dict[str, Any]] = []
    for a in arts:
        if not isinstance(a, dict):
            continue
        key = article_key(a)
        if not key:
            continue
        out.append({
            "id": key,
            "url": absolute_url(a),
            "title": str(a.get("title") or "").strip(),
            "content": str(a.get("content") or ""),
            "price": parse_price(a.get("price")),
            "status": str(a.get("status") or ""),
            "created_at": a.get("createdAt"),
            "created_dt": parse_dt(a.get("createdAt")),
            "region": str((a.get("region") or {}).get("name") or "").strip(),
            "thumbnail": str(a.get("thumbnail") or "").strip(),
            # 끌올 (bump): the seller pushed an existing post back up. createdAt stays the
            # original, so a bumped listing looks old at first sight.
            "boosted_at": a.get("boostedAt"),
        })
    return out


# --- filters -------------------------------------------------------------

def _split(value: str | None) -> list[str]:
    if not value:
        return []
    parts = re.split(r"[,，\s]+", value)
    return [p.strip().lower() for p in parts if p.strip()]


def matches(exclude: str, regions: str, price_min: int | None, price_max: int | None,
            article: dict[str, Any]) -> tuple[bool, str]:
    """Per-keyword filters. Returns (ok, reason-if-not)."""
    words = _split(exclude)
    if words:
        haystack = (article["title"] + " " + article["content"]).lower()
        for w in words:
            if w in haystack:
                return False, f"제외어:{w}"
    want_regions = _split(regions)
    if want_regions:
        region = (article["region"] or "").lower()
        if not any(w in region for w in want_regions):
            return False, "지역"
    price = article.get("price")
    if price_min is not None and (price is None or price < price_min):
        return False, "가격min"
    if price_max is not None and (price is None or price > price_max):
        return False, "가격max"
    return True, ""


def fresh(article: dict[str, Any], max_age_min: int, now: datetime | None = None) -> bool:
    created = article.get("created_dt")
    if not created:
        return False
    now = now or datetime.now(timezone.utc)
    age = now - created
    # A slightly future timestamp (clock skew on their side) still counts as fresh.
    return age <= timedelta(minutes=max_age_min) and age >= -timedelta(minutes=10)

# Daangn's search is fuzzy: a query for 샤넬 also returns watches and wallets whose text never
# mentions it (measured 2026-11-28: a 태그호이어 watch and a 로우로우 wallet were alerted under
# 샤넬/로에베). Every alert must actually mention the keyword, so the text is checked here.
ALIASES = {
    "고야드": ["goyard"], "보테가": ["bottega"], "발렌시아가": ["balenciaga"],
    "몽클레르": ["moncler"], "프라다": ["prada"], "다미아니": ["damiani"],
    "샤넬": ["chanel"], "루이비통": ["louis vuitton", "louisvuitton"],
    "에르메스": ["hermes", "hermès"], "디올": ["dior"], "구찌": ["gucci"],
    "셀린느": ["celine", "céline"], "로에베": ["loewe"], "마르니": ["marni"],
    "생로랑": ["saint laurent", "ysl"], "펜디": ["fendi"], "버버리": ["burberry"],
    "발렌시아": ["balenciaga"],
}


def is_repost(article: dict[str, Any], now: datetime, min_age_min: int) -> bool:
    """A bumped (끌올) listing whose original createdAt is older than min_age_min.

    The customer wants new posts, so a repost of something posted 20 minutes ago is not an
    alert; it is marked seen and dropped. A bump within the first few minutes still alerts.
    """
    if not article.get("boosted_at"):
        return False
    created = article.get("created_dt")
    if not created:
        return False
    return (now - created) > timedelta(minutes=min_age_min)


def keyword_hit(keyword: str, article: dict[str, Any]) -> bool:
    """True when the listing's own text mentions the keyword (or its latin name)."""
    text = ((article.get("title") or "") + " " + (article.get("content") or "")).casefold()
    if not text.strip():
        return True                      # nothing to judge by; keep it
    terms = [keyword.casefold()] + [a.casefold() for a in ALIASES.get(keyword, [])]
    return any(t and t in text for t in terms)

