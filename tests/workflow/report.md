# task-9 工作流 v2（统一事件 / 快通道 / LLM arbiter / 输出校验 / 回执 / 转人工 / 测试模式 / 双端接线）报告

- 负责人：knowledge-engineer（子代理）
- 状态：**完成**；未创建 git commit。
- 工作目录：`C:\Users\myy24\Downloads\pddbot`
- 运行环境：Windows PowerShell，`$env:PYTHONIOENCODING='utf-8'`，`.venv\Scripts\python.exe`（Python 3.11）
- 全程只使用临时 DB/内存 mock；未写真实 `db/pddbot.db`、`raw_chats/`、`logs/`、`.env`，未联网调用真实 LLM / 飞书。

## 1. 最终回归结果（实际命令）

```powershell
cd C:\Users\myy24\Downloads\pddbot
$env:PYTHONIOENCODING='utf-8'

.venv\Scripts\python.exe -m unittest discover -s tests/workflow -t .
# Ran 50 tests in 36.015s → OK（exit 0）

.venv\Scripts\python.exe -m unittest discover -s tests/knowledge -t .
# Ran 90 tests in 46.072s → OK（exit 0）

.venv\Scripts\python.exe -m llm._smoke_test
# 所有 smoke test 通过 ✓（exit 0）

.venv\Scripts\python.exe scripts\workflow_demo.py
# exit 0；stdout 为合法 JSON（7 个合成场景，counts 全部 true）
```

`tests/workflow/test_demo.py` 也以子进程方式跑了 demo 并断言 7 个场景/关键计数，包含在 50 项内。

## 2. 变更文件

### 白名单内（task-9）
| 文件 | 变更 |
|---|---|
| `core/settings.py` | 新增 workflow/bot 测试模式设置默认项；`parse_uid_list` / `current_test_mode()` / `test_mode_allows(uid)`（修正了模块内 `set` 名遮蔽，使用集合推导）；保留 task-8 target keys |
| `knowledge/pipeline.py` **新增** | 统一事件 `normalize_event`、`session_serial`（同 uid 串行/不同 uid 并发）、msg_id 幂等 `event_ingest`、测试模式硬门禁与 skip 计数、`run_pipeline` / `run_pipeline_sync` 全链路、受控工具 `TOOL_SPECS` / `authorize_tool` / `execute_controlled_tool` / `tool_plan` |
| `knowledge/fastlane.py` **新增** | `check_business_hours`（营业时间/夜间模式，Windows 无 tzdata 时常用时区固定偏移兜底）、`match_fastlane`（exact/子串/关键词/字符重叠；三层隔离 approved 语料；命中仍过 policy + 输出校验；pending/rejected/冲突不加载；管理员 FAQ JSON 支持） |
| `knowledge/scenes.py` **新增** | `route_scene`（presale/insale/aftersale；订单/已核销/售后/边界线索）与 `stage_for_scene`（映射旧 stage） |
| `knowledge/output_guard.py` **新增** | `validate_output`：空、emoji、超长（默认 120）、重复/与上一条重复、第三人称执行报告/元叙述、内部报告风格、禁词（退款/赔付/绝对化/效果承诺/站外引导/密钥与提示词泄露/内部工具名）、无依据链接、价格幻觉（金额/原价现价须有 grounding）、AI 身份诚实；`pick_safe_reply`（AI 身份用 `HONEST_AI_REPLY`，其余安全转人工模板） |
| `knowledge/handoff.py` **新增** | 懒建表 `handoff_ticket` / `workflow_state`；`get/update_workflow_state`；`build_handoff`（订单号末 4 位脱敏、手机号/地址/卡密脱敏过滤、slots：uid/scene/intent/product/order_sn_masked/card_status/unresolved_reason/reason/attempted_actions/need_human_do/emotion/urgency/source/trigger rules）；`build_feishu_text`；`save_handoff`（写表 + `action_log(tool='handoff')` + mock/配置飞书）；`list_handoffs` |
| `bot.py` | 统一事件包装 `_process_chat_msg`（规范化 → 测试门禁 → 同 uid 串行 → 原 `_process_chat_msg_locked`）；主循环 `_drain_red_dot_sessions` 与各发送/补发/引导/核销路径二次门禁；`_workflow_v2_pre_route`（快通道/低置信/LLM arbiter → S_HUMAN 或直接快通道回复+回执+游标）；S_HUMAN 分支落 handoff 工单（不重复飞书）；legacy LLM 尾部文案输出校验（失败安全模板+handoff）；`run()` 改用 `runtime.targets.open_target(None, require_send=True, …)`，默认 web 旧行为、client_cdp 异常向上抛不静默回退、client_import 拒绝启动并写 `session_holder["error"]` |
| `llm/tools.py` | 每个工具开头接入测试模式二次门禁（send_text / send_card_code_guide / submit_card_code / lookup_product_url / escalate_to_human）；`make_stage_tools` 对明确非 legacy fulfillment（如 physical）不暴露卡券/核销/网盘资料工具；旧调用未设 fulfillment 保持旧工具集 |
| `core/stage.py` | 仅追加 `scene_plan(context)` / `decide_with_plan(context)` 适配，不改变旧 `decide(context)` 返回二元组 |
| `scripts/workflow_demo.py` **新增** | 离线合成演示（7 场景，stdout JSON，exit 0） |
| `tests/workflow/**` **新增** | `_helpers.py`、`test_pipeline.py`（21）、`test_tools_guard.py`（15）、`test_bot_gates.py`（13）、`test_demo.py`（1）共 50 项 |

