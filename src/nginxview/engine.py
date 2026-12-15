"""反向代理内核：路由快照 + 动态端口 + 无重启热更新 + 负载均衡 + 健康检查。"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import aiohttp
from aiohttp import web

from .balancer import Balancer, NoHealthyUpstream
from .certs import CertManager
from .config import Options, Route, Site, Snapshot, Upstream, build_upstream_url, ip_allowed
from .fastcgi import handle as fastcgi_handle
from .limits import Limiters
from .metrics import Metrics
from .static import serve as serve_static
from .tcpproxy import TcpEvent, TcpProxy
from .udpproxy import UdpProxy
from . import access, compress, wsproxy

log = logging.getLogger("nginxview.engine")

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

# 这些状态码视为上游异常，计入熔断
BAD_STATUS = frozenset({502, 503, 504})
# 只有这些方法可以安全重试另一台
RETRYABLE = frozenset({"GET", "HEAD", "OPTIONS"})

CHUNK = 64 * 1024
ENGINE_KEY = web.AppKey("engine", object)


def _build_url(route: Route, upstream: Upstream, path: str, query: str) -> str:
    return build_upstream_url(route, upstream, path, query)


def _forward_headers(request: web.Request, client_ip: str, host_header: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    conn_tokens: set[str] = set()
    for name, value in request.headers.items():
        low = name.lower()
        if low == "connection":
            conn_tokens |= {t.strip().lower() for t in value.split(",") if t.strip()}
            continue
        if low in HOP_BY_HOP:
            continue
        headers[name] = value
    for token in conn_tokens:
        for name in [n for n in headers if n.lower() == token]:
            headers.pop(name, None)

    prior = request.headers.get("X-Forwarded-For")
    headers["X-Forwarded-For"] = f"{prior}, {client_ip}" if prior else client_ip
    headers["X-Forwarded-Proto"] = request.scheme
    headers["X-Forwarded-Host"] = host_header
    headers["X-Real-IP"] = client_ip
    return headers


@dataclass(slots=True)
class AccessRecord:
    ts: float
    host: str
    method: str
    path: str
    status: int
    duration_ms: float
    size: int
    upstream: str
    client_ip: str
    route: str
    ua: str


class BodyTooLarge(Exception):
    """流式上传超限，用来在发送途中打断，而不是先读完再判断。"""


async def _capped(stream, limit: int):
    total = 0
    while True:
        chunk = await stream.read(CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise BodyTooLarge(f"{total} > {limit}")
        yield chunk


async def _handle(request: web.Request) -> web.StreamResponse:
    """外圈：计时 + 取上下文，异常路径也留下一条访问记录。"""
    engine: ProxyEngine = request.app[ENGINE_KEY]
    transport = request.transport
    peer = transport.get_extra_info("peername") if transport else None
    client_ip = peer[0] if peer else ""
    host_header = request.headers.get("Host", "")
    path, _, query = request.raw_path.partition("?")

    meta = {"status": 0, "size": 0, "upstream": "", "route": "", "log": True}
    started = time.perf_counter()
    try:
        return await _dispatch(request, engine, meta, host_header, path, query, client_ip)
    except web.HTTPException as exc:
        meta["status"] = exc.status
        raise
    finally:
        engine.record(
            AccessRecord(
                ts=time.time(),
                host=host_header,
                method=request.method,
                path=path,
                status=meta["status"] or 500,
                duration_ms=(time.perf_counter() - started) * 1000,
                size=meta["size"],
                upstream=meta["upstream"],
                client_ip=client_ip,
                route=meta["route"],
                ua=request.headers.get("User-Agent", "")[:200],
            ),
            keep_log=bool(meta["log"]),
        )


def _site_key(site: Site, local_port: int | None) -> str:
    """限流限连的计数口径：同一个站点 + 同一个客户端 IP。"""
    host = site.hosts[0] if site.hosts else "*"
    return f"{site.kind}@{local_port}:{host}"


def _too_many(reason: str, status: int, retry_after: bool = False) -> web.Response:
    headers = {"Retry-After": "1"} if retry_after else {}
    return web.Response(status=status, text=f"nginx-view: {reason}", headers=headers)


async def _dispatch(request, engine, meta, host_header, path, query, client_ip):
    """按站点类型分流：反代 / 静态目录 / Web 服务 / 跳转 / FastCGI。"""
    transport = request.transport
    sock = transport.get_extra_info("sockname") if transport else None
    local_port = sock[1] if sock else None

    hit = engine.snapshot.resolve(host_header, path, local_port)
    if hit is None:
        raise web.HTTPNotFound(text="nginx-view: no matching site/route")
    site, route = hit
    opts = site.options
    meta["log"] = opts.access_log

    # 顺序和 nginx 的请求处理阶段一致：IP 限制 → 方法 → 鉴权 → 限流 → 限连
    if not ip_allowed(client_ip, opts):
        raise web.HTTPForbidden(text="nginx-view: ip not allowed")

    access.check_method(request, opts)

    denied = access.check_basic(request, opts)
    if denied is not None:
        meta["status"] = denied.status
        return denied

    key = f"{_site_key(site, local_port)}|{client_ip}"
    if not engine.limits.allow_request(key, opts.rate_limit_rps, opts.rate_limit_burst):
        meta["status"] = opts.rate_limit_status
        return _too_many("请求过于频繁（limit_req）", opts.rate_limit_status, retry_after=True)

    if opts.conn_limit and not engine.limits.enter(key, opts.conn_limit):
        meta["status"] = opts.rate_limit_status
        return _too_many("同一来源并发连接过多（limit_conn）", opts.rate_limit_status)

    try:
        return await _serve(request, engine, meta, site, route, host_header, path, query, client_ip)
    finally:
        if opts.conn_limit:
            engine.limits.leave(key)


async def _serve(request, engine, meta, site: Site, route: Route | None, host_header, path, query, client_ip):
    """通过前置检查之后，真正按站点类型出内容。"""
    opts = site.options
    if site.kind == "redirect":
        meta["route"] = "redirect"
        return _redirect(site, path, query, meta)

    if site.kind == "fastcgi":
        meta["route"] = "fastcgi"
        meta["upstream"] = opts.target
        resp = await fastcgi_handle(request, site, path, query, client_ip)
        meta["status"] = resp.status
        meta["size"] = len(resp.body) if isinstance(resp.body, (bytes, bytearray)) else 0
        return _gzip_fastcgi(request, opts, resp)

    if site.serves_files:
        meta["route"] = "static" if site.kind == "static" else "spa"
        resp = await serve_static(request, site, path)
        meta["status"] = resp.status
        meta["size"] = getattr(resp, "_nv_size", None) or resp.content_length or 0
        return resp

    assert route is not None
    meta["route"] = route.path_prefix
    if wsproxy.is_websocket(request):
        return await wsproxy.proxy(request, engine, meta, site, route, path, query, client_ip)
    return await _proxy(request, engine, meta, site, route, host_header, path, query, client_ip)


def _gzip_fastcgi(request, opts: Options, resp: web.Response) -> web.Response:
    """FastCGI 的响应体本来就在内存里，直接整体压掉。"""
    body = resp.body
    if not isinstance(body, (bytes, bytearray)):
        return resp
    if not compress.eligible(
        request,
        opts,
        status=resp.status,
        content_type=resp.headers.get("Content-Type"),
        length=len(body),
        already_encoded="Content-Encoding" in resp.headers,
    ):
        return resp
    headers = {
        name: value
        for name, value in resp.headers.items()
        if name.lower() not in ("content-length", "content-encoding")
    }
    out = web.Response(status=resp.status, body=compress.encode_bytes(bytes(body), opts.gzip_level), headers=headers)
    compress.apply_headers(out)
    return out


def _redirect(site: Site, path: str, query: str, meta: dict) -> web.Response:
    """server 级 301/302 跳转，对齐 nginx 的 return / rewrite。"""
    opts = site.options
    target = opts.redirect_to
    if opts.keep_path:
        if target.endswith("/"):
            target = target + path.lstrip("/")
        elif not path.startswith("/"):
            target = target + "/" + path
        else:
            target = target + path
        if query:
            target += ("&" if "?" in target else "?") + query
    meta["status"] = opts.redirect_code
    meta["size"] = 0
    resp = web.Response(status=opts.redirect_code, headers={"Location": target})
    body = f"<html><body><a href=\"{target}\">Moved to {target}</a></body></html>"
    resp.text = body
    resp.content_type = "text/html"
    for name, value in site.options.response_headers:
        resp.headers[name] = value
    meta["size"] = len(body)
    return resp


async def _proxy(request, engine, meta, site: Site, route: Route, host_header, path, query, client_ip):
    session = engine.session
    if session is None:
        raise web.HTTPServiceUnavailable(text="engine not started")

    opts: Options = site.options
    limit = opts.client_max_body_size
    if limit and request.content_length and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(
            max_size=limit,
            actual_size=request.content_length,
            text=f"nginx-view: 请求体超过 client_max_body_size（{limit} 字节）",
        )

    headers = _forward_headers(request, client_ip, host_header)
    for name, value in opts.request_headers:
        headers[name] = value

    data = None
    if request.can_read_body:
        data = _capped(request.content, limit) if limit else request.content
        if request.content_length is not None:
            headers["Content-Length"] = str(request.content_length)
        else:
            headers.pop("Content-Length", None)

    timeout = aiohttp.ClientTimeout(
        total=None, sock_connect=opts.connect_timeout, sock_read=opts.read_timeout
    )

    attempts = 2 if request.method in RETRYABLE else 1
    resp: aiohttp.ClientResponse | None = None
    upstream: Upstream | None = None
    last_exc: Exception | None = None
    timed_out = False

    for attempt in range(attempts):
        try:
            upstream = engine.pick(route, client_ip)
        except NoHealthyUpstream:
            raise web.HTTPServiceUnavailable(text="nginx-view: no healthy upstream")

        url = _build_url(route, upstream, path, query)
        try:
            resp = await session.request(
                request.method,
                url,
                headers=headers,
                data=data,
                allow_redirects=False,
                timeout=timeout,
            )
        except BodyTooLarge:
            raise web.HTTPRequestEntityTooLarge(
                max_size=limit,
                text=f"nginx-view: 请求体超过 client_max_body_size（{limit} 字节）",
            ) from None
        except asyncio.TimeoutError as exc:
            engine.report(route, upstream.url, False)
            timed_out = True
            last_exc = exc
            continue
        except aiohttp.ClientError as exc:
            engine.report(route, upstream.url, False)
            last_exc = exc
            continue

        engine.report(route, upstream.url, resp.status not in BAD_STATUS)
        if resp.status in BAD_STATUS and attempt + 1 < attempts:
            resp.release()
            resp = None
            continue
        break

    if resp is None:
        if timed_out:
            raise web.HTTPGatewayTimeout(
                text=f"nginx-view: 上游超时（connect {opts.connect_timeout}s / read {opts.read_timeout}s）"
            )
        raise web.HTTPBadGateway(text=f"upstream error: {last_exc!r}")

    meta["status"] = resp.status
    if upstream is not None:
        meta["upstream"] = upstream.url

    # gzip：上游没压过、类型和长度都满足才压，压的时候流式进行，不把响应攒进内存
    gz = compress.eligible(
        request,
        opts,
        status=resp.status,
        content_type=resp.headers.get("Content-Type"),
        length=resp.content_length,
        already_encoded="Content-Encoding" in resp.headers,
    )

    out = web.StreamResponse(status=resp.status, reason=resp.reason)
    for raw_name, raw_value in resp.raw_headers:
        name = raw_name.decode("latin-1")
        low = name.lower()
        if low in HOP_BY_HOP:
            continue
        if gz and low in ("content-length", "content-encoding"):
            continue
        out.headers.add(name, raw_value.decode("latin-1"))
    if upstream is not None:
        out.headers["X-Upstream"] = upstream.url
    for name, value in opts.response_headers:
        out.headers[name] = value
    if gz:
        compress.apply_headers(out)

    size = 0
    try:
        await out.prepare(request)
        if request.method != "HEAD" and resp.status not in (204, 304):
            encoder = compress.new_stream(opts.gzip_level) if gz else None
            async for chunk in resp.content.iter_chunked(CHUNK):
                await out.write(encoder.compress(chunk) if encoder is not None else chunk)
                size += len(chunk)
            if encoder is not None:
                tail = encoder.flush()
                if tail:
                    await out.write(tail)
        await out.write_eof()
    except ConnectionResetError:
        log.debug("client disconnected during %s", request.path)
    finally:
        meta["size"] = size
        resp.release()
    return out


class ProxyEngine:
    """数据面。对外只有四件事：start / apply / report / stop。"""

    def __init__(
        self,
        bind_host: str = "0.0.0.0",
        health_interval: float = 5.0,
        cert_dir: str | Path | None = None,
    ) -> None:
        self._bind_host = bind_host
        self._health_interval = health_interval
        self.health_enabled = True
        self.probe_timeout = 3.0
        self._snapshot = Snapshot()
        self.balancer = Balancer()
        self.limits = Limiters()
        self.cert_manager = CertManager(cert_dir) if cert_dir else None
        self._tls: set[int] = set()
        self._cert_gen = -1
        self._app = web.Application(client_max_size=0)
        self._app[ENGINE_KEY] = self
        self._app.router.add_route("*", "/{tail:.*}", _handle)
        self._session: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None
        self._sites: dict[int, web.TCPSite] = {}
        self.tcp = TcpProxy(bind_host)
        self.udp = UdpProxy(bind_host)
        self._health_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.metrics = Metrics()
        self.on_access: Callable[[AccessRecord], None] | None = None

    # ---- 只读访问 ----

    @property
    def snapshot(self) -> Snapshot:
        return self._snapshot

    @property
    def session(self) -> aiohttp.ClientSession | None:
        return self._session

    @property
    def ports(self) -> set[int]:
        return set(self._sites)

    @property
    def bind_host(self) -> str:
        return self._bind_host

    @property
    def health_interval(self) -> float:
        return self._health_interval

    @property
    def tcp_ports(self) -> set[int]:
        return self.tcp.ports

    @property
    def udp_ports(self) -> set[int]:
        return self.udp.ports

    # ---- 生命周期 ----

    async def start(self) -> None:
        if self._runner is not None:
            return
        self._session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=0, limit_per_host=0, ttl_dns_cache=30),
            auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=300),
            headers={"Server": "nginx-view"},
        )
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        self._health_task = asyncio.create_task(self._health_loop())

    async def stop(self) -> None:
        if self._health_task is not None:
            self._health_task.cancel()
            try:
                await self._health_task
            except (asyncio.CancelledError, Exception):
                pass
            self._health_task = None
        async with self._lock:
            for port in list(self._sites):
                await self._sites.pop(port).stop()
            await self.tcp.stop()
            await self.udp.stop()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    # ---- 热更新 ----

    async def apply(self, snapshot: Snapshot) -> None:
        """先原子换快照，再同步监听端口；在途请求继续用旧快照跑完。"""
        self._snapshot = snapshot
        self.balancer.reset_counters()
        self.balancer.prune(snapshot)
        async with self._lock:
            await self._sync_ports(snapshot)

    async def _sync_ports(self, snapshot: Snapshot) -> None:
        want = set(snapshot.http_ports)
        want_tcp = set(snapshot.tcp_ports)
        clash = want & want_tcp
        if clash:
            raise RuntimeError(f"端口 {sorted(clash)} 同时被 HTTP 站点与 TCP 站点占用")
        want_tls = set(snapshot.tls_ports)
        if want_tls and self.cert_manager is None:
            raise RuntimeError("配置了 TLS 站点，但引擎启动时未指定证书目录")

        gen = self.cert_manager.generation if self.cert_manager else -1
        rebind_tls = gen != self._cert_gen
        self._cert_gen = gen

        # 1. 先让不再需要的 HTTP 监听让出端口（http <-> tcp 迁移也在这里完成）
        for port in sorted(list(self._sites)):
            plain_changed = (port in want_tls) != (port in self._tls)
            if port not in want or plain_changed or (rebind_tls and port in want_tls):
                await self._sites.pop(port).stop()
                self._tls.discard(port)

        # 2. 同步四层转发（TCP + UDP）
        await self.tcp.sync(snapshot, self._record_tcp)
        await self.udp.sync(snapshot, self._record_tcp)

        # 3. 再拉起新的 HTTP 端口
        for port in sorted(want - set(self._sites)):
            if self._runner is None:
                raise RuntimeError("engine not started")
            ssl_ctx = None
            if port in want_tls:
                assert self.cert_manager is not None
                ssl_ctx = self.cert_manager.server_context
            site = web.TCPSite(
                self._runner,
                self._bind_host,
                port,
                ssl_context=ssl_ctx,
                reuse_address=True,
            )
            await site.start()
            self._sites[port] = site
            if port in want_tls:
                self._tls.add(port)

    # ---- 负载均衡 / 健康 ----

    def pick(self, route: Route, client_ip: str = "") -> Upstream:
        return self.balancer.pick(route, client_ip)

    def report(self, route: Route, upstream_url: str, ok: bool) -> None:
        self.balancer.report(route, upstream_url, ok)

    def record(self, rec: AccessRecord, keep_log: bool = True) -> None:
        """请求收尾：先更新内存指标，再交给外部管道（如有）。必须不抛异常。"""
        self.metrics.observe(rec)
        if not keep_log:
            return
        callback = self.on_access
        if callback is not None:
            try:
                callback(rec)
            except Exception:
                log.exception("访问记录处理失败")

    def _record_tcp(self, ev: TcpEvent) -> None:
        self.record(
            AccessRecord(
                ts=ev.ts,
                host=f"tcp:{ev.port}",
                method="TCP",
                path=ev.upstream,
                status=ev.status,
                duration_ms=ev.duration_ms,
                size=ev.size,
                upstream=ev.upstream,
                client_ip=ev.client_ip,
                route="tcp",
                ua=ev.reason,
            )
        )

    def set_health(self, enabled: bool | None = None, interval: float | None = None, timeout: float | None = None) -> None:
        """运行期调整主动探测参数，不重启、不断连。"""
        if enabled is not None:
            self.health_enabled = bool(enabled)
        if interval is not None:
            self._health_interval = max(1.0, float(interval))
        if timeout is not None:
            self.probe_timeout = max(0.2, float(timeout))

    async def _health_loop(self) -> None:
        while True:
            try:
                if self.health_enabled:
                    targets = [
                        (u, r.health_path)
                        for site in self._snapshot.sites
                        for r in site.routes
                        if r.health_path
                        for u in r.upstreams
                    ]
                    if targets:
                        await asyncio.gather(
                            *(self._probe(u, path) for u, path in targets), return_exceptions=True
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("health loop error")
            await asyncio.sleep(self._health_interval)

    async def _probe(self, upstream: Upstream, path: str) -> None:
        session = self._session
        if session is None:
            return
        url = upstream.url.rstrip("/") + (path if path.startswith("/") else "/" + path)
        try:
            async with session.get(
                url,
                timeout=aiohttp.ClientTimeout(total=self.probe_timeout),
                allow_redirects=False,
            ) as resp:
                ok = resp.status < 500
        except Exception:
            ok = False
        self.balancer.set_healthy(upstream.url, ok)
