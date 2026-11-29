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

from . import artifacts, config, daangn, db, defaults, poller, state, telegram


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
    res = telegram.send_alert(art, a.keyword)
    print(json.dumps({"sent": True, "article": art["title"], "url": art["url"],
                      "message_id": res.get("message_id"), "photo": res.get("photo")}, ensure_ascii=False))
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


def main(argv=None):
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("db-info").set_defaults(fn=cmd_db_info)
    sub.add_parser("seed").set_defaults(fn=cmd_seed)
    sub.add_parser("run-once").set_defaults(fn=cmd_run_once)
    sub.add_parser("artifacts-test").set_defaults(fn=cmd_artifacts_test)
    c = sub.add_parser("send-card")
    c.add_argument("--keyword", required=True)
    c.set_defaults(fn=cmd_send_card)
    c = sub.add_parser("wait-alert")
    c.add_argument("--keyword", default="")
    c.add_argument("--timeout", type=int, default=900)
    c.set_defaults(fn=cmd_wait_alert)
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
    a = p.parse_args(argv)
    db.connect()
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
