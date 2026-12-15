"""不可变快照模型：站点、路由、上游，以及 nginx server 级别的参数。

一切以「解析后的不可变对象」为准，热更新时整体替换，在途请求继续用旧对象跑完。
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
from dataclasses import dataclass

# 站点类型：对应 nginx 的 http{}、stream{}、mail{} 三块能力
#   http   反代（路由 + 负载均衡）
#   static 目录直出        spa 目录 + index.html 回退
#   redirect server 级 301/302    fastcgi  fastcgi_pass（PHP-FPM）
#   tcp    stream TCP 透传  udp  stream UDP 透传
#   mail   mail{} 的 SMTP/IMAP/POP3 透传（四层，STARTTLS 由两端协商）
KINDS = ("http", "static", "spa", "redirect", "fastcgi", "tcp", "udp", "mail")

KIND_LABELS = {
    "http": "HTTP 端口代理",
    "static": "本地文件夹",
    "spa": "Web 服务",
    "redirect": "跳转站点",
    "fastcgi": "FastCGI / PHP",
    "tcp": "TCP / 数据库转发",
    "udp": "UDP 转发",
    "mail": "邮件代理",
}

# 这些类型按四层（TCP）处理，端口与 HTTP 站互斥
KIND_TCP = ("tcp", "mail")
KIND_UDP = ("udp",)
# 这些类型需要 target（host:port）
KIND_TARGET = ("tcp", "mail", "udp", "fastcgi")
# 这些类型需要 root（本地目录）
KIND_FILES = ("static", "spa", "fastcgi")

# nginx 里能配、这里不支持的东西，明确挡掉比默默忽略好
DEFAULT_INDEX = ("index.html", "index.htm")
MB = 1024 * 1024

# gzip_types 的默认值。nginx 里 text/html 是隐含的，永远会压，这里也按同样规则处理
DEFAULT_GZIP_TYPES = (
    "text/css",
    "text/plain",
    "text/xml",
    "text/javascript",
    "application/javascript",
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "image/svg+xml",
)

# 可在「方法白名单」里选的 HTTP 方法（对应 nginx 的 limit_except 反向写法）
HTTP_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


def hash_basic_password(password: str) -> str:
    """生成 htpasswd 兼容的 {SHA} 口令，库里不落明文。"""
    digest = hashlib.sha1(password.encode("utf-8")).digest()
    return "{SHA}" + base64.b64encode(digest).decode("ascii")


@dataclass(frozen=True, slots=True)
class Upstream:
    """一个后端节点。"""

    url: str
    weight: int = 1


@dataclass(frozen=True, slots=True)
class Route:
    """站点内的一条路径规则，前缀最长匹配。"""

    path_prefix: str = "/"
    upstreams: tuple[Upstream, ...] = ()
    strip_prefix: bool = False
    strategy: str = "round_robin"
    health_path: str | None = None
    max_fails: int = 3
    fail_timeout: int = 10


@dataclass(frozen=True, slots=True)
class Options:
    """server 级参数，对应 nginx 的 server/location 里那一堆指令。"""

    # 转发与安全
    client_max_body_size: int = 0  # 字节，0 = 不限
    connect_timeout: float = 5.0  # proxy_connect_timeout
    read_timeout: float = 60.0  # proxy_read_timeout
    allow_ips: tuple[str, ...] = ()  # 空 = 全部允许
    deny_ips: tuple[str, ...] = ()
    request_headers: tuple[tuple[str, str], ...] = ()  # 追加/覆盖发给上游的请求头
    response_headers: tuple[tuple[str, str], ...] = ()  # 追加给客户端的响应头
    access_log: bool = True
    allow_methods: tuple[str, ...] = ()  # 空 = 不限，对应 nginx 的 limit_except 反向用法

    # 鉴权（auth_basic）
    basic_auth_users: tuple[tuple[str, str], ...] = ()  # (用户名, {SHA}口令)
    basic_auth_realm: str = "nginx-view"

    # 限流限连（limit_req / limit_conn）
    rate_limit_rps: float = 0.0  # 每秒放行的请求数，0 = 不限
    rate_limit_burst: int = 0  # 允许的突发量（漏桶容量）
    rate_limit_status: int = 503  # 超限返回码，nginx 默认 503，也可选 429
    conn_limit: int = 0  # 单个客户端 IP 的并发连接上限，0 = 不限

    # 压缩（gzip）
    gzip: bool = False
    gzip_types: tuple[str, ...] = DEFAULT_GZIP_TYPES
    gzip_min_length: int = 1024
    gzip_level: int = 5

    # static / spa
    root: str = ""
    index_files: tuple[str, ...] = DEFAULT_INDEX
    autoindex: bool = False
    spa_fallback: bool = True
    hide_dotfiles: bool = True

    # tcp / udp / mail / fastcgi
    target: str = ""  # host:port

    # redirect（nginx return / rewrite）
    redirect_to: str = ""
    redirect_code: int = 301
    keep_path: bool = True  # 把原请求的路径 + 查询串拼到目标后面

    # fastcgi（PHP-FPM）
    fcgi_index: str = "index.php"
    fcgi_params: tuple[tuple[str, str], ...] = ()  # 额外 FastCGI 参数


@dataclass(frozen=True, slots=True)
class Site:
    """一个虚拟主机。kind 决定它怎么服务流量。"""

    hosts: tuple[str, ...] = ("*",)
    routes: tuple[Route, ...] = ()
    listen: tuple[int, ...] = (80,)
    tls: bool = False
    kind: str = "http"
    options: Options = Options()

    # ---------- 匹配 ----------

    def match_host(self, hostname: str) -> int:
        """返回匹配权重：5 精确 / 3 通配 / 1 兜底 / 0 不匹配。"""
        if not self.hosts:
            return 1
        best = 0
        for pattern in self.hosts:
            p = pattern.lower().strip()
            if p in ("*", "_", ""):
                best = max(best, 1)
            elif p.startswith("*."):
                base = p[2:]
                if hostname.endswith("." + base):
                    best = max(best, 3)
            elif p == hostname:
                return 5
        return best

    def match_path(self, path: str) -> Route | None:
        best: Route | None = None
        best_len = -1
        for route in self.routes:
            prefix = route.path_prefix or "/"
            if prefix == "/":
                hit = True
            elif path == prefix:
                hit = True
            elif path.startswith(prefix):
                hit = prefix.endswith("/") or path[len(prefix)] == "/"
            else:
                hit = False
            if hit and len(prefix) > best_len:
                best, best_len = route, len(prefix)
        return best

    @property
    def is_tcp(self) -> bool:
        return self.kind in KIND_TCP

    @property
    def is_udp(self) -> bool:
        return self.kind in KIND_UDP

    @property
    def serves_files(self) -> bool:
        return self.kind in ("static", "spa")

    @property
    def needs_route(self) -> bool:
        """只有 http 站靠路由找上游；其余类型自带处理方式。"""
        return self.kind == "http"


@dataclass(frozen=True, slots=True)
class Snapshot:
    """不可变的路由快照，热更新时整体替换。"""

    sites: tuple[Site, ...] = ()
    version: int = 0

    @property
    def http_ports(self) -> frozenset[int]:
        return frozenset(p for s in self.sites if not s.is_tcp and not s.is_udp for p in s.listen)

    @property
    def tcp_ports(self) -> frozenset[int]:
        return frozenset(p for s in self.sites if s.is_tcp for p in s.listen)

    @property
    def udp_ports(self) -> frozenset[int]:
        return frozenset(p for s in self.sites if s.is_udp for p in s.listen)

    @property
    def ports(self) -> frozenset[int]:
        return self.http_ports | self.tcp_ports | self.udp_ports

    @property
    def tls_ports(self) -> frozenset[int]:
        """需要 TLS 监听的端口 = 所有 tls 站点声明的端口。"""
        return frozenset(p for s in self.sites if s.tls for p in s.listen)

    def resolve(self, host: str, path: str, port: int | None = None):
        """返回 (site, route|None)。只有 http 站需要 route。"""
        hostname = host.split(":")[0].lower().rstrip(".")
        best: Site | None = None
        best_score = 0
        for site in self.sites:
            if port is not None and site.listen and port not in site.listen:
                continue
            score = site.match_host(hostname)
            if score > best_score:
                best, best_score = site, score
        if best is None:
            return None
        if not best.needs_route:
            return best, None
        route = best.match_path(path)
        if route is None or not route.upstreams:
            return None
        return best, route


# ---------------------------------------------------------------- 参数解析


class ConfigError(ValueError):
    """配置不合法，API 会转成 400。"""


def _as_int(raw: dict, key: str, default: int, lo: int, hi: int) -> int:
    value = raw.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool):
        raise ConfigError(f"{key} 需要一个整数")
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{key} 需要一个整数，收到 {value!r}") from None
    if not lo <= n <= hi:
        raise ConfigError(f"{key} 超出范围 [{lo}, {hi}]：{n}")
    return n


def _as_float(raw: dict, key: str, default: float, lo: float, hi: float) -> float:
    value = raw.get(key, default)
    if value is None:
        return default
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{key} 需要一个数字，收到 {value!r}") from None
    if not lo <= n <= hi:
        raise ConfigError(f"{key} 超出范围 [{lo}, {hi}]：{n}")
    return n


def _as_bool(raw: dict, key: str, default: bool) -> bool:
    value = raw.get(key, default)
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _as_str_list(raw: dict, key: str) -> tuple[str, ...]:
    value = raw.get(key) or ()
    if isinstance(value, str):
        value = [v.strip() for v in value.replace(",", " ").split() if v.strip()]
    out = []
    for item in value:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def _as_headers(raw: dict, key: str) -> tuple[tuple[str, str], ...]:
    value = raw.get(key)
    if not value:
        return ()
    items = value.items() if isinstance(value, dict) else value
    out: list[tuple[str, str]] = []
    for name, val in items:
        n = str(name).strip()
        if not n:
            continue
        if any(ch in n for ch in " \t\r\n:"):
            raise ConfigError(f"请求头名不合法：{n!r}")
        out.append((n, str(val)))
    return tuple(out)


_FCGI_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# FastCGI 参数里由代理按请求自动生成的键，用户再写一遍会覆盖成固定值，容易踩坑
FCGI_AUTO_PARAMS = frozenset(
    {
        "GATEWAY_INTERFACE",
        "SERVER_SOFTWARE",
        "SERVER_PROTOCOL",
        "REQUEST_METHOD",
        "REQUEST_URI",
        "DOCUMENT_URI",
        "SCRIPT_NAME",
        "SCRIPT_FILENAME",
        "DOCUMENT_ROOT",
        "QUERY_STRING",
        "SERVER_NAME",
        "SERVER_PORT",
        "REMOTE_ADDR",
        "REMOTE_PORT",
        "CONTENT_TYPE",
        "CONTENT_LENGTH",
    }
)


def _as_fcgi_params(raw: dict) -> tuple[tuple[str, str], ...]:
    """fastcgi_params：名字统一大写（PHP-FPM 只认大写），非法名字直接报错。"""
    value = raw.get("fcgi_params")
    if not value:
        return ()
    items = value.items() if isinstance(value, dict) else value
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, val in items:
        n = str(name).strip().upper()
        if not n:
            continue
        if not _FCGI_NAME.match(n):
            raise ConfigError(f"FastCGI 参数名不合法：{name!r}（只能是字母、数字、下划线）")
        if n in seen:
            continue
        seen.add(n)
        out.append((n, str(val)))
    return tuple(out)


def _as_methods(raw: dict) -> tuple[str, ...]:
    """allow_methods：统一大写，非法方法名直接报错。"""
    out: list[str] = []
    for item in _as_str_list(raw, "allow_methods"):
        name = item.strip().upper()
        if not re.fullmatch(r"[A-Z]{3,10}", name):
            raise ConfigError(f"HTTP 方法名不合法：{item!r}")
        if name not in out:
            out.append(name)
    return tuple(out)


def _as_basic_users(raw: dict) -> tuple[tuple[str, str], ...]:
    """basic_auth_users：接受 {用户: 口令} 或 ["用户:口令"]。

    口令写成明文就当场算成 {SHA}，库里只存哈希；已经是 {SHA}/{PLAIN} 的按原样保留，
    这样前端把接口返回值原样提交回来也不会把哈希二次哈希掉。
    """
    value = raw.get("basic_auth_users")
    if not value:
        return ()
    items = value.items() if isinstance(value, dict) else value
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for user, secret in items:
        name = str(user).strip()
        if not name:
            continue
        if any(ch in name for ch in ": \t\r\n"):
            raise ConfigError(f"基本认证用户名不能含空格或冒号：{name!r}")
        if name in seen:
            continue
        text = str(secret if secret is not None else "").strip()
        if not text:
            raise ConfigError(f"基本认证用户 {name} 没有填口令")
        if text.startswith("{SHA}"):
            stored = text
        elif text.startswith("{PLAIN}"):
            stored = text
        else:
            stored = hash_basic_password(text)
        seen.add(name)
        out.append((name, stored))
    return tuple(out)


def parse_options(kind: str, raw: dict | None) -> Options:
    """把 API/DB 里的 dict 解析成校验过的 Options。"""
    raw = dict(raw or {})
    if kind not in KINDS:
        raise ConfigError(f"站点类型只能是 {', '.join(KINDS)}")

    base = Options()
    opts = Options(
        client_max_body_size=_as_int(raw, "client_max_body_size", base.client_max_body_size, 0, 1 << 40),
        connect_timeout=_as_float(raw, "connect_timeout", base.connect_timeout, 0.1, 300),
        read_timeout=_as_float(raw, "read_timeout", base.read_timeout, 0.1, 3600),
        allow_ips=_as_str_list(raw, "allow_ips"),
        deny_ips=_as_str_list(raw, "deny_ips"),
        request_headers=_as_headers(raw, "request_headers"),
        response_headers=_as_headers(raw, "response_headers"),
        access_log=_as_bool(raw, "access_log", base.access_log),
        allow_methods=_as_methods(raw),
        basic_auth_users=_as_basic_users(raw),
        basic_auth_realm=str(raw.get("basic_auth_realm") or base.basic_auth_realm).strip() or base.basic_auth_realm,
        rate_limit_rps=_as_float(raw, "rate_limit_rps", base.rate_limit_rps, 0, 100000),
        rate_limit_burst=_as_int(raw, "rate_limit_burst", base.rate_limit_burst, 0, 100000),
        rate_limit_status=_as_int(raw, "rate_limit_status", base.rate_limit_status, 400, 599),
        conn_limit=_as_int(raw, "conn_limit", base.conn_limit, 0, 100000),
        gzip=_as_bool(raw, "gzip", base.gzip),
        gzip_types=tuple(t.lower() for t in _as_str_list(raw, "gzip_types")) or DEFAULT_GZIP_TYPES,
        gzip_min_length=_as_int(raw, "gzip_min_length", base.gzip_min_length, 0, 1 << 30),
        gzip_level=_as_int(raw, "gzip_level", base.gzip_level, 1, 9),
        root=str(raw.get("root") or "").strip(),
        index_files=_as_str_list(raw, "index_files") or DEFAULT_INDEX,
        autoindex=_as_bool(raw, "autoindex", base.autoindex),
        spa_fallback=_as_bool(raw, "spa_fallback", base.spa_fallback),
        hide_dotfiles=_as_bool(raw, "hide_dotfiles", base.hide_dotfiles),
        target=str(raw.get("target") or "").strip(),
        redirect_to=str(raw.get("redirect_to") or "").strip(),
        redirect_code=_as_int(raw, "redirect_code", base.redirect_code, 300, 399),
        keep_path=_as_bool(raw, "keep_path", base.keep_path),
        fcgi_index=str(raw.get("fcgi_index") or base.fcgi_index).strip().lstrip("/"),
        fcgi_params=_as_fcgi_params(raw),
    )

    for label, patterns in (("allow_ips", opts.allow_ips), ("deny_ips", opts.deny_ips)):
        for pat in patterns:
            if pat in ("*", "all"):
                continue
            try:
                ipaddress.ip_network(pat, strict=False)
            except ValueError:
                raise ConfigError(f"{label} 里有非法地址：{pat}") from None

    if opts.rate_limit_status not in (429, 503):
        raise ConfigError("限流返回码只能是 429 或 503")
    if kind in ("static", "spa") and not opts.root:
        raise ConfigError("静态类站点必须填 root（本地目录）")
    if kind in KIND_TARGET and not opts.target:
        raise ConfigError(f"{KIND_LABELS[kind]} 必须填 target（host:port）")
    if opts.target:
        host, _, port = opts.target.rpartition(":")
        if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ConfigError(f"target 必须是 host:port，收到 {opts.target!r}")
    if kind == "redirect":
        if not opts.redirect_to:
            raise ConfigError("跳转站点必须填 redirect_to（目标地址）")
        if not (opts.redirect_to.startswith(("http://", "https://", "/"))):
            raise ConfigError("redirect_to 必须以 http:// 、https:// 或 / 开头")
        if opts.redirect_code not in (301, 302, 303, 307, 308):
            raise ConfigError("跳转码只能是 301 / 302 / 303 / 307 / 308")
    return opts


def options_to_dict(opts: Options) -> dict:
    """回写给前端用，字段名和 API 一致。"""
    return {
        "client_max_body_size": opts.client_max_body_size,
        "connect_timeout": opts.connect_timeout,
        "read_timeout": opts.read_timeout,
        "allow_ips": list(opts.allow_ips),
        "deny_ips": list(opts.deny_ips),
        "request_headers": dict(opts.request_headers),
        "response_headers": dict(opts.response_headers),
        "access_log": opts.access_log,
        "allow_methods": list(opts.allow_methods),
        "basic_auth_users": dict(opts.basic_auth_users),
        "basic_auth_realm": opts.basic_auth_realm,
        "rate_limit_rps": opts.rate_limit_rps,
        "rate_limit_burst": opts.rate_limit_burst,
        "rate_limit_status": opts.rate_limit_status,
        "conn_limit": opts.conn_limit,
        "gzip": opts.gzip,
        "gzip_types": list(opts.gzip_types),
        "gzip_min_length": opts.gzip_min_length,
        "gzip_level": opts.gzip_level,
        "root": opts.root,
        "index_files": list(opts.index_files),
        "autoindex": opts.autoindex,
        "spa_fallback": opts.spa_fallback,
        "hide_dotfiles": opts.hide_dotfiles,
        "target": opts.target,
        "redirect_to": opts.redirect_to,
        "redirect_code": opts.redirect_code,
        "keep_path": opts.keep_path,
        "fcgi_index": opts.fcgi_index,
        "fcgi_params": dict(opts.fcgi_params),
    }


# ---------------------------------------------------------------- 上游 URL


def build_upstream_url(route: Route, upstream: Upstream, path: str, query: str) -> str:
    """拼上游地址，顺带处理 strip_prefix（location /api/ { proxy_pass http://x/; } 的等价物）。"""
    fwd = path
    if route.strip_prefix and route.path_prefix not in ("", "/"):
        fwd = path[len(route.path_prefix) :] or "/"
    if not fwd.startswith("/"):
        fwd = "/" + fwd
    return upstream.url.rstrip("/") + fwd + (f"?{query}" if query else "")


# ---------------------------------------------------------------- IP 白名单


def _ip_hit(ip: ipaddress._BaseAddress, patterns: tuple[str, ...]) -> bool:
    for pat in patterns:
        if pat in ("*", "all"):
            return True
        try:
            if ip in ipaddress.ip_network(pat, strict=False):
                return True
        except ValueError:
            continue
    return False


def ip_allowed(client_ip: str, opts: Options) -> bool:
    """deny 优先；allow 为空表示不限；否则必须在 allow 里。"""
    if not opts.allow_ips and not opts.deny_ips:
        return True
    try:
        ip = ipaddress.ip_address(client_ip)
    except ValueError:
        return not opts.allow_ips  # 解析不出的（比如 unix socket）按「没设 allow 就放行」
    if opts.deny_ips and _ip_hit(ip, opts.deny_ips):
        return False
    if opts.allow_ips:
        return _ip_hit(ip, opts.allow_ips)
    return True
