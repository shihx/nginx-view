"""生产入口。

两种跑法等价：

- `nginx-view --port 8000`（打包成 exe / pip 安装后的命令）
- `uvicorn nginxview.main:app`（源码模式，等价于 CLI 默认参数）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__
from .api import create_app
from .engine import ProxyEngine
from .store import Store

# Nuitka 编译后 __compiled__ 会出现在模块全局，PyInstaller 则设置 sys.frozen
FROZEN = bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def _exe_dir() -> Path:
    """打包后把数据目录放在可执行文件旁边，方便用户直接看到 data/。"""
    for cand in (sys.argv[0], sys.executable):
        if not cand:
            continue
        p = Path(cand).resolve()
        if p.parent.exists():
            return p.parent
    return Path.cwd()


def _base_dir() -> Path:
    env = os.environ.get("NGINXVIEW_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if FROZEN:
        return _exe_dir()
    return Path(__file__).resolve().parents[2]


def _web_dist() -> Path | None:
    """前端产物位置：显式指定 → 打包内置 → 包目录 → 数据目录旁 → 源码项目根。"""
    here = Path(__file__).resolve()
    cands: list[Path] = []
    env = os.environ.get("NGINXVIEW_WEB")
    if env:
        cands.append(Path(env).expanduser().resolve())
    meipass = getattr(sys, "_MEIPASS", None)  # PyInstaller onefile 解包目录
    if meipass:
        cands.append(Path(meipass) / "web" / "dist")
    cands.append(here.parents[1] / "web" / "dist")  # src/web/dist
    cands.append(_base_dir() / "web" / "dist")  # <home>/web/dist
    cands.append(here.parents[2] / "web" / "dist")  # <项目根>/web/dist（源码模式）
    for c in cands:
        if (c / "index.html").is_file():
            return c
    return None


def build(
    home: str | None = None,
    db: str | None = None,
    bind: str | None = None,
) -> tuple[Store, ProxyEngine, object]:
    """按命令行/环境变量装配一套运行时，返回 (store, engine, app)。"""
    if home:
        os.environ["NGINXVIEW_HOME"] = str(Path(home).expanduser().resolve())
    base = _base_dir()
    db_path = Path(db).expanduser().resolve() if db else Path(
        os.environ.get("NGINXVIEW_DB", str(base / "data" / "nginxview.db"))
    )
    bind_host = bind or os.environ.get("NGINXVIEW_BIND", "0.0.0.0")
    store = Store(str(db_path))
    engine = ProxyEngine(bind_host=bind_host, cert_dir=base / "data" / "certs")
    app = create_app(store, engine, static_dir=_web_dist())
    return store, engine, app


def _deps_origin() -> str:
    """启动日志里标出依赖来自项目 vendor 还是本地环境，迁移后一眼能查。"""
    try:
        import aiohttp

        here = Path(aiohttp.__file__).resolve().parents[1]
    except Exception:  # pragma: no cover - 只用于日志
        return "未知"
    vendor = _base_dir() / "vendor"
    try:
        rel = here.relative_to(vendor)
        return f"项目内置 vendor/{rel.parts[0] if rel.parts else ''}"
    except ValueError:
        return f"本地环境 {here}"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="nginx-view",
        description="Web 管理的反向代理（在线配置，不用 nginx.conf）",
    )
    p.add_argument("--host", default=os.environ.get("NGINXVIEW_ADMIN_HOST", "127.0.0.1"),
                   help="控制台监听地址，默认 127.0.0.1（对外暴露请自行加鉴权）")
    p.add_argument("--port", type=int, default=int(os.environ.get("NGINXVIEW_ADMIN_PORT", "8000")),
                   help="控制台端口，默认 8000")
    p.add_argument("--bind", default=os.environ.get("NGINXVIEW_BIND", "0.0.0.0"),
                   help="数据面（代理端口）绑定地址，默认 0.0.0.0")
    p.add_argument("--home", default=None,
                   help="数据目录，默认取可执行文件同级的 data/（源码模式为项目根）")
    p.add_argument("--db", default=None, help="SQLite 路径，默认为 <home>/data/nginxview.db")
    p.add_argument("--version", action="version", version=f"nginx-view {__version__}")
    return p.parse_args(argv)


def _pid_file() -> Path:
    return _base_dir() / "data" / "nginxview.pid"


def _write_pid(host: str, port: int) -> None:
    """写 pid 文件，供 stop/reload/status 找到正在跑的实例。"""
    path = _pid_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"pid": os.getpid(), "host": host, "port": port, "started_at": int(time.time())},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _clear_pid() -> None:
    path = _pid_file()
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        if int(info.get("pid", 0)) != os.getpid():
            return  # 不是自己写的，别乱删
    except (OSError, ValueError):
        return
    try:
        path.unlink()
    except OSError:
        pass


def run(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    os.environ["NGINXVIEW_ADMIN_HOST"] = args.host
    os.environ["NGINXVIEW_ADMIN_PORT"] = str(args.port)
    store, engine, app = build(home=args.home, db=args.db, bind=args.bind)

    import logging

    import uvicorn

    from .runtime import describe, install_event_loop

    loop_name = install_event_loop()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("nginxview").info("运行时 %s，事件循环 %s", describe(), loop_name)
    logging.getLogger("nginxview").info("依赖 %s", _deps_origin())
    logging.getLogger("nginxview").info("控制台 http://%s:%s（pid %s）", args.host, args.port, os.getpid())

    # 用 Server 而不是 uvicorn.run，才能把句柄交给 /api/shutdown 做优雅退出
    # proxy_headers=False：uvicorn 默认会把 X-Forwarded-For 写成 request.client，
    # 那样 reload/shutdown 的「只认真实对端」就形同虚设（挂在反代后面时谁都能停机）；
    # 客户端 IP 的展示仍由 api.client_key 自己读这个头，两者分工不冲突。
    config = uvicorn.Config(
        app, host=args.host, port=args.port, log_level="info", proxy_headers=False
    )
    server = uvicorn.Server(config)
    app.state.server = server
    _write_pid(args.host, args.port)
    try:
        server.run()
    except KeyboardInterrupt:
        logging.getLogger("nginxview").info("收到 Ctrl+C，正在退出")
    finally:
        _clear_pid()
        logging.getLogger("nginxview").info("已停止")


if __name__ == "__main__":
    run()


# `uvicorn nginxview.main:app` 用：被导入时装配一份默认运行时（直接 `python -m` 时跳过，避免重复建 Store）
if __name__ != "__main__":
    store, engine, app = build()
