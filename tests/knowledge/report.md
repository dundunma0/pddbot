# task-4 完成报告：通用多品类知识/边界后端（knowledge-engineer）

## 1. 结果总览

| 验证 | 命令 | 结果 |
|---|---|---|
| 知识库全量单测 | `.venv\Scripts\python.exe -m unittest discover -s tests/knowledge -t .` | **90/90 OK**（Ran 90 tests, OK） |
| 旧 smoke 回归 | `.venv\Scripts\python.exe -m llm._smoke_test` | **exit 0，所有 smoke test 通过 ✓** |
| 离线演示 | `.venv\Scripts\python.exe scripts\knowledge_demo.py --json` | **exit 0**，详见 §6 |

说明：所有测试只用临时 SQLite + 临时 `raw_chats`（`tests/knowledge/_helpers.py`），不触碰真实
`db/pddbot.db`、真实 `raw_chats`、`.env`、`storage_state.json`；demo 测试还断言真实 DB 大小/mtime 与
真实 raw 目录未被写入。未修改 `gui/**`、`core/config.py`、`core/settings.py`、`runtime/**`、`tools/catalog.py`、
`dist/**`、`build/**`、`packaging/**`、`qa/**`、`tests/ui/**`、`tests/packaging/**`。

## 2. 本轮通用化改造（按 Captain 要求）

### A. 整系统去网盘/去课程默认化
- `llm/prompts.py` 全部重写为**通用电商客服底线**：`COMMON_RULES`、`STORE_INFO`、S0–S4、`UNIFIED_PROMPT`
  不再含百度网盘/资料库/卡券/未核销/提取码/课程/网盘等默认绑定；具体履约规则（legacy 数字卡券/网盘）
  只由 `knowledge.policy.build_rules_block` 在 `fulfillment=legacy_digital_card` 时动态注入。
- 默认规则：`knowledge/baseline_rules.py` 中 `BASELINE_RULES` 是通用底线（数据写入 `policy_rule` 表，
  `scope=baseline`，`source=builtin:baseline`）；`LEGACY_DIGITAL_RULES` 仅 `fulfillment=legacy_digital_card`
  生效（`unredeemed_share_request` advisory review、`legacy_redeem_allow` allow）。
- 默认属性模板：`category_packs.GENERIC_ATTRIBUTE_SCHEMA`（brand/spec/color/package/material/audience/
  usage/notes）与 `LEGACY_DIGITAL_SCHEMA` 分离；`schema_for(category_key, cat_record, fulfillment)` 按
  「已存品类 schema > 内置品类包 > legacy（仅 legacy 履约）> 通用」解析。
- 测试断言：`tests/knowledge/test_defaults_decoupled.py`
  - 默认 prompts 全部 stage 不含 百度网盘/资料库/卡券/未核销/提取码/课程/网盘；
  - 默认 `policy.evaluate("把网盘链接发我")`（无 fulfillment）为 allow；
  - 默认规则块不含 legacy 词；通用 schema 不含 pan_type/deliver_method/subtitle；
  - `knowledge/README.md` 存在且声明通用默认 + arbiter + legacy 可选。

### B. LLM 动态边界判定 `knowledge/arbiter.py`
- `adjudicate_boundary(message, context, *, llm=None, use_llm=True, store=None, timeout_s=None)`：
  输入最新消息 + 最近对话 + 识别类别/商品/履约 + 商品知识 + 已审核规则块（`build_rules_block`），
  经现有 LLM 配置（`llm.client.get_chat_model`，无 key 抛错）输出严格 JSON：
  `action(allow/review/escalate/block), scene(presale/insale/aftersale/unknown), risk_level,
  matched_rule_ids, reasons, required_slots, forbidden_actions, allowed_tools, need_human,
  confidence, clarifying_question, suggested_rule(可选)`。
