"""tests/knowledge 共享测试辅助：临时 DB + 临时 raw_chats，绝不触碰真实数据。"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from core import store as store_mod
from core.store import Store


def make_store_at(db_path: Path) -> Store:
    return Store(db_path)


class KnowledgeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="pddbot_kt_")
        self.tmp = Path(self._tmpdir.name)
        self.db_path = self.tmp / "db" / "pddbot_test.db"
        self.raw_root = self.tmp / "raw_chats"
        self.store = Store(self.db_path)
        self._old_default = store_mod._default
        store_mod._default = self.store

    def tearDown(self) -> None:
        store_mod._default = self._old_default
        try:
            self.store._conn.close()
        except Exception:
            pass
        self._tmpdir.cleanup()


def add_category(store: Store, key: str, *, name: str | None = None,
                 aliases: list[str] | None = None, keywords: list[str] | None = None,
                 status: str = "approved", **extra: Any) -> int:
    item = {
        "category_key": key,
        "name": name or key,
        "aliases": aliases if aliases is not None else [key],
        "keywords": keywords if keywords is not None else [key],
        "status": status,
        "source": "test",
        "confidence": 0.9,
    }
    item.update(extra)
    cat_id, _ = store.insert_product_category(item)
    return cat_id


def add_product(store: Store, *, product_key: str, category_key: str, title: str,
                aliases: list[str] | None = None, keywords: list[str] | None = None,
                attributes: dict[str, Any] | None = None, status: str = "approved",
                ensure_category: bool = True) -> int:
    if ensure_category and category_key:
        add_category(store, category_key)
    pid, _ = store.insert_product_profile({
        "product_key": product_key,
        "category_key": category_key,
        "title": title,
        "aliases": aliases or [],
        "keywords": keywords or [],
        "attributes": attributes or {},
        "status": status,
        "source": "test",
        "confidence": 0.9,
    })
    return pid


def add_entry(store: Store, *, question: str, answer: str,
              category_key: str = "", product_key: str = "", intent_key: str = "",
              keywords: list[str] | None = None, negative_keywords: list[str] | None = None,
              status: str = "approved", priority: int = 0,
              variants: list[str] | None = None, playbook_extra: dict[str, Any] | None = None,
              source: str = "test") -> int:
    pb: dict[str, Any] = {"answer": answer}
    if playbook_extra:
        pb.update(playbook_extra)
    item = {
        "category_key": category_key,
        "product_key": product_key,
        "intent_key": intent_key,
        "question_variants": variants or [question],
        "answer_playbook": pb,
        "keywords": keywords or [],
        "negative_keywords": negative_keywords or [],
        "priority": priority,
        "confidence": 0.8,
        "source": source,
        "status": status,
    }
    eid, _ = store.insert_corpus_entry(item)
    return eid


def write_json(path: Path, obj: Any) -> Path:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path
