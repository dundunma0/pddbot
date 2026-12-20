"""把 tools/* 包装成 LangChain @tool

设计要点:
    - 用 closure 模式：make_stage_tools(stage, deps) 返回该 stage 允许的工具列表
    - deps 需含 ``page``(Playwright async Page)、``store``、``uid``、``dry_run``、``stage``
      —— ``bot._process_chat_msg`` 已传入当前会话的 ``page``（无 page 时走日志 stub）
    - 需要 DOM 的工具为 **async** ``@tool``（与 agent ``ainvoke`` 配合）；纯逻辑工具可为同步

运行时依赖 deps 期望的 keys：
    store        : core.store.Store      —— 必须
    page         : playwright Page       —— 有则真实发消息/核销；无则 stub
    uid          : 当前会话客户 uid       —— 必须
    dry_run      : bool                   —— 干跑时不操作页面
    stage        : str                    —— 当前 stage（写 action_log 用）

    内部由工具回写（勿在业务里手动设）:
    _chat_sent_via_tool : 若 send_text / send_card_code_guide 已成功向会话发过 DOM 消息,
                          bot 将不再把模型尾部的 reply_text 再发一遍,避免重复。
    _send_text_parts     : send_text 多次调用时先追加到此列表,由 bot 在 LLM 回合结束后合并为一条发出。
"""
from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from loguru import logger

from core import stage as stage_mod
from tools import catalog as catalog_mod

_UNREDEEMED_SHARE_BLOCK = (
    "blocked: 订单尚未核销，禁止发送网盘链接。"
    "请改用 send_card_code_guide 引导客户发卡密，"
    "或先调用 submit_card_code 成功后再发资料。"
    "平台「已发货，待签收」不等于已核销。"
)


def _dom_stub(deps: dict) -> bool:
    """无 Playwright page 或干跑：不执行真实 DOM。"""
    return deps.get("dry_run", False) or deps.get("page") is None


def _test_mode_blocked(deps: dict, action: str) -> bool:
    """测试会话隔离二次门禁：工具动作（发送/核销/查资料/转人工）前校验。"""
    uid = str(deps.get("uid") or "")
    if not uid:
        return False
    try:
        from knowledge import pipeline as pipeline_mod

        return pipeline_mod.test_mode_denies(uid, action)
    except Exception:
        return False


def _note_chat_sent_via_tool(deps: dict) -> None:
    """本轮已有工具向当前会话发过 DOM 消息：bot 结尾不要再 send_chat_message(reply_text)。"""
    deps["_chat_sent_via_tool"] = True


def _log_action(deps: dict, tool_name: str, payload: Any,
                success: bool, err: str | None = None) -> None:
    store = deps.get("store")
    if store is None:
        return
    try:
        store.log_action(
            uid=deps.get("uid", ""),
            stage=deps.get("stage", ""),
            tool=tool_name,
            payload=payload,
            success=success,
            error_msg=err,
        )
    except Exception as e:
        logger.warning("写 action_log 失败: {}", e)


# =============================================================
# 工具工厂（按 stage 返回不同子集）
# =============================================================

def make_stage_tools(stage: str, deps: dict) -> list:
    """根据 stage 返回这一阶段允许的工具列表。"""
    common = [_make_send_text(deps), _make_escalate_to_human(deps)]
    # 通用实物/服务履约（fulfillment 明确非 legacy）不暴露卡券/核销/网盘资料工具；
    # 旧路径未设置 fulfillment（空）保持既有工具集合，兼容旧 smoke 与旧库。
    fulfillment = str(deps.get("fulfillment") or "")
    legacy_ok = fulfillment in ("", "legacy_digital_card")

    if stage == "UNIFIED":
        if not legacy_ok:
            return common
        return [
            _make_send_text(deps),
            _make_send_card_code_guide(deps),
            _make_submit_card_code(deps),
            _make_lookup_product_url(deps),
            _make_escalate_to_human(deps),
        ]
    if stage == "S0_GREET":
        return common
    if stage == "S1_CONSULT":
        return common
    if stage == "S2_GUIDE":
        if not legacy_ok:
            return common
        return [_make_send_card_code_guide(deps)] + common
    if stage == "S3_REDEEM":
        if not legacy_ok:
            return common
        return [_make_submit_card_code(deps)] + common
    if stage == "S4_DELIVER":
        if not legacy_ok:
            return common
        return [_make_lookup_product_url(deps)] + common

    return common


# =============================================================
# 各工具的 closure 构造
# =============================================================

