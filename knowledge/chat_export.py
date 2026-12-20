"""导出聊天记录（固定入口 + 自动探测 + 明确反馈）

定位：
    一键收集 pddbot 当前可得到的聊天记录，**无论有 0 条还是 N 条都生成导出包与
    report.json**，让界面/脚本始终得到确定、可解释的反馈。
    本模块只读工作台数据，不附着/不控制客户端，不加载 SQLCipher，不尝试解密
    WBChat 加密库，也不写工作台目录。

数据源（按可用性自动探测）：
    1. pddbot 已落库的 chat_message（捕获/测试会话记录）；
    2. PddWorkbench 的明文逻辑备份 `message.db-mmbak`（DBbackup v2 格式；
       备份内可能只有表结构、没有 INSERT 行，本模块会如实区分）；
    3. WBChat `message.db` 若未来为明文 SQLite，则只读读取（当前版本为 SQLCipher
       加密文件，探测到即跳过并记录原因）。

输出（每次调用唯一目录，不覆盖旧包）：
    <export_root>/<YYYYMMDD-HHMMSS>[_n]/
        messages.jsonl    # 标准聊天记录；0 条时为 0 字节空文件
        report.json       # 反馈、来源计数、探测信息、空记录原因、导入结果
    若有记录，再按既有不可变归档/脱敏配对流程导入知识库：
        raw_chats/chat_export/<timestamp>_<sha12>_chat_export_<stamp>.jsonl
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import zlib
from pathlib import Path
from typing import Any, Iterable

from . import workbench as workbench_mod
from .sanitize import normalize_role

BACKUP_MAGIC = b"\x00dBbAk"
BACKUP_VERSION = 2
BACKUP_HEADER_SIZE = 16
MAX_BACKUP_BYTES = 64 * 1024 * 1024
MAX_BACKUP_DECOMPRESSED = 128 * 1024 * 1024
MAX_BACKUP_STATEMENTS = 50_000
MAX_EXPORT_RECORDS = 50_000
MAX_TEXT_CHARS = 20_000
MAX_PLAIN_DB_ROWS = 20_000

_SQL_START_RE = re.compile(
    r"^\s*(?:CREATE|INSERT|REPLACE|DELETE|UPDATE|BEGIN|COMMIT|END|ROLLBACK|"
    r"PRAGMA|ANALYZE|VACUUM|ATTACH|DETACH|ALTER|DROP)\b",
    re.IGNORECASE,
)
_CREATE_TABLE_RE = re.compile(
    r'^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?'
    r"(message\d+|session|sqlite_sequence)\b",
    re.IGNORECASE,
)
_CREATE_INDEX_RE = re.compile(
    r'^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?\S+\s+ON\s+'
    r'["`\[]?(message\d+|session)\b',
    re.IGNORECASE,
)
_WRITE_TABLE_RE = re.compile(
    r'^\s*(?:INSERT|REPLACE)(?:\s+OR\s+\w+)?\s+INTO\s+["`\[]?'
    r"(message\d+|session|sqlite_sequence)\b",
    re.IGNORECASE,
)
_DELETE_TABLE_RE = re.compile(
    r'^\s*DELETE\s+FROM\s+["`\[]?(message\d+|session|sqlite_sequence)\b',
    re.IGNORECASE,
)
_MSG_TABLE_RE = re.compile(r"^message\d+$")

_ROLE_SELF = {
    "self", "seller", "merchant", "mall", "mall_cs", "mallcs", "cs", "kf",
    "service", "staff", "agent", "客服", "商家", "商家客服", "人工", "人工客服",
}
_ROLE_USER = {
    "user", "buyer", "customer", "client", "顾客", "客户", "买家",
}


class ChatExportError(RuntimeError):
    """导出包无法创建等导出层错误（来源解析错误不抛出，记录到报告）。"""


def _u16(data: bytes, start: int) -> int:
    return int.from_bytes(data[start:start + 2], "little")


def _u32(data: bytes, start: int) -> int:
    return int.from_bytes(data[start:start + 4], "little")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8", errors="replace")
        except Exception:
            return ""
    return str(value)


def _clip_text(value: Any, limit: int = MAX_TEXT_CHARS) -> str:
    text = _text(value)
    if len(text) > limit:
        return text[:limit]
    return text


def _extract_content(raw: Any, msg_type: Any) -> str:
    """从 msg_content 取可读文本；JSON 内容尝试提取常见文本字段。

    非文本且无文本内容的消息返回空字符串（调用方只统计 skipped_non_text）。
    """
    text = _text(raw).strip()
    if not text:
        return ""
    if text[:1] in "{[":
        try:
            obj = json.loads(text)
        except (ValueError, TypeError):
            return _clip_text(text)
        found: list[str] = []

        def walk(node: Any) -> None:
            if len(found) >= 3:
                return
            if isinstance(node, str):
                s = node.strip()
                if s and len(s) <= 4_000:
                    found.append(s)
            elif isinstance(node, dict):
                for key in ("text", "content", "message", "msg", "title", "desc",
                            "summary", "plain_text", "plainText"):
                    if key in node and isinstance(node[key], (str, int, float)):
                        v = str(node[key]).strip()
                        if v:
                            found.append(v)
                            break
                if not found:
                    for value in node.values():
                        if isinstance(value, (dict, list, str)):
                            walk(value)
                if not found:
                    for value in node.values():
                        if isinstance(value, (dict, list, str)):
                            walk(value)
            elif isinstance(node, list):
                for value in node:
                    if isinstance(value, (dict, list, str)):
                        walk(value)

        walk(obj)
        if found:
            return _clip_text(" ".join(dict.fromkeys(found)))
        return "" if msg_type not in (0, None, "") else _clip_text(text)
    return _clip_text(text)


def _role_from_sender(sender: Any, sender_name: Any = "") -> str:
    """从 WBChat sender 列推断角色；未知时保守当作用户消息。

    备注：不同版本 WBChat 的 sender 可能为 buyer/self 字符串或数字枚举。
    这里对 1=用户、2=商家/客服、3=系统 作通用映射；字符串按常见别名/名称推断。
    若后续拿到真实样本证实枚举相反，只需改本函数。
    """
    s = _text(sender).strip().lower()
    if s in _ROLE_USER:
        return "user"
    if s in _ROLE_SELF:
        return "mall_cs"
    if s == "1":
        return "user"
    if s == "2":
        return "mall_cs"
    if s in ("0", "3", "system", "sys", "bot", "机器人", "系统"):
        return "system"
    name = _text(sender_name).strip()
    if any(k in name for k in ("客服", "商家", "小二", "店铺")):
        return "mall_cs"
    if any(k in name for k in ("买家", "顾客", "客户")):
        return "user"
    if s.startswith(("buyer", "user", "customer")):
        return "user"
    return "user"


def _safe_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    if n > 10_000_000_000:  # 毫秒时间戳 → 秒
        n //= 1000
    return n


def _parse_mmbak_file(path: Path) -> dict[str, Any]:
    """解析 DBbackup v2 的 `-mmbak` 明文备份，返回 statements 与探测元数据。"""
    stat = path.stat()
    meta: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "byte_size": stat.st_size,
        "ok": False,
        "version": None,
        "statement_count": 0,
        "create_table_count": 0,
        "create_index_count": 0,
        "insert_count": 0,
        "message_insert_count": 0,
        "unknown_record_count": 0,
        "error": "",
        "statements": [],
    }
    try:
        if stat.st_size <= 0 or stat.st_size > MAX_BACKUP_BYTES:
            raise ValueError(f"备份大小超限或为空: {stat.st_size}")
        raw = path.read_bytes()
        if len(raw) < BACKUP_HEADER_SIZE or raw[:6] != BACKUP_MAGIC:
            raise ValueError("不是 DBbackup v2 备份（magic 不匹配）")
        version = _u16(raw, 6)
        meta["version"] = version
        if version != BACKUP_VERSION:
            raise ValueError(f"不支持的备份版本: {version}")
        compressed_size = _u32(raw, 12)
        payload = raw[BACKUP_HEADER_SIZE:(
            BACKUP_HEADER_SIZE + compressed_size
            if compressed_size > 0 else len(raw)
        )]
        if not payload:
            raise ValueError("备份压缩负载为空")
        dec = zlib.decompressobj()
        blob = dec.decompress(payload, MAX_BACKUP_DECOMPRESSED + 1)
        if len(blob) > MAX_BACKUP_DECOMPRESSED:
            raise ValueError("备份解压后超过大小上限")
        tail = dec.flush()
        if tail:
            blob += tail
        if len(blob) > MAX_BACKUP_DECOMPRESSED:
            raise ValueError("备份解压后超过大小上限")
        if not dec.eof:
            raise ValueError("备份 zlib 负载不完整")

        pos = 0
        statements: list[str] = []
        while pos < len(blob):
            if len(statements) >= MAX_BACKUP_STATEMENTS:
                raise ValueError("备份语句数量超过上限")
            if pos + 3 > len(blob):
                raise ValueError(f"备份记录头不完整（偏移 {pos}）")
            op = blob[pos]
            ln = _u16(blob, pos + 1)
            pos += 3
            if ln == 0:
                meta["unknown_record_count"] += 1
                continue
            if pos + ln > len(blob):
                raise ValueError(f"备份记录负载越界（偏移 {pos}，长度 {ln}）")
            payload_bytes = blob[pos:pos + ln]
            pos += ln
            try:
                sql = payload_bytes.decode("utf-8")
            except UnicodeDecodeError:
                meta["unknown_record_count"] += 1
                continue
            if op == 0x81 or _SQL_START_RE.match(sql):
                s = sql.strip()
                if not s:
                    continue
                statements.append(s)
                up = s.upper()
                if up.startswith("CREATE TABLE"):
                    meta["create_table_count"] += 1
                elif " INDEX " in up[:40]:
                    meta["create_index_count"] += 1
                elif up.startswith(("INSERT", "REPLACE")):
                    meta["insert_count"] += 1
                    if _WRITE_TABLE_RE.match(s) and _WRITE_TABLE_RE.match(s).group(1).startswith("message"):
                        meta["message_insert_count"] += 1
            else:
                meta["unknown_record_count"] += 1

        meta["statements"] = statements
        meta["statement_count"] = len(statements)
        meta["ok"] = True
        meta["decompressed_size"] = len(blob)
    except Exception as exc:  # noqa: BLE001 - 单个坏备份不应中断整次导出
        meta["error"] = f"{type(exc).__name__}: {exc}"
    return meta


def _load_statements_to_sqlite(statements: Iterable[str]) -> tuple[sqlite3.Connection, dict[str, int]]:
    """把白名单内的 messageNN/session 相关 SQL 装进内存 SQLite 以便提取行。"""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    stats = {"executed": 0, "skipped": 0, "failed": 0}
    for stmt in statements:
        s = str(stmt or "").strip()
        if not s:
            continue
        target = None
        m = (_CREATE_TABLE_RE.match(s) or _CREATE_INDEX_RE.match(s)
             or _WRITE_TABLE_RE.match(s) or _DELETE_TABLE_RE.match(s))
        if m:
            target = m.group(1)
        if not target:
            stats["skipped"] += 1
            continue
        try:
            con.execute(s)
            stats["executed"] += 1
        except sqlite3.Error:
            stats["failed"] += 1
    return con, stats


def _session_titles(con: sqlite3.Connection) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        exists = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session'"
        ).fetchone()
        if not exists:
            return out
        cols = {r[1] for r in con.execute('PRAGMA table_info("session")')}
        if "uid" not in cols:
            return out
        title_col = "title" if "title" in cols else None
        if title_col:
            for r in con.execute(f'SELECT uid, "{title_col}" AS title FROM session'):
                uid = _text(r["uid"]).strip()
                if uid:
                    out[uid] = _text(r["title"]).strip()[:120]
    except sqlite3.Error:
        pass
    return out


def _extract_records_from_sqlite(
    con: sqlite3.Connection,
    *,
    source: str,
    max_records: int,
    default_uid: str = "default",
) -> dict[str, Any]:
    """从已加载的 SQLite 连接提取 messageNN 行并转为可导入 JSONL 记录。"""
    tables = [
        str(r[0]) for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        if _MSG_TABLE_RE.match(str(r[0]))
    ]
    titles = _session_titles(con)
    tables.sort()
    records: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "tables_scanned": len(tables),
        "rows_total": 0,
        "exported": 0,
        "skipped_empty": 0,
        "skipped_non_text": 0,
        "truncated": False,
        "role_counts": {"user": 0, "mall_cs": 0, "system": 0},
    }
    if not tables:
        return {"records": records, "stats": stats}

    for table in tables:
        if len(records) >= max_records:
            stats["truncated"] = True
            break
        cols = {str(r[1]) for r in con.execute(f'PRAGMA table_info("{table}")')}
        wanted = [
            "msg_id", "sid", "ts", "sender", "sender_name", "from_id", "to_id",
            "msg_type", "msg_subtype", "msg_content", "msg_detail", "ext_data",
        ]
        select_cols = [c for c in wanted if c in cols]
        if not select_cols:
            continue
        sql = f'SELECT {", ".join(chr(34) + c + chr(34) for c in select_cols)} FROM "{table}"'
        if "ts" in cols and "msg_id" in cols:
            sql += " ORDER BY ts ASC, msg_id ASC"
        try:
            rows = con.execute(sql).fetchall()
        except sqlite3.Error:
            continue
        for row in rows:
            stats["rows_total"] += 1
            if len(records) >= max_records:
                stats["truncated"] = True
                break
            d = {k: row[k] for k in row.keys()}
            content = _extract_content(d.get("msg_content"), d.get("msg_type"))
            if not content:
                detail = _text(d.get("msg_detail")).strip()
                if detail and not detail.startswith(("{", "[")):
                    content = _extract_content(detail, d.get("msg_type"))
            if not content:
                if _text(d.get("msg_content")).strip():
                    stats["skipped_non_text"] += 1
                else:
                    stats["skipped_empty"] += 1
                continue
            sender = d.get("sender")
            raw_role = _role_from_sender(sender, d.get("sender_name"))
            role = normalize_role(raw_role)
            if role not in ("user", "mall_cs", "system"):
                role = "user"
            if role == "system":
                stats["skipped_non_text"] += 1
                continue
            sid = _text(d.get("sid")).strip() or default_uid
            msg_id_raw = _text(d.get("msg_id")).strip()
            msg_id = msg_id_raw or f"{source}:{sid}:{d.get('ts') or ''}:{len(records)}"
            rec = {
                "uid": sid,
                "session_id": sid,
                "msg_id": msg_id,
                "ts": _safe_int(d.get("ts")),
                "role": role,
                "content": content,
                "source": source,
                "sender_raw": _text(sender),
                "sender_name": _text(d.get("sender_name")),
            }
            if sid in titles:
                rec["session_title"] = titles[sid]
            records.append(rec)
            stats["exported"] += 1
            stats["role_counts"][role] = stats["role_counts"].get(role, 0) + 1
    return {"records": records, "stats": stats}


def _probe_wbchat_dir(wbchat_data_dir: Path, max_records: int) -> dict[str, Any]:
    """只读探测并提取 WBChat 的明文中转（明文备份/明文 SQLite）。"""
    out: dict[str, Any] = {
        "dir": str(wbchat_data_dir),
        "exists": wbchat_data_dir.is_dir(),
        "account_dirs": 0,
        "message_dbs": 0,
        "encrypted_dbs": 0,
        "backup_files": [],
        "plain_db_files": [],
        "records": [],
        "records_total": 0,
        "backup_statement_count": 0,
        "backup_insert_count": 0,
        "backup_message_insert_count": 0,
        "warnings": [],
    }
    if not wbchat_data_dir.is_dir():
        return out
    try:
        subs = sorted(p for p in wbchat_data_dir.iterdir() if p.is_dir())
    except OSError as exc:
        out["warnings"].append(f"无法列出工作台数据目录: {exc}")
        return out
    out["account_dirs"] = len(subs)
    for acct in subs:
        msg_db = acct / "message.db"
        if msg_db.exists():
            out["message_dbs"] += 1
            magic = b""
            try:
                with open(msg_db, "rb") as fh:
                    magic = fh.read(16)
            except OSError:
                pass
            if magic.startswith(workbench_mod.SQLITE_MAGIC):
                info = {"path": str(msg_db), "byte_size": msg_db.stat().st_size, "ok": False, "error": "", "rows_total": 0, "exported": 0}
                try:
                    uri = "file:" + msg_db.resolve().as_posix() + "?mode=ro"
                    con = sqlite3.connect(uri, uri=True)
                    con.row_factory = sqlite3.Row
                    try:
                        ex = _extract_records_from_sqlite(
                            con, source="workbench_plain_db", max_records=max_records,
                            default_uid=acct.name,
                        )
                    finally:
                        con.close()
                    info.update({"ok": True, **{k: v for k, v in ex["stats"].items() if k != "role_counts"}, "role_counts": ex["stats"].get("role_counts", {})})
                    out["records"].extend(ex["records"])
                    out["records_total"] += len(ex["records"])
                except Exception as exc:  # noqa: BLE001
                    info["error"] = f"{type(exc).__name__}: {exc}"
                out["plain_db_files"].append(info)
            else:
                out["encrypted_dbs"] += 1

        for backup_name, is_session in (("message.db-mmbak", False), ("session.db-mmbak", True)):
            bp = acct / backup_name
            if not bp.exists():
                continue
            parsed = _parse_mmbak_file(bp)
            meta = {k: v for k, v in parsed.items() if k != "statements"}
            meta["is_session_backup"] = is_session
            meta["rows_total"] = 0
            meta["exported"] = 0
            if parsed.get("ok") and not is_session and parsed.get("statements"):
                try:
                    con, load_stats = _load_statements_to_sqlite(parsed["statements"])
                    try:
                        ex = _extract_records_from_sqlite(
                            con, source="workbench_plain_backup",
                            max_records=max(0, max_records - len(out["records"])),
                            default_uid=acct.name,
                        )
                    finally:
                        con.close()
                    out["records"].extend(ex["records"])
                    out["records_total"] += len(ex["records"])
                    meta["rows_total"] = ex["stats"].get("rows_total", 0)
                    meta["exported"] = ex["stats"].get("exported", 0)
                    meta["sql_load"] = load_stats
                    meta["extraction"] = ex["stats"]
                    out["backup_statement_count"] += int(parsed.get("statement_count") or 0)
                    out["backup_insert_count"] += int(parsed.get("insert_count") or 0)
                    out["backup_message_insert_count"] += int(parsed.get("message_insert_count") or 0)
                except Exception as exc:  # noqa: BLE001
                    meta["error"] = f"{type(exc).__name__}: {exc}"
            elif parsed.get("ok") and is_session:
                out["backup_statement_count"] += int(parsed.get("statement_count") or 0)
            out["backup_files"].append(meta)
    return out


def _collect_chat_records(
    store: Any,
    *,
    workbench_data_dir: str | Path | None = None,
    max_records: int = MAX_EXPORT_RECORDS,
) -> dict[str, Any]:
    """收集所有可读来源；不抛源错误，全部写进返回的 sources/probes/empty_reasons。"""
    max_records = max(1, int(max_records))
    sources: dict[str, Any] = {}
    empty_reasons: list[str] = []
    warnings: list[str] = []

    # 1) pddbot 已落库 chat_message
    pdd_stats: dict[str, Any] = {"rows_total": 0, "exported": 0, "skipped_empty": 0, "truncated": False}
    records: list[dict[str, Any]] = []
    if store is not None and hasattr(store, "list_chat_messages_for_export"):
        try:
            rows = store.list_chat_messages_for_export(limit=max_records + 1)
            pdd_stats["rows_total"] = len(rows)
            for row in rows:
                if len(records) >= max_records:
                    pdd_stats["truncated"] = True
                    break
                content = _clip_text(row.get("content")).strip()
                if not content:
                    pdd_stats["skipped_empty"] += 1
                    continue
                role = normalize_role(row.get("role"))
                if role not in ("user", "mall_cs", "system"):
                    role = "user"
                if role == "system":
                    continue
                uid = _text(row.get("uid")).strip() or "default"
                records.append({
                    "uid": uid,
                    "session_id": uid,
                    "msg_id": _text(row.get("msg_id")).strip() or f"pdd:{uid}:{row.get('ts') or ''}:{len(records)}",
                    "ts": _safe_int(row.get("ts")),
                    "role": role,
                    "content": content,
                    "source": "pddbot_chat_message",
                    "msg_type": row.get("msg_type"),
                })
                pdd_stats["exported"] += 1
            pdd_stats["role_counts"] = {
                r: sum(1 for x in records if x.get("source") == "pddbot_chat_message" and x.get("role") == r)
                for r in ("user", "mall_cs")
            }
        except Exception as exc:  # noqa: BLE001
            pdd_stats["error"] = f"{type(exc).__name__}: {exc}"
            warnings.append(f"读取 pddbot chat_message 失败: {exc}")
    else:
        pdd_stats["error"] = "store 不支持 list_chat_messages_for_export"
    sources["pddbot_chat_message"] = pdd_stats
    if pdd_stats.get("rows_total", 0) == 0 and "error" not in pdd_stats:
        empty_reasons.append("pddbot 会话库 chat_message 中还没有聊天记录")

    # 2) PddWorkbench 明文中转（明文 SQLite / 明文 mmbak），绝不处理加密 DB
    wdir = Path(workbench_data_dir) if workbench_data_dir else workbench_mod.WORKBENCH_WBCHAT_DATA_DIR
    try:
        wb = _probe_wbchat_dir(wdir, max_records - len(records))
    except Exception as exc:  # noqa: BLE001
        wb = {"dir": str(wdir), "exists": wdir.is_dir(), "records": [], "records_total": 0,
              "backup_files": [], "plain_db_files": [], "warnings": [f"{type(exc).__name__}: {exc}"],
              "account_dirs": 0, "message_dbs": 0, "encrypted_dbs": 0,
              "backup_statement_count": 0, "backup_insert_count": 0, "backup_message_insert_count": 0}
        warnings.append(f"探测工作台明文来源失败: {exc}")
    wb_records = wb.pop("records", [])
    wb["records_total"] = len(wb_records)
    wb["records_exported"] = 0
    for rec in wb_records:
        if len(records) >= max_records:
            break
        records.append(rec)
        wb["records_exported"] += 1
    sources["workbench_plain"] = wb

    # 3) 浅层 workbench 状态（给反馈用；只读）
    try:
        wb_probe = workbench_mod.probe_workbench(
            scan_api=False, wbchat_data_dir=wdir, process_check=True,
        )
        probe_summary = {
            "installed": wb_probe.get("installed"),
            "install_path": wb_probe.get("install_path"),
            "running": wb_probe.get("running"),
            "chat_db_state": wb_probe.get("chat_db_state"),
            "chat_db_encrypted": wb_probe.get("chat_db_encrypted"),
            "sqlcipher_present": wb_probe.get("sqlcipher_present"),
            "wbchat_db_dirs": wb_probe.get("wbchat_db_dirs"),
        }
    except Exception as exc:  # noqa: BLE001
        probe_summary = {"error": f"{type(exc).__name__}: {exc}"}
        warnings.append(f"工作台状态探测失败: {exc}")

    if not wb.get("exists"):
        empty_reasons.append("未发现 PddWorkbench 的 WBChat 数据目录")
    else:
        if wb.get("encrypted_dbs"):
            empty_reasons.append(
                f"WBChat 有 {wb.get('encrypted_dbs')} 个 SQLCipher 加密库（本功能只读明文备份，不尝试解密）"
            )
        if wb.get("account_dirs") and not wb.get("backup_files"):
            empty_reasons.append("未发现工作台明文备份（*-mmbak）")
        elif wb.get("backup_files"):
            if wb.get("backup_insert_count", 0) == 0:
                empty_reasons.append("工作台明文备份目前只有表结构（0 条 INSERT/消息）")
            elif wb.get("records_total", 0) == 0:
                empty_reasons.append("工作台明文备份有数据记录，但没有可解析的 message 文本行")
        if not wb.get("plain_db_files") and not wb.get("encrypted_dbs"):
            empty_reasons.append("未发现可读的明文 WBChat message.db")

    return {
        "records": records,
        "sources": sources,
        "probe": probe_summary,
        "empty_reasons": list(dict.fromkeys(empty_reasons)),
        "warnings": warnings,
    }


def _new_export_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    base = time.strftime("%Y%m%d-%H%M%S")
    for i in range(1000):
        name = base if i == 0 else f"{base}-{i}"
        d = root / name
        try:
            d.mkdir()
            return d
        except FileExistsError:
            continue
    raise ChatExportError("无法创建唯一导出目录")


def _feedback_text(records_total: int, imported: dict[str, Any] | None,
                   empty_reasons: list[str], warnings: list[str],
                   export_dir: str) -> str:
    if records_total <= 0:
        reasons = "；".join(empty_reasons) if empty_reasons else "没有可用来源"
        msg = f"导出完成：0 条聊天记录（空导出包与 report.json 已生成）。原因：{reasons}。"
        if warnings:
            msg += " 提示：" + "；".join(warnings[:2])
        return msg
    msg = f"导出完成：{records_total} 条聊天记录 → {export_dir}"
    if imported:
        if imported.get("ok"):
            msg += (
                f"；知识库归档导入完成：消息新增 {imported.get('messages_inserted', 0)}，"
                f"重复 {imported.get('messages_duplicates', 0)}，"
                f"问答对新增 {imported.get('pairs_inserted', 0)}"
            )
        else:
            msg += f"；但导入知识库未成功：{imported.get('error') or '未知错误'}"
    if warnings:
        msg += "；提示：" + "；".join(warnings[:2])
    return msg


def export_chat_records(
    *,
    store: Any = None,
    archive_root: str | Path | None = None,
    workbench_data_dir: str | Path | None = None,
    export_root: str | Path | None = None,
    import_to_knowledge: bool = True,
    max_records: int = MAX_EXPORT_RECORDS,
) -> dict[str, Any]:
    """固定聊天记录导出入口：总是生成导出包 + report.json 并返回反馈。

    - 0 条也成功返回（ok=True, status="empty"），不抛异常，不伪造数据；
    - 有记录时默认调用既有 import_raw_bytes 归档/脱敏/配对导入知识库；
    - 工作台加密库不读取、不解密；来源解析失败会写进报告并保留其余来源。
    """
    s = store
    if s is None:
        try:
            from core import store as store_mod
            s = store_mod.get()
        except Exception:
            s = None
    collected = _collect_chat_records(
        s, workbench_data_dir=workbench_data_dir, max_records=max_records,
    )
    records = collected["records"]
    order_key = lambda r: (
        r.get("ts") is not None, r.get("ts") or 0, str(r.get("uid") or ""), str(r.get("msg_id") or ""),
    )
    records = sorted(records, key=order_key)
    jsonl_bytes = b"".join(
        (json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        for r in records
    )
    messages_sha = hashlib.sha256(jsonl_bytes).hexdigest()

    if export_root is None:
        override = (
            (os.getenv("CHAT_EXPORT_DIR") or "").strip()
            or (os.getenv("KNOWLEDGE_EXPORT_DIR") or "").strip()
        )
        raw_override = (os.getenv("KNOWLEDGE_RAW_DIR") or "").strip()
        if override:
            root = Path(override).expanduser()
        elif raw_override:
            # 测试/隔离场景（KNOWLEDGE_RAW_DIR）下，导出包跟临时 raw 目录同域，绝不写到真实数据目录
            root = Path(raw_override).expanduser().resolve().parent / "chat_exports"
        else:
            try:
                from core import config as config_mod
                root = Path(config_mod.ROOT) / "chat_exports"
            except Exception:
                root = Path.cwd() / "chat_exports"
    else:
        root = Path(export_root)
    try:
        export_dir = _new_export_dir(root)
        messages_path = export_dir / "messages.jsonl"
        report_path = export_dir / "report.json"
        with open(messages_path, "xb") as fh:
            fh.write(jsonl_bytes)
    except Exception as exc:  # noqa: BLE001
        raise ChatExportError(f"创建导出包失败: {type(exc).__name__}: {exc}") from exc

    generated_ts = int(time.time())
    generated_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(generated_ts))
    empty_reasons = list(collected.get("empty_reasons") or [])
    warnings = list(collected.get("warnings") or [])
    report: dict[str, Any] = {
        "ok": True,
        "status": "exported" if records else "empty",
        "generated_at": generated_at,
        "generated_at_ts": generated_ts,
        "records_total": len(records),
        "messages_bytes": len(jsonl_bytes),
        "messages_sha256": messages_sha,
        "export_dir": str(export_dir),
        "messages_file": str(messages_path),
        "report_file": str(report_path),
        "sources": collected.get("sources") or {},
        "workbench_probe": collected.get("probe") or {},
        "empty_reasons": empty_reasons,
        "warnings": warnings,
        "import": None,
    }

    # 有记录：先按既有不可变归档+脱敏+配对链路导入知识库；失败不影响已导出的文件
    if records and import_to_knowledge:
        try:
            from . import service as service_mod
            imp = service_mod.import_raw_bytes(
                jsonl_bytes,
                source="chat_export",
                original_name=f"chat_export_{export_dir.name}.jsonl",
                fmt="jsonl",
                store=s,
                archive_root=archive_root,
            )
            report["import"] = {
                "ok": True,
                "import_id": imp.get("import_id"),
                "messages_inserted": imp.get("messages_inserted", 0),
                "messages_duplicates": imp.get("messages_duplicates", 0),
                "pairs_inserted": imp.get("pairs_inserted", 0),
                "pairs_duplicates": imp.get("pairs_duplicates", 0),
                "records_accepted": imp.get("records_accepted", 0),
                "raw_relative_path": imp.get("relative_path"),
                "raw_stored_path": imp.get("stored_path"),
            }
        except Exception as exc:  # noqa: BLE001
            report["import"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            warnings.append(f"导入知识库失败: {exc}")
            report["warnings"] = warnings

    feedback = _feedback_text(
        len(records), report.get("import"), empty_reasons, warnings, str(export_dir),
    )
    report["feedback"] = feedback
    try:
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        report["ok"] = False
        report["report_write_error"] = f"{type(exc).__name__}: {exc}"

    return {
        "ok": bool(report.get("ok")),
        "status": report["status"],
        "feedback": feedback,
        "records_total": len(records),
        "sources": report["sources"],
        "workbench_probe": report["workbench_probe"],
        "empty_reasons": empty_reasons,
        "warnings": warnings,
        "export_dir": str(export_dir),
        "messages_file": str(messages_path),
        "messages_bytes": len(jsonl_bytes),
        "messages_sha256": messages_sha,
        "report_file": str(report_path),
        "import": report.get("import"),
    }


__all__ = [
    "BACKUP_MAGIC",
    "ChatExportError",
    "export_chat_records",
]
