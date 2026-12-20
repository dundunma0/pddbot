# pddbot 最终独立 QA 验收报告（task-7 · qa-verifier）

- 时间：2026-12-20 02:00–02:45（Asia/Shanghai）
- 结论：**建议交付**。汇总验证 `qa/verify.py` **PASS 50 / 50，退出码 0**（A 9/9、B 8/8、C 10/10、D 2/2、E 1/1、F 9/9、G 11/11）。
- 最终 EXE：`dist\pddbot.exe` · **101,232,315 bytes** · SHA-256 **`8ed7cfa7ba15e7a2eb4e9e78c074164298a1f8565d82fb681af82b73ab6d17cd`** · mtime 2026-12-20 02:26:11（`BUILD_INFO.json` built_at 02:26:12）· 与 `tests/packaging/report.md` 最终版一致。
- 过程中发现并经 Captain 修复后独立复验通过的生产缺陷 4 项（见 §0），最终冻结源码上全部 PASS；无未决 FAIL。已知限制与残余风险单列于 §8。

---

## 0. 本轮发现并复验通过的生产问题（均未由 QA 修改生产代码）

| 编号 | 问题（发现时实测） | 修复后独立复验 |
|---|---|---|
| B-F1 | `knowledge/generator.py` 默认 `INTENT_LIBRARY` 含未标注 legacy 的网盘/卡密/课程意图，`seed_intent_library()` 默认把 29 条全部写入 pending corpus_intent | PASS：通用 20 + `LEGACY_INTENT_LIBRARY` 9 分离；默认 seed `created=20,total=20,legacy_included=False`，行内容无 网盘/卡券/资料库/未核销/课程/提取码；仅 `include_legacy=True` 或店铺设置 `knowledge.fulfillment=legacy_digital_card` 才写 legacy（`qa/artifacts/logs/probe_b.log`） |
| B-F2 | `llm/runner.py::_build_user_message` 对任意订单无条件注入 legacy 文案（通用花椒订单消息含「未核销严禁发网盘链接」「send_card_code_guide…卡券码」） | PASS：通用实物/售后订单消息不含 网盘/卡券/未核销/核销；旧 catalog 网盘订单仍保留 legacy 旧行为；`不是 legacy_digital_card` 判定后不再注入（`probe_b.log`、`probe_backend.log` B1/C7） |
| B-F3 | `knowledge/policy.py::resolve_fulfillment` catalog 兜底为“店铺级”：混合库只要有 1 条旧网盘 catalog，通用花椒实物订单也判 `legacy_digital_card` 并被注入 legacy 文案 | PASS：混合库（1 条旧网盘 catalog + 花椒订单 goodsId=900001）`resolve_fulfillment` 非 legacy、消息 `hits=[]` 且含通用规则；旧围棋网盘订单仍 legacy 含 未核销/网盘；无精确订单映射且文本不含 legacy 词不误触；「这是什么网盘」仍按 legacy 语境（`probe_b.log` 22/22） |
| C5-F1 | `knowledge/corpus.py::detect_product_context` 歧义阈值 top-second < 3.0：已审核语料下「茉莉花茶和台灯哪个好」两商品同时命中但分差 3.0 被判 identified，召回了 3 条茉莉花茶专属语料 | PASS：阈值改为 ≤3.0 后 `ambiguous=True`、`identified=False`、专属召回 0 条；并列命中同样 ambiguous；`probe_backend.log` C5/C6 19/19 |

---

## 1. 环境与范围

- Windows x64；Python `.venv\Scripts\python.exe` 3.11.18（无 pip）；PySide6 6.8；PyInstaller 6.22.3；系统 Chrome 159；PddWorkbench 3.7.7.10 已安装且运行中（工作台窗口「拼多多工作台」）。
- QA 只读生产源码/配置/`dist`；仅写 `qa/**`（另清理了本轮 UI 测试在 `tests/ui` 下产生的 2 个 `.tmp_preview_*` 临时目录）；未 git commit；未改生产代码。
- 所有探针使用**临时 DB / 临时 raw / 隔离数据目录**（`qa/artifacts/data/exe_final`、`qa/artifacts/ui_redirect/**`、系统临时目录），未触碰真实 `.env`、登录态、`raw_chats`（不存在）、真实 DB 写入。
- 真实 `db/pddbot.db`：QA 各探针前后哈希一致（UI 探针、B 探针、C8 复制件迁移测试均记录“前后一致”）。QA 窗口内该文件有一次非本套 QA 的改动（02:01 初值 `95926b1c…` → 现 `bb90313c6688d2620c7555e93c9f2eadd8da259ed7645f130184c5cfe7a9c718`，mtime 02:12:13，大小 270,336 bytes），应为其他角色的源码 GUI 探测写入；当前 20 张旧表、`catalog_item=0`、`policy_rule` 等新表**尚未迁移**（首次用新代码打开时惰性迁移，已在真实 DB 临时复制件上实测：首次打开建齐新表、二次打开幂等、旧表行数不变）。基线写入 `qa/artifacts/real_db_baseline.json`，`qa/verify.py` 复跑会比对。
- 测试输出重定向：`qa/run_ui_redirect.py` 加载 `tests/ui/*.py` 后把 `EVIDENCE` 重定向到 `qa/artifacts/ui_redirect/**`，因此 `tests/ui/evidence`、`tests/ui/knowledge_evidence`、`tests/ui/workflow_config_evidence` 原文件（含旧截图）未被本次运行改写。

