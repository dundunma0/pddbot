"""拼多多网页版 / PddWorkbench 客户端统一端点与目标页匹配常量。

职责：
    - 统一登记登录页、聊天页、核销页、订单/会话接口、xiaoerweb 入口等的默认 URL 与
      相对路径（供 web / client_cdp / client_import 三种 target 共用）。
    - 提供 URL / CDP endpoint 的校验与规范化（失败时抛 ``EndpointConfigError``，
      继承自 ``ValueError``，错误信息带字段名与原因，GUI 可直接展示）。
    - 提供「是否 mms.pinduoduo.com 聊天 / xiaoer 页面」的严格判定，供 CDP 附着时
      只在目标页面中选择，绝不误连其它浏览器/其它页面。
    - 集中管理网页 API 超时常量、默认 UA。

边界：
    - 本模块不做任何网络请求、不启动进程、不读写工作台目录。
    - ``source="static_clue"`` 的条目来自本地插件 JS/前端线索（只读扫描），**未在线
      验证鉴权/签名**，仅作常量登记，不代表「已可用接口」。
    - 实际生效的 URL 仍以 ``core.settings`` 的运行时覆盖（app.chat_url 等）为准；
      本注册表登记的是内置默认值。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from core import config

# ---------- 集中常量（供 task-9 工作流 / 工具层复用）----------
DEFAULT_HTTP_TIMEOUT: float = 15.0
NAV_TIMEOUT_MS: int = 60000
SCAN_LOGIN_TIMEOUT_S: int = 600
DEFAULT_USER_AGENT: str = config.USER_AGENT
API_TIMEOUTS: dict[str, float] = {
    "chat_list": 15.0,
    "order_list": 15.0,
    "sync_message": 15.0,
    "goods_list": 15.0,
}

# ---------- 目标页面匹配常量 ----------
TARGET_HOST = "mms.pinduoduo.com"
CHAT_PAGE_KIND = "chat-merchant"
XIAOER_PAGE_KIND = "xiaoerweb"
CHAT_PAGE_MARKER = "chat-merchant"
XIAOER_PAGE_MARKER = "xiaoerweb"
# 允许被识别为目标页的 scheme（仅用于 URL 分类；CDP 附着不会主动导航）
_PAGE_SCHEMES = ("http", "https")


class EndpointConfigError(ValueError):
    """端点 / URL 配置非法。错误信息面向用户，可直接显示。"""


# ---------- 校验 / 规范化 ----------
def _has_control_or_space(s: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 for ch in s)


def validate_http_url(url: str, *, field: str = "URL") -> str:
    """校验 http/https URL；返回去除首尾空白的原串（不做 host 白名单限制）。"""
    if not isinstance(url, str) or not url.strip():
        raise EndpointConfigError(f"{field} 不能为空")
    s = url.strip()
    if _has_control_or_space(s):
        raise EndpointConfigError(f"{field} 不能包含空白或控制字符")
    try:
        p = urlsplit(s)
        host = p.hostname
        _ = p.port  # 触发非法端口校验
    except ValueError as e:
        raise EndpointConfigError(f"{field} 不是合法 URL: {s!r} ({e})") from e
    if p.scheme.lower() not in ("http", "https"):
        raise EndpointConfigError(
            f"{field} 仅支持 http/https 协议，收到: {p.scheme or '(空)'}"
        )
    if not p.netloc or not host:
        raise EndpointConfigError(f"{field} 缺少主机名: {s!r}")
    if p.username or p.password:
        raise EndpointConfigError(f"{field} 不应包含用户名/密码")
    return s


def normalize_cdp_endpoint(value: str, *, field: str = "CDP endpoint") -> str:
    """把 ``host:port`` / ``http://host:port`` 规范化为 ``http://host:port``。

    规则：
        - 接受 ``127.0.0.1:9222``、``localhost:9222``、``http://127.0.0.1:9222``；
        - 必须显式带端口（1..65535）；不接受 ws:// / 路径 / 查询串 / 用户信息。
        - 失败抛 ``EndpointConfigError``（含字段名与原因）。
    """
    if not isinstance(value, str) or not value.strip():
        raise EndpointConfigError(f"{field} 不能为空（示例: http://127.0.0.1:9222）")
    s = value.strip()
    if _has_control_or_space(s):
        raise EndpointConfigError(f"{field} 不能包含空白或控制字符")
    if "://" not in s:
        s = "http://" + s
    try:
        p = urlsplit(s)
        host = p.hostname
        port = p.port
    except ValueError as e:
        raise EndpointConfigError(f"{field} 端口非法: {value!r} ({e})") from e
    scheme = p.scheme.lower()
    if scheme not in ("http", "https"):
        raise EndpointConfigError(
            f"{field} 仅支持 http://host:port 或 host:port，收到协议: {p.scheme or '(空)'}"
        )
    if not p.netloc or not host:
        raise EndpointConfigError(f"{field} 缺少主机名: {value!r}")
    if p.username or p.password:
        raise EndpointConfigError(f"{field} 不应包含用户名/密码")
    if port is None:
        raise EndpointConfigError(
            f"{field} 必须显式指定端口（示例: http://127.0.0.1:9222 或 127.0.0.1:9222），"
            f"收到: {value!r}"
        )
    if not (1 <= int(port) <= 65535):
        raise EndpointConfigError(f"{field} 端口超出范围 1..65535: {port}")
    if p.path not in ("", "/") or p.query or p.fragment:
        raise EndpointConfigError(
            f"{field} 不支持路径/查询串/片段，只接受 http://host:port，收到: {value!r}"
        )
    host_out = f"[{host}]" if ":" in host else host.lower()
    return f"{scheme}://{host_out}:{int(port)}"


# ---------- 目标页 URL 判定 ----------
def target_page_kind(url: str | None) -> str | None:
    """若 url 是 mms.pinduoduo.com 的聊天页或 xiaoerweb 页，返回其种类，否则 None。

    只检查 path + fragment（不检查 query，避免 ``/login?redirectUrl=...chat-merchant``
    被误判为目标页）；host 必须精确等于 ``mms.pinduoduo.com``。
    """
    if not url or not isinstance(url, str):
        return None
    try:
        p = urlsplit(url.strip())
        host = (p.hostname or "").lower()
    except ValueError:
        return None
    if p.scheme.lower() not in _PAGE_SCHEMES:
        return None
    if host != TARGET_HOST:
        return None
    path_low = (p.path or "").lower()
    frag_low = (p.fragment or "").lower()
    path_and_frag = path_low + "#" + frag_low
    if CHAT_PAGE_MARKER in path_and_frag:
        return CHAT_PAGE_KIND
    if XIAOER_PAGE_MARKER in path_and_frag:
        return XIAOER_PAGE_KIND
    return None


def is_target_page_url(url: str | None) -> bool:
    return target_page_kind(url) is not None


def sanitize_url(url: str | None, *, max_len: int = 300) -> str:
    """只保留 scheme://host[:port]/path，去掉 userinfo/query/fragment，避免日志泄露 token。"""
    if not url or not isinstance(url, str):
        return ""
    try:
        p = urlsplit(url.strip())
        host = p.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        try:
            port = p.port
        except ValueError:
            port = None
        netloc = f"{host}:{port}" if port else host
        out = f"{p.scheme.lower()}://{netloc}{p.path or ''}" if p.scheme else (p.path or "")
        return out[:max_len]
    except Exception:
        return ""


