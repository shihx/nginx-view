"""端到端冒烟：起 mock 上游 + 起真实 uvicorn 进程，用 API 建站，再走代理端口访问。"""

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
ADMIN = 18000
PROXY = 18080
UPSTREAM = 19000
HOST = "demo.local"


class Mock(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps(
            {"upstream": "mock", "path": self.path, "host": self.headers.get("Host")},
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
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
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else None)


def via_proxy(path: str) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", PROXY, timeout=10)
    conn.request("GET", path, headers={"Host": HOST})
    resp = conn.getresponse()
    body = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, body


def main() -> int:
    mock = ThreadingHTTPServer(("127.0.0.1", UPSTREAM), Mock)
    threading.Thread(target=mock.serve_forever, daemon=True).start()

    _db = ROOT / "data" / "smoke.db"
    # 每次从空库开始，避免上次残留的站点占端口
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
        else:
            print("管理端启动失败")
            return 1

        _, site = api(
            "POST",
            "/api/sites",
            {"name": "demo", "hosts": [HOST], "listen": [PROXY]},
        )
        api("POST", f"/api/sites/{site['id']}/routes", {"upstreams": [{"url": f"http://127.0.0.1:{UPSTREAM}"}]})

        status, body = via_proxy("/hello?a=1")
        print(f"[代理] {status} {body}")

        _, st = api("GET", "/api/status")
        print(f"[状态] {st}")

        # 改上游 -> 立即生效
        _, route = api("POST", f"/api/sites/{site['id']}/routes", {"path_prefix": "/v2", "upstreams": [{"url": f"http://127.0.0.1:{UPSTREAM}"}]})
        status2, body2 = via_proxy("/v2/abc")
        print(f"[前缀] {status2} {body2}")

        # 删站 -> 端口释放
        code, _ = api("DELETE", "/api/sites/" + str(site["id"]))
        print(f"[删除] {code}")
        _, st2 = api("GET", "/api/status")
        print(f"[状态] {st2}")

        assert status == 200 and body["upstream"] == "mock", "转发失败"
        assert body["path"] == "/hello?a=1", body
        assert body["host"] == HOST, body
        assert status2 == 200 and body2["path"] == "/v2/abc", body2
        assert st2["ports"] == [], st2
        print("冒烟通过")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        mock.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
