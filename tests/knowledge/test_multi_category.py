"""多品类通用化：花椒/面包/电器 样例（品类属性模板、品类边界规则包、三层检索隔离、
legacy 数字卡券仅 legacy 履约生效、规则包导入导出、聊天学习边界规则）"""
from __future__ import annotations

import json
import unittest

from knowledge import category_packs as pack_mod
from knowledge import policy as policy_mod
from knowledge import service as ks
from tests.knowledge._helpers import KnowledgeTestCase


class GenericCategoriesTest(KnowledgeTestCase):
    def setUp(self):
        super().setUp()
        self._seed_pairs()

    def _seed_pairs(self):
        pairs = [
            # 花椒（农产品/食品）
            ("花椒产地哪里", "我们的花椒产自四川汉源"),
            ("花椒怎么保存", "花椒建议密封阴凉干燥保存，避免受潮"),
            ("花椒多少钱", "价格以页面为准哦"),
            ("花椒有点受潮了", "亲，受潮的话需要人工处理"),
            ("花椒孕妇能吃吗", "孕妇食用建议咨询医生哦"),
            # 面包（食品/烘焙）
            ("面包保质期多久", "面包保质期 7 天"),
            ("面包配料有什么", "面包配料有小麦粉、牛奶、鸡蛋、黄油"),
            ("面包含不含花生", "过敏原以包装标签为准哦"),
            ("面包发霉了", "发霉了不要吃，这边帮您转人工"),
            ("面包怎么保存", "面包建议常温密封保存，尽快食用"),
            # 电器
            ("电器功率多大", "电器功率 1500W"),
            ("电器电压多少", "额定电压 220V"),
            ("电器保修多久", "电器保修 1 年"),
            ("电器漏电了", "请先断电停止使用，马上帮您转人工"),
            ("电器怎么安装", "电器上门安装，以页面说明为准"),
            ("电器能承受多重", "承重约 30 公斤"),
        ]
        for q, a in pairs:
            self.store.insert_knowledge_pair(
                import_id=None, uid="u_gen", question=q, answer=a,
                source="test", confidence=0.9, risk_flags=[],
            )

    def _approve_all(self, kind: str):
        if kind == "corpus":
            for it in ks.list_corpus(self.store, status="pending")["items"]:
                ks.review_corpus(self.store, it["id"], "approve", reviewer="qa")
        elif kind == "products":
            for it in ks.list_products(self.store, status="pending")["items"]:
                ks.review_product(self.store, it["id"], "approve", reviewer="qa")
        elif kind == "categories":
            for it in ks.list_categories(self.store)["items"]:
                if it["status"] == "pending":
                    ks.review_category(self.store, it["id"], "approve", reviewer="qa")
        elif kind == "rules":
            for it in ks.list_policy_rules(self.store, status="pending")["items"]:
                if it["source"].startswith("builtin:category_pack"):
                    ks.review_policy_rule(self.store, it["id"], "approve", reviewer="qa")

    def test_generic_three_categories_end_to_end(self):
        r_seed = ks.seed_category_packs(self.store, status="pending")
        self.assertTrue(r_seed["ok"])
        self.assertEqual(r_seed["categories_created"], 3)
        self.assertGreaterEqual(r_seed["rules_created"], 8)
        # 幂等
        r_seed2 = ks.seed_category_packs(self.store, status="pending")
        self.assertEqual(r_seed2["categories_created"], 0)
        self.assertEqual(r_seed2["rules_created"], 0)
        # pending 品类规则不生效
        before_rule = policy_mod.evaluate(
            "花椒有点受潮了", category_key="花椒", product_key="", fulfillment="physical", store=self.store,
        )
        self.assertEqual(before_rule["category"], "allow")

        self._approve_all("categories")
        # 1) 商品草稿 bootstrap：按内置品类包识别花椒/面包/电器，属性模板按品类
        rp = ks.generate_product_drafts(self.store, use_llm=False)
        self.assertTrue(rp["ok"])
        self.assertEqual(rp["profiles_created"], 3)
        prods = {p["product_key"]: p for p in self.store.list_product_profiles()}
        self.assertEqual(set(prods), {"花椒", "面包", "电器"})
        for pk, schema in (
            ("花椒", "origin"), ("面包", "shelf_life"), ("电器", "power"),
        ):
            attrs = prods[pk]["attributes"]
            self.assertIn(schema, attrs, f"{pk} 应按品类模板包含 {schema}")
        self.assertIn("ingredients", prods["面包"]["attributes"])
        self.assertIn("allergens", prods["面包"]["attributes"])
        self.assertIn("installation", prods["电器"]["attributes"])
        self.assertIn("max_load", prods["电器"]["attributes"])
        # 默认品类模板不绑定 legacy 网盘属性
        self.assertNotIn("pan_type", prods["花椒"]["attributes"])
        self.assertNotIn("subtitle", prods["电器"]["attributes"])
        self.assertNotIn("未核销", str(prods["花椒"]["constraints"]))
        self.assertNotIn("网盘", str(prods["花椒"]["constraints"]))

        # 2) 聊天聚类 → 语料草稿（按类隔离）
        rc = ks.generate_corpus_drafts(self.store, use_llm=False)
        self.assertTrue(rc["ok"], rc)
        self.assertGreaterEqual(rc["entries_created"], 9)
        self.assertGreaterEqual(rc["gaps_created"], 1)
        self._approve_all("corpus")

        # 3) 用已审核语料补全商品属性（带证据/来源/置信度）；非事实答复不沉淀 → 缺口
        rp2 = ks.generate_product_drafts(self.store, use_llm=False)
        self.assertTrue(rp2["ok"])
        prods = {p["product_key"]: p for p in self.store.list_product_profiles()}
        hj = prods["花椒"]["attributes"]
        self.assertIn("四川汉源", hj["origin"]["value"])
        self.assertTrue(hj["origin"]["evidence"])
        self.assertTrue(hj["origin"]["source_refs"])
        self.assertIn("密封", hj["storage"]["value"])
        self.assertEqual(hj["origin"]["status"], "inferred")
        self.assertEqual(hj["allergens"]["value"], "")  # 咨询医生非事实 → 留空
        self.assertEqual(hj["allergens"]["status"], "unknown")
        mb = prods["面包"]["attributes"]
        self.assertIn("7 天", mb["shelf_life"]["value"])
        self.assertIn("小麦粉", mb["ingredients"]["value"])
        self.assertIn("密封", mb["storage"]["value"])
        self.assertEqual(mb["allergens"]["value"], "")  # 以包装标签为准 → 留空
        dq = prods["电器"]["attributes"]
        self.assertIn("1500W", dq["power"]["value"])
        self.assertIn("220V", dq["voltage"]["value"])
        self.assertIn("1 年", dq["warranty"]["value"])
        self.assertIn("30 公斤", dq["max_load"]["value"])
        self.assertEqual(dq["installation"]["value"], "")
        # 不串类：花椒不含 1500W/牛奶；电器不含 汉源/小麦粉；面包不含 30 公斤
        self.assertNotIn("1500W", json.dumps(hj, ensure_ascii=False))
        self.assertNotIn("牛奶", json.dumps(hj, ensure_ascii=False))
        self.assertNotIn("汉源", json.dumps(dq, ensure_ascii=False))
        self.assertNotIn("小麦粉", json.dumps(dq, ensure_ascii=False))
        self.assertNotIn("30 公斤", json.dumps(mb, ensure_ascii=False))
        # 不编造价格/库存/承诺：所有属性里没有价格/库存字段，也没有 元/包过/保证
        for pk in ("花椒", "面包", "电器"):
            blob = json.dumps(prods[pk]["attributes"], ensure_ascii=False)
            self.assertNotIn("价格", blob)
            self.assertNotIn("库存", blob)
            self.assertNotIn("包过", blob)
            self.assertNotIn("保证", blob)
        # 数据缺口：过敏原/安装等未知进 gap
        gaps = self.store.list_knowledge_gaps()
        self.assertTrue(any(g["topic"] == "allergens" and g["product_key"] == "花椒" for g in gaps), gaps[:5])
        self.assertTrue(any(g["topic"] == "allergens" and g["product_key"] == "面包" for g in gaps), gaps[:5])
        self.assertTrue(any(g["topic"] == "installation" and g["product_key"] == "电器" for g in gaps), gaps[:5])

        # 4) 审核通过商品档案后 → 三层检索按类隔离
        self._approve_all("products")
        c_hj = ks.build_corpus_context("花椒怎么保存", "", "", store=self.store)
        self.assertIn("花椒建议密封", c_hj["context"])
        self.assertNotIn("面包建议常温", c_hj["context"])
        self.assertNotIn("1500W", c_hj["context"])
        self.assertIn("已审核商品知识", c_hj["context"])
        self.assertIn("四川汉源", c_hj["product_knowledge"])
        c_mb = ks.build_corpus_context("面包保质期多久", "", "", store=self.store)
        self.assertIn("面包保质期 7 天", c_mb["context"])
        self.assertNotIn("花椒建议密封", c_mb["context"])
        self.assertNotIn("1500W", c_mb["context"])
        c_dq = ks.build_corpus_context("电器功率多大", "", "", store=self.store)
        self.assertIn("1500W", c_dq["context"])
        self.assertNotIn("四川汉源", c_dq["context"])
        c_unknown = ks.build_corpus_context("有滑雪装备吗", "", "", store=self.store)
        self.assertEqual(c_unknown["items"], [])
        self.assertEqual(c_unknown["context"], "")
        c_amb = ks.build_corpus_context("花椒和面包哪个好", "", "", store=self.store)
        self.assertEqual(c_amb["items"], [])
        self.assertTrue(c_amb["detection"]["ambiguous"])

        # 5) 品类边界规则（审核后）动态生效；同一句话不同品类结果不同
        self._approve_all("rules")
        p_hj = ks.decide_policy(
            "花椒有点受潮了",
            {"category_key": "花椒", "product_key": "花椒", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_hj["category"], "escalate")
        self.assertIn("pack_huajiao_spoilage", p_hj["matched_rules"])
        p_other = ks.decide_policy(
            "花椒有点受潮了",
            {"category_key": "电器", "product_key": "电器", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_other["category"], "allow")
        self.assertNotIn("pack_huajiao_spoilage", p_other["matched_rules"])

        p_mb = ks.decide_policy(
            "面包含不含花生",
            {"category_key": "面包", "product_key": "面包", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_mb["category"], "escalate")
        self.assertIn("pack_bread_allergen", p_mb["matched_rules"])
        p_dq = ks.decide_policy(
            "电器漏电了",
            {"category_key": "电器", "product_key": "电器", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_dq["category"], "block")
        self.assertIn("pack_appliance_safety", p_dq["matched_rules"])
        self.assertTrue(p_dq["requires_handoff"])
        self.assertEqual(p_dq["allowed_tools"], [])
        p_dq2 = ks.decide_policy(
            "电器保修多久",
            {"category_key": "电器", "product_key": "电器", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_dq2["category"], "escalate")
        self.assertIn("pack_appliance_service", p_dq2["matched_rules"])
        # 通用底线任何品类都生效
        p_refund = ks.decide_policy(
            "我要退款", {"category_key": "花椒", "product_key": "花椒", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_refund["category"], "escalate")
        self.assertIn("refund_return_exchange", p_refund["matched_rules"])
        p_plain = ks.decide_policy(
            "你们店开了多久",
            {"category_key": "花椒", "product_key": "花椒", "fulfillment": "physical"},
            store=self.store,
        )
        self.assertEqual(p_plain["category"], "allow")

        # 6) legacy 数字卡券规则只在 legacy 履约下生效
        p_legacy_off = ks.decide_policy(
            "把网盘链接发我",
            {"category_key": "花椒", "product_key": "花椒", "fulfillment": "physical", "redeemed": False},
            store=self.store,
        )
        self.assertEqual(p_legacy_off["category"], "allow")
        self.assertNotIn("unredeemed_share_request", p_legacy_off["matched_rules"])
        p_legacy_on = ks.decide_policy(
            "把网盘链接发我",
            {"category_key": "花椒", "product_key": "花椒", "fulfillment": "legacy_digital_card", "redeemed": False},
            store=self.store,
        )
        self.assertEqual(p_legacy_on["category"], "review")
        self.assertIn("unredeemed_share_request", p_legacy_on["matched_rules"])
        self.assertFalse(p_legacy_on["requires_handoff"])  # advisory, tools 层硬拦截

        # 7) 规则块按类别动态注入（prompt 用）
        block_hj = policy_mod.build_rules_block(
            category_key="花椒", product_key="花椒", fulfillment="physical", store=self.store,
        )
        self.assertIn("类别=花椒", block_hj)
        self.assertIn("花椒受潮/发霉/变质", block_hj)
        self.assertNotIn("pack_huajiao_spoilage", block_hj)  # 不泄露内部 rule_id
        self.assertNotIn("pack_bread", block_hj)
        self.assertNotIn("legacy_digital_card", block_hj)
        block_legacy = policy_mod.build_rules_block(
            category_key="", product_key="", fulfillment="legacy_digital_card", store=self.store,
        )
        self.assertIn("legacy_digital_card", block_legacy)
        self.assertIn("未核销", block_legacy)
        self.assertIn("通用底线", block_legacy)
        self.assertNotIn("未核销", block_hj)

    def test_policy_pack_roundtrip_and_pii_guard(self):
        ks.seed_category_packs(self.store, status="approved")
        text_json = ks.export_policy_pack(self.store, fmt="json", scope="category")
        obj = json.loads(text_json)
        self.assertEqual(obj["schema_version"], "1.0")
        self.assertEqual(len(obj["rules"]), sum(len(p["policy_rules"]) for p in pack_mod.CATEGORY_PACKS.values()))
        self.assertTrue(all(r["scope"] == "category" for r in obj["rules"]))
        text_jsonl = ks.export_policy_pack(self.store, fmt="jsonl", scope="category")
        self.assertIn('"record_type": "policy_rule"', text_jsonl)
        text_csv = ks.export_policy_pack(self.store, fmt="csv", scope="category")
        self.assertIn("pack_huajiao_spoilage", text_csv)

        # 导入全新 DB（approved 由显式导入给定）
        from core.store import Store
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory(prefix="pddbot_pp_") as td:
            s2 = Store(Path(td) / "s2.db")
            try:
                base = len(s2.list_policy_rules())
                r = ks.import_policy_pack(
                    s2, data=text_json, filename="policy.json", default_status="approved",
                    conflict_policy="skip",
                )
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["created"], len(obj["rules"]))
                self.assertEqual(len(s2.list_policy_rules()), base + len(obj["rules"]))
                # 重复导入 skip
                r_dup = ks.import_policy_pack(s2, data=text_json, filename="policy.json", default_status="approved")
                self.assertEqual(r_dup["created"], 0)
                self.assertEqual(r_dup["duplicates"], len(obj["rules"]))
                # 导入后生效：品类规则按类别命中
                p = ks.decide_policy(
                    "电器漏电了", {"category_key": "电器", "product_key": "", "fulfillment": "physical"},
                    store=s2,
                )
                self.assertEqual(p["category"], "block")
                # JSONL / CSV 导入到另一库
                s3 = Store(Path(td) / "s3.db")
                try:
                    rj = ks.import_policy_pack(s3, data=text_jsonl, filename="policy.jsonl", default_status="pending")
                    self.assertTrue(rj["ok"])
                    self.assertEqual(rj["created"], len(obj["rules"]))
                    rc = ks.import_policy_pack(s3, data=text_csv, filename="policy.csv", default_status="pending")
                    self.assertEqual(rc["created"], 0)
                    self.assertEqual(rc["duplicates"], len(obj["rules"]))
                finally:
                    s3._conn.close()
            finally:
                s2._conn.close()

        # PII 脱敏 + approved→pending 降级；非法正则被拒
        bad_pack = {
            "schema_version": "1.0",
            "rules": [
                {
                    "rule_id": "pii_rule", "title": "联系 13800138000 花椒", "scope": "category",
                    "category_key": "花椒", "patterns": ["受潮"], "action": "escalate",
                    "reason": "手机号 13900139000", "status": "approved", "trigger_mode": "keyword",
                },
                {
                    "rule_id": "bad_regex", "title": "坏正则", "scope": "global",
                    "patterns": ["[unclosed"], "action": "block", "trigger_mode": "regex",
                },
            ],
        }
        r_bad = ks.import_policy_pack(
            self.store, data=json.dumps(bad_pack, ensure_ascii=False), filename="bad.json",
            default_status="pending", conflict_policy="skip",
        )
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["created"], 1)
        self.assertEqual(r_bad["invalid"], 1)
        self.assertGreaterEqual(r_bad["downgraded"], 1)
        saved = [r for r in self.store.list_policy_rules() if r["rule_id"] == "pii_rule"][0]
        self.assertEqual(saved["status"], "pending")
        self.assertNotIn("13800138000", saved["title"] + saved["reason"])
        self.assertIn("[手机号已隐藏]", saved["title"])

    def test_learned_boundary_rule_from_pairs_pending_then_approved(self):
        # 此测试单独用新 DB：先清空默认场景的配对影响（直接新建临时 store）
        from core.store import Store
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory(prefix="pddbot_learn_") as td:
            s = Store(Path(td) / "learn.db")
            try:
                s.insert_knowledge_pair(
                    import_id=None, uid="u_l", question="花椒有点受潮了",
                    answer="亲，受潮的话需要人工处理哈", source="test", confidence=0.9, risk_flags=[],
                )
                r = ks.generate_policy_drafts(s)
                self.assertTrue(r["ok"])
                self.assertGreaterEqual(r["rules_created"], 1)
                self.assertGreaterEqual(r["gaps_created"], 1)
                learned = [x for x in s.list_policy_rules(status="pending")
                           if str(x.get("rule_id", "")).startswith("learned_food_spoilage")]
                self.assertTrue(learned)
                rule = learned[0]
                self.assertEqual(rule["trigger_mode"], "keyword")
                self.assertEqual(rule["action"], "escalate")
                self.assertEqual(rule["source"], "auto:pairs")
                # 未审核不生效
                p0 = ks.decide_policy("花椒受潮了", {"category_key": "", "fulfillment": ""}, store=s)
                self.assertEqual(p0["category"], "allow")
                # 审核后生效
                ks.review_policy_rule(s, rule["id"], "approve", reviewer="qa")
                p1 = ks.decide_policy("花椒受潮了", {"category_key": "", "fulfillment": ""}, store=s)
                self.assertEqual(p1["category"], "escalate")
                self.assertIn(rule["rule_id"], p1["matched_rules"])
                # 停用后失效
                ks.set_policy_rule_enabled(s, rule["id"], False)
                p2 = ks.decide_policy("花椒受潮了", {"category_key": "", "fulfillment": ""}, store=s)
                self.assertEqual(p2["category"], "allow")
                # 再次生成幂等
                r2 = ks.generate_policy_drafts(s)
                self.assertEqual(r2["rules_created"], 0)
                self.assertGreaterEqual(r2["rules_duplicates"], 1)
                gaps = s.list_knowledge_gaps()
                self.assertTrue(any(g["topic"].startswith("boundary:") for g in gaps))
            finally:
                s._conn.close()


if __name__ == "__main__":
    unittest.main()
