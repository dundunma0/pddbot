# pddbot 知识引擎（通用电商 · 多品类 · 数据化边界 · LLM 动态仲裁）

> 默认是**通用电商客服知识/边界后端**：实物、食品/农产品、电器、虚拟服务均可。
> **不把任何具体品类/网盘/卡券/课程/资料库写成全局默认**。旧 pddbot 的「数字卡券/网盘资料」
> 只是可选的 legacy 履约插件（`fulfillment = legacy_digital_card`），仅当商品属性/店铺设置/
> 旧 catalog 含网盘链接时由规则动态启用。
>
> 版本：知识库 schema 2.x / policy pack 1.0 / arbiter 1.0。无 pytest，全部用 `unittest`。
> 数据全部存 SQLite（`db/pddbot.db`，测试用临时 DB + 临时 raw 目录，不碰真实数据）。

## 1. 架构与数据流

```
raw 聊天（不可变归档 raw_chats/<source>/<ts>_<sha12>_<name>，先归档后解析归档副本）
   │  importer（JSON/JSONL/CSV/TXT/嵌套 chat-list，脱敏 mask_pii，配对 pair_messages）
   ▼
staging：knowledge_raw_document / knowledge_import / knowledge_message / knowledge_pair
   │  generator（确定性 fallback；LLM 可选且只做带证据 grounding 的改写）
   │   ├─ 语料草稿：按 类别+商品+意图 聚类 question_variants → answer_playbook
   │   ├─ 商品知识草稿：按品类 attribute_schema 从“已审核语料”抽属性（证据/来源/置信度）
   │   ├─ 边界规则草稿：从聊天中识别风险主题（食品/电器/真伪等）→ policy_rule(pending)
   │   └─ knowledge_gap：fact gap / conflict gap / boundary 缺口
   ▼
derived（全部 pending，人工审核 approve/reject；编辑后回 pending）
   ├─ product_category（类别树/别名/关键词/attribute_schema 属性模板）
   ├─ product_profile（attributes JSON；未知留空；旧 catalog_item 自动迁移关联草稿）
   ├─ corpus_pack / corpus_intent / corpus_entry（scope：product > category > global）
   └─ policy_rule（通用底线 + 品类/商品/店铺规则 + LLM/聊天学习草稿）
   ▼
approved + enabled（唯一可注入运行时的状态）
   │  corpus.retrieve_corpus / build_corpus_context      （三层检索隔离，仅 approved）
   │  policy.evaluate / decide_policy                     （数据化通用底线+动态规则）
   │  arbiter.adjudicate_boundary / adjudicate_and_record （LLM 动态判定 + fallback + 硬底线地板）
   ▼
runtime：llm/runner._build_user_message 注入【当前业务规则】+【客服语料/行动剧本】+
   【已审核商品知识】；stage.decide 硬拦截 escalate/block；bot 不把边界消息交 LLM 自动回复
```

核心原则：
- **默认通用**：`COMMON_RULES`/`STORE_INFO`/各 stage prompt 只含通用电商底线；`build_rules_block`
  按当前识别到的 `category_key / product_key / fulfillment` 动态注入通用底线 + 已审核品类/商品规则 +
  当前履约规则（legacy 规则只注入 legacy 履约）。任何网盘/卡券/未核销话术不在默认提示词。
- **审核隔离**：pending/rejected 不进入运行时；编辑后回 pending；停用立即失效（每轮实时查表）。
- **属性名不写死白名单**：商品属性模板来自 `product_category.attribute_schema`（内置 `category_packs`
  仅提供花椒/面包/电器样例数据）；生成时可随意图 `target_attr` 扩展；每项带 value/status/evidence/
  source_refs/confidence，没依据留空并记 gap，不编造价格/库存/时效/效果承诺。
- **三层检索**：`product > category > global(全店通用)`；未知或歧义（多商品同时命中）仅返回 global，
  不误用其它品类规则/语料；类别/商品专属规则仅在当前识别到对应 `category_key/product_key` 时生效。
- **不可变归档与幂等**：`RawArchive.archive_bytes` 独占写（`xb`）按 sha 去重，归档后解析归档副本；
  重复导入不新增 raw；语料包 `conflict_policy=skip|update|error`；规则包同理。
- **PddWorkbench 只读适配**：只探测产物/配置（WBChat 加密库只识别 SQLite/加密 magic，不尝试解密），
  API 线索为静态扫描，不联系任何远端。

## 2. 数据表（SQLite）

