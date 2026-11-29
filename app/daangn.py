"""당근마켓 search loader.

The public search page is a Remix app: the listing data comes from the same URL with
?_data=routes/_buy-sell-shell, which answers JSON (text/remix-deferred) with no login
and nationwide coverage (the `in=` region param is ignored by the server). Verified
2026-11-28 from our server: ~220-285 articles per query, fields id/href/title/content/
price/status/createdAt/region.name/thumbnail.

Results are ranked and rotated between polls, not newest-first, so the poller alerts
only on ids it has never alerted before AND whose createdAt is recent.
"""
import itertools
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from . import config, throttle

# One requests.Session per (thread, egress). Connection reuse matters a lot: a cold SOCKS +
# TLS handshake costs ~5-6 s, while a warm keep-alive request through the same proxy is
# ~2.4-4.8 s (measured 2026-11-29).
_sessions: dict[tuple[int, int], requests.Session] = {}
_sessions_lock = threading.Lock()
# Round-robin egress selection, so consecutive requests spread over the configured proxies.
_rr = itertools.count()
_stats_lock = threading.Lock()
PROXY_STATS: dict[str, dict[str, int]] = {}
# A single egress that Daangn refuses is taken out of the rotation for a cooldown instead of
# tripping the global breaker, so one bad proxy does not pause a healthy spread.
_quarantine: dict[str, float] = {}
_sleep = time.sleep


class LoaderError(Exception):
    """Network/HTTP failure; retry next cycle."""


class SchemaError(LoaderError):
    """The response stopped looking like the search payload (site change)."""


class ThrottledError(LoaderError):
    """Daangn refused the request (429/403) after the bounded retries.

    The circuit breaker pauses polling; this is not a site change and must never be
    reported as `all requests failed`.
    """


def _new_session(proxy: str | None) -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": config.USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    })
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    return s


def _session_for(key: tuple[int, int], proxy: str | None) -> requests.Session:
    with _sessions_lock:
        s = _sessions.get(key)
        if s is None:
            s = _new_session(proxy)
            _sessions[key] = s
        return s


def proxy_count() -> int:
    return len(config.PROXIES)


def _label_for(idx: int) -> str:
    return "direct" if config.PROXIES[idx] == "direct" else f"p{idx + 1}"


def _sync_rate() -> None:
    """Keep the rate in step with the usable egresses of a spread.

    A blocked endpoint leaves the rest sharing the same budget; without this the remaining
    egresses would be driven at the full multi-endpoint rate and throttle in turn.
    """
    total = proxy_count()
    if total <= 1:
        return
    lim = throttle.limiter()
    lim.set_rate(lim.base_rate * max(1, healthy_egress_count()) / total)


def quarantine(label: str, seconds: float | None = None) -> None:
    from . import config
    with _stats_lock:
        _quarantine[label] = time.time() + (seconds if seconds is not None else config.EGRESS_COOLDOWN_SEC)
    _sync_rate()


def quarantined() -> dict[str, int]:
    """label -> seconds left in cooldown (only the live ones)."""
    now = time.time()
    with _stats_lock:
        live = {k: int(v - now) for k, v in _quarantine.items() if v > now}
        for k in [k for k, v in _quarantine.items() if v <= now]:
            _quarantine.pop(k, None)
    return live


def healthy_egress_count() -> int:
    live = set(quarantined())
    n = proxy_count()
    if not n:
        return 0 if "direct" in live else 1
    return sum(1 for i in range(n) if _label_for(i) not in live)


def session_for_request() -> tuple[requests.Session, str]:
    """Pick the next egress (round-robin over the healthy ones) and this thread's session.

    Returns (session, label); label is "direct" or "p1".."pN" (never the URL: health and
    logs must not carry proxy credentials).
    """
    proxies = config.PROXIES
    if not proxies:
        return _session_for((threading.get_ident(), 0), None), "direct"
    live = set(quarantined())
    avail = [i for i in range(len(proxies)) if _label_for(i) not in live]
    if not avail:                      # everything cooling down: let the breaker decide
        avail = list(range(len(proxies)))
    idx = avail[next(_rr) % len(avail)]
    entry = proxies[idx]
    if entry == "direct":
        # The "direct" marker puts this host's own egress into the rotation next to the
        # proxies, so a spread can use every egress that is proven clean at its own rate.
        return _session_for((threading.get_ident(), idx + 1), None), "direct"
    return _session_for((threading.get_ident(), idx + 1), entry), _label_for(idx)


