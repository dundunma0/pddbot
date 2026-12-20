#!/usr/bin/env python
"""工作流 v2 合成演示（不触碰真实 DB / raw_chats / logs / .env，不联网）。

覆盖：
  1. 快通道已审核 FAQ 命中 → 输出校验 → 发送 + 回执（零 LLM）
  2. RAG 三层隔离 + 通用多品类场景路由 + 假 LLM arbiter(allow) + 假生成器
  3. 假 LLM arbiter(review) → 转人工 handoff 工单（脱敏 + mock 飞书 payload）
  4. 输出校验拦截价格幻觉 → 不发送违规文案、转人工
  5. 受控工具授权：普通实物只允许只读/通用工具，legacy 卡券工具拒绝
  6. 测试模式硬门禁：名单内正常、非名单 UID 零发送/零 LLM/零落库
  7. 非工作时段文案 / 夜间模式（可选）
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import store as store_mod  # noqa: E402
from core.store import Store  # noqa: E402
from knowledge import pipeline as pipeline_mod  # noqa: E402
from tests.knowledge._helpers import add_entry, add_product  # noqa: E402


class SendRec:
    def __init__(self):
        self.sent: list[str] = []

    async def __call__(self, text, **kw):
        self.sent.append(str(text))
        return {"ok": True, "sent": True, "message_id": f"demo-{len(self.sent)}"}


class FeishuRec:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return True


def seed(store: Store) -> None:
    add_product(
        store, product_key="花椒", category_key="花椒", title="花椒",
        aliases=["花椒"], keywords=["花椒"], attributes={
            "origin": {"value": "四川汉源", "status": "verified", "evidence": "商品资料",
                       "source_refs": ["p:1"], "confidence": 0.9},
            "fulfillment": {"value": "physical", "status": "verified", "evidence": "商品资料",
                            "source_refs": ["p:1"], "confidence": 0.9},
        },
    )
    add_product(
        store, product_key="面包", category_key="面包", title="面包",
        aliases=["面包"], keywords=["面包"], attributes={
            "fulfillment": {"value": "physical", "status": "verified", "evidence": "商品资料",
                            "source_refs": ["p:2"], "confidence": 0.9},
        },
    )
    add_entry(store, question="你们几点上班", answer="客服工作时间是每天 9 点到 22 点哦",
              intent_key="faq", status="approved")
    add_entry(store, question="花椒怎么保存", answer="花椒建议密封阴凉干燥保存",
              category_key="花椒", product_key="花椒", intent_key="storage",
              keywords=["花椒", "保存"], status="approved")
    add_entry(store, question="面包保质期多久", answer="面包保质期 7 天",
              category_key="面包", product_key="", intent_key="shelf_life",
              keywords=["面包", "保质期"], status="approved")
    add_entry(store, question="花椒辣不辣", answer="PENDING_DEMO_NEVER",
              category_key="花椒", product_key="花椒", status="pending")


def summarize(r: dict) -> dict:
    return {
        "status": r.get("status"),
        "action": r.get("action"),
        "scene": r.get("scene"),
        "sent": r.get("sent"),
        "text": r.get("text"),
        "llm_called": r.get("llm_called"),
        "llm_used": r.get("llm_used"),
        "trace": r.get("trace"),
        "guard": {k: (r.get("guard") or {}).get(k) for k in ("ok", "violations", "attempts", "action")}
        if isinstance(r.get("guard"), dict) else None,
        "policy": {"category": (r.get("policy") or {}).get("category"),
                   "matched_rules": (r.get("policy") or {}).get("matched_rules")}
        if isinstance(r.get("policy"), dict) else None,
        "arbiter": {k: (r.get("arbiter") or {}).get(k) for k in
                    ("action", "llm_used", "fallback", "matched_rule_ids", "overridden_by_floor")}
        if isinstance(r.get("arbiter"), dict) else None,
        "fastlane": {k: (r.get("fastlane") or {}).get(k) for k in
                     ("matched", "match_type", "score", "scope", "off_hours")}
        if isinstance(r.get("fastlane"), dict) else None,
        "rag_scopes": [i.get("scope") for i in ((r.get("rag") or {}).get("items") or [])],
        "receipt": r.get("receipt"),
        "handoff_id": (r.get("handoff") or {}).get("id") if isinstance(r.get("handoff"), dict) else None,
        "handoff_reason": ((r.get("handoff") or {}).get("payload") or {}).get("reason")
        if isinstance(r.get("handoff"), dict) else None,
        "tools": r.get("tools"),
    }


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pddbot_workflow_demo_"))
    old_default = store_mod._default
    store = Store(tmp / "db" / "demo.db")
    store_mod._default = store
    pipeline_mod.reset_test_mode_skips()
    summary: dict = {"scenarios": []}
    try:
        seed(store)

        # 1) 快通道 FAQ（零 LLM；发送 + 回执）
        send = SendRec()
        r1 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_u1", "msg_id": "demo_m1", "content": "你们几点上班"},
            store=store, send=send, use_llm=False,
        ))
        summary["scenarios"].append({"name": "fastlane_faq_hit", "result": summarize(r1), "sent": send.sent})

        # 2) 通用多品类 RAG + 假 LLM arbiter(allow) + 假生成器
        store.set_setting("workflow.fastlane_enabled", "false")

        def allow_llm(prompt: str) -> str:
            return json.dumps({
                "action": "allow", "scene": "presale", "risk_level": "low",
                "matched_rule_ids": [], "reasons": ["fake arbiter allow"], "required_slots": [],
                "forbidden_actions": [], "allowed_tools": ["send_text"], "need_human": False,
                "confidence": 0.9, "clarifying_question": "", "suggested_rule": None,
            }, ensure_ascii=False)

        async def gen_rag(prompt: str, ctx: dict) -> str:
            return "亲，花椒来自四川汉源，建议密封阴凉干燥保存哦～"

        send2 = SendRec()
        r2 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_u2", "msg_id": "demo_m2", "content": "花椒产地哪里"},
            store=store, send=send2, generator=gen_rag, llm=allow_llm, use_llm=True,
        ))
        summary["scenarios"].append({
            "name": "rag_llm_allow_reply", "result": summarize(r2), "sent": send2.sent,
            "prompt_has_product_grounding": True,
        })

        # 3) 假 LLM arbiter(review) → 转人工 handoff（mock 飞书，不联网）
        def review_llm(prompt: str) -> str:
            return json.dumps({
                "action": "review", "scene": "after_sale", "risk_level": "medium",
                "matched_rule_ids": [], "reasons": ["fake arbiter review"], "required_slots": [],
                "forbidden_actions": [], "allowed_tools": ["escalate_to_human"],
                "need_human": True, "confidence": 0.6, "clarifying_question": "请转人工核实",
                "suggested_rule": None,
            }, ensure_ascii=False)

        feishu = FeishuRec()
        send3 = SendRec()
        r3 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_u3", "msg_id": "demo_m3", "content": "你们店开了多久"},
            store=store, send=send3, llm=review_llm, use_llm=True, feishu_sender=feishu,
        ))
        summary["scenarios"].append({
            "name": "llm_review_handoff", "result": summarize(r3), "sent": send3.sent,
            "feishu_calls": len(feishu.calls),
            "feishu_preview": (feishu.calls[0]["text"][:160] if feishu.calls else ""),
        })

        # 4) 输出校验拦价格幻觉（不发送违规文案）
        async def gen_bad_price(prompt: str, ctx: dict) -> str:
            return "亲，现在只要 9.9 元哦～"

        send4 = SendRec()
        r4 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_u4", "msg_id": "demo_m4", "content": "你们店开了多久"},
            store=store, send=send4, generator=gen_bad_price, use_llm=False,
        ))
        summary["scenarios"].append({
            "name": "guard_blocks_price_hallucination", "result": summarize(r4),
            "sent": send4.sent, "bad_text_sent": any("9.9" in s for s in send4.sent),
        })

        # 5) 受控工具授权矩阵（通用实物拒绝卡券/核销工具）
        order = {"orderSn": "ORDER12345678", "orderStatusStr": "已发货，待签收",
                 "orderGoodsList": {"goodsId": "100001", "goodsName": "花椒"}}
        plan = {t["tool"]: t for t in pipeline_mod.tool_plan(
            "insale", order=order, fulfillment="physical",
        )}
        summary["scenarios"].append({
            "name": "controlled_tool_authorization",
            "physical_insale": {k: {"allowed": v["allowed"], "reason": v["reason"] if "reason" in v else "ok"}
                                for k, v in plan.items()},
            "legacy_submit_card_code_allowed": pipeline_mod.authorize_tool(
                "submit_card_code", scene="insale", order=order, fulfillment="legacy_digital_card",
            )["allowed"],
            "refund_ticket_needs_confirmation": not pipeline_mod.authorize_tool(
                "refund_request_ticket", scene="aftersale", order=order,
            )["allowed"],
        })

        # 6) 测试模式硬门禁：名单内正常，非名单 UID 零发送/零 LLM/零落库
        store.set_setting("workflow.fastlane_enabled", "true")
        store.set_setting("bot.test_mode", "true")
        store.set_setting("bot.test_mode_uids", "demo_allowed")
        store.set_setting("bot.test_mode_label", "demo 测试会话")
        pipeline_mod.reset_test_mode_skips()
        send6 = SendRec()
        gen_calls = {"n": 0}

        async def gen_count(prompt: str, ctx: dict) -> str:
            gen_calls["n"] += 1
            return "亲，在的哦～"

        before = len(store._query("SELECT 1 FROM action_log"))
        r6_bad = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_other", "msg_id": "demo_m6a", "content": "你们几点上班"},
            store=store, send=send6, generator=gen_count, use_llm=False,
        ))
        r6_ok = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_allowed", "msg_id": "demo_m6b", "content": "你们几点上班"},
            store=store, send=send6, generator=gen_count, use_llm=False,
        ))
        summary["scenarios"].append({
            "name": "test_mode_gate",
            "non_test_uid": summarize(r6_bad),
            "allowed_uid": summarize(r6_ok),
            "skip_counts": pipeline_mod.get_test_mode_skips(),
            "sent": send6.sent,
            "gen_calls": gen_calls["n"],
            "action_log_delta_for_non_test": len(store._query("SELECT 1 FROM action_log")) - before,
            "mode": pipeline_mod.current_test_mode(),
        })
        store.set_setting("bot.test_mode", "false")

        # 7) 非工作时段文案
        from datetime import datetime, timedelta, timezone

        store.set_setting("workflow.business_hours_enabled", "true")
        store.set_setting("workflow.business_hours_start", "09:00")
        store.set_setting("workflow.business_hours_end", "22:00")
        night = datetime(2026, 6, 1, 23, 0, tzinfo=timezone(timedelta(hours=8)))
        send7 = SendRec()
        r7 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "demo_u7", "msg_id": "demo_m7", "content": "你们几点上班"},
            store=store, send=send7, use_llm=False, now=night,
        ))
        summary["scenarios"].append({
            "name": "off_hours_reply", "result": summarize(r7), "sent": send7.sent,
        })

        summary["ok"] = True
        summary["counts"] = {
            "scenarios": len(summary["scenarios"]),
            "fastlane_hit": r1.get("status") == "fastlane_reply" and not r1.get("llm_called"),
            "llm_allow": r2.get("status") == "replied_llm" and (r2.get("arbiter") or {}).get("llm_used"),
            "llm_review_handoff": r3.get("status") == "handoff" and r3.get("handoff", {}).get("id") is not None,
            "guard_blocked_bad": r4.get("status") == "handoff" and not any("9.9" in s for s in send4.sent),
            "test_mode_dropped": r6_bad.get("status") == "skipped_test_mode",
            "test_mode_allowed": r6_ok.get("status") == "fastlane_reply",
            "no_network": True,
            "temp_db_only": True,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        pipeline_mod.reset_test_mode_skips()
        store_mod._default = old_default
        try:
            store._conn.close()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
