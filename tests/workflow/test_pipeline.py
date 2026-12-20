"""workflow v2 主链路离线测试（统一事件/快通道/营业时间/场景路由/RAG/边界/低置信/转人工）"""
from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone

from knowledge import fastlane as fastlane_mod
from knowledge import handoff as handoff_mod
from knowledge import output_guard as guard_mod
from knowledge import pipeline as pipeline_mod
from knowledge import scenes as scenes_mod
from tests.workflow._helpers import ORDER_SN, WorkflowTestCase, fake_generator


class Recorder:
    def __init__(self, fail: bool = False):
        self.sent: list[str] = []
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    async def __call__(self, text, **kw):
        self.calls.append((text, kw))
        if self.fail:
            return {"ok": False, "sent": False, "message_id": "", "error": "dom_send_failed"}
        self.sent.append(text)
        return {"ok": True, "sent": True, "message_id": f"out-{len(self.calls)}"}


class EventAndFastlaneTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def _run(self, ev, **kw):
        kw.setdefault("store", self.store)
        return asyncio.run(pipeline_mod.run_pipeline(ev, **kw))

    def test_normalize_event_variants(self):
        a = pipeline_mod.normalize_event({"uid": "u1", "msg_id": "m1", "content": "你好", "ts": 100, "source": "web"})
        b = pipeline_mod.normalize_event({"user_id": "u1", "message_id": "m1", "text": "你好", "timestamp": 100, "target_mode": "client_cdp"})
        c = pipeline_mod.normalize_event({"uid": "u2", "content": "hi", "ts": 5, "event_source": "client_import"})
        self.assertEqual(a["msg_id"], "m1")
        self.assertEqual(b["msg_id"], "m1")
        self.assertEqual(a["uid"], b["uid"])
        self.assertEqual(b["event_source"], "client_cdp")
        self.assertEqual(c["event_source"], "client_import")
        self.assertTrue(c["synthetic_id"])
        self.assertTrue(c["msg_id"].startswith("wf_"))
        d = pipeline_mod.normalize_event({"uid": "u2", "content": "hi", "ts": 5})
        self.assertEqual(c["msg_id"], d["msg_id"])  # 合成 id 稳定
        echo = pipeline_mod.normalize_event({"uid": "u1", "msg_id": "m2", "content": "亲", "from_uid": "seller", "role": "mall_cs"})
        self.assertEqual(echo["role"], "mall_cs")

    def test_event_idempotent_duplicate_no_second_send_or_llm(self):
        send = Recorder()
        prompts: list[str] = []

        async def gen(prompt, ctx):
            prompts.append(prompt)
            return "亲，在的哦～" if len(prompts) == 1 else "亲，还在的哦～"

        ev = {"uid": "u_dup", "msg_id": "m_dup_1", "content": "你们店开了多久", "ts": 100}
        r1 = self._run(ev, send=send, generator=gen, use_llm=False)
        self.assertEqual(r1["status"], "replied_llm")
        self.assertTrue(r1["sent"])
        self.assertEqual(len(send.calls), 1)
        self.assertEqual(len(prompts), 1)
        r2 = self._run(ev, send=send, generator=gen, use_llm=False)
        self.assertEqual(r2["status"], "duplicate")
        self.assertFalse(r2["sent"])
        self.assertEqual(len(send.calls), 1)
        self.assertEqual(len(prompts), 1)
        # 同 uid 新 msg_id 正常处理
        ev2 = {"uid": "u_dup", "msg_id": "m_dup_2", "content": "你们店开了多久", "ts": 101}
        r3 = self._run(ev2, send=send, generator=gen, use_llm=False)
        self.assertEqual(r3["status"], "replied_llm")
        self.assertEqual(len(send.calls), 2)
        rows = self.store._query(
            "SELECT tool, payload, success FROM action_log WHERE uid=? AND tool='receipt' ORDER BY id", ("u_dup",)
        )
        self.assertEqual(len(rows), 2)
        rec = json.loads(rows[0]["payload"])
        self.assertTrue(rec["ok"] and rec["sent"])
        self.assertEqual(rec["attempts"], 1)
        # 回执 + llm_reply 兼容写入
        llm_rows = self.store._query(
            "SELECT payload FROM action_log WHERE uid=? AND tool='llm_reply'", ("u_dup",)
        )
        self.assertEqual(len(llm_rows), 2)

    def test_same_uid_serialized_different_uids_concurrent(self):
        state = {"active": {}, "max_same": 0, "max_total": 0}
        lock = asyncio.Lock()

        async def gen(prompt, ctx):
            uid = ctx["context"].get("uid") if isinstance(ctx.get("context"), dict) else ""
            uid = ctx.get("uid") or (ctx.get("context") or {}).get("uid") or ""
            # ctx["context"] is the pipeline context; event uid isn't forwarded there, use prompt/ctx scene? fallback
            # 用当前协程 id 无法知道 uid，所以通过闭包里的事件自己指定（见下方分派）
            await asyncio.sleep(0.08)
            return "亲，在的哦～"

        # 同 uid：两个不同消息串行
        active_same = {"n": 0, "max": 0}
        same_counter = {"n": 0}

        async def gen_same(prompt, ctx):
            active_same["n"] += 1
            active_same["max"] = max(active_same["max"], active_same["n"])
            await asyncio.sleep(0.08)
            active_same["n"] -= 1
            same_counter["n"] += 1
            return "亲，在的哦～" if same_counter["n"] == 1 else "亲，还在的哦～"

        async def two_same():
            send = Recorder()
            e1 = {"uid": "u_same", "msg_id": "ms1", "content": "你们店开了多久", "ts": 1}
            e2 = {"uid": "u_same", "msg_id": "ms2", "content": "你们店开了多久", "ts": 2}
            await asyncio.gather(
                pipeline_mod.run_pipeline(e1, store=self.store, send=send, generator=gen_same, use_llm=False),
                pipeline_mod.run_pipeline(e2, store=self.store, send=send, generator=gen_same, use_llm=False),
            )
            return send

        send = asyncio.run(two_same())
        self.assertEqual(active_same["max"], 1, "同 uid 不得并发")
        self.assertEqual(len(send.calls), 2)

        # 不同 uid：允许并发（tracker 记录每个 uid 并发，若真并发则同刻活跃>=2）
        active_uids: dict[str, int] = {}
        peak = {"total": 0, "distinct": 0}

        def make_gen(uid: str):
            async def _g(prompt, ctx):
                active_uids[uid] = active_uids.get(uid, 0) + 1
                peak["total"] = max(peak["total"], sum(active_uids.values()))
                await asyncio.sleep(0.12)
                active_uids[uid] -= 1
                return "亲，在的哦～"
            return _g

        async def two_diff():
            s1, s2 = Recorder(), Recorder()
            e1 = {"uid": "u_A", "msg_id": "ma1", "content": "你们店开了多久", "ts": 1}
            e2 = {"uid": "u_B", "msg_id": "mb1", "content": "你们店开了多久", "ts": 2}
            await asyncio.gather(
                pipeline_mod.run_pipeline(e1, store=self.store, send=s1, generator=make_gen("u_A"), use_llm=False),
                pipeline_mod.run_pipeline(e2, store=self.store, send=s2, generator=make_gen("u_B"), use_llm=False),
            )
            return s1, s2

        s1, s2 = asyncio.run(two_diff())
        self.assertGreaterEqual(peak["total"], 2, "不同 uid 应可并发，不被全局锁阻塞")
        self.assertEqual(len(s1.calls), 1)
        self.assertEqual(len(s2.calls), 1)

    def test_fastlane_faq_exact_and_send_receipt_no_llm(self):
        send = Recorder()
        gen = fake_generator("不应被调用")
        r = self._run(
            {"uid": "u_fl", "msg_id": "mfl1", "content": "你们几点上班"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "fastlane_reply")
        self.assertEqual(r["text"], "客服工作时间是每天 9 点到 22 点哦")
        self.assertFalse(r["llm_called"])
        self.assertEqual(len(gen.calls), 0)
        self.assertEqual(send.sent, ["客服工作时间是每天 9 点到 22 点哦"])
        self.assertTrue(r["receipt"]["ok"] and r["receipt"]["sent"])
        self.assertEqual(r["receipt"]["via"], "fastlane")
        tools = [x[0] for x in self.store._query(
            "SELECT tool FROM action_log WHERE uid=? ORDER BY id", ("u_fl",)
        )]
        self.assertIn("fastlane", tools)
        self.assertIn("fastlane_reply", tools)
        self.assertIn("fastlane", tools)
        self.assertIn("receipt", tools)
        # 现有 conv_state 游标推进
        conv = self.store.get_conv_state("u_fl")
        self.assertEqual(conv["last_msg_id"], "mfl1")

    def test_fastlane_product_entry_and_scope_isolation(self):
        send = Recorder()
        r = self._run({"uid": "u_p", "msg_id": "mp1", "content": "花椒怎么保存"}, send=send, use_llm=False)
        self.assertEqual(r["status"], "fastlane_reply")
        self.assertEqual(r["text"], "花椒建议密封阴凉干燥保存")
        fl = fastlane_mod.match_fastlane(
            "面包怎么保存", store=self.store, category_key="面包", product_key="面包",
            settings_get=None,
        )
        self.assertFalse(fl["matched"], "不得把花椒语料套给面包")
        fl2 = fastlane_mod.match_fastlane(
            "花椒辣不辣", store=self.store, category_key="花椒", product_key="花椒",
        )
        self.assertFalse(fl2["matched"], "pending 语料不得走快通道")
        fl3 = fastlane_mod.match_fastlane("你们老板是谁", store=self.store)
        self.assertFalse(fl3["matched"], "rejected 语料不得走快通道")
        fl4 = fastlane_mod.match_fastlane(
            "面包保质期多久", store=self.store, category_key="面包", product_key="面包",
        )
        self.assertTrue(fl4["matched"])
        self.assertEqual(fl4["text"], "面包保质期 7 天")

    def test_business_hours_and_night_mode_defaults_and_enabled(self):
        tz = timezone(timedelta(hours=8))
        night = datetime(2026, 6, 1, 23, 0, tzinfo=tz)
        noon = datetime(2026, 6, 1, 12, 0, tzinfo=tz)
        dft = fastlane_mod.check_business_hours(now=night)
        self.assertTrue(dft["available"])
        self.assertFalse(dft["business_hours_enabled"])
        self.assertFalse(dft["night_mode_enabled"])

        self.setting("workflow.business_hours_enabled", "true")
        self.setting("workflow.business_hours_start", "09:00")
        self.setting("workflow.business_hours_end", "22:00")
        off = fastlane_mod.check_business_hours(now=night)
        self.assertFalse(off["available"])
        self.assertEqual(off["mode"], "business_hours")
        self.assertEqual(off["action"], "reply")
        self.assertEqual(off["local_time"], "23:00")
        on = fastlane_mod.check_business_hours(now=noon)
        self.assertTrue(on["available"])

        # 非工作时段命中快通道 → 返回配置文案（不是 FAQ 答案）
        send = Recorder()
        r = self._run(
            {"uid": "u_hr", "msg_id": "mhr1", "content": "你们几点上班"},
            send=send, use_llm=False, now=night,
        )
        self.assertEqual(r["status"], "fastlane_reply")
        self.assertEqual(r["text"], "亲，现在是非工作时间，人工客服会在工作时间尽快回复您～")
        self.assertTrue(r["fastlane"]["off_hours"])

        # 非工作时段仅转人工
        self.setting("workflow.off_hours_action", "handoff")
        send2 = Recorder()
        r2 = self._run(
            {"uid": "u_hr2", "msg_id": "mhr2", "content": "你们几点上班"},
            send=send2, use_llm=False, now=night,
        )
        self.assertEqual(r2["status"], "handoff")
        self.assertIsNotNone(r2["handoff"]["id"])
        self.assertIn("非工作时间", r2["text"])
        self.assertEqual(len(handoff_mod.list_handoffs(self.store, uid="u_hr2")), 1)

        # 夜间模式（默认关闭；开启后 23:00 生效，中午不生效）
        self.setting("workflow.off_hours_action", "reply")
        self.setting("workflow.business_hours_enabled", "false")
        self.setting("workflow.night_mode_enabled", "true")
        self.setting("workflow.night_start", "22:00")
        self.setting("workflow.night_end", "08:00")
        nm = fastlane_mod.check_business_hours(now=night)
        self.assertFalse(nm["available"])
        self.assertEqual(nm["mode"], "night_mode")
        self.assertTrue(fastlane_mod.check_business_hours(now=noon)["available"])

    def test_fastlane_boundary_first_never_auto_answers(self):
        send = Recorder()
        fl = fastlane_mod.match_fastlane("我要退款", store=self.store)
        self.assertFalse(fl["matched"])
        self.assertTrue(fl["blocked_by_policy"])
        gen = fake_generator("亲，这就给您办理退款～")
        r = self._run(
            {"uid": "u_ref", "msg_id": "mref1", "content": "我要退款"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertEqual(len(gen.calls), 0, "边界消息不得进入 LLM 生成")
        self.assertIsNone(r["fastlane"], "命中边界时不应走快通道")
        self.assertEqual(len(send.sent), 1)
        self.assertIn("人工", send.sent[0])
        self.assertNotIn("办理退款", "".join(send.sent))
        self.assertNotIn("马上", "".join(send.sent))
        self.assertIsNotNone(r["handoff"]["id"])

    def test_dangerous_approved_answer_blocked_by_guard(self):
        # 即便有人误把“保证/100% 有效”答案审核通过，快通道与 RAG 兜底都不会把它发给客户
        from tests.knowledge._helpers import add_entry

        add_entry(
            self.store, question="危险词测试", answer="亲，我保证100%有效哦",
            keywords=["危险词"], status="approved",
        )
        fl = fastlane_mod.match_fastlane("危险词测试", store=self.store)
        self.assertFalse(fl["matched"])
        self.assertTrue(fl["blocked_by_policy"])
        send = Recorder()
        r = self._run(
            {"uid": "u_danger", "msg_id": "md1", "content": "危险词测试"},
            send=send, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertNotIn("100%", "".join(send.sent))
        self.assertNotIn("保证", "".join(send.sent))
        self.assertTrue(any(e.get("stage") == "output_guard" and not e.get("ok") for e in r["events"]))
        self.assertFalse(r["guard"]["ok"])


class RoutingRagTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def _run(self, ev, **kw):
        kw.setdefault("store", self.store)
        return asyncio.run(pipeline_mod.run_pipeline(ev, **kw))

    def test_scene_route_matrix(self):
        order = self.order()
        p1 = scenes_mod.route_scene("花椒产地哪里", order=None, detection={"identified": True, "product_key": "花椒", "category_key": "花椒"})
        self.assertEqual(p1["scene"], "presale")
        self.assertEqual(p1["stage"], "S1_CONSULT")
        p2 = scenes_mod.route_scene("我买完了", order=order, redeemed=False)
        self.assertEqual(p2["scene"], "insale")
        self.assertTrue(p2["order_present"])
        p3 = scenes_mod.route_scene("我要退款", order=None)
        self.assertEqual(p3["scene"], "aftersale")
        self.assertEqual(p3["stage"], "S_HUMAN")
        p4 = scenes_mod.route_scene("你好", order=self.order(afterSalesInfo={"status": 1}))
        self.assertEqual(p4["scene"], "aftersale")
        p5 = scenes_mod.route_scene("花椒怎么保存", order=order, redeemed=True)
        self.assertEqual(p5["scene"], "insale")
        self.assertEqual(scenes_mod.stage_for_scene("insale", order=order, redeemed=True, text="花椒怎么保存"), "S4_DELIVER")
        p6 = scenes_mod.route_scene("怎么核销", order=order, redeemed=False, intent_key="redeem_guide")
        self.assertEqual(p6["scene"], "insale")
        self.assertEqual(scenes_mod.stage_for_scene("insale", order=order, redeemed=False, text="怎么核销", intent_key="redeem_guide"), "S3_REDEEM")

    def test_generic_presale_rag_isolation_and_prompt_grounding(self):
        self.setting("workflow.fastlane_enabled", "false")
        gen = fake_generator("亲，花椒来自四川汉源，建议密封阴凉干燥保存哦～")
        send = Recorder()
        r = self._run(
            {"uid": "u_rag1", "msg_id": "mr1", "content": "花椒产地哪里"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertEqual(r["scene"], "presale")
        self.assertEqual(r["action"], "allow")
        self.assertTrue(r["rag"]["items"])
        scopes = {i["scope"] for i in r["rag"]["items"]}
        self.assertTrue(scopes <= {"product", "category", "global"})
        cats = {i["category_key"] for i in r["rag"]["items"]}
        self.assertNotIn("面包", cats, "A 商品问题不得召回 B 类语料")
        prompt = gen.calls[0]
        self.assertIn("四川汉源", prompt)  # 已审核商品知识注入
        self.assertNotIn("面包保质期 7 天", prompt)
        self.assertNotIn("PENDING_NEVER", prompt)
        self.assertNotIn("REJECTED_NEVER", prompt)
        self.assertEqual(send.sent, ["亲，花椒来自四川汉源，建议密封阴凉干燥保存哦～"])
        self.assertEqual(r["receipt"]["via"], "llm")

    def test_generic_order_insale_scene_no_card_code_flow(self):
        self.setting("workflow.fastlane_enabled", "false")
        send = Recorder()
        gen = fake_generator("亲，收到啦，这边帮您看看订单状态哦～")
        r = self._run(
            {"uid": "u_ins", "msg_id": "mi1", "content": "我买完了"},
            send=send, generator=gen, use_llm=False, context={"order": self.order(), "redeemed": False},
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertEqual(r["scene"], "insale")
        self.assertEqual(r["scene_info"]["stage"], "S2_GUIDE")
        # 普通实物/服务：不受 legacy 卡券/核销工具
        plan = {t["tool"]: t for t in r["tool_plan"]}
        self.assertTrue(plan["query_order"]["allowed"])
        self.assertTrue(plan["product_card"]["allowed"])
        self.assertFalse(plan["submit_card_code"]["allowed"])
        self.assertEqual(plan["submit_card_code"]["reason"], "fulfillment_not_supported")
        self.assertFalse(plan["lookup_product_url"]["allowed"])
        prompt = gen.calls[0]
        self.assertNotIn("卡券码", prompt)
        self.assertNotIn("未核销", prompt)
        self.assertNotIn("百度网盘", prompt)
        self.assertNotIn("卡密", send.sent[0])

    def test_legacy_fulfillment_allows_redeem_tools(self):
        from tests.knowledge._helpers import add_entry, add_product

        add_product(
            self.store, product_key="课程A", category_key="课程", title="课程A",
            aliases=["课程A"], keywords=["课程A"],
            attributes={
                "fulfillment": {"value": "legacy_digital_card", "status": "verified",
                                "evidence": "旧店铺配置", "source_refs": ["p:9"], "confidence": 0.9},
            },
        )
        add_entry(self.store, question="怎么核销卡密", answer="把卡密发到本窗口即可核销",
                  category_key="课程", product_key="课程A", intent_key="redeem_guide",
                  keywords=["课程A", "核销", "卡密"], status="approved")
        self.setting("workflow.fastlane_enabled", "false")
        send = Recorder()
        gen = fake_generator("亲，请把卡密发到本窗口，我帮您核销哦～")
        r = self._run(
            {"uid": "u_leg", "msg_id": "ml1", "content": "课程A怎么核销卡密"},
            send=send, generator=gen, use_llm=False,
            context={"order": self.order(orderSn="ORDERLEGACY01"), "redeemed": False},
        )
        self.assertEqual(r["status"], "replied_llm")
        self.assertEqual(r["scene"], "insale")
        plan = {t["tool"]: t for t in r["tool_plan"]}
        self.assertTrue(plan["submit_card_code"]["allowed"])
        self.assertTrue(plan["lookup_product_url"]["allowed"])
        self.assertTrue(plan["send_card_code_guide"]["allowed"])

    def test_unknown_or_ambiguous_not_misanswered(self):
        self.setting("workflow.fastlane_enabled", "false")
        gen = fake_generator("亲，这边帮您再看看哦～")
        send = Recorder()
        r = self._run(
            {"uid": "u_amb", "msg_id": "mamb1", "content": "花椒和面包哪个好"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertIn(r["status"], ("clarify", "handoff"))
        self.assertEqual(len(gen.calls), 0, "歧义/低置信不得乱答")
        self.assertTrue(all(i["scope"] == "global" for i in r["rag"]["items"]))
        self.assertNotIn("花椒", {i["category_key"] for i in r["rag"]["items"]})

    def test_aftersale_scene_hands_off_even_without_policy_specific(self):
        self.setting("workflow.fastlane_enabled", "false")
        gen = fake_generator("亲，这个我帮您看看哦～")
        send = Recorder()
        r = self._run(
            {"uid": "u_after", "msg_id": "maft1", "content": "电器保修多久"},
            send=send, generator=gen, use_llm=False,
        )
        # 无电器品类规则时 arbiter fallback allow，但场景路由 aftersale → 转人工
        self.assertEqual(r["status"], "handoff")
        self.assertTrue(r["scene"] == "aftersale" or "售后" in str(r.get("reason")))
        self.assertEqual(len(gen.calls), 0)


class LowConfidenceAndHandoffTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def _run(self, ev, **kw):
        kw.setdefault("store", self.store)
        return asyncio.run(pipeline_mod.run_pipeline(ev, **kw))

    def test_low_confidence_clarify_then_two_unresolved_handoff(self):
        self.setting("workflow.low_confidence_threshold", "1.1")
        self.setting("workflow.unresolved_threshold", "2")
        send = Recorder()
        gen = fake_generator("不应答")
        r1 = self._run(
            {"uid": "u_low", "msg_id": "mlow1", "content": "花椒麻度怎么样"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r1["status"], "clarify")
        self.assertEqual(r1["text"], guard_mod.SAFE_CLARIFY_TEXT)
        self.assertEqual(len(gen.calls), 0)
        st = handoff_mod.get_workflow_state(self.store, "u_low")
        self.assertEqual(st["unresolved_count"], 1)
        r2 = self._run(
            {"uid": "u_low", "msg_id": "mlow2", "content": "花椒麻度怎么样"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r2["status"], "handoff")
        self.assertIn("连续 2 轮未解决", r2["handoff"]["payload"]["reason"])
        self.assertEqual(len(gen.calls), 0)
        st2 = handoff_mod.get_workflow_state(self.store, "u_low")
        self.assertEqual(st2["unresolved_count"], 0)
        self.assertEqual(len(handoff_mod.list_handoffs(self.store, uid="u_low")), 1)
        self.assertEqual(len(send.calls), 2)

    def test_low_confidence_immediate_handoff_option(self):
        self.setting("workflow.low_confidence_threshold", "1.1")
        self.setting("workflow.low_confidence_action", "handoff")
        send = Recorder()
        r = self._run(
            {"uid": "u_low2", "msg_id": "mlow3", "content": "花椒麻度怎么样"},
            send=send, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertIsNotNone(r["handoff"]["id"])

    def test_refund_handoff_summary_slots_masked_and_feishu_payload(self):
        feishu_calls: list[dict] = []

        def fake_feishu(**kw):
            feishu_calls.append(kw)
            return True

        send = Recorder()
        content = "我要退款！我的手机号 13800138000，卡密 123456789012，地址 北京市朝阳区某某路1号"
        r = self._run(
            {"uid": "u_hand", "msg_id": "mh1", "content": content},
            send=send, use_llm=False, feishu_sender=fake_feishu,
            context={"order": self.order(), "redeemed": False},
        )
        self.assertEqual(r["status"], "handoff")
        self.assertEqual(r["action"], "escalate")
        self.assertTrue(r["needs_human"])
        hid = r["handoff"]["id"]
        self.assertTrue(hid)
        rows = handoff_mod.list_handoffs(self.store, uid="u_hand")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["scene"], "aftersale")
        self.assertEqual(row["status"], "open")
        slots = row["slots"]
        self.assertEqual(slots["uid"], "u_hand")
        self.assertTrue(slots["order_sn_masked"].endswith("5678"))
        self.assertTrue(slots["order_sn_masked"].startswith("*"))
        self.assertEqual(len(slots["order_sn_masked"]), len(ORDER_SN))
        self.assertEqual(slots["card_status"], "未核销")
        self.assertIn("refund_return_exchange", str(r["policy"]["matched_rules"]) + str(r["arbiter"]["matched_rule_ids"]))
        blob = json.dumps(row, ensure_ascii=False)
        for secret in ("13800138000", "123456789012", "北京市朝阳区", ORDER_SN):
            self.assertNotIn(secret, blob, secret)
        self.assertIn("[手机号已隐藏]", blob)
        # 飞书 payload（mock 注入，不联网）
        self.assertEqual(len(feishu_calls), 1)
        ftext = feishu_calls[0]["text"]
        self.assertIn("【转人工工单】", ftext)
        self.assertIn("****5678", ftext)
        self.assertIn("退款", ftext)
        for secret in ("13800138000", "123456789012", "北京市朝阳区", ORDER_SN):
            self.assertNotIn(secret, ftext, secret)
        self.assertTrue(r["handoff"]["feishu_sent"])
        # action_log: handoff + escalate + receipt
        tools = [x[0] for x in self.store._query(
            "SELECT tool FROM action_log WHERE uid=? ORDER BY id", ("u_hand",)
        )]
        self.assertIn("handoff", tools)
        self.assertIn("escalate", tools)
        self.assertIn("receipt", tools)
        # 客户安抚句已发送，且不含承诺退款到账/赔付
        self.assertTrue(send.sent)
        self.assertNotIn("到账", "".join(send.sent))
        self.assertNotIn("赔偿", "".join(send.sent))
        # S_HUMAN/转人工通知
        self.assertEqual(r["arbiter"]["action"], "escalate")
        self.assertEqual(r["arbiter"]["fallback"], True)

    def test_complaint_handoff_emotion_urgency_high(self):
        send = Recorder()
        r = self._run(
            {"uid": "u_comp", "msg_id": "mc1", "content": "我要投诉你们！打12315，太气了"},
            send=send, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        row = handoff_mod.list_handoffs(self.store, uid="u_comp")[0]
        self.assertEqual(row["slots"]["emotion"], "high")
        self.assertEqual(row["slots"]["urgency"], "high")
        self.assertIn("complaint_regulator", json.dumps(row["payload"], ensure_ascii=False))

    def test_ai_identity_honest_handoff(self):
        send = Recorder()
        gen = fake_generator("我是真人客服哦")
        r = self._run(
            {"uid": "u_ai", "msg_id": "mai1", "content": "你是机器人吗"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertEqual(len(gen.calls), 0)
        self.assertIn("自动客服助手", r["text"])
        self.assertIn("不是真人", r["text"])

    def test_send_failure_triggers_handoff_and_receipt_false(self):
        send = Recorder(fail=True)
        gen = fake_generator("亲，在的哦～")
        r = self._run(
            {"uid": "u_fail", "msg_id": "mf1", "content": "你们店开了多久"},
            send=send, generator=gen, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        rows = self.store._query(
            "SELECT payload, success FROM action_log WHERE uid=? AND tool='receipt' ORDER BY id", ("u_fail",)
        )
        self.assertGreaterEqual(len(rows), 1)
        rec = json.loads(rows[0]["payload"])
        self.assertFalse(rec["ok"])
        self.assertFalse(rec["sent"])
        self.assertIn("dom_send_failed", rec["error"])
        self.assertIn("发送失败", r["handoff"]["payload"]["reason"])
        self.assertEqual(len(handoff_mod.list_handoffs(self.store, uid="u_fail")), 1)

    def test_generator_failure_triggers_handoff(self):
        async def boom(prompt, ctx):
            raise RuntimeError("llm down")

        send = Recorder()
        r = self._run(
            {"uid": "u_genfail", "msg_id": "mg1", "content": "你们店开了多久"},
            send=send, generator=boom, use_llm=False,
        )
        self.assertEqual(r["status"], "handoff")
        self.assertIn("模型生成失败", r["handoff"]["payload"]["reason"])
        self.assertEqual(len(handoff_mod.list_handoffs(self.store, uid="u_genfail")), 1)


if __name__ == "__main__":
    unittest.main()
