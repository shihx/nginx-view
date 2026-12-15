"""gzip 压缩：对齐 nginx 的 gzip / gzip_types / gzip_min_length / gzip_comp_level / gzip_vary。

判定顺序刻意和 nginx 一致：
  1. 站点开了 gzip，且客户端 Accept-Encoding 里有 gzip；
  2. 状态码不是 1xx / 204 / 304，方法是 HEAD 就不压（nginx 也不压）；
  3. 上游已经压过（有 Content-Encoding）不二次压；Range 请求不压（压了没法做分片）；
  4. Content-Type 在 gzip_types 里，text/html 永远算在内；
  5. 长度小于 gzip_min_length 不压（长度未知时按要压处理）。
"""

from __future__ import annotations

import zlib

from .config import Options

# nginx 里 text/html 是隐含成员，不写也压
IMPLICIT_TYPES = frozenset({"text/html"})


def _mime(content_type: str | None) -> str:
    return (content_type or "").split(";")[0].strip().lower()


def client_accepts(request) -> bool:
    """Accept-Encoding 里是否接受 gzip（* 也算）。"""
    raw = request.headers.get("Accept-Encoding", "")
    for token in raw.split(","):
        name = token.split(";")[0].strip().lower()
        if name in ("gzip", "x-gzip", "*"):
            return True
    return False


def eligible(
    request,
    opts: Options,
    *,
    status: int,
    content_type: str | None,
    length: int | None = None,
    already_encoded: bool = False,
) -> bool:
    if not opts.gzip:
        return False
    if request.method.upper() == "HEAD":
        return False
    if status < 200 or status in (204, 304):
        return False
    if already_encoded or "range" in request.headers:
        return False
    mime = _mime(content_type)
    if not mime:
        return False
    allowed = set(opts.gzip_types) | IMPLICIT_TYPES
    if mime not in allowed:
        return False
    if length is not None and length < opts.gzip_min_length:
        return False
    return client_accepts(request)


def new_stream(level: int):
    """流式压：代理转发用，边收边压，不把响应攒进内存。"""
    return zlib.compressobj(max(1, min(9, level)), zlib.DEFLATED, 31)


def encode_bytes(data: bytes, level: int) -> bytes:
    enc = new_stream(level)
    return enc.compress(data) + enc.flush()


def apply_headers(resp) -> None:
    """压过的响应要摘掉 Content-Length（长度变了），并补 Vary。"""
    resp.headers.pop("Content-Length", None)
    resp.headers["Content-Encoding"] = "gzip"
    vary = resp.headers.get("Vary")
    if not vary:
        resp.headers["Vary"] = "Accept-Encoding"
    elif "accept-encoding" not in vary.lower():
        resp.headers["Vary"] = f"{vary}, Accept-Encoding"