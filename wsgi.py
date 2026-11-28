"""Gunicorn entry point (one worker: the poller runs as a thread inside it)."""
import json
import os

from app import db, defaults, poller, state
from app.web import app  # noqa: F401  (gunicorn imports `app`)


def _bootstrap() -> None:
    db.connect()
    restored = 0
    # A container replacement starts with an empty /app/data unless safe-deploy.sh copied it in.
    if not db.list_keywords() and state.STATE_FILE.exists():
        try:
            restored = state.import_state(json.loads(state.STATE_FILE.read_text(encoding="utf-8")))
        except Exception:
            restored = 0
    if os.environ.get("SEED_DEFAULTS", "1") not in ("0", "false", "no") and not db.list_keywords():
        for kw in defaults.DEFAULT_KEYWORDS:
            db.add_keyword(kw, "", "", None, None)
    db.kv_set("booted_at", db.iso())
    print(f"boot: keywords={len(db.list_keywords())} restored={restored}", flush=True)
    state.save()
    poller.start_background()


_bootstrap()
