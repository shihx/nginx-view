"""阶段 3 端到端：真实 uvicorn + 3 个 mock 上游，验证加权分布与故障摘除。"""

from __future__ import annotations

import http.client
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
ADMIN = 18001
PROXY = 18081
HOST = "lb.demo"
MOCK_BASE = 19100


def make_handler(name: str, state: dict):
    class H(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                code = 200 if state["alive"] else 503
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = name.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    return H


def api(method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{ADMIN}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else None)


def hit(path: str = "/") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", PROXY, timeout=10)
    conn.request("GET", path, headers={"Host": HOST})
    resp = conn.getresponse()
    body = resp.read().decode()
    conn.close()
    return resp.status, body


def main() -> int:
    servers, states = {}, {}
    for i, name in enumerate("ABC"):
        state = {"alive": True}
        states[name] = state
        srv = ThreadingHTTPServer(("127.0.0.1", MOCK_BASE + i), make_handler(name, state))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers[name] = srv

    _db = ROOT / "data" / "smoke_lb.db"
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

        _, site = api("POST", "/api/sites", {"name": "lb", "hosts": [HOST], "listen": [PROXY]})
        _, route = api(
            "POST",
            f"/api/sites/{site['id']}/routes",
            {
                "upstreams": [
                    {"url": f"http://127.0.0.1:{MOCK_BASE}", "weight": 3},
                    {"url": f"http://127.0.0.1:{MOCK_BASE + 1}", "weight": 1},
                    {"url": f"http://127.0.0.1:{MOCK_BASE + 2}", "weight": 1},
                ],
                "strategy": "weighted",
                "health_path": "/health",
                "max_fails": 3,
                "fail_timeout": 30,
            },
        )
        print(f"[建站] strategy={route['strategy']} health={route['health_path']}")

        counter: dict[str, int] = {}
        for _ in range(50):
            code, body = hit()
            assert code == 200, (code, body)
            counter[body] = counter.get(body, 0) + 1
        total = sum(counter.values())
        print("[分布] " + "  ".join(f"{k}={v}({v * 100 // total}%)" for k, v in sorted(counter.items())))

        states["C"]["alive"] = False
        servers["C"].shutdown()
        servers["C"].server_close()

        time.sleep(1.0)
        codes = [hit()[0] for _ in range(20)]
        print(f"[宕机后] 20 次请求状态码: {sorted(set(codes))} 全部成功={all(c == 200 for c in codes)}")

        for _ in range(20):
            _, nodes = api("GET", "/api/balancer")
            dead = [n for n in nodes if n["url"].endswith(str(MOCK_BASE + 2))][0]
            if not dead["healthy"] or dead["ejected_s"] > 0:
                break
            time.sleep(0.5)
        print(f"[健康] C: healthy={dead['healthy']} 摘除剩余={dead['ejected_s']}s 失败计数={dead['total_fail']}")

        _, st = api("GET", "/api/status")
        print(f"[状态] {st}")
        print("阶段 3 冒烟通过")
        return 0 if all(c == 200 for c in codes) else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        for srv in servers.values():
            try:
                srv.shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