| 表 | 用途 |
|---|---|
| `knowledge_raw_document` / `knowledge_import` / `knowledge_message` / `knowledge_pair` | 原始导入/消息/配对 staging |
| `product_category` | 类别树（`parent_key`）、别名/关键词、`attribute_schema` JSON（可扩展属性模板）、审核状态 |
| `product_profile` | 商品档案：`product_key/category_key/title/aliases/keywords/attributes/summary/selling_points/constraints/related_resources/source_refs/confidence/status/version/catalog_item_id` |
| `corpus_pack` / `corpus_intent`（含 `target_attr`） / `corpus_entry` | 语料包/意图（关键词/负向词/示例/优先级/目标属性）/条目（question_variants、answer_playbook JSON：answer/steps/conditions/negative_conditions/slots/allowed_tools/escalate_conditions/fallback_text/followup_strategy、keywords/negative_keywords、scope、version、priority） |
| `policy_rule` | **数据化边界规则**：`rule_id/title/scope(baseline\|shop\|category\|product)/category_key/product_key/fulfillment/trigger_mode(regex\|keyword)/patterns/action(allow\|review\|escalate\|block)/risk/advisory/honesty/reason/reply/forbidden_actions/allowed_tools/priority/enabled/status/version/source/source_refs/evidence/confidence/reviewed_by/at/note` |
| `knowledge_gap` | `gap`（事实缺口/边界缺口）与 `conflict`（答复/属性冲突）清单 |

`catalog_item` 兼容：保留原表并加 `product_key` 列；旧行自动关联/创建 pending `product_profile`（幂等，
不改旧字段语义）；旧列 `url/pwd/extra_text` 迁移到 `share_body`。

## 3. 通用底线 + 动态规则 + 可选 legacy 插件

`policy.evaluate(text, *, order, redeemed, fulfillment, category_key, product_key, store)`：
- 规则来源：`policy_rule` 表中 `status=approved AND enabled=1` 的行；DB 不可用/为空时回退内置
  `knowledge/baseline_rules.py`（通用底线 + legacy 规则数据）。
- scope 过滤：
  - `baseline` / `shop`：任何品类都生效；
  - `category`：仅当识别/传入 `category_key` 等于规则类别；未知类别不会误用其它品类规则；
  - `product`：仅当 `product_key` 匹配（且类别匹配）。
- `fulfillment` 过滤：规则带 `fulfillment` 时仅匹配当前履约模式；legacy 规则（`fulfillment=
  legacy_digital_card`）只在旧数字卡券履约下生效。`resolve_fulfillment` 顺序：店铺设置
  `knowledge.fulfillment` > 已审核商品属性 `fulfillment/pan_type/deliver_method` > legacy catalog 是否
  含网盘分享链接（旧 pddbot 店铺）> 有普通 catalog 则 physical > 未知 `''`。
- allow 规则只能取消基线 `review` 级别（advisory/review），**不能取消 escalate/block 硬底线**。
- 动作严重度 `allow(0) < review(1) < escalate(2) < block(3)`；输出 `category/handoff_category/
  requires_handoff/advisory_only/matched_rules/allow_rules/advisory_rules/reasons/titles/risk_level/
  suggested_reply/honesty/allowed_tools/forbidden_actions/fulfillment/category_key/product_key`。
- `decide_policy(text, context)`：支持 `context = {order, goods_id, sku_id, category_key, product_key,
  fulfillment, redeemed}`，未显式给出时自动识别商品/类别与履约 → 同一句话在不同品类/已审核规则下结果不同。
- `build_rules_block(category_key, product_key, fulfillment, store)`：生成 prompt 注入的【当前业务规则】
  动态块（通用底线 / 品类·商品规则 / 履约模式规则），只含 approved+enabled，不泄露内部 rule_id。

内置通用底线（任何电商/品类适用，数据写在 `baseline_rules.py`，Store 初始化写入 `policy_rule`
`source=builtin:baseline`，可被审核/启停/导出）：提示词注入/套密钥(block)、违法内容(block)、
站外交易/刷单/伪造凭证(block)、索要他人隐私(block)、规避平台/攻击他人店铺(block)、偷逃税(block)、
被问是否 AI/机器人(escalate+honesty 诚实说明自动客服助手并转人工)、明确要求人工(escalate)、
退款/退货/换货/售后(escalate)、赔付/补偿(escalate)、改价/议价(escalate)、改地址/取消/改单(escalate)、
发票(escalate)、支付异常(escalate)、投诉/差评/监管/诉讼(escalate)、链接/使用失效或重发(escalate)、
虚假承诺/效果时效保证(escalate)、辱骂骚扰(escalate)、医疗/法律/金融专业建议(review)、
订单 afterSalesInfo/赔付(escalate)。另有 legacy 可选规则：`unredeemed_share_request`(review/advisory，
tools 层另硬拦截)、`legacy_redeem_allow`(allow) —— 仅 `legacy_digital_card` 履约生效。

