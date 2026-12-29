"""In-process sliding-window rate limiter (one backend process; see docs/expansion for scaling)."""

import threading
import time
from collections import defaultdict, deque

from app.core.errors import AppError


class RateLimitedError(AppError):
    status_code = 429
    code = "rate_limited"


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: float) -> None:
        """Record a hit for ``key``; raise ``RateLimitedError`` past ``limit`` per window."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > window_seconds:
                hits.popleft()
            if len(hits) >= limit:
                retry = int(window_seconds - (now - hits[0])) + 1
                raise RateLimitedError(f"Too many requests; try again in {retry} s")
            hits.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
