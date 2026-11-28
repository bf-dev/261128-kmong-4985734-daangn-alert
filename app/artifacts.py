"""Artifacts API reporter (non-blocking, never raises into the caller).

POST https://works.insu.ng/works/api, no auth, keyed by the Kmong partner id.
Every upload is queued on a small worker thread: a slow or failing API must never
stall the poller or a web request.
"""
import json
import queue
import threading
import time
from typing import Any

import requests

from . import config

_queue: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=200)
_started = False
_lock = threading.Lock()


def _worker() -> None:
    sess = requests.Session()
    while True:
        item = _queue.get()
        try:
            _post(sess, item)
        except Exception:
            # Reporting must never break anything; drop it and move on.
            pass
        finally:
            _queue.task_done()


def _post(sess: requests.Session, item: dict[str, Any]) -> None:
    for attempt in range(3):
        try:
            if item.get("file"):
                mime = "application/zip"
                if item["filename"].endswith(".json"):
                    mime = "application/json"
                elif item["filename"].endswith(".txt") or item["filename"].endswith(".log"):
                    mime = "text/plain; charset=utf-8"
                with open(item["file"], "rb") as fh:
                    r = sess.post(
                        config.ARTIFACTS_URL,
                        data={"customerId": config.CUSTOMER_ID, "source": item["source"],
                              "text": item.get("text", "")[:20000]},
                        files={"file": (item["filename"], fh, mime)},
                        timeout=30,
                    )
            else:
                r = sess.post(
                    config.ARTIFACTS_URL,
                    json={"customerId": config.CUSTOMER_ID, "source": item["source"],
                          "text": item.get("text", "")[:20000]},
                    timeout=20,
                )
            if 200 <= r.status_code < 300:
                item["_ok"] = True
                return
        except requests.RequestException:
            pass
        time.sleep(2 + attempt * 3)


def start() -> None:
    global _started
    if not config.ARTIFACTS_ENABLED:
        return
    with _lock:
        if _started:
            return
        _started = True
    threading.Thread(target=_worker, name="artifacts", daemon=True).start()


def report(source: str, text: str, file: str | None = None, filename: str | None = None) -> bool:
    """Queue one upload. Returns False when reporting is off or the queue is full."""
    if not config.ARTIFACTS_ENABLED:
        return False
    start()
    item = {"source": source, "text": text, "file": file, "filename": filename or "dump.zip"}
    try:
        _queue.put_nowait(item)
        return True
    except queue.Full:
        return False


def report_sync(source: str, text: str, timeout: int = 20) -> dict[str, Any]:
    """Synchronous upload, used only by CLI diagnostics and the deploy smoke test."""
    try:
        r = requests.post(config.ARTIFACTS_URL,
                          json={"customerId": config.CUSTOMER_ID, "source": source, "text": text},
                          timeout=timeout)
        return {"status": r.status_code, "body": r.text[:500]}
    except requests.RequestException as exc:
        return {"status": 0, "error": str(exc)}


def diagnostics() -> str:
    import platform
    import socket
    return json.dumps({
        "app": "daangn-keyword-alert",
        "version": config.APP_VERSION,
        "customerId": config.CUSTOMER_ID,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "host": socket.gethostname(),
        "dataDir": str(config.DATA_DIR),
        "pollInterval": config.POLL_INTERVAL,
        "workers": config.FETCH_WORKERS,
        "maxAgeMin": config.ALERT_MAX_AGE_MIN,
        "telegramConfigured": bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID),
        "publicUrl": config.PUBLIC_URL,
    }, ensure_ascii=False)
