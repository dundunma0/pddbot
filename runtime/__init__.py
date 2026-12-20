"""runtime 子包:Playwright 浏览器会话与双端 target 适配。

- ``browser``: 会话生命周期、storage_state（网页版 Playwright，旧逻辑保持不变）
- ``targets``: 双端统一 target（web / client_cdp / client_import）、
  ``probe_targets()`` 只读能力探测、``open_target()`` / ``open_browser_session()`` 工厂
- ``endpoints``: 网页版/客户端统一端点注册表、URL/CDP 端点校验、mms 目标页匹配
- ``workbench_bridge``: PddWorkbench 只读探测（安装/进程/DevToolsActivePort）
- 消息入口在 ``tools/chat_fetch``（红点 → 待办任务 → 点会话 → chat/list）
- 订单入口在 ``tools/orders_fetch``（点个人订单 → userAllOrder）
"""