# ---------- 端点注册表 ----------
@dataclass(frozen=True)
class EndpointSpec:
    key: str
    label: str
    url: str
    path: str
    kind: str  # "page" | "api"
    surface: str  # "both" | "web" | "client"
    source: str  # "config" | "static_clue"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "url": self.url,
            "path": self.path,
            "kind": self.kind,
            "surface": self.surface,
            "source": self.source,
            "note": self.note,
        }


def _path_of(url: str) -> str:
    try:
        return urlsplit(url).path or "/"
    except Exception:
        return ""


def _build_registry() -> tuple[EndpointSpec, ...]:
    E = EndpointSpec

    def _cfg(key: str, label: str, url: str, kind: str, surface: str, note: str) -> EndpointSpec:
        return E(key, label, url, _path_of(url), kind, surface, "config", note)

    return (
        _cfg(
            "login_page", "登录页", config.LOGIN_URL, "page", "both",
            "扫码登录页；聊天页跳转到 /login 时判定为待登录",
        ),
        _cfg(
            "chat_page", "客服聊天页", config.CHAT_URL, "page", "both",
            "网页版默认入口；工作台内嵌同域聊天页（URL 可经 app.chat_url 覆盖）",
        ),
        E(
            "xiaoerweb_page", "工作台内嵌 Xiaoer 入口",
            "https://mms.pinduoduo.com/web/view/xiaoerweb/index.html",
            "/web/view/xiaoerweb/index.html", "page", "client", "static_clue",
            "客户端前端入口（本地 DLL/前端字符串线索，未在线验证）",
        ),
        _cfg(
            "redeem_page", "核销页", config.REDEEM_PAGE_URL, "page", "both",
            "卡密核销页面（URL 可经 app.redeem_page_url 覆盖）",
        ),
        _cfg(
            "chat_list_api", "会话列表接口", config.CHAT_LIST_API, "api", "both",
            "chat_fetch 点会话后等待的响应（按 path 匹配）",
        ),
        E(
            "sync_message_api", "消息同步接口",
            "https://mms.pinduoduo.com/plateau/sync/message",
            "/plateau/sync/message", "api", "both", "static_clue",
            "历史同步端点常量；当前 chat_fetch 不依赖，未在线验证",
        ),
        _cfg(
            "order_list_api", "订单列表接口", config.ORDER_LIST_API, "api", "both",
            "orders_fetch 点「最新订单→个人订单」后监听的响应（按 path 匹配）",
        ),
        E(
            "quick_reply_list_api", "快捷回复列表（线索）",
            "https://mms.pinduoduo.com/chats/getAllQuickReply",
            "/chats/getAllQuickReply", "api", "client", "static_clue",
            "工作台插件 JS 静态线索，未在线验证鉴权/签名",
        ),
        E(
            "mall_hot_qa_api", "店铺热门问答（线索）",
            "https://mms.pinduoduo.com/chat-service/robot/setting/mallHotQa",
            "/chat-service/robot/setting/mallHotQa", "api", "client", "static_clue",
            "工作台插件 JS 静态线索，未在线验证鉴权/签名",
        ),
        E(
            "goods_all_list_api", "全店商品列表（线索）",
            "https://mms.pinduoduo.com/latitude/goods/allGoodsList",
            "/latitude/goods/allGoodsList", "api", "client", "static_clue",
            "工作台插件 JS 静态线索，未在线验证鉴权/签名",
        ),
    )