def _bump(label: str, field: str) -> None:
    with _stats_lock:
        row = PROXY_STATS.setdefault(label, {"ok": 0, "throttled": 0, "errors": 0})
        row[field] = row.get(field, 0) + 1


def proxy_stats() -> dict[str, dict[str, int]]:
    with _stats_lock:
        return {k: dict(v) for k, v in sorted(PROXY_STATS.items())}


def session() -> requests.Session:
    """A direct session on this thread (no proxy); used by ad-hoc CLI probes."""
    return _session_for((threading.get_ident(), 0), None)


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


def fetch_text(url: str, params: dict[str, Any] | None = None,
               cookies: dict[str, str] | None = None,
               timeout: int | None = None) -> str:
    """One rate-limited GET, bounded retries on 429/403, returns the body decoded as UTF-8.

    Shared by the keyword search (app/feed.py also uses it for the region feed) so every
    Daangn request goes through the same token bucket, egress rotation and circuit breaker.
    Raises LoaderError / SchemaError, or ThrottledError when Daangn keeps refusing or the
    circuit breaker is open.
    """
    br = throttle.breaker()
    lim = throttle.limiter()
    attempts = max(1, config.HTTP_MAX_ATTEMPTS)
    last_status: int | None = None
    r: requests.Response | None = None
    for attempt in range(attempts):
        if br.is_open():
            raise ThrottledError(f"circuit open until {br.until_iso()}")
        lim.acquire()
        sess, label = session_for_request()
        try:
            r = sess.get(url, params=params, cookies=cookies,
                         timeout=timeout or config.FETCH_TIMEOUT)
        except requests.RequestException as exc:
            _bump(label, "errors")
            raise LoaderError(f"request failed: {exc.__class__.__name__}") from exc
        finally:
            # The region feed sends a per-request search_region cookie and the server answers
            # with Set-Cookie for it. requests merges both into this session's jar, which would
            # then carry one 동's region into every later keyword search on the same thread.
            # Drop it so a feed request cannot change what a search request sees.
            if cookies:
                for c in list(sess.cookies):
                    if c.name in cookies:
                        try:
                            sess.cookies.clear(c.domain, c.path, c.name)
                        except KeyError:
                            pass
        if r.status_code in (429, 403):
            _bump(label, "throttled")
            # With more than one egress, a single refused endpoint must not drag the global
            # rate down (that starved the healthy egresses on 2026-11-29): quarantine it and
            # keep the rate. With one egress, the rate cut is the right response.
            if proxy_count() > 1:
                lim.note_throttle()
            else:
                lim.on_throttle()
            last_status = r.status_code
            if attempt + 1 >= attempts:
                # This egress is refused: take it out of the rotation. Only when no healthy
                # egress is left does it count against the global breaker.
                quarantine(label)
                if healthy_egress_count() == 0:
                    br.record_throttle()
                else:
                    br.record_success()
                raise ThrottledError(f"HTTP {r.status_code} after {attempts} attempts on {label}")
            delay = throttle.backoff_delay(
                attempt, throttle.parse_retry_after(r.headers.get("Retry-After")))
            _sleep(delay)
            continue
        if r.status_code == 401:
            _bump(label, "errors")
            raise LoaderError("HTTP 401 blocked")
        if r.status_code >= 500:
            _bump(label, "errors")
            last_status = r.status_code
            if attempt + 1 >= attempts:
                raise LoaderError(f"HTTP {r.status_code}")
            _sleep(throttle.backoff_delay(attempt))
            continue
        if r.status_code != 200:
            _bump(label, "errors")
            raise LoaderError(f"HTTP {r.status_code}")
        lim.on_success()
        br.record_success()
        _bump(label, "ok")
        with _stats_lock:
            _quarantine.pop(label, None)   # a success proves the egress recovered
        _sync_rate()
        break
    else:  # pragma: no cover - the loop always returns or raises
        raise LoaderError(f"HTTP {last_status}")
    if r is None:  # pragma: no cover
        raise LoaderError(f"HTTP {last_status}")
    # The response is text/remix-deferred (search) or text/html (region feed) with no charset,
    # so requests would decode it as latin-1 and mangle every Korean title. Always decode
    # UTF-8 ourselves.
    text = r.content.decode("utf-8", errors="replace")
    if not text.strip():
        raise LoaderError("empty response body")
    return text