### 经 lead/Captain 明确授权的白名单外必要修复
| 文件 | 变更与原因 |
|---|---|
| `knowledge/arbiter.py` | `_fallback_verdict` 的 `allowed_tools` 原先 `list(deterministic.get("allowed_tools") or ALL_TOOLS)` 把 block 的 `[]` 当 falsy 吞掉；修复为 block→`[]`，review/escalate→deterministic 或 `["escalate_to_human"]`，allow→deterministic 或 `ALL_TOOLS`。回归：`电器漏电了`（seed_category_packs approved + approved 电器 profile）→ `block`/`allowed_tools=[]`/`need_human=True`；`我要退款`→`escalate`/`['escalate_to_human']`；`你们店开了多久`→`allow`/含 `send_text`。新增回归测试见 `test_tools_guard.py::...::test_fallback_allowed_tools_block_empty_escalate_human_only`。 |
| `knowledge/baseline_rules.py` | `privacy_other_people` 旧正则 `查(一下|询|下)?.{0,6}(手机号|身份证|住址|地址|订单)` 误把普通客户「查一下订单/查订单」判 block，导致 task-9 受控查单链路无法触达；拆为「查手机号/身份证/住址/通讯录/聊天记录」与「查别人/他人/其他买家(客户/顾客)的订单/信息/地址/电话」两条，仅保留真正隐私请求拦截。lead/Captain 已批准保留。 |

## 3. 实现要点对照

