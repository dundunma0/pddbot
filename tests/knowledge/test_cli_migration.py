"""旧库迁移幂等 / CLI 冒烟 / 离线演示脚本测试"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.store import Store
from tests.knowledge._helpers import KnowledgeTestCase

ROOT = Path(__file__).resolve().parents[2]


def _load_cli():
    path = ROOT / "scripts" / "knowledge_cli.py"
    spec = importlib.util.spec_from_file_location("knowledge_cli_testmod", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class LegacyMigrationTest(unittest.TestCase):
    def _make_legacy_db(self, path: Path) -> None:
        conn = sqlite3.connect(str(path))
        conn.executescript(
            """
            CREATE TABLE catalog_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_type TEXT NOT NULL,
                match_value TEXT NOT NULL,
                title TEXT,
                url TEXT,
                pwd TEXT,
                extra_text TEXT,
                updated_at INTEGER,
                UNIQUE(match_type, match_value)
            );
            CREATE TABLE qa_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT NOT NULL,
                answer TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER,
                updated_at INTEGER
            );
            CREATE TABLE chat_message (
                msg_id TEXT PRIMARY KEY,
                uid TEXT NOT NULL,
                role TEXT NOT NULL,
                msg_type INTEGER,
                content TEXT,
                ts INTEGER,
                raw_json TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO catalog_item(match_type, match_value, title, url, pwd, extra_text, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("goods_id", "555", "旧课程资料", "https://pan.baidu.com/s/1legacyOld", "abcd", "额外说明", 1700000000),
        )
        conn.execute(
            "INSERT INTO qa_item(question, answer, enabled, created_at, updated_at) VALUES(?,?,?,?,?)",
            ("怎么核销", "把卡券码发到本窗口", 1, 1700000000, 1700000000),
        )
        conn.execute(
            "INSERT INTO chat_message(msg_id, uid, role, msg_type, content, ts, raw_json) VALUES(?,?,?,?,?,?,?)",
            ("old_m1", "old_u1", "user", 0, "旧消息", 1700000000, "{}"),
        )
        conn.commit()
        conn.close()

    def test_legacy_db_migration_idempotent_and_preserves_data(self):
        with tempfile.TemporaryDirectory(prefix="pddbot_legacy_") as td:
            db = Path(td) / "legacy.db"
            self._make_legacy_db(db)
            store = Store(db)
            try:
                # 旧表数据保留 + legacy catalog 迁移成 share_body
                cat = [dict(r) for r in store._query("SELECT * FROM catalog_item")]
                self.assertEqual(len(cat), 1)
                self.assertIn("旧课程资料", cat[0]["share_body"])
                self.assertIn("1legacyOld", cat[0]["share_body"])
                self.assertIn("pwd=abcd", cat[0]["share_body"])
                self.assertEqual(cat[0]["product_key"], "555")
                qa = [dict(r) for r in store._query("SELECT * FROM qa_item")]
                self.assertEqual(len(qa), 1)
                self.assertEqual(qa[0]["answer"], "把卡券码发到本窗口")
                chat = [dict(r) for r in store._query("SELECT * FROM chat_message")]
                self.assertEqual(len(chat), 1)
                # 自动创建草稿 product_profile（关联 catalog_item，不覆盖旧表）
                profiles = store.list_product_profiles()
                self.assertEqual(len(profiles), 1)
                p = profiles[0]
                self.assertEqual(p["product_key"], "555")
                self.assertEqual(p["status"], "pending")
                self.assertEqual(p["catalog_item_id"], int(cat[0]["id"]))
                self.assertEqual(p["title"], "旧课程资料")
                self.assertEqual(p["attributes"]["pan_type"]["value"], "百度网盘")
                self.assertEqual(p["attributes"]["deliver_method"]["value"], "网盘发货")
                self.assertEqual(p["attributes"]["pan_type"]["status"], "inferred")
                self.assertIn("catalog_item:1", p["source_refs"])
                # 知识库表存在且为空（除迁移草稿）
                self.assertEqual(len(store.list_corpus_entries()), 0)
                self.assertEqual(len(store.list_raw_documents()), 0)
            finally:
                store._conn.close()

            # 二次打开与显式重复迁移均幂等，不破坏数据、不重复创建
            for _ in range(2):
                store2 = Store(db)
                try:
                    self.assertEqual(len(store2.list_product_profiles()), 1)
                    self.assertEqual(len(store2.list_catalog_items()), 1)
                    self.assertEqual(len(store2._query("SELECT * FROM qa_item")), 1)
                    store2._migrate_knowledge()
                    self.assertEqual(len(store2.list_product_profiles()), 1)
                finally:
                    store2._conn.close()

            # 迁移后新写入 catalog_item 同样自动关联草稿 profile
            store3 = Store(db)
            try:
                store3.upsert_catalog_item(
                    match_type="goods_id", match_value="556",
                    share_body="我用夸克网盘分享了「新瑜伽课」\n链接：https://pan.quark.cn/s/xnew",
                    description="新瑜伽课视频",
                )
                self.assertEqual(len(store3.list_product_profiles()), 2)
                cat2 = [c for c in store3.list_catalog_items() if c["match_value"] == "556"][0]
                self.assertEqual(cat2["product_key"], "556")
            finally:
                store3._conn.close()


class CliSmokeTest(KnowledgeTestCase):
    def _run(self, *args: str) -> tuple[int, dict]:
        cli = _load_cli()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--db", str(self.db_path), "--raw-dir", str(self.raw_root), *args])
        text = buf.getvalue().strip()
        try:
            return code, json.loads(text)
        except Exception:
            self.fail(f"CLI 输出非 JSON: {text[:400]}")

    def test_cli_pipeline(self):
        chat = self.tmp / "chat.json"
        chat.write_text(json.dumps([
            {"uid": "u_cli", "role": "user", "content": "怎么核销卡密？", "ts": 1767200001},
            {"uid": "u_cli", "role": "mall_cs", "content": "把卡券码发到本窗口即可", "ts": 1767200002},
        ], ensure_ascii=False), encoding="utf-8")

        code, out = self._run("import-file", str(chat), "--source", "cli_test")
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["pairs_inserted"], 1)
        self.assertTrue(out["relative_path"].startswith("cli_test/"))

        code, out = self._run("generate-corpus")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(out["entries_created"], 1)

        code, out = self._run("list-corpus", "--status", "pending")
        self.assertEqual(code, 0)
        items = out["items"]
        redeem = [e for e in items if e["intent_key"] == "redeem_guide"]
        self.assertEqual(len(redeem), 1)
        eid = redeem[0]["id"]

        code, out = self._run("preview", "怎么核销")
        self.assertEqual(code, 0)
        self.assertNotIn("把卡券码发到本窗口即可", out["context"])  # 未审核不注入

        code, out = self._run("review-corpus", str(eid), "approve", "--by", "cli_qa")
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["item"]["status"], "approved")

        code, out = self._run("preview", "怎么核销")
        self.assertEqual(code, 0)
        self.assertIn("把卡券码发到本窗口即可", out["context"])
        self.assertIn("仅人工已审核", out["context"])

        pack_file = self.tmp / "export" / "pack.json"
        code, out = self._run("corpus-export", str(pack_file), "--format", "json", "--pack-key", "cli_pack")
        self.assertEqual(code, 0)
        self.assertTrue(pack_file.is_file())
        obj = json.loads(pack_file.read_text(encoding="utf-8"))
        self.assertEqual(obj["schema_version"], "2.0")
        self.assertEqual(obj["pack"]["pack_key"], "cli_pack")

        code, out = self._run("corpus-import", str(pack_file), "--conflict-policy", "skip")
        self.assertEqual(code, 0)
        self.assertEqual(out["total_created"], 0)
        self.assertGreaterEqual(out["duplicates"], 1)

        code, out = self._run("policy", "我要退款")
        self.assertEqual(code, 0)
        self.assertEqual(out["category"], "escalate")
        self.assertTrue(out["requires_handoff"])

        code, out = self._run("stats")
        self.assertEqual(code, 0)
        self.assertEqual(out["pairs"], 1)
        self.assertEqual(out["raw_documents"], 1)
        self.assertGreaterEqual(out["corpus"]["approved"], 1)

        code, out = self._run("api-clues")
        self.assertEqual(code, 0)
        self.assertIn("disclaimer", out)

    def test_cli_error_returns_code_1_json(self):
        code, out = self._run("import-file", str(self.tmp / "not_exists.json"))
        self.assertEqual(code, 1)
        self.assertFalse(out["ok"])
        self.assertIn("error", out)

    def test_cli_policy_pack_and_adjudicate_offline(self):
        code, out = self._run("seed-packs", "--status", "pending")
        self.assertEqual(code, 0)
        self.assertEqual(out["categories_created"], 3)
        self.assertEqual(out["rules_created"], 11)
        code, out = self._run("list-policy", "--scope", "category")
        self.assertEqual(code, 0)
        items = out["items"]
        self.assertEqual(len(items), 11)
        hj = [x for x in items if x["rule_id"] == "pack_huajiao_spoilage"][0]
        # 未审核不生效
        code, p0 = self._run("policy", "花椒有点受潮了", "--category-key", "花椒", "--fulfillment", "physical")
        self.assertEqual(p0["category"], "allow")
        code, rev = self._run("review-policy", str(hj["id"]), "approve", "--by", "cli")
        self.assertEqual(code, 0)
        self.assertEqual(rev["item"]["status"], "approved")
        code, p1 = self._run("policy", "花椒有点受潮了", "--category-key", "花椒", "--fulfillment", "physical")
        self.assertEqual(p1["category"], "escalate")
        self.assertIn("pack_huajiao_spoilage", p1["matched_rules"])
        # 其它品类同句不命中花椒规则
        code, p2 = self._run("policy", "花椒有点受潮了", "--category-key", "电器", "--fulfillment", "physical")
        self.assertEqual(p2["category"], "allow")
        # 启停
        code, off = self._run("enable-policy", str(hj["id"]))
        self.assertEqual(code, 0)
        self.assertFalse(off["item"]["enabled"])
        code, p3 = self._run("policy", "花椒有点受潮了", "--category-key", "花椒", "--fulfillment", "physical")
        self.assertEqual(p3["category"], "allow")
        code, on = self._run("enable-policy", str(hj["id"]), "--on")
        self.assertTrue(on["item"]["enabled"])
        # legacy 仅 legacy 履约
        code, pl = self._run("policy", "把网盘链接发我", "--redeemed", "no", "--fulfillment", "physical")
        self.assertEqual(pl["category"], "allow")
        code, pl2 = self._run("policy", "把网盘链接发我", "--redeemed", "no", "--fulfillment", "legacy_digital_card")
        self.assertEqual(pl2["category"], "review")
        self.assertIn("unredeemed_share_request", pl2["matched_rules"])
        # 规则包导出/导入
        out_file = self.tmp / "policy_pack.json"
        code, ex = self._run("policy-export", str(out_file), "--format", "json", "--scope", "category")
        self.assertEqual(code, 0)
        self.assertTrue(out_file.is_file())
        code, im = self._run("policy-import", str(out_file), "--status", "pending")
        self.assertEqual(code, 0)
        self.assertEqual(im["created"], 0)
        self.assertEqual(im["duplicates"], 11)
        # 仲裁离线 fallback
        code, adj = self._run("adjudicate", "花椒有点受潮了", "--category-key", "花椒", "--fulfillment", "physical", "--offline")
        self.assertEqual(code, 0)
        self.assertEqual(adj["action"], "escalate")
        self.assertTrue(adj["fallback"])
        self.assertFalse(adj["llm_used"])
        code, adj2 = self._run("adjudicate", "我要退款", "--offline", "--record")
        self.assertEqual(adj2["action"], "escalate")
        self.assertIsNone(adj2["recorded_rule_id"])


