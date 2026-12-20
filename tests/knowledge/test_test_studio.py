"""测试样本 / 真实-测试标签 / 加载开关 / 模拟会话 / 商品不串边界。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from core.store import Store
from knowledge import service as ks
from knowledge import sample_data
from tests.knowledge._helpers import KnowledgeTestCase


class TestSampleAndSimulator(KnowledgeTestCase):
    def setUp(self) -> None:
        super().setUp()
        r = ks.install_sample_data(self.store, write_chats=False)
        self.assertTrue(r["ok"], r)
        self.prods = ks.list_products(self.store, origin="test")["items"]
        self.entries = ks.list_corpus(self.store, origin="test")["items"]

    def _pid(self) -> int:
        return next(p["id"] for p in self.prods if p["product_key"] == "TEST-HJ-HANYUAN-250")

    def _entry_id(self, intent_key: str) -> int:
        return next(e["id"] for e in self.entries if e["product_key"] == "TEST-HJ-HANYUAN-250" and e["intent_key"] == intent_key)

    def test_sample_install_idempotent_and_tagged_test(self):
        self.assertEqual(len(self.prods), 4)
        self.assertEqual(len(self.entries), 17)
        self.assertTrue(all(p["data_origin"] == "test" and p["loaded"] for p in self.prods))
        self.assertTrue(all(e["data_origin"] == "test" and e["loaded"] and e["status"] == "approved" for e in self.entries))
        self.assertTrue(all(str(p.get("source") or "").startswith(sample_data.SAMPLE_SOURCE) for p in self.prods))
        r2 = ks.install_sample_data(self.store, write_chats=False)
        self.assertEqual(r2["products_created"], 0)
        self.assertEqual(r2["entries_created"], 0)
        self.assertEqual(r2["products_updated"], 4)
        self.assertEqual(r2["entries_updated"], 17)
        self.assertEqual(len(ks.list_sample_chats()), 4)

    def test_realistic_pdd_snapshot_but_fixed_test_tag(self):
        a = self.prods[0]
        # 模拟平台商品信息：真实-looking 的标题/价格/库存/销量/店铺/商品ID，但标签仍是 test
        self.assertNotIn("（测试）", a["title"])
        attr = a["attributes"]
        for key in ("platform_goods_id", "shop_name", "price", "stock", "sold", "sku_specs"):
            self.assertTrue(str(attr.get(key, {}).get("value") or ""), (key, a))
        self.assertEqual(attr["platform_goods_id"]["status"], "reference")
        self.assertEqual(a["data_origin"], "test")
        self.assertEqual(a["source"], "builtin:test_sample")
        self.assertFalse(ks.product_can_be_real(a))

        # 示例/模拟商品和问答都不允许改成真实标签
        r = ks.set_product_origin(self.store, a["id"], "real")
        self.assertFalse(r["ok"])
        self.assertIn("只有登录账号", r["error"])
        self.assertEqual(ks.list_products(self.store, origin="test")["items"][0]["data_origin"], "test")
        e = self.entries[0]
        re = ks.set_corpus_origin(self.store, e["id"], "real")
        self.assertFalse(re["ok"])
        self.assertIn("固定为测试", re["error"])

        # 只有登录账号/平台同步来源（platform_account:...）的商品才允许标为真实
        pid, _ = self.store.insert_product_profile({
            "product_key": "880120250099", "category_key": "花椒",
            "title": "账号同步测试商品", "status": "approved", "source": "platform_account:shop_001",
            "data_origin": "test", "loaded": True,
        })
        ok = ks.set_product_origin(self.store, pid, "real")
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["item"]["data_origin"], "real")
        self.assertTrue(ks.product_can_be_real(ok["item"]))

    def test_real_and_test_origins_are_isolated(self):
        # 测试来源能检索测试样本
        ctx_test = ks.build_corpus_context(
            "汉源红花椒怎么保存", store=self.store, origin="test", loaded_only=True,
            bound_product_key="TEST-HJ-HANYUAN-250",
        )
        self.assertTrue(ctx_test["items"])
        self.assertIn("阴凉干燥处", ctx_test["context"])
        # 真实来源不能看到测试样本，也不回退到别的商品
        ctx_real = ks.build_corpus_context(
            "汉源红花椒怎么保存", store=self.store, origin="real", loaded_only=True,
            bound_product_key="TEST-HJ-HANYUAN-250",
        )
        self.assertEqual(ctx_real["items"], [])
        self.assertEqual(ctx_real["context"], "")
        self.assertEqual(ctx_real["detection"]["source"], "bound_product_unavailable")
        # 真实来源按文本识别时也不能识别出测试商品
        det = ks.classify("汉源红花椒怎么保存", store=self.store, origin="real")["detection"]
        self.assertEqual(str(det.get("product_key") or ""), "")
        self.assertNotIn("TEST-HJ-HANYUAN-250", [c.get("product_key") for c in det.get("candidates") or []])

    def test_loaded_toggle_gates_product_and_qa(self):
        pid = self._pid()
        self.assertTrue(ks.set_product_loaded(self.store, pid, False)["ok"])
        out = ks.simulate_message(
            "汉源红花椒怎么保存", store=self.store, origin="test",
            product_key="TEST-HJ-HANYUAN-250",
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out["action"], "blocked")
        self.assertIn("未在当前来源", out["reply"])
        ks.set_product_loaded(self.store, pid, True)

        eid = self._entry_id("storage")
        self.assertTrue(ks.set_corpus_loaded(self.store, eid, False)["ok"])
        out2 = ks.simulate_message(
            "汉源红花椒怎么保存", store=self.store, origin="test",
            product_key="TEST-HJ-HANYUAN-250",
        )
        self.assertIn(out2["action"], ("handoff", "clarify"))
        self.assertNotIn(out2["source"], ("fastlane", "corpus"))
        self.assertNotIn("麻香浓郁", out2.get("reply") or "")
        # 同商品其它意图的条目不能被拿来硬答“保存”
        self.assertFalse(any(i.get("intent_key") == "flavor" for i in out2["rag"]["items"]))
        ks.set_corpus_loaded(self.store, eid, True)
        out3 = ks.simulate_message(
            "汉源红花椒怎么保存", store=self.store, origin="test",
            product_key="TEST-HJ-HANYUAN-250",
        )
        self.assertEqual(out3["action"], "reply")
        self.assertIn("阴凉干燥处", out3["reply"])

    def test_bound_product_blocks_cross_product_answers(self):
        # 绑定 A，问 B 的保存方法：必须触发跨商品边界，不能返回 B 的“冷藏”答案
        out = ks.simulate_message(
            "青花椒怎么保存", store=self.store, origin="test",
            product_key="TEST-HJ-HANYUAN-250",
        )
        self.assertTrue(out["detection"].get("cross_product"))
        self.assertEqual(out["action"], "handoff")
        self.assertEqual(out["source"], "cross_product_boundary")
        self.assertEqual(out["rag"]["items"], [])
        self.assertNotIn("冷藏", out.get("reply") or "")
        self.assertEqual(out["mismatch"]["bound_product_key"], "TEST-HJ-HANYUAN-250")
        self.assertIn("TEST-HJ-QINGJIAO-200", out["mismatch"]["mentioned_product_keys"])
        self.assertTrue(out["tickets"])
        self.assertTrue(out["feishu"]["sent"])
        self.assertIn("跨商品边界", out["tickets"][0]["reason"])

        # 绑定 B 才回答 B
        out_b = ks.simulate_message(
            "青花椒怎么保存", store=self.store, origin="test",
            product_key="TEST-HJ-QINGJIAO-200",
        )
        self.assertEqual(out_b["action"], "reply")
        self.assertIn("冷藏", out_b["reply"])
        self.assertTrue(out_b["receipt"] and out_b["receipt"].get("simulated") is True)
        self.assertTrue(out_b["receipt"].get("sandbox_sent"))
        self.assertFalse(out_b["receipt"].get("sent"))
        self.assertTrue(out_b["would_send"])
        self.assertFalse(out_b["sent"])
        self.assertFalse(out_b["feishu"]["calls"])
        self.assertEqual(out_b["tickets"], [])

        # 未绑定时的文本识别只能在该商品自己的条目里召回
        out_auto = ks.simulate_message("青花椒怎么保存", store=self.store, origin="test")
        self.assertEqual(out_auto["detection"].get("product_key"), "TEST-HJ-QINGJIAO-200")
        self.assertTrue(all(
            (i.get("product_key") in ("", "TEST-HJ-QINGJIAO-200")) for i in out_auto["rag"]["items"]
        ))
        self.assertNotIn("汉源红花椒", out_auto["reply"])

    def test_same_category_other_product_not_in_rag(self):
        for pk, q in (
            ("TEST-HJ-HANYUAN-250", "汉源红花椒哪里产的"),
            ("TEST-HJ-QINGJIAO-200", "青花椒哪里产的"),
            ("TEST-BREAD-TOAST-400", "全麦吐司配料有哪些"),
            ("TEST-AIRFRYER-45L", "空气炸锅功率多大"),
        ):
            out = ks.simulate_message(q, store=self.store, origin="test", product_key=pk)
            self.assertEqual(out["action"], "reply", (pk, q, out))
            self.assertTrue(out["rag"]["items"])
            for it in out["rag"]["items"]:
                if it.get("scope") == "product":
                    self.assertEqual(it.get("product_key"), pk, (pk, q, it))

    def test_policy_handoff_and_no_persistence(self):
        before_action = self.store._query("SELECT COUNT(*) AS n FROM action_log")[0]["n"]
        before_chat = self.store._query("SELECT COUNT(*) AS n FROM chat_message")[0]["n"]
        out = ks.simulate_message(
            "我要退款", store=self.store, origin="test", product_key="TEST-AIRFRYER-45L",
        )
        self.assertEqual(out["action"], "handoff")
        self.assertEqual(out["source"], "policy")
        self.assertIn("refund_return_exchange", " ".join(out["policy"]["matched_rules"]))
        self.assertEqual(out["rag"]["items"], [])
        # 真实工作流沙箱必须产出工单、飞书 payload、模拟发送/回执与动作日志
        self.assertTrue(out["would_send"])
        self.assertFalse(out["sent"])
        self.assertTrue(out["simulated_send_messages"])
        self.assertTrue(out["feishu"]["simulated"])
        self.assertTrue(out["feishu"]["sent"])
        self.assertTrue(out["feishu"]["calls"])
        self.assertIn("转人工工单", out["feishu"]["calls"][0]["title"])
        self.assertIn("退款", out["feishu"]["calls"][0]["text"])
        self.assertTrue(out["tickets"])
        t0 = out["tickets"][0]
        self.assertEqual(t0["status"], "open")
        self.assertEqual(t0["scene"], "aftersale")
        self.assertTrue(t0["feishu_sent"])
        self.assertIn("退款", str(t0["payload"]))
        tools = {a["tool"] for a in out["action_logs"]}
        self.assertIn("handoff", tools)
        self.assertIn("receipt", tools)
        after_action = self.store._query("SELECT COUNT(*) AS n FROM action_log")[0]["n"]
        after_chat = self.store._query("SELECT COUNT(*) AS n FROM chat_message")[0]["n"]
        self.assertEqual(after_action, before_action, "模拟会话不应写 action_log")
        self.assertEqual(after_chat, before_chat, "模拟会话不应写 chat_message")

    def test_pack_export_import_preserves_origin_and_loaded(self):
        e0 = self.entries[0]
        ks.set_corpus_loaded(self.store, e0["id"], False)
        text = ks.export_corpus_pack_str(self.store, fmt="json")
        obj = json.loads(text)
        self.assertTrue(all(p.get("data_origin") == "test" for p in obj["products"]))
        self.assertTrue(all(e.get("data_origin") == "test" for e in obj["entries"]))
        self.assertTrue(any(e.get("loaded") is False for e in obj["entries"]))
        with tempfile.TemporaryDirectory() as td:
            s2 = Store(Path(td) / "import.db")
            try:
                r = ks.import_corpus_pack(s2, text)
                self.assertTrue(r["ok"], r)
                ps = ks.list_products(s2)["items"]
                es = ks.list_corpus(s2)["items"]
                self.assertEqual(len(ps), 4)
                self.assertEqual(len(es), 17)
                self.assertTrue(all(p["data_origin"] == "test" and p["loaded"] for p in ps))
                self.assertTrue(all(e["data_origin"] == "test" for e in es))
                self.assertEqual(sum(1 for e in es if not e["loaded"]), 1)
            finally:
                s2._conn.close()


if __name__ == "__main__":
    unittest.main()
