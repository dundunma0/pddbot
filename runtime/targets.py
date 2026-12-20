"""双端 target 抽象：拼多多网页版（web）+ PddWorkbench 客户端（client_cdp / client_import）。

用途（供 task-9 工作流 / bot 接入与 task-10 GUI 只读展示）：
    - ``probe_targets()``           只读探测双端能力，永不崩溃、不杀进程、不改工作台。
    - ``decide_target_mode()``      纯决策：模式解析 + 回退/拒绝规则 + decision trace。
    - ``open_target()``             异步工厂：按模式返回 ``TargetHandle``（含 page/session）。
    - ``open_browser_session()``    仅网页版：返回已 start 的 ``BrowserSession``（兼容旧行为）。

模式语义：
    - ``web``            保持旧行为：Playwright 启动浏览器（优先本机 Chrome，失败降级 chromium）
                         打开 mms 聊天页，沿用 storage_state 登录态逻辑。
    - ``client_cdp``     用 Playwright ``connect_over_cdp`` 附着**已运行且已开启调试端口**的
                         客户端/Chromium；仅当 targets 中存在 ``mms.pinduoduo.com`` 的
                         chat-merchant / xiaoerweb 页面时才附着，绝不误连其它浏览器页面，
                         也不主动导航/刷新（避免打断已登录工作台）。
                         **显式 client_cdp 不可用时不静默回退 web**，抛明确 ``TargetUnavailable``。
    - ``client_import``  仅导入知识/聊天归档的安全模式：不建立页面、不可发送，返回明确
                         capability；绝不伪造可发送 page。
    - ``auto``           优先 client_cdp（仅当已配置的调试端点可达且存在 mms 聊天/xiaoer 页面），
                         否则回退 web，决策过程写入 ``decision.trace``。

真实限制（已实机核验，见 tests/runtime/report.md）：
    - 当前 PddWorkbench 3.7.7.10 默认不监听 CDP 调试端口、无 DevToolsActivePort；
      未验证工作台支持以参数开启调试端口，因此 ``probe_targets()`` 实测
      ``client.cdp_reachable=False``，client_cdp 当前仅对「已开启调试端口的 Chromium」
      在机制上可用（已用系统 Chrome + 临时 profile 实测 connect_over_cdp 附着/断开）。
    - 断开 CDP（``CdpAttachedSession.stop()``）只断开 Playwright 连接（关闭 WebSocket 传输），
      不调用 ``context.close()``、不发送浏览器关闭指令，不关闭用户客户端。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from loguru import logger
from playwright.async_api import async_playwright

from core import settings
from runtime.browser import BrowserSession
from runtime.endpoints import (
    EndpointConfigError,
    normalize_cdp_endpoint,
    sanitize_url,
    target_page_kind,
)
from runtime.workbench_bridge import detect_workbench, WORKBENCH_CDP_NOTE

VALID_MODES: tuple[str, ...] = ("auto", "web", "client_cdp", "client_import")
PROBE_MAX_PAGES = 64

# 与 runtime.browser 内保持一致的系统 Chrome 探测路径（只读 exists）
_WIN_CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
)
_MAC_CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


# ---------- 异常（全部带可读中文信息）----------
class TargetError(RuntimeError):
    """target 层错误基类。"""


class TargetConfigError(TargetError, ValueError):
    """模式 / URL / CDP 端点等配置非法。"""


class TargetUnavailable(TargetError):
    """目标不可用（无法打开 / 附着 / 无符合页面 / 能力不允许）。"""


class CdpEndpointInvalidError(TargetConfigError):
    """CDP endpoint 格式非法。"""


class CdpUnreachableError(TargetUnavailable):
    """配置的 CDP 端点不可达。"""


class CdpTargetNotFoundError(TargetUnavailable):
    """CDP 可达但未发现 mms.pinduoduo.com 聊天/xiaoer 页面。"""


# ---------- 能力 / 决策数据结构 ----------
@dataclass
class TargetDecision:
    requested_mode: str
    resolved_mode: str
    fallback_used: bool
    reason: str
    trace: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_mode": self.requested_mode,
            "resolved_mode": self.resolved_mode,
            "fallback_used": self.fallback_used,
            "reason": self.reason,
            "trace": list(self.trace),
        }


@dataclass
class TargetHandle:
    """``open_target`` 的返回句柄。

    - ``session``：web → ``BrowserSession``；client_cdp → ``CdpAttachedSession``；
      client_import → ``None``。
    - ``page`` 仅在可发送/可观察模式下非 None；client_import 的 ``page`` 恒为 None。
    """

    mode: str
    requested_mode: str
    session: Any | None
    capabilities: dict[str, Any]
    decision: TargetDecision

    @property
    def page(self) -> Any | None:
        return getattr(self.session, "page", None) if self.session is not None else None

    @property
    def context(self) -> Any | None:
        return getattr(self.session, "context", None) if self.session is not None else None

    @property
    def browser(self) -> Any | None:
        return getattr(self.session, "browser", None) if self.session is not None else None

    def require_send(self) -> None:
        """断言当前 target 具备发送能力；否则抛 ``TargetUnavailable``。"""
        if not self.capabilities.get("can_send"):
            raise TargetUnavailable(
                f"当前 target 模式 {self.mode!r} 不具备自动发送能力"
                f"（can_send=False）: {self.decision.reason}"
            )

    async def stop(self) -> None:
        if self.session is not None:
            try:
                await self.session.stop()
            except Exception as e:  # pragma: no cover - 清理路径
                logger.warning("[targets] 停止 session 异常: {}", e)

    async def __aenter__(self) -> "TargetHandle":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.stop()

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "requested_mode": self.requested_mode,
            "capabilities": dict(self.capabilities),
            "decision": self.decision.to_dict(),
            "session_type": type(self.session).__name__ if self.session is not None else None,
            "page_url": sanitize_url(getattr(self.page, "url", "") or "") if self.page is not None else "",
        }


# ---------- 基础工具 ----------
def normalize_mode(mode: str | None = None) -> str:
    """解析并校验模式；None/空 → settings.target_mode()。非法值抛 TargetConfigError。"""
    if mode is None or str(mode).strip() == "":
        try:
            return settings.target_mode()
        except ValueError as e:
            raise TargetConfigError(str(e)) from e
    m = str(mode).strip().lower()
    if m not in VALID_MODES:
        raise TargetConfigError(
            f"未知 target 模式: {mode!r}；允许值: {', '.join(VALID_MODES)}"
        )
    return m


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _get_json(url: str, timeout: float) -> Any:
    """只读 GET JSON；显式绕过环境代理（调试端口在本地/内网）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "pddbot-target-probe/1.0",
        },
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        data = resp.read(2 * 1024 * 1024)
    return json.loads(data.decode("utf-8", errors="replace"))


