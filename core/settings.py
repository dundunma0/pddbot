"""配置层抽象

读取顺序: settings 表 > .env > 内置默认值。

GUI 写到 settings 表里的值运行时即时生效（无需重启）。
.env 仅用于首次启动时的默认值，之后所有改动都通过 GUI 完成。

**与 ``core/config.py`` 的分工**: 该文件只保留项目根路径、内置常量默认值；
运行时可改的业务项一律走本模块 + SQLite `settings` 表（GUI「应用」页可改 URL/路径等）。

约定的 setting key:
    llm.provider           "deepseek"
    llm.base_url           https://api.deepseek.com
    llm.api_key            sk-...
    llm.model              deepseek-chat
    llm.temperature        "0.3"
    llm.max_tokens         "800"

    notify.feishu_webhook  https://open.feishu.cn/open-apis/bot/v2/hook/xxx
    notify.enabled         "true"
    notify.events          "escalate,redeem_fail,session_expired,daily_report"

    bot.enabled            "true"
    bot.dry_run            "false"
    bot.whitelist_uids     "uid1,uid2"

    app.chat_url           ""  (空则 config.CHAT_URL)
    app.login_url          ""  (空则 config.LOGIN_URL)
    app.storage_state_path ""  (空则项目根 storage_state.json)
    app.redeem_page_url    ""  (空则 config.REDEEM_PAGE_URL)
    app.order_list_api     ""  (空则 config.ORDER_LIST_API)
    app.captures_dir       ""  (空则项目 captures/)

    ---- 双端 target（网页版 / PddWorkbench 客户端；默认值保持旧行为 = web）----
    app.target_mode              "web"  (auto/web/client_cdp/client_import)
    app.workbench_cdp_endpoint   "http://127.0.0.1:9222"
    app.workbench_path           ""   (可空；空则自动探测 PddWorkbench.exe)
    app.workbench_user_data_dir  ""   (可空；空则用默认 CEF 用户数据目录做只读探测)
    app.workbench_cdp_timeout_ms "10000"  (client_cdp attach 超时毫秒)

    logging.llm_message_file  ""  (空则 logs/llm_message_{time:YYYYMMDD}.log；仅写含 [LLM交互]/[LLM回调] 的行)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core import store as store_mod
from core import config

# ---------- 默认值（兜底）----------
_DEFAULTS: dict[str, str] = {
    "llm.provider": "deepseek",
    "llm.base_url": "https://api.deepseek.com",
    "llm.api_key": "",
    "llm.model": "deepseek-chat",
    "llm.temperature": "0.3",
    "llm.max_tokens": "800",

    "notify.feishu_webhook": "",
    "notify.enabled": "false",
    "notify.events": "escalate,redeem_fail,session_expired,daily_report",

    "bot.enabled": "true",
    "bot.dry_run": "false",
    "bot.whitelist_uids": "",
    # true=薄护栏+统一 Agent; false=回滚旧分 stage decide
    "bot.unified_agent": "true",
    "bot.chat_history_limit": "30",

    # ---- 浏览器启动相关（无 GUI 页；改 settings 表或默认值即可）----
    # browser_channel: "chrome"(优先用本机真实 Chrome) / "chromium"(降级)
    "browser.channel": "chrome",
    # 自定义 UA;空 = 用浏览器默认
    "browser.user_agent": "",
    "browser.viewport_w": "1440",
    "browser.viewport_h": "900",
    # slow_mo:每个 playwright 操作之间额外等待毫秒
    "browser.slow_mo_ms": "80",
    # 持久化 user_data_dir:空 = 不用,走 storage_state.json
    "browser.user_data_dir": "",
    # HTTP/HTTPS 代理 URL;空 = 不用
    "browser.proxy": "",
    "browser.timezone": "Asia/Shanghai",
    "browser.locale": "zh-CN",

    # ---- 应用级 URL / 路径(空字符串 = 使用 core/config.py 内置默认) ----
    "app.chat_url": "",
    "app.login_url": "",
    # 登录态 JSON 路径:相对项目根或绝对路径;空 = 根目录 storage_state.json
    "app.storage_state_path": "",
    "app.redeem_page_url": "",
    "app.order_list_api": "",
    # 抓包等输出目录;空 = 项目下 captures/
    "app.captures_dir": "",
    # LLM 专用日志文件路径 pattern；空 = LOGS_DIR 下按日 llm_message_{time:YYYYMMDD}.log
    "logging.llm_message_file": "",

    # ---- 双端 target（网页版 / PddWorkbench 客户端）----
    # 默认 web: 保持旧行为不变（Playwright 启动浏览器打开 mms 聊天页）。
    # auto: 优先 client_cdp（仅当已配置的调试端点可达且存在 mms 聊天/xiaoer 页面），否则 web。
    # client_cdp: 显式附着已开启调试端口的客户端；不可达/无目标页时报清晰错误，绝不静默切 web。
    # client_import: 仅导入知识/聊天归档，不建立可发送页面（安全模式）。
    "app.target_mode": "web",
    "app.workbench_cdp_endpoint": "http://127.0.0.1:9222",
    "app.workbench_path": "",
    "app.workbench_user_data_dir": "",
    "app.workbench_cdp_timeout_ms": "10000",

    # ---- 测试会话隔离（硬门禁：开启后仅列表内 UID 可处理/发送/核销/调工具）----
    "bot.test_mode": "false",
    "bot.test_mode_uids": "",
    "bot.test_mode_label": "",

    # ---- 客服工作流 v2（快通道/营业时间/夜间模式/仲裁/输出校验/转人工）----
    "workflow.fastlane_enabled": "true",
    "workflow.fastlane_min_score": "0.85",
    "workflow.business_hours_enabled": "false",
    "workflow.business_hours_start": "09:00",
    "workflow.business_hours_end": "22:00",
    "workflow.business_tz": "Asia/Shanghai",
    "workflow.night_mode_enabled": "false",
    "workflow.night_start": "22:00",
    "workflow.night_end": "08:00",
    "workflow.off_hours_action": "reply",
    "workflow.off_hours_reply": "亲，现在是非工作时间，人工客服会在工作时间尽快回复您～",
    "workflow.arbiter_llm_enabled": "true",
    "workflow.arbiter_timeout_s": "8",
    "workflow.low_confidence_threshold": "0.35",
    "workflow.unresolved_threshold": "2",
    "workflow.reply_max_len": "120",
    "workflow.output_guard_enabled": "true",
    "workflow.llm_max_retries": "1",
    "workflow.handoff_ticket_enabled": "true",
    "workflow.handoff_feishu_enabled": "true",
    "workflow.handoff_webhook": "",
}

# 把 .env 里的值映射到 settings key（首次启动 / 兜底用）
_ENV_MAP: dict[str, str] = {
    "llm.api_key": "DEEPSEEK_API_KEY",
    "llm.base_url": "DEEPSEEK_BASE_URL",
    "llm.model": "DEEPSEEK_MODEL",
    "notify.feishu_webhook": "ESCALATE_WEBHOOK",
    "bot.enabled": "BOT_ENABLED",
    "bot.dry_run": "DRY_RUN",
    "bot.whitelist_uids": "WHITELIST_UIDS",
}


def get(key: str, default: str | None = None) -> str:
    """读一个配置项,优先级:settings 表 > .env > _DEFAULTS > default"""
    s = store_mod.get()
    v = s.get_setting(key)
    if v is not None:
        return v

    env_name = _ENV_MAP.get(key)
    if env_name:
        env_v = os.getenv(env_name)
        if env_v is not None and env_v != "":
            return env_v

    if key in _DEFAULTS:
        return _DEFAULTS[key]
    return default if default is not None else ""


def get_bool(key: str, default: bool = False) -> bool:
    v = get(key)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


def get_int(key: str, default: int = 0) -> int:
    try:
        return int(get(key, str(default)))
    except (ValueError, TypeError):
        return default


def get_float(key: str, default: float = 0.0) -> float:
    try:
        return float(get(key, str(default)))
    except (ValueError, TypeError):
        return default


def _path_under_root(rel_or_abs: str, *, default: Path) -> Path:
    """rel_or_abs 为空则用 default;否则解析为绝对路径(相对项目根)。"""
    v = (rel_or_abs or "").strip()
    if not v:
        return default
    p = Path(v)
    return p if p.is_absolute() else (config.ROOT / p)


def chat_url() -> str:
    v = get("app.chat_url", "").strip()
    return v or config.CHAT_URL


def login_url() -> str:
    v = get("app.login_url", "").strip()
    return v or config.LOGIN_URL


def storage_state_path() -> Path:
    return _path_under_root(
        get("app.storage_state_path", ""),
        default=config.STORAGE_STATE_PATH,
    )


def redeem_page_url() -> str:
    v = get("app.redeem_page_url", "").strip()
    return v or config.REDEEM_PAGE_URL


def order_list_api_url() -> str:
    v = get("app.order_list_api", "").strip()
    return v or config.ORDER_LIST_API


def captures_dir() -> Path:
    d = _path_under_root(
        get("app.captures_dir", ""),
        default=config.CAPTURES_DIR,
    )
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return d


# ---------- 双端 target 配置 ----------
TARGET_MODES: tuple[str, ...] = ("auto", "web", "client_cdp", "client_import")
DEFAULT_WORKBENCH_CDP_ENDPOINT = "http://127.0.0.1:9222"


def target_mode() -> str:
    """返回规范化后的 app.target_mode；非法值抛 ValueError（含允许值说明）。"""
    raw = (get("app.target_mode", "web") or "web").strip().lower()
    if raw not in TARGET_MODES:
        raise ValueError(
            f"app.target_mode 配置无效: {raw!r}；允许值: {', '.join(TARGET_MODES)}"
        )
    return raw


def workbench_cdp_endpoint() -> str:
    """返回规范化后的客户端 CDP 端点（http://host:port）；非法值抛 ValueError。"""
    raw = (get("app.workbench_cdp_endpoint", "") or "").strip()
    if not raw:
        raw = DEFAULT_WORKBENCH_CDP_ENDPOINT
    # 延迟导入：runtime.endpoints 只依赖 core.config，不反向导入 settings
    from runtime.endpoints import normalize_cdp_endpoint

    try:
        return normalize_cdp_endpoint(raw, field="app.workbench_cdp_endpoint")
    except ValueError as e:
        raise ValueError(str(e)) from e