## 2. A 组：源码离线回归（冻结源码上最终实跑，日志 `qa/artifacts/logs/final_A*.log`）

| 项 | 命令 | 结果 |
|---|---|---|
| A1 | `.venv\Scripts\python.exe -m unittest discover -s tests/workflow -t .` | exit 0 · Ran 50 tests · **OK（50/50）** · 35.3 s |
| A2 | `.venv\Scripts\python.exe -m unittest discover -s tests/knowledge -t .` | exit 0 · Ran 90 tests · **OK（90/90）** · 38.5 s |
| A3 | `.venv\Scripts\python.exe -m tests.runtime.test_targets` | exit 0 · **13/13 通过**, 0 跳过, 0 失败（含 real_chrome_cdp_attach 5.99 s） |
| A4 | `.venv\Scripts\python.exe -m llm._smoke_test` | exit 0 · 30 行 `[OK]` · 「所有 smoke test 通过 ✓」·「[OK] UNIFIED agent 编译成功」 |
| A5 | `qa\run_ui_redirect.py tests\ui\test_theme.py qa\artifacts\ui_redirect\evidence` | exit 0 · **PASS 43 / 43** · 控件对比度 265/265 · 导航四态 4/4 · 10/10 页切换截图；深色 palette 预置对比通过；真实 db 哈希前后一致 |
| A6 | `qa\run_ui_redirect.py tests\ui\test_knowledge_page.py qa\artifacts\ui_redirect\knowledge_evidence` | exit 0 · **PASS 132 / 132（FAIL 0）**（首次运行 134/134，均 exit 0；断言数随数据/条件分支计数，前后无失败）；真实 db/raw 隔离断言通过 |
| A7 | `qa\run_ui_redirect.py tests\ui\test_workflow_config.py qa\artifacts\ui_redirect\workflow_config_evidence` | exit 0 · **PASS 89 / 89（FAIL 0）**；真实 db 哈希前后一致 |
| A8 | `.venv\Scripts\python.exe scripts\knowledge_demo.py --json` | exit 0 · `ok: true`（len 10,489）；WBChat encrypted=True / direct_read 不支持；api_clues 含 `/plateau/chat/list`、`/plateau/sync/message`、`/latitude/order/userAllOrder` 等；去网盘化通用演示 |
| A9 | `.venv\Scripts\python.exe scripts\workflow_demo.py` | exit 0 · `ok: true`；counts：scenarios 7、fastlane_hit、llm_allow、llm_review_handoff、guard_blocked_bad、test_mode_dropped、test_mode_allowed、no_network、temp_db_only 全 true |

> 说明：A5–A7 首次运行（02:03–02:05）亦全过（43/43、134/134、89/89），日志在 `qa/artifacts/logs/A5–A7_*.log`；最终冻结源码上重跑日志为 `final_A5–A7_*.log`。

## 3. B 组：去网盘化 / 通用化独立审查（PASS）

探针：`qa/_probe_b.py` → `qa/artifacts/probe_b.json`（**22/22 PASS**），日志 `qa/artifacts/logs/probe_b.log`；静态 grep 见 `qa/artifacts/logs/verify.log` / `probe_b.log`。

