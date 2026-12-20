"""拼多多商家后台「卡券核销」页：`submit_card_code`。

判定逻辑以接口响应为准（与探查脚本 captures 一致）：

- 点击「获取订单信息」后等待
  ``/maryland/api/carolina/ota/verification/preview`` —— ``success`` / ``result.orderSn``
  判断券码是否对应真实订单。
- 点击「开始核销」后等待
  ``/maryland/api/carolina/ota/verification``（无 ``/preview`` 后缀）—— ``success``
  判断核销是否成功；若返回 ``errorCode=60010``（该券已被核销）则**视同成功**，继续后续流程。

页面 URL 见 ``core.settings.redeem_page_url()``。

虚拟商品等场景下「核销门店」常为可选或仅占位；脚本**不会**自动选门店,以免误选实体门店。

核销在**临时标签页**完成(复用聊天页 BrowserContext 登录态):
- 有已打开的核销标签则复用,没有才新开;
- 操作过程中点击/goto 难免抢前台——**无论成功失败,结束后立刻关掉核销标签并切回聊天页**,
  不要让界面停在核销页(成功就成功,失败就失败,回到聊天继续回客户)。
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from loguru import logger

from core import settings as settings_mod

_ORDER_SN_RE = re.compile(r"\b\d{6}-\d{10,}\b")

# 提交核销接口：平台表示「该卡券已被核销」时，业务上按成功走后续发资料
_VERIFICATION_ALREADY_REDEEMED_CODES = frozenset({60010})

# 券码预览（订单信息）
_PREVIEW_MARK = "/maryland/api/carolina/ota/verification/preview"

# 核销页 URL 特征(用于在 context.pages 里找已打开的标签)
_REDEEM_URL_MARKERS = (
    "/orders/order/verify",
    "/order/verify",
)


def _looks_like_redeem_url(url: str) -> bool:
    low = (url or "").lower()
    return any(m in low for m in _REDEEM_URL_MARKERS)


def _find_open_redeem_page(ctx: Any, *, chat_page: Any = None) -> Any | None:
    """在同一 BrowserContext 里找已打开、未关闭的核销标签。"""
    try:
        pages = list(ctx.pages)
    except Exception:
        return None
    for p in pages:
        if chat_page is not None and p is chat_page:
            continue
        try:
            if p.is_closed():
                continue
            if _looks_like_redeem_url(p.url or ""):
                return p
        except Exception:
            continue
    return None


async def _ensure_redeem_page_ready(verify_page: Any, *, force_goto: bool = False) -> str | None:
    """确保核销页已加载主区域。返回错误文案,成功返回 None。"""
    url = settings_mod.redeem_page_url()
    need_goto = force_goto or not _looks_like_redeem_url(getattr(verify_page, "url", "") or "")
    if need_goto:
        try:
            await verify_page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            logger.warning("[redeem] 打开核销页失败: {}", e)
            return f"打开核销页失败: {e}"
    try:
        await _verify_root(verify_page)
    except Exception as e:
        # 复用标签时偶发白屏/过期,强制再 goto 一次
        if not need_goto:
            logger.info("[redeem] 复用标签主区未就绪,重新 goto 核销页")
            try:
                await verify_page.goto(url, wait_until="domcontentloaded", timeout=60000)
                await _verify_root(verify_page)
            except Exception as e2:
                logger.warning("[redeem] 等待核销区域出现失败: {}", e2)
                return f"核销页主区域未加载(请确认已登录且 URL 可打开): {e2}"
        else:
            logger.warning("[redeem] 等待核销区域出现失败: {}", e)
            return f"核销页主区域未加载(请确认已登录且 URL 可打开): {e}"
    return None


def _is_submit_verification_url(url: str) -> bool:
    """提交核销接口：路径以 ``.../ota/verification`` 结尾，且不是 preview。"""
    base = url.split("?")[0].rstrip("/")
    return base.endswith("/verification") and not base.endswith("/preview")


def _is_preview_response(resp: Any) -> bool:
    if resp.request.method in ("OPTIONS", "HEAD"):
        return False
    return _PREVIEW_MARK in resp.url


def _is_submit_verification_response(resp: Any) -> bool:
    if resp.request.method in ("OPTIONS", "HEAD"):
        return False
    return _is_submit_verification_url(resp.url)


def _verification_means_already_redeemed(body: dict[str, Any]) -> bool:
    """提交核销返回 failure，但实际表示「该券已在系统中核销过」——按成功继续后续流程。"""
    if body.get("success"):
        return False
    code = body.get("errorCode")
    try:
        if int(code) in _VERIFICATION_ALREADY_REDEEMED_CODES:
            return True
    except (TypeError, ValueError):
        pass
    msg = str(body.get("errorMsg") or "")
    return ("已被核销" in msg) or ("已经核销" in msg)


async def _response_json(resp: Any) -> dict[str, Any] | None:
    try:
        return await resp.json()
    except Exception:
        try:
            txt = await resp.text()
            logger.debug("[redeem] 响应非 JSON status={} url={} body[:200]={!r}", resp.status, resp.url, txt[:200])
        except Exception:
            pass
        return None


async def _verify_root(page: Any) -> Any:
    """等待并返回核销主容器定位器。SPA 往往在 domcontentloaded 后才挂载表单。"""
    selectors = (
        "div.verify-container",
        "[class*='verify-container']",
        "div.components-content-block div[class*='verify']",
    )
    last_exc: Exception | None = None
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            await loc.wait_for(state="visible", timeout=25000)
            logger.debug("[redeem] 核销主区就绪 selector={}", sel)
            return loc
        except Exception as e:
            last_exc = e
            continue
    logger.warning("[redeem] 未匹配到常见核销容器,继续用 verify-container 兜底 err={}", last_exc)
    return page.locator("div.verify-container").first


async def _click_verify_label(scope: Any, label: str, *, timeout_ms: int = 30000) -> None:
    """点击核销区内文案控件。探针里「获取订单信息」多在 DIV 包装层,不一定是原生 button。"""
    errs: list[Exception] = []
    try:
        await scope.get_by_role("button", name=label).click(timeout=timeout_ms)
        return
    except Exception as e:
        errs.append(e)
    try:
        await scope.locator("button, [role='button']").filter(has_text=label).first.click(
            timeout=timeout_ms,
        )
        return
    except Exception as e:
        errs.append(e)
    try:
        await scope.get_by_text(label, exact=True).first.click(timeout=timeout_ms)
        return
    except Exception as e:
        errs.append(e)
    try:
        await scope.locator(f"text={label}").first.click(timeout=timeout_ms)
        return
    except Exception as e:
        errs.append(e)
    logger.warning("[redeem] 无法点击「{}」依次试过 role/button/filter/text err_tail={}", label, errs[-1])
    raise errs[-1]


async def _pick_code_input(page: Any) -> Any:
    """返回券码输入框 locator。

    顶栏全局搜索框 placeholder 也含「输入」类文案（见 captures 里
    ``mms-header_search_new_box_input``），必须用 ``.verify-container`` 限定，
    否则会填进搜索框并弹出「暂无符合条件的结果」。
    """
    root = await _verify_root(page)
    # 探针顺序：表单内第一个 placeholder=请输入 即 *券码 行（约在 y≈200+）
    for sel in (
        'form .form-container input[placeholder="请输入"]',
        'form input[placeholder="请输入"]',
        'input[placeholder="请输入"]',
    ):
        cand = root.locator(sel)
        try:
            if await cand.count() == 0:
                continue
            first = cand.first
            if await first.is_visible():
                return first
        except Exception:
            continue
    # 兼容 placeholder 含「券」或仅有 type=text 的定制皮肤
    for sel in (
        'form input[placeholder*="券"]',
        'form input[type="text"]',
    ):
        cand = root.locator(sel)
        try:
            if await cand.count() == 0:
                continue
            first = cand.first
            if await first.is_visible():
                return first
        except Exception:
            continue
    logger.warning("[redeem] 未在核销区内找到券码输入框,回退 verify-container 内首个 input")
    return root.locator("input").first


async def _extract_order_sn_dom(page: Any) -> str | None:
    try:
        body = await page.inner_text("body", timeout=5000)
    except Exception:
        return None
    m = _ORDER_SN_RE.search(body or "")
    return m.group(0) if m else None


# 点「获取订单信息」后,页面订单信息区常见的失败文案(未找到订单=直接失败,别空等接口)
_PREVIEW_FAIL_MARKERS = (
    "订单信息查询失败",
    "查询失败，请重新获取",
    "查询失败,请重新获取",
    "未查询到订单",
    "未找到订单",
    "查无此订单",
    "券码无效",
    "卡券不存在",
    "卡券码错误",
)


async def _preview_dom_status(page: Any) -> tuple[str | None, str | None]:
    """读核销页 DOM 判 preview 结果。

    返回 ``(order_sn, error)``:
    - 出现查询失败文案 → ``(None, error)``
    - 已渲染订单号 → ``(order_sn, None)``
    - 尚无结论 → ``(None, None)``
    """
    text = ""
    for sel in (
        "div.verify-container",
        "[class*='verify-container']",
        "div.components-content-block",
    ):
        try:
            text = await page.locator(sel).first.inner_text(timeout=1500)
            if text:
                break
        except Exception:
            continue
    if not text:
        try:
            text = await page.inner_text("body", timeout=2000)
        except Exception:
            return None, None

    for m in _PREVIEW_FAIL_MARKERS:
        if m in text:
            return None, "订单信息查询失败,券码无效或未找到对应订单"

    sn_m = _ORDER_SN_RE.search(text)
    if sn_m:
        return sn_m.group(0), None
    return None, None


async def _parse_preview_api_body(page: Any, body: Any) -> dict[str, Any]:
    """把 preview 接口 JSON 转成统一结果;无订单号一律失败。"""
    if not isinstance(body, dict):
        sn, err = await _preview_dom_status(page)
        if err:
            return {"success": False, "order_sn": None, "error": err}
        if sn:
            return {"success": True, "order_sn": sn, "error": None}
        return {
            "success": False,
            "order_sn": None,
            "error": "预览接口响应无法解析为 JSON",
        }
    if not body.get("success"):
        err = body.get("errorMsg") or body.get("errorCode")
        msg = str(err) if err not in (None, "") else "券码无效或无法匹配订单"
        _, dom_err = await _preview_dom_status(page)
        return {"success": False, "order_sn": None, "error": dom_err or msg}
    result = body.get("result") or {}
    order_sn = str(result.get("orderSn") or "").strip()
    if not order_sn:
        order_sn = (await _extract_order_sn_dom(page) or "").strip()
    if not order_sn:
        sn, dom_err = await _preview_dom_status(page)
        if dom_err:
            return {"success": False, "order_sn": None, "error": dom_err}
        return {"success": False, "order_sn": None, "error": "未找到订单(预览无订单号)"}
    return {"success": True, "order_sn": order_sn, "error": None}


async def _wait_preview_after_click(page: Any) -> dict[str, Any]:
    """点「获取订单信息」后轮询 DOM + 短等 API。

    页面一旦出现「订单信息查询失败」立刻返回失败,不再空等 40s。
    """
    root = await _verify_root(page)

    async def _click_and_api() -> Any:
        async with page.expect_response(
            lambda r: _is_preview_response(r),
            timeout=10000,
        ) as resp_info:
            await _click_verify_label(root, "获取订单信息", timeout_ms=15000)
        return await _response_json(await resp_info.value)

    api_task = asyncio.create_task(_click_and_api())
    try:
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            sn, err = await _preview_dom_status(page)
            if err:
                logger.info("[redeem] DOM 已显示查询失败,立即结束: {}", err)
                return {"success": False, "order_sn": None, "error": err}
            if sn:
                logger.info("[redeem] DOM 已渲染订单号 order_sn={}", sn)
                return {"success": True, "order_sn": sn, "error": None}
            if api_task.done():
                break
            await asyncio.sleep(0.2)

        body: Any = None
        if api_task.done():
            try:
                body = api_task.result()
            except Exception as e:
                logger.warning("[redeem] preview 接口等待失败: {}", e)
        out = await _parse_preview_api_body(page, body)
        if not out.get("success"):
            # 接口没给结论时再读一次 DOM(可能刚刷出失败文案)
            sn, err = await _preview_dom_status(page)
            if err:
                return {"success": False, "order_sn": None, "error": err}
            if sn:
                return {"success": True, "order_sn": sn, "error": None}
            if out.get("error"):
                return out
            return {
                "success": False,
                "order_sn": None,
                "error": "未找到订单(获取订单信息超时)",
            }
        return out
    finally:
        if not api_task.done():
            api_task.cancel()
            try:
                await api_task
            except (asyncio.CancelledError, Exception):
                pass

async def _read_toast_or_banner(page: Any) -> str:
    parts: list[str] = []
    for sel in (
        ".el-message",
        ".el-message__content",
        ".ant-message-notice",
        "[class*='toast' i]",
    ):
        try:
            loc = page.locator(sel)
            n = await loc.count()
            for i in range(min(n, 3)):
                t = (await loc.nth(i).inner_text()).strip()
                if t and len(t) < 500:
                    parts.append(t)
        except Exception:
            continue
    return " | ".join(parts) if parts else ""


async def _fallback_verify_success_from_ui(page: Any, *, timeout_s: float = 8.0) -> tuple[bool | None, str | None]:
    """仅在拿到接口响应失败时作兜底。**禁止**扫整页 ``body`` 匹配「核销成功」——
    下方「核销记录」表格里常有历史「成功」字样,会误判本次点击的结果。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        toast = await _read_toast_or_banner(page)
        if toast:
            tl = toast.replace(" ", "")
            if "核销成功" in tl or "核销已完成" in tl:
                return True, None
            if "失败" in toast or "错误" in toast or "无法" in toast:
                return False, toast
            # 误匹配防护：不要用单独的「成功」+「券」(页面其它模块也会出现)
        await asyncio.sleep(0.25)
    return None, None


