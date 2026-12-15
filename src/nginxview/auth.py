"""控制台登录鉴权。

只用标准库：PBKDF2-SHA256 存密码，HMAC-SHA256 签一个 HttpOnly Cookie 会话，
不引第三方、不需要 Redis，进程重启后会话仍有效（密钥在库里）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

from .store import Store

COOKIE_NAME = "nv_session"
PBKDF2_ROUNDS = 240_000
MIN_PASSWORD = 8
MAX_PASSWORD = 256
DEFAULT_USER = "admin"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def hash_password(password: str, *, rounds: int = PBKDF2_ROUNDS, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return {"hash": _b64(dk), "salt": _b64(salt), "rounds": int(rounds)}


def verify_password(password: str, record: dict) -> bool:
    try:
        salt = _unb64(record["salt"])
        rounds = int(record.get("rounds") or PBKDF2_ROUNDS)
        want = _unb64(record["hash"])
    except (KeyError, ValueError):
        return False
    got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return hmac.compare_digest(got, want)


def password_problem(password: str) -> str | None:
    if not password or len(password) < MIN_PASSWORD:
        return f"密码至少 {MIN_PASSWORD} 位"
    if len(password) > MAX_PASSWORD:
        return f"密码不能超过 {MAX_PASSWORD} 位"
    return None


@dataclass(frozen=True)
class Session:
    username: str
    expires_at: int  # unix 秒
    issued_at: int

    @property
    def seconds_left(self) -> int:
        return max(0, self.expires_at - int(time.time()))


class Throttle:
    """同一个来源连续输错密码就冷却一会儿，防在线爆破。"""

    def __init__(self, limit: int = 5, window: float = 300.0, cooldown: float = 300.0) -> None:
        self.limit = limit
        self.window = window
        self.cooldown = cooldown
        self._fails: dict[str, list[float]] = {}
        self._blocked_until: dict[str, float] = {}

    def blocked_for(self, key: str) -> int:
        until = self._blocked_until.get(key)
        if not until:
            return 0
        left = until - time.time()
        if left <= 0:
            self._blocked_until.pop(key, None)
            return 0
        return int(left) + 1

    def fail(self, key: str) -> None:
        now = time.time()
        stamps = [t for t in self._fails.get(key, []) if now - t < self.window]
        stamps.append(now)
        if len(stamps) >= self.limit:
            self._blocked_until[key] = now + self.cooldown
            stamps = []
        self._fails[key] = stamps

    def reset(self, key: str) -> None:
        self._fails.pop(key, None)
        self._blocked_until.pop(key, None)


class Auth:
    """账号记录存在 settings 表里的 'auth' 键，会话密钥也在里面。"""

    def __init__(self, store: Store, enabled: bool = True) -> None:
        self.store = store
        self.enabled = enabled
        self.throttle = Throttle()

    # ---------- 状态 ----------

    def record(self) -> dict | None:
        return self.store.get_auth()

    @property
    def setup_required(self) -> bool:
        return self.record() is None

    @property
    def username(self) -> str | None:
        rec = self.record()
        return rec.get("username") if rec else None

    # ---------- 账号 ----------

    def create(self, username: str, password: str) -> dict:
        """首次创建管理员。已存在则抛 ValueError，避免被悄悄改密。"""
        if not self.setup_required:
            raise ValueError("管理员已存在，请用登录页登录后再改密码")
        problem = password_problem(password)
        if problem:
            raise ValueError(problem)
        rec = {
            "username": (username or DEFAULT_USER).strip() or DEFAULT_USER,
            "secret": _b64(secrets.token_bytes(32)),
            "ver": 1,
            "created_at": int(time.time()),
            "updated_at": int(time.time()),
            **hash_password(password),
        }
        self.store.save_auth(rec)
        return rec

    def change_password(self, username: str, old_password: str, new_password: str) -> dict:
        rec = self.record()
        if rec is None:
            raise ValueError("还没创建管理员")
        if not verify_password(old_password, rec):
            raise ValueError("原密码不对")
        problem = password_problem(new_password)
        if problem:
            raise ValueError(problem)
        if old_password == new_password:
            raise ValueError("新密码和原密码一样")
        # ver+1：所有旧会话立即失效（包括别的设备）
        updated = {
            **rec,
            **hash_password(new_password),
            "ver": int(rec.get("ver", 1)) + 1,
            "updated_at": int(time.time()),
        }
        self.store.save_auth(updated)
        return updated

    def verify(self, username: str, password: str) -> dict | None:
        rec = self.record()
        if rec is None:
            return None
        if (username or "").strip() != rec.get("username"):
            return None
        if not verify_password(password, rec):
            return None
        return rec

    # ---------- 会话 ----------

    def issue(self, hours: float) -> str:
        rec = self.record() or {}
        now = int(time.time())
        payload = {
            "u": rec.get("username"),
            "v": int(rec.get("ver", 1)),
            "iat": now,
            "exp": now + max(60, int(hours * 3600)),
        }
        return self._sign(payload, _unb64(rec["secret"]))

    def read(self, token: str | None) -> Session | None:
        if not token:
            return None
        rec = self.record()
        if not rec:
            return None
        try:
            body, sig = token.split(".", 1)
            expect = hmac.new(_unb64(rec["secret"]), body.encode(), hashlib.sha256).digest()
            if not hmac.compare_digest(_unb64(sig), expect):
                return None
            payload = json.loads(_unb64(body))
        except (ValueError, KeyError, json.JSONDecodeError):
            return None
        if int(payload.get("v", 0)) != int(rec.get("ver", 1)):
            return None
        if payload.get("u") != rec.get("username"):
            return None
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return Session(
            username=str(payload.get("u")),
            expires_at=int(payload.get("exp", 0)),
            issued_at=int(payload.get("iat", 0)),
        )

    @staticmethod
    def _sign(payload: dict, secret: bytes) -> str:
        body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
        sig = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"
