"""轮询左上角「今日接待 (N)」计数,变化时当一次「有新动静」的敲门信号。

不解析具体是谁发来的消息——真正内容仍由现有 ``tools.left_panel_scan`` +
``conv_state.last_msg_id`` 去重流程处理(与 ``/plateau/sync/message`` 触发的
左栏补扫走同一条路径)。这里只是比 HTTP 响应更早/更直接地感知到「计数变了」,
用轮询而不是 MutationObserver + expose_function,是因为聊天页是 SPA、tab 切换
会重建 DOM,观察者容易跟着失效;轮询简单、无状态、天然不怕页面重渲染。
"""
from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger
from playwright.async_api import Page

# 目标节点样例: <span>今日接待 (1)<i></i></span>,在顶部 tab 栏里(与「全部会话」并列)。
# 不依赖具体 class(选中态会带 "sel",未选中时没有),只按文案匹配,更抗页面改版。
_COUNT_JS = r"""
() => {
  const spans = document.querySelectorAll('span');
  for (const el of spans) {
    const t = (el.childNodes[0] && el.childNodes[0].nodeType === 3)
      ? el.childNodes[0].textContent : (el.textContent || '');
    const m = t && t.trim().match(/^今日接待\s*\((\d+)\)/);
    if (m) return parseInt(m[1], 10);
  }
  return null;
}
"""

DEFAULT_INTERVAL = 1.5


async def watch_reception_count(
    page: Page,
    queue: "asyncio.Queue[dict[str, Any]]",
    *,
    interval: float = DEFAULT_INTERVAL,
) -> None:
    """常驻轮询任务;被 asyncio.Task.cancel() 时安静退出。

    计数变化(不限增减,防止「先减后增」之类的边界漏判)时推一条
    ``kind="sync_message"`` 事件入队,复用 bot.py 现成的 ``_after_sync_message``
    左栏补扫逻辑——和 network.py 里 sync/message 内嵌为空时的路径完全一致。
    """
    last: int | None = None
    try:
        while True:
            await asyncio.sleep(interval)
            try:
                n = await page.evaluate(_COUNT_JS)
            except Exception as e:
                # 页面正在导航/DOM 还没渲染出来时会短暂失败,不算错误
                logger.debug("[dom_watch] 读计数失败(忽略): {}", e)
                continue
            if not isinstance(n, int):
                continue
            if last is not None and n != last:
                logger.info(
                    "[dom_watch] 「今日接待」计数 {} → {},入队触发左栏补扫",
                    last, n,
                )
                try:
                    queue.put_nowait({
                        "kind": "sync_message",
                        "raw": {"reception_count": n, "prev_count": last},
                        "event_source": "dom_reception_count",
                    })
                except asyncio.QueueFull:
                    logger.warning("[dom_watch] 队列已满,丢弃本次触发")
            last = n
    except asyncio.CancelledError:
        logger.debug("[dom_watch] 计数轮询任务已取消")
        raise
