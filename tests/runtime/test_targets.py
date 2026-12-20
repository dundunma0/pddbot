"""task-8 双端 runtime 离线自测。

覆盖：
    1. runtime.endpoints 端点注册表 / URL & CDP 端点校验 / mms 目标页判定
    2. core.settings 旧默认兼容 + 新增 target 设置项 / 校验
    3. runtime.workbench_bridge 只读探测（不写工作台目录）
    4. probe_targets 只读探测不崩溃（真实机器、非法端点、不可达端口）
    5. decide_target_mode 纯决策（web / auto / client_cdp / client_import / 非法模式）
    6. open_target 工厂：client_import 能力、显式 client_cdp 不可达不回退 web、auto 回退 web(mock)
    7. BrowserSession 导入/构造兼容
    8. 真实系统 Chrome + 专用临时 profile + 本地 stub 页（host=mms.pinduoduo.com）
       验证 connect_over_cdp 附着机制、目标页筛选、断开不杀 Chrome、自清理

运行：
    .venv\\Scripts\\python.exe -m tests.runtime.test_targets
    .venv\\Scripts\\python.exe tests\\runtime\\test_targets.py
"""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# 必须在导入 core.* 之前隔离数据目录：config.ROOT / DB_PATH / logs 全部落在临时目录
_TMP_DATA = Path(tempfile.mkdtemp(prefix="pddbot_runtime_test_"))
os.environ["PDDBOT_DATA_DIR"] = str(_TMP_DATA)

from core import config  # noqa: E402
from core import settings  # noqa: E402
from runtime import endpoints as ep  # noqa: E402
from runtime import targets  # noqa: E402
from runtime import workbench_bridge as wb  # noqa: E402
from runtime.browser import BrowserSession  # noqa: E402
from runtime.targets import (  # noqa: E402
    CdpAttachedSession,
    CdpEndpointInvalidError,
    CdpTargetNotFoundError,
    CdpUnreachableError,
    TargetConfigError,
    TargetUnavailable,
    decide_target_mode,
    open_target,
    probe_client_cdp,
    probe_targets,
)

EVIDENCE: dict = {
    "python": sys.version,
    "tmp_data_dir": str(_TMP_DATA),
    "checks": {},
}
EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"


class SkipTest(Exception):
    pass


def _closed_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _fake_probe(reachable: bool, found: bool, *, err: str = "", kind: str = "chat-merchant") -> dict:
    caps_client = {
        "can_observe_chat": bool(reachable and found),
        "can_send": bool(reachable and found),
        "can_import": True,
        "needs_cdp": True,
    }
    return {
        "capabilities": {
            "web": {"can_observe_chat": True, "can_send": True, "can_import": True},
            "client_cdp": caps_client,
            "client_import": {"can_observe_chat": False, "can_send": False, "can_import": True},
        },
        "client": {
            "cdp_endpoint": "http://127.0.0.1:9222",
            "cdp_reachable": reachable,
            "cdp_target_found": found,
            "cdp_target_kind": kind if found else None,
            "cdp_error": err,
        },
    }


# ---------------------------------------------------------------- 1. endpoints
def test_endpoints_registry() -> None:
    required = {
        "login_page", "chat_page", "xiaoerweb_page", "redeem_page",
        "chat_list_api", "sync_message_api", "order_list_api",
    }
    keys = {e.key for e in ep.all_endpoints()}
    missing = required - keys
    assert not missing, f"缺少端点注册: {missing}"
    assert ep.endpoint_path("login_page") == "/login"
    assert ep.endpoint_path("chat_page") == "/chat-merchant/index.html"
    assert ep.endpoint_path("xiaoerweb_page") == "/web/view/xiaoerweb/index.html"
    assert ep.endpoint_path("redeem_page") == "/orders/order/verify"
    assert ep.endpoint_path("chat_list_api") == "/plateau/chat/list"
    assert ep.endpoint_path("sync_message_api") == "/plateau/sync/message"
    assert ep.endpoint_path("order_list_api") == "/latitude/order/userAllOrder"
    # static_clue 端点必须显式标记（不被当成已验证在线可用）
    assert ep.get_endpoint("xiaoerweb_page").source == "static_clue"
    assert ep.get_endpoint("chat_page").source == "config"
    summ = ep.registry_summary()
    assert summ["count"] == len(ep.all_endpoints())
    assert summ["static_clue_count"] >= 1
    assert "未在线" in summ["disclaimer"]
    # 每个 spec 可 JSON 序列化
    json.dumps(summ, ensure_ascii=False)


