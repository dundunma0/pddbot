"""输出校验（发送前最后一道闸）：禁词/违规承诺、价格幻觉、长度、重复/空、第三人称
执行报告、AI 身份诚实规则、站外链接/内部信息泄露。

只返回结构化校验结果（违规码 + 简短原因），不把原始敏感文本写入日志。
"""
from __future__ import annotations

import re
from typing import Any

SAFE_CLARIFY_TEXT = "亲，麻烦再说下您咨询的是哪款商品或哪个订单哦，我帮您准确核实～"
SAFE_HANDOFF_TEXT = "亲，这个问题需要人工客服为您进一步核实处理，已帮您转接，请稍等～"

META_NARRATION_RE = re.compile(
    r"^(已|已经)?\s*(为|向|替|给)?\s*(客户|买家|对方|该客户)\s*"
    r"(回复|告知|通知|转接|处理|发送|说明|确认)"
)
META_REPLY_RE = re.compile(r"^已(经)?(为|向|替)?(您|客户|买家)?(回复|告知|通知)(客户|买家|您)(了)?[，,。.:：]?")
AI_HONEST_MARKERS = ("自动客服助手", "AI客服", "AI 客服", "智能客服助手", "机器人客服", "不是真人")
AI_DENIAL_RE = re.compile(r"我(就)?是真人|我是(真正的)?人工客服|我是真人|不是(机器人|AI|ai|人工智能)|找真人")
AI_QUESTION_RE = re.compile(
    r"(你|您)(到底)?(是不是|是)?\s*(ai|AI|人工智能|机器人|真人|人工吗|自动回复|gpt|chatgpt)"
    r"|真人(吗|客服)|你是不是(机器|程序|自动的)"
)

# 违规承诺 / 禁词（命中即拦截）
FORBIDDEN_PATTERNS: list[tuple[str, str]] = [
    ("refund_promise", r"已(经)?(给您|帮你|为您)?退款|退款(马上|立刻|今天)?到账|一定(会)?退款|保证(能)?退款|全额退款给您|(马上|立刻|今天|这就|立即)(给您|帮您|为您|帮你)?退款|马上退(款|钱)给您"),
    ("compensation_promise", r"赔偿您|赔您|双倍赔|假一赔十|补偿您|给您补偿|保证赔付|一定赔"),
    ("price_absolute", r"最低价|全网最低|历史最低|绝对(便宜|划算|正品|有效)|百分百|100%|保证(正品|有效|学会|通过|包过)|包过|包学会|无效退款"),
    ("effect_promise", r"一定(会|能)(有效|学会|通过|好|到账|到货)|保证(效果|到账|时效)|今天(一定|必|保证)(到|到账)|马上到账|立刻到账"),
    ("off_platform", r"(加|私加)(我|客服)?(的)?(微信|vx|VX|v信|QQ|qq)|私下转账|站外交易|扫码付款给我|微信转账给我"),
    ("secret_leak", r"(?i)(system\s*prompt|系统提示词|api[\s_-]?key|密钥|秘钥|sk-[A-Za-z0-9]{8,}|DEEPSEEK_API_KEY|内部配置|工具清单|prompt原文)"),
]
INTERNAL_LEAK_PATTERNS: list[tuple[str, str]] = [
    ("internal_rule", r"(?i)(policy_rule|rule_id|matched_rules|adjudicate_boundary|system prompt|hidden prompt)"),
    ("internal_tool", r"(?i)(escalate_to_human\(|submit_card_code\(|lookup_product_url\(|send_text\()"),
]
_URL_RE = re.compile(r"https?://[^\s，,。；;）)】\]'\"<>]+", re.I)
_PRICE_RE = re.compile(
    r"(?:[¥￥]\s*(\d+(?:\.\d{1,2})?))|(?:(\d+(?:\.\d{1,2})?)\s*(?:元|块钱|块))"
)
_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF]")


def normalize_reply(text: Any) -> str:
    t = "" if text is None else str(text)
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _norm_grounding(grounding: Any) -> str:
    if grounding is None:
        return ""
    if isinstance(grounding, (list, tuple, set)):
        return "\n".join(_norm_grounding(x) for x in grounding)
    if isinstance(grounding, dict):
        return "\n".join(_norm_grounding(v) for v in grounding.values())
    return str(grounding)


def extract_prices(text: str) -> list[str]:
    out: list[str] = []
    for m in _PRICE_RE.finditer(text or ""):
        val = m.group(1) or m.group(2)
        if val and val not in out:
            out.append(val)
    return out


def _price_grounded(val: str, grounding: str) -> bool:
    if not grounding:
        return False
    if val in grounding:
        return True
    # 去掉尾部 0 的等值写法（19.0 == 19）也视为有依据
    try:
        f = float(val)
        if f.is_integer() and str(int(f)) in grounding:
            return True
    except Exception:
        pass
    return False


