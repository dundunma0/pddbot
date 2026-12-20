"""客服回复工作流 v2（后端核心链路）

统一事件（规范化/幂等去重/同 uid 串行）
  → 测试会话隔离硬门禁（bot.test_mode / bot.test_mode_uids；不在名单直接丢弃）
  → 通用硬底线 policy（数据化基线 + 已审核品类/商品/履约规则）
  → LLM 动态边界 arbiter（主路径；假 LLM 可测；无 key/失败→确定性 fallback）
  → 快通道（营业时间/夜间模式/已审核 FAQ/关键词；命中同样先过 policy 与输出校验）
  → 场景路由（售前/售中/售后）→ 三层 RAG（product > category > global，仅 approved）
  → LLM 生成候选 + 受控工具（查单/物流/退款状态/退款工单/商品卡；越权拒绝并记审计）
  → 输出校验（禁词/价格幻觉/长度/重复/第三人称/AI 身份/内部泄露；失败重试一次→转人工）
  → 发送 + 回执（action_log tool='receipt'）
  → 转人工（退款/投诉/边界 escalate/低置信/连续两轮未解决/工具失败）→ 摘要+槽位 →
      handoff_ticket 本地表 + action_log + 飞书 payload（可注入 sender/mock）

本模块不改 task-4 既有硬边界，只调用 policy/arbiter/corpus/guard/handoff。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable

from loguru import logger

from core.store import normalize_data_origin
from . import fastlane as fastlane_mod
from . import handoff as handoff_mod
from . import output_guard as guard_mod
from . import policy as policy_mod
from . import scenes as scenes_mod
from .output_guard import SAFE_CLARIFY_TEXT, SAFE_HANDOFF_TEXT

CROSS_PRODUCT_HANDOFF_TEXT = (
    "当前会话绑定的商品与您消息中提到的商品不一致；为避免把其它商品的信息答错，"
    "已转人工客服为您确认商品后继续处理。"
)

# =====================================================================
# 测试会话隔离（硬门禁，供 bot / tools / GUI / 测试共用）
# =====================================================================
_TEST_SKIP_LOCK = threading.Lock()
_TEST_SKIP_COUNTS: dict[str, Any] = {"total": 0, "by_action": {}}


def current_test_mode() -> dict[str, Any]:
    from core import settings as settings_mod

    return settings_mod.current_test_mode()


def test_mode_allows(uid: str) -> bool:
    from core import settings as settings_mod

    return settings_mod.test_mode_allows(str(uid or ""))


def test_mode_denies(uid: str, action: str = "") -> bool:
    """返回 True 表示应丢弃/阻止该 UID 的动作；并记录 skip 计数与日志。"""
    if test_mode_allows(uid):
        return False
    act = str(action or "unknown")
    with _TEST_SKIP_LOCK:
        _TEST_SKIP_COUNTS["total"] += 1
        by = _TEST_SKIP_COUNTS["by_action"]
        by[act] = int(by.get(act, 0)) + 1
    try:
        logger.info("[test-mode] 丢弃 uid={} action={}（不在 bot.test_mode_uids 测试名单）", uid, act)
    except Exception:
        pass
    return True


def get_test_mode_skips() -> dict[str, Any]:
    with _TEST_SKIP_LOCK:
        return {"total": _TEST_SKIP_COUNTS["total"], "by_action": dict(_TEST_SKIP_COUNTS["by_action"])}


def reset_test_mode_skips() -> None:
    with _TEST_SKIP_LOCK:
        _TEST_SKIP_COUNTS["total"] = 0
        _TEST_SKIP_COUNTS["by_action"] = {}


# =====================================================================
# 统一事件 + 会话串行 + 事件幂等
# =====================================================================
def normalize_event(raw: Any, *, source: str | None = None) -> dict[str, Any]:
    """把 web / client / import / 合成事件统一为字段一致的 dict。"""
    if isinstance(raw, str):
        raw = {"content": raw}
    r = dict(raw or {})
    content = str(r.get("content") if r.get("content") is not None else r.get("text") or r.get("message") or "").strip()
    uid = str(r.get("uid") or r.get("user_id") or r.get("from_uid") or "").strip()
    from_uid = str(r.get("from_uid") if r.get("from_uid") is not None else uid).strip()
    role_raw = str(r.get("role") or "").strip().lower()
    if role_raw in ("user", "buyer", "customer", "client", "customer_service") and role_raw != "customer_service":
        role = "user"
    elif role_raw in ("mall_cs", "cs", "seller", "assistant", "bot", "客服", "mall"):
        role = "mall_cs"
    else:
        role = "user" if (not role_raw and from_uid == uid) or role_raw in ("user", "") else (
            "user" if from_uid == uid else "mall_cs"
        )
    ts_raw = r.get("ts") or r.get("timestamp") or r.get("time")
    try:
        ts = int(float(ts_raw))
        if ts > 10**12:  # 毫秒时间戳
            ts = int(ts / 1000)
    except Exception:
        ts = int(time.time())
    msg_id = str(r.get("msg_id") or r.get("message_id") or r.get("id") or "").strip()
    synthetic = False
    if not msg_id:
        digest = hashlib.sha1(f"{uid}|{ts}|{content}".encode("utf-8", errors="ignore")).hexdigest()[:12]
        msg_id = f"wf_{digest}"
        synthetic = True
    src = str(source or r.get("event_source") or r.get("target_mode") or r.get("source") or "web").strip() or "web"
    ev = {
        "msg_id": msg_id,
        "message_id": msg_id,
        "synthetic_id": synthetic,
        "uid": uid,
        "role": role,
        "content": content,
        "ts": ts,
        "from_uid": from_uid,
        "event_source": src,
        "raw": r.get("raw") if isinstance(r.get("raw"), dict) else {},
    }
    ev["dedupe_key"] = f"{uid}:{msg_id}"
    return ev


# 每个 (event loop, uid) 一把 asyncio 锁：同 uid 串行、不同 uid 并发
_UID_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_UID_LOCKS_GUARD = threading.Lock()


def _get_uid_lock(uid: str) -> asyncio.Lock:
    try:
        loop_key = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_key = 0
    key = (loop_key, str(uid or ""))
    with _UID_LOCKS_GUARD:
        lock = _UID_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _UID_LOCKS[key] = lock
        return lock


@contextlib.asynccontextmanager
async def session_serial(uid: str):
    """同 uid 会话互斥（异步上下文）；不同 uid 不同锁。"""
    lock = _get_uid_lock(uid)
    async with lock:
        yield


def _resolve_store(store: Any = None) -> Any:
    if store is not None:
        return store
    try:
        from core import store as store_mod

        return store_mod._default
    except Exception:
        return None


def _already_processed(store: Any, uid: str, msg_id: str) -> bool:
    if store is None or not msg_id:
        return False
    try:
        marker = store._query(
            "SELECT 1 FROM action_log WHERE uid=? AND tool='event_ingest' "
            "AND json_extract(payload,'$.msg_id')=? LIMIT 1",
            (str(uid), str(msg_id)),
        )
        if marker:
            return True
        return bool(store.has_replied_to_incoming_msg_id(str(uid), str(msg_id)))
    except Exception:
        return False


def _claim_event(store: Any, ev: dict[str, Any]) -> bool:
    """原子登记事件（幂等）。返回 True 表示首次、可继续；False 表示重复。"""
    if store is None:
        return True
    uid, msg_id = ev["uid"], ev["msg_id"]
    if _already_processed(store, uid, msg_id):
        return False
    try:
        store.log_action(
            uid=uid, stage="intake", tool="event_ingest",
            payload={
                "msg_id": msg_id, "dedupe_key": ev["dedupe_key"],
                "source": ev["event_source"], "role": ev["role"],
            },
            success=True,
        )
    except Exception:
        return False
    return True


# =====================================================================
# 受控工具授权 / 执行
# =====================================================================
ALL_SCENES = ("presale", "insale", "aftersale")
TOOL_SPECS: dict[str, dict[str, Any]] = {
    "send_text": {
        "allowed_scenes": ALL_SCENES, "needs_order": False, "read_only": False,
        "needs_human_confirmation": False, "desc": "发送一句话（受输出校验）",
    },
    "query_order": {
        "allowed_scenes": ("insale", "aftersale"), "needs_order": True, "read_only": True,
        "needs_human_confirmation": False, "desc": "查本会话/订单状态（只读）",
    },
    "query_logistics": {
        "allowed_scenes": ("insale", "aftersale"), "needs_order": True, "read_only": True,
        "needs_human_confirmation": False, "desc": "查物流/快递进度（只读，以平台页为准）",
    },
    "product_card": {
        "allowed_scenes": ALL_SCENES, "needs_order": False, "read_only": True,
        "needs_human_confirmation": False, "desc": "商品卡/已审核商品详情（只读）",
    },
    "refund_status": {
        "allowed_scenes": ("aftersale",), "needs_order": True, "read_only": True,
        "needs_human_confirmation": False, "desc": "只读查询退款/售后状态（绝不发起退款）",
    },
    "refund_request_ticket": {
        "allowed_scenes": ("aftersale",), "needs_order": True, "read_only": False,
        "needs_human_confirmation": True, "fund_movement": False,
        "desc": "仅登记退款/售后核实工单（需人工确认；不执行资金操作）",
    },
    "send_card_code_guide": {
        "allowed_scenes": ("insale",), "needs_order": False, "read_only": False,
        "needs_human_confirmation": False, "requires_fulfillment": "legacy_digital_card",
        "desc": "legacy 数字卡券履约：发送核销步骤指引",
    },
    "submit_card_code": {
        "allowed_scenes": ("insale",), "needs_order": False, "read_only": False,
        "needs_human_confirmation": False, "requires_fulfillment": "legacy_digital_card",
        "desc": "legacy 数字卡券履约：提交卡密核销（由 tools 层执行）",
    },
    "lookup_product_url": {
        "allowed_scenes": ("insale",), "needs_order": True, "read_only": True,
        "needs_human_confirmation": False, "requires_fulfillment": "legacy_digital_card",
        "desc": "legacy 数字卡券履约：查询交付内容（未核销硬拦截）",
    },
    "escalate_to_human": {
        "allowed_scenes": ALL_SCENES, "needs_order": False, "read_only": False,
        "needs_human_confirmation": False, "desc": "转人工并生成 handoff 工单",
    },
}


def authorize_tool(
    tool_name: str,
    *,
    scene: str,
    policy: dict[str, Any] | None = None,
    order: dict[str, Any] | None = None,
    fulfillment: str = "",
    explicit_human_confirmation: bool = False,
) -> dict[str, Any]:
    """受控工具授权检查：场景/边界/订单/履约/人工确认。返回结构化授权结果。"""
    name = str(tool_name or "").strip()
    spec = TOOL_SPECS.get(name)
    sc = str(scene or "presale")
    base = {
        "tool": name, "scene": sc, "allowed": False, "reason": "",
        "needs_order": False, "read_only": False, "needs_human_confirmation": False,
        "requires_fulfillment": "", "fund_movement": False,
    }
    if spec is None:
        base["reason"] = "unknown_tool"
        return base
    base.update({
        "needs_order": bool(spec.get("needs_order")),
        "read_only": bool(spec.get("read_only")),
        "needs_human_confirmation": bool(spec.get("needs_human_confirmation")),
        "requires_fulfillment": str(spec.get("requires_fulfillment") or ""),
        "fund_movement": bool(spec.get("fund_movement")),
    })
    pol = policy if isinstance(policy, dict) else {}
    pol_cat = str(pol.get("category") or "allow")
    if pol_cat != "allow" or pol.get("requires_handoff"):
        if name != "escalate_to_human":
            base["reason"] = "policy_restricted"
            return base
    if sc not in (spec.get("allowed_scenes") or ()):
        base["reason"] = "scene_not_allowed"
        return base
    req_ful = str(spec.get("requires_fulfillment") or "")
    if req_ful and str(fulfillment or "") != req_ful:
        base["reason"] = "fulfillment_not_supported"
        return base
    if spec.get("needs_order") and not order:
        base["reason"] = "order_required"
        return base
    if spec.get("needs_human_confirmation") and not explicit_human_confirmation:
        base["reason"] = "needs_human_confirmation"
        return base
    base["allowed"] = True
    base["reason"] = "ok"
    return base


def _safe_tool_log_args(args: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (args or {}).items():
        ks = str(k).lower()
        if any(x in ks for x in ("code", "card", "secret", "token", "key", "password", "pwd")):
            out[str(k)] = "[已隐藏]"
        else:
            out[str(k)] = str(v)[:80] if isinstance(v, (str, int, float, bool)) else type(v).__name__
    return out


def _gate_action(store: Any, uid: str, action: str) -> bool:
    """工具执行前测试模式门禁；返回 True 表示允许。"""
    if not uid:
        return True
    if test_mode_denies(uid, action):
        return False
    return True


def execute_controlled_tool(
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    store: Any = None,
    uid: str = "",
    scene: str = "presale",
    policy: dict[str, Any] | None = None,
    order: dict[str, Any] | None = None,
    fulfillment: str = "",
    explicit_human_confirmation: bool = False,
    providers: dict[str, Callable[..., Any]] | None = None,
    context: dict[str, Any] | None = None,
    bypass_test_mode: bool = False,
) -> dict[str, Any]:
    """执行受控工具（只读查询 / mock provider / 安全 stub）。越权/失败返回结构化拒绝并记审计。"""
    name = str(tool_name or "").strip()
    args = dict(args or {})
    ctx = context if isinstance(context, dict) else {}
    st = _resolve_store(store)
    auth = authorize_tool(
        name, scene=scene, policy=policy, order=order, fulfillment=fulfillment,
        explicit_human_confirmation=explicit_human_confirmation,
    )
    if not auth["allowed"]:
        if st is not None:
            try:
                st.log_action(
                    uid=str(uid or ""), stage="tool", tool=f"tool_denied:{name}",
                    payload={"tool": name, "reason": auth["reason"], "scene": scene,
                             "args": _safe_tool_log_args(args)},
                    success=False,
                )
            except Exception:
                pass
        return {"ok": False, "denied": True, "tool": name, "reason": auth["reason"],
                "auth": auth, "needs_human_confirmation": bool(auth.get("needs_human_confirmation"))}
    # 测试模式：工具动作前门禁（即便事件入口已放过，也再次校验）
    if not bypass_test_mode:
        if uid and test_mode_denies(uid, f"tool:{name}"):
            return {"ok": False, "denied": True, "tool": name, "reason": "test_mode_uid_not_allowed", "auth": auth}
        if test_mode_denies("__anonymous__", f"tool:{name}") if not uid else False:
            return {"ok": False, "denied": True, "tool": name, "reason": "test_mode_uid_not_allowed", "auth": auth}

    def _audit(result_ok: bool, summary: dict[str, Any], err: str | None = None) -> None:
        if st is None:
            return
        try:
            st.log_action(
                uid=str(uid or ""), stage="tool", tool=f"tool:{name}",
                payload={"tool": name, "scene": scene, "read_only": auth["read_only"],
                         "args": _safe_tool_log_args(args), "summary": summary},
                success=result_ok, error_msg=err,
            )
        except Exception:
            pass

    # 1) 可注入 provider（测试 mock / 业务适配）
    prov = (providers or {}).get(name)
    if callable(prov):
        try:
            res = prov(args, ctx)
            if inspect.isawaitable(res):
                raise RuntimeError("async provider 请用 execute_controlled_tool_async")
            ok = bool(res.get("ok", True)) if isinstance(res, dict) else True
            out = res if isinstance(res, dict) else {"ok": ok, "result": res}
            out.setdefault("ok", ok)
            out["tool"] = name
            out["auth"] = auth
            _audit(bool(out.get("ok")), {"provider": True, "keys": list(out.keys())[:8]})
            return out
        except Exception as e:
            _audit(False, {"provider": True}, f"{type(e).__name__}: {e}")
            return {"ok": False, "tool": name, "error": f"tool_provider_error: {type(e).__name__}", "auth": auth}

    # 2) 内置确定性只读/安全 stub（绝不执行资金操作/发送）
    try:
        if name == "query_order":
            o = order if isinstance(order, dict) else {}
            status = str(o.get("orderStatusStr") or o.get("orderStatus") or "未知")
            sn = handoff_mod.mask_order_sn(o.get("orderSn") or "")
            goods = o.get("orderGoodsList") or {}
            if isinstance(goods, list):
                goods = goods[0] if goods else {}
            gname = str((goods or {}).get("goodsName") or "")[:60]
            msg = f"订单状态：{status}" + (f"（订单尾号 {sn[-4:]}）" if sn else "") + (f"；商品：{gname}" if gname else "")
            res = {"ok": True, "tool": name, "read_only": True, "status": status,
                   "order_sn_masked": sn, "goods_name": gname, "message": msg,
                   "data_source": "订单上下文（只读）", "auth": auth}
            _audit(True, {"status": status})
            return res
        if name == "query_logistics":
            o = order if isinstance(order, dict) else {}
            info = o.get("logistics") or o.get("logisticsInfo") or o.get("express") or o.get("tracking") or ""
            if isinstance(info, dict):
                info = json.dumps(info, ensure_ascii=False)[:160]
            info = str(info or "").strip()
            if not info:
                # 从常见字段拼接只读线索（无则明确说明）
                parts = [str(o.get(k) or "") for k in ("expressCompany", "expressNo", "trackingNo") if o.get(k)]
                info = " ".join(parts).strip()
            msg = f"物流信息：{info}" if info else "暂无物流单号/轨迹信息，请以平台订单页或人工客服核实为准"
            res = {"ok": True, "tool": name, "read_only": True, "message": msg,
                   "has_tracking": bool(info), "data_source": "订单上下文（只读）", "auth": auth}
            _audit(True, {"has_tracking": bool(info)})
            return res
        if name == "product_card":
            det = ctx.get("detection") if isinstance(ctx.get("detection"), dict) else {}
            content = str(ctx.get("product_knowledge") or "").strip()[:600]
            msg = content or "暂无可展示的已审核商品卡信息，请以商品页面为准"
            res = {"ok": True, "tool": name, "read_only": True, "message": msg,
                   "product_key": str(det.get("product_key") or ""),
                   "title": str(ctx.get("product_title") or ""), "auth": auth}
            _audit(True, {"has_card": bool(content)})
            return res
        if name == "refund_status":
            o = order if isinstance(order, dict) else {}
            info = o.get("afterSalesInfo")
            if isinstance(info, dict):
                stt = info.get("status") or info.get("statusDesc") or info.get("afterSalesStatus") or "售后处理中"
            else:
                stt = "无售后/退款记录" if not info else str(info)[:60]
            msg = f"当前售后/退款状态：{stt}（只读查询，不发起退款）"
            res = {"ok": True, "tool": name, "read_only": True, "message": msg, "status": str(stt), "auth": auth}
            _audit(True, {"status": str(stt)[:40]})
            return res
        if name == "refund_request_ticket":
            # 仅登记人工核实请求：不执行资金动作、不承诺到账
            if not explicit_human_confirmation:
                return {"ok": False, "denied": True, "tool": name, "reason": "needs_human_confirmation", "auth": auth}
            msg = "已登记退款/售后核实请求，需人工客服确认后处理（不会自动发起退款或承诺到账时间）"
            res = {"ok": True, "tool": name, "read_only": True, "fund_movement": False,
                   "status": "handoff_required", "ticket_only": True, "message": msg, "auth": auth}
            _audit(True, {"ticket_only": True})
            return res
        if name in ("send_card_code_guide", "submit_card_code", "lookup_product_url", "send_text", "escalate_to_human"):
            res = {"ok": True, "tool": name, "delegated": True, "read_only": bool(auth["read_only"]),
                   "message": f"{name} 由 bot/LLM tools 层在授权后执行（pipeline 不直接发送/核销）", "auth": auth}
            _audit(True, {"delegated": True})
            if name == "escalate_to_human":
                res["handoff_required"] = True
            return res
        return {"ok": False, "tool": name, "reason": "not_implemented", "auth": auth}
    except Exception as e:
        _audit(False, {}, f"{type(e).__name__}: {e}")
        return {"ok": False, "tool": name, "error": f"{type(e).__name__}: {e}", "auth": auth}


async def execute_controlled_tool_async(*args: Any, **kwargs: Any) -> dict[str, Any]:
    providers = kwargs.get("providers") or {}
    # 支持 async provider
    if isinstance(providers, dict):
        pass
    return execute_controlled_tool(*args, **kwargs)


def tool_plan(scene: str, *, policy: dict[str, Any] | None = None, order: dict[str, Any] | None = None,
              fulfillment: str = "") -> list[dict[str, Any]]:
    """返回当前场景下各工具的授权结果（供 prompt/工具注册/审计）。"""
    out = []
    for name in TOOL_SPECS:
        auth = authorize_tool(
            name, scene=scene, policy=policy, order=order, fulfillment=fulfillment,
        )
        out.append({"tool": name, "allowed": auth["allowed"], "reason": auth["reason"],
                    "desc": TOOL_SPECS[name]["desc"], "read_only": auth["read_only"],
                    "needs_order": auth["needs_order"],
                    "needs_human_confirmation": auth["needs_human_confirmation"]})
    return out


# =====================================================================
# 工作流主链路
# =====================================================================
def _llm_configured(store: Any, settings_get: Any = None) -> bool:
    key = ""
    if store is not None:
        try:
            key = str(store.get_setting("llm.api_key") or "").strip()
        except Exception:
            key = ""
    if not key:
        try:
            from core import settings as settings_mod

            key = str(settings_mod.get("llm.api_key", "") or "").strip()
        except Exception:
            key = ""
    return bool(key)


def _resolve_use_llm(use_llm: bool | None, llm: Any, store: Any, settings_get: Any = None) -> bool:
    if use_llm is not None:
        return bool(use_llm)
    if llm is not None:
        return True
    if settings_get is not None:
        try:
            raw = settings_get("workflow.arbiter_llm_enabled", "true")
        except Exception:
            raw = "true"
        enabled = str(raw).strip().lower() in ("1", "true", "yes", "on")
    else:
        from core import settings as settings_mod

        enabled = settings_mod.get_bool("workflow.arbiter_llm_enabled", True)
    return bool(enabled and _llm_configured(store, settings_get))


def _recent(store: Any, uid: str, limit: int = 20) -> list[dict[str, Any]]:
    if store is None:
        return []
    try:
        return [dict(r) for r in store.list_chat_messages_recent(uid, limit=limit)]
    except Exception:
        return []


def _kb_item_answer(item: dict[str, Any]) -> str:
    pb = item.get("answer_playbook") or {}
    ans = str(pb.get("answer") or item.get("answer") or "").strip()
    if ans:
        return ans
    steps = [str(s).strip() for s in (pb.get("steps") or []) if str(s).strip()]
    return "；".join(steps[:2])


def _guard_ctx(
    text: str, *, kb_ctx: str, product_block: str, extra_ground: Any, last_sent: str,
    max_len: int, is_ai_question: bool,
) -> dict[str, Any]:
    return {
        "grounding": "\n".join(x for x in (text, kb_ctx, product_block, extra_ground if isinstance(extra_ground, str) else "", last_sent) if x),
        "last_sent": last_sent,
        "latest_message": text,
        "max_len": max_len,
        "is_ai_question": is_ai_question,
    }


def _is_ai_question(text: str) -> bool:
    return bool(guard_mod.AI_QUESTION_RE.search(str(text or "")))


async def _call_maybe_async(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        res = await res
    return res


async def _send_text(send: Callable[..., Any] | None, text: str, *, uid: str, meta: dict[str, Any]) -> dict[str, Any]:
    if send is None:
        return {"ok": True, "sent": False, "dry_run": True, "message_id": "", "error": "no_sender"}
    try:
        sig = inspect.signature(send)
        params = list(sig.parameters.values())
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        if accepts_kw or len(params) >= 2:
            res = await _call_maybe_async(send, text, uid=uid, meta=meta)
        else:
            res = await _call_maybe_async(send, text)
        if isinstance(res, dict):
            return {
                "ok": bool(res.get("ok", True)), "sent": bool(res.get("sent", res.get("ok", True))),
                "message_id": str(res.get("message_id") or ""), "error": str(res.get("error") or ""),
            }
        ok = bool(res) if res is not None else True
        return {"ok": ok, "sent": ok, "message_id": "", "error": "" if ok else "send_returned_false"}
    except Exception as e:
        return {"ok": False, "sent": False, "message_id": "", "error": f"{type(e).__name__}: {e}"}


def _receipt(
    store: Any, uid: str, msg_id: str, *, ok: bool, sent: bool, message_id: str = "",
    attempts: int = 1, error: str = "", via: str = "pipeline", extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rec = {
        "ok": bool(ok), "sent": bool(sent), "message_id": str(message_id or ""),
        "attempts": int(attempts), "error": str(error or "")[:200], "via": via,
        "incoming_msg_id": str(msg_id), "ts": int(time.time()),
    }
    if extra:
        rec.update(extra)
    if store is not None:
        try:
            store.log_action(uid=uid, stage="receipt", tool="receipt", payload=rec, success=bool(ok))
        except Exception:
            pass
    return rec


async def run_pipeline(
    event: Any,
    *,
    store: Any = None,
    context: dict[str, Any] | None = None,
    llm: Any = None,
    use_llm: bool | None = None,
    generator: Callable[..., Any] | None = None,
    send: Callable[..., Any] | None = None,
    feishu_sender: Any = None,
    webhook: str | None = None,
    now: datetime | None = None,
    settings_get: Any = None,
    providers: dict[str, Callable[..., Any]] | None = None,
    source: str | None = None,
    origin: str = "real",
    simulation: bool = False,
) -> dict[str, Any]:
    """工作流 v2 主入口（异步）。测试可注入假 arbiter LLM / generator / send / providers。"""
    s = _resolve_store(store)
    ctx = dict(context or {})
    run_origin = normalize_data_origin(origin, "real")
    bound_product_key = str(ctx.get("bound_product_key") or "")
    trace: list[str] = []
    result: dict[str, Any] = {
        "ok": True, "status": "", "action": "", "scene": "", "text": "", "sent": False,
        "llm_called": False, "llm_used": False, "redeemed": False, "needs_human": False,
        "trace": trace, "events": [], "receipt": None, "handoff": None, "guard": None,
        "fastlane": None, "policy": None, "arbiter": None, "detection": None, "intent": None,
        "rag": None, "tools": [], "state": None, "skipped": False,
    }

    def _evt(name: str, **kwargs: Any) -> None:
        result["events"].append({"stage": name, **kwargs})
        trace.append(name)

    ev = normalize_event(event, source=source)
    uid, msg_id, text = ev["uid"], ev["msg_id"], ev["content"]
    result["uid"] = uid
    result["msg_id"] = msg_id
    result["source"] = ev["event_source"]
    if not uid:
        result.update(ok=False, status="invalid_event", action="drop", error="missing_uid")
        return result
    _evt("normalize", msg_id=msg_id, uid=uid, source=ev["event_source"])

    # 1) 测试会话隔离：不在名单 → 直接丢弃（不落库/不 LLM/不发送/不核销/不推进游标）
    if not simulation and test_mode_denies(uid, "event"):
        result.update(status="skipped_test_mode", action="skipped", skipped=True,
                      sent=False, llm_called=False, redeemed=False)
        _evt("test_mode_skipped", uid=uid)
        return result

    # 2) 非买家/echo 过滤
    if ev["role"] != "user" or (ev.get("from_uid") and str(ev["from_uid"]) != str(uid)):
        result.update(status="ignored_echo", action="ignore")
        _evt("ignored_echo")
        return result

    # 3) 同 uid 串行 + 事件幂等
    async with session_serial(uid):
        if _already_processed(s, uid, msg_id):
            result.update(status="duplicate", action="skip_duplicate")
            _evt("duplicate_skipped", msg_id=msg_id)
            return result
        if s is not None and not _claim_event(s, ev):
            result.update(status="duplicate", action="skip_duplicate")
            _evt("duplicate_skipped", msg_id=msg_id)
            return result
        _evt("event_claimed", msg_id=msg_id)

        if s is not None:
            try:
                s.upsert_chat_message(
                    msg_id=msg_id, uid=uid, role="user", content=text,
                    msg_type=int(ctx.get("msg_type") or 0), ts=int(ev["ts"]), raw=ev.get("raw") or {},
                )
            except Exception:
                pass

        order = ctx.get("order") if isinstance(ctx.get("order"), dict) else None
        goods_id = str(ctx.get("goods_id") or "").strip()
        if not goods_id and order:
            g = order.get("orderGoodsList") or {}
            if isinstance(g, list):
                g = g[0] if g else {}
            goods_id = str((g or {}).get("goodsId") or "").strip()
        sku_id = str(ctx.get("sku_id") or "").strip()
        redeemed = ctx.get("redeemed")
        if redeemed is None and order:
            try:
                from core import stage as stage_mod

                redeemed = bool(stage_mod.is_redeemed(order))
            except Exception:
                redeemed = False
        result["redeemed"] = bool(redeemed)

        kb: dict[str, Any] = {}
        try:
            from . import service as ks

            _user_text = text
            kb = ks.build_corpus_context(
                _user_text, goods_id=goods_id, sku_id=sku_id, store=s, order=order,
                max_items=6, max_chars=1800,
                origin=run_origin, loaded_only=True, bound_product_key=bound_product_key,
                strict_intent=True,
            ) if s is not None else {}
        except Exception:
            kb = {}
        det = kb.get("detection") if isinstance(kb.get("detection"), dict) else {}
        intent = kb.get("intent") if isinstance(kb.get("intent"), dict) else {}
        intent_key = str(intent.get("intent_key") or "")
        ck = str(det.get("category_key") or "") if det.get("identified") and not det.get("ambiguous") else ""
        pk = str(det.get("product_key") or "") if det.get("identified") and not det.get("ambiguous") else ""
        fulfillment = str(kb.get("fulfillment") or "")
        if not fulfillment and s is not None:
            try:
                fulfillment = policy_mod.resolve_fulfillment(
                    text, order=order, category_key=ck, product_key=pk, store=s,
                    origin=run_origin, loaded_only=True,
                )
            except Exception:
                fulfillment = ""
        kb_ctx = str(kb.get("context") or "")
        product_block = str(kb.get("product_knowledge") or "")
        items = list(kb.get("items") or [])
        result["detection"] = det
        result["intent"] = {"intent_key": intent_key, "confidence": intent.get("confidence"), "reason": intent.get("reason")}
        result["rag"] = {
            "items": [{"scope": i.get("scope"), "category_key": i.get("category_key"),
                       "product_key": i.get("product_key"), "intent_key": i.get("intent_key"),
                       "entry_id": i.get("entry_id") or i.get("id")} for i in items],
            "has_product_knowledge": bool(product_block), "context_chars": len(kb_ctx),
            "trace": kb.get("trace") or [],
        }
        _evt("rag", items=len(items), category=ck, product=pk, fulfillment=fulfillment or "")

        history = _recent(s, uid, 20)
        last_sent = ""
        for h in reversed(history):
            if str(h.get("role")) == "mall_cs":
                last_sent = str(h.get("content") or "")
                break

        pol_ctx = {
            "order": order, "redeemed": redeemed, "category_key": ck, "product_key": pk,
            "fulfillment": fulfillment, "store": s,
            "origin": run_origin, "loaded_only": True, "bound_product_key": bound_product_key,
        }
        try:
            policy = policy_mod.decide_policy(text, pol_ctx, store=s) if s is not None else policy_mod.evaluate(
                text, order=order, redeemed=redeemed, fulfillment=fulfillment,
                category_key=ck, product_key=pk,
            )
        except Exception:
            policy = policy_mod.evaluate(
                text, order=order, redeemed=redeemed, fulfillment=fulfillment,
                category_key=ck, product_key=pk, store=None,
            )
        result["policy"] = policy
        _evt("policy", category=policy.get("category"), rules=policy.get("matched_rules"))

        arb_ctx = {
            "uid": uid, "order": order, "goods_id": goods_id, "sku_id": sku_id,
            "category_key": ck, "product_key": pk, "fulfillment": fulfillment,
            "redeemed": redeemed, "history": history, "history_summary": "",
            "store": s, "source_refs": [f"msg:{msg_id}"],
        }
        use_llm_eff = _resolve_use_llm(use_llm, llm, s, settings_get)
        timeout_s = None
        try:
            from core import settings as settings_mod

            timeout_s = settings_mod.get_float("workflow.arbiter_timeout_s", 8.0)
        except Exception:
            timeout_s = 8.0

        from . import arbiter as arbiter_mod

        async def _arbitrate() -> dict[str, Any]:
            result["llm_called"] = result["llm_called"] or bool(use_llm_eff)
            v = arbiter_mod.adjudicate_boundary(
                text, arb_ctx, llm=llm, use_llm=use_llm_eff, store=s, timeout_s=timeout_s,
                origin=run_origin, loaded_only=True, bound_product_key=bound_product_key,
                audit=not simulation,
            )
            result["llm_used"] = result["llm_used"] or bool(v.get("llm_used"))
            result["arbiter"] = v
            _evt("arbiter", action=v.get("action"), fallback=v.get("fallback"),
                 llm_used=v.get("llm_used"), rules=v.get("matched_rule_ids"))
            return v

        # 低置信阈值 / 连续未解决阈值 / 输出校验参数
        try:
            from core import settings as settings_mod

            low_conf_thr = settings_mod.get_float("workflow.low_confidence_threshold", 0.35)
            unresolved_thr = max(1, settings_mod.get_int("workflow.unresolved_threshold", 2))
            max_len = max(20, settings_mod.get_int("workflow.reply_max_len", 120))
            guard_enabled = settings_mod.get_bool("workflow.output_guard_enabled", True)
            low_conf_action = (settings_mod.get("workflow.low_confidence_action", "clarify") or "clarify").strip().lower()
            max_retries = max(0, min(2, settings_mod.get_int("workflow.llm_max_retries", 1)))
        except Exception:
            low_conf_thr, unresolved_thr, max_len = 0.35, 2, 120
            guard_enabled, low_conf_action, max_retries = True, "clarify", 1
        st = handoff_mod.get_workflow_state(s, uid) if s is not None else {"unresolved_count": 0, "last_scene": "", "last_intent": ""}
        prev_unresolved = int(st.get("unresolved_count") or 0)
        result["state_before"] = dict(st)
        ck_ident = bool(ck or pk)

        async def _finish_state(*, unresolved: bool, scene: str) -> dict[str, Any]:
            nonlocal prev_unresolved
            if s is None:
                return dict(st)
            n = prev_unresolved + 1 if unresolved else 0
            new_st = handoff_mod.update_workflow_state(
                s, uid, unresolved_count=n, last_scene=scene,
                last_intent=intent_key, last_msg_id=msg_id,
            )
            prev_unresolved = n
            result["state"] = new_st
            return new_st

        async def _send_and_receipt(
            candidate: str, *, via: str, stage: str, attempts: int = 1,
        ) -> dict[str, Any]:
            meta = {"uid": uid, "scene": result.get("scene", ""), "via": via, "msg_id": msg_id}
            send_res = await _send_text(send, candidate, uid=uid, meta=meta)
            rec = _receipt(
                s, uid, msg_id, ok=bool(send_res.get("ok")), sent=bool(send_res.get("sent")),
                message_id=str(send_res.get("message_id") or ""), attempts=attempts,
                error=str(send_res.get("error") or ""), via=via,
                extra={"scene": result.get("scene", ""), "chars": len(candidate)},
            )
            result["receipt"] = rec
            result["sent"] = bool(send_res.get("sent"))
            if send_res.get("ok"):
                if s is not None:
                    try:
                        s.upsert_chat_message(
                            msg_id=f"out_{msg_id}", uid=uid, role="mall_cs", content=candidate,
                            msg_type=0, ts=int(time.time()), raw={"via": via, "scene": result.get("scene", "")},
                        )
                    except Exception:
                        pass
                    # via=handoff 的 escalate 由 _do_handoff 落库（含 handoff_id），这里不重复记
                    if via != "handoff":
                        try:
                            s.log_action(
                                uid=uid, stage=stage or "workflow",
                                tool="llm_reply" if via == "llm" else "fastlane_reply",
                                payload={
                                    "ok": True, "reply": candidate, "text": candidate, "via": via,
                                    "incoming_msg_id": msg_id, "scene": result.get("scene", ""),
                                    "llm_used": bool(result.get("llm_used")), "receipt": rec,
                                },
                                success=True,
                            )
                        except Exception:
                            pass
                try:
                    s.upsert_conv_state(uid=uid, last_msg_id=msg_id, last_active_ts=int(time.time()))
                except Exception:
                    pass
            _evt("send_receipt", ok=bool(send_res.get("ok")), sent=bool(send_res.get("sent")), via=via)
            return rec

        async def _do_handoff(
            *,
            reason: str,
            action: str,
            scene: str,
            soothing: str,
            attempted: list[str],
            need_human_do: str,
            unresolved_reason: str = "",
            extra_slots: dict[str, Any] | None = None,
            guard_violations: list[str] | None = None,
        ) -> dict[str, Any]:
            result["needs_human"] = True
            result["action"] = action
            result["status"] = "handoff"
            result["scene"] = scene
            if guard_violations:
                result["guard"] = dict(result.get("guard") or {}, violations=guard_violations)
            text_out = str(soothing or SAFE_HANDOFF_TEXT).strip() or SAFE_HANDOFF_TEXT
            # 安抚话术也过校验（不承诺/不泄露）；失败则用确定性安全模板
            if guard_enabled:
                gv = guard_mod.validate_output(
                    text_out, {"latest_message": text, "max_len": max_len,
                               "is_ai_question": _is_ai_question(text)},
                    max_len=max_len, grounding=f"{text_out}\n{text}", is_ai_question=_is_ai_question(text),
                )
                if not gv["ok"]:
                    text_out = guard_mod.pick_safe_reply(gv["violations"], is_ai_question=_is_ai_question(text))
            result["text"] = text_out
            # 发送安抚话术 + 回执（发送失败不影响本地工单落库）
            rec = await _send_and_receipt(text_out, via="handoff", stage="handoff")
            result["receipt"] = rec
            recent = [{"role": h.get("role"), "content": h.get("content")} for h in history[-6:]]
            product = {"product_key": pk, "title": str((det.get("matched_profile") or {}).get("title") or "")
                       if isinstance(det.get("matched_profile"), dict) else "",
                       "category_key": ck}
            hs = handoff_mod.build_handoff(
                uid, scene=scene, intent=intent_key, product=product, order=order,
                reason=reason, unresolved_reason=unresolved_reason or reason,
                summary="", recent_messages=recent, attempted_actions=attempted,
                need_human_do=need_human_do, source=ev["event_source"],
                latest_text=text, extra_slots=extra_slots,
            )
            if rec.get("sent"):
                hs["slots"]["attempted_actions"] = list(dict.fromkeys(hs["slots"].get("attempted_actions", []) + ["安抚话术已发送"]))
            saved = handoff_mod.save_handoff(
                s, hs, feishu_sender=feishu_sender, webhook=webhook,
                feishu_enabled=ctx.get("feishu_enabled"),
            )
            result["handoff"] = {
                "id": saved.get("id"), "payload": saved.get("payload"),
                "feishu_sent": saved.get("feishu_sent"), "feishu_text": saved.get("feishu_text"),
            }
            if s is not None:
                try:
                    s.log_action(
                        uid=uid, stage="handoff", tool="escalate",
                        payload={
                            "reason": reason, "reply": text_out, "text": text_out,
                            "incoming_msg_id": msg_id, "handoff_id": saved.get("id"),
                            "scene": scene, "action": action,
                        },
                        success=True,
                    )
                except Exception:
                    pass
            await _finish_state(unresolved=False, scene=scene)
            _evt("handoff_done", id=saved.get("id"), reason=reason, feishu_sent=saved.get("feishu_sent"))
            return result

        # 4) 边界判定：确定性 policy 非 allow / requires_handoff → arbiter 动态判定 → 转人工
        if det.get("cross_product"):
            return await _do_handoff(
                reason="跨商品边界:" + str(det.get("reason") or "文本指向其它商品")[:160],
                action="escalate", scene=str(result.get("scene") or "presale"),
                soothing=CROSS_PRODUCT_HANDOFF_TEXT,
                attempted=["product_binding", "policy", "handoff"],
                need_human_do="确认客户要咨询的商品；不要引用其它商品问答",
                unresolved_reason="绑定商品与文本提及商品不一致",
                extra_slots={
                    "bound_product_key": str(det.get("bound_product_key") or bound_product_key),
                    "mentioned_products": [str(c.get("product_key") or "") for c in det.get("cross_product_candidates") or []],
                },
            )
        if str(policy.get("category") or "allow") != "allow" or policy.get("requires_handoff"):
            verdict = await _arbitrate()
            v_action = str(verdict.get("action") or "escalate")
            if v_action in ("review", "escalate", "block") or verdict.get("need_human"):
                deterministic = verdict.get("deterministic") or {}
                soothing = ""
                if v_action == "escalate" and (verdict.get("honesty") or deterministic.get("honesty")):
                    soothing = str(deterministic.get("suggested_reply") or policy.get("suggested_reply") or "")
                if not soothing:
                    soothing = str(deterministic.get("suggested_reply") or policy.get("suggested_reply") or SAFE_HANDOFF_TEXT)
                if v_action == "block" and not (deterministic.get("honesty")):
                    soothing = str(policy.get("suggested_reply") or deterministic.get("suggested_reply") or SAFE_HANDOFF_TEXT)
                if v_action == "escalate" and verdict.get("honesty"):
                    from .baseline_rules import HONEST_AI_REPLY

                    soothing = HONEST_AI_REPLY
                reason = "; ".join(str(x) for x in (verdict.get("reasons") or [])[:2]) or (
                    f"边界策略[{v_action}]:{','.join(verdict.get('matched_rule_ids') or [])}"
                )
                return await _do_handoff(
                    reason=reason[:200], action=v_action, scene="aftersale",
                    soothing=soothing, attempted=["policy", "arbiter"],
                    need_human_do=("人工核实并接管处理；触发规则: " + ",".join(verdict.get("matched_rule_ids") or policy.get("matched_rules") or [])),
                    extra_slots={"matched_rule_ids": list(verdict.get("matched_rule_ids") or []),
                                 "policy_category": policy.get("category")},
                )
            # 仅 allow 且无需人工 → 继续

        # 5) 快通道（营业时间/夜间模式/已审核 FAQ/关键词）；命中也要 policy allow + 输出校验
        try:
            from core import settings as settings_mod

            fastlane_enabled = settings_mod.get_bool("workflow.fastlane_enabled", True)
        except Exception:
            fastlane_enabled = True
        if fastlane_enabled:
            fl = fastlane_mod.match_fastlane(
                text, store=s, category_key=ck, product_key=pk, order=order,
                redeemed=redeemed, fulfillment=fulfillment, now=now,
                settings_get=settings_get, policy=policy, extra_grounding=kb_ctx,
                origin=run_origin, loaded_only=True,
            )
            result["fastlane"] = {k: v for k, v in fl.items() if k not in ("grounding", "policy", "availability")}
            if fl.get("availability"):
                result["fastlane"]["availability"] = fl["availability"]
            _evt("fastlane", matched=fl.get("matched"), action=fl.get("action"),
                 match_type=fl.get("match_type"), score=fl.get("score"))
            if fl.get("blocked_by_policy"):
                # 答案触发边界/不确定 → 走 arbiter
                verdict = await _arbitrate()
                v_action = str(verdict.get("action") or "escalate")
                if v_action != "allow" or verdict.get("need_human"):
                    det_pol = verdict.get("deterministic") or {}
                    soothing = str(det_pol.get("suggested_reply") or policy.get("suggested_reply") or SAFE_HANDOFF_TEXT)
                    if verdict.get("honesty"):
                        from .baseline_rules import HONEST_AI_REPLY

                        soothing = HONEST_AI_REPLY
                    return await _do_handoff(
                        reason="; ".join(str(x) for x in (verdict.get("reasons") or [])[:2]) or "fastlane_answer_boundary",
                        action=v_action, scene="aftersale", soothing=soothing,
                        attempted=["policy", "fastlane", "arbiter"],
                        need_human_do="人工核实并接管处理",
                        extra_slots={"matched_rule_ids": list(verdict.get("matched_rule_ids") or [])},
                    )
            elif fl.get("matched") and fl.get("action") == "handoff":
                return await _do_handoff(
                    reason=str(fl.get("reason") or "非工作时间仅转人工")[:200],
                    action="escalate", scene="aftersale",
                    soothing=str(fl.get("text") or SAFE_HANDOFF_TEXT),
                    attempted=["policy", "fastlane"], need_human_do="非工作时段人工回复",
                    extra_slots={"off_hours": True},
                )
            elif fl.get("matched") and fl.get("action") == "reply":
                cand = str(fl.get("text") or "")
                gctx = _guard_ctx(
                    text, kb_ctx=kb_ctx, product_block=product_block,
                    extra_ground=fl.get("grounding") or "", last_sent=last_sent,
                    max_len=max_len, is_ai_question=_is_ai_question(text),
                )
                gv = guard_mod.validate_output(cand, gctx, max_len=max_len) if guard_enabled else {"ok": True, "violations": [], "action": "send"}
                result["guard"] = gv
                if s is not None:
                    try:
                        s.log_action(uid=uid, stage="output_guard", tool="output_guard",
                                     payload={"ok": gv["ok"], "violations": gv["violations"],
                                              "attempts": 1, "via": "fastlane"},
                                     success=gv["ok"])
                    except Exception:
                        pass
                _evt("output_guard", ok=gv["ok"], violations=gv["violations"])
                if not gv["ok"]:
                    return await _do_handoff(
                        reason=f"快通道输出校验失败:{','.join(gv['violations'])}", action="escalate",
                        scene="presale", soothing=guard_mod.pick_safe_reply(gv["violations"], is_ai_question=_is_ai_question(text)),
                        attempted=["policy", "fastlane", "output_guard"],
                        need_human_do="人工核实并回复", guard_violations=gv["violations"],
                    )
                rec = await _send_and_receipt(cand, via="fastlane", stage="fastlane")
                result["status"] = "fastlane_reply"
                result["action"] = "reply"
                result["scene"] = scenes_mod.route_scene(
                    text, order=order, policy=policy, detection=det,
                    intent_key=intent_key, redeemed=redeemed,
                ).get("scene", "presale")
                result["text"] = cand
                if s is not None:
                    s.log_action(uid=uid, stage="fastlane", tool="fastlane",
                                 payload={"entry_id": fl.get("entry_id"), "scope": fl.get("scope"),
                                          "match_type": fl.get("match_type"), "score": fl.get("score"),
                                          "incoming_msg_id": msg_id},
                                 success=True)
                if not rec.get("ok"):
                    return await _do_handoff(
                        reason="发送失败", action="escalate", scene=result["scene"],
                        soothing=SAFE_HANDOFF_TEXT, attempted=["fastlane", "send"],
                        need_human_do="检查发送通道并人工回复",
                    )
                await _finish_state(unresolved=False, scene=result["scene"])
                return result

        # 6) 场景路由
        scene_info = scenes_mod.route_scene(
            text, order=order, policy=policy, detection=det,
            intent_key=intent_key, redeemed=redeemed,
        )
        scene = str(scene_info.get("scene") or "presale")
        result["scene_info"] = scene_info
        result["scene"] = scene
        _evt("scene_route", scene=scene, confidence=scene_info.get("confidence"))

        # 7) 低置信/歧义：不误答（澄清→连续未解决转人工；可配置直接转人工）
        det_identified = bool(det.get("identified"))
        det_conf = float(det.get("confidence") or 0.0)
        low_conf = bool(
            (det_identified and det_conf < low_conf_thr)
            or det.get("ambiguous")
            or (not det_identified and not det.get("unknown") and det_conf < low_conf_thr and bool(det.get("candidates")))
        )
        if low_conf:
            _evt("low_confidence", confidence=det_conf, threshold=low_conf_thr)
            if low_conf_action == "handoff":
                return await _do_handoff(
                    reason=f"商品识别低置信({det_conf:.2f})", action="escalate", scene=scene,
                    soothing=SAFE_HANDOFF_TEXT, attempted=["policy", "scene_route", "detect"],
                    need_human_do="人工确认商品后回复", unresolved_reason="低置信识别",
                )
            n = prev_unresolved + 1
            if n >= unresolved_thr:
                return await _do_handoff(
                    reason=f"连续 {n} 轮未解决（低置信澄清）", action="escalate", scene=scene,
                    soothing=SAFE_HANDOFF_TEXT, attempted=["policy", "clarify"] + (["clarify"] * (n - 1)),
                    need_human_do="人工确认商品/问题后回复", unresolved_reason="低置信+连续未解决",
                )
            gctx = _guard_ctx(text, kb_ctx=kb_ctx, product_block=product_block, extra_ground="",
                              last_sent=last_sent, max_len=max_len, is_ai_question=False)
            gv = guard_mod.validate_output(SAFE_CLARIFY_TEXT, gctx, max_len=max_len) if guard_enabled else {"ok": True, "violations": []}
            result["guard"] = gv
            if not gv["ok"]:
                return await _do_handoff(
                    reason="澄清模板校验失败", action="escalate", scene=scene,
                    soothing=SAFE_HANDOFF_TEXT, attempted=["policy", "clarify"],
                    need_human_do="人工核实商品后回复", guard_violations=gv["violations"],
                )
            rec = await _send_and_receipt(SAFE_CLARIFY_TEXT, via="clarify", stage="clarify")
            result["status"] = "clarify"
            result["action"] = "clarify"
            result["text"] = SAFE_CLARIFY_TEXT
            if s is not None:
                s.log_action(uid=uid, stage="clarify", tool="clarify",
                             payload={"reason": "low_confidence", "incoming_msg_id": msg_id,
                                      "confidence": det_conf, "threshold": low_conf_thr},
                             success=True)
            await _finish_state(unresolved=True, scene=scene)
            if not rec.get("ok"):
                return await _do_handoff(
                    reason="澄清发送失败", action="escalate", scene=scene,
                    soothing=SAFE_HANDOFF_TEXT, attempted=["clarify", "send"],
                    need_human_do="检查发送通道并人工回复",
                )
            return result

        # 售后场景：即使 policy allow 未命中（例如一般保修/维修词），也转人工
        if scene == "aftersale":
            return await _do_handoff(
                reason="售后场景需人工处理", action="escalate", scene=scene,
                soothing=str(policy.get("suggested_reply") or SAFE_HANDOFF_TEXT),
                attempted=["policy", "arbiter", "scene_route"],
                need_human_do="人工客服核实售后/退款/投诉诉求", unresolved_reason="售后场景",
            )

        # 8) 未命中快通道：LLM 动态边界判定（主路径；无 key/失败 fallback）
        verdict = await _arbitrate()
        v_action = str(verdict.get("action") or "allow")
        if v_action != "allow" or verdict.get("need_human"):
            det_pol = verdict.get("deterministic") or {}
            soothing = str(det_pol.get("suggested_reply") or policy.get("suggested_reply") or SAFE_HANDOFF_TEXT)
            if verdict.get("honesty"):
                from .baseline_rules import HONEST_AI_REPLY

                soothing = HONEST_AI_REPLY
            return await _do_handoff(
                reason="; ".join(str(x) for x in (verdict.get("reasons") or [])[:2]) or (
                    "边界判定:" + ",".join(verdict.get("matched_rule_ids") or [])
                ),
                action=v_action or "escalate", scene=scene, soothing=soothing,
                attempted=["policy", "arbiter", "fastlane_miss"],
                need_human_do="人工核实并接管处理",
                extra_slots={"matched_rule_ids": list(verdict.get("matched_rule_ids") or [])},
            )

        # 9) 组装工具计划 + RAG prompt，生成候选 + 受控工具
        plan = tool_plan(scene, policy=policy, order=order, fulfillment=fulfillment)
        result["tool_plan"] = plan
        allowed_tools = [t["tool"] for t in plan if t["allowed"]]
        _evt("tool_plan", allowed=allowed_tools)

        grounding_base = "\n".join(x for x in (
            kb_ctx, product_block,
            " ".join(_kb_item_answer(i) for i in items[:3]),
        ) if x)
        tool_grounds: list[str] = []
        attempts = 0
        candidate: Any = None
        llm_error = ""

        def _build_prompt(extra_note: str = "") -> str:
            return (
                "你是电商店铺的统一客服 Agent。请只输出给客户看的自然中文回复，"
                "或输出 JSON {\"text\":\"...\",\"tool_calls\":[{\"name\":\"...\",\"args\":{...}}]}。\n"
                f"场景: {scene} | 商品: {pk or '(未识别)'} | 类别: {ck or '(未识别)'} | 履约: {fulfillment or '通用'}\n"
                f"可授权工具: {', '.join(allowed_tools) or '(无)'}\n"
                "要求: 只依据【已审核知识】事实；不得编造价格/库存/时效/效果承诺；不得冒充真人；"
                "不得执行改价/退款/资金动作；不确定就如实说明并转人工；回复简短口语化。\n"
                f"【已审核知识】\n{grounding_base[:1800] or '(暂无已审核命中)'}\n"
                f"客户消息: {text[:400]}\n"
                + (f"补充要求: {extra_note}\n" if extra_note else "")
            )

        top_rag_answer = next((_kb_item_answer(i) for i in items if _kb_item_answer(i)), "")
        if generator is None:
            candidate = {"text": top_rag_answer, "tool_calls": []} if top_rag_answer else None
        else:
            for attempt_i in range(max_retries + 1):
                attempts = attempt_i + 1
                result["llm_called"] = True
                try:
                    prompt = _build_prompt("" if attempt_i == 0 else _RETRY_NOTE)
                    raw = await _call_maybe_async(generator, prompt, {"context": ctx, "scene": scene, "kb": kb})
                    break
                except Exception as e:
                    raw = None
                    llm_error = f"{type(e).__name__}: {e}"[:160]
            else:
                raw = None
            if raw is None and llm_error:
                return await _do_handoff(
                    reason=f"模型生成失败:{llm_error}", action="escalate", scene=scene,
                    soothing=SAFE_HANDOFF_TEXT, attempted=["policy", "arbiter", "generate"],
                    need_human_do="人工回复客户（模型/系统异常）",
                )
            if isinstance(raw, dict):
                candidate = raw
            elif isinstance(raw, str):
                stripped = raw.strip()
                if stripped.startswith("{"):
                    try:
                        obj = json.loads(stripped)
                        candidate = obj if isinstance(obj, dict) else {"text": raw}
                    except Exception:
                        candidate = {"text": raw}
                else:
                    candidate = {"text": raw}
            else:
                candidate = {"text": "" if raw is None else str(raw)}
            result["llm_used"] = result["llm_used"] or bool(raw is not None)

        # 处理受控工具调用
        cand = candidate if isinstance(candidate, dict) else {"text": str(candidate or "")}
        tool_calls = cand.get("tool_calls") or []
        denied_tools: list[str] = []
        failed_tools: list[str] = []
        tool_hint = ""
        for call in tool_calls[:4]:
            if not isinstance(call, dict):
                continue
            tname = str(call.get("name") or "")
            targs = call.get("args") if isinstance(call.get("args"), dict) else {}
            tctx = dict(ctx)
            tctx.update({"detection": det, "product_knowledge": product_block, "kb": kb})
            tres = execute_controlled_tool(
                tname, targs, store=s, uid=uid, scene=scene, policy=policy, order=order,
                fulfillment=fulfillment,
                explicit_human_confirmation=bool(call.get("explicit_human_confirmation")),
                providers=providers, context=tctx,
                bypass_test_mode=simulation,
            )
            result["tools"].append({"name": tname, "ok": bool(tres.get("ok")),
                                    "denied": bool(tres.get("denied")), "reason": tres.get("reason") or tres.get("error") or ""})
            if tres.get("denied"):
                denied_tools.append(f"{tname}:{tres.get('reason')}")
            elif not tres.get("ok"):
                failed_tools.append(f"{tname}:{tres.get('error') or tres.get('reason') or 'failed'}")
            else:
                for k in ("message", "result"):
                    if tres.get(k):
                        tool_grounds.append(str(tres[k]))
                if tres.get("handoff_required"):
                    denied_tools.append(f"{tname}:handoff_required")
                if not str(cand.get("text") or "").strip() and tres.get("message"):
                    cand["text"] = str(tres["message"])
        if tool_grounds:
            grounding_base = grounding_base + "\n" + "\n".join(tool_grounds)
            tool_hint = "\n".join(tool_grounds)
        _evt("controlled_tools", calls=len(tool_calls), denied=denied_tools, failed=failed_tools)

        if denied_tools or failed_tools:
            reason = "工具执行失败/越权拒绝: " + "; ".join((denied_tools + failed_tools)[:3])
            return await _do_handoff(
                reason=reason[:200], action="escalate", scene=scene, soothing=SAFE_HANDOFF_TEXT,
                attempted=["policy", "arbiter", "tools"],
                need_human_do="人工核实并处理工具失败/越权请求",
                extra_slots={"denied_tools": denied_tools, "failed_tools": failed_tools},
            )

        cand_text = str(cand.get("text") or "").strip()
        # 9b) 输出校验（含一次安全重试）
        max_attempts_guard = 1 + max_retries
        guard_res: dict[str, Any] = {}
        final_text = cand_text
        guard_attempts = 0
        while True:
            guard_attempts += 1
            gctx = _guard_ctx(
                text, kb_ctx=kb_ctx, product_block=product_block, extra_ground=grounding_base + "\n" + tool_hint,
                last_sent=last_sent, max_len=max_len, is_ai_question=_is_ai_question(text),
            )
            guard_res = guard_mod.validate_output(final_text, gctx, max_len=max_len) if guard_enabled else {
                "ok": True, "violations": [], "reasons": [], "action": "send", "text": final_text,
            }
            if guard_res["ok"]:
                break
            if guard_attempts <= max_retries and generator is not None and generator is not None:
                # 一次安全重试（只重试非硬阻断的违规；AI 身份/价格幻觉/泄露等直接安全兜底）
                if any(v in ("price_hallucination", "secret_leak", "ai_identity", "refund_promise",
                             "compensation_promise", "price_absolute", "effect_promise") for v in guard_res["violations"]):
                    break
                try:
                    raw2 = await _call_maybe_async(generator, _build_prompt(_RETRY_NOTE), {"context": ctx, "scene": scene, "kb": kb})
                    if isinstance(raw2, dict):
                        final_text = str(raw2.get("text") or "").strip()
                    elif raw2 is not None:
                        final_text = str(raw2).strip()
                    else:
                        final_text = ""
                    continue
                except Exception:
                    break
            break
        result["guard"] = {k: guard_res.get(k) for k in ("ok", "violations", "reasons", "action", "length", "max_len")}
        if s is not None:
            try:
                s.log_action(uid=uid, stage="output_guard", tool="output_guard",
                             payload={"ok": guard_res["ok"], "violations": guard_res["violations"],
                                      "attempts": guard_attempts, "via": "llm"},
                             success=guard_res["ok"])
            except Exception:
                pass
        _evt("output_guard", ok=guard_res["ok"], violations=guard_res["violations"], attempts=guard_attempts)

        if not guard_res["ok"]:
            viol = list(guard_res["violations"])
            safe_text = guard_mod.pick_safe_reply(viol, is_ai_question=_is_ai_question(text))
            reason = "输出校验失败: " + ",".join(viol[:5])
            if s is not None:
                try:
                    s.log_action(uid=uid, stage="guard_fail", tool="guard_fail",
                                 payload={"violations": viol, "incoming_msg_id": msg_id},
                                 success=True)
                except Exception:
                    pass
            return await _do_handoff(
                reason=reason, action="escalate", scene=scene, soothing=safe_text,
                attempted=["policy", "arbiter", "generate", "output_guard"],
                need_human_do="人工核实后回复客户（生成内容未通过输出校验）",
                guard_violations=viol, unresolved_reason="output_guard_failed",
            )
        final_text = str(guard_res.get("text") or final_text).strip()
        if not final_text:
            return await _do_handoff(
                reason="空回复/无可用答案", action="escalate", scene=scene, soothing=SAFE_HANDOFF_TEXT,
                attempted=["policy", "arbiter", "generate", "output_guard"],
                need_human_do="人工回复客户", unresolved_reason="empty_candidate",
            )

        # 10) 发送 + 回执
        rec = await _send_and_receipt(
            final_text, via="llm" if generator is not None else "rag", stage=scene, attempts=attempts,
        )
        if not rec.get("ok"):
            return await _do_handoff(
                reason=f"发送失败:{rec.get('error')}", action="escalate", scene=scene,
                soothing=SAFE_HANDOFF_TEXT, attempted=["policy", "arbiter", "generate", "send"],
                need_human_do="检查发送通道并人工回复客户", unresolved_reason="send_failed",
            )
        result["status"] = "replied_llm" if generator is not None else "rag_reply"
        result["action"] = "allow"
        result["text"] = final_text
        result["rag_used"] = bool(kb_ctx)
        await _finish_state(unresolved=False, scene=scene)
        _evt("done", status=result["status"], sent=bool(rec.get("sent")))
        return result


_RETRY_NOTE = (
    "上一版回复未通过校验，请重新生成更短、更自然、只含已审核事实的客户回复；"
    "不得出现任何价格/优惠/到账/赔偿/效果承诺，不得泄露内部信息。"
)


def run_pipeline_sync(event: Any, **kwargs: Any) -> dict[str, Any]:
    """同步包装（测试/CLI/demo 用）。"""
    return asyncio.run(run_pipeline(event, **kwargs))


__all__ = [
    "TOOL_SPECS",
    "authorize_tool",
    "current_test_mode",
    "execute_controlled_tool",
    "execute_controlled_tool_async",
    "get_test_mode_skips",
    "normalize_event",
    "reset_test_mode_skips",
    "run_pipeline",
    "run_pipeline_sync",
    "session_serial",
    "test_mode_allows",
    "test_mode_denies",
    "tool_plan",
]
