"""快通道（确定性、无需 LLM）：
    - 营业时间 / 夜间模式（可配置时区、工作时段、非工作时段文案/仅转人工；默认关闭）
    - 已审核语料条目的 FAQ 精确/高置信关键词匹配（只返回人工已审核答案，不发散）
    - 额外管理员配置 FAQ（workflow.fastlane_faq_json，可选）
    - 危险/边界词不走快通道：内部用 knowledge.policy 对用户文本+候选答案复核，命中
      requires_handoff 返回 blocked_by_policy=True，由 pipeline 交给 arbiter/转人工。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_OFF_HOURS_REPLY = "亲，现在是非工作时间，人工客服会在工作时间尽快回复您～"
_NORM_RE = re.compile(r"[\s，,。.！!？?；;：:、~～\"'“”‘’（）()【】\[\]<>《》-]+")


def _norm(text: str) -> str:
    return _NORM_RE.sub("", str(text or "")).lower()


def _getter(settings_get: Callable[[str, Any], Any] | None) -> Callable[[str, str], str]:
    if settings_get is not None:
        def _g(key: str, default: str = "") -> str:
            try:
                v = settings_get(key, default)
            except TypeError:
                try:
                    v = settings_get(key)
                except Exception:
                    v = default
            return default if v is None else str(v)
        return _g
    from core import settings as settings_mod

    def _g2(key: str, default: str = "") -> str:
        try:
            return settings_mod.get(key, default) or ""
        except Exception:
            return default
    return _g2


def _get_bool(g: Callable[[str, str], str], key: str, default: bool) -> bool:
    raw = g(key, "true" if default else "false")
    if raw == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _get_float(g: Callable[[str, str], str], key: str, default: float) -> float:
    try:
        return float(g(key, str(default)))
    except Exception:
        return default


def _parse_hhmm(raw: str, default: time) -> time:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(raw or ""))
    if not m:
        return default
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return default
    return time(h, mi)


def _in_window(cur: time, start: time, end: time) -> bool:
    if start == end:
        return True
    if start < end:
        return start <= cur < end
    # 跨夜窗口，例如 22:00-08:00
    return cur >= start or cur < end


def _now_local(now: datetime | None, tz_name: str) -> datetime:
    tz = None
    if tz_name:
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, Exception):
            # Windows 无 tzdata 时对常用时区退化为固定偏移（不影响业务时段判断）
            fixed = {
                "Asia/Shanghai": 8, "Asia/Chongqing": 8, "PRC": 8, "Asia/Hong_Kong": 8,
                "Asia/Tokyo": 9, "UTC": 0, "Etc/UTC": 0,
            }.get(tz_name)
            if fixed is not None:
                tz = timezone(timedelta(hours=fixed))
    if now is not None:
        if now.tzinfo is not None and tz is not None:
            try:
                return now.astimezone(tz)
            except Exception:
                return now
        return now
    if tz is not None:
        try:
            return datetime.now(tz)
        except Exception:
            pass
    return datetime.now()


def check_business_hours(
    *,
    now: datetime | None = None,
    settings_get: Callable[[str, Any], Any] | None = None,
) -> dict[str, Any]:
    """营业时间/夜间模式检查。默认均关闭 → available=True, mode='business'。"""
    g = _getter(settings_get)
    busy_enabled = _get_bool(g, "workflow.business_hours_enabled", False)
    night_enabled = _get_bool(g, "workflow.night_mode_enabled", False)
    tz_name = g("workflow.business_tz", "Asia/Shanghai").strip()
    cur_dt = _now_local(now, tz_name)
    cur = cur_dt.time()
    mode = "business"
    available = True
    reason = "营业时间/夜间模式未启用"
    if busy_enabled:
        start = _parse_hhmm(g("workflow.business_hours_start", "09:00"), time(9, 0))
        end = _parse_hhmm(g("workflow.business_hours_end", "22:00"), time(22, 0))
        if not _in_window(cur, start, end):
            available = False
            mode = "business_hours"
            reason = f"当前 {cur.strftime('%H:%M')} 不在工作时段 {start.strftime('%H:%M')}-{end.strftime('%H:%M')}"
    if available and night_enabled:
        nstart = _parse_hhmm(g("workflow.night_start", "22:00"), time(22, 0))
        nend = _parse_hhmm(g("workflow.night_end", "08:00"), time(8, 0))
        if _in_window(cur, nstart, nend):
            available = False
            mode = "night_mode"
            reason = f"当前 {cur.strftime('%H:%M')} 处于夜间模式 {nstart.strftime('%H:%M')}-{nend.strftime('%H:%M')}"
    action = (g("workflow.off_hours_action", "reply") or "reply").strip().lower()
    if action not in ("reply", "handoff"):
        action = "reply"
    reply = g("workflow.off_hours_reply", DEFAULT_OFF_HOURS_REPLY) or DEFAULT_OFF_HOURS_REPLY
    return {
        "available": bool(available),
        "mode": mode,
        "action": "allow" if available else action,
        "reply": reply if not available else "",
        "reason": reason,
        "local_time": cur_dt.strftime("%H:%M"),
        "tz": tz_name,
        "business_hours_enabled": busy_enabled,
        "night_mode_enabled": night_enabled,
    }


def _load_rules(
    store: Any,
    *,
    category_key: str = "",
    product_key: str = "",
    settings_get: Callable[[str, Any], Any] | None = None,
    origin: str | None = None,
    loaded_only: bool = False,
) -> list[dict[str, Any]]:
    """从已审核（approved）语料构建快通道规则；按三层隔离只取当前类别/商品 + 全店通用。"""
    out: list[dict[str, Any]] = []
    if store is not None:
        try:
            rows = store.list_corpus_entries(
                status="approved", loaded_only=loaded_only, origin=origin,
            )
        except Exception:
            rows = []
        ck = str(category_key or "").strip()
        pk = str(product_key or "").strip()
        for r in rows:
            ec = str(r.get("category_key") or "").strip()
            ep = str(r.get("product_key") or "").strip()
            if ep and ep != pk:
                continue
            if not ep and ec and ec != ck:
                continue
            scope = "product" if ep else ("category" if ec else "global")
            pb = r.get("answer_playbook") or {}
            answer = str(r.get("answer") or pb.get("answer") or "").strip()
            variants = [str(v) for v in (r.get("question_variants") or []) if str(v).strip()]
            if not answer or not variants:
                continue
            flags = list(r.get("risk_flags") or [])
            if any("conflict" in str(f) for f in flags):
                continue
            out.append({
                "id": r.get("id"), "scope": scope, "category_key": ec, "product_key": ep,
                "intent_key": r.get("intent_key") or "", "variants": variants,
                "keywords": [str(k) for k in (r.get("keywords") or []) if str(k).strip()],
                "negative_keywords": [str(k) for k in (r.get("negative_keywords") or []) if str(k).strip()],
                "answer": answer, "risk_flags": flags,
            })
    # 管理员配置 FAQ（可选 JSON；同样受 policy/输出校验）
    g = _getter(settings_get)
    raw = g("workflow.fastlane_faq_json", "").strip()
    if raw:
        try:
            extra = json.loads(raw)
        except Exception:
            extra = []
        if isinstance(extra, dict):
            extra = extra.get("rules") or extra.get("items") or []
        if isinstance(extra, list):
            for i, it in enumerate(extra):
                if not isinstance(it, dict):
                    continue
                vs = it.get("question_variants") or ([it.get("question")] if it.get("question") else [])
                ans = str(it.get("answer") or "").strip()
                if not ans or not vs:
                    continue
                out.append({
                    "id": f"cfg:{i}", "scope": str(it.get("scope") or "global"),
                    "category_key": str(it.get("category_key") or ""),
                    "product_key": str(it.get("product_key") or ""),
                    "intent_key": str(it.get("intent_key") or "faq"),
                    "variants": [str(v) for v in vs if str(v).strip()],
                    "keywords": [str(k) for k in (it.get("keywords") or []) if str(k).strip()],
                    "negative_keywords": [str(k) for k in (it.get("negative_keywords") or []) if str(k).strip()],
                    "answer": ans, "risk_flags": [],
                })
    return out


def _score_rule(rule: dict[str, Any], text: str) -> tuple[float, str]:
    nt = _norm(text)
    if not nt:
        return 0.0, ""
    variants = [_norm(v) for v in rule.get("variants") or [] if _norm(v)]
    for v in variants:
        if nt == v:
            return 1.0, "exact_faq"
    for v in variants:
        if len(v) >= 4 and (v in nt or nt in v) and abs(len(nt) - len(v)) <= 6:
            return 0.9, "substring_faq"
    nks = [_norm(k) for k in rule.get("negative_keywords") or [] if _norm(k)]
    if any(k in nt for k in nks):
        return 0.0, "negative_keyword"
    kws = [_norm(k) for k in rule.get("keywords") or [] if _norm(k)]
    matched = [k for k in kws if k in nt]
    if matched:
        # 高置信：至少 2 个关键词（或 1 个较长专有词），按命中数提分，上限 0.95
        if len(matched) >= 2 or (len(matched) == 1 and len(matched[0]) >= 4):
            score = min(0.95, 0.6 + 0.1 * len(matched) + (0.05 if len(matched[0]) >= 4 else 0.0))
            return score, "keyword"
    # 词面相似度粗匹配（仅当规则已有多个词命中片段）
    toks = [t for t in re.findall(r"[\u4e00-\u9fa5]{2,4}|[A-Za-z0-9]{2,}", str(text or ""))]
    if toks:
        hit = sum(1 for t in toks if any(_norm(t) in v for v in variants))
        if hit >= 2 and hit / max(len(toks), 1) >= 0.6:
            return 0.86, "token_overlap"
    return 0.0, ""


def match_fastlane(
    text: str,
    *,
    store: Any = None,
    category_key: str = "",
    product_key: str = "",
    order: dict[str, Any] | None = None,
    redeemed: bool | None = None,
    fulfillment: str | None = None,
    now: datetime | None = None,
    settings_get: Callable[[str, Any], Any] | None = None,
    policy: dict[str, Any] | None = None,
    include_availability: bool = True,
    extra_grounding: Any = None,
    origin: str | None = None,
    loaded_only: bool = False,
) -> dict[str, Any]:
    """快通道匹配。返回 {matched, action: reply|handoff|none, text, entry_id, score, reason,...}。"""
    g = _getter(settings_get)
    enabled = _get_bool(g, "workflow.fastlane_enabled", True)
    min_score = _get_float(g, "workflow.fastlane_min_score", 0.85)
    base: dict[str, Any] = {
        "matched": False, "action": "none", "text": "", "entry_id": None,
        "scope": "", "intent_key": "", "score": 0.0, "match_type": "",
        "reason": "", "off_hours": False, "blocked_by_policy": False,
        "availability": None, "used_llm": False, "enabled": enabled,
    }
    if not enabled:
        base["reason"] = "fastlane_disabled"
        return base

    avail = check_business_hours(now=now, settings_get=settings_get)
    base["availability"] = avail
    if include_availability and not avail["available"]:
        base.update({
            "matched": True, "off_hours": True, "action": "handoff" if avail["action"] == "handoff" else "reply",
            "text": avail["reply"], "score": 1.0, "match_type": avail["mode"],
            "reason": avail["reason"], "entry_id": f"off_hours:{avail['mode']}",
        })
        return base

    t = str(text or "").strip()
    if not t:
        base["reason"] = "empty_text"
        return base

    # 边界优先：传入 policy 或内部复核用户文本（任何非 allow 都不走快通道）
    from . import policy as policy_mod

    pol = policy if isinstance(policy, dict) else None
    if pol is None or not pol:
        try:
            pol = policy_mod.evaluate(
                t, order=order, redeemed=redeemed,
                fulfillment=fulfillment, category_key=category_key,
                product_key=product_key, store=store,
            )
        except Exception:
            pol = None
    if isinstance(pol, dict) and (pol.get("requires_handoff") or str(pol.get("category") or "allow") != "allow"):
        base["blocked_by_policy"] = True
        base["reason"] = f"boundary_first:{pol.get('category')}"
        base["policy"] = pol
        return base

    rules = _load_rules(
        store, category_key=category_key, product_key=product_key, settings_get=settings_get,
        origin=origin, loaded_only=loaded_only,
    )
    # 按 scope tier 优先：product > category > global（同分时更具体优先）
    tier = {"product": 2, "category": 1, "global": 0}
    best: dict[str, Any] | None = None
    best_key = (-1.0, -1)
    for rule in rules:
        score, mtype = _score_rule(rule, t)
        if score <= 0:
            continue
        key = (score, tier.get(rule.get("scope", "global"), 0))
        if key > best_key:
            best, best_key = rule, key
    if best is None or best_key[0] < min_score:
        base["reason"] = "no_high_confidence_match"
        base["best_score"] = round(best_key[0], 2) if best else 0.0
        return base

    answer = str(best.get("answer") or "").strip()
    # 答案自身也过通用底线（防止已审核语料夹带承诺/违规）
    try:
        ans_pol = policy_mod.evaluate(
            answer, order=order, redeemed=redeemed, fulfillment=fulfillment,
            category_key=category_key, product_key=product_key, store=store,
        )
        if ans_pol.get("requires_handoff") or str(ans_pol.get("category") or "allow") != "allow":
            base["blocked_by_policy"] = True
            base["reason"] = f"answer_boundary:{ans_pol.get('category')}"
            base["policy"] = ans_pol
            return base
    except Exception:
        pass

    grounding = "\n".join(str(x or "") for x in (
        answer, *[str(v) for v in best.get("variants") or []],
        *[str(k) for k in best.get("keywords") or []],
        extra_grounding if isinstance(extra_grounding, str) else "",
    ))
    base.update({
        "matched": True, "action": "reply", "text": answer,
        "entry_id": best.get("id"), "scope": best.get("scope", "global"),
        "category_key": best.get("category_key", ""), "product_key": best.get("product_key", ""),
        "intent_key": best.get("intent_key", ""), "score": round(best_key[0], 3),
        "match_type": _score_rule(best, t)[1], "reason": f"approved_{best.get('scope', 'global')}_faq",
        "grounding": grounding, "policy": pol,
    })
    return base


__all__ = [
    "DEFAULT_OFF_HOURS_REPLY",
    "check_business_hours",
    "match_fastlane",
]
