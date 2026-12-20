"""阶段决策器 (StageMachine)

依据订单 / 会话状态 / **聊天历史** / 最新消息 决定下一步 stage。
不只看最后一条:横幅、卡密、敏感词都会结合最近多轮客户发言判断。

stage:
    S0_GREET         首次接待问候
    S1_CONSULT       咨询答疑(尚未下单)
    S2_GUIDE         已下单未核销,引导发卡密
    S3_REDEEM        收到客户卡密,准备核销
    S4_DELIVER       已核销,发资料
    S_HUMAN          转人工(售后/敏感词/链接失效)
    S_IMAGE_CODE_HINT 客户在该发卡密时发了图片(系统不识图),提示改发文字——固定模板,不经 LLM
    S_IGNORE         "客户最新消息"其实是拼多多系统横幅(非客户真实提问)——只推进游标,不回复不转人工

输入 context dict:
    uid:               str
    latest_message:    str  (本轮触发的客户消息文本,可空;图片消息时是图片 URL)
    msg_type:          int  (0=文本 1=图片,见 md/protocol.md;不传按 0 处理)
    order:             dict | None  (最新一笔订单)
    conv_state:        dict | None  (DB 里 conv_state 表的行,可能没记录)
    history:           list[{role, content}]  该 uid 最近对话(含本轮落库后的记录)
"""
from __future__ import annotations

import re
from typing import Any

# 卡密识别(D8 在 architecture §7,先用宽松规则)
CARD_CODE_PATTERNS = [
    re.compile(r"\b\d{12}\b"),
    re.compile(r"\b\d{10,18}\b"),
]

# 转人工敏感词(D2 / D3 / 投诉 等)
ESCALATE_KEYWORDS = (
    "投诉", "曝光", "12315", "差评", "315",
    "链接失效", "打不开", "下载不了", "下载不了", "没收到", "再发一份", "重发",
    "退款", "退钱", "举报",
)

# 拼多多平台系统横幅/提示/事件标记(不是客户真实提问)
PLATFORM_BANNER_PATTERNS = (
    "平台禁止售卖",
    "店铺平均人工响应时长",
    "询单转化率可能受到影响",
    "当前用户来自",  # 访客来源标记,如"[当前用户来自 商品详情页]"
    "您发送的信息可能包含违规内容",  # 商家发违规词后拼多多自己弹的提示
)

# 从历史里回看客户发言的条数上限(过长易把旧投诉/旧卡密误当成当前意图)
_RECENT_USER_LOOKBACK = 8
# 敏感词只看最近几条客户话,避免很久以前的「再发一份」拖死整条会话
_ESCALATE_USER_LOOKBACK = 3
# 隔多久没互动算「过几天又来了」(秒);之后打招呼默认按新咨询,不绑死旧单流程
_IDLE_REVISIT_SECONDS = 2 * 24 * 3600
# 隔日回访时,这些词说明客户仍在追旧单(核销/要资料),不要改判成新咨询
_OLD_ORDER_CONTINUE_HINTS = (
    "核销", "卡密", "兑换", "券码", "激活",
    "发资料", "网盘", "提取码", "资料呢", "链接呢", "怎么兑", "怎么用",
    "网址", "激活码", "发给我", "发我", "怎么看", "怎么观看", "如何观看",
    "怎么下载", "如何下载", "观看视频", "看视频",
)

# 本轮像在问商品/资料本身(体积、格式等),即使有未核销订单也不要抢发引导图或重提卡密
_PRODUCT_QUESTION_HINTS = (
    "多大", "多少g", "多少G", "几g", "几G", "体积",
    "什么格式", "啥格式", "哪种格式",
    "有没有", "包含什么", "有哪些内容", "多久", "更新吗",
    "怎么学", "适合零基础", "难度",
)


def is_platform_banner(text: str) -> bool:
    """粗判文本是不是拼多多自己的系统横幅文案。"""
    if not text:
        return False
    return any(p in text for p in PLATFORM_BANNER_PATTERNS)


def detect_card_code(text: str) -> str | None:
    if not text:
        return None
    text = text.strip()
    for p in CARD_CODE_PATTERNS:
        m = p.search(text)
        if m:
            return m.group(0)
    return None


def has_escalate_keyword(text: str) -> str | None:
    """命中返回触发的关键词,未命中返回 None"""
    if not text:
        return None
    for kw in ESCALATE_KEYWORDS:
        if kw in text:
            return kw
    return None