### 3.1 品类规则包样例（花椒 / 面包 / 电器）

`knowledge/category_packs.py` 是**可选样例数据**（不是全局事实）：
- **花椒（农产品/食品）**：属性 `origin/ingredients/spec/net_content/shelf_life/storage/allergens/
  usage/flavor/color/package/notes`；规则：受潮/发霉/变质→escalate、染色/掺假/硫熏/正品质疑→escalate、
  孕妇/过敏/特殊人群→escalate、麻度/产地/用量正常咨询→allow。
- **面包（烘焙食品）**：属性 `brand/ingredients/allergens/shelf_life/storage/spec/net_content/
  production_date/origin/usage/flavor/package/notes`；规则：过期/临期/发霉/变质→escalate、
  过敏原/特殊人群→escalate、保质期/储存/口感正常咨询→allow。
- **电器（家用电器）**：属性 `brand/model/power/voltage/dimensions/material/energy_efficiency/
  warranty/installation/certification/compatibility/max_load/notes`；规则：漏电/冒烟/起火/触电→block、
  安装/维修/保修→escalate、私拆/改装/改电路→block、功率/电压/适配/承重参数咨询→allow。
- 通过 `service.seed_category_packs(store, status='pending')` 导入为草稿（类别 + 规则），
  `review_category` / `review_policy_rule` 人工审核后才生效；也可整包导出/导入。
- 从聊天学习：`generate_policy_drafts` 识别边界触发对话（食品受潮/过敏原、电器安全/保修、真伪质疑等，
  词典在 `category_packs.BOUNDARY_TOPICS` 数据中）→ 生成待审核 `policy_rule`（scope=category 若已识别
  品类，否则 shop）+ `boundary:*` 缺口；approve+enabled 后改变判定。

### 3.2 LLM 动态边界仲裁（`knowledge/arbiter.py`）

- `adjudicate_boundary(message, context, *, llm=None, use_llm=True, store=None, timeout_s=None)`：
  结合最新消息、最近对话摘要、识别到的类别/商品/履约、商品知识、已审核规则块（`build_rules_block`）
  调用现有 LLM 配置（`llm.client.get_chat_model`），要求严格 JSON：
  `action(allow|review|escalate|block), scene(presale|insale|aftersale|unknown), risk_level,
  matched_rule_ids, reasons, required_slots, forbidden_actions, allowed_tools, need_human,
  confidence, clarifying_question, suggested_rule(可选)`。
- **硬底线地板**：确定性 `policy.evaluate` 的通用硬底线/已审核规则结果为地板，最终动作 =
  `max(LLM action, floor)`；LLM 只能加严不能降级/取消；block → allowed_tools=[]，review/escalate →
  仅 `escalate_to_human`。LLM 判 review/escalate/block 下游生成模型不可覆盖（stage/bot 强制 S_HUMAN）。
- **fallback**：无 API key/`use_llm=False`/超时/抛异常/非 JSON/非法 action → 确定性 fallback，
  返回同样字段且 `fallback=True, llm_used=False, fallback_reason=llm_unavailable|llm_parse_error|
  llm_invalid_action|llm_disabled`；高风险默认转人工；legacy advisory-only review 不强制人工。
- **审计**：每次判定写脱敏摘要（preview 经 `mask_pii`）到 `action_log(tool='adjudicate_boundary',
  stage='arbiter')` + logger，不落原始手机号/地址。
- **规则学习闭环**：`adjudicate_and_record(store, message, context, ...)` 或
  `adjudicate_and_record(..., record_suggested=True)` 将 LLM 的 `suggested_rule` 写入
  `policy_rule(status='pending', source='llm:suggested')`（自动生成指纹 rule_id 去重），
  人工 approve + enabled 后才生效；返回 `recorded_rule_id/recorded_rule_status/
  recorded_rule_duplicate`。task-9 pipeline 可直接调用该 API（可注入假 LLM）。
- CLI：`adjudicate TEXT [--offline] [--record]`；离线/无 key 走 fallback。