class DemoScriptTest(unittest.TestCase):
    def test_demo_runs_offline_and_does_not_touch_real_db(self):
        real_db = ROOT / "db" / "pddbot.db"
        real_raw = ROOT / "raw_chats"
        before = None
        if real_db.is_file():
            st = real_db.stat()
            before = (st.st_size, st.st_mtime_ns)
        real_raw_existed = real_raw.exists()
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "knowledge_demo.py"), "--json"],
            cwd=str(ROOT), capture_output=True, timeout=180,
        )
        stdout = proc.stdout.decode("utf-8", errors="replace")
        stderr = proc.stderr.decode("utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, f"demo 退出码 {proc.returncode}\n{stderr[-1200:]}")
        self.assertIn("演示完成", stdout)
        self.assertIn("dedup_ok=True", stdout)
        self.assertIn("SUMMARY_JSON=", stdout)
        self.assertIn("api_clues=", stdout)
        # 真实 DB 与真实 raw 目录未被写入
        if before is not None:
            st2 = real_db.stat()
            self.assertEqual((st2.st_size, st2.st_mtime_ns), before, "演示不得修改真实 db/pddbot.db")
        if not real_raw_existed:
            self.assertFalse(real_raw.exists(), "演示不得在项目根创建真实 raw_chats")


if __name__ == "__main__":
    unittest.main()