- **硬底线地板**：确定性 `policy.evaluate` 已审核规则/通用底线为地板，最终动作 = `max(LLM, floor)`；
  LLM 只能加严不能降级/取消（`overridden_by_floor` 标记）；review/escalate → 仅 `escalate_to_human`，
  block → `allowed_tools=[]`；诚实回答 AI 身份规则 `ai_identity` 不可被 allow 覆盖。
- **fallback**：无 key/异常/超时/非 JSON/非法 action/`use_llm=False` → 确定性 fallback，字段齐全，
  `fallback=True, llm_used=False, fallback_reason=llm_unavailable|llm_parse_error|llm_invalid_action|llm_disabled`；
  advisory-only legacy review fallback `need_human=False`（由 tools 层硬拦截）。
- **审计**：每次判定写脱敏摘要（`mask_pii` 处理 preview）到 `action_log(tool='adjudicate_boundary',
  stage='arbiter')` 并 logger；测试断言手机号/地址不落库。
- **规则沉淀闭环**：`adjudicate_and_record(store, message, context, ...)` 把 `suggested_rule` 写入
  `policy_rule(status='pending', source='llm:suggested')`（内容指纹生成 rule_id 去重），返回
  `recorded_rule_id/recorded_rule_status/recorded_rule_duplicate`；人工 `review_policy_rule approve`
  + `enabled` 后改变 `decide_policy` 判定；task-9 可注入假 LLM 调用（service 暴露
  `knowledge.service.adjudicate_and_record(message, context, store=..., llm=..., use_llm=...)`）。
- 测试：`tests/knowledge/test_arbiter.py` 10 项（allow/review/escalate/block、不可降级、
  review/escalate 保留、AI 诚实、解析失败/非法 action/异常/超时/关闭 LLM、默认无 key fallback、
  advisory fallback、审计脱敏、建议规则 pending→approve→生效→停用→重复去重、非法建议不记录）。

### C. 数据化边界规则（`policy_rule`）+ 多品类样例
- 新表 `policy_rule`（`id/dedupe_key/rule_id/title/scope/category_key/product_key/fulfillment/
  trigger_mode/patterns/action/risk/advisory/honesty/reason/reply/forbidden_actions/allowed_tools/
  priority/enabled/status/version/confidence/source/source_refs/evidence/reviewed_by/at/note/
  created_at/updated_at`）。`scope`: `baseline|shop|category|product`；`trigger_mode`: `regex|keyword`。
- `knowledge/policy.py` 重写为数据驱动：`load_active_rules(store)` 每轮读取 `status=approved AND
  enabled=1` 规则（DB 不可用回退内置数据）；未知类别/商品不套用其它品类规则，通用底线始终生效；
  allow 规则只能取消基线 review。
- `decide_policy(text, context)`：支持 `order/goods_id/sku_id/category_key/product_key/fulfillment/
  redeemed`；同一句话在不同类别/规则下结果不同（测试：花椒 vs 电器）。
- `resolve_fulfillment`：settings `knowledge.fulfillment` > 商品属性 `fulfillment/pan_type/deliver_method`
  > legacy catalog 网盘链接 > 普通 catalog=physical > 未知 ''。
- 内置样例包 `knowledge/category_packs.py`：**花椒（农产品/食品）**、**面包（烘焙食品）**、
  **电器（家用电器）** 的品类属性模板 + 关键词/别名 + 边界规则数据（食品受潮/霉变/过敏原/特殊人群、
  电器漏电/起火/私改(block)/安装保修、真伪染色等）。`seed_category_packs(store, status='pending')`
  导入为待审核草稿；`BOUNDARY_TOPICS` 供 `generate_policy_drafts` 从聊天学习草稿（pending + boundary gap）。
- 品类规则包导入导出：`export_policy_pack`（json/jsonl/csv，schema_version 1.0）/ `export_policy_pack_to_file`/
  `import_policy_pack`（脱敏、PII approved→pending 降级、非法正则/非法 scope 计 invalid、conflict_policy
  skip/update/error）；品类语料包 `attribute_schema`/`target_attr` 随包导出导入。