def _find_system_chrome() -> str:
    for cand in _WIN_CHROME_PATHS + _MAC_CHROME_PATHS:
        if cand and Path(cand).is_file():
            return cand
    return ""


def _safe_endpoint_label(raw: str) -> str:
    """错误信息里展示端点时去掉潜在 userinfo/query。"""
    if not raw:
        return "(空)"
    try:
        if "@" in raw:
            return "(已配置，含敏感部分已隐藏)"
        return raw.strip()[:120]
    except Exception:
        return "(配置值)"


# ---------- CDP 只读探测 ----------
def probe_client_cdp(endpoint: str, *, timeout: float = 1.0) -> dict[str, Any]:
    """只读探测某个 CDP 端点：/json/version 与 /json/list。

    返回 JSON 可序列化 dict；任何异常都转为 ``error`` 字段，绝不抛出。
    """
    out: dict[str, Any] = {
        "endpoint_raw": _safe_endpoint_label(endpoint),
        "cdp_endpoint": "",
        "reachable": False,
        "error": "",
        "version": {},
        "pages_count": 0,
        "matched_count": 0,
        "target_found": False,
        "target_kind": None,
        "target_url": "",
        "matching_targets": [],
    }
    try:
        norm = normalize_cdp_endpoint(endpoint, field="app.workbench_cdp_endpoint")
    except EndpointConfigError as e:
        out["error"] = f"CDP 端点配置无效: {e}"
        return out
    except Exception as e:  # pragma: no cover
        out["error"] = f"CDP 端点配置无效: {type(e).__name__}: {e}"
        return out
    out["cdp_endpoint"] = norm
    base = norm.rstrip("/")
    try:
        ver = _get_json(f"{base}/json/version", timeout)
        if isinstance(ver, dict):
            out["version"] = {
                "Browser": str(ver.get("Browser") or ""),
                "Protocol-Version": str(ver.get("Protocol-Version") or ""),
            }
            out["reachable"] = True
    except Exception as e:
        reason = f"{type(e).__name__}: {e}"
        # 连接拒绝等异常文本已足够定位；不包含 token
        out["error"] = f"CDP 端点不可达: {norm} ({reason})"
        return out

    try:
        targets = _get_json(f"{base}/json/list", timeout)
    except Exception as e:
        out["error"] = f"CDP 端点可达但 /json/list 失败: {type(e).__name__}: {e}"
        return out
    if not isinstance(targets, list):
        out["error"] = "CDP /json/list 返回格式异常（非数组）"
        return out

    pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
    out["pages_count"] = len(pages)
    matches: list[dict[str, str]] = []
    for t in pages:
        kind = target_page_kind(str(t.get("url") or ""))
        if kind:
            matches.append({"kind": kind, "url": sanitize_url(str(t.get("url") or ""))})
        if len(pages) >= PROBE_MAX_PAGES and len(matches) >= PROBE_MAX_PAGES:
            break
    out["matched_count"] = len(matches)
    out["matching_targets"] = matches
    if matches:
        # 优先 chat-merchant 页，其次 xiaoerweb
        preferred = next((m for m in matches if m["kind"] == "chat-merchant"), matches[0])
        out["target_found"] = True
        out["target_kind"] = preferred["kind"]
        out["target_url"] = preferred["url"]
    return out