def _make_send_text(deps: dict):
    @tool
    async def send_text(text: str) -> str:
        """主动发送一段文字给【当前会话客户】。

        可在一轮对话中多次调用；正文会在该轮 LLM 结束后由 bot **合并为一条消息**发出，
        避免会话里出现多条气泡。建议将完整答复写在一次调用里。
        网盘分享链接仅在订单已核销后才允许发送。

        参数:
            text: 要发送的文本（≤ 2000 字）
        返回:
            "ok" 或错误描述
        """
        uid = deps.get("uid", "")
        if _test_mode_blocked(deps, "tool:send_text"):
            return "test_mode_blocked: 该 UID 不在测试名单，已跳过发送"
        chunk = (text or "").strip()
        if not chunk:
            return "empty_text"
        if catalog_mod.text_contains_share_payload(chunk) and not stage_mod.may_send_share_payload(deps):
            deps["_blocked_unredeemed_share"] = True
            logger.warning(
                "[send_text] 未核销拦截网盘话术 uid={} preview={!r}",
                uid,
                chunk[:80],
            )
            _log_action(
                deps,
                "send_text",
                {"text": chunk, "blocked": "unredeemed_share"},
                False,
                "unredeemed_share",
            )
            return _UNREDEEMED_SHARE_BLOCK
        parts = deps.setdefault("_send_text_parts", [])
        parts.append(chunk)
        logger.debug(
            "[send_text] 已加入待发队列 uid={} part_len={} total_parts={}",
            uid,
            len(chunk),
            len(parts),
        )
        _log_action(
            deps,
            "send_text",
            {"text": chunk, "queued": True, "part_index": len(parts)},
            True,
        )
        return "ok"

    return send_text


def _make_send_card_code_guide(deps: dict):
    @tool
    async def send_card_code_guide() -> str:
        """发送【如何获取核销码】教程图 + 标准文案给当前会话客户。"""
        uid = deps.get("uid", "")
        if _test_mode_blocked(deps, "tool:send_card_code_guide"):
            return "test_mode_blocked: 该 UID 不在测试名单，已跳过核销引导"
        if _dom_stub(deps):
            logger.debug("[send_card_code_guide] stub uid={}", uid)
            _log_action(deps, "send_card_code_guide", {}, True)
            return "ok"

        from tools import messaging as msg_mod

        page = deps.get("page")
        ok, err = await msg_mod.send_card_code_guide(page, uid=str(uid or ""))
        _log_action(deps, "send_card_code_guide", {"err": err}, ok, err)
        if ok:
            _note_chat_sent_via_tool(deps)
            sn = (deps.get("order_sn") or "").strip()
            store = deps.get("store")
            if store and sn:
                try:
                    store.mark_guide_sent(sn)
                except Exception as e:
                    logger.warning("[send_card_code_guide] mark_guide_sent 失败 order_sn={}: {}", sn, e)
        return "ok" if ok else (err or "send_failed")

    return send_card_code_guide


def _make_submit_card_code(deps: dict):
    @tool
    async def submit_card_code(code: str) -> dict:
        """在拼多多核销页输入并提交一个卡券码,返回核销结果。

        参数:
            code: 卡券码字符串（一般为 12 位数字）
        返回:
            {"success": bool, "order_sn": "...", "error": "..."}
        """
        uid = deps.get("uid", "")
        if _test_mode_blocked(deps, "tool:submit_card_code"):
            return {"success": False, "order_sn": "", "error": "test_mode_blocked: 该 UID 不在测试名单，已跳过核销", "test_mode_blocked": True}
        if _dom_stub(deps):
            logger.debug("[submit_card_code] stub uid={} code={}", uid, code)
            result = {"success": True, "order_sn": "MOCK-ORDER-" + code, "error": None}
            _log_action(deps, "submit_card_code",
                        {"code": code, "result": result}, True)
            deps["_redeem_success"] = True
            return result

        from tools import redeem as redeem_mod

        page = deps.get("page")
        store = deps.get("store")
        code = (code or "").strip()

        # 同一错误码已失败过 → 不再打开核销页(避免界面反复跳到核销标签)
        if store is not None and code:
            try:
                if store.is_code_failed(code):
                    prev = {"success": False, "order_sn": None,
                            "error": "该卡券码刚才已核销失败,请核对后换一个正确的码"}
                    _log_action(
                        deps, "submit_card_code",
                        {"code": code, "result": prev, "skipped": "already_failed"},
                        False, prev["error"],
                    )
                    return prev
            except Exception as e:
                logger.debug("[submit_card_code] is_code_failed 检查失败: {}", e)

        # 核销用临时标签:操作完无论成败都关掉并切回聊天页。
        result = await redeem_mod.submit_card_code(page, code)
        ok = bool(result.get("success"))
        _log_action(
            deps, "submit_card_code",
            {"code": code, "result": result}, ok,
            None if ok else str(result.get("error")),
        )
        if store is not None and code:
            try:
                sn = str(result.get("order_sn") or "").strip() or None
                store.record_code_submit(code, str(uid), sn)
                if ok:
                    store.record_code_success(code, sn)
                else:
                    store.record_code_error(
                        code, str(result.get("error") or "核销失败"),
                    )
            except Exception as e:
                logger.warning("[submit_card_code] card_code 落库失败: {}", e)
        if ok:
            deps["_redeem_success"] = True
            if result.get("already_redeemed"):
                logger.info(
                    "[submit_card_code] 平台接口认定券此前已核销(非本次提交成功),继续后续 uid={} order_sn={}",
                    uid,
                    result.get("order_sn"),
                )
            sn = str(result.get("order_sn") or "").strip()
            if store and sn:
                try:
                    store.upsert_order({
                        "orderSn": sn,
                        "uid": str(uid),
                        "orderGoodsList": {},
                    })
                    store.mark_order_redeemed(sn)
                except Exception as e:
                    logger.warning("[submit_card_code] 标记订单已核销失败: {}", e)
            # 供紧跟的 S4 发资料后 mark_order_delivered 使用
            if sn:
                deps["order_sn"] = sn
        return result

    return submit_card_code


