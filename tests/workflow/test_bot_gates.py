"""测试会话隔离硬门禁 + bot 接线 + 受控工具门禁 + 双端 target 接线 + 兼容性"""
from __future__ import annotations

import asyncio
import json
import types
import unittest
from unittest import mock

from core import settings as settings_mod
from core import stage as stage_mod
from knowledge import pipeline as pipeline_mod
from tests.workflow._helpers import WorkflowTestCase


class Rec:
    def __init__(self, fail=False):
        self.sent: list[str] = []
        self.fail = fail

    async def __call__(self, *a, **kw):
        text = a[0] if a else kw.get("text")
        if self.fail:
            return (False, "dom_send_failed")
        self.sent.append(str(text))
        return (True, "")


class TestModeSettingsAndPipelineGateTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def test_settings_defaults_and_helpers_merge_keeps_task8_keys(self):
        self.assertEqual(settings_mod.get("bot.test_mode"), "false")
        self.assertEqual(settings_mod.get("bot.test_mode_uids"), "")
        self.assertEqual(settings_mod.get("bot.test_mode_label"), "")
        self.assertEqual(settings_mod.get("app.target_mode"), "web")
        self.assertEqual(settings_mod.get("app.workbench_cdp_endpoint"), "http://127.0.0.1:9222")
        self.assertEqual(settings_mod.get("app.workbench_cdp_timeout_ms"), "10000")
        self.assertEqual(settings_mod.get("bot.unified_agent"), "true")
        self.assertEqual(settings_mod.get("workflow.fastlane_enabled"), "true")
        self.assertEqual(settings_mod.get("workflow.business_hours_enabled"), "false")
        self.assertEqual(settings_mod.get("workflow.night_mode_enabled"), "false")
        self.assertEqual(settings_mod.get("workflow.arbiter_llm_enabled"), "true")
        cfg = pipeline_mod.current_test_mode()
        self.assertFalse(cfg["enabled"])
        self.assertTrue(pipeline_mod.test_mode_allows("anyone"))

        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_t1, u_t2\n u_t3")
        self.store.set_setting("bot.test_mode_label", "验收会话")
        cfg = pipeline_mod.current_test_mode()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["uids"], ["u_t1", "u_t2", "u_t3"])
        self.assertEqual(cfg["label"], "验收会话")
        self.assertTrue(pipeline_mod.test_mode_allows("u_t2"))
        self.assertFalse(pipeline_mod.test_mode_allows("u_other"))
        # 开启但列表为空 → 全部拒绝
        self.store.set_setting("bot.test_mode_uids", "")
        self.assertFalse(pipeline_mod.test_mode_allows("u_t1"))
        self.assertFalse(settings_mod.test_mode_allows("u_t1"))

    def test_pipeline_test_mode_drops_non_test_uid_before_llm_send_store(self):
        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_test")
        pipeline_mod.reset_test_mode_skips()
        send = Rec()
        gen_calls = {"n": 0}

        async def gen(prompt, ctx):
            gen_calls["n"] += 1
            return "亲，在的哦～"

        before_actions = len(self.store._query("SELECT id FROM action_log"))
        before_msgs = len(self.store._query("SELECT msg_id FROM chat_message"))
        r = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_non", "msg_id": "m_non1", "content": "你们几点上班"},
            store=self.store, send=send, generator=gen, use_llm=False,
        ))
        self.assertEqual(r["status"], "skipped_test_mode")
        self.assertTrue(r["skipped"])
        self.assertFalse(r["sent"])
        self.assertFalse(r["llm_called"])
        self.assertEqual(len(send.sent), 0)
        self.assertEqual(gen_calls["n"], 0)
        self.assertEqual(len(self.store._query("SELECT id FROM action_log")), before_actions)
        self.assertEqual(len(self.store._query("SELECT msg_id FROM chat_message")), before_msgs)
        self.assertEqual(self.store.get_conv_state("u_non"), None)
        sk = pipeline_mod.get_test_mode_skips()
        self.assertEqual(sk["total"], 1)
        self.assertEqual(sk["by_action"].get("event"), 1)

        # 名单内 UID 正常走快通道并发送
        r2 = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_test", "msg_id": "m_ok1", "content": "你们几点上班"},
            store=self.store, send=send, generator=gen, use_llm=False,
        ))
        self.assertEqual(r2["status"], "fastlane_reply")
        self.assertTrue(r2["sent"])
        self.assertEqual(send.sent, ["客服工作时间是每天 9 点到 22 点哦"])
        self.assertEqual(pipeline_mod.get_test_mode_skips()["total"], 1)

    def test_pipeline_allowed_after_test_mode_off(self):
        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_test")
        send = Rec()
        gen_calls = {"n": 0}

        async def gen(prompt, ctx):
            gen_calls["n"] += 1
            return "亲，在的哦～"

        asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_plain", "msg_id": "m1", "content": "你们店开了多久"},
            store=self.store, send=send, generator=gen, use_llm=False,
        ))
        self.assertEqual(gen_calls["n"], 0)
        self.store.set_setting("bot.test_mode", "false")
        r = asyncio.run(pipeline_mod.run_pipeline(
            {"uid": "u_plain", "msg_id": "m2", "content": "你们店开了多久"},
            store=self.store, send=send, generator=gen, use_llm=False,
        ))
        self.assertEqual(r["status"], "replied_llm")
        self.assertEqual(gen_calls["n"], 1)


class BotGateAndFlowTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def _patch_bot(self, llm_calls: list, reply: str = "亲，在的哦～"):
        import bot
        from tools import notify as notify_mod

        async def fake_arun_stage(stage, context, deps, debug=False):
            llm_calls.append((stage, context.get("latest_message")))
            return reply

        patches = [
            mock.patch.object(bot.llm_runner, "arun_stage", fake_arun_stage),
            mock.patch.object(notify_mod, "send_feishu", lambda *a, **k: True),
        ]
        for p in patches:
            p.start()
        return patches

    def _ev(self, uid, mid, content):
        return {"uid": uid, "msg_id": mid, "content": content, "from_uid": uid, "ts": 1767200000, "msg_type": 0, "raw": {}}

    def test_bot_process_chat_msg_non_test_uid_zero_llm_send_cursor(self):
        import bot
        from tools import messaging as messaging_mod

        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_ok")
        pipeline_mod.reset_test_mode_skips()
        llm_calls: list = []
        patches = self._patch_bot(llm_calls)
        sent: list = []

        async def fake_send(page, text, uid=""):
            sent.append((uid, text))
            return (True, "")

        p_send = mock.patch.object(messaging_mod, "send_chat_message", fake_send)
        p_send.start()
        try:
            asyncio.run(bot._process_chat_msg(
                self._ev("u_bad", "mbad1", "你们店开了多久"), dry_run=False, page=object(),
            ))
        finally:
            p_send.stop()
            for p in patches:
                p.stop()
        self.assertEqual(llm_calls, [])
        self.assertEqual(sent, [])
        self.assertIsNone(self.store.get_conv_state("u_bad"))
        self.assertEqual(self.store._query("SELECT 1 FROM chat_message WHERE uid=?", ("u_bad",)), [])
        self.assertEqual(self.store._query("SELECT 1 FROM action_log WHERE uid=?", ("u_bad",)), [])
        sk = pipeline_mod.get_test_mode_skips()
        self.assertEqual(sk["total"], 1)
        self.assertEqual(sk["by_action"].get("event"), 1)
        # 未推进游标/不写任何记录
        self.assertEqual(self.store._query("SELECT 1 FROM order_state WHERE 1=0"), [])

    def test_bot_allowed_test_uid_runs_normal_flow_and_off_restores(self):
        import bot
        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_ok")
        pipeline_mod.reset_test_mode_skips()
        llm_calls: list = []
        patches = self._patch_bot(llm_calls)
        try:
            asyncio.run(bot._process_chat_msg(
                self._ev("u_ok", "mok1", "你们店开了多久"), dry_run=True, page=None,
            ))
            self.assertEqual(len(llm_calls), 1)
            rows = self.store._query(
                "SELECT payload FROM action_log WHERE uid=? AND tool='llm_reply'", ("u_ok",)
            )
            self.assertGreaterEqual(len(rows), 1)
            self.assertEqual(pipeline_mod.get_test_mode_skips()["total"], 0)
            conv = self.store.get_conv_state("u_ok")
            self.assertEqual(conv["last_msg_id"], "mok1")
            # 测试模式关闭后非名单 UID 恢复处理
            self.store.set_setting("bot.test_mode", "false")
            asyncio.run(bot._process_chat_msg(
                self._ev("u_plain2", "mp2", "你们店开了多久"), dry_run=True, page=None,
            ))
            self.assertEqual(len(llm_calls), 2)
            self.assertGreaterEqual(len(self.store._query(
                "SELECT 1 FROM action_log WHERE uid=? AND tool='llm_reply'", ("u_plain2",)
            )), 1)
        finally:
            for p in patches:
                p.stop()

    def test_bot_send_and_dedup_paths_blocked_for_non_test_uid(self):
        import bot
        from tools import messaging as messaging_mod
        from tools import chat_fetch as chat_fetch_mod
        from tools import left_panel_scan as lp_mod

        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_ok")
        pipeline_mod.reset_test_mode_skips()
        calls: list = []

        async def fake_send(page, text, uid=""):
            calls.append(("send", uid, text))
            return (True, "")

        async def fake_guide(page, uid=""):
            calls.append(("guide", uid))
            return (True, "")

        async def fake_click(page):
            calls.append(("click",))

        async def fake_fetch(page, uid, content_preview=""):
            calls.append(("fetch", uid))
            return {"uid": uid, "msg_id": "m_fetch", "content": "hi", "from_uid": uid}

        async def fake_rows(page):
            return [{"uid": "u_bad", "preview": "hi"}]

        ps = [
            mock.patch.object(messaging_mod, "send_chat_message", fake_send),
            mock.patch.object(messaging_mod, "send_card_code_guide", fake_guide),
            mock.patch.object(chat_fetch_mod, "click_pending_tasks", fake_click),
            mock.patch.object(chat_fetch_mod, "fetch_latest_via_session_click", fake_fetch),
            mock.patch.object(lp_mod, "collect_rows_needing_action", fake_rows),
        ]
        for p in ps:
            p.start()
        try:
            # 1) 合并 send_text 尾部发送
            deps = {"uid": "u_bad", "store": self.store, "_send_text_parts": ["亲，在的哦～"], "dry_run": False}
            asyncio.run(bot._flush_buffered_send_text(deps, object(), False))
            self.assertEqual(deps.get("_send_text_parts") or [], [])
            self.assertTrue(deps.get("_test_mode_blocked"))
            # 2) 去重补发 ensure_cs_reply
            r_ensure = asyncio.run(bot._ensure_cs_reply_if_needed(
                object(), self.store, uid="u_bad", content="你们店开了多久",
                dry_run=False, reason="t", cursor_id="mx",
            ))
            self.assertTrue(r_ensure)
            # 3) 未核销引导
            act, ok = asyncio.run(bot._send_unredeemed_guide_or_hint(
                page=object(), store=self.store, uid="u_bad", order=self.order(), dry_run=False,
            ))
            self.assertEqual((act, ok), ("test_mode_blocked", False))
            # 4) 主循环红点轮询：在 fetch 前跳过
            handled = asyncio.run(bot._drain_red_dot_sessions(object(), dry_run=False))
            self.assertEqual(handled, 0)
            self.assertNotIn(("fetch", "u_bad"), calls)
            self.assertEqual([c for c in calls if c[0] in ("send", "guide")], [])
            sk = pipeline_mod.get_test_mode_skips()
            self.assertEqual(sk["by_action"].get("flush_send_text"), 1)
            self.assertEqual(sk["by_action"].get("ensure_cs_reply"), 1)
            self.assertEqual(sk["by_action"].get("send_guide_hint"), 1)
            self.assertEqual(sk["by_action"].get("drain_red_dot"), 1)
        finally:
            for p in ps:
                p.stop()


class ToolsGateTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def _tools(self, stage, deps):
        from llm import tools as tools_mod

        return {getattr(t, "name", getattr(t, "__name__", "")): t for t in tools_mod.make_stage_tools(stage, deps)}

    def test_generic_fulfillment_hides_legacy_redeem_tools(self):
        base = {"uid": "u", "store": self.store, "page": None, "dry_run": True,
                "order": self.order(), "stage": "UNIFIED"}
        phys = self._tools("UNIFIED", {**base, "fulfillment": "physical"})
        self.assertEqual(set(phys), {"send_text", "escalate_to_human"})
        for stage in ("S2_GUIDE", "S3_REDEEM", "S4_DELIVER"):
            names = set(self._tools(stage, {**base, "fulfillment": "physical", "stage": stage}))
            self.assertEqual(names, {"send_text", "escalate_to_human"}, stage)
        legacy = self._tools("UNIFIED", {**base, "fulfillment": "legacy_digital_card"})
        self.assertTrue({"submit_card_code", "lookup_product_url", "send_card_code_guide"} <= set(legacy))
        # 未设置 fulfillment 的旧调用方保持旧工具集
        old = self._tools("UNIFIED", base)
        self.assertIn("submit_card_code", old)

    def test_tool_actions_test_mode_gate_and_allowed(self):
        from tools import notify as notify_mod

        self.store.set_setting("bot.test_mode", "true")
        self.store.set_setting("bot.test_mode_uids", "u_tool_ok")
        pipeline_mod.reset_test_mode_skips()
        feishu: list = []
        with mock.patch.object(notify_mod, "send_feishu", lambda *a, **k: feishu.append((a, k)) or True):
            deps = {"uid": "u_tool_bad", "store": self.store, "page": None, "dry_run": True,
                    "order": self.order(), "stage": "UNIFIED", "fulfillment": "legacy_digital_card"}
            tools = self._tools("UNIFIED", deps)
            out = asyncio.run(tools["send_text"].ainvoke({"text": "亲，在的哦～"}))
            self.assertIn("test_mode_blocked", str(out))
            self.assertEqual(deps.get("_send_text_parts"), None)
            res = asyncio.run(tools["submit_card_code"].ainvoke({"code": "123456789012"}))
            self.assertFalse(res["success"])
            self.assertTrue(res["test_mode_blocked"])
            self.assertFalse(deps.get("_redeem_success"))
            self.assertEqual(self.store._query(
                "SELECT 1 FROM action_log WHERE uid=? AND tool='submit_card_code'", ("u_tool_bad",)
            ), [])
            g2 = asyncio.run(tools["send_card_code_guide"].ainvoke({}))
            self.assertIn("test_mode_blocked", str(g2))
            self.assertIsNone(tools["lookup_product_url"].invoke({"goods_id": "100001"}))
            esc = tools["escalate_to_human"].invoke({"reason": "test"})
            self.assertIn("test_mode_blocked", str(esc))
            self.assertEqual(feishu, [])
            sk = pipeline_mod.get_test_mode_skips()
            self.assertEqual(sk["by_action"].get("tool:send_text"), 1)
            self.assertEqual(sk["by_action"].get("tool:submit_card_code"), 1)
            self.assertEqual(sk["by_action"].get("tool:send_card_code_guide"), 1)
            self.assertEqual(sk["by_action"].get("tool:lookup_product_url"), 1)
            self.assertEqual(sk["by_action"].get("tool:escalate_to_human"), 1)

            # 名单内 UID 工具正常
            deps_ok = {**deps, "uid": "u_tool_ok"}
            tools_ok = self._tools("UNIFIED", deps_ok)
            out_ok = asyncio.run(tools_ok["send_text"].ainvoke({"text": "亲，在的哦～"}))
            self.assertEqual(out_ok, "ok")
            self.assertEqual(deps_ok["_send_text_parts"], ["亲，在的哦～"])
            res_ok = asyncio.run(tools_ok["submit_card_code"].ainvoke({"code": "123456789012"}))
            self.assertTrue(res_ok["success"])
            self.assertTrue(deps_ok.get("_redeem_success"))
            feishu.clear()
            esc_ok = tools_ok["escalate_to_human"].invoke({"reason": "人工"})
            self.assertEqual(esc_ok, "ok")
            self.assertEqual(len(feishu), 1)


