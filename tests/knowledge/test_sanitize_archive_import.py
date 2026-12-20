"""脱敏/归档/导入解析测试"""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from knowledge import archive as archive_mod
from knowledge import importer as importer_mod
from knowledge import service as ks
from knowledge.sanitize import (
    ImportParseError,
    has_hard_pii,
    is_noise,
    mask_pii,
    normalize_role,
    pair_messages,
    scan_risk_flags,
)
from tests.knowledge._helpers import KnowledgeTestCase


class SanitizeTest(unittest.TestCase):
    def test_mask_pii_covers_all_sensitive_kinds(self):
        raw = (
            "手机号 13800138000，身份证 11010519900307123X，订单号 260815343387718022009，"
            "卡密：AB12CD34，提取码：ab12，地址：上海市浦东新区张江路88号，"
            "网盘 https://pan.baidu.com/s/1abcDEF?pwd=ab12 和 https://example.com/a?token=SECRET&x=1"
        )
        masked = mask_pii(raw)
        for secret in ("13800138000", "11010519900307123X", "260815343387718022009",
                       "AB12CD34", "ab12", "张江路88号", "1abcDEF", "SECRET"):
            self.assertNotIn(secret, masked, f"{secret} 未脱敏")
        for keep in ("手机号", "身份证", "单号", "地址", "网盘", "example.com"):
            self.assertIn(keep, masked)
        flags = scan_risk_flags(raw)
        for f in ("phone", "id_card", "long_number", "extract_code", "address", "pan_link", "url_query"):
            self.assertIn(f, flags)
        self.assertTrue(has_hard_pii(raw))

    def test_mask_is_idempotent_and_keeps_business_text(self):
        raw = "亲，围棋课程资料约 8G 哦，百度网盘发货～ 需要的话把卡券码发到本窗口"
        self.assertEqual(mask_pii(raw), raw)
        self.assertFalse(has_hard_pii(mask_pii("手机号 13800138000")))
        # 已脱敏占位符不应再次被识别为隐私
        once = mask_pii("收货地址：上海市浦东新区张江路88号 电话 13900139000")
        self.assertNotIn("address", scan_risk_flags(once))
        self.assertNotIn("phone", scan_risk_flags(once))
        self.assertEqual(mask_pii(once), once)

    def test_noise_and_role_normalization(self):
        for t in ("你好", "在吗？", "谢谢！", "😊😊", "好的", "哈哈哈", "   ", "..."):
            self.assertTrue(is_noise(t), t)
        for t in ("围棋资料多大", "怎么核销", "有字幕吗"):
            self.assertFalse(is_noise(t), t)
        self.assertEqual(normalize_role("买家"), "user")
        self.assertEqual(normalize_role("客服"), "mall_cs")
        self.assertEqual(normalize_role("robot"), "bot")
        self.assertEqual(normalize_role("system"), "system")
        self.assertEqual(normalize_role("unknown-x"), "other")

    def test_pair_messages_stats_and_rules(self):
        records = [
            {"uid": "u1", "role": "user", "content": "你好", "ts": 1},
            {"uid": "u1", "role": "user", "content": "围棋资料多大", "ts": 2},
            {"uid": "u1", "role": "bot", "content": "自动回复", "ts": 3},
            {"uid": "u1", "role": "mall_cs", "content": "约 8G", "ts": 4},
            {"uid": "u1", "role": "user", "content": "链接失效了", "ts": 5},
            {"uid": "u2", "role": "mall_cs", "content": "您好", "ts": 6},
            {"uid": "u2", "role": "system", "content": "系统提示", "ts": 7},
            {"uid": "u2", "role": "user", "content": "在吗", "ts": 8},
        ]
        pairs, stats = pair_messages(records)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["question"], "围棋资料多大")
        self.assertEqual(pairs[0]["answer"], "约 8G")
        self.assertEqual(stats["bot_skipped"], 1)
        self.assertEqual(stats["system_skipped"], 1)
        self.assertEqual(stats["noise_dropped"], 2)
        self.assertEqual(stats["orphan_cs"], 1)
        self.assertEqual(stats["unpaired_user"], 1)


