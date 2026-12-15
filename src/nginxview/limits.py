"""限流限连：对齐 nginx 的 limit_req（漏桶，默认 nodelay 语义）与 limit_conn。

差别要说清楚：nginx 的 limit_req 在不加 nodelay 时会让超出的请求排队等令牌，
这里是「桶满了立刻拒」（等同 nodelay），返回码由 rate_limit_status 决定（默认 503）。
"""

from __future__ import annotations

import time

# 计数表超过这个规模就顺手清一遍，避免大量随机来源把内存撑大
PRUNE_AT = 8192
IDLE_SECONDS = 60.0


class Limiters:
    """一个进程一份；key 由「站点 + 客户端 IP」拼出来。"""

    def __init__(self) -> None:
        self._req: dict[str, tuple[float, float]] = {}  # key -> (桶里水量, 上次时间)
        self._conn: dict[str, int] = {}  # key -> 当前并发

    # ---- limit_req ----

    def allow_request(self, key: str, rate: float, burst: int) -> bool:
        if rate <= 0:
            return True
        now = time.monotonic()
        tokens, last = self._req.get(key, (0.0, now))
        tokens = max(0.0, tokens - (now - last) * rate)
        if tokens >= 1.0 + max(0, burst):
            self._req[key] = (tokens, now)
            self._prune(now)
            return False
        self._req[key] = (tokens + 1.0, now)
        return True

    # ---- limit_conn ----

    def enter(self, key: str, limit: int) -> bool:
        """并发没到上限就占一个位置并返回 True。"""
        if limit <= 0:
            return True
        current = self._conn.get(key, 0)
        if current >= limit:
            return False
        self._conn[key] = current + 1
        return True

    def leave(self, key: str) -> None:
        current = self._conn.get(key, 0)
        if current <= 1:
            self._conn.pop(key, None)
        else:
            self._conn[key] = current - 1

    def active(self, key: str) -> int:
        return self._conn.get(key, 0)

    def reset(self) -> None:
        self._req.clear()
        self._conn.clear()

    def _prune(self, now: float) -> None:
        if len(self._req) < PRUNE_AT:
            return
        cutoff = now - IDLE_SECONDS
        for key, (_, last) in list(self._req.items()):
            if last < cutoff:
                self._req.pop(key, None)