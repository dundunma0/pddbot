"""语料库：嵌套语料包导入导出、商品/意图识别、按层级检索与注入块拼装

设计要点：
    - 语料库不是硬编码问答：全部存 SQLite（corpus_pack/corpus_intent/corpus_entry
      + product_category/product_profile），可通过 JSON/JSONL/CSV 语料包导入导出。
    - 三层作用域：global（全店通用，category_key='' 且 product_key=''） <
      category（category_key 非空） < product（product_key 非空，商品覆盖）。
      运行时只召回 global + 当前类别 + 当前商品覆盖项；未知/歧义类别只召回 global。
    - 只有 status='approved' 的条目才可被检索/注入；pending/rejected 绝不注入。
    - 条目为结构化语料：question_variants 多问法 + answer_playbook 答复剧本
      （answer/steps/conditions/negative_conditions/slots/allowed_tools/
      escalate_conditions/fallback_text/followup_strategy）+ keywords/negative_keywords。
    - 商品知识：product_category 类别树 + product_profile 属性库（attributes 每项含
      value/status/evidence/source_refs/confidence，未知留空不编造）。
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable

from core import store as store_mod
from core.store import (
    normalize_category_key,
    normalize_data_origin,
    normalize_loaded,
    normalize_review_status,
    _to_key_list,
    _to_json_dict,
)

from . import policy as policy_mod
from .sanitize import (
    HARD_PII_FLAGS,
    ImportParseError,
    clean_text,
    mask_pii,
    scan_risk_flags,
)

CORPUS_SCHEMA_VERSION = "2.0"
PACK_SECTIONS = ("categories", "products", "intents", "entries")
_SECTION_SINGULAR = {
    "categories": "category",
    "products": "product",
    "intents": "intent",
    "entries": "entry",
}


def _get_store(store: Any = None) -> Any:
    return store if store is not None else store_mod.get()


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


# =====================================================================
# 商品类别 / 商品上下文识别（确定性）
# =====================================================================
def _order_goods(order: Any) -> dict[str, str]:
    if not isinstance(order, dict):
        return {"goods_id": "", "sku_id": "", "goods_name": ""}
    g = order.get("orderGoodsList") or {}
    if isinstance(g, list):
        g = g[0] if g else {}
    if not isinstance(g, dict):
        g = {}

    def s(v: Any) -> str:
        return "" if v is None else str(v).strip()

    return {
        "goods_id": s(g.get("goodsId") or g.get("goods_id") or order.get("goodsId")),
        "sku_id": s(g.get("skuId") or g.get("sku_id") or order.get("skuId")),
        "goods_name": s(g.get("goodsName") or g.get("goods_name") or order.get("goodsName")),
    }


def _bigram_overlap(a: str, b: str) -> float:
    """a 的字符二元组在 b 中出现的比例（0~1）。"""
    a = re.sub(r"\s+", "", str(a or "").lower())
    b = re.sub(r"\s+", "", str(b or "").lower())
    if not a or not b or len(a) < 2 or len(b) < 2:
        return 0.0
    if a in b:
        return 1.0
    bg = {a[i:i + 2] for i in range(len(a) - 1)}
    if not bg:
        return 0.0
    hit = sum(1 for x in bg if x in b)
    return hit / len(bg)


def _profile_terms(profile: dict[str, Any], category: dict[str, Any] | None = None) -> dict[str, list[str]]:
    return {
        "titles": [t for t in [str(profile.get("title") or "").strip()] if t],
        "aliases": [str(a) for a in _to_key_list(profile.get("aliases"))],
        "keywords": [str(a) for a in _to_key_list(profile.get("keywords"))],
        "category_terms": (
            [str(category.get("name") or "")] + _to_key_list(category.get("aliases"))
            + _to_key_list(category.get("keywords")) if category else []
        ),
    }


def _score_profile_text(text_l: str, profile: dict[str, Any], category: dict[str, Any] | None) -> tuple[float, list[str]]:
    terms = _profile_terms(profile, category)
    # 同一 term 只计一次，取最高权重（避免 alias/keyword/category 同名重复叠加）
    matched: dict[str, tuple[float, str]] = {}

    def _add(term: str, weight: float, tag: str, label: str | None = None) -> None:
        t = str(term or "").strip().lower()
        if len(t) < 2 or t not in text_l:
            return
        prev = matched.get(t)
        if prev is None or weight > prev[0]:
            matched[t] = (weight, tag if tag == "title" else f"{tag}:{label or term}")

    for title in terms["titles"]:
        _add(title, 6.0, "title")
    for a in terms["aliases"]:
        _add(a, 4.0, "alias")
    for kw in terms["keywords"]:
        _add(kw, 3.0, "keyword")
    pk = str(profile.get("product_key") or "").strip()
    _add(pk, 6.0, "product_key")
    if category:
        for c in terms["category_terms"]:
            _add(c, 2.0, "category")
    score = sum(w for w, _ in matched.values())
    basis = list(dict.fromkeys(b for _, b in matched.values() if b))
    return score, basis


def _aggregate_candidates(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一 (category_key, product_key) 的多个 profile 合并取最高分。"""
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for c in raw:
        key = (c["category_key"], c["product_key"])
        prev = best.get(key)
        if prev is None or c["score"] > prev["score"]:
            best[key] = c
        elif c["score"] == prev["score"]:
            prev["basis"] = list(dict.fromkeys(prev["basis"] + c["basis"]))
    return sorted(
        best.values(),
        key=lambda c: (-c["score"], c["category_key"], c["product_key"]),
    )


