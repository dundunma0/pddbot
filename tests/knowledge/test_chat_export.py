"""固定导出聊天记录：空记录反馈、pddbot 会话库、工作台明文备份解析与导入。"""
from __future__ import annotations

import json
import struct
import unittest
import zlib
from pathlib import Path

from knowledge import chat_export as ce
from tests.knowledge._helpers import KnowledgeTestCase


def _mmbak_bytes(statements: list[str], *, version: int = 2) -> bytes:
    """按 DBbackup v2 格式构造测试用明文备份（0x81 + u16长度 + SQL）。"""
    blob = bytearray()
    for stmt in statements:
        payload = stmt.encode("utf-8")
        blob += b"\x81" + struct.pack("<H", len(payload)) + payload
    compressed = zlib.compress(bytes(blob))
    header = b"\x00dBbAk" + struct.pack("<HII", version, 1, len(compressed))
    return header + compressed


MESSAGE_SCHEMA = (
    "CREATE TABLE message00(msg_id INTEGER PRIMARY KEY NOT NULL, sid TEXT NOT NULL, "
    "pre_msg_id INTEGER NOT NULL, ts INTEGER NOT NULL,sender TEXT NOT NULL, "
    "sender_name TEXT NOT NULL, from_id TEXT NOT NULL,to_id TEXT NOT NULL,"
    "msg_type INTEGER NOT NULL, msg_subtype INTEGER NOT NULL, msg_content TEXT,"
    "msg_detail TEXT,ext_data TEXT)"
)
SESSION_SCHEMA = (
    "CREATE TABLE session ( uid TEXT PRIMARY KEY NOT NULL, chat_type_id INTEGER, "
    "chat_type TEXT, host_id TEXT, gender INTEGER, avatar_url TEXT, title TEXT)"
)


