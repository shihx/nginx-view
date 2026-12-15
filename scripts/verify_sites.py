"""全类型站点验证：起一个独立实例（鉴权关闭、独立数据目录、独立端口），
把 8 类站点逐个建出来打一遍，覆盖转发、静态、SPA、跳转、FastCGI、TCP/UDP/邮件、TLS。

    python scripts/verify_sites.py            # 跑完自动退出
    python scripts/verify_sites.py --keep     # 保留实例，方便手工点控制台
    python scripts/verify_sites.py -k http    # 只跑名字里带 http 的用例

不会碰 data/nginxview.db：数据落在 data/_verify/。所有上游、回显服务都是本脚本
自己起的临时进程，跑完就关。
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime_env  # noqa: E402,F401  # 把 src 与 vendor 挂进本进程 sys.path（aiohttp 等在 vendor 里）
HOME = ROOT / "data" / "_verify"
ADMIN = 18000
HOST = "app.test"
TLS_HOST = "tls.test"

PORTS = {
    "http": 18100,
    "http2": 18109,
    "static": 18101,
    "spa": 18102,
    "redirect": 18103,
    "fastcgi": 18104,
    "tcp": 18105,
    "udp": 18106,
    "mail": 18107,
    "tls": 18108,
    "extra": 18120,
    "gzstatic": 18121,
}
UP = {
    "a": 19001,
    "b": 19002,
    "err": 19003,
    "tcp": 19004,
    "udp": 19005,
    "fcgi": 19006,
    "dead": 19009,
    "slow": 19011,
    "ws": 19012,
}

RESULTS: list[tuple[str, bool, str]] = []
_current = {"name": ""}


# ---------------------------------------------------------------- 断言与输出


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    mark = "\033[32m[ok]\033[0m" if cond else "\033[31m[x ]\033[0m"
    line = f"{mark} {name}"
    if detail and not cond:
        line += f"  —— {detail}"
    print(line, flush=True)


def eq(name: str, got, want) -> None:
    check(name, got == want, f"期望 {want!r}，实际 {got!r}")


def case(name: str):
    """把一条用例包起来：异常算失败，不让一条崩掉整轮。"""

    def deco(fn):
        def run(*args, **kwargs):
            _current["name"] = name
            try:
                fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                check(name, False, f"{exc.__class__.__name__}: {exc}\n{traceback.format_exc(limit=3)}")

        run.case_name = name  # type: ignore[attr-defined]
        return run

    return deco


# ---------------------------------------------------------------- HTTP 小工具


def api(method: str, path: str, payload=None, timeout: float = 15.0):
    conn = http.client.HTTPConnection("127.0.0.1", ADMIN, timeout=timeout)
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"} if body else {}
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = raw
    return resp.status, data


def get(port: int, path: str, host: str = HOST, method: str = "GET", body=None,
        headers: dict | None = None, tls: bool = False, timeout: float = 15.0):
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=timeout, context=ctx)
    else:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    hdrs = {"Host": host, **(headers or {})}
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, {k.lower(): v for k, v in resp.getheaders()}, data)
    conn.close()
    return out


def js(body: bytes):
    try:
        return json.loads(body)
    except ValueError:
        return {}


def create_site(name: str, listen: int, kind: str = "http", hosts=None, tls=False,
                options=None, enabled=True):
    code, site = api("POST", "/api/sites", {
        "name": name,
        "hosts": hosts or [HOST],
        "listen": [listen],
        "kind": kind,
        "tls": tls,
        "enabled": enabled,
        "options": options or {},
    })
    return code, site


def add_route(site_id: int, upstreams, prefix: str = "/", strategy: str = "round_robin",
              strip: bool = False, health: str | None = None):
    return api("POST", f"/api/sites/{site_id}/routes", {
        "path_prefix": prefix,
        "upstreams": upstreams,
        "strategy": strategy,
        "strip_prefix": strip,
        "health_path": health,
    })


# ---------------------------------------------------------------- 假上游


class QuietServer(ThreadingHTTPServer):
    """压测/断开时 socketserver 会往 stderr 刷一堆 ConnectionResetError，这里闭嘴。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class EchoUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        tag = self.server.tag  # type: ignore[attr-defined]
        if tag == "slow":
            time.sleep(0.5)  # 用来验证 limit_conn：请求占着连接不马上回
        if tag == "err":
            payload = b'{"upstream":"err"}'
            self.send_response(500)
        else:
            payload = json.dumps({
                "upstream": tag,
                "method": self.command,
                "path": self.path,
                "host": self.headers.get("Host"),
                "xenv": self.headers.get("X-Env"),
                "xff": self.headers.get("X-Forwarded-For"),
                "xreal": self.headers.get("X-Real-IP"),
                "xfh": self.headers.get("X-Forwarded-Host"),
                "body": body.decode("utf-8", "replace"),
            }, ensure_ascii=False).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Up-Name", tag)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_HEAD = do_DELETE = _handle

    def log_message(self, *args):
        pass