def detect_product_context(
    text: str,
    goods_id: str = "",
    sku_id: str = "",
    *,
    order: dict[str, Any] | None = None,
    store: Any = None,
    include_pending: bool = False,
    origin: str | None = None,
    loaded_only: bool = False,
    bound_product_key: str = "",
) -> dict[str, Any]:
    """基于已审核商品类别/商品档案 + 订单 + 客户文本做确定性商品上下文识别。

    优先级：显式绑定商品 / 订单 goods_id / sku_id > 订单商品名 > 客户文本。
    订单/通话已绑定商品时，客户文本提到其它商品不会被用来换品回答，而是标记
    ``cross_product=True`` 并拒绝召回任何商品/全店专属语料（需澄清或转人工）。
    文本同时明显命中多个商品（歧义）时，返回 ambiguous=True 且不给出 category/product，
    以避免把 A 商品语料套给 B 商品。``include_pending`` 仅供草稿生成聚类使用，
    运行时检索必须为 False（只用 approved）。
    """
    s = _get_store(store)
    profiles: list[dict[str, Any]] = []
    categories: list[dict[str, Any]] = []
    for st in (("approved", "pending") if include_pending else ("approved",)):
        profiles.extend(
            s.list_product_profiles(
                status=st, loaded_only=loaded_only, origin=origin,
            )
        )
        categories.extend(s.list_product_categories(status=st))
    cat_by_key = {str(c.get("category_key") or ""): c for c in categories}

    text_l = _norm(text)
    og = _order_goods(order)
    gid = str(goods_id or og["goods_id"] or "").strip()
    sid = str(sku_id or og["sku_id"] or "").strip()
    gname = og["goods_name"]

    raw_cands: list[dict[str, Any]] = []
    for p in profiles:
        ck = normalize_category_key(p.get("category_key"))
        pk = str(p.get("product_key") or "").strip()
        # 商品级候选只看商品自身标题/别名/关键词/商品键；共享的类别词只用于步骤 4 的
        # 类别级兜底，避免同类别多个商品因为“都含花椒”被误判为歧义候选。
        score, basis = _score_profile_text(text_l, p, None)
        if score <= 0:
            continue
        raw_cands.append({
            "category_key": ck,
            "product_key": pk,
            "title": str(p.get("title") or ""),
            "score": round(score, 2),
            "basis": basis,
        })
    candidates = _aggregate_candidates(raw_cands)

    base = {
        "text": str(text or ""),
        "goods_id": gid,
        "sku_id": sid,
        "identified": False,
        "unknown": True,
        "ambiguous": False,
        "category_key": "",
        "category": "",
        "product_key": "",
        "confidence": 0.0,
        "source": "none",
        "basis": [],
        "reason": "",
        "candidates": candidates[:5],
        "bound_product_key": str(bound_product_key or ""),
    }

    # 0) 显式绑定 / 订单 goods_id / sku_id 是最高优先级：绑定商品 A 时绝不被文本切到 B。
    binding_key = str(bound_product_key or gid or sid or "").strip()
    if binding_key:
        bound_profile = next(
            (p for p in profiles if str(p.get("product_key") or "").strip() == binding_key),
            None,
        )
        if bound_profile is None:
            return {
                **base,
                "bound_product_key": binding_key,
                "unknown": True,
                "source": "bound_product_unavailable",
                "reason": (
                    f"当前绑定商品 {binding_key} 未通过审核、未加载或不在 {origin or '任意'} 来源中；"
                    "不跨商品回退到其它商品语料"
                ),
            }
        bound_ck = normalize_category_key(bound_profile.get("category_key"))
        bound_pk = str(bound_profile.get("product_key") or "").strip()
        # 注意：类别名/别名（如「花椒」）会出现在同类别所有商品上，不能作为换品依据。
        # 这里只比较商品自身的标题/别名/关键词/商品键，避免同类别正常问法被误判。
        bound_score, bound_basis = _score_profile_text(text_l, bound_profile, None)
        competitors: list[dict[str, Any]] = []
        for c in candidates:
            cpk = str(c.get("product_key") or "")
            if cpk == bound_pk:
                continue
            cp = next((p for p in profiles if str(p.get("product_key") or "") == cpk), None)
            if cp is None:
                continue
            cscore, cbasis = _score_profile_text(text_l, cp, None)
            if cscore >= 3.0:
                competitors.append({
                    **c, "score": round(float(cscore), 2), "basis": cbasis,
                })
        competitors.sort(key=lambda c: (-float(c.get("score") or 0.0), str(c.get("product_key") or "")))
        top_other = competitors[0] if competitors else None
        cross = bool(
            top_other
            and float(top_other.get("score") or 0.0) >= 3.0
            and (
                bound_score <= 0.0
                or float(top_other.get("score") or 0.0) > float(bound_score) + 2.0
            )
        )
        bind_source = "bound_product_key" if str(bound_product_key or "").strip() else (
            "goods_id" if gid and gid == binding_key else "sku_id"
        )
        if cross:
            return {
                **base,
                "identified": True,
                "unknown": False,
                "ambiguous": True,
                "cross_product": True,
                "category_key": bound_ck,
                "category": bound_ck,
                "product_key": bound_pk,
                "confidence": 0.99,
                "source": f"{bind_source}_conflict",
                "basis": ["bound_product", "text_other_product"],
                "bound_product_key": bound_pk,
                "cross_product_candidates": [top_other],
                "reason": (
                    f"当前会话绑定商品 {bound_pk}，但文本明显提到其它商品 "
                    f"{top_other.get('product_key')}；已拒绝跨商品召回，需澄清或转人工"
                ),
            }
        return {
            **base,
            "identified": True,
            "unknown": False,
            "category_key": bound_ck,
            "category": bound_ck,
            "product_key": bound_pk,
            "confidence": 0.95 if bind_source == "bound_product_key" else 0.92,
            "source": bind_source,
            "basis": ["bound_product"],
            "bound_product_key": bound_pk,
            "bound_text_score": round(float(bound_score), 2),
            "bound_text_basis": bound_basis,
            "reason": (
                f"当前会话绑定已加载商品 {bound_pk}（{bound_profile.get('title') or ''}）；"
                "商品专属检索仅在此商品内进行"
            ),
        }

    # 1) 文本命中
    if candidates and candidates[0]["score"] >= 3.0:
        top = candidates[0]
        second = candidates[1] if len(candidates) > 1 else None
        if second and second["score"] >= 3.0 and (top["score"] - second["score"]) <= 3.0:
            return {
                **base,
                "ambiguous": True,
                "unknown": False,
                "reason": (
                    f"文本同时命中多个商品/类别候选({top['product_key']}≈{second['product_key']})，"
                    "需追问澄清或转人工，不召回品类专属语料"
                ),
            }
        conf = min(0.98, 0.55 + 0.05 * float(top["score"]))
        return {
            **base,
            "identified": True,
            "unknown": False,
            "category_key": top["category_key"],
            "category": top["category_key"],
            "product_key": top["product_key"],
            "confidence": round(conf, 2),
            "source": "text",
            "basis": top["basis"],
            "reason": f"客户文本命中商品({top['title'] or top['product_key']})",
        }

    # 2) 订单/显式 goods_id / sku_id 精确匹配
    if gid:
        for p in profiles:
            if str(p.get("product_key") or "").strip() == gid:
                return {
                    **base,
                    "identified": True,
                    "unknown": False,
                    "category_key": normalize_category_key(p.get("category_key")),
                    "category": normalize_category_key(p.get("category_key")),
                    "product_key": gid,
                    "confidence": 0.92,
                    "source": "goods_id",
                    "basis": ["goods_id"],
                    "reason": f"命中当前订单/传入 goods_id={gid} 的已审核商品档案",
                }
    if sid:
        for p in profiles:
            if str(p.get("product_key") or "").strip() == sid:
                return {
                    **base,
                    "identified": True,
                    "unknown": False,
                    "category_key": normalize_category_key(p.get("category_key")),
                    "category": normalize_category_key(p.get("category_key")),
                    "product_key": sid,
                    "confidence": 0.85,
                    "source": "sku_id",
                    "basis": ["sku_id"],
                    "reason": f"命中传入 sku_id={sid} 的已审核商品档案",
                }

    # 3) 订单商品名文本匹配
    gn = _norm(gname)
    if gn:
        name_cands: list[dict[str, Any]] = []
        for p in profiles:
            ck = normalize_category_key(p.get("category_key"))
            pk = str(p.get("product_key") or "").strip()
            score, basis = _score_profile_text(gn, p, None)
            if score > 0:
                name_cands.append({
                    "category_key": ck, "product_key": pk,
                    "title": str(p.get("title") or ""), "score": round(score, 2),
                    "basis": basis,
                })
        agg = _aggregate_candidates(name_cands)
        if agg and agg[0]["score"] >= 3.0:
            second = agg[1] if len(agg) > 1 else None
            if not (second and second["score"] >= 3.0 and (agg[0]["score"] - second["score"]) <= 3.0):
                top = agg[0]
                return {
                    **base,
                    "identified": True,
                    "unknown": False,
                    "category_key": top["category_key"],
                    "category": top["category_key"],
                    "product_key": top["product_key"],
                    "confidence": round(min(0.85, 0.5 + 0.05 * float(top["score"])), 2),
                    "source": "order_goods_name",
                    "basis": top["basis"],
                    "reason": "订单商品名命中已审核商品档案",
                    "candidates": agg[:5],
                }

    # 4) 仅类别级文本匹配（无商品档案命中时，按类别名称/别名/关键词）
    if text_l:
        cat_hits: list[tuple[float, dict[str, Any]]] = []
        for c in categories:
            ck = normalize_category_key(c.get("category_key"))
            if not ck:
                continue
            score = 0.0
            terms = [str(c.get("name") or "")] + _to_key_list(c.get("aliases")) + _to_key_list(c.get("keywords"))
            for term in terms:
                tl = term.lower()
                if len(tl) >= 2 and tl in text_l:
                    score += 2.0
            if score > 0:
                cat_hits.append((score, c))
        cat_hits.sort(key=lambda x: (-x[0], str(x[1].get("category_key") or "")))
        if cat_hits:
            top_score, top_cat = cat_hits[0]
            if len(cat_hits) > 1 and cat_hits[1][0] == top_score:
                return {
                    **base,
                    "ambiguous": True,
                    "unknown": False,
                    "reason": "文本同时命中多个类别，需追问澄清或转人工，不召回类别专属语料",
                }
            ck = normalize_category_key(top_cat.get("category_key"))
            return {
                **base,
                "identified": True,
                "unknown": False,
                "category_key": ck,
                "category": ck,
                "product_key": "",
                "confidence": 0.5,
                "source": "category_text",
                "basis": ["category_keyword"],
                "reason": f"文本命中类别关键词（category_key={ck}），未识别到具体商品",
            }

    return {
        **base,
        "reason": "未在已审核商品/类别关键词中找到匹配（或档案尚未审核）",
    }


# =====================================================================
# 意图识别（关键词 + 示例相似度 + 负向词；确定性）
# =====================================================================
def classify_intent(
    text: str,
    *,
    category_key: str = "",
    product_key: str = "",
    store: Any = None,
    include_pending: bool = False,
) -> dict[str, Any]:
    """基于 corpus_intent（已审核）做确定性意图分类。

    评分 = 命中 keywords*3 + 示例二元组相似度*2 + priority*0.1；
    命中 negative_keywords 的意图直接排除。LLM 辅助不参与此强制判定。
    """
    s = _get_store(store)
    ck = normalize_category_key(category_key)
    text_l = _norm(text)
    statuses = ("approved", "pending") if include_pending else ("approved",)
    intents: list[dict[str, Any]] = []
    for st in statuses:
        intents.extend(s.list_corpus_intents(status=st))
    base = {
        "intent_key": "",
        "name": "",
        "confidence": 0.0,
        "score": 0.0,
        "matched_keywords": [],
        "candidates": [],
        "ambiguous": False,
        "reason": "",
    }
    if not text_l or not intents:
        return {**base, "reason": "无可用意图或文本为空"}

    scored: list[dict[str, Any]] = []
    for it in intents:
        ik_ck = normalize_category_key(it.get("category_key"))
        if ik_ck and ik_ck != ck:
            continue
        negs = [str(n).lower() for n in _to_key_list(it.get("negative_keywords"))]
        if any(n and n in text_l for n in negs):
            continue
        score = 0.0
        matched: list[str] = []
        for kw in _to_key_list(it.get("keywords")):
            kl = str(kw).lower()
            if len(kl) >= 2 and kl in text_l:
                score += 3.0
                matched.append(str(kw))
        for ex in _to_key_list(it.get("examples")):
            sim = _bigram_overlap(ex, text_l)
            if sim >= 0.5:
                score += 2.0 * sim
        if score <= 0:
            continue
        score += float(it.get("priority") or 0) * 0.1
        scored.append({
            "intent_key": str(it.get("intent_key") or ""),
            "name": str(it.get("name") or it.get("intent_key") or ""),
            "category_key": ik_ck,
            "score": round(score, 2),
            "matched_keywords": matched,
        })
    if not scored:
        return {**base, "reason": "未命中任何意图关键词/示例"}
    scored.sort(key=lambda c: (-c["score"], c["category_key"], c["intent_key"]))
    top = scored[0]
    second = scored[1] if len(scored) > 1 else None
    ambiguous = bool(second and second["score"] >= 2.0 and (top["score"] - second["score"]) < 1.5)
    conf = min(0.95, 0.45 + 0.08 * float(top["score"]))
    if ambiguous:
        conf = min(conf, 0.45)
    return {
        **base,
        "intent_key": top["intent_key"],
        "name": top["name"],
        "confidence": round(conf, 2),
        "score": top["score"],
        "matched_keywords": top["matched_keywords"],
        "candidates": scored[:5],
        "ambiguous": ambiguous,
        "reason": f"命中意图 {top['intent_key']}（score={top['score']}）",
    }


