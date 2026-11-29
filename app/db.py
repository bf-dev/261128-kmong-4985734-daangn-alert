"""SQLite storage. One connection guarded by a lock: the poller, watchdog and web
requests all live in one gunicorn worker process (threads), which keeps this simple
and safe for the traffic this bot sees."""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from . import config

KST = timezone(timedelta(hours=9))
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS keywords (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword      TEXT NOT NULL,
    exclude      TEXT NOT NULL DEFAULT '',
    regions      TEXT NOT NULL DEFAULT '',
    price_min    INTEGER,
    price_max    INTEGER,
    active       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    send_count   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS seen (
    article_id   TEXT PRIMARY KEY,
    keyword_id   INTEGER,
    keyword      TEXT,
    created_at   TEXT,
    seen_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_seen_at ON seen(seen_at);
CREATE TABLE IF NOT EXISTS alerts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id         TEXT,
    keyword_id         INTEGER,
    keyword            TEXT,
    title              TEXT,
    price              INTEGER,
    region             TEXT,
    article_created_at TEXT,
    detected_at        TEXT,
    sent_at            TEXT,
    lag_seconds        REAL,
    photo              INTEGER DEFAULT 0,
    status             TEXT,
    error              TEXT,
    message_id         INTEGER
);
CREATE INDEX IF NOT EXISTS idx_alerts_sent ON alerts(sent_at);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    kind        TEXT NOT NULL,
    detail      TEXT NOT NULL,
    reported_at TEXT
);
CREATE TABLE IF NOT EXISTS stats (
    day        TEXT PRIMARY KEY,
    sent       INTEGER NOT NULL DEFAULT 0,
    errors     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sightings (
    article_id    TEXT PRIMARY KEY,
    keyword       TEXT,
    created_at    TEXT,
    first_seen_at TEXT NOT NULL,
    lag_seconds   REAL,
    boosted_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_sightings_seen ON sightings(first_seen_at);
CREATE TABLE IF NOT EXISTS login_attempts (
    ip  TEXT NOT NULL,
    ts  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts ON login_attempts(ip, ts);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    dt = dt or utcnow()
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def kst(dt: datetime) -> datetime:
    return dt.astimezone(KST)


def connect() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False, timeout=30)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
        # Migration: `via` records which query first surfaced a listing (base keyword or a suffix
        # variant), so we can tell whether extra queries are what actually catch fresh posts.
        cols = {r["name"] for r in _conn.execute("PRAGMA table_info(alerts)")}
        if "via" not in cols:
            _conn.execute("ALTER TABLE alerts ADD COLUMN via TEXT")
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _conn.commit()
    return _conn


def backup_to(path: str) -> str:
    """Consistent copy (SQLite online backup API) for safe-deploy."""
    import sqlite3 as _s
    conn = connect()
    with _lock:
        dest = _s.connect(path)
        try:
            conn.backup(dest)
        finally:
            dest.close()
    return path


def restore_from(path: str) -> None:
    """Replace the live database with a backup. The process must restart afterwards."""
    global _conn
    import os as _os
    dest = str(config.DB_PATH)
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None
        for suffix in ("", "-wal", "-shm"):
            try:
                _os.remove(dest + suffix)
            except FileNotFoundError:
                pass
        src = connect_src = None
        import sqlite3 as _s
        src = _s.connect(path)
        dst = _s.connect(dest)
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
    connect()


@contextmanager
def tx():
    conn = connect()
    with _lock:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def rows(sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
    with _lock:
        return list(connect().execute(sql, tuple(args)).fetchall())


def row(sql: str, args: Iterable[Any] = ()) -> sqlite3.Row | None:
    with _lock:
        return connect().execute(sql, tuple(args)).fetchone()


def execute(sql: str, args: Iterable[Any] = ()) -> int:
    with tx() as conn:
        cur = conn.execute(sql, tuple(args))
        return cur.lastrowid or cur.rowcount


# --- keywords ------------------------------------------------------------

def list_keywords(active_only: bool = False) -> list[sqlite3.Row]:
    sql = "SELECT * FROM keywords"
    if active_only:
        sql += " WHERE active=1"
    return rows(sql + " ORDER BY id ASC")


def get_keyword(kid: int) -> sqlite3.Row | None:
    return row("SELECT * FROM keywords WHERE id=?", (kid,))


def add_keyword(keyword: str, exclude: str = "", regions: str = "",
                price_min: int | None = None, price_max: int | None = None) -> int:
    return execute(
        "INSERT INTO keywords(keyword, exclude, regions, price_min, price_max, active, created_at, send_count) "
        "VALUES(?,?,?,?,?,1,?,0)",
        (keyword, exclude, regions, price_min, price_max, iso()),
    )


def update_keyword(kid: int, **fields) -> None:
    allowed = {"keyword", "exclude", "regions", "price_min", "price_max", "active"}
    sets, args = [], []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k}=?")
            args.append(v)
    if not sets:
        return
    args.append(kid)
    execute(f"UPDATE keywords SET {', '.join(sets)} WHERE id=?", args)


def delete_keyword(kid: int) -> None:
    execute("DELETE FROM keywords WHERE id=?", (kid,))


def bump_send_count(kid: int) -> None:
    execute("UPDATE keywords SET send_count=send_count+1 WHERE id=?", (kid,))


def upsert_keyword_snapshot(k: dict[str, Any]) -> int:
    """Insert/update a keyword from a state snapshot, keeping its id, created_at and send_count.

    A redeploy replaces the whole database, and the previous import re-created every keyword with
    send_count 0, which made each keyword look new (cold start) and produced a backfill burst on
    2026-11-29. The id is kept as well, so seen/alerts keyword_id references stay valid.
    """
    name = str(k.get("keyword") or "").strip()
    if not name:
        return 0
    existing = row("SELECT id FROM keywords WHERE keyword=?", (name,))
    values = (k.get("exclude", ""), k.get("regions", ""), k.get("price_min"), k.get("price_max"),
              int(k.get("active", 1)), k.get("created_at") or iso(), int(k.get("send_count") or 0))
    if existing:
        execute("UPDATE keywords SET exclude=?, regions=?, price_min=?, price_max=?, active=?,"
                " created_at=?, send_count=? WHERE id=?",
                values + (existing["id"],))
        return int(existing["id"])
    kid = k.get("id")
    if kid and not row("SELECT 1 FROM keywords WHERE id=?", (kid,)):
        execute("INSERT INTO keywords(id, keyword, exclude, regions, price_min, price_max, active,"
                " created_at, send_count) VALUES(?,?,?,?,?,?,?,?,?)",
                (int(kid), name) + values)
        return int(kid)
    execute("INSERT INTO keywords(keyword, exclude, regions, price_min, price_max, active,"
            " created_at, send_count) VALUES(?,?,?,?,?,?,?,?)", (name,) + values)
    return int(row("SELECT id FROM keywords WHERE keyword=?", (name,))["id"])


# --- seen / alerts -------------------------------------------------------

def is_seen(article_id: str) -> bool:
    return row("SELECT 1 FROM seen WHERE article_id=?", (article_id,)) is not None


def mark_seen(article_id: str, keyword_id: int | None, keyword: str, created_at: str,
              seen_at: str | None = None) -> None:
    """Record an article as handled. `seen_at` is preserved by a state import so a redeploy
    does not re-stamp the whole set as freshly seen (and extend its 7-day retention)."""
    execute(
        "INSERT OR IGNORE INTO seen(article_id, keyword_id, keyword, created_at, seen_at) VALUES(?,?,?,?,?)",
        (article_id, keyword_id, keyword, created_at, seen_at or iso()),
    )


def prune_seen() -> None:
    cutoff = iso(utcnow() - timedelta(days=config.SEEN_RETENTION_DAYS))
    execute("DELETE FROM seen WHERE seen_at < ?", (cutoff,))


def record_alert(**f) -> int:
    return execute(
        "INSERT INTO alerts(article_id, keyword_id, keyword, title, price, region, article_created_at,"
        " detected_at, sent_at, lag_seconds, photo, status, error, message_id, via)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f.get("article_id"), f.get("keyword_id"), f.get("keyword"), f.get("title"), f.get("price"),
         f.get("region"), f.get("article_created_at"), f.get("detected_at"), f.get("sent_at"),
         f.get("lag_seconds"), f.get("photo", 0), f.get("status", "pending"), f.get("error"),
         f.get("message_id"), f.get("via")),
    )


ALERT_FIELDS = ("article_id", "keyword_id", "keyword", "title", "price", "region",
                "article_created_at", "detected_at", "sent_at", "lag_seconds", "photo",
                "status", "error", "message_id", "via")


def export_alerts(limit: int = 1000) -> list[dict]:
    """Newest alerts, for the state snapshot (the customer's 최근 발송 list must survive a deploy)."""
    cols = ", ".join(ALERT_FIELDS)
    return [dict(r) for r in rows(f"SELECT {cols} FROM alerts ORDER BY id DESC LIMIT ?", (limit,))]


def restore_alerts(items: list[dict]) -> int:
    """Re-insert snapshot alerts. Idempotent: an alert already present (same article and send time) is skipped."""
    cols = ", ".join(ALERT_FIELDS)
    marks = ",".join("?" * len(ALERT_FIELDS))
    done = 0
    for it in reversed(items):                       # oldest first keeps ids ascending
        article, sent = it.get("article_id"), it.get("sent_at")
        if article and row("SELECT 1 FROM alerts WHERE article_id=? AND sent_at IS ?", (article, sent)):
            continue
        execute(f"INSERT INTO alerts({cols}) VALUES({marks})", tuple(it.get(c) for c in ALERT_FIELDS))
        done += 1
    return done


def update_alert(aid: int, **fields) -> None:
    allowed = {"sent_at", "lag_seconds", "photo", "status", "error", "message_id"}
    sets, args = [], []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k}=?")
            args.append(v)
    if not sets:
        return
    args.append(aid)
    execute(f"UPDATE alerts SET {', '.join(sets)} WHERE id=?", args)


