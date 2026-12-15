"""FastCGI 客户端：把 HTTP 请求交给 PHP-FPM 之类的后端（对应 nginx 的 fastcgi_pass）。

只实现 RESPONDER 角色：BEGIN_REQUEST → PARAMS → STDIN，读回 STDOUT 拼成响应。
支持 host:port 与 unix:/path/to/php.sock 两种 target。
"""

from __future__ import annotations

import asyncio
import logging
import struct
from urllib.parse import unquote

from aiohttp import web

from .config import Site, ip_allowed
from .static import resolve_root

log = logging.getLogger("nginxview.fastcgi")

FCGI_BEGIN_REQUEST = 1
FCGI_END_REQUEST = 3
FCGI_PARAMS = 4
FCGI_STDIN = 5
FCGI_STDOUT = 6
FCGI_STDERR = 7
FCGI_RESPONDER = 1
FCGI_VERSION = 1
REQ_ID = 1
MAX_CONTENT = 65535
CHUNK = 8192

HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def _record(rtype: int, content: bytes) -> bytes:
    return struct.pack("!BBHHBB", FCGI_VERSION, rtype, REQ_ID, len(content), 0, 0) + content


def _len_field(n: int) -> bytes:
    if n < 128:
        return struct.pack("!B", n)
    return struct.pack("!I", n | 0x80000000)


def _pairs(params: dict[str, str]) -> bytes:
    out = bytearray()
    for name, value in params.items():
        nb = str(name).encode()
        vb = str(value).encode()
        out += _len_field(len(nb)) + _len_field(len(vb)) + nb + vb
    return bytes(out)


def _script_rel(site: Site, url_path: str) -> str:
    """URL → 相对 root 的脚本路径；目录请求补 index（php 的 index.php）。"""
    rel = unquote(url_path).lstrip("/")
    opts = site.options
    if rel == "" or rel.endswith("/"):
        rel += opts.fcgi_index
    return rel


def build_params(site: Site, request, url_path: str, query: str, script_rel: str, root, client_ip: str) -> dict:
    opts = site.options
    peer_port = ""
    transport = request.transport
    sock = transport.get_extra_info("sockname") if transport else None
    if sock:
        peer_port = str(sock[1])
    host_header = request.headers.get("Host", "")
    server_name = host_header.split(":")[0] or "localhost"
    script_name = "/" + script_rel
    params = {
        "GATEWAY_INTERFACE": "CGI/1.1",
        "SERVER_SOFTWARE": "nginx-view",
        "SERVER_PROTOCOL": f"HTTP/{request.version.major}.{request.version.minor}",
        "REQUEST_METHOD": request.method,
        "REQUEST_URI": url_path + (("?" + query) if query else ""),
        "DOCUMENT_URI": url_path,
        "SCRIPT_NAME": script_name,
        "SCRIPT_FILENAME": str(root / script_rel),
        "DOCUMENT_ROOT": str(root),
        "QUERY_STRING": query,
        "SERVER_NAME": server_name,
        "SERVER_PORT": peer_port,
        "REMOTE_ADDR": client_ip,
        "REMOTE_PORT": "",
        "CONTENT_TYPE": request.headers.get("Content-Type", ""),
        "CONTENT_LENGTH": request.headers.get("Content-Length", ""),
        "REDIRECT_STATUS": "200",  # PHP-FPM 需要它，否则回 "Access denied"
    }
    for name, value in request.headers.items():
        key = "HTTP_" + name.upper().replace("-", "_")
        if key in ("HTTP_CONTENT_TYPE", "HTTP_CONTENT_LENGTH", "HTTP_HOST"):
            continue
        params[key] = value
    params.update({k: v for k, v in opts.fcgi_params})
    return params


async def _connect(target: str, timeout: float):
    if target.startswith("unix:"):
        path = target[5:]
        return await asyncio.wait_for(asyncio.open_unix_connection(path), timeout=timeout)
    host, _, port = target.rpartition(":")
    return await asyncio.wait_for(asyncio.open_connection(host, int(port)), timeout=timeout)


