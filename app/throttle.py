"""Rate control for Daangn's public search endpoint.

Measured 2026-11-29 on our server egress:
  * ~1.4 req/s average is clean for hours (the 1.4.0 config: 72-90 requests per ~59 s);
  * ~6 req/s sustained draws HTTP 429 on every request after 3-4 minutes;
  * a 48 s burst at concurrency 24 was clean, so the limit is on sustained rate.
Without backoff a 429 burst became "all 162 search requests failed" and a ~6 minute dark
window, because every cycle re-fired the whole batch and the allowance never recovered.

Three pieces:
  * RateLimiter - a token bucket. It caps the *average* rate (with a short burst allowance,
    so the proven 1.4.0 cycle is not slowed), halves the rate when Daangn throttles, and
    recovers it slowly after a clean stretch.
  * Breaker - after BREAKER_THRESHOLD consecutive throttled requests, stop sending for
    BREAKER_PAUSE_SEC. Cycles keep completing (cheap and empty) so /healthz stays ok and a
    throttle burst never reads as a site change.
  * backoff_delay - exponential with jitter, honouring Retry-After when present.
"""
import random
import threading
import time
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


class RateLimiter:
    def __init__(self, rate: float, min_rate: float = 0.1, burst_sec: float = 40.0,
                 recover_sec: float = 60.0, recover_step: float = 0.05,
                 recent_window: float = 300.0) -> None:
        self.base_rate = max(0.01, float(rate))
        self.min_rate = max(0.01, float(min_rate))
        self.capacity = max(1.0, self.base_rate * float(burst_sec))
        self.recover_sec = float(recover_sec)
        self.recover_step = float(recover_step)
        self.recent_window = float(recent_window)
        self._lock = threading.Lock()
        self._rate = self.base_rate
        self._tokens = self.capacity
        self._last = time.monotonic()
        self._last_throttle = 0.0
        self._throttles: deque[float] = deque(maxlen=1000)
        self._throttle_events = 0

    @property
    def rate(self) -> float:
        with self._lock:
            return self._rate

    def set_rate(self, rate: float) -> None:
        """Set the average ceiling (capped at the configured base, floored at min)."""
        with self._lock:
            self._rate = max(self.min_rate, min(self.base_rate, float(rate)))

    def _refill(self, now: float) -> None:
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self._rate)
            self._last = now

    def acquire(self) -> None:
        """Block until one request may go out."""
        while True:
            with self._lock:
                now = time.monotonic()
                self._refill(now)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = (1.0 - self._tokens) / max(self._rate, 1e-6)
            time.sleep(min(max(wait, 0.01), 1.0))

    def note_throttle(self) -> None:
        """Record a 429/403 without changing the rate (a spread handles it per egress)."""
        with self._lock:
            self._last_throttle = time.monotonic()
            self._throttles.append(time.time())
            self._throttle_events += 1

    def on_throttle(self) -> None:
        """Daangn said 429/403: cut the average rate in half, drain the burst allowance."""
        self.note_throttle()
        with self._lock:
            now = time.monotonic()
            self._refill(now)
            self._rate = max(self.min_rate, self._rate / 2.0)
            self._tokens = min(self._tokens, 0.0)

    def on_success(self) -> None:
        """Recover slowly, and only after a clean stretch (never during a burst)."""
        with self._lock:
            now = time.monotonic()
            if self._last_throttle and now - self._last_throttle >= self.recover_sec:
                self._rate = min(self.base_rate, self._rate * (1.0 + self.recover_step))

    def recent(self, window: float | None = None) -> int:
        cutoff = time.time() - (self.recent_window if window is None else window)
        with self._lock:
            while self._throttles and self._throttles[0] < cutoff:
                self._throttles.popleft()
            return len(self._throttles)

    @property
    def throttle_events(self) -> int:
        with self._lock:
            return self._throttle_events


class Breaker:
    def __init__(self, threshold: int = 8, pause_sec: float = 180.0) -> None:
        self.threshold = max(1, int(threshold))
        self.pause_sec = float(pause_sec)
        self._lock = threading.Lock()
        self.consecutive = 0
        self.opened = 0
        self._until = 0.0        # monotonic deadline
        self._until_wall = 0.0   # epoch deadline for reporting

    def record_throttle(self) -> None:
        with self._lock:
            self.consecutive += 1
            if self.consecutive >= self.threshold and self._until <= 0.0:
                self._until = time.monotonic() + self.pause_sec
                self._until_wall = time.time() + self.pause_sec
                self.opened += 1
                self.consecutive = 0

    def record_success(self) -> None:
        with self._lock:
            self.consecutive = 0

    def is_open(self) -> bool:
        with self._lock:
            if self._until <= 0.0:
                return False
            if time.monotonic() >= self._until:
                self._until = 0.0
                self._until_wall = 0.0
                self.consecutive = 0
                return False
            return True

    def remaining(self) -> float:
        with self._lock:
            if self._until <= 0.0:
                return 0.0
            return max(0.0, self._until - time.monotonic())

    def until_iso(self) -> str | None:
        with self._lock:
            if self._until <= 0.0 or time.monotonic() >= self._until:
                return None
            return datetime.fromtimestamp(self._until_wall, timezone.utc).isoformat(timespec="seconds")


_limiter: RateLimiter | None = None
_breaker: Breaker | None = None
_init_lock = threading.Lock()


def limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        with _init_lock:
            if _limiter is None:
                from . import config
                _limiter = RateLimiter(
                    config.RATE_LIMIT_RPS, config.RATE_LIMIT_MIN_RPS,
                    burst_sec=config.RATE_LIMIT_BURST_SEC,
                    recover_sec=config.RATE_RECOVER_SEC)
    return _limiter


def breaker() -> Breaker:
    global _breaker
    if _breaker is None:
        with _init_lock:
            if _breaker is None:
                from . import config
                _breaker = Breaker(config.BREAKER_THRESHOLD, config.BREAKER_PAUSE_SEC)
    return _breaker


def configure(rate: float | None = None, min_rate: float | None = None,
              threshold: int | None = None, pause_sec: float | None = None,
              burst_sec: float | None = None) -> None:
    """Replace the singletons (tests, or a probe that needs its own limits)."""
    global _limiter, _breaker
    with _init_lock:
        from . import config
        _limiter = RateLimiter(rate if rate is not None else config.RATE_LIMIT_RPS,
                               min_rate if min_rate is not None else config.RATE_LIMIT_MIN_RPS,
                               burst_sec=burst_sec if burst_sec is not None else config.RATE_LIMIT_BURST_SEC,
                               recover_sec=config.RATE_RECOVER_SEC)
        _breaker = Breaker(threshold if threshold is not None else config.BREAKER_THRESHOLD,
                           pause_sec if pause_sec is not None else config.BREAKER_PAUSE_SEC)


def backoff_delay(attempt: int, retry_after: float | None = None) -> float:
    """Seconds to wait before retry `attempt` (0-based). Jittered, bounded."""
    from . import config
    if retry_after is not None and retry_after >= 0:
        return min(float(retry_after), float(config.BACKOFF_MAX_SEC))
    base = float(config.BACKOFF_BASE_SEC) * (2 ** max(0, attempt))
    jittered = base * (1.0 + random.uniform(0.0, 0.30))
    return min(jittered, float(config.BACKOFF_MAX_SEC))


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After is seconds or an HTTP date. Returns seconds or None."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None
