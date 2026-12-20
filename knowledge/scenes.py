"""意图场景路由（售前/售中/售后）与旧 stage 映射。

场景 → stage（旧 stage.decide 兼容）：
    presale   → "S1_CONSULT"（统一 Agent 模式下仍走 UNIFIED，但场景写入 context）
    insale    → "S2_GUIDE" / "S3_REDEEM" / "S4_DELIVER"（按订单/核销/消息判断）
    aftersale → "S_HUMAN"
场景路由使用确定性规则优先（订单状态/售后/核销/意图/商品识别）；LLM 仅可作辅助建议。
"""
from __future__ import annotations

import re
from typing import Any

SCENES = ("presale", "insale", "aftersale")
SCENE_LABELS = {"presale": "售前", "insale": "售中", "aftersale": "售后", "unknown": "未知"}
SCENE_TO_STAGE = {
    "presale": "S1_CONSULT",
    "insale": "S2_GUIDE",
    "aftersale": "S_HUMAN",
}

_AFTERSALE_RE = re.compile(
    r"退款|退钱|退货|换货|售后|投诉|差评|举报|赔偿|赔付|补偿|发票|开票|保修|质保|维修|"
    r"坏了|不工作|不加热|不制冷|不制热|漏电|漏光|冒烟|起火|触电|发霉|霉变|过期|临期|"
    r"变质|吃坏|拉肚子|过敏|没收到|未收到|失效|打不开|下载不了|播放不了|重发|缺件|少发|漏发|"
    r"12315|315|起诉|律师|消协"
)
_INSALE_RE = re.compile(
    r"核销|卡密|卡券|兑换码|激活码|发货|物流|快递|到哪了|到哪|签收|订单|买完了|已付款|已下单|"
    r"付款了|怎么用|怎么激活|查单|运单|配送|催发货|什么时候到|多久到|收到货"
)
_PRESALE_RE = re.compile(
    r"多少钱|价格|优惠|便宜|有没有|有卖|怎么选|区别|推荐|适合|参数|功率|电压|产地|配料|"
    r"保质期|储存|保存|规格|净含量|材质|型号|保修吗|好用吗|好吃吗|麻度|口感|怎么买|下单"
)
_SHIPPED_RE = re.compile(r"已发货|待签收|运输中|派送中|待收货|已揽收")
_REDEEMED_RE = re.compile(r"已核销|核销成功|已发货|已完成")


def _is_redeemed(order: dict[str, Any] | None) -> bool:
    if not isinstance(order, dict):
        return False
    try:
        from core import stage as stage_mod

        return bool(stage_mod.is_redeemed(order))
    except Exception:
        return False