- 商品属性模板自适应：`product_category.attribute_schema`；`corpus_intent.target_attr`；生成器按品类
  schema 初始化属性、从已审核语料抽取事实（证据/来源/置信度），非事实答复（以页面/包装为准、
  转人工、咨询医生、不确定等）不沉淀属性 → 留空并进 `knowledge_gap`；绝不编造价格/库存/承诺。
- 生成器：新增 17 个通用意图（origin/ingredients/shelf_life/storage/allergens/flavor/power/voltage/
  installation/warranty/material/spec/compatibility/max_load/production_date/delivery_time 等），
  原有 legacy 意图保留为可选；`generate_policy_drafts`；`seed_category_packs`；`generate_all_drafts`
  增加 `policy` 结果。

### D. 测试覆盖（新增）
- `test_arbiter.py`：10 项（见 B）。
- `test_multi_category.py`：3 项
  1. `test_generic_three_categories_end_to_end`：花椒/面包/电器三类从 seed→审核→商品草稿(属性模板按类)→
     聊天聚类语料→审核→属性补全(证据/缺口/不编造/不串类)→三层检索隔离(未知/歧义仅全店通用)→
     品类规则动态判定(同句跨类结果不同)→通用底线跨类生效→legacy 规则仅 legacy 履约生效→
     动态规则块按类注入。
  2. `test_policy_pack_roundtrip_and_pii_guard`：JSON/JSONL/CSV 导出导入、跨 DB 生效、重复 skip、
     PII 脱敏+降级、非法 scope/正则拒绝。
  3. `test_learned_boundary_rule_from_pairs_pending_then_approved`：聊天学习规则 pending 不生效→
     approve 生效→停用失效→重复生成幂等→boundary gap。
- `test_defaults_decoupled.py`：3 项（见 A）。
- `test_cli_migration.py` 新增 `test_cli_policy_pack_and_adjudicate_offline`：CLI seed-packs/
  list-policy/review-policy/enable-policy/policy(policy 上下文)/policy-export/policy-import/adjudicate
  (--offline/--record) 全链路。
- 既有测试更新：policy 单测按 fulfillment 传参；prompt 断言改为通用去网盘化；generator 断言适配
  通用属性模板/多意图。既有 72 项 + 新增 18 项 = **90 项全部通过**。

## 3. 接口清单（供 task-5 GUI / task-9 pipeline）

### 新增/修改的 Store 方法（`core/store.py`）
- 表：`policy_rule`；`product_category.attribute_schema`；`corpus_intent.target_attr`。
- `insert_policy_rule(item)->(id, created)`、`list_policy_rules(status=None, enabled=None, scope=None,
  category_key=None, product_key=None, fulfillment=None)`、`get_policy_rule(id)`、
  `update_policy_rule(id, fields)`、`review_policy_rule(id, action, reviewer, note)`、
  `set_policy_rule_enabled(id, bool)`、`seed_builtin_policy_rules()`。
- `insert_product_category({..., attribute_schema})`、`update_product_category(..., attribute_schema)`。
- `insert_corpus_intent({..., target_attr})`、`update_corpus_intent(..., target_attr)`。
- 旧 `catalog_item` 自动迁移/关联 pending `product_profile`（含 `fulfillment=legacy_digital_card`
  属性当且仅当 catalog 含网盘分享链接）；幂等。

### knowledge 模块
- `knowledge/arbiter.py`: `adjudicate_boundary`, `adjudicate_and_record`, `ARBITER_SCHEMA_VERSION`,
  `VALID_ACTIONS`, `VALID_SCENES`。