def start_http_upstream(port: int, tag: str) -> QuietServer:
    srv = QuietServer(("127.0.0.1", port), EchoUpstream)
    srv.tag = tag  # type: ignore[attr-defined]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def start_ws_upstream(port: int):
    """起一个 WebSocket 回显上游（独立线程 + 独立事件循环）。"""
    import asyncio

    from aiohttp import web as aweb

    async def handler(request):
        ws = aweb.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == aweb.WSMsgType.TEXT:
                await ws.send_str("ws:" + msg.data)
            elif msg.type == aweb.WSMsgType.BINARY:
                await ws.send_bytes(b"ws:" + msg.data)
        return ws

    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run():
        asyncio.set_event_loop(loop)
        app = aweb.Application()
        app.router.add_get("/ws", handler)
        runner = aweb.AppRunner(app)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(aweb.TCPSite(runner, "127.0.0.1", port).start())
        ready.set()
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()
    if not ready.wait(10):
        raise SystemExit(f"WebSocket 上游 {port} 起不来")


def ws_roundtrip(port: int, host: str, path: str = "/ws", payload: str = "ping"):
    """走代理做一次 WebSocket 握手 + 一帧往返。"""
    import asyncio

    import aiohttp

    async def go():
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(
                f"http://127.0.0.1:{port}{path}", headers={"Host": host}, timeout=10
            ) as ws:
                await ws.send_str(payload)
                msg = await ws.receive(timeout=5)
                return msg.type.name, msg.data

    return asyncio.run(go())


def start_tcp_echo(port: int) -> socket.socket:
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(16)

    def handle(conn: socket.socket):
        with conn:
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                conn.sendall(b"tcp:" + chunk)

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv


def start_udp_echo(port: int) -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", port))

    def loop():
        while True:
            try:
                data, addr = srv.recvfrom(4096)
            except OSError:
                return
            try:
                srv.sendto(b"udp:" + data, addr)
            except OSError:
                return

    threading.Thread(target=loop, daemon=True).start()
    return srv


# ---- 极简 FastCGI 响应器（只实现 RESPONDER 需要的子集） ----

FCGI_BEGIN_REQUEST, FCGI_END_REQUEST = 1, 3
FCGI_PARAMS, FCGI_STDIN, FCGI_STDOUT = 4, 5, 6


def _fcgi_record(rtype: int, content: bytes) -> bytes:
    import struct

    return struct.pack("!BBHHBB", 1, rtype, 1, len(content), 0, 0) + content


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("eof")
        buf += chunk
    return buf


def _parse_pairs(blob: bytes) -> dict:
    out, i = {}, 0

    def read_len():
        nonlocal i
        b = blob[i]
        if b >> 7:
            n = int.from_bytes(blob[i:i + 4], "big") & 0x7FFFFFFF
            i += 4
            return n
        i += 1
        return b

    while i < len(blob):
        nlen = read_len()
        vlen = read_len()
        name = blob[i:i + nlen].decode("latin-1")
        i += nlen
        value = blob[i:i + vlen].decode("latin-1")
        i += vlen
        out[name] = value
    return out


def start_fastcgi(port: int) -> socket.socket:
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(16)

    def handle(conn: socket.socket):
        import struct

        with conn:
            params: dict[str, str] = {}
            stdin = b""
            try:
                while True:
                    head = _read_exact(conn, 8)
                    _ver, rtype, _rid, clen, plen, _pad = struct.unpack("!BBHHBB", head)
                    body = _read_exact(conn, clen) if clen else b""
                    if plen:
                        _read_exact(conn, plen)
                    if rtype == FCGI_PARAMS and body:
                        params.update(_parse_pairs(body))
                    elif rtype == FCGI_STDIN:
                        if body:
                            stdin += body
                            continue
                        break  # 空 STDIN 表示请求体结束
            except (ConnectionError, OSError):
                return
            payload = json.dumps({
                "SCRIPT_NAME": params.get("SCRIPT_NAME"),
                "REQUEST_URI": params.get("REQUEST_URI"),
                "QUERY_STRING": params.get("QUERY_STRING"),
                "DOCUMENT_ROOT": params.get("DOCUMENT_ROOT"),
                "SERVER_NAME": params.get("SERVER_NAME"),
                "HTTP_X_PROBE": params.get("HTTP_X_PROBE"),
                "EXTRA": params.get("EXTRA_PARAM"),
                "stdin": stdin.decode("utf-8", "replace"),
            }, ensure_ascii=False).encode()
            head = b"Content-Type: application/json\r\nStatus: 200 OK\r\nX-Fcgi: mock\r\n\r\n"
            conn.sendall(
                _fcgi_record(FCGI_STDOUT, head + payload)
                + _fcgi_record(FCGI_STDOUT, b"")
                + _fcgi_record(FCGI_END_REQUEST, b"\x00\x00\x00\x00\x00\x00\x00\x00")
            )

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv


# ---------------------------------------------------------------- 静态目录


