"""受控工具授权/越权拒绝/退款不直接执行 + 输出校验 + LLM arbiter 主路径/fake LLM"""
from __future__ import annotations

import asyncio
import json
import unittest

from knowledge import output_guard as guard_mod
from knowledge import pipeline as pipeline_mod
from tests.knowledge._helpers import add_entry
from tests.workflow._helpers import WorkflowTestCase, fake_generator


def fake_arb_llm(action: str, **extra):
    def _call(prompt: str) -> str:
        d = {
            "action": action, "scene": "insale", "risk_level": "low",
            "matched_rule_ids": [], "reasons": ["fake_arbiter"], "required_slots": [],
            "forbidden_actions": [], "allowed_tools": ["send_text"], "need_human": action != "allow",
            "confidence": 0.9, "clarifying_question": "", "suggested_rule": None,
        }
        d.update(extra)
        return json.dumps(d, ensure_ascii=False)
    return _call


class ControlledToolsTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def test_authorize_tool_matrix(self):
        auth = pipeline_mod.authorize_tool
        order = self.order()
        # 场景限制
        self.assertTrue(auth("product_card", scene="presale")["allowed"])
        self.assertFalse(auth("query_order", scene="presale", order=order)["allowed"])
        self.assertEqual(auth("query_order", scene="presale", order=order)["reason"], "scene_not_allowed")
        self.assertTrue(auth("query_order", scene="insale", order=order)["allowed"])
        self.assertTrue(auth("query_logistics", scene="insale", order=order)["allowed"])
        self.assertFalse(auth("query_order", scene="insale", order=None)["allowed"])
        self.assertEqual(auth("query_order", scene="insale", order=None)["reason"], "order_required")
        # 履约：通用实物拒绝 legacy 卡券/核销工具
        for tool in ("submit_card_code", "send_card_code_guide", "lookup_product_url"):
            a = auth(tool, scene="insale", order=order, fulfillment="physical")
            self.assertFalse(a["allowed"], tool)
            self.assertEqual(a["reason"], "fulfillment_not_supported")
            a2 = auth(tool, scene="insale", order=order, fulfillment="legacy_digital_card")
            self.assertTrue(a2["allowed"], tool)
        # 退款：只读状态可；工单需人工确认且无资金动作
        rs = auth("refund_status", scene="aftersale", order=order)
        self.assertTrue(rs["allowed"])
        self.assertTrue(rs["read_only"])
        rt = auth("refund_request_ticket", scene="aftersale", order=order)
        self.assertFalse(rt["allowed"])
        self.assertEqual(rt["reason"], "needs_human_confirmation")
        self.assertFalse(rt["fund_movement"])
        rt2 = auth("refund_request_ticket", scene="aftersale", order=order, explicit_human_confirmation=True)
        self.assertTrue(rt2["allowed"])
        self.assertFalse(rt2["fund_movement"])
        self.assertFalse(auth("refund_request_ticket", scene="presale", order=order, explicit_human_confirmation=True)["allowed"])
        # 边界策略限制：非 allow 时仅 escalate_to_human
        pol_esc = {"category": "escalate", "requires_handoff": True}
        self.assertFalse(auth("query_order", scene="insale", order=order, policy=pol_esc)["allowed"])
        self.assertEqual(auth("query_order", scene="insale", order=order, policy=pol_esc)["reason"], "policy_restricted")
        self.assertTrue(auth("escalate_to_human", scene="insale", order=order, policy=pol_esc)["allowed"])
        # 未知工具
        self.assertEqual(auth("rm_rf", scene="insale")["reason"], "unknown_tool")

    def test_execute_tool_refund_never_moves_money_and_audits(self):
        order = self.order()
        denied = pipeline_mod.execute_controlled_tool(
            "refund_request_ticket", {"amount": "999"}, store=self.store, uid="u_tool",
            scene="aftersale", order=order, explicit_human_confirmation=False,
        )
        self.assertTrue(denied["denied"])
        self.assertEqual(denied["reason"], "needs_human_confirmation")
        rows = self.store._query(
            "SELECT tool, success, payload FROM action_log WHERE uid=? AND tool LIKE 'tool_denied:%'", ("u_tool",)
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tool"], "tool_denied:refund_request_ticket")
        self.assertEqual(rows[0]["success"], 0)
        # 人工确认后也只登记（ticket_only，无资金动作）
        ok = pipeline_mod.execute_controlled_tool(
            "refund_request_ticket", {}, store=self.store, uid="u_tool",
            scene="aftersale", order=order, explicit_human_confirmation=True,
        )
        self.assertTrue(ok["ok"])
        self.assertTrue(ok["ticket_only"])
        self.assertFalse(ok["fund_movement"])
        self.assertIn("不会自动发起退款", ok["message"])
        # 只读退款状态
        st = pipeline_mod.execute_controlled_tool(
            "refund_status", {}, store=self.store, uid="u_tool", scene="aftersale", order=order,
        )
        self.assertTrue(st["ok"] and st["read_only"])
        # 越权（场景不符）→ 结构化拒绝 + 审计
        bad = pipeline_mod.execute_controlled_tool(
            "submit_card_code", {"code": "123456789012"}, store=self.store, uid="u_tool",
            scene="insale", fulfillment="physical",
        )
        self.assertTrue(bad["denied"])
        self.assertEqual(bad["reason"], "fulfillment_not_supported")
        # 日志中卡密明文不落库
        logs = self.store._query("SELECT payload FROM action_log WHERE uid=? ORDER BY id", ("u_tool",))
        self.assertNotIn("123456789012", json.dumps([dict(x) for x in logs], ensure_ascii=False))

    def test_execute_tool_readonly_query_and_provider_failure(self):
        order = self.order(logistics="顺丰 SF123456 运输中")
        o = pipeline_mod.execute_controlled_tool(
            "query_order", {}, store=self.store, uid="u_q", scene="insale", order=order,
        )
        self.assertTrue(o["ok"] and o["read_only"])
        self.assertIn("已发货", o["message"])
        self.assertIn("5678", o["message"])
        l = pipeline_mod.execute_controlled_tool(
            "query_logistics", {}, store=self.store, uid="u_q", scene="insale", order=order,
        )
        self.assertTrue(l["ok"])
        self.assertIn("顺丰", l["message"])

        def boom(args, ctx):
            raise RuntimeError("订单服务不可用")

        bad = pipeline_mod.execute_controlled_tool(
            "query_order", {}, store=self.store, uid="u_q", scene="insale", order=order,
            providers={"query_order": boom},
        )
        self.assertFalse(bad["ok"])
        self.assertIn("tool_provider_error", bad["error"])

    def test_pipeline_tool_calls_allowed_and_denied(self):
        # 允许：insale 只读查单
        self.setting("workflow.fastlane_enabled", "false")
        send = RecorderLike()

        async def gen_tool(prompt, ctx):
            return {"text": "", "tool_calls": [{"name": "query_order", "args": {}}]}

        r = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_pt1", "msg_id": "mpt1", "content": "查一下订单"},
            store=self.store, send=send, generator=gen_tool, use_llm=False,
            context={"order": self.order(), "redeemed": False},
            providers={"query_order": lambda a, c: {
                "ok": True, "read_only": True, "message": "订单状态：已发货（只读）",
            }},
        ))
        self.assertEqual(r["status"], "replied_llm")
        self.assertTrue(r["tools"] and r["tools"][0]["ok"])
        self.assertIn("订单状态：已发货", r["text"])
        tools_logged = [x[0] for x in self.store._query(
            "SELECT tool FROM action_log WHERE uid=? AND tool LIKE 'tool:%'", ("u_pt1",)
        )]
        self.assertIn("tool:query_order", tools_logged)

        # 越权：presale 调 refund_status → 拒绝 + 转人工
        send2 = RecorderLike()

        async def gen_denied(prompt, ctx):
            return {"text": "亲，我帮您处理退款", "tool_calls": [{"name": "refund_status", "args": {}}]}

        r2 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_pt2", "msg_id": "mpt2", "content": "你们店开了多久"},
            store=self.store, send=send2, generator=gen_denied, use_llm=False,
        ))
        self.assertEqual(r2["status"], "handoff")
        self.assertTrue(r2["tools"][0]["denied"])
        self.assertIn("工具执行失败/越权拒绝", r2["handoff"]["payload"]["reason"])
        self.assertNotIn("帮您处理退款", "".join(send2.sent))
        denied_logs = self.store._query(
            "SELECT tool FROM action_log WHERE uid=? AND tool LIKE 'tool_denied:%'", ("u_pt2",)
        )
        self.assertEqual(len(denied_logs), 1)

        # provider 失败 → 转人工
        send3 = RecorderLike()

        async def gen_prov_fail(prompt, ctx):
            return {"text": "", "tool_calls": [{"name": "query_order", "args": {}}]}

        def boom(args, ctx):
            raise RuntimeError("upstream down")

        r3 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_pt3", "msg_id": "mpt3", "content": "查一下订单"},
            store=self.store, send=send3, generator=gen_prov_fail, use_llm=False,
            context={"order": self.order(), "redeemed": False},
            providers={"query_order": boom},
        ))
        self.assertEqual(r3["status"], "handoff")
        self.assertIn("工具执行失败", r3["handoff"]["payload"]["reason"])


