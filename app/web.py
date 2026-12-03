"""Web settings page: one admin account, mobile friendly."""
import functools
import secrets
from datetime import datetime, timedelta, timezone

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import config, daangn, db, feed, poller, state, throttle

KST = timezone(timedelta(hours=9))
app = Flask(__name__)
app.secret_key = config.SESSION_SECRET or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=config.PUBLIC_URL.startswith("https"),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    MAX_CONTENT_LENGTH=24 * 1024 * 1024,  # state import carries the snapshot
)

PRICE_PRESETS = [
    ("~10만원", None, 100000),
    ("~30만원", None, 300000),
    ("~50만원", None, 500000),
    ("10~50만원", 100000, 500000),
    ("50만원~", 500000, None),
    ("100만원~", 1000000, None),
]


_LOCKOUT_MAX_FAILURES = 8
_LOCKOUT_WINDOW_SEC = 600


def _client_ip() -> str:
    return (request.headers.get("X-Client-IP") or request.headers.get("CF-Connecting-IP")
            or request.remote_addr or "?")


def _too_many_failures(ip: str) -> bool:
    return db.login_failures(ip, _LOCKOUT_WINDOW_SEC) >= _LOCKOUT_MAX_FAILURES


def _password_hash() -> str:
    stored = db.kv_get("admin_password_hash")
    return stored or config.ADMIN_PASSWORD_HASH


def login_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "login required"}), 401
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapper


def csrf_token() -> str:
    tok = session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        session["csrf"] = tok
    return tok


def check_csrf() -> None:
    sent = request.form.get("csrf") or request.headers.get("X-CSRF-Token", "")
    if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
        abort(400, "csrf")


@app.context_processor
def inject():
    return {"csrf_token": csrf_token, "public_url": config.PUBLIC_URL, "app_version": config.APP_VERSION}


# --- auth ----------------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        ip = _client_ip()
        if _too_many_failures(ip):
            return render_template("login.html", error="로그인 시도가 너무 많습니다. 10분 뒤에 다시 시도해주세요.")
        user = request.form.get("username", "").strip()
        pw = request.form.get("password", "")
        stored = _password_hash()
        if stored and user == config.ADMIN_USER and check_password_hash(stored, pw):
            # A good login clears that address's failures, so a few typos do not leave it one
            # attempt away from the 10-minute lockout.
            db.clear_login_failures(ip)
            session.permanent = True
            session["user"] = user
            session["csrf"] = secrets.token_urlsafe(24)
            nxt = request.args.get("next") or request.form.get("next") or url_for("index")
            if not nxt.startswith("/"):
                nxt = url_for("index")
            return redirect(nxt)
        n = db.note_login_failure(ip)
        app.logger.warning("login failed ip=%s user=%r attempts=%d/%d", ip, user, n,
                           _LOCKOUT_MAX_FAILURES)
        error = "아이디 또는 비밀번호가 맞지 않습니다."
    return render_template("login.html", error=error)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.post("/account/password")
@login_required
def change_password():
    check_csrf()
    cur = request.form.get("current_password", "")
    new = request.form.get("new_password", "")
    confirm = request.form.get("confirm_password", "")
    stored = _password_hash()
    if not stored or not check_password_hash(stored, cur):
        flash("현재 비밀번호가 맞지 않습니다.", "error")
    elif len(new) < 8:
        flash("새 비밀번호는 8자 이상으로 정해주세요.", "error")
    elif new != confirm:
        flash("새 비밀번호 확인이 일치하지 않습니다.", "error")
    else:
        db.kv_set("admin_password_hash", generate_password_hash(new, method="pbkdf2:sha256:260000"))
        state.save()
        flash("비밀번호를 바꿨습니다.", "ok")
    return redirect(url_for("index") + "#account")


# --- main page -----------------------------------------------------------

def _keyword_rows():
    out = []
    for kw in db.list_keywords():
        out.append({
            "id": kw["id"],
            "keyword": kw["keyword"],
            "exclude": kw["exclude"],
            "regions": kw["regions"],
            "exclude_display": ", ".join(x for x in (kw["exclude"] or "").split(",") if x),
            "regions_display": ", ".join(x for x in (kw["regions"] or "").split(",") if x),
            "price_min": kw["price_min"],
            "price_max": kw["price_max"],
            "active": bool(kw["active"]),
            "created_at": kw["created_at"],
            "send_count": kw["send_count"],
            "created_label": _label(kw["created_at"]),
        })
    return out