class ArchiveTest(unittest.TestCase):
    def test_append_only_copy_and_dedupe(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "raw_chats"
            arch = archive_mod.RawArchive(root)
            data = "客户：你好\n客服：您好".encode("utf-8")
            r1 = arch.archive_bytes(data, source="clipboard", original_name="../../evil/../chat.txt")
            self.assertFalse(r1["deduped"])
            p1 = Path(r1["stored_path"])
            self.assertTrue(p1.is_file())
            self.assertEqual(p1.read_bytes(), data)
            self.assertEqual(hashlib.sha256(p1.read_bytes()).hexdigest(), r1["sha256"])
            # 路径穿越被清洗
            self.assertNotIn("..", r1["relative_path"])
            self.assertIn("raw_chats", str(root))
            # 重复同字节不重复复制
            r2 = arch.archive_bytes(data, source="clipboard", original_name="chat.txt")
            self.assertTrue(r2["deduped"])
            self.assertEqual(Path(r2["stored_path"]), p1)
            self.assertEqual(len(list(root.rglob("*.*"))), 1)
            # 不同字节 -> 新文件
            r3 = arch.archive_bytes(b"other", source="clipboard", original_name="chat.txt")
            self.assertFalse(r3["deduped"])
            self.assertEqual(len([p for p in root.rglob("*") if p.is_file()]), 2)


class ImporterFormatsTest(unittest.TestCase):
    def test_json_array_and_record_aliases(self):
        data = json.dumps([
            {"uid": "u1", "sender": "买家", "text": "围棋资料多大", "time": 1767200001},
            {"uid": "u1", "sender": "客服", "text": "约 8G", "time": 1767200002},
        ], ensure_ascii=False).encode("utf-8")
        res = importer_mod.parse_records(data, filename="a.json", source="t")
        self.assertEqual(res["format"], "json")
        self.assertEqual(len(res["records"]), 2)
        self.assertEqual(res["records"][0]["role"], "user")
        self.assertEqual(res["records"][1]["role"], "mall_cs")
        self.assertEqual(res["records"][0]["ts"], 1767200001)

    def test_jsonl_with_pii_masked(self):
        lines = [
            {"uid": "u1", "role": "user", "content": "我的手机号 13800138000，围棋资料多大", "ts": 1},
            {"uid": "u1", "role": "mall_cs", "content": "约 8G", "ts": 2},
        ]
        data = "\n".join(json.dumps(x, ensure_ascii=False) for x in lines).encode("utf-8")
        res = importer_mod.parse_records(data, filename="a.jsonl", source="t")
        self.assertEqual(res["format"], "jsonl")
        self.assertNotIn("13800138000", res["records"][0]["content"])
        self.assertIn("phone", res["records"][0]["risk_flags"])

    def test_csv_with_role_column(self):
        data = "uid,role,content,ts\nu1,user,瑜伽课程资料多大,1767200001\nu1,mall_cs,大约20G,1767200002\n".encode("utf-8")
        res = importer_mod.parse_records(data, filename="a.csv", source="t")
        self.assertEqual(res["format"], "csv")
        self.assertEqual([r["role"] for r in res["records"]], ["user", "mall_cs"])

    def test_csv_question_answer_shape(self):
        data = "question,answer\n怎么核销,把卡券码发到本窗口\n".encode("utf-8")
        res = importer_mod.parse_records(data, filename="qa.csv", source="t")
        self.assertEqual(len(res["records"]), 2)
        self.assertEqual(res["records"][0]["role"], "user")
        self.assertEqual(res["records"][1]["role"], "mall_cs")

    def test_txt_labeled_with_time_and_multiline(self):
        text = (
            "[2026-01-02 10:00:00] 客户：围棋资料多大？\n"
            "客服：约 8G\n"
            "百度网盘发货\n"
            "客户：好的谢谢\n"
        )
        res = importer_mod.parse_records(text.encode("utf-8"), filename="chat.txt", source="t")
        self.assertEqual(res["format"], "txt")
        recs = res["records"]
        self.assertEqual([r["role"] for r in recs], ["user", "mall_cs", "user"])
        self.assertIn("百度网盘发货", recs[1]["content"])
        self.assertIsNotNone(recs[0]["ts"])

    def test_txt_unlabeled_is_user_only_no_fabricated_roles(self):
        text = "我想问一下围棋课程\n请问资料多大"
        res = importer_mod.parse_records(text.encode("utf-8"), filename="note.txt", source="t")
        self.assertTrue(all(r["role"] == "user" for r in res["records"]))

    def test_chat_list_nested_json(self):
        obj = {
            "data": {
                "list": [
                    {
                        "uid": "buyer_x",
                        "messages": [
                            {"msg_id": "m1", "from_uid": "buyer_x", "content": "有围棋课吗", "ts": 100},
                            {"msg_id": "m2", "from_uid": "cs_1", "content": "有的亲", "ts": 101},
                        ],
                    }
                ]
            }
        }
        res = importer_mod.parse_records(json.dumps(obj, ensure_ascii=False).encode("utf-8"), filename="chatlist.json", source="t")
        recs = res["records"]
        self.assertEqual(len(recs), 2)
        self.assertEqual([r["role"] for r in recs], ["user", "mall_cs"])
        self.assertTrue(all(r["uid"] == "buyer_x" for r in recs))

    def test_errors_are_clear(self):
        with self.assertRaises(ImportParseError):
            importer_mod.parse_records(b"", filename="empty.json")
        with self.assertRaises(ImportParseError) as cm:
            importer_mod.parse_records(b"{bad json", filename="bad.json", source="t")
        self.assertIn("JSON", str(cm.exception))
        with self.assertRaises(ImportParseError):
            importer_mod.parse_records(b"a,b\n1,2\n", filename="x.csv", source="t")
        with self.assertRaises(ImportParseError):
            importer_mod.parse_records(b"{}", filename="x.json", source="t")
        with self.assertRaises(ImportParseError):
            importer_mod.parse_records(b"x", fmt="xml")


class ImportPipelineTest(KnowledgeTestCase):
    def _sample_chat(self, *, n_extra: int = 0) -> bytes:
        rows = [
            {"uid": "u1", "role": "user", "content": "围棋资料多大？我手机 13800138000", "ts": 1767200001},
            {"uid": "u1", "role": "mall_cs", "content": "围棋资料大约 8G 哦", "ts": 1767200002},
            {"uid": "u1", "role": "bot", "content": "bot 自动回复", "ts": 1767200003},
            {"uid": "u1", "role": "user", "content": "谢谢", "ts": 1767200004},
            {"uid": "u2", "role": "user", "content": "什么网盘 提取码：ab12", "ts": 1767200005},
            {"uid": "u2", "role": "mall_cs", "content": "百度网盘哦", "ts": 1767200006},
        ]
        for i in range(n_extra):
            rows.append({"uid": f"u{i + 10}", "role": "user", "content": f"问题{i}", "ts": 1767201000 + i})
            rows.append({"uid": f"u{i + 10}", "role": "mall_cs", "content": f"答复{i}", "ts": 1767201001 + i})
        return json.dumps(rows, ensure_ascii=False).encode("utf-8")

    def test_import_archives_raw_masks_derived_and_is_idempotent(self):
        src_path = self.tmp / "user_export.json"
        data = self._sample_chat()
        src_path.write_bytes(data)
        src_hash_before = hashlib.sha256(src_path.read_bytes()).hexdigest()

        r1 = ks.import_file(src_path, store=self.store, archive_root=self.raw_root)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["sha256"], src_hash_before)
        self.assertTrue(r1["raw_created"])
        # 用户源文件未被修改
        self.assertEqual(hashlib.sha256(src_path.read_bytes()).hexdigest(), src_hash_before)
        self.assertEqual(src_path.read_bytes(), data)
        # 归档副本字节一致
        archived = Path(r1["stored_path"])
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.read_bytes(), data)
        self.assertEqual(hashlib.sha256(archived.read_bytes()).hexdigest(), src_hash_before)
        self.assertTrue(r1["relative_path"].startswith("file_json/"))
        # 原始归档包含未脱敏原文（唯一允许位置）
        self.assertIn("13800138000", archived.read_text(encoding="utf-8"))
        # 派生表全部脱敏
        for m in self.store.list_knowledge_messages():
            self.assertNotIn("13800138000", m["content"])
            self.assertNotIn("ab12", m["content"])
        for p in self.store.list_knowledge_pairs():
            self.assertNotIn("13800138000", p["question"])
            self.assertNotIn("ab12", p["question"])
        self.assertGreaterEqual(r1["messages_inserted"], 4)
        self.assertEqual(r1["pairs_inserted"], 2)
        self.assertEqual(r1["dropped"]["bot_skipped"], 1)
        self.assertEqual(r1["dropped"]["noise_dropped"], 1)
        self.assertGreaterEqual(r1["risk_flags"].get("phone", 0), 1)

        # 重复导入同一文件：不新增归档、不新增派生
        r2 = ks.import_file(src_path, store=self.store, archive_root=self.raw_root)
        self.assertFalse(r2["raw_created"])
        self.assertTrue(r2["raw_deduped"])
        self.assertEqual(r2["stored_path"], r1["stored_path"])
        self.assertEqual(r2["messages_inserted"], 0)
        self.assertEqual(r2["pairs_inserted"], 0)
        self.assertEqual(len(list(self.raw_root.rglob("*.*"))), 1)
        self.assertEqual(len(self.store.list_raw_documents()), 1)
        self.assertEqual(len(self.store.list_knowledge_pairs()), 2)

    def test_import_same_bytes_different_source_still_dedupes_raw(self):
        data = self._sample_chat()
        r1 = ks.import_raw_bytes(data, source="a", original_name="x.json", store=self.store, archive_root=self.raw_root)
        r2 = ks.import_raw_bytes(data, source="b", original_name="y.json", store=self.store, archive_root=self.raw_root)
        self.assertFalse(r2["raw_created"])
        self.assertEqual(r1["stored_path"], r2["stored_path"])
        self.assertEqual(r2["messages_inserted"], 0)
        self.assertEqual(r2["pairs_inserted"], 0)

    def test_import_text_clipboard_qa(self):
        text = "问：怎么核销卡密？\n答：把卡券码发到本窗口即可，核销后马上发资料～"
        r = ks.import_text(text, store=self.store, archive_root=self.raw_root)
        self.assertTrue(r["ok"])
        self.assertEqual(r["format"], "txt")
        self.assertEqual(r["pairs_inserted"], 1)
        pair = self.store.list_knowledge_pairs()[0]
        self.assertEqual(pair["question"], "怎么核销卡密？")
        self.assertIn("卡券码", pair["answer"])

    def test_import_chat_messages_exports_immutable_jsonl_snapshot(self):
        self.store.upsert_chat_message("m1", "uidA", "user", "围棋资料多大 13900139000", ts=1767300001)
        self.store.upsert_chat_message("m2", "uidA", "mall_cs", "约 8G", ts=1767300002)
        self.store.upsert_chat_message("m3", "uidB", "user", "瑜伽资料多大", ts=1767300003)
        before = [dict(r) for r in self.store._query("SELECT * FROM chat_message ORDER BY msg_id")]
        r = ks.import_chat_messages(store=self.store, uid="uidA", archive_root=self.raw_root)
        self.assertEqual(r["exported_rows"], 2)
        self.assertEqual(r["pairs_inserted"], 1)
        snap = Path(r["stored_path"])
        self.assertTrue(snap.is_file())
        self.assertIn(".jsonl", snap.name)
        text = snap.read_text(encoding="utf-8")
        self.assertIn("13900139000", text)  # 原始快照保留原文（不可变归档内）
        first_hash = hashlib.sha256(snap.read_bytes()).hexdigest()
        # 源表未变
        after = [dict(r) for r in self.store._query("SELECT * FROM chat_message ORDER BY msg_id")]
        self.assertEqual(before, after)
        # 同一内容再次导出（相同 uid）→ 不新增归档，派生幂等
        r2 = ks.import_chat_messages(store=self.store, uid="uidA", archive_root=self.raw_root)
        self.assertFalse(r2["raw_created"])
        self.assertEqual(r2["pairs_inserted"], 0)
        files = [p for p in self.raw_root.rglob("*") if p.is_file()]
        self.assertEqual(len(files), 1)
        self.assertEqual(hashlib.sha256(snap.read_bytes()).hexdigest(), first_hash)

    def test_import_chat_messages_filters_and_empty(self):
        self.store.upsert_chat_message("m1", "uidA", "user", "问题一", ts=100)
        self.store.upsert_chat_message("m2", "uidA", "mall_cs", "答复一", ts=200)
        self.store.upsert_chat_message("m3", "uidA", "user", "问题二", ts=300)
        self.store.upsert_chat_message("m4", "uidA", "mall_cs", "答复二", ts=400)
        r = ks.import_chat_messages(store=self.store, uid="uidA", ts_from=200, ts_to=400, archive_root=self.raw_root)
        self.assertEqual(r["exported_rows"], 3)
        self.assertEqual(r["pairs_inserted"], 1)
        empty = ks.import_chat_messages(store=self.store, uid="no_such_uid", archive_root=self.raw_root)
        self.assertEqual(empty["rows_total"], 0)
        self.assertIsNone(empty["raw"])

    def test_file_import_errors(self):
        with self.assertRaises(ImportParseError):
            ks.import_file(self.tmp / "missing.json", store=self.store, archive_root=self.raw_root)
        bad = self.tmp / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ImportParseError):
            ks.import_file(bad, store=self.store, archive_root=self.raw_root)


if __name__ == "__main__":
    unittest.main()