# =====================================================================
# 检索：仅 approved；global + 当前类别 + 当前商品覆盖
# =====================================================================
def _slot_missing(slot: str, text: str, det: dict[str, Any]) -> bool:
    sl = str(slot or "").strip().lower()
    if not sl:
        return False
    if sl in text.lower():
        return False
    if sl in ("card_code", "code", "card", "卡密", "卡券码"):
        if re.search(r"\d{10,}", text or ""):
            return False
        return True
    if sl in ("goods_name", "product", "product_key", "商品", "商品名"):
        return not bool(det.get("identified"))
    if sl in ("order_sn", "order", "订单", "订单号"):
        return not bool(re.search(r"\d{8,}", text or ""))
    return True


def _compose_context(
    det: dict[str, Any],
    intent: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    product_block: str = "",
) -> str:
    if not items and not product_block:
        return ""
    lines: list[str] = [
        "【客服语料/行动剧本 · 仅人工已审核 · 按识别类别与意图检索】",
    ]
    if det.get("identified"):
        lines.append(
            f"上下文识别: 类别={det.get('category_key') or '(全店)'} | "
            f"商品={det.get('product_key') or '(未细分)'} | "
            f"来源={det.get('source')} | 置信度={det.get('confidence')}"
        )
    else:
        lines.append(
            "上下文识别: 未识别到具体商品类别（或存在歧义）。"
            "只允许使用【全店通用】口径；严禁套用任何类别/商品专属口径；"
            "不确定时先追问客户具体商品/资料名称，或转人工。"
        )
    if intent.get("intent_key"):
        lines.append(
            f"识别意图: {intent.get('intent_key')}（{intent.get('name')}）| "
            f"置信度={intent.get('confidence')}"
        )
    else:
        lines.append("识别意图: 未命中已知意图（按关键词/问法相似度检索）")
    lines.append(
        "使用规则：仅按下方已审核剧本回复；层级优先级 商品专属 > 类别 > 全店通用；"
        "剧本未覆盖的事实（价格/库存/时效/效果承诺等）不得编造。"
    )
    if product_block:
        lines.append(product_block)
    for it in items:
        scope_label = {
            "product": "商品专属覆盖",
            "category": "类别口径",
            "global": "全店通用",
        }.get(it.get("scope"), it.get("scope") or "")
        head = (
            f"● [{scope_label}] 类别={it.get('category_key') or '(全店)'} | "
            f"商品={it.get('product_key') or '(不限)'} | "
            f"意图={it.get('intent_key') or '-'} | 命中={it.get('match_reason') or ''}"
        )
        pb = it.get("answer_playbook") or {}
        body: list[str] = [head]
        variants = it.get("question_variants") or []
        if variants:
            body.append("  触发问法：" + " ｜ ".join(str(v) for v in variants[:5]))
        if pb.get("answer"):
            body.append("  答复：" + str(pb["answer"]))
        steps = pb.get("steps") or []
        if steps:
            body.append("  步骤：" + " → ".join(f"{i + 1}){s}" for i, s in enumerate(steps[:6])))
        if pb.get("conditions"):
            body.append("  适用条件：" + "；".join(str(c) for c in pb["conditions"]))
        if pb.get("negative_conditions"):
            body.append("  禁止条件：" + "；".join(str(c) for c in pb["negative_conditions"]))
        if pb.get("allowed_tools"):
            body.append("  允许工具：" + "、".join(str(t) for t in pb["allowed_tools"]))
        if pb.get("escalate_conditions"):
            body.append("  转人工条件：" + "；".join(str(c) for c in pb["escalate_conditions"]))
        if pb.get("slots"):
            body.append("  需确认槽位：" + "、".join(str(s) for s in pb["slots"]))
        if pb.get("fallback_text"):
            body.append("  兜底：" + str(pb["fallback_text"]))
        if pb.get("followup_strategy"):
            body.append("  追问策略：" + str(pb["followup_strategy"]))
        lines.append("\n".join(body))
    return "\n".join(lines)


def retrieve_corpus(
    text: str,
    *,
    goods_id: str = "",
    sku_id: str = "",
    order: dict[str, Any] | None = None,
    store: Any = None,
    max_items: int = 6,
    max_chars: int = 1800,
    detection: dict[str, Any] | None = None,
    intent_info: dict[str, Any] | None = None,
    origin: str | None = None,
    loaded_only: bool = False,
    bound_product_key: str = "",
    strict_intent: bool = False,
) -> dict[str, Any]:
    """检索已审核语料（global + 当前类别 + 当前商品覆盖），返回含 trace 的结果。"""
    s = _get_store(store)
    det = detection or detect_product_context(
        text, goods_id, sku_id, order=order, store=s, include_pending=False,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
    )
    intent = intent_info or classify_intent(
        text, category_key=det.get("category_key") or "",
        product_key=det.get("product_key") or "", store=s,
    )
    ck = det.get("category_key") if det.get("identified") and not det.get("ambiguous") else ""
    pk = det.get("product_key") if ck else ""
    text_l = _norm(text)
    if det.get("cross_product"):
        return {
            "text": str(text or ""),
            "detection": det,
            "intent": intent,
            "items": [],
            "trace": [],
            "context": "",
            "missing_slots": [],
            "storewide_count": 0,
            "category_count": 0,
            "product_count": 0,
            "truncated": False,
            "unknown": False,
            "ambiguous": True,
            "cross_product": True,
        }
    entries = s.list_corpus_entries(
        status="approved", loaded_only=loaded_only, origin=origin,
    )

    trace: list[dict[str, Any]] = []
    for e in entries:
        ec = normalize_category_key(e.get("category_key"))
        ep = str(e.get("product_key") or "").strip()
        if not ec and not ep:
            scope = "global"
            scope_rank = 10.0
        elif ck and ec == ck:
            if ep:
                if pk and ep == pk:
                    scope = "product"
                    scope_rank = 30.0
                else:
                    continue
            else:
                scope = "category"
                scope_rank = 20.0
        else:
            continue  # 其它类别/商品专属：绝不跨类召回

        negs = [str(n).lower() for n in _to_key_list(e.get("negative_keywords"))]
        if any(n and n in text_l for n in negs):
            continue

        matched_kw: list[str] = []
        kw_score = 0.0
        for kw in _to_key_list(e.get("keywords")):
            kl = str(kw).lower()
            if len(kl) >= 2 and kl in text_l:
                kw_score += 3.0
                matched_kw.append(str(kw))
        variants = [str(v) for v in _to_key_list(e.get("question_variants"))]
        sim = max((_bigram_overlap(v, text_l) for v in variants), default=0.0)
        intent_match = bool(
            intent.get("intent_key") and e.get("intent_key")
            and intent["intent_key"] == e.get("intent_key")
        )
        intent_mismatch = bool(
            intent.get("intent_key") and e.get("intent_key")
            and not intent_match
        )
        relevance = kw_score + sim * 6.0 + (8.0 if intent_match else 0.0)
        if scope != "global" and relevance < 1.0:
            continue
        if (
            strict_intent
            and scope != "global"
            and intent.get("intent_key")
            and e.get("intent_key")
            and not intent_match
            and sim < 0.65
            and kw_score < 4.0
        ):
            # 真实/模拟链路：已知意图不符且证据弱时不拿其它意图问答硬答
            continue
        score = (
            scope_rank
            + relevance
            + (6.0 if intent_match else 0.0)
            + (-2.0 if intent_mismatch else 0.0)
            + float(e.get("priority") or 0) * 1.0
        )
        reasons: list[str] = [f"scope={scope}"]
        if matched_kw:
            reasons.append("kw=" + ",".join(matched_kw[:4]))
        if sim > 0:
            reasons.append(f"variant_sim={sim:.2f}")
        if intent_match:
            reasons.append(f"intent={intent['intent_key']}")
        trace.append({
            "entry_id": int(e["id"]),
            "scope": scope,
            "category_key": ec,
            "product_key": ep,
            "intent_key": str(e.get("intent_key") or ""),
            "priority": int(e.get("priority") or 0),
            "score": round(score, 2),
            "matched_keywords": matched_kw,
            "match_reason": "; ".join(reasons),
            "question_variants": variants,
            "answer_playbook": e.get("answer_playbook") or {},
        })

    # 层级优先：product > category > global；同层按相关度分数降序
    _scope_tier = {"product": 3, "category": 2, "global": 1}
    trace.sort(key=lambda t: (-_scope_tier.get(t["scope"], 0), -t["score"], t["entry_id"]))
    selected = trace[:max_items]
    storewide = sum(1 for t in selected if t["scope"] == "global")
    category_n = sum(1 for t in selected if t["scope"] == "category")
    product_n = sum(1 for t in selected if t["scope"] == "product")

    # 字符预算裁剪
    trimmed: list[dict[str, Any]] = []
    for it in selected:
        trial = trimmed + [it]
        ctx = _compose_context(det, intent, trial)
        if len(ctx) > max_chars and trimmed:
            break
        trimmed.append(it)
    truncated = len(trimmed) < len(trace)

    missing_slots: list[str] = []
    for it in trimmed:
        for slot in (it.get("answer_playbook") or {}).get("slots") or []:
            if _slot_missing(str(slot), str(text or ""), det) and slot not in missing_slots:
                missing_slots.append(str(slot))

    context = _compose_context(det, intent, trimmed)
    if truncated and context:
        context += "\n…（已达注入长度上限，其余语料未注入）"

    return {
        "text": str(text or ""),
        "detection": det,
        "intent": intent,
        "items": trimmed,
        "trace": trace,
        "context": context,
        "missing_slots": missing_slots,
        "storewide_count": storewide,
        "category_count": category_n,
        "product_count": product_n,
        "truncated": truncated,
        "unknown": bool(det.get("unknown")),
        "ambiguous": bool(det.get("ambiguous")),
    }


