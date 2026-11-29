"""Regressions for the 2026-11-29 incidents.

1. A redeploy replaced the database and the state import re-created every keyword with
   send_count 0, so each keyword looked like a cold start and alerted a backlog of 10-29
   minute old listings. The import now keeps id, created_at and send_count.
2. A keyword that has never alerted only matches listings created after it was added.
3. A bumped (끌올) listing whose original post is old is a repost, not a new listing.
4. A poller that stops cycling must be visible: /healthz answers 503 and the separate stall
   thread raises an incident even though the cycle watchdog (which needs a finished cycle)
   never runs.

    .venv/bin/python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", TMP.name)

from app import config, daangn, db, poller, state  # noqa: E402

config.DATA_DIR = Path(TMP.name)
config.DB_PATH = Path(TMP.name) / "alert.db"
db.connect()


def article(**over):
    now = datetime.now(timezone.utc)
    base = {
        "id": "/kr/buy-sell/test-1/",
        "url": "https://www.daangn.com/kr/buy-sell/test-1/",
        "title": "샤넬 클래식 미디엄",
        "content": "정품",
        "price": 1000000,
        "region": "역삼동",
        "created_at": now.isoformat(timespec="seconds"),
        "created_dt": now,
        "thumbnail": "",
        "boosted_at": None,
    }
    base.update(over)
    return base


class StateImportTests(unittest.TestCase):
    def test_send_count_id_and_created_at_survive(self):
        state.import_state({"keywords": [], "seen": [], "alerts": [], "kv": {}}, replace=True)
        db.execute("DELETE FROM keywords")
        snap = {"keywords": [{"id": 7, "keyword": "샤넬", "exclude": "케이스", "regions": "",
                              "price_min": None, "price_max": None, "active": 1,
                              "created_at": "2026-11-28T12:00:00+00:00", "send_count": 42}],
                "seen": [], "alerts": [], "kv": {}}
        out = state.import_state(snap, replace=True)
        self.assertEqual(out["keywords"], 1)
        kw = db.row("SELECT * FROM keywords WHERE keyword='샤넬'")
        self.assertEqual(kw["send_count"], 42)
        self.assertEqual(kw["id"], 7)
        self.assertEqual(kw["created_at"], "2026-11-28T12:00:00+00:00")

    def test_second_import_updates_in_place(self):
        snap = {"keywords": [{"id": 7, "keyword": "샤넬", "exclude": "", "regions": "",
                              "price_min": None, "price_max": None, "active": 1,
                              "created_at": "2026-11-28T12:00:00+00:00", "send_count": 50}],
                "seen": [], "alerts": [], "kv": {}}
        state.import_state(snap, replace=True)
        kw = db.row("SELECT * FROM keywords WHERE keyword='샤넬'")
        self.assertEqual(kw["send_count"], 50)
        self.assertEqual(len(db.list_keywords()), 1)


class ColdStartTests(unittest.TestCase):
    def setUp(self):
        state.import_state({"keywords": [], "seen": [], "alerts": [], "kv": {}}, replace=True)
        db.execute("DELETE FROM keywords")
        db.execute("DELETE FROM seen")
        self.sent = []
        self.original_send = poller.telegram.send_alert
        self.original_fetch = daangn.fetch_articles

    def tearDown(self):
        poller.telegram.send_alert = self.original_send
        daangn.fetch_articles = self.original_fetch

    def _run(self, articles):
        daangn.fetch_articles = lambda query, timeout=None: [dict(a) for a in articles]
        poller.telegram.send_alert = lambda a, kw, **k: (self.sent.append(a["id"]),
                                                         {"detected_at": datetime.now(timezone.utc),
                                                          "message_id": 1})[1]
        return poller.run_cycle()

    def test_cold_keyword_never_alerts_pre_existing_listings(self):
        db.add_keyword("샤넬")                       # send_count 0, created_at = now
        old = article(id="/kr/buy-sell/old/", created_at=(datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat(timespec="seconds"),
                      created_dt=datetime.now(timezone.utc) - timedelta(minutes=6))
        self._run([old])
        self.assertEqual(self.sent, [], "a listing created before the keyword was added must not alert")

    def test_new_listing_alerts_after_the_same_cold_start(self):
        db.add_keyword("샤넬")
        new = article(id="/kr/buy-sell/new/", created_dt=datetime.now(timezone.utc))
        self._run([new])
        self.assertEqual(self.sent, ["/kr/buy-sell/new/"])

    def test_old_repost_is_skipped_and_marked_seen(self):
        kid = db.add_keyword("샤넬")
        db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        # A genuine bump: created 20 min ago, pushed back up 1 min ago.
        repost = article(id="/kr/buy-sell/repost/",
                         boosted_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds"),
                         created_at=(datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(timespec="seconds"),
                         created_dt=datetime.now(timezone.utc) - timedelta(minutes=20))
        self._run([repost])
        self.assertEqual(self.sent, [])
        self.assertTrue(db.is_seen("/kr/buy-sell/repost/"))

    def test_new_post_with_creation_bump_alerts(self):
        # Daangn stamps boostedAt == createdAt on every new post; that is not a repost.
        kid = db.add_keyword("샤넬")
        db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        created = datetime.now(timezone.utc) - timedelta(minutes=20)
        post = article(id="/kr/buy-sell/new-with-bump/",
                       boosted_at=created.isoformat(timespec="seconds"),
                       created_at=created.isoformat(timespec="seconds"), created_dt=created)
        self._run([post])
        self.assertEqual(self.sent, ["/kr/buy-sell/new-with-bump/"])


class StallTests(unittest.TestCase):
    def setUp(self):
        self.saved_epoch = poller.STATE.last_cycle_epoch
        self.saved_error = poller.STATE.last_error
        self.original_incident = poller.raise_incident
        self.incidents = []
        poller.raise_incident = lambda kind, detail: self.incidents.append((kind, detail))

    def tearDown(self):
        poller.STATE.last_cycle_epoch = self.saved_epoch
        poller.STATE.last_error = self.saved_error
        poller.raise_incident = self.original_incident

    def test_no_cycle_for_too_long_raises_loop_stalled(self):
        poller.STATE.last_cycle_epoch = poller.time.time() - (config.STALL_CYCLE_SEC + 30)
        self.assertTrue(poller.check_stall())
        self.assertEqual(self.incidents[0][0], "loop_stalled")

    def test_recent_cycle_is_not_a_stall(self):
        poller.STATE.last_cycle_epoch = poller.time.time() - 5
        self.assertFalse(poller.check_stall())
        self.assertEqual(self.incidents, [])

    def test_healthz_is_503_when_stalled(self):
        from app import web
        client = web.app.test_client()
        poller.STATE.last_cycle_epoch = poller.time.time() - (config.HEALTH_MAX_AGE_SEC + 10)
        r = client.get("/healthz")
        self.assertEqual(r.status_code, 503)
        self.assertFalse(r.get_json()["ok"])
        poller.STATE.last_cycle_epoch = poller.time.time()
        r = client.get("/healthz")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        self.assertEqual(client.get("/livez").status_code, 200)


if __name__ == "__main__":
    unittest.main()
