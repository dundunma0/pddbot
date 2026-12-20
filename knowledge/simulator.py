"""离线整套系统模拟：工作流 v2 在独立沙箱中真实跑通。

每个模拟步骤都在临时 SQLite 沙箱（复制主库知识/规则，清空运行时表）中执行真实
`knowledge.pipeline.run_pipeline`：策略/仲裁/快通道/RAG/输出校验/回执/工单/飞书
payload 全部走生产代码，但：

- 发送回调是模拟发送（只记录，不调用平台/浏览器）；
- 飞书回调是模拟接收（只记录 payload，不真实 POST）；
- 工单、action_log、chat_message、receipt 只写入临时沙箱，不污染主库；
- 模板 LLM 被禁用（use_llm=False），不走真实 API；
- 商品/问答严格按 origin（test/real）+ loaded=1 隔离，绑定商品后拒绝跨商品。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from core.store import Store, normalize_category_key, normalize_data_origin
from core import settings as settings_mod
from . import corpus as corpus_mod
from . import pipeline as pipeline_mod
from . import service as service_mod

SAFE_CONFLICT_REPLY = pipeline_mod.CROSS_PRODUCT_HANDOFF_TEXT
SAFE_NO_MATCH_REPLY = (
    "当前没有匹配到该商品已加载且已审核的问答，我先不自动作答；"
    "可以补充具体问题，或转人工核实。"
)
SAFE_NONE_REPLY = (
    "还没有识别到已加载且已审核的商品上下文，请先选择商品或启用对应商品问答，避免误答。"
)


def _store(store: Any = None) -> Any:
    from core import store as store_mod
    return store if store is not None else store_mod.get()


def _sandbox_from(primary: Any) -> tuple[Store, str]:
    """备份主库到临时文件，清空运行时表/敏感设置；返回沙箱 Store 和临时目录。"""
    td = tempfile.mkdtemp(prefix="pddbot_sim_")
    path = Path(td) / "sandbox.db"
    dst = sqlite3.connect(str(path))
    try:
        primary._conn.backup(dst)
    finally:
        dst.close()
    sb = Store(path)
    try:
        # 只保留知识/规则/业务配置；清空真实会话、动作日志、工单、测试状态。
        for table in ("action_log", "chat_message", "conv_state", "handoff_ticket", "workflow_state"):
            try:
                exists = sb._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if exists:
                    sb._exec(f"DELETE FROM {table}")
            except Exception:
                pass
        try:
            sb._exec(
                "DELETE FROM settings WHERE lower(key) LIKE '%api_key%' "
                "OR lower(key) LIKE '%webhook%' OR lower(key) LIKE '%token%' "
                "OR lower(key) LIKE '%secret%' OR lower(key) LIKE '%password%'"
            )
        except Exception:
            pass
        # 让沙箱内续跑状态从干净状态开始
        sb._exec("UPDATE sqlite_sequence SET seq=0 WHERE name IN ('action_log','handoff_ticket','chat_message')")
    except Exception:
        pass
    return sb, td


def _table_exists(sb: Any, name: str) -> bool:
    try:
        return bool(sb._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone())
    except Exception:
        return False


def _json_or(value: Any, fallback: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except Exception:
            pass
    return fallback


def _collect_runtime(sb: Any) -> dict[str, Any]:
    actions: list[dict[str, Any]] = []
    tickets: list[dict[str, Any]] = []
    try:
        rows = sb._query("SELECT uid, stage, tool, success, payload, ts FROM action_log ORDER BY id")
        for r in rows[-40:]:
            actions.append({
                "uid": r["uid"], "stage": r["stage"], "tool": r["tool"],
                "success": bool(r["success"]), "payload": _json_or(r["payload"], {}),
            })
    except Exception:
        pass
    try:
        if _table_exists(sb, "handoff_ticket"):
            for r in sb._query("SELECT * FROM handoff_ticket ORDER BY id"):
                pay = _json_or(r["payload_json"], {})
                slots = _json_or(r["slots_json"], {})
                tickets.append({
                    "id": int(r["id"]), "uid": str(r["uid"] or ""), "scene": str(r["scene"] or ""),
                    "status": str(r["status"] or ""), "reason": str(r["reason"] or ""),
                    "source": str(r["source"] or ""), "feishu_sent": bool(r["feishu_sent"]),
                    "slots": slots, "payload": pay,
                })
    except Exception:
        pass
    return {"action_logs": actions, "tickets": tickets}


def simulate_message(
    text: str,
    *,
    store: Any = None,
    origin: str = "test",
    product_key: str = "",
    history: list[dict[str, Any]] | None = None,
    order: dict[str, Any] | None = None,
    use_fastlane: bool = True,
    max_items: int = 6,
    max_chars: int = 1800,
    uid: str = "",
) -> dict[str, Any]:
    """在沙箱中跑完整工作流 v2，返回模拟结果；不真实发送、不写主库。"""
    primary = _store(store)
    origin_n = normalize_data_origin(origin, "test")
    msg = str(text or "").strip()
    pinned = str(product_key or "").strip()
    sim_uid = str(uid or ("sim_" + origin_n + "_001"))
    sent_messages: list[dict[str, Any]] = []
    feishu_calls: list[dict[str, Any]] = []
    trace: list[str] = [
        f"来源隔离：origin={origin_n}；仅 approved + loaded=1 的 "
        + ("测试数据" if origin_n == "test" else "真实数据"),
    ]
    base: dict[str, Any] = {
        "ok": True, "simulated": True, "sandbox": True,
        # sent=False：真实世界没有发送；would_send/模拟发送见 simulated_send
        "sent": False, "persisted": False, "would_send": False,
        "origin": origin_n, "product_key": pinned, "product_title": "",
        "text": msg, "action": "clarify", "reply": "", "source": "",
        "detection": {}, "intent": {}, "policy": None, "arbiter": None,
        "fastlane": None, "rag": {"items": [], "trace": [], "context": "", "product_knowledge": ""},
        "mismatch": None, "handoff": None, "tickets": [],
        "feishu": {"simulated": True, "calls": [], "sent": False, "text": ""},
        "receipt": None, "simulated_send_messages": [],
        "action_logs": [], "events": [], "pipeline": None,
        "trace": trace, "uid": sim_uid,
    }
    if not msg:
        base.update(action="clarify", reply="请输入要模拟的买家消息。", source="input")
        return base

    # 绑定商品必须属于当前来源、已加载、已审核；否则直接拒绝，绝不回退到其它商品
    if pinned:
        profiles = primary.list_product_profiles(
            status="approved", product_key=pinned, loaded_only=True, origin=origin_n,
        )
        if not profiles:
            base.update(
                ok=False, action="blocked", source="binding",
                reply=(
                    f"商品 {pinned} 未在当前来源（{origin_n}）中加载或未通过审核，"
                    "模拟已拒绝，不会回退到其它商品。"
                ),
            )
            trace.append(f"商品绑定失败：{pinned} 不属于 origin={origin_n} 的已加载商品")
            return base
        base["product_title"] = str(profiles[0].get("title") or "")

    # 展示用同参检索（与管线同一 strict 语义）
    try:
        kb_view = corpus_mod.build_corpus_context(
            msg, "", "", store=primary, order=order, max_items=max_items, max_chars=max_chars,
            origin=origin_n, loaded_only=True, bound_product_key=pinned, strict_intent=True,
        )
        det_view = kb_view.get("detection") or {}
    except Exception:
        kb_view, det_view = {}, {}
    base["detection"] = det_view
    trace.append(
        "商品识别："
        f"identified={bool(det_view.get('identified'))} product={det_view.get('product_key') or '-'} "
        f"source={det_view.get('source') or '-'} ambiguous={bool(det_view.get('ambiguous'))} "
        f"cross_product={bool(det_view.get('cross_product'))}"
    )
    if det_view.get("reason"):
        trace.append("识别原因：" + str(det_view.get("reason")))
    if det_view.get("cross_product"):
        comps = det_view.get("cross_product_candidates") or []
        base["mismatch"] = {
            "bound_product_key": det_view.get("bound_product_key") or pinned,
            "mentioned_product_keys": [str(c.get("product_key") or "") for c in comps],
            "reason": str(det_view.get("reason") or ""),
        }
        trace.append(
            "跨商品边界：绑定 " + str(base["mismatch"]["bound_product_key"])
            + "，文本提到 " + (", ".join(base["mismatch"]["mentioned_product_keys"]) or "其它商品")
        )

    # 真实工作流 v2：独立沙箱
    sb: Store | None = None
    td = ""
    try:
        sb, td = _sandbox_from(primary)
        # 预置多轮历史，让管线本身处理最近消息/上下文
        for i, h in enumerate(list(history or [])[-16:]):
            role = str(h.get("role") or "user")
            content = str(h.get("content") or "")
            if role not in ("user", "mall_cs") or not content:
                continue
            try:
                sb.upsert_chat_message(
                    msg_id=f"simhist-{i}-{uuid.uuid4().hex[:10]}", uid=sim_uid,
                    role=role, content=content, msg_type=0,
                    ts=int(time.time()) - (len(list(history or [])) - i) * 2, raw={"sim_history": True},
                )
            except Exception:
                pass

        def _sim_send(send_text: str, uid: str = "", meta: dict[str, Any] | None = None) -> dict[str, Any]:
            sent_messages.append({
                "text": str(send_text or ""), "uid": str(uid or ""),
                "meta": dict(meta or {}),
            })
            return {"ok": True, "sent": True, "message_id": f"SIM-OUT-{len(sent_messages)}"}

        def _sim_feishu(*, event: str = "", title: str = "", text: str = "",
                        webhook: Any = None, **kwargs: Any) -> bool:
            feishu_calls.append({
                "event": str(event or ""), "title": str(title or ""),
                "text": str(text or ""), "webhook_ignored": bool(webhook) or bool(kwargs),
            })
            return True

        def _sim_settings(key: str, default: Any = "") -> Any:
            try:
                v = sb.get_setting(key)
                return default if v in (None, "") else v
            except Exception:
                return default

        event = {
            "uid": sim_uid, "content": msg, "msg_id": f"simmsg-{uuid.uuid4().hex[:12]}",
            "role": "user", "source": "simulation",
        }
        ctx: dict[str, Any] = {
            "goods_id": pinned, "bound_product_key": pinned,
            "origin": origin_n, "loaded_only": True, "feishu_enabled": True,
        }
        if order:
            ctx["order"] = order
        run = pipeline_mod.run_pipeline_sync(
            event, store=sb, context=ctx, llm=None, use_llm=False,
            generator=None, send=_sim_send, feishu_sender=_sim_feishu,
            settings_get=_sim_settings, origin=origin_n, simulation=True,
            source="simulation",
        )
        base["pipeline"] = {
            "status": run.get("status"), "action": run.get("action"),
            "sent": bool(run.get("sent")), "scene": run.get("scene"),
            "llm_called": bool(run.get("llm_called")), "llm_used": bool(run.get("llm_used")),
            "test_mode_skipped": bool(run.get("skipped")),
        }
        base["events"] = list(run.get("events") or [])
        base["trace"].extend([str(x) for x in (run.get("trace") or [])])
        base["detection"] = run.get("detection") or det_view or {}
        base["intent"] = run.get("intent") or (kb_view.get("intent") if isinstance(kb_view, dict) else {}) or {}
        base["policy"] = run.get("policy") or (kb_view.get("policy") if isinstance(kb_view, dict) else None)
        base["arbiter"] = run.get("arbiter")
        base["fastlane"] = run.get("fastlane")
        base["handoff"] = run.get("handoff")
        receipt = run.get("receipt")
        if isinstance(receipt, dict):
            receipt = dict(receipt)
            receipt["sandbox_sent"] = bool(receipt.get("sent"))
            receipt["sent"] = False
            receipt["simulated"] = True
        base["receipt"] = receipt
        base["rag"] = {
            "items": list((kb_view or {}).get("items") or []),
            "trace": list((kb_view or {}).get("trace") or []),
            "context": str((kb_view or {}).get("context") or ""),
            "product_knowledge": str((kb_view or {}).get("product_knowledge") or ""),
            "missing_slots": list((kb_view or {}).get("missing_slots") or []),
            "cross_product": bool(det_view.get("cross_product")),
        }
        runtime = _collect_runtime(sb)
        base["action_logs"] = runtime["action_logs"]
        base["tickets"] = runtime["tickets"]
        base["simulated_send_messages"] = sent_messages
        base["feishu"] = {
            "simulated": True,
            "calls": feishu_calls,
            "sent": bool(feishu_calls),
            "text": str((feishu_calls[-1] if feishu_calls else {}).get("text") or ""),
        }
        base["would_send"] = bool(run.get("sent"))

        det = base["detection"] if isinstance(base["detection"], dict) else {}
        cross = bool(det.get("cross_product") or (run.get("detection") or {}).get("cross_product"))
        p_status = str(run.get("status") or "")
        p_action = str(run.get("action") or "")
        policy = base["policy"] if isinstance(base["policy"], dict) else {}
        fl = base["fastlane"] if isinstance(base["fastlane"], dict) else {}

        if cross:
            action, source = "handoff", "cross_product_boundary"
        elif p_status == "handoff":
            action = "handoff"
            if str(policy.get("category") or "allow") != "allow" or policy.get("requires_handoff"):
                source = "policy"
            else:
                source = "arbiter"
        elif p_action == "clarify" or p_status == "clarify":
            action, source = "clarify", "clarify"
        elif run.get("ok") and run.get("sent") and str(run.get("text") or "").strip():
            action = "reply"
            text_out = str(run.get("text") or "").strip()
            if fl.get("matched") and str(fl.get("text") or "").strip() == text_out:
                source = "fastlane"
            elif any(
                str((it.get("answer_playbook") or {}).get("answer") or "").strip() == text_out
                for it in base["rag"]["items"]
            ):
                source = "corpus"
            else:
                source = "pipeline"
        elif run.get("skipped"):
            action, source = "blocked", "test_mode"
        else:
            action = "clarify" if str(run.get("text") or "").strip() else "handoff"
            source = "pipeline"
        base["action"] = action
        base["source"] = source
        base["reply"] = str(run.get("text") or "").strip() or (
            SAFE_CONFLICT_REPLY if cross else (SAFE_NO_MATCH_REPLY if action == "clarify" else "")
        )
        # 跨商品/策略/仲裁转人工时，RAG 不向客户展示；保留条目只用于排查会误导。
        if action in ("handoff", "blocked"):
            base["rag"]["items"] = []
        if run.get("skipped") or not run.get("ok"):
            base["ok"] = False
            if run.get("error"):
                base["error"] = str(run.get("error"))
        base["action_log_count"] = len(base["action_logs"])
        base["ticket_count"] = len(base["tickets"])
        base["feishu_count"] = len(feishu_calls)
        base["trace"].append(
            f"整套流程：status={p_status} action={base['action']} source={source} "
            f"tickets={base['ticket_count']} feishu={base['feishu_count']} "
            f"actions={base['action_log_count']} simulated_send={base['would_send']}"
        )
    except Exception as e:
        base.update(
            ok=False, action="error", source="simulation_error",
            error=f"{type(e).__name__}: {e}",
            reply="模拟沙箱运行失败；主库未受影响。",
        )
        base["trace"].append("模拟异常：" + base["error"])
    finally:
        if sb is not None:
            try:
                sb._conn.close()
            except Exception:
                pass
        if td:
            shutil.rmtree(td, ignore_errors=True)
    return base


__all__ = [
    "SAFE_CONFLICT_REPLY", "SAFE_NO_MATCH_REPLY", "SAFE_NONE_REPLY", "simulate_message",
]