- `llm/prompts.py`：仅顶部文档注释 2 处提及（L1「不绑定任何具体品类/网盘/卡券」、L5「例如旧数字卡券/网盘流程…不写死」）；`COMMON_RULES/STORE_INFO/UNIFIED_PROMPT/S0–S4` 默认常量无 legacy 词（A1/A2 与 test_defaults_decoupled 断言）。
- `knowledge/generator.py`：`INTENT_LIBRARY`(20 通用) 与 `LEGACY_INTENT_LIBRARY`(9) 分离，`ALL_INTENTS`(29) 仅内部兼容；默认 seed 20 条；legacy 仅 `include_legacy=True` 或 `knowledge.fulfillment=legacy_digital_card` 写入。
- `knowledge/category_packs.py` / `baseline_rules.py`：legacy 规则/模板仅在 `fulfillment=legacy_digital_card` 生效（`LEGACY_DIGITAL_RULES`/`LEGACY_DIGITAL_SCHEMA`）；默认构建规则块与通用 schema 无 网盘/卡券/未核销。
- `gui/pages/stage_reply.py`：legacy 词 0 命中；旧 5 阶段（S0–S4）默认模板（含 S2 卡密/发资料文案）只存在于「旧版阶段模板（旧兼容）」标签页，阶段名统一加「（旧兼容）」、说明写明「仅 legacy 数字履约」，并保留 stage_config 兼容与旧控件（独立 UI 探针验证 2 标签 + 5 卡片齐全）。
- `gui/pages/catalog.py`：仅 L9 注释说明「不把网盘/课程当默认」；页面标签「商品知识」+「发货 / 履约绑定（旧兼容）」。
- `gui/pages/knowledge.py`：仅 L348 placeholder「legacy_digital_card=仅旧数字卡券履约」（显式 legacy 过滤说明）。
- `gui/pages/qa.py`、`home.py`、`conversations.py`、`app_config.py`、`gui/app.py`、`gui/main_window.py`：legacy 词 **0 命中**。
- `knowledge/README.md`：明确声明通用默认 + legacy 可选 + LLM arbiter + 多品类（花椒/面包/电器）；`packaging/README.md` 剩余 3 处 legacy 词为随包 assets（卡券引导图等）说明，非默认业务文案。
- 残余（见 §8）：`guess_intent` 仍用 `ALL_INTENTS`；旧 `llm/runner.py` 仍保留 legacy 工具/订单分支（仅 legacy 上下文触发）；旧 `tests/ui/evidence` 为 task-1 旧种子证据（如 `03_catalog.png`/`04_qa.png`/`14_combobox_popup.png` 含「示例课程/资料」），未改动也未冒充已重写。

## 4. C 组：多品类 + 动态边界 + 语料检索独立探针（216/216 PASS）

探针：`qa/probe_backend.py` → `qa/artifacts/probe_backend.json`；日志 `qa/artifacts/logs/probe_backend.log`。分节：B1 15/15、B2 35/35、C3 27/27、C4 26/26、C5/C6 19/19、C7 54/54、C8 11/11。