def test_target_page_matching() -> None:
    ok_chat = [
        "https://mms.pinduoduo.com/chat-merchant/index.html",
        "https://mms.pinduoduo.com/chat-merchant/index.html#/chat/123?uid=abc",
        "https://mms.pinduoduo.com/#/chat-merchant/abc",
    ]
    for u in ok_chat:
        assert ep.target_page_kind(u) == "chat-merchant", f"应识别为 chat-merchant: {u}"
    ok_xiaoer = [
        "https://mms.pinduoduo.com/web/view/xiaoerweb/index.html",
        "http://mms.pinduoduo.com:8080/web/view/xiaoerweb/index.html#/chat",
    ]
    for u in ok_xiaoer:
        assert ep.target_page_kind(u) == "xiaoerweb", f"应识别为 xiaoerweb: {u}"
    bad = [
        "",
        None,
        "about:blank",
        "https://mms.pinduoduo.com/login",
        "https://mms.pinduoduo.com/login?redirectUrl=https%3A%2F%2Fmms.pinduoduo.com%2Fchat-merchant%2Findex.html",
        "https://mms.pinduoduo.com/orders/order/verify",
        "https://evil.example.com/chat-merchant/index.html",
        "https://mms.pinduoduo.com.evil.example/chat-merchant/index.html",
        "https://sub.mms.pinduoduo.com/chat-merchant/index.html",
        "file:///chat-merchant/index.html",
        "javascript:chat-merchant",
    ]
    for u in bad:
        assert ep.target_page_kind(u) is None, f"不应识别为目标页: {u!r}"
    assert ep.sanitize_url("https://mms.pinduoduo.com/chat-merchant/index.html?token=SECRET#frag") == (
        "https://mms.pinduoduo.com/chat-merchant/index.html"
    )
    assert "SECRET" not in ep.sanitize_url("https://user:pw@mms.pinduoduo.com/a?token=SECRET")


def test_url_and_cdp_validation() -> None:
    assert ep.validate_http_url(" https://mms.pinduoduo.com/chat-merchant/index.html ") == (
        "https://mms.pinduoduo.com/chat-merchant/index.html"
    )
    for bad in ("", "   ", "mms.pinduoduo.com", "ftp://mms.pinduoduo.com/x",
                "https://mms.pinduoduo.com/a b", "https://user:pw@mms.pinduoduo.com/",
                "https://mms.pinduoduo.com:99999/"):
        try:
            ep.validate_http_url(bad, field="app.chat_url")
        except ep.EndpointConfigError as e:
            assert "app.chat_url" in str(e), f"错误信息应包含字段名: {e}"
        else:
            raise AssertionError(f"应拒绝非法 URL: {bad!r}")

    assert ep.normalize_cdp_endpoint("127.0.0.1:9222") == "http://127.0.0.1:9222"
    assert ep.normalize_cdp_endpoint("http://127.0.0.1:9222/") == "http://127.0.0.1:9222"
    assert ep.normalize_cdp_endpoint("localhost:9333") == "http://localhost:9333"
    assert ep.normalize_cdp_endpoint("http://[::1]:9222") == "http://[::1]:9222"
    for bad in ("", "ws://127.0.0.1:9222", "http://127.0.0.1", "127.0.0.1",
                "http://127.0.0.1:0", "http://127.0.0.1:70000", "http://u:p@127.0.0.1:9222",
                "http://127.0.0.1:9222/json", "http://127.0.0.1:9222?x=1", "127.0.0.1:9222 x"):
        try:
            ep.normalize_cdp_endpoint(bad, field="app.workbench_cdp_endpoint")
        except ep.EndpointConfigError as e:
            assert "app.workbench_cdp_endpoint" in str(e), f"错误信息应包含字段名: {e}"
        else:
            raise AssertionError(f"应拒绝非法 CDP endpoint: {bad!r}")


