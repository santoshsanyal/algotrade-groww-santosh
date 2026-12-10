"""Simple thread-safe limiter enforcing per-second and per-minute caps."""
from __future__ import annotations

import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, per_sec: int, per_min: int, clock=time.monotonic, sleep=time.sleep):
        self.per_sec, self.per_min = per_sec, per_min
        self.clock, self.sleep = clock, sleep
        self.calls: deque[float] = deque()
        self.lock = threading.Lock()

    def _wait_time(self, now: float) -> float:
        while self.calls and now - self.calls[0] >= 60:
            self.calls.popleft()
        waits = [0.0]
        if len(self.calls) >= self.per_min:
            waits.append(60 - (now - self.calls[0]))
        recent = [t for t in self.calls if now - t < 1]
        if len(recent) >= self.per_sec:
            waits.append(1 - (now - recent[0]))
        return max(waits)

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = self.clock()
                w = self._wait_time(now)
                if w <= 0:
                    self.calls.append(now)
                    return
            self.sleep(w)