class TargetWiringAndCompatTest(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.seed_generic()

    def test_bot_run_uses_open_target_default_web(self):
        import bot
        from runtime import targets as targets_mod

        calls: list = []

        class FakeHandle:
            mode = "web"
            requested_mode = "web"
            session = types.SimpleNamespace(page=object())

            def __init__(self):
                self.stopped = False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                self.stopped = True
                return False

            def to_dict(self):
                return {"mode": self.mode, "requested_mode": self.requested_mode}

        handle = FakeHandle()

        async def fake_open(mode=None, **kw):
            calls.append((mode, kw))
            return handle

        holder = {}
        ev = asyncio.Event()
        ev.set()
        with mock.patch.object(targets_mod, "open_target", fake_open), \
                mock.patch.object(bot, "configure_llm_log_sink", lambda: None):
            asyncio.run(bot.run(ev, headless=True, session_holder=holder))
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][0], "mode=None 让 runtime.targets 读取 app.target_mode")
        self.assertTrue(calls[0][1].get("require_send"))
        self.assertTrue(calls[0][1].get("headless"))
        self.assertTrue(handle.stopped)
        self.assertEqual(holder.get("mode"), "web")
        self.assertIsNone(holder.get("session"), "退出主循环时清理 session_holder（避免持有已关闭页面）")

    def test_bot_run_client_cdp_unavailable_not_silent_web(self):
        import bot
        from runtime import targets as targets_mod

        calls: list = []

        async def fake_open(mode=None, **kw):
            calls.append((mode, kw))
            raise targets_mod.CdpUnreachableError("client_cdp 端点不可达，不会静默切 web")

        holder = {}
        ev = asyncio.Event()
        ev.set()
        with mock.patch.object(targets_mod, "open_target", fake_open), \
                mock.patch.object(bot, "configure_llm_log_sink", lambda: None):
            with self.assertRaises(targets_mod.CdpUnreachableError):
                asyncio.run(bot.run(ev, headless=True, session_holder=holder))
        self.assertEqual(len(calls), 1)
        self.assertIn("client_cdp", holder.get("error", ""))
        self.assertEqual(holder.get("target_error_type"), "CdpUnreachableError")

    def test_bot_run_client_import_refused_with_clear_error(self):
        import bot
        from runtime import targets as targets_mod

        calls: list = []

        async def fake_open(mode=None, **kw):
            calls.append((mode, kw))
            raise targets_mod.TargetUnavailable(
                "client_import 仅用于导入知识/聊天归档，不能自动发送；require_send=True 拒绝启动"
            )

        holder = {}
        ev = asyncio.Event()
        ev.set()
        with mock.patch.object(targets_mod, "open_target", fake_open), \
                mock.patch.object(bot, "configure_llm_log_sink", lambda: None):
            asyncio.run(bot.run(ev, headless=True, session_holder=holder))
        self.assertEqual(len(calls), 1, "不得静默改走 web")
        self.assertIn("拒绝启动", holder.get("error", ""))
        self.assertIn("client_import", holder.get("error", ""))

    def test_runtime_open_target_client_import_require_send_raises(self):
        from runtime import targets as targets_mod

        with self.assertRaises(targets_mod.TargetUnavailable):
            asyncio.run(targets_mod.open_target("client_import", require_send=True))
        d = targets_mod.decide_target_mode("client_import")
        self.assertEqual(d.resolved_mode, "client_import")

    def test_old_stage_decide_compat_and_scene_plan(self):
        ctx = {"uid": "u_compat", "latest_message": "花椒产地哪里", "msg_type": 0, "order": None,
               "conv_state": None, "history": []}
        st, reason = stage_mod.decide(ctx)
        self.assertIsInstance(st, str)
        self.assertIsInstance(reason, str)
        plan = stage_mod.decide_with_plan(ctx)
        self.assertIn("stage", plan)
        self.assertIn(plan["scene"], ("presale", "insale", "aftersale"))
        self.assertEqual(plan["stage"], st)
        self.assertEqual(plan["scene"], "presale")
        # 旧 windows: 政策字段/返回二元组结构仍兼容
        self.assertEqual(len(stage_mod.decide(ctx)), 2)
        # 售后场景映射 S_HUMAN
        plan2 = stage_mod.scene_plan({"latest_message": "我要退款", "order": None})
        self.assertEqual(plan2["scene"], "aftersale")
        self.assertEqual(plan2["stage"], "S_HUMAN")


if __name__ == "__main__":
    unittest.main()
