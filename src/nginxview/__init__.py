"""nginx-view：Web 管理的反向代理。

这里在导入本包其他模块之前，先尝试把项目自带的 vendor 依赖目录挂进 sys.path，
这样即使目标机没 pip install、也没激活 venv，只要 Python 版本对得上就能跑
（启动脚本 start.bat / start.sh 也会设 PYTHONPATH，两条路互为兜底）。
"""

from __future__ import annotations

import platform
import sys
from pathlib import Path

__version__ = "0.1.0"


def _vendor_dir() -> Path | None:
    """按「平台 + CPython 小版本」找 vendor/<tag> 目录。"""
    root = Path(__file__).resolve().parents[2]
    base = root / "vendor"
    if not base.is_dir():
        return None
    py = f"{sys.version_info.major}{sys.version_info.minor}"
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        short, arch = "win", "x64" if machine in {"amd64", "x86_64"} else "arm64"
    elif system == "darwin":
        short, arch = "macos", "arm64" if machine in {"arm64", "aarch64"} else "x64"
    else:
        short, arch = "linux", "arm64" if machine in {"aarch64", "arm64"} else "x64"
    for cand in (f"{short}-cp{py}-{arch}", f"{short}-cp{py}-x64", f"{short}-cp{py}-arm64"):
        path = base / cand
        if path.is_dir():
            return path
    return None


def _ensure_vendor_on_path() -> None:
    # 跑在 venv 里 = 开发环境，直接用 venv 装的包，别让 vendor 抢
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return
    path = _vendor_dir()
    if path is None:
        return
    entry = str(path)
    if entry not in sys.path:
        sys.path.insert(0, entry)


_ensure_vendor_on_path()

from .config import Route, Site, Snapshot, Upstream  # noqa: E402
from .engine import ProxyEngine  # noqa: E402

__all__ = ["Route", "Site", "Snapshot", "Upstream", "ProxyEngine"]