def _make_lookup_product_url(deps: dict):
    @tool
    def lookup_product_url(
        goods_id: str | None = None,
        sku_id: str | None = None,
        goods_name: str | None = None,
    ) -> dict | None:
        """查询商品对应的网盘资料。未核销时不返回分享链接与全文。

        参数:
            goods_id: 拼多多 goodsId（首选）
            sku_id: 拼多多 skuId（次选）
            goods_name: 商品名（兜底,模糊匹配）
        返回:
            命中: ``CatalogItem.to_dict()`` — {{title, url, product_url, description, pwd, pan_type, message}}；
            message 为发给客户的整段 share_body；url/product_url 为对外链接（显式配置优先）；
            pan_type 为据链接识别的网盘名称（如百度网盘/夸克网盘）。
            未核销: 仍返回 title/pan_type/description，但 message/url 为空并带 blocked 说明。
            未命中: None
        """
        if _test_mode_blocked(deps, "tool:lookup_product_url"):
            return None
        og = catalog_mod.extract_order_goods(deps.get("order"))
        stage = str(deps.get("stage") or "")
        force_order = stage == "S4_DELIVER" or bool(deps.get("_redeem_success"))
        if force_order and (og["goods_id"] or og["sku_id"] or og["goods_name"]):
            if goods_id and og["goods_id"] and str(goods_id).strip() != og["goods_id"]:
                logger.warning(
                    "[lookup_product_url] 发资料阶段忽略模型传入的 goods_id={}，改用本单 {}",
                    goods_id,
                    og["goods_id"],
                )
            goods_id = og["goods_id"] or goods_id
            sku_id = og["sku_id"] or sku_id
            goods_name = og["goods_name"] or goods_name
        elif not (goods_id or sku_id or goods_name) and (
            og["goods_id"] or og["sku_id"] or og["goods_name"]
        ):
            goods_id = og["goods_id"] or None
            sku_id = og["sku_id"] or None
            goods_name = og["goods_name"] or None
        item = catalog_mod.lookup(
            goods_id=goods_id, sku_id=sku_id, goods_name=goods_name
        )
        if item is None:
            _log_action(
                deps, "lookup_product_url",
                {"goods_id": goods_id, "sku_id": sku_id, "goods_name": goods_name},
                False, "miss",
            )
            return None
        result = item.to_dict()
        if not stage_mod.may_send_share_payload(deps):
            result["url"] = ""
            result["product_url"] = ""
            result["pwd"] = ""
            result["message"] = ""
            result["blocked"] = (
                "订单尚未核销，不能返回网盘全文。"
                "请先 submit_card_code 或 send_card_code_guide；"
                "可据 pan_type/description 回答网盘类型，禁止把链接发给客户。"
            )
            logger.info(
                "[lookup_product_url] 未核销已隐藏分享全文 title={!r}",
                (item.title or "")[:40],
            )
        _log_action(
            deps, "lookup_product_url",
            {"in": {"goods_id": goods_id, "sku_id": sku_id, "goods_name": goods_name},
             "out_title": item.title,
             "share_hidden": not stage_mod.may_send_share_payload(deps)},
            True,
        )
        return result

    return lookup_product_url


def _make_escalate_to_human(deps: dict):
    @tool
    def escalate_to_human(reason: str) -> str:
        """触发转人工：发送告警 webhook。

        参数:
            reason: 触发原因（写日志用）
        返回:
            "ok"
        """
        uid = deps.get("uid", "")
        if _test_mode_blocked(deps, "tool:escalate_to_human"):
            return "test_mode_blocked: 该 UID 不在测试名单，已跳过转人工通知"
        logger.warning("[ESCALATE] uid={} reason={}", uid, reason)
        _log_action(deps, "escalate_to_human", {"reason": reason}, True)

        try:
            from tools import notify as notify_mod
            notify_mod.send_feishu(
                "escalate",
                title="转人工告警",
                text=f"uid={uid}\n触发原因: {reason}\n阶段: {deps.get('stage', '?')}",
            )
        except Exception as e:
            logger.warning("[ESCALATE] 发飞书失败: {}", e)
        return "ok"

    return escalate_to_human


__all__ = ["make_stage_tools"]