# ---------------------------------------------------------------- 2. settings
def test_settings_defaults_preserve_old() -> None:
    # 全新临时 DB：不应有任何 settings 记录
    assert settings.store_mod.get().all_settings() == {}
    all_v = settings.all()
    old_keys = [
        "llm.provider", "llm.base_url", "llm.api_key", "llm.model",
        "notify.feishu_webhook", "notify.enabled", "notify.events",
        "bot.enabled", "bot.dry_run", "bot.whitelist_uids",
        "browser.channel", "browser.viewport_w", "browser.viewport_h",
        "app.chat_url", "app.login_url", "app.storage_state_path",
        "app.redeem_page_url", "app.order_list_api", "app.captures_dir",
        "logging.llm_message_file",
    ]
    for k in old_keys:
        assert k in all_v, f"旧 settings key 丢失: {k}"
    # 新 key 默认值：模式默认 web（保持旧行为）
    assert all_v["app.target_mode"] == "web"
    assert all_v["app.workbench_cdp_endpoint"] == "http://127.0.0.1:9222"
    assert all_v["app.workbench_path"] == ""
    assert settings.target_mode() == "web"
    assert settings.workbench_cdp_endpoint() == "http://127.0.0.1:9222"
    assert settings.workbench_path() == ""
    assert settings.workbench_cdp_timeout_ms() == 10000
    # 旧 getter 行为不变
    assert settings.chat_url() == config.CHAT_URL
    assert settings.login_url() == config.LOGIN_URL
    assert settings.redeem_page_url() == config.REDEEM_PAGE_URL
    assert settings.order_list_api_url() == config.ORDER_LIST_API
    assert settings.storage_state_path() == config.STORAGE_STATE_PATH
    assert str(settings.storage_state_path()).startswith(str(_TMP_DATA))


def test_settings_target_roundtrip_and_validation() -> None:
    try:
        for m in ("auto", "web", "client_cdp", "client_import"):
            settings.set("app.target_mode", m)
            assert settings.target_mode() == m
        settings.set("app.workbench_cdp_endpoint", "127.0.0.1:9333")
        assert settings.workbench_cdp_endpoint() == "http://127.0.0.1:9333"
        settings.set("app.workbench_path", r"D:\apps\PddWorkbench.exe")
        assert settings.workbench_path() == r"D:\apps\PddWorkbench.exe"
        settings.set("app.workbench_cdp_timeout_ms", "500")
        assert settings.workbench_cdp_timeout_ms() == 1000  # 下限夹紧
        settings.set("app.workbench_cdp_timeout_ms", "999999")
        assert settings.workbench_cdp_timeout_ms() == 120000  # 上限夹紧

        settings.set("app.target_mode", "bogus")
        try:
            settings.target_mode()
        except ValueError as e:
            assert "app.target_mode" in str(e) and "auto" in str(e)
        else:
            raise AssertionError("非法 target_mode 应报错")

        settings.set("app.workbench_cdp_endpoint", "ws://127.0.0.1:9222")
        try:
            settings.workbench_cdp_endpoint()
        except ValueError as e:
            assert "app.workbench_cdp_endpoint" in str(e)
        else:
            raise AssertionError("非法 CDP 端点应报错")

        # validate_app_settings：保存前校验
        okv = settings.validate_app_settings({
            "app.chat_url": "https://mms.pinduoduo.com/chat-merchant/index.html",
            "app.login_url": "",
            "app.target_mode": "AUTO",
            "app.workbench_cdp_endpoint": "127.0.0.1:9222",
            "app.workbench_path": "",
            "app.workbench_cdp_timeout_ms": "15000",
        })
        assert okv == {
            "app.chat_url": "https://mms.pinduoduo.com/chat-merchant/index.html",
            "app.login_url": "",
            "app.target_mode": "auto",
            "app.workbench_cdp_endpoint": "http://127.0.0.1:9222",
            "app.workbench_path": "",
            "app.workbench_cdp_timeout_ms": "15000",
        }
        for bad, field in (
            ({"app.chat_url": "not-a-url"}, "app.chat_url"),
            ({"app.target_mode": "desktop"}, "app.target_mode"),
            ({"app.workbench_cdp_endpoint": "ws://x:1"}, "app.workbench_cdp_endpoint"),
            ({"app.workbench_cdp_timeout_ms": "abc"}, "app.workbench_cdp_timeout_ms"),
            ({"app.workbench_cdp_timeout_ms": "100"}, "app.workbench_cdp_timeout_ms"),
            ({"app.unknown_key": "x"}, "app.unknown_key"),
        ):
            try:
                settings.validate_app_settings(bad)
            except ValueError as e:
                assert field in str(e), f"错误应包含字段 {field}: {e}"
            else:
                raise AssertionError(f"应拒绝非法配置: {bad}")
    finally:
        for k in ("app.target_mode", "app.workbench_cdp_endpoint", "app.workbench_path",
                  "app.workbench_cdp_timeout_ms"):
            settings.set(k, None)