- **通用多品类、去网盘默认**：`fulfillment` 由已审核商品属性/履约解析驱动；仅 `legacy_digital_card` 允许 `submit_card_code` / `send_card_code_guide` / `lookup_product_url`；普通实物/电器/面包/花椒走通用售前/售中/售后与只读查询工具。
- **链路**：统一事件（标准化、`msg_id` 幂等、同 uid 串行）→ 测试硬门禁 → policy 通用硬底线 → 边界即 LLM arbiter → 快通道（营业时间/夜间模式/已审核 FAQ，命中仍过 policy+guard）→ 场景路由 → 三层 RAG（product > category > global，仅 approved）→ 受控工具 + 生成 → 输出校验（重试一次→安全兜底/转人工，硬违规不重试/不发送）→ 发送 + `action_log(tool='receipt')` → 转人工 `handoff_ticket` + 飞书 payload。
- **LLM arbiter 主路径**：`arbiter.adjudicate_boundary`；显式 `llm`/`use_llm=True` 可测；未配置 store `llm.api_key` 时自动纯确定性 fallback（测试/演示不会触发真实网络）；review/escalate/block 一律下游不发送普通生成回复；`overridden_by_floor` 防止降级硬底线；LLM 异常 fallback。
- **测试模式硬门禁**：`bot.test_mode` / `bot.test_mode_uids` / `bot.test_mode_label`；入口 `bot._process_chat_msg`、`_drain_red_dot_sessions`、各发送/补发/引导/核销函数、`llm/tools.py` 每个工具、`pipeline.run_pipeline` 均二次校验；非名单 UID 零 LLM/零发送/零核销/不落库/不推进游标，只累计 skip 计数与日志；`bot.whitelist_uids` 保留但不替代门禁。
- **双端接线**：`bot.run` → `runtime.targets.open_target(None, require_send=True, …)`；默认 web 保持旧 `BrowserSession`；`client_cdp` 不可用抛 `CdpUnreachableError` 等不静默回退；`client_import` 明确 `TargetUnavailable` 拒绝启动并写 `session_holder["error"]`，不建立可发送页面。

## 4. 合成演示 `scripts/workflow_demo.py` 摘要

7 个场景（temp DB；假 LLM allow/review、假 generator、mock 飞书与发送）：

1. `fastlane_faq_hit`：「你们几点上班」→ 已审核 FAQ 直答，`llm_called=false`，`receipt.ok=true`。
2. `rag_llm_allow_reply`：「花椒产地哪里」→ 假 LLM arbiter `allow`（`llm_used=true`）→ 假生成器带四川汉源 grounding → 输出校验通过 → 发送。
3. `llm_review_handoff`：假 arbiter `review` → 不发送生成候选；handoff 工单落库 + mock 飞书 payload（预览含「【转人工工单】」）。
4. `guard_blocks_price_hallucination`：候选「亲，现在只要 9.9 元哦～」→ `price_hallucination` 拦截 → 不发 9.9 元文案，转人工安全模板；`bad_text_sent=false`。
5. `controlled_tool_authorization`：physical 售中 `query_order` 允许、`submit_card_code` 等拒绝（`fulfillment_not_supported`）；legacy 允许 `submit_card_code`；`refund_request_ticket` 未人工确认拒绝。
6. `test_mode_gate`：`bot.test_mode=true`、`uids="demo_allowed"`；非名单 `demo_other` → `skipped_test_mode`、`sent=false`、skip `event:1`、action_log 零新增；名单内 `demo_allowed` → 快通道回复。
7. `off_hours_reply`：23:00（+08）营业时间开启 → 返回配置的非工作时段文案。

`counts`: `scenarios=7, fastlane_hit=true, llm_allow=true, llm_review_handoff=true, guard_blocked_bad=true, test_mode_dropped=true, test_mode_allowed=true, no_network=true, temp_db_only=true`。

## 5. 接口 / 设置 key 清单（给 task-10 GUI / task-6 / task-7）

