"""Region feed (app/feed.py): the recency discovery path.

The keyword search is relevance-ranked and ignores paging/sort (measured 2026-11-29), so the
per-구 buy-sell feed is the only source that surfaces brand-new listings. These tests pin the
parser (SSR page shape, "]" inside a title), the cookie format Daangn expects, the rotation of
the sweep and the poller integration (feed listings reaching a keyword without any search hit).
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", TMP.name)


def page(articles):
    """A minimal /kr/buy-sell/ page: the SSR payload shape the feed parser slices out."""
    payload = {
        "hasListData": True, "keyword": "", "buySellArticles": articles, "productAds": [],
        "searchRegion": {"id": "144", "name": "송천동"},
    }
    return ('<html><script>window.__remixContext = {"state":{"loaderData":{'
            '"routes/_buy-sell-shell":' + json.dumps(payload, ensure_ascii=False) +
            '}}};</script></html>')


def art(slug, title, age_s=60, region="미아동"):
    now = datetime.now(timezone.utc)
    created = (now - timedelta(seconds=age_s)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {"id": f"/kr/buy-sell/{slug}/", "href": f"/kr/buy-sell/{slug}/", "title": title,
            "content": "정품", "price": "250000", "status": "Ongoing",
            "createdAt": created, "boostedAt": created, "region": {"name": region}}



class FeedUrlTest(unittest.TestCase):
    """The sweep must request the feed's final URL, never the /kr/buy-sell/ redirect.

    2026-11-29: /kr/buy-sell/ 301s to /kr/search/buy-sell/ on a separate CloudFront
    behaviour whose WAF rule answers a 0-byte 429 to some egresses (external-2/external-8)
    while the same IP is served 200 by the direct path. One redirect hop per region is also
    one wasted request out of the 3 req/s budget.
    """

    def test_feed_url_is_the_direct_search_path(self):
        from app import config
        self.assertIn("/kr/search/buy-sell/", config.FEED_URL)
        self.assertNotIn("daangn.com/kr/buy-sell/", config.FEED_URL)

class FeedParseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import feed
        cls.feed = feed

    def test_parse_basic(self):
        html = page([art("a1", "스톤아일랜드 멤브라나"), art("a2", "몽클레르 마야프")])
        rows = self.feed.parse_feed_html(html)
        self.assertEqual([r["id"] for r in rows], ["/kr/buy-sell/a1/", "/kr/buy-sell/a2/"])
        self.assertEqual(rows[0]["title"], "스톤아일랜드 멤브라나")
        self.assertEqual(rows[0]["price"], 250000)
        self.assertEqual(rows[0]["region"], "미아동")
        self.assertIsNotNone(rows[0]["created_dt"])

    def test_bracket_inside_title_is_not_the_end(self):
        # The fast path looks for '],"productAds"'; a title with ']' must not truncate the array.
        html = page([art("b1", "[정품] 스톤아일랜드 ] 크링클랩스"), art("b2", "두번째")])
        rows = self.feed.parse_feed_html(html)
        self.assertEqual(len(rows), 2)
        self.assertIn("]", rows[0]["title"])

    def test_missing_array_is_a_schema_error(self):
        from app import daangn
        with self.assertRaises(daangn.SchemaError):
            self.feed.parse_feed_html("<html>blocked</html>")

    def test_region_cookie_is_daangn_format(self):
        import base64
        raw = base64.b64decode(self.feed.region_cookie(144, "송천동")).decode()
        self.assertEqual(json.loads(raw), {"regionId": "144", "regionName": "송천동", "countryCode": "kr"})

    def test_pick_due_sweeps_never_seen_first(self):
        self.feed._regions = [{"id": i, "name": f"동{i}", "gu": "구"} for i in range(5)]
        try:
            due = self.feed.pick_due({}, 3, now_ts=1000)
            self.assertEqual([r["id"] for r in due], [0, 1, 2])
            due = self.feed.pick_due({"0": {"t": 900, "y": 0}}, 10, now_ts=1000)
            self.assertEqual([r["id"] for r in due], [1, 2, 3, 4])
        finally:
            self.feed._regions = None

    def test_pick_due_revisits_hot_regions_first(self):
        self.feed._regions = [{"id": i, "name": f"동{i}", "gu": "구"} for i in range(3)]
        try:
            now = 10000
            stats = {"0": {"t": now - 600, "y": 0}, "1": {"t": now - 600, "y": 5},
                     "2": {"t": now - 200, "y": 20}}
            # cold (7200s) is not due after 600s; y=5 (360s) and y=20 (180s) are, by due order
            due = self.feed.pick_due(stats, 5, now_ts=now)
            self.assertEqual([r["id"] for r in due], [1, 2])
            # nothing due at all: the soonest-due region is still swept, the queue never idles
            all_stamped = {str(i): {"t": now, "y": 0} for i in range(3)}
            all_stamped["2"] = {"t": now - 60, "y": 0}
            due = self.feed.pick_due(all_stamped, 1, now_ts=now)
            self.assertEqual([r["id"] for r in due], [2])
        finally:
            self.feed._regions = None

    def test_revisit_sec_is_monotonic(self):
        self.assertGreater(self.feed.revisit_sec(0), self.feed.revisit_sec(1))
        self.assertGreater(self.feed.revisit_sec(1), self.feed.revisit_sec(3))
        self.assertGreaterEqual(self.feed.revisit_sec(3), self.feed.revisit_sec(8))
        self.assertEqual(self.feed.revisit_sec(8), 180)


class RevisitCeilingTest(unittest.TestCase):
    """The cold revisit ceiling must sit inside the alert window.

    A region is only re-swept every revisit interval, so a feed-only listing posted just after
    its previous sweep is first seen up to one interval later. If the ceiling is at/over
    ALERT_MAX_AGE_MIN the listing is first seen after the cap and dropped (2026-11-29:
    FEED_REVISIT_MAX_SEC=2700 with ALERT_MAX_AGE_MIN=30 dropped a 부전제1동 listing). The
    setting must not silently reopen that gap.
    """

    def test_default_ceiling_is_inside_the_alert_cap(self):
        from app import config, feed
        self.assertLess(config.FEED_REVISIT_MAX_SEC, config.ALERT_MAX_AGE_SEC)
        safe = config.ALERT_MAX_AGE_SEC - config.FEED_REVISIT_SAFETY_SEC
        self.assertLessEqual(feed.revisit_sec(0), safe,
                             "cold revisit can outlast the alert cap minus the safety margin")
        self.assertIsNone(config.feed_revisit_warning())

    def test_hot_and_warm_tiers_are_not_slowed(self):
        # The ceiling only bounds the cold tier; the yield-adaptive tiers that keep hot 동 fresh
        # stay exactly where they were.
        from app import feed
        self.assertEqual(feed.revisit_sec(8), 180)
        self.assertEqual(feed.revisit_sec(3), 360)
        self.assertEqual(feed.revisit_sec(1), 1200)

    def test_misconfigured_ceiling_is_clamped_and_reported(self):
        from app import config, feed
        orig = config.FEED_REVISIT_MAX_SEC
        try:
            config.FEED_REVISIT_MAX_SEC = config.ALERT_MAX_AGE_SEC + 900   # the old 2700 case
            ceiling = config.feed_revisit_ceiling()
            self.assertLess(ceiling, config.ALERT_MAX_AGE_SEC,
                            "ceiling must stay under the alert cap")
            self.assertEqual(feed.revisit_sec(0), ceiling,
                             "a bad FEED_REVISIT_MAX_SEC must be clamped, not honoured")
            self.assertIsNotNone(config.feed_revisit_warning(),
                                 "a revisit ceiling past the alert cap must be reported")
        finally:
            config.FEED_REVISIT_MAX_SEC = orig


class FeedCycleTest(unittest.TestCase):
    """A cycle with no search hit at all still alerts when the feed carries the listing."""

    @classmethod
    def setUpClass(cls):
        from app import config, daangn, db, feed, poller
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        db.connect()
        cls.config, cls.daangn, cls.db, cls.poller, cls.feed = config, daangn, db, poller, feed
        cls.orig_fetch = daangn.fetch_articles
        cls.orig_region = feed.fetch_region
        cls.orig_send = poller.telegram.send_alert
        cls.orig_enabled = config.FEED_ENABLED
        cls.orig_per_cycle = config.FEED_REGIONS_PER_CYCLE

    @classmethod
    def tearDownClass(cls):
        cls.daangn.fetch_articles = cls.orig_fetch
        cls.feed.fetch_region = cls.orig_region
        cls.poller.telegram.send_alert = cls.orig_send
        # Leave the feed off for the other suites: they stub the search layer only.
        cls.config.FEED_ENABLED = cls.orig_enabled
        cls.config.FEED_REGIONS_PER_CYCLE = cls.orig_per_cycle
        cls.feed._regions = None

    def test_feed_only_listing_is_alerted_and_attributed(self):
        # No keyword query ever returns the listing (the measured real-world case).
        self.daangn.fetch_articles = lambda query, timeout=None: []
        rows = [dict(r) for r in [
            {"id": "/kr/buy-sell/feed-1/", "url": "https://www.daangn.com/kr/buy-sell/feed-1/",
             "title": "스톤아일랜드 멤브라나 TC M", "content": "정품", "price": 250000,
             "status": "Ongoing", "region": "송천동",
             "created_at": (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(timespec="seconds"),
             "created_dt": datetime.now(timezone.utc) - timedelta(minutes=3),
             "thumbnail": "", "boosted_at": None},
            {"id": "/kr/buy-sell/feed-2/", "url": "https://www.daangn.com/kr/buy-sell/feed-2/",
             "title": "나이키 운동화", "content": "", "price": 50000, "status": "Ongoing",
             "region": "미아동",
             "created_at": (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat(timespec="seconds"),
             "created_dt": datetime.now(timezone.utc) - timedelta(minutes=3),
             "thumbnail": "", "boosted_at": None},
        ]]
        self.feed.fetch_region = lambda region, timeout=None: list(rows)
        self.feed._regions = [{"id": 144, "name": "송천동", "gu": "강북구"}]
        self.config.FEED_ENABLED = True
        self.config.FEED_REGIONS_PER_CYCLE = 1
        kid = self.db.add_keyword("스톤아일랜드", "", "", None, None)
        self.db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        sent = []

        def fake_send(article, keyword, **k):
            sent.append((article["id"], keyword))
            return {"detected_at": datetime.now(timezone.utc), "message_id": 4242}
        self.poller.telegram.send_alert = fake_send

        summary = self.poller.run_cycle()
        ids = [s[0] for s in sent]
        self.assertIn("/kr/buy-sell/feed-1/", ids, "the feed-only listing was not alerted")
        self.assertNotIn("/kr/buy-sell/feed-2/", ids, "an off-keyword feed listing was alerted")
        self.assertGreaterEqual(summary.get("feed_matched", 0), 1)
        row = self.db.row("SELECT via, keyword FROM alerts WHERE article_id=? ORDER BY id DESC",
                          ("/kr/buy-sell/feed-1/",))
        self.assertEqual(row["via"], "feed")
        self.assertEqual(row["keyword"], "스톤아일랜드")

    def test_old_feed_listing_is_not_alerted(self):
        self.daangn.fetch_articles = lambda query, timeout=None: []
        old = datetime.now(timezone.utc) - timedelta(minutes=45)
        self.feed.fetch_region = lambda region, timeout=None: [{
            "id": "/kr/buy-sell/feed-old/", "url": "https://www.daangn.com/kr/buy-sell/feed-old/",
            "title": "샤넬 클래식", "content": "", "price": 900000, "status": "Ongoing",
            "region": "역삼동", "created_at": old.isoformat(timespec="seconds"), "created_dt": old,
            "thumbnail": "", "boosted_at": None}]
        self.feed._regions = [{"id": 144, "name": "송천동", "gu": "강북구"}]
        kid = self.db.add_keyword("샤넬", "", "", None, None)
        self.db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        sent = []
        self.poller.telegram.send_alert = lambda a, k, **kw: sent.append(a["id"]) or {
            "detected_at": datetime.now(timezone.utc), "message_id": 1}
        self.poller.run_cycle()
        self.assertNotIn("/kr/buy-sell/feed-old/", sent)

    def test_feed_duplicate_across_regions_alerted_once(self):
        # Streaming filters each region as it arrives; an article that shows up in two regions'
        # feeds must still be kept (and alerted) exactly once.
        self.daangn.fetch_articles = lambda query, timeout=None: []
        now = datetime.now(timezone.utc)
        created = (now - timedelta(minutes=2)).isoformat(timespec="seconds")
        shared = {"id": "/kr/buy-sell/feed-dup-x/", "url": "", "title": "루이비통 스피디25",
                  "content": "", "price": 100000, "status": "Ongoing", "region": "송천동",
                  "created_at": created, "created_dt": now - timedelta(minutes=2),
                  "thumbnail": "", "boosted_at": None}
        junk = {"id": "/kr/buy-sell/feed-junk-x/", "url": "", "title": "나이키 운동화",
                "content": "", "price": 1, "status": "Ongoing", "region": "송천동",
                "created_at": created, "created_dt": now - timedelta(minutes=2),
                "thumbnail": "", "boosted_at": None}
        self.feed.fetch_region = lambda region, timeout=None: (
            [dict(shared), dict(junk)] if region["id"] == 1 else [dict(shared)])
        self.feed._regions = [{"id": 1, "name": "송천동", "gu": "강북구"},
                              {"id": 2, "name": "미아동", "gu": "강북구"}]
        self.config.FEED_ENABLED = True
        self.config.FEED_REGIONS_PER_CYCLE = 2
        kid = self.db.add_keyword("루이비통", "", "", None, None)
        self.db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        sent = []
        self.poller.telegram.send_alert = lambda a, k, **kw: sent.append(a["id"]) or {
            "detected_at": datetime.now(timezone.utc), "message_id": 1}
        summary = self.poller.run_cycle()
        self.assertEqual(sent.count("/kr/buy-sell/feed-dup-x/"), 1,
                         "a listing seen in two region feeds was alerted more than once")
        self.assertEqual(summary.get("feed_matched"), 1)
        # 1.9.5: the region that produced the brand hit is stamped warm ("h"), the other is not.
        stats = self.feed.load_stats()
        self.assertIn("h", stats["1"])
        self.assertNotIn("h", stats["2"])


    def test_late_feed_listing_recorded_as_sighting_not_alerted(self):
        # 1.9.4: a brand listing first found past the cap is not alerted, but leaves a sighting
        # (lag > cap, under the keyword it names) so a miss audit can tell "late" from "unlisted".
        self.daangn.fetch_articles = lambda query, timeout=None: []
        late = datetime.now(timezone.utc) - timedelta(minutes=41)
        self.feed.fetch_region = lambda region, timeout=None: [{
            "id": "/kr/buy-sell/feed-late-1/", "url": "", "title": "에르메스 오 드 오랑쥬 세트",
            "content": "", "price": 40000, "status": "Ongoing", "region": "인계동",
            "created_at": late.isoformat(timespec="seconds"), "created_dt": late,
            "thumbnail": "", "boosted_at": None}]
        self.feed._regions = [{"id": 1291, "name": "인계동", "gu": "수원시 팔달구"}]
        self.config.FEED_ENABLED = True
        self.config.FEED_REGIONS_PER_CYCLE = 1
        kid = self.db.add_keyword("에르메스", "", "", None, None)
        self.db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        sent = []
        self.poller.telegram.send_alert = lambda a, k, **kw: sent.append(a["id"]) or {
            "detected_at": datetime.now(timezone.utc), "message_id": 1}
        self.poller.run_cycle()
        self.assertNotIn("/kr/buy-sell/feed-late-1/", sent)
        row = self.db.row("SELECT keyword, lag_seconds FROM sightings WHERE article_id=?",
                          ("/kr/buy-sell/feed-late-1/",))
        self.assertIsNotNone(row, "a late feed listing left no sighting")
        self.assertEqual(row["keyword"], "에르메스")
        self.assertGreater(row["lag_seconds"], 1800)


class DormantTierTest(unittest.TestCase):
    """1.9.4: only a region whose last feed held no fresh listing at all gets the longer interval."""

    def setUp(self):
        from app import config, feed
        self.config, self.feed = config, feed
        self.orig = (config.FEED_DORMANT_FRESH_MAX, config.FEED_DORMANT_REVISIT_SEC)

    def tearDown(self):
        self.config.FEED_DORMANT_FRESH_MAX, self.config.FEED_DORMANT_REVISIT_SEC = self.orig

    def test_disabled_by_default(self):
        self.config.FEED_DORMANT_REVISIT_SEC = 0
        self.assertEqual(self.feed.revisit_sec(0, 0), self.feed.revisit_sec(0))

    def test_dormant_only_when_feed_was_quiet(self):
        self.config.FEED_DORMANT_FRESH_MAX = 0
        self.config.FEED_DORMANT_REVISIT_SEC = 2400
        ceiling = self.config.feed_revisit_ceiling()
        self.assertEqual(self.feed.revisit_sec(0, 0), 2400)
        self.assertEqual(self.feed.revisit_sec(0, 1), ceiling)       # any fresh listing: normal
        self.assertEqual(self.feed.revisit_sec(0, None), ceiling)    # unknown (failed fetch): normal
        self.assertEqual(self.feed.revisit_sec(1, 0), 1200)          # brand hits win
        self.assertEqual(self.feed.revisit_sec(8, 0), 180)

    def test_pick_due_uses_feed_activity(self):
        self.config.FEED_DORMANT_FRESH_MAX = 0
        self.config.FEED_DORMANT_REVISIT_SEC = 2400
        self.feed._regions = [{"id": 1, "name": "quiet", "gu": "g"}, {"id": 2, "name": "busy", "gu": "g"}]
        try:
            now = 100000.0
            stats = {"1": {"t": now - 1700, "y": 0, "f": 0}, "2": {"t": now - 1700, "y": 0, "f": 4}}
            due = [r["id"] for r in self.feed.pick_due(stats, 1, now)]
            self.assertEqual(due, [2])
        finally:
            self.feed._regions = None



class FeedStatsPersistTest(unittest.TestCase):
    """1.9.4: the sweep queue survives a redeploy (state import), keeping the newer sweep."""

    @classmethod
    def setUpClass(cls):
        from app import config, db, feed, state
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        db.connect()
        cls.db, cls.feed, cls.state = db, feed, state

    def setUp(self):
        self.db.kv_set("feed_stats", "{}")

    def test_import_restores_queue_and_keeps_newer_live_entry(self):
        # The new container already swept region 2 after the snapshot was taken.
        self.feed.save_stats({"2": {"t": 2000, "y": 0, "f": 4}})
        snap = {"keywords": [], "seen": [], "alerts": [],
                "kv": {"feed_stats": json.dumps({"1": {"t": 1000, "y": 3, "f": 9},
                                                 "2": {"t": 1500, "y": 9, "f": 9},
                                                 "bad": "x"})}}
        out = self.state.import_state(snap)
        self.assertEqual(out.get("feed_stats"), 1)
        stats = self.feed.load_stats()
        self.assertEqual(stats["1"], {"t": 1000, "y": 3, "f": 9})
        self.assertEqual(stats["2"]["t"], 2000)
        self.assertNotIn("bad", stats)

    def test_export_carries_queue(self):
        self.feed.save_stats({"7": {"t": 123, "y": 1}})
        kv = self.state.export_state()["kv"]
        self.assertEqual(json.loads(kv["feed_stats"]), {"7": {"t": 123, "y": 1}})

    def test_merge_ignores_garbage(self):
        self.assertEqual(self.feed.merge_stats("not json"), 0)
        self.assertEqual(self.feed.merge_stats([1, 2]), 0)
        self.assertEqual(self.feed.merge_stats({"1": {"t": 0}}), 0)


class WarmRegionTest(unittest.TestCase):
    """1.9.5: a region with a recent brand hit never goes dormant (night-time cap overrun)."""

    def setUp(self):
        from app import config, feed
        self.config, self.feed = config, feed
        self.orig = (config.FEED_DORMANT_FRESH_MAX, config.FEED_DORMANT_REVISIT_SEC, config.FEED_WARM_SEC)
        config.FEED_DORMANT_FRESH_MAX = 4
        config.FEED_DORMANT_REVISIT_SEC = 3600
        config.FEED_WARM_SEC = 86400

    def tearDown(self):
        (self.config.FEED_DORMANT_FRESH_MAX, self.config.FEED_DORMANT_REVISIT_SEC,
         self.config.FEED_WARM_SEC) = self.orig
        self.feed._regions = None

    def test_warm_region_stays_under_ceiling(self):
        ceiling = self.config.feed_revisit_ceiling()
        self.assertEqual(self.feed.revisit_sec(0, 2), 3600)
        self.assertEqual(self.feed.revisit_sec(0, 2, warm=True), ceiling)
        self.assertEqual(self.feed.revisit_sec(1, 0, warm=True), 1200)

    def test_is_warm_window(self):
        now = 1_000_000.0
        self.assertTrue(self.feed.is_warm(now - 3600, now))
        self.assertFalse(self.feed.is_warm(now - 90000, now))
        self.assertFalse(self.feed.is_warm(None, now))
        self.config.FEED_WARM_SEC = 0
        self.assertFalse(self.feed.is_warm(now - 10, now))

    def test_pick_due_prefers_warm_over_quiet_at_night(self):
        # Night: both regions have a quiet feed (f <= 4, y == 0). The one with a brand hit 5 h
        # ago (방배동-like) is due at the ceiling; the never-hit one waits for the dormant hour.
        self.feed._regions = [{"id": 1, "name": "quiet", "gu": "g"}, {"id": 2, "name": "warm", "gu": "g"}]
        now = 1_000_000.0
        stats = {"1": {"t": now - 1700, "y": 0, "f": 2},
                 "2": {"t": now - 1600, "y": 0, "f": 2, "h": now - 5 * 3600}}
        due = [r["id"] for r in self.feed.pick_due(stats, 1, now)]
        self.assertEqual(due, [2])
        self.assertEqual(self.feed.QUEUE["warm"], 1)
        self.assertEqual(self.feed.QUEUE["dormant"], 1)


class WarmMergeTest(unittest.TestCase):
    """1.9.5: the brand-hit time survives imports as the max of both sides."""

    @classmethod
    def setUpClass(cls):
        from app import config, db, feed
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        db.connect()
        cls.db, cls.feed = db, feed

    def setUp(self):
        self.db.kv_set("feed_stats", "{}")

    def test_h_only_seed_merges_into_live_entry(self):
        self.feed.save_stats({"5": {"t": 2000, "y": 0, "f": 1}})
        self.assertEqual(self.feed.merge_stats({"5": {"h": 1500}, "6": {"h": 1500}}), 1)
        stats = self.feed.load_stats()
        self.assertEqual(stats["5"], {"t": 2000, "y": 0, "f": 1, "h": 1500})
        self.assertNotIn("6", stats)      # no live entry: a bare seed creates nothing

    def test_newer_sweep_keeps_newer_h(self):
        self.feed.save_stats({"5": {"t": 1000, "y": 0, "f": 1, "h": 900}})
        self.feed.merge_stats({"5": {"t": 2000, "y": 0, "f": 0}})
        self.assertEqual(self.feed.load_stats()["5"]["h"], 900)
        self.feed.merge_stats({"5": {"t": 1500, "h": 1800}})
        self.assertEqual(self.feed.load_stats()["5"], {"t": 2000, "y": 0, "f": 0, "h": 1800})


if __name__ == "__main__":
    unittest.main()
