## Context

当前主链：红点 → `chat_fetch` → `stage.decide` → 按 stage 建 Agent（工具集被锁死）→ `messaging` 发送。  
本地 `chat_message` 几乎只在处理入站事件时写入；出站 DOM 发送不落库。红点入口也不再消费客服 echo，因此 LLM 历史经常只有买家侧。再加上 `_build_user_message` 只取最近 6 条且每条截断 120 字，模型无法对齐「刚才发的游泳资料」。  
`stage.decide` 规则堆叠后频繁误判（已发资料仍 S2、历史旧码再进 S3）。

约束：仍用 Playwright DOM 发消息/核销；SQLite 本地状态；LangGraph/LangChain tool-calling Agent；不引入新的后端服务。

## Goals / Non-Goals

**Goals:**

- 出站客服内容可靠进入 `chat_message`，下一轮 LLM 能看见完整往来。
- 历史窗口与截断策略足够支撑「指代刚才发的内容」。
- 主路径改为单一 Agent + 全工具；`decide` 仅保留横幅忽略与敏感/售后转人工。
- 核销成功后同轮仍能发出资料（程序衔接或同轮多 tool）。

**Non-Goals:**

- 不改为纯 API 发消息/核销。
- 不重做 GUI 阶段模板编辑的全部产品形态（可暂时兼容或简化提示）。
- 不在本变更内做多店铺/多模型路由。
- 不恢复 NetworkRouter / sync 旁路作为消息入口。

## Decisions

### D1: 出站落库位置

- **选择**：在 `messaging.send_chat_message` / `send_card_code_guide` 成功后写 `chat_message`（role=`mall_cs`），由 bot/`deps` 传入 `uid`；合成稳定 `msg_id`（如 `out_<uid>_<ts>_<hash>`）。
- **备选**：只在 `bot._flush_buffered_send_text` 落库——会漏掉工具路径里直接发送、且与 messaging 解耦差。
- **理由**：所有真实 DOM 出口收敛到 messaging，落库最不易漏。

### D2: 历史组装

- **选择**：默认最近 20～30 条；单条默认上限提高到 800～1500 字；对含 `pan.baidu.com` 的客服消息优先保留「标题行 + 链接行」，中间可压缩。
- **备选**：每轮从右侧聊天 DOM 全量重扫——准但慢、脆弱，可作为缺历史时的兜底（本变更可选后续）。
- **理由**：先修库内历史性价比最高。

### D3: 单 Agent 取代分 stage Agent

- **选择**：`arun_stage` 主路径改为 `build_agent("UNIFIED", deps)`（或保留函数名但忽略业务 stage）；system prompt 合并咨询/引导/核销/发资料规则；工具集 = 现有工具并集。
- **薄护栏仍走代码**：`S_IGNORE`（横幅）、`S_HUMAN`（敏感词/售后）；其余一律 UNIFIED。
- **备选**：完全删除 stage 模块——迁移成本高，且护栏仍需要一个决策入口。
- **理由**：护栏与业务决策分离，减少规则爆炸。

### D4: 核销成功后发资料

- **选择**：保留「`submit_card_code` success → 同轮可再调 `lookup_product_url` + `send_text`」的 prompt 要求；程序侧若检测到 `_redeem_success` 且本轮未发出网盘，可再跑一次短补充（或强制提醒模型），避免漏发。
- **备选**：硬编码 S3→S4 二次 `arun_stage`——与单 Agent 目标冲突，仅作临时兜底。
- **理由**：优先模型工具链；漏发用轻量程序兜底。

### D5: 已有 stage_config / GUI

- **选择**：UNIFIED 优先读新 prompt；旧 stage 模板配置可映射为「附加口径」或暂忽略并在文档标明。
- **理由**：避免双轨行为不一致。

## Risks / Trade-offs

- [模型漏调核销/发资料] → Mitigation：prompt 明确卡密→必须 `submit_card_code`；程序检测 `_redeem_success` 无网盘则补一轮或告警。
- [模型乱发引导图] → Mitigation：prompt：已有网盘历史禁止 `send_card_code_guide`；历史完整后上下文可自证。
- [出站 msg_id 碰撞] → Mitigation：uid+时间+内容哈希。
- [token 变贵] → Mitigation：历史条数可配置；索引仍全店但保持「最新消息优先」顺序。
- [回归] → Mitigation：tasks 含手工场景清单（好的、资料已发、游泳指代、错误码）。

## Migration Plan

1. 先上出站落库 + 历史窗口（行为向后兼容）。
2. 再切 UNIFIED Agent + 薄护栏；保留旧 `build_agent(stage)` 代码路径一周便于回滚开关（settings 如 `bot.unified_agent=true`）。
3. 观察日志后删除分 stage 主路径与过时 decide 分支。
4. 回滚：关 `bot.unified_agent`，恢复旧 decide+分 Agent（开关存在期间）。

## Open Questions

- GUI「阶段回复」页是否改为「统一 Agent 附加规则」编辑器，还是本变更只读死 prompt？
- 同轮核销后发资料：纯靠模型 vs 强制程序二次调用，上线默认选哪个？（建议：模型优先 + 无网盘则程序补调 lookup/send 一次）
