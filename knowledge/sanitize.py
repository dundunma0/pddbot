"""隐私脱敏、噪声判定与客服问答配对（knowledge 包基础清洗层）

原则：
    - 原始未脱敏内容只允许存在于不可变 raw 归档（raw_chats/**）中；
      所有派生表（knowledge_message / knowledge_pair / corpus_entry / product_profile …）
      只写本模块 ``mask_pii`` 处理后的文本。
    - 脱敏保留业务语义：把手机号/证件号/长单号/卡密/详细地址/网盘链接/URL query
      替换为占位符，不删除整句。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 命中这些标记表示“必须脱敏后不得直接进入知识表”的硬隐私项
HARD_PII_FLAGS = (
    "phone",
    "id_card",
    "long_number",
    "pan_link",
    "url_query",
    "extract_code",
    "address",
)

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{10}(\d{3}[\dXx])(?!\d)")
_LONG_NUM_RE = re.compile(r"(?<!\d)\d{10,}(?!\d)")
_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}$")

_PAN_LINK_RE = re.compile(
    r"https?://(?:"
    r"pan\.baidu\.com/s/[A-Za-z0-9_\-]+|"
    r"pan\.quark\.cn/s/[A-Za-z0-9_\-]+|"
    r"(?:www\.)?(?:alipan|aliyundrive)\.com/s/[A-Za-z0-9_\-]+|"
    r"pan\.xunlei\.com/s/[A-Za-z0-9_\-]+|"
    r"(?:www\.)?123pan\.com/s/[A-Za-z0-9_\-]+"
    r")(?:\?[^\s<>\"'）)，,。；;]*)?",
    re.IGNORECASE,
)
_ANY_URL_RE = re.compile(r"https?://[^\s<>\"'）)，,。；;]+", re.IGNORECASE)

# 提取码/访问码/卡密等「关键词 + 值」
_CODE_VALUE_RE = re.compile(
    r"((?:提取码|访问码|密码|卡密|卡券码|激活码|兑换码)\s*[:：=]?\s*)([A-Za-z0-9]{4,24})",
)
# “提取码 abcd” 也覆盖；但避免把「卡密是什么」误伤——值须为字母数字且>=4位
_CODE_WORD_RE = re.compile(r"(提取码|访问码)([A-Za-z0-9]{4,12})")

_ADDRESS_LABEL_RE = re.compile(
    r"((?:收货地址|详细地址|地址|住址)\s*[:：]?\s*)(?!\[)([^\n，,。；;！!？?\[\]：:]{4,60})",
)
_ADDRESS_STRUCT_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,10}(?:省|自治区|市)[\u4e00-\u9fa5]{1,10}(?:市|区|县|旗)"
    r"[\u4e00-\u9fa5\dA-Za-z\-]{2,40}(?:路|街|道|巷|号|小区|花园|大厦|栋|幢|单元|室|村)",
)

_EMOJI_RE = re.compile(
    "[" "\U0001F300-\U0001FAFF" "\U00002600-\U000027BF" "\U0001F000-\U0001F0FF"
    "\U00002190-\U000021FF" "\U00002B00-\U00002BFF" "\uFE0F\u200D\u20E3" "]",
)
_PUNCT_RE = re.compile(r"[\s\u3000，,。.！!？?~～、；;：:\-—_=+*#…·\"'“”‘’()（）\[\]【】<>《》/\\|]+")

_GREETING_WORDS = {
    "你好", "您好", "在吗", "在不在", "在么", "哈喽", "hello", "hi", "嗨", "嗨喽",
    "早上好", "上午好", "中午好", "下午好", "晚上好", "晚安", "谢谢", "谢谢你",
    "谢谢啦", "感谢", "好的", "好滴", "好的呢", "好", "嗯", "嗯嗯", "哦", "哦哦",
    "ok", "okay", "收到", "明白了", "知道了", "辛苦了", "亲", "老板", "有人吗",
    "问一下", "请问", "在不在呀", "谢谢老板", "好的谢谢", "可以用", "行", "可以",
    "没见过", "哼哼", "哈哈", "哈哈哈", "呵呵",
}

ROLE_ALIASES: dict[str, str] = {
    "user": "user", "buyer": "user", "customer": "user", "client": "user",
    "客户": "user", "买家": "user", "顾客": "user", "q": "user", "ask": "user",
    "mall_cs": "mall_cs", "cs": "mall_cs", "seller": "mall_cs", "merchant": "mall_cs",
    "human": "mall_cs", "agent": "mall_cs", "staff": "mall_cs", "operator": "mall_cs",
    "service": "mall_cs", "客服": "mall_cs", "商家": "mall_cs", "人工": "mall_cs",
    "人工客服": "mall_cs", "answer": "mall_cs", "a": "mall_cs", "reply": "mall_cs",
    "bot": "bot", "auto": "bot", "robot": "bot", "ai": "bot", "机器人": "bot",
    "自动回复": "bot", "系统": "system", "system": "system", "平台": "system",
    "mall_system": "system", "notice": "system", "通知": "system",
}


class ImportParseError(ValueError):
    """导入解析失败（附可读原因，供 GUI/CLI 直接展示）。"""


def normalize_role(role: Any) -> str:
    """把各种来源的角色字段归一到 user / mall_cs / bot / system / other。"""
    r = str(role or "").strip().lower()
    if not r:
        return "other"
    r = r.replace("-", "_").replace(" ", "_")
    if r in ROLE_ALIASES:
        return ROLE_ALIASES[r]
    for k, v in ROLE_ALIASES.items():
        if len(k) >= 2 and k in r:
            return v
    return "other"


def clean_text(text: Any) -> str:
    """折叠空白/控制字符，保留文本原意。"""
    t = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"[ \t\u3000]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def scan_risk_flags(text: str) -> list[str]:
    """检测文本中的敏感/隐私类别（只返回类别标签，不返回值本身）。"""
    t = str(text or "")
    if not t:
        return []
    flags: list[str] = []
    if _PHONE_RE.search(t):
        flags.append("phone")
    if _ID_CARD_RE.search(t):
        flags.append("id_card")
    if _PAN_LINK_RE.search(t):
        flags.append("pan_link")
    if _CODE_VALUE_RE.search(t) or _CODE_WORD_RE.search(t):
        flags.append("extract_code")
    if _ADDRESS_LABEL_RE.search(t) or _ADDRESS_STRUCT_RE.search(t):
        flags.append("address")
    # URL 带 query 或敏感参数
    for m in _ANY_URL_RE.finditer(t):
        url = m.group(0)
        if "?" in url or "&" in url:
            flags.append("url_query")
            break
    # 长数字（订单号/卡密/单号），排除日期
    for m in _LONG_NUM_RE.finditer(t):
        token = m.group(0)
        if _DATE_RE.match(token):
            continue
        flags.append("long_number")
        break
    # 去重保序
    out: list[str] = []
    for f in flags:
        if f not in out:
            out.append(f)
    return out


def has_hard_pii(text: str) -> bool:
    return any(f in HARD_PII_FLAGS for f in scan_risk_flags(text))


def mask_pii(text: Any) -> str:
    """对文本做脱敏（保留业务语义），返回脱敏后的文本。"""
    t = clean_text(text)
    if not t:
        return ""

    # 1) 网盘链接（整段替换为占位符）
    t = _PAN_LINK_RE.sub("[网盘链接已隐藏]", t)

    # 2) 其他 URL：去掉 query/fragment（保留协议+域名+路径）
    def _strip_url(m: re.Match[str]) -> str:
        url = m.group(0)
        base = url.split("?", 1)[0].split("#", 1)[0]
        if base != url:
            return base + "?[参数已隐藏]"
        return base

    t = _ANY_URL_RE.sub(_strip_url, t)

    # 3) 提取码/访问码/卡密等「关键词+值」
    t = _CODE_VALUE_RE.sub(lambda m: m.group(1) + "[已隐藏]", t)
    t = _CODE_WORD_RE.sub(lambda m: m.group(1) + "[已隐藏]", t)

    # 4) 证件号 / 手机号 / 长数字单号
    t = _ID_CARD_RE.sub("[证件号已隐藏]", t)
    t = _PHONE_RE.sub("[手机号已隐藏]", t)

    def _mask_long(m: re.Match[str]) -> str:
        token = m.group(0)
        if _DATE_RE.match(token):
            return token
        return "[单号已隐藏]"

    t = _LONG_NUM_RE.sub(_mask_long, t)

    # 5) 地址（带标签或结构化省市区路号）
    t = _ADDRESS_LABEL_RE.sub(lambda m: m.group(1) + "[地址已隐藏]", t)
    t = _ADDRESS_STRUCT_RE.sub("[地址已隐藏]", t)
    return t.strip()


def is_noise(text: Any) -> bool:
    """问候/表情/无意义短句（不含业务信息）判定。"""
    t = clean_text(text)
    if not t:
        return True
    core = _EMOJI_RE.sub("", t)
    core = _PUNCT_RE.sub("", core).lower()
    if not core:
        return True
    if core in _GREETING_WORDS:
        return True
    # 重复口头禅如“哈哈哈”“嗯嗯嗯”“好好好”
    if len(core) <= 6 and len(set(core)) <= 2 and re.search(r"[\u4e00-\u9fa5]", core):
        return True
    return False


def pair_messages(
    records: Iterable[dict[str, Any]],
    *,
    max_question_chars: int = 300,
    max_answer_chars: int = 1000,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """把已脱敏的规范化消息按 uid + 时间配对为客户问题 ↔ 人工客服答复。

    records 元素字段：uid, role, content, ts, session_id, msg_id, import_id, source。
    配对规则：
        - bot/system 消息跳过（计入统计，不参与配对）；
        - 客户消息（user）：去掉问候/表情噪声后成为待配对问题；连续多条客户消息时，
          仅保留最后一条为问题（更早的计入 noise/unpaired 统计，避免把多句拆散错配）；
        - 人工客服（mall_cs）：若存在待配对问题 → 成对；否则计入 orphan_cs；
        - 结尾仍无答复的问题计入 unpaired_user。
    返回 (pairs, stats)。pair 字段：uid, question, answer, ts, source, source_refs,
    import_id, risk_flags(list)。
    """
    stats = {
        "total": 0,
        "user": 0,
        "mall_cs": 0,
        "bot_skipped": 0,
        "system_skipped": 0,
        "other_skipped": 0,
        "noise_dropped": 0,
        "unpaired_user": 0,
        "orphan_cs": 0,
        "pairs": 0,
        "answer_too_long_truncated": 0,
    }
    ordered = sorted(
        enumerate(records),
        key=lambda x: (
            str(x[1].get("uid") or ""),
            int(x[1].get("ts") or 0),
            x[0],
        ),
    )
    pairs: list[dict[str, Any]] = []
    pending_by_uid: dict[str, dict[str, Any]] = {}
    for _idx, rec in ordered:
        stats["total"] += 1
        uid = str(rec.get("uid") or "") or "default"
        role = normalize_role(rec.get("role"))
        content = mask_pii(rec.get("content") or "")
        if role == "bot":
            stats["bot_skipped"] += 1
            continue
        if role == "system":
            stats["system_skipped"] += 1
            continue
        if role not in ("user", "mall_cs"):
            stats["other_skipped"] += 1
            continue
        if role == "user":
            stats["user"] += 1
            if is_noise(content):
                stats["noise_dropped"] += 1
                continue
            if uid in pending_by_uid:
                stats["unpaired_user"] += 1
            q = content[:max_question_chars]
            pending_by_uid[uid] = {
                "uid": uid,
                "question": q,
                "ts": rec.get("ts"),
                "session_id": rec.get("session_id") or "",
                "import_id": rec.get("import_id"),
                "source": rec.get("source") or "",
                "question_msg_id": rec.get("msg_id") or "",
                "question_risk_flags": scan_risk_flags(q),
            }
            continue
        # mall_cs
        stats["mall_cs"] += 1
        pend = pending_by_uid.pop(uid, None)
        if pend is None:
            stats["orphan_cs"] += 1
            continue
        if is_noise(content):
            stats["noise_dropped"] += 1
            stats["unpaired_user"] += 1
            continue
        a = content[:max_answer_chars]
        if len(content) > max_answer_chars:
            stats["answer_too_long_truncated"] += 1
        flags = list(dict.fromkeys(pend["question_risk_flags"] + scan_risk_flags(a)))
        pairs.append({
            "uid": uid,
            "question": pend["question"],
            "answer": a,
            "ts": pend.get("ts") if pend.get("ts") is not None else rec.get("ts"),
            "session_id": pend.get("session_id") or "",
            "import_id": pend.get("import_id"),
            "source": rec.get("source") or pend.get("source") or "",
            "question_msg_id": pend.get("question_msg_id") or "",
            "answer_msg_id": rec.get("msg_id") or "",
            "risk_flags": flags,
        })
        stats["pairs"] += 1
    stats["unpaired_user"] += len(pending_by_uid)
    return pairs, stats


__all__ = [
    "HARD_PII_FLAGS",
    "ImportParseError",
    "ROLE_ALIASES",
    "clean_text",
    "has_hard_pii",
    "is_noise",
    "mask_pii",
    "normalize_role",
    "pair_messages",
    "scan_risk_flags",
]
