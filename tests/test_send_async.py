"""SEND_ASYNC (1.9.4): a cycle's sends run on a sender thread while the next cycle fetches.

The next cycle must join the previous batch before choosing candidates, so a listing that is
still being sent is never sent twice, and a send still finishing does not lose the listing.
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", TMP.name)


class SendAsyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import config, daangn, db, poller, telegram
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert-async.db"
        db._conn = None
        db.connect()
        cls.config, cls.daangn, cls.db, cls.poller, cls.telegram = config, daangn, db, poller, telegram
        cls.orig_fetch = daangn.fetch_articles
        cls.orig_send = telegram.send_alert
        cls.orig_async = config.SEND_ASYNC

    @classmethod
    def tearDownClass(cls):
        cls.daangn.fetch_articles = cls.orig_fetch
        cls.telegram.send_alert = cls.orig_send
        cls.config.SEND_ASYNC = cls.orig_async
        cls.poller._join_sender(5)
        TMP.cleanup()

    def test_pipelined_send_no_duplicate(self):
        now = datetime.now(timezone.utc)
        listing = {
            "id": "/kr/buy-sell/async-hermes-1/", "url": "https://www.daangn.com/kr/buy-sell/async-hermes-1/",
            "title": "에르메스 로퍼 새상품", "content": "", "price": 195000, "region": "중앙동",
            "created_at": now.isoformat(timespec="seconds"), "created_dt": now - timedelta(seconds=40),
            "thumbnail": "", "boosted_at": None,
        }
        self.daangn.fetch_articles = lambda q, timeout=None: [dict(listing)] if "에르메스" in q else []
        kid = self.db.add_keyword("에르메스", "", "", None, None)
        self.db.execute("UPDATE keywords SET send_count=3 WHERE id=?", (kid,))
        release = threading.Event()
        sent = []

        def slow_send(article, keyword, **k):
            release.wait(5)          # the send is still in flight when the next cycle starts
            sent.append(article["id"])
            return {"detected_at": datetime.now(timezone.utc), "message_id": 4242}

        self.telegram.send_alert = slow_send
        self.config.SEND_ASYNC = True
        s1 = self.poller.run_cycle()
        self.assertEqual(s1.get("send_queued"), 1)          # handed to the sender thread
        self.assertFalse(sent)                              # run_cycle did not wait for it
        threading.Timer(0.3, release.set).start()
        s2 = self.poller.run_cycle()                        # joins the in-flight batch first
        self.poller._join_sender(5)
        self.assertEqual(sent, [listing["id"]])             # sent exactly once
        self.assertFalse(s2.get("send_queued"))
        self.assertTrue(self.db.is_seen(listing["id"]))
        rows = self.db.rows("SELECT status, message_id FROM alerts WHERE article_id=?", (listing["id"],))
        self.assertEqual([(r["status"], r["message_id"]) for r in rows], [("sent", 4242)])


if __name__ == "__main__":
    unittest.main()