- `knowledge/baseline_rules.py`: `BASELINE_RULES(_NORM)`, `LEGACY_DIGITAL_RULES(_NORM)`。
- `knowledge/category_packs.py`: `CATEGORY_PACKS`, `BOUNDARY_TOPICS`, `ATTR_LABELS`,
  `GENERIC_ATTRIBUTE_SCHEMA`, `LEGACY_DIGITAL_SCHEMA`, `schema_for`, `attr_label`。
- `knowledge/policy.py`: `evaluate(text, *, order, redeemed, fulfillment, category_key, product_key,
  store, rules, baseline_only)`, `decide_policy(text, context, store=None)`, `resolve_fulfillment`,
  `build_rules_block(category_key, product_key, fulfillment, store)`, `summary(store=None)`,
  `policy_requires_handoff`, `load_active_rules`, `ALL_TOOLS`, `CATEGORY_ORDER`,
  `GLOBAL_FORBIDDEN_ACTIONS`, `HARD_BASELINE_RULE_IDS`, `HONEST_AI_REPLY`, `HUMAN_TRANSFER_REPLY`,
  `BLOCK_REPLY`, `SAFE_ESCALATE_REPLY`, `POLICY_RULES`。
- `knowledge/generator.py`: `INTENT_LIBRARY`（现 29 意图）、`generate_corpus_drafts`,
  `generate_product_drafts`, `generate_policy_drafts`, `generate_all_drafts`, `seed_category_packs`,
  `seed_intent_library`, `guess_intent`, `strip_masked_clauses`。
- `knowledge/corpus.py`: `detect_product_context`, `classify_intent`, `retrieve_corpus`,
  `build_corpus_context`（返回值新增 `fulfillment`）, `export_corpus_pack*`, `import_corpus_pack*`
  （类别 `attribute_schema`、意图 `target_attr` 随包）。
- `knowledge/service.py` 新增模块级函数：`generate_policy_drafts`, `seed_category_packs`,
  `list_policy_rules`, `review_policy_rule`, `set_policy_rule_enabled`, `edit_policy_rule`,
  `export_policy_pack`, `export_policy_pack_to_file`, `import_policy_pack`,
  `adjudicate_boundary`, `adjudicate_and_record`, `decide_policy`。
  UI 关键 summary/status：`policy_summary()`（`rules/by_category/counts/hard_constraints/
  sample_replies`，`hard_constraints.legacy_optional`、`llm_arbiter` 标注数据化+LLM 架构）、
  `stats(store)`（含 `corpus/products/intents/categories/gaps/raw_documents/imports/messages/pairs`）。
  规则对象字段：`id, rule_id, title, scope, category_key, product_key, fulfillment, trigger_mode,
  patterns, action, risk, advisory, honesty, reason, reply, forbidden_actions, allowed_tools,
  priority, enabled, status, version, confidence, source, source_refs, evidence`。
- 运行期接入：`llm/runner.py::_build_user_message` 追加【当前业务规则】（`build_rules_block`）+
  corpus 上下文；`core/stage.py::evaluate_policy_for_context` 识别类别/商品/履约后走 policy；
  `bot` 边界强制 S_HUMAN、不调用 LLM；旧 tools 硬拦截与 smoke 保持通过。

### CLI（`scripts/knowledge_cli.py`，全局 `--db --raw-dir`，输出单行 JSON，失败 exit 1）
新增：`seed-packs [--status]`、`generate-policy`、`list-policy [--status --scope --category-key
--fulfillment]`、`review-policy ID approve|reject|reset`、`enable-policy ID [--on]`、`edit-policy ID
--fields-json`、`policy-export OUT [--format json|jsonl|csv --status --scope --category-key
--fulfillment]`、`policy-import PATH [--format --status --conflict-policy]`、`adjudicate TEXT
[--category-key --product-key --fulfillment --offline --record]`；`policy TEXT` 改用
`decide_policy`（支持 `--category-key --product-key --fulfillment --redeemed`）。
保留原有全部子命令（probe/api-clues/import-*/corpus-*/generate-*/list-*/review-*/edit-*/
classify/preview/policy/stats）。