def prepare_dirs() -> None:
    static = HOME / "www"
    (static / "sub").mkdir(parents=True, exist_ok=True)
    (static / "index.html").write_text("<h1>static-index</h1>", encoding="utf-8")
    (static / "a.txt").write_text("hello-a", encoding="utf-8")
    (static / "sub" / "b.txt").write_text("hello-b", encoding="utf-8")
    (static / ".secret").write_text("nope", encoding="utf-8")
    (static / "sub" / "index.html").write_text("<h1>sub-index</h1>", encoding="utf-8")
    (static / "list").mkdir(parents=True, exist_ok=True)
    (static / "list" / "c.txt").write_text("hello-c", encoding="utf-8")

    spa = HOME / "spa"
    (spa / "assets").mkdir(parents=True, exist_ok=True)
    (spa / "index.html").write_text("<div id=app>spa-shell</div>", encoding="utf-8")
    (spa / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")


# ---------------------------------------------------------------- 实例管理


def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def start_instance() -> subprocess.Popen:
    if HOME.exists():
        shutil.rmtree(HOME, ignore_errors=True)
    HOME.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "NGINXVIEW_AUTH": "off",
        "NGINXVIEW_HOME": str(HOME),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    })
    log = open(HOME / "instance.log", "wb")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "boot.py"),
         "--port", str(ADMIN), "--host", "127.0.0.1", "--bind", "127.0.0.1",
         "--home", str(HOME)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"实例启动失败，看 {HOME / 'instance.log'}")
        try:
            code, _ = api("GET", "/api/health", timeout=2)
            if code == 200:
                return proc
        except OSError:
            pass
        time.sleep(0.4)
    proc.terminate()
    raise SystemExit(f"实例 60 秒没起来，看 {HOME / 'instance.log'}")


