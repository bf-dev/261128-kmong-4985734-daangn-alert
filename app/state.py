"""State snapshot: the one thing that must survive a container replacement.

This service runs as a Coolify app, so /app/data is not a persistent volume (mounts
on the server are operator-only). Every keyword change writes a JSON snapshot next to
the database and uploads a copy to the Artifacts API every 30 min. After a redeploy,
`scripts/safe-deploy.sh` exports the snapshot from the old container and POSTs it back to
`/api/state/import`; the same snapshot is what the `state-import` CLI takes.
"""
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import artifacts, config, db

STATE_FILE = Path(config.DATA_DIR) / "state.json"
_lock = threading.Lock()


def export_state() -> dict[str, Any]:
    keywords = []
    for k in db.list_keywords():
        keywords.append({key: k[key] for key in
                         ("id", "keyword", "exclude", "regions", "price_min", "price_max",
                          "active", "created_at", "send_count")})
    seen = [dict(r) for r in db.rows("SELECT * FROM seen ORDER BY seen_at DESC LIMIT 20000")]
    kv = {r["key"]: r["value"] for r in db.rows("SELECT * FROM kv")}
    # sightings: first-appearance evidence (which cycle first saw an id and the lag it already
    # had). Without it a redeploy makes every listing first sighted before the restart
    # unprovable: on 2026-11-29 the 12:21Z restart left everything first seen before 12:24:47Z
    # with no record, so the coverage audit could not tell "never appeared" from "we lost it".
    sightings = [dict(r) for r in db.rows(
        "SELECT * FROM sightings ORDER BY first_seen_at DESC LIMIT ?",
        (config.SIGHTING_EXPORT_LIMIT,))]
    return {
        "version": 3,
        "exported_at": db.iso(),
        "app": "daangn-keyword-alert",
        "customer_id": config.CUSTOMER_ID,
        "app_version": config.APP_VERSION,
        "keywords": keywords,
        "seen": seen,
        "sightings": sightings,
        "alerts": db.export_alerts(1000),
        "kv": kv,
    }


def save() -> None:
    """Write the snapshot file. Never raises."""
    try:
        with _lock:
            data = export_state()
            tmp = STATE_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, STATE_FILE)
    except Exception:
        pass


def import_state(data: dict[str, Any], replace: bool = False) -> dict[str, int]:
    """Load a snapshot. replace=True wipes keywords first (a restore, not a merge)."""
    out = {"keywords": 0, "seen": 0, "alerts": 0}
    kws = data.get("keywords") or []
    if replace:
        db.execute("DELETE FROM keywords")
    for k in kws:
        # Keeps id, created_at and send_count: a re-created keyword with send_count 0 looked like
        # a cold start and its whole backlog was alerted (2026-11-29), and seen/alerts rows point
        # at the old id.
        if db.upsert_keyword_snapshot(k):
            out["keywords"] += 1
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.SEEN_RETENTION_DAYS)
    for s in data.get("seen") or []:
        try:
            seen_at = datetime.fromisoformat(s.get("seen_at", ""))
            if seen_at < cutoff:
                continue
        except ValueError:
            continue
        # Keep the original seen_at: re-stamping every row at import time made the whole set
        # look freshly seen (2332 rows at 08:19:09 on 2026-11-29) and extended its retention.
        db.mark_seen(s.get("article_id", ""), s.get("keyword_id"), s.get("keyword", ""),
                     s.get("created_at", ""), s.get("seen_at"))
        out["seen"] += 1
    out["alerts"] = db.restore_alerts(data.get("alerts") or [])
    for s in data.get("sightings") or []:
        try:
            db.record_sighting_at(s.get("article_id", ""), s.get("keyword") or "",
                                  s.get("created_at"), s.get("lag_seconds"), s.get("boosted_at"),
                                  s.get("first_seen_at"))
            out["sightings"] = out.get("sightings", 0) + 1
        except Exception:
            continue
    for key, value in (data.get("kv") or {}).items():
        if key in ("admin_password_hash", "telegram_chat_id", "global_on"):
            db.kv_set(key, str(value))
        elif key == "feed_stats":
            # The sweep queue: a redeploy resumes it instead of re-running the whole first pass.
            try:
                from . import feed
                out["feed_stats"] = feed.merge_stats(value)
            except Exception:
                pass
    save()
    return out


def upload() -> None:
    """Push the snapshot already written by save() to the Artifacts API.

    Re-reads the file save() just wrote instead of calling export_state() a second time: building
    the snapshot twice back to back (each export materialises the newest sightings/seen rows and
    a multi-MB JSON string) was a needless memory peak in a container with a 384 MiB limit.
    """
    try:
        if STATE_FILE.exists():
            text = STATE_FILE.read_text(encoding="utf-8")[:200000].replace("\n", " ")
        else:
            text = json.dumps(export_state(), ensure_ascii=False)[:200000].replace("\n", " ")
    except Exception:
        text = "daangn-alert-state: snapshot unavailable"
    artifacts.report("daangn-alert-state", text, file=str(STATE_FILE) if STATE_FILE.exists() else None,
                     filename="daangn-alert-state-%s.json" % datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