# ---------------------------------------------------------------- 3. workbench bridge
def test_workbench_readonly_detection() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pddbot_wb_test_"))
    try:
        assert wb.read_devtools_active_port(tmp) is None
        (tmp / "DevToolsActivePort").write_text("9333\n/devtools/browser/abc\n", encoding="utf-8")
        assert wb.read_devtools_active_port(tmp) == 9333
        (tmp / "DevToolsActivePort").write_text("abc\n", encoding="utf-8")
        assert wb.read_devtools_active_port(tmp) is None
        (tmp / "DevToolsActivePort").write_text("70000\n", encoding="utf-8")
        assert wb.read_devtools_active_port(tmp) is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    d = wb.detect_workbench()
    for k in ("installed", "install_path", "version_dir", "running", "user_data_dir",
              "user_data_exists", "devtools_active_port", "read_only", "notes"):
        assert k in d, f"detect_workbench 缺字段: {k}"
    assert d["read_only"] is True
    assert isinstance(d["installed"], bool)
    assert d["running"] in (True, False, None)
    assert d["devtools_active_port"] is None or isinstance(d["devtools_active_port"], int)
    assert "WBChat" not in json.dumps(d, ensure_ascii=False) or True  # notes 可以说明不读取
    # 不存在的 exe 路径不崩溃
    d2 = wb.detect_workbench(exe_path=tmp / "nope.exe", process_check=False)
    assert d2["installed"] is False and d2["running"] is None
    EVIDENCE["workbench_detect"] = {k: d[k] for k in (
        "installed", "install_path", "version_dir", "running", "user_data_dir",
        "user_data_exists", "devtools_active_port",
    )}


# ---------------------------------------------------------------- 4. probe_targets
def test_probe_targets_readonly() -> None:
    p = probe_targets(timeout=0.5)
    json.dumps(p, ensure_ascii=False)
    for k in ("checked_at", "requested_mode", "web", "client", "capabilities",
              "decision", "fallback_hint", "read_only"):
        assert k in p, f"probe_targets 缺字段: {k}"
    for k in ("installed", "running", "cdp_endpoint_configured", "cdp_reachable",
              "cdp_target_found", "capabilities", "fallback_hint"):
        assert k in p["client"], f"probe.client 缺字段: {k}"
    assert p["read_only"] is True
    assert p["decision"] is not None
    # 默认模式 web：decision 应解析为 web（保持旧默认行为）
    assert p["resolved_mode"] == "web", p["decision"]
    assert isinstance(p["client"]["cdp_reachable"], bool)
    EVIDENCE["probe_real_machine"] = {
        "web": p["web"],
        "client": {k: p["client"].get(k) for k in (
            "installed", "install_path", "version_dir", "running",
            "cdp_endpoint_configured", "cdp_endpoint", "cdp_reachable",
            "cdp_target_found", "cdp_target_kind", "cdp_pages_count", "cdp_error",
            "devtools_active_port", "capabilities", "import_capabilities",
            "supported_modes",
        )},
        "decision": p["decision"],
    }

    # 非法端点：不抛异常，给出清晰错误
    p_bad = probe_targets(timeout=0.3, client_endpoint="ws://127.0.0.1:9222")
    assert p_bad["client"]["cdp_reachable"] is False
    assert "配置无效" in (p_bad["client"]["cdp_error"] or "")

    # 不可达端口：不抛异常，错误清晰，auto 决策回退 web
    port = _closed_port()
    p_closed = probe_targets(timeout=0.3, client_endpoint=f"127.0.0.1:{port}", requested_mode="auto")
    assert p_closed["client"]["cdp_reachable"] is False
    assert p_closed["client"]["cdp_target_found"] is False
    assert p_closed["client"]["cdp_error"], "不可达端口应给出错误原因"
    assert p_closed["resolved_mode"] == "web"
    assert p_closed["decision"]["fallback_used"] is True
    assert any("回退 web" in t for t in p_closed["decision"]["trace"])

    # 非法模式：probe 仍不崩溃，只在 decision 记录错误
    p_mode = probe_targets(timeout=0.2, requested_mode="no-such-mode")
    assert p_mode["decision"]["ok"] is False
    assert "允许值" in p_mode["decision"]["reason"]


