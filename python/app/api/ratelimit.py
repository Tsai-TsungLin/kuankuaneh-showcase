"""以 key 為單位的權杖桶限流，算法與 Go 版用的 golang.org/x/time/rate 相同。"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable

# 限流表的大小上限：滿了先清閒置的，還是滿就淘汰一部分，不拒絕新來源
# （拒絕的話，攻擊者灌滿這張表就能讓所有人都被限流）。
MAX_KEYS = 10000
IDLE_SECONDS = 600


class _Bucket:
    __slots__ = ("rate", "burst", "tokens", "last", "seen")

    def __init__(self, rate: float, burst: int) -> None:
        self.rate = rate
        self.burst = burst
        self.tokens = float(burst)  # 一開始是滿的
        self.last: float | None = None
        self.seen = 0.0

    def allow(self, now: float) -> bool:
        last = now if self.last is None or now < self.last else self.last
        tokens = min(float(self.burst), self.tokens + (now - last) * self.rate) - 1
        if tokens < 0:
            return False  # 沒通過時不更新狀態，與 x/time/rate 相同
        self.tokens, self.last = tokens, now
        return True


class Limiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}

    def allow(self, key: str, rate: float, burst: int) -> bool:
        now = self._clock()
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                if len(self._buckets) >= MAX_KEYS:
                    self._evict(now)
                b = self._buckets[key] = _Bucket(rate, burst)
            b.seen = now
            return b.allow(now)

    def _evict(self, now: float) -> None:
        """先清閒置超過 10 分鐘的；還是滿就隨機淘汰一成。"""
        for k in [k for k, b in self._buckets.items() if now - b.seen > IDLE_SECONDS]:
            del self._buckets[k]
        drop = len(self._buckets) - MAX_KEYS * 9 // 10
        if drop > 0:
            for k in random.sample(list(self._buckets), drop):
                del self._buckets[k]