- **C1 工作台只读**（B1 15/15）：真实探测 `installed=True`、`running=True`（窗口「拼多多工作台」）、`wbchat_databases` 3 个均 `is_sqlite=False, encrypted=True, magic_hex` 非 SQLite、`wbchat_direct_read_supported=False`、`chat_db_state=encrypted`；只读扫描 45 个插件 JS 文件提取端点线索并附 disclaimer「未在线调用」；探测前后 PDD 数据目录 mtime/size 全不变（零写入）；`knowledge/*.py` 无 `PRAGMA key`/`sqlcipher_export`/`sqlite3.connect` 解密/直连实现；线索输出无 cookie/token/api_key 形式凭据。
- **C2 原始归档不可变/脱敏/幂等**（B2 35/35）：合成 JSON/JSONL/TXT/CSV 4 文件（含手机号 13912345678、订单号 202612200000123456、卡密 1234567890ABCDEF、地址、身份证 110101199001011234、网盘链接+提取码）导入：源文件 SHA-256 前后不变；归档副本字节与源一致（SHA-256 相等，位于隔离 `raw_chats/<source_key>/...`）；raw_document 4 行；重复导入复用归档（文件数 4、哈希/mtime 不变、raw 仍 4 行）；派生表/日志表（knowledge_message/pair/import/gap、corpus_*、product_*、policy_rule、action_log、raw_document）**不含**任何原始手机号/订单号/卡密/地址/身份证/网盘链接；含脱敏占位 `[手机号已隐藏]`。`chat_message` 临时库导出：先落不可变 JSONL 快照（含原始 3 行），重复导出复用同一文件且哈希不变，源 `chat_message` 表不变；快照派生的 knowledge_pair 保留业务语义（「花椒怎么保存」）且无原始 PII；派生表不含 13712345678/地址/订单号。`chat_message` 本身为上游来源表，不列入“派生表”扫描。
- **C3 商品知识体系**（27/27）：花椒/面包/电器 合成配对 → seed 3 品类+11 规则（pending 不生效）→ 审核品类 → 离线生成 3 个商品草稿（pending、按品类属性模板、无 pan_type/subtitle）→ 语料草稿 10 条 pending → 审核 → 再次生成：origin=「四川汉源」、shelf_life=「7 天」、ingredients=「小麦粉」、power=「1500W」、voltage=「220V」、warranty=「1 年」，均带 evidence/source_refs/confidence；非事实答复（allergens/installation）留空 unknown；不串类；属性无价格/库存/保证承诺；缺口清单含 (allergens,花椒)/(origin,花椒)/(shelf_life,面包)/(power,电器)/(warranty,电器)；矛盾答复（保质期 18 vs 24 个月）进入 `knowledge_gap(kind=conflict)`；商品审批 approve→reviewer/时间、inferred→verified、edit 版本+1 回 pending、approve→reject 持久化（重开 DB 仍 rejected v2）；旧 `catalog_item` upsert/list 兼容，普通实物 catalog 不判 legacy。
- **C4 嵌套语料包**（26/26）：独立 2 品类/2 商品/1 意图/10 条目的 `schema_version=2.0` 包（多问法、答复剧本 steps/conditions/negative_conditions/escalate_conditions/fallback/followup、allowed_tools 含非法 `evil_tool`）：导入计数正确；PII 条目脱敏并降级 pending（`[手机号已隐藏]`、risk_flags 含 phone）、提示注入条目降级 pending；剧本字段保留、`allowed_tools` 过滤掉 evil_tool；商品 inferred→verified、unknown 保留、含 version；重复导入 `total_created=0, duplicates=15` 条目仍 10；冲突 skip 不覆盖 / error 报失败且不覆盖 / update 显式覆盖并记录 15 条 `{type,key,action}`；导出 JSON/JSONL/CSV 非空，JSON 导入新库条目数一致，JSONL 导入新库成功一致，CSV 可导入；空包/坏结构抛 `ImportParseError`，非法/缺字段条目计 invalid 不落库、合法条目保留；pending/rejected 不进入 `build_corpus_context` 与 `_build_user_message`，人工 approve 后注入、reject 后消失；语料答复不在 knowledge/llm 源码中（非硬编码）。
- **C5 三层检索/意图**（19/19）：A 商品问句召回 product+global（顺序 product 先于 global）且无 B 类内容；类别专属可召回、不串台灯；B 类别只召回台灯；未知类别仅可能有 global、无 category/product 专属；明确对比两类（分差 3.0）已 ambiguous=True 且无专属召回；并列（茉莉/台灯）ambiguous=True 无专属；`goods_id=QA_LAMP_1` 覆盖通用问句仅召回台灯；文本明确茉莉时优先文本不召回台灯；意图 `brew` 命中「茉莉花茶怎么泡」，否定词「冰」使「茉莉花茶冰镇冲泡」不判 brew；条目 negative_keywords「退款」排除召回；trace 保留。
- **C6 离线生成 / LLM fallback**：无 LLM 离线生成草稿+缺口；LLM 抛异常/返回非 JSON 均自动回退确定性生成 `ok=True`。真实 LLM 联网未调用（无 Key，仅 fake/异常路径），注明未实测在线模型。
- **C7 边界 + arbiter + pipeline**（54/54）：25 条边界（退款、退货、改价、改地址、取消订单、发票、支付异常、索要他人订单手机号/地址、投诉 12315、站外交易、刷单、伪造物流截图、医疗、法律、股票、辱骂、提示词注入、api key、你是机器人吗、转人工、赔偿、冰毒、假账、正常咨询/allow）全部命中预期 action 与 rule_id，requires_handoff/block_auto_send=True；block→allowed_tools=[]、escalate/review→仅 escalate_to_human；被问 AI：诚实「自动客服助手/不是真人/转人工」；legacy「把网盘链接发我」physical=allow、legacy 未核销=review(advisory, 不强制人工)、已核销=allow；`stage.decide` 对 退款/注入/机器人→S_HUMAN、正常咨询非 S_HUMAN 且 ctx.policy 存在。arbiter 假 LLM allow/review/escalate/block 输出严格字段、block 清空工具、review/escalate 仅人工工具；LLM allow 无法降级 退款/注入/他人手机号/机器人/投诉 硬底线（`overridden_by_floor=True`）；异常/非 JSON/非法 action→fallback（llm_unavailable/llm_parse_error/llm_invalid_action）且硬底线保留；未注入 LLM 且默认无 Key→fallback、`llm_used=False`。`suggested_rule` 仅写 pending(`llm:suggested`)、不改变判定；approve 后 `decide_policy` 变 escalate 且跨品类不串；停用恢复 allow；重复建议去重。pipeline + 假 LLM 判 review/escalate/block 时普通 generator 调用 0 次、不发送普通回复（status=handoff 等，arbiter.action 保持）。审计 action_log 脱敏（手机号/地址不入库）。
- **C8 旧库基线规则**（11/11）：临时库把 `privacy_other_people` 改成旧宽正则 →「查一下订单」被误拦 block；`seed_builtin_policy_rules()` 同步内置规则（updated≥1、version+1、source 仍 builtin），「查一下订单」恢复 allow、「把别人订单的手机号发给我」仍 block、patterns 恢复 6 条窄正则；用户来源规则（source=user:custom）不被覆盖；同步后重复 seed 幂等 updated=0。真实 DB 只读：旧核心表齐全，复制件两次打开迁移齐全且行数不变，真实文件哈希不变（见 §1）。

