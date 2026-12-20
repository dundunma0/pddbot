"""PddWorkbench 客户端只读桥接探测（不启动、不修改、不杀进程）。

只做只读探测：
    - 安装路径 / 版本目录是否存在；
    - 是否有 PddWorkbench.exe 进程在运行（tasklist，只读）；
    - 默认 CEF 用户数据目录是否存在，以及其下是否有 ``DevToolsActivePort``
      （Chrome/Chromium 开启 ``--remote-debugging-port=0`` 时由浏览器自己写入；
      本模块只读端口号，不写任何工作台文件）；
    - 返回可供 runtime.targets 使用的结构化结果。

明确限制（已实机勘察）：
    - 当前 PddWorkbench 3.7.7.10 默认**未开启 CDP 调试端口**（进程命令行无
      ``--remote-debugging-port``、用户数据目录无 ``DevToolsActivePort``）。
    - 本模块不尝试给工作台注入参数、不写其目录、不读取/解密 WBChat 加密库。
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

WORKBENCH_EXE_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files (x86)\pinduoduo\PddWorkbench.exe",
    r"C:\Program Files\pinduoduo\PddWorkbench.exe",
)
PINDUODUO_INSTALL_ROOT = Path(r"C:\Program Files (x86)\pinduoduo")
WORKBENCH_USER_DATA_DIR = Path(r"C:\Users\Public\Documents\PDD\PddBrowser104\User Data")
DEVTOOLS_ACTIVE_PORT_FILE = "DevToolsActivePort"
PROCESS_NAME = "PddWorkbench.exe"

WORKBENCH_CDP_NOTE = (
    "PddWorkbench 默认未开启 CDP 调试端口（进程无 --remote-debugging-port、用户数据目录无 "
    "DevToolsActivePort）；client_cdp 仅在已配置的调试端点可达且存在 mms.pinduoduo.com "
    "聊天/xiaoer 页面时才可用，当前未验证工作台支持开启该端口。client_import 仅导入聊天/知识归档，"
    "不建立页面、不自动发送。"
)


def read_devtools_active_port(user_data_dir: str | Path | None = None) -> int | None:
    """只读 ``DevToolsActivePort`` 首行端口号；文件不存在/格式非法返回 None。"""
    try:
        d = Path(user_data_dir) if user_data_dir else WORKBENCH_USER_DATA_DIR
        f = d / DEVTOOLS_ACTIVE_PORT_FILE
        if not f.is_file():
            return None
        # 只读前 64 字节，足够容纳首行端口
        raw = f.read_bytes()[:64]
        first = raw.splitlines()[0].decode("ascii", errors="ignore").strip() if raw else ""
        if not first.isdigit():
            return None
        port = int(first)
        if 1 <= port <= 65535:
            return port
        return None
    except Exception:
        return None


def _pick_version_dir(install_root: Path, exe_path: Path | None = None) -> Path | None:
    if exe_path is not None and exe_path.parent.name[:1].isdigit():
        return exe_path.parent
    candidates: list[Path] = []
    if install_root.is_dir():
        try:
            for p in install_root.iterdir():
                if p.is_dir() and re.match(r"^\d+(?:\.\d+)+$", p.name):
                    candidates.append(p)
        except OSError:
            return None
    if not candidates:
        return None

    def _key(p: Path) -> tuple[int, ...]:
        try:
            return tuple(int(x) for x in p.name.split("."))
        except ValueError:
            return (0,)

    return sorted(candidates, key=_key)[-1]


def _detect_running(process_check: bool = True) -> bool | None:
    """只读探测进程；无法判断返回 None。"""
    if not process_check:
        return None
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {PROCESS_NAME}", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        out_b = r.stdout or b""
        out = out_b.decode("gbk", errors="ignore") + out_b.decode("utf-8", errors="ignore")
        return PROCESS_NAME.lower() in out.lower()
    except Exception:
        return None


def detect_workbench(
    *,
    exe_path: str | Path | None = None,
    user_data_dir: str | Path | None = None,
    process_check: bool = True,
) -> dict[str, Any]:
    """只读探测 PddWorkbench 客户端状态；绝不抛异常（最差返回 installed=False）。"""
    exe: Path | None = None
    install_source = ""
    try:
        if exe_path:
            cand = Path(str(exe_path).strip().strip('"'))
            if cand.is_file():
                exe = cand
                install_source = "configured"
            else:
                install_source = "configured_missing"
        else:
            for c in WORKBENCH_EXE_CANDIDATES:
                p = Path(c)
                if p.is_file():
                    exe = p
                    install_source = "default_scan"
                    break
    except Exception:
        exe = None
    installed = bool(exe is not None and exe.is_file())
    version_dir: Path | None = None
    try:
        if exe is not None:
            # PddWorkbench.exe 位于 <安装根>/pinduoduo/ 下一层，版本目录在其同级的
            # 3.x.x.x 子目录（如 pinduoduo/3.7.7.10）
            version_dir = _pick_version_dir(exe.parent, exe)
        else:
            version_dir = _pick_version_dir(PINDUODUO_INSTALL_ROOT)
    except Exception:
        version_dir = None
    running = _detect_running(process_check)
    udir = Path(user_data_dir) if user_data_dir else WORKBENCH_USER_DATA_DIR
    try:
        udir_exists = udir.is_dir()
    except OSError:
        udir_exists = False
    dev_port = read_devtools_active_port(udir) if udir_exists else None
    return {
        "mode": "client",
        "installed": installed,
        "install_source": install_source,
        "install_path": str(exe) if exe is not None else "",
        "version_dir": str(version_dir) if version_dir is not None else "",
        "running": running,
        "user_data_dir": str(udir),
        "user_data_exists": udir_exists,
        "devtools_active_port": dev_port,
        "devtools_active_port_file": str(udir / DEVTOOLS_ACTIVE_PORT_FILE),
        "notes": WORKBENCH_CDP_NOTE,
        "read_only": True,
    }


__all__ = [
    "DEVTOOLS_ACTIVE_PORT_FILE",
    "PINDUODUO_INSTALL_ROOT",
    "PROCESS_NAME",
    "WORKBENCH_CDP_NOTE",
    "WORKBENCH_EXE_CANDIDATES",
    "WORKBENCH_USER_DATA_DIR",
    "detect_workbench",
    "read_devtools_active_port",
]
