"""跨平台运行时适配。

Windows 与 Linux 的差异只集中在这几处，统一收在这一层：
  1. 事件循环：Linux 优先 uvloop，Windows 用自带的 ProactorEventLoop
  2. 文件权限：POSIX 才 chmod 600 保护私钥，Windows 交给 ACL
  3. 路径：全项目只用 pathlib，不拼字符串
"""

from __future__ import annotations

import asyncio
import os
import platform
import sys


def install_event_loop() -> str:
    """返回实际生效的循环实现名，便于启动日志里核对。"""
    if os.name == "posix":
        try:
            import uvloop  # type: ignore
        except ImportError:
            return "asyncio"
        uvloop.install()
        return "uvloop"

    # Windows：Python 3.8+ 默认 ProactorEventLoop，支持异步 socket 与子进程
    if sys.version_info < (3, 8):  # pragma: no cover
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        return "selector"
    return "proactor"


def describe() -> dict:
    return {
        "os": os.name,
        "platform": platform.system(),
        "release": platform.release(),
        "python": platform.python_version(),
    }