# ---------- 商品知识块（仅 approved 商品档案的 verified 属性） ----------
from .category_packs import ATTR_LABELS as _ATTR_LABELS  # noqa: E402


def _product_knowledge(
    store: Any,
    det: dict[str, Any],
    *,
    origin: str | None = None,
    loaded_only: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    if (
        not det.get("identified")
        or not det.get("product_key")
        or det.get("ambiguous")
        or det.get("cross_product")
    ):
        return "", None
    s = _get_store(store)
    pk = str(det["product_key"])
    profiles = s.list_product_profiles(
        status="approved", product_key=pk, loaded_only=loaded_only, origin=origin,
    )
    if not profiles:
        return "", None
    p = profiles[0]
    lines = [
        "【已审核商品知识】只可引用以下已核实事实；未列出的价格/库存/时效/效果承诺一律不得编造。",
        f"商品：{p.get('title') or pk}（product_key={pk}；类别={p.get('category_key') or '-'}）",
    ]
    if p.get("aliases"):
        lines.append("别名：" + "、".join(str(a) for a in p["aliases"]))
    if p.get("summary"):
        lines.append("摘要：" + str(p["summary"]))
    attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
    for name, a in attrs.items():
        if name == "fulfillment":
            continue  # 履约模式属内部调度字段，不作为面向客户的事实注入
        if not isinstance(a, dict):
            continue
        val = str(a.get("value") or "").strip()
        if not val or str(a.get("status") or "").lower() not in ("verified", "confirmed", "approved"):
            continue
        label = _ATTR_LABELS.get(name, name)
        lines.append(f"- {label}：{val}" + (f"（依据：{a.get('evidence')}）" if a.get("evidence") else ""))
    if p.get("selling_points"):
        lines.append("要点：" + "；".join(str(x) for x in p["selling_points"][:6]))
    if p.get("constraints"):
        lines.append("约束：" + "；".join(str(x) for x in p["constraints"][:6]))
    return "\n".join(lines), p


def build_corpus_context(
    text: str,
    goods_id: str = "",
    sku_id: str = "",
    *,
    store: Any = None,
    order: dict[str, Any] | None = None,
    max_items: int = 6,
    max_chars: int = 1800,
    include_product_knowledge: bool = True,
    origin: str | None = None,
    loaded_only: bool = False,
    bound_product_key: str = "",
    strict_intent: bool = False,
) -> dict[str, Any]:
    """运行时注入入口（runner 用）：返回 {context, detection, intent, items, trace, ...}。

    只使用已审核语料与已审核商品档案；未识别/歧义类别只注入全店通用口径。
    """
    s = _get_store(store)
    det = detect_product_context(
        text, goods_id, sku_id, order=order, store=s, include_pending=False,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
    )
    intent = classify_intent(
        text, category_key=det.get("category_key") or "",
        product_key=det.get("product_key") or "", store=s,
    )
    ret = retrieve_corpus(
        text, goods_id=goods_id, sku_id=sku_id, order=order, store=s,
        max_items=max_items, max_chars=max_chars, detection=det, intent_info=intent,
        origin=origin, loaded_only=loaded_only, bound_product_key=bound_product_key,
        strict_intent=strict_intent,
    )
    product_block = ""
    product = None
    if include_product_knowledge:
        product_block, product = _product_knowledge(
            s, det, origin=origin, loaded_only=loaded_only,
        )
    if product_block:
        ret["context"] = _compose_context(det, intent, ret["items"], product_block=product_block)
    ret["product_knowledge"] = product_block
    ret["product_profile_id"] = int(product["id"]) if product else None
    ret["cross_product"] = bool(det.get("cross_product"))
    ret["bound_product_key"] = str(det.get("bound_product_key") or bound_product_key or "")
    try:
        ret["fulfillment"] = policy_mod.resolve_fulfillment(
            text, order=order, category_key=det.get("category_key") or "",
            product_key=det.get("product_key") or "", store=s,
            origin=origin, loaded_only=loaded_only,
        )
    except Exception:
        ret["fulfillment"] = ""
    return ret


# =====================================================================
# 语料包：导出 / 导入（嵌套 schema_version=2.0；兼容扁平问答列表）
# =====================================================================
def _entry_to_pack_item(e: dict[str, Any]) -> dict[str, Any]:
    return {
        "intent_key": e.get("intent_key") or "",
        "category_key": e.get("category_key") or "",
        "product_key": e.get("product_key") or "",
        "scope": e.get("scope") or "global",
        "question_variants": list(e.get("question_variants") or []),
        "answer_playbook": e.get("answer_playbook") or {},
        "keywords": list(e.get("keywords") or []),
        "negative_keywords": list(e.get("negative_keywords") or []),
        "priority": int(e.get("priority") or 0),
        "version": int(e.get("version") or 1),
        "status": e.get("status") or "pending",
        "confidence": float(e.get("confidence") or 0.0),
        "source": e.get("source") or "",
        "source_refs": list(e.get("source_refs") or []),
        "risk_flags": list(e.get("risk_flags") or []),
        "data_origin": normalize_data_origin(e.get("data_origin"), "real"),
        "loaded": normalize_loaded(e.get("loaded"), True),
    }


def _category_to_pack_item(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "category_key": c.get("category_key") or "",
        "name": c.get("name") or "",
        "aliases": list(c.get("aliases") or []),
        "keywords": list(c.get("keywords") or []),
        "attribute_schema": list(c.get("attribute_schema") or []),
        "parent_key": c.get("parent_key") or "",
        "description": c.get("description") or "",
        "status": c.get("status") or "pending",
        "source": c.get("source") or "",
        "source_refs": list(c.get("source_refs") or []),
        "confidence": float(c.get("confidence") or 0.0),
    }


def _product_to_pack_item(p: dict[str, Any]) -> dict[str, Any]:
    return {
        "product_key": p.get("product_key") or "",
        "category_key": p.get("category_key") or "",
        "title": p.get("title") or "",
        "aliases": list(p.get("aliases") or []),
        "keywords": list(p.get("keywords") or []),
        "summary": p.get("summary") or "",
        "selling_points": list(p.get("selling_points") or []),
        "attributes": p.get("attributes") or {},
        "constraints": list(p.get("constraints") or []),
        "related_resources": list(p.get("related_resources") or []),
        "source": p.get("source") or "",
        "source_refs": list(p.get("source_refs") or []),
        "confidence": float(p.get("confidence") or 0.0),
        "risk_flags": list(p.get("risk_flags") or []),
        "status": p.get("status") or "pending",
        "version": int(p.get("version") or 1),
        "data_origin": normalize_data_origin(p.get("data_origin"), "real"),
        "loaded": normalize_loaded(p.get("loaded"), True),
    }


def _intent_to_pack_item(i: dict[str, Any]) -> dict[str, Any]:
    return {
        "intent_key": i.get("intent_key") or "",
        "target_attr": i.get("target_attr") or "",
        "name": i.get("name") or "",
        "category_key": i.get("category_key") or "",
        "description": i.get("description") or "",
        "examples": list(i.get("examples") or []),
        "keywords": list(i.get("keywords") or []),
        "negative_keywords": list(i.get("negative_keywords") or []),
        "priority": int(i.get("priority") or 0),
        "status": i.get("status") or "pending",
        "source": i.get("source") or "",
        "source_refs": list(i.get("source_refs") or []),
        "confidence": float(i.get("confidence") or 0.0),
    }


def build_pack_dict(
    store: Any = None,
    *,
    status: str | None = None,
    category_key: str | None = None,
    product_key: str | None = None,
    pack_key: str = "local",
    pack_name: str = "店铺语料包",
    pack_version: str = "1.0",
    pack_description: str = "",
) -> dict[str, Any]:
    s = _get_store(store)
    st = normalize_review_status(status) if status else None
    cats = s.list_product_categories(status=st)
    prods = s.list_product_profiles(status=st)
    intents = s.list_corpus_intents(status=st)
    entries = s.list_corpus_entries(
        status=st,
        category_key=category_key if category_key is not None else None,
        product_key=product_key if product_key is not None else None,
    )
    return {
        "schema_version": CORPUS_SCHEMA_VERSION,
        "pack": {
            "pack_key": pack_key,
            "name": pack_name,
            "version": str(pack_version),
            "description": pack_description,
        },
        "exported_at": int(time.time()),
        "categories": [_category_to_pack_item(c) for c in cats],
        "products": [_product_to_pack_item(p) for p in prods],
        "intents": [_intent_to_pack_item(i) for i in intents],
        "entries": [_entry_to_pack_item(e) for e in entries],
    }


_CSV_ENTRY_COLUMNS = [
    "schema_version", "intent_key", "category_key", "product_key", "scope",
    "question", "question_variants", "answer", "answer_playbook", "keywords",
    "negative_keywords", "priority", "status", "source", "confidence", "risk_flags",
    "data_origin", "loaded",
]


def export_corpus_pack(
    store: Any = None,
    *,
    fmt: str = "json",
    status: str | None = None,
    category_key: str | None = None,
    product_key: str | None = None,
    pack_key: str = "local",
    pack_name: str = "店铺语料包",
    pack_version: str = "1.0",
    pack_description: str = "",
) -> str:
    """导出语料包为 JSON（嵌套）/ JSONL（带 record_type）/ CSV（条目扁平）字符串。"""
    f = str(fmt or "json").strip().lower().lstrip(".")
    pack = build_pack_dict(
        store, status=status, category_key=category_key, product_key=product_key,
        pack_key=pack_key, pack_name=pack_name, pack_version=pack_version,
        pack_description=pack_description,
    )
    if f == "json":
        return json.dumps(pack, ensure_ascii=False, indent=2)
    if f in ("jsonl", "ndjson"):
        lines: list[str] = [
            json.dumps({
                "record_type": "pack", "schema_version": CORPUS_SCHEMA_VERSION,
                "pack": pack["pack"],
            }, ensure_ascii=False)
        ]
        for section in PACK_SECTIONS:
            sing = _SECTION_SINGULAR[section]
            for item in pack[section]:
                lines.append(json.dumps(
                    {"record_type": sing, "schema_version": CORPUS_SCHEMA_VERSION, **item},
                    ensure_ascii=False,
                ))
        return "\n".join(lines) + "\n"
    if f == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=_CSV_ENTRY_COLUMNS)
        w.writeheader()
        for e in pack["entries"]:
            variants = e.get("question_variants") or []
            pb = e.get("answer_playbook") or {}
            w.writerow({
                "schema_version": CORPUS_SCHEMA_VERSION,
                "intent_key": e.get("intent_key") or "",
                "category_key": e.get("category_key") or "",
                "product_key": e.get("product_key") or "",
                "scope": e.get("scope") or "global",
                "question": variants[0] if variants else "",
                "question_variants": json.dumps(variants, ensure_ascii=False),
                "answer": pb.get("answer") or "",
                "answer_playbook": json.dumps(pb, ensure_ascii=False),
                "keywords": "|".join(str(k) for k in (e.get("keywords") or [])),
                "negative_keywords": "|".join(str(k) for k in (e.get("negative_keywords") or [])),
                "priority": e.get("priority") or 0,
                "status": e.get("status") or "pending",
                "source": e.get("source") or "",
                "confidence": e.get("confidence") or 0.0,
                "risk_flags": ",".join(str(k) for k in (e.get("risk_flags") or [])),
                "data_origin": normalize_data_origin(e.get("data_origin"), "real"),
                "loaded": 1 if normalize_loaded(e.get("loaded"), True) else 0,
            })
        return buf.getvalue()
    raise ValueError(f"不支持的导出格式 {fmt!r}（支持 json/jsonl/csv）")