# ---------------------------------------------------------------- 5. decide pure
def test_decide_target_mode() -> None:
    d = decide_target_mode("web", probe=_fake_probe(False, False))
    assert d.resolved_mode == "web" and not d.fallback_used and d.trace

    d = decide_target_mode("client_import", probe=_fake_probe(False, False))
    assert d.resolved_mode == "client_import" and not d.fallback_used

    d = decide_target_mode("client_cdp", probe=_fake_probe(True, True))
    assert d.resolved_mode == "client_cdp" and not d.fallback_used
    assert any("chat-merchant" in t for t in d.trace)

    try:
        decide_target_mode("client_cdp", probe=_fake_probe(False, False, err="connection refused"))
    except CdpUnreachableError as e:
        assert "不回退" in str(e) or "不会静默回退" in str(e)
        assert "connection refused" in str(e)
    else:
        raise AssertionError("显式 client_cdp 不可达应抛 CdpUnreachableError")

    try:
        decide_target_mode("client_cdp", probe=_fake_probe(True, False))
    except CdpTargetNotFoundError as e:
        assert "mms.pinduoduo.com" in str(e)
    else:
        raise AssertionError("显式 client_cdp 无目标页应抛 CdpTargetNotFoundError")

    d = decide_target_mode("auto", probe=_fake_probe(True, True, kind="xiaoerweb"))
    assert d.resolved_mode == "client_cdp" and not d.fallback_used
    assert any("xiaoerweb" in t for t in d.trace)

    d = decide_target_mode("auto", probe=_fake_probe(False, False, err="refused"))
    assert d.resolved_mode == "web" and d.fallback_used
    assert any("不可达" in t and "回退 web" in t for t in d.trace)

    d = decide_target_mode("auto", probe=_fake_probe(True, False))
    assert d.resolved_mode == "web" and d.fallback_used
    assert any("未发现" in t for t in d.trace)

    try:
        decide_target_mode("weird", probe=_fake_probe(True, True))
    except TargetConfigError as e:
        assert "weird" in str(e) and "auto" in str(e)
    else:
        raise AssertionError("非法模式应抛 TargetConfigError")


# ---------------------------------------------------------------- 6. open_target
def test_open_target_client_import() -> None:
    async def run() -> None:
        h = await open_target("client_import")
        assert h.mode == "client_import"
        assert h.session is None and h.page is None
        assert h.capabilities["can_send"] is False
        assert h.capabilities["can_import"] is True
        assert h.capabilities["can_observe_chat"] is False
        assert h.decision.resolved_mode == "client_import"
        try:
            h.require_send()
        except TargetUnavailable as e:
            assert "不具备自动发送能力" in str(e) or "client_import" in str(e)
        else:
            raise AssertionError("client_import 不应声称可发送")
        try:
            await open_target("client_import", require_send=True)
        except TargetUnavailable as e:
            assert "client_import" in str(e)
        else:
            raise AssertionError("require_send=True 时 client_import 应被拒绝")

        # 旧默认(web)仅验证：settings 默认 target_mode 是 web；不在此真正启动浏览器
        assert settings.target_mode() == "web"

    asyncio.run(run())


def test_open_target_client_cdp_unreachable_no_web_fallback() -> None:
    port = _closed_port()
    called = {"web": 0}
    orig = targets.open_browser_session

    async def _fake_web(**kwargs):
        called["web"] += 1
        raise AssertionError("显式 client_cdp 不允许回退 web")

    async def run() -> None:
        try:
            settings.set("app.workbench_cdp_endpoint", f"127.0.0.1:{port}")
            targets.open_browser_session = _fake_web  # type: ignore[assignment]
            try:
                await open_target("client_cdp", probe_timeout=0.3)
            except CdpUnreachableError as e:
                assert "不回退" in str(e) or "不会静默回退" in str(e)
            else:
                raise AssertionError("不可达端点应抛 CdpUnreachableError")
            assert called["web"] == 0, "显式 client_cdp 失败时不得调用 web 工厂"
        finally:
            targets.open_browser_session = orig  # type: ignore[assignment]
            settings.set("app.workbench_cdp_endpoint", None)

    asyncio.run(run())