## 4. 语料包 / 边界规则包

### 4.1 语料包（`schema_version: "2.0"`）
嵌套 JSON：
```json
{
  "schema_version": "2.0",
  "pack": {"pack_key": "store_pack", "name": "店铺语料包", "version": "1.0"},
  "categories": [{"category_key": "花椒", "name": "花椒", "aliases": ["红花椒"], "keywords": ["花椒"],
                  "attribute_schema": [{"key": "origin", "label": "产地"}]}],
  "intents": [{"intent_key": "origin", "name": "产地", "keywords": ["产地"], "target_attr": "origin",
               "priority": 2}],
  "products": [{"product_key": "花椒", "category_key": "花椒", "title": "花椒",
                "attributes": {"origin": {"value": "四川汉源", "status": "inferred",
                                          "evidence": "...", "source_refs": ["pair:1"], "confidence": 0.8}}}],
  "corpus": [{"category_key": "花椒", "product_key": "花椒", "intent_key": "origin",
              "question_variants": ["花椒产地哪里"],
              "answer_playbook": {"answer": "产自四川汉源", "steps": [], "conditions": [],
                                  "negative_conditions": [], "slots": [], "allowed_tools": ["send_text"],
                                  "escalate_conditions": [], "fallback_text": "", "followup_strategy": ""},
              "keywords": ["花椒", "产地"], "negative_keywords": [], "priority": 2, "status": "pending"}]
}
```
兼容扁平 JSON 数组、JSONL（`record_type` = pack/category/intent/product/entry）、CSV（表头含 record_type）。
导入时脱敏并校验：声明 approved 但含硬隐私 → 掩码并降级 pending；命中 policy block（提示注入/违法等）
→ 降级 pending 并在 `downgraded` 记录；`conflict_policy=skip|update|error`；重复项幂等。

### 4.2 边界规则包（`schema_version: "1.0"`）
```json
{
  "schema_version": "1.0",
  "pack": {"pack_key": "policy", "name": "边界规则包", "version": "1.0"},
  "rules": [
    {"rule_id": "pack_huajiao_spoilage", "title": "花椒受潮/发霉/变质",
     "scope": "category", "category_key": "花椒", "product_key": "", "fulfillment": "",
     "trigger_mode": "keyword", "patterns": ["发霉", "受潮", "结块"],
     "action": "escalate", "risk": "high", "reason": "食品受潮/霉变转人工",
     "reply": "亲，需要人工客服为您核实处理，已帮您转接～",
     "forbidden_actions": [], "allowed_tools": [], "priority": 10,
     "enabled": true, "status": "pending"}
  ]
}
```
- `trigger_mode`: `regex`（编译校验，非法拒绝）或 `keyword`（大小写不敏感子串）。
- `scope`: `baseline`（通用底线，任何品类）/`shop`（全店）/`category`（按 `category_key`）/
  `product`（按 `product_key`，可附 `category_key`）。
- `fulfillment`: 空 = 任何履约；非空仅匹配当前履约（如 `legacy_digital_card`）。
- 同一身份 `(rule_id, scope, category_key, product_key, fulfillment)` 去重；导入默认 pending；
  含 PII 文本掩码且 approved 自动降级；`conflict_policy=skip|update|error`；支持 JSON/JSONL/CSV 导出。
- 规则导入/审核/启用后立即影响 `policy.evaluate`/`decide_policy` 与 `build_rules_block`。

## 5. 运行时接入与兼容

- `llm/prompts.py`：`COMMON_RULES`/`STORE_INFO`/各 stage prompt 均为通用电商底线（不含百度网盘/
  资料库/未核销/课程）；`UNIFIED_PROMPT` 说明【当前业务规则】【客服语料/行动剧本】【已审核商品知识】
  优先与跨类别禁止套用。
- `llm/runner.py::_build_user_message`：保留原有【店铺知识库 QA】【店铺商品资料索引】块，并追加
  `knowledge.policy.build_rules_block(...)` 的【当前业务规则】与 `corpus.build_corpus_context` 的
  审核语料/商品知识块。旧 smoke 保持通过。
- `core/stage.py::evaluate_policy_for_context`：识别类别/商品/履约后走 `policy.evaluate`；
  `decide`/`_decide_legacy_stages` 遇到 `requires_handoff` 直接返回 `("S_HUMAN", "边界策略[...]...")`。