# ---------- 只读双端探测 ----------
def _web_probe() -> dict[str, Any]:
    channel = (settings.get("browser.channel") or "chromium").strip()
    try:
        chat_url = settings.chat_url()
    except Exception:
        chat_url = ""
    chrome_exe = _find_system_chrome()
    caps = {
        "can_observe_chat": True,
        "can_send": True,
        "can_import": True,
        "needs_login": True,
    }
    return {
        "mode": "web",
        "installed": bool(chrome_exe) or channel.lower() == "chromium",
        "running": None,
        "channel": channel,
        "browser_executable": chrome_exe,
        "chat_url": chat_url,
        "available": True,
        "capabilities": caps,
        "fallback_hint": (
            "web 模式由 Playwright 启动浏览器打开聊天页（优先本机 Chrome，失败自动降级 "
            "Playwright Chromium）；首次需扫码登录并保存 storage_state。"
        ),
    }


def _client_probe(
    *,
    timeout: float,
    endpoint: str | None,
    exe_path: str | None,
    user_data_dir: str | None,
    process_check: bool,
) -> dict[str, Any]:
    # 配置解析（任何一步失败都不抛出）
    raw_endpoint = ""
    configured = False
    config_error = ""
    try:
        raw_setting = settings.get("app.workbench_cdp_endpoint", "") or ""
        raw_endpoint = (endpoint if endpoint is not None else raw_setting).strip()
        configured = bool(raw_endpoint)
    except Exception as e:  # pragma: no cover
        config_error = f"读取 app.workbench_cdp_endpoint 失败: {e}"
    effective_endpoint = raw_endpoint or settings.DEFAULT_WORKBENCH_CDP_ENDPOINT

    wb_exe = exe_path
    if wb_exe is None:
        try:
            wb_exe = settings.workbench_path() or None
        except Exception:
            wb_exe = None
    wb_udir = user_data_dir
    if wb_udir is None:
        try:
            wb_udir = settings.workbench_user_data_dir() or None
        except Exception:
            wb_udir = None

    wb = detect_workbench(exe_path=wb_exe, user_data_dir=wb_udir, process_check=process_check)
    if config_error:
        cdp = {
            "endpoint_raw": _safe_endpoint_label(raw_endpoint),
            "cdp_endpoint": "",
            "reachable": False,
            "error": config_error,
            "version": {},
            "pages_count": 0,
            "matched_count": 0,
            "target_found": False,
            "target_kind": None,
            "target_url": "",
            "matching_targets": [],
        }
    else:
        cdp = probe_client_cdp(effective_endpoint, timeout=timeout)

    found = bool(cdp.get("reachable") and cdp.get("target_found"))
    caps = {
        "can_observe_chat": found,
        "can_send": found,
        "can_import": True,
        "needs_cdp": True,
    }
    import_caps = {
        "can_observe_chat": False,
        "can_send": False,
        "can_import": True,
        "needs_cdp": False,
    }
    hint_parts = [WORKBENCH_CDP_NOTE]
    dev_port = wb.get("devtools_active_port")
    if (
        isinstance(dev_port, int)
        and cdp.get("cdp_endpoint")
        and f":{dev_port}" not in str(cdp.get("cdp_endpoint"))
    ):
        hint_parts.append(
            f"只读检测到 {wb.get('user_data_dir')}/DevToolsActivePort 端口 {dev_port}，"
            f"如确认属于本客户端，可将 app.workbench_cdp_endpoint 设为 http://127.0.0.1:{dev_port}。"
        )
    if cdp.get("error"):
        hint_parts.append(f"当前 CDP 探测结果: {cdp['error']}")
    elif cdp.get("reachable") and not found:
        hint_parts.append(
            "当前 CDP 端点可达但未发现 mms.pinduoduo.com 聊天/xiaoer 页面（不会附着其它页面）。"
        )

    supported_modes = ["client_import"] + (["client_cdp"] if found else [])
    return {
        "mode": "client_cdp",
        "installed": bool(wb.get("installed")),
        "install_path": wb.get("install_path", ""),
        "version_dir": wb.get("version_dir", ""),
        "running": wb.get("running"),
        "user_data_dir": wb.get("user_data_dir", ""),
        "user_data_exists": wb.get("user_data_exists", False),
        "devtools_active_port": wb.get("devtools_active_port"),
        "cdp_endpoint_configured": configured,
        "cdp_endpoint": cdp.get("cdp_endpoint", ""),
        "cdp_endpoint_raw": cdp.get("endpoint_raw", ""),
        "cdp_reachable": bool(cdp.get("reachable")),
        "cdp_target_found": found,
        "cdp_target_kind": cdp.get("target_kind"),
        "cdp_target_url": cdp.get("target_url", ""),
        "cdp_matching_targets": cdp.get("matching_targets", []),
        "cdp_pages_count": cdp.get("pages_count", 0),
        "cdp_error": cdp.get("error", ""),
        "cdp_version": cdp.get("version", {}),
        "capabilities": caps,
        "import_capabilities": import_caps,
        "supported_modes": supported_modes,
        "fallback_hint": " ".join(hint_parts),
        "notes": wb.get("notes", WORKBENCH_CDP_NOTE),
        "read_only": True,
        "workbench_import_note": (
            "client_import 仅用于导入已授权的聊天/知识归档（文件/剪贴板/抓包 JSON），"
            "不附着页面、不自动发送；WBChat 加密库不读取、不解密。"
        ),
    }