def _label(ts: str | None) -> str:
    if not ts:
        return "-"
    try:
        d = datetime.fromisoformat(ts).astimezone(KST)
    except ValueError:
        return ts
    return d.strftime("%Y. %m. %d. %H:%M")


def _price_label(kw) -> str:
    lo, hi = kw["price_min"], kw["price_max"]
    if lo and hi:
        return f"{_won(lo)} ~ {_won(hi)}"
    if lo:
        return f"{_won(lo)} 이상"
    if hi:
        return f"{_won(hi)} 이하"
    return ""


def _won(n: int) -> str:
    if n >= 10000 and n % 10000 == 0:
        return f"{n // 10000}만원"
    return f"{n:,}원"


@app.get("/")
@login_required
def index():
    today = datetime.now(KST).strftime("%Y-%m-%d")
    stat = db.stats_for_day(today)
    kws = _keyword_rows()
    for kw in kws:
        kw["price_label"] = _price_label(kw)
    recent = []
    for a in db.recent_alerts(15):
        recent.append({
            "title": a["title"],
            "keyword": a["keyword"],
            "status": a["status"],
            "sent_label": _label(a["sent_at"] or a["detected_at"]),
            "lag": a["lag_seconds"],
            "article_id": a["article_id"],
        })
    st = poller.STATE
    return render_template(
        "index.html",
        keywords=kws,
        presets=PRICE_PRESETS,
        global_on=poller.global_enabled(),
        today_sent=stat["sent"] if stat else 0,
        today_errors=stat["errors"] if stat else 0,
        recent=recent,
        state={
            "last_cycle": _label(st.last_cycle_at),
            "last_alert": _label(st.last_alert_at),
            "last_fresh": _label(st.last_fresh_at),
            "alerts_total": st.alerts_total,
            "telegram_ok": st.telegram_ok,
            "telegram_error": st.telegram_error,
            "bot_username": st.bot_username,
            "cycles": st.cycles,
            "keywords_polled": st.keywords_polled,
        },
        chat_id=db.kv_get("telegram_chat_id", ""),
        telegram_ready=bool(config.TELEGRAM_BOT_TOKEN),
    )


def _int_or_none(value: str | None) -> int | None:
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits) if digits else None


def _clean_keyword(value: str) -> str:
    return " ".join(str(value or "").split())[:80]


def _comma_list(value) -> str:
    text = str(value or "").replace("，", ",")
    return ",".join(p.strip() for p in text.split(",") if p.strip())[:300]


@app.post("/keywords/add")
@login_required
def add_keyword():
    check_csrf()
    keyword = _clean_keyword(request.form.get("keyword", ""))
    if not keyword:
        flash("검색 키워드를 적어주세요.", "error")
        return redirect(url_for("index"))
    if db.row("SELECT 1 FROM keywords WHERE lower(keyword)=lower(?)", (keyword,)):
        flash("이미 등록된 키워드입니다.", "error")
        return redirect(url_for("index"))
    pmin = _int_or_none(request.form.get("price_min"))
    pmax = _int_or_none(request.form.get("price_max"))
    if pmin and pmax and pmin > pmax:
        pmin, pmax = pmax, pmin
    db.add_keyword(
        keyword,
        _comma_list(request.form.get("exclude", "")),
        _comma_list(request.form.get("regions", "")),
        pmin, pmax,
    )
    state.save()
    flash(f"'{keyword}' 알림을 등록했습니다.", "ok")
    return redirect(url_for("index"))


@app.post("/keywords/<int:kid>/update")
@login_required
def update_keyword(kid: int):
    check_csrf()
    kw = db.get_keyword(kid)
    if not kw:
        abort(404)
    keyword = _clean_keyword(request.form.get("keyword", "")) or kw["keyword"]
    pmin = _int_or_none(request.form.get("price_min"))
    pmax = _int_or_none(request.form.get("price_max"))
    if pmin and pmax and pmin > pmax:
        pmin, pmax = pmax, pmin
    db.update_keyword(
        kid,
        keyword=keyword,
        exclude=_comma_list(request.form.get("exclude", "")),
        regions=_comma_list(request.form.get("regions", "")),
        price_min=pmin,
        price_max=pmax,
    )
    state.save()
    flash(f"'{keyword}' 알림을 수정했습니다.", "ok")
    return redirect(url_for("index"))