async def _focus_chat(page: Any) -> None:
    """尽量把可视标签切回聊天页。"""
    try:
        if page is None or page.is_closed():
            return
        await page.bring_to_front()
    except Exception as e:
        logger.debug("[redeem] bring_to_front 聊天页失败: {}", e)


async def _close_redeem_page(verify_page: Any, *, chat_page: Any) -> None:
    """关掉核销标签并切回聊天——成败都走这里,避免界面卡在核销页。"""
    try:
        if verify_page is not None and not verify_page.is_closed():
            await verify_page.close()
            logger.info("[redeem] 已关闭核销标签,切回聊天")
    except Exception as e:
        logger.warning("[redeem] 关闭核销标签失败: {}", e)
    await _focus_chat(chat_page)


async def submit_card_code(page: Any, code: str) -> dict[str, Any]:
    """在核销标签页输入券码并提交;结束后关标签切回聊天。

    ``page`` 是聊天主页面:取 BrowserContext,并在收尾时切回前台。
    返回 ``{success, order_sn, error}``。
    """
    code = (code or "").strip()
    if not code:
        return {"success": False, "order_sn": None, "error": "券码为空"}

    if page is None:
        return {"success": False, "order_sn": None, "error": "page 未就绪"}

    ctx = getattr(page, "context", None)
    if ctx is None:
        return {"success": False, "order_sn": None, "error": "浏览器 context 不可用"}

    reused = False
    verify_page = _find_open_redeem_page(ctx, chat_page=page)
    if verify_page is not None:
        reused = True
        logger.info("[redeem] 复用已打开的核销标签 url={}", (verify_page.url or "")[:120])
    else:
        try:
            verify_page = await ctx.new_page()
            logger.info("[redeem] 新开核销标签页")
        except Exception as e:
            logger.warning("[redeem] 新开核销标签页失败: {}", e)
            return {"success": False, "order_sn": None, "error": f"新开核销标签页失败: {e}"}

    try:
        result = await _submit_card_code_on_page(verify_page, code, reused=reused)
        ok = bool(result.get("success"))
        logger.info(
            "[redeem] 核销{} code={} order_sn={!r} error={!r}",
            "成功" if ok else "失败",
            code,
            result.get("order_sn"),
            result.get("error"),
        )
        return result
    finally:
        # 成功/失败都关核销标签并回聊天,不要「卡在核销页」
        await _close_redeem_page(verify_page, chat_page=page)