def export_corpus_pack_to_file(
    path: str | Path,
    store: Any = None,
    *,
    fmt: str | None = None,
    **kwargs: Any,
) -> str:
    p = Path(path)
    f = fmt or (p.suffix.lstrip(".") if p.suffix else "json")
    text = export_corpus_pack(store, fmt=f, **kwargs)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


def _empty_pack_sections() -> dict[str, list[dict[str, Any]]]:
    return {k: [] for k in PACK_SECTIONS}


def _parse_pack_bytes(
    data: bytes, *, fmt: str | None = None, filename: str | None = None
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any], str]:
    text: str | None = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ImportParseError("语料包编码无法识别（支持 UTF-8 / GB18030）")
    stripped = text.strip()
    if not stripped:
        raise ImportParseError("语料包内容为空")
    sections = _empty_pack_sections()
    pack_meta: dict[str, Any] = {}
    schema_version = CORPUS_SCHEMA_VERSION
    f = (fmt or "").strip().lower().lstrip(".")
    if not f:
        if filename:
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            if ext in ("json", "jsonl", "ndjson", "csv"):
                f = "jsonl" if ext == "ndjson" else ext
    if not f:
        if stripped[0] in "[{":
            try:
                json.loads(stripped)
                f = "json"
            except Exception:
                f = "jsonl"
        else:
            f = "csv"
    if f == "json":
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as e:
            raise ImportParseError(f"语料包 JSON 解析失败（第 {e.lineno} 行）: {e.msg}") from e
        if isinstance(obj, list):
            sections["entries"] = [x for x in obj if isinstance(x, dict)]
        elif isinstance(obj, dict):
            schema_version = str(obj.get("schema_version") or schema_version)
            if isinstance(obj.get("pack"), dict):
                pack_meta = dict(obj["pack"])
            for k in PACK_SECTIONS:
                v = obj.get(k)
                if isinstance(v, list):
                    sections[k].extend(x for x in v if isinstance(x, dict))
            # 兼容扁平/包装格式
            for alias in ("items", "corpus", "qa", "qa_items", "data"):
                v = obj.get(alias)
                if isinstance(v, list) and not sections["entries"]:
                    sections["entries"].extend(x for x in v if isinstance(x, dict))
            if not any(sections[k] for k in PACK_SECTIONS) and (
                "question" in obj or "question_variants" in obj
            ):
                sections["entries"].append(obj)
        else:
            raise ImportParseError("语料包 JSON 结构无法识别（需要对象或数组）")
    elif f in ("jsonl", "ndjson"):
        for lineno, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError as e:
                raise ImportParseError(f"语料包 JSONL 第 {lineno} 行解析失败: {e.msg}") from e
            if not isinstance(obj, dict):
                continue
            rt = str(obj.get("record_type") or obj.get("type") or "").strip().lower()
            schema_version = str(obj.get("schema_version") or schema_version)
            if rt == "pack":
                if isinstance(obj.get("pack"), dict):
                    pack_meta = dict(obj["pack"])
                continue
            sec = None
            if rt in ("category", "categories"):
                sec = "categories"
            elif rt in ("product", "products", "product_profile"):
                sec = "products"
            elif rt in ("intent", "intents", "corpus_intent"):
                sec = "intents"
            elif rt in ("entry", "entries", "corpus_entry"):
                sec = "entries"
            if sec:
                sections[sec].append(obj)
            elif "question" in obj or "question_variants" in obj or "answer" in obj:
                sections["entries"].append(obj)
            elif "category_key" in obj and "title" not in obj and "product_key" not in obj:
                sections["categories"].append(obj)
            elif "title" in obj and "category_key" in obj:
                sections["products"].append(obj)
    elif f == "csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ImportParseError("语料包 CSV 缺少表头")
        for row in reader:
            if not row:
                continue
            cleaned = {str(k).strip(): (v or "") for k, v in row.items() if k is not None}
            if not any(str(v).strip() for v in cleaned.values()):
                continue
            schema_version = cleaned.get("schema_version") or schema_version
            item: dict[str, Any] = {
                "category_key": cleaned.get("category_key") or cleaned.get("category") or "",
                "product_key": cleaned.get("product_key") or "",
                "intent_key": cleaned.get("intent_key") or "",
                "keywords": cleaned.get("keywords") or "",
                "negative_keywords": cleaned.get("negative_keywords") or "",
                "priority": cleaned.get("priority") or 0,
                "status": cleaned.get("status") or "",
                "source": cleaned.get("source") or "",
                "confidence": cleaned.get("confidence") or 0.0,
            }
            if cleaned.get("question_variants"):
                try:
                    item["question_variants"] = json.loads(cleaned["question_variants"])
                except Exception:
                    item["question_variants"] = cleaned.get("question") or ""
            else:
                item["question_variants"] = cleaned.get("question") or ""
            if cleaned.get("answer_playbook"):
                try:
                    item["answer_playbook"] = json.loads(cleaned["answer_playbook"])
                except Exception:
                    item["answer_playbook"] = {"answer": cleaned.get("answer") or ""}
            else:
                item["answer_playbook"] = {"answer": cleaned.get("answer") or ""}
            if cleaned.get("risk_flags"):
                item["risk_flags"] = cleaned["risk_flags"]
            sections["entries"].append(item)
    else:
        raise ImportParseError(f"不支持的语料包格式: {f}（支持 json/jsonl/csv）")
    if not any(sections[k] for k in PACK_SECTIONS):
        raise ImportParseError("语料包中没有任何 categories/products/intents/entries 数据")
    return sections, pack_meta, schema_version


