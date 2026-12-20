## Why

硬编码 `stage.decide` 把会话切成 S0–S4，再配残缺的本地聊天历史（客服发出去的话几乎不落库、喂给模型时还截成 6×120 字），导致模型「看不到自己刚发的游泳资料」、乱答围棋、资料发完后仍甩核销步骤。需要把**完整会话上下文**交给一个统一 Agent，由模型像 tool-call 一样决定回复还是核销/发资料，只保留极少安全护栏。

## What Changes

- 每次经 DOM 发出的客服文本/引导图说明写入 `chat_message`（role=`mall_cs`），保证下一轮 LLM 能看到完整往来。
- 加长/放宽喂给 LLM 的历史窗口与单条截断；网盘长文保留关键摘要（标题/链接）而非砍成无意义碎片。
- **BREAKING（行为）**：弱化并最终去掉按 stage 分 Agent 的主路径；改为单一 Agent + 全套工具（`send_text` / `submit_card_code` / `send_card_code_guide` / `lookup_product_url` / `escalate_to_human`），模型自行选择 tool 或直接回复/不回。
- `stage.decide` 收成薄护栏：仅横幅忽略、敏感词/售后转人工；其余业务判断交给 Agent。
- 保留「核销成功后自动发资料」的程序衔接（或由同轮工具链完成），避免客户多发一轮。
- 更新相关 prompt / 文档，去掉「必须先 decide 再锁工具」的叙述。

## Capabilities

### New Capabilities

- `chat-history`: 客服出站消息落库与 LLM 历史组装（完整度、截断策略、与红点入口的衔接）。
- `unified-agent`: 单 Agent 接待循环：全工具可用、薄护栏、以最新客户消息 + 完整历史决策。

### Modified Capabilities

- （无既有 openspec/specs 能力需改；本变更新增上述能力。）

## Impact

- 代码：`bot.py`、`core/stage.py`、`llm/runner.py`、`llm/tools.py`、`llm/prompts.py`、`tools/messaging.py`（出站落库钩子）、可能 `core/store.py`。
- 行为：同一客户话可能不再走固定 S2/S3；依赖模型选工具，需用薄护栏与 prompt 约束防漏核销/乱发引导。
- 文档：`md/architecture.md`、`md/core_flow_modules.md` 等与 stage 流水线相关段落。
- 风险：去掉硬 stage 后，错误码重试、已发资料再确认等需靠历史 + prompt/少量规则兜住。