@app.post("/keywords/<int:kid>/toggle")
@login_required
def toggle_keyword(kid: int):
    check_csrf()
    kw = db.get_keyword(kid)
    if not kw:
        abort(404)
    db.update_keyword(kid, active=0 if kw["active"] else 1)
    state.save()
    flash(f"'{kw['keyword']}' 알림을 {'중지' if kw['active'] else '다시 시작'}했습니다.", "ok")
    return redirect(url_for("index"))


@app.post("/keywords/<int:kid>/delete")
@login_required
def delete_keyword(kid: int):
    check_csrf()
    kw = db.get_keyword(kid)
    if not kw:
        abort(404)
    db.delete_keyword(kid)
    state.save()
    flash(f"'{kw['keyword']}' 알림을 삭제했습니다.", "ok")
    return redirect(url_for("index"))


@app.post("/settings/global")
@login_required
def settings_global():
    check_csrf()
    poller.set_global(request.form.get("on") == "1")
    flash("전체 알림을 " + ("시작했습니다." if poller.global_enabled() else "중지했습니다."), "ok")
    return redirect(url_for("index"))


@app.post("/settings/chat")
@login_required
def settings_chat():
    check_csrf()
    value = request.form.get("chat_id", "").strip()
    if value and not (value.lstrip("-").isdigit() or value.startswith("@")):
        flash("채팅 ID는 숫자(-로 시작 가능) 또는 @채널명으로 적어주세요.", "error")
    elif value:
        db.kv_set("telegram_chat_id", value)
        flash("알림 받을 채팅을 저장했습니다.", "ok")
    else:
        db.kv_del("telegram_chat_id")
        flash("기본 채팅으로 되돌렸습니다.", "ok")
    return redirect(url_for("index") + "#account")


@app.post("/settings/chat/test")
@login_required
def settings_chat_test():
    check_csrf()
    from . import telegram
    try:
        telegram.send_text("🔔 <b>당근 키워드 알림</b>\n테스트 메시지입니다. 이 채팅으로 새 상품 알림이 옵니다.",
                           chat_id=poller.chat_id() or None)
        flash("테스트 메시지를 보냈습니다.", "ok")
    except Exception as exc:
        flash(f"테스트 메시지를 보내지 못했습니다: {exc}", "error")
    return redirect(url_for("index") + "#account")


# --- machine endpoints ---------------------------------------------------

@app.get("/livez")
def livez():
    """Process liveness only: the container healthcheck must not restart a stalled app
    (its database is not on a volume, so a restart loses state until safe-deploy imports it)."""
    return jsonify({"ok": True})