def probe_targets(
    *,
    timeout: float = 1.0,
    requested_mode: str | None = None,
    client_endpoint: str | None = None,
    exe_path: str | None = None,
    user_data_dir: str | None = None,
    process_check: bool = True,
) -> dict[str, Any]:
    """只读探测 web / client 双端能力；任何异常都转为字段，不向外抛。

    返回 JSON 可序列化 dict，主要字段：
        web / client / capabilities / decision / current_capabilities /
        resolved_mode / fallback_hint / checked_at。
    """
    checked_at = _now_iso()
    raw_mode = ""
    mode_error = ""
    try:
        raw_mode = (requested_mode if requested_mode is not None else settings.get(
            "app.target_mode", "web"
        )) or "web"
    except Exception as e:  # pragma: no cover
        mode_error = f"读取 app.target_mode 失败: {e}"
    try:
        t = max(0.05, min(10.0, float(timeout)))
    except Exception:
        t = 1.0

    try:
        web = _web_probe()
    except Exception as e:  # pragma: no cover
        web = {
            "mode": "web",
            "installed": False,
            "running": None,
            "available": False,
            "chat_url": "",
            "browser_executable": "",
            "channel": "",
            "capabilities": {
                "can_observe_chat": False,
                "can_send": False,
                "can_import": False,
                "needs_login": True,
            },
            "fallback_hint": f"web 探测异常: {type(e).__name__}: {e}",
        }

    try:
        client = _client_probe(
            timeout=t,
            endpoint=client_endpoint,
            exe_path=exe_path,
            user_data_dir=user_data_dir,
            process_check=process_check,
        )
    except Exception as e:  # pragma: no cover
        client = {
            "mode": "client_cdp",
            "installed": False,
            "install_path": "",
            "version_dir": "",
            "running": None,
            "user_data_dir": "",
            "user_data_exists": False,
            "devtools_active_port": None,
            "cdp_endpoint_configured": False,
            "cdp_endpoint": "",
            "cdp_endpoint_raw": "",
            "cdp_reachable": False,
            "cdp_target_found": False,
            "cdp_target_kind": None,
            "cdp_target_url": "",
            "cdp_matching_targets": [],
            "cdp_pages_count": 0,
            "cdp_error": f"客户端探测异常: {type(e).__name__}: {e}",
            "cdp_version": {},
            "capabilities": {
                "can_observe_chat": False,
                "can_send": False,
                "can_import": True,
                "needs_cdp": True,
            },
            "import_capabilities": {
                "can_observe_chat": False,
                "can_send": False,
                "can_import": True,
                "needs_cdp": False,
            },
            "supported_modes": ["client_import"],
            "fallback_hint": WORKBENCH_CDP_NOTE,
            "notes": WORKBENCH_CDP_NOTE,
            "read_only": True,
            "workbench_import_note": "",
        }

    capabilities = {
        "web": dict(web.get("capabilities") or {}),
        "client_cdp": dict(client.get("capabilities") or {}),
        "client_import": dict(client.get("import_capabilities") or {}),
    }
    result: dict[str, Any] = {
        "checked_at": checked_at,
        "requested_mode": str(raw_mode or "web"),
        "web": web,
        "client": client,
        "capabilities": capabilities,
        "current_capabilities": None,
        "resolved_mode": None,
        "decision": None,
        "fallback_hint": (
            "web: Playwright 启动浏览器打开 mms 聊天页；client_cdp: 仅附着已开启调试端口且"
            "存在 mms.pinduoduo.com 聊天/xiaoer 页面的客户端（不可用时不静默回退 web）；"
            "client_import: 仅导入归档，不发送。"
        ),
        "read_only": True,
    }
    try:
        if mode_error:
            raise TargetConfigError(mode_error)
        dec = decide_target_mode(str(raw_mode or "web"), probe=result)
        result["decision"] = dec.to_dict()
        result["resolved_mode"] = dec.resolved_mode
        result["current_capabilities"] = capabilities.get(dec.resolved_mode)
    except TargetError as e:
        result["decision"] = {
            "ok": False,
            "requested_mode": str(raw_mode or "web"),
            "resolved_mode": None,
            "fallback_used": False,
            "reason": str(e),
            "error_type": type(e).__name__,
            "trace": [f"请求模式 {raw_mode!r} 不可用: {e}"],
        }
    except Exception as e:  # pragma: no cover
        result["decision"] = {
            "ok": False,
            "requested_mode": str(raw_mode or "web"),
            "resolved_mode": None,
            "fallback_used": False,
            "reason": f"{type(e).__name__}: {e}",
            "error_type": type(e).__name__,
            "trace": [],
        }
    return result


