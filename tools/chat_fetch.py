"""通过「待办任务 → 点左侧红点会话」拉取最新买家消息。

唯一消息入口:
    1. 点击左侧「待办任务」
    2. 点击带红点的会话
    3. 优先 ``expect_response`` 等 ``/plateau/chat/list``
    4. 红点会话常**不发** list(前端用本地缓存出历史)——超时则改读右侧聊天区 DOM

不再监听 sync/message、latest_conversations 等旁路。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

from loguru import logger
from playwright.async_api import Page, Response

from tools import session_dom as sd_mod

CHAT_LIST_PATH = "/plateau/chat/list"
SYSTEM_MSG_TYPES = {30}

# 右侧聊天气泡扫描(与现网 DOM 对齐):
#   #msgListContainer ul.msg-list > li.onemsg
#     .buyer-item .msg-content-box  → 买家
#     .cs-item .msg-content-box     → 客服
_CHAT_DOM_LATEST_JS = r"""
() => {
  const root = document.querySelector('#msgListContainer ul.msg-list')
    || document.querySelector('ul.msg-list');
  if (!root) return null;

  const items = [];
  for (const li of root.querySelectorAll('li.onemsg, li.clearfix')) {
    const buyer = li.querySelector('.buyer-item');
    const cs = li.querySelector('.cs-item');
    const box = li.querySelector('.msg-content-box');
    if (!box) continue;
    // 去掉「复制」按钮文案
    let text = '';
    for (const node of box.childNodes) {
      if (node.nodeType === 3) text += node.textContent || '';
      else if (node.nodeType === 1) {
        const tag = (node.tagName || '').toLowerCase();
        if (tag === 'i' || (node.classList && node.classList.contains('copy-btn'))) continue;
        text += node.innerText || node.textContent || '';
      }
    }
    text = String(text || box.innerText || '').replace(/\s+/g, ' ').trim();
    if (!text) continue;

    let role = '';
    if (buyer) role = 'user';
    else if (cs) role = 'mall_cs';
    else continue;

    const id = String(li.id || '');
    const m = id.match(/middlePanel_list_(\d+)/);
    const domId = m ? m[1] : '';

    let currentuid = '';
    const holder = li.querySelector('[currentuid]');
    if (holder) currentuid = String(holder.getAttribute('currentuid') || '');

    items.push({ content: text, role, domId, currentuid });
  }
  if (!items.length) return null;

  for (let i = items.length - 1; i >= 0; i--) {
    if (items[i].role === 'user') {
      return {
        content: items[i].content,
        role: 'user',
        domId: items[i].domId,
        currentuid: items[i].currentuid,
        total: items.length,
      };
    }
  }
  return null;
}
"""


async def click_pending_tasks(page: Page) -> bool:
    """点左侧「待办任务」,把列表切到待办视图。"""
    candidates = (
        page.locator(".el-tooltip.no-order-guide").filter(has_text="待办任务").first,
        page.locator(".main-title").filter(has_text="待办任务").first,
        page.get_by_text("待办任务", exact=False).first,
    )
    last: Exception | None = None
    for loc in candidates:
        try:
            await loc.wait_for(state="visible", timeout=4000)
            await loc.click(timeout=4000)
            logger.info("[chat_fetch] 已点击「待办任务」")
            await asyncio.sleep(0.45)
            return True
        except Exception as e:
            last = e
            continue
    logger.warning("[chat_fetch] 未找到可点击的「待办任务」: {}", last)
    return False


def _chat_list_pred(uid: str = "") -> Any:
    uid = str(uid or "").strip()

    def pred(resp: Response) -> bool:
        if CHAT_LIST_PATH not in resp.url:
            return False
        if resp.status != 200:
            return False
        if not uid:
            return True
        try:
            q_uid = parse_qs(urlparse(resp.url).query).get("uid", [""])[0]
        except Exception:
            q_uid = ""
        post_uid = ""
        try:
            post = resp.request.post_data_json
            if isinstance(post, dict):
                post_uid = str(post.get("uid") or post.get("user_id") or "")
        except Exception:
            pass
        hit = q_uid or post_uid
        if not hit:
            return True
        return str(hit) == uid

    return pred


def normalize_chat_msg(
    m: dict,
    *,
    default_uid: str = "",
    event_source: str | None = None,
) -> dict | None:
    """把 chat/list 单条消息规整成 ``kind=chat_msg`` 事件。"""
    if not isinstance(m, dict):
        return None
    msg_id = m.get("msg_id") or m.get("msgId") or m.get("id")
    if msg_id is None:
        return None
    msg_type = m.get("type") or m.get("msgType") or 0
    if msg_type in SYSTEM_MSG_TYPES:
        return None

    frm = m.get("from") or {}
    to = m.get("to") or {}
    from_uid = str(frm.get("uid") if isinstance(frm, dict) else frm or "")
    to_uid = str(to.get("uid") if isinstance(to, dict) else to or "")
    role_f = frm.get("role") if isinstance(frm, dict) else None
    role_t = to.get("role") if isinstance(to, dict) else None

    if role_f == "user" and from_uid and from_uid != "-1":
        uid = from_uid
    elif role_t == "user" and to_uid and to_uid != "-1":
        uid = to_uid
    elif default_uid:
        uid = default_uid
    else:
        uid = from_uid or to_uid
    if not uid or uid == "-1":
        return None

    content = m.get("content")
    if isinstance(content, dict):
        content = content.get("text") or json.dumps(content, ensure_ascii=False)
    content = str(content or "")

    out = {
        "kind": "chat_msg",
        "uid": uid,
        "from_uid": from_uid,
        "to_uid": to_uid,
        "msg_id": str(msg_id),
        "msg_type": msg_type,
        "content": content,
        "ts": m.get("ts") or m.get("time") or 0,
        "raw": m,
    }
    if event_source:
        out["event_source"] = event_source
    return out


def latest_buyer_msg_from_chat_list(
    body: dict[str, Any],
    *,
    uid_hint: str = "",
    event_source: str = "ui_chat_list",
) -> dict[str, Any] | None:
    """从 chat/list JSON 里取买家侧最新一条。"""
    result = body.get("result") or body.get("data") or {}
    msgs = (
        result.get("messages")
        or result.get("list")
        or result.get("msgList")
        or []
    )
    if not isinstance(msgs, list):
        return None

    candidates: list[dict[str, Any]] = []
    for m in msgs:
        ev = normalize_chat_msg(m, default_uid=uid_hint, event_source=event_source)
        if not ev:
            continue
        if str(ev.get("from_uid") or "") != str(ev.get("uid") or ""):
            continue
        candidates.append(ev)
    if not candidates:
        return None

    def _mid_num(e: dict[str, Any]) -> int:
        try:
            return int(str(e.get("msg_id") or "0"))
        except (TypeError, ValueError):
            return 0

    return max(candidates, key=_mid_num)


async def _parse_json(resp: Response) -> dict[str, Any] | None:
    try:
        return await resp.json()
    except Exception:
        try:
            return json.loads(await resp.text())
        except Exception:
            return None


def _synthetic_dom_msg_id(uid: str, content: str) -> str:
    blob = f"{uid}|{(content or '').strip()}".encode("utf-8", errors="ignore")
    return "dom_chat_" + hashlib.sha256(blob).hexdigest()[:20]


async def read_latest_buyer_from_chat_dom(
    page: Page,
    uid: str,
    *,
    preview_fallback: str = "",
) -> dict[str, Any] | None:
    """从右侧 ``#msgListContainer ul.msg-list`` 读最新买家 ``.msg-content-box``。"""
    uid = str(uid or "").strip()
    if not uid:
        return None

    raw = None
    for fr in [page.main_frame, *page.frames]:
        if fr.is_detached():
            continue
        try:
            raw = await fr.evaluate(_CHAT_DOM_LATEST_JS)
        except Exception as e:
            logger.debug("[chat_fetch] DOM 读消息 frame 失败: {}", e)
            continue
        if isinstance(raw, dict) and (raw.get("content") or "").strip():
            break
        raw = None

    content = ""
    dom_id = ""
    if isinstance(raw, dict):
        content = str(raw.get("content") or "").strip()
        dom_id = str(raw.get("domId") or "").strip()
        cur = str(raw.get("currentuid") or "").strip()
        if cur and cur != uid:
            logger.debug(
                "[chat_fetch] DOM currentuid={} 与目标 uid={} 不一致(仍用目标 uid)",
                cur, uid,
            )
    if not content:
        content = (preview_fallback or "").strip()
        if content:
            logger.info(
                "[chat_fetch] uid={} 聊天气泡未解析到,回退左栏 preview={!r}",
                uid,
                content[:80],
            )
        else:
            return None

    # 优先用 li#middlePanel_list_<id> 做稳定 msg_id;没有则内容哈希
    if dom_id:
        msg_id = f"dom_panel_{dom_id}"
    else:
        msg_id = _synthetic_dom_msg_id(uid, content)
    import time as _time

    ev = {
        "kind": "chat_msg",
        "uid": uid,
        "from_uid": uid,
        "to_uid": "",
        "msg_id": msg_id,
        "msg_type": 0,
        "content": content,
        "ts": int(_time.time()),
        "raw": {"from_chat_dom": True, "dom": raw},
        "event_source": "ui_chat_dom",
    }
    logger.info(
        "[chat_fetch] uid={} DOM(#msgListContainer) → msg_id={} preview={!r}",
        uid,
        msg_id,
        content[:60],
    )
    return ev