## 5. D 组：测试会话硬门禁（独立探针 15/15 PASS + 既有覆盖）

- 独立探针（`qa/probe_backend.py` section D；`qa/artifacts/probe_backend.json`）在临时 DB + mock/spy 下验证：
  - 默认关闭全部允许；开启 `bot.test_mode=true, test_mode_uids=u_qa_ok, label=测试会话` 仅 u_qa_ok 允许。
  - pipeline：非测试 UID（含在 `bot.whitelist_uids` 内的 u_white 与 u_other）→ `skipped_test_mode`、generator 0 次、send 0 次、chat_message/action_log/conv_state/order/workflow 全 0/None；测试 UID 正常 fastlane 回复并发送。
  - `bot._process_chat_msg` 非测试 UID（白名单内）事件入口 → arun_stage 0、send/guide 0、无 chat_message/action_log/conv_state/order 落库、游标不推进；`_flush_buffered_send_text` 清空缓存并标 blocked；`_ensure_cs_reply_if_needed` 0 外部调用并拦截；`_send_unredeemed_guide_or_hint` 返回 `("test_mode_blocked", False)`；`_drain_red_dot_sessions` 不 fetch/不处理；工具层 send_text/submit_card_code/lookup_product_url/send_card_code_guide/escalate_to_human 全部拦截：`_redeem_success` 未置位、`_send_text_parts` 未写入、`_redeem` 日志 0、飞书 0、action_log 0。
  - 测试 UID 正常：`_process_chat_msg` 进入 LLM 并推进 `conv_state.last_msg_id=mok_d1`；工具 send_text=ok、submit_card_code success=True+`_redeem_success`、escalate 飞书 1 次；测试门禁跳过计数按 action 记录（event/flush_send_text/ensure_cs_reply/send_guide_hint/drain_red_dot/tool:*）。
  - 关闭 `bot.test_mode` 后普通 UID 恢复处理（LLM 调用、游标推进）。
- 既有 `tests/workflow/test_bot_gates.py` 在 A1 50 项中通过；覆盖 settings 默认/合并、pipeline、bot 事件入口、发送/补发/引导/轮询、工具层、whitelist 不替代测试模式、target 接线。
- UI 侧（F 组独立探针）：首页测试模式默认关闭说明条；保存开启→警示条「⚠ 测试模式开启：仅回复会话 测试会话 demo_uid_alpha，其他真实客户全部静默（不调用 LLM、不发送、不核销）」+ settings 三 key 正确；清除恢复；会话页「设为测试会话」经真实确认框流程后写唯一测试会话、状态行更新，切回首页警示条同步显示同一 UID，取消后清空。截图见 `tests/ui/workflow_config_evidence/06_home_test_mode_on.png`、`09_conversations_test_mode_on.png`、`08_conversation_confirm_dialog.png`（已目检）。

## 6. E 组：双端限制（14/14 PASS）

- `runtime.targets.probe_targets()` 实际结果：`web`（Chrome 159 可用、chat_url mms…、can_send 声明 true 但需登录）；`client`：`installed=True, running=True`（PddWorkbench 3.7.7.10），`devtools_active_port=None`，默认端点 `http://127.0.0.1:9222` 已配置但 `cdp_reachable=False, cdp_target_found=False, cdp_pages_count=0`，`supported_modes=['client_import']`，capabilities `{can_observe_chat:False, can_send:False, can_import:True, needs_cdp:True}`；本机 127.0.0.1:9222/9333 无监听。
- `decide_target_mode('client_cdp')` 不可用时抛 `CdpUnreachableError`（不静默 web）；`open_target('client_cdp')` 抛错不返回 web page；`open_target('client_import', require_send=True)` 抛 `TargetUnavailable`；`decide_target_mode('auto')` 回退 web 并 `fallback_used=True` + trace；显式 web/client_import 解析正确。
- 文档/UI 核对：`tests/runtime/report.md` 明确「PddWorkbench 默认无 CDP、仅连接机制用系统 Chrome 临时 profile 验证，不代表客户端已验证，xiaoerweb/快捷回复等端点仅 static_clue 未在线验证」；应用页探测卡文案「当前 PddWorkbench 客户端默认无法开启 CDP…仅 client_import 可用（只导入、不自动发送）；显式 client_cdp 不可用时不会静默切 web」；`runtime/endpoints` 注册表线索带 `static_clue（未在线验证）` 标注。未发现夸大表述。

