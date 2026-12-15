"""访问日志管道：非阻塞入队 → 批量落库，绝不阻塞转发路径。"""

from __future__ import annotations

import asyncio
import logging
import random
import time

log = logging.getLogger("nginxview.logs")


class AccessPipeline:
    def __init__(
        self,
        store,
        metrics,
        sample: float = 1.0,
        enabled: bool = True,
        batch: int = 200,
        interval: float = 1.0,
        maxsize: int = 20000,
        retain_days: int = 7,
    ) -> None:
        self._store = store
        self._metrics = metrics
        self.sample = sample
        self.enabled = enabled
        self.retain_days = retain_days
        self._batch = batch
        self._interval = interval
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._purge_at = time.time() + 3600
        self.dropped = 0
        self.written = 0

    # ---------- 运行期可调参数 ----------

    @property
    def batch(self) -> int:
        return self._batch

    @batch.setter
    def batch(self, value: int) -> None:
        self._batch = max(1, int(value))

    @property
    def flush_interval(self) -> float:
        return self._interval

    @flush_interval.setter
    def flush_interval(self, value: float) -> None:
        self._interval = max(0.01, float(value))

    @property
    def queued(self) -> int:
        return self._queue.qsize()

    # ---------- 写入侧 ----------

    def push(self, rec) -> None:
        """在请求结束的 finally 里被调用，必须极快且不抛异常。指标由引擎统计，这里只管落库。"""
        if not self.enabled:
            return
        if self.sample < 1.0 and random.random() > self.sample:
            return
        try:
            self._queue.put_nowait(rec)
        except asyncio.QueueFull:
            self.dropped += 1

    async def flush(self) -> int:
        batch = []
        while not self._queue.empty():
            batch.append(self._queue.get_nowait())
        if not batch:
            return 0
        await asyncio.to_thread(self._store.insert_logs, batch)
        self.written += len(batch)
        return len(batch)

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """协作式停止：先让当前批次写完，再收尾，避免 cancel 掉正在落的批。"""
        self._stopping = True
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except asyncio.TimeoutError:
                self._task.cancel()
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception("日志任务退出异常")
            self._task = None
        await self.flush()

    async def _run(self) -> None:
        while not self._stopping:
            try:
                try:
                    first = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue

                batch = [first]
                deadline = time.monotonic() + self._interval
                while len(batch) < self._batch and not self._stopping:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        batch.append(await asyncio.wait_for(self._queue.get(), remaining))
                    except asyncio.TimeoutError:
                        break

                await asyncio.to_thread(self._store.insert_logs, batch)
                self.written += len(batch)
                await self._maybe_purge()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("访问日志落库失败，丢弃本批")
                await asyncio.sleep(0.5)
        await self.flush()

    async def _maybe_purge(self) -> None:
        if time.time() < self._purge_at or self.retain_days <= 0:
            return
        self._purge_at = time.time() + 3600
        removed = await asyncio.to_thread(self._store.purge_logs, self.retain_days)
        if removed:
            log.info("清理过期访问日志 %s 条", removed)