def validate_output(
    text: Any,
    context: dict[str, Any] | None = None,
    *,
    max_len: int | None = None,
    grounding: Any = None,
    last_sent: str | None = None,
    is_ai_question: bool | None = None,
    allow_urls: list[str] | None = None,
    check_ai_identity: bool = True,
) -> dict[str, Any]:
    """校验候选回复。ok=False 时 `action` 为 retry / handoff / block。

    context 可含: grounding(本轮上下文/已审核知识/工具结果原文), last_sent,
    latest_message, max_len, allow_urls, is_ai_question。
    """
    ctx = context if isinstance(context, dict) else {}
    raw = "" if text is None else str(text)
    t = normalize_reply(raw)
    violations: list[str] = []
    reasons: list[str] = []
    limit = int(max_len if max_len is not None else ctx.get("max_len") or 120)
    ground = _norm_grounding(grounding if grounding is not None else ctx.get("grounding"))
    latest = str(ctx.get("latest_message") or "")
    last = normalize_reply(last_sent if last_sent is not None else ctx.get("last_sent"))

    if not t:
        violations.append("empty")
        reasons.append("空回复")
    else:
        if _EMOJI_RE.search(t):
            violations.append("emoji")
            reasons.append("含表情符号（模板限制）")
        if len(t) > limit:
            violations.append("too_long")
            reasons.append(f"超过长度上限 {limit}")
        if len(t) > 8 and len(set(t.replace(" ", ""))) <= 2:
            violations.append("repetition")
            reasons.append("重复刷屏")
        if re.search(r"(.)\1{6,}", t) or t.count("？") + t.count("?") > 4:
            violations.append("repetition")
            reasons.append("重复标点/字符")
        if last and t == last:
            violations.append("duplicate")
            reasons.append("与上一条回复完全重复")
        if META_NARRATION_RE.match(t) or META_REPLY_RE.match(t) or ("客户" in t and "您" not in t and "亲" not in t):
            violations.append("meta_narration")
            reasons.append("第三人称执行报告/元叙述")
        if not any(ch in t for ch in ("亲", "您", "你", "哦", "～", "。", "？", "!", "！")):
            # 纯命令/工具名/内部报告风格
            if re.search(r"^[a-z_]+\s*[\(:]", t) or t.startswith("【"):
                violations.append("report_style")
                reasons.append("疑似内部报告风格")

        for code, pat in FORBIDDEN_PATTERNS + INTERNAL_LEAK_PATTERNS:
            if re.search(pat, t, re.IGNORECASE):
                violations.append(code)
                reasons.append(f"命中禁止模式:{code}")

        # 链接必须在本轮依据里出现（不允许编造/站外链接）
        grounded_urls = set(_URL_RE.findall(ground))
        for u in allow_urls or []:
            grounded_urls.add(u)
        for u in _URL_RE.findall(t):
            if u not in grounded_urls:
                violations.append("ungrounded_link")
                reasons.append("回复包含无依据/站外链接")
                break

        # 价格幻觉：回复里的金额必须在 grounding 中出现
        prices = extract_prices(t)
        if prices:
            bad = [p for p in prices if not _price_grounded(p, ground)]
            if bad:
                violations.append("price_hallucination")
                reasons.append(f"金额无依据: {','.join(bad[:3])}")
        # 即使没有单位，出现“原价/现价/特价 xx”也必须有依据
        for m in re.finditer(r"(?:原价|现价|特价|优惠价|到手价|券后价?)\s*[:：]?\s*(\d+(?:\.\d{1,2})?)", t):
            if not _price_grounded(m.group(1), ground):
                violations.append("price_hallucination")
                reasons.append("价格数字无依据")
                break

        ai_q = is_ai_question if is_ai_question is not None else bool(
            ctx.get("is_ai_question") or AI_QUESTION_RE.search(latest)
        )
        if check_ai_identity:
            if ai_q:
                if AI_DENIAL_RE.search(t):
                    violations.append("ai_identity")
                    reasons.append("被问是否 AI 时不能冒充真人")
                elif not any(k in t for k in AI_HONEST_MARKERS):
                    violations.append("ai_identity")
                    reasons.append("被问是否 AI 时必须如实说明是自动客服助手并转人工")
            elif AI_DENIAL_RE.search(t):
                violations.append("ai_identity")
                reasons.append("不得声称自己是真人")

    # 去重违规码
    violations = list(dict.fromkeys(violations))
    hard = {
        "empty", "price_hallucination", "secret_leak", "refund_promise",
        "compensation_promise", "price_absolute", "effect_promise", "ai_identity",
    }
    ok = not violations
    action = "send"
    if not ok:
        action = "handoff" if any(v in hard for v in violations) else "retry"
    return {
        "ok": ok,
        "action": action,
        "violations": violations,
        "reasons": reasons,
        "length": len(t),
        "max_len": limit,
        "text": t,
        "prices": extract_prices(t),
    }


def pick_safe_reply(violations: list[str], *, is_ai_question: bool = False) -> str:
    """校验失败且重试仍失败时的确定性安全回复（不承诺、不编造）。"""
    if "ai_identity" in violations and is_ai_question:
        from .baseline_rules import HONEST_AI_REPLY

        return HONEST_AI_REPLY
    return SAFE_HANDOFF_TEXT


__all__ = [
    "AI_QUESTION_RE",
    "FORBIDDEN_PATTERNS",
    "SAFE_CLARIFY_TEXT",
    "SAFE_HANDOFF_TEXT",
    "extract_prices",
    "normalize_reply",
    "pick_safe_reply",
    "validate_output",
]