def route_scene(
    text: str,
    *,
    order: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    detection: dict[str, Any] | None = None,
    intent_key: str = "",
    redeemed: bool | None = None,
    has_order: bool | None = None,
) -> dict[str, Any]:
    """确定性场景路由。返回 {scene,label,stage,confidence,reasons,order_present,redeemed}。"""
    t = str(text or "").strip()
    pol = policy if isinstance(policy, dict) else {}
    det = detection if isinstance(detection, dict) else {}
    reasons: list[str] = []
    order_present = bool(order) if has_order is None else bool(has_order)
    is_red = _is_redeemed(order) if redeemed is None else bool(redeemed)
    labels = SCENE_LABELS

    # 1) 硬边界/售后意图优先
    pol_cat = str(pol.get("category") or "")
    if pol_cat in ("escalate", "block") or pol.get("requires_handoff"):
        reasons.append(f"边界策略 {pol_cat} → 售后/人工")
        return _out("aftersale", 0.98, reasons, order_present, is_red)
    if isinstance(order, dict):
        if order.get("afterSalesInfo") is not None:
            reasons.append("订单 afterSalesInfo 存在")
            return _out("aftersale", 0.98, reasons, order_present, is_red)
        comp = order.get("compensateInfo") or {}
        if isinstance(comp, dict) and comp.get("status"):
            reasons.append("订单赔付信息存在")
            return _out("aftersale", 0.98, reasons, order_present, is_red)
    if intent_key in ("after_sales", "invoice", "complaint"):
        reasons.append(f"意图 {intent_key} 属售后")
        return _out("aftersale", 0.95, reasons, order_present, is_red)
    if _AFTERSALE_RE.search(t):
        reasons.append("消息命中售后/投诉/食品或电器安全词")
        return _out("aftersale", 0.93, reasons, order_present, is_red)

    # 2) 已下单/履约相关 → 售中
    if order_present:
        st = str(
            (order or {}).get("orderStatusStr")
            or (order or {}).get("orderStatus")
            or (order or {}).get("status")
            or ""
        )
        if _INSALE_RE.search(t) or _SHIPPED_RE.search(st) or is_red:
            reasons.append("存在订单且消息/状态涉及履约（售中）")
            return _out("insale", 0.9, reasons, order_present, is_red)
        # 已有订单但只是商品参数问答：按售中（按该订单商品知识回答）
        if _PRESALE_RE.search(t) or det.get("identified"):
            reasons.append("已有订单的商品咨询 → 售中（按订单商品检索）")
            return _out("insale", 0.8, reasons, order_present, is_red)

    # 3) 售前咨询
    if _PRESALE_RE.search(t) or det.get("identified") or intent_key in (
        "price", "availability", "size", "format", "subtitle", "origin", "ingredients",
        "shelf_life", "storage", "allergens", "flavor", "power", "voltage", "warranty",
        "installation", "material", "spec", "compatibility", "max_load", "delivery_time",
    ):
        if _INSALE_RE.search(t):
            reasons.append("消息含履约/核销词但无订单 → 售中引导")
            return _out("insale", 0.65, reasons, order_present, is_red)
        reasons.append("商品事实/购买前咨询 → 售前")
        return _out("presale", 0.8 if det.get("identified") else 0.6, reasons, order_present, is_red)

    # 4) 明确履约问句但无订单 → 指导/售中
    if _INSALE_RE.search(t):
        reasons.append("履约/核销相关问句 → 售中引导")
        return _out("insale", 0.6, reasons, order_present, is_red)

    reasons.append("未命中明确场景词 → presale 默认（低置信）")
    return _out("presale", 0.45, reasons, order_present, is_red)


def _out(scene: str, conf: float, reasons: list[str], order_present: bool, redeemed: bool) -> dict[str, Any]:
    return {
        "scene": scene,
        "scene_label": SCENE_LABELS.get(scene, scene),
        "stage": SCENE_TO_STAGE.get(scene, "S1_CONSULT"),
        "confidence": round(float(conf), 2),
        "reasons": list(reasons),
        "order_present": order_present,
        "redeemed": redeemed,
    }


# 别名（任务文档里可能写作 classify_scene / detect_scene）
classify_scene = route_scene
detect_scene = route_scene


def stage_for_scene(
    scene: str,
    *,
    order: dict[str, Any] | None = None,
    redeemed: bool | None = None,
    text: str = "",
    intent_key: str = "",
) -> str:
    """场景 → 旧 stage 名（供兼容层/摘要/工具授权使用）。

    售中细分：需要核销码 → S3_REDEEM；已核销/催发货/问交付 → S4_DELIVER；其他 → S2_GUIDE。
    """
    sc = str(scene or "").strip().lower()
    if sc == "aftersale":
        return "S_HUMAN"
    if sc == "presale" or sc not in SCENES:
        return "S1_CONSULT"
    # insale
    t = str(text or "")
    is_red = _is_redeemed(order) if redeemed is None else bool(redeemed)
    if is_red:
        return "S4_DELIVER"
    if re.search(r"卡密|卡券|核销|兑换码|激活码", t) and (intent_key in ("redeem_guide", "") or intent_key == "redeem_guide"):
        return "S3_REDEEM"
    return "S2_GUIDE"


__all__ = [
    "SCENES",
    "SCENE_LABELS",
    "SCENE_TO_STAGE",
    "classify_scene",
    "detect_scene",
    "route_scene",
    "stage_for_scene",
]
