"""Throttle resilience: 429/403 backoff, the adaptive rate limiter, and the breaker.

Regression context (2026-11-29): a wide poll config drew HTTP 429 on every request after
3-4 minutes. The fetcher had no 429 handling, so one burst became `all 162 search requests
failed` and a ~6 minute dark window while every cycle re-fired the whole batch.

    .venv/bin/python -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", TMP.name)

from app import config, daangn, db, poller, throttle  # noqa: E402

config.DATA_DIR = Path(TMP.name)
config.DB_PATH = Path(TMP.name) / "alert.db"
db.connect()

PAYLOAD = json.dumps({"buySellArticles": [
    {"id": "/kr/buy-sell/x-1/", "title": "샤넬 백", "content": "", "price": "10,000원",
     "createdAt": "2026-11-29T00:00:00Z", "region": {"name": "역삼동"}},
]}, ensure_ascii=False).encode("utf-8")


class Resp:
    def __init__(self, status, body=b"{}", headers=None):
        self.status_code = status
        self.content = body
        self.headers = headers or {}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        item = self.responses[min(self.calls - 1, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


class FetchBackoffTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        daangn._quarantine.clear()
        self.original_sleep = daangn._sleep
        self.original_session = daangn.session_for_request
        daangn._sleep = lambda s: self.sleeps.append(s)
        throttle.configure(rate=100.0, threshold=100, pause_sec=1)  # limiter never binds here

    def tearDown(self):
        daangn._sleep = self.original_sleep
        daangn.session_for_request = self.original_session
        throttle.configure()

    def _session(self, responses):
        s = FakeSession(responses)
        daangn.session_for_request = lambda: (s, "direct")
        return s

    def test_429_retries_then_succeeds(self):
        s = self._session([Resp(429, b"", {"Retry-After": "0"}), Resp(200, PAYLOAD)])
        rows = daangn.fetch_articles("샤넬")
        self.assertEqual(s.calls, 2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "/kr/buy-sell/x-1/")
        self.assertEqual(self.sleeps, [0.0], "Retry-After: 0 must be honoured")

    def test_429_bounded_attempts_raise_throttled(self):
        s = self._session([Resp(429)])
        with self.assertRaises(daangn.ThrottledError):
            daangn.fetch_articles("샤넬")
        self.assertEqual(s.calls, config.HTTP_MAX_ATTEMPTS)
        self.assertEqual(len(self.sleeps), config.HTTP_MAX_ATTEMPTS - 1)

    def test_403_is_treated_as_a_throttle(self):
        s = self._session([Resp(403)])
        with self.assertRaises(daangn.ThrottledError):
            daangn.fetch_articles("샤넬")
        self.assertEqual(s.calls, config.HTTP_MAX_ATTEMPTS)

    def test_5xx_retries_then_raises_loader_error(self):
        s = self._session([Resp(503)])
        with self.assertRaises(daangn.LoaderError):
            daangn.fetch_articles("샤넬")
        self.assertEqual(s.calls, config.HTTP_MAX_ATTEMPTS)

    def test_breaker_opens_after_consecutive_throttles_and_short_circuits(self):
        throttle.configure(rate=100.0, threshold=2, pause_sec=60)
        s = self._session([Resp(429)])
        with self.assertRaises(daangn.ThrottledError):
            daangn.fetch_articles("샤넬")
        with self.assertRaises(daangn.ThrottledError):
            daangn.fetch_articles("샤넬")
        self.assertTrue(throttle.breaker().is_open())
        self.assertIsNotNone(throttle.breaker().until_iso())
        calls = s.calls
        with self.assertRaises(daangn.ThrottledError):
            daangn.fetch_articles("샤넬")
        self.assertEqual(s.calls, calls, "an open breaker must not send a request")


class RateLimiterTests(unittest.TestCase):
    def test_halves_on_throttle_and_recovers_slowly(self):
        lim = throttle.RateLimiter(1.6, min_rate=0.1, burst_sec=10, recover_sec=0)
        self.assertAlmostEqual(lim.rate, 1.6, places=3)
        lim.on_throttle()
        self.assertAlmostEqual(lim.rate, 0.8, places=3)
        lim.on_throttle()
        self.assertAlmostEqual(lim.rate, 0.4, places=3)
        lim.on_throttle()
        self.assertAlmostEqual(lim.rate, 0.2, places=3)
        for _ in range(40):
            lim.on_success()
        self.assertLessEqual(lim.rate, 1.6 + 1e-9)
        self.assertGreater(lim.rate, 0.2)

    def test_never_below_min_rate(self):
        lim = throttle.RateLimiter(1.6, min_rate=0.15)
        for _ in range(20):
            lim.on_throttle()
        self.assertGreaterEqual(lim.rate, 0.15)

    def test_recent_counts_only_the_window(self):
        lim = throttle.RateLimiter(1.0)
        lim.on_throttle()
        self.assertEqual(lim.recent(), 1)
        self.assertEqual(lim.recent(0), 0, "a 0 s window sees nothing from the past")

    def test_acquire_spends_burst_then_blocks(self):
        import time as _t
        lim = throttle.RateLimiter(1.0, burst_sec=2)   # capacity 2
        lim.acquire()
        lim.acquire()
        t0 = _t.monotonic()
        lim.acquire()                                   # must wait ~1 s for a token
        self.assertGreater(_t.monotonic() - t0, 0.5)


class BreakerTests(unittest.TestCase):
    def test_success_resets_consecutive(self):
        br = throttle.Breaker(threshold=3, pause_sec=60)
        br.record_throttle()
        br.record_throttle()
        br.record_success()
        br.record_throttle()
        self.assertFalse(br.is_open())
        br.record_throttle()
        br.record_throttle()
        self.assertTrue(br.is_open())

    def test_closes_after_the_pause(self):
        br = throttle.Breaker(threshold=1, pause_sec=0.05)
        br.record_throttle()
        self.assertTrue(br.is_open())
        import time as _t
        _t.sleep(0.08)
        self.assertFalse(br.is_open())
        self.assertIsNone(br.until_iso())


class BackoffTests(unittest.TestCase):
    def test_exponential_with_jitter_bounded(self):
        for attempt, base in ((0, 1.5), (1, 3.0), (2, 6.0)):
            d = throttle.backoff_delay(attempt)
            self.assertGreaterEqual(d, base)
            self.assertLessEqual(d, base * 1.3 + 1e-9)
        self.assertEqual(throttle.backoff_delay(0, retry_after=7.0), 7.0)
        self.assertEqual(throttle.backoff_delay(9), float(config.BACKOFF_MAX_SEC))

    def test_parse_retry_after(self):
        self.assertEqual(throttle.parse_retry_after("5"), 5.0)
        self.assertIsNone(throttle.parse_retry_after(""))
        self.assertIsNone(throttle.parse_retry_after("not-a-date"))


class EgressSpreadTests(unittest.TestCase):
    def setUp(self):
        self.orig = config.PROXIES
        self._orig_session = daangn.session_for_request
        config.PROXIES = ["socks5h://u:p@10.0.0.1:1080", "socks5h://u:p@10.0.0.2:1080"]
        daangn._quarantine.clear()

    def tearDown(self):
        config.PROXIES = self.orig
        daangn._quarantine.clear()

    def test_round_robin_over_all_healthy_egresses(self):
        labels = {daangn.session_for_request()[1] for _ in range(20)}
        self.assertEqual(labels, {"p1", "p2"})
        self.assertEqual(daangn.healthy_egress_count(), 2)

    def test_a_quarantined_egress_is_skipped(self):
        daangn.quarantine("p1")
        labels = {daangn.session_for_request()[1] for _ in range(20)}
        self.assertEqual(labels, {"p2"})
        self.assertEqual(daangn.healthy_egress_count(), 1)
        self.assertIn("p1", daangn.quarantined())

    def test_all_quarantined_still_returns_a_session(self):
        daangn.quarantine("p1")
        daangn.quarantine("p2")
        self.assertEqual(daangn.healthy_egress_count(), 0)
        self.assertIn(daangn.session_for_request()[1], {"p1", "p2"})

    def test_refused_egress_scales_the_rate_to_the_healthy_share(self):
        throttle.configure(rate=4.2, threshold=2, pause_sec=60)
        self.addCleanup(throttle.configure)
        s = FakeSession([Resp(429)])
        daangn.session_for_request = lambda: (s, "p1")
        self.addCleanup(setattr, daangn, "session_for_request", self._orig_session)
        with self.assertRaises(daangn.ThrottledError):
            daangn.fetch_articles("샤넬")
        # 2 egresses configured, one refused: the survivor gets its share, not the full quota
        # (and not the adaptive halving that a single egress would get).
        self.assertAlmostEqual(throttle.limiter().rate, 2.1, places=3,
                               msg="one of two egresses remains: the rate must be its half")
        self.assertIn("p1", daangn.quarantined())
        self.assertFalse(throttle.breaker().is_open())

    def test_expired_quarantine_comes_back(self):
        daangn.quarantine("p1", seconds=-1)
        self.assertEqual(daangn.healthy_egress_count(), 2)
        self.assertEqual(daangn.quarantined(), {})


class HealthzThrottleTests(unittest.TestCase):
    def setUp(self):
        throttle.configure(rate=50.0, threshold=1, pause_sec=120)
        poller.STATE.last_cycle_epoch = __import__("time").time()
        poller.STATE.last_cycle_at = db.iso()

    def tearDown(self):
        throttle.configure()

    def test_healthz_ok_with_throttle_pause(self):
        from app.web import app
        throttle.breaker().record_throttle()
        self.assertTrue(throttle.breaker().is_open())
        c = app.test_client()
        r = c.get("/healthz")
        self.assertEqual(r.status_code, 200, "a throttle pause must not be a 503")
        body = r.get_json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["throttled"])
        self.assertIsNotNone(body["throttledUntil"])
        self.assertIsNone(body["lastError"], "a throttle is not an error")

    def test_cycle_skips_requests_while_breaker_open(self):
        throttle.breaker().record_throttle()
        calls = []
        original = daangn.fetch_articles
        daangn.fetch_articles = lambda q, timeout=None: calls.append(q) or []
        try:
            summary = poller.run_cycle()
        finally:
            daangn.fetch_articles = original
        self.assertEqual(calls, [], "no request may go out while the breaker is open")
        self.assertTrue(summary.get("throttled"))
        self.assertGreaterEqual(poller.cycle_age_seconds(), 0)
        self.assertLess(poller.cycle_age_seconds(), 5, "the cycle clock must stay fresh")


if __name__ == "__main__":
    unittest.main()