def recent_alerts(limit: int = 20) -> list[sqlite3.Row]:
    return rows("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))


def stats_for_day(day: str) -> sqlite3.Row | None:
    return row("SELECT * FROM stats WHERE day=?", (day,))


def bump_stat(day: str, field: str, n: int = 1) -> None:
    assert field in ("sent", "errors")
    execute(f"INSERT INTO stats(day, sent, errors) VALUES(?,0,0) ON CONFLICT(day) DO NOTHING", (day,))
    execute(f"UPDATE stats SET {field}={field}+? WHERE day=?", (n, day))


def alerts_since(ts_iso: str) -> list[sqlite3.Row]:
    return rows("SELECT * FROM alerts WHERE sent_at >= ? ORDER BY id ASC", (ts_iso,))


# --- sightings (first-appearance lag) ------------------------------------

def known_sighting_ids() -> set[str]:
    return {r["article_id"] for r in rows("SELECT article_id FROM sightings")}


def record_sighting(article_id: str, keyword: str, created_at: str | None,
                    lag_seconds: float | None, boosted_at: str | None) -> None:
    execute("INSERT OR IGNORE INTO sightings(article_id, keyword, created_at, first_seen_at,"
            " lag_seconds, boosted_at) VALUES(?,?,?,?,?,?)",
            (article_id, keyword, created_at, iso(), lag_seconds, boosted_at))


def record_sighting_at(article_id: str, keyword: str, created_at: str | None,
                       lag_seconds: float | None, boosted_at: str | None,
                       first_seen_at: str | None) -> None:
    """Same row with the original first_seen_at (state import): re-stamping it at import time
    would make every restored sighting look like it was first seen just now."""
    execute("INSERT OR IGNORE INTO sightings(article_id, keyword, created_at, first_seen_at,"
            " lag_seconds, boosted_at) VALUES(?,?,?,?,?,?)",
            (article_id, keyword, created_at, first_seen_at or iso(), lag_seconds, boosted_at))


def sightings_since(ts_iso: str) -> list[sqlite3.Row]:
    return rows("SELECT * FROM sightings WHERE first_seen_at >= ? ORDER BY first_seen_at ASC", (ts_iso,))


def prune_sightings(days: int = 7) -> None:
    execute("DELETE FROM sightings WHERE first_seen_at < ?", (iso(utcnow() - timedelta(days=days)),))


# --- kv ------------------------------------------------------------------

def kv_get(key: str, default: str | None = None) -> str | None:
    r = row("SELECT value FROM kv WHERE key=?", (key,))
    return r["value"] if r else default


def kv_set(key: str, value: str) -> None:
    execute("INSERT INTO kv(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))


def kv_del(key: str) -> None:
    execute("DELETE FROM kv WHERE key=?", (key,))


# --- admin login throttling ----------------------------------------------
# Kept in the database, not in process memory: the previous in-memory dict could not be read or
# cleared from outside the gunicorn process, so an operator could not tell whether the customer
# was locked out, and only a container restart cleared it.

def login_failures(ip: str, window_sec: int = 600) -> int:
    cutoff = iso(utcnow() - timedelta(seconds=window_sec))
    return int(row("SELECT COUNT(*) AS n FROM login_attempts WHERE ip=? AND ts>=?",
                   (ip, cutoff))["n"])


def note_login_failure(ip: str) -> int:
    execute("INSERT INTO login_attempts(ip, ts) VALUES(?,?)", (ip, iso()))
    # A prune on write keeps the table small without a separate job.
    execute("DELETE FROM login_attempts WHERE ts<?", (iso(utcnow() - timedelta(days=1)),))
    return login_failures(ip)


def clear_login_failures(ip: str | None = None) -> int:
    if ip is None:
        return execute("DELETE FROM login_attempts")
    return execute("DELETE FROM login_attempts WHERE ip=?", (ip,))


def login_attempt_rows(window_sec: int = 600) -> list[sqlite3.Row]:
    cutoff = iso(utcnow() - timedelta(seconds=window_sec))
    return rows("SELECT ip, COUNT(*) AS n, MAX(ts) AS last_ts FROM login_attempts"
                " WHERE ts>=? GROUP BY ip ORDER BY n DESC", (cutoff,))


# --- incidents -----------------------------------------------------------

def add_incident(kind: str, detail: str) -> int:
    return execute("INSERT INTO incidents(ts, kind, detail) VALUES(?,?,?)", (iso(), kind, detail))


def mark_incident_reported(iid: int) -> None:
    execute("UPDATE incidents SET reported_at=? WHERE id=?", (iso(), iid))


def last_incident(kind: str) -> sqlite3.Row | None:
    return row("SELECT * FROM incidents WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,))