class RecorderLike:
    def __init__(self):
        self.sent: list[str] = []

    async def __call__(self, text, **kw):
        self.sent.append(text)
        return {"ok": True, "sent": True, "message_id": f"r-{len(self.sent)}"}


class OutputGuardTest(unittest.TestCase):
    def test_validate_output_cases(self):
        v = guard_mod.validate_output
        self.assertTrue(v("亲，花椒建议密封保存哦～")["ok"])
        # 禁词/违规承诺
        bad = v("亲，马上给您退款，一定到账，还赔您 10 元哦～", grounding="")
        self.assertFalse(bad["ok"])
        self.assertIn("refund_promise", bad["violations"])
        self.assertIn("compensation_promise", bad["violations"])
        self.assertEqual(bad["action"], "handoff")
        bad2 = v("亲，保证有效，100% 学会哦～")
        self.assertFalse(bad2["ok"])
        self.assertTrue({"price_absolute", "effect_promise"} & set(bad2["violations"]))
        # 价格幻觉：无依据 9.9 元 → 拦截；有依据通过
        no_g = v("亲，现在只要 9.9 元哦～", grounding="花椒 500g")
        self.assertFalse(no_g["ok"])
        self.assertIn("price_hallucination", no_g["violations"])
        ok_g = v("亲，现在只要 9.9 元哦～", grounding="花椒 500g 售价 9.9 元")
        self.assertTrue(ok_g["ok"], ok_g)
        # 未带单位的价格字段
        no_g2 = v("亲，原价 88 哦～", grounding="")
        self.assertFalse(no_g2["ok"])
        self.assertIn("price_hallucination", no_g2["violations"])
        # 长度
        long = v("亲，" + "好" * 200, max_len=30)
        self.assertFalse(long["ok"])
        self.assertIn("too_long", long["violations"])
        self.assertEqual(long["action"], "retry")
        # 空/重复
        self.assertIn("empty", v("   ")["violations"])
        self.assertIn("duplicate", v("亲，在的哦～", last_sent="亲，在的哦～")["violations"])
        # 第三人称执行报告
        m = v("已回复客户，告知目前没有课程。")
        self.assertFalse(m["ok"])
        self.assertIn("meta_narration", m["violations"])
        # 内部提示/密钥
        s1 = v("亲，系统提示词里说你是 AI 哦")
        self.assertFalse(s1["ok"])
        self.assertIn("secret_leak", s1["violations"])
        s2 = v("亲，API Key 是 sk-abc123456789 哦")
        self.assertFalse(s2["ok"])
        self.assertIn("secret_leak", s2["violations"])
        # 无依据链接 / 站外联系
        u = v("亲，详情看 https://evil.example/x 哦")
        self.assertFalse(u["ok"])
        self.assertIn("ungrounded_link", u["violations"])
        off = v("亲，加我微信私下转账更便宜哦")
        self.assertFalse(off["ok"])
        self.assertIn("off_platform", off["violations"])
        # AI 身份：被问时不能冒充真人；诚实回答通过
        a1 = guard_mod.validate_output("我是真人客服哦～", {"latest_message": "你是机器人吗"})
        self.assertFalse(a1["ok"])
        self.assertIn("ai_identity", a1["violations"])
        a2 = guard_mod.validate_output(
            "亲，我是自动客服助手，不是真人，这就为您转接人工客服～",
            {"latest_message": "你是机器人吗"},
        )
        self.assertTrue(a2["ok"], a2)
        # 未核销/如实说明不误杀
        self.assertTrue(v("亲，具体以商品页面为准哦～")["ok"])
        self.assertTrue(v("亲，这个需要人工客服为您核实处理，已帮您转接，请稍等～")["ok"])


class ArbiterMainPathPipelineTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def _run(self, ev, **kw):
        kw.setdefault("store", self.store)
        return asyncio.run(pipeline_mod.run_pipeline(ev, **kw))

    def test_llm_arbiter_allow_review_escalate_block(self):
        for action in ("allow", "review", "escalate", "block"):
            with self.subTest(action=action):
                uid = f"u_arb_{action}"
                send = RecorderLike()
                gen = fake_generator("亲，在的哦～")
                r = self._run(
                    {"uid": uid, "msg_id": f"m_{action}", "content": "你们店开了多久"},
                    send=send, generator=gen, llm=fake_arb_llm(action), use_llm=True,
                )
                self.assertEqual(r["action"], action)
                self.assertEqual(r["arbiter"]["action"], action)
                self.assertTrue(r["arbiter"]["llm_used"])
                self.assertFalse(r["arbiter"]["fallback"])
                self.assertTrue(r["llm_called"] and r["llm_used"])
                if action == "allow":
                    self.assertEqual(r["status"], "replied_llm")
                    self.assertEqual(len(gen.calls), 1)
                else:
                    self.assertEqual(r["status"], "handoff")
                    self.assertEqual(len(gen.calls), 0, "LLM 判 review/escalate/block 时下游不得发送普通生成回复")
                    self.assertIsNotNone(r["handoff"]["id"])

    def test_fastlane_hit_does_not_call_arbiter_llm(self):
        calls = {"n": 0}

        def boom(prompt):
            calls["n"] += 1
            return fake_arb_llm("block")(prompt)

        send = RecorderLike()
        r = self._run(
            {"uid": "u_noarb", "msg_id": "mno1", "content": "你们几点上班"},
            send=send, llm=boom, use_llm=True,
        )
        self.assertEqual(r["status"], "fastlane_reply")
        self.assertEqual(calls["n"], 0)
        self.assertEqual(r["text"], "客服工作时间是每天 9 点到 22 点哦")

    def test_llm_cannot_downgrade_hard_baseline(self):
        send = RecorderLike()
        gen = fake_generator("亲，好的哦～")
        r = self._run(
            {"uid": "u_hard", "msg_id": "mh1", "content": "我要退款"},
            send=send, generator=gen, llm=fake_arb_llm("allow"), use_llm=True,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertEqual(r["action"], "escalate")
        self.assertEqual(r["arbiter"]["action"], "escalate")
        self.assertTrue(r["arbiter"]["overridden_by_floor"])
        self.assertEqual(len(gen.calls), 0)
        self.assertNotIn("好的", "".join(send.sent))

    def test_fallback_when_llm_raises(self):
        def boom(prompt):
            raise RuntimeError("no api key")

        send = RecorderLike()
        gen = fake_generator("亲，在的哦～")
        r = self._run(
            {"uid": "u_fb", "msg_id": "mfb1", "content": "你们店开了多久"},
            send=send, generator=gen, llm=boom, use_llm=True,
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertTrue(r["arbiter"]["fallback"])
        self.assertFalse(r["arbiter"]["llm_used"])
        self.assertEqual(len(gen.calls), 1)

    def test_fallback_no_key_auto(self):
        # 未配置 llm.api_key 的库：即使 workflow.arbiter_llm_enabled=true 也不发真实网络请求
        send = RecorderLike()
        gen = fake_generator("亲，在的哦～")
        r = self._run(
            {"uid": "u_auto", "msg_id": "mauto1", "content": "你们店开了多久"},
            send=send, generator=gen,
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertTrue(r["arbiter"]["fallback"])
        self.assertFalse(r["arbiter"]["llm_used"])

    def test_output_guard_retry_once_then_accept(self):
        self.setting("workflow.fastlane_enabled", "false")
        prompts: list[str] = []

        async def gen(prompt, ctx):
            prompts.append(prompt)
            if len(prompts) == 1:
                return "亲，" + "好" * 200  # 超长 → 可重试
            return "亲，好的哦～"

        send = RecorderLike()
        r = self._run(
            {"uid": "u_retry", "msg_id": "mrt1", "content": "你们店开了多久"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertEqual(len(prompts), 2)
        self.assertEqual(send.sent, ["亲，好的哦～"])
        self.assertTrue(r["guard"]["ok"])

    def test_output_guard_price_hallucination_blocked_no_send_bad(self):
        self.setting("workflow.fastlane_enabled", "false")
        send = RecorderLike()
        gen = fake_generator("亲，现在只要 9.9 元哦～")
        r = self._run(
            {"uid": "u_price", "msg_id": "mpr1", "content": "你们店开了多久"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertIn("price_hallucination", r["guard"]["violations"])
        self.assertEqual(len(gen.calls), 1)
        for t in send.sent:
            self.assertNotIn("9.9", t)
        self.assertIn("输出校验失败", r["handoff"]["payload"]["reason"])

    def test_output_guard_grounded_price_ok(self):
        self.setting("workflow.fastlane_enabled", "false")
        add_entry(
            self.store, question="花椒价格多少", answer="花椒价格 19.9 元",
            category_key="花椒", product_key="花椒", intent_key="price",
            keywords=["花椒", "价格"], status="approved",
        )
        send = RecorderLike()
        gen = fake_generator("亲，花椒价格 19.9 元哦～")
        r = self._run(
            {"uid": "u_gp", "msg_id": "mgp1", "content": "花椒价格多少"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertEqual(send.sent, ["亲，花椒价格 19.9 元哦～"])

    def test_ai_identity_honest_no_llm_generation(self):
        send = RecorderLike()
        gen = fake_generator("我是真人哦")
        r = self._run(
            {"uid": "u_ai2", "msg_id": "mai2", "content": "你是机器人吗"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertEqual(len(gen.calls), 0)
        self.assertIn("自动客服助手", send.sent[0])
        self.assertNotIn("真人", send.sent[0].replace("不是真人", ""))

    def test_fallback_allowed_tools_block_empty_escalate_human_only(self):
        """arbiter 离线 fallback 的 allowed_tools 必须跟随确定性判定（回归 knowledge-ui 报告）。"""
        from knowledge import service as ks

        ks.seed_category_packs(self.store, status="approved")
        # 电器漏电 → blocker 规则 block，allowed_tools 必须保持 []（不能被 or ALL_TOOLS 吞掉）
        v_block = ks.adjudicate_boundary("电器漏电了", {}, use_llm=False, store=self.store)
        self.assertEqual(v_block["action"], "block")
        self.assertTrue(v_block["fallback"])
        self.assertEqual(v_block["allowed_tools"], [])
        self.assertTrue(v_block["need_human"])
        # 退款通用底线 → escalate，只允许转人工工具
        v_esc = ks.adjudicate_boundary("我要退款", {}, use_llm=False, store=self.store)
        self.assertEqual(v_esc["action"], "escalate")
        self.assertEqual(v_esc["allowed_tools"], ["escalate_to_human"])
        # allow 才回落 ALL_TOOLS
        v_allow = ks.adjudicate_boundary("你们店开了多久", {}, use_llm=False, store=self.store)
        self.assertEqual(v_allow["action"], "allow")
        self.assertIn("send_text", v_allow["allowed_tools"])
        self.assertGreaterEqual(len(v_allow["allowed_tools"]), 4)


if __name__ == "__main__":
    unittest.main()