# ---------- 校验/脱敏辅助 ----------
def _playbook_text(pb: dict[str, Any]) -> str:
    parts = [
        str(pb.get("answer") or ""), str(pb.get("fallback_text") or ""),
        str(pb.get("followup_strategy") or ""),
    ]
    for k in ("steps", "conditions", "negative_conditions", "escalate_conditions", "slots", "allowed_tools"):
        parts.extend(str(x) for x in (pb.get(k) or []))
    return "\n".join(p for p in parts if p)


def _sanitize_text_fields(obj: dict[str, Any], fields: Iterable[str]) -> tuple[dict[str, Any], bool, list[str]]:
    """对指定字符串字段做脱敏；返回 (新对象, 是否有硬隐私被掩码, 风险标签)。"""
    out = dict(obj)
    had_hard = False
    flags: list[str] = []
    for f in fields:
        v = out.get(f)
        if not isinstance(v, str) or not v:
            continue
        before = scan_risk_flags(v)
        if any(x in HARD_PII_FLAGS for x in before):
            had_hard = True
        for x in before:
            if x not in flags:
                flags.append(x)
        out[f] = mask_pii(v)
    return out, had_hard, flags


def _sanitize_key_list(values: Any) -> tuple[list[str], bool, list[str]]:
    out: list[str] = []
    had_hard = False
    flags: list[str] = []
    for v in _to_key_list(values):
        f = scan_risk_flags(v)
        if any(x in HARD_PII_FLAGS for x in f):
            had_hard = True
        for x in f:
            if x not in flags:
                flags.append(x)
        mv = mask_pii(v)
        if mv:
            out.append(mv)
    return out, had_hard, flags


def _validate_entry_payload(item: dict[str, Any]) -> tuple[dict[str, Any], bool, list[str], str]:
    """规范化 + 脱敏一条语料条目（保留结构化回答剧本）。"""
    ck = normalize_category_key(item.get("category_key") or item.get("category"))
    pk = str(item.get("product_key") or "").strip()
    ik = str(item.get("intent_key") or "").strip()
    raw_variants = item.get("question_variants")
    if raw_variants is None:
        raw_variants = item.get("question")
    variants, hard_q, flags_q = _sanitize_key_list(raw_variants)
    if not variants and isinstance(item.get("question"), str) and item.get("question").strip():
        variants = [mask_pii(item["question"])]
    raw_pb = item.get("answer_playbook")
    if raw_pb is None:
        raw_pb = {"answer": item.get("answer") or ""}
    elif isinstance(raw_pb, str):
        raw_pb = {"answer": raw_pb}
    pb = dict(raw_pb) if isinstance(raw_pb, dict) else {}
    hard = hard_q
    flags = list(flags_q)
    pb_fields = [
        "answer", "fallback_text", "followup_strategy",
    ]
    pb2, h2, f2 = _sanitize_text_fields(pb, pb_fields)
    hard = hard or h2
    flags = list(dict.fromkeys(flags + f2))
    for lk in ("steps", "conditions", "negative_conditions", "escalate_conditions", "slots", "allowed_tools"):
        vals, h3, f3 = _sanitize_key_list(pb.get(lk))
        pb2[lk] = vals
        hard = hard or h3
        flags = list(dict.fromkeys(flags + f3))
    # allowed_tools 白名单（与边界引擎一致）
    pb2["allowed_tools"] = [t for t in pb2.get("allowed_tools", []) if t in policy_mod.ALL_TOOLS]
    kw, h4, f4 = _sanitize_key_list(item.get("keywords"))
    neg, h5, f5 = _sanitize_key_list(item.get("negative_keywords"))
    hard = hard or h4 or h5
    flags = list(dict.fromkeys(flags + f4 + f5))
    payload = {
        "category_key": ck,
        "product_key": pk,
        "intent_key": ik,
        "question_variants": variants,
        "answer_playbook": pb2,
        "keywords": kw,
        "negative_keywords": neg,
        "priority": int(item.get("priority") or 0),
        "version": int(item.get("version") or 1),
        "confidence": float(item.get("confidence") or 0.0),
        "source": str(item.get("source") or ""),
        "source_refs": _to_key_list(item.get("source_refs")),
        "risk_flags": list(dict.fromkeys(_to_key_list(item.get("risk_flags")) + flags)),
        "status": item.get("status") or "",
        "data_origin": normalize_data_origin(item.get("data_origin", item.get("origin")), "real"),
        "loaded": normalize_loaded(item.get("loaded"), True),
    }
    return payload, hard, flags, _playbook_text(pb2) + "\n" + "\n".join(variants)


def _validate_product_payload(item: dict[str, Any]) -> tuple[dict[str, Any], bool, list[str], str]:
    ck = normalize_category_key(item.get("category_key") or item.get("category"))
    pk = str(item.get("product_key") or "").strip()
    title = mask_pii(item.get("title") or "")
    summary = mask_pii(item.get("summary") or "")
    hard = False
    flags: list[str] = []

    def _scan(v: str) -> None:
        nonlocal hard
        f = scan_risk_flags(v)
        if any(x in HARD_PII_FLAGS for x in f):
            hard = True
        for x in f:
            if x not in flags:
                flags.append(x)

    _scan(str(item.get("title") or ""))
    _scan(str(item.get("summary") or ""))
    aliases, h, f = _sanitize_key_list(item.get("aliases"))
    hard = hard or h
    flags = list(dict.fromkeys(flags + f))
    keywords, h, f = _sanitize_key_list(item.get("keywords"))
    hard = hard or h
    flags = list(dict.fromkeys(flags + f))
    sp, h, f = _sanitize_key_list(item.get("selling_points"))
    hard = hard or h
    flags = list(dict.fromkeys(flags + f))
    attrs_in = _to_json_dict(item.get("attributes"))
    attrs: dict[str, Any] = {}
    for k, v in attrs_in.items():
        if isinstance(v, dict):
            val = str(v.get("value") or "")
            ev = str(v.get("evidence") or "")
            _scan(val)
            _scan(ev)
            attrs[str(k)] = {
                "value": mask_pii(val),
                "status": str(v.get("status") or ("inferred" if val else "unknown")),
                "evidence": mask_pii(ev),
                "source_refs": _to_key_list(v.get("source_refs")),
                "confidence": float(v.get("confidence") or 0.0),
            }
        else:
            val = str(v or "")
            _scan(val)
            attrs[str(k)] = {
                "value": mask_pii(val),
                "status": "inferred" if str(val).strip() else "unknown",
                "evidence": "", "source_refs": [], "confidence": 0.0,
            }
    constraints: list[Any] = []
    for c in (item.get("constraints") or []):
        sc = mask_pii(c if isinstance(c, str) else json.dumps(c, ensure_ascii=False))
        _scan(str(c))
        constraints.append(sc)
    related = list(item.get("related_resources") or [])
    payload = {
        "product_key": pk,
        "category_key": ck,
        "title": title,
        "aliases": aliases,
        "keywords": keywords,
        "summary": summary,
        "selling_points": sp,
        "attributes": attrs,
        "constraints": constraints,
        "related_resources": related,
        "source": str(item.get("source") or ""),
        "source_refs": _to_key_list(item.get("source_refs")),
        "confidence": float(item.get("confidence") or 0.0),
        "risk_flags": list(dict.fromkeys(_to_key_list(item.get("risk_flags")) + flags)),
        "status": item.get("status") or "",
        "version": int(item.get("version") or 1),
        "data_origin": normalize_data_origin(item.get("data_origin", item.get("origin")), "real"),
        "loaded": normalize_loaded(item.get("loaded"), True),
    }
    text = "\n".join([title, summary, " ".join(sp), " ".join(
        str((a or {}).get("value") or "") for a in attrs.values() if isinstance(a, dict)
    )])
    return payload, hard, flags, text


