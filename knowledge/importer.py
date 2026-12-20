"""聊天记录/语料文件解析（把原始字节解析为脱敏后的规范化消息记录）

支持格式：
    - JSON：数组 / {list|data|records|rows|items|messages|...} / chat/list 风格嵌套
    - JSONL / NDJSON：每行一个 JSON 对象（或 {"messages":[...]}）
    - CSV：带表头行，字段名自适应（uid/role/content/ts/msg_id/session_id 等别名）
    - TXT：`客户：...` / `客服：...` / `买家: ...` / `问：...` / `答：...` 等带角色前缀，
           支持行首时间戳 `[2026-01-01 10:00:00]`；无角色前缀的纯文本按行/段落记为
           客户侧待分析文本（无法确定角色，不参与配对）。

安全约定：解析结果一律先经 ``sanitize.mask_pii`` 脱敏，原始字节只进不可变归档。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime
from typing import Any

from .sanitize import (
    ImportParseError,
    ROLE_ALIASES,
    clean_text,
    is_noise,
    mask_pii,
    normalize_role,
    scan_risk_flags,
)

MAX_RECORDS = 100_000

UID_KEYS = (
    "uid", "user_id", "userId", "buyer_id", "buyerId", "buyer_uid", "buyerUid",
    "customer_id", "customerId", "from_uid", "fromUid", "sender_uid", "senderUid",
    "userid", "openid", "chat_uid", "userUid",
)
ROLE_KEYS = (
    "role", "sender_role", "senderRole", "sender_type", "senderType", "from_role",
    "fromRole", "direction", "speaker", "role_type", "roleType", "msg_from", "sender",
)
CONTENT_KEYS = (
    "content", "text", "message", "msg", "body", "msg_content", "msgContent",
    "message_content", "messageContent", "chat_content", "msg_text", "plain_text",
)
TS_KEYS = (
    "ts", "time", "timestamp", "create_time", "createTime", "msg_time", "msgTime",
    "send_time", "sendTime", "datetime", "send_time_ms", "msg_time_ms", "timestamp_ms",
)
MSG_ID_KEYS = ("msg_id", "msgId", "message_id", "messageId", "msgid", "id")
SESSION_KEYS = (
    "session_id", "sessionId", "conversation_id", "conversationId", "chat_id",
    "chatId", "sessionIdStr",
)
CONTAINER_KEYS = (
    "list", "data", "records", "rows", "items", "messages", "msgList", "msg_list",
    "messageList", "chatList", "chats", "conversations", "result", "body",
)

_DIRECTION_ROLES = {
    "in": "user", "incoming": "user", "recv": "user", "receive": "user",
    "received": "user", "from_user": "user",
    "out": "mall_cs", "outgoing": "mall_cs", "send": "mall_cs", "sent": "mall_cs",
    "to_user": "mall_cs",
}

_TXT_ROLE_WORDS = {
    "买家": "user", "客户": "user", "顾客": "user", "user": "user",
    "问": "user", "问题": "user", "q": "user", "buyer": "user",
    "客服": "mall_cs", "商家": "mall_cs", "mall_cs": "mall_cs", "cs": "mall_cs",
    "答": "mall_cs", "回答": "mall_cs", "a": "mall_cs", "seller": "mall_cs",
    "bot": "bot", "机器人": "bot", "自动回复": "bot",
    "系统": "system", "system": "system",
}
_TXT_LINE_RE = re.compile(
    r"^\s*(?:\[(?P<bts>[^\]]{4,30})\]\s*)?"
    r"(?:(?P<role>买家|客户|顾客|客服|商家|机器人|自动回复|系统|"
    r"mall_cs|buyer|customer|user|seller|cs|bot|system|问|答|问题|回答|q|a)"
    r"\s*[:：]\s*)?(?P<content>.*)$",
    re.IGNORECASE,
)


def _get_ci(d: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """大小写不敏感地取第一个非空字段。"""
    if not isinstance(d, dict):
        return None
    lowered = {str(k).strip().lower(): v for k, v in d.items()}
    for k in keys:
        v = lowered.get(k.lower())
        if v not in (None, ""):
            return v
    return None


def parse_ts(value: Any) -> int | None:
    """把各种时间表示解析为 Unix 秒；无法解析返回 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = int(value)
        if v <= 0:
            return None
        if v > 10_000_000_000:  # 毫秒
            v //= 1000
        return v
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        try:
            v = int(float(s))
        except ValueError:
            return None
        if v <= 0:
            return None
        if v > 10_000_000_000:
            v //= 1000
        return v
    norm = (
        s.replace("年", "-").replace("月", "-").replace("日", " ")
        .replace("/", "-").replace("T", " ").replace("Z", "").strip()
    )
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(norm[:19], fmt).timestamp())
        except ValueError:
            continue
    try:
        return int(datetime.fromisoformat(norm).timestamp())
    except ValueError:
        return None