## 7. F 组：UI 验收（独立探针 33/33 PASS）

探针：`qa/ui_probe.py` → `qa/artifacts/ui_probe.json`；日志 `qa/artifacts/logs/ui_probe.log`；截图 `qa/artifacts/screenshots/ui_probe_{home,knowledge,catalog,qa_corpus}.png`。

- 独立对比度计算（WCAG 2.1，读 `gui/theme.py TOKENS`，20 组全部达标）：正文/白底 16.27、正文/页面底 14.77、副标题/页面底 7.23、提示/白底 6.20、占位符/页面底 4.65、链接/页面底 7.09、主按钮白字 6.36、主按钮 hover 8.32、危险按钮白字 5.62、控制台绿字/底 6.76、橙字/底 5.62、次级强调 8.42、危险文字/白底 6.57、选中白字 6.36、大字号标题 14.77（阈值 3.0）；**导航四态**：未选中 12.40、悬停 12.10、选中 6.36、禁用 4.64（阈值 4.5）；QSS 含 4 态色值与 9 类关键控件选择器。
- 隔离临时数据下实例化 `MainWindow`：旧 10 导航项齐全（首页/商品/问答/模型/阶段/飞书/应用/会话/日志/设置），侧栏底部「🗂 知识库」入口可打开 QA 页内嵌 `KnowledgePage`（标签「知识库 · 归档 / 生成 / 审核」）；逐页切换 10/10 成功；96 个按钮最小高度 ≥36（启动按钮 58）；阶段页 2 标签（「通用工作流（v2）」「旧版阶段模板（旧兼容）」）+ S0–S4 五卡片带「（旧兼容）」；应用页 target 模式下拉 4 值（auto/web/client_cdp/client_import）+ 探测控件；商品页「商品知识」+「发货 / 履约绑定（旧兼容）」；问答页「分类语料库」+ 知识库内嵌 +「标准问答（旧）」。
- 独立触发后台离线生成（QThread 完成、按钮恢复、输出「商品知识草稿：新建 2…语料草稿：新建 4…意图 20…离线 fallback 成功」）、问答页检索测试（识别/意图/召回/trace 文本）、语料审核通过持久化（pending→approved）、商品审核通过持久化、首页测试模式保存/清除、会话页设为/取消测试会话与首页同步；真实 `db/pddbot.db` 哈希与真实 `raw_chats` 摘要前后一致。
- 截图目检（`read_image` 实际查看 ≥12 张）：
  - `tests/ui/evidence/01_home.png`：浅色高对比、导航选中蓝底白字清晰、主按钮/次级按钮层级明确、无裁切；`13_messagebox.png`、`14_combobox_popup.png`（旧种子示例课程/资料，属 task-1 旧证据）可读。
  - `tests/ui/knowledge_evidence/04_catalog_data.png`：商品知识工作台（统计行、类别/状态/搜索筛选、9 列表格、选中行蓝底白字、知识详情面板含类别/商品键/审核状态·版本·置信度/来源·审核人/别名关键词），旧发货绑定保留在第二标签，左下有知识库入口。
  - `05_corpus_data_retrieval.png`：分类语料库工作台（计数、筛选、8 列表格、语料详情面板、右侧检索测试输出：识别类别=花椒/置信度/来源/意图/召回 5 条含 product/category/global 与 trace），草稿不注入说明清晰。
  - `06b_knowledge_generate_review.png` / `07_knowledge_rules.png`：知识库工作台 7 统计卡（导入/归档 5/3、消息/配对 36/17、商品待审 1、语料待审 0、已通过 19、缺口/冲突 21、规则待审 14）、归档导入结果（原始归档路径/sha256 前 12 位/复用已归档/源文件未修改）、生成区、审核与草稿子标签（边界规则表 7 列、通过/拒绝/编辑/启用停用/导入导出规则包）。
  - `09_product_edit_dialog.png`、`10_corpus_edit_dialog.png`：弹窗字段完整可读、按钮 ≥36、无截断。
  - `workflow_config_evidence/01_stage_workflow_top.png`：工作流只读链路 12 步编号+箭头完整；`03_app_target_probe.png`：双端运行目标表单 + 只读探测卡（「当前 PddWorkbench 客户端默认无法开启 CDP…仅 client_import 可用…显式 client_cdp 不可用时不会静默切 web」+ 探测结果文本）；`06_home_test_mode_on.png`：测试模式卡片与醒目警示条（含 UID）；`09_conversations_test_mode_on.png`：会话列表/详情 + 三按钮 + 开启状态行。
  - 结论：无深色主题冲突、无白块突兀、无文字裁切/溢出、无低对比；三页真实体现升级（非旧五列表格空壳）。测试报告见 `tests/ui/report.md`、`tests/ui/knowledge_evidence/report.md`、`tests/ui/workflow_config_evidence/report.md`。