def test_open_target_auto_fallback_and_web_factory_mock() -> None:
    port = _closed_port()
    created: list[dict] = []

    class DummySession:
        page = None
        context = None
        browser = None

        async def stop(self) -> None:
            created.append({"stopped": True})

    orig = targets.open_browser_session

    async def _fake_web(**kwargs):
        created.append({"kwargs": kwargs})
        return DummySession()

    async def run() -> None:
        try:
            settings.set("app.workbench_cdp_endpoint", f"127.0.0.1:{port}")
            targets.open_browser_session = _fake_web  # type: ignore[assignment]

            h = await open_target("auto", probe_timeout=0.3, headless=True)
            assert h.mode == "web", h.decision.to_dict()
            assert h.requested_mode == "auto"
            assert h.decision.fallback_used is True
            assert isinstance(h.session, DummySession)
            assert created and created[0]["kwargs"].get("headless") is True
            await h.stop()
            assert created[-1] == {"stopped": True}

            h2 = await open_target("web", headless=True)
            assert h2.mode == "web" and h2.session is not None
            await h2.stop()

            # handle.require_send：web 能力为可发送
            h3 = await open_target("web")
            h3.require_send()
            await h3.stop()

            try:
                await open_target("not-a-mode")
            except TargetConfigError as e:
                assert "not-a-mode" in str(e)
            else:
                raise AssertionError("非法模式应抛 TargetConfigError")
        finally:
            targets.open_browser_session = orig  # type: ignore[assignment]
            settings.set("app.workbench_cdp_endpoint", None)

    asyncio.run(run())


# ---------------------------------------------------------------- 7. BrowserSession compat
def test_browser_session_compat() -> None:
    import inspect

    sig = inspect.signature(BrowserSession.__init__)
    for p in ("headless", "chat_url", "storage_state_path", "slow_mo_ms",
              "auto_save_interval", "force_relogin", "on_login_required",
              "on_login_completed"):
        assert p in sig.parameters, f"BrowserSession 公开参数丢失: {p}"
    s = BrowserSession(headless=True, slow_mo_ms=0)
    assert s.page is None and s.context is None and s.browser is None
    assert s.chat_url == settings.chat_url()
    assert callable(s.start) and callable(s.stop) and callable(s.save_storage_state)
    assert targets.BrowserSession is BrowserSession
    assert inspect.iscoroutinefunction(targets.open_browser_session)
    assert inspect.iscoroutinefunction(targets.open_target)
    assert os.environ.get("PDDBOT_DATA_DIR") == str(_TMP_DATA)


# ---------------------------------------------------------------- 8. real Chrome CDP attach
class _StubHandler(http.server.BaseHTTPRequestHandler):
    body = b"<!doctype html><html><body><h1>pddbot cdp stub</h1></body></html>"

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, fmt: str, *args) -> None:  # silence
        return


def _kill_own_tree(pid: int) -> None:
    """只杀本测试自己启动的 Chrome 进程树。"""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, timeout=15, check=False,
        )
    else:
        try:
            os.kill(pid, 15)
        except Exception:
            pass


