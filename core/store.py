"""本地状态持久化（SQLite）

核心表（详见 md/architecture.md §5）：
    conv_state / order_state / card_code / action_log / settings / …
    catalog_item（商品资料映射：share_body + 可选 product_url/description）、qa_item（店铺 QA；可绑定 catalog_id 做按商品问答）等。

所有方法都是同步阻塞，单进程使用够了。多线程访问时 sqlite 自带锁。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from core import config

# 与 tools.catalog.extract_share_url 保持同构（勿互相 import，避免环依赖）
_CATALOG_PAN_LINK_RE = re.compile(
    r"https?://(?:"
    r"pan\.baidu\.com/s/[a-zA-Z0-9_-]+|"
    r"pan\.quark\.cn/s/[a-zA-Z0-9_-]+|"
    r"(?:www\.)?(?:alipan|aliyundrive)\.com/s/[a-zA-Z0-9_-]+|"
    r"pan\.xunlei\.com/s/[a-zA-Z0-9_-]+|"
    r"(?:www\.)?123pan\.com/s/[a-zA-Z0-9_-]+"
    r")(?:\?[^\s]*)?",
    re.IGNORECASE,
)
_CATALOG_ANY_HTTPS_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def _catalog_extract_pan_url(sb: str) -> str:
    """从 share_body 中抽出第一条网盘/资料链接（迁移回填用）。"""
    t = (sb or "").strip()
    if not t:
        return ""
    m = _CATALOG_PAN_LINK_RE.search(t)
    if m:
        return m.group(0).rstrip(".,;，。）)")
    m2 = _CATALOG_ANY_HTTPS_RE.search(t)
    return m2.group(0).rstrip(".,;，。）)") if m2 else ""


def _legacy_catalog_row_to_share_body(rd: dict[str, Any]) -> str:
    """旧版 catalog_item（title/url/pwd/extra/share_body）合并为一段发给客户的全文。"""
    sb = (rd.get("share_body") or "").strip()
    if sb:
        ex = (rd.get("extra_text") or "").strip()
        if ex and ex not in sb:
            return sb + "\n" + ex
        return sb
    title = (rd.get("title") or "").strip()
    url = (rd.get("url") or "").strip()
    pwd = (rd.get("pwd") or "").strip()
    extra = (rd.get("extra_text") or "").strip()
    if url:
        link = url.rstrip()
        if pwd and "pwd=" not in link:
            sep = "&" if "?" in link else "?"
            link = f"{link}{sep}pwd={pwd}"
        body = (
            "通过百度网盘分享的文件：" + title + "\n"
            "链接：" + link + "\n"
            "复制这段内容打开「百度网盘APP 即可获取」"
        )
    elif title:
        body = (
            "通过百度网盘分享的文件：" + title + "\n"
            "复制这段内容打开「百度网盘APP 即可获取」"
        )
    else:
        body = ""
    if extra:
        body = (body + "\n" + extra) if body else extra
    return body.strip()


_DDL = """
CREATE TABLE IF NOT EXISTS conv_state (
    uid             TEXT PRIMARY KEY,
    last_msg_id     TEXT,
    last_active_ts  INTEGER,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS order_state (
    order_sn        TEXT PRIMARY KEY,
    uid             TEXT,
    goods_id        TEXT,
    sku_id          TEXT,
    goods_name      TEXT,
    pay_status      INTEGER,
    guide_sent_at   INTEGER,
    redeemed_at     INTEGER,
    delivered_at    INTEGER,
    delivered_url   TEXT,
    raw_json        TEXT
);
CREATE INDEX IF NOT EXISTS ix_order_uid ON order_state(uid);

CREATE TABLE IF NOT EXISTS card_code (
    code            TEXT PRIMARY KEY,
    uid             TEXT,
    order_sn        TEXT,
    submitted_at    INTEGER,
    succeeded_at    INTEGER,
    error_msg       TEXT
);

CREATE TABLE IF NOT EXISTS action_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    uid             TEXT,
    stage           TEXT,
    tool            TEXT,
    payload         TEXT,
    success         INTEGER,
    error_msg       TEXT,
    ts              INTEGER
);
CREATE INDEX IF NOT EXISTS ix_log_uid ON action_log(uid);
CREATE INDEX IF NOT EXISTS ix_log_ts ON action_log(ts);

-- GUI 全局配置（key/value），优先级高于 .env
CREATE TABLE IF NOT EXISTS settings (
    key             TEXT PRIMARY KEY,
    value           TEXT,
    updated_at      INTEGER
);

-- 每个 stage 的回复模式
-- mode: 'auto'(走 LLM) | 'template'(固定模板)
CREATE TABLE IF NOT EXISTS stage_config (
    stage           TEXT PRIMARY KEY,
    mode            TEXT NOT NULL DEFAULT 'auto',
    template        TEXT,
    updated_at      INTEGER
);

-- 完整聊天历史（GUI 会话页 + LLM 上下文复用）
-- role: 'user'(客户) | 'mall_cs'(人工客服) | 'bot'(本程序自动回复)
CREATE TABLE IF NOT EXISTS chat_message (
    msg_id          TEXT PRIMARY KEY,
    uid             TEXT NOT NULL,
    role            TEXT NOT NULL,
    msg_type        INTEGER,
    content         TEXT,
    ts              INTEGER,
    raw_json        TEXT
);
CREATE INDEX IF NOT EXISTS ix_chat_uid_ts ON chat_message(uid, ts);

-- 商品 → 资料全文（百度网盘复制出来的整段话术）
-- match_type: 'goods_id' | 'sku_id' | 'keyword'
-- match_value:  goodsId / skuId / 关键字逗号串(如"散打,S022")
CREATE TABLE IF NOT EXISTS catalog_item (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    match_type      TEXT NOT NULL,
    match_value     TEXT NOT NULL,
    share_body        TEXT NOT NULL DEFAULT '',
    product_url       TEXT NOT NULL DEFAULT '',
    description       TEXT NOT NULL DEFAULT '',
    updated_at      INTEGER,
    UNIQUE(match_type, match_value)
);
CREATE INDEX IF NOT EXISTS ix_catalog_match ON catalog_item(match_type);