def stop_instance(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


# ---------------------------------------------------------------- 用例


def run_cases(only: str) -> None:
    ctx: dict = {}

    @case("HTTP 转发：200 / 路径 / 可见头")
    def http_basic():
        code, site = create_site("http-a", PORTS["http"], hosts=[HOST, "*.multi.test"],
                                 options={"request_headers": {"X-Env": "staging"},
                                          "response_headers": {"X-Frame-Options": "SAMEORIGIN"}})
        eq("创建 HTTP 站点", code, 201)
        ctx["http"] = site
        code, route = add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}],
                                health=f"/healthz")
        eq("创建路由", code, 201)
        st, hdrs, body = get(PORTS["http"], "/hello?a=1")
        eq("转发状态码", st, 200)
        data = js(body)
        eq("上游收到的路径", data.get("path"), "/hello?a=1")
        eq("上游收到的 Host", data.get("host"), HOST)
        eq("X-Forwarded-For", data.get("xff"), "127.0.0.1")
        eq("X-Real-IP", data.get("xreal"), "127.0.0.1")
        eq("X-Forwarded-Host", data.get("xfh"), HOST)
        eq("请求头注入 X-Env", data.get("xenv"), "staging")
        eq("响应头注入", hdrs.get("x-frame-options"), "SAMEORIGIN")
        check("响应带 X-Upstream", hdrs.get("x-upstream", "").startswith("http://127.0.0.1:19001"),
              hdrs.get("x-upstream"))
        eq("HEAD 无正文", get(PORTS["http"], "/hello", method="HEAD")[2], b"")
        eq("未知 Host → 404", get(PORTS["http"], "/hello", host="nope.test")[0], 404)

    @case("多站点：同端口 vhost + 通配 Host")
    def http_vhost():
        code, site = create_site("http-b", PORTS["http"], hosts=["b.test"],
                                 options={"response_headers": {"X-Site": "b"}})
        eq("同端口第二站点", code, 201)
        add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['b']}"}])
        st, hdrs, body = get(PORTS["http"], "/who", host="b.test")
        eq("b.test 命中第二站点", js(body).get("upstream"), "b")
        eq("b.test 响应头", hdrs.get("x-site"), "b")
        st, _, body = get(PORTS["http"], "/who", host="api.multi.test")
        eq("通配 *.multi.test 命中第一站点", js(body).get("upstream"), "a")

    @case("路由：前缀最长匹配 + strip_prefix")
    def http_prefix():
        site = ctx["http"]
        code, route = add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['b']}"}],
                                prefix="/api", strip=True)
        eq("创建 /api 路由", code, 201)
        code, route = add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}],
                                prefix="/api/v2", strip=False)
        eq("创建 /api/v2 路由", code, 201)
        st, _, body = get(PORTS["http"], "/api/users")
        eq("/api 命中 b 且剥离前缀", (st, js(body).get("path"), js(body).get("upstream")),
           (200, "/users", "b"))
        st, _, body = get(PORTS["http"], "/api/v2/users")
        eq("/api/v2 优先级更高", (js(body).get("path"), js(body).get("upstream")),
           ("/api/v2/users", "a"))
        st, _, body = get(PORTS["http"], "/apiandmore")
        eq("/api 不误伤 /apiandmore", js(body).get("upstream"), "a")

    @case("负载均衡：加权 / 轮询 / ip_hash")
    def http_balance():
        site = ctx["http"]
        code, wsite = create_site("http-weight", PORTS["http"], hosts=["w.test"])
        r = add_route(wsite["id"], [
            {"url": f"http://127.0.0.1:{UP['a']}", "weight": 1},
            {"url": f"http://127.0.0.1:{UP['b']}", "weight": 3},
        ], strategy="weighted")
        eq("建加权站点", (code, r[0]), (201, 201))
        hits = {}
        for _ in range(40):
            _, _, body = get(PORTS["http"], "/w", host="w.test")
            hits[js(body).get("upstream")] = hits.get(js(body).get("upstream"), 0) + 1
        check("加权 1:3 命中 10/30", hits.get("a") == 10 and hits.get("b") == 30, hits)

        code, rsite = create_site("http-rr", PORTS["http"], hosts=["rr.test"])
        add_route(rsite["id"], [
            {"url": f"http://127.0.0.1:{UP['a']}"},
            {"url": f"http://127.0.0.1:{UP['b']}"},
        ], strategy="round_robin")
        seq = [js(get(PORTS["http"], "/rr", host="rr.test")[2]).get("upstream") for _ in range(6)]
        eq("轮询交替", seq, ["a", "b", "a", "b", "a", "b"])

        code, isite = create_site("http-hash", PORTS["http"], hosts=["hash.test"])
        add_route(isite["id"], [
            {"url": f"http://127.0.0.1:{UP['a']}", "weight": 2},
            {"url": f"http://127.0.0.1:{UP['b']}", "weight": 1},
        ], strategy="ip_hash")
        seq = {js(get(PORTS["http"], "/h", host="hash.test")[2]).get("upstream") for _ in range(10)}
        eq("ip_hash 同一 IP 固定一台", len(seq), 1)

    @case("限流/安全：body 上限 + IP 拒绝 + 上游异常")
    def http_guard():
        code, site = create_site("http-guard", PORTS["http"], hosts=["guard.test"],
                                 options={"client_max_body_size": 512})
        add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        st, _, _ = get(PORTS["http"], "/big", host="guard.test", method="POST", body=b"x" * 2048)
        eq("超过 client_max_body_size → 413", st, 413)
        st, _, _ = get(PORTS["http"], "/small", host="guard.test", method="POST", body=b"x" * 100)
        eq("未超限 → 200", st, 200)

        code, dsite = create_site("http-deny", PORTS["http"], hosts=["deny.test"],
                                  options={"deny_ips": ["127.0.0.1"]})
        add_route(dsite["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        eq("deny_ips → 403", get(PORTS["http"], "/d", host="deny.test")[0], 403)

        code, esite = create_site("http-err", PORTS["http"], hosts=["err.test"])
        add_route(esite["id"], [{"url": f"http://127.0.0.1:{UP['err']}"}])
        eq("上游 500 原样透传", get(PORTS["http"], "/e", host="err.test")[0], 500)

        code, dsite2 = create_site("http-dead", PORTS["http"], hosts=["dead.test"])
        add_route(dsite2["id"], [{"url": f"http://127.0.0.1:{UP['dead']}"}])
        eq("上游不可达 → 502", get(PORTS["http"], "/d", host="dead.test")[0], 502)

        code, nosite = create_site("http-none", PORTS["http"], hosts=["none.test"])
        eq("没有路由的站点 → 404", get(PORTS["http"], "/n", host="none.test")[0], 404)

    @case("静态目录：index / 404 / 301 / 目录列表 / 隐藏文件 / 穿越")
    def static_site():
        code, site = create_site("static", PORTS["static"], kind="static", hosts=["*"],
                                 options={"root": str(HOME / "www"), "autoindex": True,
                                          "response_headers": {"X-Static": "1"}})
        eq("创建静态站点", code, 201)
        ctx["static"] = site
        st, hdrs, body = get(PORTS["static"], "/")
        eq("index.html", (st, b"static-index" in body, hdrs.get("x-static")), (200, True, "1"))
        eq("普通文件", get(PORTS["static"], "/a.txt")[0], 200)
        eq("不存在 → 404", get(PORTS["static"], "/missing.txt")[0], 404)
        st, hdrs, _ = get(PORTS["static"], "/sub")
        eq("目录补斜杠 301", (st, hdrs.get("location")), (301, "/sub/"))
        st, _, body = get(PORTS["static"], "/list/")
        check("autoindex 列出目录内容", "c.txt" in body.decode("utf-8", "replace"), body[:200])
        eq("有 index 的目录不走 autoindex", b"static-index" in get(PORTS["static"], "/")[2], True)
        eq("隐藏文件 → 404", get(PORTS["static"], "/.secret")[0], 404)
        eq("路径穿越 → 404", get(PORTS["static"], "/%2e%2e/secret.txt")[0], 404)
        eq("子目录 index 优先于列表", b"sub-index" in get(PORTS["static"], "/sub/")[2], True)

    @case("SPA：前端路由回退 / 资源 404 / 关闭回退")
    def spa_site():
        code, site = create_site("spa", PORTS["spa"], kind="spa", hosts=["spa.test"],
                                 options={"root": str(HOME / "spa"), "spa_fallback": True})
        eq("创建 SPA 站点", code, 201)
        st, _, body = get(PORTS["spa"], "/dashboard/settings", host="spa.test")
        eq("深链接回退 index.html", (st, b"spa-shell" in body), (200, True))
        eq("静态资源可访问", get(PORTS["spa"], "/assets/app.js", host="spa.test")[0], 200)
        eq("缺失资源不回落 → 404", get(PORTS["spa"], "/assets/missing.js", host="spa.test")[0], 404)
        patch = api("PATCH", f"/api/sites/{site['id']}", {"options": {"spa_fallback": False}})
        eq("关闭 spa_fallback", patch[0], 200)
        eq("关闭后深链接 404", get(PORTS["spa"], "/dashboard", host="spa.test")[0], 404)
        api("PATCH", f"/api/sites/{site['id']}", {"options": {"spa_fallback": True}})

    @case("跳转站点：301 带路径 / 302 固定目标")
    def redirect_site():
        code, site = create_site("redirect", PORTS["redirect"], kind="redirect", hosts=["*"],
                                 options={"redirect_to": "https://new.example.com",
                                          "redirect_code": 301, "keep_path": True})
        eq("创建跳转站点", code, 201)
        st, hdrs, _ = get(PORTS["redirect"], "/old/path?x=1")
        eq("301 + 保留路径与查询串", (st, hdrs.get("location")),
           (301, "https://new.example.com/old/path?x=1"))
        patch = api("PATCH", f"/api/sites/{site['id']}",
                    {"options": {"redirect_code": 302, "keep_path": False,
                                 "redirect_to": "https://fixed.example.com/"}})
        eq("改成 302 固定目标", patch[0], 200)
        st, hdrs, _ = get(PORTS["redirect"], "/whatever")
        eq("302 固定目标", (st, hdrs.get("location")), (302, "https://fixed.example.com/"))

    @case("FastCGI：参数组装 / 响应解析 / 后端不可达")
    def fastcgi_site():
        code, site = create_site("fcgi", PORTS["fastcgi"], kind="fastcgi", hosts=["php.test"],
                                 options={"target": f"127.0.0.1:{UP['fcgi']}",
                                          "root": str(HOME / "www"),
                                          "fcgi_params": {"EXTRA_PARAM": "42"}})
        eq("创建 FastCGI 站点", code, 201)
        st, hdrs, body = get(PORTS["fastcgi"], "/dyn/x.php?a=1", host="php.test",
                             headers={"X-Probe": "hi"})
        data = js(body)
        eq("FastCGI 状态码", st, 200)
        eq("SCRIPT_NAME", data.get("SCRIPT_NAME"), "/dyn/x.php")
        eq("REQUEST_URI", data.get("REQUEST_URI"), "/dyn/x.php?a=1")
        eq("QUERY_STRING", data.get("QUERY_STRING"), "a=1")
        eq("DOCUMENT_ROOT", data.get("DOCUMENT_ROOT"), str(HOME / "www"))
        eq("自定义 FastCGI 参数", data.get("EXTRA"), "42")
        eq("请求头映射 HTTP_", data.get("HTTP_X_PROBE"), "hi")
        eq("后端响应头透传", hdrs.get("x-fcgi"), "mock")
        st, _, body = get(PORTS["fastcgi"], "/", host="php.test")
        eq("目录请求补 index.php", js(body).get("SCRIPT_NAME"), "/index.php")

        code, bad = create_site("fcgi-dead", PORTS["fastcgi"], kind="fastcgi", hosts=["php2.test"],
                                options={"target": f"127.0.0.1:{UP['dead']}",
                                         "root": str(HOME / "www")})
        eq("建不可达 FastCGI 站点", code, 201)
        eq("FastCGI 连不上 → 502", get(PORTS["fastcgi"], "/x.php", host="php2.test")[0], 502)

    @case("TCP / UDP / 邮件：四层透传 + 同端口共存")
    def stream_sites():
        code, site = create_site("tcp", PORTS["tcp"], kind="tcp", hosts=["*"],
                                 options={"target": f"127.0.0.1:{UP['tcp']}"})
        eq("创建 TCP 站点", code, 201)
        with socket.create_connection(("127.0.0.1", PORTS["tcp"]), timeout=5) as c:
            c.sendall(b"ping")
            eq("TCP 回显", c.recv(64), b"tcp:ping")

        code, usite = create_site("udp", PORTS["udp"], kind="udp", hosts=["*"],
                                  options={"target": f"127.0.0.1:{UP['udp']}"})
        eq("创建 UDP 站点", code, 201)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.settimeout(5)
            u.sendto(b"dns?", ("127.0.0.1", PORTS["udp"]))
            eq("UDP 回显", u.recv(64), b"udp:dns?")

        code, msite = create_site("mail", PORTS["mail"], kind="mail", hosts=["*"],
                                  options={"target": f"127.0.0.1:{UP['tcp']}"})
        eq("创建邮件代理站点", code, 201)
        with socket.create_connection(("127.0.0.1", PORTS["mail"]), timeout=5) as c:
            c.sendall(b"EHLO")
            eq("邮件代理回显", c.recv(64), b"tcp:EHLO")

        code, both = create_site("tcp-udp-both", PORTS["tcp"], kind="udp", hosts=["*"],
                                 options={"target": f"127.0.0.1:{UP['udp']}"})
        eq("TCP 端口上再开 UDP（两套命名空间）", code, 201)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.settimeout(5)
            u.sendto(b"x", ("127.0.0.1", PORTS["tcp"]))
            eq("同端口 UDP 也通", u.recv(64), b"udp:x")
        api("DELETE", f"/api/sites/{both['id']}")

    @case("TLS：上传证书 + SNI 命中")
    def tls_site():
        import platform

        tag = f"win-cp{sys.version_info.major}{sys.version_info.minor}-" + (
            "x64" if platform.machine().lower() in ("amd64", "x86_64") else "arm64"
        )
        for extra in (ROOT / "vendor" / tag, ROOT / "src"):
            if str(extra) not in sys.path:
                sys.path.insert(0, str(extra))

        from cryptography import x509
        from nginxview.certs import generate_self_signed

        cert_dir = HOME / "_tmp_certs"
        cert_dir.mkdir(parents=True, exist_ok=True)
        crt, key = cert_dir / "tls.crt", cert_dir / "tls.key"
        generate_self_signed(crt, key, TLS_HOST, days=30)
        code, row = api("POST", "/api/certs", {
            "cert_pem": crt.read_text(encoding="utf-8"),
            "key_pem": key.read_text(encoding="utf-8"),
            "domain": TLS_HOST,
        })
        eq("上传证书", code, 201)
        code, site = create_site("tls", PORTS["tls"], hosts=[TLS_HOST], tls=True)
        eq("创建 TLS 站点", code, 201)
        add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        st, _, body = get(PORTS["tls"], "/secure", host=TLS_HOST, tls=True)
        eq("HTTPS 转发 200", st, 200)

        # 用 SNI 取回证书看是不是上传的那张
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", PORTS["tls"]), timeout=5) as raw:
            with ctx.wrap_socket(raw, server_hostname=TLS_HOST) as s:
                der = s.getpeercert(binary_form=True)
        cert = x509.load_der_x509_certificate(der)
        cn = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value
        eq("SNI 选中上传的证书", cn, TLS_HOST)
        try:
            with socket.create_connection(("127.0.0.1", PORTS["tls"]), timeout=5) as raw:
                raw.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                eq("明文打 TLS 端口应失败", raw.recv(16), b"")
        except OSError:
            check("明文打 TLS 端口应失败", True)

    @case("端口与配置校验：409 / 400 / 422")
    def validation():
        eq("同端口另一 HTTP 站点（不同 Host）允许", create_site("port-share", PORTS["http"],
                                                              hosts=["share.test"])[0], 201)
        eq("TCP 站占 HTTP 端口 → 409",
           create_site("bad-tcp", PORTS["http"], kind="tcp", options={"target": "127.0.0.1:9"})[0], 409)
        eq("明文/ TLS 混占同端口 → 409",
           create_site("bad-tls", PORTS["http"], tls=True)[0], 409)
        eq("同名站点 → 409", create_site("http-a", PORTS["http"])[0], 409)
        eq("非法类型 → 422", create_site("bad-kind", 18110, kind="nope")[0], 422)
        eq("静态站没 root → 400",
           create_site("bad-static", 18110, kind="static", options={})[0], 400)
        eq("跳转站没目标 → 400",
           create_site("bad-redirect", 18110, kind="redirect", options={})[0], 400)
        eq("静态站建路由被拒", add_route(ctx["static"]["id"], [{"url": "http://127.0.0.1:9"}])[0], 400)
        eq("路由 upstreams 为空 → 422",
           api("POST", f"/api/sites/{ctx['http']['id']}/routes",
               {"path_prefix": "/x", "upstreams": []})[0], 422)

    @case("启用/停用：停用站点释放端口")
    def toggle():
        code, site = create_site("off-site", PORTS["http2"], hosts=["off.test"], enabled=False)
        eq("创建停用站点", code, 201)
        check("停用端口不监听", port_free(PORTS["http2"]))
        code, _ = api("PATCH", f"/api/sites/{site['id']}", {"enabled": True})
        eq("启用站点", code, 200)
        add_route(site["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        eq("启用后可访问", get(PORTS["http2"], "/on", host="off.test")[0], 200)
        api("PATCH", f"/api/sites/{site['id']}", {"enabled": False})
        time.sleep(0.3)
        check("再次停用后断开", port_free(PORTS["http2"]))
        api("DELETE", f"/api/sites/{site['id']}")
        check("删站后端口释放", port_free(PORTS["http2"]))

    @case("HTTP 扩展：gzip / 基本认证 / 方法白名单 / 限流限连 / WebSocket")
    def http_extras():
        import base64
        import zlib

        def b64(text: str) -> str:
            return base64.b64encode(text.encode()).decode()

        port = PORTS["extra"]

        # ---- gzip：代理响应，流式压 ----
        code, gsite = create_site("gz-proxy", port, hosts=["gz.test"],
                                  options={"gzip": True, "gzip_min_length": 0})
        eq("建 gzip 代理站", code, 201)
        add_route(gsite["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        st, hdrs, body = get(port, "/gz", host="gz.test", headers={"Accept-Encoding": "gzip"})
        eq("gzip 响应状态", st, 200)
        eq("声明 Content-Encoding: gzip", hdrs.get("content-encoding"), "gzip")
        check("gzip 带 Vary", "accept-encoding" in hdrs.get("vary", "").lower(), hdrs.get("vary"))
        check("gzip 时不给 Content-Length", "content-length" not in hdrs, hdrs.get("content-length"))
        try:
            plain = zlib.decompress(body, 31)
            ok = json.loads(plain).get("upstream") == "a"
        except Exception:  # noqa: BLE001
            ok = False
        check("gzip 正文可解压且内容正确", ok)
        _, h2, _ = get(port, "/gz", host="gz.test")
        check("不带 Accept-Encoding 不压", "content-encoding" not in h2, h2.get("content-encoding"))
        _, h3, _ = get(port, "/gz", host="gz.test", method="HEAD",
                       headers={"Accept-Encoding": "gzip"})
        check("HEAD 不压", "content-encoding" not in h3, h3.get("content-encoding"))
        _, h4, _ = get(port, "/gz", host="gz.test",
                       headers={"Accept-Encoding": "gzip", "Range": "bytes=0-9"})
        check("Range 请求不压", "content-encoding" not in h4, h4.get("content-encoding"))

        # ---- gzip：静态文件，边读边压 ----
        code, ssite = create_site("gz-static", PORTS["gzstatic"], kind="static", hosts=["*"],
                                  options={"root": str(HOME / "www"), "gzip": True,
                                           "gzip_min_length": 10})
        eq("建 gzip 静态站", code, 201)
        st, h, body = get(PORTS["gzstatic"], "/", headers={"Accept-Encoding": "gzip"})
        eq("静态首页被压缩", (st, h.get("content-encoding")), (200, "gzip"))
        check("静态 gzip 正文可解压", zlib.decompress(body, 31) == b"<h1>static-index</h1>", body[:40])
        st, h, _ = get(PORTS["gzstatic"], "/a.txt", headers={"Accept-Encoding": "gzip"})
        eq("小于 gzip_min_length 不压", (st, h.get("content-encoding")), (200, None))

        # ---- auth_basic ----
        code, asite = create_site("auth", port, hosts=["auth.test"],
                                  options={"basic_auth_users": {"alice": "s3cret"},
                                           "basic_auth_realm": "ops"})
        eq("建基本认证站", code, 201)
        add_route(asite["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        st, h, _ = get(port, "/p", host="auth.test")
        eq("无凭据 → 401", st, 401)
        check("401 带 WWW-Authenticate", h.get("www-authenticate", "").lower().startswith('basic realm="ops"'),
              h.get("www-authenticate"))
        eq("口令错 → 401", get(port, "/p", host="auth.test",
                             headers={"Authorization": "Basic " + b64("alice:wrong")})[0], 401)
        eq("口令对 → 200", get(port, "/p", host="auth.test",
                             headers={"Authorization": "Basic " + b64("alice:s3cret")})[0], 200)
        eq("不存在的用户 → 401", get(port, "/p", host="auth.test",
                                headers={"Authorization": "Basic " + b64("bob:s3cret")})[0], 401)
        _, sites = api("GET", "/api/sites")
        stored = next(s for s in sites if s["name"] == "auth")["options"]["basic_auth_users"]["alice"]
        check("口令以 {SHA} 存库、不落明文",
              stored.startswith("{SHA}") and "s3cret" not in stored, stored)

        # ---- allow_methods ----
        code, msite = create_site("methods", port, hosts=["m.test"],
                                  options={"allow_methods": ["GET", "HEAD"]})
        eq("建方法白名单站", code, 201)
        add_route(msite["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        eq("GET 放行", get(port, "/m", host="m.test")[0], 200)
        st, h, _ = get(port, "/m", host="m.test", method="POST", body=b"x")
        eq("POST → 405", st, 405)
        allow = h.get("allow", "").lower()
        check("405 带 Allow: GET, HEAD", "get" in allow and "post" not in allow, allow)

        # ---- limit_req ----
        code, rsite = create_site("rate", port, hosts=["rate.test"],
                                  options={"rate_limit_rps": 2, "rate_limit_burst": 0})
        eq("建限流站", code, 201)
        add_route(rsite["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        codes = [get(port, "/r", host="rate.test")[0] for _ in range(6)]
        eq("首个请求放行", codes[0], 200)
        check("超出速率 → 503", codes.count(503) >= 4, codes)

        code, r2 = create_site("rate429", port, hosts=["r429.test"],
                               options={"rate_limit_rps": 1, "rate_limit_burst": 0,
                                        "rate_limit_status": 429})
        eq("建 429 限流站", code, 201)
        add_route(r2["id"], [{"url": f"http://127.0.0.1:{UP['a']}"}])
        codes = [get(port, "/r", host="r429.test")[0] for _ in range(4)]
        check("限流返回码可配 429", 429 in codes, codes)

        # ---- limit_conn ----
        code, csite = create_site("conn", port, hosts=["conn.test"], options={"conn_limit": 1})
        eq("建限连站", code, 201)
        add_route(csite["id"], [{"url": f"http://127.0.0.1:{UP['slow']}"}], health="")
        codes = []

        def once():
            codes.append(get(port, "/c", host="conn.test", timeout=20)[0])

        t1 = threading.Thread(target=once)
        t1.start()
        time.sleep(0.2)  # 等第一路真正占住连接
        codes.append(get(port, "/c", host="conn.test", timeout=20)[0])
        t1.join()
        eq("第二路并发被限 → 503", sorted(codes), [200, 503])
        eq("连接释放后可再进来", get(port, "/c", host="conn.test", timeout=20)[0], 200)

        # ---- WebSocket ----
        code, wsite = create_site("ws", port, hosts=["ws.test"])
        eq("建 WebSocket 站", code, 201)
        add_route(wsite["id"], [{"url": f"http://127.0.0.1:{UP['ws']}"}])
        kind, data = ws_roundtrip(port, "ws.test", "/ws", "ping")
        eq("WebSocket 文本帧往返", (kind, data), ("TEXT", "ws:ping"))

        # ---- 参数校验 ----
        eq("gzip_level 越界 → 400", create_site("bad-gz", 18130, options={"gzip_level": 99})[0], 400)
        eq("限流返回码非法 → 400",
           create_site("bad-rate", 18130, options={"rate_limit_status": 418})[0], 400)
        eq("方法名非法 → 400", create_site("bad-method", 18130, options={"allow_methods": ["GE T"]})[0], 400)
        eq("认证口令为空 → 400",
           create_site("bad-auth", 18130, options={"basic_auth_users": {"bob": ""}})[0], 400)

    @case("运维接口：reload / status / metrics / logs")
    def ops():
        st, _, body = get(PORTS["http"], "/log-me")
        eq("产生一条访问日志", st, 200)
        time.sleep(1.6)  # 等日志批量落库
        code, rows = api("GET", "/api/logs?limit=50")
        eq("查询日志", code, 200)
        check("日志里有刚才的请求",
              any(r.get("path") == "/log-me" for r in rows), str(rows[:2])[:300])
        code, rows = api("GET", "/api/logs?status=4xx&limit=200")
        check("按状态段过滤", code == 200 and all(400 <= r["status"] < 500 for r in rows),
              str(rows[:2])[:200])

        code, rel = api("POST", "/api/reload")
        eq("reload 成功", code, 200)
        code, status = api("GET", "/api/status")
        eq("status 正常", code, 200)
        check("status 里有 http/tcp/udp 端口集合",
              set(status["http_ports"]) >= {PORTS["http"], PORTS["static"], PORTS["spa"]}
              and status["tcp_ports"] and status["udp_ports"], status)
        code, met = api("GET", "/api/metrics")
        check("metrics 有数据", code == 200 and met["total"] > 0, met.get("total"))
        code, ov = api("GET", "/api/overview")
        check("overview 完整", code == 200 and ov["sites"]["total"] > 0
              and ov["metrics"]["total"] > 0 and ov["ports"]["http"], str(ov)[:200])

    for fn in (
        http_basic, http_vhost, http_prefix, http_balance, http_guard,
        static_site, spa_site, redirect_site, fastcgi_site, stream_sites,
        tls_site, http_extras, validation, toggle, ops,
    ):
        if only and only not in fn.case_name:
            continue
        fn()


# ---------------------------------------------------------------- 主流程


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="跑完不关实例")
    parser.add_argument("-k", dest="only", default="", help="只跑名字含该关键字的用例")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    for name, port in {**{str(v): v for v in PORTS.values()}, **{str(v): v for v in UP.values()},
                       "admin": ADMIN}.items():
        if not port_free(port):
            print(f"[x] 端口 {port} 已被占用，先关掉再跑")
            return 2

    servers = [
        start_http_upstream(UP["a"], "a"),
        start_http_upstream(UP["b"], "b"),
        start_http_upstream(UP["err"], "err"),
        start_http_upstream(UP["slow"], "slow"),
    ]
    start_ws_upstream(UP["ws"])
    socks = [start_fastcgi(UP["fcgi"]), start_tcp_echo(UP["tcp"]), start_udp_echo(UP["udp"])]
    proc = start_instance()
    prepare_dirs()  # start_instance 会清空数据目录，目录内容要在它之后铺
    print(f"[i] 实例已起 pid={proc.pid} 控制台 http://127.0.0.1:{ADMIN} 数据 {HOME}\n")
    try:
        run_cases(args.only)
    finally:
        if args.keep:
            print(f"\n[i] 实例保留在 pid={proc.pid}，用完记得 stop（删 data/_verify 即可）")
        else:
            stop_instance(proc)
        for s in servers:
            s.shutdown()
            s.server_close()
        for s in socks:
            s.close()

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n共 {len(RESULTS)} 项，通过 {len(RESULTS) - len(failed)}，失败 {len(failed)}")
    for name, _, detail in failed:
        print(f"  [x] {name}  —— {detail.splitlines()[0] if detail else ''}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())