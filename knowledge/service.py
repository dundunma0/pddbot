"""知识库服务层（GUI / CLI / runner 复用；不依赖 Qt，全部返回 dict）

主要入口（模块级函数，store 可显式传入，缺省用 core.store.get()）：
    工作台适配   workbench_status() / discover_api_clues_detail()
    聊天导入     import_chat_messages() / import_file() / import_text() / import_raw_bytes()
    草稿生成     generate_product_drafts() / generate_corpus_drafts() / generate_all_drafts()
    类别/意图    list_categories() / review_category() / list_intents() / review_intent()
    语料审核     list_corpus() / review_corpus() / edit_corpus() / import_corpus_pack() / export_corpus_pack_str()
    商品档案     list_products() / review_product() / edit_product()
    缺口冲突     list_gaps() / resolve_gap()
    运行时检索   classify() / build_corpus_context() / preview_injection()
    边界引擎     policy_summary() / evaluate_policy()
    统计         stats()

评分/状态约定：pending(草稿) → approved(人工通过，可注入) / rejected(拒绝)；编辑后回到 pending。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core import store as store_mod
from core.store import (
    Store, _to_key_list, normalize_category_key, normalize_data_origin,
    normalize_loaded, normalize_review_status,
)

from . import archive as archive_mod
from . import chat_export as chat_export_mod
from . import corpus as corpus_mod
from . import generator as generator_mod
from . import importer as importer_mod
from . import policy as policy_mod
from . import workbench as workbench_mod
from .sanitize import (
    HARD_PII_FLAGS,
    ImportParseError,
    is_noise,
    mask_pii,
    pair_messages,
    scan_risk_flags,
)


def _s(store: Any = None) -> Any:
    return store if store is not None else store_mod.get()


def _norm_act(action: str) -> str:
    act = str(action or "").strip().lower()
    if act in ("approve", "approved", "pass", "enable"):
        return "approve"
    if act in ("reject", "rejected", "disable"):
        return "reject"
    if act in ("reset", "pending", "reopen", "draft"):
        return "reset"
    raise ValueError(f"不支持的审核动作 {action!r}（approve/reject/reset）")


def _counts_by_status(items: list[dict[str, Any]]) -> dict[str, int]:
    out = {"pending": 0, "approved": 0, "rejected": 0, "total": len(items)}
    for it in items:
        st = str(it.get("status") or "pending")
        out[st] = out.get(st, 0) + 1
    return out


def _risk_summary(flags_list: list[list[str]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for flags in flags_list:
        for f in flags or []:
            out[str(f)] = out.get(str(f), 0) + 1
    return out


# =====================================================================
# 工作台适配
# =====================================================================
def workbench_status(**kwargs: Any) -> dict[str, Any]:
    """只读探测 PddWorkbench（安装/运行/数据目录/加密状态/API 线索）。"""
    return workbench_mod.probe_workbench(**kwargs)


def discover_api_clues_detail(**kwargs: Any) -> dict[str, Any]:
    return workbench_mod.discover_api_clues(**kwargs)


def export_chat_records(**kwargs: Any) -> dict[str, Any]:
    """固定聊天记录导出：自动探测可用来源，0 条也生成空导出包与 report.json。"""
    return chat_export_mod.export_chat_records(**kwargs)


# =====================================================================
# 导入：原始字节 → 不可变归档 → 解析归档副本 → 脱敏暂存 → 配对
# =====================================================================
def import_raw_bytes(
    data: bytes,
    *,
    source: str = "import",
    original_name: str = "source.txt",
    fmt: str | None = None,
    store: Any = None,
    archive_root: str | Path | None = None,
    default_uid: str = "default",
    uid: str | None = None,
    ts_from: int | None = None,
    ts_to: int | None = None,
) -> dict[str, Any]:
    """把原始字节先原样归档到 raw_chats（append-only），再从归档副本解析/脱敏/配对入库。"""
    s = _s(store)
    if not isinstance(data, (bytes, bytearray)):
        raise ImportParseError("导入数据必须是 bytes")
    data = bytes(data)
    if not data.strip():
        raise ImportParseError("导入内容为空")
    arch = archive_mod.RawArchive(archive_root)
    sha = archive_mod.sha256_bytes(data)

    existing_raw = s.get_raw_document_by_sha(sha)
    existing_path = Path(existing_raw["stored_path"]) if existing_raw and existing_raw.get("stored_path") else None
    if existing_path is not None and existing_path.is_file():
        # 同一内容曾导入过：不重复复制、不改写归档文件，直接复用原归档副本
        stored_path = str(existing_path)
        raw_deduped = True
        raw_created = False
        raw_doc_id = int(existing_raw["id"])
    else:
        ar = arch.archive_bytes(data, source=source, original_name=original_name)
        stored_path = ar["stored_path"]
        raw_deduped = bool(ar["deduped"])
        raw_doc_id, raw_created = s.insert_raw_document(
            sha256=sha,
            source=source,
            original_name=original_name,
            stored_path=stored_path,
            byte_size=len(data),
            row_count=0,
            format=str(fmt or ""),
        )

    # 解析一律从归档副本读取（不碰用户源文件）
    archived_bytes = arch.read_archived(stored_path)
    parsed = importer_mod.parse_records(
        archived_bytes, fmt=fmt, filename=original_name,
        source=source, default_uid=default_uid,
    )
    records = list(parsed["records"])
    if uid not in (None, ""):
        records = [r for r in records if str(r.get("uid")) == str(uid)]
    if ts_from is not None:
        records = [r for r in records if r.get("ts") is not None and int(r["ts"]) >= int(ts_from)]
    if ts_to is not None:
        records = [r for r in records if r.get("ts") is not None and int(r["ts"]) <= int(ts_to)]
    parsed["raw_record_count"] = len(parsed["records"])
    parsed["records"] = records
    business = [
        r for r in records
        if r["role"] in ("user", "mall_cs") and not is_noise(r["content"])
    ]
    parsed["business_records"] = business

    # raw_document 行：新建时回填 row_count/format（已有行不修改，保持 append-only 语义）
    if raw_created:
        try:
            s._exec(
                "UPDATE knowledge_raw_document SET row_count=?, format=? WHERE id=?",
                (len(records), parsed["format"], raw_doc_id),
            )
        except Exception:
            pass

    pairs, pstats = pair_messages(records)
    import_id = s.insert_knowledge_import(
        raw_document_id=raw_doc_id, sha256=sha, source=source, format=parsed["format"],
        original_name=original_name, total_rows=len(records), accepted_rows=len(business),
        messages_inserted=0, pairs_inserted=0, duplicates=0, dropped=0,
        stats={"pair_stats": pstats},
    )

    msg_inserted = msg_dup = 0
    for r in business:
        new = s.insert_knowledge_message(
            import_id=import_id, uid=r["uid"], role=r["role"], content=r["content"],
            ts=r.get("ts"), msg_id=r["msg_id"], session_id=r.get("session_id") or "",
            source=source, risk_flags=r.get("risk_flags") or [],
        )
        if new:
            msg_inserted += 1
        else:
            msg_dup += 1

    pair_inserted = pair_dup = 0
    for p in pairs:
        new = s.insert_knowledge_pair(
            import_id=import_id, uid=p["uid"], question=p["question"], answer=p["answer"],
            category_key="", product_key="", source=source,
            confidence=0.9, risk_flags=p.get("risk_flags") or [],
        )
        if new:
            pair_inserted += 1
        else:
            pair_dup += 1

    dropped = {
        "bot_skipped": pstats.get("bot_skipped", 0),
        "system_skipped": pstats.get("system_skipped", 0),
        "noise_dropped": pstats.get("noise_dropped", 0),
        "unpaired_user": pstats.get("unpaired_user", 0),
        "orphan_cs": pstats.get("orphan_cs", 0),
        "other_skipped": pstats.get("other_skipped", 0),
    }
    risk_summary = _risk_summary([r.get("risk_flags") or [] for r in records])
    stats_payload = {
        "pair_stats": pstats,
        "risk_summary": risk_summary,
        "dropped": dropped,
        "format": parsed["format"],
    }
    try:
        s._exec(
            """
            UPDATE knowledge_import SET messages_inserted=?, pairs_inserted=?, duplicates=?,
                dropped=?, stats_json=? WHERE id=?
            """,
            (
                msg_inserted, pair_inserted, msg_dup + pair_dup,
                sum(dropped.values()), json.dumps(stats_payload, ensure_ascii=False), import_id,
            ),
        )
    except Exception:
        pass

    rel_path = arch.relpath(stored_path)
    return {
        "ok": True,
        "import_id": int(import_id),
        "sha256": sha,
        "format": parsed["format"],
        "source": source,
        "original_name": original_name,
        "byte_size": len(data),
        "rows_total": len(records),
        "records_accepted": len(business),
        "messages_inserted": msg_inserted,
        "messages_duplicates": msg_dup,
        "pairs_inserted": pair_inserted,
        "pairs_duplicates": pair_dup,
        "dropped": dropped,
        "risk_flags": risk_summary,
        "raw_document_id": raw_doc_id,
        "raw_created": bool(raw_created),
        "raw_deduped": bool(raw_deduped),
        "stored_path": stored_path,
        "relative_path": rel_path,
    }


def import_file(
    path: str | Path,
    *,
    store: Any = None,
    source: str | None = None,
    archive_root: str | Path | None = None,
    fmt: str | None = None,
) -> dict[str, Any]:
    """导入聊天导出文件（JSON/JSONL/TXT/CSV）。只读取源文件，绝不修改。"""
    p = Path(path)
    if not p.is_file():
        raise ImportParseError(f"文件不存在: {p}")
    data = p.read_bytes()
    ext = p.suffix.lstrip(".").lower()
    src = source or f"file:{ext or 'txt'}"
    return import_raw_bytes(
        data, source=src, original_name=p.name, fmt=fmt,
        store=store, archive_root=archive_root,
    )


def import_text(
    text: str,
    *,
    store: Any = None,
    source: str = "clipboard",
    original_name: str = "clipboard.txt",
    archive_root: str | Path | None = None,
    fmt: str | None = None,
) -> dict[str, Any]:
    """导入剪贴板/入参文本（带角色前缀可配对；纯文本按行/段记为客户侧待分析文本）。"""
    data = str(text or "").encode("utf-8")
    return import_raw_bytes(
        data, source=source, original_name=original_name, fmt=fmt,
        store=store, archive_root=archive_root,
    )


def import_chat_messages(
    *,
    store: Any = None,
    uid: str | None = None,
    ts_from: int | None = None,
    ts_to: int | None = None,
    limit: int | None = None,
    archive_root: str | Path | None = None,
    source: str = "pddbot_chat_message",
) -> dict[str, Any]:
    """从 pddbot 已落库 chat_message 导出：先落不可变 JSONL 快照到 raw_chats，再派生。

    支持 uid / 时间范围（Unix 秒，闭区间）/ limit；无匹配记录时不生成快照，返回计数 0。
    """
    s = _s(store)
    rows = s.list_chat_messages_for_export(
        uid=uid, ts_from=ts_from, ts_to=ts_to, limit=limit
    )
    if not rows:
        return {
            "ok": True, "rows_total": 0, "messages_inserted": 0, "pairs_inserted": 0,
            "raw": None, "message": "chat_message 中没有匹配的记录",
        }
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows]
    snapshot = ("\n".join(lines) + "\n").encode("utf-8")
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    safe_uid = archive_mod.safe_component(uid or "all", "all", max_len=32)
    original_name = f"chat_message_{safe_uid}_{stamp}.jsonl"
    res = import_raw_bytes(
        snapshot, source=source, original_name=original_name, fmt="jsonl",
        store=s, archive_root=archive_root,
    )
    res["exported_rows"] = len(rows)
    res["raw"] = {
        "sha256": res["sha256"], "relative_path": res["relative_path"],
        "stored_path": res["stored_path"], "raw_created": res["raw_created"],
        "raw_deduped": res["raw_deduped"], "rows": len(rows),
    }
    return res


# =====================================================================
# 草稿生成
# =====================================================================
def generate_product_drafts(
    store: Any = None, *, use_llm: bool = False, llm_callable: Any = None
) -> dict[str, Any]:
    return generator_mod.generate_product_drafts(_s(store), use_llm=use_llm, llm_callable=llm_callable)


def generate_corpus_drafts(
    store: Any = None, *, use_llm: bool = False, llm_callable: Any = None
) -> dict[str, Any]:
    return generator_mod.generate_corpus_drafts(_s(store), use_llm=use_llm, llm_callable=llm_callable)


def generate_all_drafts(
    store: Any = None, *, use_llm: bool = False, llm_callable: Any = None
) -> dict[str, Any]:
    return generator_mod.generate_all_drafts(_s(store), use_llm=use_llm, llm_callable=llm_callable)


def generate_policy_drafts(store: Any = None) -> dict[str, Any]:
    return generator_mod.generate_policy_drafts(_s(store))


def seed_category_packs(store: Any = None, *, status: str = "pending") -> dict[str, Any]:
    return generator_mod.seed_category_packs(_s(store), status=status)


# =====================================================================
# 数据化边界规则（policy_rule）：列表 / 审核 / 编辑 / 启停 / 规则包导入导出
# =====================================================================
def list_policy_rules(
    store: Any = None, *, status: str | None = None, scope: str | None = None,
    category_key: str | None = None, fulfillment: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    s = _s(store)
    all_items = s.list_policy_rules()
    st = normalize_review_status(status) if status else None
    items = [
        r for r in all_items
        if (st is None or r.get("status") == st)
        and (scope is None or r.get("scope") == scope)
        and (category_key is None or normalize_category_key(r.get("category_key")) == normalize_category_key(category_key))
        and (fulfillment is None or str(r.get("fulfillment") or "") == str(fulfillment))
        and (enabled is None or bool(r.get("enabled")) == bool(enabled))
    ]
    return {"items": items, "counts": _counts_by_status(all_items)}


def review_policy_rule(
    store: Any, item_id: int, action: str, *, reviewer: str = "", note: str = ""
) -> dict[str, Any]:
    s = _s(store)
    try:
        item = s.review_policy_rule(int(item_id), _norm_act(action), reviewer, note)
    except Exception as e:
        return {"ok": False, "error": str(e), "item": None}
    if item is None:
        return {"ok": False, "error": "规则不存在", "item": None}
    return {"ok": True, "item": item}


def set_policy_rule_enabled(store: Any, item_id: int, enabled: bool) -> dict[str, Any]:
    s = _s(store)
    item = s.set_policy_rule_enabled(int(item_id), bool(enabled))
    if item is None:
        return {"ok": False, "error": "规则不存在", "item": None}
    return {"ok": True, "item": item}


def edit_policy_rule(store: Any, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    s = _s(store)
    existing = s.get_policy_rule(int(item_id))
    if existing is None:
        return {"ok": False, "error": "规则不存在", "item": None}
    f = dict(fields or {})
    for k in ("title", "reason", "reply"):
        if isinstance(f.get(k), str):
            f[k] = mask_pii(f[k])
    if "patterns" in f:
        pats = f["patterns"]
        if isinstance(pats, list):
            f["patterns"] = [mask_pii(str(x)) for x in pats if str(x or "").strip()]
    try:
        updated = s.update_policy_rule(int(item_id), f)
    except Exception as e:
        return {"ok": False, "error": str(e), "item": existing}
    return {"ok": True, "item": updated}


def export_policy_pack(
    store: Any = None, *, fmt: str = "json", status: str | None = None,
    scope: str | None = None, category_key: str | None = None,
    fulfillment: str | None = None, pack_key: str = "policy",
    pack_name: str = "边界规则包", pack_version: str = "1.0",
) -> str:
    s = _s(store)
    rows = list_policy_rules(
        s, status=status, scope=scope, category_key=category_key,
        fulfillment=fulfillment,
    )["items"]
    rules = []
    for r in rows:
        rules.append({
            "rule_id": r.get("rule_id") or "", "title": r.get("title") or "",
            "scope": r.get("scope") or "baseline",
            "category_key": r.get("category_key") or "",
            "product_key": r.get("product_key") or "",
            "fulfillment": r.get("fulfillment") or "",
            "trigger_mode": r.get("trigger_mode") or "regex",
            "patterns": list(r.get("patterns") or []),
            "action": r.get("action") or "escalate",
            "risk": r.get("risk") or "high",
            "advisory": bool(r.get("advisory")), "honesty": bool(r.get("honesty")),
            "reason": r.get("reason") or "", "reply": r.get("reply") or "",
            "forbidden_actions": list(r.get("forbidden_actions") or []),
            "allowed_tools": list(r.get("allowed_tools") or []),
            "priority": int(r.get("priority") or 0),
            "enabled": bool(r.get("enabled", True)),
            "status": r.get("status") or "pending",
            "source": r.get("source") or "",
            "source_refs": list(r.get("source_refs") or []),
            "evidence": list(r.get("evidence") or []),
            "confidence": float(r.get("confidence") or 0.0),
            "version": int(r.get("version") or 1),
        })
    pack = {"pack_key": pack_key, "name": pack_name, "version": str(pack_version)}
    f = str(fmt or "json").strip().lower().lstrip(".")
    if f == "json":
        return json.dumps({
            "schema_version": "1.0", "pack": pack, "exported_at": int(time.time()),
            "rules": rules,
        }, ensure_ascii=False, indent=2)
    if f in ("jsonl", "ndjson"):
        lines = [json.dumps({"record_type": "policy_pack", "schema_version": "1.0", "pack": pack}, ensure_ascii=False)]
        for r in rules:
            lines.append(json.dumps({"record_type": "policy_rule", **r}, ensure_ascii=False))
        return "\n".join(lines) + "\n"
    if f == "csv":
        import csv as _csv
        import io as _io

        cols = [
            "schema_version", "rule_id", "title", "scope", "category_key", "product_key",
            "fulfillment", "trigger_mode", "patterns", "action", "risk", "advisory",
            "honesty", "reason", "reply", "forbidden_actions", "allowed_tools", "priority",
            "enabled", "status", "source", "confidence", "version",
        ]
        buf = _io.StringIO()
        w = _csv.DictWriter(buf, fieldnames=cols)
        w.writeheader()
        for r in rules:
            w.writerow({
                "schema_version": "1.0",
                "rule_id": r["rule_id"], "title": r["title"], "scope": r["scope"],
                "category_key": r["category_key"], "product_key": r["product_key"],
                "fulfillment": r["fulfillment"], "trigger_mode": r["trigger_mode"],
                "patterns": "||".join(r["patterns"]), "action": r["action"], "risk": r["risk"],
                "advisory": int(bool(r["advisory"])), "honesty": int(bool(r["honesty"])),
                "reason": r["reason"], "reply": r["reply"],
                "forbidden_actions": "|".join(r["forbidden_actions"]),
                "allowed_tools": "|".join(r["allowed_tools"]),
                "priority": r["priority"], "enabled": int(bool(r["enabled"])),
                "status": r["status"], "source": r["source"], "confidence": r["confidence"],
                "version": r["version"],
            })
        return buf.getvalue()
    raise ValueError(f"不支持的导出格式 {fmt}")


def export_policy_pack_to_file(path: str | Path, store: Any = None, **kwargs: Any) -> str:
    p = Path(path)
    f = kwargs.pop("fmt", None) or (p.suffix.lstrip(".") if p.suffix else "json")
    text = export_policy_pack(store, fmt=f, **kwargs)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def import_policy_pack(
    store: Any = None, data: Any = None, *, path: str | Path | None = None,
    fmt: str | None = None, filename: str | None = None,
    default_status: str = "pending", conflict_policy: str = "skip",
    imported_by: str = "",
) -> dict[str, Any]:
    """导入边界规则包（JSON/JSONL/CSV）。规则先脱敏/校验；默认进入 pending；重复按 conflict_policy。"""
    s = _s(store)
    cp = str(conflict_policy or "skip").strip().lower()
    if cp not in ("skip", "update", "error"):
        raise ValueError("conflict_policy 必须是 skip/update/error")
    if data is None and path is None:
        raise ValueError("import_policy_pack 需要 data 或 path")
    if path is not None:
        p = Path(path)
        if not p.is_file():
            raise ImportParseError(f"边界规则包文件不存在: {p}")
        raw = p.read_bytes()
        filename = filename or p.name
    elif isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    elif isinstance(data, str):
        raw = data.encode("utf-8")
    else:
        raise ValueError("data 必须是 bytes/str")
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text or not text.strip():
        raise ImportParseError("边界规则包内容为空")
    stripped = text.strip()
    f = (fmt or "").strip().lower().lstrip(".")
    if not f:
        if filename and "." in filename and filename.rsplit(".", 1)[-1].lower() in ("json", "jsonl", "ndjson", "csv"):
            f = filename.rsplit(".", 1)[-1].lower()
            f = "jsonl" if f == "ndjson" else f
        elif stripped.startswith("{") or stripped.startswith("["):
            try:
                json.loads(stripped) if stripped.startswith("[") or stripped.endswith("}") else None
                f = "json"
            except Exception:
                f = "jsonl"
        else:
            f = "csv"
    items: list[dict[str, Any]] = []
    pack_meta: dict[str, Any] = {}
    if f == "json":
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as e:
            raise ImportParseError(f"边界规则包 JSON 解析失败（第 {e.lineno} 行）: {e.msg}") from e
        if isinstance(obj, list):
            items = [x for x in obj if isinstance(x, dict)]
        elif isinstance(obj, dict):
            if isinstance(obj.get("pack"), dict):
                pack_meta = dict(obj["pack"])
            for key in ("rules", "policy_rules", "items"):
                if isinstance(obj.get(key), list):
                    items = [x for x in obj[key] if isinstance(x, dict)]
                    break
            if not items and obj.get("rule_id"):
                items = [obj]
    elif f in ("jsonl", "ndjson"):
        for lineno, line in enumerate(text.splitlines(), 1):
            ls = line.strip()
            if not ls:
                continue
            try:
                obj = json.loads(ls)
            except json.JSONDecodeError as e:
                raise ImportParseError(f"边界规则包 JSONL 第 {lineno} 行解析失败: {e.msg}") from e
            if not isinstance(obj, dict):
                continue
            rt = str(obj.get("record_type") or "").lower()
            if rt == "policy_pack" and isinstance(obj.get("pack"), dict):
                pack_meta = dict(obj["pack"])
            elif obj.get("rule_id"):
                items.append(obj)
    elif f == "csv":
        import csv as _csv
        import io as _io

        reader = _csv.DictReader(_io.StringIO(text))
        if not reader.fieldnames or "rule_id" not in [str(x).strip() for x in reader.fieldnames]:
            raise ImportParseError("边界规则包 CSV 需要表头且包含 rule_id")
        for row in reader:
            if not row:
                continue
            cleaned = {str(k).strip(): (v or "") for k, v in row.items() if k is not None}
            if not cleaned.get("rule_id", "").strip():
                continue
            row_item: dict[str, Any] = {
                "rule_id": cleaned.get("rule_id", "").strip(),
                "title": cleaned.get("title", ""),
                "scope": cleaned.get("scope") or "baseline",
                "category_key": cleaned.get("category_key", ""),
                "product_key": cleaned.get("product_key", ""),
                "fulfillment": cleaned.get("fulfillment", ""),
                "trigger_mode": cleaned.get("trigger_mode") or "regex",
                "patterns": Store._pattern_list(cleaned.get("patterns", "")),
                "action": cleaned.get("action") or "escalate",
                "risk": cleaned.get("risk", ""),
                "advisory": cleaned.get("advisory", "0") in ("1", "true", "True", "yes"),
                "honesty": cleaned.get("honesty", "0") in ("1", "true", "True", "yes"),
                "reason": cleaned.get("reason", ""),
                "reply": cleaned.get("reply", ""),
                "forbidden_actions": [x for x in cleaned.get("forbidden_actions", "").split("|") if x],
                "allowed_tools": [x for x in cleaned.get("allowed_tools", "").split("|") if x],
                "priority": cleaned.get("priority") or 0,
                "enabled": cleaned.get("enabled", "1") in ("1", "true", "True", "yes") if cleaned.get("enabled", "1") != "" else True,
                "status": cleaned.get("status") or "",
                "source": cleaned.get("source", ""),
                "confidence": cleaned.get("confidence") or 0.0,
                "version": cleaned.get("version") or 1,
            }
            items.append(row_item)
    else:
        raise ImportParseError(f"不支持的边界规则包格式: {f}")
    if not items:
        raise ImportParseError("边界规则包中没有任何规则")

    created = updated = duplicates = invalid = downgraded = 0
    conflicts: list[dict[str, Any]] = []
    errors: list[str] = []
    for idx, raw_item in enumerate(items):
        try:
            item = dict(raw_item)
            item["trigger_mode"] = str(item.get("trigger_mode") or "regex").lower()
            pats = Store._pattern_list(item.get("patterns"))
            had_pii = False

            def _m(v: Any) -> str:
                nonlocal had_pii
                s0 = str(v or "")
                if scan_risk_flags(s0):
                    had_pii = True
                return mask_pii(s0)

            item["title"] = _m(item.get("title"))
            item["reason"] = _m(item.get("reason"))
            item["reply"] = _m(item.get("reply"))
            item["patterns"] = [_m(x) for x in pats]
            st = normalize_review_status(item.get("status") or default_status, "pending")
            if st == "approved" and had_pii:
                st = "pending"
                downgraded += 1
            item["status"] = st
            item["source"] = str(item.get("source") or (filename or "policy_pack"))
            item["enabled"] = bool(item.get("enabled", True))
            rule_id = str(item.get("rule_id") or "").strip()
            scope = str(item.get("scope") or "baseline").lower()
            ck = normalize_category_key(item.get("category_key"))
            pk = str(item.get("product_key") or "").strip()
            fulfillment = str(item.get("fulfillment") or "").strip()
            existing = None
            for r in s.list_policy_rules():
                if (
                    str(r.get("rule_id") or "") == rule_id
                    and str(r.get("scope") or "") == scope
                    and normalize_category_key(r.get("category_key")) == ck
                    and str(r.get("product_key") or "") == pk
                    and str(r.get("fulfillment") or "") == fulfillment
                ):
                    existing = r
                    break
            if existing:
                if cp == "skip":
                    duplicates += 1
                    conflicts.append({"type": "policy_rule", "rule_id": rule_id, "action": "skipped"})
                elif cp == "error":
                    invalid += 1
                    conflicts.append({"type": "policy_rule", "rule_id": rule_id, "action": "conflict_rejected"})
                else:
                    upd = {k: v for k, v in item.items() if k not in ("rule_id", "scope")}
                    s.update_policy_rule(int(existing["id"]), upd)
                    updated += 1
                    conflicts.append({"type": "policy_rule", "rule_id": rule_id, "action": "updated"})
            else:
                s.insert_policy_rule(item)
                created += 1
        except Exception as e:
            invalid += 1
            errors.append(f"rules[{idx}]: {e}")
    return {
        "ok": invalid == 0, "pack": pack_meta or {"pack_key": "policy", "version": "1.0"},
        "total": len(items), "created": created, "updated": updated,
        "duplicates": duplicates, "invalid": invalid, "downgraded": downgraded,
        "conflicts": conflicts, "errors": errors,
    }


def adjudicate_boundary(
    message: str, context: dict[str, Any] | None = None, *,
    llm: Any = None, use_llm: bool = True, store: Any = None,
    timeout_s: float | None = None,
    origin: str | None = None, loaded_only: bool = False, bound_product_key: str = "",
) -> dict[str, Any]:
    from . import arbiter as arbiter_mod

    return arbiter_mod.adjudicate_boundary(
        message, context, llm=llm, use_llm=use_llm, store=_s(store), timeout_s=timeout_s,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
    )


def adjudicate_and_record(
    message: str, context: dict[str, Any] | None = None, *,
    llm: Any = None, use_llm: bool = True, store: Any = None,
    record_suggested: bool = True, timeout_s: float | None = None,
    origin: str | None = None, loaded_only: bool = False, bound_product_key: str = "",
) -> dict[str, Any]:
    from . import arbiter as arbiter_mod

    return arbiter_mod.adjudicate_and_record(
        _s(store), message, context, llm=llm, use_llm=use_llm,
        record_suggested=record_suggested, timeout_s=timeout_s,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
    )


def decide_policy(
    text: str, context: dict[str, Any] | None = None, *, store: Any = None
) -> dict[str, Any]:
    return policy_mod.decide_policy(text, context, store=_s(store))

# =====================================================================
# 列表 / 审核 / 编辑
# =====================================================================
def list_categories(store: Any = None, *, status: str | None = None) -> dict[str, Any]:
    s = _s(store)
    all_items = s.list_product_categories()
    st = normalize_review_status(status) if status else None
    items = [c for c in all_items if st is None or c.get("status") == st]
    return {"items": items, "counts": _counts_by_status(all_items)}


def list_intents(store: Any = None, *, status: str | None = None) -> dict[str, Any]:
    s = _s(store)
    all_items = s.list_corpus_intents()
    st = normalize_review_status(status) if status else None
    items = [i for i in all_items if st is None or i.get("status") == st]
    return {"items": items, "counts": _counts_by_status(all_items)}


def list_corpus(
    store: Any = None,
    *,
    status: str | None = None,
    category_key: str | None = None,
    product_key: str | None = None,
    intent_key: str | None = None,
    origin: str | None = None,
    loaded: bool | None = None,
) -> dict[str, Any]:
    s = _s(store)
    all_items = s.list_corpus_entries()
    st = normalize_review_status(status) if status else None
    items = [
        e for e in all_items
        if (st is None or e.get("status") == st)
        and (category_key is None or normalize_category_key(e.get("category_key")) == normalize_category_key(category_key))
        and (product_key is None or str(e.get("product_key") or "") == str(product_key))
        and (intent_key is None or str(e.get("intent_key") or "") == str(intent_key))
        and (origin is None or e.get("data_origin") == normalize_data_origin(origin))
        and (loaded is None or bool(e.get("loaded")) == bool(loaded))
    ]
    return {"items": items, "counts": _counts_by_status(all_items)}


def list_products(
    store: Any = None,
    *,
    status: str | None = None,
    category_key: str | None = None,
    product_key: str | None = None,
    origin: str | None = None,
    loaded: bool | None = None,
) -> dict[str, Any]:
    s = _s(store)
    all_items = s.list_product_profiles()
    st = normalize_review_status(status) if status else None
    items = [
        p for p in all_items
        if (st is None or p.get("status") == st)
        and (category_key is None or normalize_category_key(p.get("category_key")) == normalize_category_key(category_key))
        and (product_key is None or str(p.get("product_key") or "") == str(product_key))
        and (origin is None or p.get("data_origin") == normalize_data_origin(origin))
        and (loaded is None or bool(p.get("loaded")) == bool(loaded))
    ]
    return {"items": items, "counts": _counts_by_status(all_items)}


def set_product_loaded(store: Any, item_id: int, loaded: bool) -> dict[str, Any]:
    s = _s(store)
    item = s.set_product_loaded(int(item_id), loaded)
    if item is None:
        return {"ok": False, "error": "商品档案不存在", "item": None}
    return {"ok": True, "item": item}


def product_can_be_real(item: dict[str, Any] | None) -> bool:
    """是否允许“真实”标签：只认可登录账号/平台同步来源的商品。"""
    from .sample_data import product_can_be_real as _can

    return bool(_can(item))


def set_product_origin(store: Any, item_id: int, origin: str) -> dict[str, Any]:
    s = _s(store)
    if normalize_data_origin(origin) == "real":
        cur = s.get_product_profile(int(item_id))
        if cur is None:
            return {"ok": False, "error": "商品档案不存在", "item": None}
        from .sample_data import product_can_be_real

        if not product_can_be_real(cur):
            return {
                "ok": False,
                "error": "只有登录账号/平台同步来源（source 以 platform_account: / pdd_account: / "
                         "platform_sync: 开头）的商品才可标为真实；示例与模拟商品固定为测试标签。",
                "item": cur,
            }
    item = s.set_product_origin(int(item_id), origin)
    if item is None:
        return {"ok": False, "error": "商品档案不存在", "item": None}
    return {"ok": True, "item": item}


def set_corpus_loaded(store: Any, item_id: int, loaded: bool) -> dict[str, Any]:
    s = _s(store)
    item = s.set_corpus_entry_loaded(int(item_id), loaded)
    if item is None:
        return {"ok": False, "error": "语料条目不存在", "item": None}
    return {"ok": True, "item": item}


def set_corpus_origin(store: Any, item_id: int, origin: str) -> dict[str, Any]:
    s = _s(store)
    if normalize_data_origin(origin) == "real":
        cur = s.get_corpus_entry(int(item_id))
        if cur is None:
            return {"ok": False, "error": "语料条目不存在", "item": None}
        pk = str(cur.get("product_key") or "").strip()
        src = str(cur.get("source") or "").lower()
        blocked = src.startswith("builtin:test_sample") or pk.startswith("TEST-")
        if not blocked and pk:
            linked_rows = s.list_product_profiles(product_key=pk)
            linked = linked_rows[0] if linked_rows else None
            if linked is not None and not product_can_be_real(linked):
                blocked = True
        if blocked:
            return {
                "ok": False,
                "error": "示例/测试问答固定为测试标签；不能改标真实。真实问答请来自平台账号数据审核。",
                "item": cur,
            }
    item = s.set_corpus_entry_origin(int(item_id), origin)
    if item is None:
        return {"ok": False, "error": "语料条目不存在", "item": None}
    return {"ok": True, "item": item}


def install_sample_data(store: Any = None, **kwargs: Any) -> dict[str, Any]:
    """安装/重置内置测试商品、问答和示例会话（全部标记 test，不进入真实客户链路）。"""
    from . import sample_data as sample_mod

    return sample_mod.install_sample_data(_s(store), **kwargs)


def list_sample_chats() -> list[dict[str, Any]]:
    from . import sample_data as sample_mod

    return sample_mod.list_sample_chats()


def simulate_message(text: str, *, store: Any = None, **kwargs: Any) -> dict[str, Any]:
    """整套系统离线模拟：独立沙箱运行工作流 v2（工单/飞书/回执/日志），不真实发送/不写主库。"""
    from . import simulator as simulator_mod

    kwargs.setdefault("store", _s(store))
    return simulator_mod.simulate_message(text, **kwargs)


def list_gaps(store: Any = None, *, status: str | None = None, kind: str | None = None) -> dict[str, Any]:
    s = _s(store)
    all_items = s.list_knowledge_gaps()
    items = [
        g for g in all_items
        if (status is None or g.get("status") == status)
        and (kind is None or g.get("kind") == kind)
    ]
    counts = {"open": 0, "resolved": 0, "dismissed": 0, "total": len(all_items),
              "gap": 0, "conflict": 0}
    for g in all_items:
        st = str(g.get("status") or "open")
        counts[st] = counts.get(st, 0) + 1
        kd = str(g.get("kind") or "gap")
        counts[kd] = counts.get(kd, 0) + 1
    return {"items": items, "counts": counts}


def resolve_gap(store: Any, gap_id: int, status: str = "resolved") -> dict[str, Any]:
    s = _s(store)
    try:
        s.update_knowledge_gap_status(int(gap_id), status)
        return {"ok": True, "gap_id": int(gap_id), "status": status}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def review_category(store: Any, category_id: int, action: str, *, reviewer: str = "", note: str = "") -> dict[str, Any]:
    s = _s(store)
    try:
        item = s.review_product_category(int(category_id), _norm_act(action), reviewer, note)
    except Exception as e:
        return {"ok": False, "error": str(e), "item": None}
    if item is None:
        return {"ok": False, "error": "类别不存在", "item": None}
    return {"ok": True, "item": item}


def review_intent(store: Any, intent_id: int, action: str, *, reviewer: str = "", note: str = "") -> dict[str, Any]:
    s = _s(store)
    try:
        item = s.review_corpus_intent(int(intent_id), _norm_act(action), reviewer, note)
    except Exception as e:
        return {"ok": False, "error": str(e), "item": None}
    if item is None:
        return {"ok": False, "error": "意图不存在", "item": None}
    return {"ok": True, "item": item}


def _entry_text(item: dict[str, Any]) -> str:
    pb = item.get("answer_playbook") if isinstance(item.get("answer_playbook"), dict) else {}
    parts = list(item.get("question_variants") or [])
    for k in ("answer", "fallback_text", "followup_strategy"):
        if pb.get(k):
            parts.append(str(pb[k]))
    for k in ("steps", "conditions", "negative_conditions", "escalate_conditions"):
        parts.extend(str(x) for x in (pb.get(k) or []))
    return "\n".join(parts)


def review_corpus(
    store: Any, item_id: int, action: str, *, reviewer: str = "", note: str = ""
) -> dict[str, Any]:
    """审核语料条目：approve 前做隐私/边界/完整性校验；reject/reset 直接生效。"""
    s = _s(store)
    item = s.get_corpus_entry(int(item_id))
    if item is None:
        return {"ok": False, "error": "语料条目不存在", "item": None}
    try:
        act = _norm_act(action)
    except ValueError as e:
        return {"ok": False, "error": str(e), "item": item}
    warnings: list[str] = []
    if act == "approve":
        if not (item.get("question_variants") or []):
            return {"ok": False, "error": "缺少问法（question_variants）", "item": item}
        text = _entry_text(item)
        flags = scan_risk_flags(text)
        hard = [f for f in flags if f in HARD_PII_FLAGS]
        if hard:
            return {
                "ok": False,
                "error": f"存在未脱敏隐私({','.join(hard)})，请先编辑脱敏后再通过",
                "item": item,
            }
        if "conflict" in (item.get("risk_flags") or []):
            warnings.append("条目带冲突标记，请确认已核对数据缺口/冲突清单")
        pol = policy_mod.evaluate(text)
        if pol["category"] == "block":
            return {
                "ok": False,
                "error": "命中阻断级边界规则(" + ",".join(pol["matched_rules"]) + ")，不能通过；请编辑或拒绝",
                "item": item,
            }
        if pol["category"] in ("escalate", "review"):
            warnings.append("命中边界规则(" + ",".join(pol["matched_rules"]) + ")，仅可用于转人工/复核话术")
    item2 = s.review_corpus_entry(int(item_id), act, reviewer, note)
    return {"ok": True, "item": item2, "warnings": warnings}


def edit_corpus(store: Any, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    """人工编辑语料条目（自动脱敏；编辑后回到 pending 需重新审核）。"""
    s = _s(store)
    existing = s.get_corpus_entry(int(item_id))
    if existing is None:
        return {"ok": False, "error": "语料条目不存在", "item": None}
    merged = {
        "category_key": existing.get("category_key") or "",
        "product_key": existing.get("product_key") or "",
        "intent_key": existing.get("intent_key") or "",
        "question_variants": existing.get("question_variants") or [],
        "answer_playbook": existing.get("answer_playbook") or {},
        "keywords": existing.get("keywords") or [],
        "negative_keywords": existing.get("negative_keywords") or [],
        "priority": existing.get("priority") or 0,
        "version": int(existing.get("version") or 1) + 1,
        "confidence": existing.get("confidence") or 0.0,
        "source": existing.get("source") or "",
        "source_refs": existing.get("source_refs") or [],
        "risk_flags": existing.get("risk_flags") or [],
        "status": "pending",
    }
    for k in (
        "category_key", "category", "product_key", "intent_key", "question_variants",
        "question", "keywords", "negative_keywords", "priority", "confidence", "source",
    ):
        if k in fields:
            merged[k] = fields[k]
    if "answer_playbook" in fields:
        merged["answer_playbook"] = fields["answer_playbook"]
    elif "answer" in fields:
        pb = dict(existing.get("answer_playbook") or {})
        pb["answer"] = str(fields.get("answer") or "")
        merged["answer_playbook"] = pb
    if "answer" in fields:
        merged["answer"] = fields["answer"]
    payload, _hard, _flags, _text = corpus_mod._validate_entry_payload(merged)
    try:
        updated = s.update_corpus_entry(int(item_id), {
            k: payload[k] for k in (
                "intent_key", "category_key", "product_key", "question_variants",
                "answer_playbook", "keywords", "negative_keywords", "priority",
                "version", "confidence", "source", "source_refs", "risk_flags",
            )
        } | {"status": "pending", "reviewed_by": "", "reviewed_at": None, "review_note": ""})
    except Exception as e:
        return {"ok": False, "error": str(e), "item": existing}
    return {"ok": True, "item": updated}


def _product_text(p: dict[str, Any]) -> str:
    parts = [str(p.get("title") or ""), str(p.get("summary") or "")]
    parts.extend(str(x) for x in (p.get("selling_points") or []))
    parts.extend(str(x) for x in (p.get("constraints") or []))
    attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
    for a in attrs.values():
        if isinstance(a, dict):
            parts.append(str(a.get("value") or ""))
            parts.append(str(a.get("evidence") or ""))
    return "\n".join(parts)


def review_product(
    store: Any, item_id: int, action: str, *, reviewer: str = "", note: str = ""
) -> dict[str, Any]:
    """审核商品档案：approve 前校验隐私/边界/冲突属性，并把 inferred 属性标记为 verified。"""
    s = _s(store)
    item = s.get_product_profile(int(item_id))
    if item is None:
        return {"ok": False, "error": "商品档案不存在", "item": None}
    try:
        act = _norm_act(action)
    except ValueError as e:
        return {"ok": False, "error": str(e), "item": item}
    warnings: list[str] = []
    if act == "approve":
        if not str(item.get("title") or "").strip():
            return {"ok": False, "error": "缺少商品标题", "item": item}
        text = _product_text(item)
        flags = scan_risk_flags(text)
        hard = [f for f in flags if f in HARD_PII_FLAGS]
        if hard:
            return {"ok": False, "error": f"存在未脱敏隐私({','.join(hard)})，请先编辑脱敏后再通过", "item": item}
        pol = policy_mod.evaluate(text)
        if pol["category"] == "block":
            return {
                "ok": False,
                "error": "命中阻断级边界规则(" + ",".join(pol["matched_rules"]) + ")，不能通过",
                "item": item,
            }
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        conflicts = [k for k, a in attrs.items() if isinstance(a, dict) and str(a.get("status")) == "conflict"]
        if conflicts:
            return {
                "ok": False,
                "error": "存在冲突属性(" + ",".join(conflicts) + ")，请先编辑解决冲突或拒绝",
                "item": item,
            }
        new_attrs = {}
        for k, a in attrs.items():
            if isinstance(a, dict):
                a2 = dict(a)
                if str(a2.get("status")) == "inferred" and str(a2.get("value") or "").strip():
                    a2["status"] = "verified"
                new_attrs[k] = a2
        s.update_product_profile(int(item_id), {"attributes": new_attrs})
        if policy_mod.evaluate(text)["category"] in ("escalate", "review"):
            warnings.append("商品档案包含敏感口径，仅可按边界规则用于转人工/复核")
    item2 = s.review_product_profile(int(item_id), act, reviewer, note)
    return {"ok": True, "item": item2, "warnings": warnings}


def edit_product(store: Any, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    """人工编辑商品档案（自动脱敏；编辑后回到 pending）。"""
    s = _s(store)
    existing = s.get_product_profile(int(item_id))
    if existing is None:
        return {"ok": False, "error": "商品档案不存在", "item": None}
    merged = {
        "product_key": existing.get("product_key") or "",
        "category_key": existing.get("category_key") or "",
        "title": existing.get("title") or "",
        "aliases": existing.get("aliases") or [],
        "keywords": existing.get("keywords") or [],
        "summary": existing.get("summary") or "",
        "selling_points": existing.get("selling_points") or [],
        "attributes": existing.get("attributes") or {},
        "constraints": existing.get("constraints") or [],
        "related_resources": existing.get("related_resources") or [],
        "source": existing.get("source") or "",
        "source_refs": existing.get("source_refs") or [],
        "confidence": existing.get("confidence") or 0.0,
        "risk_flags": existing.get("risk_flags") or [],
        "version": int(existing.get("version") or 1) + 1,
        "status": "pending",
    }
    for k in (
        "product_key", "category_key", "category", "title", "aliases", "keywords",
        "summary", "selling_points", "attributes", "constraints", "related_resources",
        "confidence", "source",
    ):
        if k in fields:
            merged[k] = fields[k]
    payload, _hard, _flags, _text = corpus_mod._validate_product_payload(merged)
    try:
        updated = s.update_product_profile(int(item_id), {
            k: payload[k] for k in (
                "product_key", "category_key", "title", "aliases", "keywords", "summary",
                "selling_points", "attributes", "constraints", "related_resources",
                "confidence", "source", "source_refs", "risk_flags", "version",
            )
        } | {"status": "pending", "reviewed_by": "", "reviewed_at": None, "review_note": ""})
    except Exception as e:
        return {"ok": False, "error": str(e), "item": existing}
    return {"ok": True, "item": updated}


# =====================================================================
# 语料包导入导出
# =====================================================================
def import_corpus_pack(
    store: Any = None, data: Any = None, **kwargs: Any
) -> dict[str, Any]:
    return corpus_mod.import_corpus_pack(_s(store), data, **kwargs)


def import_corpus_pack_file(store: Any, path: str | Path, **kwargs: Any) -> dict[str, Any]:
    return corpus_mod.import_corpus_pack(_s(store), path=path, **kwargs)


def export_corpus_pack_str(store: Any = None, **kwargs: Any) -> str:
    return corpus_mod.export_corpus_pack(_s(store), **kwargs)


def export_corpus_pack_to_file(path: str | Path, store: Any = None, **kwargs: Any) -> str:
    return corpus_mod.export_corpus_pack_to_file(path, _s(store), **kwargs)


# =====================================================================
# 运行时检索 / 预览 / 边界
# =====================================================================
def classify(
    text: str,
    *,
    goods_id: str = "",
    sku_id: str = "",
    order: dict[str, Any] | None = None,
    store: Any = None,
    origin: str | None = None,
    loaded_only: bool = False,
    bound_product_key: str = "",
) -> dict[str, Any]:
    s = _s(store)
    det = corpus_mod.detect_product_context(
        text, goods_id, sku_id, order=order, store=s, include_pending=False,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
    )
    intent = corpus_mod.classify_intent(
        text, category_key=det.get("category_key") or "",
        product_key=det.get("product_key") or "", store=s,
    )
    return {"detection": det, "intent": intent}


def build_corpus_context(
    text: str,
    goods_id: str = "",
    sku_id: str = "",
    *,
    store: Any = None,
    order: dict[str, Any] | None = None,
    max_items: int = 6,
    max_chars: int = 1800,
    origin: str | None = None,
    loaded_only: bool = False,
    bound_product_key: str = "",
    strict_intent: bool = False,
) -> dict[str, Any]:
    return corpus_mod.build_corpus_context(
        text, goods_id, sku_id, store=_s(store), order=order,
        max_items=max_items, max_chars=max_chars,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
        strict_intent=strict_intent,
    )


def preview_injection(
    store: Any = None,
    text: str = "",
    goods_id: str = "",
    sku_id: str = "",
    order: dict[str, Any] | None = None,
    origin: str | None = None,
    loaded_only: bool = False,
    bound_product_key: str = "",
    strict_intent: bool = False,
) -> dict[str, Any]:
    """GUI 检索测试/注入预览：返回与 runner 注入相同的 context 与完整 trace。"""
    return build_corpus_context(
        text, goods_id, sku_id, store=store, order=order,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
        strict_intent=strict_intent,
    )


def policy_summary() -> dict[str, Any]:
    return policy_mod.summary()


def evaluate_policy(
    text: str, *, order: dict[str, Any] | None = None, redeemed: bool | None = None
) -> dict[str, Any]:
    return policy_mod.evaluate(text, order=order, redeemed=redeemed)


# =====================================================================
# 统计
# =====================================================================
def stats(store: Any = None) -> dict[str, Any]:
    s = _s(store)
    entries = s.list_corpus_entries()
    products = s.list_product_profiles()
    intents = s.list_corpus_intents()
    cats = s.list_product_categories()
    gaps = s.list_knowledge_gaps()
    imports = s.list_knowledge_imports(limit=200)
    return {
        "raw_documents": len(s.list_raw_documents(limit=10000)),
        "imports": len(imports),
        "messages": len(s.list_knowledge_messages(limit=100000)),
        "pairs": len(s.list_knowledge_pairs(limit=100000)),
        "corpus": _counts_by_status(entries),
        "products": _counts_by_status(products),
        "intents": _counts_by_status(intents),
        "categories": _counts_by_status(cats),
        "gaps": {
            "open": sum(1 for g in gaps if g.get("status") == "open"),
            "total": len(gaps),
            "gap": sum(1 for g in gaps if g.get("kind") == "gap"),
            "conflict": sum(1 for g in gaps if g.get("kind") == "conflict"),
        },
        "last_import": imports[0] if imports else None,
    }


class KnowledgeService:
    """绑定 store / archive_root 的服务对象，方便 GUI 一次性持有。"""

    def __init__(self, store: Any = None, archive_root: str | Path | None = None) -> None:
        self.store = store
        self.archive_root = archive_root

    def _s(self) -> Any:
        return _s(self.store)

    def workbench_status(self, **kwargs: Any) -> dict[str, Any]:
        return workbench_status(**kwargs)

    def import_chat_messages(self, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("store", self._s())
        kwargs.setdefault("archive_root", self.archive_root)
        return import_chat_messages(**kwargs)

    def export_chat_records(self, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("store", self._s())
        kwargs.setdefault("archive_root", self.archive_root)
        return export_chat_records(**kwargs)

    def import_file(self, path: str | Path, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("store", self._s())
        kwargs.setdefault("archive_root", self.archive_root)
        return import_file(path, **kwargs)

    def import_text(self, text: str, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("store", self._s())
        kwargs.setdefault("archive_root", self.archive_root)
        return import_text(text, **kwargs)

    def generate_product_drafts(self, **kwargs: Any) -> dict[str, Any]:
        return generate_product_drafts(self._s(), **kwargs)

    def generate_corpus_drafts(self, **kwargs: Any) -> dict[str, Any]:
        return generate_corpus_drafts(self._s(), **kwargs)

    def generate_all_drafts(self, **kwargs: Any) -> dict[str, Any]:
        return generate_all_drafts(self._s(), **kwargs)

    def list_categories(self, **kwargs: Any) -> dict[str, Any]:
        return list_categories(self._s(), **kwargs)

    def list_intents(self, **kwargs: Any) -> dict[str, Any]:
        return list_intents(self._s(), **kwargs)

    def list_corpus(self, **kwargs: Any) -> dict[str, Any]:
        return list_corpus(self._s(), **kwargs)

    def list_products(self, **kwargs: Any) -> dict[str, Any]:
        return list_products(self._s(), **kwargs)

    def set_product_loaded(self, item_id: int, loaded: bool) -> dict[str, Any]:
        return set_product_loaded(self._s(), item_id, loaded)

    def set_product_origin(self, item_id: int, origin: str) -> dict[str, Any]:
        return set_product_origin(self._s(), item_id, origin)

    def set_corpus_loaded(self, item_id: int, loaded: bool) -> dict[str, Any]:
        return set_corpus_loaded(self._s(), item_id, loaded)

    def set_corpus_origin(self, item_id: int, origin: str) -> dict[str, Any]:
        return set_corpus_origin(self._s(), item_id, origin)

    def install_sample_data(self, **kwargs: Any) -> dict[str, Any]:
        return install_sample_data(self._s(), **kwargs)

    def list_sample_chats(self) -> list[dict[str, Any]]:
        return list_sample_chats()

    def simulate_message(self, text: str, **kwargs: Any) -> dict[str, Any]:
        return simulate_message(text, store=self._s(), **kwargs)

    def list_gaps(self, **kwargs: Any) -> dict[str, Any]:
        return list_gaps(self._s(), **kwargs)

    def review_corpus(self, item_id: int, action: str, **kwargs: Any) -> dict[str, Any]:
        return review_corpus(self._s(), item_id, action, **kwargs)

    def edit_corpus(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        return edit_corpus(self._s(), item_id, fields)

    def review_product(self, item_id: int, action: str, **kwargs: Any) -> dict[str, Any]:
        return review_product(self._s(), item_id, action, **kwargs)

    def edit_product(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        return edit_product(self._s(), item_id, fields)

    def review_category(self, item_id: int, action: str, **kwargs: Any) -> dict[str, Any]:
        return review_category(self._s(), item_id, action, **kwargs)

    def review_intent(self, item_id: int, action: str, **kwargs: Any) -> dict[str, Any]:
        return review_intent(self._s(), item_id, action, **kwargs)

    def resolve_gap(self, gap_id: int, status: str = "resolved") -> dict[str, Any]:
        return resolve_gap(self._s(), gap_id, status)

    def import_corpus_pack(self, data: Any = None, **kwargs: Any) -> dict[str, Any]:
        return import_corpus_pack(self._s(), data, **kwargs)

    def import_corpus_pack_file(self, path: str | Path, **kwargs: Any) -> dict[str, Any]:
        return import_corpus_pack_file(self._s(), path, **kwargs)

    def export_corpus_pack(self, **kwargs: Any) -> str:
        return export_corpus_pack_str(self._s(), **kwargs)

    def export_corpus_pack_to_file(self, path: str | Path, **kwargs: Any) -> str:
        return export_corpus_pack_to_file(path, self._s(), **kwargs)

    def classify(self, text: str, **kwargs: Any) -> dict[str, Any]:
        return classify(text, store=self._s(), **kwargs)

    def build_corpus_context(self, text: str, goods_id: str = "", sku_id: str = "", **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("store", self._s())
        return build_corpus_context(text, goods_id, sku_id, **kwargs)

    def preview_injection(self, text: str = "", goods_id: str = "", sku_id: str = "", **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("store", self._s())
        return preview_injection(text=text, goods_id=goods_id, sku_id=sku_id, **kwargs)

    def stats(self) -> dict[str, Any]:
        return stats(self._s())


__all__ = [
    "KnowledgeService",
    "build_corpus_context",
    "classify",
    "discover_api_clues_detail",
    "edit_corpus",
    "edit_product",
    "evaluate_policy",
    "export_chat_records",
    "export_corpus_pack_str",
    "export_corpus_pack_to_file",
    "generate_all_drafts",
    "generate_corpus_drafts",
    "generate_product_drafts",
    "import_chat_messages",
    "import_corpus_pack",
    "import_corpus_pack_file",
    "import_file",
    "import_raw_bytes",
    "import_text",
    "install_sample_data",
    "list_categories",
    "list_corpus",
    "list_gaps",
    "list_intents",
    "list_products",
    "list_sample_chats",
    "policy_summary",
    "preview_injection",
    "product_can_be_real",
    "resolve_gap",
    "review_category",
    "review_corpus",
    "review_intent",
    "review_product",
    "set_corpus_loaded",
    "set_corpus_origin",
    "set_product_loaded",
    "set_product_origin",
    "simulate_message",
    "stats",
    "workbench_status",
]
