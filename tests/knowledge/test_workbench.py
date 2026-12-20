"""PddWorkbench 只读适配 + API 线索发现测试"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from knowledge import workbench as wb


class WorkbenchProbeTest(unittest.TestCase):
    def _fixture(self, root: Path, *, encrypted: bool = True) -> dict:
        install = root / "pinduoduo"
        vdir = install / "3.7.7.10"
        plugins = vdir / "Plugins" / "web" / "web_20.93.0"
        plugins.mkdir(parents=True)
        exe = vdir / "PddWorkbench.exe"
        exe.write_bytes(b"MZ-fake")
        js = plugins / "common.deadbeef.js"
        js.write_text(
            'var a="/plateau/chat/list",b="/plateau/chat/list",c="/latitude/goods/allGoodsList";'
            'var d="/chats/getAllQuickReply",e="/chat-service/robot/setting/mallHotQa?searchGoodsId=";'
            'var token="SECRET_TOKEN_SHOULD_NOT_LEAK"; var x="/not-a-known-prefix/abc";',
            encoding="utf-8",
        )
        udir = root / "User Data"
        udir.mkdir(parents=True)
        wdir = root / "WBChat" / "Data" / "abc123hash"
        wdir.mkdir(parents=True)
        magic = b"\x01\x02\x03ENCRYPTED_BLOB" if encrypted else b"SQLite format 3\x00" + b"\x00" * 32
        (wdir / "message.db").write_bytes(magic + b"payload")
        (wdir / "session.db").write_bytes(magic + b"payload2")
        (vdir / "sqlcipher.dll").write_bytes(b"dll")
        return {"install": install, "vdir": vdir, "exe": exe, "js": js, "udir": udir, "wdir": wdir.parent}

    def test_probe_encrypted_db_read_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fx = self._fixture(root, encrypted=True)
            before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in root.rglob("*") if p.is_file()}
            res = wb.probe_workbench(
                exe_path=fx["exe"], user_data_dir=fx["udir"], wbchat_data_dir=fx["wdir"],
                version_dir=fx["vdir"], process_probe=lambda: True, scan_api=True,
            )
            after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in root.rglob("*") if p.is_file()}
            self.assertEqual(before, after, "探测不得写入/修改工作台文件")
            self.assertEqual(set(before), set(after))
            self.assertTrue(res["installed"])
            self.assertTrue(res["running"])
            self.assertTrue(res["chat_db_exists"])
            self.assertTrue(res["chat_db_encrypted"])
            self.assertEqual(res["chat_db_state"], "encrypted")
            self.assertFalse(res["wbchat_direct_read_supported"])
            self.assertTrue(res["sqlcipher_present"])
            self.assertTrue(res["read_only"])
            self.assertFalse(res["extraction_paths_available"]["pddbot_chat_message"] is False)
            for k in ("pddbot_chat_message", "workbench_export_file", "clipboard_text", "chat_list_capture_json"):
                self.assertTrue(res["extraction_paths_available"][k])
            self.assertIn("不尝试解密", res["fallback_hint"])
            # 只读原始文件内容未泄漏到探测结果
            dumped = json.dumps(res, ensure_ascii=False)
            self.assertNotIn("SECRET_TOKEN", dumped)
            self.assertNotIn("payload", dumped)
            # 数据库只报告 magic 与状态
            dbs = {d["name"]: d for d in res["wbchat_databases"]}
            self.assertEqual(set(dbs), {"message.db", "session.db"})
            self.assertTrue(dbs["message.db"]["encrypted"])
            self.assertFalse(dbs["message.db"]["is_sqlite"])
            # API 线索
            clues = res["api_clues"]
            paths = clues["endpoint_paths"]
            self.assertIn("/plateau/chat/list", paths)
            self.assertIn("/latitude/goods/allGoodsList", paths)
            self.assertIn("/chats/getAllQuickReply", paths)
            self.assertIn("/chat-service/robot/setting/mallHotQa", paths)
            self.assertEqual(paths.count("/plateau/chat/list"), 1)
            self.assertFalse(any("SECRET_TOKEN" in p for p in paths))
            self.assertFalse(any(p.startswith("/not-a-known") for p in paths))
            self.assertIn("静态线索", clues["disclaimer"])
            known = {e["path"]: e for e in clues["endpoints"]}
            self.assertTrue(known["/chats/getAllQuickReply"]["known"])
            self.assertTrue(known["/plateau/chat/list"]["known"])
            known_paths = {e["path"] for e in res["known_endpoints"]}
            self.assertIn("/latitude/order/userAllOrder", known_paths)
            self.assertIn("/plateau/sync/message", known_paths)
            self.assertIn("/chats/getAllQuickReply", known_paths)
            self.assertIn("/chat-service/robot/setting/replyAssistKnowledge", known_paths)

    def test_probe_plain_sqlite_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fx = self._fixture(root, encrypted=False)
            res = wb.probe_workbench(
                exe_path=fx["exe"], user_data_dir=fx["udir"], wbchat_data_dir=fx["wdir"],
                version_dir=fx["vdir"], process_probe=lambda: False, scan_api=False,
            )
            self.assertFalse(res["running"])
            self.assertEqual(res["chat_db_state"], "sqlite_plain")
            self.assertFalse(res["chat_db_encrypted"])
            # 不存在的目录：missing
            res2 = wb.probe_workbench(
                exe_path=root / "nope" / "PddWorkbench.exe",
                user_data_dir=root / "nope_udir",
                wbchat_data_dir=root / "nope_wdir",
                version_dir=root / "nope_vdir",
                process_check=False, scan_api=False,
            )
            self.assertFalse(res2["installed"])
            self.assertFalse(res2["chat_db_exists"])
            self.assertEqual(res2["chat_db_state"], "missing")
            self.assertIsNone(res2["chat_db_encrypted"])

    def test_discover_api_clues_from_text_strict_and_dedup(self):
        text = (
            "/plateau/chat/list /plateau/chat/list?x=1 /latitude/order/userAllOrder "
            "/chats/getAllQuickReply /chat-service/robot/setting/goodsHotQa?searchGoodsId=1 "
            "/plateau/sync/message /evil/../etc/passwd http://x/y"
        )
        paths = wb.discover_api_clues_from_text(text)
        self.assertEqual(paths, sorted(set(paths)))
        self.assertIn("/plateau/chat/list", paths)
        self.assertIn("/latitude/order/userAllOrder", paths)
        self.assertIn("/chats/getAllQuickReply", paths)
        self.assertIn("/chat-service/robot/setting/goodsHotQa", paths)
        for p in paths:
            self.assertNotIn("?", p)
            self.assertNotIn("..", p)

    def test_known_constants_include_captain_findings(self):
        for ep in (
            "/chats/getAllQuickReply", "/chats/addQuickReplyMsg", "/chats/editQuickReplyMsg",
            "/chats/deleteQuickReplyMsg", "/chats/setQuickReplyGroup",
            "/chat-service/robot/setting/mallHotQa", "/chat-service/robot/setting/goodsHotQa",
            "/chat-service/robot/setting/replyAssistKnowledge", "/chat-service/robot/setting/replyCorrect",
            "/chat-service/robot/setting/rulerRecommand",
            "/latitude/goods/allGoodsList", "/latitude/goods/getMallChatGoodsList",
            "/latitude/goods/queryGoods", "/latitude/goods/skuList", "/latitude/goods/goodsProperties",
            "/latitude/order/userAllOrder", "/latitude/order/getUserSessionOrder",
            "/latitude/goods/skuSelectorForMall",
            "/plateau/chat/list", "/plateau/sync/message",
        ):
            self.assertIn(ep, wb.KNOWN_API_PATHS, ep)
        self.assertEqual(wb.EMBEDDED_CHAT_PAGE_URL, "https://mms.pinduoduo.com/web/view/xiaoerweb/index.html")

    def test_real_host_probe_readonly_if_installed(self):
        """真实主机只读探测（不写、不连网；只验证字段类型与加密判定不承诺可读）。"""
        res = wb.probe_workbench(process_check=False, scan_api=True)
        self.assertIn("installed", res)
        if res["installed"] and res["chat_db_exists"]:
            self.assertFalse(res["wbchat_direct_read_supported"])
            if res["chat_db_encrypted"]:
                self.assertEqual(res["chat_db_state"], "encrypted")
        if res.get("api_clues"):
            self.assertGreaterEqual(len(res["api_clues"]["endpoint_paths"]), 1)


if __name__ == "__main__":
    unittest.main()
