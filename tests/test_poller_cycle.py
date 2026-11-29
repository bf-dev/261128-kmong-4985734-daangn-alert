"""A real cycle must run end to end with the search layer stubbed.

This is the regression test for 2026-11-29: a local variable named `pool` shadowed the module's
`pool()` executor, so every cycle died with "TypeError: 'list' object is not callable" while
/healthz kept answering 200 and the app looked alive for an hour.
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


class CycleSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import config, daangn, db, poller
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        db.connect()
        cls.config, cls.daangn, cls.db, cls.poller = config, daangn, db, poller
        cls.original = daangn.fetch_articles

    @classmethod
    def tearDownClass(cls):
        cls.daangn.fetch_articles = cls.original
        TMP.cleanup()

    def test_cycle_runs_and_alerts(self):
        fresh = {
            "id": "/kr/buy-sell/chanel-test-1/", "url": "https://www.daangn.com/kr/buy-sell/chanel-test-1/",
            "title": "샤넬 클래식 미디엄", "content": "정품", "price": 1000000, "region": "역삼동",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "created_dt": datetime.now(timezone.utc) - timedelta(seconds=30),
            "thumbnail": "", "boosted_at": None,
        }
        seen_queries = []

        def fake_fetch(query, timeout=None):
            # The base query only runs every BASE_EVERY cycles, so return the listing for any
            # query that contains the keyword; this also covers the variant windows.
            seen_queries.append(query)
            return [dict(fresh)] if "샤넬" in query else []

        self.daangn.fetch_articles = fake_fetch
        kid = self.db.add_keyword("샤넬", "", "", None, None)
        # Established keyword: a keyword with send_count 0 is cold and only matches listings
        # created after it was added (test_state_and_stall covers that rule).
        self.db.execute("UPDATE keywords SET send_count=3 WHERE id=?", (kid,))
        sent = []
        def fake_send(article, keyword, **k):
            sent.append((article["id"], keyword))
            return {"detected_at": datetime.now(timezone.utc), "message_id": 999}
        self.poller.telegram.send_alert = fake_send

        summary = self.poller.run_cycle()
        self.assertGreaterEqual(summary["keywords"], 1)
        self.assertTrue(seen_queries, "no search requests were issued")
        self.assertTrue(any(q.startswith("샤넬") for q in seen_queries), "base query never issued")
        self.assertEqual(summary["fetch_errors"], 0)
        self.assertTrue(sent, "the matching listing was not sent")

    def _run_with_failing_send(self, exc, article_id):
        from app import telegram
        fresh = {
            "id": article_id, "url": "https://www.daangn.com" + article_id,
            "title": "구찌 마몬트", "content": "정품", "price": 700000, "region": "역삼동",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "created_dt": datetime.now(timezone.utc) - timedelta(seconds=30),
            "thumbnail": "", "boosted_at": None,
        }

        def fake_fetch(query, timeout=None):
            return [dict(fresh)] if "구찌" in query else []

        self.daangn.fetch_articles = fake_fetch
        kid = self.db.add_keyword("구찌", "", "", None, None)
        self.db.execute("UPDATE keywords SET send_count=3 WHERE id=?", (kid,))

        def failing_send(article, keyword, **k):
            raise exc

        self.poller.telegram.send_alert = failing_send
        self.poller._attempts.clear()
        self.poller._send_fail_streak = 0
        self.poller.STATE.telegram_ok = True  # as set by a successful getMe at boot
        summary = self.poller.run_cycle()
        return summary

    def test_chat_unreachable_keeps_article_pending_and_retryable(self):
        from app import telegram
        aid = "/kr/buy-sell/gucci-unreachable-1/"
        self._run_with_failing_send(
            telegram.TelegramError("403: Forbidden: bot can't initiate conversation with a user"), aid)
        # Not marked seen: it must be eligible again on the next cycle.
        self.assertFalse(self.db.is_seen(aid), "a 403 chat error must not mark the post as sent")
        # No permanent attempt cap consumed, so it keeps retrying until the chat works.
        self.assertEqual(self.poller._attempts.get(aid, 0), 0,
                         "a chat-unreachable error must not burn the per-article attempt budget")
        row = self.db.rows("SELECT status FROM alerts WHERE article_id=? ORDER BY id DESC LIMIT 1", (aid,))
        self.assertEqual(row[0]["status"], "error")
        self.assertTrue(self.poller.STATE.telegram_ok,
                        "a destination-chat error must not flag the bot itself as unhealthy")

    def test_generic_send_error_still_counts_toward_cap(self):
        from app import telegram
        aid = "/kr/buy-sell/gucci-generic-1/"
        self._run_with_failing_send(telegram.TelegramError("400: Bad Request: can't parse entities"), aid)
        self.assertFalse(self.db.is_seen(aid))
        self.assertEqual(self.poller._attempts.get(aid, 0), 1,
                         "an article-specific error must count toward the retry cap")


if __name__ == "__main__":
    unittest.main()