async def _read_record(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    head = await reader.readexactly(8)
    _ver, rtype, _rid, clen, _plen, _pad = struct.unpack("!BBHHBB", head)
    body = await reader.readexactly(clen) if clen else b""
    if _pad:
        await reader.readexactly(_pad)
    return rtype, body


def _split_response(raw: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
    """CGI 响应 → (状态码, 头列表, 正文)。"""
    for sep in (b"\r\n\r\n", b"\n\n"):
        idx = raw.find(sep)
        if idx != -1:
            head, body = raw[:idx], raw[idx + len(sep) :]
            break
    else:
        return 200, [], raw
    status = 200
    headers: list[tuple[str, str]] = []
    for line in head.replace(b"\r\n", b"\n").split(b"\n"):
        if not line.strip():
            continue
        name, _, value = line.decode("latin-1").partition(":")
        name, value = name.strip(), value.strip()
        if name.lower() == "status":
            try:
                status = int(value.split()[0])
            except (ValueError, IndexError):
                status = 200
        elif name.lower() not in HOP_HEADERS:
            headers.append((name, value))
    return status, headers, body


async def handle(request, site: Site, url_path: str, query: str, client_ip: str) -> web.StreamResponse:
    opts = site.options
    if not ip_allowed(client_ip, opts):
        raise web.HTTPForbidden(text="nginx-view: ip not allowed")

    root = resolve_root(opts.root or ".")
    script_rel = _script_rel(site, url_path)
    limit = opts.client_max_body_size
    if limit and request.content_length and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(
            max_size=limit,
            text=f"nginx-view: 请求体超过 client_max_body_size（{limit} 字节）",
        )
    body = await request.read() if request.can_read_body else b""

    try:
        reader, writer = await _connect(opts.target, opts.connect_timeout)
    except (OSError, asyncio.TimeoutError, ValueError) as exc:
        log.warning("FastCGI 连不上 %s：%s", opts.target, exc)
        raise web.HTTPBadGateway(text=f"nginx-view: 连不上 FastCGI 后端 {opts.target}") from None

    try:
        params = build_params(site, request, url_path, query, script_rel, root, client_ip)
        payload = bytearray()
        payload += _record(FCGI_BEGIN_REQUEST, struct.pack("!HB5s", FCGI_RESPONDER, 0, b"\x00" * 5))
        blob = _pairs(params)
        for i in range(0, len(blob), MAX_CONTENT):
            payload += _record(FCGI_PARAMS, blob[i : i + MAX_CONTENT])
        payload += _record(FCGI_PARAMS, b"")
        for i in range(0, len(body), MAX_CONTENT):
            payload += _record(FCGI_STDIN, body[i : i + MAX_CONTENT])
        payload += _record(FCGI_STDIN, b"")
        writer.write(bytes(payload))
        await writer.drain()

        raw = bytearray()
        stderr = bytearray()
        while True:
            rtype, chunk = await asyncio.wait_for(_read_record(reader), timeout=opts.read_timeout)
            if rtype == FCGI_STDOUT:
                raw += chunk
            elif rtype == FCGI_STDERR:
                stderr += chunk
            elif rtype == FCGI_END_REQUEST:
                break
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as exc:
        log.warning("FastCGI 读响应失败 %s：%s", opts.target, exc)
        raise web.HTTPGatewayTimeout(text="nginx-view: FastCGI 后端响应超时") from None
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass

    if stderr:
        log.info("FastCGI stderr（%s）：%s", opts.target, stderr.decode("utf-8", "replace")[:2000])

    status, headers, out = _split_response(bytes(raw))
    resp = web.Response(status=status, body=out)
    resp.headers.pop("Content-Type", None)
    for name, value in headers:
        resp.headers[name] = value
    if "Content-Type" not in resp.headers and out:
        resp.headers["Content-Type"] = "text/html; charset=UTF-8"
    for name, value in opts.response_headers:
        resp.headers[name] = value
    return resp
