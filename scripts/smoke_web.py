"""阶段 6 冒烟：管理台静态资源可访问 + 页面依赖的 API 全部可用。

用法：.venv\\Scripts\\python.exe scripts\\smoke_web.py
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from runtime_env import child_env  # noqa: E402  （同目录工具，负责把 src/vendor 挂进 PYTHONPATH）
ADMIN = 18004
LISTEN = 18444
DIST = ROOT / "web" / "dist"


async def wait_up(session, url: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            async with session.get(url) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # noqa: BLE001
            last = exc
        await asyncio.sleep(0.3)
    raise RuntimeError(f"服务没起来: {url} ({last})")


async def main() -> int:
    import aiohttp

    if not (DIST / "index.html").exists():
        print(f"[x] 缺少构建产物 {DIST}\\index.html，先跑 npm run build")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="nv-web-"))
    env = child_env(
        NGINXVIEW_DB=tmp / "web.sqlite",
        NGINXVIEW_BIND="127.0.0.1",
        NGINXVIEW_ADMIN_PORT=ADMIN,
        NGINXVIEW_ADMIN_USER="smoke",
        NGINXVIEW_ADMIN_PASSWORD="Smoke@2026",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "nginxview.main:app", "--host", "127.0.0.1", "--port", str(ADMIN),
         "--log-level", "warning"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )

    base = f"http://127.0.0.1:{ADMIN}"
    ok = 0
    fail = 0

    def check(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"[ok] {name} {extra}")
        else:
            fail += 1
            print(f"[!!] {name} {extra}")

    try:
        conn = aiohttp.TCPConnector(force_close=True)
        # 控制台监听的是 IP，aiohttp 默认不存 IP 主机的 Cookie，登录态就丢了
        jar = aiohttp.CookieJar(unsafe=True)
        async with aiohttp.ClientSession(connector=conn, cookie_jar=jar, trust_env=False) as s:
            await wait_up(s, base + "/api/health")

            # 0. 控制台鉴权：未登录拦截 → 登录 → 会话可用
            async with s.get(base + "/api/sites") as r:
                check("未登录访问 API 被拦截", r.status == 401, f"status={r.status}")
            async with s.get(base + "/api/health") as r:
                check("健康检查免登录", r.status == 200, f"status={r.status}")
            async with s.post(base + "/api/auth/login", json={"username": "smoke", "password": "bad"}) as r:
                check("错误密码 401", r.status == 401, f"status={r.status}")
            async with s.post(base + "/api/auth/login", json={"username": "smoke", "password": "Smoke@2026"}) as r:
                me = await r.json()
            check("登录成功", r.status == 200 and me.get("ok") is True, f"user={me.get('username')}")
            async with s.get(base + "/api/auth/me") as r:
                sess = await r.json()
            check("会话 Cookie 生效", sess.get("authenticated") is True, f"expires={sess.get('expires_at')}")

            # 1. 首页
            async with s.get(base + "/") as r:
                html = await r.text()
            check("GET / 返回 HTML", r.status == 200 and "<div id=\"app\">" in html, f"status={r.status}")
            check("首页标题正确", "nginx-view" in html)

            # 2. 静态资源
            m = re.search(r'src="(/assets/[^"]+)"', html)
            check("首页引用了打包 JS", bool(m), m.group(1) if m else "未找到")
            if m:
                async with s.get(base + m.group(1)) as r:
                    js = await r.text()
                check("JS 资源可取", r.status == 200 and len(js) > 1000, f"{len(js)} 字节")

            m = re.search(r'href="(/assets/[^"]+\.css)"', html)
            if m:
                async with s.get(base + m.group(1)) as r:
                    css = await r.text()
                check("CSS 资源可取", r.status == 200 and "--accent" in css, f"{len(css)} 字节")

            # 3. 建站 + 路由（页面主流程）
            async with s.post(
                base + "/api/sites",
                json={"name": "demo", "hosts": ["demo.test"], "listen": [LISTEN], "tls": False},
            ) as r:
                site = await r.json()
            check("建站成功", r.status == 201, f"port={LISTEN}")
            async with s.post(
                base + f"/api/sites/{site['id']}/routes",
                json={"path_prefix": "/", "upstreams": [{"url": "http://127.0.0.1:9001", "weight": 1}]},
            ) as r:
                check("建路由成功", r.status == 201)

            # 4. 页面用到的读接口
            async with s.get(base + "/api/sites") as r:
                sites = await r.json()
            check("站点列表带 routes", bool(sites) and "routes" in sites[0])

            async with s.get(base + "/api/status") as r:
                st = await r.json()
            check("status 端口已开", LISTEN in st["ports"], f"ports={st['ports']} upstreams={st['upstreams']}")

            async with s.get(base + "/api/balancer") as r:
                nodes = await r.json()
            check("balancer 节点字段齐全", bool(nodes) and {"url", "weight", "healthy", "ejected_s"} <= set(nodes[0]))

            async with s.get(base + "/api/metrics") as r:
                mt = await r.json()
            need = {"total", "rps_10s", "status_class", "p50_ms", "p95_ms", "p99_ms", "error_rate"}
            check("metrics 字段齐全", need <= set(mt))

            async with s.get(base + "/api/metrics/series?minutes=5") as r:
                sr = await r.json()
            check("series 返回 5 个点", len(sr) == 5 and {"t", "count", "err", "avg_ms"} <= set(sr[0]))

            async with s.get(base + "/api/certs") as r:
                check("certs 列表可取", r.status == 200)

            async with s.get(base + "/api/logs?limit=10") as r:
                logs = await r.json()
            check("logs 列表可取", r.status == 200 and isinstance(logs, list))

            async with s.get(base + "/api/settings") as r:
                cfg = await r.json()
            check("settings 含队列统计", {"log_enabled", "log_sample", "retain_days", "queue"} <= set(cfg),
                  f"queue={cfg.get('queue')}")

            # 5. 热更新：改站点端口
            async with s.patch(base + f"/api/sites/{site['id']}", json={"listen": [LISTEN + 1]}) as r:
                check("改端口热生效", r.status == 200)
            async with s.get(base + "/api/status") as r:
                st = await r.json()
            check("旧端口已释放", LISTEN not in st["ports"] and LISTEN + 1 in st["ports"], f"ports={st['ports']}")

            # 6. 删除
            async with s.delete(base + f"/api/sites/{site['id']}") as r:
                check("删站成功", r.status == 204)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\n结果：{ok} 通过，{fail} 失败")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
