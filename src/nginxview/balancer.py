"""负载均衡与健康状态。

三种策略：
  round_robin  轮询（跳过错峰节点）
  weighted     平滑加权轮询（nginx 同款算法，不会出现连续打同一台）
  ip_hash      按客户端 IP 一致性哈希，同一 IP 固定落到同一台

被动熔断：连续失败 max_fails 次后摘除 fail_timeout 秒，到期自动半开放行。
主动探测：由引擎的健康检查任务写入 healthy 标记。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass

from .config import Route, Snapshot, Upstream

STRATEGIES = ("round_robin", "weighted", "ip_hash")


class NoHealthyUpstream(Exception):
    pass


@dataclass
class NodeState:
    fails: int = 0
    ejected_until: float = 0.0
    healthy: bool = True
    last_error: str = ""
    total_ok: int = 0
    total_fail: int = 0


def _route_key(route: Route) -> tuple:
    return (route.path_prefix, tuple(u.url for u in route.upstreams))


class Balancer:
    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._nodes: dict[str, NodeState] = {}
        self._rr: dict[tuple, int] = {}
        self._current: dict[tuple, dict[str, float]] = {}

    # ---------- 状态 ----------

    def state(self, url: str) -> NodeState:
        return self._nodes.setdefault(url, NodeState())

    def set_healthy(self, url: str, ok: bool) -> None:
        """主动探测结果。标记宕机后不会被动恢复，必须等探测成功。"""
        st = self.state(url)
        st.healthy = ok
        if ok:
            st.fails = 0
            st.ejected_until = 0.0

    def available(self, url: str) -> bool:
        st = self._nodes.get(url)
        if st is None:
            return True
        return st.healthy and self._clock() >= st.ejected_until

    def report(self, route: Route, url: str, ok: bool) -> None:
        st = self.state(url)
        if ok:
            st.fails = 0
            st.ejected_until = 0.0
            st.total_ok += 1
            return
        st.total_fail += 1
        st.fails += 1
        if st.fails >= max(1, route.max_fails):
            st.ejected_until = self._clock() + max(1, route.fail_timeout)
            st.fails = 0
            log_msg = f"upstream {url} 熔断 {route.fail_timeout}s"
            st.last_error = log_msg

    # ---------- 选点 ----------

    def pick(self, route: Route, client_ip: str = "") -> Upstream:
        nodes = [u for u in route.upstreams if self.available(u.url)]
        if not nodes:
            raise NoHealthyUpstream(f"no healthy upstream for {route.path_prefix}")
        strategy = route.strategy or "round_robin"
        if strategy == "ip_hash":
            return self._pick_ip_hash(route, nodes, client_ip)
        if strategy == "weighted":
            return self._pick_weighted(route, nodes)
        return self._pick_round_robin(route, nodes)

    def _pick_round_robin(self, route: Route, nodes: list[Upstream]) -> Upstream:
        key = _route_key(route)
        idx = self._rr.get(key, 0)
        self._rr[key] = idx + 1
        return nodes[idx % len(nodes)]

    def _pick_weighted(self, route: Route, nodes: list[Upstream]) -> Upstream:
        key = _route_key(route)
        weights = self._current.setdefault(key, {})
        total = 0.0
        best: Upstream | None = None
        best_cur = float("-inf")
        for u in nodes:
            w = float(max(1, u.weight))
            cur = weights.get(u.url, 0.0) + w
            weights[u.url] = cur
            total += w
            if cur > best_cur:
                best, best_cur = u, cur
        assert best is not None
        weights[best.url] = best_cur - total
        return best

    def _pick_ip_hash(self, route: Route, nodes: list[Upstream], client_ip: str) -> Upstream:
        ring = [u for u in nodes for _ in range(max(1, u.weight))]
        digest = hashlib.blake2b(client_ip.encode(), digest_size=8).digest()
        return ring[int.from_bytes(digest, "big") % len(ring)]

    # ---------- 维护 ----------

    def reset_counters(self) -> None:
        self._rr.clear()
        self._current.clear()

    def prune(self, snapshot: Snapshot) -> None:
        alive = {u.url for s in snapshot.sites for r in s.routes for u in r.upstreams}
        for url in [u for u in self._nodes if u not in alive]:
            self._nodes.pop(url, None)

    def dump(self, snapshot: Snapshot) -> list[dict]:
        now = self._clock()
        out = []
        for site in snapshot.sites:
            for route in site.routes:
                for u in route.upstreams:
                    st = self._nodes.get(u.url)
                    out.append(
                        {
                            "url": u.url,
                            "site_prefix": route.path_prefix,
                            "weight": u.weight,
                            "healthy": True if st is None else st.healthy,
                            "ejected_s": 0.0
                            if st is None
                            else round(max(0.0, st.ejected_until - now), 1),
                            "fails": 0 if st is None else st.fails,
                            "total_ok": 0 if st is None else st.total_ok,
                            "total_fail": 0 if st is None else st.total_fail,
                        }
                    )
        return out