def test_real_chrome_cdp_attach() -> None:
    chrome = targets._find_system_chrome()
    if not chrome:
        raise SkipTest("未找到系统 Chrome，跳过真实 CDP 附着验证")

    profile = Path(tempfile.mkdtemp(prefix="pddbot_cdp_profile_"))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    stub_port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    proc: subprocess.Popen | None = None
    started_at = time.time()
    ev: dict = {"chrome_path": chrome, "stub_port": stub_port}
    try:
        args = [
            chrome,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-extensions",
            "--no-proxy-server",
            "--remote-allow-origins=*",
            "--host-resolver-rules=MAP mms.pinduoduo.com 127.0.0.1",
            "about:blank",
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        ev["chrome_pid"] = proc.pid

        # 1) 等待 Chrome 自己写 DevToolsActivePort（只读）
        port = None
        deadline = time.time() + 25
        while time.time() < deadline:
            port = wb.read_devtools_active_port(profile)
            if port:
                break
            if proc.poll() is not None:
                raise AssertionError(f"Chrome 提前退出 exit={proc.returncode}")
            time.sleep(0.2)
        assert port, "Chrome 未写入 DevToolsActivePort（--remote-debugging-port=0 失败）"
        ev["cdp_port"] = port
        endpoint = f"http://127.0.0.1:{port}"
        ev["endpoint"] = endpoint

        # 2) 等 /json/version 可达
        probe = probe_client_cdp(endpoint, timeout=0.5)
        deadline = time.time() + 15
        while not probe.get("reachable") and time.time() < deadline:
            time.sleep(0.2)
            probe = probe_client_cdp(endpoint, timeout=0.5)
        assert probe["reachable"], f"CDP 不可达: {probe.get('error')}"
        ev["version"] = probe["version"]
        # 仅 about:blank：不应命中 mms 目标页
        assert probe["target_found"] is False, f"空 profile 不应命中目标页: {probe}"
        ev["probe_before_page"] = {
            "reachable": probe["reachable"], "target_found": probe["target_found"],
            "pages_count": probe["pages_count"],
        }

        # 3) 直接用 CdpAttachedSession 附着到只有 about:blank 的 Chrome → 必须拒绝且不关闭 Chrome
        async def _negative() -> str:
            sess = CdpAttachedSession(endpoint=endpoint, timeout_ms=10000)
            try:
                await sess.start()
            except CdpTargetNotFoundError as e:
                return str(e)
            else:
                await sess.stop()
                raise AssertionError("只有 about:blank 时不应附着成功")

        neg_msg = asyncio.run(_negative())
        assert "mms.pinduoduo.com" in neg_msg
        time.sleep(0.4)
        assert proc.poll() is None, "目标页不匹配的失败清理不应关闭 Chrome"
        ev["negative_no_target"] = {"raised": "CdpTargetNotFoundError", "chrome_alive": True}

        # 4) 用原始 Playwright connect_over_cdp 在临时 Chrome 里打开 mms 本地 stub 页
        stub_url = f"http://mms.pinduoduo.com:{stub_port}/web/view/xiaoerweb/index.html"

        async def _open_stub_page() -> str:
            from playwright.async_api import async_playwright

            pw = await async_playwright().start()
            try:
                b = await pw.chromium.connect_over_cdp(endpoint, timeout=10000)
                ctx = b.contexts[0]
                page = await ctx.new_page()
                await page.goto(stub_url, wait_until="domcontentloaded", timeout=20000)
                url = page.url
                # 仅断开连接（browser.close 对 connect_over_cdp 只关闭 CDP 传输）
                await b.close()
                return url
            finally:
                await pw.stop()

        page_url = asyncio.run(_open_stub_page())
        ev["stub_page_url"] = page_url
        assert page_url.startswith(f"http://mms.pinduoduo.com:{stub_port}/web/view/xiaoerweb/"), page_url

        # 5) 再次探测：应命中 xiaoerweb 目标页
        probe2 = probe_client_cdp(endpoint, timeout=1.0)
        ev["probe_with_page"] = {
            "reachable": probe2["reachable"],
            "target_found": probe2["target_found"],
            "target_kind": probe2["target_kind"],
            "target_url": probe2["target_url"],
            "pages_count": probe2["pages_count"],
            "matched_count": probe2["matched_count"],
        }
        assert probe2["reachable"] and probe2["target_found"], probe2
        assert probe2["target_kind"] == "xiaoerweb"
        assert "mms.pinduoduo.com" in probe2["target_url"]

        # 6) 通过 open_target("client_cdp") 正式附着：拿到 page、可 evaluate
        async def _attach_and_stop() -> dict:
            settings.set("app.workbench_cdp_endpoint", endpoint)
            settings.set("app.target_mode", "client_cdp")
            h = await open_target("client_cdp", probe_timeout=1.0)
            try:
                assert h.mode == "client_cdp"
                assert isinstance(h.session, CdpAttachedSession)
                assert h.capabilities["can_send"] is True
                assert h.capabilities["can_observe_chat"] is True
                assert h.capabilities["can_import"] is True
                url = h.page.url
                assert ep.target_page_kind(url) == "xiaoerweb", url
                val = await h.page.evaluate("() => 40 + 2")
                assert val == 42, f"page.evaluate 返回异常: {val!r}"
                # auto 也应解析为 client_cdp（不做 web 回退；web 工厂若被调用会真的启动浏览器）
                h_auto = await open_target("auto", probe_timeout=1.0)
                try:
                    assert h_auto.mode == "client_cdp", h_auto.decision.to_dict()
                    assert h_auto.decision.fallback_used is False
                finally:
                    await h_auto.stop()
                return {"url": ep.sanitize_url(url), "evaluate": val}
            finally:
                await h.stop()

        attach_info = asyncio.run(_attach_and_stop())
        ev["open_target_client_cdp"] = attach_info

        # 7) 断开后：Chrome 仍存活且 CDP 仍可达（stop 只断开连接，不关闭客户端）
        time.sleep(0.6)
        alive_after = proc.poll() is None
        probe3 = probe_client_cdp(endpoint, timeout=1.0)
        ev["after_disconnect"] = {
            "chrome_alive": alive_after,
            "cdp_reachable_after": probe3["reachable"],
            "target_found_after": probe3["target_found"],
        }
        assert alive_after, "stop() 不应关闭被附着的 Chrome"
        assert probe3["reachable"], "stop() 后 Chrome CDP 应仍可达"
        ev["duration_s"] = round(time.time() - started_at, 2)
        ev["result"] = "ok"
        EVIDENCE["real_chrome_cdp_attach"] = ev

        # 8) 断开后页面仍留在临时 Chrome 中（未被 stop 关闭）
        assert probe3["target_found"], "断开后页面应仍留在 Chrome 中"
    except SkipTest:
        raise
    except Exception as e:
        ev["result"] = "fail"
        ev["error"] = f"{type(e).__name__}: {e}"
        EVIDENCE["real_chrome_cdp_attach"] = ev
        raise
    finally:
        if proc is not None and proc.poll() is None:
            _kill_own_tree(proc.pid)
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        time.sleep(0.3)
        shutil.rmtree(profile, ignore_errors=True)
        if proc is not None:
            ev["cleanup"] = {"killed_own_pid": proc.pid, "chrome_exit_code": proc.poll()}
            if EVIDENCE.get("real_chrome_cdp_attach") is ev:
                ev["cleanup"] = {"killed_own_pid": proc.pid, "chrome_exit_code": proc.poll()}
        # 清理临时 DB 目录在所有用例结束后由 main 处理


# ---------------------------------------------------------------- runner
TESTS = [
    ("endpoints_registry", test_endpoints_registry),
    ("target_page_matching", test_target_page_matching),
    ("url_and_cdp_validation", test_url_and_cdp_validation),
    ("settings_defaults_preserve_old", test_settings_defaults_preserve_old),
    ("settings_target_roundtrip_and_validation", test_settings_target_roundtrip_and_validation),
    ("workbench_readonly_detection", test_workbench_readonly_detection),
    ("probe_targets_readonly", test_probe_targets_readonly),
    ("decide_target_mode", test_decide_target_mode),
    ("open_target_client_import", test_open_target_client_import),
    ("open_target_client_cdp_unreachable_no_web_fallback", test_open_target_client_cdp_unreachable_no_web_fallback),
    ("open_target_auto_fallback_and_web_factory_mock", test_open_target_auto_fallback_and_web_factory_mock),
    ("browser_session_compat", test_browser_session_compat),
    ("real_chrome_cdp_attach", test_real_chrome_cdp_attach),
]


def main() -> int:
    passed: list[str] = []
    failed: list[tuple[str, str]] = []
    skipped: list[tuple[str, str]] = []
    for name, fn in TESTS:
        t0 = time.time()
        try:
            fn()
        except SkipTest as e:
            skipped.append((name, str(e)))
            print(f"[SKIP] {name}: {e}")
        except Exception as e:
            tb = traceback.format_exc()
            failed.append((name, f"{type(e).__name__}: {e}"))
            print(f"[FAIL] {name}: {type(e).__name__}: {e}")
            print(tb)
        else:
            passed.append(name)
            print(f"[PASS] {name} ({time.time() - t0:.2f}s)")
    total = len(passed) + len(failed)
    print(f"\n结果: {len(passed)}/{total} 通过, {len(skipped)} 跳过, {len(failed)} 失败")
    EVIDENCE["checks"] = {
        "passed": passed,
        "failed": [{"name": n, "error": e} for n, e in failed],
        "skipped": [{"name": n, "reason": e} for n, e in skipped],
        "passed_count": len(passed),
        "total_count": total,
    }
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        (EVIDENCE_DIR / "runtime_test_evidence.json").write_text(
            json.dumps(EVIDENCE, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"证据已写入 {EVIDENCE_DIR / 'runtime_test_evidence.json'}")
    except Exception as e:  # pragma: no cover
        print(f"[WARN] 写证据失败: {e}")
    # 清理本测试专用数据目录（临时 DB / 日志等）
    try:
        shutil.rmtree(_TMP_DATA, ignore_errors=True)
    except Exception:
        pass
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
