"""管理 API。控制面：写库 → 立即重建快照 → 推给内核，不重启进程。"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from .auth import COOKIE_NAME, DEFAULT_USER, Auth, password_problem
from .balancer import STRATEGIES
from .certs import validate_pair
from .config import (
    KIND_LABELS,
    KIND_TCP,
    KIND_UDP,
    KINDS,
    ConfigError,
    Snapshot,
    options_to_dict,
    parse_options,
)
from .engine import ProxyEngine
from .logs import AccessPipeline
from .static import resolve_root
from .store import Store

log = logging.getLogger("nginxview")

# 不需要登录就能访问的接口：健康检查 + 登录/初始化 + 退出
PUBLIC_API = {
    "/api/health",
    "/api/auth/me",
    "/api/auth/login",
    "/api/auth/setup",
    "/api/auth/logout",
    # 本机运维口（reload / stop）：自己校验来源必须是回环，不走会话
    "/api/reload",
    "/api/shutdown",
}


def auth_enabled() -> bool:
    """NGINXVIEW_AUTH=off 只用于本机调试与自动化测试，启动时会打警告。"""
    return os.environ.get("NGINXVIEW_AUTH", "on").strip().lower() not in (
        "off",
        "0",
        "false",
        "no",
    )


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip()
    if h.startswith("["):  # [::1]:8000
        h = h[1:].split("]")[0]
    elif h.count(":") == 1:  # 1.2.3.4:80
        h = h.split(":")[0]
    return h in ("127.0.0.1", "::1", "localhost", "0:0:0:0:0:0:0:1")


class UpstreamIn(BaseModel):
    url: str
    weight: int = Field(default=1, ge=1, le=1000)

    @field_validator("url")
    @classmethod
    def _check_url(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("upstream 必须以 http:// 或 https:// 开头")
        return v.rstrip("/")


class SiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    hosts: list[str] = Field(default_factory=lambda: ["*"])
    listen: list[int] = Field(default_factory=lambda: [80])
    tls: bool = False
    enabled: bool = True
    kind: str = "http"
    options: dict = Field(default_factory=dict)

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, v: str) -> str:
        if v not in KINDS:
            raise ValueError(f"站点类型只能是 {', '.join(KINDS)}")
        return v

    @field_validator("listen")
    @classmethod
    def _check_ports(cls, v: list[int]) -> list[int]:
        if not v:
            raise ValueError("至少需要一个监听端口")
        for p in v:
            if not 1 <= p <= 65535:
                raise ValueError(f"端口越界: {p}")
        return sorted(set(v))


class SitePatch(BaseModel):
    name: str | None = None
    hosts: list[str] | None = None
    listen: list[int] | None = None
    tls: bool | None = None
    enabled: bool | None = None
    kind: str | None = None
    options: dict | None = None

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, v: str | None) -> str | None:
        if v is not None and v not in KINDS:
            raise ValueError(f"站点类型只能是 {', '.join(KINDS)}")
        return v


class RouteIn(BaseModel):
    path_prefix: str = "/"
    strip_prefix: bool = False
    upstreams: list[UpstreamIn] = Field(min_length=1)
    sort: int = 0
    strategy: str = "round_robin"
    health_path: str | None = None
    max_fails: int = Field(default=3, ge=1, le=100)
    fail_timeout: int = Field(default=10, ge=1, le=3600)

    @field_validator("path_prefix")
    @classmethod
    def _check_prefix(cls, v: str) -> str:
        return v if v.startswith("/") else "/" + v

    @field_validator("strategy")
    @classmethod
    def _check_strategy(cls, v: str) -> str:
        if v not in STRATEGIES:
            raise ValueError(f"策略只能是 {', '.join(STRATEGIES)}")
        return v

    @field_validator("health_path")
    @classmethod
    def _check_health(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        return v if v.startswith("/") else "/" + v


class CertIn(BaseModel):
    cert_pem: str = Field(min_length=32)
    key_pem: str = Field(min_length=32)
    domain: str | None = None


class LoginIn(BaseModel):
    username: str = ""
    password: str = ""


class SetupIn(BaseModel):
    username: str = DEFAULT_USER
    password: str
    token: str | None = None


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


def _days_left(not_after: str | None) -> int | None:
    if not not_after:
        return None
    try:
        expires = datetime.fromisoformat(not_after)
    except ValueError:
        return None
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return max(0, (expires - datetime.now(timezone.utc)).days)


class SettingsIn(BaseModel):
    # 访问日志
    log_enabled: bool | None = None
    log_sample: float | None = Field(default=None, ge=0.0, le=1.0)
    retain_days: int | None = Field(default=None, ge=0, le=3650)
    log_batch: int | None = Field(default=None, ge=1, le=5000)
    log_flush_ms: int | None = Field(default=None, ge=50, le=60000)
    # 健康检查
    health_enabled: bool | None = None
    health_interval: float | None = Field(default=None, ge=1.0, le=600.0)
    probe_timeout: float | None = Field(default=None, ge=0.2, le=60.0)
    # 新站点默认参数
    default_client_max_body_size: int | None = Field(default=None, ge=0, le=1 << 40)
    default_connect_timeout: float | None = Field(default=None, ge=0.1, le=300.0)
    default_read_timeout: float | None = Field(default=None, ge=0.1, le=3600.0)
    default_access_log: bool | None = None
    # 控制台会话
    session_hours: float | None = Field(default=None, ge=0.02, le=720.0)


def admin_addr() -> tuple[str, int]:
    """控制台地址。

    `nginx-view --port 8080` 走 main.run，会先把地址写进环境变量；
    直接用 `uvicorn nginxview.main:app --port 8080` 时没人写环境变量，
    这里再从命令行补一次，免得设置页显示成默认的 8000。
    """
    host = os.environ.get("NGINXVIEW_ADMIN_HOST") or ""
    port = os.environ.get("NGINXVIEW_ADMIN_PORT") or ""
    if host and port:
        return host, int(port)
    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg == "--host" and i + 1 < len(argv):
            host = argv[i + 1]
        elif arg.startswith("--host="):
            host = arg.split("=", 1)[1]
        elif arg == "--port" and i + 1 < len(argv):
            port = argv[i + 1]
        elif arg.startswith("--port="):
            port = arg.split("=", 1)[1]
    try:
        port_num = int(port) if port else 8000
    except ValueError:
        port_num = 8000
    return host or "127.0.0.1", port_num


def create_app(
    store: Store,
    engine: ProxyEngine,
    static_dir: str | Path | None = None,
) -> FastAPI:
    started = time.time()

    current = store.load_settings()
    pipeline = AccessPipeline(
        store,
        engine.metrics,
        sample=float(current.get("log_sample", 1.0)),
        enabled=bool(current.get("log_enabled", True)),
        retain_days=int(current.get("retain_days", 7)),
        batch=int(current.get("log_batch", 200)),
        interval=max(0.05, float(current.get("log_flush_ms", 1000)) / 1000),
    )
    engine.on_access = pipeline.push
    engine.set_health(
        enabled=bool(current.get("health_enabled", True)),
        interval=float(current.get("health_interval", 5.0)),
        timeout=float(current.get("probe_timeout", 3.0)),
    )

    admin_host, admin_port = admin_addr()

    # ---------- 控制台鉴权 ----------
    auth = Auth(store, enabled=auth_enabled())
    setup_token: str | None = None

    def session_hours() -> float:
        try:
            value = float(store.load_settings().get("session_hours", 12))
        except (TypeError, ValueError):
            return 12.0
        return max(1 / 60, min(720.0, value))

    def cookie_secure(request: Request) -> bool:
        flag = os.environ.get("NGINXVIEW_COOKIE_SECURE", "").strip().lower()
        if flag in ("1", "true", "yes", "on"):
            return True
        return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"

    def set_session(response: Response, token: str, secure: bool) -> None:
        hours = session_hours()
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=int(hours * 3600),
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
        )

    def client_key(request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    if auth.enabled:
        env_pwd = os.environ.get("NGINXVIEW_ADMIN_PASSWORD")
        if auth.setup_required and env_pwd:
            try:
                auth.create(os.environ.get("NGINXVIEW_ADMIN_USER", DEFAULT_USER), env_pwd)
                log.info("已按 NGINXVIEW_ADMIN_PASSWORD 创建管理员 %s", auth.username)
            except ValueError as exc:
                log.warning("环境变量里的初始密码不可用：%s", exc)
        if auth.setup_required and not is_loopback(admin_host):
            setup_token = secrets.token_urlsafe(18)
            log.warning(
                "控制台监听 %s 且还没有管理员：远程初始化需要 token %s（或在环境变量里设 NGINXVIEW_ADMIN_PASSWORD）",
                admin_host,
                setup_token,
            )
    else:
        log.warning("控制台鉴权已关闭（NGINXVIEW_AUTH=off），只应在调试或内网测试时使用")

    def local_only(request: Request) -> bool:
        """本机运维口（reload/stop）只认真实对端地址，不信 X-Forwarded-For。"""
        peer = request.client.host if request.client else ""
        return peer in {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"}

    def runtime_info() -> dict:
        try:
            loop = type(asyncio.get_running_loop()).__name__
        except RuntimeError:
            loop = "unknown"
        return {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "pid": os.getpid(),
            "loop": loop,
            "bind": engine.bind_host,
            "admin": f"{admin_host}:{admin_port}",
            "db": store.path,
            "uptime_s": round(time.time() - started, 1),
            "health_interval": engine.health_interval,
            "health_enabled": engine.health_enabled,
            "probe_timeout": engine.probe_timeout,
            "auth": {
                "enabled": auth.enabled,
                "setup_required": auth.setup_required if auth.enabled else False,
                "username": auth.username,
                "session_hours": session_hours(),
            },
        }

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await engine.start()
        await engine.apply(await asyncio.to_thread(store.snapshot))
        await pipeline.start()
        yield
        await pipeline.stop()
        engine.on_access = None
        await engine.stop()
        store.close()

    app = FastAPI(title="nginx-view", version="0.1.0", lifespan=lifespan)
    app.state.pipeline = pipeline
    app.state.auth = auth
    app.state.setup_token = setup_token
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def auth_guard(request: Request, call_next):
        """除公开接口外，/api 下全部要求有效会话。"""
        path = request.url.path
        if not auth.enabled or not path.startswith("/api"):
            return await call_next(request)
        if request.method == "OPTIONS" or path in PUBLIC_API:
            return await call_next(request)
        session = auth.read(request.cookies.get(COOKIE_NAME))
        if session is None:
            return JSONResponse({"detail": "未登录或会话已过期"}, status_code=401)
        request.state.session = session
        response = await call_next(request)
        # 剩余时间不到 1/4 就续一次期，长操作不会中途掉线
        if session.seconds_left < session_hours() * 3600 / 4:
            set_session(response, auth.issue(session_hours()), cookie_secure(request))
        return response

    # ---------- 登录 / 初始化 / 改密 ----------

    @app.get("/api/auth/me")
    async def auth_me(request: Request):
        session = auth.read(request.cookies.get(COOKIE_NAME))
        key = client_key(request)
        return {
            "auth_enabled": auth.enabled,
            "authenticated": session is not None,
            "username": session.username if session else auth.username,
            "setup_required": auth.setup_required if auth.enabled else False,
            "expires_at": session.expires_at if session else None,
            "session_hours": session_hours(),
            "admin": f"{admin_host}:{admin_port}",
            "client_ip": key,
            "loopback": is_loopback(key),
        }

    @app.post("/api/auth/login")
    async def auth_login(body: LoginIn, request: Request, response: Response):
        if not auth.enabled:
            raise HTTPException(status_code=400, detail="鉴权已关闭（NGINXVIEW_AUTH=off）")
        key = client_key(request)
        if auth.setup_required:
            raise HTTPException(status_code=409, detail="还没创建管理员，请先在登录页初始化")
        wait = auth.throttle.blocked_for(key)
        if wait:
            raise HTTPException(status_code=429, detail=f"密码错误次数过多，请 {wait} 秒后再试")
        record = auth.verify(body.username, body.password)
        if record is None:
            auth.throttle.fail(key)
            wait = auth.throttle.blocked_for(key)
            if wait:
                raise HTTPException(status_code=429, detail=f"密码错误次数过多，请 {wait} 秒后再试")
            raise HTTPException(status_code=401, detail="用户名或密码不对")
        auth.throttle.reset(key)
        hours = session_hours()
        token = auth.issue(hours)
        set_session(response, token, cookie_secure(request))
        session = auth.read(token)
        log.info("控制台登录成功：%s 来自 %s", record.get("username"), key)
        return {
            "ok": True,
            "username": record.get("username"),
            "expires_at": session.expires_at if session else None,
        }

    @app.post("/api/auth/setup")
    async def auth_setup(body: SetupIn, request: Request, response: Response):
        if not auth.enabled:
            raise HTTPException(status_code=400, detail="鉴权已关闭（NGINXVIEW_AUTH=off）")
        if not auth.setup_required:
            raise HTTPException(status_code=409, detail="管理员已存在，直接登录即可")
        key = client_key(request)
        token_ok = bool(setup_token) and secrets.compare_digest(body.token or "", setup_token or "")
        if not (is_loopback(key) or token_ok):
            raise HTTPException(
                status_code=403,
                detail="远程初始化需要启动日志里的 setup token；也可用环境变量 NGINXVIEW_ADMIN_PASSWORD 预设密码",
            )
        problem = password_problem(body.password)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        try:
            record = auth.create(body.username, body.password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        hours = session_hours()
        token = auth.issue(hours)
        set_session(response, token, cookie_secure(request))
        log.info("已创建控制台管理员：%s", record.get("username"))
        return {"ok": True, "username": record.get("username")}

    @app.post("/api/auth/logout")
    async def auth_logout(response: Response):
        response.delete_cookie(COOKIE_NAME, path="/")
        return {"ok": True}

    @app.post("/api/auth/password")
    async def auth_password(body: PasswordIn, request: Request, response: Response):
        session = auth.read(request.cookies.get(COOKIE_NAME))
        if session is None:
            raise HTTPException(status_code=401, detail="未登录或会话已过期")
        try:
            auth.change_password(session.username, body.old_password, body.new_password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        hours = session_hours()
        token = auth.issue(hours)  # ver 已 +1，其它设备上的会话同时失效
        set_session(response, token, cookie_secure(request))
        log.info("控制台密码已更换：%s（其它会话已失效）", session.username)
        return {"ok": True, "username": session.username}

    async def reload() -> Snapshot:
        if engine.cert_manager is not None:
            rows = await asyncio.to_thread(store.list_certs)
            await asyncio.to_thread(engine.cert_manager.load, rows)
        snap = await asyncio.to_thread(store.snapshot)
        await engine.apply(snap)
        return snap

    # ---------- 本机运维口：reload（重建快照） / stop（优雅退出） ----------

    @app.post("/api/reload")
    async def api_reload(request: Request):
        """等价于 nginx -s reload：重读数据库重建快照，不断开在途连接。"""
        if not local_only(request):
            raise HTTPException(status_code=403, detail="reload 只能在服务器本机执行")
        snap = await reload()
        log.info("已按数据库重建快照：v%s，%s 个站点", snap.version, len(snap.sites))
        return {"ok": True, "version": snap.version, "sites": len(snap.sites), "at": int(time.time())}

    @app.post("/api/shutdown")
    async def api_shutdown(request: Request):
        """本机停止：优先让 uvicorn 优雅退出，退不了再硬退。"""
        if not local_only(request):
            raise HTTPException(status_code=403, detail="停止只能在服务器本机执行")
        server = getattr(app.state, "server", None)
        log.info("收到本机停止请求，准备退出")
        if server is not None:
            server.should_exit = True
        else:  # 用 `uvicorn nginxview.main:app` 起的，没有 server 句柄
            threading.Timer(0.6, lambda: os._exit(0)).start()
        return {"ok": True, "pid": os.getpid()}

    def proto_of(kind: str) -> str:
        if kind in KIND_UDP:
            return "udp"
        if kind in KIND_TCP:
            return "tcp"
        return "http"

    def check_ports(site_id: int | None, listen: list[int], tls: bool, kind: str) -> None:
        """端口身份校验：UDP 与 TCP 是两套命名空间可共存；TCP 站与 HTTP 站互斥；HTTP 端口不能又明文又 TLS。"""
        mine = proto_of(kind)
        for other in store.list_sites():
            if site_id is not None and other["id"] == site_id:
                continue
            theirs = proto_of(other["kind"])
            for port in listen:
                if port not in other["listen"]:
                    continue
                if mine == "udp" or theirs == "udp":
                    if mine == theirs:
                        raise HTTPException(
                            status_code=409,
                            detail=f"UDP 端口 {port} 已被站点「{other['name']}」占用",
                        )
                    continue  # UDP 与 TCP/HTTP 是两套命名空间，同端口互不影响
                if mine != theirs:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"端口 {port} 已被站点「{other['name']}」（{KIND_LABELS[other['kind']]}）占用，"
                            f"不能再给 {KIND_LABELS[kind]} 用"
                        ),
                    )
                if mine == "http" and bool(other["tls"]) != tls:
                    mode = "TLS" if other["tls"] else "明文"
                    raise HTTPException(
                        status_code=409,
                        detail=f"端口 {port} 已被站点「{other['name']}」以{mode}方式占用",
                    )

    def need(site: dict | None) -> dict:
        if site is None:
            raise HTTPException(status_code=404, detail="站点不存在")
        return with_root(site)

    def with_root(site: dict) -> dict:
        """目录型站点带上解析后的绝对路径与「目录在不在」，前端据此提示。"""
        if site.get("kind") in ("static", "spa", "fastcgi"):
            root = resolve_root((site.get("options") or {}).get("root") or ".")
            site["root_path"] = str(root)
            site["root_exists"] = root.is_dir()
        return site

    # ---------- 站点 ----------

    @app.get("/api/sites")
    async def list_sites():
        rows = await asyncio.to_thread(store.list_sites)
        return [with_root(s) for s in rows]

    @app.get("/api/sites/{site_id}")
    async def get_site(site_id: int):
        return need(await asyncio.to_thread(store.get_site, site_id))

    @app.post("/api/sites", status_code=201)
    async def create_site(body: SiteIn):
        base = await asyncio.to_thread(store.load_settings)
        overrides = {k: v for k, v in (body.options or {}).items() if v is not None}
        try:
            # 新站点没用显式值就吃「设置 → 新站点默认参数」，和前端预填保持一致
            opts = parse_options(
                body.kind,
                {
                    "client_max_body_size": base.get("default_client_max_body_size", 0),
                    "connect_timeout": base.get("default_connect_timeout", 5),
                    "read_timeout": base.get("default_read_timeout", 60),
                    "access_log": base.get("default_access_log", True),
                    **overrides,
                },
            )
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        await asyncio.to_thread(check_ports, None, body.listen, body.tls, body.kind)
        payload = body.model_dump()
        payload["options"] = options_to_dict(opts)
        try:
            site = await asyncio.to_thread(store.create_site, payload)
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="站点名已存在") from None
        await reload()
        return with_root(site)

    @app.patch("/api/sites/{site_id}")
    async def update_site(site_id: int, body: SitePatch):
        current = need(await asyncio.to_thread(store.get_site, site_id))
        kind = body.kind or current["kind"]
        listen = body.listen if body.listen is not None else current["listen"]
        tls = body.tls if body.tls is not None else current["tls"]
        try:
            opts = parse_options(kind, {**current["options"], **body.options} if body.options else current["options"])
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        await asyncio.to_thread(check_ports, site_id, listen, tls, kind)
        patch = {k: v for k, v in body.model_dump().items() if v is not None}
        patch["kind"] = kind
        patch["options"] = options_to_dict(opts)
        site = await asyncio.to_thread(store.update_site, site_id, patch)
        need(site)
        await reload()
        return with_root(site)

    @app.delete("/api/sites/{site_id}", status_code=204)
    async def delete_site(site_id: int):
        if not await asyncio.to_thread(store.delete_site, site_id):
            raise HTTPException(status_code=404, detail="站点不存在")
        await reload()

    # ---------- 路由 ----------

    @app.post("/api/sites/{site_id}/routes", status_code=201)
    async def create_route(site_id: int, body: RouteIn):
        site = need(await asyncio.to_thread(store.get_site, site_id))
        if site["kind"] != "http":
            # 本地目录类站点直接把请求落到 root，TCP 站只做四层透传，路由配了也不生效
            raise HTTPException(
                status_code=400,
                detail=(
                    f"「{site['name']}」是「{KIND_LABELS[site['kind']]}」类型："
                    "请求不经过上游，配了路由也不生效"
                ),
            )
        route = await asyncio.to_thread(store.create_route, site_id, body.model_dump())
        need(route)
        await reload()
        return route

    @app.patch("/api/routes/{route_id}")
    async def update_route(route_id: int, body: RouteIn):
        route = await asyncio.to_thread(
            store.update_route, route_id, body.model_dump(exclude_unset=True)
        )
        need(route)
        await reload()
        return route

    @app.delete("/api/routes/{route_id}", status_code=204)
    async def delete_route(route_id: int):
        if not await asyncio.to_thread(store.delete_route, route_id):
            raise HTTPException(status_code=404, detail="路由不存在")
        await reload()

    # ---------- 证书 ----------

    @app.get("/api/certs")
    async def list_certs():
        rows = await asyncio.to_thread(store.list_certs)
        for row in rows:
            row.pop("key_path", None)
            row["days_left"] = _days_left(row.get("not_after"))
        return rows

    @app.post("/api/certs", status_code=201)
    async def upload_cert(body: CertIn):
        manager = engine.cert_manager
        if manager is None:
            raise HTTPException(status_code=400, detail="引擎启动时未指定证书目录")
        try:
            info = validate_pair(body.cert_pem.encode(), body.key_pem.encode())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        primary = (body.domain or info["domains"][0]).lower()
        cert_path, key_path = await asyncio.to_thread(
            manager.store_pair, primary, body.cert_pem, body.key_pem
        )
        row = await asyncio.to_thread(
            store.create_cert,
            {
                "domain": primary,
                "domains": info["domains"],
                "cert_path": cert_path,
                "key_path": key_path,
                "not_after": info["not_after"],
            },
        )
        await reload()
        row.pop("key_path", None)
        row["days_left"] = _days_left(row.get("not_after"))
        return row

    @app.delete("/api/certs/{cert_id}", status_code=204)
    async def delete_cert(cert_id: int):
        row = await asyncio.to_thread(store.delete_cert, cert_id)
        if row is None:
            raise HTTPException(status_code=404, detail="证书不存在")
        for path in (row["cert_path"], row["key_path"]):
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass
        await reload()

    # ---------- 日志 / 指标 / 设置 ----------

    @app.get("/api/logs")
    async def list_logs(
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        host: str | None = None,
        path: str | None = None,
        upstream: str | None = None,
        min_ms: float | None = None,
    ):
        return await asyncio.to_thread(
            store.query_logs,
            max(1, min(limit, 1000)),
            max(0, offset),
            status,
            host,
            path,
            upstream,
            min_ms,
        )

    @app.delete("/api/logs", status_code=204)
    async def clear_logs():
        await asyncio.to_thread(store.purge_logs, 0)

    @app.get("/api/metrics")
    async def metrics():
        return engine.metrics.snapshot()

    @app.get("/api/metrics/series")
    async def metrics_series(minutes: int = 60):
        return engine.metrics.series(max(1, min(minutes, 60)))

    @app.get("/api/settings")
    async def get_settings():
        data = await asyncio.to_thread(store.load_settings)
        stats = await asyncio.to_thread(store.log_stats)
        data["queue"] = {
            "written": pipeline.written,
            "dropped": pipeline.dropped,
            "queued": pipeline.queued,
            "rows": stats["rows"],
            "db_bytes": stats["db_bytes"],
            "oldest": stats["oldest"],
            "newest": stats["newest"],
        }
        data["runtime"] = runtime_info()
        return data

    @app.patch("/api/settings")
    async def patch_settings(body: SettingsIn):
        data = await asyncio.to_thread(
            store.save_settings, body.model_dump(exclude_unset=True)
        )
        pipeline.enabled = bool(data["log_enabled"])
        pipeline.sample = float(data["log_sample"])
        pipeline.retain_days = int(data["retain_days"])
        pipeline.batch = int(data["log_batch"])
        pipeline.flush_interval = max(0.05, float(data["log_flush_ms"]) / 1000)
        engine.set_health(
            enabled=bool(data["health_enabled"]),
            interval=float(data["health_interval"]),
            timeout=float(data["probe_timeout"]),
        )
        data["queue"] = {
            "written": pipeline.written,
            "dropped": pipeline.dropped,
            "queued": pipeline.queued,
        }
        data["runtime"] = runtime_info()
        return data

    @app.get("/api/overview")
    async def overview(minutes: int = 30):
        """概览页一次取全：流量、延迟分布、域名榜、上游、TCP、日志管道、运行时。"""
        minutes = max(5, min(minutes, 60))
        snap = engine.snapshot
        nodes = engine.balancer.dump(snap)
        sites = await asyncio.to_thread(store.list_sites)
        stats = await asyncio.to_thread(store.log_stats)
        recent = await asyncio.to_thread(store.query_logs, 8, 0, "5xx", None, None, None, None)
        by_kind: dict[str, int] = {}
        for site in sites:
            by_kind[site["kind"]] = by_kind.get(site["kind"], 0) + 1
        healthy = sum(1 for n in nodes if n["healthy"] and not n["ejected_s"])
        return {
            "version": snap.version,
            "uptime_s": round(time.time() - started, 1),
            "sites": {
                "total": len(sites),
                "enabled": sum(1 for s in sites if s["enabled"]),
                "by_kind": by_kind,
                "kind_labels": KIND_LABELS,
            },
            "ports": {
                "http": sorted(engine.ports),
                "tcp": sorted(engine.tcp_ports),
                "tls": sorted(snap.tls_ports),
            },
            "metrics": engine.metrics.snapshot(),
            "series": engine.metrics.series(minutes),
            "upstreams": {"total": len(nodes), "healthy": healthy, "nodes": nodes},
            "tcp": {
                "active": engine.tcp.active,
                "total": engine.tcp.total,
                "bytes_in": engine.tcp.bytes_in,
                "bytes_out": engine.tcp.bytes_out,
            },
            "logs": {
                **stats,
                "queued": pipeline.queued,
                "written": pipeline.written,
                "dropped": pipeline.dropped,
                "enabled": pipeline.enabled,
                "sample": pipeline.sample,
                "retain_days": pipeline.retain_days,
                "batch": pipeline.batch,
                "flush_ms": round(pipeline.flush_interval * 1000),
            },
            "recent_errors": recent,
            "runtime": runtime_info(),
        }

    # ---------- 状态 ----------

    @app.get("/api/status")
    async def status():
        snap = engine.snapshot
        nodes = engine.balancer.dump(snap)
        return {
            "version": snap.version,
            "ports": sorted(engine.ports | engine.tcp_ports | engine.udp_ports),
            "http_ports": sorted(engine.ports),
            "tcp_ports": sorted(engine.tcp_ports),
            "udp_ports": sorted(engine.udp_ports),
            "sites": len(snap.sites),
            "upstreams": len(nodes),
            "upstreams_down": sum(1 for n in nodes if not n["healthy"] or n["ejected_s"] > 0),
            "uptime_s": round(time.time() - started, 1),
        }

    @app.get("/api/kinds")
    async def kinds():
        """站点类型元信息，前端拿去渲染表单；defaults 里带上设置页配置的新站点默认值。"""
        s = await asyncio.to_thread(store.load_settings)
        defaults = options_to_dict(
            parse_options(
                "http",
                {
                    "client_max_body_size": s.get("default_client_max_body_size", 0),
                    "connect_timeout": s.get("default_connect_timeout", 5),
                    "read_timeout": s.get("default_read_timeout", 60),
                    "access_log": s.get("default_access_log", True),
                },
            )
        )
        return {
            "kinds": [{"key": k, "label": KIND_LABELS[k]} for k in KINDS],
            "strategies": list(STRATEGIES),
            "defaults": defaults,
        }

    @app.get("/api/balancer")
    async def balancer_state():
        return engine.balancer.dump(engine.snapshot)

    @app.get("/api/health")
    async def health():
        # 顺带带上运维要看的几个数（pid/版本/站点数），ctl status 靠它判断是否在跑
        snap = engine.snapshot
        return {
            "ok": True,
            "pid": os.getpid(),
            "version": snap.version,
            "sites": len(snap.sites),
            "ports": sorted(engine.ports | engine.tcp_ports | engine.udp_ports),
            "uptime_s": round(time.time() - started, 1),
        }

    # ---------- 前端静态资源（阶段 6 产物）----------

    if static_dir:
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles

        dist = Path(static_dir)
        if (dist / "index.html").exists():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

            @app.get("/")
            async def index():
                return FileResponse(dist / "index.html")

    return app
