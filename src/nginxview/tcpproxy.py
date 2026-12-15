"""TCP 透传：给数据库（MySQL/PG/Redis）或任意四层服务做端口转发。

只做字节搬运，不解析协议；连接数、字节量、成功率照样进指标和访问日志。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Callable

from .config import Site, Snapshot, ip_allowed

log = logging.getLogger("nginxview.tcp")

CHUNK = 64 * 1024


@dataclass(slots=True)
class TcpEvent:
    """一条 TCP 会话的结果，形状对齐 HTTP 的 AccessRecord。"""

    ts: float
    host: str
    port: int
    status: int
    duration_ms: float
    size: int
    upstream: str
    client_ip: str
    reason: str = ""


class TcpProxy:
    """按端口维护 asyncio.Server，热更新时原地重绑。"""

    def __init__(self, bind_host: str = "0.0.0.0") -> None:
        self._bind_host = bind_host
        self._servers: dict[int, asyncio.AbstractServer] = {}
        self._sites: dict[int, Site] = {}
        # 运行统计（概览页展示）
        self.active = 0
        self.total = 0
        self.bytes_in = 0
        self.bytes_out = 0

    @property
    def ports(self) -> set[int]:
        return set(self._servers)

    def site_for(self, port: int) -> Site | None:
        return self._sites.get(port)

    async def sync(
        self,
        snapshot: Snapshot,
        record: Callable[[TcpEvent], None],
    ) -> None:
        want: dict[int, Site] = {}
        for site in snapshot.sites:
            if not site.is_tcp:
                continue
            for port in site.listen:
                want[port] = site

        for port in list(self._servers):
            old = self._sites.get(port)
            if port not in want or want[port] is not old:
                server = self._servers.pop(port)
                self._sites.pop(port, None)
                server.close()
                try:
                    await server.wait_closed()
                except Exception:  # noqa: BLE001
                    pass

        for port, site in want.items():
            if port in self._servers:
                continue
            try:
                server = await asyncio.start_server(
                    lambda r, w, s=site, p=port: self._serve(r, w, s, p, record),
                    host=self._bind_host,
                    port=port,
                    reuse_address=True,
                )
            except OSError as exc:
                log.error("TCP 端口 %s 绑定失败：%s", port, exc)
                continue
            self._servers[port] = server
            self._sites[port] = site
            log.info("TCP 转发 %s -> %s", port, site.options.target)

    async def stop(self) -> None:
        for server in self._servers.values():
            server.close()
        for server in self._servers.values():
            try:
                await server.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        self._servers.clear()
        self._sites.clear()

    # ---- 单条连接 ----

    async def _serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        site: Site,
        port: int,
        record: Callable[[TcpEvent], None],
    ) -> None:
        started = time.perf_counter()
        peer = writer.get_extra_info("peername")
        client_ip = peer[0] if peer else ""
        opts = site.options
        target = opts.target
        host, _, tport = target.rpartition(":")
        up_bytes = 0
        status = 200
        reason = ""
        self.active += 1
        self.total += 1

        if not ip_allowed(client_ip, opts):
            status, reason = 403, "ip not allowed"
            self.active -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            self._emit(record, started, port, status, 0, target, client_ip, reason)
            return

        up_writer: asyncio.StreamWriter | None = None
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(host, int(tport)), timeout=opts.connect_timeout
            )
        except (OSError, asyncio.TimeoutError) as exc:
            status, reason = 502, f"connect failed: {exc.__class__.__name__}"
            self.active -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            self._emit(record, started, port, status, 0, target, client_ip, reason)
            return

        counters = {"up": 0, "down": 0}

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter, key: str) -> None:
            try:
                while True:
                    # 读超时即视为空闲会话，直接收工
                    chunk = await asyncio.wait_for(src.read(CHUNK), timeout=opts.read_timeout)
                    if not chunk:
                        break
                    counters[key] += len(chunk)
                    dst.write(chunk)
                    await dst.drain()
            except (asyncio.TimeoutError, ConnectionResetError, BrokenPipeError, OSError):
                pass
            finally:
                try:
                    dst.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await dst.wait_closed()
                except Exception:  # noqa: BLE001
                    pass

        try:
            await asyncio.gather(
                pipe(reader, up_writer, "up"),
                pipe(up_reader, writer, "down"),
            )
        finally:
            self.active -= 1
            self.bytes_in += counters["up"]
            self.bytes_out += counters["down"]
            up_bytes = counters["down"]
            self._emit(record, started, port, status, up_bytes, target, client_ip, reason)

    @staticmethod
    def _emit(record, started, port, status, size, target, client_ip, reason) -> None:
        try:
            record(
                TcpEvent(
                    ts=time.time(),
                    host="",
                    port=port,
                    status=status,
                    duration_ms=(time.perf_counter() - started) * 1000,
                    size=size,
                    upstream=target,
                    client_ip=client_ip,
                    reason=reason,
                )
            )
        except Exception:  # noqa: BLE001
            log.exception("TCP 事件记录失败")