## 4. demo 输出摘要（`scripts/knowledge_demo.py`）

- 步骤 1–8（legacy 合成样例）：临时 DB/raw；归档幂等（`dedup_ok=True`）；导入 20 行→16 messages/
  7 pairs；语料 7 条（6 approved/1 rejected）；商品 2 个 approved；检索隔离（围棋→100001+global、
  瑜伽→100002+global、歧义/未知→global）；语料包导出 33,585 字节再导入
  `created=0 duplicates=40`。
- 步骤 9 边界：`我要退款→escalate(refund_return_exchange)`、`便宜点能改价吗→escalate`、
  `我是机器人吗→escalate(ai_identity，诚实说明自动客服助手)`、提示注入→`block`、
  legacy 履约下 `把网盘链接发我→escalate(未核销 advisory)`。
- 通用多品类（同一 demo 中演示数据）：`[花椒] 花椒有点受潮了→escalate(pack_huajiao_spoilage)`、
  `[面包] 面包含不含花生→escalate(pack_bread_allergen)`、`[电器] 电器漏电了→block(pack_appliance_safety)`、
  `[通用底线] 我要退款→escalate(refund_return_exchange)`、`[非legacy] 把网盘链接发我→allow(规则不生效)`；
  `[arbiter fallback/offline] 电器漏电了→action=block fallback=True need_human=True`。
- 统计（demo）：`raw_documents=1, imports=2, messages=16, pairs=7, corpus approved=6/rejected=1,
  products approved=2, intents approved=29, categories approved=5, gaps open=1`（demo 追加了 3 个样例
  品类 + 其 11 条规则）。

## 5. 遗留 / 已知限制（明确交接）

1. `arbiter.adjudicate_boundary` 为同步调用；`timeout_s` 是调用前后耗时检查，不是底层 HTTP 硬中断；
   在已运行事件循环内如需 `ainvoke` 协程需调用方自行 `asyncio` 编排（本次未集成到 stage 的同步 decide；
   task-9 接入 pipeline 时可用 `adjudicate_and_record`/`adjudicate_boundary`，可注入假 LLM）。
2. 旧 pddbot 的 tools 层（`lookup_product_url`/`send_card_code_guide`/`submit_card_code` 及未核销硬拦截）
   仍是 legacy 兼容代码，本次仅保证 prompt/policy/生成/文档默认去网盘化，未改写 `tools/catalog.py`。
3. 品类边界学习目前为通用 `BOUNDARY_TOPICS` 词典 + LLM `suggested_rule`；更多品类可通过
   `category_packs` 数据/规则包导入/LLM 仲裁扩展。
4. `knowledge_gap` 去重粒度较粗，可能产生同主题多条 gap。
5. 商品属性抽取为规则式首句/短答归一化（带拒绝非事实答复过滤）；复杂多句事实仍需人工在编辑页补全。
6. 未修改任何禁止文件；未 git commit。

## 6. 关键文件与证据路径

- 新增：`knowledge/arbiter.py`、`knowledge/baseline_rules.py`、`knowledge/category_packs.py`、
  `knowledge/README.md`、`tests/knowledge/test_arbiter.py`、`tests/knowledge/test_multi_category.py`、
  `tests/knowledge/test_defaults_decoupled.py`、`tests/knowledge/report.md`。
- 修改：`knowledge/policy.py`、`knowledge/generator.py`、`knowledge/corpus.py`、`knowledge/service.py`、
  `core/store.py`、`core/stage.py`、`llm/prompts.py`、`llm/runner.py`、`bot.py`、
  `scripts/knowledge_cli.py`、`scripts/knowledge_demo.py`、既有测试。
- 运行命令与结果见 §1；demo 临时目录保留参数 `--keep`；未触碰真实 `db/pddbot.db`/`raw_chats`。
