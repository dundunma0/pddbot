"""网络层（已精简）

消息不再由本模块被动监听产出。唯一入口见 ``tools/chat_fetch``:
点「待办任务」→ 点红点会话 → ``expect_response`` 等 ``/plateau/chat/list``。

本文件保留空壳,避免旧 import 直接炸掉。
"""
from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger
from playwright.async_api import Page


class NetworkRouter:
    """已停用:请改用 tools.chat_fetch。"""

    def __init__(self, page: Page, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self.page = page
        self.queue = queue
        self._installed = False

    def install(self) -> None:
        if self._installed:
            return
        self._installed = True
        logger.warning(
            "[net] NetworkRouter 已停用(消息改走 chat_fetch:待办任务+红点会话+chat/list)",
        )

    def close(self) -> None:
        pass
