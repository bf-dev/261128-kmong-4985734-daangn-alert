"""Operator CLI: seed, one-shot cycles, synthetic card, end-to-end lag measurement.

    python -m app.cli db-info
    python -m app.cli run-once
    python -m app.cli send-card --keyword 고야드          # newest real listing, sent to the chat
    python -m app.cli wait-alert --keyword 아이폰 --timeout 900
    python -m app.cli stats [--minutes 60]
    python -m app.cli artifacts-test
"""
import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone

from . import artifacts, config, daangn, db, defaults, poller, state, telegram, throttle


def cmd_db_info(_a):
    print(json.dumps({
        "db": str(config.DB_PATH),
        "keywords": [dict(k) for k in db.list_keywords()],
        "seen": len(db.rows("SELECT 1 FROM seen")),
        "alerts": len(db.rows("SELECT 1 FROM alerts")),
        "global_on": poller.global_enabled(),
        "chat_id": poller.chat_id(),
    }, ensure_ascii=False, indent=2, default=str))


def cmd_seed(_a):
    if db.list_keywords():
        print("keywords already present, not seeding")
        return
    for kw in defaults.DEFAULT_KEYWORDS:
        db.add_keyword(kw, "", "", None, None)
    print(f"seeded {len(defaults.DEFAULT_KEYWORDS)} keywords")


def cmd_run_once(_a):
    print(json.dumps(poller.run_cycle(), ensure_ascii=False))


def cmd_send_card(a):
    arts = daangn.fetch_articles(a.keyword)
    if not arts:
        print("no articles for that keyword", file=sys.stderr)
        return 2
    art = arts[0]
    # --chat is a one-off destination override for an ops proof send; it does not touch the
    # configured TELEGRAM_CHAT_ID and the poller never reads it.
    res = telegram.send_alert(art, a.keyword, chat_id=a.chat or None)
    print(json.dumps({"sent": True, "article": art["title"], "url": art["url"], "price": art.get("price"),
                      "region": art.get("region"), "created_at": art.get("created_at"),
                      "chat_id": a.chat or None,
                      "message_id": res.get("message_id"), "photo": res.get("photo")}, ensure_ascii=False))
    return 0


def cmd_repair_seen(a):
    """Un-see listings that were never sent and were not a genuine bump.

    The 1.6.x repost rule marked every new post older than 10 minutes as seen without sending
    it (Daangn stamps boostedAt == createdAt on every new post). Those listings were never
    delivered; if they are still inside ALERT_MAX_AGE_MIN they belong to the customer. Prints
    counts; only deletes with --apply.
    """
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    now = _dt.now(_tz.utc)
    fresh_cutoff = now - _td(minutes=config.ALERT_MAX_AGE_MIN)
    cands = db.rows(
        "SELECT s.article_id, s.created_at, s.seen_at FROM seen s WHERE NOT EXISTS ("
        " SELECT 1 FROM alerts a WHERE a.article_id=s.article_id AND a.status='sent')")
    fresh, genuine_repost, too_old, unknown = [], [], [], []
    for r in cands:
        created = daangn.parse_dt(r["created_at"])
        if not created:
            unknown.append(r)
            continue
        if created < fresh_cutoff:
            too_old.append(r)
            continue
        g = db.row("SELECT created_at, boosted_at FROM sightings WHERE article_id=?", (r["article_id"],))
        bumped = bool(g and g["boosted_at"])
        if bumped:
            b = daangn.parse_dt(g["boosted_at"])
            if b and (b - created).total_seconds() > config.REPOST_BUMP_MIN_SEC:
                genuine_repost.append(r)
                continue
        fresh.append(r)
    out = {"scanned": len(cands), "unseen_and_fresh": len(fresh),
           "genuine_repost_kept_seen": len(genuine_repost),
           "already_too_old": len(too_old), "no_created_at": len(unknown),
           "applied": False}
    if a.apply:
        for r in fresh:
            db.execute("DELETE FROM seen WHERE article_id=?", (r["article_id"],))
        out["applied"] = True
        out["deleted"] = len(fresh)
    print(json.dumps(out, ensure_ascii=False))
    return 0


