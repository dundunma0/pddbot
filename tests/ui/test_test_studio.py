"""商品问答管理器 / 模拟会话 Qt 页面回归（offscreen，临时 DB）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class StudioPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        from core import store as store_mod
        from core import config as config_mod
        from core.store import Store

        self._tmp = tempfile.TemporaryDirectory(prefix="pdd_studio_ui_")
        self.store = Store(Path(self._tmp.name) / "db" / "test.db")
        self._old_default = store_mod._default
        self._old_data_dir = config_mod.DATA_DIR
        store_mod._default = self.store
        config_mod.DATA_DIR = Path(self._tmp.name)
        from gui.pages.studio_window import StudioWindow

        self.window = StudioWindow(None)
        self.page = self.window.panel
        self.assertTrue(self.window.isWindow())
        self.assertIn("模拟会话", self.window.windowTitle())

    def tearDown(self):
        from core import store as store_mod
        from core import config as config_mod

        try:
            self.window.close()
        except Exception:
            pass
        store_mod._default = self._old_default
        config_mod.DATA_DIR = self._old_data_dir
        try:
            self.store._conn.close()
        except Exception:
            pass
        self._tmp.cleanup()

    def test_install_refresh_and_simulate_widget(self):
        from knowledge import service as ks

        self.assertEqual(self.page.tbl_products.rowCount(), 0)
        res = self.page.on_install_samples()
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.page.tbl_products.rowCount(), 4)
        self.assertEqual(self.page.tbl_entries.rowCount(), 17)
        self.assertEqual(self.page.cb_sim_product.count(), 5)  # 自动 + 4 个测试商品
        self.assertIn("全部标记测试", self.page.lbl_studio_status.text())
        self.page.tbl_products.selectRow(0)
        detail_p = self.page.txt_product_detail.toPlainText()
        self.assertIn("平台商品ID：", detail_p)
        self.assertIn("固定测试", detail_p)

        idx = self.page.cb_sim_product.findData("TEST-HJ-HANYUAN-250")
        self.page.cb_sim_product.setCurrentIndex(idx)
        out = self.page.simulate_text("汉源红花椒怎么保存？")
        self.assertEqual(out["action"], "reply", out)
        self.assertIn("阴凉干燥处", out["reply"])
        self.assertIn("汉源红花椒", self.page.txt_sim_transcript.toPlainText())
        self.assertIn("cross_product=False", self.page.txt_sim_detail.toPlainText())

        out2 = self.page.simulate_text("青花椒怎么保存？")
        self.assertEqual(out2["action"], "handoff")
        self.assertEqual(out2["source"], "cross_product_boundary")
        self.assertNotIn("冷藏", out2["reply"])
        self.assertIn("cross_product=True", self.page.txt_sim_detail.toPlainText())
        self.assertIn("【工单】沙箱 ticket=1", self.page.txt_sim_detail.toPlainText())
        self.assertIn("【飞书通知】simulated=True", self.page.txt_sim_detail.toPlainText())
        self.assertIn("真实发送=False", self.page.txt_sim_detail.toPlainText())
        self.assertIn("沙箱已生成模拟工单", self.page.txt_sim_transcript.toPlainText())

        # 示例商品不允许通过管理器标为真实
        self.page.tbl_products.selectRow(0)
        self.page._batch_product_origin("real")
        self.assertIn("被拒绝", self.page.lbl_studio_status.text())

        # 示例会话回放：买家消息自动跑完，不写 chat_message/action_log
        before = (
            self.store._query("SELECT COUNT(*) AS n FROM chat_message")[0]["n"],
            self.store._query("SELECT COUNT(*) AS n FROM action_log")[0]["n"],
        )
        self.page.cb_sample_chat.setCurrentIndex(0)
        results = self.page.replay_sample_chat()
        self.assertEqual(len(results), 3)
        self.assertEqual([r["action"] for r in results], ["reply", "reply", "handoff"])
        after = (
            self.store._query("SELECT COUNT(*) AS n FROM chat_message")[0]["n"],
            self.store._query("SELECT COUNT(*) AS n FROM action_log")[0]["n"],
        )
        self.assertEqual(before, after)

    def test_product_and_entry_filters_and_origin_tags(self):
        from knowledge import service as ks

        self.page.on_install_samples()
        self.page.cb_prod_origin.setCurrentIndex(self.page.cb_prod_origin.findData("test"))
        self.assertEqual(self.page.tbl_products.rowCount(), 4)
        self.page.cb_prod_origin.setCurrentIndex(self.page.cb_prod_origin.findData("real"))
        self.assertEqual(self.page.tbl_products.rowCount(), 0)
        self.page.cb_prod_origin.setCurrentIndex(0)
        self.page.cb_qa_origin.setCurrentIndex(self.page.cb_qa_origin.findData("test"))
        self.assertEqual(self.page.tbl_entries.rowCount(), 17)
        # 通过页面同一个后端接口切换加载，再刷新筛选
        e = ks.list_corpus(self.store, origin="test")["items"][0]
        ks.set_corpus_loaded(self.store, e["id"], False)
        self.page.cb_qa_loaded.setCurrentIndex(self.page.cb_qa_loaded.findData(False))
        self.assertEqual(self.page.tbl_entries.rowCount(), 1)
        self.assertEqual(self.page.tbl_entries.item(0, 0).checkState().value, 0)


if __name__ == "__main__":
    unittest.main()