def workbench_path() -> str:
    """PddWorkbench.exe 路径覆盖；空 = 自动探测。"""
    return (get("app.workbench_path", "") or "").strip()


def workbench_user_data_dir() -> str:
    """客户端 CEF 用户数据目录覆盖（仅只读探测 DevToolsActivePort）；空 = 默认目录。"""
    return (get("app.workbench_user_data_dir", "") or "").strip()


def workbench_cdp_timeout_ms() -> int:
    """client_cdp connect_over_cdp 超时（毫秒），限制在 1000..120000。"""
    v = get_int("app.workbench_cdp_timeout_ms", 10000)
    return max(1000, min(120000, v))


_APP_URL_KEYS: tuple[str, ...] = (
    "app.chat_url",
    "app.login_url",
    "app.redeem_page_url",
    "app.order_list_api",
)


def validate_app_settings(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    """校验应用页可保存的 URL / target 配置，返回规范化后的可写入值。

    - 只校验 overrides 里出现的 key；空字符串表示使用内置默认（合法）；
    - 非法 URL / 模式 / 端点 / 超时抛 ValueError（含字段名与原因），GUI 可直接显示。
    - 不读写数据库；保存由调用方执行。
    """
    from runtime.endpoints import normalize_cdp_endpoint, validate_http_url

    src: dict[str, Any] = dict(overrides or {})
    out: dict[str, str] = {}
    for key, val in src.items():
        sval = "" if val is None else str(val).strip()
        if key in _APP_URL_KEYS:
            out[key] = validate_http_url(sval, field=key) if sval else ""
        elif key == "app.target_mode":
            mode = (sval or "web").lower()
            if mode not in TARGET_MODES:
                raise ValueError(
                    f"app.target_mode 配置无效: {sval!r}；允许值: {', '.join(TARGET_MODES)}"
                )
            out[key] = mode
        elif key == "app.workbench_cdp_endpoint":
            out[key] = (
                normalize_cdp_endpoint(sval, field=key)
                if sval
                else DEFAULT_WORKBENCH_CDP_ENDPOINT
            )
        elif key == "app.workbench_path":
            out[key] = sval
        elif key == "app.workbench_user_data_dir":
            out[key] = sval
        elif key == "app.workbench_cdp_timeout_ms":
            try:
                iv = int(sval)
            except (TypeError, ValueError) as e:
                raise ValueError(
                    f"app.workbench_cdp_timeout_ms 必须是整数毫秒，收到: {sval!r}"
                ) from e
            if not (1000 <= iv <= 120000):
                raise ValueError(
                    f"app.workbench_cdp_timeout_ms 超出范围 1000..120000: {iv}"
                )
            out[key] = str(iv)
        else:
            raise ValueError(f"未知的应用配置项: {key!r}")
    return out


def set(key: str, value: Any) -> None:
    s = store_mod.get()
    if value is None:
        s.set_setting(key, None)
    else:
        s.set_setting(key, str(value))


def all() -> dict[str, str]:
    """返回所有 settings（含 .env 与默认值合并后的）。GUI 表单初始化用。"""
    s = store_mod.get()
    db_values = s.all_settings()
    result = {}
    for k in _DEFAULTS:
        if k in db_values and db_values[k] is not None:
            result[k] = db_values[k]
        else:
            env_name = _ENV_MAP.get(k)
            env_v = os.getenv(env_name) if env_name else None
            if env_v:
                result[k] = env_v
            else:
                result[k] = _DEFAULTS[k]
    return result


def initialize_from_env() -> None:
    """首次启动时,如果 settings 表为空,把 .env 里的默认值写一份到 settings."""
    s = store_mod.get()
    existing = s.all_settings()
    if existing:
        return  # 已经初始化过了

    for setting_key, env_name in _ENV_MAP.items():
        env_v = os.getenv(env_name)
        if env_v is not None and env_v != "":
            s.set_setting(setting_key, env_v)


# ---------- 测试会话隔离（task-9；task-10 GUI 共用）----------
def parse_uid_list(raw: str | None) -> list[str]:
    out: list[str] = []
    for part in (raw or "").replace("\n", ",").replace(";", ",").split(","):
        u = part.strip()
        if u and u not in out:
            out.append(u)
    return out


def current_test_mode() -> dict[str, Any]:
    """返回测试模式快照: {enabled, uids, label, configured}。"""
    enabled = get_bool("bot.test_mode", False)
    uids = parse_uid_list(get("bot.test_mode_uids", ""))
    return {
        "enabled": enabled,
        "uids": uids,
        "label": (get("bot.test_mode_label", "") or "").strip(),
        "configured": bool(enabled and uids),
    }


def test_mode_allows(uid: str) -> bool:
    """测试模式关闭 → 全部允许；开启 → 仅 bot.test_mode_uids 中的 UID 允许。

    开启但列表为空时按“全部拒绝”处理（安全默认，避免测试模式误发真实客户）。
    """
    cfg = current_test_mode()
    if not cfg["enabled"]:
        return True
    return str(uid or "").strip() in {u for u in cfg["uids"]}