def _infer_role(role_val: Any, *, uid: str, from_val: Any = None) -> str:
    if role_val is not None and str(role_val).strip() != "":
        rv = str(role_val).strip()
        direct = _DIRECTION_ROLES.get(rv.lower())
        if direct:
            return direct
        mapped = normalize_role(rv)
        if mapped != "other":
            return mapped
        low = rv.lower()
        if any(w in low for w in ("bot", "robot", "auto", "机器")):
            return "bot"
        if any(w in low for w in ("system", "notice", "平台", "系统")):
            return "system"
        if any(w in low for w in ("seller", "merchant", "service", "客服", "商家", "staff")):
            return "mall_cs"
        if any(w in low for w in ("buyer", "user", "customer", "客户", "买家")):
            return "user"
    if from_val is not None and str(from_val).strip() != "" and uid:
        return "user" if str(from_val).strip() == str(uid).strip() else "mall_cs"
    return "user"


def _make_record(
    *,
    uid: str,
    role: str,
    content: str,
    ts: int | None,
    msg_id: str,
    session_id: str,
    source: str,
    idx: int,
) -> dict[str, Any] | None:
    raw_text = clean_text(content)
    if not raw_text:
        return None
    flags = scan_risk_flags(raw_text)
    masked = mask_pii(raw_text)
    if not masked:
        return None
    if not msg_id:
        digest = hashlib.sha1(
            f"{uid}|{role}|{ts or ''}|{masked}|{idx}".encode("utf-8")
        ).hexdigest()[:14]
        msg_id = f"gen:{digest}"
    return {
        "uid": str(uid or "default"),
        "role": role,
        "content": masked,
        "ts": ts,
        "msg_id": str(msg_id),
        "session_id": str(session_id or ""),
        "source": source,
        "risk_flags": flags,
    }


def _dict_to_records(
    obj: dict[str, Any],
    *,
    ctx: dict[str, Any],
    source: str,
    idx: int,
) -> list[dict[str, Any]]:
    """把一个 JSON 对象（可能含 question/answer 结构）转成 0..n 条记录。"""
    out: list[dict[str, Any]] = []
    # 嵌套 chat/list 场景：消息对象自身的 from_uid 是发送者，会话 uid 以容器上下文优先
    uid_raw = ctx.get("uid") or _get_ci(obj, UID_KEYS) or ""
    session_raw = _get_ci(obj, SESSION_KEYS) or ctx.get("session_id") or ""
    uid = str(uid_raw).strip() or str(session_raw).strip() or ctx.get("default_uid") or "default"
    session_id = str(session_raw).strip() or ("" if uid == "default" else uid)

    q = obj.get("question")
    a = obj.get("answer")
    if _get_ci(obj, CONTENT_KEYS) is None and isinstance(q, str) and isinstance(a, str):
        ts_v = parse_ts(_get_ci(obj, TS_KEYS))
        r_q = _make_record(
            uid=uid, role="user", content=q, ts=ts_v,
            msg_id=str(_get_ci(obj, MSG_ID_KEYS) or "") + "-q" if _get_ci(obj, MSG_ID_KEYS) else "",
            session_id=session_id, source=source, idx=idx * 2,
        )
        r_a = _make_record(
            uid=uid, role="mall_cs", content=a,
            ts=(ts_v + 1) if ts_v is not None else None,
            msg_id=str(_get_ci(obj, MSG_ID_KEYS) or "") + "-a" if _get_ci(obj, MSG_ID_KEYS) else "",
            session_id=session_id, source=source, idx=idx * 2 + 1,
        )
        if r_q:
            out.append(r_q)
        if r_a:
            out.append(r_a)
        return out

    content = _get_ci(obj, CONTENT_KEYS)
    if content is None or isinstance(content, (dict, list)):
        return out
    role_raw = _get_ci(obj, ROLE_KEYS)
    from_raw = obj.get("from") if isinstance(obj.get("from"), (str, int)) else None
    if from_raw is None:
        from_raw = _get_ci(obj, ("from_uid", "fromUid", "sender_uid", "senderUid"))
    if role_raw is None and ctx.get("role_hint"):
        role = ctx["role_hint"]
    else:
        role = _infer_role(role_raw, uid=uid, from_val=from_raw)
    rec = _make_record(
        uid=uid,
        role=role,
        content=str(content),
        ts=parse_ts(_get_ci(obj, TS_KEYS)),
        msg_id=str(_get_ci(obj, MSG_ID_KEYS) or ""),
        session_id=session_id,
        source=source,
        idx=idx,
    )
    if rec:
        out.append(rec)
    return out


