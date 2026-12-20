"""PddWorkbench（拼多多商家工作台）只读适配层

边界（严格遵守）：
    - 只读探测：安装路径 / 进程 / 用户数据目录 / WBChat Data 下的 db 文件及 magic。
    - **WBChat 的 message.db / session.db / search.db 是 SQLCipher 加密库**（magic 非
      "SQLite format 3\\x00"，目录带 sqlcipher.dll）；本模块绝不尝试解密、不加载
      sqlcipher、不写工作台目录。
    - 聊天记录提取主路径：
        ① pddbot 已落库的 ``chat_message``（导出前先落不可变快照）；
        ② 导入工作台聊天导出文件（JSON/JSONL/TXT/CSV）或剪贴板文本；
        ③ 可选导入 chat/list 抓包 JSON。
    - API 线索发现：仅对已知插件 JS / 调试日志做有界、只读字符串扫描，只输出
      ``/plateau/...``、``/latitude/...``、``/chats/...``、``/chat-service/...``
      唯一端点路径，不输出整行、不输出凭据、不发起任何网络调用。
      这些是**静态线索**，未在线调用、未验证鉴权与签名。
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable

# ---------- Captain 已勘察的本机事实（默认路径，仅探测存在性） ----------
WORKBENCH_EXE_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files (x86)\pinduoduo\PddWorkbench.exe",
    r"C:\Program Files\pinduoduo\PddWorkbench.exe",
)
PINDUODUO_INSTALL_ROOT = Path(r"C:\Program Files (x86)\pinduoduo")
WORKBENCH_USER_DATA_DIR = Path(r"C:\Users\Public\Documents\PDD\PddBrowser104\User Data")
WORKBENCH_WBCHAT_DATA_DIR = Path(r"C:\Users\Public\Documents\PDD\WorkbenchDB\WBChat\Data")
WBCHAT_DB_NAMES = ("message.db", "session.db", "search.db")
SQLITE_MAGIC = b"SQLite format 3\x00"

# 工作台内嵌页（XiaoerChat.dll 字符串线索）
EMBEDDED_CHAT_PAGE_URL = "https://mms.pinduoduo.com/web/view/xiaoerweb/index.html"

# ---------- 已知/待验证 API 线索（静态来源：插件 JS / DLL 字符串；未在线调用） ----------
# 来源文件（Captain 只读扫描）：
#   C:\Program Files (x86)\pinduoduo\3.7.7.10\Plugins\web\web_20.93.0\common.daf0ef3a.js
#   （web_20.79.0 同内容）与 PDDChatUI.dll / XiaoerChat.dll 字符串
# 注意：/plateau/chat/list 与 /plateau/sync/message 为 pddbot 现有代码已使用的抓取端点，
# 未在工作台 xiaoerweb bundle 中直接出现；其余为静态线索，未在线验证鉴权与签名。
KNOWN_API_ENDPOINTS: tuple[dict[str, str], ...] = (
    # 快捷回复 / 语料候选
    {"path": "/chats/getAllQuickReply", "group": "quick_reply", "note": "快捷回复列表（语料候选）"},
    {"path": "/chats/addQuickReplyMsg", "group": "quick_reply", "note": "新增快捷回复"},
    {"path": "/chats/editQuickReplyMsg", "group": "quick_reply", "note": "编辑快捷回复"},
    {"path": "/chats/deleteQuickReplyMsg", "group": "quick_reply", "note": "删除快捷回复"},
    {"path": "/chats/setQuickReplyGroup", "group": "quick_reply", "note": "设置快捷回复分组"},
    # 店铺/商品热门问答候选
    {"path": "/chat-service/robot/setting/mallHotQa", "group": "robot_qa", "note": "店铺热门问答（语料候选）"},
    {"path": "/chat-service/robot/setting/goodsHotQa", "group": "robot_qa", "note": "商品热门问答（?searchGoodsId=）"},
    {"path": "/chat-service/robot/setting/replyAssistKnowledge", "group": "robot_qa", "note": "回复辅助知识"},
    {"path": "/chat-service/robot/setting/replyCorrect", "group": "robot_qa", "note": "回复纠错/推荐"},
    {"path": "/chat-service/robot/setting/rulerRecommand", "group": "robot_qa", "note": "规则推荐"},
    # 商品列表/详情候选
    {"path": "/latitude/goods/allGoodsList", "group": "goods", "note": "全店商品列表"},
    {"path": "/latitude/goods/getMallChatGoodsList", "group": "goods", "note": "聊天商品卡列表"},
    {"path": "/latitude/goods/queryGoods", "group": "goods", "note": "商品查询"},
    {"path": "/latitude/goods/skuList", "group": "goods", "note": "SKU 列表"},
    {"path": "/latitude/goods/goodsProperties", "group": "goods", "note": "商品属性"},
    {"path": "/latitude/goods/skuSelectorForMall", "group": "goods", "note": "SKU 选择器"},
    # 订单/会话候选
    {"path": "/latitude/order/userAllOrder", "group": "order", "note": "买家订单列表（pddbot 已用）"},
    {"path": "/latitude/order/getUserSessionOrder", "group": "order", "note": "会话关联订单"},
    # 已有聊天抓取（pddbot 已用）
    {"path": "/plateau/chat/list", "group": "chat", "note": "会话列表（pddbot 现有抓取）"},
    {"path": "/plateau/sync/message", "group": "chat", "note": "消息同步（pddbot 现有抓取）"},
)
KNOWN_API_PATHS: tuple[str, ...] = tuple(e["path"] for e in KNOWN_API_ENDPOINTS)
KNOWN_GROUP_BY_PATH: dict[str, str] = {e["path"]: e["group"] for e in KNOWN_API_ENDPOINTS}
KNOWN_NOTE_BY_PATH: dict[str, str] = {e["path"]: e["note"] for e in KNOWN_API_ENDPOINTS}

# 严格端点正则：仅匹配已知前缀下的路径字符；不会跨越引号/空白/查询串
ENDPOINT_RE = re.compile(
    r"/(?:plateau|latitude|chats|chat-service)/[A-Za-z0-9_][A-Za-z0-9_/\-]{0,118}",
)

API_CLUE_DISCLAIMER = (
    "以下端点为静态线索（来自本地工作台插件 JS / DLL 字符串的只读扫描），"
    "未在线调用、未验证鉴权方式与请求签名；仅用于后续人工评估或离线抓包导入。"
)

FALLBACK_HINT = (
    "WBChat 本地库为 SQLCipher 加密（仅只读探测 magic，不尝试解密、不写工作台目录）。"
    "聊天记录提取请走：① pddbot 已落库的 chat_message 导出（先存不可变 JSONL 快照）；"
    "② 导入工作台聊天导出文件 JSON/JSONL/TXT/CSV；③ 剪贴板粘贴文本；"
    "④ 可选导入 chat/list 抓包 JSON。"
)


# ---------- 基础探测工具 ----------
def _read_magic(path: Path, n: int = 16) -> str:
    """只读前 n 字节（绝不写、不锁、不解析内容）。"""
    try:
        with open(path, "rb") as f:
            return f.read(n).hex()
    except OSError:
        return ""


def _db_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "name": path.name,
            "exists": False,
            "byte_size": 0,
            "magic_hex": "",
            "is_sqlite": False,
            "encrypted": None,
        }
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    magic = _read_magic(path, 16)
    is_sqlite = bytes.fromhex(magic).startswith(SQLITE_MAGIC) if magic else False
    return {
        "name": path.name,
        "exists": True,
        "byte_size": size,
        "magic_hex": magic,
        "is_sqlite": is_sqlite,
        "encrypted": (not is_sqlite) if size > 0 else False,
    }


def _detect_running(process_probe: Any = None) -> bool | None:
    """只读探测 PddWorkbench.exe 进程。失败返回 None（未知）。"""
    if callable(process_probe):
        try:
            return bool(process_probe())
        except Exception:
            return None
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq PddWorkbench.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        out = (r.stdout or b"").decode("gbk", errors="ignore") + (r.stdout or b"").decode(
            "utf-8", errors="ignore"
        )
        return "PddWorkbench.exe" in out
    except Exception:
        return None


def _pick_version_dir(install_root: Path, exe_path: Path | None = None) -> Path | None:
    """在安装根下挑选版本目录（如 3.7.7.10）。"""
    if exe_path is not None and exe_path.parent.name[:1].isdigit():
        return exe_path.parent
    candidates: list[Path] = []
    if install_root.is_dir():
        for p in install_root.iterdir():
            if p.is_dir() and re.match(r"^\d+(?:\.\d+)+$", p.name):
                candidates.append(p)
    if not candidates:
        return None

    def _key(p: Path) -> tuple[int, ...]:
        try:
            return tuple(int(x) for x in p.name.split("."))
        except ValueError:
            return (0,)

    return sorted(candidates, key=_key)[-1]


# ---------- API 线索发现（只读、有界） ----------
def discover_api_clues_from_text(text: str) -> list[str]:
    """从文本中提取唯一端点路径（去重、排序；不返回整行）。"""
    found = {m.group(0).rstrip("/") for m in ENDPOINT_RE.finditer(text or "")}
    return sorted(found)


def default_scan_paths(
    version_dir: Path | None = None,
    *,
    extra_paths: Iterable[str | Path] | None = None,
) -> list[Path]:
    """已知插件 JS（common*.js）与可选额外文件清单（只读）。"""
    paths: list[Path] = []
    if version_dir is not None:
        plugins = version_dir / "Plugins" / "web"
        if plugins.is_dir():
            try:
                for d in sorted(plugins.glob("web_*")):
                    if d.is_dir():
                        for f in sorted(d.glob("common*.js")):
                            if f.is_file():
                                paths.append(f)
            except OSError:
                pass
    for p in extra_paths or ():
        pp = Path(p)
        if pp.is_file():
            paths.append(pp)
        elif pp.is_dir():
            try:
                for f in sorted(pp.rglob("*.js"))[:20]:
                    if f.is_file():
                        paths.append(f)
            except OSError:
                pass
    # 去重保序
    out: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        key = str(p.resolve())
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def discover_api_clues(
    *,
    version_dir: Path | None = None,
    extra_paths: Iterable[str | Path] | None = None,
    max_files: int = 40,
    max_bytes_per_file: int = 12_000_000,
) -> dict[str, Any]:
    """只读扫描插件 JS / 调试日志，返回去重端点线索。

    返回：endpoints(list[{path, known, group, note, sources}]), scanned_files,
          scanned_bytes, skipped_files, disclaimer。
    """
    paths = default_scan_paths(version_dir, extra_paths=extra_paths)[:max_files]
    by_path: dict[str, dict[str, Any]] = {}
    scanned_files = 0
    scanned_bytes = 0
    skipped: list[str] = []
    for p in paths:
        try:
            size = p.stat().st_size
            if size > max_bytes_per_file:
                skipped.append(p.name)
                continue
            data = p.read_bytes()[:max_bytes_per_file]
            scanned_files += 1
            scanned_bytes += len(data)
        except OSError:
            skipped.append(p.name)
            continue
        text = data.decode("utf-8", errors="ignore")
        if "\\u002F" in text or "\\/" in text:
            # JS 里偶见转义斜杠，仅做轻量还原
            text = text.replace("\\/", "/")
        for ep in discover_api_clues_from_text(text):
            entry = by_path.setdefault(
                ep,
                {
                    "path": ep,
                    "known": ep in KNOWN_GROUP_BY_PATH,
                    "group": KNOWN_GROUP_BY_PATH.get(ep, "discovered"),
                    "note": KNOWN_NOTE_BY_PATH.get(ep, "静态扫描发现（未验证）"),
                    "sources": [],
                },
            )
            name = p.name
            if name not in entry["sources"]:
                entry["sources"].append(name)
    endpoints = sorted(by_path.values(), key=lambda e: (not e["known"], e["path"]))
    return {
        "endpoints": endpoints,
        "endpoint_paths": [e["path"] for e in endpoints],
        "scanned_files": scanned_files,
        "scanned_bytes": scanned_bytes,
        "skipped_files": skipped,
        "disclaimer": API_CLUE_DISCLAIMER,
    }


# ---------- 主探测 ----------
def probe_workbench(
    *,
    exe_path: str | Path | None = None,
    user_data_dir: str | Path | None = None,
    wbchat_data_dir: str | Path | None = None,
    version_dir: str | Path | None = None,
    process_check: bool = True,
    process_probe: Any = None,
    scan_api: bool = True,
    extra_scan_paths: Iterable[str | Path] | None = None,
) -> dict[str, Any]:
    """只读探测工作台安装/运行/数据/加密状态，并附带 API 线索发现结果。

    返回结构化 dict（全部为普通 JSON 可序列化类型），不包含任何密钥或聊天内容。
    """
    exe: Path | None = None
    if exe_path is not None:
        exe = Path(exe_path)
    else:
        for cand in WORKBENCH_EXE_CANDIDATES:
            p = Path(cand)
            if p.is_file():
                exe = p
                break
    installed = bool(exe and exe.is_file())
    vdir: Path | None = None
    if version_dir is not None:
        vdir = Path(version_dir)
    elif exe is not None:
        if exe.parent.name[:1].isdigit():
            vdir = exe.parent
        else:
            vdir = _pick_version_dir(exe.parent, None)
    else:
        vdir = _pick_version_dir(PINDUODUO_INSTALL_ROOT)

    running = _detect_running(process_probe) if process_check else None

    udir = Path(user_data_dir) if user_data_dir is not None else WORKBENCH_USER_DATA_DIR
    wdir = Path(wbchat_data_dir) if wbchat_data_dir is not None else WORKBENCH_WBCHAT_DATA_DIR
    user_data_exists = udir.is_dir()
    wbchat_exists = wdir.is_dir()

    dbs: list[dict[str, Any]] = []
    db_dirs: list[str] = []
    if wbchat_exists:
        # 目录结构：WBChat/Data/<hash>/{message.db,session.db,search.db}
        try:
            for sub in sorted(wdir.iterdir()):
                if not sub.is_dir():
                    continue
                found_here = False
                for name in WBCHAT_DB_NAMES:
                    p = sub / name
                    if p.exists():
                        st = _db_state(p)
                        st["dir"] = str(sub)
                        dbs.append(st)
                        found_here = True
                if found_here:
                    db_dirs.append(str(sub))
        except OSError:
            pass

    any_exists = any(d["exists"] for d in dbs)
    any_encrypted = any(d.get("encrypted") is True for d in dbs)
    any_plain = any(d.get("is_sqlite") is True for d in dbs)
    if not any_exists:
        chat_db_state = "missing"
    elif any_encrypted and not any_plain:
        chat_db_state = "encrypted"
    elif any_encrypted and any_plain:
        chat_db_state = "mixed"
    else:
        chat_db_state = "sqlite_plain"
    chat_db_encrypted: bool | None = (
        True if any_encrypted else (False if any_exists else None)
    )
    sqlcipher_present = False
    for cand_dir in (wdir.parent, vdir):
        if cand_dir and cand_dir.is_dir():
            try:
                if any(cand_dir.glob("sqlcipher*.dll")):
                    sqlcipher_present = True
                    break
            except OSError:
                pass

    extraction_paths = {
        "pddbot_chat_message": True,      # 从 pddbot 已落库 chat_message 导出快照
        "workbench_export_file": True,    # 工作台/人工导出的 JSON/JSONL/TXT/CSV
        "clipboard_text": True,           # 剪贴板/文本粘贴
        "chat_list_capture_json": True,   # chat/list 抓包 JSON
    }

    api_clues: dict[str, Any] | None = None
    if scan_api:
        api_clues = discover_api_clues(version_dir=vdir, extra_paths=extra_scan_paths)

    return {
        "installed": installed,
        "install_path": str(exe) if exe else "",
        "version_dir": str(vdir) if vdir else "",
        "running": running,
        "user_data_dir": str(udir),
        "user_data_exists": user_data_exists,
        "wbchat_data_dir": str(wdir),
        "wbchat_data_exists": wbchat_exists,
        "wbchat_db_dirs": db_dirs,
        "wbchat_databases": dbs,
        "chat_db_exists": any_exists,
        "chat_db_encrypted": chat_db_encrypted,
        "chat_db_state": chat_db_state,
        "sqlcipher_present": sqlcipher_present,
        "wbchat_direct_read_supported": False,  # 加密库，不尝试解密
        "extraction_paths_available": extraction_paths,
        "fallback_hint": FALLBACK_HINT,
        "embedded_chat_page_url": EMBEDDED_CHAT_PAGE_URL,
        "api_clues": api_clues,
        "known_endpoints": [dict(e) for e in KNOWN_API_ENDPOINTS],
        "api_clues_disclaimer": API_CLUE_DISCLAIMER,
        "read_only": True,
    }


__all__ = [
    "API_CLUE_DISCLAIMER",
    "EMBEDDED_CHAT_PAGE_URL",
    "ENDPOINT_RE",
    "FALLBACK_HINT",
    "KNOWN_API_ENDPOINTS",
    "KNOWN_API_PATHS",
    "WORKBENCH_USER_DATA_DIR",
    "WORKBENCH_WBCHAT_DATA_DIR",
    "default_scan_paths",
    "discover_api_clues",
    "discover_api_clues_from_text",
    "probe_workbench",
]