def normalize_articles(arts: Any) -> list[dict[str, Any]]:
    """Map Daangn's raw article dicts (search JSON or feed HTML payload) to our shape."""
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


def fetch_articles(keyword: str, timeout: int | None = None) -> list[dict[str, Any]]:
    """One keyword search request (JSON), rate-limited through fetch_text."""
    text = fetch_text(config.SEARCH_URL,
                      params={"q": keyword, "_data": config.SEARCH_DATA_ROUTE},
                      timeout=timeout)
    try:
        payload = json.loads(text)
    except ValueError as exc:
        # A login page or a bot wall in HTML form is a site/structure change.
        raise SchemaError(f"response is not JSON (starts with {text[:60]!r})") from exc
    if not isinstance(payload, dict) or "buySellArticles" not in payload:
        keys = list(payload.keys())[:8] if isinstance(payload, dict) else type(payload).__name__
        raise SchemaError(f"buySellArticles missing (keys={keys})")
    return normalize_articles(payload.get("buySellArticles"))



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
#
# The check is not a plain substring test any more: a brand written in the other common Hangul
# spelling (몽클레르 / 몽클레어) or with different spacing (스톤 아일랜드 / 스톤아일랜드) used to be
# counted as "not this keyword" and dropped. On 2026-11-29 an audit of one boot window found
# 201 of 280 몽클레르 results written 몽클레어, and every one of them was discarded (13% of the
# brand-new listings that matched an active keyword never alerted). So:
#   1. the text and the term are folded (casefold + all separators removed), which fixes spacing,
#      dots ("몽.클.레.어") and punctuation for free;
#   2. a small explicit table lists the Hangul spellings of each brand next to its latin name;
#   3. a narrow measured rule accepts a Hangul brand one syllable away from the keyword when the
#      keyword has 4+ syllables and the first two syllables are identical (몽클레르/몽클레어,
#      몽글레어, 루이비통/루이뷔통). Shorter keywords get no fuzzy rule: at 2-3 syllables one
#      syllable is most of the name, and 마르니/마르디 or 셀린/마셀린 would start leaking in.
# The rule never accepts a listing Daangn surfaced that does not name the brand: 온러닝 running
# shoes, a 캐티랭 coat and 다이아미 earrings stay rejected (see tests/test_matching.py).
ALIASES = {
    "고야드": ["goyard"], "보테가": ["bottega", "보테가베네타"], "발렌시아가": ["balenciaga"],
    "몽클레르": ["moncler", "몽클레어", "몽글레어", "몽크레르"],
    "프라다": ["prada", "쁘라다"], "다미아니": ["damiani"],
    "샤넬": ["chanel"], "루이비통": ["louis vuitton", "louisvuitton", "루이뷔통"],
    "에르메스": ["hermes", "hermès"], "디올": ["dior"], "구찌": ["gucci"],
    "셀린느": ["celine", "céline", "셀린", "셀리느", "씨엘린"],
    "로에베": ["loewe"], "마르니": ["marni"],
    "생로랑": ["saint laurent", "saintlaurent", "ysl", "생노랑"],
    "펜디": ["fendi"], "버버리": ["burberry", "바버리"],
    "발렌시아": ["balenciaga"],
    # Added by the customer through the settings page on 2026-11-29 (same table, so a spelling
    # variant alerts once instead of being dropped).
    "몽클레어": ["moncler", "몽클레르", "몽글레어", "몽크레르"],
    "크롬하츠": ["chrome hearts", "chromehearts", "크롬하트"],
    "우영미": ["wooyoungmi"], "톰브라운": ["thom browne", "thombrowne"],
    "스톤아일랜드": ["stone island", "stoneisland"], "불가리": ["bvlgari", "bulgari"],
}

# Every character that is whitespace or punctuation between words, so "스톤 아일랜드",
# "스톤-아일랜드", "몽.클.레.어" and "Moncler 몽클레르" all fold to one run of letters.
_FOLD_SEP = re.compile(r"[\s ·‧.\-_/\\,，、:;'\"`~!@#$%^&*+=|()\[\]{}<>?]+")
_HANGUL_RUN = re.compile(r"[가-힣]+")
# A 1-2 character term must be a whole word, not a slice of a longer Korean word.
_WORD_BOUNDARY = r"(?<![0-9a-z가-힣])%s(?![0-9a-z가-힣])"


