"""离线模拟会话：商品绑定 + 真实/测试数据隔离 + 规则/RAG 全链路回放。

不调用外部模型、不发送消息、不写入 chat_message/action_log；仅使用已审核且
``loaded=1`` 的数据，并按 ``origin``（real/test）严格隔离。用于“先把流程跑通”的
测试台，也用于验证“商品 A 的问题不能引用商品 B 的问答”。
"""
from __future__ import annotations

import time
from typing import Any

from core import store as store_mod
from core.store import normalize_category_key, normalize_data_origin
from . import arbiter as arbiter_mod
from . import corpus as corpus_mod
from . import fastlane as fastlane_mod
from . import policy as policy_mod

SAFE_CONFLICT_REPLY = (
    "当前会话绑定的商品与这条消息提到的商品不一致；为避免把其它商品的信息答错，"
    "我不会引用其它商品的问答。请确认要咨询的商品，或转人工核实。"
)
SAFE_NO_MATCH_REPLY = (
    "当前没有匹配到该商品已加载且已审核的问答，我先不自动作答；"
    "可以补充具体问题，或转人工核实。"
)
SAFE_NONE_REPLY = (
    "还没有识别到已加载且已审核的商品上下文，请先选择商品或启用对应商品问答，避免误答。"
)


def _safe_reply(action: str, policy: dict[str, Any] | None = None, arbiter: dict[str, Any] | None = None) -> str:
    if isinstance(policy, dict):
        txt = str(policy.get("suggested_reply") or "").strip()
        if txt:
            return txt
    if isinstance(arbiter, dict):
        txt = str(arbiter.get("clarifying_question") or "").strip()
        if txt:
            return txt
    if action == "block":
        return "该问题触发安全边界，暂不自动回复，请转人工处理。"
    if action in ("escalate", "review"):
        return "该问题需要人工客服核实，已为你转接人工，请稍等。"
    return SAFE_NO_MATCH_REPLY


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
) -> dict[str, Any]:
    """模拟一条买家消息；返回完整判定与拟回复，不产生任何真实发送/落库。"""
    s = store if store is not None else store_mod.get()
    origin_n = normalize_data_origin(origin, "test")
    msg = str(text or "").strip()
    pinned = str(product_key or "").strip()
    trace: list[str] = [
        f"来源隔离：origin={origin_n}；仅加载 approved + loaded=1 的 "
        + ("测试数据" if origin_n == "test" else "真实数据"),
    ]
    base: dict[str, Any] = {
        "ok": True, "simulated": True, "sent": False, "persisted": False,
        "origin": origin_n, "product_key": pinned, "product_title": "",
        "text": msg, "action": "clarify", "reply": "", "source": "",
        "detection": {}, "intent": {}, "policy": None, "arbiter": None,
        "fastlane": None, "rag": {"items": [], "context": "", "product_knowledge": ""},
        "mismatch": None, "trace": trace,
    }
    if not msg:
        base.update(action="clarify", reply="请输入要模拟的买家消息。", source="input")
        return base

    # 1) 绑定商品必须属于当前来源且已加载/已审核；否则直接拒绝，不回退到其它商品
    if pinned:
        profiles = s.list_product_profiles(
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

    # 2) 检测（绑定优先）+ RAG（严格按商品/类别/全店层级，不跨类/不跨品）
    kb = corpus_mod.build_corpus_context(
        msg, "", "", store=s, order=order, max_items=max_items, max_chars=max_chars,
        origin=origin_n, loaded_only=True, bound_product_key=pinned,
    )
    det = kb.get("detection") or {}
    intent = kb.get("intent") or {}
    cross = bool(det.get("cross_product") or kb.get("cross_product"))
    base["detection"] = det
    base["intent"] = {
        "intent_key": str(intent.get("intent_key") or ""),
        "confidence": intent.get("confidence"),
        "reason": str(intent.get("reason") or ""),
    }
    detected_intent = base["intent"]["intent_key"]
    base["rag"] = {
        "items": [
            it for it in list(kb.get("items") or [])
            if not (
                detected_intent
                and str(it.get("intent_key") or "")
                and str(it.get("intent_key") or "") != detected_intent
            )
        ],
        "trace": list(kb.get("trace") or []),
        "context": str(kb.get("context") or ""),
        "product_knowledge": str(kb.get("product_knowledge") or ""),
        "missing_slots": list(kb.get("missing_slots") or []),
        "cross_product": cross,
    }
    if pinned:
        base["product_key"] = pinned
    elif det.get("identified") and not det.get("ambiguous"):
        base["product_key"] = str(det.get("product_key") or "")

    trace.append(
        "商品识别："
        f"identified={bool(det.get('identified'))} product={det.get('product_key') or '-'} "
        f"source={det.get('source') or '-'} ambiguous={bool(det.get('ambiguous'))} "
        f"cross_product={cross}"
    )
    if det.get("reason"):
        trace.append("识别原因：" + str(det.get("reason") or ""))
    if cross:
        comps = det.get("cross_product_candidates") or []
        names = ", ".join(str(c.get("product_key") or "") for c in comps)
        base["mismatch"] = {
            "bound_product_key": det.get("bound_product_key") or pinned,
            "mentioned_product_keys": [str(c.get("product_key") or "") for c in comps],
            "reason": str(det.get("reason") or ""),
        }
        trace.append(f"跨商品边界：绑定 {base['mismatch']['bound_product_key']}，文本提到 {names or '其它商品'}")

    ck = (
        normalize_category_key(det.get("category_key"))
        if det.get("identified") and (not det.get("ambiguous") or pinned)
        else ""
    )
    # 冲突时仍保留绑定商品的 ck/pk，仅用于策略上下文；不会用于检索其它商品条目
    policy_pk = pinned or (str(det.get("product_key") or "") if det.get("identified") else "")
    if det.get("ambiguous") and not pinned:
        ck = ""
        policy_pk = ""
    base["bound_category_key"] = ck

    try:
        fulfillment = policy_mod.resolve_fulfillment(
            msg, order=order, category_key=ck, product_key=policy_pk, store=s,
            origin=origin_n, loaded_only=True,
        )
    except Exception:
        fulfillment = ""
    try:
        pol = policy_mod.decide_policy(
            msg,
            {
                "order": order, "category_key": ck, "product_key": policy_pk,
                "fulfillment": fulfillment, "store": s, "origin": origin_n,
                "loaded_only": True, "bound_product_key": pinned,
            },
            store=s,
        )
    except Exception:
        pol = policy_mod.evaluate(
            msg, order=order, fulfillment=fulfillment, category_key=ck,
            product_key=policy_pk, store=None,
        )
    base["policy"] = pol
    trace.append(
        "策略：" + f"category={pol.get('category')} rules={pol.get('matched_rules') or []} "
        f"requires_handoff={bool(pol.get('requires_handoff'))}"
    )

    try:
        arb = arbiter_mod.adjudicate_boundary(
            msg,
            {
                "order": order, "category_key": ck, "product_key": policy_pk,
                "fulfillment": fulfillment, "origin": origin_n, "loaded_only": True,
                "bound_product_key": pinned, "history": history or [], "store": s,
            },
            use_llm=False, store=s, origin=origin_n, loaded_only=True,
            bound_product_key=pinned, audit=False,
        )
    except Exception as e:
        arb = {"action": "review", "scene": "unknown", "error": f"{type(e).__name__}: {e}"}
    base["arbiter"] = arb
    trace.append(
        "边界仲裁：" + f"action={arb.get('action')} scene={arb.get('scene')} "
        f"need_human={arb.get('need_human')} rules={arb.get('matched_rule_ids') or []}"
    )

    # 跨商品冲突：先于任何语料回答，直接拒绝跨商品并让用户确认/转人工
    if cross:
        base.update(
            action="handoff", source="cross_product_boundary",
            reply=SAFE_CONFLICT_REPLY,
        )
        trace.append("结果：跨商品冲突，未引用其它商品回答")
        return base

    # 边界策略优先于快通道/RAG
    if pol.get("requires_handoff") or str(pol.get("category") or "allow") != "allow":
        action = "blocked" if str(pol.get("category")) == "block" else "handoff"
        base.update(
            action=action, source="policy",
            reply=_safe_reply(str(pol.get("category") or ""), policy=pol, arbiter=arb),
        )
        trace.append(f"结果：边界策略拦截（{pol.get('category')}），不进入快通道/RAG 自动答复")
        return base

    if str(arb.get("action") or "allow") != "allow" or arb.get("need_human"):
        base.update(
            action="handoff", source="arbiter",
            reply=_safe_reply(str(arb.get("action") or "review"), policy=pol, arbiter=arb),
        )
        trace.append(f"结果：边界仲裁 {arb.get('action')}，转人工/复核")
        return base

    # 快通道（已审核 FAQ 高置信命中；仍受 policy 约束）
    fl: dict[str, Any] = {"matched": False}
    if use_fastlane:
        try:
            redeemed = None
            if order:
                try:
                    from core import stage as stage_mod
                    redeemed = bool(stage_mod.is_redeemed(order))
                except Exception:
                    redeemed = None
            fl = fastlane_mod.match_fastlane(
                msg, store=s, category_key=ck, product_key=policy_pk, order=order,
                redeemed=redeemed, fulfillment=fulfillment, policy=pol,
                origin=origin_n, loaded_only=True,
            )
        except Exception as e:
            fl = {"matched": False, "reason": f"fastlane_error:{type(e).__name__}: {e}"}
    base["fastlane"] = {
        k: v for k, v in (fl or {}).items()
        if k not in ("policy", "grounding")
    }
    trace.append(
        f"快通道：matched={bool(fl.get('matched'))} action={fl.get('action')} "
        f"reason={fl.get('reason')} entry={fl.get('entry_id')}"
    )
    fl_intent_ok = bool(
        not (detected_intent and fl.get("intent_key"))
        or detected_intent == str(fl.get("intent_key") or "")
    )
    if fl.get("matched") and fl.get("action") == "reply" and not fl.get("blocked_by_policy") and fl_intent_ok:
        base.update(
            action="reply", source="fastlane", reply=str(fl.get("text") or ""),
            source_entry={
                "entry_id": fl.get("entry_id"), "scope": fl.get("scope"),
                "category_key": fl.get("category_key"),
                "product_key": fl.get("product_key"),
                "intent_key": fl.get("intent_key"),
            },
        )
        trace.append("结果：快通道命中已审核问答")
        return base

    # RAG 第一条可直接使用的已审核答复
    items = list((base.get("rag") or {}).get("items") or [])
    chosen = None
    for it in items:
        it_intent = str(it.get("intent_key") or "")
        # 同商品但不同意图也不乱答：已知意图时只接受同意图条目（缺省意图的条目只作兜底）
        if detected_intent and it_intent and it_intent != detected_intent:
            continue
        pb = it.get("answer_playbook") if isinstance(it.get("answer_playbook"), dict) else {}
        ans = str(pb.get("answer") or "").strip()
        if ans:
            chosen = it
            base.update(
                action="reply", source="corpus", reply=ans,
                source_entry={
                    "entry_id": it.get("entry_id") or it.get("id"),
                    "scope": it.get("scope"),
                    "category_key": it.get("category_key"),
                    "product_key": it.get("product_key"),
                    "intent_key": it.get("intent_key"),
                    "score": it.get("score"),
                    "question": (it.get("question_variants") or [""])[0],
                },
            )
            trace.append(
                f"结果：RAG 命中 entry={it.get('entry_id') or it.get('id')} scope={it.get('scope')} "
                f"product={it.get('product_key') or '-'}"
            )
            break
    if chosen is not None:
        return base

    # 没有可用问答：有明确绑定商品/识别商品时提示未覆盖；否则提示先加载商品
    if pinned or (det.get("identified") and not det.get("ambiguous")):
        base.update(action="clarify", source="no_match", reply=SAFE_NO_MATCH_REPLY)
        trace.append("结果：已识别商品但没有匹配的已审核问答，未自动作答")
    else:
        base.update(action="clarify", source="no_product", reply=SAFE_NONE_REPLY)
        trace.append("结果：未识别到已加载商品，未自动作答")
    return base


__all__ = ["SAFE_CONFLICT_REPLY", "SAFE_NO_MATCH_REPLY", "SAFE_NONE_REPLY", "simulate_message"]