-- 店铺 QA：人工维护的标准问答；enabled=1 且答复非空时注入每次 LLM 用户消息
CREATE TABLE IF NOT EXISTS qa_item (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    question        TEXT NOT NULL,
    answer          TEXT NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    catalog_id      INTEGER,
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_qa_enabled ON qa_item(enabled);

-- ================= 知识库（knowledge 包） =================
-- 分层：raw(归档清单) → import/message(脱敏暂存) → pair(配对) →
--       corpus_pack/intent/entry + product_category/profile(草稿→审核) → 运行时注入(仅 approved)

CREATE TABLE IF NOT EXISTS knowledge_raw_document (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256          TEXT NOT NULL UNIQUE,
    source          TEXT NOT NULL DEFAULT '',
    original_name   TEXT NOT NULL DEFAULT '',
    stored_path     TEXT NOT NULL DEFAULT '',
    byte_size       INTEGER NOT NULL DEFAULT 0,
    imported_at     INTEGER,
    row_count       INTEGER NOT NULL DEFAULT 0,
    format          TEXT NOT NULL DEFAULT '',
    note            TEXT
);

CREATE TABLE IF NOT EXISTS knowledge_import (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_document_id INTEGER,
    sha256          TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '',
    format          TEXT NOT NULL DEFAULT '',
    original_name   TEXT NOT NULL DEFAULT '',
    imported_at     INTEGER,
    total_rows      INTEGER NOT NULL DEFAULT 0,
    accepted_rows   INTEGER NOT NULL DEFAULT 0,
    messages_inserted INTEGER NOT NULL DEFAULT 0,
    pairs_inserted  INTEGER NOT NULL DEFAULT 0,
    duplicates      INTEGER NOT NULL DEFAULT 0,
    dropped         INTEGER NOT NULL DEFAULT 0,
    stats_json      TEXT
);

CREATE TABLE IF NOT EXISTS knowledge_message (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id       INTEGER,
    dedupe_key      TEXT NOT NULL UNIQUE,
    uid             TEXT NOT NULL DEFAULT '',
    role            TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL DEFAULT '',
    ts              INTEGER,
    msg_id          TEXT NOT NULL DEFAULT '',
    session_id      TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '',
    risk_flags      TEXT NOT NULL DEFAULT '[]',
    created_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_km_uid_ts ON knowledge_message(uid, ts);

CREATE TABLE IF NOT EXISTS knowledge_pair (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key      TEXT NOT NULL UNIQUE,
    import_id       INTEGER,
    uid             TEXT NOT NULL DEFAULT '',
    question        TEXT NOT NULL DEFAULT '',
    answer          TEXT NOT NULL DEFAULT '',
    category_key    TEXT NOT NULL DEFAULT '',
    product_key     TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '',
    confidence      REAL NOT NULL DEFAULT 0.0,
    risk_flags      TEXT NOT NULL DEFAULT '[]',
    created_at      INTEGER
);

-- 商品类别树（category_key 唯一；parent_key 可空）
CREATE TABLE IF NOT EXISTS product_category (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    category_key    TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL DEFAULT '',
    aliases         TEXT NOT NULL DEFAULT '[]',
    keywords        TEXT NOT NULL DEFAULT '[]',
    attribute_schema TEXT NOT NULL DEFAULT '[]',
    parent_key      TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending',
    source          TEXT NOT NULL DEFAULT '',
    source_refs     TEXT NOT NULL DEFAULT '[]',
    confidence      REAL NOT NULL DEFAULT 0.0,
    reviewed_by     TEXT NOT NULL DEFAULT '',
    reviewed_at     INTEGER,
    review_note     TEXT NOT NULL DEFAULT '',
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pc_status ON product_category(status);

-- 商品知识（属性库：attributes JSON，每项含 value/status/evidence/source_refs/confidence）
CREATE TABLE IF NOT EXISTS product_profile (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key      TEXT NOT NULL UNIQUE,
    product_key     TEXT NOT NULL DEFAULT '',
    category_key    TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    aliases         TEXT NOT NULL DEFAULT '[]',
    keywords        TEXT NOT NULL DEFAULT '[]',
    summary         TEXT NOT NULL DEFAULT '',
    selling_points  TEXT NOT NULL DEFAULT '[]',
    attributes      TEXT NOT NULL DEFAULT '{}',
    constraints     TEXT NOT NULL DEFAULT '[]',
    related_resources TEXT NOT NULL DEFAULT '[]',
    source          TEXT NOT NULL DEFAULT '',
    source_refs     TEXT NOT NULL DEFAULT '[]',
    confidence      REAL NOT NULL DEFAULT 0.0,
    risk_flags      TEXT NOT NULL DEFAULT '[]',
    status          TEXT NOT NULL DEFAULT 'pending',
    version         INTEGER NOT NULL DEFAULT 1,
    data_origin     TEXT NOT NULL DEFAULT 'real',
    loaded          INTEGER NOT NULL DEFAULT 1,
    catalog_item_id INTEGER,
    reviewed_by     TEXT NOT NULL DEFAULT '',
    reviewed_at     INTEGER,
    review_note     TEXT NOT NULL DEFAULT '',
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pp_status ON product_profile(status);
CREATE INDEX IF NOT EXISTS ix_pp_category ON product_profile(category_key, product_key);

-- 版本化语料包
CREATE TABLE IF NOT EXISTS corpus_pack (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    pack_key        TEXT NOT NULL DEFAULT '',
    name            TEXT NOT NULL DEFAULT '',
    version         TEXT NOT NULL DEFAULT '1.0',
    schema_version  TEXT NOT NULL DEFAULT '2.0',
    description     TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'imported',
    source          TEXT NOT NULL DEFAULT '',
    imported_at     INTEGER,
    imported_by     TEXT NOT NULL DEFAULT '',
    counts_json     TEXT NOT NULL DEFAULT '{}',
    conflicts_json  TEXT NOT NULL DEFAULT '[]',
    meta_json       TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_cpack_key ON corpus_pack(pack_key, version);

-- 语料意图（intent_key 在同一 category 下唯一；category_key='' 为全店通用意图）
CREATE TABLE IF NOT EXISTS corpus_intent (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key      TEXT NOT NULL UNIQUE,
    intent_key      TEXT NOT NULL DEFAULT '',
    target_attr     TEXT NOT NULL DEFAULT '',
    name            TEXT NOT NULL DEFAULT '',
    category_key    TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    examples        TEXT NOT NULL DEFAULT '[]',
    keywords        TEXT NOT NULL DEFAULT '[]',
    negative_keywords TEXT NOT NULL DEFAULT '[]',
    priority        INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'pending',
    source          TEXT NOT NULL DEFAULT '',
    source_refs     TEXT NOT NULL DEFAULT '[]',
    confidence      REAL NOT NULL DEFAULT 0.0,
    reviewed_by     TEXT NOT NULL DEFAULT '',
    reviewed_at     INTEGER,
    review_note     TEXT NOT NULL DEFAULT '',
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ci_status ON corpus_intent(status);

-- 语料条目（三层：global / category / product override；answer_playbook 为结构化答复剧本）
CREATE TABLE IF NOT EXISTS corpus_entry (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key      TEXT NOT NULL UNIQUE,
    pack_id         INTEGER,
    intent_key      TEXT NOT NULL DEFAULT '',
    scope           TEXT NOT NULL DEFAULT 'global',
    category_key    TEXT NOT NULL DEFAULT '',
    product_key     TEXT NOT NULL DEFAULT '',
    question_variants TEXT NOT NULL DEFAULT '[]',
    answer_playbook TEXT NOT NULL DEFAULT '{}',
    keywords        TEXT NOT NULL DEFAULT '[]',
    negative_keywords TEXT NOT NULL DEFAULT '[]',
    priority        INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'pending',
    version         INTEGER NOT NULL DEFAULT 1,
    data_origin     TEXT NOT NULL DEFAULT 'real',
    loaded          INTEGER NOT NULL DEFAULT 1,
    confidence      REAL NOT NULL DEFAULT 0.0,
    source          TEXT NOT NULL DEFAULT '',
    source_refs     TEXT NOT NULL DEFAULT '[]',
    risk_flags      TEXT NOT NULL DEFAULT '[]',
    reviewed_by     TEXT NOT NULL DEFAULT '',
    reviewed_at     INTEGER,
    review_note     TEXT NOT NULL DEFAULT '',
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ce_status ON corpus_entry(status);
CREATE INDEX IF NOT EXISTS ix_ce_scope ON corpus_entry(category_key, product_key);

-- 数据缺口/冲突清单（生成阶段产出，人工处理）
CREATE TABLE IF NOT EXISTS knowledge_gap (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key      TEXT NOT NULL UNIQUE,
    kind            TEXT NOT NULL DEFAULT 'gap',
    topic           TEXT NOT NULL DEFAULT '',
    question        TEXT NOT NULL DEFAULT '',
    category_key    TEXT NOT NULL DEFAULT '',
    product_key     TEXT NOT NULL DEFAULT '',
    intent_key      TEXT NOT NULL DEFAULT '',
    detail          TEXT NOT NULL DEFAULT '',
    evidence        TEXT NOT NULL DEFAULT '[]',
    source_refs     TEXT NOT NULL DEFAULT '[]',
    severity        TEXT NOT NULL DEFAULT 'medium',
    status          TEXT NOT NULL DEFAULT 'open',
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_kg_status ON knowledge_gap(status, kind);

-- 数据化边界规则（通用底线 + 品类/商品/店铺规则 + LLM/聊天学习草稿；审核/启停后生效）
CREATE TABLE IF NOT EXISTS policy_rule (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key      TEXT NOT NULL UNIQUE,
    rule_id         TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    scope           TEXT NOT NULL DEFAULT 'baseline',
    category_key    TEXT NOT NULL DEFAULT '',
    product_key     TEXT NOT NULL DEFAULT '',
    fulfillment     TEXT NOT NULL DEFAULT '',
    trigger_mode    TEXT NOT NULL DEFAULT 'regex',
    patterns        TEXT NOT NULL DEFAULT '[]',
    action          TEXT NOT NULL DEFAULT 'escalate',
    risk            TEXT NOT NULL DEFAULT 'high',
    advisory        INTEGER NOT NULL DEFAULT 0,
    honesty         INTEGER NOT NULL DEFAULT 0,
    reason          TEXT NOT NULL DEFAULT '',
    reply           TEXT NOT NULL DEFAULT '',
    forbidden_actions TEXT NOT NULL DEFAULT '[]',
    allowed_tools   TEXT NOT NULL DEFAULT '[]',
    priority        INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    status          TEXT NOT NULL DEFAULT 'pending',
    version         INTEGER NOT NULL DEFAULT 1,
    confidence      REAL NOT NULL DEFAULT 0.0,
    source          TEXT NOT NULL DEFAULT '',
    source_refs     TEXT NOT NULL DEFAULT '[]',
    evidence        TEXT NOT NULL DEFAULT '[]',
    reviewed_by     TEXT NOT NULL DEFAULT '',
    reviewed_at     INTEGER,
    review_note     TEXT NOT NULL DEFAULT '',
    created_at      INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_pr_status ON policy_rule(status, enabled);
CREATE INDEX IF NOT EXISTS ix_pr_scope ON policy_rule(scope, category_key, product_key);
"""


@dataclass
class OrderState:
    order_sn: str
    uid: str
    goods_name: str | None
    sku_id: str | None
    goods_id: str | None
    pay_status: int | None
    guide_sent_at: int | None
    redeemed_at: int | None
    delivered_at: int | None


_KNOWLEDGE_REVIEW_STATUS = {
    "pending": "pending", "draft": "pending", "review": "pending", "new": "pending",
    "approved": "approved", "enabled": "approved", "approve": "approved",
    "rejected": "rejected", "reject": "rejected", "disabled": "rejected",
}
_PLAYBOOK_DEFAULTS: dict[str, Any] = {
    "answer": "",
    "steps": [],
    "conditions": [],
    "negative_conditions": [],
    "slots": [],
    "allowed_tools": [],
    "escalate_conditions": [],
    "fallback_text": "",
    "followup_strategy": "",
}
_GLOBAL_CATEGORY_WORDS = {"", "store", "all", "global", "全店", "通用", "店铺"}


def normalize_review_status(status: Any, default: str = "pending") -> str:
    """审核状态归一：pending(草稿) / approved(可注入) / rejected。"""
    s = str(status or "").strip().lower()
    if not s:
        return default
    if s not in _KNOWLEDGE_REVIEW_STATUS:
        raise ValueError(f"不支持的状态 {status!r}（允许 pending/draft/approved/enabled/rejected）")
    return _KNOWLEDGE_REVIEW_STATUS[s]


def normalize_data_origin(value: Any, default: str = "real") -> str:
    """数据来源标签：真实平台/导入数据 = real；示例/测试夹具 = test。"""
    s = str(value or "").strip().lower()
    if s in ("test", "测试", "sample", "demo", "mock", "fixture", "test_only"):
        return "test"
    if s in ("real", "真实", "live", "platform", "prod", "production", "actual"):
        return "real"
    return default


def normalize_loaded(value: Any, default: bool = True) -> bool:
    """运行时是否加载该项。SQLite 存 0/1；Python 侧统一为 bool。"""
    if value is None:
        return bool(default)
    if isinstance(value, str):
        raw = value.strip().lower()
        if raw in ("0", "false", "no", "off", "否", "不加载"):
            return False
        if raw in ("1", "true", "yes", "on", "是", "加载"):
            return True
        return bool(default)
    return bool(value)


def normalize_category_key(value: Any) -> str:
    """类别键归一：全店/global/store 等统一为空串（global 层）。"""
    s = str(value or "").strip()
    if s.lower() in _GLOBAL_CATEGORY_WORDS:
        return ""
    return s


def _to_key_list(value: Any) -> list[str]:
    """把 list / JSON 字符串 / 逗号分隔字符串统一成去重后的字符串列表。"""
    items: list[Any]
    if value is None:
        items = []
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            items = []
        elif s.startswith("["):
            try:
                parsed = json.loads(s)
                items = parsed if isinstance(parsed, list) else [parsed]
            except Exception:
                items = re.split(r"[,，|;；]", s)
        else:
            items = re.split(r"[,，|;；]", s)
    else:
        items = [value]
    out: list[str] = []
    for it in items:
        if it is None:
            continue
        s = str(it).strip()
        if s and s not in out:
            out.append(s)
    return out


def _to_json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def _sha1_text(text: str) -> str:
    import hashlib

    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _norm_space(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


class Store:
    def __init__(self, db_path: Path | str | None = None) -> None:
        path = Path(db_path or config.DB_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_DDL)
            self._conn.commit()
            self._migrate_catalog_legacy_columns()
            self._migrate_catalog_product_columns()
            self._migrate_qa_catalog_id()
            self._migrate_knowledge()

    def _migrate_catalog_legacy_columns(self) -> None:
        """旧版 catalog_item 含 title/url/pwd/extra_text 时，合并为 share_body 后删表重建。"""
        cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(catalog_item)").fetchall()
        }
        if not cols or "title" not in cols:
            return
        rows = list(self._conn.execute("SELECT * FROM catalog_item"))
        migrated: list[tuple[Any, ...]] = []
        for r in rows:
            rd = {k: r[k] for k in r.keys()}
            sb = _legacy_catalog_row_to_share_body(rd)
            if not sb:
                sb = "【资料文案缺失请在 GUI 中编辑】"
            migrated.append(
                (rd["id"], rd["match_type"], rd["match_value"], sb, self.now()),
            )
        self._conn.execute("DROP TABLE catalog_item")
        self._conn.execute(
            """
            CREATE TABLE catalog_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_type TEXT NOT NULL,
                match_value TEXT NOT NULL,
                share_body TEXT NOT NULL DEFAULT '',
                product_url TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                updated_at INTEGER,
                UNIQUE(match_type, match_value)
            )
            """,
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_catalog_match ON catalog_item(match_type)",
        )
        for mid, mt, mv, sb, ts in migrated:
            self._conn.execute(
                """
                INSERT INTO catalog_item(
                    id, match_type, match_value, share_body,
                    product_url, description, updated_at
                )
                VALUES(?,?,?,?,?,?,?)
                """,
                (mid, mt, mv, sb, "", "", ts),
            )
        self._conn.commit()

    def _migrate_catalog_product_columns(self) -> None:
        """为 catalog_item 增加 product_url / description，并对空的 product_url 从 share_body 解析回填。

        description 列不自动从正文推断，避免与咨询阶段 LLM 仅用「人工描述」的策略冲突。
        """
        cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(catalog_item)").fetchall()
        }
        if not cols:
            return
        with self._lock:
            if "product_url" not in cols:
                self._conn.execute(
                    "ALTER TABLE catalog_item ADD COLUMN product_url TEXT NOT NULL DEFAULT ''",
                )
            if "description" not in cols:
                self._conn.execute(
                    "ALTER TABLE catalog_item ADD COLUMN description TEXT NOT NULL DEFAULT ''",
                )
            self._conn.commit()
        rows = self._query("SELECT id, share_body, product_url, description FROM catalog_item")
        for r in rows:
            rid = int(r["id"])
            sb = r["share_body"] or ""
            pu = (r["product_url"] or "").strip()
            if pu:
                continue
            new_pu = _catalog_extract_pan_url(sb)
            if new_pu:
                self._exec(
                    "UPDATE catalog_item SET product_url=? WHERE id=?",
                    (new_pu, rid),
                )

    def _migrate_qa_catalog_id(self) -> None:
        """旧库 qa_item 补 catalog_id；新旧库均确保 ix_qa_catalog 存在。"""
        cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(qa_item)").fetchall()
        }
        if not cols:
            return
        with self._lock:
            if "catalog_id" not in cols:
                self._conn.execute("ALTER TABLE qa_item ADD COLUMN catalog_id INTEGER")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_qa_catalog ON qa_item(catalog_id)",
            )
            self._conn.commit()

    # ---------- 通用 ----------
    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    @staticmethod
    def now() -> int:
        return int(time.time())

    # ---------- conv_state ----------
    def get_conv_state(self, uid: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM conv_state WHERE uid=?", (uid,))
        if not rows:
            return None
        return {k: rows[0][k] for k in rows[0].keys()}

    def upsert_conv_state(
        self,
        uid: str,
        *,
        last_msg_id: str | None = None,
        last_active_ts: int | None = None,
        notes: str | None = None,
    ) -> None:
        """部分字段更新:None 的字段保持原值不变。"""
        existing = self.get_conv_state(uid) or {}
        new = {
            "last_msg_id": str(last_msg_id) if last_msg_id is not None else existing.get("last_msg_id"),
            "last_active_ts": last_active_ts if last_active_ts is not None else (existing.get("last_active_ts") or self.now()),
            "notes": notes if notes is not None else existing.get("notes"),
        }
        self._exec(
            """
            INSERT INTO conv_state(uid, last_msg_id, last_active_ts, notes)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(uid) DO UPDATE SET
                last_msg_id=excluded.last_msg_id,
                last_active_ts=excluded.last_active_ts,
                notes=excluded.notes
            """,
            (uid, new["last_msg_id"], new["last_active_ts"], new["notes"]),
        )

    def get_last_msg_id(self, uid: str) -> str | None:
        rows = self._query("SELECT last_msg_id FROM conv_state WHERE uid=?", (uid,))
        return rows[0]["last_msg_id"] if rows else None

    def set_last_msg_id(self, uid: str, msg_id: str) -> None:
        self._exec(
            """
            INSERT INTO conv_state(uid, last_msg_id, last_active_ts)
            VALUES(?, ?, ?)
            ON CONFLICT(uid) DO UPDATE SET
                last_msg_id=excluded.last_msg_id,
                last_active_ts=excluded.last_active_ts
            """,
            (uid, str(msg_id), self.now()),
        )

    # ---------- order_state ----------
    def upsert_order(self, order: dict) -> None:
        """从 userAllOrder 响应里的一条 orders[i] 写入。"""
        g = order.get("orderGoodsList") or {}
        self._exec(
            """
            INSERT INTO order_state(order_sn, uid, goods_id, sku_id, goods_name,
                                    pay_status, raw_json)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(order_sn) DO UPDATE SET
                uid=excluded.uid,
                goods_id=excluded.goods_id,
                sku_id=excluded.sku_id,
                goods_name=excluded.goods_name,
                pay_status=excluded.pay_status,
                raw_json=excluded.raw_json
            """,
            (
                str(order.get("orderSn")),
                str(order.get("uid")),
                str(g.get("goodsId") or ""),
                str(g.get("skuId") or ""),
                g.get("goodsName"),
                order.get("payStatus"),
                json.dumps(order, ensure_ascii=False),
            ),
        )

    def get_order(self, order_sn: str) -> sqlite3.Row | None:
        rows = self._query("SELECT * FROM order_state WHERE order_sn=?", (order_sn,))
        return rows[0] if rows else None

    def list_orders_of_uid(self, uid: str) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM order_state WHERE uid=? ORDER BY order_sn DESC",
            (str(uid),),
        )

    def is_guide_sent(self, order_sn: str) -> bool:
        row = self.get_order(order_sn)
        return bool(row and row["guide_sent_at"])

    def mark_guide_sent(self, order_sn: str) -> None:
        self._exec(
            "UPDATE order_state SET guide_sent_at=? WHERE order_sn=?",
            (self.now(), order_sn),
        )

    def is_order_redeemed(self, order_sn: str) -> bool:
        row = self.get_order(order_sn)
        return bool(row and row["redeemed_at"])

    def mark_order_redeemed(self, order_sn: str) -> None:
        self._exec(
            "UPDATE order_state SET redeemed_at=? WHERE order_sn=?",
            (self.now(), order_sn),
        )

    def is_order_delivered(self, order_sn: str) -> bool:
        row = self.get_order(order_sn)
        return bool(row and row["delivered_at"])

    def mark_order_delivered(self, order_sn: str, url: str | None = None) -> None:
        self._exec(
            "UPDATE order_state SET delivered_at=?, delivered_url=? WHERE order_sn=?",
            (self.now(), url, order_sn),
        )

    # ---------- card_code ----------
    def is_code_redeemed(self, code: str) -> bool:
        rows = self._query(
            "SELECT succeeded_at FROM card_code WHERE code=?", (code,)
        )
        return bool(rows and rows[0]["succeeded_at"])

    def is_code_failed(self, code: str) -> bool:
        """该码是否已提交过且失败(有 error_msg、尚未成功)。用于避免同一错误码反复打开核销页。"""
        c = (code or "").strip()
        if not c:
            return False
        rows = self._query(
            "SELECT succeeded_at, error_msg FROM card_code WHERE code=?", (c,)
        )
        if not rows:
            return False
        row = rows[0]
        if row["succeeded_at"]:
            return False
        return bool(str(row["error_msg"] or "").strip())

    def record_code_submit(self, code: str, uid: str, order_sn: str | None = None) -> None:
        self._exec(
            """
            INSERT INTO card_code(code, uid, order_sn, submitted_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                uid=excluded.uid,
                order_sn=COALESCE(excluded.order_sn, card_code.order_sn),
                submitted_at=excluded.submitted_at
            """,
            (code, uid, order_sn, self.now()),
        )

    def record_code_success(self, code: str, order_sn: str | None = None) -> None:
        self._exec(
            "UPDATE card_code SET succeeded_at=?, error_msg=NULL, "
            "order_sn=COALESCE(?, order_sn) WHERE code=?",
            (self.now(), order_sn, code),
        )

    def record_code_error(self, code: str, error_msg: str) -> None:
        self._exec(
            "UPDATE card_code SET error_msg=? WHERE code=?",
            (error_msg, code),
        )

    # ---------- action_log ----------
    def log_action(
        self,
        uid: str,
        stage: str,
        tool: str,
        payload: Any,
        success: bool,
        error_msg: str | None = None,
    ) -> None:
        self._exec(
            """
            INSERT INTO action_log(uid, stage, tool, payload, success, error_msg, ts)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uid,
                stage,
                tool,
                json.dumps(payload, ensure_ascii=False, default=str),
                1 if success else 0,
                error_msg,
                self.now(),
            ),
        )

    def recent_failures(self, uid: str, within_seconds: int = 600) -> int:
        since = self.now() - within_seconds
        rows = self._query(
            "SELECT COUNT(*) c FROM action_log WHERE uid=? AND success=0 AND ts>=?",
            (uid, since),
        )
        return int(rows[0]["c"])

    def has_replied_to_incoming_msg_id(
        self, uid: str, msg_id: str, max_age_seconds: int | None = None
    ) -> bool:
        """是否已对这条客户消息 msg_id 做过成功接待（读 action_log）。

        用于重启后 ``conv_state.last_msg_id`` 未对齐或丢失时，避免 ``latest_conversations`` 把旧消息再派一队。

        ``max_age_seconds``：仅当传入时生效，要求命中的 action_log 记录在这个时间窗口内。
        用于 ``sync_unread_*``/``sync_dom_*`` 这类由左栏摘要文本哈希出来的合成 msg_id ——
        它们不是拼多多下发的真实消息 id，理论上可能在摘要文本恰好复现旧内容时撞出同一个哈希
        （例如左栏摘要渲染滞后于红点，扫到的还是几分钟前的旧摘要）。如果命中的记录是很久以前
        （超过窗口）的，大概率是哈希撞车而不是同一条还在等待处理的消息，不应再当作重复跳过。
        """
        mid = str(msg_id or "").strip()
        if not mid:
            return False
        uid_s = str(uid)
        try:
            if max_age_seconds is None:
                rows = self._query(
                    """
                    SELECT 1 FROM action_log
                    WHERE uid=?
                      AND success=1
                      AND tool IN ('llm_reply', 'escalate')
                      AND json_extract(payload, '$.incoming_msg_id') = ?
                    LIMIT 1
                    """,
                    (uid_s, mid),
                )
                return bool(rows)
            since = self.now() - int(max_age_seconds)
            rows = self._query(
                """
                SELECT 1 FROM action_log
                WHERE uid=?
                  AND success=1
                  AND tool IN ('llm_reply', 'escalate')
                  AND json_extract(payload, '$.incoming_msg_id') = ?
                  AND ts >= ?
                LIMIT 1
                """,
                (uid_s, mid, since),
            )
            return bool(rows)
        except Exception:
            return False

    def count_actions_today(self, success_only: bool = True) -> int:
        """今日（本地时间 0 点起）的 action 计数。GUI 首页用。"""
        import time as _t
        from datetime import datetime
        midnight = int(datetime.now().replace(hour=0, minute=0, second=0,
                                              microsecond=0).timestamp())
        sql = "SELECT COUNT(*) c FROM action_log WHERE ts>=?"
        params: list[Any] = [midnight]
        if success_only:
            sql += " AND success=1"
        return int(self._query(sql, params)[0]["c"])

    # ---------- settings ----------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        rows = self._query("SELECT value FROM settings WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set_setting(self, key: str, value: str | None) -> None:
        self._exec(
            """
            INSERT INTO settings(key, value, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at
            """,
            (key, value, self.now()),
        )

    def all_settings(self) -> dict[str, str]:
        rows = self._query("SELECT key, value FROM settings")
        return {r["key"]: r["value"] for r in rows}

    # ---------- stage_config ----------
    def get_stage_config(self, stage: str) -> dict[str, Any]:
        """返回 {'mode': 'auto'|'template', 'template': str|None}.

        无记录时默认 'auto'。
        """
        rows = self._query(
            "SELECT mode, template FROM stage_config WHERE stage=?", (stage,)
        )
        if not rows:
            return {"mode": "auto", "template": None}
        return {"mode": rows[0]["mode"], "template": rows[0]["template"]}

    def set_stage_config(self, stage: str, mode: str, template: str | None) -> None:
        if mode not in ("auto", "template"):
            raise ValueError(f"mode 必须是 auto/template,收到 {mode!r}")
        self._exec(
            """
            INSERT INTO stage_config(stage, mode, template, updated_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(stage) DO UPDATE SET
                mode=excluded.mode,
                template=excluded.template,
                updated_at=excluded.updated_at
            """,
            (stage, mode, template, self.now()),
        )

    def all_stage_configs(self) -> dict[str, dict[str, Any]]:
        rows = self._query("SELECT stage, mode, template FROM stage_config")
        return {
            r["stage"]: {"mode": r["mode"], "template": r["template"]}
            for r in rows
        }

    # ---------- chat_message ----------
    def upsert_chat_message(
        self,
        msg_id: str,
        uid: str,
        role: str,
        content: str | None,
        msg_type: int | None = None,
        ts: int | None = None,
        raw: dict | None = None,
    ) -> None:
        self._exec(
            """
            INSERT INTO chat_message(msg_id, uid, role, msg_type, content, ts, raw_json)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(msg_id) DO UPDATE SET
                uid=excluded.uid,
                role=excluded.role,
                msg_type=excluded.msg_type,
                content=excluded.content,
                ts=COALESCE(excluded.ts, chat_message.ts),
                raw_json=COALESCE(excluded.raw_json, chat_message.raw_json)
            """,
            (str(msg_id), str(uid), role, msg_type, content,
             ts if ts is not None else self.now(),
             json.dumps(raw, ensure_ascii=False) if raw is not None else None),
        )

    def list_chat_uids(self, limit: int = 200) -> list[dict[str, Any]]:
        """会话页左侧列表用：每个 uid 的最后消息时间和最新一条预览。"""
        rows = self._query(
            """
            SELECT uid,
                   MAX(ts)         AS last_ts,
                   COUNT(*)        AS msg_count
            FROM chat_message
            GROUP BY uid
            ORDER BY last_ts DESC
            LIMIT ?
            """,
            (limit,),
        )
        result = []
        for r in rows:
            preview_rows = self._query(
                "SELECT content FROM chat_message WHERE uid=? ORDER BY ts DESC LIMIT 1",
                (r["uid"],),
            )
            preview = preview_rows[0]["content"] if preview_rows else ""
            result.append({
                "uid": r["uid"],
                "last_ts": r["last_ts"],
                "msg_count": r["msg_count"],
                "preview": (preview or "")[:60],
            })
        return result

    def list_chat_messages(self, uid: str, limit: int = 500) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM chat_message WHERE uid=? ORDER BY ts ASC LIMIT ?",
            (str(uid), limit),
        )

    def list_chat_messages_recent(self, uid: str, limit: int = 20) -> list[sqlite3.Row]:
        """按时间倒序取最近 limit 条,再按时间正序返回(给 LLM 对话上下文)."""
        rows = self._query(
            "SELECT * FROM chat_message WHERE uid=? ORDER BY ts DESC LIMIT ?",
            (str(uid), limit),
        )
        return list(reversed(rows))

    def list_chat_messages_for_export(
        self,
        *,
        uid: str | None = None,
        ts_from: int | None = None,
        ts_to: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """知识库导出用：按 uid / 时间闭区间筛选 chat_message（只读，按时间正序）。"""
        sql = (
            "SELECT msg_id, uid, role, msg_type, content, ts FROM chat_message WHERE 1=1"
        )
        params: list[Any] = []
        if uid not in (None, ""):
            sql += " AND uid=?"
            params.append(str(uid))
        if ts_from is not None:
            sql += " AND ts>=?"
            params.append(int(ts_from))
        if ts_to is not None:
            sql += " AND ts<=?"
            params.append(int(ts_to))
        sql += " ORDER BY ts ASC, msg_id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [
            {
                "msg_id": r["msg_id"],
                "uid": r["uid"],
                "role": r["role"],
                "msg_type": r["msg_type"],
                "content": r["content"],
                "ts": r["ts"],
            }
            for r in self._query(sql, params)
        ]

    def get_latest_chat_message(
        self, uid: str, *, role: str | None = None,
    ) -> sqlite3.Row | None:
        """该 uid 最新一条聊天;指定 role 时只取该角色的最新一条。"""
        uid = str(uid)
        if role:
            rows = self._query(
                "SELECT * FROM chat_message WHERE uid=? AND role=? "
                "ORDER BY ts DESC LIMIT 1",
                (uid, role),
            )
        else:
            rows = self._query(
                "SELECT * FROM chat_message WHERE uid=? ORDER BY ts DESC LIMIT 1",
                (uid,),
            )
        return rows[0] if rows else None

    # ---------- 统计 (首页卡片用) ----------
    def stats_today(self) -> dict[str, int]:
        """返回今日凌晨 0 点起的若干统计。

        - replies_today      action_log 中 tool=llm_reply 且 success=1 的条数
        - escalates_today    action_log 中 tool=escalate 的条数
        - active_uids_24h    最近 24 小时有过新消息(role=user)的 uid 数
        """
        from datetime import datetime
        midnight = int(datetime.now().replace(
            hour=0, minute=0, second=0, microsecond=0
        ).timestamp())
        day_ago = self.now() - 24 * 3600

        replies = self._query(
            "SELECT COUNT(*) c FROM action_log WHERE ts>=? AND tool=? AND success=1",
            (midnight, "llm_reply"),
        )
        escalates = self._query(
            "SELECT COUNT(*) c FROM action_log WHERE ts>=? AND tool=?",
            (midnight, "escalate"),
        )
        actives = self._query(
            "SELECT COUNT(DISTINCT uid) c FROM chat_message "
            "WHERE ts>=? AND role='user'",
            (day_ago,),
        )
        return {
            "replies_today": int(replies[0]["c"]) if replies else 0,
            "escalates_today": int(escalates[0]["c"]) if escalates else 0,
            "active_uids_24h": int(actives[0]["c"]) if actives else 0,
        }

    def list_action_log(self, uid: str | None = None,
                        limit: int = 200) -> list[sqlite3.Row]:
        if uid:
            return self._query(
                "SELECT * FROM action_log WHERE uid=? ORDER BY ts DESC LIMIT ?",
                (uid, limit),
            )
        return self._query(
            "SELECT * FROM action_log ORDER BY ts DESC LIMIT ?",
            (limit,),
        )

    # ---------- catalog_item ----------
    def list_catalog_items(self) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM catalog_item ORDER BY match_type, match_value"
        )

    def get_catalog_by_id(self, item_id: int) -> sqlite3.Row | None:
        rows = self._query("SELECT * FROM catalog_item WHERE id=?", (item_id,))
        return rows[0] if rows else None

    def upsert_catalog_item(
        self,
        match_type: str,
        match_value: str,
        share_body: str,
        item_id: int | None = None,
        *,
        product_url: str = "",
        description: str = "",
    ) -> int:
        """新增或更新一条商品映射。

        ``share_body`` 为发给客户的整段网盘话术（必填）。
        ``product_url`` / ``description`` 可选，用于 LLM 与 GUI 展示；未填时运行时仍可从 ``share_body`` 解析。
        返回行 id。
        """
        if match_type not in ("goods_id", "sku_id", "keyword"):
            raise ValueError(f"match_type 必须是 goods_id/sku_id/keyword, 收到 {match_type!r}")
        if not match_value:
            raise ValueError("match_value 不能为空")
        sb = (share_body or "").strip()
        if not sb:
            raise ValueError("share_body 不能为空")
        pu = (product_url or "").strip()
        desc = (description or "").strip()

        if item_id is not None:
            self._exec(
                """
                UPDATE catalog_item SET
                    match_type=?, match_value=?, share_body=?,
                    product_url=?, description=?, updated_at=?
                WHERE id=?
                """,
                (match_type, match_value, sb, pu, desc, self.now(), item_id),
            )
            return item_id

        cur = self._exec(
            """
            INSERT INTO catalog_item(
                match_type, match_value, share_body, product_url, description, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_type, match_value) DO UPDATE SET
                share_body=excluded.share_body,
                product_url=excluded.product_url,
                description=excluded.description,
                updated_at=excluded.updated_at
            """,
            (match_type, match_value, sb, pu, desc, self.now()),
        )
        new_id = int(cur.lastrowid)
        # knowledge 扩展：关联/创建草稿 product_profile（不改变原有 catalog_item 行为）
        try:
            row = self.get_catalog_by_id(new_id)
            if row is not None:
                self._sync_catalog_profile({k: row[k] for k in row.keys()})
        except Exception:
            pass
        return new_id

    def delete_catalog_item(self, item_id: int) -> None:
        self._exec("UPDATE qa_item SET catalog_id=NULL WHERE catalog_id=?", (item_id,))
        try:
            self._exec(
                "UPDATE product_profile SET catalog_item_id=NULL, updated_at=? WHERE catalog_item_id=?",
                (self.now(), item_id),
            )
        except Exception:
            pass
        self._exec("DELETE FROM catalog_item WHERE id=?", (item_id,))

    def find_catalog(
        self,
        goods_id: str | int | None = None,
        sku_id: str | int | None = None,
        goods_name: str | None = None,
    ) -> sqlite3.Row | None:
        """按优先级查找映射:goods_id > sku_id > keyword(最长命中)"""
        if goods_id:
            rows = self._query(
                "SELECT * FROM catalog_item WHERE match_type='goods_id' AND match_value=?",
                (str(goods_id),),
            )
            if rows:
                return rows[0]
        if sku_id:
            rows = self._query(
                "SELECT * FROM catalog_item WHERE match_type='sku_id' AND match_value=?",
                (str(sku_id),),
            )
            if rows:
                return rows[0]
        if goods_name:
            kw_rows = self._query(
                "SELECT * FROM catalog_item WHERE match_type='keyword'"
            )
            best: tuple[int, sqlite3.Row] | None = None
            for r in kw_rows:
                kws = [k.strip() for k in (r["match_value"] or "").split(",") if k.strip()]
                for kw in kws:
                    if kw in goods_name:
                        score = len(kw)
                        if best is None or score > best[0]:
                            best = (score, r)
            if best:
                return best[1]
        return None

    # ---------- qa_item（店铺标准问答，注入 LLM） ----------
    @staticmethod
    def _norm_catalog_id(catalog_id: int | str | None) -> int | None:
        if catalog_id in (None, "", 0, "0"):
            return None
        try:
            v = int(catalog_id)
        except (TypeError, ValueError):
            return None
        return v if v > 0 else None

    def list_qa_items(self) -> list[sqlite3.Row]:
        return self._query(
            """
            SELECT q.id, q.question, q.answer, q.enabled, q.created_at, q.updated_at,
                   q.catalog_id,
                   c.match_type AS cat_match_type,
                   c.match_value AS cat_match_value,
                   c.description AS cat_description,
                   c.share_body AS cat_share_body
            FROM qa_item q
            LEFT JOIN catalog_item c ON c.id = q.catalog_id
            ORDER BY q.enabled DESC, COALESCE(q.updated_at,0) DESC, q.id DESC
            """,
        )

    def insert_qa_item(
        self,
        question: str,
        answer: str = "",
        *,
        enabled: int = 1,
        catalog_id: int | None = None,
    ) -> int:
        q = (question or "").strip()
        if not q:
            raise ValueError("question 不能为空")
        ts = self.now()
        cid = self._norm_catalog_id(catalog_id)
        cur = self._exec(
            """
            INSERT INTO qa_item(question, answer, enabled, catalog_id, created_at, updated_at)
            VALUES(?,?,?,?,?,?)
            """,
            (q, (answer or "").strip(), 1 if enabled else 0, cid, ts, ts),
        )
        return int(cur.lastrowid)

    def update_qa_item(
        self,
        item_id: int,
        question: str,
        answer: str,
        *,
        enabled: int = 1,
        catalog_id: int | None = None,
    ) -> None:
        q = (question or "").strip()
        if not q:
            raise ValueError("question 不能为空")
        cid = self._norm_catalog_id(catalog_id)
        self._exec(
            """
            UPDATE qa_item SET question=?, answer=?, enabled=?, catalog_id=?, updated_at=?
            WHERE id=?
            """,
            (q, (answer or "").strip(), 1 if enabled else 0, cid, self.now(), item_id),
        )

    def delete_qa_item(self, item_id: int) -> None:
        self._exec("DELETE FROM qa_item WHERE id=?", (item_id,))

    @staticmethod
    def _qa_product_label(
        match_type: str | None,
        match_value: str | None,
        description: str | None,
        share_body: str | None,
    ) -> str:
        name = (description or "").strip()
        if not name:
            for line in (share_body or "").split("\n"):
                t = line.strip()
                if t:
                    name = t[:48]
                    break
        if not name:
            name = (match_value or "").strip() or "未命名商品"
        type_l = {
            "goods_id": "商品ID",
            "sku_id": "SKU",
            "keyword": "关键字",
        }.get(match_type or "", match_type or "")
        mv = (match_value or "").strip()
        return f"{name} [{type_l} {mv}]".strip() if type_l else name

    @staticmethod
    def _qa_product_score(
        row: sqlite3.Row,
        *,
        prefer_goods_id: str,
        prefer_sku_id: str,
        prefer_text: str,
    ) -> int:
        """越小越优先。全店=-1；命中当前订单=0；命中提问/商品名=1；其它=2。"""
        cid = row["catalog_id"]
        if cid in (None, 0, ""):
            return -1
        mt = (row["cat_match_type"] or "").strip()
        mv = (row["cat_match_value"] or "").strip()
        gid = (prefer_goods_id or "").strip()
        sid = (prefer_sku_id or "").strip()
        if gid and mt == "goods_id" and mv == gid:
            return 0
        if sid and mt == "sku_id" and mv == sid:
            return 0
        hay = (prefer_text or "").lower()
        if not hay:
            return 2
        if mv and mv.lower() in hay:
            return 1
        if mt == "keyword":
            for kw in mv.split(","):
                k = kw.strip().lower()
                if k and k in hay:
                    return 1
        desc = (row["cat_description"] or "").strip()
        sb = row["cat_share_body"] or ""
        hints: list[str] = []
        if desc:
            hints.append(desc)
        quoted = re.search(r"「([^」]{2,40})」", sb)
        if quoted:
            hints.append(quoted.group(1))
        for line in sb.split("\n"):
            t = line.strip()
            if not t or t.startswith(("我用", "通过", "链接", "复制", "http")):
                continue
            if "：" in t:
                tail = t.split("：", 1)[-1].strip()
                if tail and not tail.lower().startswith("http"):
                    hints.append(tail)
            else:
                hints.append(t)
            break
        if mv and not mv.isdigit():
            for kw in mv.split(","):
                if kw.strip():
                    hints.append(kw.strip())
        for blob in hints:
            b = blob.lower()
            if len(b) >= 2 and b[:24] in hay:
                return 1
            for n in (4, 3, 2):
                prefix = b[:n]
                if not prefix or (prefix.isascii() and prefix.isdigit()):
                    continue
                if prefix in hay:
                    return 1
        return 2

    def qa_context_block(
        self,
        *,
        prefer_goods_id: str = "",
        prefer_sku_id: str = "",
        prefer_text: str = "",
        max_chars: int = 8000,
        max_pairs: int = 100,
    ) -> str:
        """拼成注入 LLM 用户消息的 QA 段；全店口径在前，当前订单/提问相关商品 FAQ 优先。"""
        rows = self._query(
            """
            SELECT q.question, q.answer, q.catalog_id,
                   c.match_type AS cat_match_type,
                   c.match_value AS cat_match_value,
                   c.description AS cat_description,
                   c.share_body AS cat_share_body
            FROM qa_item q
            LEFT JOIN catalog_item c ON c.id = q.catalog_id
            WHERE q.enabled=1 AND TRIM(COALESCE(q.answer,''))!=''
            ORDER BY COALESCE(q.updated_at,0) DESC, q.id DESC
            LIMIT ?
            """,
            (max_pairs,),
        )
        if not rows:
            return ""

        scored: list[tuple[int, int, sqlite3.Row]] = []
        for i, r in enumerate(rows):
            scored.append(
                (
                    self._qa_product_score(
                        r,
                        prefer_goods_id=prefer_goods_id,
                        prefer_sku_id=prefer_sku_id,
                        prefer_text=prefer_text,
                    ),
                    i,
                    r,
                ),
            )
        scored.sort(key=lambda x: (x[0], x[1]))

        lines: list[str] = [
            "（以下为店铺人工维护的标准答复口径。全店口径适用于流程/售后；"
            "【商品】分组只适用于该商品，禁止把 A 课的网盘/字幕/体积答到 B 课。）",
        ]
        total = len(lines[0]) + 2
        last_group = object()
        for score, _i, r in scored:
            q = (r["question"] or "").strip()
            a = (r["answer"] or "").strip()
            if not q or not a:
                continue
            if len(q) > 800:
                q = q[:800] + "…"
            if len(a) > 2000:
                a = a[:2000] + "…"
            cid = r["catalog_id"]
            if cid in (None, 0, ""):
                group = "【全店】"
            elif r["cat_match_type"]:
                label = self._qa_product_label(
                    r["cat_match_type"],
                    r["cat_match_value"],
                    r["cat_description"],
                    r["cat_share_body"],
                )
                mark = " ←优先（当前订单或提问相关）" if score == 0 else (
                    " ←与当前提问相关" if score == 1 else ""
                )
                group = f"【商品：{label}】{mark}"
            else:
                group = "【商品：已删除的映射】"
            parts: list[str] = []
            if group != last_group:
                parts.append(group)
                last_group = group
            parts.append(f"问：{q}\n答：{a}")
            chunk = "\n".join(parts)
            if total + len(chunk) + 2 > max_chars:
                lines.append("…（已达长度上限，其余条目略）")
                break
            lines.append(chunk)
            total += len(chunk) + 2
        if len(lines) == 1:
            return ""
        return "\n\n".join(lines)

    # ================= 知识库（knowledge 包） =================
    @staticmethod
    def _decode_knowledge_row(row: Any) -> dict[str, Any]:
        d = {k: row[k] for k in row.keys()} if isinstance(row, sqlite3.Row) else dict(row)
        for k in (
            "aliases", "keywords", "negative_keywords", "question_variants", "examples",
            "selling_points", "constraints", "related_resources", "source_refs",
            "risk_flags", "evidence", "patterns", "forbidden_actions", "allowed_tools",
            "attribute_schema",
        ):
            if k in d and isinstance(d[k], str):
                s = d[k].strip()
                if not s:
                    d[k] = []
                else:
                    try:
                        v = json.loads(s)
                        d[k] = v if isinstance(v, list) else [v]
                    except Exception:
                        d[k] = _to_key_list(s)
        for k in ("attributes", "answer_playbook", "stats", "counts", "conflicts", "meta"):
            if k in d and isinstance(d[k], str):
                s = d[k].strip()
                if not s:
                    d[k] = {} if k != "conflicts" else []
                    continue
                try:
                    d[k] = json.loads(s)
                except Exception:
                    pass
        if "data_origin" in d:
            d["data_origin"] = normalize_data_origin(d.get("data_origin"))
        if "loaded" in d:
            d["loaded"] = normalize_loaded(d.get("loaded"))
        return d

    @classmethod
    def _decode_corpus_entry(cls, row: Any) -> dict[str, Any]:
        d = cls._decode_knowledge_row(row)
        variants = d.get("question_variants") or []
        playbook = d.get("answer_playbook") if isinstance(d.get("answer_playbook"), dict) else {}
        d["answer_playbook"] = playbook
        d["question"] = variants[0] if variants else ""
        d["answer"] = str(playbook.get("answer") or "")
        d["category"] = d.get("category_key") or "store"
        d["injectable"] = d.get("status") == "approved"
        return d

    @classmethod
    def _decode_product_profile(cls, row: Any) -> dict[str, Any]:
        d = cls._decode_knowledge_row(row)
        attrs = d.get("attributes") if isinstance(d.get("attributes"), dict) else {}
        d["attributes"] = attrs
        # 兼容旧扁平字段（GUI/调用方读取方便）：从 attributes 派生
        legacy_map = {
            "delivery_method": "deliver_method",
            "pan_type": "pan_type",
            "format": "format",
            "size": "size",
            "subtitle": "subtitle",
            "notes": "notes",
        }
        for out_k, attr_k in legacy_map.items():
            a = attrs.get(attr_k) if isinstance(attrs, dict) else None
            d[out_k] = str((a or {}).get("value") or "") if isinstance(a, dict) else ""
        d["category"] = d.get("category_key") or ""
        return d

    # ---------- 旧 catalog_item → 草稿 product_profile 迁移（幂等） ----------
    @staticmethod
    def _pan_from_text(text: str) -> str:
        t = (text or "").lower()
        if "pan.baidu.com" in t:
            return "百度网盘"
        if "pan.quark.cn" in t:
            return "夸克网盘"
        if "alipan.com" in t or "aliyundrive.com" in t:
            return "阿里云盘"
        if "pan.xunlei.com" in t:
            return "迅雷网盘"
        if "123pan.com" in t:
            return "123云盘"
        return ""

    def _sync_catalog_profile(self, row: dict[str, Any]) -> bool:
        """确保一条 catalog_item 关联到草稿 product_profile（不覆盖已审核/已关联项）。"""
        try:
            cid = int(row["id"])
        except Exception:
            return False
        mt = str(row.get("match_type") or "").strip()
        mv = str(row.get("match_value") or "").strip()
        tokens = _to_key_list(mv)
        if mt == "keyword" and tokens:
            pk = tokens[0]
            category_key = tokens[0]
        elif mt == "goods_id" and mv:
            pk = mv
            category_key = ""
        elif mt == "sku_id" and mv:
            pk = mv
            category_key = ""
        else:
            pk = f"catalog-{cid}"
            category_key = ""

        existing = self._query(
            "SELECT id, product_key FROM product_profile WHERE catalog_item_id=? LIMIT 1",
            (cid,),
        )
        if existing:
            if not (row.get("product_key") or "").strip():
                self._exec(
                    "UPDATE catalog_item SET product_key=? WHERE id=?",
                    (existing[0]["product_key"] or pk, cid),
                )
            return False
        same_pk = self._query(
            "SELECT id, product_key FROM product_profile WHERE product_key=? ORDER BY id LIMIT 1",
            (pk,),
        )
        if same_pk:
            self._exec(
                "UPDATE product_profile SET catalog_item_id=?, updated_at=? "
                "WHERE id=? AND catalog_item_id IS NULL",
                (cid, self.now(), same_pk[0]["id"]),
            )
            if not (row.get("product_key") or "").strip():
                self._exec(
                    "UPDATE catalog_item SET product_key=? WHERE id=?",
                    (same_pk[0]["product_key"] or pk, cid),
                )
            return False

        share_body = str(row.get("share_body") or "")
        desc = str(row.get("description") or "").strip()
        title = desc
        if not title:
            m = re.search(r"分享的文件[:：]\s*([^\n]{1,80})", share_body)
            if not m:
                m2 = re.search(r"「([^」]{1,80})」", share_body)
                if m2 and "即可获取" not in m2.group(1):
                    m = m2
            if m:
                title = m.group(1).strip()
        if not title:
            for ln in share_body.split("\n"):
                t = ln.strip()
                if t and not t.lower().startswith(("http", "链接", "复制")):
                    title = t[:80]
                    break
        if not title:
            title = tokens[0] if tokens else f"商品{cid}"
        if mt != "keyword":
            # 从标题推导检索词/类别草稿（仅草稿，待人工审核）：去通用后缀后取核心词
            core = re.sub(
                r"零基础|入门|全套|最新|高清|完整版|视频教程|视频|教程|课程|资料|合集|大全|早教|"
                r"技术|学习|教学|讲解|精讲|内部|付费|正版",
                "", title,
            ).strip(" ：:，,、-—_")
            tokens = []
            if len(core) >= 2:
                cat_guess = core[:2]
                guessed = [cat_guess]
                if core != cat_guess:
                    guessed.append(core)
                tokens = guessed
        if not category_key and tokens and mt != "keyword":
            # goods_id 迁移草稿：用推导出的类别候选（审核前不参与运行时识别）
            first = tokens[0]
            if re.fullmatch(r"[\u4e00-\u9fa5]{2}", first):
                category_key = first
        pan = self._pan_from_text(share_body + " " + str(row.get("product_url") or ""))
        ref = [f"catalog_item:{cid}"]
        attributes: dict[str, Any] = {}
        if pan:
            attributes["deliver_method"] = {
                "value": "网盘发货",
                "status": "inferred",
                "evidence": "catalog_item.share_body 含网盘分享链接",
                "source_refs": ref,
                "confidence": 0.8,
            }
            attributes["pan_type"] = {
                "value": pan,
                "status": "inferred",
                "evidence": "catalog_item 映射资料域名推断",
                "source_refs": ref,
                "confidence": 0.8,
            }
            attributes["fulfillment"] = {
                "value": "legacy_digital_card",
                "status": "inferred",
                "evidence": "catalog_item 映射含网盘分享链接（数字卡券履约）",
                "source_refs": ref,
                "confidence": 0.8,
            }
        if category_key:
            try:
                try:
                    from knowledge.category_packs import (
                        GENERIC_ATTRIBUTE_SCHEMA, LEGACY_DIGITAL_SCHEMA,
                    )
                    schema = LEGACY_DIGITAL_SCHEMA if pan else GENERIC_ATTRIBUTE_SCHEMA
                except Exception:
                    schema = []
                self.insert_product_category({
                    "category_key": category_key,
                    "name": category_key,
                    "aliases": [category_key],
                    "keywords": [category_key],
                    "attribute_schema": schema,
                    "source": f"catalog_item:{cid}",
                    "source_refs": ref,
                    "confidence": 0.5,
                    "status": "pending",
                })
            except Exception:
                pass
        self.insert_product_profile({
            "product_key": pk,
            "category_key": category_key,
            "title": title,
            "aliases": tokens if mt == "keyword" else [],
            "keywords": list(tokens),
            "summary": "",
            "selling_points": [],
            "attributes": attributes,
            "constraints": [],
            "related_resources": [{
                "kind": "catalog_item",
                "catalog_item_id": cid,
                "match_type": mt,
                "match_value": mv,
                "pan_type": pan,
            }],
            "source": f"catalog_item:{cid}",
            "source_refs": ref,
            "confidence": 0.6,
            "risk_flags": [],
            "status": "pending",
            "catalog_item_id": cid,
        })
        if not (row.get("product_key") or "").strip():
            self._exec(
                "UPDATE catalog_item SET product_key=? WHERE id=?",
                (pk, cid),
            )
        return True

    def _migrate_knowledge(self) -> None:
        """知识库表/字段迁移：幂等；旧 catalog_item 自动创建/关联草稿 product_profile。"""
        cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(catalog_item)").fetchall()
        }
        with self._lock:
            if cols and "product_key" not in cols:
                self._conn.execute(
                    "ALTER TABLE catalog_item ADD COLUMN product_key TEXT NOT NULL DEFAULT ''",
                )
            if cols:
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_catalog_product_key ON catalog_item(product_key)",
                )
            cat_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(product_category)").fetchall()}
            if cat_cols and "attribute_schema" not in cat_cols:
                self._conn.execute(
                    "ALTER TABLE product_category ADD COLUMN attribute_schema TEXT NOT NULL DEFAULT '[]'",
                )
            int_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(corpus_intent)").fetchall()}
            if int_cols and "target_attr" not in int_cols:
                self._conn.execute(
                    "ALTER TABLE corpus_intent ADD COLUMN target_attr TEXT NOT NULL DEFAULT ''",
                )
            for table in ("product_profile", "corpus_entry"):
                cols_t = {
                    r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                if cols_t and "data_origin" not in cols_t:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN data_origin TEXT NOT NULL DEFAULT 'real'",
                    )
                if cols_t and "loaded" not in cols_t:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN loaded INTEGER NOT NULL DEFAULT 1",
                    )
            self._conn.commit()
        if cols:
            rows = self._query("SELECT * FROM catalog_item ORDER BY id")
            for r in rows:
                try:
                    self._sync_catalog_profile({k: r[k] for k in r.keys()})
                except Exception:
                    continue
        # 内置通用底线 + legacy 可选履约规则（数据化写入 policy_rule；幂等）
        try:
            self.seed_builtin_policy_rules()
        except Exception:
            pass

    # ---------- raw 归档清单 ----------
    def get_raw_document_by_sha(self, sha256: str) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM knowledge_raw_document WHERE sha256=?", (sha256,))
        return self._decode_knowledge_row(rows[0]) if rows else None

    def insert_raw_document(
        self,
        *,
        sha256: str,
        source: str,
        original_name: str,
        stored_path: str,
        byte_size: int,
        row_count: int = 0,
        format: str = "",
        note: str | None = None,
        imported_at: int | None = None,
    ) -> tuple[int, bool]:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_raw_document(
                    sha256, source, original_name, stored_path, byte_size,
                    imported_at, row_count, format, note
                ) VALUES(?,?,?,?,?,?,?,?,?)
                """,
                (
                    sha256, source, original_name, stored_path, int(byte_size),
                    imported_at if imported_at is not None else self.now(),
                    int(row_count), format, note,
                ),
            )
            self._conn.commit()
            created = cur.rowcount > 0
        if created:
            return int(cur.lastrowid), True
        existing = self.get_raw_document_by_sha(sha256)
        return (int(existing["id"]) if existing else 0), False

    def list_raw_documents(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM knowledge_raw_document ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [self._decode_knowledge_row(r) for r in rows]

    # ---------- import / message / pair ----------
    def insert_knowledge_import(
        self,
        *,
        raw_document_id: int | None,
        sha256: str,
        source: str,
        format: str,
        original_name: str,
        total_rows: int,
        accepted_rows: int,
        messages_inserted: int,
        pairs_inserted: int,
        duplicates: int,
        dropped: int,
        stats: dict[str, Any] | None = None,
    ) -> int:
        cur = self._exec(
            """
            INSERT INTO knowledge_import(
                raw_document_id, sha256, source, format, original_name, imported_at,
                total_rows, accepted_rows, messages_inserted, pairs_inserted,
                duplicates, dropped, stats_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                raw_document_id, sha256, source, format, original_name, self.now(),
                int(total_rows), int(accepted_rows), int(messages_inserted),
                int(pairs_inserted), int(duplicates), int(dropped),
                json.dumps(stats or {}, ensure_ascii=False, default=str),
            ),
        )
        return int(cur.lastrowid)

    def list_knowledge_imports(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM knowledge_import ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [self._decode_knowledge_row(r) for r in rows]

    def insert_knowledge_message(
        self,
        *,
        import_id: int | None,
        uid: str,
        role: str,
        content: str,
        ts: int | None,
        msg_id: str,
        session_id: str,
        source: str,
        risk_flags: list[str] | None = None,
    ) -> bool:
        key = _sha1_text(f"{uid}|{role}|{ts or ''}|{content}")
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_message(
                    import_id, dedupe_key, uid, role, content, ts, msg_id,
                    session_id, source, risk_flags, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    import_id, key, str(uid), str(role), content, ts, str(msg_id),
                    session_id or "", source,
                    json.dumps(risk_flags or [], ensure_ascii=False), self.now(),
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_knowledge_messages(
        self, import_id: int | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        if import_id is not None:
            rows = self._query(
                "SELECT * FROM knowledge_message WHERE import_id=? ORDER BY id LIMIT ?",
                (import_id, limit),
            )
        else:
            rows = self._query(
                "SELECT * FROM knowledge_message ORDER BY id DESC LIMIT ?", (limit,)
            )
        return [self._decode_knowledge_row(r) for r in rows]

    def insert_knowledge_pair(
        self,
        *,
        import_id: int | None,
        uid: str,
        question: str,
        answer: str,
        category_key: str = "",
        product_key: str = "",
        source: str = "",
        confidence: float = 0.0,
        risk_flags: list[str] | None = None,
    ) -> bool:
        key = _sha1_text(f"{_norm_space(question)}|{_norm_space(answer)}")
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_pair(
                    dedupe_key, import_id, uid, question, answer, category_key,
                    product_key, source, confidence, risk_flags, created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key, import_id, str(uid), question, answer,
                    normalize_category_key(category_key), str(product_key or ""),
                    source, float(confidence or 0.0),
                    json.dumps(risk_flags or [], ensure_ascii=False), self.now(),
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_knowledge_pairs(self, limit: int = 1000) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM knowledge_pair ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [self._decode_knowledge_row(r) for r in rows]

    # ---------- product_category ----------
    def insert_product_category(self, item: dict[str, Any]) -> tuple[int, bool]:
        ck = normalize_category_key(item.get("category_key") or item.get("key"))
        name = str(item.get("name") or ck).strip()
        if not ck:
            raise ValueError("product_category 需要 category_key")
        status = normalize_review_status(item.get("status"), "pending")
        ts = self.now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO product_category(
                    category_key, name, aliases, keywords, attribute_schema, parent_key, description,
                    status, source, source_refs, confidence, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    ck, name or ck,
                    json.dumps(_to_key_list(item.get("aliases")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("keywords")), ensure_ascii=False),
                    json.dumps(list(item.get("attribute_schema") or []), ensure_ascii=False),
                    normalize_category_key(item.get("parent_key")),
                    str(item.get("description") or ""),
                    status, str(item.get("source") or ""),
                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                    float(item.get("confidence") or 0.0), ts, ts,
                ),
            )
            self._conn.commit()
            created = cur.rowcount > 0
            if created:
                return int(cur.lastrowid), True
        rows = self._query("SELECT id FROM product_category WHERE category_key=?", (ck,))
        return (int(rows[0]["id"]) if rows else 0), False

    def list_product_categories(self, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            st = normalize_review_status(status)
            rows = self._query(
                "SELECT * FROM product_category WHERE status=? ORDER BY category_key", (st,)
            )
        else:
            rows = self._query("SELECT * FROM product_category ORDER BY category_key")
        return [self._decode_knowledge_row(r) for r in rows]

    def get_product_category(self, category_key: str) -> dict[str, Any] | None:
        rows = self._query(
            "SELECT * FROM product_category WHERE category_key=?",
            (normalize_category_key(category_key),),
        )
        return self._decode_knowledge_row(rows[0]) if rows else None

    def update_product_category(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "name": "s", "aliases": "l", "keywords": "l", "parent_key": "s",
            "attribute_schema": "rawlist", "description": "s", "source": "s",
            "source_refs": "l", "confidence": "f",
            "status": "status", "reviewed_by": "s", "reviewed_at": "i", "review_note": "s",
        }
        self._knowledge_update("product_category", item_id, fields, allowed)
        rows = self._query("SELECT * FROM product_category WHERE id=?", (item_id,))
        return self._decode_knowledge_row(rows[0]) if rows else None

    def review_product_category(
        self, item_id: int, action: str, reviewer: str = "", note: str = ""
    ) -> dict[str, Any] | None:
        self._knowledge_review("product_category", item_id, action, reviewer, note)
        rows = self._query("SELECT * FROM product_category WHERE id=?", (item_id,))
        return self._decode_knowledge_row(rows[0]) if rows else None

    # ---------- corpus_intent ----------
    def insert_corpus_intent(self, item: dict[str, Any]) -> tuple[int, bool]:
        ik = str(item.get("intent_key") or item.get("key") or "").strip()
        if not ik:
            raise ValueError("corpus_intent 需要 intent_key")
        ck = normalize_category_key(item.get("category_key") or item.get("category"))
        key = _sha1_text(f"intent|{ik}|{ck}")
        status = normalize_review_status(item.get("status"), "pending")
        ts = self.now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO corpus_intent(
                    dedupe_key, intent_key, target_attr, name, category_key, description, examples,
                    keywords, negative_keywords, priority, status, source, source_refs,
                    confidence, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key, ik, str(item.get("target_attr") or ""), str(item.get("name") or ik), ck,
                    str(item.get("description") or ""),
                    json.dumps(_to_key_list(item.get("examples")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("keywords")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("negative_keywords")), ensure_ascii=False),
                    int(item.get("priority") or 0), status, str(item.get("source") or ""),
                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                    float(item.get("confidence") or 0.0), ts, ts,
                ),
            )
            self._conn.commit()
            if cur.rowcount > 0:
                return int(cur.lastrowid), True
        rows = self._query(
            "SELECT id FROM corpus_intent WHERE intent_key=? AND category_key=? ORDER BY id LIMIT 1",
            (ik, ck),
        )
        return (int(rows[0]["id"]) if rows else 0), False

    def list_corpus_intents(self, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = self._query(
                "SELECT * FROM corpus_intent WHERE status=? ORDER BY priority DESC, id",
                (normalize_review_status(status),),
            )
        else:
            rows = self._query(
                "SELECT * FROM corpus_intent ORDER BY priority DESC, id"
            )
        return [self._decode_knowledge_row(r) for r in rows]

    def update_corpus_intent(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "intent_key": "s", "target_attr": "s", "name": "s", "category_key": "ck", "description": "s",
            "examples": "l", "keywords": "l", "negative_keywords": "l", "priority": "i",
            "source": "s", "source_refs": "l", "confidence": "f", "status": "status",
            "reviewed_by": "s", "reviewed_at": "i", "review_note": "s",
        }
        self._knowledge_update("corpus_intent", item_id, fields, allowed)
        rows = self._query("SELECT * FROM corpus_intent WHERE id=?", (item_id,))
        return self._decode_knowledge_row(rows[0]) if rows else None

    def review_corpus_intent(
        self, item_id: int, action: str, reviewer: str = "", note: str = ""
    ) -> dict[str, Any] | None:
        self._knowledge_review("corpus_intent", item_id, action, reviewer, note)
        rows = self._query("SELECT * FROM corpus_intent WHERE id=?", (item_id,))
        return self._decode_knowledge_row(rows[0]) if rows else None

    # ---------- product_profile ----------
    @staticmethod
    def _norm_attributes(raw: Any) -> dict[str, dict[str, Any]]:
        src = _to_json_dict(raw)
        out: dict[str, dict[str, Any]] = {}
        for k, v in src.items():
            name = str(k).strip()
            if not name:
                continue
            if isinstance(v, dict):
                value = v.get("value")
                value = "" if value is None else str(value).strip()
                out[name] = {
                    "value": value,
                    "status": str(v.get("status") or ("inferred" if value else "unknown")),
                    "evidence": str(v.get("evidence") or ""),
                    "source_refs": _to_key_list(v.get("source_refs")),
                    "confidence": float(v.get("confidence") or 0.0),
                }
            else:
                value = str(v or "").strip()
                out[name] = {
                    "value": value,
                    "status": "inferred" if value else "unknown",
                    "evidence": "",
                    "source_refs": [],
                    "confidence": 0.0,
                }
        return out

    def insert_product_profile(self, item: dict[str, Any]) -> tuple[int, bool]:
        pk = str(item.get("product_key") or "").strip()
        ck = normalize_category_key(item.get("category_key") or item.get("category"))
        title = str(item.get("title") or "").strip()
        if not pk and not title:
            raise ValueError("product_profile 需要 product_key 或 title")
        if not title:
            title = pk
        if not pk:
            pk = f"{ck}:{title}" if ck else title
        key = _sha1_text(f"product|{ck}|{pk}|{_norm_space(title)}")
        status = normalize_review_status(item.get("status"), "pending")
        ts = self.now()
        attrs = self._norm_attributes(item.get("attributes"))
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO product_profile(
                    dedupe_key, product_key, category_key, title, aliases, keywords,
                    summary, selling_points, attributes, constraints, related_resources,
                    source, source_refs, confidence, risk_flags, status, version,
                    data_origin, loaded, catalog_item_id, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key, pk, ck, title,
                    json.dumps(_to_key_list(item.get("aliases")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("keywords")), ensure_ascii=False),
                    str(item.get("summary") or ""),
                    json.dumps(_to_key_list(item.get("selling_points")), ensure_ascii=False),
                    json.dumps(attrs, ensure_ascii=False),
                    json.dumps(list(item.get("constraints") or []), ensure_ascii=False),
                    json.dumps(list(item.get("related_resources") or []), ensure_ascii=False),
                    str(item.get("source") or ""),
                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                    float(item.get("confidence") or 0.0),
                    json.dumps(_to_key_list(item.get("risk_flags")), ensure_ascii=False),
                    status, int(item.get("version") or 1),
                    normalize_data_origin(item.get("data_origin", item.get("origin")), "real"),
                    1 if normalize_loaded(item.get("loaded"), True) else 0,
                    item.get("catalog_item_id"), ts, ts,
                ),
            )
            self._conn.commit()
            if cur.rowcount > 0:
                return int(cur.lastrowid), True
        rows = self._query("SELECT id FROM product_profile WHERE dedupe_key=?", (key,))
        return (int(rows[0]["id"]) if rows else 0), False

    def list_product_profiles(
        self,
        status: str | None = None,
        category_key: str | None = None,
        product_key: str | None = None,
        *,
        loaded_only: bool = False,
        origin: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM product_profile WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(normalize_review_status(status))
        if category_key is not None:
            sql += " AND category_key=?"
            params.append(normalize_category_key(category_key))
        if product_key is not None:
            sql += " AND product_key=?"
            params.append(str(product_key))
        if loaded_only:
            sql += " AND loaded=1"
        if origin is not None:
            sql += " AND data_origin=?"
            params.append(normalize_data_origin(origin))
        sql += " ORDER BY category_key, product_key, id"
        return [self._decode_product_profile(r) for r in self._query(sql, params)]

    def get_product_profile(self, item_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM product_profile WHERE id=?", (item_id,))
        return self._decode_product_profile(rows[0]) if rows else None

    def update_product_profile(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "product_key": "s", "category_key": "ck", "title": "s", "aliases": "l",
            "keywords": "l", "summary": "s", "selling_points": "l", "attributes": "attrs",
            "constraints": "rawlist", "related_resources": "rawlist", "source": "s",
            "source_refs": "l", "confidence": "f", "risk_flags": "l", "status": "status",
            "version": "i", "catalog_item_id": "raw", "reviewed_by": "s",
            "reviewed_at": "i", "review_note": "s",
            "data_origin": "origin", "origin": "origin", "loaded": "bool",
        }
        self._knowledge_update("product_profile", item_id, fields, allowed)
        return self.get_product_profile(item_id)

    def review_product_profile(
        self, item_id: int, action: str, reviewer: str = "", note: str = ""
    ) -> dict[str, Any] | None:
        self._knowledge_review("product_profile", item_id, action, reviewer, note)
        return self.get_product_profile(item_id)

    def set_product_loaded(self, item_id: int, loaded: bool) -> dict[str, Any] | None:
        self._exec(
            "UPDATE product_profile SET loaded=?, updated_at=? WHERE id=?",
            (1 if normalize_loaded(loaded, True) else 0, self.now(), int(item_id)),
        )
        return self.get_product_profile(item_id)

    def set_product_origin(self, item_id: int, origin: str) -> dict[str, Any] | None:
        self._exec(
            "UPDATE product_profile SET data_origin=?, updated_at=? WHERE id=?",
            (normalize_data_origin(origin), self.now(), int(item_id)),
        )
        return self.get_product_profile(item_id)

    # ---------- corpus_pack ----------
    def insert_corpus_pack(
        self,
        *,
        pack_key: str,
        name: str = "",
        version: str = "1.0",
        schema_version: str = "2.0",
        description: str = "",
        status: str = "imported",
        source: str = "",
        imported_by: str = "",
        counts: dict[str, Any] | None = None,
        conflicts: list[Any] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> int:
        cur = self._exec(
            """
            INSERT INTO corpus_pack(
                pack_key, name, version, schema_version, description, status, source,
                imported_at, imported_by, counts_json, conflicts_json, meta_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                pack_key, name or pack_key, str(version), str(schema_version),
                description, status, source, self.now(), imported_by,
                json.dumps(counts or {}, ensure_ascii=False),
                json.dumps(conflicts or [], ensure_ascii=False),
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )
        return int(cur.lastrowid)

    def list_corpus_packs(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM corpus_pack ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [self._decode_knowledge_row(r) for r in rows]

    # ---------- corpus_entry ----------
    @staticmethod
    def _norm_playbook(raw: Any, answer_text: str | None = None) -> dict[str, Any]:
        pb = _to_json_dict(raw)
        if answer_text is not None and not str(pb.get("answer") or "").strip():
            pb["answer"] = str(answer_text or "")
        out = dict(_PLAYBOOK_DEFAULTS)
        out["steps"] = []
        out["conditions"] = []
        out["negative_conditions"] = []
        out["slots"] = []
        out["allowed_tools"] = []
        out["escalate_conditions"] = []
        for k in ("steps", "conditions", "negative_conditions", "slots",
                  "allowed_tools", "escalate_conditions"):
            out[k] = _to_key_list(pb.get(k))
        out["answer"] = str(pb.get("answer") or "").strip()
        out["fallback_text"] = str(pb.get("fallback_text") or "").strip()
        out["followup_strategy"] = str(pb.get("followup_strategy") or "").strip()
        return out

    @staticmethod
    def _entry_scope(category_key: str, product_key: str) -> str:
        if product_key:
            return "product"
        if category_key:
            return "category"
        return "global"

    @staticmethod
    def _entry_dedupe_key(
        category_key: str, product_key: str, intent_key: str,
        variants: list[str], playbook: dict[str, Any],
    ) -> str:
        # 以「作用域 + 意图 + 首问法」作为条目唯一键：同一问法/口径若答案不同即冲突，
        # 语料包导入可按 conflict_policy 显式覆盖，避免同一问题出现两个互相矛盾的条目。
        v0 = _norm_space(variants[0] if variants else "")
        return _sha1_text(f"entry|{category_key}|{product_key}|{intent_key}|{v0}")

    def insert_corpus_entry(self, item: dict[str, Any]) -> tuple[int, bool]:
        ck = normalize_category_key(item.get("category_key") or item.get("category"))
        pk = str(item.get("product_key") or "").strip()
        ik = str(item.get("intent_key") or "").strip()
        raw_variants = item.get("question_variants")
        if raw_variants is None:
            raw_variants = item.get("question")
        variants = _to_key_list(raw_variants)
        playbook = self._norm_playbook(
            item.get("answer_playbook"), item.get("answer")
        )
        if not variants:
            raise ValueError("corpus_entry 需要 question_variants/question")
        if not playbook["answer"] and not playbook["steps"] and not playbook["fallback_text"]:
            raise ValueError("corpus_entry 需要 answer_playbook.answer 或 steps")
        status = normalize_review_status(item.get("status"), "pending")
        scope = self._entry_scope(ck, pk)
        key = self._entry_dedupe_key(ck, pk, ik, variants, playbook)
        ts = self.now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO corpus_entry(
                    dedupe_key, pack_id, intent_key, scope, category_key, product_key,
                    question_variants, answer_playbook, keywords, negative_keywords,
                    priority, status, version, confidence, source, source_refs,
                    risk_flags, data_origin, loaded, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key, item.get("pack_id"), ik, scope, ck, pk,
                    json.dumps(variants, ensure_ascii=False),
                    json.dumps(playbook, ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("keywords")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("negative_keywords")), ensure_ascii=False),
                    int(item.get("priority") or 0), status, int(item.get("version") or 1),
                    float(item.get("confidence") or 0.0), str(item.get("source") or ""),
                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("risk_flags")), ensure_ascii=False),
                    normalize_data_origin(item.get("data_origin", item.get("origin")), "real"),
                    1 if normalize_loaded(item.get("loaded"), True) else 0,
                    ts, ts,
                ),
            )
            self._conn.commit()
            if cur.rowcount > 0:
                return int(cur.lastrowid), True
        rows = self._query("SELECT id FROM corpus_entry WHERE dedupe_key=?", (key,))
        return (int(rows[0]["id"]) if rows else 0), False

    def list_corpus_entries(
        self,
        *,
        status: str | None = None,
        category_key: str | None = None,
        product_key: str | None = None,
        intent_key: str | None = None,
        scope: str | None = None,
        limit: int | None = None,
        loaded_only: bool = False,
        origin: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM corpus_entry WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(normalize_review_status(status))
        if category_key is not None:
            sql += " AND category_key=?"
            params.append(normalize_category_key(category_key))
        if product_key is not None:
            sql += " AND product_key=?"
            params.append(str(product_key))
        if intent_key is not None:
            sql += " AND intent_key=?"
            params.append(str(intent_key))
        if scope:
            sql += " AND scope=?"
            params.append(str(scope))
        if loaded_only:
            sql += " AND loaded=1"
        if origin is not None:
            sql += " AND data_origin=?"
            params.append(normalize_data_origin(origin))
        sql += " ORDER BY priority DESC, id ASC"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [self._decode_corpus_entry(r) for r in self._query(sql, params)]

    def get_corpus_entry(self, item_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM corpus_entry WHERE id=?", (item_id,))
        return self._decode_corpus_entry(rows[0]) if rows else None

    def update_corpus_entry(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_corpus_entry(item_id)
        if existing is None:
            return None
        f = dict(fields)
        ck = normalize_category_key(f.get("category_key", existing["category_key"]))
        pk = str(f.get("product_key", existing["product_key"]) or "").strip()
        ik = str(f.get("intent_key", existing.get("intent_key") or "") or "").strip()
        raw_variants = f.get("question_variants", f.get("question"))
        variants = (
            _to_key_list(raw_variants) if raw_variants is not None
            else list(existing.get("question_variants") or [])
        )
        raw_pb = f.get("answer_playbook")
        if raw_pb is None and "answer" in f:
            raw_pb = dict(existing.get("answer_playbook") or {})
            raw_pb["answer"] = str(f.get("answer") or "")
        playbook = (
            self._norm_playbook(raw_pb) if raw_pb is not None
            else dict(existing.get("answer_playbook") or {})
        )
        if not variants:
            raise ValueError("corpus_entry 需要至少一个 question_variants")
        if not playbook.get("answer") and not playbook.get("steps") and not playbook.get("fallback_text"):
            raise ValueError("corpus_entry 需要 answer_playbook.answer 或 steps")
        key = self._entry_dedupe_key(ck, pk, ik, variants, playbook)
        dup = self._query(
            "SELECT id FROM corpus_entry WHERE dedupe_key=? AND id!=?", (key, item_id)
        )
        if dup:
            raise ValueError(f"与已有语料条目重复(id={int(dup[0]['id'])})")
        scope = self._entry_scope(ck, pk)
        status = (
            normalize_review_status(f["status"])
            if "status" in f and f["status"] is not None
            else existing["status"]
        )
        keywords = (
            _to_key_list(f["keywords"]) if "keywords" in f else existing.get("keywords") or []
        )
        neg = (
            _to_key_list(f["negative_keywords"]) if "negative_keywords" in f
            else existing.get("negative_keywords") or []
        )
        source_refs = (
            _to_key_list(f["source_refs"]) if "source_refs" in f
            else existing.get("source_refs") or []
        )
        risk_flags = (
            _to_key_list(f["risk_flags"]) if "risk_flags" in f
            else existing.get("risk_flags") or []
        )
        priority = int(f.get("priority", existing.get("priority") or 0) or 0)
        version = int(f.get("version", existing.get("version") or 1) or 1)
        confidence = float(f.get("confidence", existing.get("confidence") or 0.0) or 0.0)
        source = str(f.get("source", existing.get("source") or "") or "")
        data_origin = normalize_data_origin(
            f.get("data_origin", f.get("origin", existing.get("data_origin"))), "real"
        )
        loaded = 1 if normalize_loaded(
            f.get("loaded", existing.get("loaded")), bool(existing.get("loaded", True))
        ) else 0
        reviewed_by = str(f.get("reviewed_by", existing.get("reviewed_by") or "") or "")
        reviewed_at = f.get("reviewed_at", existing.get("reviewed_at"))
        review_note = str(f.get("review_note", existing.get("review_note") or "") or "")
        self._exec(
            """
            UPDATE corpus_entry SET
                dedupe_key=?, intent_key=?, scope=?, category_key=?, product_key=?,
                question_variants=?, answer_playbook=?, keywords=?, negative_keywords=?,
                priority=?, status=?, version=?, confidence=?, source=?, source_refs=?,
                risk_flags=?, data_origin=?, loaded=?,
                reviewed_by=?, reviewed_at=?, review_note=?, updated_at=?
            WHERE id=?
            """,
            (
                key, ik, scope, ck, pk,
                json.dumps(variants, ensure_ascii=False),
                json.dumps(playbook, ensure_ascii=False),
                json.dumps(keywords, ensure_ascii=False),
                json.dumps(neg, ensure_ascii=False),
                priority, status, version, confidence, source,
                json.dumps(source_refs, ensure_ascii=False),
                json.dumps(risk_flags, ensure_ascii=False),
                data_origin, loaded,
                reviewed_by, reviewed_at, review_note, self.now(), item_id,
            ),
        )
        return self.get_corpus_entry(item_id)

    def review_corpus_entry(
        self, item_id: int, action: str, reviewer: str = "", note: str = ""
    ) -> dict[str, Any] | None:
        self._knowledge_review("corpus_entry", item_id, action, reviewer, note)
        return self.get_corpus_entry(item_id)

    def set_corpus_entry_loaded(self, item_id: int, loaded: bool) -> dict[str, Any] | None:
        self._exec(
            "UPDATE corpus_entry SET loaded=?, updated_at=? WHERE id=?",
            (1 if normalize_loaded(loaded, True) else 0, self.now(), int(item_id)),
        )
        return self.get_corpus_entry(item_id)

    def set_corpus_entry_origin(self, item_id: int, origin: str) -> dict[str, Any] | None:
        self._exec(
            "UPDATE corpus_entry SET data_origin=?, updated_at=? WHERE id=?",
            (normalize_data_origin(origin), self.now(), int(item_id)),
        )
        return self.get_corpus_entry(item_id)

    # ---------- knowledge_gap ----------
    def insert_knowledge_gap(self, item: dict[str, Any]) -> tuple[int, bool]:
        kind = str(item.get("kind") or "gap").strip().lower()
        if kind not in ("gap", "conflict"):
            kind = "gap"
        topic = str(item.get("topic") or "").strip()
        question = str(item.get("question") or "").strip()
        ck = normalize_category_key(item.get("category_key"))
        pk = str(item.get("product_key") or "").strip()
        ik = str(item.get("intent_key") or "").strip()
        detail = str(item.get("detail") or "").strip()
        key = _sha1_text(f"gap|{kind}|{topic}|{_norm_space(question)}|{ck}|{pk}")
        ts = self.now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO knowledge_gap(
                    dedupe_key, kind, topic, question, category_key, product_key,
                    intent_key, detail, evidence, source_refs, severity, status,
                    created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key, kind, topic, question, ck, pk, ik, detail,
                    json.dumps(_to_key_list(item.get("evidence")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                    str(item.get("severity") or "medium"), "open", ts, ts,
                ),
            )
            self._conn.commit()
            if cur.rowcount > 0:
                return int(cur.lastrowid), True
        rows = self._query("SELECT id FROM knowledge_gap WHERE dedupe_key=?", (key,))
        return (int(rows[0]["id"]) if rows else 0), False

    def list_knowledge_gaps(
        self, status: str | None = None, kind: str | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM knowledge_gap WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(status)
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return [self._decode_knowledge_row(r) for r in self._query(sql, params)]

    def update_knowledge_gap_status(self, item_id: int, status: str) -> None:
        if status not in ("open", "resolved", "dismissed"):
            raise ValueError("gap status 必须是 open/resolved/dismissed")
        self._exec(
            "UPDATE knowledge_gap SET status=?, updated_at=? WHERE id=?",
            (status, self.now(), item_id),
        )

    # ---------- policy_rule（数据化边界规则） ----------
    @staticmethod
    def _pattern_list(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            items = list(value)
        elif isinstance(value, str):
            s = value.strip()
            if not s:
                return []
            if s.startswith("["):
                try:
                    parsed = json.loads(s)
                    items = parsed if isinstance(parsed, list) else [parsed]
                except Exception:
                    items = [s]
            elif "\n" in s:
                items = [x for x in s.splitlines() if x.strip()]
            elif "||" in s:
                items = s.split("||")
            else:
                items = [s]
        else:
            items = [value]
        out: list[str] = []
        for it in items:
            s = str(it or "").strip()
            if s and s not in out:
                out.append(s)
        return out

    @staticmethod
    def _policy_rule_key(rule_id: str, scope: str, category_key: str,
                         product_key: str, fulfillment: str) -> str:
        return _sha1_text(
            f"policy|{rule_id}|{scope}|{normalize_category_key(category_key)}|{product_key}|{fulfillment}"
        )

    def seed_builtin_policy_rules(self) -> dict[str, int]:
        """写入内置通用底线 + legacy 可选履约规则（approved/enabled；幂等）。

        已有同 dedupe_key 的内置规则会用最新定义做非破坏性同步（例如旧版
        privacy_other_people 正则过宽，需要随版本更新）；用户自行创建或改过
        source 的规则不会被覆盖，只跳过。
        """
        try:
            from knowledge.baseline_rules import (
                BASELINE_RULES_NORM, LEGACY_DIGITAL_RULES_NORM,
            )
        except Exception:
            return {"created": 0, "duplicates": 0}
        created = dup = updated = 0
        for rule in list(BASELINE_RULES_NORM) + list(LEGACY_DIGITAL_RULES_NORM):
            try:
                item = {**rule, "status": "approved", "enabled": True}
                rule_id = str(item.get("rule_id") or item.get("id") or "").strip()
                if not rule_id:
                    continue
                scope = str(item.get("scope") or "baseline").strip().lower()
                ck = normalize_category_key(item.get("category_key"))
                pk = str(item.get("product_key") or "").strip()
                fulfillment = str(item.get("fulfillment") or "").strip()
                key = self._policy_rule_key(rule_id, scope, ck, pk, fulfillment)
                existed = self._query(
                    "SELECT * FROM policy_rule WHERE dedupe_key=?", (key,),
                )
                if existed:
                    old = self._decode_knowledge_row(existed[0])
                    source_old = str(old.get("source") or "")
                    # 仅同步内置自带规则；用户自建/改过 source 的规则不覆盖。
                    if source_old.startswith("builtin:"):
                        pats = self._pattern_list(item.get("patterns"))
                        new_vals = (
                            str(item.get("title") or rule_id),
                            str(item.get("trigger_mode") or "regex").strip().lower(),
                            pats,
                            str(item.get("action") or "escalate").strip().lower(),
                            str(item.get("risk") or "").strip().lower() or {
                                "allow": "none", "review": "medium",
                                "escalate": "high", "block": "critical",
                            }.get(str(item.get("action") or "escalate").strip().lower(), "high"),
                            bool(item.get("advisory")),
                            bool(item.get("honesty")),
                            str(item.get("reason") or ""),
                            str(item.get("reply") or ""),
                            _to_key_list(item.get("forbidden_actions") or item.get("forbidden")),
                            _to_key_list(item.get("allowed_tools")),
                            int(item.get("priority") or 0),
                        )
                        old_vals = (
                            str(old.get("title") or ""),
                            str(old.get("trigger_mode") or ""),
                            list(old.get("patterns") or []),
                            str(old.get("action") or ""),
                            str(old.get("risk") or ""),
                            bool(old.get("advisory")),
                            bool(old.get("honesty")),
                            str(old.get("reason") or ""),
                            str(old.get("reply") or ""),
                            list(old.get("forbidden_actions") or []),
                            list(old.get("allowed_tools") or []),
                            int(old.get("priority") or 0),
                        )
                        if new_vals != old_vals:
                            self._exec(
                                """
                                UPDATE policy_rule SET
                                    title=?, trigger_mode=?, patterns=?, action=?, risk=?,
                                    advisory=?, honesty=?, reason=?, reply=?,
                                    forbidden_actions=?, allowed_tools=?, priority=?,
                                    enabled=1, status='approved', source=?,
                                    source_refs=?, evidence=?,
                                    version=COALESCE(version, 1) + 1, updated_at=?
                                WHERE dedupe_key=? AND source LIKE 'builtin:%'
                                """,
                                (
                                    new_vals[0], new_vals[1],
                                    json.dumps(new_vals[2], ensure_ascii=False),
                                    new_vals[3], new_vals[4],
                                    1 if new_vals[5] else 0, 1 if new_vals[6] else 0,
                                    new_vals[7], new_vals[8],
                                    json.dumps(new_vals[9], ensure_ascii=False),
                                    json.dumps(new_vals[10], ensure_ascii=False),
                                    new_vals[11], str(item.get("source") or ""),
                                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                                    json.dumps(_to_key_list(item.get("evidence")), ensure_ascii=False),
                                    self.now(), key,
                                ),
                            )
                            updated += 1
                            continue
                    dup += 1
                    continue
                _id, is_new = self.insert_policy_rule(item)
                created += 1 if is_new else 0
                dup += 0 if is_new else 1
            except Exception:
                continue
        return {"created": created, "duplicates": dup, "updated": updated}

    def insert_policy_rule(self, item: dict[str, Any]) -> tuple[int, bool]:
        rule_id = str(item.get("rule_id") or item.get("id") or "").strip()
        if not rule_id:
            raise ValueError("policy_rule 需要 rule_id")
        scope = str(item.get("scope") or "baseline").strip().lower()
        if scope not in ("baseline", "shop", "category", "product"):
            raise ValueError(f"policy_rule scope 不支持: {scope}")
        action = str(item.get("action") or "escalate").strip().lower()
        if action not in ("allow", "review", "escalate", "block"):
            raise ValueError(f"policy_rule action 不支持: {action}")
        ck = normalize_category_key(item.get("category_key"))
        pk = str(item.get("product_key") or "").strip()
        if scope == "category" and not ck:
            raise ValueError("scope=category 需要 category_key")
        if scope == "product" and not pk:
            raise ValueError("scope=product 需要 product_key")
        fulfillment = str(item.get("fulfillment") or "").strip()
        trigger_mode = str(item.get("trigger_mode") or "regex").strip().lower()
        if trigger_mode not in ("regex", "keyword"):
            raise ValueError(f"trigger_mode 不支持: {trigger_mode}")
        patterns = self._pattern_list(item.get("patterns"))
        if not patterns:
            raise ValueError("policy_rule 需要 patterns")
        if trigger_mode == "regex":
            for p in patterns:
                try:
                    re.compile(p, re.IGNORECASE)
                except re.error as e:
                    raise ValueError(f"非法正则 {p!r}: {e}")
        risk = str(item.get("risk") or "").strip().lower() or {
            "allow": "none", "review": "medium", "escalate": "high", "block": "critical",
        }[action]
        status = normalize_review_status(item.get("status"), "pending")
        key = self._policy_rule_key(rule_id, scope, ck, pk, fulfillment)
        ts = self.now()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO policy_rule(
                    dedupe_key, rule_id, title, scope, category_key, product_key, fulfillment,
                    trigger_mode, patterns, action, risk, advisory, honesty, reason, reply,
                    forbidden_actions, allowed_tools, priority, enabled, status, version,
                    confidence, source, source_refs, evidence, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    key, rule_id, str(item.get("title") or rule_id), scope, ck, pk, fulfillment,
                    trigger_mode, json.dumps(patterns, ensure_ascii=False), action, risk,
                    1 if item.get("advisory") else 0, 1 if item.get("honesty") else 0,
                    str(item.get("reason") or ""), str(item.get("reply") or ""),
                    json.dumps(_to_key_list(item.get("forbidden_actions") or item.get("forbidden")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("allowed_tools")), ensure_ascii=False),
                    int(item.get("priority") or 0),
                    1 if item.get("enabled", True) in (True, 1, "1", "true", "yes", "on") else 0,
                    status, int(item.get("version") or 1), float(item.get("confidence") or 0.0),
                    str(item.get("source") or ""),
                    json.dumps(_to_key_list(item.get("source_refs")), ensure_ascii=False),
                    json.dumps(_to_key_list(item.get("evidence")), ensure_ascii=False),
                    ts, ts,
                ),
            )
            self._conn.commit()
            if cur.rowcount > 0:
                return int(cur.lastrowid), True
        rows = self._query("SELECT id FROM policy_rule WHERE dedupe_key=?", (key,))
        return (int(rows[0]["id"]) if rows else 0), False

    def list_policy_rules(
        self,
        *,
        status: str | None = None,
        enabled: bool | None = None,
        scope: str | None = None,
        category_key: str | None = None,
        product_key: str | None = None,
        fulfillment: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM policy_rule WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status=?"
            params.append(normalize_review_status(status))
        if enabled is not None:
            sql += " AND enabled=?"
            params.append(1 if enabled else 0)
        if scope:
            sql += " AND scope=?"
            params.append(str(scope))
        if category_key is not None:
            sql += " AND category_key=?"
            params.append(normalize_category_key(category_key))
        if product_key is not None:
            sql += " AND product_key=?"
            params.append(str(product_key))
        if fulfillment is not None:
            sql += " AND fulfillment=?"
            params.append(str(fulfillment))
        sql += " ORDER BY priority DESC, id ASC"
        out: list[dict[str, Any]] = []
        for r in self._query(sql, params):
            d = self._decode_knowledge_row(r)
            d["action"] = d.get("action") or "escalate"
            d["advisory"] = bool(d.get("advisory"))
            d["honesty"] = bool(d.get("honesty"))
            d["enabled"] = bool(d.get("enabled", 1))
            if not d.get("forbidden_actions") and d.get("forbidden"):
                d["forbidden_actions"] = d.get("forbidden")
            out.append(d)
        return out

    def get_policy_rule(self, item_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM policy_rule WHERE id=?", (int(item_id),))
        if not rows:
            return None
        d = self._decode_knowledge_row(rows[0])
        d["advisory"] = bool(d.get("advisory"))
        d["honesty"] = bool(d.get("honesty"))
        d["enabled"] = bool(d.get("enabled", 1))
        return d

    def update_policy_rule(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_policy_rule(item_id)
        if existing is None:
            return None
        f = dict(fields)
        allowed_simple = {
            "title": "s", "reason": "s", "reply": "s", "source": "s",
            "reviewed_by": "s", "review_note": "s", "version": "i",
            "priority": "i", "confidence": "f", "risk": "s", "fulfillment": "s",
            "trigger_mode": "s",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, kind in allowed_simple.items():
            if k in f and f[k] is not None:
                if k == "trigger_mode" and str(f[k]) not in ("regex", "keyword"):
                    raise ValueError("trigger_mode 不支持")
                sets.append(f"{k}=?")
                params.append(float(f[k]) if kind == "f" else int(f[k]) if kind == "i" else str(f[k]))
        if "action" in f:
            act = str(f["action"]).strip().lower()
            if act not in ("allow", "review", "escalate", "block"):
                raise ValueError("action 不支持")
            sets.append("action=?")
            params.append(act)
        if "patterns" in f:
            pats = self._pattern_list(f["patterns"])
            if not pats:
                raise ValueError("patterns 不能为空")
            if str(f.get("trigger_mode", existing.get("trigger_mode")) or "regex") == "regex":
                for p in pats:
                    re.compile(p, re.IGNORECASE)
            sets.append("patterns=?")
            params.append(json.dumps(pats, ensure_ascii=False))
        for src, col in (
            ("forbidden_actions", "forbidden_actions"), ("forbidden", "forbidden_actions"),
            ("allowed_tools", "allowed_tools"), ("source_refs", "source_refs"),
            ("evidence", "evidence"),
        ):
            if src in f:
                sets.append(f"{col}=?")
                params.append(json.dumps(_to_key_list(f[src]), ensure_ascii=False))
        for col in ("advisory", "honesty", "enabled"):
            if col in f:
                sets.append(f"{col}=?")
                params.append(1 if f[col] in (True, 1, "1", "true", "yes", "on") else 0)
        if "scope" in f:
            sc = str(f["scope"]).strip().lower()
            if sc not in ("baseline", "shop", "category", "product"):
                raise ValueError("scope 不支持")
            sets.append("scope=?")
            params.append(sc)
        if "category_key" in f:
            sets.append("category_key=?")
            params.append(normalize_category_key(f["category_key"]))
        if "product_key" in f:
            sets.append("product_key=?")
            params.append(str(f["product_key"] or "").strip())
        if "status" in f and f["status"] is not None:
            sets.append("status=?")
            params.append(normalize_review_status(f["status"]))
        if not sets:
            return existing
        sets.append("updated_at=?")
        params.append(self.now())
        params.append(int(item_id))
        self._exec(f"UPDATE policy_rule SET {', '.join(sets)} WHERE id=?", params)
        return self.get_policy_rule(item_id)

    def review_policy_rule(
        self, item_id: int, action: str, reviewer: str = "", note: str = ""
    ) -> dict[str, Any] | None:
        self._knowledge_review("policy_rule", int(item_id), action, reviewer, note)
        return self.get_policy_rule(item_id)

    def set_policy_rule_enabled(self, item_id: int, enabled: bool) -> dict[str, Any] | None:
        self._exec(
            "UPDATE policy_rule SET enabled=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, self.now(), int(item_id)),
        )
        return self.get_policy_rule(item_id)

    # ---------- 内部通用 update/review ----------
    def _knowledge_update(
        self, table: str, item_id: int, fields: dict[str, Any], allowed: dict[str, str]
    ) -> None:
        if table not in (
            "product_category", "product_profile", "corpus_intent", "corpus_entry",
            "policy_rule",
        ):
            raise ValueError(f"unsupported table {table}")
        sets: list[str] = []
        params: list[Any] = []
        for k, v in (fields or {}).items():
            if k not in allowed or v is None:
                continue
            kind = allowed[k]
            if kind == "s":
                val: Any = str(v)
            elif kind == "ck":
                val = normalize_category_key(v)
            elif kind == "l":
                val = json.dumps(_to_key_list(v), ensure_ascii=False)
            elif kind == "rawlist":
                val = json.dumps(list(v) if isinstance(v, (list, tuple)) else [v], ensure_ascii=False)
            elif kind == "attrs":
                val = json.dumps(self._norm_attributes(v), ensure_ascii=False)
            elif kind == "status":
                val = normalize_review_status(v)
            elif kind == "origin":
                val = normalize_data_origin(v)
            elif kind == "bool":
                val = 1 if normalize_loaded(v) else 0
            elif kind == "f":
                val = float(v)
            elif kind == "i":
                val = int(v)
            else:
                val = v
            sets.append(f"{k}=?")
            params.append(val)
        if not sets:
            return
        sets.append("updated_at=?")
        params.append(self.now())
        params.append(int(item_id))
        self._exec(f"UPDATE {table} SET {', '.join(sets)} WHERE id=?", params)

    def _knowledge_review(
        self, table: str, item_id: int, action: str, reviewer: str, note: str
    ) -> None:
        if table not in (
            "product_category", "product_profile", "corpus_intent", "corpus_entry",
            "policy_rule",
        ):
            raise ValueError(f"unsupported table {table}")
        act = str(action or "").strip().lower()
        if act in ("approve", "approved", "pass", "enable"):
            status = "approved"
        elif act in ("reject", "rejected", "disable"):
            status = "rejected"
        elif act in ("reset", "pending", "reopen", "draft"):
            status = "pending"
        else:
            raise ValueError(f"不支持的审核动作 {action!r}（approve/reject/reset）")
        self._exec(
            f"UPDATE {table} SET status=?, reviewed_by=?, reviewed_at=?, review_note=?, "
            "updated_at=? WHERE id=?",
            (status, str(reviewer or ""), self.now(), str(note or ""), self.now(), int(item_id)),
        )


# 模块级单例
_default: Store | None = None


def get() -> Store:
    global _default
    if _default is None:
        _default = Store()
    return _default