def _validate_category_payload(item: dict[str, Any]) -> tuple[dict[str, Any], bool, list[str], str]:
    ck = normalize_category_key(item.get("category_key"))
    hard = False
    flags: list[str] = []
    name_orig = str(item.get("name") or ck)
    f = scan_risk_flags(name_orig + " " + str(item.get("description") or ""))
    if any(x in HARD_PII_FLAGS for x in f):
        hard = True
    flags = list(dict.fromkeys(f))
    aliases, h, fa = _sanitize_key_list(item.get("aliases"))
    keywords, h2, fk = _sanitize_key_list(item.get("keywords"))
    hard = hard or h or h2
    flags = list(dict.fromkeys(flags + fa + fk))
    payload = {
        "category_key": ck,
        "name": mask_pii(name_orig) or ck,
        "aliases": aliases,
        "keywords": keywords,
        "attribute_schema": [
            ({"key": str(x.get("key") or "").strip(),
              "label": str(x.get("label") or "").strip() or str(x.get("key") or "").strip()}
             if isinstance(x, dict) else {"key": str(x).strip(), "label": str(x).strip()})
            for x in (item.get("attribute_schema") or [])
            if (isinstance(x, dict) and str(x.get("key") or "").strip()) or (isinstance(x, str) and x.strip())
        ],
        "parent_key": normalize_category_key(item.get("parent_key")),
        "description": mask_pii(item.get("description") or ""),
        "status": item.get("status") or "",
        "source": str(item.get("source") or ""),
        "source_refs": _to_key_list(item.get("source_refs")),
        "confidence": float(item.get("confidence") or 0.0),
    }
    text = payload["name"] + " " + payload["description"]
    return payload, hard, flags, text


def _validate_intent_payload(item: dict[str, Any]) -> tuple[dict[str, Any], bool, list[str], str]:
    ik = str(item.get("intent_key") or "").strip()
    ck = normalize_category_key(item.get("category_key") or item.get("category"))
    name_orig = str(item.get("name") or ik)
    hard = False
    flags: list[str] = []
    f = scan_risk_flags(name_orig + " " + str(item.get("description") or ""))
    if any(x in HARD_PII_FLAGS for x in f):
        hard = True
    flags = list(dict.fromkeys(f))
    examples, h, fe = _sanitize_key_list(item.get("examples"))
    keywords, h2, fk = _sanitize_key_list(item.get("keywords"))
    negs, h3, fn = _sanitize_key_list(item.get("negative_keywords"))
    hard = hard or h or h2 or h3
    flags = list(dict.fromkeys(flags + fe + fk + fn))
    payload = {
        "intent_key": ik,
        "target_attr": str(item.get("target_attr") or "").strip(),
        "name": mask_pii(name_orig) or ik,
        "category_key": ck,
        "description": mask_pii(item.get("description") or ""),
        "examples": examples,
        "keywords": keywords,
        "negative_keywords": negs,
        "priority": int(item.get("priority") or 0),
        "status": item.get("status") or "",
        "source": str(item.get("source") or ""),
        "source_refs": _to_key_list(item.get("source_refs")),
        "confidence": float(item.get("confidence") or 0.0),
    }
    text = payload["name"] + " " + payload["description"] + " " + " ".join(payload["examples"])
    return payload, hard, flags, text


def _resolve_status(
    item_status: Any, default_status: str, force_status: str | None
) -> str:
    if force_status:
        return normalize_review_status(force_status)
    raw = item_status
    if raw is None or str(raw).strip() == "":
        return normalize_review_status(default_status, "pending")
    return normalize_review_status(raw)


