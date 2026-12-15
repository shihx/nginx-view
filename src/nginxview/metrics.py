"""内存指标：QPS 滑窗、状态码分布、延迟分桶（P50/P95/P99）、上游成败。"""

from __future__ import annotations

import bisect
import time

BUCKETS_MS = (1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, float("inf"))
WINDOW_SECONDS = 3600


class Metrics:
    def __init__(self, seconds: int = WINDOW_SECONDS) -> None:
        self._seconds = seconds
        self.total = 0
        self.bytes_out = 0
        self.status_class: dict[str, int] = {}
        self.codes: dict[int, int] = {}
        self.upstream_ok: dict[str, int] = {}
        self.upstream_fail: dict[str, int] = {}
        self.hosts: dict[str, int] = {}
        self.methods: dict[str, int] = {}
        self.routes: dict[str, int] = {}
        self._hist = [0] * len(BUCKETS_MS)
        self._stamp = [0] * seconds
        self._cnt = [0] * seconds
        self._err = [0] * seconds
        self._ms = [0.0] * seconds

    def observe(self, rec) -> None:
        self.total += 1
        self.bytes_out += rec.size
        cls = f"{rec.status // 100}xx"
        self.status_class[cls] = self.status_class.get(cls, 0) + 1
        self.codes[rec.status] = self.codes.get(rec.status, 0) + 1

        key = rec.upstream or "-"
        bucket = self.upstream_fail if rec.status >= 500 else self.upstream_ok
        bucket[key] = bucket.get(key, 0) + 1

        host = getattr(rec, "host", "") or "-"
        self.hosts[host] = self.hosts.get(host, 0) + 1
        method = getattr(rec, "method", "") or "-"
        self.methods[method] = self.methods.get(method, 0) + 1
        route = getattr(rec, "route", "")
        if route:
            self.routes[route] = self.routes.get(route, 0) + 1

        idx = bisect.bisect_left(BUCKETS_MS, rec.duration_ms)
        self._hist[min(idx, len(BUCKETS_MS) - 1)] += 1

        sec = int(rec.ts)
        slot = sec % self._seconds
        if self._stamp[slot] != sec:
            self._stamp[slot] = sec
            self._cnt[slot] = 0
            self._err[slot] = 0
            self._ms[slot] = 0.0
        self._cnt[slot] += 1
        if rec.status >= 500:
            self._err[slot] += 1
        self._ms[slot] += rec.duration_ms

    # ---------- 读 ----------

    def rate(self, window: int, now: float | None = None) -> int:
        now = int(now if now is not None else time.time())
        total = 0
        for i in range(min(window, self._seconds)):
            sec = now - i
            slot = sec % self._seconds
            if self._stamp[slot] == sec:
                total += self._cnt[slot]
        return total

    def percentile(self, p: float) -> float:
        if not self.total:
            return 0.0
        target = self.total * p
        acc = 0
        for i, count in enumerate(self._hist):
            acc += count
            if acc >= target:
                upper = BUCKETS_MS[i]
                return float(upper) if upper != float("inf") else float(BUCKETS_MS[-2])
        return float(BUCKETS_MS[-2])

    def snapshot(self, now: float | None = None) -> dict:
        errors = sum(v for k, v in self.status_class.items() if k in ("4xx", "5xx"))
        top = sorted(
            (
                {
                    "url": url,
                    "ok": self.upstream_ok.get(url, 0),
                    "fail": self.upstream_fail.get(url, 0),
                }
                for url in set(self.upstream_ok) | set(self.upstream_fail)
            ),
            key=lambda x: x["ok"] + x["fail"],
            reverse=True,
        )[:10]
        return {
            "total": self.total,
            "rps_1s": self.rate(1, now),
            "rps_10s": round(self.rate(10, now) / 10, 2),
            "rps_60s": round(self.rate(60, now) / 60, 2),
            "error_rate": round(errors / self.total, 4) if self.total else 0.0,
            "status_class": dict(sorted(self.status_class.items())),
            "codes": {str(k): v for k, v in sorted(self.codes.items())},
            "p50_ms": self.percentile(0.50),
            "p95_ms": self.percentile(0.95),
            "p99_ms": self.percentile(0.99),
            "bytes_out": self.bytes_out,
            "upstreams": top,
            "hosts": self.top(self.hosts, 8, "host"),
            "methods": dict(sorted(self.methods.items())),
            "latency_hist": self.histogram(),
        }

    @staticmethod
    def top(counter: dict[str, int], limit: int, key: str) -> list[dict]:
        rows = sorted(counter.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        return [{key: k, "count": v} for k, v in rows]

    def histogram(self) -> list[dict]:
        """延迟分桶，给概览页画分布图。最右一桶是 >10s，标签保持短，免得挤在一起。"""
        out = []
        for i, upper in enumerate(BUCKETS_MS):
            if upper == float("inf"):
                label = ">10s"
            elif upper >= 1000:
                label = f"≤{upper / 1000:g}s"
            else:
                label = f"≤{upper:g}"
            out.append(
                {"label": label, "upper": None if upper == float("inf") else upper, "count": self._hist[i]}
            )
        return out

    def series(self, minutes: int = 60, now: float | None = None) -> list[dict]:
        now = int(now if now is not None else time.time())
        out = []
        for m in range(minutes - 1, -1, -1):
            end = now - m * 60
            cnt = err = 0
            ms = 0.0
            for sec in range(end - 59, end + 1):
                slot = sec % self._seconds
                if self._stamp[slot] == sec:
                    cnt += self._cnt[slot]
                    err += self._err[slot]
                    ms += self._ms[slot]
            out.append(
                {
                    "t": end,
                    "count": cnt,
                    "err": err,
                    "avg_ms": round(ms / cnt, 1) if cnt else 0.0,
                }
            )
        return out