def _looks_like_record(obj: dict[str, Any]) -> bool:
    if _get_ci(obj, CONTENT_KEYS) is not None:
        return True
    return isinstance(obj.get("question"), str) and isinstance(obj.get("answer"), str)


def _walk_json(
    obj: Any,
    *,
    out: list[tuple[dict[str, Any], dict[str, Any]]],
    ctx: dict[str, Any],
    depth: int = 0,
) -> None:
    if depth > 8 or len(out) > MAX_RECORDS:
        return
    if isinstance(obj, list):
        for item in obj:
            _walk_json(item, out=out, ctx=ctx, depth=depth + 1)
        return
    if not isinstance(obj, dict):
        return
    if _looks_like_record(obj):
        out.append((obj, ctx))
        return
    progressed = False
    for k in CONTAINER_KEYS:
        if k in obj and isinstance(obj[k], (list, dict)):
            child = dict(ctx)
            u = _get_ci(obj, UID_KEYS)
            s = _get_ci(obj, SESSION_KEYS)
            if u not in (None, ""):
                child["uid"] = str(u)
            if s not in (None, ""):
                child["session_id"] = str(s)
            kl = k.lower()
            if "message" in kl or "msg" in kl:
                child.setdefault("role_hint", "")
            _walk_json(obj[k], out=out, ctx=child, depth=depth + 1)
            progressed = True
    if not progressed:
        # 单条松散记录（有 sender/role 和 text 以外的常见字段已在 _looks_like_record 覆盖）
        return


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ImportParseError("文件编码无法识别（支持 UTF-8 / GB18030）")


def detect_format(data: bytes, *, fmt: str | None = None, filename: str | None = None) -> str:
    if fmt:
        f = fmt.strip().lower().lstrip(".")
        if f in ("jsonl", "ndjson"):
            return "jsonl"
        if f in ("json",):
            return "json"
        if f in ("csv",):
            return "csv"
        if f in ("txt", "text", "log", "clipboard"):
            return "txt"
        raise ImportParseError(f"不支持的导入格式: {fmt}（支持 json/jsonl/csv/txt）")
    if filename:
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if ext in ("jsonl", "ndjson"):
            return "jsonl"
        if ext == "json":
            return "json"
        if ext == "csv":
            return "csv"
        if ext in ("txt", "text", "log"):
            return "txt"
    text = data.lstrip(b"\xef\xbb\xbf \t\r\n")[:4096]
    if not text:
        return "txt"
    if text[:1] in (b"{", b"["):
        # 多行多个独立 JSON 对象 → JSONL
        stripped = _decode(data).strip()
        if stripped.startswith("[") or stripped.startswith("{"):
            try:
                json.loads(stripped)
                return "json"
            except Exception:
                return "jsonl"
    first_line = text.split(b"\n", 1)[0]
    if b"," in first_line and re.search(rb"[A-Za-z_]", first_line):
        return "csv"
    return "txt"


def _parse_json(data: bytes, source: str, default_uid: str, *, jsonl: bool = False) -> list[dict[str, Any]]:
    text = _decode(data)
    out: list[tuple[dict[str, Any], dict[str, Any]]] = []
    ctx = {"default_uid": default_uid}
    if jsonl:
        for lineno, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError as e:
                raise ImportParseError(f"JSONL 第 {lineno} 行解析失败: {e.msg}") from e
            _walk_json(obj, out=out, ctx=ctx)
    else:
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as e:
            raise ImportParseError(f"JSON 解析失败（第 {e.lineno} 行第 {e.colno} 列）: {e.msg}") from e
        _walk_json(obj, out=out, ctx=ctx)
    records: list[dict[str, Any]] = []
    for idx, (obj, c) in enumerate(out):
        if len(records) >= MAX_RECORDS:
            break
        records.extend(_dict_to_records(obj, ctx=c, source=source, idx=idx))
    if not records:
        raise ImportParseError("JSON 中未找到可识别的聊天消息（需要 content/text/message 或 question/answer 字段）")
    return records