def has_after_sales(order: dict | None) -> bool:
    """D3:售后单或赔付单存在 → 转人工"""
    if not order:
        return False
    if order.get("afterSalesInfo") is not None:
        return True
    comp = order.get("compensateInfo") or {}
    if isinstance(comp, dict) and comp.get("status"):
        return True
    return False


def is_redeemed(order: dict | None) -> bool:
    """订单是否已核销 (S4 的判据)。

    注意:不能简单用 "核销" 关键词,因为 "待核销" 也含 "核销"。
    用更精确的成品状态。

    拼多多 ``userAllOrder`` 在卡券核销后仍常为「已发货,待签收」,
    因此 **必须以本地 ``order_state.redeemed_at`` 为准**
    (由 ``submit_card_code`` 成功后写入)。
    """
    if not order:
        return False
    sn = str(order.get("orderSn") or "").strip()
    if sn:
        try:
            from core import store as store_mod

            if store_mod.get().is_order_redeemed(sn):
                return True
        except Exception:
            pass
    status = (order.get("orderStatusStr") or "").strip()
    REDEEMED_STATUSES = (
        "已核销", "核销成功", "已使用", "已完成", "已收货", "交易成功",
    )
    if any(s in status for s in REDEEMED_STATUSES):
        return True
    # 有核销门店信息一般表示已核销
    if order.get("storeId") or order.get("storeName"):
        return True
    return False


def may_send_share_payload(deps: dict[str, Any] | None) -> bool:
    """本轮是否允许把网盘分享链接/发货全文发给客户。

    仅当本轮核销成功、当前就是发资料阶段、或本地已标记该单已核销。
    拼多多「已发货，待签收」不算核销。
    """
    d = deps or {}
    if d.get("_redeem_success"):
        return True
    if str(d.get("stage") or "") == "S4_DELIVER":
        return True
    return is_redeemed(d.get("order") if isinstance(d.get("order"), dict) else None)


def _history_rows(context: dict[str, Any]) -> list[dict[str, Any]]:
    hist = context.get("history")
    if isinstance(hist, list):
        return [h for h in hist if isinstance(h, dict)]
    return []


def _recent_user_texts(
    history: list[dict[str, Any]],
    *,
    latest: str = "",
    limit: int = _RECENT_USER_LOOKBACK,
) -> list[str]:
    """从历史取出最近若干条「真实客户发言」(跳过平台横幅)。

    若 history 为空但有 latest,则退回 [latest](非横幅时)。
    顺序:旧 → 新。
    """
    out: list[str] = []
    for h in history:
        if (h.get("role") or "") != "user":
            continue
        c = str(h.get("content") or "").strip()
        if not c or is_platform_banner(c):
            continue
        out.append(c)
    if not out:
        latest = (latest or "").strip()
        if latest and not is_platform_banner(latest):
            out.append(latest)
    if limit > 0 and len(out) > limit:
        out = out[-limit:]
    return out


def _find_pending_card_code(user_texts: list[str]) -> str | None:
    """在最近客户发言里找尚未核销成功的卡密(新→旧优先)。

    已成功核销、或已提交失败的码都跳过——失败码再进 S3 只会反复打开核销页。
    """
    try:
        from core import store as store_mod

        st = store_mod.get()
    except Exception:
        st = None

    for text in reversed(user_texts):
        code = detect_card_code(text)
        if not code:
            continue
        if st is not None:
            try:
                if st.is_code_redeemed(code):
                    continue
                if st.is_code_failed(code):
                    continue
            except Exception:
                pass
        return code
    return None


def _find_escalate_in_recent(user_texts: list[str]) -> str | None:
    """只在最近几条客户话里找敏感词(避免旧投诉永久锁死会话)。"""
    window = user_texts[-_ESCALATE_USER_LOOKBACK:] if user_texts else []
    for text in reversed(window):
        kw = has_escalate_keyword(text)
        if kw:
            return kw
    return None


def _coerce_unix_seconds(raw: Any) -> int | None:
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    # 拼多多 orderTime 常见毫秒
    if v > 10_000_000_000:
        v //= 1000
    return v


def _is_idle_revisit(conv: dict | None, order: dict | None) -> bool:
    """上次互动(或下单)已超过阈值,视为「过几天又来了」。"""
    import time as _time

    now = int(_time.time())
    anchor: int | None = None
    if isinstance(conv, dict):
        anchor = _coerce_unix_seconds(conv.get("last_active_ts"))
    if anchor is None and isinstance(order, dict):
        anchor = _coerce_unix_seconds(order.get("orderTime") or order.get("confirmTime"))
    if anchor is None:
        return False
    return (now - anchor) >= _IDLE_REVISIT_SECONDS


