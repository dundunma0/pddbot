"""默认路径去网盘/去课程/去资料库化断言（legacy 仅作为可选履约插件/样例）"""
from __future__ import annotations

import unittest
from pathlib import Path

from knowledge import category_packs as pack_mod
from knowledge import policy as policy_mod
from llm import prompts

ROOT = Path(__file__).resolve().parents[2]
LEGACY_WORDS = ("百度网盘", "资料库", "卡券", "未核销", "提取码")


class DefaultsDecoupledTest(unittest.TestCase):
    def test_prompts_defaults_have_no_legacy_binding(self):
        for word in LEGACY_WORDS:
            self.assertNotIn(word, prompts.COMMON_RULES, word)
            self.assertNotIn(word, prompts.STORE_INFO, word)
            self.assertNotIn(word, prompts.UNIFIED_PROMPT, word)
            for stage in ("S0_GREET", "S1_CONSULT", "S2_GUIDE", "S3_REDEEM", "S4_DELIVER"):
                self.assertNotIn(word, prompts.PROMPTS[stage], f"{stage}:{word}")
        for stage, text in prompts.PROMPTS.items():
            self.assertNotIn("课程", text, stage)
            self.assertNotIn("网盘", text, stage)
        # 提示词源码默认也不含百度网盘/资料库/未核销
        src = (ROOT / "llm" / "prompts.py").read_text(encoding="utf-8")
        for word in ("百度网盘", "资料库", "未核销"):
            self.assertNotIn(word, src, word)

    def test_policy_defaults_and_generic_schema_not_legacy(self):
        # 无 store 无 fulfillment：legacy 规则不生效
        pol = policy_mod.evaluate("把网盘链接发我", redeemed=False)
        self.assertEqual(pol["category"], "allow")
        block = policy_mod.build_rules_block(category_key="", product_key="", fulfillment="", store=None)
        self.assertIn("通用底线", block)
        for word in LEGACY_WORDS:
            self.assertNotIn(word, block, word)
        # 通用属性模板不绑定 legacy 字段
        keys = {x["key"] for x in pack_mod.GENERIC_ATTRIBUTE_SCHEMA}
        self.assertNotIn("pan_type", keys)
        self.assertNotIn("deliver_method", keys)
        self.assertNotIn("subtitle", keys)
        self.assertEqual(
            keys, {x["key"] for x in pack_mod.schema_for("未知品类")}
        )
        # legacy 模板仅在显式 legacy 履约下返回
        legacy_keys = {x["key"] for x in pack_mod.schema_for("未知品类", None, "legacy_digital_card")}
        self.assertIn("pan_type", legacy_keys)

    def test_readme_declares_generic_default_and_llm_arbiter(self):
        readme = ROOT / "knowledge" / "README.md"
        self.assertTrue(readme.is_file(), "knowledge/README.md 必须存在")
        text = readme.read_text(encoding="utf-8")
        for kw in ("通用电商", "arbiter", "legacy_digital_card", "花椒", "面包", "电器", "policy_rule"):
            self.assertIn(kw, text, kw)
        # 管道是通用默认；网盘/卡券只作为 legacy 可选履约模式描述
        self.assertIn("可选", text)


if __name__ == "__main__":
    unittest.main()
