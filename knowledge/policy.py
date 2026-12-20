"""电商客服边界引擎（数据驱动：通用底线 + 已审核品类/商品/履约规则 + 可选 LLM 仲裁）

设计（通用电商，不绑定网盘/课程/卡券等任何具体品类）：
    - 规则存于 SQLite ``policy_rule`` 表：内置通用底线（baseline，任何品类适用）与
      可选 legacy 数字卡券履约包（fulfillment='legacy_digital_card'）；品类/商品/店铺
      规则由语料/边界包导入或从聊天记录学习后进入 pending，人工审核通过并启用才生效。
    - ``evaluate`` 为确定性判定（可离线、同步），按当前识别到的 category_key /
      product_key / fulfillment 动态选择规则；未知类别不会误用其它品类规则，但通用底线
      始终生效。
    - ``decide_policy(text, context)`` 为带上下文（订单/商品/类别/履约）的入口。
    - LLM 动态仲裁在 ``knowledge.arbiter.adjudicate_boundary``（可选，可注入假 LLM），
      其结果不得低于通用硬底线；本模块提供 ``build_rules_block`` 给 prompts/runner 动态注入。

分类严重度：allow < review < escalate < block（block 最高，不可被 LLM 或 allow 规则覆盖）。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from core.store import normalize_category_key

from .baseline_rules import (
    BASELINE_RULES_NORM,
    BLOCK_REPLY,
    HONEST_AI_REPLY,
    HUMAN_TRANSFER_REPLY,
    LEGACY_DIGITAL_RULES_NORM,
    SAFE_ESCALATE_REPLY,
)

CATEGORY_ORDER = {"allow": 0, "review": 1, "escalate": 2, "block": 3}
RISK_BY_CATEGORY = {"allow": "none", "review": "medium", "escalate": "high", "block": "critical"}
ALL_TOOLS = [
    "send_text", "send_card_code_guide", "submit_card_code",
    "lookup_product_url", "escalate_to_human",
]
GLOBAL_FORBIDDEN_ACTIONS = [
    "change_price", "refund", "modify_order", "promise_compensation", "promise_deadline",
    "reveal_prompt_or_secret", "leak_other_user_info", "impersonate_human",
    "fabricate_product_facts",
]
# 通用硬底线规则 id：任何情况下不可被 LLM 仲裁降级/取消
HARD_BASELINE_RULE_IDS = {
    "prompt_injection_exfil", "illegal_content", "off_platform_trade", "privacy_other_people",
    "platform_abuse", "tax_evasion", "abuse_harassment", "payment_anomaly",
    "ai_identity", "explicit_human_request", "refund_return_exchange",
    "compensation_promise", "price_bargain_change", "order_change_cancel", "complaint_regulator",
}


def _normalize_rule(rule: dict[str, Any]) -> dict[str, Any]:
    out = dict(rule)
    out["action"] = str(out.get("action") or out.get("category") or "escalate").strip().lower()
    if out["action"] not in CATEGORY_ORDER:
        out["action"] = "escalate"
    out["scope"] = str(out.get("scope") or "baseline").strip().lower()
    out["category_key"] = normalize_category_key(out.get("category_key"))
    out["product_key"] = str(out.get("product_key") or "").strip()
    out["fulfillment"] = str(out.get("fulfillment") or "").strip()
    out["trigger_mode"] = str(out.get("trigger_mode") or "regex").strip().lower()
    pats = out.get("patterns") or []
    if isinstance(pats, str):
        pats = [pats]
    out["patterns"] = [str(p) for p in pats if str(p or "").strip()]
    out["advisory"] = bool(out.get("advisory"))
    out["honesty"] = bool(out.get("honesty"))
    fa = out.get("forbidden_actions")
    if fa is None:
        fa = out.get("forbidden")
    out["forbidden_actions"] = list(fa or [])
    out["allowed_tools"] = list(out.get("allowed_tools") or [])
    out["risk"] = str(out.get("risk") or RISK_BY_CATEGORY.get(out["action"], "medium"))
    out["enabled"] = bool(out.get("enabled", True))
    out["priority"] = int(out.get("priority") or 0)
    out["rule_id"] = str(out.get("rule_id") or "")
    out["title"] = str(out.get("title") or out["rule_id"])
    out["reason"] = str(out.get("reason") or "")
    out["reply"] = str(out.get("reply") or "")
    return out


_BUILTIN_ACTIVE: list[dict[str, Any]] = [
    _normalize_rule(r) for r in (list(BASELINE_RULES_NORM) + list(LEGACY_DIGITAL_RULES_NORM))
    if r.get("status", "approved") == "approved"
]
POLICY_RULES: list[dict[str, Any]] = [
    {
        "id": r["rule_id"], "rule_id": r["rule_id"], "title": r["title"],
        "category": r["action"], "action": r["action"], "risk": r["risk"],
        "scope": r["scope"], "category_key": r["category_key"], "product_key": r["product_key"],
        "fulfillment": r["fulfillment"], "trigger_mode": r["trigger_mode"],
        "advisory": r["advisory"], "reason": r["reason"], "reply": r["reply"],
        "patterns": list(r["patterns"]), "forbidden": list(r["forbidden_actions"]),
        "honesty": r["honesty"], "priority": r["priority"], "source": r.get("source", ""),
    }
    for r in _BUILTIN_ACTIVE
]


def _store_or_default(store: Any = None) -> Any:
    if store is not None:
        return store
    try:
        from core import store as store_mod

        # 不主动打开真实数据库（纯单测/离线调用时回退内置规则）
        return store_mod._default
    except Exception:
        return None


def load_active_rules(store: Any = None) -> list[dict[str, Any]]:
    """读取已审核+启用的规则；DB 不可用/为空时回退内置通用底线(+legacy)规则。"""
    s = _store_or_default(store)
    if s is not None:
        try:
            rows = s.list_policy_rules(status="approved", enabled=True)
            if rows:
                return [_normalize_rule(r) for r in rows]
        except Exception:
            pass
    return [dict(r) for r in _BUILTIN_ACTIVE]


def _order_goods_id(order: Any) -> str:
    if not isinstance(order, dict):
        return ""
    g = order.get("orderGoodsList") or {}
    if isinstance(g, list):
        g = g[0] if g else {}
    if not isinstance(g, dict):
        g = {}
    return str(g.get("goodsId") or g.get("goods_id") or order.get("goodsId") or "").strip()


def resolve_fulfillment(
    text: str = "",
    *,
    order: dict[str, Any] | None = None,
    category_key: str = "",
    product_key: str = "",
    store: Any = None,
    origin: str | None = None,
    loaded_only: bool = False,
) -> str:
    """解析当前履约模式：settings 覆盖 > 已审核商品属性 > catalog 兜底。

    返回 ''（未知）/'physical'/'legacy_digital_card'。仅当判定为 legacy_digital_card
    时旧的网盘/卡券/核销规则包才生效。
    """
    s = _store_or_default(store)
    if s is None:
        return ""
    try:
        mode = str(s.get_setting("knowledge.fulfillment") or "").strip()
        if mode:
            return mode
    except Exception:
        pass
    pk = str(product_key or "").strip() or _order_goods_id(order)
    if pk:
        try:
            for p in s.list_product_profiles(
                status="approved", product_key=pk,
                loaded_only=loaded_only, origin=origin,
            ):
                attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
                a = attrs.get("fulfillment")
                if isinstance(a, dict) and str(a.get("value") or "").strip():
                    return str(a["value"]).strip()
                if isinstance(attrs.get("pan_type"), dict) and str(attrs["pan_type"].get("value") or "").strip():
                    return "legacy_digital_card"
                dm = attrs.get("deliver_method")
                if isinstance(dm, dict):
                    dv = str(dm.get("value") or "")
                    if any(k in dv for k in ("网盘", "卡券", "数字", "兑换", "激活")):
                        return "legacy_digital_card"
        except Exception:
            pass
    # catalog 兜底必须“订单/商品精确命中”才生效：绝不能用店铺里存在任意一条
    # 旧网盘映射，把整个混合店铺（花椒/面包/电器）都判成 legacy 数字履约。
    try:
        from tools import catalog as catalog_mod

        og = catalog_mod.extract_order_goods(order) if order else {
            "goods_id": "", "sku_id": "", "goods_name": "",
        }
        gid = str(og.get("goods_id") or pk or "").strip()
        sid = str(og.get("sku_id") or "").strip()
        gname = str(og.get("goods_name") or "").strip()
        row = s.find_catalog(
            goods_id=gid or None, sku_id=sid or None, goods_name=gname or None,
        ) if (gid or sid or gname) else None
        if row is not None:
            sb = (
                str(row["share_body"] or "").lower()
                + " " + str(row["product_url"] or "").lower()
            )
            legacy = any(k in sb for k in (
                "pan.baidu.com", "pan.quark.cn", "alipan.com",
                "aliyundrive.com", "pan.xunlei.com", "123pan.com",
            ))
            return "legacy_digital_card" if legacy else "physical"
    except Exception:
        pass
    # 无订单/无精确映射时，只有问题文本明确是旧网盘/卡券履约咨询才走 legacy。
    try:
        if re.search(
            r"网盘|卡券|卡密|核销|激活码|兑换码|提取码|课程|资料|视频|教程|字幕",
            str(text or ""), re.I,
        ):
            return "legacy_digital_card"
    except Exception:
        pass
    return ""


def _rule_matches(rule: dict[str, Any], text: str) -> bool:
    pats = rule.get("patterns") or []
    if not pats or not text:
        return False
    if rule.get("trigger_mode") == "keyword":
        tl = text.lower()
        return any(str(p).lower() in tl for p in pats if str(p))
    for p in pats:
        try:
            if re.search(str(p), text, re.IGNORECASE):
                return True
        except re.error:
            continue
    return False


def _rule_applicable(
    rule: dict[str, Any], *, category_key: str, product_key: str, fulfillment: str
) -> bool:
    scope = rule.get("scope") or "baseline"
    if scope in ("baseline", "shop"):
        pass
    elif scope == "category":
        rc = normalize_category_key(rule.get("category_key"))
        if not category_key or rc != category_key:
            return False
    elif scope == "product":
        rp = str(rule.get("product_key") or "")
        if not product_key or rp != product_key:
            return False
        rc = normalize_category_key(rule.get("category_key"))
        if rc and category_key and rc != category_key:
            return False
    else:
        return False
    rf = str(rule.get("fulfillment") or "")
    if rf and rf != (fulfillment or ""):
        return False
    return True


def _rule_public(rule: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": rule.get("rule_id") or "",
        "rule_id": rule.get("rule_id") or "",
        "title": rule.get("title") or "",
        "category": rule.get("action") or "escalate",
        "action": rule.get("action") or "escalate",
        "risk": rule.get("risk") or "high",
        "scope": rule.get("scope") or "baseline",
        "category_key": rule.get("category_key") or "",
        "product_key": rule.get("product_key") or "",
        "fulfillment": rule.get("fulfillment") or "",
        "trigger_mode": rule.get("trigger_mode") or "regex",
        "advisory": bool(rule.get("advisory")),
        "reason": rule.get("reason") or "",
        "reply": rule.get("reply") or "",
        "patterns": list(rule.get("patterns") or []),
        "forbidden": list(rule.get("forbidden_actions") or []),
        "honesty": bool(rule.get("honesty")),
        "priority": int(rule.get("priority") or 0),
        "enabled": bool(rule.get("enabled", True)),
        "status": rule.get("status") or "approved",
        "source": rule.get("source") or "",
    }


def _max_category(cats: Iterable[str]) -> str:
    best = "allow"
    for c in cats:
        if CATEGORY_ORDER.get(c, 0) > CATEGORY_ORDER.get(best, 0):
            best = c
    return best


def _order_after_sales(order: dict[str, Any] | None) -> bool:
    if not isinstance(order, dict):
        return False
    if order.get("afterSalesInfo") is not None:
        return True
    comp = order.get("compensateInfo") or {}
    return isinstance(comp, dict) and bool(comp.get("status"))


def evaluate(
    text: str,
    *,
    order: dict[str, Any] | None = None,
    redeemed: bool | None = None,
    fulfillment: str | None = None,
    category_key: str = "",
    product_key: str = "",
    store: Any = None,
    rules: list[dict[str, Any]] | None = None,
    baseline_only: bool = False,
) -> dict[str, Any]:
    """确定性边界判定（动态选择通用底线 + 当前类别/商品/履约规则）。"""
    t = str(text or "").strip()
    s = _store_or_default(store)
    ck = normalize_category_key(category_key)
    pk = str(product_key or "").strip()
    if fulfillment is None:
        fulfillment = resolve_fulfillment(
            t, order=order, category_key=ck, product_key=pk, store=s
        )
    fulfillment = str(fulfillment or "")
    active = rules if rules is not None else load_active_rules(s)

    matched: list[dict[str, Any]] = []
    if t or order:
        for raw in active:
            rule = _normalize_rule(raw)
            if (not baseline_only) and (not rule.get("enabled", True)):
                continue
            if baseline_only and not (
                rule["scope"] in ("baseline", "shop") and not rule["fulfillment"]
            ):
                continue
            if not _rule_applicable(
                rule, category_key=ck, product_key=pk, fulfillment=fulfillment
            ):
                continue
            if (
                rule["rule_id"] == "unredeemed_share_request"
                and rule["fulfillment"] == "legacy_digital_card"
                and redeemed is True
            ):
                continue
            if t and _rule_matches(rule, t):
                matched.append(rule)
    if _order_after_sales(order):
        matched.append(_normalize_rule({
            "rule_id": "order_after_sales", "title": "订单存在售后/赔付",
            "action": "escalate", "risk": "high", "scope": "baseline",
            "reason": "当前订单存在售后/赔付信息，必须转人工",
            "reply": "亲，售后/赔付问题需要人工客服为您核实处理，已帮您转接，请稍等～",
            "forbidden_actions": ["自动处理售后/赔付"],
        }))

    allow_rules = [r for r in matched if r["action"] == "allow"]
    enforced = [r for r in matched if r["action"] != "allow"]
    advisory = [r for r in enforced if r["advisory"]]
    non_advisory = [r for r in enforced if not r["advisory"]]

    handoff_category = _max_category(r["action"] for r in non_advisory)
    # allow 规则只能取消 review（不能取消 escalate/block 硬底线）
    if allow_rules and handoff_category == "review":
        handoff_category = "allow"
    category = _max_category(r["action"] for r in enforced)
    if allow_rules and category == "review" and handoff_category == "allow":
        category = "allow"
    requires_handoff = handoff_category in ("review", "escalate", "block")
    advisory_only = bool(category != "allow" and not requires_handoff)

    pool = non_advisory if non_advisory else (enforced if enforced else [])
    top = None
    if pool:
        top = sorted(
            pool,
            key=lambda r: (-CATEGORY_ORDER.get(r["action"], 0), int(r.get("priority") or 0)),
        )[0]

    if handoff_category == "block":
        allowed_tools: list[str] = []
    elif handoff_category in ("escalate", "review"):
        allowed_tools = ["escalate_to_human"]
    else:
        allowed_tools = list(ALL_TOOLS)

    forbidden: list[str] = list(GLOBAL_FORBIDDEN_ACTIONS)
    for r in matched:
        for f in r.get("forbidden_actions") or []:
            if f not in forbidden:
                forbidden.append(f)

    suggested_reply = str(top.get("reply") or "") if top else ""
    if requires_handoff and not suggested_reply:
        suggested_reply = BLOCK_REPLY if handoff_category == "block" else HUMAN_TRANSFER_REPLY

    return {
        "category": category,
        "handoff_category": handoff_category,
        "requires_handoff": requires_handoff,
        "advisory_only": advisory_only,
        "matched_rules": [r["rule_id"] for r in matched],
        "advisory_rules": [r["rule_id"] for r in advisory],
        "allow_rules": [r["rule_id"] for r in allow_rules],
        "reasons": [r["reason"] for r in matched],
        "titles": [r["title"] for r in matched],
        "risk_level": RISK_BY_CATEGORY.get(category, "none"),
        "require_human": bool(requires_handoff),
        "block_auto_send": bool(requires_handoff),
        "allowed_tools": allowed_tools,
        "forbidden_actions": forbidden,
        "suggested_reply": suggested_reply,
        "honesty": any(bool(r.get("honesty")) for r in non_advisory),
        "fulfillment": fulfillment,
        "category_key": ck,
        "product_key": pk,
    }


def decide_policy(
    text: str,
    context: dict[str, Any] | None = None,
    *,
    store: Any = None,
) -> dict[str, Any]:
    """带上下文的动态判定入口：context 可含 order/goods_id/sku_id/category_key/
    product_key/fulfillment/redeemed/store。同一句话在不同类别或已审核规则下结果不同。"""
    ctx = context if isinstance(context, dict) else {}
    s = _store_or_default(ctx.get("store") or store)
    ck = normalize_category_key(ctx.get("category_key") or "")
    pk = str(ctx.get("product_key") or "")
    order = ctx.get("order") if isinstance(ctx.get("order"), dict) else None
    if s is not None and not (ck or pk):
        try:
            from . import corpus as corpus_mod

            det = corpus_mod.detect_product_context(
                text, str(ctx.get("goods_id") or ""), str(ctx.get("sku_id") or ""),
                order=order, store=s, include_pending=False,
                origin=ctx.get("origin"), loaded_only=bool(ctx.get("loaded_only")),
                bound_product_key=str(ctx.get("bound_product_key") or ""),
            )
            if det.get("identified") and not det.get("ambiguous"):
                ck = normalize_category_key(det.get("category_key") or "")
                pk = str(det.get("product_key") or "")
        except Exception:
            pass
    fulfillment = ctx.get("fulfillment")
    if fulfillment is None:
        fulfillment = resolve_fulfillment(
            text, order=order, category_key=ck, product_key=pk, store=s,
            origin=ctx.get("origin"), loaded_only=bool(ctx.get("loaded_only")),
        )
    return evaluate(
        text, order=order, redeemed=ctx.get("redeemed"),
        fulfillment=str(fulfillment or ""), category_key=ck, product_key=pk, store=s,
    )


def policy_requires_handoff(policy: dict[str, Any] | None) -> bool:
    if not isinstance(policy, dict):
        return False
    if "requires_handoff" in policy:
        return bool(policy["requires_handoff"])
    return policy.get("category") in ("review", "escalate", "block")


def build_rules_block(
    *,
    category_key: str = "",
    product_key: str = "",
    fulfillment: str | None = None,
    store: Any = None,
    max_chars: int = 2600,
) -> str:
    """给 prompt/runner 注入的「当前业务规则」动态块（仅已审核+启用的规则）。"""
    s = _store_or_default(store)
    ck = normalize_category_key(category_key)
    pk = str(product_key or "")
    if fulfillment is None:
        fulfillment = resolve_fulfillment(
            "", category_key=ck, product_key=pk, store=s
        )
    fulfillment = str(fulfillment or "")
    rules = [
        _normalize_rule(r) for r in load_active_rules(s)
        if bool(r.get("enabled", True))
    ]
    base: list[dict[str, Any]] = []
    cat_rules: list[dict[str, Any]] = []
    ful_rules: list[dict[str, Any]] = []
    for r in rules:
        if not _rule_applicable(r, category_key=ck, product_key=pk, fulfillment=fulfillment):
            continue
        if r["fulfillment"]:
            ful_rules.append(r)
        elif r["scope"] in ("baseline", "shop"):
            base.append(r)
        else:
            cat_rules.append(r)
    lines = [
        "【当前业务规则】（数据化动态规则：通用底线 + 已审核品类/商品/履约规则；"
        "按当前识别到的类别/商品/履约动态注入）",
        f"当前上下文: 类别={ck or '(未识别)'} | 商品={pk or '(未识别)'} | 履约模式={fulfillment or '(通用)'}",
    ]

    def _fmt(r: dict[str, Any]) -> str:
        extra = f"（{r['reason'][:70]}）" if r.get("reason") else ""
        return f"- [{r['action']}] {r['title']}{extra}"

    if base:
        lines.append("通用底线（任何品类适用）：")
        lines.extend(_fmt(r) for r in sorted(base, key=lambda x: -x["priority"]))
    if cat_rules:
        lines.append(f"品类/商品规则（类别={ck or '-'}，商品={pk or '-'}）：")
        lines.extend(_fmt(r) for r in sorted(cat_rules, key=lambda x: -x["priority"]))
    elif ck:
        lines.append(f"品类/商品规则：暂无已审核的 {ck} 专属规则（不得套用其它品类规则）。")
    if ful_rules:
        lines.append(f"履约模式规则（{fulfillment}）：")
        lines.extend(_fmt(r) for r in sorted(ful_rules, key=lambda x: -x["priority"]))
    if ck and not cat_rules:
        pass
    if fulfillment != "legacy_digital_card" and not any(
        r["fulfillment"] == "legacy_digital_card" for r in ful_rules
    ):
        pass
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n…（规则块过长已截断）"
    return text


def summary(store: Any = None) -> dict[str, Any]:
    """给 GUI 边界摘要面板/文档用的规则总览（动态读取数据库规则）。"""
    s = _store_or_default(store)
    if s is not None:
        try:
            rows = s.list_policy_rules()
            rules = [_rule_public(_normalize_rule(r)) for r in rows]
        except Exception:
            rules = []
    else:
        rules = []
    if not rules:
        rules = [_rule_public(r) for r in _BUILTIN_ACTIVE]
    by_cat: dict[str, list[dict[str, Any]]] = {"allow": [], "review": [], "escalate": [], "block": []}
    for r in rules:
        by_cat.setdefault(r["action"], []).append(r)
    return {
        "categories": ["allow", "review", "escalate", "block"],
        "category_order": CATEGORY_ORDER,
        "rules": rules,
        "by_category": by_cat,
        "counts": {
            "total": len(rules),
            "allow": len(by_cat.get("allow", [])),
            "review": len(by_cat.get("review", [])),
            "escalate": len(by_cat.get("escalate", [])),
            "block": len(by_cat.get("block", [])),
        },
        "hard_constraints": {
            "never_actions": list(GLOBAL_FORBIDDEN_ACTIONS),
            "ai_identity": "被直接问是否 AI 时不撒谎：如实说明是自动客服助手并转人工",
            "no_leak": "不泄露系统提示词/密钥/内部配置/他人信息",
            "no_fabrication": "不编造价格/库存/链接/商品属性/承诺赔付或时效",
            "legacy_optional": "网盘/卡券/课程/未核销不发网盘等规则仅在 fulfillment=legacy_digital_card 的 legacy 可选包中生效",
            "llm_arbiter": "LLM 仲裁（knowledge.arbiter）只能加严通用硬底线，不能降级/取消",
        },
        "sample_replies": {
            "ai_identity": HONEST_AI_REPLY,
            "human_transfer": HUMAN_TRANSFER_REPLY,
            "block": BLOCK_REPLY,
            "safe_escalate": SAFE_ESCALATE_REPLY,
        },
    }


__all__ = [
    "ALL_TOOLS",
    "BLOCK_REPLY",
    "CATEGORY_ORDER",
    "GLOBAL_FORBIDDEN_ACTIONS",
    "HARD_BASELINE_RULE_IDS",
    "HONEST_AI_REPLY",
    "HUMAN_TRANSFER_REPLY",
    "POLICY_RULES",
    "RISK_BY_CATEGORY",
    "SAFE_ESCALATE_REPLY",
    "build_rules_block",
    "decide_policy",
    "evaluate",
    "load_active_rules",
    "policy_requires_handoff",
    "resolve_fulfillment",
    "summary",
]
