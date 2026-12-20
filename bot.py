"""pddbot 主循环

当前能力:
    - 起浏览器 ✓
    - 新消息唤醒：轮询左侧红点 → 点「待办任务」→ 点红点会话
      → ``expect_response`` 等 ``/plateau/chat/list``（见 ``tools/chat_fetch.py``）
    - 用 conv_state.last_msg_id 去重 ✓
    - 单条消息处理流水线(有 page 时顺序固定):
        左侧选中会话 → 右侧「最新订单」→「个人订单」→ 等 userAllOrder 取订单
        → stage 决策 → 聊天记录+订单 喂 LLM → action_log;未勾选 dry_run 再 messaging 发送

入口:
    asyncio.run(run(stop_event))   # stop_event 用 asyncio.Event 控制中断

GUI BotWorker 在自己的线程里建 event loop 跑这个函数。
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from loguru import logger

from core import settings, stage as stage_mod, store as store_mod
from core.llm_log_sink import configure_llm_log_sink
from knowledge import pipeline as pipeline_mod
from llm import runner as llm_runner
from runtime.browser import BrowserSession
from tools import catalog as catalog_mod

# 单 uid 最近订单缓存(uid -> 最新订单 dict):仅由处理消息前 UI 点「个人订单」刷新写入
_LATEST_ORDERS: dict[str, dict[str, Any]] = {}

# 红点轮询间隔(秒)
_RED_DOT_POLL_INTERVAL = 1.5


# 尾部文案第三人称"执行报告"特征词——不是说给客户听的话("已回复客户，告知……"
# 这种)，是模型在总结自己刚做完什么。命中就不该被当成"新内容"发给客户，
# 哪怕文字上跟已发内容不重复。提示词里已经要求模型别这么写，这里再加一道
# 代码兜底，防止模型没听话。
_META_NARRATION_RE = re.compile(
    r"^已(经)?(为|向|替)?(您|客户|买家|该客户)?"
    r"(回复|告知|通知|转接|转人工|引导|发送|说明|确认|处理)"
)


_UNREDEEMED_HINT = "亲，把卡券码发给我就行，核销成功马上给您发资料～"
_GENERIC_ACK = "亲，这边收到啦～请问还需要帮您看点什么呢？"

# 测试会话隔离 helper（task-10 GUI / 测试可直接复用）
current_test_mode = pipeline_mod.current_test_mode
test_mode_allows = pipeline_mod.test_mode_allows


def _test_mode_blocked(uid: str, action: str = "") -> bool:
    """中央硬门禁：测试模式开启时，非名单 UID 一律丢弃（不发送/不核销/不调 LLM）。"""
    try:
        return pipeline_mod.test_mode_denies(str(uid or ""), action)
    except Exception:
        return False


def _validate_reply_text(
    text: str, content: str, kb: dict[str, Any] | None = None,
    *, last_sent: str = "", extra_ground: str = "",
) -> dict[str, Any]:
    """bot 侧输出校验（复用 knowledge.output_guard；可被测试直接调用）。"""
    try:
        from knowledge import output_guard as guard_mod

        kb = kb if isinstance(kb, dict) else {}
        max_len = settings.get_int("workflow.reply_max_len", 120)
        if not settings.get_bool("workflow.output_guard_enabled", True):
            return {"ok": True, "violations": [], "reasons": [], "text": str(text or ""), "action": "send"}
        grounding = "\n".join(str(x or "") for x in (
            content, kb.get("context"), kb.get("product_knowledge"), extra_ground,
        ))
        is_ai_q = bool(guard_mod.AI_QUESTION_RE.search(str(content or "")))
        return guard_mod.validate_output(
            text,
            {
                "grounding": grounding, "latest_message": content, "last_sent": last_sent,
                "max_len": max_len, "is_ai_question": is_ai_q,
            },
            max_len=max_len, is_ai_question=is_ai_q,
        )
    except Exception as e:
        logger.warning("[bot] 输出校验异常(保守放行): {}", e)
        return {"ok": True, "violations": [], "reasons": [], "text": str(text or ""), "action": "send"}


def _persist_legacy_handoff(
    store: Any, uid: str, content: str, order: dict[str, Any] | None, *,
    reason: str, scene: str = "aftersale", intent: str = "",
    detected: dict[str, Any] | None = None, attempted: list[str] | None = None,
) -> int | None:
    """把 bot 旧路径的 S_HUMAN/输出校验失败也落结构化 handoff 工单（不重复发飞书）。"""
    try:
        from knowledge import handoff as handoff_mod

        hist_rows = _build_history(store, uid, limit=12)
        recent = [{"role": h.get("role"), "content": h.get("content")} for h in hist_rows[-6:]]
        det = detected if isinstance(detected, dict) else {}
        product = {
            "product_key": str(det.get("product_key") or ""),
            "category_key": str(det.get("category_key") or ""),
        }
        payload = handoff_mod.build_handoff(
            str(uid), scene=scene, intent=intent, product=product, order=order,
            reason=reason, unresolved_reason=reason, recent_messages=recent,
            attempted_actions=attempted or ["policy"], need_human_do="人工客服核实并接管处理",
            source="bot", latest_text=content,
        )
        saved = handoff_mod.save_handoff(
            store, payload, feishu_sender=None, feishu_enabled=False,
        )
        return saved.get("id")
    except Exception as e:
        logger.debug("[bot] 保存 handoff 失败(可忽略): {}", e)
        return None


async def _workflow_v2_pre_route(
    store: Any, uid: str, content: str, order: dict[str, Any] | None,
    *, page: Any, dry_run: bool, cursor_id: str, event_source: str = "web",
) -> dict[str, Any]:
    """工作流 v2 预路由（bot 接线）：快通道（营业时间/FAQ）→ 低置信 → LLM arbiter。

    返回 {handled, handoff, kb, soothing, reason, scene, intent, detection, arbiter, ...}；
    不改动 legacy 的 stage 分支结构：handoff=True 时由 S_HUMAN 分支统一安抚/转人工。
    """
    from knowledge import arbiter as arb_mod
    from knowledge import fastlane as fastlane_mod
    from knowledge import output_guard as guard_mod
    from knowledge import policy as policy_mod
    from knowledge import scenes as scenes_mod
    from knowledge import service as ks_mod

    res: dict[str, Any] = {
        "handled": False, "handoff": False, "kb": {}, "soothing": "", "reason": "",
        "scene": "", "intent": "", "detection": {}, "arbiter": None,
        "attempted": [], "guard": None, "guard_violations": None, "via": "",
    }
    try:
        kb = ks_mod.build_corpus_context(
            content, goods_id="", sku_id="", store=store, order=order,
            max_items=4, max_chars=1400,
            origin="real", loaded_only=True, strict_intent=True,
        )
    except Exception:
        kb = {}
    res["kb"] = kb if isinstance(kb, dict) else {}
    kb = res["kb"]
    det = kb.get("detection") if isinstance(kb.get("detection"), dict) else {}
    intent = kb.get("intent") if isinstance(kb.get("intent"), dict) else {}
    intent_key = str(intent.get("intent_key") or "")
    ck = str(det.get("category_key") or "") if det.get("identified") and not det.get("ambiguous") else ""
    pk = str(det.get("product_key") or "") if det.get("identified") and not det.get("ambiguous") else ""
    res.update(detection=det, intent=intent_key, category_key=ck, product_key=pk)
    fulfillment = str(kb.get("fulfillment") or "")
    if not fulfillment:
        try:
            fulfillment = policy_mod.resolve_fulfillment(
                content, order=order, category_key=ck, product_key=pk, store=store,
                origin="real", loaded_only=True,
            )
        except Exception:
            fulfillment = ""
    res["fulfillment"] = fulfillment
    redeemed = None
    if order:
        try:
            redeemed = bool(stage_mod.is_redeemed(order))
        except Exception:
            redeemed = False
    try:
        pol = policy_mod.decide_policy(
            content,
            {"order": order, "redeemed": redeemed, "category_key": ck, "product_key": pk,
             "fulfillment": fulfillment, "store": store,
             "origin": "real", "loaded_only": True},
            store=store,
        )
    except Exception:
        pol = {"category": "allow", "requires_handoff": False, "matched_rules": []}
    res["policy"] = pol
    if pol.get("requires_handoff") or str(pol.get("category") or "allow") != "allow":
        res.update(
            handoff=True, reason="边界策略[" + ",".join(pol.get("matched_rules") or []) + "]",
            soothing=str(pol.get("suggested_reply") or ""), attempted=["policy"], via="policy",
        )
        return res

    # 营业时间/夜间模式 + 已审核 FAQ 快通道（命中也要过 policy 与输出校验）
    if settings.get_bool("workflow.fastlane_enabled", True):
        try:
            fl = fastlane_mod.match_fastlane(
                content, store=store, category_key=ck, product_key=pk, order=order,
                redeemed=redeemed, fulfillment=fulfillment, policy=pol,
                extra_grounding=str(kb.get("context") or ""),
                origin="real", loaded_only=True,
            )
        except Exception as e:
            logger.debug("[bot] 快通道异常(忽略): {}", e)
            fl = {"matched": False}
        res["fastlane"] = {k: v for k, v in (fl or {}).items() if k not in ("grounding", "policy")}
        if fl.get("matched") and fl.get("action") == "reply":
            cand = str(fl.get("text") or "")
            g = _validate_reply_text(cand, content, kb, extra_ground=str(fl.get("grounding") or ""))
            res["guard"] = g
            if not g.get("ok"):
                res.update(
                    handoff=True, reason="快通道输出校验失败:" + ",".join(g.get("violations") or []),
                    soothing=guard_mod.pick_safe_reply(
                        list(g.get("violations") or []),
                        is_ai_question=bool(guard_mod.AI_QUESTION_RE.search(content or "")),
                    ),
                    attempted=["policy", "fastlane", "output_guard"],
                    guard_violations=list(g.get("violations") or []), via="fastlane_guard",
                )
                return res
            sent_ok = True
            err = ""
            really_sent = bool(not dry_run and page is not None)
            if really_sent:
                try:
                    from tools import messaging as msg_mod

                    sent_ok, err = await msg_mod.send_chat_message(page, g.get("text") or cand, uid=str(uid))
                except Exception as e:
                    sent_ok, err = False, f"{type(e).__name__}: {e}"
            if not sent_ok:
                res.update(
                    handoff=True, reason=f"快通道发送失败:{err}"[:200],
                    soothing=guard_mod.SAFE_HANDOFF_TEXT, attempted=["fastlane", "send"],
                    via="fastlane_send_fail",
                )
                return res
            try:
                store.log_action(
                    uid=uid, stage="fastlane", tool="llm_reply",
                    payload={
                        "ok": True, "reply": g.get("text") or cand, "text": g.get("text") or cand,
                        "via": "fastlane", "entry_id": fl.get("entry_id"),
                        "incoming_msg_id": cursor_id, "scene": res.get("scene") or "presale",
                    },
                    success=True,
                )
                store.log_action(
                    uid=uid, stage="fastlane", tool="fastlane",
                    payload={
                        "entry_id": fl.get("entry_id"), "scope": fl.get("scope"),
                        "match_type": fl.get("match_type"), "score": fl.get("score"),
                        "incoming_msg_id": cursor_id,
                    },
                    success=True,
                )
                store.log_action(
                    uid=uid, stage="receipt", tool="receipt",
                    payload={
                        "ok": True, "sent": really_sent, "dry_run": dry_run,
                        "message_id": "", "attempts": 1, "error": "", "via": "fastlane",
                        "incoming_msg_id": cursor_id, "chars": len(g.get("text") or cand),
                    },
                    success=True,
                )
                store.upsert_conv_state(
                    uid=uid, last_msg_id=cursor_id, last_active_ts=int(time.time()),
                )
            except Exception as e:
                logger.debug("[bot] 快通道落库异常(忽略): {}", e)
            res.update(handled=True, via="fastlane")
            return res
        if fl.get("matched") and fl.get("action") == "handoff":
            res.update(
                handoff=True, reason=str(fl.get("reason") or "非工作时间仅转人工"),
                soothing=str(fl.get("text") or guard_mod.SAFE_HANDOFF_TEXT),
                attempted=["policy", "fastlane"], via="fastlane_handoff",
            )
            return res

    # 低置信/歧义商品识别：不猜答案
    try:
        thr = settings.get_float("workflow.low_confidence_threshold", 0.35)
    except Exception:
        thr = 0.35
    low_conf = bool(
        (det.get("identified") and float(det.get("confidence") or 0.0) < thr)
        or det.get("ambiguous")
    )
    if low_conf:
        res.update(
            handoff=True,
            reason=f"商品识别低置信({float(det.get('confidence') or 0.0):.2f})/歧义，不走自动答复",
            soothing=guard_mod.SAFE_HANDOFF_TEXT,
            attempted=["policy", "detect"], via="low_confidence",
        )
        return res

    # LLM 动态边界判定（配置了模型 key 才真正调用 LLM；否则确定性 fallback）
    try:
        use_llm_eff = pipeline_mod._resolve_use_llm(None, None, store)
        timeout_s = settings.get_float("workflow.arbiter_timeout_s", 8.0)
        history_rows = _build_history(store, uid, limit=20)
        arb_ctx = {
            "uid": uid, "order": order, "category_key": ck, "product_key": pk,
            "fulfillment": fulfillment, "redeemed": redeemed, "history": history_rows,
            "store": store, "source_refs": [f"msg:{cursor_id}"],
            "origin": "real", "loaded_only": True,
        }
        v = arb_mod.adjudicate_boundary(
            content, arb_ctx, llm=None, use_llm=use_llm_eff, store=store, timeout_s=timeout_s,
            origin="real", loaded_only=True,
        )
    except Exception as e:
        v = {
            "action": "escalate", "need_human": True, "fallback": True,
            "reasons": [f"arbiter异常:{type(e).__name__}"], "matched_rule_ids": [],
            "deterministic": {},
        }
    res["arbiter"] = {
        "action": v.get("action"), "fallback": v.get("fallback"), "llm_used": v.get("llm_used"),
        "matched_rule_ids": v.get("matched_rule_ids"), "reasons": v.get("reasons"),
        "overridden_by_floor": v.get("overridden_by_floor", False),
    }
    if str(v.get("action") or "allow") != "allow" or v.get("need_human"):
        det_pol = v.get("deterministic") if isinstance(v.get("deterministic"), dict) else {}
        soothing = str(det_pol.get("suggested_reply") or pol.get("suggested_reply") or guard_mod.SAFE_HANDOFF_TEXT)
        if v.get("honesty"):
            from knowledge.baseline_rules import HONEST_AI_REPLY

            soothing = HONEST_AI_REPLY
        reason = "; ".join(str(x) for x in (v.get("reasons") or [])[:2]) or (
            "边界判定[" + ",".join(v.get("matched_rule_ids") or []) + "]"
        )
        res.update(
            handoff=True, reason=reason, soothing=soothing,
            attempted=["policy", "arbiter"], via="arbiter",
        )
        return res
    try:
        res["scene"] = scenes_mod.route_scene(
            content, order=order, policy=pol, detection=det,
            intent_key=intent_key, redeemed=redeemed,
        ).get("scene", "presale")
    except Exception:
        res["scene"] = "presale"
    return res


def _cs_fallback_text(content: str, order: dict[str, Any] | None) -> str:
    """空回合/去重补发用。有没有某课/网盘/字幕/体积走商品事实，不要回「收到啦」。

    已下单未核销且客户说「我买完了」或催要链接/激活码/怎么看 → 引导发卡密，禁止空收尾。
    边界策略 review/escalate/block 时只回安全的转人工/诚实提示，不自动发挥。
    """
    try:
        from knowledge import policy as policy_mod

        pol = policy_mod.evaluate(
            content or "", order=order if isinstance(order, dict) else None
        )
        if pol.get("requires_handoff"):
            return str(pol.get("suggested_reply") or "亲，这个问题需要人工客服为您处理，已帮您转接，请稍等～")
    except Exception:
        pass
    fact = catalog_mod.consult_fact_reply(content or "", order)
    if fact:
        return fact
    if (
        order
        and not stage_mod.is_redeemed(order)
        and (
            stage_mod.is_purchase_announcement(content or "")
            or stage_mod.is_asking_for_delivery(content or "")
        )
    ):
        return _UNREDEEMED_HINT
    if stage_mod.is_short_ack(content or ""):
        return _FALLBACK_CLOSING
    return _GENERIC_ACK


async def _send_unredeemed_guide_or_hint(
    *,
    page: Any,
    store: Any,
    uid: str,
    order: dict[str, Any] | None,
    dry_run: bool,
) -> tuple[str, bool]:
    """未核销催资料时：优先发核销教程图；已发过则改发短提示。返回 (标记, 是否发送成功)。"""
    if _test_mode_blocked(str(uid or ""), "send_guide_hint"):
        return ("test_mode_blocked", False)
    if dry_run or page is None:
        return ("dry_run", True)
    from tools import messaging as msg_mod

    sn = str((order or {}).get("orderSn") or "").strip()
    guide_sent = False
    if store is not None and sn:
        try:
            guide_sent = bool(store.is_guide_sent(sn))
        except Exception:
            guide_sent = False
    if not guide_sent:
        try:
            ok, err = await msg_mod.send_card_code_guide(page, uid=str(uid or ""))
            if ok:
                if store is not None and sn:
                    try:
                        store.mark_guide_sent(sn)
                    except Exception as e:
                        logger.warning("[bot] mark_guide_sent 失败 order_sn={}: {}", sn, e)
                return ("send_card_code_guide", True)
            logger.error("[bot] uid={} 催资料发引导图失败 err={}", uid, err)
        except Exception as e:
            logger.exception("[bot] uid={} 催资料发引导图异常: {}", uid, e)
    try:
        ok, err = await msg_mod.send_chat_message(page, _UNREDEEMED_HINT, uid=str(uid))
        if ok:
            return ("unredeemed_hint", True)
        logger.error("[bot] uid={} 催资料发卡密提示失败 err={}", uid, err)
        return ("unredeemed_hint", False)
    except Exception as e:
        logger.exception("[bot] uid={} 催资料发卡密提示异常: {}", uid, e)
        return ("unredeemed_hint", False)


def _looks_like_meta_narration(text: str) -> bool:
    """粗判 text 是不是"我刚才做了什么"式的第三人称执行报告,而不是要说给客户听的话。"""
    t = (text or "").strip()
    if not t:
        return False
    if _META_NARRATION_RE.match(t):
        return True
    # 用"客户"这种第三人称指代、又没有"您/亲"这类直接称呼客户的口吻，
    # 基本可以判定是写给自己看的总结，不是对话。
    return "客户" in t and "您" not in t and "亲" not in t


_FALLBACK_CLOSING = "好的亲，有问题随时找我哦，欢迎下次光临～"


def _buyer_last_unanswered(store: Any, uid: str) -> bool:
    """本地历史最新一条若是买家,视为还没客服回过(出站未落库=未真正回复)。"""
    try:
        latest = store.get_latest_chat_message(uid)
    except Exception:
        return True
    if latest is None:
        return True
    return str(latest["role"] or "") == "user"


async def _ensure_cs_reply_if_needed(
    page: Any,
    store: Any,
    *,
    uid: str,
    content: str,
    dry_run: bool,
    reason: str,
    cursor_id: str,
) -> bool:
    """
    买家最后一条后面没有客服回复时,强制回一句。
    用于去重提前 return 的路径——以前 S_IGNORE 只推进游标不发字,平台一直「待回复」。
    """
    if _test_mode_blocked(str(uid or ""), "ensure_cs_reply"):
        return True  # 让调用方直接结束，不发送/不推进
    if page is None:
        return False
    if not _buyer_last_unanswered(store, uid):
        return False
    preview = (content or "").strip()[:40]
    text = _cs_fallback_text(content, _LATEST_ORDERS.get(str(uid)))
    logger.info(
        "[bot] uid={} 买家末条未回(reason={}) preview={!r} → 强制兜底回复",
        uid,
        reason,
        preview,
    )
    if dry_run:
        logger.info("[bot][dry_run] 强制兜底 uid={} text={!r}", uid, text[:80])
        return True
    try:
        from tools import messaging as msg_mod

        ok, err = await msg_mod.send_chat_message(page, text, uid=str(uid))
        if ok:
            try:
                store.log_action(
                    uid=uid,
                    tool="llm_reply",
                    payload={
                        "ok": True,
                        "fallback": True,
                        "reason": reason,
                        "text": text[:200],
                        "incoming_msg_id": str(cursor_id),
                    },
                    success=True,
                )
            except Exception:
                pass
            try:
                store.upsert_conv_state(
                    uid=uid,
                    last_msg_id=cursor_id,
                    last_active_ts=int(time.time()),
                )
            except Exception:
                pass
            logger.info("[bot] uid={} 已强制兜底发送: {!r}", uid, text[:60])
            return True
        logger.error("[bot] uid={} 强制兜底发送失败 err={}", uid, err)
        return False
    except Exception as e:
        logger.exception("[bot] uid={} 强制兜底发送异常: {}", uid, e)
        return False


async def _flush_buffered_send_text(deps: dict[str, Any], page: Any, dry_run: bool) -> None:
    """将本轮 LLM 多次 ``send_text`` 调用合并为一条 DOM 消息发出。"""
    if _test_mode_blocked(str(deps.get("uid") or ""), "flush_send_text"):
        deps.pop("_send_text_parts", None)
        deps["_test_mode_blocked"] = True
        return
    _drop_unredeemed_share_queue(deps)
    parts = deps.pop("_send_text_parts", None)
    if not parts:
        return
    # 用空格拼接：若用 \\n 合并，press_sequentially 会把换行当「回车发送」，拆成多条气泡
    merged = " ".join(p for p in parts if p).strip()
    if not merged:
        return
    if dry_run or page is None:
        deps["_chat_sent_via_tool"] = True
        deps["_last_sent_text"] = merged
        logger.debug(
            "[bot] send_text 队列已合并 len={} parts={} (dry_run 或无 page,跳过 DOM)",
            len(merged),
            len(parts),
        )
        return
    from tools import messaging as msg_mod

    ok, err = await msg_mod.send_chat_message(page, merged, uid=str(deps.get("uid") or ""))
    if ok:
        deps["_chat_sent_via_tool"] = True
        deps["_last_sent_text"] = merged
        logger.info(
            "[bot] send_text 队列已合并发送 len={} parts={}",
            len(merged),
            len(parts),
        )
        store = deps.get("store")
        if store and catalog_mod.text_looks_like_share_delivery(merged):
            sn = (deps.get("order_sn") or "").strip()
            if sn:
                try:
                    store.mark_order_delivered(sn)
                except Exception as e:
                    logger.warning("[bot] mark_order_delivered 失败: {}", e)
            elif deps.get("stage") in ("S4_DELIVER", "UNIFIED"):
                logger.warning(
                    "[bot] 已发网盘但 deps.order_sn 为空,无法标记 delivered stage={}",
                    deps.get("stage"),
                )
    else:
        deps["_send_failed"] = True
        logger.error(
            "[bot] send_text 合并发送失败 err={} 预览:\n{}",
            err,
            merged[:240],
        )


def _drop_unredeemed_share_queue(deps: dict[str, Any]) -> None:
    """未核销时丢掉待发队列里的网盘全文,避免「已发货待签收」被当成可发资料。"""
    if stage_mod.may_send_share_payload(deps):
        return
    parts = list(deps.get("_send_text_parts") or [])
    if not any(catalog_mod.text_contains_share_payload(p) for p in parts):
        return
    deps["_send_text_parts"] = []
    deps["_blocked_unredeemed_share"] = True
    logger.warning(
        "[bot] uid={} 未核销拦截待发网盘话术 parts={}",
        deps.get("uid"),
        len(parts),
    )


def _strip_unredeemed_share_reply(deps: dict[str, Any], reply_text: str) -> str:
    """尾部自然语言若夹带网盘链接,未核销时整段丢弃。"""
    text = (reply_text or "").strip()
    if not text or stage_mod.may_send_share_payload(deps):
        return reply_text
    if not catalog_mod.text_contains_share_payload(text):
        return reply_text
    deps["_blocked_unredeemed_share"] = True
    logger.warning(
        "[bot] uid={} 未核销拦截尾部网盘话术 preview={!r}",
        deps.get("uid"),
        text[:80],
    )
    return ""


async def _redirect_unredeemed_share(
    deps: dict[str, Any],
    *,
    page: Any,
    dry_run: bool,
    uid: str,
    order: dict[str, Any] | None,
) -> str:
    """模型未核销却试图发资料时,改发核销引导或短提示。"""
    if _test_mode_blocked(str(uid or ""), "redirect_share"):
        return ""
    if dry_run or page is None:
        logger.info("[bot] uid={} 未核销拦截后跳过引导(干跑或无 page)", uid)
        return ""
    if deps.get("_chat_sent_via_tool") or deps.get("_send_failed"):
        return ""
    from tools import messaging as msg_mod

    fact = catalog_mod.consult_fact_reply(str(deps.get("_latest_user_text") or ""), order)
    if fact:
        try:
            ok, err = await msg_mod.send_chat_message(page, fact, uid=str(uid))
            if ok:
                deps["_chat_sent_via_tool"] = True
                logger.info("[bot] uid={} 未核销拦截后已改答商品事实: {!r}", uid, fact[:40])
                return fact
            logger.error("[bot] uid={} 未核销拦截后事实答复失败 err={}", uid, err)
        except Exception as e:
            logger.exception("[bot] uid={} 未核销拦截后事实答复异常: {}", uid, e)

    act, ok = await _send_unredeemed_guide_or_hint(
        page=page,
        store=deps.get("store"),
        uid=str(uid),
        order=order,
        dry_run=False,
    )
    if ok:
        deps["_chat_sent_via_tool"] = True
        if act == "send_card_code_guide":
            logger.info("[bot] uid={} 未核销拦截后已改发核销引导图", uid)
            return "send_card_code_guide"
        logger.info("[bot] uid={} 未核销拦截后已改发发卡密提示", uid)
        return _UNREDEEMED_HINT
    deps["_send_failed"] = True
    return ""


async def _process_chat_msg(
    ev: dict[str, Any],
    *,
    dry_run: bool,
    page: Any = None,
) -> None:
    """统一事件入口（task-9）：规范化 → 测试模式硬门禁 → 同 uid 串行 → 处理体。

    同 uid 的事件严格串行（不同 uid 互不阻塞）；非测试 UID 在测试模式下直接丢弃，
    不写库、不调 LLM、不发送、不核销、不推进游标。
    """
    raw = ev if isinstance(ev, dict) else {"content": str(ev)}
    uid0 = str(raw.get("uid") or raw.get("user_id") or raw.get("from_uid") or "").strip()
    if not uid0:
        return
    if _test_mode_blocked(uid0, "event"):
        return
    try:
        norm = pipeline_mod.normalize_event(raw, source=raw.get("event_source") or raw.get("source"))
    except Exception:
        norm = dict(raw)
    merged = dict(raw)
    merged.update({
        "uid": uid0,
        "msg_id": raw.get("msg_id") or norm.get("msg_id"),
        "content": norm.get("content") if norm.get("content") is not None else (raw.get("content") or ""),
        "from_uid": raw.get("from_uid") if raw.get("from_uid") is not None else norm.get("from_uid", uid0),
        "ts": raw.get("ts") if raw.get("ts") is not None else norm.get("ts", int(time.time())),
    })
    merged.setdefault("event_source", norm.get("event_source", "web"))
    async with pipeline_mod.session_serial(uid0):
        await _process_chat_msg_locked(merged, dry_run=dry_run, page=page)


async def _process_chat_msg_locked(
    ev: dict[str, Any],
    *,
    dry_run: bool,
    page: Any = None,
) -> None:
    """处理一条客户消息。

    落库后若 ``from_uid != uid``（非买家侧发起）则直接返回，不跑后续（避免客服消息回显二次触发）。

    在落库、去重(含 **action_log 防重启重放**) 之后，**有 page** 时顺序为:

    1. ``session_dom.activate_session``：左侧点开该 uid 会话（若 ``skip_activate_session`` 则跳过,
       因主循环点红点会话时已点过）。
    2. ``orders_fetch.refresh_latest_order_via_ui``：右侧「最新订单」→「个人订单」，
       监听 ``/latitude/order/userAllOrder``，写入 ``_LATEST_ORDERS``。
    3. ``stage.decide``：用订单、会话状态、最新消息决策 stage。
    4. ``llm_runner.arun_stage``：context 中带最近聊天记录与订单等。
    5. 写 action_log（含 ``incoming_msg_id``）；非 dry_run 时 ``messaging.send_chat_message``。

    无 page 时跳过 1～2；订单只来自本轮 UI 刷新（或本进程内先前 UI 刷新留下的缓存）。
    """
    if _test_mode_blocked(str(ev.get("uid") or ""), "process_event"):
        return
    s = store_mod.get()
    uid = ev["uid"]
    msg_id = ev["msg_id"]
    content = ev.get("content") or ""
    from_list = bool(ev.get("from_latest_convs"))
    event_src = ev.get("event_source") or ""

    # real_msg_id：若上游用合成 id 派发、同时附带真实 msg_id，用真实 id 记游标/action_log。
    real_msg_id = ev.get("real_msg_id")
    cursor_id = str(real_msg_id) if real_msg_id else str(msg_id)

    wl_raw = (settings.get("bot.whitelist_uids") or "").strip()
    if wl_raw:
        allowed = {
            c.strip()
            for c in wl_raw.replace("\n", ",").split(",")
            if c.strip()
        }
        if uid not in allowed:
            if from_list:
                logger.info(
                    "[bot] 启动会话列表同步: uid={} 不在 bot.whitelist_uids,跳过",
                    uid,
                )
            else:
                logger.info(
                    "[bot] uid={} 不在 bot.whitelist_uids 中,跳过(白名单留空=不限制)",
                    uid,
                )
            return

    # 1) 落聊天历史(无论是否回复都记)
    try:
        s.upsert_chat_message(
            msg_id=msg_id,
            uid=uid,
            role="user" if ev.get("from_uid") == uid else "mall_cs",
            content=content,
            msg_type=ev.get("msg_type") or 0,
            ts=int(ev.get("ts") or time.time()),
            raw=ev.get("raw") or {},
        )
    except Exception as e:
        logger.debug("[bot] 落 chat_message 失败(可忽略): {}", e)

    # 1b) 只接待买家发来的消息。IM 会回推「客服/主账号刚发出」的条目(新 msg_id)；
    # last_msg_id 记的是**已处理过的客户消息** id,对不上客服回显 id,去重挡不住,会再跑 LLM → 重复发图/文。
    if str(ev.get("from_uid") or "") != str(uid):
        logger.info(
            "[bot] uid={} msg_id={} 非买家发起 from_uid={!r},不触发自动回复(客服侧回显/系统 echo)",
            uid,
            msg_id,
            ev.get("from_uid"),
        )
        return

    # 2) 去重:已处理过就跳。游标(conv_state.last_msg_id)记的是 cursor_id(有真实 id 时
    # 用真实 id，没有才用事件自带的 msg_id)——同一条客户消息不管这次是用真实 id 还是
    # 合成 id 派发，只要游标已经等于其中任一个，就说明已经处理过。
    # 例外:若游标已推进但本地历史最新仍是买家(例如曾经 S_IGNORE 只记账不发字),
    # 必须补发客服回复,否则平台一直「待回复」、红点轮询空转。
    conv = s.get_conv_state(uid)
    _conv_last = str((conv or {}).get("last_msg_id") or "")
    if conv and _conv_last in (str(msg_id), cursor_id):
        if await _ensure_cs_reply_if_needed(
            page,
            s,
            uid=uid,
            content=content,
            dry_run=dry_run,
            reason="dedup_cursor_but_buyer_unanswered",
            cursor_id=cursor_id,
        ):
            return
        if from_list:
            logger.info(
                "[bot] 启动会话列表同步: uid={} msg_id={} 与库中 last_msg_id 相同,"
                "且已有客服回复,跳过",
                uid, msg_id,
            )
        else:
            logger.debug("[bot] uid={} msg_id={} 已处理且已回复,跳", uid, msg_id)
        return

    # 2a) action_log 已成功接待过该消息（重启后 conv 游标可能未写上，或本轮走的是另一个
    # 合成 id 但底层其实是同一条真实消息）。
    # 真实 msg_id(cursor_id 来自 real_msg_id 时)不会随摘要文本变化而变,一旦命中过就
    # 一直有效,不设时间窗口。
    # sync_unread_*/sync_dom_* 这类合成 id 本身则是左栏摘要文本哈希出来的,不是拼多多
    # 真实消息 id——摘要文本渲染滞后时可能和几分钟前已处理完的旧摘要撞出同一个哈希,
    # 误判成"已处理过的老消息"而漏跑,所以只信任较短时间窗口内的命中记录。
    _dedup_hit = False
    if real_msg_id and s.has_replied_to_incoming_msg_id(uid, str(real_msg_id)):
        _dedup_hit = True
    if not _dedup_hit:
        _mid_s = str(msg_id)
        _is_synthetic = _mid_s.startswith("sync_unread_") or _mid_s.startswith("sync_dom_")
        _dedup_hit = (
            s.has_replied_to_incoming_msg_id(uid, _mid_s, max_age_seconds=300)
            if _is_synthetic
            else s.has_replied_to_incoming_msg_id(uid, _mid_s)
        )
        if _is_synthetic and not _dedup_hit and s.has_replied_to_incoming_msg_id(uid, _mid_s):
            logger.warning(
                "[bot] uid={} msg_id={} 合成 id 命中了 5 分钟以外的旧 action_log 记录,"
                "判定为摘要文本哈希撞车而非真重复,继续正常处理(不跳过)",
                uid,
                msg_id,
            )
    if _dedup_hit:
        if await _ensure_cs_reply_if_needed(
            page,
            s,
            uid=uid,
            content=content,
            dry_run=dry_run,
            reason="dedup_action_log_but_buyer_unanswered",
            cursor_id=cursor_id,
        ):
            return
        logger.info(
            "[bot] uid={} msg_id={} action_log 已有成功接待且已回复,跳过",
            uid,
            msg_id,
        )
        try:
            s.upsert_conv_state(
                uid=uid,
                last_msg_id=cursor_id,
                last_active_ts=int(time.time()),
            )
        except Exception:
            pass
        return

    # 3) 左侧会话 → 右侧订单 tab → 拦截 userAllOrder（与 dry_run 无关）
    ui_order_refreshed: bool | None = None
    if page is not None:
        ui_order_refreshed = False
        # 5a 左侧：选中当前客户会话（主循环点红点时已激活,跳过二次点击）
        skip_activate = bool(ev.get("skip_activate_session"))
        if not skip_activate:
            try:
                from tools import session_dom as sd_mod

                prefer_unread = event_src in (
                    "ui_chat_list",
                    "http_chat_list",
                )
                ok = await sd_mod.activate_session(
                    page,
                    uid,
                    content_preview=(content or "")[:220],
                    prefer_unread_badge=prefer_unread,
                )
                if not ok:
                    logger.warning(
                        "[bot] session_dom 未选中左侧会话 uid={} source={} (可手动点中)",
                        uid,
                        event_src or "?",
                    )
            except Exception as e:
                logger.warning("[bot] session_dom.activate_session 异常 uid={}: {}", uid, e)
        else:
            logger.debug(
                "[bot] skip_activate_session uid={} src={},点红点会话时已激活",
                uid,
                event_src or "?",
            )

        # 5b 右侧：最新订单 → 个人订单 → 等 userAllOrder
        try:
            from tools import orders_fetch as of_mod

            fresh = await of_mod.refresh_latest_order_via_ui(page, uid)
            if fresh:
                _LATEST_ORDERS[uid] = fresh
                ui_order_refreshed = True
                logger.info(
                    "[bot] UI 刷新订单 uid={} order_sn={} status={!r}",
                    uid,
                    fresh.get("orderSn"),
                    (fresh.get("orderStatusStr") or "")[:60],
                )
            else:
                logger.debug(
                    "[bot] UI 刷新订单 uid={} refresh_latest_order_via_ui 未返回订单 dict",
                    uid,
                )
        except Exception as e:
            logger.warning("[bot] 订单 UI 刷新异常 uid={}: {}", uid, e)

    # 6) 决策阶段：订单 + 会话状态 + 聊天历史 + 最新消息
    order = _LATEST_ORDERS.get(uid)
    # 把当前订单落一份到 order_state,否则 guide_sent_at/redeemed_at 等标记字段没有行可写,
    # is_guide_sent/mark_guide_sent 全变成空操作(此前 core/stage.py 的判断一直生效不了)。
    if order and order.get("orderSn"):
        try:
            s.upsert_order(order)
        except Exception as e:
            logger.debug("[bot] upsert_order 失败(不影响主流程) uid={}: {}", uid, e)
    hist_limit = settings.get_int("bot.chat_history_limit", 30)
    history = _build_history(s, uid, limit=hist_limit)
    context = {
        "uid": uid,
        "latest_message": content,
        "msg_type": ev.get("msg_type") or 0,
        "order": order,
        "conv_state": conv,
        "history": history,
    }
    o_sn = (order or {}).get("orderSn") if order else None
    o_st = (order or {}).get("orderStatusStr") if order else ""
    hist_has_pan = any(
        catalog_mod.text_looks_like_share_delivery(str(h.get("content") or ""))
        and (h.get("role") or "") != "user"
        for h in history
    )
    logger.info(
        "[bot] stage.decide 输入 uid={} src={} ui_refresh={} "
        "order_sn={} order_status={!r} conv_last_msg_id={} history_n={} "
        "history_has_pan={} preview={!r}",
        uid,
        event_src or "-",
        ui_order_refreshed,
        o_sn or "-",
        (o_st or "")[:60] if o_st else "-",
        (conv or {}).get("last_msg_id") or "-",
        len(history),
        hist_has_pan,
        (content or "")[:80],
    )
    decided_stage, reason = stage_mod.decide(context)
    policy_ctx = context.get("policy") if isinstance(context.get("policy"), dict) else None
    # 兜底：边界策略要求转人工/阻断时，决不允许继续走 LLM/自动事实回复
    if context.get("policy_requires_handoff") and decided_stage not in ("S_HUMAN",):
        decided_stage = "S_HUMAN"
        reason = f"{reason} | policy-guard-override"
    src = "会话列表" if from_list else (event_src or "WS/HTTP")
    logger.info(
        "[bot] uid={} stage={} reason={} (来源:{})",
        uid, decided_stage, reason, src,
    )

    # 6b) S_IGNORE:"客户最新消息"其实是拼多多系统横幅(非客户真实提问)——
    # 只推进游标避免反复重扫同一条,不回复、不转人工告警(同一条店铺级横幅会在
    # 多个会话里反复出现,每次都告警等于刷屏,店主自己在拼多多后台就能看到)。
    if decided_stage == "S_IGNORE":
        s.upsert_conv_state(
            uid=uid,
            last_msg_id=cursor_id,
            last_active_ts=int(time.time()),
        )
        s.log_action(uid=uid, stage=decided_stage, tool="ignored",
                     payload={
                         "reason": reason,
                         "msg_in": content,
                         "incoming_msg_id": cursor_id,
                     },
                     success=True)
        return

    # 6c) 工作流 v2 预路由：快通道（营业时间/夜间模式/已审核 FAQ）→ 低置信 → LLM arbiter 动态判定。
    #     - 快通道命中：输出校验 → 发送 + 回执 → 记 action_log 并推进游标（直接收口，不调 LLM）。
    #     - 需要转人工：落到下面的 S_HUMAN 分支统一安抚 + handoff 工单。
    #     - allow 且未命中快通道：继续 legacy 阶段/统一 Agent 生成（生成后仍强制输出校验）。
    v2_info: dict[str, Any] = {}
    if decided_stage != "S_HUMAN":
        try:
            v2_info = await _workflow_v2_pre_route(
                s, uid, content or "", order, page=page, dry_run=dry_run,
                cursor_id=cursor_id, event_source=event_src or "web",
            )
        except Exception as e:
            logger.warning("[bot] 工作流v2预路由异常(保守转人工) uid={}: {}", uid, e)
            v2_info = {
                "handoff": True, "reason": f"工作流v2异常:{type(e).__name__}",
                "soothing": "亲，这边需要人工客服为您进一步核实处理，已帮您转接，请稍等～",
                "attempted": ["workflow_v2"], "via": "exception",
            }
        if v2_info.get("handled"):
            return
        if v2_info.get("handoff"):
            decided_stage = "S_HUMAN"
            reason = f"{reason} | 工作流v2[{v2_info.get('via') or 'handoff'}]:{v2_info.get('reason') or ''}"
            try:
                context["workflow_v2"] = {
                    "handoff": True, "reason": v2_info.get("reason"),
                    "scene": v2_info.get("scene") or "aftersale", "via": v2_info.get("via"),
                }
            except Exception:
                pass

    # 7) S_HUMAN:转人工 = 飞书通知 + 先回客户一句(最新是买家就必须有客服回复)
    if decided_stage == "S_HUMAN":
        s.upsert_conv_state(
            uid=uid,
            last_msg_id=cursor_id,
            last_active_ts=int(time.time()),
        )
        from tools import notify
        notify.send_feishu(
            "escalate",
            title="转人工告警",
            text=f"uid={uid}\n触发原因:{reason}\n最新消息:{content[:120]}",
        )
        human_text = "亲，这个问题我帮您转给人工客服处理，请稍等片刻～"
        if policy_ctx and policy_ctx.get("requires_handoff") and policy_ctx.get("suggested_reply"):
            human_text = str(policy_ctx["suggested_reply"])
        elif v2_info.get("soothing"):
            human_text = str(v2_info["soothing"])
        elif v2_info.get("guard_violations"):
            try:
                from knowledge import output_guard as guard_mod

                human_text = guard_mod.pick_safe_reply(
                    list(v2_info.get("guard_violations") or []),
                    is_ai_question=bool(guard_mod.AI_QUESTION_RE.search(content or "")),
                )
            except Exception:
                pass
        # 输出校验（安抚话术同样不承诺/不泄露；保证 AI 身份诚实）
        if v2_info.get("via") in ("fastlane_guard", "fastlane_handoff", "low_confidence"):
            try:
                from knowledge import output_guard as guard_mod

                g_h = _validate_reply_text(human_text, content or "", v2_info.get("kb") or {})
                if not g_h.get("ok"):
                    human_text = guard_mod.pick_safe_reply(
                        list(g_h.get("violations") or []),
                        is_ai_question=bool(guard_mod.AI_QUESTION_RE.search(content or "")),
                    )
            except Exception:
                pass
        sent_ok = False
        if not dry_run and page is not None:
            try:
                from tools import messaging as msg_mod

                if _test_mode_blocked(str(uid), "send_human"):
                    raise RuntimeError("test_mode_blocked")
                sent_ok, err = await msg_mod.send_chat_message(
                    page, human_text, uid=str(uid),
                )
                if not sent_ok:
                    logger.error("[bot] uid={} 转人工安抚句发送失败 err={}", uid, err)
            except Exception as e:
                logger.exception("[bot] uid={} 转人工安抚句发送异常: {}", uid, e)
        handoff_reason = str(v2_info.get("reason") or reason)
        handoff_id = _persist_legacy_handoff(
            s, uid, content or "", order,
            reason=handoff_reason[:200], scene=str(v2_info.get("scene") or "aftersale"),
            intent=str(v2_info.get("intent") or ""),
            detected=v2_info.get("detection") if isinstance(v2_info.get("detection"), dict) else None,
            attempted=list(v2_info.get("attempted") or ["policy"]),
        )
        s.log_action(uid=uid, stage=decided_stage, tool="escalate",
                     payload={
                         "reason": reason,
                         "msg_in": content,
                         "reply": human_text,
                         "incoming_msg_id": cursor_id,
                         "handoff_id": handoff_id,
                         "workflow_v2": bool(v2_info),
                         "handoff_reason": v2_info.get("reason") or "",
                     },
                     success=True)
        return

    # 7b) S_IMAGE_CODE_HINT:客户该发卡密时发了图片,系统不识图 → 固定模板提示改发文字,
    # 不经 LLM(避免模型编出"正在为您核实图片"这类不存在的处理过程)
    if decided_stage == "S_IMAGE_CODE_HINT":
        hint_text = "亲，图片这边没法自动识别哦～麻烦把卡券码上的那串数字打出来或复制发给我们，我们马上帮您核销发资料～"
        sent_ok = False
        if not dry_run and page is not None:
            try:
                from tools import messaging as msg_mod

                sent_ok, err = await msg_mod.send_chat_message(page, hint_text, uid=str(uid))
                if not sent_ok:
                    logger.error("[bot] uid={} 图片提示发送失败 err={}", uid, err)
            except Exception as e:
                logger.exception("[bot] uid={} 图片提示发送异常: {}", uid, e)
        else:
            logger.info(
                "[bot][DRY_RUN] uid={} 不发送(干跑或无 page),图片提示内容:\n{}",
                uid, hint_text,
            )
        s.log_action(uid=uid, stage=decided_stage, tool="send_text",
                     payload={
                         "reason": reason,
                         "reply": hint_text,
                         "msg_in": content,
                         "dry_run": dry_run,
                         "incoming_msg_id": cursor_id,
                     },
                     success=bool(sent_ok) or dry_run or page is None)
        s.upsert_conv_state(
            uid=uid,
            last_msg_id=cursor_id,
            last_active_ts=int(time.time()),
        )
        return

    # 7c) 有没有某课 / 网盘 / 字幕 / 体积：对照 catalog/FAQ 直接答，空回合禁止甩「收到啦」。
    if (
        decided_stage in ("UNIFIED", "S1_CONSULT", "S4_DELIVER")
        and not stage_mod.detect_card_code(content or "")
    ):
        hints: list[str] = []
        if page is not None:
            try:
                hints = await catalog_mod.collect_visible_goods_ids(page)
            except Exception as e:
                logger.debug("[bot] 收集可见 goods_id 失败: {}", e)
        fact = catalog_mod.consult_fact_reply(
            content or "",
            order,
            hint_goods_ids=hints,
            prefer_chat_hints=True,
        )
        if fact:
            logger.info(
                "[bot] uid={} 事实口径 hints={} order_gid={} reply={!r}",
                uid,
                hints,
                catalog_mod.extract_order_goods(order).get("goods_id") or "-",
                fact[:40],
            )
            sent_ok = False
            if not dry_run and page is not None:
                try:
                    from tools import messaging as msg_mod

                    sent_ok, err = await msg_mod.send_chat_message(
                        page, fact, uid=str(uid),
                    )
                    if not sent_ok:
                        logger.error("[bot] uid={} 知识库口径发送失败 err={}", uid, err)
                except Exception as e:
                    logger.exception("[bot] uid={} 知识库口径发送异常: {}", uid, e)
            else:
                logger.info(
                    "[bot][DRY_RUN] uid={} 知识库口径:\n{}",
                    uid, fact,
                )
                sent_ok = True
            s.log_action(
                uid=uid, stage=decided_stage, tool="qa_fact",
                payload={
                    "reason": reason,
                    "reply": fact,
                    "msg_in": content,
                    "dry_run": dry_run,
                    "incoming_msg_id": cursor_id,
                },
                success=bool(sent_ok) or dry_run or page is None,
            )
            s.upsert_conv_state(
                uid=uid,
                last_msg_id=cursor_id,
                last_active_ts=int(time.time()),
            )
            logger.info("[bot] uid={} 已按商品知识库作答 preview={!r}", uid, fact[:40])
            return

    # 7d) 「我买完了」+ 未核销订单 → 直接要卡密，禁止甩「收到啦」。
    if (
        decided_stage in ("UNIFIED", "S1_CONSULT", "S2_GUIDE")
        and order
        and not stage_mod.is_redeemed(order)
        and stage_mod.is_purchase_announcement(content or "")
        and not stage_mod.detect_card_code(content or "")
    ):
        hint = _UNREDEEMED_HINT
        logger.info("[bot] uid={} 已下单未核销且客户称已买完 → 引导发卡密", uid)
        sent_ok = False
        if not dry_run and page is not None:
            try:
                from tools import messaging as msg_mod

                sent_ok, err = await msg_mod.send_chat_message(
                    page, hint, uid=str(uid),
                )
                if not sent_ok:
                    logger.error("[bot] uid={} 买完引导发卡密失败 err={}", uid, err)
            except Exception as e:
                logger.exception("[bot] uid={} 买完引导发卡密异常: {}", uid, e)
        else:
            logger.info("[bot][DRY_RUN] uid={} 买完引导:\n{}", uid, hint)
            sent_ok = True
        s.log_action(
            uid=uid, stage=decided_stage, tool="purchase_redeem_hint",
            payload={
                "reason": reason,
                "reply": hint,
                "msg_in": content,
                "dry_run": dry_run,
                "incoming_msg_id": cursor_id,
            },
            success=bool(sent_ok) or dry_run or page is None,
        )
        s.upsert_conv_state(
            uid=uid,
            last_msg_id=cursor_id,
            last_active_ts=int(time.time()),
        )
        return

    # 7e) 要链接/激活码/怎么看 + 未核销 → 发核销教程图（已发过则催卡密），禁止「收到啦」。
    if (
        decided_stage in ("UNIFIED", "S1_CONSULT", "S2_GUIDE", "S4_DELIVER")
        and order
        and not stage_mod.is_redeemed(order)
        and stage_mod.is_asking_for_delivery(content or "")
        and not stage_mod.detect_card_code(content or "")
    ):
        logger.info(
            "[bot] uid={} 已下单未核销且客户催要资料/观看方式 → 发核销引导",
            uid,
        )
        act, sent_ok = await _send_unredeemed_guide_or_hint(
            page=page, store=s, uid=str(uid), order=order, dry_run=dry_run,
        )
        if dry_run or page is None:
            logger.info(
                "[bot][DRY_RUN] uid={} 催资料引导 action={}",
                uid, act,
            )
            sent_ok = True
        reply_mark = (
            "send_card_code_guide" if act == "send_card_code_guide" else _UNREDEEMED_HINT
        )
        s.log_action(
            uid=uid, stage=decided_stage, tool="ask_delivery_redeem_guide",
            payload={
                "reason": reason,
                "reply": reply_mark,
                "action": act,
                "msg_in": content,
                "dry_run": dry_run,
                "incoming_msg_id": cursor_id,
            },
            success=bool(sent_ok) or dry_run or page is None,
        )
        s.upsert_conv_state(
            uid=uid,
            last_msg_id=cursor_id,
            last_active_ts=int(time.time()),
        )
        return

    # 8) 其它 stage 走 LLM(或模板)
    deps = {
        "store": s,
        "page": page,
        "uid": uid,
        "stage": decided_stage,
        "dry_run": dry_run,
        "_chat_sent_via_tool": False,
        "_redeem_success": False,
        "order_sn": str((order or {}).get("orderSn") or ""),
        "order": order,
        "_latest_user_text": content,
        "policy": policy_ctx,
        "fulfillment": str(v2_info.get("fulfillment") or ""),
        "scene": str(v2_info.get("scene") or ""),
    }
    try:
        reply_text = await llm_runner.arun_stage(decided_stage, context, deps)
    except Exception as e:
        logger.exception("[bot] LLM 调用失败 uid={} stage={}: {}", uid, decided_stage, e)
        reply_text = ""

    # 核销成功后按当前订单商品对齐资料,禁止围棋单发出国学链接。
    if deps.get("_redeem_success"):
        aligned, align_act = catalog_mod.bind_send_parts_to_order(
            list(deps.get("_send_text_parts") or []),
            order,
        )
        deps["_send_text_parts"] = aligned
        logger.info(
            "[bot] uid={} 核销后资料对齐 action={} goods_id={}",
            uid,
            align_act,
            catalog_mod.extract_order_goods(order).get("goods_id") or "-",
        )

    # S3 或 UNIFIED 核销成功后:若本轮还没发出本单网盘,程序按订单 goods_id 注入。
    need_deliver = bool(deps.get("_redeem_success")) and not deps.get("_chat_sent_via_tool")
    if need_deliver:
        queued = " ".join(deps.get("_send_text_parts") or [])
        already_pan = catalog_mod.text_looks_like_share_delivery(queued)
        if already_pan:
            if decided_stage == "S3_REDEEM":
                logger.info("[bot] uid={} 核销成功且队列已含本单网盘,跳过 S4 兜底", uid)
        else:
            item = catalog_mod.lookup_for_order(order)
            if item is not None:
                deps.setdefault("_send_text_parts", []).append(item.to_message())
                logger.info(
                    "[bot] uid={} 核销成功未见网盘,已按本单映射注入资料 title={!r}",
                    uid,
                    (item.title or "")[:40],
                )
            else:
                deps["stage"] = "S4_DELIVER"
                try:
                    reply_s4 = await llm_runner.arun_stage("S4_DELIVER", context, deps)
                except Exception as e:
                    logger.exception(
                        "[bot] S4 发资料失败(核销后兜底) uid={}: {}", uid, e,
                    )
                    reply_s4 = ""
                parts = [p for p in (reply_text.strip(), (reply_s4 or "").strip()) if p]
                reply_text = "\n".join(parts)
                if parts:
                    logger.info(
                        "[bot] uid={} 核销成功且映射未命中,已兜底执行 S4 (合并回复 {} 段)",
                        uid,
                        len(parts),
                    )
                else:
                    logger.warning(
                        "[bot] uid={} 核销成功但无资料映射且 S4 未产出文案",
                        uid,
                    )

    await _flush_buffered_send_text(deps, page, dry_run)

    reply_text = _strip_unredeemed_share_reply(deps, reply_text)

    # 尾部文案如果是"已回复客户/已告知客户……"这种第三人称执行报告(模型总结自己
    # 刚做了什么,不是说给客户听的话),直接清空——发出去客户会一头雾水(2026-08-13
    # 实际发生过:客户问有没有AI课程,模型该说的都用 send_text 发完了,结尾又写了句
    # "已回复客户，告知目前没有AI课程，并引导查看其他相关课程。"，被当成新内容又发了
    # 一遍)。提示词已经要求模型别这么写，这里再兜底一道。
    if reply_text.strip() and _looks_like_meta_narration(reply_text):
        logger.info(
            "[bot] uid={} 尾部文案疑似模型自己的执行总结(非客户话术),丢弃不发: {!r}",
            uid,
            reply_text[:120],
        )
        reply_text = ""

    # 8a) 输出校验（禁词/价格幻觉/长度/重复/第三人称/AI 身份/内部泄露）：
    #     校验失败 → 安全模板 + 转人工工单，绝不把不合格候选发给客户。
    v2_guard_fail: dict[str, Any] | None = None
    if reply_text.strip():
        g_legacy = _validate_reply_text(
            reply_text, content or "", v2_info.get("kb") if isinstance(v2_info.get("kb"), dict) else {},
        )
        if not g_legacy.get("ok"):
            v2_guard_fail = g_legacy
            try:
                from knowledge import output_guard as guard_mod

                viol = list(g_legacy.get("violations") or [])
                reply_text = guard_mod.pick_safe_reply(
                    viol, is_ai_question=bool(guard_mod.AI_QUESTION_RE.search(content or "")),
                )
            except Exception:
                reply_text = "亲，这个问题需要人工客服为您进一步核实处理，已帮您转接，请稍等～"
            try:
                s.log_action(
                    uid=uid, stage="output_guard", tool="output_guard",
                    payload={
                        "ok": False, "violations": list(g_legacy.get("violations") or []),
                        "attempts": 1, "via": "legacy_bot", "incoming_msg_id": cursor_id,
                    },
                    success=False,
                )
            except Exception:
                pass
            try:
                _persist_legacy_handoff(
                    s, uid, content or "", order,
                    reason=("输出校验失败:" + ",".join(g_legacy.get("violations") or []))[:200],
                    scene=str(v2_info.get("scene") or "presale"),
                    intent=str(v2_info.get("intent") or ""),
                    detected=v2_info.get("detection") if isinstance(v2_info.get("detection"), dict) else None,
                    attempted=["policy", "generate", "output_guard"],
                )
            except Exception:
                pass
            logger.warning(
                "[bot] uid={} 输出校验失败，已改安全模板并转人工 violations={}",
                uid, g_legacy.get("violations"),
            )

    # 8b) 补发尾部 reply_text(若有)。**必须在 step 9 写 action_log 之前跑完**——
    # 之前的顺序是先落 success 再发送,送达失败(如 no_input_or_send)也照样记 success=True,
    # 之后 has_replied_to_incoming_msg_id 会把这条客户消息当成"已成功接待"，永久跳过，
    # 客户实际上从没收到回复(2026-08-13 uid=3254781995 核销成功但资料链接没发出去就是这样漏的)。
    # 用 deps["_send_failed"] 记录本轮任一次真实 DOM 发送失败,写 action_log 时一并纳入判定。
    if dry_run:
        logger.warning("[bot][DRY_RUN] uid={} 不发送(已勾选干跑),回复内容已落 action_log:\n{}",
                       uid, reply_text[:300])
    elif page is None:
        logger.warning(
            "[bot] uid={} 无 Playwright page,跳过页面发送(仅 action_log):\n{}",
            uid, reply_text[:300],
        )
    elif not reply_text.strip():
        logger.info("[bot] uid={} 回复为空,跳过发送", uid)
    elif deps.get("_chat_sent_via_tool"):
        # 本轮工具已向会话发过内容(send_text 合并发送 / 引导图等)。
        # 尾部自然语言经常是换种说法的同义复读,子串去重挡不住
        # (2026-08-14:卡密错误「好像不对」+「没查到订单」两连发)。
        # 有补充请再调 send_text(会进合并队列),不要靠尾部 reply 补发。
        logger.info(
            "[bot] uid={} LLM 工具已向会话发过消息,跳过对最终 reply 的 DOM 发送 "
            "(尾部模型文案 len={}, 仍已写入 action_log)",
            uid,
            len(reply_text.strip()),
        )
    else:
        try:
            from tools import messaging as msg_mod

            ok, err = await msg_mod.send_chat_message(page, reply_text, uid=str(uid))
            if ok:
                deps["_chat_sent_via_tool"] = True
                logger.info("[bot] uid={} 已通过 DOM 发送 len={}", uid, len(reply_text))
            else:
                deps["_send_failed"] = True
                logger.error("[bot] uid={} DOM 发送失败 err={} 文案预览:\n{}",
                             uid, err, reply_text[:200])
        except Exception as e:
            deps["_send_failed"] = True
            logger.exception("[bot] uid={} DOM 发送异常: {}", uid, e)

    if deps.get("_blocked_unredeemed_share"):
        redirected = await _redirect_unredeemed_share(
            deps, page=page, dry_run=dry_run, uid=str(uid), order=order,
        )
        if redirected and redirected != "send_card_code_guide":
            reply_text = redirected

    # 8c) 买家最新一条必须有客服回复:模型空回合时兜底一句,避免红点空转、客户没回声
    if (
        not dry_run
        and page is not None
        and not deps.get("_chat_sent_via_tool")
        and not deps.get("_send_failed")
        and not stage_mod.is_platform_banner(content or "")
    ):
        fallback = _cs_fallback_text(content or "", order)
        try:
            g_fb = _validate_reply_text(
                fallback, content or "", v2_info.get("kb") if isinstance(v2_info.get("kb"), dict) else {},
            )
            if not g_fb.get("ok"):
                from knowledge import output_guard as guard_mod

                fallback = guard_mod.pick_safe_reply(
                    list(g_fb.get("violations") or []),
                    is_ai_question=bool(guard_mod.AI_QUESTION_RE.search(content or "")),
                )
        except Exception:
            pass
        try:
            from tools import messaging as msg_mod

            ok, err = await msg_mod.send_chat_message(page, fallback, uid=str(uid))
            if ok:
                deps["_chat_sent_via_tool"] = True
                reply_text = fallback
                logger.info("[bot] uid={} 模型未出站,已兜底发送收尾/确认句", uid)
            else:
                deps["_send_failed"] = True
                logger.error("[bot] uid={} 兜底发送失败 err={}", uid, err)
        except Exception as e:
            deps["_send_failed"] = True
            logger.exception("[bot] uid={} 兜底发送异常: {}", uid, e)

    # 9) 写 action_log + 更新 conv_state
    # success 必须同时满足"确实产出了内容"且"没有已知的发送失败"——只看 reply_text 非空
    # 会把"LLM 说完了但没发出去"误记成接待成功,导致这条客户消息被去重逻辑永久跳过。
    send_ok = not deps.get("_send_failed")
    s.log_action(
        uid=uid, stage=decided_stage, tool="llm_reply",
        payload={
            "reason": reason,
            "reply": reply_text,
            "msg_in": content,
            "dry_run": dry_run,
            "incoming_msg_id": cursor_id,
            "workflow_v2_guard_failed": bool(v2_guard_fail),
        },
        success=(bool(reply_text.strip()) or bool(deps.get("_chat_sent_via_tool"))) and send_ok,
    )
    done_ts = time.time()
    s.upsert_conv_state(
        uid=uid,
        last_msg_id=cursor_id,
        last_active_ts=int(done_ts),
    )



def _build_history(store, uid: str, limit: int = 20) -> list[dict[str, str]]:
    rows = store.list_chat_messages_recent(uid, limit=limit)
    return [
        {"role": r["role"], "content": r["content"] or ""}
        for r in rows
    ]


async def _drain_red_dot_sessions(page: Any, *, dry_run: bool) -> int:
    """发现红点 → 点「待办任务」→ 逐个点开会话拉 chat/list → 处理。返回处理条数。"""
    from tools import chat_fetch as cf_mod
    from tools import left_panel_scan as lp_scan

    rows = await lp_scan.collect_rows_needing_action(page)
    if not rows:
        return 0

    logger.info("[bot] 发现 {} 条红点会话,先点「待办任务」再逐个打开", len(rows))
    await cf_mod.click_pending_tasks(page)
    await asyncio.sleep(0.5)
    # 切到待办后列表可能刷新,再扫一轮
    rows = await lp_scan.collect_rows_needing_action(page)
    if not rows:
        logger.info("[bot] 点「待办任务」后未再扫到红点,本轮结束")
        return 0

    handled = 0
    seen: set[str] = set()
    for row in rows:
        uid = (row.get("uid") or "").strip()
        if not uid:
            logger.debug("[bot] 跳过无 uid 红点行 preview={!r}", (row.get("preview") or "")[:80])
            continue
        if _test_mode_blocked(uid, "drain_red_dot"):
            continue
        if uid in seen:
            continue
        seen.add(uid)

        ev = await cf_mod.fetch_latest_via_session_click(
            page,
            uid,
            content_preview=(row.get("preview") or "")[:220],
        )
        if not ev:
            logger.warning(
                "[bot] uid={} 点击后 chat/list 与聊天 DOM 均未拿到买家消息,跳过",
                uid,
            )
            continue
        # 本轮已点开会话,处理时不必再点左侧
        ev["skip_activate_session"] = True
        try:
            await _process_chat_msg(ev, dry_run=dry_run, page=page)
            handled += 1
        except Exception as e:
            logger.exception("[bot] 处理红点会话失败 uid={}: {}", uid, e)
    return handled


async def run(stop_event: asyncio.Event,
              *,
              headless: bool | None = None,
              session_holder: dict | None = None,
              force_relogin: bool = False,
              on_login_required: Any = None,
              on_login_completed: Any = None) -> None:
    """主循环。GUI BotWorker 在自己的事件循环里调用此函数。

    消息入口仅一种:轮询左侧红点 → 点「待办任务」→ 点红点会话 → chat/list。
    """
    configure_llm_log_sink()
    if not settings.get_bool("bot.enabled", True):
        logger.warning("[bot] settings.bot.enabled=false,启动后立即退出")
        return

    dry_run = settings.get_bool("bot.dry_run", False)
    if dry_run:
        logger.info("[bot] bot.dry_run=true：LLM 结果仅写库/日志，不尝试页面发送")
    else:
        logger.info(
            "[bot] bot.dry_run=false：回复将经 tools/messaging 尝试 DOM 发送",
        )

    if headless is None:
        headless = False

    # 双端接线（task-8 runtime.targets）：默认 web 保持旧行为；client_cdp 不可用不静默切 web；
    # client_import 仅导入不可自动发送 → 明确拒绝启动（require_send=True 抛 TargetUnavailable）。
    from runtime import targets as targets_mod

    try:
        target_handle = await targets_mod.open_target(
            None,
            headless=headless,
            force_relogin=force_relogin,
            on_login_required=on_login_required,
            on_login_completed=on_login_completed,
            require_send=True,
        )
    except Exception as e:
        msg = f"[bot] 启动目标不可用，拒绝启动（不静默切换 web）: {type(e).__name__}: {e}"
        logger.error(msg)
        if session_holder is not None:
            session_holder["error"] = msg
            session_holder["target_error"] = str(e)
            session_holder["target_error_type"] = type(e).__name__
        if type(e).__name__ in (
            "TargetConfigError", "CdpUnreachableError", "CdpTargetNotFoundError",
            "CdpEndpointInvalidError",
        ):
            raise
        return
    if session_holder is not None:
        try:
            session_holder["target"] = target_handle.to_dict()
            session_holder["mode"] = target_handle.mode
        except Exception:
            session_holder["mode"] = getattr(target_handle, "mode", "")

    async with target_handle:
        sess = target_handle.session
        if sess is None:
            logger.error("[bot] target mode={} 无可用 session/不可发送，退出", target_handle.mode)
            if session_holder is not None:
                session_holder["error"] = f"target mode {target_handle.mode} 无可发送 session"
            return
        if session_holder is not None:
            session_holder["session"] = sess
        logger.info(
            "[bot] target mode={}（{}）进入主循环:红点轮询 → 待办任务 → 点会话 → chat/list",
            getattr(target_handle, "mode", "web"), getattr(target_handle, "requested_mode", "web"),
        )

        # 启动先点一次待办,尽量落到待办列表视图
        try:
            from tools import chat_fetch as cf_mod
            await cf_mod.click_pending_tasks(sess.page)
        except Exception as e:
            logger.debug("[bot] 启动点「待办任务」失败(可忽略): {}", e)

        while not stop_event.is_set():
            try:
                n = await _drain_red_dot_sessions(sess.page, dry_run=dry_run)
                if n:
                    logger.info("[bot] 本轮处理红点会话 {} 条", n)
            except Exception as e:
                logger.exception("[bot] 红点轮询异常: {}", e)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=_RED_DOT_POLL_INTERVAL)
                break
            except asyncio.TimeoutError:
                continue

        logger.info("[bot] 收到停止信号,退出主循环")
        if session_holder is not None:
            session_holder.pop("session", None)