# ---------- 纯决策 ----------
def decide_target_mode(
    requested_mode: str | None = None, *, probe: dict[str, Any] | None = None
) -> TargetDecision:
    """根据请求模式与探测结果决定最终模式；不可用且不允许回退时抛对应异常。

    - 显式 ``client_cdp``：不可达 → CdpUnreachableError；无目标页 → CdpTargetNotFoundError；
      绝不静默回退 web。
    - ``auto``：client_cdp 可用则 client_cdp，否则 web（fallback_used=True，trace 记录原因）。
    - ``client_import`` / ``web``：直接返回。
    """
    requested = normalize_mode(requested_mode)
    if probe is None:
        probe = probe_targets(requested_mode=requested)
    client = (probe.get("client") or {}) if isinstance(probe, dict) else {}
    trace: list[str] = [f"请求 target 模式: {requested}"]
    reachable = bool(client.get("cdp_reachable"))
    found = bool(client.get("cdp_target_found"))
    endpoint = str(client.get("cdp_endpoint") or "") or "(未配置)"
    err = str(client.get("cdp_error") or "")

    if requested == "web":
        trace.append("显式 web：Playwright 启动浏览器打开 mms 聊天页（沿用 storage_state）")
        return TargetDecision(
            requested_mode=requested,
            resolved_mode="web",
            fallback_used=False,
            reason="显式 web 模式：不探测/不附着客户端 CDP",
            trace=trace,
        )

    if requested == "client_import":
        trace.append("client_import：仅导入知识/聊天归档，不建立页面、不自动发送")
        return TargetDecision(
            requested_mode=requested,
            resolved_mode="client_import",
            fallback_used=False,
            reason="仅导入归档模式（不可发送）",
            trace=trace,
        )

    if requested == "client_cdp":
        if not reachable:
            detail = f"：{err}" if err else ""
            trace.append(f"client_cdp 端点 {endpoint} 不可达{detail}；显式 client_cdp 不回退 web")
            raise CdpUnreachableError(
                f"client_cdp 不可用：CDP 端点 {endpoint} 不可达{detail}。"
                "显式 client_cdp 不会静默回退 web 模式（避免账号/店铺错乱）。"
            )
        if not found:
            trace.append(
                f"client_cdp 端点 {endpoint} 可达，但未发现 mms.pinduoduo.com 聊天/xiaoer 页面；"
                "不会附着其它页面，也不回退 web"
            )
            raise CdpTargetNotFoundError(
                f"client_cdp 不可用：CDP 端点 {endpoint} 可达，但未发现 "
                "mms.pinduoduo.com 的 chat-merchant / xiaoerweb 页面；"
                "不会误连其它浏览器页面，也不会静默回退 web。"
            )
        kind = client.get("cdp_target_kind") or "chat"
        trace.append(f"client_cdp 附着成功条件满足: 端点 {endpoint} 可达，目标页类型 {kind}")
        return TargetDecision(
            requested_mode=requested,
            resolved_mode="client_cdp",
            fallback_used=False,
            reason=f"显式 client_cdp：端点可达且发现 {kind} 页面",
            trace=trace,
        )

    # ---- auto ----
    if reachable and found:
        kind = client.get("cdp_target_kind") or "chat"
        trace.append(f"auto：端点 {endpoint} 可达且发现 {kind} 页面 → 优先选择 client_cdp")
        return TargetDecision(
            requested_mode="auto",
            resolved_mode="client_cdp",
            fallback_used=False,
            reason=f"auto：客户端 CDP 可用（{kind} 页面），优先 client_cdp",
            trace=trace,
        )
    if not reachable:
        detail = f"（{err}）" if err else ""
        trace.append(f"auto：客户端 CDP 端点 {endpoint} 不可达{detail} → 回退 web")
        reason = f"auto：客户端 CDP 不可达{detail}，回退 web"
    else:
        trace.append(
            f"auto：客户端 CDP 端点 {endpoint} 可达但未发现 mms 聊天/xiaoer 页面 → 回退 web"
        )
        reason = "auto：客户端 CDP 可达但未发现 mms.pinduoduo.com 聊天/xiaoer 页面，回退 web"
    return TargetDecision(
        requested_mode="auto",
        resolved_mode="web",
        fallback_used=True,
        reason=reason,
        trace=trace,
    )


