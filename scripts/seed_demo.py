"""给控制台铺演示数据：建站 + 建路由 + 打一批流量（含 404 / 慢请求）。

用法：.venv\\Scripts\\python.exe scripts\\seed_demo.py
前置：控制台跑在 127.0.0.1:8000，上游跑在 127.0.0.1:9001（scripts\\demo_upstream.py）
"""

from __future__ import annotations

import asyncio
import json
import random
import urllib.request

ADMIN = "http://127.0.0.1:8000"
PROXY = "http://127.0.0.1:8080"


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(ADMIN + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


async def main() -> None:
    import aiohttp

    status, sites = call("GET", "/api/sites")
    existing = next((s for s in (sites or []) if s["name"] == "demo"), None)
    if existing:
        site = existing
        print(f"复用站点 demo (id={site['id']})")
    else:
        code, site = call("POST", "/api/sites", {
            "name": "demo",
            "hosts": ["demo.local", "www.demo.local", "*.demo.local"],
            "listen": [8080],
            "tls": False,
        })
        print("建站", code, site)
        code, route = call("POST", f"/api/sites/{site['id']}/routes", {
            "path_prefix": "/",
            "strategy": "weighted",
            "health_path": "/healthz",
            "max_fails": 3,
            "fail_timeout": 10,
            "upstreams": [{"url": "http://127.0.0.1:9001", "weight": 1}],
        })
        print("建路由", code)

    paths = ["/", "/api/items", "/api/items", "/", "/missing", "/static/app.css", "/api/items"]
    conn = aiohttp.TCPConnector(limit=32, force_close=True)
    async with aiohttp.ClientSession(connector=conn, trust_env=False) as s:
        sem = asyncio.Semaphore(16)
        done = 0

        async def hit() -> None:
            nonlocal done
            async with sem:
                path = random.choice(paths)
                host = random.choice(["demo.local", "demo.local", "www.demo.local"])
                try:
                    async with s.get(PROXY + path, headers={"Host": host}, timeout=aiohttp.ClientTimeout(total=10)) as r:
                        await r.read()
                        done += 1
                except Exception as exc:  # noqa: BLE001
                    print("请求失败", exc)

        for _ in range(6):
            await asyncio.gather(*[hit() for _ in range(40)])
            await asyncio.sleep(0.2)

    print(f"已打 {done} 个请求")
    print(call("GET", "/api/metrics")[1])


if __name__ == "__main__":
    asyncio.run(main())