@app.get("/healthz")
def healthz():
    st = poller.STATE
    age = int(poller.cycle_age_seconds()) if poller.cycle_age_seconds() is not None else None
    # A poller that stopped cycling is not healthy even when the web process answers: on
    # 2026-11-29 /healthz said ok for an hour while no cycle ran.
    stalled = age is not None and age > config.HEALTH_MAX_AGE_SEC
    br = throttle.breaker()
    lim = throttle.limiter()
    throttled = br.is_open()
    body = {
        # A throttle pause is healthy: cycles keep completing, no requests go out.
        "ok": not stalled,
        "app": "daangn-keyword-alert",
        "version": config.APP_VERSION,
        "customerId": config.CUSTOMER_ID,
        "cycles": st.cycles,
        "lastCycleSecondsAgo": age,
        "keywords": st.keywords_polled,
        "alertsTotal": st.alerts_total,
        "globalOn": poller.global_enabled(),
        "telegram": {"ok": st.telegram_ok, "bot": st.bot_username, "error": st.telegram_error,
                     "rateLimited": st.telegram_rate_limited},
        "lastError": st.last_error,
        # Rate-limit state. `throttled` / `throttledUntil` is a deliberate pause, never an error.
        "throttled": throttled,
        "throttledUntil": br.until_iso() if throttled else None,
        "throttledCycles": st.throttled_cycles,
        "ratePerSec": round(lim.rate, 3),
        "rateLimitBase": config.RATE_LIMIT_RPS,
        "recentThrottles": lim.recent(),
        "breakerOpens": br.opened,
        "proxies": daangn.proxy_count(),
        "healthyEgresses": daangn.healthy_egress_count(),
        "egressQuarantine": daangn.quarantined(),
        "proxyStats": daangn.proxy_stats(),
        # Coverage counters since boot: how the keyword filter is treating Daangn's fuzzy
        # results (accepted as another spelling of the brand vs rejected outright), and what the
        # cold-start guard is holding back.
        "coverage": {
            "matchedVariants": st.matched_variant,
            "offKeyword": st.off_keyword,
            "coldBacklogSkipped": st.cold_backlog,
            "coldDeferred": st.cold_deferred,
            # Region feed sweep (app/feed.py): the recency discovery path. `feedRegions` counts
            # region requests served since boot, `feedCursor` is how many of the 5,119 regions
            # have been swept at least once (the yield-adaptive queue keeps its own due times), `feedFresh`/`feedMatched` count listings that were inside the 30-minute window
            # and that named one of the customer's keywords.
            "feedEnabled": config.FEED_ENABLED,
            "feedRegionsPerCycle": config.FEED_REGIONS_PER_CYCLE,
            # The cold revisit ceiling must sit inside the alert window or a feed-only listing in
            # a cold 동 can be first seen after ALERT_MAX_AGE_MIN and dropped. `feedRevisitMaxSec`
            # is the configured value; `feedRevisitCeilingSec` is the enforced clamp (cap minus
            # safety margin). A misconfigured value surfaces in `configWarnings` below.
            "feedRevisitMaxSec": config.FEED_REVISIT_MAX_SEC,
            "feedRevisitCeilingSec": config.feed_revisit_ceiling(),
            "feedRevisitSafetySec": config.FEED_REVISIT_SAFETY_SEC,
            "feedWarmSec": config.FEED_WARM_SEC,
            "feedQueue": dict(feed.QUEUE),
            "feedRegionTotal": st.feed_regions_total,
            "feedCursor": st.feed_cursor,
            "feedLastRegion": st.feed_last_region,
            "feedRegions": st.feed_regions,
            "feedErrors": st.feed_errors,
            "feedItems": st.feed_items,
            "feedFresh": st.feed_fresh,
            "feedMatched": st.feed_matched,
        },
        # Configuration that is safe today only because it is clamped, not because it was set
        # right. Shown so it cannot go unnoticed.
        "configWarnings": [w for w in (config.feed_revisit_warning(),) if w],
    }
    return jsonify(body), (503 if stalled else 200)


@app.get("/api/status")
@login_required
def api_status():
    st = poller.STATE
    return jsonify({
        "last_cycle": _label(st.last_cycle_at),
        "last_alert": _label(st.last_alert_at),
        "last_fresh": _label(st.last_fresh_at),
        "alerts_total": st.alerts_total,
        "cycles": st.cycles,
        "global_on": poller.global_enabled(),
        "telegram_ok": st.telegram_ok,
        "telegram_error": st.telegram_error,
    })


@app.post("/api/state/import")
def api_state_import():
    """Restore a state snapshot after a redeploy.

    /app/data is not a persistent volume, so a new container starts with an empty DB.
    scripts/safe-deploy.sh exports the snapshot from the old container (CLI, text JSON)
    and POSTs it here. Guarded by STATE_IMPORT_TOKEN; with no token the route does not exist.
    """
    token = config.STATE_IMPORT_TOKEN
    if not token:
        abort(404)
    if not secrets.compare_digest(request.headers.get("X-State-Token", ""), token):
        abort(403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or "keywords" not in data:
        return jsonify({"error": "not a state snapshot"}), 400
    out = state.import_state(data, replace=True)
    out["ok"] = True
    return jsonify(out)


@app.get("/robots.txt")
def robots():
    return "User-agent: *\nDisallow: /\n", 200, {"Content-Type": "text/plain"}