async def _submit_card_code_on_page(
    page: Any,
    code: str,
    *,
    reused: bool = False,
) -> dict[str, Any]:
    """在核销标签页上执行填码 → 获取订单信息 → 开始核销。"""
    err = await _ensure_redeem_page_ready(page)
    if err:
        return {"success": False, "order_sn": None, "error": err}
    if reused:
        logger.debug("[redeem] 复用标签,跳过首次 goto(主区已就绪)")

    await page.wait_for_timeout(500)

    inp = await _pick_code_input(page)
    try:
        await inp.wait_for(state="visible", timeout=15000)
        await inp.click(timeout=5000)
        await inp.fill("", timeout=3000)
        await inp.fill(code, timeout=5000)
    except Exception as e:
        logger.warning("[redeem] 填写券码失败: {}", e)
        return {"success": False, "order_sn": None, "error": f"填写券码失败: {e}"}

    # ---------- 1) preview：券码是否对应订单(查不到=立刻失败) ----------
    preview = await _wait_preview_after_click(page)
    if not preview.get("success"):
        msg = str(preview.get("error") or "未找到订单")
        logger.info("[redeem] preview 失败 code={} msg={}", code, msg)
        return {"success": False, "order_sn": None, "error": msg}

    order_sn = str(preview.get("order_sn") or "").strip()
    if not order_sn:
        logger.info("[redeem] preview 无订单号,视为未找到订单 code={}", code)
        return {"success": False, "order_sn": None, "error": "未找到订单"}

    # ---------- 2) verification：提交核销(仅有订单号才点) ----------
    async def _click_start_redeem() -> None:
        root = await _verify_root(page)
        await _click_verify_label(root, "开始核销", timeout_ms=30000)

    verify_body: dict[str, Any] | None = None
    try:
        async with page.expect_response(
            lambda r: _is_submit_verification_response(r),
            timeout=20000,
        ) as resp_info:
            await _click_start_redeem()
        resp = await resp_info.value
        if resp.status >= 400:
            logger.warning(
                "[redeem] 提交核销 HTTP status={} url={}",
                resp.status,
                resp.url[:120],
            )
        verify_body = await _response_json(resp)
    except Exception as e:
        logger.warning("[redeem] 等待 verification 接口超时: {}，仅用 toast 兜底(不用整页文案)", e)
        ok_ui, err_ui = await _fallback_verify_success_from_ui(page)
        if ok_ui is True:
            logger.info(
                "[redeem] toast 兜底判定为核销成功 code={} order_sn={}",
                code,
                order_sn,
            )
            return {"success": True, "order_sn": order_sn or "", "error": None}
        if ok_ui is False:
            return {"success": False, "order_sn": order_sn or None, "error": err_ui or "核销失败"}
        return {
            "success": False,
            "order_sn": order_sn or None,
            "error": "未收到核销提交接口响应且 toast 无明确成功/失败",
        }

    if not verify_body:
        return {"success": False, "order_sn": order_sn or None, "error": "核销接口响应无法解析为 JSON"}

    if verify_body.get("success"):
        logger.info(
            "[redeem] 提交核销接口 success=true（本次点击成功）code={} order_sn={}",
            code,
            order_sn,
        )
        return {"success": True, "order_sn": order_sn or "", "error": None}

    if _verification_means_already_redeemed(verify_body):
        # 与「本次核销成功」区分：平台提示券早已核销过
        logger.info(
            "[redeem] 提交核销接口返回「券已在平台核销过」,按已核销继续发资料 code={} "
            "order_sn={} errorCode={} errorMsg={!r} body={}",
            code,
            order_sn,
            verify_body.get("errorCode"),
            verify_body.get("errorMsg"),
            verify_body,
        )
        return {
            "success": True,
            "order_sn": order_sn or "",
            "error": None,
            "already_redeemed": True,
        }

    err = verify_body.get("errorMsg") or verify_body.get("errorCode")
    msg = str(err) if err not in (None, "") else "核销失败"
    logger.info("[redeem] verification 未成功 code={} msg={}", code, msg)
    return {"success": False, "order_sn": order_sn or None, "error": msg}
