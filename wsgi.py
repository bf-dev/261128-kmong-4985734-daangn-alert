"""Gunicorn entry point (one worker: the poller runs as a thread inside it)."""
import os

from app import db, defaults, poller
from app.web import app  # noqa: F401  (gunicorn imports `app`)


def _bootstrap() -> None:
    db.connect()
    if os.environ.get("SEED_DEFAULTS", "1") not in ("0", "false", "no") and not db.list_keywords():
        for kw in defaults.DEFAULT_KEYWORDS:
            db.add_keyword(kw, "", "", None, None)
    poller.start_background()


_bootstrap()