class ChatExportTests(KnowledgeTestCase):
    def _wb_tree(self, *, rows: list[str] | None = None, schema_only: bool = False):
        wb = self.tmp / "wbchat"
        acct = wb / "acct_hash"
        acct.mkdir(parents=True)
        statements = [MESSAGE_SCHEMA]
        if not schema_only:
            statements.extend(rows or [])
        (acct / "message.db-mmbak").write_bytes(_mmbak_bytes(statements))
        (acct / "session.db-mmbak").write_bytes(_mmbak_bytes([SESSION_SCHEMA]))
        # 当前版本的加密库：仅用于确认导出器不会尝试解密
        (acct / "message.db").write_bytes(b"\xd4\x84\xc7\x87not-a-sqlite-file")
        return wb

    def test_empty_export_still_writes_package_report_and_feedback(self):
        wb = self.tmp / "wb_missing"
        res = ce.export_chat_records(
            store=self.store,
            archive_root=self.raw_root,
            workbench_data_dir=wb,
            export_root=self.tmp / "exports",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "empty")
        self.assertEqual(res["records_total"], 0)
        self.assertIn("0 条", res["feedback"])
        self.assertTrue(res["empty_reasons"])
        mp = Path(res["messages_file"])
        rp = Path(res["report_file"])
        self.assertTrue(mp.is_file())
        self.assertEqual(mp.stat().st_size, 0)
        self.assertTrue(rp.is_file())
        report = json.loads(rp.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "empty")
        self.assertEqual(report["records_total"], 0)
        self.assertEqual(report["import"], None)
        self.assertIn("feedback", report)
        self.assertEqual(report["messages_file"], str(mp))
        self.assertIn("pddbot_chat_message", report["sources"])
        self.assertIn("workbench_plain", report["sources"])

    def test_export_pddbot_chat_messages_and_import_to_knowledge(self):
        ts = 1797700000
        self.store.upsert_chat_message("m1", "u_export", "user", "花椒怎么保存？", 0, ts)
        self.store.upsert_chat_message("m2", "u_export", "mall_cs", "花椒建议密封阴凉干燥保存。", 0, ts + 3)
        res = ce.export_chat_records(
            store=self.store,
            archive_root=self.raw_root,
            workbench_data_dir=self.tmp / "wb_missing",
            export_root=self.tmp / "exports",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "exported")
        self.assertEqual(res["records_total"], 2)
        self.assertEqual(res["sources"]["pddbot_chat_message"]["exported"], 2)
        imp = res["import"]
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["messages_inserted"], 2)
        self.assertEqual(imp["pairs_inserted"], 1)
        self.assertTrue(Path(res["export_dir"]).is_dir())
        messages = Path(res["messages_file"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(messages), 2)
        rec0 = json.loads(messages[0])
        self.assertEqual(rec0["role"], "user")
        self.assertEqual(rec0["content"], "花椒怎么保存？")
        self.assertEqual(rec0["source"], "pddbot_chat_message")
        self.assertIn("导出完成：2 条", res["feedback"])
        report = json.loads(Path(res["report_file"]).read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "exported")
        self.assertTrue(report["import"]["ok"])

    def test_parse_plain_backup_rows_and_export_without_decrypting(self):
        wb = self._wb_tree(rows=[
            "INSERT INTO message00 VALUES(101,'sess_A',0,1797700100,'buyer','买家甲',"
            "'b1','s1',0,0,'你好，在吗','','{}')",
            "INSERT INTO message00 VALUES(102,'sess_A',101,1797700105,'self','客服',"
            "'s1','b1',0,0,'在的，请问需要什么帮助','','{}')",
        ])
        res = ce.export_chat_records(
            store=self.store,
            archive_root=self.raw_root,
            workbench_data_dir=wb,
            export_root=self.tmp / "exports",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "exported")
        self.assertEqual(res["records_total"], 2)
        wb_src = res["sources"]["workbench_plain"]
        self.assertEqual(wb_src["encrypted_dbs"], 1)
        self.assertEqual(wb_src["backup_insert_count"], 2)
        self.assertEqual(wb_src["backup_message_insert_count"], 2)
        self.assertEqual(wb_src["records_exported"], 2)
        self.assertEqual(wb_src["backup_files"][0]["exported"], 2)
        rows = [json.loads(x) for x in Path(res["messages_file"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["role"] for r in rows], ["user", "mall_cs"])
        self.assertEqual(rows[0]["uid"], "sess_A")
        self.assertEqual(rows[0]["source"], "workbench_plain_backup")
        self.assertEqual(rows[0]["sender_raw"], "buyer")

    def test_schema_only_backup_reports_empty_reason(self):
        wb = self._wb_tree(schema_only=True)
        res = ce.export_chat_records(
            store=self.store,
            archive_root=self.raw_root,
            workbench_data_dir=wb,
            export_root=self.tmp / "exports",
        )
        self.assertEqual(res["status"], "empty")
        self.assertEqual(res["records_total"], 0)
        self.assertEqual(res["sources"]["workbench_plain"]["backup_insert_count"], 0)
        self.assertEqual(res["sources"]["workbench_plain"]["encrypted_dbs"], 1)
        joined = "；".join(res["empty_reasons"])
        self.assertIn("只有表结构", joined)
        self.assertIn("SQLCipher", joined)

    def test_bad_backup_does_not_block_other_sources(self):
        wb = self.tmp / "wb_bad"
        acct = wb / "acct"
        acct.mkdir(parents=True)
        (acct / "message.db-mmbak").write_bytes(b"broken-mmback")
        self.store.upsert_chat_message("m9", "u9", "user", "还能导出这条吗", 0, 1797700200)
        res = ce.export_chat_records(
            store=self.store,
            archive_root=self.raw_root,
            workbench_data_dir=wb,
            export_root=self.tmp / "exports",
        )
        self.assertEqual(res["status"], "exported")
        self.assertEqual(res["records_total"], 1)
        bad = res["sources"]["workbench_plain"]["backup_files"][0]
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["error"])

    def test_mmbak_framing_rejects_truncated_records(self):
        compressed = zlib.compress(b"\x81\x05\x00abc")
        header = b"\x00dBbAk" + struct.pack("<HII", 2, 1, len(compressed))
        p = self.tmp / "bad.db-mmbak"
        p.write_bytes(header + compressed)
        parsed = ce._parse_mmbak_file(p)
        self.assertFalse(parsed["ok"])
        self.assertIn("越界", parsed["error"])


if __name__ == "__main__":
    unittest.main()