def _continues_old_order(text: str) -> bool:
    """当前话术是否仍在追旧单(核销/要资料),而非新开一单的闲聊/咨询。"""
    t = (text or "").strip()
    if not t:
        return False
    if detect_card_code(t):
        return True
    return any(h in t for h in _OLD_ORDER_CONTINUE_HINTS)


# 客户纯确认/客套,不是新问题也不是卡密
_SHORT_ACK_RE = re.compile(
    r"^(好的?|好哒|好滴|好嘞|嗯+|哦+|噢+|谢谢了?|感谢|收到|明白|知道了|"
    r"ok|okay|thanks|thx|辛苦了|谢谢你)[!！.。~～😊👍]*$",
    re.IGNORECASE,
)


def is_short_ack(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 12:
        return False
    return bool(_SHORT_ACK_RE.match(t))


_PURCHASE_ANNOUNCE_RE = re.compile(
    r"(买完了|买好了|已下单|下单了|付款了|付完了|已付款|拍下了|拍好了|"
    r"已经买|刚买|我买了|买了啊|买了哦|买了啦)",
)


def is_purchase_announcement(text: str) -> bool:
    """客户表示已拍下/已付款，但未必已发卡密。"""
    t = (text or "").strip()
    if not t or len(t) > 40:
        return False
    if detect_card_code(t):
        return False
    return bool(_PURCHASE_ANNOUNCE_RE.search(t))


# 客户在催发货/要访问方式（常把卡券码叫成「激活码」）
_ASKING_DELIVERY_RE = re.compile(
    r"(网址|链接|激活码|提取码|发资料|资料呢|链接呢|"
    r"发给我|发我一下|发一下|怎么看|怎么观看|如何观看|"
    r"怎么下载|如何下载|下载哪个|观看视频|看视频|"
    r"核销码发|把码发|把链接|把网址)",
)


def is_asking_for_delivery(text: str) -> bool:
    """客户在要网盘链接/激活码/观看或下载方式（不等于已发卡密）。

    已下单未核销时应用引导发卡密/教程图，禁止空回「收到啦」。
    """
    t = (text or "").strip()
    if not t or len(t) > 80:
        return False
    if detect_card_code(t):
        return False
    # 纯问网盘类型不算催发货（由 consult_fact_reply 答「哪家网盘」）
    pan_only = any(
        k in t for k in ("什么网盘", "哪个网盘", "哪种网盘", "是网盘吗", "网盘发货吗")
    )
    delivery_verbs = any(
        k in t for k in ("发给我", "发我", "链接", "网址", "激活码", "怎么看", "下载")
    )
    if pan_only and not delivery_verbs:
        return False
    return bool(_ASKING_DELIVERY_RE.search(t))


def _history_already_sent_materials(history: list[dict[str, Any]]) -> bool:
    """最近客服气泡里是否已发过网盘/资料链接(兜底本地 delivered 标记丢失)。"""
    from tools import catalog as catalog_mod

    for h in history[-12:]:
        role = h.get("role") or ""
        if role not in ("mall_cs", "assistant", "cs"):
            continue
        if catalog_mod.text_looks_like_share_delivery(str(h.get("content") or "")):
            return True
    return False


def _order_done_locally(order: dict | None, history: list[dict[str, Any]]) -> bool:
    """该单是否已核销且资料已发出(库标记或历史已有网盘链接)。"""
    if _history_already_sent_materials(history):
        return True
    sn = str((order or {}).get("orderSn") or "").strip()
    if not sn:
        return False
    try:
        from core import store as store_mod

        st = store_mod.get()
        return bool(st.is_order_redeemed(sn) and st.is_order_delivered(sn))
    except Exception:
        return False


def _looks_like_product_question(text: str) -> bool:
    """本轮是在问资料/商品本身(体积、格式等),不是在交卡密或催发货。"""
    t = (text or "").strip()
    if not t or detect_card_code(t):
        return False
    # 追核销/要链接的口径走旧单,不算普通商品问答
    if any(h in t for h in _OLD_ORDER_CONTINUE_HINTS):
        return False
    return any(h in t for h in _PRODUCT_QUESTION_HINTS)


def _recent_continues_old_order(user_texts: list[str]) -> bool:
    window = user_texts[-3:] if user_texts else []
    return any(_continues_old_order(t) for t in window)


def evaluate_policy_for_context(context: dict[str, Any]) -> dict[str, Any] | None:
    """用最近客户真实发言 + 订单评估电商边界策略（knowledge.policy）。

    仅返回结构化策略结果；导入/计算失败时返回 None，不阻断既有 stage 流程。
    """
    try:
        from knowledge import policy as policy_mod
    except Exception:
        return None
    latest = (context.get("latest_message") or "").strip()
    order = context.get("order") if isinstance(context.get("order"), dict) else None
    history = _history_rows(context)
    user_texts = _recent_user_texts(history, latest=latest)
    window = user_texts[-_ESCALATE_USER_LOOKBACK:] if user_texts else []
    combined = "\n".join(t for t in window if t)
    if not combined:
        return None
    redeemed: bool | None = None
    if order is not None:
        try:
            redeemed = bool(is_redeemed(order))
        except Exception:
            redeemed = None
    store = None
    try:
        from core import store as store_mod

        store = store_mod._default
    except Exception:
        store = None
    category_key = ""
    product_key = ""
    fulfillment = ""
    if store is not None:
        try:
            from knowledge import corpus as corpus_mod

            det = corpus_mod.detect_product_context(
                combined, "", "", order=order, store=store, include_pending=False
            )
            if det.get("identified") and not det.get("ambiguous"):
                category_key = str(det.get("category_key") or "")
                product_key = str(det.get("product_key") or "")
        except Exception:
            pass
        try:
            fulfillment = policy_mod.resolve_fulfillment(
                combined, order=order, category_key=category_key,
                product_key=product_key, store=store,
            )
        except Exception:
            fulfillment = ""
    try:
        return policy_mod.evaluate(
            combined, order=order, redeemed=redeemed, fulfillment=fulfillment,
            category_key=category_key, product_key=product_key, store=store,
        )
    except Exception:
        return None


def _policy_handoff_reason(policy: dict[str, Any] | None) -> str | None:
    """边界策略需要强制转人工/阻断自动发送时返回 reason，否则 None。"""
    if not isinstance(policy, dict):
        return None
    try:
        from knowledge import policy as policy_mod

        need = policy_mod.policy_requires_handoff(policy)
    except Exception:
        need = bool(policy.get("requires_handoff"))
    if not need:
        return None
    rules = ",".join(str(r) for r in (policy.get("matched_rules") or []))
    cat = policy.get("handoff_category") or policy.get("category") or "escalate"
    titles = "；".join(str(t) for t in (policy.get("titles") or [])[:3])
    return f"边界策略[{cat}]:{rules} {titles}".strip()


def decide(context: dict[str, Any]) -> tuple[str, str]:
    """主决策入口。

    ``bot.unified_agent=true``(默认)时仅薄护栏,其余交 UNIFIED Agent;
    ``false`` 时走旧分 stage 规则(回滚用)。
    """
    try:
        from core import settings as settings_mod

        unified = settings_mod.get_bool("bot.unified_agent", True)
    except Exception:
        unified = True

    if unified:
        return _decide_thin_rails(context)
    return _decide_legacy_stages(context)


def _decide_thin_rails(context: dict[str, Any]) -> tuple[str, str]:
    """薄护栏:横幅忽略 / 敏感与售后转人工;其余一律 UNIFIED。
    客户真实发言禁止 S_IGNORE——最新一条是买家就必须回复。
    """
    latest = (context.get("latest_message") or "").strip()
    order = context.get("order")
    history = _history_rows(context)
    user_texts = _recent_user_texts(history, latest=latest)
    effective = user_texts[-1] if user_texts else ""
    focus_text = effective if is_platform_banner(latest) else (latest or effective)

    if is_platform_banner(latest) and not user_texts:
        return ("S_IGNORE", "客户最新消息疑似平台系统横幅,且历史无真实客户发言,忽略")

    # 边界策略（确定性、不可被 LLM 覆盖）：review/escalate/block 一律转人工（不自动发送模型内容）
    policy = evaluate_policy_for_context(context)
    if policy is not None:
        try:
            context["policy"] = policy
            context["policy_requires_handoff"] = bool(policy.get("requires_handoff"))
        except Exception:
            pass
    _preason = _policy_handoff_reason(policy)
    if _preason:
        return ("S_HUMAN", _preason)

    kw = _find_escalate_in_recent(user_texts)
    if kw:
        return ("S_HUMAN", f"最近客户发言敏感词命中:{kw}")

    if has_after_sales(order):
        return ("S_HUMAN", "订单存在售后/赔付")

    # 资料已发完后的「好的/谢谢」也交 UNIFIED,由模型回一句收尾(欢迎下次光临等);
    # 不再 S_IGNORE——忽略会导致红点不消、空转刷待办,且客户得不到礼貌收尾。

    return ("UNIFIED", "薄护栏通过,交统一 Agent 自选工具或回复")


def _decide_legacy_stages(context: dict[str, Any]) -> tuple[str, str]:
    """旧分 stage 决策(bot.unified_agent=false 时回滚)。"""
    latest = (context.get("latest_message") or "").strip()
    order = context.get("order")
    conv = context.get("conv_state")
    history = _history_rows(context)
    user_texts = _recent_user_texts(history, latest=latest)
    effective = user_texts[-1] if user_texts else ""
    idle = _is_idle_revisit(conv, order)
    chase_old = _recent_continues_old_order(user_texts)

    # 本轮触发文案是横幅,且历史里也没有真实客户话 → 忽略
    if is_platform_banner(latest) and not user_texts:
        return ("S_IGNORE", "客户最新消息疑似平台系统横幅,且历史无真实客户发言,忽略")

    # 边界策略（与薄护栏一致：review/escalate/block → 转人工）
    policy = evaluate_policy_for_context(context)
    if policy is not None:
        try:
            context["policy"] = policy
            context["policy_requires_handoff"] = bool(policy.get("requires_handoff"))
        except Exception:
            pass
    _preason = _policy_handoff_reason(policy)
    if _preason:
        return ("S_HUMAN", _preason)

    # D2: 最近客户发言里的敏感词 → 转人工
    kw = _find_escalate_in_recent(user_texts)
    if kw:
        return ("S_HUMAN", f"最近客户发言敏感词命中:{kw}")

    # D3: 有售后单/赔付 → 转人工
    if has_after_sales(order):
        return ("S_HUMAN", "订单存在售后/赔付")

    # D4: 首次接待 → S0
    if conv is None or not conv.get("last_msg_id"):
        return ("S0_GREET", "首次接待")

    # 没订单 → S1 咨询
    if not order:
        return ("S1_CONSULT", "无订单,走咨询答疑")

    sn = str(order.get("orderSn") or "").strip()
    focus_text = effective if is_platform_banner(latest) else (latest or effective)

    # 资料已经发过(库标记或历史里有网盘链接):客户回「好的」也要答疑收尾,不要忽略
    if _order_done_locally(order, history):
        return ("S1_CONSULT", "订单资料已发出过,答疑/收尾接待(不再引导核销)")

    # 已核销且资料已发过 → 当普通咨询 (避免重复发网盘整段)
    if sn:
        try:
            from core import store as store_mod

            st = store_mod.get()
            if st.is_order_redeemed(sn) and st.is_order_delivered(sn):
                return ("S1_CONSULT", "订单已核销且已发过资料,答疑接待")
        except Exception:
            pass

    # S3 仅当「本轮真实客户话」里带待核销卡密。
    # 禁止用历史里的旧码把后续普通提问(如「资料有多大」)再次拉进核销——
    # 否则会反复 submit 旧码并回「码不对」,答非所问。
    # 若本轮触发文案是平台横幅,则看最近一条真实客户话。
    code_now = detect_card_code(focus_text)
    if code_now:
        skip = False
        try:
            from core import store as store_mod

            st = store_mod.get()
            if st.is_code_redeemed(code_now):
                skip = True
            elif st.is_code_failed(code_now):
                return (
                    "S1_CONSULT",
                    f"本轮卡密 {code_now} 已核销失败过,请客户核对/换码(不再打开核销页)",
                )
        except Exception:
            pass
        if not skip:
            where = "本轮消息" if detect_card_code(latest) == code_now else "横幅下沿用最近客户卡密"
            return ("S3_REDEEM", f"{where}检测到待核销卡密,走核销")

    # 已核销未发资料 → 通常 S4; 隔几天回来打招呼/问新东西且未追旧资料 → 新咨询
    if is_redeemed(order):
        if idle and not chase_old:
            return ("S1_CONSULT", "隔日回访且未追旧单资料,按新咨询接待")
        # 历史已有网盘则不再重发
        if _history_already_sent_materials(history):
            return ("S1_CONSULT", "已核销且历史已发过网盘,答疑接待")
        return ("S4_DELIVER", "订单已核销,发资料")

    # 有未核销订单,本轮是图片且本轮文字焦点也没有卡密 → 提示改发文字
    msg_type = context.get("msg_type") or 0
    if msg_type == 1 and not code_now:
        return ("S_IMAGE_CODE_HINT", "客户发的是图片非文字卡密,提示改发文字")

    # 隔几天又来打招呼/咨询新品,旧单未核销也不要硬推引导图
    if idle and not chase_old:
        return ("S1_CONSULT", "隔日回访打招呼/新咨询,不按旧单继续引导核销")

    # 本轮在问资料本身(多大/格式等) → 答疑,不要发引导图或扯旧卡密
    if _looks_like_product_question(focus_text):
        return ("S1_CONSULT", "本轮是商品/资料咨询,优先答疑(不抢发核销引导)")

    # 纯确认但资料还没走完 → 简短答疑,不要突然甩核销步骤图
    if is_short_ack(focus_text):
        return ("S1_CONSULT", "客户简短确认,不发核销引导图")

    # 已下单未核销,但这单的引导图已经发过 → 转普通咨询
    if sn:
        try:
            from core import store as store_mod

            if store_mod.get().is_guide_sent(sn):
                return ("S1_CONSULT", "已下单未核销但引导图已发过,转答疑")
        except Exception:
            pass

    # 已下单未核销且本轮没发卡密、引导图还没发过 → S2 引导
    hist_n = len(history)
    user_n = len(user_texts)
    return (
        "S2_GUIDE",
        f"已下单未核销,引导发卡密(历史{hist_n}条/客户发言{user_n}条)",
    )


# ---------- 工作流 v2 场景路由适配（task-9；不改变旧 decide(context) 返回） ----------
def scene_plan(context: dict[str, Any]) -> dict[str, Any]:
    """基于当前 context 给出「场景(售前/售中/售后)+旧 stage 映射」计划（确定性优先）。

    仅追加能力，旧 ``decide(context)`` 行为与返回值保持不变。context 可含 order/
    latest_message/policy/detection/intent_key/redeemed；未提供 detection 时用
    knowledge.corpus.detect_product_context 只读补一次（store 可用时）。
    """
    from knowledge import scenes as scenes_mod

    ctx = context if isinstance(context, dict) else {}
    text = "\n".join(str(x) for x in (
        [ctx.get("latest_message") or ""] + (ctx.get("history") or [])[-3:]
    ))
    det = ctx.get("detection") if isinstance(ctx.get("detection"), dict) else {}
    intent_key = str(ctx.get("intent_key") or "")
    store = None
    try:
        from core import store as store_mod

        store = store_mod._default
    except Exception:
        store = None
    if (not det or not intent_key) and store is not None:
        try:
            from knowledge import corpus as corpus_mod

            if not det:
                det = corpus_mod.detect_product_context(
                    str(ctx.get("latest_message") or ""), "", "",
                    order=ctx.get("order"), store=store, include_pending=False,
                )
            if not intent_key:
                intent_key = str((corpus_mod.classify_intent(str(ctx.get("latest_message") or ""), store=store) or {}).get("intent_key") or "")
        except Exception:
            pass
    pol = ctx.get("policy") if isinstance(ctx.get("policy"), dict) else None
    redeemed = ctx.get("redeemed")
    info = scenes_mod.route_scene(
        str(ctx.get("latest_message") or ""), order=ctx.get("order"), policy=pol,
        detection=det, intent_key=intent_key, redeemed=redeemed,
    )
    stage = scenes_mod.stage_for_scene(
        info["scene"], order=ctx.get("order"), redeemed=info.get("redeemed"),
        text=str(ctx.get("latest_message") or ""), intent_key=intent_key,
    )
    return {"scene": info["scene"], "scene_label": info["scene_label"], "stage": stage,
            "confidence": info["confidence"], "reasons": info["reasons"], "intent_key": intent_key}


def decide_with_plan(context: dict[str, Any]) -> dict[str, Any]:
    """v2 兼容入口：旧 decide 结果 + 场景计划/策略（旧调用方可不使用）。"""
    st, reason = decide(context)
    plan = scene_plan(context)
    return {
        "stage": st, "reason": reason, "scene": plan["scene"], "scene_plan": plan,
        "policy": context.get("policy") if isinstance(context, dict) else None,
    }