async def fetch_latest_via_session_click(
    page: Page,
    uid: str,
    *,
    content_preview: str = "",
    timeout_ms: int = 8000,
) -> dict[str, Any] | None:
    """点开左侧会话取最新买家消息:先等 chat/list,没有则读聊天区 DOM。"""
    uid = str(uid or "").strip()
    if not uid:
        return None

    pred = _chat_list_pred(uid)
    list_ev: dict[str, Any] | None = None
    try:
        async with page.expect_response(pred, timeout=timeout_ms) as ri:
            ok = await sd_mod.activate_session(
                page,
                uid,
                content_preview=content_preview,
                prefer_unread_badge=True,
            )
            if not ok:
                logger.warning("[chat_fetch] 未点中会话 uid={}", uid)
                return None
        resp = await ri.value
        body = await _parse_json(resp)
        if body:
            q_uid = ""
            try:
                q_uid = parse_qs(urlparse(resp.url).query).get("uid", [""])[0]
            except Exception:
                pass
            post_uid = ""
            try:
                post = resp.request.post_data_json
                if isinstance(post, dict):
                    post_uid = str(post.get("uid") or post.get("user_id") or "")
            except Exception:
                pass
            uid_hint = q_uid or post_uid or uid
            list_ev = latest_buyer_msg_from_chat_list(body, uid_hint=uid_hint)
            if list_ev:
                logger.info(
                    "[chat_fetch] uid={} chat/list → msg_id={} preview={!r}",
                    uid,
                    list_ev.get("msg_id"),
                    (list_ev.get("content") or "")[:60],
                )
                return list_ev
    except Exception as e:
        logger.info(
            "[chat_fetch] uid={} 未等到 {} (红点会话常见:前端走缓存不发 list): {} → 改读 DOM",
            uid,
            CHAT_LIST_PATH,
            e,
        )
        # 点击可能已发生在 expect 超时之前;若 activate 根本没跑到,下面 DOM 也可能空
        # 再补一次点击,提高「已打开且有缓存历史」时的成功率
        try:
            await sd_mod.activate_session(
                page,
                uid,
                content_preview=content_preview,
                prefer_unread_badge=True,
            )
        except Exception:
            pass

    await asyncio.sleep(0.35)
    return await read_latest_buyer_from_chat_dom(
        page,
        uid,
        preview_fallback=content_preview,
    )