# ---------- CDP 附着会话（connect_over_cdp）----------
class CdpAttachedSession:
    """附着到已开启 CDP 调试端口的客户端/Chromium 的会话封装。

    与 ``BrowserSession`` 公开属性兼容：``page`` / ``context`` / ``browser`` / ``stop()`` /
    异步上下文管理器。差异：
        - 不导航、不保存 storage_state（不把客户端登录态写到磁盘）；
        - ``stop()`` 仅断开 CDP 连接（Playwright 对 connect_over_cdp 的 browser.close()
          只关闭 WebSocket 传输），不关闭用户客户端，不调用 context.close()。
    """

    def __init__(
        self,
        *,
        endpoint: str,
        chat_url: str | None = None,
        timeout_ms: int = 10000,
    ) -> None:
        try:
            self.endpoint = normalize_cdp_endpoint(endpoint, field="app.workbench_cdp_endpoint")
        except EndpointConfigError as e:
            raise CdpEndpointInvalidError(str(e)) from e
        self.chat_url = chat_url or settings.chat_url()
        self.timeout_ms = max(1000, min(120000, int(timeout_ms)))
        self.headless = False
        self.slow_mo_ms = 0
        self.auto_save_interval = 0
        self.storage_state_path = None
        self.is_client_cdp = True
        self.attach_mode = "client_cdp"
        self._pw: Any | None = None
        self.browser: Any | None = None
        self.context: Any | None = None
        self.page: Any | None = None
        self.matched_kind: str | None = None

    async def start(self) -> None:
        logger.info(
            "[targets] client_cdp 附着端点={} timeout={}ms",
            self.endpoint, self.timeout_ms,
        )
        self._pw = await async_playwright().start()
        try:
            self.browser = await self._pw.chromium.connect_over_cdp(
                self.endpoint, timeout=self.timeout_ms
            )
        except Exception as e:
            await self._teardown()
            raise CdpUnreachableError(
                f"client_cdp 附着失败：无法连接 CDP 端点 {self.endpoint}"
                f"（{type(e).__name__}: {str(e).splitlines()[0][:240]}）。"
                "显式 client_cdp 不会静默回退 web。"
            ) from e

        observed: list[str] = []
        match_ctx = None
        match_page = None
        match_kind: str | None = None
        try:
            contexts = list(self.browser.contexts)
            # 第一轮优先 chat-merchant，第二轮 xiaoerweb
            candidates: list[tuple[Any, Any, str]] = []
            for ctx in contexts:
                for pg in list(ctx.pages):
                    url = ""
                    try:
                        url = pg.url or ""
                    except Exception:
                        url = ""
                    sanitized = sanitize_url(url)
                    if sanitized:
                        observed.append(sanitized)
                    kind = target_page_kind(url)
                    if kind:
                        candidates.append((ctx, pg, kind))
            preferred = next((c for c in candidates if c[2] == "chat-merchant"), None)
            if preferred is None and candidates:
                preferred = candidates[0]
            if preferred is not None:
                match_ctx, match_page, match_kind = preferred
        except Exception as e:
            await self._teardown()
            raise CdpTargetNotFoundError(
                f"client_cdp 已连接 {self.endpoint}，但枚举页面失败：{type(e).__name__}: {e}"
            ) from e

        if match_page is None:
            shown = ", ".join(observed[:8]) if observed else "(无页面)"
            await self._teardown()
            raise CdpTargetNotFoundError(
                f"client_cdp 已连接 {self.endpoint}，但未发现 mms.pinduoduo.com 的 "
                f"chat-merchant / xiaoerweb 页面（已见 {len(observed)} 个页面: {shown}）。"
                "不会附着其它浏览器页面，也不会静默回退 web。"
            )
        self.context = match_ctx
        self.page = match_page
        self.matched_kind = match_kind
        logger.info(
            "[targets] client_cdp 已附着目标页 kind={} url={}",
            match_kind, sanitize_url(getattr(match_page, "url", "")),
        )

    async def _teardown(self) -> None:
        # 仅断开连接：对 connect_over_cdp，browser.close() 只关闭 CDP 传输，不关闭用户客户端
        if self.browser is not None:
            try:
                await asyncio.wait_for(self.browser.close(), timeout=5.0)
            except Exception as e:
                logger.debug("[targets] 断开 CDP 连接异常（忽略）: {}", e)
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception as e:
                logger.debug("[targets] playwright.stop 异常（忽略）: {}", e)
        self.browser = None
        self.context = None
        self.page = None
        self._pw = None

    async def save_storage_state(self) -> bool:
        """client_cdp 模式不把客户端登录态落盘，直接返回 False。"""
        logger.info("[targets] client_cdp 模式不保存 storage_state（保持客户端登录态在本机）")
        return False

    async def stop(self) -> None:
        await self._teardown()
        logger.info("[targets] client_cdp 已断开连接（未关闭客户端）")

    async def __aenter__(self) -> "CdpAttachedSession":
        await self.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.stop()


