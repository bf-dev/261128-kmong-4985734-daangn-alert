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
    return {
        "version": 2,
        "exported_at": db.iso(),
        "app": "daangn-keyword-alert",
        "customer_id": config.CUSTOMER_ID,
        "app_version": config.APP_VERSION,
        "keywords": keywords,
        "seen": seen,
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
        out["keywords"] += 1
        existing = db.row("SELECT id FROM keywords WHERE keyword=?", (k.get("keyword"),))
        if existing:
            db.update_keyword(existing["id"], exclude=k.get("exclude", ""), regions=k.get("regions", ""),
                              price_min=k.get("price_min"), price_max=k.get("price_max"),
                              active=int(k.get("active", 1)))
        else:
            kid = db.add_keyword(k.get("keyword", ""), k.get("exclude", ""), k.get("regions", ""),
                                 k.get("price_min"), k.get("price_max"))
            db.update_keyword(kid, active=int(k.get("active", 1)))
    cutoff = datetime.now(timezone.utc) - timedelta(days=config.SEEN_RETENTION_DAYS)
    for s in data.get("seen") or []:
        try:
            if datetime.fromisoformat(s.get("seen_at", "")) < cutoff:
                continue
        except ValueError:
            continue
        db.mark_seen(s.get("article_id", ""), s.get("keyword_id"), s.get("keyword", ""), s.get("created_at", ""))
        out["seen"] += 1
    out["alerts"] = db.restore_alerts(data.get("alerts") or [])
    for key, value in (data.get("kv") or {}).items():
        if key in ("admin_password_hash", "telegram_chat_id", "global_on"):
            db.kv_set(key, str(value))
    save()
    return out


def upload() -> None:
    """Push the snapshot to the Artifacts API so a fresh container can be rebuilt."""
    text = json.dumps(export_state(), ensure_ascii=False)
    artifacts.report("daangn-alert-state", text[:200000], file=str(STATE_FILE) if STATE_FILE.exists() else None,
                     filename="daangn-alert-state-%s.json" % datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
