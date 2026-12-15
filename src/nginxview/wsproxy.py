"""WebSocket 透传：对齐 nginx 的 proxy_http_version 1.1 + Upgrade/Connection 升级。

做法是双向桥接：客户端 <-> 本进程 <-> 上游，帧级转发（文本/二进制），
ping/pong 由 aiohttp 各自接管，因此不需要手写心跳。
"""

from __future__ import annotations

import asyncio
import logging

from aiohttp import WSMsgType, web

from .balancer import NoHealthyUpstream
from .config import Options, Route, Site, build_upstream_url

log = logging.getLogger("nginxview.ws")

# 这些头由 aiohttp 的握手自己生成，原样转发会握手失败
SKIP_HEADERS = frozenset(
    {
        "host",
        "connection",
        "upgrade",
        "content-length",
        "transfer-encoding",
        "sec-websocket-key",
        "sec-websocket-version",
        "sec-websocket-extensions",
        "sec-websocket-protocol",
        "sec-websocket-accept",
    }
)


def is_websocket(request: web.Request) -> bool:
    return "websocket" in request.headers.get("Upgrade", "").lower()


def _ws_url(url: str) -> str:
    if url.startswith("https://"):
        return "wss://" + url[len("https://") :]
    if url.startswith("http://"):
        return "ws://" + url[len("http://") :]
    return url


def _requested_protocols(request: web.Request) -> list[str]:
    out: list[str] = []
    for chunk in request.headers.getall("Sec-WebSocket-Protocol", []):
        for item in chunk.split(","):
            name = item.strip()
            if name and name not in out:
                out.append(name)
    return out


def _upstream_headers(request: web.Request, opts: Options, client_ip: str) -> dict[str, str]:
    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() not in SKIP_HEADERS
    }
    headers["X-Real-IP"] = client_ip
    prior = request.headers.get("X-Forwarded-For")
    headers["X-Forwarded-For"] = f"{prior}, {client_ip}" if prior else client_ip
    for name, value in opts.request_headers:
        headers[name] = value
    return headers


async def _pump(src, dst) -> None:
    async for msg in src:
        if msg.type == WSMsgType.TEXT:
            await dst.send_str(msg.data)
        elif msg.type == WSMsgType.BINARY:
            await dst.send_bytes(msg.data)
        elif msg.type == WSMsgType.ERROR:
            break
    try:
        await dst.close()
    except Exception:  # 对端可能已经关了
        pass


async def proxy(
    request: web.Request,
    engine,
    meta: dict,
    site: Site,
    route: Route,
    path: str,
    query: str,
    client_ip: str,
) -> web.StreamResponse:
    session = engine.session
    if session is None:
        raise web.HTTPServiceUnavailable(text="engine not started")

    opts = site.options
    try:
        upstream = engine.pick(route, client_ip)
    except NoHealthyUpstream:
        raise web.HTTPServiceUnavailable(text="nginx-view: no healthy upstream") from None

    url = _ws_url(build_upstream_url(route, upstream, path, query))
    protocols = _requested_protocols(request)
    headers = _upstream_headers(request, opts, client_ip)

    # 先连上游：连不上还能正经回 502；连上之后才开始本地握手，此时再出错只能关连接
    try:
        ws_up = await session.ws_connect(
            url,
            headers=headers,
            protocols=protocols,
            autoping=True,
            max_msg_size=0,
            timeout=opts.connect_timeout,
            compress=False,
        )
    except asyncio.TimeoutError:
        engine.report(route, upstream.url, False)
        raise web.HTTPGatewayTimeout(text="nginx-view: WebSocket 上游超时") from None
    except Exception as exc:
        engine.report(route, upstream.url, False)
        raise web.HTTPBadGateway(text=f"nginx-view: WebSocket 上游握手失败 {exc!r}") from None

    engine.report(route, upstream.url, True)
    meta["upstream"] = upstream.url
    meta["route"] = f"{route.path_prefix} (ws)"
    meta["status"] = 101

    peer = web.WebSocketResponse(protocols=protocols or (), autoping=True, max_msg_size=0, compress=False)
    try:
        await peer.prepare(request)
    except Exception:
        await ws_up.close()
        raise

    try:
        await asyncio.gather(
            _pump(peer, ws_up),
            _pump(ws_up, peer),
            return_exceptions=True,
        )
    finally:
        meta["size"] = 0
        if not ws_up.closed:
            await ws_up.close()
    return peer