# ---------- 工厂 ----------
async def open_browser_session(**kwargs: Any) -> BrowserSession:
    """仅网页版：创建并 start 一个 ``BrowserSession``（参数与旧构造完全一致）。

    兼容旧行为：返回已启动的 BrowserSession，调用方负责 ``await session.stop()`` 或
    ``async with session``（stop 幂等）。失败时清理已启动资源并原样抛出原异常。
    """
    sess = BrowserSession(**kwargs)
    try:
        await sess.start()
    except BaseException:
        try:
            await sess.stop()
        except Exception:
            pass
        raise
    return sess


async def open_target(
    mode: str | None = None,
    *,
    headless: bool = False,
    force_relogin: bool = False,
    on_login_required: Any = None,
    on_login_completed: Any = None,
    require_send: bool = False,
    probe: dict[str, Any] | None = None,
    probe_timeout: float = 1.0,
    cdp_timeout_ms: int | None = None,
) -> TargetHandle:
    """双端统一入口：按 target 模式打开 web / client_cdp，或返回 client_import 能力句柄。

    参数：
        mode: None → settings.target_mode()；auto/web/client_cdp/client_import。
        require_send: True 时 client_import（can_send=False）直接抛 TargetUnavailable。
        probe: 可传入已获取的 probe_targets() 结果（GUI/工作流复用，避免重复探测）。
        cdp_timeout_ms: 覆盖 client_cdp 的 connect_over_cdp 超时（默认取 settings）。

    返回：
        TargetHandle（await 得到）；可 ``async with handle:`` 自动 stop。
        - web：handle.session 是已 start 的 BrowserSession，handle.page 可用。
        - client_cdp：handle.session 是已附着的 CdpAttachedSession。
        - client_import：handle.session 为 None，handle.page 为 None，
          capabilities.can_send=False / can_import=True。

    异常：
        TargetConfigError / CdpEndpointInvalidError（配置非法）
        CdpUnreachableError / CdpTargetNotFoundError / TargetUnavailable（不可用）
        显式 client_cdp 失败时绝不回退 web。
    """
    requested = normalize_mode(mode)

    if requested in ("web", "client_import"):
        eff_probe: dict[str, Any] = {"client": {}}
    else:
        if probe is None:
            eff_probe = probe_targets(timeout=probe_timeout, requested_mode=requested)
        else:
            eff_probe = probe

    decision = decide_target_mode(requested, probe=eff_probe)
    resolved = decision.resolved_mode

    caps_all = dict(eff_probe.get("capabilities") or {})
    caps = dict(caps_all.get(resolved) or {})

    if resolved == "client_import":
        if "can_import" not in caps:
            caps = {
                "can_observe_chat": False,
                "can_send": False,
                "can_import": True,
                "needs_cdp": False,
            }
        if require_send:
            raise TargetUnavailable(
                "client_import 为仅导入归档的安全模式：不建立页面、不自动发送；"
                "如需发送请选择 web 或 client_cdp。"
            )
        return TargetHandle(
            mode="client_import",
            requested_mode=requested,
            session=None,
            capabilities=caps,
            decision=decision,
        )

    if resolved == "web":
        if not caps:
            caps = {
                "can_observe_chat": True,
                "can_send": True,
                "can_import": True,
                "needs_login": True,
            }
        try:
            logger.info("[targets] 打开 web 目标（Playwright 启动浏览器）")
            session: Any = await open_browser_session(
                headless=headless,
                force_relogin=force_relogin,
                on_login_required=on_login_required,
                on_login_completed=on_login_completed,
            )
        except TargetError:
            raise
        except Exception as e:
            raise TargetUnavailable(
                f"web 目标启动失败: {type(e).__name__}: {e}"
            ) from e
        return TargetHandle(
            mode="web",
            requested_mode=requested,
            session=session,
            capabilities=caps,
            decision=decision,
        )

    # resolved == client_cdp
    client = eff_probe.get("client") or {}
    endpoint = str(client.get("cdp_endpoint") or "")
    if not endpoint:
        endpoint = settings.workbench_cdp_endpoint()
    timeout_ms = cdp_timeout_ms if cdp_timeout_ms is not None else settings.workbench_cdp_timeout_ms()
    if not caps:
        caps = {
            "can_observe_chat": True,
            "can_send": True,
            "can_import": True,
            "needs_cdp": True,
        }
    sess = CdpAttachedSession(endpoint=endpoint, timeout_ms=int(timeout_ms))
    try:
        await sess.start()
    except TargetError:
        raise
    except Exception as e:
        await sess.stop()
        raise TargetUnavailable(
            f"client_cdp 附着失败: {type(e).__name__}: {e}"
        ) from e
    return TargetHandle(
        mode="client_cdp",
        requested_mode=requested,
        session=sess,
        capabilities=caps,
        decision=decision,
    )


__all__ = [
    "CdpAttachedSession",
    "CdpEndpointInvalidError",
    "CdpTargetNotFoundError",
    "CdpUnreachableError",
    "TargetConfigError",
    "TargetDecision",
    "TargetError",
    "TargetHandle",
    "TargetUnavailable",
    "VALID_MODES",
    "decide_target_mode",
    "normalize_mode",
    "open_browser_session",
    "open_target",
    "probe_client_cdp",
    "probe_targets",
]