def fold(text: str | None) -> str:
    """casefold + drop every separator, so spacing and punctuation stop mattering."""
    return _FOLD_SEP.sub("", (text or "").casefold())


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _syllable_variant_hit(keyword_sq: str, text_sq: str) -> bool:
    """Keyword and text differ by exactly one Hangul syllable, same length, same first two.

    Only for pure-Hangul keywords of 4 or more syllables. This is what recovers 몽클레르 /
    몽클레어 (4 syllables, 1 apart) without making 2-3 syllable keywords fuzzy, where one
    syllable is most of the name.
    """
    if len(keyword_sq) < 4 or len(_HANGUL_RUN.findall(keyword_sq)) != 1:
        return False
    if len("".join(_HANGUL_RUN.findall(keyword_sq))) != len(keyword_sq):
        return False                      # the keyword itself has latin/digits in it: no rule
    k = keyword_sq
    for run in _HANGUL_RUN.findall(text_sq):
        n = len(k)
        for i in range(len(run) - n + 1):
            window = run[i:i + n]
            if window[:2] != k[:2]:
                continue
            if _levenshtein(window, k) == 1:
                return True
    return False


def _aliases_for(keyword: str) -> list[str]:
    if keyword in ALIASES:
        return ALIASES[keyword]
    key = fold(keyword)
    for name, terms in ALIASES.items():
        if fold(name) == key:
            return terms
    return []


def _term_hit(term: str, text_plain: str, text_folded: str, is_keyword: bool = False) -> bool:
    """Does this term appear in the listing text, tolerating spacing/punctuation variants?

    A 3+ character term is compared against the folded text, so spacing, dots and punctuation
    stop mattering (생 로랑, 몽.클.레.어, 몽클레어 vs 몽클레르). A 2-character keyword is
    compared with spacing intact, which is how it always was. A 2-character alias (셀린 for
    셀린느) must stand on its own word boundary: ordinary words such as 마셀린 would otherwise
    count as the brand.
    """
    folded_term = fold(term)
    if not folded_term:
        return False
    if len(folded_term) >= 3:
        return folded_term in text_folded
    if is_keyword:
        return term.casefold().strip() in text_plain
    return re.search(_WORD_BOUNDARY % re.escape(term.casefold().strip()), text_plain) is not None


def match_kind(keyword: str, article: dict[str, Any]) -> str:
    """Which rule made this listing count as the keyword, or "" when it does not.

    "exact"  the keyword itself appears in the listing text
    "alias"  a listed spelling/latin name appears (몽클레어 for 몽클레르, bvlgari for 불가리)
    "variant" one Hangul syllable away, same length (measured rule, 4+ syllable keywords)
    """
    text = (article.get("title") or "") + " " + (article.get("content") or "")
    if not text.strip():
        return "exact"                   # nothing to judge by; keep it
    plain = text.casefold()
    folded = fold(text)
    if _term_hit(keyword, plain, folded, is_keyword=True):
        return "exact"
    for term in _aliases_for(keyword):
        if _term_hit(term, plain, folded):
            return "alias"
    kwsq = fold(keyword)
    if kwsq and _syllable_variant_hit(kwsq, folded):
        return "variant"
    return ""


def is_repost(article: dict[str, Any], now: datetime, min_age_min: int,
              bump_min_sec: int = 300) -> bool:
    """A genuinely bumped (끌올) listing whose original createdAt is older than min_age_min.

    Daangn stamps boostedAt on every new post, equal to createdAt (measured 2026-11-29:
    683/683 sightings first seen within 30 min had boostedAt == createdAt, and every fresh
    sighting had boostedAt - createdAt <= 0). Testing only `boosted_at` therefore classified
    every ordinary listing found more than 10 minutes after posting as a "repost", marked it
    seen without sending, and lost it for good. A real repost needs the bump to be materially
    later than creation (bump_min_sec), so an ordinary new post never matches here.
    """
    if not article.get("boosted_at"):
        return False
    created = article.get("created_dt")
    if not created:
        return False
    boosted = parse_dt(article["boosted_at"])
    if not boosted or (boosted - created).total_seconds() <= bump_min_sec:
        return False
    return (now - created) > timedelta(minutes=min_age_min)


def keyword_hit(keyword: str, article: dict[str, Any]) -> bool:
    """True when the listing's own text mentions the keyword (or a known spelling of it)."""
    return bool(match_kind(keyword, article))