def cmd_wait_alert(a):
    """Wait until a new alert row appears, print its measured lag. For the acceptance run."""
    start_max = db.row("SELECT COALESCE(MAX(id),0) AS m FROM alerts")["m"]
    deadline = time.time() + a.timeout
    while time.time() < deadline:
        row = db.row("SELECT * FROM alerts WHERE id>? ORDER BY id ASC LIMIT 1", (start_max,))
        if row:
            out = dict(row)
            if out.get("article_created_at") and out.get("sent_at"):
                created = daangn.parse_dt(out["article_created_at"])
                sent = datetime.fromisoformat(out["sent_at"])
                out["lag_seconds_measured"] = (sent - created).total_seconds()
            print(json.dumps(out, ensure_ascii=False, default=str, indent=2))
            return 0
        time.sleep(2)
    print(json.dumps({"timeout": True, "waited_seconds": a.timeout}, ensure_ascii=False))
    return 1


def _lag_stats(rows, booted):
    """Lag distribution for a set of alert rows; `steady` counts only listings created
    after this process started (a cold start necessarily reports old listings)."""
    def collect(subset):
        vals = sorted(r["lag_seconds"] for r in subset if r["lag_seconds"] is not None)
        if not vals:
            return {"count": 0, "median": None, "max": None, "min": None}
        return {"count": len(vals), "median": round(vals[len(vals) // 2], 1),
                "max": round(vals[-1], 1), "min": round(vals[0], 1)}
    steady = []
    for r in rows:
        try:
            if booted and r["article_created_at"] and datetime.fromisoformat(r["article_created_at"].replace("Z", "+00:00")) >= booted:
                steady.append(r)
        except ValueError:
            pass
    return collect(rows), collect(steady)


def cmd_stats(a):
    since = (datetime.now(timezone.utc) - timedelta(minutes=a.minutes)).isoformat(timespec="seconds")
    rows = db.alerts_since(since)
    booted = None
    bt = db.kv_get("booted_at")
    if bt:
        booted = datetime.fromisoformat(bt)
    lags = [r["lag_seconds"] for r in rows if r["lag_seconds"] is not None]
    lags.sort()
    dup_ids = db.rows("SELECT article_id, COUNT(*) c FROM alerts WHERE sent_at >= ? "
                      "GROUP BY article_id HAVING c > 1", (since,))
    old = db.rows("SELECT id, article_created_at, sent_at FROM alerts WHERE sent_at >= ? "
                  "AND lag_seconds > ?", (since, config.ALERT_MAX_AGE_MIN * 60))
    out = {
        "window_minutes": a.minutes,
        "alerts": len(rows),
        "sent": sum(1 for r in rows if r["status"] == "sent"),
        "errors": sum(1 for r in rows if r["status"] != "sent"),
        "duplicate_article_ids": len(dup_ids),
        "alerts_older_than_window": len(old),
        "lag_seconds": {
            "median": (lags[len(lags) // 2] if lags else None),
            "max": (lags[-1] if lags else None),
            "min": (lags[0] if lags else None),
        },
        "lag_all": _lag_stats(rows, booted)[0],
        "lag_steady_state": _lag_stats(rows, booted)[1],
        "booted_at": bt,
        "cycles": poller.STATE.cycles,
        "last_cycle": poller.STATE.last_cycle_at,
        "keywords": poller.STATE.keywords_polled,
        "state": poller.summary_text(),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["duplicate_article_ids"] == 0 and out["alerts_older_than_window"] == 0 else 3


def _pct(vals, p):
    if not vals:
        return None
    v = sorted(vals)
    k = (len(v) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo), 1)


def cmd_sight_stats(a):
    """First-appearance lag: createdAt -> the first cycle that saw the id in ANY query.

    This is the only honest measure of how fast a new listing can be alerted, because it does
    not depend on filters, the send budget or the alert age cap.
    """
    import statistics as st
    since = (datetime.now(timezone.utc) - timedelta(minutes=a.minutes)).isoformat(timespec="seconds")
    rows_ = db.sightings_since(since)
    lags = [r["lag_seconds"] for r in rows_ if r["lag_seconds"] is not None]
    boosted = [r["lag_seconds"] for r in rows_ if r["boosted_at"] and r["lag_seconds"] is not None]
    plain = [r["lag_seconds"] for r in rows_ if not r["boosted_at"] and r["lag_seconds"] is not None]
    out = {
        "window_minutes": a.minutes,
        "first_sightings": len(rows_),
        "n": len(lags),
        "median_s": round(st.median(lags), 1) if lags else None,
        "p90_s": _pct(lags, .9), "p95_s": _pct(lags, .95),
        "pct_le_120": round(100 * sum(x <= 120 for x in lags) / len(lags), 1) if lags else None,
        "pct_le_180": round(100 * sum(x <= 180 for x in lags) / len(lags), 1) if lags else None,
        "pct_le_300": round(100 * sum(x <= 300 for x in lags) / len(lags), 1) if lags else None,
        "boosted": {"n": len(boosted), "median_s": round(st.median(boosted), 1) if boosted else None,
                    "share_pct": round(100 * len(boosted) / len(lags), 1) if lags else None},
        "plain": {"n": len(plain), "median_s": round(st.median(plain), 1) if plain else None,
                  "p90_s": _pct(plain, .9), "pct_le_180": round(100 * sum(x <= 180 for x in plain) / len(plain), 1) if plain else None},
        "app_version": config.APP_VERSION,
        "booted_at": db.kv_get("booted_at"),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_coverage(a):
    """Coverage audit for brand-new listings, in the window the 2026-11-29 audit used.

    Every article Daangn returned that was created at/after `--since` (default: this boot) is
    classified by what happened to it: sent, marked seen without a send (a real 끌올 repost), or
    never sent at all. `--minutes` turns the window into a sliding one. This is the number the
    customer cares about: a listing created after the bot was watching, that matched a keyword,
    and that never reached Telegram.
    """
    booted = db.kv_get("booted_at")
    since = a.since or booted
    if a.minutes:
        since = (datetime.now(timezone.utc) - timedelta(minutes=a.minutes)).isoformat(timespec="seconds")
    if not since:
        print("no booted_at in kv and no --since/--minutes given", file=sys.stderr)
        return 2
    seen = {r["article_id"]: r["seen_at"] for r in db.rows("SELECT article_id, seen_at FROM seen")}
    sent = {r["article_id"] for r in db.rows("SELECT DISTINCT article_id FROM alerts WHERE status='sent'")}
    errored = {r["article_id"] for r in db.rows("SELECT DISTINCT article_id FROM alerts WHERE status!='sent'")}
    rows_ = db.rows("SELECT article_id, keyword, created_at, first_seen_at, lag_seconds "
                    "FROM sightings WHERE created_at >= ?", (since,))
    by_id: dict[str, dict] = {}
    for r in rows_:
        if r["article_id"] not in by_id:
            by_id[r["article_id"]] = dict(r)
    buckets = {"sent": [], "seen_without_send": [], "send_error": [], "never_sent": []}
    for aid, r in by_id.items():
        if aid in sent:
            buckets["sent"].append(r)
        elif aid in errored:
            buckets["send_error"].append(r)
        elif aid in seen:
            buckets["seen_without_send"].append(r)
        else:
            buckets["never_sent"].append(r)
    lags = [r["lag_seconds"] for r in buckets["sent"] if r["lag_seconds"] is not None]
    # Discovery path split: `via` records the query that first saw the listing for that keyword.
    # "feed" is the region sweep (app/feed.py), anything else is a keyword search query.
    by_via: dict[str, dict] = {}
    for r in db.rows("SELECT via, lag_seconds FROM alerts WHERE status='sent' AND sent_at >= ?",
                     (since,)):
        key = "feed" if r["via"] == "feed" else ("search" if r["via"] else "unknown")
        d = by_via.setdefault(key, {"sent": 0, "lags": []})
        d["sent"] += 1
        if r["lag_seconds"] is not None:
            d["lags"].append(r["lag_seconds"])
    via_out = {k: {"sent": v["sent"], "lag_median_s": _pct(v["lags"], .5),
                   "lag_p90_s": _pct(v["lags"], .9),
                   "within_180s_pct": (round(100 * sum(1 for x in v["lags"] if x <= 180) / len(v["lags"]), 1)
                                       if v["lags"] else None)}
               for k, v in by_via.items()}
    out = {
        "since": since,
        "booted_at": booted,
        "app_version": config.APP_VERSION,
        "distinct_articles_created_in_window": len(by_id),
        "sent": len(buckets["sent"]),
        "sent_by_via": via_out,
        "sent_within_180s": sum(1 for x in lags if x <= 180),
        "sent_lag_median_s": _pct(lags, .5),
        "sent_lag_p90_s": _pct(lags, .9),
        "seen_without_send": len(buckets["seen_without_send"]),
        "send_error": len(buckets["send_error"]),
        "never_sent": len(buckets["never_sent"]),
        "never_sent_share_pct": round(100 * len(buckets["never_sent"]) / len(by_id), 1) if by_id else None,
        "never_sent_examples": [{"id": r["article_id"], "keyword": r["keyword"], "created_at": r["created_at"],
                                 "first_seen_at": r["first_seen_at"]} for r in buckets["never_sent"][:12]],
        "matched_variants_since_boot": poller.STATE.matched_variant,
        "off_keyword_since_boot": poller.STATE.off_keyword,
        "cold_backlog_skipped": poller.STATE.cold_backlog,
        "feed": {
            "enabled": config.FEED_ENABLED,
            "regions_per_cycle": config.FEED_REGIONS_PER_CYCLE,
            "region_total": poller.STATE.feed_regions_total,
            "cursor": poller.STATE.feed_cursor,
            "regions_fetched_since_boot": poller.STATE.feed_regions,
            "errors_since_boot": poller.STATE.feed_errors,
            "items_since_boot": poller.STATE.feed_items,
            "fresh_since_boot": poller.STATE.feed_fresh,
            "matched_since_boot": poller.STATE.feed_matched,
        },
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_match_check(a):
    """Explain a keyword decision for one listing text or one live Daangn result.

    python -m app.cli match-check --keyword 몽클레르 --title "몽클레어 마야 패딩"
    python -m app.cli match-check --keyword 몽클레어 --article-id /kr/buy-sell/...
    python -m app.cli match-check --keyword 몽클레어 --limit 20   # first 20 live results
    """
    if a.article_id:
        rows_ = daangn.fetch_articles(a.keyword) if a.limit else []
        hit = [x for x in rows_ if x["id"].startswith(a.article_id.rstrip("/"))]
        if not hit:
            print(json.dumps({"error": "article not in the live window for this keyword"}, ensure_ascii=False))
            return 1
        art = hit[0]
        print(json.dumps({"keyword": a.keyword, "kind": daangn.match_kind(a.keyword, art),
                          "title": art["title"]}, ensure_ascii=False))
        return 0
    if a.title or a.text:
        art = {"title": a.title or "", "content": a.text or ""}
        print(json.dumps({"keyword": a.keyword, "kind": daangn.match_kind(a.keyword, art),
                          "fold_keyword": daangn.fold(a.keyword),
                          "aliases": daangn._aliases_for(a.keyword)}, ensure_ascii=False))
        return 0
    rows_ = daangn.fetch_articles(a.keyword)
    counts: dict[str, int] = {}
    for x in rows_:
        k = daangn.match_kind(a.keyword, x) or "none"
        counts[k] = counts.get(k, 0) + 1
    out = {"keyword": a.keyword, "window": len(rows_), "by_kind": counts,
           "accepted_examples": [{"kind": daangn.match_kind(a.keyword, x), "title": x["title"]}
                                 for x in rows_ if daangn.match_kind(a.keyword, x)][:a.limit],
           "rejected_examples": [x["title"] for x in rows_ if not daangn.match_kind(a.keyword, x)][:a.limit]}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_artifacts_test(_a):
    res = artifacts.report_sync("daangn-alert-devnote",
                                "deploy smoke test from the container\n" + artifacts.diagnostics())
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("status") == 200 else 1


def cmd_backup(a):
    path = db.backup_to(a.out)
    print(json.dumps({"backup": path, "keywords": len(db.list_keywords()),
                      "seen": len(db.rows("SELECT 1 FROM seen"))}))
    return 0


def cmd_restore(a):
    db.restore_from(a.src)
    print(json.dumps({"restored": a.src, "keywords": len(db.list_keywords()),
                      "seen": len(db.rows("SELECT 1 FROM seen"))}))
    return 0


def cmd_state_export(a):
    data = state.export_state()
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(json.dumps({"wrote": a.out, "keywords": len(data["keywords"]), "seen": len(data["seen"])}))
    else:
        print(text)
    return 0


def cmd_state_import(a):
    if a.src == "-":
        raw = sys.stdin.read()
    else:
        raw = open(a.src, encoding="utf-8").read()
    data = json.loads(raw)
    out = state.import_state(data, replace=a.replace)
    print(json.dumps(out, ensure_ascii=False))
    return 0


def cmd_state_upload(_a):
    state.save()
    state.upload()
    print(json.dumps({"queued": True, "file": str(state.STATE_FILE)}))
    return 0


def cmd_reset_customer(_a):
    """Clear test-run alert history and the seen set so the customer starts clean."""
    db.execute("DELETE FROM alerts")
    db.execute("DELETE FROM seen")
    db.execute("DELETE FROM stats")
    db.execute("UPDATE keywords SET send_count=0")
    state.save()
    print(json.dumps({"alerts": 0, "seen": 0, "keywords": len(db.list_keywords())}))
    return 0


def cmd_set_chat(a):
    db.kv_set("telegram_chat_id", a.chat_id)
    print("chat id set")


# --- admin account -------------------------------------------------------

_HASH_PREFIXES = ("pbkdf2:", "scrypt:")


def cmd_set_password(a):
    """Write the admin password hash the way the in-app change does: kv + state snapshot.

    The password itself never enters the container: generate it on the operator host, hash it
    there and pass only the hash. `state.save()` is what carries it across a redeploy (the
    state export includes kv), so this is the only supported reset path.
    """
    from werkzeug.security import check_password_hash  # noqa: F401  (kept for the format check)

    new = a.hash.strip()
    if not new.startswith(_HASH_PREFIXES):
        print(json.dumps({"ok": False, "error": "not a werkzeug password hash"}))
        return 1
    old = db.kv_get("admin_password_hash")
    db.kv_set("admin_password_hash", new)
    state.save()
    stored = db.kv_get("admin_password_hash")
    snapshot = state.STATE_FILE.exists() and new in state.STATE_FILE.read_text(encoding="utf-8")
    out = {
        "ok": stored == new and bool(snapshot),
        "kv_updated": stored == new,
        "state_snapshot_has_hash": bool(snapshot),
        "changed": old != new,
        "had_previous": bool(old),
        "hash": new[:28] + "...",
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


def cmd_unlock_login(a):
    """Clear recorded failed logins so a locked-out address can try again immediately."""
    before = db.login_attempt_rows(10 ** 9)
    cleared = db.clear_login_failures(a.ip or None)
    after = db.login_attempt_rows(10 ** 9)
    print(json.dumps({"cleared": cleared, "before": [dict(r) for r in before],
                      "after": [dict(r) for r in after]}, ensure_ascii=False, default=str))
    return 0


def cmd_lock_status(a):
    print(json.dumps({
        "window_sec": a.window,
        "attempts": [dict(r) for r in db.login_attempt_rows(a.window)],
        "password_source": "kv" if db.kv_get("admin_password_hash") else "env",
        "admin_user": config.ADMIN_USER,
    }, ensure_ascii=False, default=str))
    return 0


# --- rate-limit probes ---------------------------------------------------

def _probe_queries():
    """The exact 162 query strings a wide cycle issues: 18 keywords x (base + 8 variants)."""
    variants = ["가방", "지갑", "정품", "백", "옷", "자켓", "코트", "신발"]
    out = []
    for kw in defaults.DEFAULT_KEYWORDS:
        out.append(kw)
        out.extend(f"{kw} {v}" for v in variants)
    return out


def cmd_throttle_info(_a):
    import time as _t
    lim, br = throttle.limiter(), throttle.breaker()
    print(json.dumps({
        "rate": round(lim.rate, 3),
        "baseRate": lim.base_rate,
        "capacity": lim.capacity,
        "throttlesRecent5m": lim.recent(),
        "throttleEvents": lim.throttle_events,
        "breakerOpen": br.is_open(),
        "breakerUntil": br.until_iso(),
        "breakerOpens": br.opened,
        "proxies": daangn.proxy_count(),
        "proxyStats": daangn.proxy_stats(),
        "recentSightCount": len(db.rows("SELECT 1 FROM sightings WHERE first_seen_at > ?",
                                        ((datetime.now(timezone.utc) - timedelta(minutes=10))
                                         .isoformat(timespec="seconds"),))),
        "now": _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime()),
    }, ensure_ascii=False))


def cmd_proxy_probe(a):
    """Per-endpoint health: country, warm-up, N requests, status/median/size/ids."""
    import statistics
    stats = []
    proxies = config.PROXIES
    if not proxies:
        print(json.dumps({"error": "PROXIES is empty"}))
        return 1
    for idx, proxy in enumerate(proxies, 1):
        label = f"p{idx}"
        row = {"proxy": label}
        sess = daangn._new_session(proxy)
        try:
            t0 = time.time()
            r = sess.get("http://ip-api.com/json/?fields=status,country,countryCode,isp,query", timeout=20)
            row["country"] = r.json().get("countryCode")
            row["warm"] = round(time.time() - t0, 2)
            t0 = time.time()
            r = sess.get(config.SEARCH_URL,
                         params={"q": "샤넬", "_data": config.SEARCH_DATA_ROUTE}, timeout=40)
            row["first"] = round(time.time() - t0, 2)
            rows = []
            for _ in range(max(1, a.count)):
                t0 = time.time()
                r = sess.get(config.SEARCH_URL,
                             params={"q": "샤넬", "_data": config.SEARCH_DATA_ROUTE}, timeout=40)
                dt = time.time() - t0
                try:
                    n = len(json.loads(r.content.decode("utf-8", "replace")).get("buySellArticles") or [])
                except Exception:
                    n = -1
                rows.append({"status": r.status_code, "sec": round(dt, 2),
                             "bytes": len(r.content), "ids": n})
            row["requests"] = rows
            row["medianSec"] = round(statistics.median(x["sec"] for x in rows), 2)
            row["statuses"] = sorted({x["status"] for x in rows})
            row["ids"] = sorted({x["ids"] for x in rows})
            row["bytes"] = sorted({x["bytes"] for x in rows})
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        finally:
            sess.close()
        stats.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    return stats


def cmd_proxy_load(a):
    """Sustained load through the real fetcher: per-endpoint status, 429/403/5xx, integrity."""
    import threading
    queries = _probe_queries()
    rate = a.rps if a.rps > 0 else config.RATE_LIMIT_RPS
    throttle.configure(rate=rate, burst_sec=a.burst_sec)
    counts = {"ok": 0, "throttled": 0, "schema": 0, "error": 0, "records": 0, "bad": 0}
    lock = threading.Lock()
    stop_at = time.time() + a.seconds
    cursor = {"i": 0}

    def worker():
        while time.time() < stop_at:
            with lock:
                q = queries[cursor["i"] % len(queries)]
                cursor["i"] += 1
            try:
                rows = daangn.fetch_articles(q)
                with lock:
                    counts["ok"] += 1
                    counts["records"] += len(rows)
                    if len(rows) < 50:      # collapsed window: a block page or an empty shell
                        counts["bad"] += 1
            except daangn.ThrottledError:
                with lock:
                    counts["throttled"] += 1
            except daangn.SchemaError:
                with lock:
                    counts["schema"] += 1
            except Exception:
                with lock:
                    counts["error"] += 1

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, a.workers))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=a.seconds + 120)
    out = {
        "seconds": a.seconds, "workers": a.workers, "targetRps": rate,
        "queries": len(queries), "counts": counts,
        "proxyStats": daangn.proxy_stats(),
        "breakerOpen": throttle.breaker().is_open(),
        "breakerOpens": throttle.breaker().opened,
        "finalRate": round(throttle.limiter().rate, 3),
        "throttles": throttle.limiter().recent(),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


def cmd_feed_probe(a):
    """Prove the region sweep path: fetch N regions and report freshness and keyword hits.

    Read-only: it does not send, mark seen or touch the cursor.
    """
    from . import feed as feed_mod
    regions = feed_mod.load_regions()
    if not regions:
        print(json.dumps({"ok": False, "error": "no regions loaded",
                          "file": config.FEED_REGION_FILE}, ensure_ascii=False))
        return 2
    take = regions[:max(1, a.regions)]
    keywords = [k["keyword"] for k in db.list_keywords(active_only=True)]
    now = datetime.now(timezone.utc)
    out = {"region_total": len(regions), "probed": [], "keywords": keywords}
    for region in take:
        t0 = time.time()
        try:
            arts = feed_mod.fetch_region(region)
        except Exception as exc:
            out["probed"].append({"region": region["name"], "error": str(exc)[:200]})
            continue
        fresh = [x for x in arts if daangn.fresh(x, config.ALERT_MAX_AGE_MIN, now)]
        hits = []
        for x in fresh:
            for kw in keywords:
                kind = daangn.match_kind(kw, x)
                if kind:
                    hits.append({"keyword": kw, "kind": kind, "title": x["title"][:60],
                                 "age_s": round((now - x["created_dt"]).total_seconds()) if x["created_dt"] else None})
                    break
        ages = sorted((now - x["created_dt"]).total_seconds() for x in arts if x["created_dt"])
        out["probed"].append({
            "region": f'{region.get("gu")}/{region["name"]}', "region_id": region["id"],
            "items": len(arts), "seconds": round(time.time() - t0, 2),
            "fresh_30min": len(fresh),
            "newest_age_s": round(ages[0]) if ages else None,
            "keyword_hits": hits,
        })
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_feed_status(_a):
    """Region list size, sweep position and the feed counters since boot."""
    from . import feed as feed_mod
    regions = feed_mod.load_regions()
    st = poller.STATE
    print(json.dumps({
        "enabled": config.FEED_ENABLED,
        "regions_per_cycle": config.FEED_REGIONS_PER_CYCLE,
        "region_file": config.FEED_REGION_FILE,
        "region_total": len(regions),
        "sample": regions[:3],
        "regions_swept_once": len(json.loads(db.kv_get("feed_stats", "") or "{}")),
        "since_boot": {"regions": st.feed_regions, "errors": st.feed_errors,
                       "items": st.feed_items, "fresh": st.feed_fresh, "matched": st.feed_matched},
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("db-info").set_defaults(fn=cmd_db_info)
    sub.add_parser("seed").set_defaults(fn=cmd_seed)
    sub.add_parser("run-once").set_defaults(fn=cmd_run_once)
    sub.add_parser("artifacts-test").set_defaults(fn=cmd_artifacts_test)
    c = sub.add_parser("coverage", help="sent vs never-sent for brand-new listings")
    c.add_argument("--since", default="", help="ISO time (default: this boot)")
    c.add_argument("--minutes", type=int, default=0)
    c.set_defaults(fn=cmd_coverage)
    c = sub.add_parser("match-check", help="explain the keyword filter for a text or a live window")
    c.add_argument("--keyword", required=True)
    c.add_argument("--title", default="")
    c.add_argument("--text", default="")
    c.add_argument("--article-id", default="")
    c.add_argument("--limit", type=int, default=10)
    c.set_defaults(fn=cmd_match_check)
    c = sub.add_parser("send-card")
    c.add_argument("--keyword", required=True)
    c.add_argument("--chat", default="", help="one-off destination override (proof send)")
    c.set_defaults(fn=cmd_send_card)
    c = sub.add_parser("repair-seen")
    c.add_argument("--apply", action="store_true")
    c.set_defaults(fn=cmd_repair_seen)
    c = sub.add_parser("wait-alert")
    c.add_argument("--keyword", default="")
    c.add_argument("--timeout", type=int, default=900)
    c.set_defaults(fn=cmd_wait_alert)
    c = sub.add_parser("feed-probe", help="fetch N region feeds and report freshness/keyword hits")
    c.add_argument("--regions", type=int, default=1)
    c.set_defaults(fn=cmd_feed_probe)
    sub.add_parser("feed-status").set_defaults(fn=cmd_feed_status)
    c = sub.add_parser("stats")
    c.add_argument("--minutes", type=int, default=60)
    c.set_defaults(fn=cmd_stats)
    c = sub.add_parser("sight-stats")
    c.add_argument("--minutes", type=int, default=60)
    c.set_defaults(fn=cmd_sight_stats)
    c = sub.add_parser("backup")
    c.add_argument("--out", required=True)
    c.set_defaults(fn=cmd_backup)
    c = sub.add_parser("restore")
    c.add_argument("--src", required=True)
    c.set_defaults(fn=cmd_restore)
    c = sub.add_parser("state-export")
    c.add_argument("--out")
    c.set_defaults(fn=cmd_state_export)
    c = sub.add_parser("state-import")
    c.add_argument("src")
    c.add_argument("--replace", action="store_true")
    c.set_defaults(fn=cmd_state_import)
    sub.add_parser("state-upload").set_defaults(fn=cmd_state_upload)
    sub.add_parser("reset-customer").set_defaults(fn=cmd_reset_customer)
    c = sub.add_parser("set-chat")
    c.add_argument("chat_id")
    c.set_defaults(fn=cmd_set_chat)
    c = sub.add_parser("set-password")
    c.add_argument("--hash", required=True, help="werkzeug password hash (no spaces)")
    c.set_defaults(fn=cmd_set_password)
    c = sub.add_parser("unlock-login")
    c.add_argument("--ip", default="", help="only this address; default clears every address")
    c.set_defaults(fn=cmd_unlock_login)
    c = sub.add_parser("lock-status")
    c.add_argument("--window", type=int, default=600)
    c.set_defaults(fn=cmd_lock_status)
    sub.add_parser("throttle-info").set_defaults(fn=cmd_throttle_info)
    c = sub.add_parser("proxy-probe")
    c.add_argument("--count", type=int, default=3)
    c.set_defaults(fn=cmd_proxy_probe)
    c = sub.add_parser("proxy-load")
    c.add_argument("--seconds", type=int, default=120)
    c.add_argument("--workers", type=int, default=24)
    c.add_argument("--rps", type=float, default=0)
    c.add_argument("--burst-sec", type=float, default=4)
    c.set_defaults(fn=cmd_proxy_load)
    a = p.parse_args(argv)
    db.connect()
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
