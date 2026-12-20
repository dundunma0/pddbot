## 1. Chat history persistence

- [x] 1.1 在 `messaging` 发送成功路径增加 `mall_cs` → `chat_message` 落库（传入 uid、合成 msg_id）
- [x] 1.2 `send_text` 合并发送与 `send_card_code_guide` 成功后都走同一落库钩子
- [x] 1.3 发送失败不写成功历史；补一条简单单测或脚本断言

## 2. LLM history assembly

- [x] 2.1 提高 `_build_user_message` 历史条数默认值（≥20，可配置）
- [x] 2.2 放宽单条截断；对含 `pan.baidu.com` 的客服消息保留标题+链接
- [x] 2.3 确认 `_build_history` 同时返回 user 与 mall_cs，并在日志打印 history_n / 是否含网盘

## 3. Thin rails + unified agent

- [x] 3.1 `stage.decide` 收缩为：横幅→S_IGNORE、敏感/售后→S_HUMAN、其余→UNIFIED（或等价）
- [x] 3.2 新增 UNIFIED system prompt（合并咨询/引导/核销/发资料口径）
- [x] 3.3 `build_agent` / `tools_for_stage`：UNIFIED 暴露全工具集
- [x] 3.4 `bot.py` 主路径对 UNIFIED 调单次 `arun_stage`；去掉按 S2/S3/S4 锁工具的依赖
- [x] 3.5 增加 settings 开关 `bot.unified_agent`（默认 true）便于回滚旧分 stage 路径

## 4. Redeem → deliver same turn

- [x] 4.1 prompt 要求核销成功后同轮 `lookup_product_url` + `send_text`
- [x] 4.2 程序兜底：`_redeem_success` 且本轮未发网盘时补一次发资料（或明确告警）
- [x] 4.3 核销成功继续写入 `order_sn` / `delivered` 标记，与历史落库一致

## 5. Docs and verify

- [x] 5.1 更新 `md/architecture.md`、`md/core_flow_modules.md`：单 Agent + 薄护栏 + 出站历史
- [x] 5.2 手工回归：错误码失败回聊天；资料发完回「好的」不发引导；「你刚才发的」能对上游泳/订单主题；新卡密能核销并发资料
- [x] 5.3 `openspec` 任务勾选完成；准备 `/opsx:verify` 或归档