- `bot._cs_fallback_text` / `_process_chat_msg`：边界 requires_handoff 时强制 S_HUMAN（不调用 LLM
  自动发送），写 action_log(escalate)；被问 AI 时用 `suggested_reply`（诚实说明自动客服助手并转人工）。
- tools 层旧硬拦截（未核销不发网盘等）保持不动，仅 legacy 履约场景生效。

## 6. 服务层 / CLI / GUI 入口（供 task-5 GUI）

`knowledge.service` 返回 dict（`ok` 表示成功），模块级函数与 `KnowledgeService` 类同接口：
- 导入：`import_chat_messages` / `import_file` / `import_text` / `import_raw_bytes` / `workbench_status` /
  `discover_api_clues_detail`
- 生成：`generate_corpus_drafts` / `generate_product_drafts` / `generate_policy_drafts` /
  `generate_all_drafts` / `seed_category_packs(store, status=...)` / `seed_intent_library`
- 审核/编辑：`list_categories/review_category/edit_category?`（类别用 review_category/edit 通过 Store）、
  `list_intents/review_intent`、`list_corpus/review_corpus/edit_corpus`、`list_products/review_product/
  edit_product`、`list_gaps/resolve_gap`、`list_policy_rules/review_policy_rule/edit_policy_rule/
  set_policy_rule_enabled`
- 规则包：`export_policy_pack(store, fmt='json|jsonl|csv', status/scope/category_key/fulfillment)` /
  `export_policy_pack_to_file` / `import_policy_pack(store, data|path, ...)`
- 语料包：`export_corpus_pack_str` / `export_corpus_pack_to_file` / `import_corpus_pack(_file)`
- 运行时：`classify` / `build_corpus_context` / `preview_injection` / `decide_policy(text, context)` /
  `evaluate_policy` / `policy_summary` / `build_rules_block`
- 仲裁：`adjudicate_boundary(message, context, llm=..., use_llm=..., store=...)` /
  `adjudicate_and_record(store, message, context, ...)`（别名 `service.adjudicate_and_record(message, context, store=...)`）
- 统计：`stats(store)`

CLI（`scripts/knowledge_cli.py`，全局 `--db PATH --raw-dir DIR`，输出单行 JSON，失败 exit 1）：
`probe / api-clues / import-chat / import-file / import-text / corpus-import / corpus-export /
generate-corpus / generate-products / generate-policy / generate-all / seed-packs / list-corpus /
review-corpus / edit-corpus / list-products / review-product / edit-product / list-categories /
list-intents / list-gaps / resolve-gap / review-intent / review-category / classify / preview / policy /
list-policy / review-policy / enable-policy / edit-policy / policy-export / policy-import / adjudicate / stats`。
演示：`scripts/knowledge_demo.py [--keep] [--llm] [--json]`（临时 DB/raw；包含 legacy 数字卡券旧样例 +
通用多品类花椒/面包/电器政策示例 + 离线 arbiter fallback；不触碰真实 db/raw）。

## 7. 已知限制与遗留

- LLM 仲裁器默认同步调用；`llm` 可注入同步 callable / 带 `.invoke` 或 `.ainvoke` 的对象；若调用方已在
  运行中的事件循环内使用协程对象需要自行异步编排（task-9 可注入假 LLM 或异步包装）。
- `adjudicate_boundary` 的 `timeout_s` 是调用前后耗时检查，不是对底层 HTTP 客户端的硬中断；生产可按需
  设置 LLM 客户端超时。
- 通用默认 prompt 已去网盘化；旧 pddbot 工具（`lookup_product_url`/`send_card_code_guide`/
  `submit_card_code` 及 tools 层未核销硬拦截）仍是 legacy 兼容代码，未纳入本 task 改写范围。
- 品类边界规则靠「数据包 + 聊天学习草稿 + LLM 仲裁」；LLM 未配置时仅确定性规则/fallback；更多品类可
  通过 `category_packs` 数据结构、`seed_category_packs`、规则包导入或 `suggested_rule` 扩展。
- `knowledge_gap` 的去重粒度较粗，可能产生同主题多条 gap；由 list/resolve API 管理。
- PddWorkbench 仅只读探测（版本目录/加密库 magic/静态 API 线索），不做解密或联网验证。

## 8. 验证

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests/knowledge -t . -v   # 全部知识库测试
.venv\Scripts\python.exe -m llm._smoke_test                                # 旧 smoke 回归
.venv\Scripts\python.exe scripts\knowledge_demo.py --json                  # 离线演示
```
详见 `tests/knowledge/report.md`（含测试结果与证据路径）。
