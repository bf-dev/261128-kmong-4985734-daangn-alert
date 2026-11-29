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


class SendPath20261129Test(unittest.TestCase):
    """Regressions for the 2026-11-29 seen-set audit.

    Daangn stamps boostedAt == createdAt on every new post, so the repost rule marked ordinary
    listings older than 10 minutes as seen without sending them. On the live DB 683/683
    sightings first seen within 30 minutes had boostedAt == createdAt.
    """

    @classmethod
    def setUpClass(cls):
        from app import config, daangn, db, poller, state
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        state.import_state({"keywords": [], "seen": [], "alerts": [], "kv": {}}, replace=True)
        db.execute("DELETE FROM keywords")
        db.execute("DELETE FROM seen")
        cls.config, cls.daangn, cls.db, cls.poller, cls.state = config, daangn, db, poller, state
        cls.original_fetch = daangn.fetch_articles
        cls.original_send = poller.telegram.send_alert

    @classmethod
    def tearDownClass(cls):
        cls.daangn.fetch_articles = cls.original_fetch
        cls.poller.telegram.send_alert = cls.original_send

    def setUp(self):
        self.sent = []
        self.poller._attempts.clear()
        self.poller._send_fail_streak = 0
        self.poller.STATE.telegram_ok = True
        self.poller.STATE.telegram_rate_limited = 0

    def _art(self, aid, minutes_old, boosted_at="same"):
        from datetime import datetime, timezone
        created = datetime.now(timezone.utc) - timedelta(minutes=minutes_old)
        return {
            "id": aid, "url": "https://www.daangn.com" + aid, "title": "에르메스 린디",
            "content": "정품", "price": 3000000, "region": "역삼동",
            "created_at": created.isoformat(timespec="seconds"), "created_dt": created,
            "thumbnail": "", "boosted_at": created.isoformat(timespec="seconds")
            if boosted_at == "same" else boosted_at,
        }

    def _run(self, articles, keyword="에르메스", send=None):
        def fake_fetch(query, timeout=None):
            return [dict(a) for a in articles] if keyword in query else []
        self.daangn.fetch_articles = fake_fetch
        kid = self.db.add_keyword(keyword)
        self.db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        if send is None:
            def send(a, kw, **k):
                self.sent.append(a["id"])
                return {"detected_at": datetime.now(timezone.utc), "message_id": 1}
        self.poller.telegram.send_alert = send
        return self.poller.run_cycle(), kid

    def test_new_post_with_creation_bump_is_not_a_repost(self):
        """boostedAt == createdAt is what Daangn stamps on every new post; it must still alert."""
        aid = "/kr/buy-sell/hermes-new-20min/"
        self._run([self._art(aid, 20)])
        self.assertIn(aid, self.sent, "a 20-minute-old new post was silently dropped as a repost")

    def test_real_bump_after_creation_is_a_repost(self):
        from datetime import datetime, timezone
        aid = "/kr/buy-sell/hermes-real-bump/"
        art = self._art(aid, 20)
        art["boosted_at"] = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(timespec="seconds")
        self._run([art])
        self.assertNotIn(aid, self.sent)
        self.assertTrue(self.db.is_seen(aid), "a genuine bump must be skipped as a repost")

    def test_failed_send_on_an_old_new_post_is_not_marked_seen(self):
        from app import telegram
        aid = "/kr/buy-sell/hermes-chat-not-found/"
        def fail(a, kw, **k):
            raise telegram.TelegramError("400: Bad Request: chat not found")
        self._run([self._art(aid, 20)], send=fail)
        self.assertFalse(self.db.is_seen(aid), "a failed send must never mark the article seen")
        self.assertEqual(self.poller._attempts.get(aid, 0), 0)

    def test_backlog_flush_drains_more_than_the_cycle_budget(self):
        """20 pending fresh listings go out in one cycle (budget 15) while all are inside 30 min."""
        arts = [self._art("/kr/buy-sell/hermes-flush-%02d/" % i, i) for i in range(20)]
        summary, _kid = self._run(arts)
        self.assertEqual(len(self.sent), 20, "the backlog was not flushed in one cycle")
        self.assertEqual(summary.get("flush"), 20)
        self.assertTrue(all(self.db.is_seen(a["id"]) for a in arts))

    def test_long_flush_refreshes_stall_heartbeat(self):
        """A flush that runs for minutes must keep the stall heartbeat fresh, not fire loop_stalled.

        2026-11-29 11:14:37Z: a 245s flush cycle crossed STALL_CYCLE_SEC (240s) while /healthz
        stayed 200 and every cycle was healthy, so a false loop_stalled incident was written.
        The heartbeat must advance at each send during the flush, not only when the cycle ends.
        """
        stale = self.poller.time.time() - (self.config.STALL_CYCLE_SEC + 30)
        self.poller.STATE.last_cycle_epoch = stale
        seen_epochs = []

        def send(a, kw, **k):
            seen_epochs.append(self.poller.STATE.last_cycle_epoch)
            self.poller.time.sleep(0.005)
            self.sent.append(a["id"])
            return {"detected_at": datetime.now(timezone.utc), "message_id": 1}

        arts = [self._art("/kr/buy-sell/hermes-hb-%02d/" % i, i) for i in range(20)]
        self._run(arts, send=send)
        self.assertEqual(len(seen_epochs), 20)
        self.assertGreater(seen_epochs[0], stale,
                           "the cycle start did not refresh the heartbeat")
        self.assertGreater(seen_epochs[-1], seen_epochs[0],
                           "the heartbeat did not advance during the flush")
        # At the last send the heartbeat is a fraction of a second old, far below the 240s limit,
        # so the monitor thread cannot read a long flush as `loop_stalled`.
        self.assertLess(self.poller.time.time() - seen_epochs[-1], self.config.STALL_CYCLE_SEC)

    def test_aged_out_listing_is_not_flushed(self):
        arts = [self._art("/kr/buy-sell/hermes-flush2-%02d/" % i, i) for i in range(20)]
        old = self._art("/kr/buy-sell/hermes-too-old/", 31)
        summary, _kid = self._run(arts + [old])
        self.assertEqual(len(self.sent), 20)
        self.assertNotIn("/kr/buy-sell/hermes-too-old/", self.sent)
        self.assertFalse(self.db.is_seen("/kr/buy-sell/hermes-too-old/"))

    def test_rate_limit_backs_off_and_retries_without_burning_attempts(self):
        from app import telegram
        aid = "/kr/buy-sell/hermes-429-once/"
        calls = {"n": 0}
        def flaky(a, kw, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise telegram.TelegramRateLimit("429: Too Many Requests: retry after 0", retry_after=0)
            self.sent.append(a["id"])
            return {"detected_at": datetime.now(timezone.utc), "message_id": 2}
        self._run([self._art(aid, 2)], send=flaky)
        self.assertIn(aid, self.sent, "a single 429 must be retried after the backoff, not dropped")
        self.assertEqual(self.poller._attempts.get(aid, 0), 0)
        self.assertTrue(self.db.is_seen(aid))
        self.assertGreaterEqual(self.poller.STATE.telegram_rate_limited, 1)

    def test_persistent_rate_limit_stops_the_cycle_retryably(self):
        from app import telegram
        aid = "/kr/buy-sell/hermes-429-always/"
        def always(a, kw, **k):
            raise telegram.TelegramRateLimit("429: Too Many Requests: retry after 0", retry_after=0)
        self._run([self._art(aid, 2)], send=always)
        self.assertFalse(self.db.is_seen(aid))
        self.assertEqual(self.poller._attempts.get(aid, 0), 0)
        self.assertFalse(self.db.rows("SELECT 1 FROM alerts WHERE article_id=?", (aid,)))
        self.assertTrue(self.poller.STATE.telegram_ok, "a 429 must not flag the bot as broken")
        self.assertEqual(self.poller._send_fail_streak, 0, "a 429 is not a send failure streak")

    def test_state_import_preserves_seen_at(self):
        aid = "/kr/buy-sell/hermes-seen-at/"
        self.state.import_state({"keywords": [], "seen": [
            {"article_id": aid, "keyword_id": 0, "keyword": "에르메스", "created_at": "",
             "seen_at": "2026-11-27T10:00:00+00:00"}], "alerts": [], "kv": {}}, replace=False)
        got = self.db.row("SELECT seen_at FROM seen WHERE article_id=?", (aid,))["seen_at"]
        self.assertEqual(got, "2026-11-27T10:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
