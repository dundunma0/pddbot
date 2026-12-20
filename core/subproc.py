"""隐藏控制台窗口的子进程辅助（GUI/EXE 专用）。

Windows 下从 windowed PyInstaller 程序调用控制台程序（如 ``tasklist``）时，
若不加 ``CREATE_NO_WINDOW``，系统会短暂弹出黑色命令提示符窗口。本模块统一
封装只读探测子进程的启动参数，避免首页/工作台探测时出现该窗口。
"""
from __future__ import annotations

import os
import subprocess
from typing import Any, Sequence


def hidden_creationflags() -> int:
    """返回当前平台的隐藏窗口创建标志；非 Windows 返回 0。"""
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def run_hidden(
    args: Sequence[str],
    *,
    timeout: float = 5.0,
    check: bool = False,
    text: bool = False,
    encoding: str | None = None,
) -> subprocess.CompletedProcess:
    """运行只读探测命令，捕获输出且不创建可见控制台窗口。"""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "timeout": timeout,
        "check": check,
        "stdin": subprocess.DEVNULL,
    }
    flags = hidden_creationflags()
    if flags:
        kwargs["creationflags"] = flags
    if text:
        kwargs["text"] = True
        if encoding:
            kwargs["encoding"] = encoding
            kwargs["errors"] = "replace"
    return subprocess.run(list(args), **kwargs)


__all__ = ["hidden_creationflags", "run_hidden"]