### 设置 key（`core/settings.py` 默认值）
- 测试模式：`bot.test_mode`（默认 `"false"`）、`bot.test_mode_uids`（逗号/换行分隔 UID，默认空 = 开启时全部拒绝）、`bot.test_mode_label`（默认空）；旧 `bot.whitelist_uids` 保留。
- 快通道/营业时间：`workflow.fastlane_enabled`（true）、`workflow.fastlane_min_score`（0.85）、`workflow.business_hours_enabled`（false）、`workflow.business_hours_start`（09:00）、`workflow.business_hours_end`（22:00）、`workflow.business_tz`（Asia/Shanghai）、`workflow.night_mode_enabled`（false）、`workflow.night_start`（22:00）、`workflow.night_end`（08:00）、`workflow.off_hours_action`（`reply`，可设 `handoff`）、`workflow.off_hours_reply`（非工作时段文案）。
- 边界/生成/校验：`workflow.arbiter_llm_enabled`（true）、`workflow.arbiter_timeout_s`（8）、`workflow.low_confidence_threshold`（0.35）、`workflow.low_confidence_action`（代码默认 `clarify`；`handoff` 立即转人工；未加进 settings 默认表，使用需 `store.get_setting`/缺省即可）、`workflow.unresolved_threshold`（2）、`workflow.reply_max_len`（120）、`workflow.output_guard_enabled`（true）、`workflow.handoff_ticket_enabled`（true）、`workflow.handoff_feishu_enabled`（true）、`workflow.handoff_webhook`（空）。
- 管理员快捷 FAQ（可选，不写 DB 语料）：`workflow.fastlane_faq_json`（list 或 `{rules|items:[...]}`，每项含 `question`/`variants`/`answer`/`keywords`/`negative_keywords`/`intent_key`）。

### 入口函数 / 模块
- 设置/门禁：`core.settings.parse_uid_list(raw)`、`core.settings.current_test_mode()`、`core.settings.test_mode_allows(uid)`；`bot.current_test_mode`、`bot.test_mode_allows`（同函数导出）；`knowledge.pipeline.current_test_mode()`、`test_mode_allows(uid)`、`test_mode_denies(uid, action="")`、`get_test_mode_skips()`、`reset_test_mode_skips()`。
- 工作流：`knowledge.pipeline.normalize_event(raw, source=None)`、`session_serial(uid)`、`run_pipeline(event, *, store=None, context=None, llm=None, use_llm=None, generator=None, send=None, feishu_sender=None, webhook=None, now=None, settings_get=None, providers=None, source=None)`、`run_pipeline_sync(...)`。
  - `event` 字段：`uid / msg_id(或 message_id/id) / content(或 text/message) / from_uid / role / ts / source(web|client_cdp|client_import)`。
  - `send(text, *, uid, meta)` 返回 bool 或 `{ok, sent, message_id, error}`；`generator(prompt, {context, scene, kb})` 可返回字符串或 `{text, tool_calls:[{name,args,explicit_human_confirmation?}]}`；`llm(prompt)` 返回 arbiter JSON；`feishu_sender(**{event,title,text,webhook})`。
  - 返回 dict 关键字段：`ok/status(skipped_test_mode|duplicate|fastlane_reply|replied_llm|rag_reply|clarify|handoff)/action/scene/sent/text/llm_called/llm_used/redeemed/needs_human/trace/events/receipt/handoff/fastlane/policy/arbiter/detection/intent/rag/guard/tools/state`。
