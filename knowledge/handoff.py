"""转人工结构化 handoff：摘要 + 槽位 → 本地 handoff_ticket 表 / action_log / 飞书工单 payload。

- 落库到 ``handoff_ticket``（直接建表，不改 core/store.py 白名单外文件）并写
  ``action_log(tool='handoff')``。
- 槽位含 uid、场景、意图、商品、订单号（脱敏，仅末 4 位）、卡密状态（绝不写明文卡密）、
  未解决原因、已尝试动作、需要人工做什么、情绪/紧急度、来源、最近对话摘要（脱敏）。
- 飞书：可注入 ``feishu_sender``；默认走 tools.notify.send_feishu（受 notify.enabled/
  notify.events 与 webhook 配置约束；无 webhook 不发网络请求，只落本地表/日志）。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from loguru import logger

from .sanitize import mask_pii

_EMOTION_HIGH_RE = re.compile(r"投诉|举报|差评|曝光|12315|315|骗子|欺诈|垃圾|滚|傻|骂|火大|生气|报警|起诉|消协|律师")
_URGENT_RE = re.compile(r"退款|退货|赔付|赔偿|漏电|起火|冒烟|触电|发霉|过期|变质|吃坏|拉肚子|过敏|支付异常|扣款")


def ensure_handoff_tables(store: Any) -> None:
    if store is None:
        return
    store._exec(
        """
        CREATE TABLE IF NOT EXISTS handoff_ticket (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   INTEGER,
            updated_at   INTEGER,
            uid          TEXT NOT NULL DEFAULT '',
            scene        TEXT NOT NULL DEFAULT '',
            status       TEXT NOT NULL DEFAULT 'open',
            reason       TEXT NOT NULL DEFAULT '',
            summary      TEXT NOT NULL DEFAULT '',
            slots_json   TEXT NOT NULL DEFAULT '{}',
            payload_json TEXT NOT NULL DEFAULT '{}',
            source       TEXT NOT NULL DEFAULT '',
            feishu_sent  INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    store._exec("CREATE INDEX IF NOT EXISTS ix_handoff_uid ON handoff_ticket(uid, id)")
    store._exec(
        """
        CREATE TABLE IF NOT EXISTS workflow_state (
            uid              TEXT PRIMARY KEY,
            unresolved_count INTEGER NOT NULL DEFAULT 0,
            last_scene       TEXT NOT NULL DEFAULT '',
            last_intent      TEXT NOT NULL DEFAULT '',
            last_msg_id      TEXT NOT NULL DEFAULT '',
            updated_at       INTEGER
        )
        """
    )


def get_workflow_state(store: Any, uid: str) -> dict[str, Any]:
    if store is None:
        return {"uid": uid, "unresolved_count": 0, "last_scene": "", "last_intent": "", "last_msg_id": ""}
    ensure_handoff_tables(store)
    rows = store._query("SELECT * FROM workflow_state WHERE uid=?", (str(uid),))
    if not rows:
        return {"uid": str(uid), "unresolved_count": 0, "last_scene": "", "last_intent": "", "last_msg_id": ""}
    return dict(rows[0])


def update_workflow_state(
    store: Any, uid: str, *, unresolved_count: int | None = None,
    last_scene: str | None = None, last_intent: str | None = None,
    last_msg_id: str | None = None,
) -> dict[str, Any]:
    if store is None:
        return get_workflow_state(None, uid)
    ensure_handoff_tables(store)
    cur = get_workflow_state(store, uid)
    vals = {
        "unresolved_count": int(cur.get("unresolved_count") or 0) if unresolved_count is None else max(0, int(unresolved_count)),
        "last_scene": str(cur.get("last_scene") or "") if last_scene is None else str(last_scene),
        "last_intent": str(cur.get("last_intent") or "") if last_intent is None else str(last_intent),
        "last_msg_id": str(cur.get("last_msg_id") or "") if last_msg_id is None else str(last_msg_id),
    }
    now = int(time.time())
    store._exec(
        """
        INSERT INTO workflow_state(uid, unresolved_count, last_scene, last_intent, last_msg_id, updated_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(uid) DO UPDATE SET
            unresolved_count=excluded.unresolved_count,
            last_scene=excluded.last_scene,
            last_intent=excluded.last_intent,
            last_msg_id=excluded.last_msg_id,
            updated_at=excluded.updated_at
        """,
        (str(uid), vals["unresolved_count"], vals["last_scene"], vals["last_intent"], vals["last_msg_id"], now),
    )
    return get_workflow_state(store, uid)


def mask_order_sn(order_sn: Any) -> str:
    s = re.sub(r"\s+", "", str(order_sn or ""))
    if not s:
        return ""
    if len(s) <= 4:
        return "*" * len(s)
    return "*" * (len(s) - 4) + s[-4:]


def _detect_emotion(text: str) -> str:
    return "high" if _EMOTION_HIGH_RE.search(str(text or "")) else "normal"


def _detect_urgency(text: str, *, scene: str = "", reason: str = "") -> str:
    blob = f"{text or ''} {reason or ''}"
    if _URGENT_RE.search(blob) or scene == "aftersale":
        return "high"
    return "normal"


def _mask_recent(messages: Any, limit: int = 6) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(messages, (list, tuple)):
        return out
    for m in list(messages)[-limit:]:
        if isinstance(m, dict):
            out.append({
                "role": str(m.get("role") or "")[:16],
                "content": mask_pii(str(m.get("content") or ""))[:160],
            })
        else:
            out.append({"role": "", "content": mask_pii(str(m))[:160]})
    return out


def build_handoff(
    uid: str,
    *,
    scene: str = "",
    intent: str = "",
    product: dict[str, Any] | None = None,
    order: dict[str, Any] | None = None,
    card_status: str = "",
    reason: str = "",
    unresolved_reason: str = "",
    summary: str = "",
    recent_messages: list[dict[str, Any]] | None = None,
    attempted_actions: list[str] | None = None,
    need_human_do: str = "",
    source: str = "web",
    emotion: str = "",
    urgency: str = "",
    extra_slots: dict[str, Any] | None = None,
    latest_text: str = "",
) -> dict[str, Any]:
    """生成结构化 handoff payload（不落库）。"""
    prod = product if isinstance(product, dict) else {}
    order_sn = ""
    if isinstance(order, dict):
        order_sn = str(order.get("orderSn") or order.get("order_sn") or "")
    masked_sn = mask_order_sn(order_sn)
    newest = mask_pii(str(latest_text or ""))[:200]
    rec = _mask_recent(recent_messages or [])
    emo = emotion or _detect_emotion(newest)
    urg = urgency or _detect_urgency(newest, scene=scene, reason=f"{reason} {unresolved_reason}")
    slots: dict[str, Any] = {
        "uid": str(uid or ""),
        "scene": str(scene or ""),
        "scene_label": {"presale": "售前", "insale": "售中", "aftersale": "售后"}.get(scene, scene or ""),
        "intent": str(intent or ""),
        "product_key": str(prod.get("product_key") or ""),
        "product_title": str(prod.get("title") or "")[:80],
        "category_key": str(prod.get("category_key") or ""),
        "order_sn_masked": masked_sn,
        "card_status": str(card_status or ("未核销" if isinstance(order, dict) and order and not _order_redeemed(order) else "不涉及/未提及"))[:40],
        "unresolved_reason": mask_pii(str(unresolved_reason or reason or ""))[:200],
        "reason": mask_pii(str(reason or ""))[:200],
        "attempted_actions": [str(a)[:60] for a in (attempted_actions or [])][:10],
        "need_human_do": mask_pii(str(need_human_do or "人工客服核实并接管处理"))[:200],
        "emotion": emo,
        "urgency": urg,
        "source": str(source or "web"),
    }
    if extra_slots:
        for k, v in extra_slots.items():
            key = str(k)
            if any(s in key.lower() for s in ("api_key", "secret", "token", "password", "card_code", "卡密")):
                continue
            slots[key] = mask_pii(str(v))[:200] if isinstance(v, str) else v
    sm = mask_pii(str(summary or ""))[:500]
    if not sm:
        facts = []
        if prod.get("title"):
            facts.append(f"商品：{prod.get('title')}")
        if masked_sn:
            facts.append(f"订单：{masked_sn}")
        if newest:
            facts.append(f"客户最新：{newest[:80]}")
        sm = "；".join(facts) or "客户问题需人工处理"
    payload = {
        "uid": str(uid or ""),
        "scene": str(scene or ""),
        "intent": str(intent or ""),
        "reason": mask_pii(str(reason or ""))[:200],
        "summary": sm,
        "slots": slots,
        "recent_messages": rec,
        "source": str(source or "web"),
        "emotion": emo,
        "urgency": urg,
        "created_at": int(time.time()),
    }
    return payload


def _order_redeemed(order: Any) -> bool:
    try:
        from core import stage as stage_mod

        return bool(stage_mod.is_redeemed(order))
    except Exception:
        return False


def build_feishu_text(payload: dict[str, Any]) -> str:
    slots = payload.get("slots") or {}
    lines = [
        "【转人工工单】",
        f"原因: {payload.get('reason') or '-'}",
        f"场景: {slots.get('scene_label') or payload.get('scene') or '-'} | 意图: {slots.get('intent') or '-'}",
        f"商品: {slots.get('product_title') or slots.get('product_key') or '-'}",
        f"订单: {slots.get('order_sn_masked') or '-'} | 卡密状态: {slots.get('card_status') or '-'}",
        f"情绪: {payload.get('emotion') or '-'} | 紧急度: {payload.get('urgency') or '-'} | 来源: {payload.get('source') or '-'}",
        f"未解决: {slots.get('unresolved_reason') or '-'}",
        f"已尝试: {', '.join(slots.get('attempted_actions') or []) or '-'}",
        f"需要人工: {slots.get('need_human_do') or '-'}",
        f"摘要: {payload.get('summary') or '-'}",
    ]
    return "\n".join(lines)


def _default_feishu_sender(*, event: str, title: str, text: str, webhook: str | None = None) -> bool:
    from tools import notify as notify_mod

    return bool(notify_mod.send_feishu(event, title=title, text=text, webhook=webhook))


def save_handoff(
    store: Any,
    payload: dict[str, Any],
    *,
    feishu_sender: Any = None,
    webhook: str | None = None,
    feishu_enabled: bool | None = None,
) -> dict[str, Any]:
    """持久化 handoff → handoff_ticket + action_log + 飞书（可注入 sender/mock）。"""
    payload = dict(payload or {})
    now = int(time.time())
    feishu_sent = False
    feishu_error = ""
    feishu_text = build_feishu_text(payload)
    # 飞书发送：显式注入 sender 或配置启用
    try:
        if feishu_sender is not None:
            should = True if feishu_enabled is None else bool(feishu_enabled)
            if should:
                res = feishu_sender(
                    event="escalate", title="pddbot 转人工工单", text=feishu_text, webhook=webhook,
                )
                if isinstance(res, tuple):
                    feishu_sent, feishu_error = bool(res[0]), str(res[1] if len(res) > 1 else "")
                else:
                    feishu_sent = bool(res)
        elif feishu_enabled is not False:
            from core import settings as settings_mod

            enabled = settings_mod.get_bool("workflow.handoff_feishu_enabled", True)
            hook = webhook if webhook is not None else (settings_mod.get("workflow.handoff_webhook", "") or "")
            notify_on = settings_mod.get_bool("notify.enabled", False) or bool(hook)
            if enabled and notify_on:
                ok = _default_feishu_sender(
                    event="escalate", title="pddbot 转人工工单", text=feishu_text,
                    webhook=hook or None,
                )
                feishu_sent = bool(ok)
    except Exception as e:
        feishu_error = f"{type(e).__name__}: {e}"[:160]

    row_id = 0
    if store is not None:
        ensure_handoff_tables(store)
        cur = store._exec(
            """
            INSERT INTO handoff_ticket(created_at, updated_at, uid, scene, status, reason,
                                       summary, slots_json, payload_json, source, feishu_sent)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                now, now, str(payload.get("uid") or ""), str(payload.get("scene") or ""),
                "open", str(payload.get("reason") or ""), str(payload.get("summary") or ""),
                json.dumps(payload.get("slots") or {}, ensure_ascii=False),
                json.dumps(payload, ensure_ascii=False),
                str(payload.get("source") or ""), 1 if feishu_sent else 0,
            ),
        )
        row_id = int(cur.lastrowid or 0)
        payload["id"] = row_id
        try:
            store.log_action(
                uid=str(payload.get("uid") or ""), stage="handoff", tool="handoff",
                payload={
                    "handoff_id": row_id, "scene": payload.get("scene"),
                    "intent": payload.get("intent"), "reason": payload.get("reason"),
                    "emotion": payload.get("emotion"), "urgency": payload.get("urgency"),
                    "feishu_sent": feishu_sent,
                },
                success=True,
            )
        except Exception:
            pass
    try:
        logger.info(
            "[handoff] id={} uid={} scene={} reason={} feishu_sent={}",
            row_id, payload.get("uid"), payload.get("scene"), payload.get("reason"), feishu_sent,
        )
    except Exception:
        pass
    return {
        "id": row_id, "payload": payload, "feishu_sent": feishu_sent,
        "feishu_error": feishu_error, "feishu_text": feishu_text,
    }


def list_handoffs(store: Any, *, uid: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    if store is None:
        return []
    ensure_handoff_tables(store)
    if uid is not None:
        rows = store._query(
            "SELECT * FROM handoff_ticket WHERE uid=? ORDER BY id DESC LIMIT ?", (str(uid), int(limit))
        )
    else:
        rows = store._query("SELECT * FROM handoff_ticket ORDER BY id DESC LIMIT ?", (int(limit),))
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["slots"] = json.loads(d.get("slots_json") or "{}")
        except Exception:
            d["slots"] = {}
        try:
            d["payload"] = json.loads(d.get("payload_json") or "{}")
        except Exception:
            d["payload"] = {}
        out.append(d)
    return out


def update_handoff_status(store: Any, handoff_id: int, status: str) -> dict[str, Any] | None:
    if store is None:
        return None
    ensure_handoff_tables(store)
    if status not in ("open", "claimed", "resolved", "closed"):
        raise ValueError("status 必须是 open/claimed/resolved/closed")
    store._exec(
        "UPDATE handoff_ticket SET status=?, updated_at=? WHERE id=?",
        (status, int(time.time()), int(handoff_id)),
    )
    rows = store._query("SELECT * FROM handoff_ticket WHERE id=?", (int(handoff_id),))
    if not rows:
        return None
    d = dict(rows[0])
    try:
        d["slots"] = json.loads(d.get("slots_json") or "{}")
    except Exception:
        d["slots"] = {}
    return d


__all__ = [
    "build_feishu_text",
    "build_handoff",
    "ensure_handoff_tables",
    "get_workflow_state",
    "list_handoffs",
    "mask_order_sn",
    "save_handoff",
    "update_handoff_status",
    "update_workflow_state",
]
