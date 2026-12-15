"""阶段 4 端到端：真实 uvicorn + 上传自签证书 + SNI 握手，验证服务端实际给出的证书。"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]

from runtime_env import child_env  # noqa: E402  （同目录工具，负责把 src/vendor 挂进 PYTHONPATH）
sys.path.insert(0, str(ROOT / "src"))

from nginxview.certs import generate_self_signed  # noqa: E402

ADMIN = 18002
PROXY = 18443
UPSTREAM = 19200
HOST = "smoke.test"


class Mock(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"tls-body"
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
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else None)


async def tls_get(port: int, host: str):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=ctx, server_hostname=host)
    writer.write(f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
    await writer.drain()
    data = await reader.read()
    cert = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    proto = writer.get_extra_info("ssl_object").version()
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return data, cert, proto


def main() -> int:
    mock = ThreadingHTTPServer(("127.0.0.1", UPSTREAM), Mock)
    threading.Thread(target=mock.serve_forever, daemon=True).start()

    cert_dir = ROOT / "data" / "smoke_certs"
    cert_dir.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = cert_dir / "smoke.crt", cert_dir / "smoke.key"
    generate_self_signed(cert_path, key_path, HOST, days=30)

    _db = ROOT / "data" / "smoke_tls.db"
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

        code, cert_row = api(
            "POST",
            "/api/certs",
            {
                "cert_pem": cert_path.read_text(),
                "key_pem": key_path.read_text(),
                "domain": HOST,
            },
        )
        print(f"[证书] {code} domains={cert_row['domains']} 剩余 {cert_row['days_left']} 天")

        _, site = api("POST", "/api/sites", {"name": "tls", "hosts": [HOST], "listen": [PROXY], "tls": True})
        api(
            "POST",
            f"/api/sites/{site['id']}/routes",
            {"upstreams": [{"url": f"http://127.0.0.1:{UPSTREAM}"}]},
        )

        data, der, proto = asyncio.run(tls_get(PROXY, HOST))
        head = data.split(b"\r\n")[0].decode()
        print(f"[握手] {proto} 证书长度={len(der)} 字节 首行={head} 正文={data.split(b'\r\n\r\n')[-1].decode()}")

        print(f"[证书列表] {api('GET', '/api/certs')[1]}")
        print(f"[状态] {api('GET', '/api/status')[1]}")

        ok = b"200 OK" in data.split(b"\r\n")[0] and b"tls-body" in data and len(der) > 500
        print("阶段 4 冒烟通过" if ok else "阶段 4 冒烟失败")
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        mock.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
