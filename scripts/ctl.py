"""nginx-view 生命周期控制：start / stop / reload / status。

对应 nginx 的 `nginx`、`nginx -s stop`、`nginx -s reload`、`nginx -s status`：
  start   前台启动（Ctrl+C 停），启动前先查是否已有实例
  stop    本机优雅停止（先调 /api/shutdown，退不掉再强杀）
  reload  重读数据库重建配置快照，不断开在途连接（等价 nginx -s reload）
  status  看是否在跑、pid、地址、站点数

stop / reload / status 都靠 data/nginxview.pid 和服务端的本机运维接口，
所以只能在同一台机器上执行；不需要登录密码。
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 主进程按 --home / NGINXVIEW_HOME 决定数据目录，这里跟着走
HOME = Path(os.environ.get("NGINXVIEW_HOME") or ROOT)
PID_FILE = HOME / "data" / "nginxview.pid"

GREEN, YELLOW, RED, DIM, RESET = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[0m"


def _color(text: str, code: str) -> str:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return text
    return f"{code}{text}{RESET}"


def info(msg: str) -> None:
    print(f"[i] {msg}")


def warn(msg: str) -> None:
    print(_color(f"[!] {msg}", YELLOW))


def fail(msg: str) -> None:
    print(_color(f"[x] {msg}", RED))


def ok(msg: str) -> None:
    print(_color(f"[ok] {msg}", GREEN))


# ---------- 进程工具 ----------

def alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        SYNCHRONIZE, WAIT_TIMEOUT = 0x00100000, 0x102
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_pid() -> dict | None:
    try:
        data = json.loads(PID_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("pid"):
        return None
    return data


def addr_of(rec: dict | None) -> str:
    if rec:
        host, port = rec.get("host", "127.0.0.1"), rec.get("port", 8000)
    else:
        host = os.environ.get("NGINXVIEW_ADMIN_HOST", "127.0.0.1")
        port = os.environ.get("NGINXVIEW_ADMIN_PORT", "8000")
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{port}"


def http(method: str, url: str, timeout: float = 5.0) -> tuple[int, dict | str]:
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            try:
                return r.status, json.loads(body)
            except ValueError:
                return r.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, body
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(getattr(exc, "reason", exc))


def port_busy(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.6)
        try:
            return s.connect_ex((host, int(port))) == 0
        except OSError:
            return False


def free_port_hint(port: int) -> str:
    return f"换端口：start.bat --port {int(port) + 1}"


# ---------- 命令 ----------

def cmd_status(_args: list[str]) -> int:
    rec = read_pid()
    base = addr_of(rec)
    code, body = http("GET", base + "/api/health", timeout=2)
    running = code == 200 and isinstance(body, dict) and body.get("ok")
    if not running:
        if rec and alive(int(rec["pid"])):
            warn(f"pid {rec['pid']} 还在，但 {base} 没响应（可能在启动中）")
        else:
            print("未运行")
        return 3
    ver = "?"
    code2, status = http("GET", base + "/api/health", timeout=3)
    if code2 == 200 and isinstance(status, dict):
        ver = status.get("version", "?")
    port_list = ""
    if isinstance(status, dict) and status.get("ports"):
        port_list = "  代理端口 " + ",".join(str(p) for p in status["ports"])
    ok(f"运行中  pid {rec['pid'] if rec else status.get('pid', '?')}  {base}  v{ver}"
       f"  {status.get('sites', '?') if isinstance(status, dict) else '?'} 个站点{port_list}")
    if rec and rec.get("started_at"):
        mins = int((time.time() - rec["started_at"]) / 60)
        info(f"已运行 {mins} 分钟")
    return 0


def cmd_start(args: list[str]) -> int:
    rec = read_pid()
    base = addr_of(rec)
    host = rec["host"] if rec else os.environ.get("NGINXVIEW_ADMIN_HOST", "127.0.0.1")
    port = rec["port"] if rec else int(os.environ.get("NGINXVIEW_ADMIN_PORT", "8000"))

    code, body = http("GET", base + "/api/health", timeout=2)
    if code == 200 and isinstance(body, dict) and body.get("ok"):
        pid = rec["pid"] if rec else "?"
        warn(f"已经在运行了：pid {pid}，控制台 {base}")
        print(f"    重载配置：reload.bat    （不重启进程，改完数据库或手工改了库时用）")
        print(f"    停止服务：stop.bat")
        return 2

    if port_busy(host, port) and not (rec and alive(int(rec["pid"]))):
        fail(f"端口 {port} 已被别的程序占用（不是 nginx-view 在跑）")
        print(f"    {free_port_hint(port)}")
        print(f"    查占用：netstat -ano | findstr :{port}     （Linux: ss -lptn 'sport = :{port}'）")
        return 4

    if rec and alive(int(rec["pid"])):
        warn(f"发现旧 pid 文件（pid {rec['pid']}）但服务没响应，按端口继续启动")

    # 交给 boot.py：它负责挑解释器 + 挂 vendor
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import boot  # noqa: PLC0415  （同目录脚本，运行时再导入）

    saved = sys.argv
    sys.argv = [saved[0], *args]  # boot.main() 从 sys.argv 取 --host/--port 等参数
    try:
        return boot.main() or 0
    finally:
        sys.argv = saved


def cmd_stop(_args: list[str]) -> int:
    rec = read_pid()
    base = addr_of(rec)
    pid = int(rec["pid"]) if rec else 0

    code, body = http("POST", base + "/api/shutdown", timeout=3)
    if code == 200:
        info(f"已通知 {base} 退出，等它收尾…")
    elif code == 403:
        fail("服务拒绝：停止只能从服务器本机发起")
        return 5
    elif pid and alive(pid):
        warn("接口没响应，直接结束进程")
    else:
        print("未运行")
        PID_FILE.unlink(missing_ok=True)
        return 3

    if pid:
        for _ in range(60):  # 最多等 12 秒
            if not alive(pid):
                break
            time.sleep(0.2)
        if alive(pid):
            warn(f"pid {pid} 12 秒没退，强制结束")
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                   capture_output=True, check=False)
                else:
                    os.kill(pid, signal.SIGTERM)
                    time.sleep(1.5)
                    if alive(pid):
                        os.kill(pid, signal.SIGKILL)
            except OSError as exc:
                fail(f"结束进程失败：{exc}")
                return 6

    PID_FILE.unlink(missing_ok=True)
    ok("已停止")
    return 0


def cmd_reload(args: list[str]) -> int:
    rec = read_pid()
    base = addr_of(rec)
    code, body = http("POST", base + "/api/reload", timeout=30)
    if code == 200 and isinstance(body, dict):
        ok(f"配置已重载：v{body.get('version')}，{body.get('sites')} 个站点生效")
        return 0
    if code == 403:
        fail("服务拒绝：reload 只能从服务器本机发起")
        return 5
    if code == 0:
        fail(f"{base} 没响应，服务没在跑")
        print("    先启动：start.bat")
        return 3
    fail(f"重载失败（HTTP {code}）：{body}")
    return 1


COMMANDS = {
    "start": cmd_start,
    "stop": cmd_stop,
    "reload": cmd_reload,
    "status": cmd_status,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0 if argv else 2
    cmd, rest = argv[0], argv[1:]
    fn = COMMANDS.get(cmd)
    if fn is None:
        fail(f"不认识的命令 {cmd}，可用：start / stop / reload / status")
        return 2
    try:
        return fn(rest)
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
