"""冒烟/验证脚本共用的运行环境。

项目主推「拷来就能跑」：依赖放在 vendor/<平台>-cp<版本>-<架构>，由启动器挂到
sys.path。但脚本里用 `-m uvicorn` 起的子进程只继承 PYTHONPATH，如果不带上
vendor 目录，就会 ModuleNotFoundError: fastapi。

所以这里统一算一次：src + 当前解释器对应的 vendor，并顺手挂到本进程 sys.path。
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def vendor_dir() -> Path | None:
    system = platform.system().lower()
    short = {"windows": "win", "darwin": "macos"}.get(system, "linux")
    machine = platform.machine().lower()
    arch = "x64" if machine in ("amd64", "x86_64") else "arm64"
    tag = f"{short}-cp{sys.version_info.major}{sys.version_info.minor}-{arch}"
    path = ROOT / "vendor" / tag
    return path if (path / "aiohttp").is_dir() else None


def _search_paths() -> list[Path]:
    out = [ROOT / "src"]
    vend = vendor_dir()
    if vend is not None:
        out.append(vend)
    return out


def pythonpath() -> str:
    parts = [str(p) for p in _search_paths()]
    if os.environ.get("PYTHONPATH"):
        parts.append(os.environ["PYTHONPATH"])
    return os.pathsep.join(parts)


def child_env(**extra) -> dict:
    """给子进程用的环境：PYTHONPATH 带上 src 与 vendor，再叠加额外变量。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = pythonpath()
    env.update({k: str(v) for k, v in extra.items() if v is not None})
    return env


for _p in reversed(_search_paths()):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))