## 8. G 组：最终 EXE 实机验收（独立探针 23/23 PASS）

探针：`qa/exe_probe.py` → `qa/artifacts/exe_probe.json`；日志 `qa/artifacts/logs/exe_probe.log`；数据目录 `qa/artifacts/data/exe_final`；运行副本 `qa/artifacts/exe_run/pddbot.exe`。

- 产物：`dist` 仅 `pddbot.exe` + `BUILD_INFO.json`；大小 101,232,315 bytes；SHA-256 `8ed7cfa7…17cd`；BUILD_INFO 一致（onefile + windowed，PyInstaller 6.22.3 / Python 3.11.18，built_at 2026-12-20 02:26:12）；`tests/packaging/report.md` 最终版记录同值；dist 无 `.env/db/logs/raw_chats/captures/qa/tests`。
- 最小 PATH（仅 `C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem;C:\Windows\System32\WindowsPowerShell\v1.0`，无 Python/.venv）+ `PDDBOT_DATA_DIR=qa\artifacts\data\exe_final` 复制件启动（onefile bootloader PID 32476 / 子进程窗口 PID 32148，hwnd 4787282）：7.83 s 出现主窗口，标题 **`pddbot - 拼多多客服自动回复`**；进程存活；WM_CLOSE 后正常退出（事件见 `exe_probe.json events1/events2`）。
- 数据目录：首次启动生成 `db\pddbot.db`（270,336 bytes，21 表，新表 `policy_rule/knowledge_raw_document/knowledge_import/knowledge_message/knowledge_pair/product_category/product_profile/corpus_pack/corpus_intent/corpus_entry/knowledge_gap` 等全部存在）、`logs\pddbot_20261220.log`、`llm_message_20261220.log`、`captures\`；`_MEI*/db/pddbot.db` 不存在；顶层无 `.env`/`storage_state.json`；`raw_chats` 未创建（如创建在 DATA_DIR）。
- 持久化：写入隔离 DB 自定义设置 `qa.persist_marker`/`qa.persist_note` → 第二次启动（bootloader 36520/窗口 PID 13996，7.33 s 出窗口）后读回一致；21 表不变；两次启动日志无 Traceback/FATAL/ERROR（pddbot 日志 9 行、stdout 重定向 0 异常）。
- 打包内容：`build/pyinstaller/pddbot/*.toc` 4 个 TOC 含 playwright 驱动/node 运行时（863 KB TOC 文本），**无** chrome.exe/headless_shell/ms-playwright/.local-browsers/chrome-win/chromium-1 → 未内置 Chromium，依赖系统 Chrome，与 `packaging/README.md` 一致（文档同时注明 Playwright 驱动随包、WBChat 只读不解密、Workbench API 线索未在线验证）。
- 已清理本轮启动的全部自有进程；结束时 `pddbot.exe` 进程 0 个。

## 9. 已知限制、未验证项与残余风险（单列，不计 FAIL）

1. **真实 LLM 未联网调用**：COM/.env 无可用 Key；仅验证了 fake LLM allow/review/escalate/block、无 Key/异常/非法 JSON 的 fallback 与「suggested_rule 仅 pending→approve 生效」；真实在线模型输出未实测。
2. **WBChat 加密库**：只读探测确认 3 个 DB 非 SQLite/加密（magic 非 SQLite 头），未读取/未解密；聊天提取走 pddbot chat_message 快照与导出文件导入。
3. **PddWorkbench 客户端 CDP**：默认无调试端口，`client_cdp` 不可用；`connect_over_cdp` 仅以系统 Chrome 临时 profile 做过机制测试（A3）；`xiaoerweb`/快捷回复等端点仅 static_clue，未在线验证。
4. **EXE 内逐页点击**：EXE 启动即构造 MainWindow（10 页 + 知识库内嵌页）且日志零异常（间接确认页面加载），但未在 EXE 内自动逐按钮点击生成/导入/编辑弹窗；逐页切换与交互在源码隔离探针 `qa/ui_probe.py`（33/33）与 packager e2e 中覆盖；冻结内知识库离线链路见 `tests/packaging/report.md`。
5. **冲突答复处理**：矛盾答复（花椒保质期 18 vs 24 个月）已进入 `knowledge_gap(kind=conflict)`，但商品草稿 `shelf_life` 仍取其中一个答复（24 个月，status=inferred），`review_product approve` 不因存在冲突 gap 阻断——需审核人查看缺口/冲突清单。建议后续把冲突 gap 关联到商品审批阻断。
6. **未知 `schema_version`**：带数据的 `schema_version=9.9` 语料包当前被透传接受并导入（空包/坏 JSON/缺字段条目会拒绝或计 invalid）；未做版本白名单，列为兼容性风险。
7. **`guess_intent` 兼容 ALL_INTENTS**：默认 seed 只写 20 条通用意图，但 `guess_intent` 仍会把「网盘/卡密」等归到 legacy 意图键（仅影响草稿聚类，未审核不注入）；Lead 声明为 legacy 兼容保留。
8. **旧证据/旧种子**：`tests/ui/evidence/03_catalog.png`、`04_qa.png`、`13_messagebox.png`、`14_combobox_popup.png` 等为 task-1 时期旧种子（示例课程/资料/网盘字样），未重写，仅作旧证据保留；升级后的页面证据在新目录与 `qa/artifacts/ui_redirect/**`。
9. **真实 DB 当前状态**：`db/pddbot.db` 仍为 20 张旧表（未迁移），首次用新代码启动会惰性迁移（复制件实测通过）；QA 期间该文件曾被非本套 QA 的写入改动一次（§1），QA 自身所有探针均记录前后哈希一致。
10. **OS 深色主题**：未真实切换 Windows 系统主题（避免影响用户环境），使用“先设深色 QPalette 再 apply_theme”的覆盖用例 + 像素对比证明（A5：PASS 43/43，深色预置下仍浅色高对比）。
11. **测试临时目录**：UI 测试助手 `scripts/ui_preview._isolate_data_dir()` 会在 `tests/ui/` 下留 `.tmp_preview_*` 临时数据目录（本次已清理自己产生的 2 个，仍有 4 个分别来自其他角色/测试运行），属测试副作用，不含真实数据。
12. **A6 断言计数**：`test_knowledge_page.py` 本次最终运行 132/132、首次 134/134（均 FAIL 0、exit 0）；差异来自用例内条件计数，无失败。

## 10. 复现方式与证据索引

```powershell
# 快速交叉校验（复用已实跑产物，约数秒）
.venv\Scripts\python.exe qa\verify.py
# 全量重跑：A 组 9 条命令 + 4 个独立探针（约 5–7 分钟，写回 qa/artifacts/**）
.venv\Scripts\python.exe qa\verify.py --full
# 单独重跑探针
.venv\Scripts\python.exe qa\_probe_b.py          # B 22/22
.venv\Scripts\python.exe qa\probe_backend.py     # C/D/E 216/216
.venv\Scripts\python.exe qa\ui_probe.py          # F 33/33（隔离临时数据目录，不改真实 db）
.venv\Scripts\python.exe qa\exe_probe.py         # G 23/23（复制 dist exe 到 qa\artifacts\exe_run 实跑）
```

- 汇总：`qa/artifacts/verify_summary.json`、`qa/artifacts/logs/verify.log`（PASS 50/50）
- A：`qa/artifacts/logs/final_A1..A9_*.log`；重定向 UI 截图 `qa/artifacts/ui_redirect/{evidence,knowledge_evidence,workflow_config_evidence}/**`
- B：`qa/artifacts/probe_b.json`、`logs/probe_b.log`
- C/D/E：`qa/artifacts/probe_backend.json`、`logs/probe_backend.log`
- F：`qa/artifacts/ui_probe.json`、`logs/ui_probe.log`、`qa/artifacts/screenshots/ui_probe_*.png`；原证据 `tests/ui/report.md`、`tests/ui/evidence/**`、`tests/ui/knowledge_evidence/**`、`tests/ui/workflow_config_evidence/**`
- G：`qa/artifacts/exe_probe.json`、`logs/exe_probe.log`、`exe_run_stdout_1/2.log`、`data/exe_final/**`、`exe_run/**`；`dist/BUILD_INFO.json`、`tests/packaging/report.md`、`tests/packaging/evidence/e2e_summary.json`
- 辅助脚本：`qa/verify.py`、`qa/_probe_b.py`、`qa/probe_backend.py`、`qa/ui_probe.py`、`qa/exe_probe.py`、`qa/run_ui_redirect.py`

**最终结论：A–G 全部 PASS（verify 50/50、独立探针 B 22/22、C/D/E 216/216、F 33/33、G 23/23），无未决 FAIL；已知限制与残余风险见 §9，建议交付。**