def import_corpus_pack(
    store: Any = None,
    data: Any = None,
    *,
    path: str | Path | None = None,
    fmt: str | None = None,
    filename: str | None = None,
    default_status: str = "pending",
    force_status: str | None = None,
    pack_meta: dict[str, Any] | None = None,
    conflict_policy: str = "skip",
    imported_by: str = "",
) -> dict[str, Any]:
    """导入嵌套/扁平语料包。

    - 先去隐私化（脱敏）并对“声明 approved”的条目做边界/隐私校验：
      含硬隐私被掩码或命中 block 边界 → 自动降级 pending 并记录 downgraded。
    - 默认进入 pending；重复项默认 skip（冲突策略：skip/update/error）。
    - 未知字段忽略；非法条目记录 errors 不中断整包。
    返回可复核统计 dict（不含正文，避免泄露隐私）。
    """
    s = _get_store(store)
    cp = str(conflict_policy or "skip").strip().lower()
    if cp not in ("skip", "update", "error"):
        raise ValueError("conflict_policy 必须是 skip/update/error")
    if data is None and path is None:
        raise ValueError("import_corpus_pack 需要 data 或 path")
    if path is not None:
        p = Path(path)
        if not p.is_file():
            raise ImportParseError(f"语料包文件不存在: {p}")
        raw = p.read_bytes()
        filename = filename or p.name
    elif isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    elif isinstance(data, str):
        if "\n" not in data and len(data) < 400 and os.path.isfile(data):
            p = Path(data)
            raw = p.read_bytes()
            filename = filename or p.name
        else:
            raw = data.encode("utf-8")
    else:
        raise ValueError("data 必须是 bytes/str")
    sections, meta_from_file, schema_version = _parse_pack_bytes(raw, fmt=fmt, filename=filename)
    meta = {"pack_key": "imported", "name": "imported", "version": "1.0", "description": ""}
    meta.update(meta_from_file or {})
    meta.update(pack_meta or {})
    pack_key = str(meta.get("pack_key") or meta.get("name") or "imported")
    pack_version = str(meta.get("version") or "1.0")

    counts: dict[str, dict[str, int]] = {
        _SECTION_SINGULAR[sec]: {"created": 0, "updated": 0, "duplicates": 0, "downgraded": 0, "invalid": 0}
        for sec in PACK_SECTIONS
    }
    conflicts: list[dict[str, Any]] = []
    errors: list[str] = []
    downgraded_items: list[dict[str, Any]] = []
    downgraded_total = 0

    # 现有索引（用于冲突检测）
    ex_cats = {str(c.get("category_key") or ""): c for c in s.list_product_categories()}
    ex_products = s.list_product_profiles()
    ex_intents = s.list_corpus_intents()
    ex_entries = s.list_corpus_entries()

    def _intent_lookup(ik: str, ck: str) -> dict[str, Any] | None:
        for it in ex_intents:
            if str(it.get("intent_key") or "") == ik and normalize_category_key(it.get("category_key")) == ck:
                return it
        return None

    # ---------- categories ----------
    for idx, raw_item in enumerate(sections["categories"]):
        try:
            payload, hard, flags, text = _validate_category_payload(raw_item)
            if not payload["category_key"]:
                counts["category"]["invalid"] += 1
                errors.append(f"categories[{idx}]: 缺少 category_key")
                continue
            status = _resolve_status(raw_item.get("status"), default_status, force_status)
            if status == "approved":
                pol = policy_mod.evaluate(text)
                if hard or pol["category"] == "block":
                    status = "pending"
                    downgraded_total += 1
                    counts["category"]["downgraded"] += 1
                    downgraded_items.append({
                        "type": "category", "key": payload["category_key"], "status": "pending",
                        "reason": "pii_masked" if hard else f"policy_block:{','.join(pol['matched_rules'])}",
                    })
            payload["status"] = status
            existing = ex_cats.get(payload["category_key"])
            if existing:
                if cp == "skip":
                    counts["category"]["duplicates"] += 1
                    conflicts.append({"type": "category", "key": payload["category_key"], "action": "skipped"})
                elif cp == "error":
                    counts["category"]["invalid"] += 1
                    conflicts.append({"type": "category", "key": payload["category_key"], "action": "conflict_rejected"})
                else:
                    s.update_product_category(int(existing["id"]), {
                        k: v for k, v in payload.items() if k not in ("category_key", "source_refs")
                    } | {"source_refs": payload["source_refs"]})
                    counts["category"]["updated"] += 1
                    conflicts.append({"type": "category", "key": payload["category_key"], "action": "updated"})
                    existing.update(payload)
            else:
                s.insert_product_category(payload)
                ex_cats[payload["category_key"]] = payload
                counts["category"]["created"] += 1
        except Exception as e:
            counts["category"]["invalid"] += 1
            errors.append(f"categories[{idx}]: {e}")

    # ---------- products ----------
    for idx, raw_item in enumerate(sections["products"]):
        try:
            payload, hard, flags, text = _validate_product_payload(raw_item)
            if not payload["product_key"] and not payload["title"]:
                counts["product"]["invalid"] += 1
                errors.append(f"products[{idx}]: 缺少 product_key/title")
                continue
            status = _resolve_status(raw_item.get("status"), default_status, force_status)
            if status == "approved":
                pol = policy_mod.evaluate(text)
                if hard or pol["category"] == "block":
                    status = "pending"
                    downgraded_total += 1
                    counts["product"]["downgraded"] += 1
                    downgraded_items.append({
                        "type": "product", "key": payload["product_key"] or payload["title"],
                        "status": "pending",
                        "reason": "pii_masked" if hard else f"policy_block:{','.join(pol['matched_rules'])}",
                    })
            if status == "approved":
                # 人工/显式 approved：inferred 属性视为经审核确认
                for a in payload["attributes"].values():
                    if isinstance(a, dict) and str(a.get("status")) == "inferred":
                        a["status"] = "verified"
            payload["status"] = status
            dedupe = store_mod._sha1_text(
                f"product|{payload['category_key']}|{payload['product_key']}|{_norm(payload['title'])}"
            ) if hasattr(store_mod, "_sha1_text") else None
            existing = None
            for p in ex_products:
                if (
                    str(p.get("product_key") or "") == payload["product_key"]
                    and normalize_category_key(p.get("category_key")) == payload["category_key"]
                    and _norm(p.get("title")) == _norm(payload["title"])
                ):
                    existing = p
                    break
            if existing:
                if cp == "skip":
                    counts["product"]["duplicates"] += 1
                    conflicts.append({"type": "product", "key": payload["product_key"], "action": "skipped"})
                elif cp == "error":
                    counts["product"]["invalid"] += 1
                    conflicts.append({"type": "product", "key": payload["product_key"], "action": "conflict_rejected"})
                else:
                    s.update_product_profile(int(existing["id"]), {
                        k: v for k, v in payload.items()
                        if k not in ("product_key", "category_key", "created_at", "updated_at")
                    })
                    counts["product"]["updated"] += 1
                    conflicts.append({"type": "product", "key": payload["product_key"], "action": "updated"})
                    existing.update(payload)
            else:
                s.insert_product_profile(payload)
                ex_products.append(payload)
                counts["product"]["created"] += 1
        except Exception as e:
            counts["product"]["invalid"] += 1
            errors.append(f"products[{idx}]: {e}")

    # ---------- intents ----------
    for idx, raw_item in enumerate(sections["intents"]):
        try:
            payload, hard, flags, text = _validate_intent_payload(raw_item)
            if not payload["intent_key"]:
                counts["intent"]["invalid"] += 1
                errors.append(f"intents[{idx}]: 缺少 intent_key")
                continue
            status = _resolve_status(raw_item.get("status"), default_status, force_status)
            if status == "approved":
                pol = policy_mod.evaluate(text)
                if hard or pol["category"] == "block":
                    status = "pending"
                    downgraded_total += 1
                    counts["intent"]["downgraded"] += 1
                    downgraded_items.append({
                        "type": "intent", "key": payload["intent_key"], "status": "pending",
                        "reason": "pii_masked" if hard else f"policy_block:{','.join(pol['matched_rules'])}",
                    })
            payload["status"] = status
            existing = _intent_lookup(payload["intent_key"], payload["category_key"])
            if existing:
                if cp == "skip":
                    counts["intent"]["duplicates"] += 1
                    conflicts.append({"type": "intent", "key": payload["intent_key"], "action": "skipped"})
                elif cp == "error":
                    counts["intent"]["invalid"] += 1
                    conflicts.append({"type": "intent", "key": payload["intent_key"], "action": "conflict_rejected"})
                else:
                    s.update_corpus_intent(int(existing["id"]), {
                        k: v for k, v in payload.items() if k not in ("intent_key", "category_key")
                    } | {"intent_key": payload["intent_key"], "category_key": payload["category_key"]})
                    counts["intent"]["updated"] += 1
                    conflicts.append({"type": "intent", "key": payload["intent_key"], "action": "updated"})
                    existing.update(payload)
            else:
                s.insert_corpus_intent(payload)
                ex_intents.append(payload)
                counts["intent"]["created"] += 1
        except Exception as e:
            counts["intent"]["invalid"] += 1
            errors.append(f"intents[{idx}]: {e}")

    # ---------- pack 记录先建，entry 关联 pack_id ----------
    pack_id = s.insert_corpus_pack(
        pack_key=pack_key,
        name=str(meta.get("name") or pack_key),
        version=pack_version,
        schema_version=schema_version,
        description=str(meta.get("description") or ""),
        status="imported",
        source=str(filename or ("inline" if path is None else str(path))),
        imported_by=str(imported_by or ""),
        counts=counts,
        conflicts=conflicts,
        meta={"meta": meta},
    )

    # ---------- entries ----------
    for idx, raw_item in enumerate(sections["entries"]):
        try:
            payload, hard, flags, text = _validate_entry_payload(raw_item)
            if not payload["question_variants"]:
                counts["entry"]["invalid"] += 1
                errors.append(f"entries[{idx}]: 缺少 question_variants/question")
                continue
            if not payload["answer_playbook"].get("answer") and not payload["answer_playbook"].get("steps") and not payload["answer_playbook"].get("fallback_text"):
                counts["entry"]["invalid"] += 1
                errors.append(f"entries[{idx}]: 缺少 answer_playbook.answer/steps/fallback_text")
                continue
            status = _resolve_status(raw_item.get("status"), default_status, force_status)
            if status == "approved":
                pol = policy_mod.evaluate(text)
                if hard or pol["category"] == "block":
                    status = "pending"
                    downgraded_total += 1
                    counts["entry"]["downgraded"] += 1
                    downgraded_items.append({
                        "type": "entry", "key": payload["question_variants"][0][:40],
                        "status": "pending",
                        "reason": "pii_masked" if hard else f"policy_block:{','.join(pol['matched_rules'])}",
                    })
            payload["status"] = status
            payload["pack_id"] = pack_id
            key = store_mod.Store._entry_dedupe_key(
                payload["category_key"], payload["product_key"], payload["intent_key"],
                payload["question_variants"], payload["answer_playbook"],
            )
            existing = None
            for e in ex_entries:
                ek = store_mod.Store._entry_dedupe_key(
                    normalize_category_key(e.get("category_key")),
                    str(e.get("product_key") or ""),
                    str(e.get("intent_key") or ""),
                    list(e.get("question_variants") or []),
                    e.get("answer_playbook") or {},
                )
                if ek == key:
                    existing = e
                    break
            if existing:
                if cp == "skip":
                    counts["entry"]["duplicates"] += 1
                    conflicts.append({
                        "type": "entry", "key": payload["question_variants"][0][:40],
                        "action": "skipped",
                    })
                elif cp == "error":
                    counts["entry"]["invalid"] += 1
                    conflicts.append({
                        "type": "entry", "key": payload["question_variants"][0][:40],
                        "action": "conflict_rejected",
                    })
                else:
                    s.update_corpus_entry(int(existing["id"]), {
                        k: v for k, v in payload.items()
                        if k in (
                            "intent_key", "category_key", "product_key", "question_variants",
                            "answer_playbook", "keywords", "negative_keywords", "priority",
                            "version", "confidence", "source", "source_refs", "risk_flags", "status",
                            "data_origin", "loaded",
                        )
                    })
                    counts["entry"]["updated"] += 1
                    conflicts.append({
                        "type": "entry", "key": payload["question_variants"][0][:40],
                        "action": "updated",
                    })
                    existing.update(payload)
            else:
                s.insert_corpus_entry(payload)
                ex_entries.append(payload)
                counts["entry"]["created"] += 1
        except Exception as e:
            counts["entry"]["invalid"] += 1
            errors.append(f"entries[{idx}]: {e}")

    # 回写最终统计到 pack 记录
    try:
        s._exec(
            "UPDATE corpus_pack SET counts_json=?, conflicts_json=? WHERE id=?",
            (
                json.dumps(counts, ensure_ascii=False, default=str),
                json.dumps(conflicts, ensure_ascii=False, default=str),
                pack_id,
            ),
        )
    except Exception:
        pass

    total_created = sum(c["created"] for c in counts.values())
    total_updated = sum(c["updated"] for c in counts.values())
    total_duplicates = sum(c["duplicates"] for c in counts.values())
    total_invalid = sum(c["invalid"] for c in counts.values())
    return {
        "ok": total_invalid == 0,
        "schema_version": schema_version,
        "pack": meta,
        "pack_id": pack_id,
        "conflict_policy": cp,
        "counts": counts,
        "total_created": total_created,
        "total_updated": total_updated,
        "duplicates": total_duplicates,
        "invalid": total_invalid,
        "downgraded": downgraded_total,
        "downgraded_items": downgraded_items,
        "conflicts": conflicts,
        "errors": errors,
    }


def import_corpus_pack_file(
    path: str | Path, store: Any = None, **kwargs: Any
) -> dict[str, Any]:
    return import_corpus_pack(store, path=path, **kwargs)


__all__ = [
    "CORPUS_SCHEMA_VERSION",
    "PACK_SECTIONS",
    "build_corpus_context",
    "build_pack_dict",
    "classify_intent",
    "detect_product_context",
    "export_corpus_pack",
    "export_corpus_pack_to_file",
    "import_corpus_pack",
    "import_corpus_pack_file",
    "retrieve_corpus",
]