_REGISTRY: tuple[EndpointSpec, ...] = _build_registry()
_BY_KEY: dict[str, EndpointSpec] = {e.key: e for e in _REGISTRY}


def all_endpoints() -> list[EndpointSpec]:
    """返回全部登记端点（默认内置值；运行期覆盖仍由 core.settings 负责）。"""
    return list(_REGISTRY)


def get_endpoint(key: str) -> EndpointSpec:
    try:
        return _BY_KEY[key]
    except KeyError as e:
        raise KeyError(f"未知 endpoint key: {key!r}；可用: {', '.join(_BY_KEY)}") from e


def endpoint_url(key: str) -> str:
    return get_endpoint(key).url


def endpoint_path(key: str) -> str:
    return get_endpoint(key).path


def endpoints_by_surface(surface: str) -> list[EndpointSpec]:
    """surface: 'web' | 'client' | 'both'（对 web/client 查询会包含 both）。"""
    s = surface.strip().lower()
    return [
        e for e in _REGISTRY
        if e.surface == "both" or e.surface == s or s == "both"
    ]


def registry_summary() -> dict[str, Any]:
    """供 GUI 只读展示：端点清单 + 线索声明。"""
    items = [e.to_dict() for e in _REGISTRY]
    return {
        "endpoints": items,
        "count": len(items),
        "static_clue_count": sum(1 for e in items if e["source"] == "static_clue"),
        "disclaimer": (
            "source=static_clue 的端点为本地插件 JS/前端线索的静态登记，"
            "未在线调用、未验证鉴权与签名；source=config 为 pddbot 既有默认入口。"
        ),
        "page_constants": {
            "target_host": TARGET_HOST,
            "chat_page_kind": CHAT_PAGE_KIND,
            "xiaoer_page_kind": XIAOER_PAGE_KIND,
        },
    }


__all__ = [
    "API_TIMEOUTS",
    "CHAT_PAGE_KIND",
    "CHAT_PAGE_MARKER",
    "DEFAULT_HTTP_TIMEOUT",
    "DEFAULT_USER_AGENT",
    "EndpointConfigError",
    "EndpointSpec",
    "NAV_TIMEOUT_MS",
    "SCAN_LOGIN_TIMEOUT_S",
    "TARGET_HOST",
    "XIAOER_PAGE_KIND",
    "XIAOER_PAGE_MARKER",
    "all_endpoints",
    "endpoint_path",
    "endpoint_url",
    "endpoints_by_surface",
    "get_endpoint",
    "is_target_page_url",
    "normalize_cdp_endpoint",
    "registry_summary",
    "sanitize_url",
    "target_page_kind",
    "validate_http_url",
]
