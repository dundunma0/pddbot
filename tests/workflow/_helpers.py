"""tests/workflow 共享：临时 DB + 设置、通用多品类合成知识样本（花椒/面包/电器）。"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from core import store as store_mod
from core.store import Store
from knowledge import pipeline as pipeline_mod
from tests.knowledge._helpers import add_category, add_entry, add_product

ORDER_SN = "ORDER12345678"


class WorkflowTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="pddbot_wf_")
        self.tmp = Path(self._tmpdir.name)
        self.db_path = self.tmp / "db" / "wf_test.db"
        self.store = Store(self.db_path)
        self._old_default = store_mod._default
        store_mod._default = self.store
        pipeline_mod.reset_test_mode_skips()

    def tearDown(self) -> None:
        pipeline_mod.reset_test_mode_skips()
        store_mod._default = self._old_default
        try:
            self.store._conn.close()
        except Exception:
            pass
        self._tmpdir.cleanup()

    def setting(self, key: str, value: Any) -> None:
        self.store.set_setting(key, str(value))

    def seed_generic(self) -> None:
        """批准的花椒/面包/电器商品 + 已审核语料 + 待审核/拒绝干扰项。"""
        add_product(
            self.store, product_key="花椒", category_key="花椒", title="花椒",
            aliases=["花椒", "青花椒"], keywords=["花椒", "青花椒", "藤椒"],
            attributes={
                "origin": {"value": "四川汉源", "status": "verified", "evidence": "商品资料",
                           "source_refs": ["product:1"], "confidence": 0.9},
                "fulfillment": {"value": "physical", "status": "verified", "evidence": "商品资料",
                                "source_refs": ["product:1"], "confidence": 0.9},
            },
        )
        add_product(
            self.store, product_key="面包", category_key="面包", title="面包",
            aliases=["面包", "吐司"], keywords=["面包", "吐司"],
            attributes={
                "shelf_life": {"value": "7 天", "status": "verified", "evidence": "商品资料",
                               "source_refs": ["product:2"], "confidence": 0.9},
                "fulfillment": {"value": "physical", "status": "verified", "evidence": "商品资料",
                                "source_refs": ["product:2"], "confidence": 0.9},
            },
        )
        add_product(
            self.store, product_key="电器", category_key="电器", title="电器",
            aliases=["电器", "家电"], keywords=["电器", "家电"],
            attributes={
                "fulfillment": {"value": "physical", "status": "verified", "evidence": "商品资料",
                                "source_refs": ["product:3"], "confidence": 0.9},
            },
        )
        add_entry(
            self.store, question="花椒怎么保存", answer="花椒建议密封阴凉干燥保存",
            category_key="花椒", product_key="花椒", intent_key="storage",
            keywords=["花椒", "保存", "储存"], status="approved",
        )
        add_entry(
            self.store, question="面包保质期多久", answer="面包保质期 7 天",
            category_key="面包", product_key="", intent_key="shelf_life",
            keywords=["面包", "保质期"], status="approved",
        )
        add_entry(
            self.store, question="你们几点上班", answer="客服工作时间是每天 9 点到 22 点哦",
            keywords=["几点上班", "营业时间", "上班时间"], status="approved", intent_key="faq",
        )
        add_entry(
            self.store, question="花椒辣不辣", answer="PENDING_NEVER",
            category_key="花椒", product_key="花椒", status="pending",
        )
        add_entry(
            self.store, question="你们老板是谁", answer="REJECTED_NEVER",
            status="rejected",
        )

    def order(self, **extra: Any) -> dict[str, Any]:
        d = {
            "orderSn": ORDER_SN, "orderStatusStr": "已发货，待签收",
            "orderGoodsList": {"goodsId": "100001", "goodsName": "花椒"},
        }
        d.update(extra)
        return d


def fake_generator(text: str):
    calls: list[str] = []

    async def _gen(prompt: str, ctx: dict[str, Any]) -> str:
        calls.append(prompt)
        return text

    _gen.calls = calls  # type: ignore[attr-defined]
    return _gen