- 受控工具：`knowledge.pipeline.TOOL_SPECS`、`tool_plan(scene, *, policy=None, order=None, fulfillment="")`、`authorize_tool(tool_name, *, scene, policy=None, order=None, fulfillment="", explicit_human_confirmation=False)`、`execute_controlled_tool(tool_name, args=None, *, store, uid, scene, policy, order, fulfillment, explicit_human_confirmation, providers, context)`、`execute_controlled_tool_async`。工具名：`send_text`、`query_order`、`query_logistics`、`product_card`、`refund_status`（只读）、`refund_request_ticket`（仅工单/需人工确认/无资金动作）、`send_card_code_guide`/`submit_card_code`/`lookup_product_url`（仅 insale+legacy）、`escalate_to_human`。
- 快通道：`knowledge.fastlane.check_business_hours(*, now=None, settings_get=None)`、`match_fastlane(text, *, store, category_key="", product_key="", order=None, redeemed=None, fulfillment=None, now=None, settings_get=None, policy=None, include_availability=True, extra_grounding=None)`。
- 场景：`knowledge.scenes.route_scene(text, *, order=None, policy=None, detection=None, intent_key="", redeemed=None, has_order=None)`、`stage_for_scene(...)`；`core.stage.scene_plan(context)`、`decide_with_plan(context)`。
- 输出校验：`knowledge.output_guard.validate_output(text, context=None, *, max_len=None, grounding=None, last_sent=None, is_ai_question=None, allow_urls=None, check_ai_identity=True)`（返回 `{ok, action:send|retry|handoff, violations, reasons, length, max_len, text, prices}`）、`pick_safe_reply(violations, is_ai_question=False)`、`normalize_reply(text)`、`SAFE_CLARIFY_TEXT` / `SAFE_HANDOFF_TEXT` / `HONEST_AI_REPLY`（在 baseline_rules）。
- 转人工：`knowledge.handoff.ensure_handoff_tables(store)`、`get_workflow_state(store, uid)`、`update_workflow_state(store, uid, unresolved_count=None, last_scene=None, last_intent=None, last_msg_id=None)`、`build_handoff(uid, *, scene, intent, product, order, ...)`、`build_feishu_text(payload)`、`save_handoff(store, payload, *, feishu_sender=None, webhook=None, feishu_enabled=None)`（返回 `{id,payload,feishu_sent,feishu_error,feishu_text}`）、`list_handoffs(store, uid=None, limit=50)`、`update_handoff_status(store, handoff_id, status)`。本地表：`handoff_ticket(id,created_at,updated_at,uid,scene,status,reason,summary,slots_json,payload_json,source,feishu_sent)`、`workflow_state(uid PK,unresolved_count,last_scene,last_intent,last_msg_id,updated_at)`。
- 双端：继续由 `runtime.targets.open_target(requested_mode=None)` / `open_browser_session(...)` 决定；`bot.run` 已接入 `open_target(..., require_send=True)`。

## 6. 遗留 / 注意事项

1. **旧库基线规则迁移（重要）**：`core/store.py::seed_builtin_policy_rules` 使用 `INSERT OR IGNORE`（dedupe_key 不含 patterns）。已存在的真实 DB（`db/pddbot.db`，非本次测试触碰）若在 `baseline_rules.py` 修复前已 seed 过，仍保留旧的 `privacy_other_people` 宽正则，会继续误拦「查一下订单」。需要 task-6/task-4 owner 做一次基线规则更新/迁移（替换该条规则 patterns 或重建基线规则）；新库/测试临时库已是新正则。本次按边界未改 `core/store.py`。
2. **bot legacy 生成链路**：`bot._process_chat_msg_locked` 仍保留旧 stage/LLM runner 主分支；v2 以 `_workflow_v2_pre_route`（快通道/低置信/arbiter/输出校验/handoff 工单/回执）接入，完整 `run_pipeline` 目前作为统一入口供后续替换/脚本/测试使用。现有 `tests/knowledge` bot 集成断言（普通消息调用 fake `arun_stage` 一次、边界不进 LLM、AI 身份诚实）全部保持。
3. **端到端真实网络未测**：测试/演示全部用假 LLM/generator、mock 飞书/发送、临时 DB；真实 DeepSeek/飞书/拼多多页面发送需在实机环境验证（`llm._smoke_test` 仅编译/本地 smoke 通过）。
4. **Windows 时区**：环境无 `tzdata`，`ZoneInfo("Asia/Shanghai")` 抛 `ZoneInfoNotFoundError`；`fastlane._now_local` 对 Asia/Shanghai 等常用时区用固定偏移兜底（东八区），其他时区在无 tzdata 时回退本机本地时间。
5. **`knowledge/arbiter.py` / `knowledge/baseline_rules.py`**：经 lead/Captain 授权的两处白名单外修复，已列于第 2 节；`tests/knowledge` 90/90 保持通过。
6. **意图草稿**：knowledge-ui 提示 `generate_corpus_drafts` 生成的 29 个 `corpus_intent` 为 pending，`classify_intent` 只用 approved（非 bug，审核后生效）；不影响本次 workflow 测试/演示。
7. 根目录临时文件已清理（`t9_*.txt`、`wf_demo_*.json/txt` 均删除）；测试产物只保留在白名单文件与 `tests/workflow/report.md`。
