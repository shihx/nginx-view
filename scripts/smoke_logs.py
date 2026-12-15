"""阶段 5 端到端：并发打 120 个请求，验证日志落库与指标统计。"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]

from runtime_env import child_env  # noqa: E402  （同目录工具，负责把 src/vendor 挂进 PYTHONPATH）
ADMIN = 18003
PROXY = 18083
UPSTREAM = 19300
HOST = "log.demo"
OK_REQ, BAD_REQ = 100, 20


class Mock(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"hello-log"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def api(method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{ADMIN}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else None)


async def bang():
    import aiohttp

    async with aiohttp.ClientSession() as s:
        async def one(host: str, path: str):
            async with s.get(f"http://127.0.0.1:{PROXY}{path}", headers={"Host": host}) as r:
                return r.status

        tasks = [one(HOST, f"/i{i}") for i in range(OK_REQ)]
        tasks += [one("missing.demo", f"/x{i}") for i in range(BAD_REQ)]
        return await asyncio.gather(*tasks)


def main() -> int:
    mock = ThreadingHTTPServer(("127.0.0.1", UPSTREAM), Mock)
    mock.daemon_threads = True
    threading.Thread(target=mock.serve_forever, daemon=True).start()

    _db = ROOT / "data" / "smoke_logs.db"
    # 每次从空库开始：否则上一次跑完留下的站点会占着端口/名字，第二次直接 409
    for _suffix in ("", "-wal", "-shm"):
        (_db.parent / (_db.name + _suffix)).unlink(missing_ok=True)
    env = child_env(NGINXVIEW_AUTH="off", NGINXVIEW_DB=_db)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "nginxview.main:app", "--port", str(ADMIN), "--log-level", "warning"],
        env=env,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    try:
        for _ in range(60):
            try:
                if api("GET", "/api/health")[0] == 200:
                    break
            except Exception:
                time.sleep(0.3)

        _, site = api("POST", "/api/sites", {"name": "log", "hosts": [HOST], "listen": [PROXY]})
        api("POST", f"/api/sites/{site['id']}/routes", {"upstreams": [{"url": f"http://127.0.0.1:{UPSTREAM}"}]})

        t0 = time.perf_counter()
        codes = asyncio.run(bang())
        cost = time.perf_counter() - t0
        ok = sum(1 for c in codes if c == 200)
        print(f"[压测] {len(codes)} 个并发请求耗时 {cost * 1000:.0f}ms，200={ok} 404={len(codes) - ok}")

        time.sleep(2.0)

        _, m = api("GET", "/api/metrics")
        print(
            f"[指标] total={m['total']} rps_1s={m['rps_1s']} p50={m['p50_ms']}ms "
            f"p95={m['p95_ms']}ms 状态={m['status_class']} 错误率={m['error_rate']}"
        )

        _, logs = api("GET", "/api/logs?limit=3")
        print(f"[日志] 最新一条: {logs[0]}")
        _, total_logs = api("GET", "/api/logs?limit=1000")
        print(f"[日志] 已入库 {len(total_logs)} 条")

        _, series = api("GET", "/api/metrics/series?minutes=2")
        print(f"[趋势] 最后一分钟: {series[-1]}")

        _, cfg = api("GET", "/api/settings")
        print(f"[设置] {cfg}")

        good = m["total"] == OK_REQ + BAD_REQ and len(total_logs) == OK_REQ + BAD_REQ
        print("阶段 5 冒烟通过" if good else "阶段 5 冒烟失败")
        return 0 if good else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        mock.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
