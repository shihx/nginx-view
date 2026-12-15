"""控制台鉴权验证：初始化、登录、限流、改密、退出、会话失效。

两个独立实例：
  A) 已有管理员（用 NGINXVIEW_ADMIN_PASSWORD 预置）——跑登录相关
  B) 空库——跑首次初始化

    python scripts/verify_auth.py
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME_A = ROOT / "data" / "_verify_auth"
HOME_B = ROOT / "data" / "_verify_setup"
PORT_A, PORT_B = 18001, 18002
USER = "admin"
PASSWORD = "Passw0rd!123"

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(("\033[32m[ok]\033[0m " if cond else "\033[31m[x ]\033[0m ") + name
          + (f"  —— {detail}" if detail and not cond else ""), flush=True)


def eq(name: str, got, want) -> None:
    check(name, got == want, f"期望 {want!r}，实际 {got!r}")


def call(port: int, method: str, path: str, payload=None, cookie: str | None = None,
         headers: dict | None = None, timeout: float = 10.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    body = json.dumps(payload).encode() if payload is not None else None
    hdrs = dict(headers or {})
    if body:
        hdrs["Content-Type"] = "application/json"
    if cookie:
        hdrs["Cookie"] = cookie
    conn.request(method, path, body=body, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    out_headers = resp.getheaders()
    conn.close()
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = raw
    return resp.status, data, out_headers


def session_cookie(headers) -> str | None:
    for name, value in headers:
        if name.lower() == "set-cookie" and value.startswith("nv_session="):
            return value.split(";", 1)[0]
    return None


def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def start(home: Path, port: int, password: str | None) -> subprocess.Popen:
    if home.exists():
        shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, NGINXVIEW_AUTH="on", NGINXVIEW_HOME=str(home),
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.pop("NGINXVIEW_ADMIN_PASSWORD", None)
    if password:
        env["NGINXVIEW_ADMIN_PASSWORD"] = password
    log = open(home / "instance.log", "wb")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "boot.py"), "--port", str(port),
         "--host", "127.0.0.1", "--bind", "127.0.0.1", "--home", str(home)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"实例 {port} 启动失败，看 {home / 'instance.log'}")
        try:
            if call(port, "GET", "/api/health", timeout=2)[0] == 200:
                return proc
        except OSError:
            pass
        time.sleep(0.3)
    proc.terminate()
    raise SystemExit(f"实例 {port} 60 秒没起来")


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def run_a() -> None:
    print("\n—— A：已有管理员 ——")
    st, _, _ = call(PORT_A, "GET", "/api/sites")
    eq("未登录访问 /api/sites → 401", st, 401)
    st, me, _ = call(PORT_A, "GET", "/api/auth/me")
    check("/api/auth/me 可匿名访问", st == 200 and me["authenticated"] is False
          and me["setup_required"] is False, str(me))
    st, _, _ = call(PORT_A, "GET", "/")
    eq("控制台首页可匿名打开", st, 200)

    st, body, _ = call(PORT_A, "POST", "/api/auth/login",
                       {"username": USER, "password": "wrong-1"}, headers={"X-Forwarded-For": "10.0.0.1"})
    eq("密码错误 → 401", (st, body.get("detail")), (401, "用户名或密码不对"))

    # 连续 5 次失败后锁定（用同一个伪造来源，避免影响其它用例）
    statuses = []
    for i in range(5):
        statuses.append(call(PORT_A, "POST", "/api/auth/login",
                             {"username": USER, "password": f"bad-{i}"},
                             headers={"X-Forwarded-For": "10.0.0.2"})[0])
    check("连续错误后触发限流 429", statuses[-1] == 429, statuses)
    st, body, _ = call(PORT_A, "POST", "/api/auth/login",
                       {"username": USER, "password": PASSWORD},
                       headers={"X-Forwarded-For": "10.0.0.2"})
    eq("锁定期间正确密码也被挡 → 429", st, 429)

    st, body, hdrs = call(PORT_A, "POST", "/api/auth/login",
                          {"username": USER, "password": PASSWORD},
                          headers={"X-Forwarded-For": "10.0.0.3"})
    eq("正确登录 → 200", (st, body.get("username")), (200, USER))
    cookie = session_cookie(hdrs)
    check("下发 HttpOnly 会话 Cookie", cookie is not None and any(
        "httponly" in v.lower() for n, v in hdrs if n.lower() == "set-cookie"), str(hdrs))
    eq("带 Cookie 可读 /api/sites", call(PORT_A, "GET", "/api/sites", cookie=cookie)[0], 200)

    st, _, _ = call(PORT_A, "POST", "/api/auth/password",
                    {"old_password": "nope", "new_password": "NewPass!456"}, cookie=cookie)
    eq("原密码错误 → 400", st, 400)
    st, _, _ = call(PORT_A, "POST", "/api/auth/password",
                    {"old_password": PASSWORD, "new_password": "short"}, cookie=cookie)
    eq("新密码太短 → 400", st, 400)
    st, _, hdrs2 = call(PORT_A, "POST", "/api/auth/password",
                        {"old_password": PASSWORD, "new_password": "NewPass!456"}, cookie=cookie)
    eq("改密成功", st, 200)
    new_cookie = session_cookie(hdrs2)
    eq("旧会话立即失效（ver+1）", call(PORT_A, "GET", "/api/sites", cookie=cookie)[0], 401)
    eq("新会话可用", call(PORT_A, "GET", "/api/sites", cookie=new_cookie)[0], 200)
    eq("旧密码不能登录", call(PORT_A, "POST", "/api/auth/login",
                         {"username": USER, "password": PASSWORD},
                         headers={"X-Forwarded-For": "10.0.0.4"})[0], 401)
    eq("新密码可以登录", call(PORT_A, "POST", "/api/auth/login",
                         {"username": USER, "password": "NewPass!456"},
                         headers={"X-Forwarded-For": "10.0.0.5"})[0], 200)

    st, _, logout_headers = call(PORT_A, "POST", "/api/auth/logout", cookie=new_cookie)
    eq("退出登录", st, 200)
    cleared = [v for n, v in logout_headers if n.lower() == "set-cookie"
               and v.startswith("nv_session=")]
    check("退出时清掉会话 Cookie", bool(cleared) and ("max-age=0" in cleared[0].lower()
                                                   or "expires=" in cleared[0].lower()), str(cleared))

    # 停用接口只认本机：带上伪造 XFF 也要通（按真实对端判断），并确认进程优雅退出
    st, body, _ = call(PORT_A, "POST", "/api/reload", headers={"X-Forwarded-For": "8.8.8.8"})
    eq("reload 按真实对端放行（XFF 不参与）", st, 200)
    st, body, _ = call(PORT_A, "POST", "/api/shutdown", headers={"X-Forwarded-For": "8.8.8.8"})
    eq("shutdown 按真实对端放行（XFF 不参与）", st, 200)


def run_b() -> None:
    print("\n—— B：空库初始化 ——")
    st, me, _ = call(PORT_B, "GET", "/api/auth/me")
    check("未初始化时 setup_required", st == 200 and me["setup_required"] is True, str(me))
    eq("未初始化时业务接口仍要登录", call(PORT_B, "GET", "/api/sites")[0], 401)
    st, _, _ = call(PORT_B, "POST", "/api/auth/setup", {"username": USER, "password": "short"})
    eq("初始密码太短 → 400", st, 400)
    st, body, hdrs = call(PORT_B, "POST", "/api/auth/setup",
                          {"username": USER, "password": PASSWORD})
    eq("初始化管理员 → 200", (st, body.get("username")), (200, USER))
    cookie = session_cookie(hdrs)
    eq("初始化后直接可用", call(PORT_B, "GET", "/api/sites", cookie=cookie)[0], 200)
    eq("重复初始化 → 409",
       call(PORT_B, "POST", "/api/auth/setup", {"username": USER, "password": PASSWORD})[0], 409)
    eq("初始化后 setup_required=false",
       call(PORT_B, "GET", "/api/auth/me")[1]["setup_required"], False)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    for port in (PORT_A, PORT_B):
        if not port_free(port):
            print(f"[x] 端口 {port} 已被占用")
            return 2
    a = start(HOME_A, PORT_A, PASSWORD)
    b = start(HOME_B, PORT_B, None)
    try:
        run_a()
        deadline = time.time() + 20
        while time.time() < deadline and a.poll() is None:
            time.sleep(0.3)
        check("shutdown 后进程自行退出", a.poll() is not None, f"poll={a.poll()}")
        check("pid 文件已清理", not (HOME_A / "data" / "nginxview.pid").exists())
        run_b()
    finally:
        stop(a)
        stop(b)

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n共 {len(RESULTS)} 项，通过 {len(RESULTS) - len(failed)}，失败 {len(failed)}")
    for name, _, detail in failed:
        print(f"  [x] {name}  —— {detail.splitlines()[0] if detail else ''}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())