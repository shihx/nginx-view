"""HTTP 访问控制：basic auth（auth_basic）与方法白名单（limit_except 的反向用法）。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac

from aiohttp import web

from .config import Options


def _decode(header: str) -> tuple[str, str] | None:
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "basic" or not token.strip():
        return None
    try:
        raw = base64.b64decode(token.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    user, sep, password = raw.partition(":")
    if not sep or not user:
        return None
    return user, password


def _secret_matches(stored: str, password: str) -> bool:
    if stored.startswith("{SHA}"):
        digest = hashlib.sha1(password.encode("utf-8")).digest()
        expect = base64.b64encode(digest).decode("ascii")
        return hmac.compare_digest(stored[5:], expect)
    if stored.startswith("{PLAIN}"):
        return hmac.compare_digest(stored[7:], password)
    return hmac.compare_digest(stored, password)


def challenge(opts: Options) -> web.Response:
    realm = (opts.basic_auth_realm or "nginx-view").replace('"', "")
    return web.Response(
        status=401,
        text="nginx-view: 需要账号密码",
        headers={"WWW-Authenticate": f'Basic realm="{realm}", charset="UTF-8"'},
    )


def check_basic(request: web.Request, opts: Options) -> web.Response | None:
    """通过返回 None，不通过返回 401 响应（带 WWW-Authenticate）。"""
    if not opts.basic_auth_users:
        return None
    pair = _decode(request.headers.get("Authorization", ""))
    if pair is None:
        return challenge(opts)
    user, password = pair
    for name, stored in opts.basic_auth_users:
        if name == user and _secret_matches(stored, password):
            return None
    return challenge(opts)


def check_method(request: web.Request, opts: Options) -> None:
    """方法不在白名单里就 405，并回 Allow 头（aiohttp 会自己拼）。"""
    if not opts.allow_methods:
        return
    method = request.method.upper()
    if method in opts.allow_methods:
        return
    allowed = list(opts.allow_methods)
    if "OPTIONS" not in allowed:
        allowed.append("OPTIONS")
    raise web.HTTPMethodNotAllowed(method=method, allowed_methods=allowed)