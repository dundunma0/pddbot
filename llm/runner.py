"""LLM 层主入口

`bot.py` 主循环每次收到新消息走完 core/stage.py 决策后,
调用 `run_stage(stage, context, deps)`,本模块负责:
    1. 把 context 拼装成给 LLM 的初始消息
    2. 调用 stage 对应的 agent（通过 LangChain Runnable ``config["callbacks"]`` 挂载
       ``PddChatModelLogger``,记录每一跳 Chat 模型的请求/响应）
    3. 截取最终回复文本返回

Agent 路径下详细出入日志见前缀 ``[LLM回调]``；整条链路摘要见 ``[LLM交互] mode=agent summary``。
模板模式不走模型，仍仅打 ``[LLM交互] mode=template``。

bot.py 拿到回复后:
    - 走 DOM 把消息发到聊天框（已经在 send_text 工具里发过的不再重发）
    - 更新 store（last_msg_id、订单状态、card_code 等）
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from langchain_core.messages import HumanMessage
from loguru import logger

from core import stage as stage_mod
from core import store as store_mod
from tools import catalog as catalog_mod

from .agent import build_agent
from .log_format import DEFAULT_MAX_OUT, clip_llm_log
from .logging_callback import PddChatModelLogger

# 全店商品资料索引注入长度上限（超出截断，避免 token 爆炸）
_CATALOG_INDEX_MAX_CHARS = 16000

# 模板模式可用占位符
TEMPLATE_PLACEHOLDERS: dict[str, str] = {
    "customer_msg": "客户最新一条消息原文",
    "order_sn": "当前订单号(无订单为空)",
    "order_status": "订单状态文字(无订单为空)",
    "goods_name": "商品名称",
    "goods_id": "商品 ID",
    "sku_id": "SKU ID",
    "title": "资料标题(命中映射时有)",
    "share_url": "资料分享完整链接(命中映射时有)",
    "product_url": "商品/资料链接(显式配置优先,命中映射时有)",
    "description": "后台「描述」字段（未填为空；不向模板注入 share_body 首行）",
    "pwd": "网盘提取码(命中映射且链接带 pwd 时有)",
    "pan_type": "网盘类型如百度网盘/夸克网盘(据链接推断)",
    "material_message": "整段网盘分享文本(命中映射时有)",
}


def _catalog_shop_index_block() -> str | None:
    """注入全店商品映射的链接与后台描述，供咨询阶段匹配「有没有 xx 资料」等提问。

    不按当前订单过滤；每条一行并带 ``match_type``/``match_value`` 便于对照关键字/商品 ID。
    整段 share_body 永不注入（核销后发客户仍走 ``lookup_product_url`` / ``send_text``）。
    """
    try:
        raw = catalog_mod.all_items()
    except Exception as e:
        logger.warning("[LLM] 读取 catalog_item 列表失败: {}", e)
        return None
    if not raw:
        return None
    rows = sorted(
        raw,
        key=lambda x: (
            str(x.get("match_type") or ""),
            str(x.get("match_value") or ""),
        ),
    )
    lines = [
        "【店铺商品资料索引】（全店条目：类型与匹配值 + 链接 + 网盘类型 + 后台「描述」。"
        "客户问「有没有某类/某主题资料」时请在本索引中对照关键字、描述、匹配值作答；"
        "问「什么网盘」时以【店铺知识库 QA】该商品分组为准，索引网盘类型仅作 FAQ 缺失时的兜底。"
        "不包含核销专用全文 share_body，发复制话术仅在核销后走工具。）",
    ]
    for it in rows:
        ci = catalog_mod.CatalogItem(
            share_body=(it.get("share_body") or ""),
            explicit_product_url=(it.get("product_url") or "").strip(),
            explicit_description=(it.get("description") or "").strip(),
        )
        pan = ci.pan_type or "未知"
        desc = (ci.explicit_description or "").strip() or "未配置"
        mt = it.get("match_type") or ""
        mv = it.get("match_value") or ""
        # 咨询索引不展示网盘分享链接，避免核销后模型从索引抄走另一件商品的资料
        pu_raw = (ci.product_url or "").strip()
        if catalog_mod.extract_share_url(pu_raw) or catalog_mod.pan_type_from_url(pu_raw):
            pu = "(核销后按本单映射发送)"
        else:
            pu = pu_raw or "(无链接)"
        lines.append(f"- [{mt}={mv}] 链接: {pu} | 网盘: {pan} | 描述: {desc}")
    text = "\n".join(lines)
    if len(text) > _CATALOG_INDEX_MAX_CHARS:
        text = text[:_CATALOG_INDEX_MAX_CHARS] + "\n…(索引过长已截断，可在 GUI 精简映射条目)"
    return text


def _clip_history_content(content: str, *, role: str, max_chars: int = 1200) -> str:
    """截断历史单条;网盘分享保留标题+链接,避免「刚才发的」对不上。"""
    text = str(content or "")
    if len(text) <= max_chars:
        return text
    if role != "user" and catalog_mod.text_looks_like_share_delivery(text):
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        keep: list[str] = []
        link = ""
        for ln in lines:
            if catalog_mod.extract_share_url(ln) or ln.startswith("链接") or "http" in ln:
                link = ln
                break
        for ln in lines[:4]:
            if ln == link:
                continue
            keep.append(ln)
            if len(keep) >= 2:
                break
        if link:
            keep.append(link)
        clipped = "\n".join(keep) if keep else text[:max_chars]
        if len(clipped) > max_chars:
            clipped = clipped[:max_chars]
        return clipped + ("…" if len(text) > len(clipped) else "")
    return text[:max_chars] + "…"


def _build_user_message(stage: str, context: dict) -> str:
    """把业务上下文压缩成给 LLM 的一段输入。

    顺序刻意把【客户最新消息】放在最前,避免超长商品索引淹没本轮意图。
    """
    parts = []

    latest_msg = context.get("latest_message") or ""
    if latest_msg:
        parts.append(
            "【客户最新消息】(本轮必须围绕这句话作答,不要改答其它主题)\n"
            + str(latest_msg)
        )

    history = context.get("history") or []
    if history:
        # 默认取最近 30 条(与 bot.chat_history_limit 对齐);至少覆盖双边往来
        try:
            from core import settings as settings_mod

            lim = max(20, settings_mod.get_int("bot.chat_history_limit", 30))
        except Exception:
            lim = 30
        lines = []
        for h in history[-lim:]:
            role_raw = h.get("role") or ""
            role = "客户" if role_raw == "user" else "客服"
            body = _clip_history_content(
                str(h.get("content", "")),
                role=role_raw,
            )
            lines.append(f"{role}: {body}")
        parts.append(
            "【最近对话】(含客服已发出内容;若与最新消息主题冲突,以最新消息为准)\n"
            + "\n".join(lines)
        )

    try:
        order = context.get("order") if isinstance(context.get("order"), dict) else None
        og = catalog_mod.extract_order_goods(order) if order else {
            "goods_id": "", "sku_id": "", "goods_name": "",
        }
        prefer_text = " ".join(
            p for p in (
                str(context.get("latest_message") or ""),
                og.get("goods_name") or "",
            ) if p
        )
        qa_mem = store_mod.get().qa_context_block(
            prefer_goods_id=og.get("goods_id") or "",
            prefer_sku_id=og.get("sku_id") or "",
            prefer_text=prefer_text,
        )
    except Exception as e:
        logger.warning("[LLM] 读取 qa_item 知识库失败: {}", e)
        qa_mem = ""
    if qa_mem:
        parts.append("【店铺知识库 QA】\n" + qa_mem)

    # 已审核知识库（语料/行动剧本 + 商品知识）：只注入 approved；draft/pending/rejected 永不注入
    kb: dict[str, Any] = {}
    try:
        order_ctx = context.get("order") if isinstance(context.get("order"), dict) else None
        og_k = catalog_mod.extract_order_goods(order_ctx) if order_ctx else {
            "goods_id": "", "sku_id": "", "goods_name": "",
        }
        from knowledge import service as knowledge_service

        kb = knowledge_service.build_corpus_context(
            str(latest_msg or ""),
            goods_id=og_k.get("goods_id") or "",
            sku_id=og_k.get("sku_id") or "",
            store=store_mod.get(),
            order=order_ctx,
            max_items=6,
            max_chars=1800,
            origin="real", loaded_only=True, strict_intent=True,
        )
        # 通用化：按当前识别到的类别/商品/履约动态注入「当前业务规则」（数据化 policy_rule）
        try:
            from knowledge import policy as policy_mod

            det_k = (kb or {}).get("detection") or {}
            rb = policy_mod.build_rules_block(
                category_key=str(det_k.get("category_key") or ""),
                product_key=str(det_k.get("product_key") or ""),
                fulfillment=str((kb or {}).get("fulfillment") or ""),
                store=store_mod.get(),
            )
            if rb:
                parts.append(rb)
        except Exception as e:
            logger.warning("[LLM] 注入动态业务规则失败: {}", e)
        if kb and kb.get("context"):
            parts.append(kb["context"])
    except Exception as e:
        logger.warning("[LLM] 读取已审核知识库(context)失败: {}", e)

    order = context.get("order")
    legacy_digital = False
    if order:
        legacy_digital = _order_is_legacy_digital(order, kb)
    try:
        if not legacy_digital and str((kb or {}).get("fulfillment") or "").strip() == "legacy_digital_card":
            legacy_digital = True
        if not legacy_digital and re.search(
            r"网盘|卡券|卡密|核销|激活码|兑换码|提取码|课程|资料|视频|教程|字幕",
            str(latest_msg or ""), re.I,
        ):
            legacy_digital = True
    except Exception:
        pass
    # 旧商品资料索引只服务 legacy 数字履约/旧资料咨询；普通花椒/面包/电器订单不注入。
    if legacy_digital:
        idx = _catalog_shop_index_block()
        if idx:
            parts.append(idx)

    if order:
        parts.append("【当前订单上下文】\n" + json.dumps(
            _order_summary(order, legacy_ctx=legacy_digital),
            ensure_ascii=False, indent=2,
        ))
        bind = _order_deliver_bind_block(order, legacy_ctx=legacy_digital)
        if bind:
            parts.append(bind)

    extra = context.get("extra")
    if extra:
        parts.append("【附加】\n" + json.dumps(extra, ensure_ascii=False))

    return "\n\n".join(parts) if parts else "(无额外上下文)"


def _order_goods_raw(order: dict) -> dict:
    g = order.get("orderGoodsList") or {}
    if isinstance(g, list):
        g = g[0] if g else {}
    return g if isinstance(g, dict) else {}


def _order_is_legacy_digital(order: dict, kb: dict | None = None) -> bool:
    """仅当上下文明确为 legacy 数字履约（数字卡券/旧网盘资料）时返回 True。

    普通实物/服务订单（花椒、面包、电器等）不得注入核销/卡券/网盘话术。
    """
    try:
        if str((kb or {}).get("fulfillment") or "").strip() == "legacy_digital_card":
            return True
    except Exception:
        pass
    try:
        hit = catalog_mod.lookup_for_order(order)
        if not hit:
            return False
        blob = " ".join(str(x or "") for x in (
            getattr(hit, "share_url", ""),
            getattr(hit, "pan_type", ""),
            getattr(hit, "share_body", ""),
            hit.to_message() if hasattr(hit, "to_message") else "",
        ))
        return bool(re.search(
            r"pan\.baidu|pan\.quark|aliyundrive|pan\.xunlei|百度网盘|夸克网盘|阿里云盘|迅雷网盘|123云盘|网盘",
            blob, re.I,
        ))
    except Exception:
        return False


def _order_summary(order: dict, *, legacy_ctx: bool = False) -> dict:
    """从拼多多订单 raw 提取 LLM 能看懂的精炼字段。"""
    g = _order_goods_raw(order)
    og = catalog_mod.extract_order_goods(order)
    redeemed = stage_mod.is_redeemed(order)
    out = {
        "订单号": order.get("orderSn"),
        "状态": order.get("orderStatusStr"),
        "商品": og["goods_name"] or g.get("goodsName"),
        "goods_id": og["goods_id"] or g.get("goodsId"),
        "sku_id": og["sku_id"] or g.get("skuId"),
        "规格": g.get("spec"),
        "数量": g.get("goodsNumber"),
        "金额": (order.get("orderAmount") or 0) / 100,
        "下单时间": order.get("orderTime"),
        "签收时间": order.get("receiveTime"),
        "有售后": order.get("afterSalesInfo") is not None,
    }
    if legacy_ctx:
        out["已核销"] = "是" if redeemed else "否"
    if legacy_ctx and not redeemed:
        out["核销说明"] = "平台「已发货/待签收」不等于已核销；未核销严禁发网盘链接。"
    return out


def _order_deliver_bind_block(order: dict, *, legacy_ctx: bool = False) -> str | None:
    """仅 legacy 数字履约：核销发资料时钉死本单商品，禁止串链其它课。"""
    if not legacy_ctx:
        return None
    og = catalog_mod.extract_order_goods(order)
    if not (og["goods_id"] or og["goods_name"]):
        return None
    if not stage_mod.is_redeemed(order):
        return (
            "【本单未核销】平台状态「已发货，待签收」不是核销成功。"
            f"本单 goods_id={og['goods_id'] or '?'}，商品名={og['goods_name'] or '?'}。"
            "严禁把 lookup_product_url 的 message/网盘链接发给客户；"
            "请 send_card_code_guide 或请客户把卡券码发到本窗口。"
        )
    hit = catalog_mod.lookup_for_order(order)
    lines = [
        "【本单发资料约束】核销成功后只能发给【当前订单】这一件商品的资料，"
        f"goods_id={og['goods_id'] or '?'}，商品名={og['goods_name'] or '?'}。",
        "必须 lookup_product_url(goods_id=上面这个 id)；禁止把店铺索引里其它课程的网盘链接发给本单客户。",
    ]
    if hit:
        lines.append(
            f"本单命中资料标题: {(hit.title or '')[:80]} / 网盘: {hit.pan_type or '未知'}。"
            "把工具返回的 message 原样发出即可。"
        )
    else:
        lines.append("本单暂无资料映射，不要用其它商品的网盘顶替，应 escalate_to_human。")
    return "\n".join(lines)


def _build_template_vars(context: dict) -> dict[str, str]:
    """从 context 抽取模板渲染需要的字段。"""
    order = context.get("order") or {}
    og = catalog_mod.extract_order_goods(order)
    g = _order_goods_raw(order)
    goods_id = og["goods_id"] or g.get("goodsId") or ""
    sku_id = og["sku_id"] or g.get("skuId") or ""
    goods_name = og["goods_name"] or g.get("goodsName") or ""

    title = share_url = pwd = material_message = ""
    product_url = description = ""
    if goods_id or sku_id or goods_name:
        item = catalog_mod.lookup(
            goods_id=goods_id or None,
            sku_id=sku_id or None,
            goods_name=goods_name or None,
        )
        if item is not None:
            title = item.title
            share_url = item.share_url
            pwd = item.pwd
            material_message = item.to_message()
            product_url = item.product_url
            description = (item.explicit_description or "").strip()

    return {
        "customer_msg": str(context.get("latest_message") or ""),
        "order_sn": str(order.get("orderSn") or ""),
        "order_status": str(order.get("orderStatusStr") or ""),
        "goods_name": str(goods_name),
        "goods_id": str(goods_id),
        "sku_id": str(sku_id),
        "title": title,
        "share_url": share_url,
        "product_url": product_url,
        "description": description,
        "pwd": pwd,
        "material_message": material_message,
    }


def render_template(template: str, context: dict) -> str:
    """用 context 把模板里的占位符替换掉。

    占位符未提供值时替换为空串(避免 KeyError)。
    """
    vars_ = _build_template_vars(context)

    class _SafeDict(dict):
        def __missing__(self, key: str) -> str:
            return ""

    try:
        return template.format_map(_SafeDict(vars_)).strip()
    except (IndexError, ValueError) as e:
        logger.warning("[LLM] 模板渲染失败,降级原文返回: {}", e)
        return template


def _try_template_mode(stage: str, context: dict) -> str | None:
    """如果该 stage 在 stage_config 表里被配置为 template 模式,返回渲染后的文本;
    否则返回 None,让外层走 LLM。
    """
    try:
        cfg = store_mod.get().get_stage_config(stage) or {}
    except Exception as e:
        logger.warning("[LLM] 读取 stage_config 失败,降级 LLM: {}", e)
        return None

    mode = (cfg.get("mode") or "auto").lower()
    template = cfg.get("template") or ""
    if mode == "template" and template.strip():
        rendered = render_template(template, context)
        logger.debug("[LLM] stage={} 模板渲染长度={}", stage, len(rendered))
        return rendered
    return None


def run_stage(stage: str, context: dict, deps: dict, *, debug: bool = False) -> str:
    """同步入口:跑一次 stage agent,返回最终回复文本。

    内部转调 ``arun_stage``；若在已有 asyncio 事件循环的线程内调用会失败，请改用 ``arun_stage``。
    """
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(arun_stage(stage, context, deps, debug=debug))
    raise RuntimeError(
        "run_stage() 不能在已有事件循环内调用，请使用 await arun_stage(...)",
    )


async def arun_stage(stage: str, context: dict, deps: dict, *, debug: bool = False) -> str:
    """异步版本（bot 主循环用）。"""
    rendered = _try_template_mode(stage, context)
    if rendered is not None:
        uid = deps.get("uid", "")
        lm = (context.get("latest_message") or "")[:300]
        logger.info(
            "[LLM交互] mode=template stage={} uid={} dry_run={} out_chars={} latest_in_preview={!r}",
            stage,
            uid,
            deps.get("dry_run"),
            len(rendered),
            lm,
        )
        logger.info(
            "[LLM交互] rendered_reply:\n{}",
            clip_llm_log(rendered, DEFAULT_MAX_OUT),
        )
        return rendered

    t0 = time.time()
    agent = build_agent(stage, deps, debug=debug)
    user_msg = _build_user_message(stage, context)

    cb = PddChatModelLogger(stage=stage, uid=str(deps.get("uid") or ""))

    try:
        out = await agent.ainvoke(
            {"messages": [HumanMessage(content=user_msg)]},
            config={"callbacks": [cb]},
        )
    except Exception as e:
        logger.exception("[LLM] agent 异步调用失败: {}", e)
        logger.info(
            "[LLM交互] mode=agent stage={} uid={} （调用异常，仅记录组装输入）\n{}",
            stage,
            deps.get("uid"),
            clip_llm_log(user_msg, 12000),
        )
        return ""

    msgs = out.get("messages", [])
    final = ""
    for m in reversed(msgs):
        if m.__class__.__name__ == "AIMessage":
            content = getattr(m, "content", "")
            if isinstance(content, str) and content.strip():
                final = content.strip()
                break
            if isinstance(content, list):
                for seg in content:
                    if isinstance(seg, dict) and seg.get("type") == "text":
                        final = (seg.get("text") or "").strip()
                        if final:
                            break
                if final:
                    break

    elapsed = time.time() - t0
    logger.info(
        "[LLM交互] mode=agent summary stage={} uid={} dry_run={} packed_user_chars={} "
        "final_reply_chars={} elapsed={:.2f}s（每轮模型出入见 [LLM回调]）",
        stage,
        deps.get("uid"),
        deps.get("dry_run"),
        len(user_msg),
        len(final),
        elapsed,
    )
    return final
