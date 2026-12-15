"""启动引导：挑一个「和 vendor 目录对得上」的 Python，然后拉起服务。

为什么不让 bat/sh 自己判断：批处理里判断版本、架构、拼路径很容易出错，而且
中文提示在不同代码页下会花屏。这里把逻辑全放到 Python，bat/sh 只负责找到
任意一个 Python 并把参数转过来。

行为：
  1. 当前解释器如果有对应的 vendor/<平台>-cp<版本>-<架构>，直接用它；
  2. 否则在本机找其它 Python（py -3.13 / python3.13 ...），找到匹配 vendor 的
     就带着 NGINXVIEW_BOOTED=1 重新执行自己；
  3. 都找不到时，用本机已装的包再试一次（打印警告），或者直接给出诊断和修复命令。

    python scripts/boot.py --port 8000          正常启动
    python scripts/boot.py --doctor             只打印环境诊断，不启动
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
VENDOR = ROOT / "vendor"
BOOTED = "NGINXVIEW_BOOTED"


def tag_of(major: int, minor: int, machine: str) -> tuple[str, str]:
    """返回 (平台短名, vendor 目录名)。"""
    system = platform.system().lower()
    m = (machine or "").lower()
    if system == "windows":
        short, arch = "win", ("x64" if m in {"amd64", "x86_64"} else "arm64")
    elif system == "darwin":
        short, arch = "macos", ("arm64" if m in {"arm64", "aarch64"} else "x64")
    else:
        short, arch = "linux", ("arm64" if m in {"aarch64", "arm64"} else "x64")
    return short, f"{short}-cp{major}{minor}-{arch}"


def probe(cmd: list[str]) -> tuple[int, int, str, str] | None:
    """试一个解释器：返回 (major, minor, machine, exe)。"""
    code = "import sys,platform;print(sys.version_info[0],sys.version_info[1],platform.machine(),sys.executable)"
    try:
        out = subprocess.run([*cmd, "-c", code], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    parts = out.stdout.strip().split()
    if len(parts) < 4:
        return None
    try:
        return int(parts[0]), int(parts[1]), parts[2], parts[3]
    except ValueError:
        return None


def candidates() -> list[list[str]]:
    """本机可能存在的解释器，按「越新越先试」排。"""
    found: list[list[str]] = []
    if sys.platform == "win32" and shutil.which("py"):
        for v in ("3.13", "3.12", "3.11", "3"):
            found.append(["py", f"-{v}"])
    for name in ("python3.13", "python3.12", "python3.11", "python3", "python"):
        exe = shutil.which(name)
        if exe and not any(Path(c[0]).resolve() == Path(exe).resolve() for c in found if len(c) == 1):
            found.append([exe])
    # 常见安装位置兜底（Windows 下没装 py launcher 时也能找到）
    if sys.platform == "win32":
        for ver in ("313", "312", "311"):
            for base in (
                os.environ.get("LOCALAPPDATA", ""),
                os.environ.get("ProgramFiles", ""),
                os.environ.get("ProgramFiles(x86)", ""),
            ):
                if not base:
                    continue
                exe = Path(base) / "Programs" / "Python" / f"Python{ver}" / "python.exe"
                if not exe.exists():
                    exe = Path(base) / f"Python{ver}" / "python.exe"
                if exe.exists():
                    found.append([str(exe)])
    return found


def vendor_for(major: int, minor: int, machine: str) -> Path | None:
    _, name = tag_of(major, minor, machine)
    path = VENDOR / name
    return path if (path / "aiohttp").is_dir() else None


def doctor() -> int:
    vmaj, vmin, vmach = sys.version_info.major, sys.version_info.minor, platform.machine()
    short, name = tag_of(vmaj, vmin, vmach)
    print("nginx-view 环境诊断")
    print(f"  项目根    : {ROOT}")
    print(f"  当前解释器: {sys.executable}")
    print(f"  Python    : {vmaj}.{vmin} ({platform.machine()})")
    print(f"  期望依赖  : vendor/{name}")
    print(f"  是否存在  : {'是' if (VENDOR / name).is_dir() else '否'}")
    if VENDOR.is_dir():
        print(f"  已有 vendor 目录: {', '.join(p.name for p in sorted(VENDOR.iterdir()) if p.is_dir()) or '（空）'}")
    print(f"  前端产物  : {'是' if (ROOT / 'web' / 'dist' / 'index.html').is_file() else '否'}")
    print(f"  数据目录  : {ROOT / 'data'} {'（已存在）' if (ROOT / 'data').is_dir() else '（首次启动会创建）'}")
    print("\n可用解释器：")
    for cmd in candidates():
        info = probe(cmd)
        if not info:
            continue
        maj, mi, mach, exe = info
        ok = vendor_for(maj, mi, mach)
        print(f"  {' '.join(cmd):<28} -> {maj}.{mi} {mach:<8} vendor:{'有' if ok else '无'}  {exe}")
    print("\n补依赖：python scripts/vendor.py --platform current --python <版本号，如 313>")
    return 0


def _addr(args: list[str]) -> str:
    """从命令行里抠出控制台地址，只用于启动前提示。"""
    host = os.environ.get("NGINXVIEW_ADMIN_HOST", "127.0.0.1")
    port = os.environ.get("NGINXVIEW_ADMIN_PORT", "8000")
    for i, a in enumerate(args):
        if a == "--host" and i + 1 < len(args):
            host = args[i + 1]
        elif a.startswith("--host="):
            host = a.split("=", 1)[1]
        elif a == "--port" and i + 1 < len(args):
            port = args[i + 1]
        elif a.startswith("--port="):
            port = a.split("=", 1)[1]
    return f"http://{host}:{port}"


def main() -> int:
    args = sys.argv[1:]
    if "--doctor" in args:
        return doctor()

    vmaj, vmin, vmach = sys.version_info.major, sys.version_info.minor, platform.machine()

    if vmaj < 3 or (vmaj == 3 and vmin < 11):
        print(f"[x] 需要 Python 3.11 及以上，当前是 {vmaj}.{vmin}")
        return 1

    vend = vendor_for(vmaj, vmin, vmach)
    if vend is None and not os.environ.get(BOOTED):
        # 本机还有别的 Python，且那个版本有对应 vendor → 换过去
        for cmd in candidates():
            info = probe(cmd)
            if not info:
                continue
            maj, mi, mach, exe = info
            if (maj, mi, mach) == (vmaj, vmin, vmach):
                continue
            other = vendor_for(maj, mi, mach)
            if other is None:
                continue
            print(f"[i] 当前 Python {vmaj}.{vmin} 没有配套依赖，改用 {maj}.{mi} {mach}：{exe}")
            env = dict(os.environ, **{BOOTED: "1"})
            code = subprocess.call([*cmd, str(Path(__file__).resolve()), *args], env=env)
            return code

    if vend is not None:
        sys.path.insert(0, str(vend))
        origin = f"项目内置 vendor/{vend.name}"
    else:
        short, name = tag_of(vmaj, vmin, vmach)
        print(f"[!] 没有 vendor/{name}，改用本机已装的 Python 包（版本可能不匹配）")
        print(f"    补依赖：python scripts/vendor.py --platform current --python {vmaj}{vmin}")
        origin = "本机 Python 环境"

    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))

    os.environ.setdefault("NGINXVIEW_DEPS", origin)
    print(f"[i] 依赖来源 {origin}")
    print(f"[i] 控制台 {_addr(args)}  —— 首次启动要编译依赖，等 10 秒左右；"
          f"看到 Uvicorn running on 就是好了，浏览器打开上面的地址")
    print("[i] 停止服务：这个窗口按 Ctrl+C（或直接关窗口）")

    try:
        from nginxview.main import run  # 延迟导入：确保 sys.path 已就绪
    except ModuleNotFoundError as exc:
        # 最常见的情况：本机 Python 版本和 vendor 里的对不上
        short, name = tag_of(vmaj, vmin, vmach)
        have = ", ".join(p.name for p in sorted(VENDOR.iterdir()) if p.is_dir()) if VENDOR.is_dir() else ""
        print()
        print(f"[x] 当前 Python {vmaj}.{vmin} 缺依赖：{exc.name}")
        print(f"    vendor/ 里没有 {name}" + (f"，只有：{have}" if have else "（vendor 目录是空的）"))
        print("    两种解法：")
        print(f"      1) 给这个版本补一份依赖（需要联网）：")
        print(f"         python scripts/vendor.py --platform current --python {vmaj}{vmin}")
        print(f"      2) 换一个已有配套 vendor 的 Python 启动，例如装 Python 3.13 后重跑 start")
        print("    另外也可以直接用打包版 dist\\nginx-view.exe（自带解释器）")
        return 1

    try:
        run(args)
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
