"""静态文件服务：本地文件夹 / Web 服务（前端打包产物）。

行为对齐 nginx 的 root + index + autoindex + try_files ... /index.html 组合。
"""

from __future__ import annotations

import html
import mimetypes
import os
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote, unquote

from aiohttp import web

from . import compress
from .config import Options, Site

IMMUTABLE = {"Cache-Control": "public, max-age=31536000, immutable"}
NO_CACHE = {"Cache-Control": "no-cache"}
FILE_CHUNK = 64 * 1024


def _home() -> Path:
    """项目根：优先 NGINXVIEW_HOME，否则启动目录。"""
    env = os.environ.get("NGINXVIEW_HOME")
    if env:
        return Path(env).expanduser()
    return Path.cwd()


def resolve_root(root: str) -> Path:
    """把配置里的 root 解析成绝对路径。

    支持三种写法，迁机器后不容易坏：
      {home}/web/dist   项目根（start.bat 所在目录）
      ~/sites/blog      用户目录
      D:\\site\\dist     或 /var/www/html 绝对路径（原样用）
      相对路径            相对启动目录
    """
    raw = (root or "").replace("{home}", str(_home()))
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    return path


def _root_of(opts: Options) -> Path:
    return resolve_root(opts.root)


def _bad_segments(rel: str) -> bool:
    return any(seg == ".." for seg in rel.split("/"))


def _has_dot_segment(rel: str) -> bool:
    return any(seg.startswith(".") for seg in rel.split("/") if seg)


async def _file(request: web.Request, path: Path, opts: Options, status: int = 200) -> web.StreamResponse:
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if compress.eligible(request, opts, status=status, content_type=ctype, length=size):
        return await _file_gzip(request, path, opts, ctype, status)

    resp = web.FileResponse(path, status=status)
    resp.headers["X-Served-By"] = "nginx-view"
    if status == 200:
        for name, value in opts.response_headers:
            resp.headers[name] = value
    # FileResponse 的 content_length 要到 prepare 时才有，这里先记下文件大小给日志/指标用
    resp._nv_size = size
    return resp


async def _file_gzip(
    request: web.Request, path: Path, opts: Options, ctype: str, status: int
) -> web.StreamResponse:
    """边读文件边压，不把大文件整个塞进内存。"""
    out = web.StreamResponse(status=status, headers={"Content-Type": ctype})
    out.headers["X-Served-By"] = "nginx-view"
    try:
        out.headers["Last-Modified"] = formatdate(path.stat().st_mtime, usegmt=True)
    except OSError:
        pass
    if status == 200:
        for name, value in opts.response_headers:
            out.headers[name] = value
    compress.apply_headers(out)

    encoder = compress.new_stream(opts.gzip_level)
    total = 0
    await out.prepare(request)
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(FILE_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                await out.write(encoder.compress(chunk))
        await out.write(encoder.flush())
        await out.write_eof()
    except ConnectionResetError:
        pass
    out._nv_size = total
    return out


def _listing(request: web.Request, directory: Path, url_path: str) -> web.Response:
    rows = []
    entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    if url_path != "/":
        parent = url_path.rstrip("/").rsplit("/", 1)[0] + "/"
        rows.append(f'<li><a href="{html.escape(parent)}">../</a></li>')
    for entry in entries:
        if entry.name.startswith("."):
            continue
        name = entry.name + ("/" if entry.is_dir() else "")
        href = quote(name)
        size = "" if entry.is_dir() else f"<span>{entry.stat().st_size}</span>"
        rows.append(f'<li><a href="{href}">{html.escape(name)}</a>{size}</li>')

    body = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Index of {html.escape(url_path)}</title>
<style>
body{{font:14px/1.7 -apple-system,Segoe UI,Microsoft YaHei,sans-serif;background:#0b0e14;color:#e6edf6;padding:32px}}
h1{{font-size:16px;font-weight:600;margin:0 0 16px}}
ul{{list-style:none;padding:0;margin:0;max-width:720px}}
li{{display:flex;justify-content:space-between;border-bottom:1px solid #1f2937}}
a{{color:#35e0c4;text-decoration:none;padding:6px 0}}
a:hover{{text-decoration:underline}}
span{{color:#78879d;font-variant-numeric:tabular-nums}}
</style></head>
<body><h1>Index of {html.escape(url_path)}</h1><ul>{''.join(rows)}</ul>
<footer style="margin-top:20px;color:#78879d">nginx-view</footer></body></html>"""
    return web.Response(text=body, content_type="text/html", charset="utf-8")


async def serve(request: web.Request, site: Site, url_path: str) -> web.StreamResponse:
    opts = site.options
    root = _root_of(opts)
    if not root.is_dir():
        raise web.HTTPNotFound(text=f"nginx-view: root 不存在 {root}")

    rel = unquote(url_path).lstrip("/")
    if _bad_segments(rel):
        raise web.HTTPNotFound(text="nginx-view: bad path")
    if opts.hide_dotfiles and _has_dot_segment(rel):
        raise web.HTTPNotFound(text="nginx-view: hidden path")

    target = (root / rel).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        raise web.HTTPNotFound(text="nginx-view: path escape") from None

    if target.is_dir():
        if not url_path.endswith("/"):
            # nginx 对「目录少了结尾斜杠」回 301；aiohttp 的 HTTPPermanentRedirect 是 308，
            # 会保留 POST 方法，和 nginx 的行为不一致，这里显式用 301。
            location = url_path + "/"
            if request.query_string:
                location += "?" + request.query_string
            raise web.HTTPMovedPermanently(location=location)
        for name in opts.index_files:
            index = target / name
            if index.is_file():
                return await _file(request, index, opts)
        if opts.autoindex:
            return _listing(request, target, url_path)
        raise web.HTTPForbidden(text="nginx-view: no index, autoindex off")

    if target.is_file():
        return await _file(request, target, opts)

    # SPA 回退：路径里没有扩展名（或不是 /assets/xxx.js 这种）就交给前端路由
    if site.kind == "spa":
        last = rel.rsplit("/", 1)[-1]
        looks_like_asset = "." in last and not last.startswith(".")
        if opts.spa_fallback and not looks_like_asset:
            index_name = opts.index_files[0] if opts.index_files else "index.html"
            index = root / index_name
            if index.is_file():
                return await _file(request, index, opts)
    raise web.HTTPNotFound(text="nginx-view: file not found")