def _parse_csv(data: bytes, source: str, default_uid: str) -> list[dict[str, Any]]:
    text = _decode(data)
    if not text.strip():
        raise ImportParseError("CSV 内容为空")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ImportParseError("CSV 缺少表头行")
    header_norm = {str(h).strip().lower() for h in reader.fieldnames if h}
    known = {k.lower() for k in CONTENT_KEYS} | {"question", "answer"}
    if not (header_norm & known):
        raise ImportParseError(
            "CSV 表头缺少可识别的正文字段（content/text/message/question+answer）"
        )
    records: list[dict[str, Any]] = []
    for idx, row in enumerate(reader):
        if len(records) >= MAX_RECORDS:
            break
        if not row or all((v is None or str(v).strip() == "") for v in row.values()):
            continue
        cleaned = {str(k).strip(): v for k, v in row.items() if k is not None}
        records.extend(_dict_to_records(cleaned, ctx={"default_uid": default_uid}, source=source, idx=idx))
    if not records:
        raise ImportParseError("CSV 中没有有效数据行")
    return records


def _parse_txt(data: bytes, source: str, default_uid: str) -> list[dict[str, Any]]:
    text = _decode(data)
    if not text.strip():
        raise ImportParseError("TXT 内容为空")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    has_roles = False
    for ln in lines:
        m = _TXT_LINE_RE.match(ln)
        if m and m.group("role"):
            has_roles = True
            break
    records: list[dict[str, Any]] = []
    if has_roles:
        uid = default_uid or "default"
        current: dict[str, Any] | None = None
        last_ts: int | None = None
        idx = 0
        for ln in lines:
            m = _TXT_LINE_RE.match(ln)
            role_word = m.group("role") if m else None
            content = (m.group("content") if m else ln).strip()
            ts_raw = m.group("bts") if m else None
            if role_word:
                role = _TXT_ROLE_WORDS.get(role_word.lower(), normalize_role(role_word))
                ts = parse_ts(ts_raw) if ts_raw else last_ts
                if ts is not None:
                    last_ts = ts
                if role in ("bot", "system"):
                    current = None
                    continue
                rec = _make_record(
                    uid=uid, role=role, content=content, ts=ts, msg_id="",
                    session_id=uid, source=source, idx=idx,
                )
                idx += 1
                if rec:
                    records.append(rec)
                    current = rec
                else:
                    current = None
            elif content:
                if current is not None:
                    # 续行并入上一条消息（多行消息）
                    merged = mask_pii((current["content"] + "\n" + content).strip())
                    flags = list(dict.fromkeys(current["risk_flags"] + scan_risk_flags(content)))
                    current["content"] = merged
                    current["risk_flags"] = flags
                else:
                    rec = _make_record(
                        uid=uid, role="user", content=content, ts=last_ts, msg_id="",
                        session_id=uid, source=source, idx=idx,
                    )
                    idx += 1
                    if rec:
                        records.append(rec)
                        current = rec
            else:
                current = None
        if not records:
            raise ImportParseError("TXT 中没有有效聊天内容")
        return records

    # 无角色前缀：按空行分段（无空行则按行），全部记为客户侧待分析文本，不编造角色
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paragraphs) <= 1:
        paragraphs = [ln.strip() for ln in lines if ln.strip()]
    uid = default_uid or "default"
    for idx, para in enumerate(paragraphs):
        if len(records) >= MAX_RECORDS:
            break
        rec = _make_record(
            uid=uid, role="user", content=para, ts=None, msg_id="",
            session_id=uid, source=source, idx=idx,
        )
        if rec:
            records.append(rec)
    if not records:
        raise ImportParseError("TXT 中没有有效聊天内容")
    return records


def parse_records(
    data: bytes,
    *,
    fmt: str | None = None,
    filename: str | None = None,
    source: str = "import",
    default_uid: str = "default",
) -> dict[str, Any]:
    """解析原始字节为脱敏后的规范化消息列表。

    返回 {format, records, raw_record_count, business_records, limited}。
    records 中每条：uid, role, content(已脱敏), ts, msg_id, session_id, source, risk_flags。
    解析失败抛 ImportParseError（含可读原因）。
    """
    if not isinstance(data, (bytes, bytearray)):
        raise ImportParseError("导入数据必须是 bytes")
    data = bytes(data)
    if not data.strip():
        raise ImportParseError("导入内容为空")
    f = detect_format(data, fmt=fmt, filename=filename)
    if f in ("json", "jsonl"):
        records = _parse_json(data, source, default_uid, jsonl=(f == "jsonl"))
    elif f == "csv":
        records = _parse_csv(data, source, default_uid)
    else:
        records = _parse_txt(data, source, default_uid)
    business = [
        r for r in records
        if r["role"] in ("user", "mall_cs") and not is_noise(r["content"])
    ]
    return {
        "format": f,
        "records": records,
        "raw_record_count": len(records),
        "business_records": business,
        "limited": len(records) >= MAX_RECORDS,
    }


__all__ = [
    "MAX_RECORDS",
    "detect_format",
    "parse_records",
    "parse_ts",
]
