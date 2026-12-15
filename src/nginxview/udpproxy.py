"""UDP 四层转发：对应 nginx 的 stream { server { listen 53 udp; } }。

DNS / NTP / Syslog / 自研 UDP 服务都能过。每个客户端地址一条上游会话，
超过 read_timeout 没流量就收工；字节量与耗时照样进指标和访问日志。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from .config import Site, Snapshot, ip_allowed
from .tcpproxy import TcpEvent

log = logging.getLogger("nginxview.udp")

IDLE_TICK = 1.0


class _Session(asyncio.DatagramProtocol):
    """一个客户端 ↔ 一个上游 socket。"""

    def __init__(self, proxy: "UdpProxy", port: int, client, target: str) -> None:
        self.proxy = proxy
        self.port = port
        self.client = client
        self.target = target
        self.transport: asyncio.DatagramTransport | None = None
        self.started = time.perf_counter()
        self.last = time.monotonic()
        self.up = 0
        self.down = 0
        self.closed = False

    def connection_made(self, transport) -> None:  # noqa: D102
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: D102
        self.last = time.monotonic()
        self.down += len(data)
        server = self.proxy._servers_transport.get(self.port)
        if server is not None:
            try:
                server.sendto(data, self.client)
            except (OSError, RuntimeError):
                self.close("send failed")

    def error_received(self, exc) -> None:  # noqa: D102
        log.debug("UDP 上游错误 %s -> %s：%s", self.client, self.target, exc)

    def close(self, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        if self.transport is not None:
            self.transport.close()
        self.proxy._forget(self.port, self.client)
        self.proxy._emit(
            self.port,
            self.started,
            200 if not reason else 502,
            self.down,
            self.target,
            self.client[0] if self.client else "",
            reason,
        )


class _ServerProto(asyncio.DatagramProtocol):
    """监听端：收客户端报文，转发到上游。"""

    def __init__(self, proxy: "UdpProxy", port: int, site: Site) -> None:
        self.proxy = proxy
        self.port = port
        self.site = site
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:  # noqa: D102
        self.transport = transport
        self.proxy._servers_transport[self.port] = transport

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: D102
        self.proxy.on_client_datagram(self.port, self.site, data, addr)

    def error_received(self, exc) -> None:  # noqa: D102
        log.debug("UDP 监听 %s 报错：%s", self.port, exc)


class UdpProxy:
    def __init__(self, bind_host: str = "0.0.0.0") -> None:
        self._bind_host = bind_host
        self._servers: dict[int, asyncio.DatagramTransport] = {}
        self._servers_transport = self._servers
        self._protos: dict[int, _ServerProto] = {}
        self._sites: dict[int, Site] = {}
        self._sigs: dict[int, tuple] = {}
        self._sessions: dict[tuple[int, tuple], _Session] = {}
        self._record: Callable[[TcpEvent], None] | None = None
        self._janitor: asyncio.Task | None = None
        self.active = 0
        self.total = 0
        self.bytes_in = 0
        self.bytes_out = 0

    @property
    def ports(self) -> set[int]:
        return set(self._servers)

    def site_for(self, port: int) -> Site | None:
        return self._sites.get(port)

    # ---- 生命周期 ----

    @staticmethod
    def _sig(site: Site) -> tuple:
        """配置指纹：没变就别重绑端口（Windows 上 UDP 立刻重绑会撞 10048）。"""
        o = site.options
        return (o.target, o.allow_ips, o.deny_ips, o.read_timeout, o.connect_timeout)

    async def sync(self, snapshot: Snapshot, record: Callable[[TcpEvent], None]) -> None:
        self._record = record
        want: dict[int, Site] = {}
        for site in snapshot.sites:
            if not site.is_udp:
                continue
            for port in site.listen:
                want[port] = site

        for port in list(self._servers):
            site = want.get(port)
            if site is None or self._sigs.get(port) != self._sig(site):
                self._close_port(port)

        loop = asyncio.get_running_loop()
        for port, site in want.items():
            if port in self._servers:
                self._sites[port] = site
                continue
            for attempt in range(3):
                try:
                    transport, _proto = await loop.create_datagram_endpoint(
                        lambda s=site, p=port: _ServerProto(self, p, s),
                        local_addr=(self._bind_host, port),
                    )
                except OSError as exc:
                    if attempt == 2:
                        log.error("UDP 端口 %s 绑定失败：%s", port, exc)
                    else:
                        await asyncio.sleep(0.2)
                    continue
                self._servers[port] = transport
                self._sites[port] = site
                self._sigs[port] = self._sig(site)
                log.info("UDP 转发 %s -> %s", port, site.options.target)
                break

        if self._servers and self._janitor is None:
            self._janitor = asyncio.create_task(self._idle_loop())

    async def stop(self) -> None:
        if self._janitor is not None:
            self._janitor.cancel()
            try:
                await self._janitor
            except (asyncio.CancelledError, Exception):
                pass
            self._janitor = None
        for port in list(self._servers):
            self._close_port(port)

    def _close_port(self, port: int) -> None:
        for key in [k for k in self._sessions if k[0] == port]:
            self._sessions[key].close("port closed")
        transport = self._servers.pop(port, None)
        self._protos.pop(port, None)
        self._sites.pop(port, None)
        self._sigs.pop(port, None)
        if transport is not None:
            transport.close()

    # ---- 收发 ----

    def on_client_datagram(self, port: int, site: Site, data: bytes, addr) -> None:
        key = (port, addr)
        sess = self._sessions.get(key)
        opts = site.options
        if sess is None and not ip_allowed(addr[0] if addr else "", opts):
            self._emit(port, time.perf_counter(), 403, 0, opts.target, addr[0] if addr else "", "ip not allowed")
            return
        if sess is None:
            self.total += 1
            sess = _Session(self, port, addr, opts.target)
            self._sessions[key] = sess
            sess.up += len(data)
            self.bytes_in += len(data)
            asyncio.create_task(self._open(sess, opts, data))
            return
        sess.last = time.monotonic()
        sess.up += len(data)
        self.bytes_in += len(data)
        if sess.transport is not None:
            try:
                sess.transport.sendto(data)
            except (OSError, RuntimeError):
                sess.close("send failed")

    async def _open(self, sess: _Session, opts, first: bytes) -> None:
        host, _, tport = opts.target.rpartition(":")
        loop = asyncio.get_running_loop()
        try:
            transport, _ = await asyncio.wait_for(
                loop.create_datagram_endpoint(lambda: sess, remote_addr=(host, int(tport))),
                timeout=opts.connect_timeout,
            )
        except (OSError, asyncio.TimeoutError, ValueError) as exc:
            sess.close(f"connect failed: {exc.__class__.__name__}")
            return
        sess.transport = transport
        self.active += 1
        sess.last = time.monotonic()
        # 补发触发建连的第一条报文
        try:
            transport.sendto(first)
        except (OSError, RuntimeError):
            sess.close("send failed")

    def _forget(self, port: int, addr) -> None:
        if self._sessions.pop((port, addr), None) is not None:
            self.active = max(0, self.active - 1)

    def _emit(self, port, started, status, size, target, client_ip, reason) -> None:
        rec = self._record
        if rec is None:
            return
        self.bytes_out += size
        try:
            rec(
                TcpEvent(
                    ts=time.time(),
                    host=f"udp:{port}",
                    port=port,
                    status=status,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    size=size,
                    upstream=target,
                    client_ip=client_ip,
                    reason=reason or "udp",
                )
            )
        except Exception:  # noqa: BLE001
            log.exception("UDP 事件记录失败")

    async def _idle_loop(self) -> None:
        while True:
            await asyncio.sleep(IDLE_TICK)
            now = time.monotonic()
            for sess in list(self._sessions.values()):
                opts = self._sites.get(sess.port)
                timeout = opts.options.read_timeout if opts else 60.0
                if now - sess.last > timeout:
                    sess.close("idle timeout")
