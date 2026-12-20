# 业务核心流程与模块对应

本文把「会话从哪里来」「单条会话怎么处理」「已处理如何跳过」映射到仓库模块。

---

## 一、会话监听（红点轮询）

| 职责 | 模块 | 说明 |
|------|------|------|
| 起浏览器、进聊天页、登录 | `runtime/browser.py` | `BrowserSession`；GUI 经 `bot_worker` 调 `bot.run` |
| 扫左侧红点 | `tools/left_panel_scan.py` | 只认有红点的 `chat-item` |
| 点「待办任务」再点红点会话取消息 | `tools/chat_fetch.py` | 优先等 `chat/list`；红点会话常不发 list，则读右侧聊天 DOM |
| 主循环 | `bot.py` | 轮询红点 → `_drain_red_dot_sessions` → `_process_chat_msg` |
| 持久化 | `core/store.py` | `upsert_chat_message`、`conv_state.last_msg_id` |

**小结**：不再监听 `sync/message` / `latest_conversations`，也不再做左栏摘要合成补跑。  
有红点时先点「待办任务」（避免当前会话已打开时再点不发请求），再点开会话拉 `chat/list`。

---

## 二、进入会话之后的决策与回复

| 顺序 | 职责 | 模块 |
|------|------|------|
| 1 | 左侧会话（主循环已点过则 `skip_activate_session`） | `session_dom` / 跳过 |
| 2 | 右侧「最新订单」→「个人订单」，等 `userAllOrder` | `tools/orders_fetch.py` |
| 3 | 薄护栏 | `core/stage.py` → `decide`（横幅忽略 / 敏感售后转人工；默认其余 → `UNIFIED`） |
| 4 | 统一 Agent（全工具） | `llm/runner.py` + `llm/prompts.UNIFIED`；`bot.unified_agent=false` 可回滚旧分 stage |
| 5 | DOM 发送 + **出站落库** | `tools/messaging.py` → `chat_message`(mall_cs) |

**历史**：买家入站与客服出站都进 `chat_message`；喂给 LLM 时默认最近 ≥20 条，网盘长文保留标题+链接。

---

## 三、已处理跳过

依赖 `(uid, msg_id)` 与 `conv_state.last_msg_id` / `action_log` 去重；`chat/list` 只取买家侧最新一条。
