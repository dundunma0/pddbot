# task-6 最终验收报告（Windows EXE / PyInstaller onefile + windowed，含知识库，源码冻结版）

- 任务：task-6「最终重建打包（含升级后的商品/问答/知识库三页与 knowledge 后端后的 onefile+windowed EXE）」
  + 后续两次增量重打包（QA 缺陷修复后）
- 执行人：packager
- 本版时间：2026-12-20 02:14 – 02:31（Asia/Shanghai）；**源码已冻结，本文件描述的构建为最终构建**
  （除非 QA 再发现生产缺陷，不再改源码/重建）
- 结论：**最终 EXE 重建成功；源码回归 smoke / tests/knowledge 90 / tests/workflow 50 全通过；端到端 e2e 69/69 PASS**。

## 1. 最终产物（2026-12-20 02:26:12 构建）

| 项 | 最终值 |
| --- | --- |
| 路径 | `C:\Users\myy24\Downloads\pddbot\dist\pddbot.exe` |
| 大小 | **101,232,315 bytes（96.54 MB）** |
| SHA256 | **`8ed7cfa7ba15e7a2eb4e9e78c074164298a1f8565d82fb681af82b73ab6d17cd`** |
| 构建时间 / 耗时 | **2026-12-20 02:26:12 / 107.1 s** |
| 构建器 | PyInstaller 6.22.3（hooks-contrib 2026.11）/ Python 3.11.18 |
| 模式 | onefile + windowed（`console=False`），图标 `packaging/pddbot.ico` |
| dist 内容 | `pddbot.exe`、`BUILD_INFO.json`（仅此两项） |
| 构建命令 | `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_exe.ps1` |
| 构建日志 | `tests\packaging\build_log.txt`（尾部：`Build complete!` / `BUILD OK` / 101232315 / 8ed7cfa7… / 107.1 s） |
| 构建信息 | `dist\BUILD_INFO.json` |

### 版本沿革（前三次构建均已被覆盖，历史归档于 `tests\packaging\evidence\`）

| 版本 | 构建时间 | 大小 (bytes) | SHA256 | 内容 |
| --- | --- | --- | --- | --- |
| task-2 初版（`task2_initial\report.md`） | 2026-12-19 23:44:24 | 100,695,832 | `ccff73f190aeff33e7af8708b46ac65dc18d642367a9a7073f5498c6e9aaa430` | 打包管线；无 knowledge 包 / 新页面 |
| task-6 重建（`task6_v2\report.md`） | 2026-12-20 01:55:34 | 101,230,446 | `3760385fcfb4f76d5f0f97a5a296c832c6db6f7acc353236aee0d66fe22ca3da` | + knowledge 包、runtime 新模块、升级三页；未含 QA 修复 |
| task-6 增量（`task6_v3\report.md`） | 2026-12-20 02:19:11 | 101,231,542 | `c497630cb1cd9158e8d1b4ce01046a8bf6353b9c87ddbbf59edb9f089156f5a0` | + 意图库通用 20/legacy 9、订单上下文 legacy 门控等；未含最后三处冻结修复 |
| **本版（最终）** | **2026-12-20 02:26:12** | **101,232,315** | **`8ed7cfa7ba15e7a2eb4e9e78c074164298a1f8565d82fb681af82b73ab6d17cd`** | **+ 最后三处冻结修复（见 §2）** |

### 冻结源码快照哈希（构建前记录，`tests\packaging\evidence\frozen_source_sha256.txt`）

```
8df5abafcff5cb37e3f0c3ad778bdd10cf8b1bc73a69c7917eade1e831c51161  knowledge\policy.py
fb0091252f8a92e5d5e7250b94622583d1eeaf59c511476a5a394e93d341d113  llm\runner.py
1d08e51029605c1bbed3a8e74b86095c1c45b15b4edab15fd779f919fd700f7e  knowledge\corpus.py
8d38fd498a7a9fdec9d4d8bab788e704f161a35338a0e7c43d000aa13ee86de7  knowledge\generator.py
8d00306d7cb8b4adf27026c190a01e3d16dec3ebdade0f954217caba98d4be20  llm\prompts.py
c2a0a143586b3f0ad115855e9e81f53511481826e10cde06e832854092a837a3  llm\tools.py
3c15c26cb28cba59ef2abe1b3ac74ec9adcb0f641efd7ccdf961a2631b31c0e1  core\store.py
```

文件 mtime 核对：`knowledge\policy.py` 02:17:09、`llm\runner.py` 02:19:54、`knowledge\corpus.py` 02:22:14、`knowledge\generator.py` 02:11:46；
本次构建启动约 02:24:25（02:26:12 − 107.1 s）→ 晚于全部冻结修复，构建已包含三处修复。

## 2. 本轮纳入的生产修复（Captain / lead 完成，打包侧未改任何生产源码）

1. `knowledge/policy.py::resolve_fulfillment`：catalog 兜底改为**订单/商品精确命中才判 legacy**（不再因店铺任一网盘 catalog
   污染混合店），且仅文本明确旧履约词时才兜底。
2. `llm/runner.py::_build_user_message`：catalog 旧资料索引也**仅 legacy 上下文注入**（普通花椒订单完全干净），新 `_order_is_legacy_digital`。
3. `knowledge/corpus.py::detect_product_context`：多商品候选分差阈值 `<3.0` → `<=3.0`（修「茉莉花茶和台灯哪个好」误识别，歧义不召回）。
4. （上一轮已纳入本版）`knowledge/generator.py` 意图库拆通用 20 条 + legacy 9 条（`seed_intent_library` 默认只写通用）；
   `llm/runner.py` 订单上下文仅 legacy 数字履约注入核销/网盘/卡券话术；旧 5 阶段默认模板 / 旧 catalog 标签说明 /
   knowledge fulfillment placeholder 文案清理。

打包侧本轮及上一轮增量未改 `pddbot.spec` / `pddbot_entry.py` / `core/config.py`（`collect_submodules("knowledge")` 与
`collect_submodules("llm")` 在构建时自动收新模块；`core/config.py` 持久化规则不变）。`core/store.py` 中 Captain 的
`seed_builtin_policy_rules` 更新未被触碰。

## 3. 最小必要回归（冻结源码，构建前后各跑一次，全部通过）

命令：`.venv\Scripts\python.exe tests\packaging\run_source_suites.py`（输出 `evidence\source_suites.json/.txt`；仅用临时 DB/临时 raw_chats）

| 套件 | 构建前（约 02:22:55–02:24:20） | 构建后（约 02:28:34–02:30:00） |
| --- | --- | --- |
| `llm._smoke_test` | rc=0，30 行 `[OK]`，`所有 smoke test 通过 ✓`，4.7 s | rc=0，30 行 `[OK]`，4.3 s |
| `tests/knowledge`（unittest discover） | rc=0，**Ran 90 tests in 41.306s → OK**（wall 43.8 s） | rc=0，**Ran 90 tests in 37.420s → OK**（wall 39.8 s） |
| `tests/workflow`（unittest discover） | rc=0，**Ran 50 tests in 34.767s → OK**（wall 35.4 s） | rc=0，**Ran 50 tests in 35.713s → OK**（wall 36.3 s） |

`evidence\source_suites.json`：`all_passed=true`。e2e 内部另跑一次 smoke 与 tests/knowledge（见 §4.5），同样通过。

## 4. 最终端到端验收（实际运行，69/69 PASS）

命令：`.venv\Scripts\python.exe tests\packaging\e2e_exe.py`（对 02:26:12 构建的 `dist\pddbot.exe`）
结果：**69 / 69 PASS**，finished_at 2026-12-20 02:28:03；汇总 `tests\packaging\evidence\e2e_summary.json`；控制台 `tests\packaging\e2e_console.log`。
分组：A 6 项、B 32 项、C 8 项、D 10 项、E 5 项、F 8 项；**e2e 未因新通用设计而失败，无需改断言**（e2e 未断言 intent 数量/旧模板文案；
录得 `intents_created=20`，与「默认只写通用 20 条」一致；旧版为 29）。

### 4.1 A. 产物与 dist 体检（6/6 PASS）

- exe 存在；大小 101,232,315 bytes（96.54 MB）；SHA256 `8ed7cfa7…6d17cd`；mtime 2026-12-20 02:26:11。
- `dist` 条目：`['BUILD_INFO.json', 'pddbot.exe']`；无 `.env`、`*.db`、`storage_state.json`、`logs`、`captures`、`.venv`。
- 真实 `.env` 当前非空敏感值数量 = 0（`DEEPSEEK_API_KEY`/`ESCALATE_WEBHOOK` 为空），泄漏扫描 `leaked=[]`；真实仓库 DB 路径未嵌入 exe。

### 4.2 B. 隔离数据目录探针（`PDDBOT_DATA_DIR=evidence\data_isolated`，真 windowed EXE，32/32 PASS）

| 观测 | run1（`SELFTEST=1` + `SET=e2e.marker=...`） | run2（重启，无 SET/SELFTEST） |
| --- | --- | --- |
| bootloader pid / 退出码 / 耗时 | 7432 / rc 0 / 17.2 s | 39116 / rc 0 / 11.0 s |
| 入口时 stdout/stderr/stdin 为 None（真 windowed，已绑 `<DATA_DIR>\logs\exe_console.log`） | True | True |
| 可见窗口标题 | `pddbot - 拼多多客服自动回复` | 同左 |
| `_MEIPASS`（每次不同的临时解包目录） | `%TEMP%\_MEI00001d082` | `%TEMP%\_MEI000098cc2` |
| `DATA_DIR` / `ROOT` | `...\tests\packaging\evidence\data_isolated` | 同左 |
| `DB_PATH` | `...\data_isolated\db\pddbot.db`（`DB_under_meipass=False`） | 同左 |
| `ASSETS_DIR` | `_MEIxxxx\assets`（PNG 图标 839×795、JPG 卡券图 821×1499 加载成功；窗口图标非空） | 同左 |
| `logs\` | `exe_console.log`、`pddbot_20261220.log`、`llm_message_20261220.log` | 同左 |
| settings 探针 | `read_before_set=""` → `settings.set("e2e.marker","e2e-marker-20261219-ok")` → 读回同值 | 新进程 `settings.get("e2e.marker")` 读回同值 |
| SQLite `settings` 行 | `updated_at=1797704792`，value 同上 | 同一行仍在 |
| 日志错误扫描 / `unhandled_exceptions` | 无 / `[]` | 无 / `[]` |

- **冻结自检**：`imports=ok`（bot/llm/agent/runner/tools/runtime/*/tools.*/knowledge.* 全模块）、`build_agent=CompiledStateGraph`、
  `playwright_start=ok`（`_MEIxxxx\playwright\driver\node.exe` + `cli.js` 存在并可启动）。
- **新表迁移**：`data_isolated\db\pddbot.db` 共 **21 张表**，缺失 = 无：`action_log, card_code, catalog_item, chat_message,
  conv_state, corpus_entry, corpus_intent, corpus_pack, knowledge_gap, knowledge_import, knowledge_message, knowledge_pair,
  knowledge_raw_document, order_state, policy_rule, product_category, product_profile, qa_item, settings, sqlite_sequence, stage_config`。
- **冻结内知识库离线链路**：
  - `import_text`（3 组客户/客服对话）→ `messages_inserted=6, pairs_inserted=3, sha256_prefix=423656f6d930`；归档
    `...\evidence\data_isolated\raw_chats\e2e_selftest\20261220-022632425_423656f6d930_e2e_chat.txt`
    （`stored_under_data_dir=True`、`stored_under_meipass=False`、`stored_exists=True`）。
  - `seed_category_packs` → `categories_created=3, rules_created=11`；审核类别 → `generate_product_drafts(use_llm=False)` →
    `profiles_created=3, gaps_created=3, llm_used=0`；`generate_corpus_drafts(use_llm=False)` →
    `entries_created=3, intents_created=20, llm_used=0`；审核语料后再生成 → `attributes_filled=3, selling_points_added=3`；审核商品通过。
  - 分类隔离检索：`build_corpus_context("花椒怎么保存")` → 717 字符、含「密封」、不含「面包/7 天」、items=1；
    `build_corpus_context("面包保质期多久")` → 682 字符、含「7 天」、不含「花椒」、items=1。
  - `classify("花椒怎么保存")` → `category_key=花椒, product_key=花椒`。
  - 边界：`evaluate_policy("我要退款", redeemed=False)` → `escalate, requires_handoff=True, block_auto_send=True`；
    `evaluate_policy("你好，请问在吗")` → `allow`。
- **冻结内 GUI 自检**（真实 MainWindow、真实事件循环）：
  - 10 个旧导航项全部切换成功：`HomePage, CatalogPage, QaPage, ModelPage, StageReplyPage, NotifyPage, AppConfigPage, ConversationsPage, LogsPage, SettingsPage`。
  - 「🗂 知识库」按钮（objectName `knowledgeEntryButton`）可见；点击后导航行=2、stack=`QaPage`、`KnowledgePage` 可见、`workers_finished=True`；
    `qa_tabs=['分类语料库','知识库 · 归档 / 生成 / 审核','标准问答（旧）']`，当前标签=`知识库 · 归档 / 生成 / 审核`。
  - 知识页读回：`lbl_wb_state`=「只读探测完成：不读取/不解密 WBChat，不写工作台目录；本页只做导入/归档与知识管理，不附着、不控制客户端。」；
    统计卡 `import="1 / 1"`、`msg="6 / 3"`、`approved="6"`、`gaps="3"`、`rules_pending="11"`。
  - `unhandled_exceptions=[]`；run1/run2 日志 0 Traceback/ERROR。

### 4.3 C. 重启持久化（8/8 PASS）

run2 rc=0、11.0 s；窗口标题正确；`settings.get("e2e.marker")` 与 SQLite 行仍为 `e2e-marker-20261219-ok`（updated_at 不变）；
DB 仍在数据目录；**21 张知识库相关表 + `raw_chats` 归档文件重启后仍存在且可读**（`tables=21 raw=1`）；日志无错误；`unhandled_exceptions=[]`。

### 4.4 D/E. 默认数据目录（exe 同目录）+ 最小 PATH 正常启动（15/15 PASS）

exe 复制到 `tests\packaging\evidence\default_install\`，**不设 `PDDBOT_DATA_DIR`**，PATH 仅
`C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem;C:\Windows\System32\WindowsPowerShell\v1.0`，`Popen([exe])` 不重定向 stdio。
（测毕删除该目录下的 exe 副本，保留 db/logs 证据。）

| 观测 | 第 1 次 | 第 2 次（重启） |
| --- | --- | --- |
| bootloader PID → 实际窗口进程 PID | 39200 → 36672 | 39292 → 39112 |
| 窗口标题 / 类 / 尺寸 / hWnd | `pddbot - 拼多多客服自动回复` / `Qt680QWindowIcon` / 1254×838 / 5442242 | 同左 / 8390786 / 1254×838 |
| 启动到窗口 | 7.4 s | 6.5 s |
| 关闭方式 / 退出码 | `PostMessage(WM_CLOSE)` → rc 0 | 同左 → rc 0 |
| `db\pddbot.db`（exe 同目录） | 存在，270,336 bytes，21 张表（缺失=[]） | 存在，SHA256 不变 `af17d30f11caccdbfbae8cb27ddb814e2a4ca9fd3f801b77578552f0330249f0`，mtime 不变 |
| `logs\`（exe 同目录） | `exe_console.log`、`llm_message_20261220.log`、`pddbot_20261220.log` | 追加日志，无 Traceback/ERROR |
| 运行中 `%TEMP%\_MEI*\**\pddbot.db` | 无 | 无 |
| 默认 DB settings 键 | 空（`keys=[]`，无 e2e.marker） | 同 |
| `dist\` 运行后 | 仍无 db/.env/storage_state | 同 |

### 4.5 F. 源码模式回归（8/8 PASS）

| 检查 | 实际结果 |
| --- | --- |
| F1 `llm._smoke_test` | rc=0，30 行 `[OK]`，4.8 s（`evidence\source_smoke_test.txt`） |
| F2/F3 源码默认路径 | `ROOT == RESOURCE_DIR == DATA_DIR == 仓库根`；DB/logs/assets/图标/卡券图路径不变；`frozen=False` |
| F4 源码 GUI（`pddbot_entry.py`，隔离 `PDDBOT_DATA_DIR`，探针自动退出） | rc=0，12.4 s，窗口标题正确，无 fatal |
| F5 源码 GUI 路径 | `DATA_DIR`=隔离目录，`RESOURCE_DIR/ASSETS_DIR`=仓库根，`ASSETS_APP_ICON_exists=True` |
| F6 源码 GUI 持久化 | DB 建在隔离目录；marker 写入并读回 |
| F6b 源码 GUI 自检 | 10 个导航；点「知识库」→ `KnowledgePage` 可见、当前标签「知识库 · 归档 / 生成 / 审核」、导航行=2；`unhandled_exceptions=[]` |
| F7 `tests/knowledge` 全量单测 | rc=0，`Ran 90 tests in 38.558s` → `OK`（wall 41.0 s；`evidence\source_knowledge_tests.txt`） |

## 5. 包覆盖复核（`build\pyinstaller\pddbot\*.toc`，本次构建）

- PYZ-00.toc 均存在（各 1 处）：`knowledge.{policy,corpus,generator,service,arbiter,archive,baseline_rules,category_packs,fastlane,handoff,importer,output_guard,pipeline,sanitize,scenes,workbench}`、
  `llm.runner`、`llm.prompts`、`gui.pages.{knowledge,catalog,qa}`、`gui.theme`、`runtime.{targets,endpoints,workbench_bridge}`、`packaging`、`bot` 等。
- PKG-00.toc：`playwright\driver\node.exe`（2 行）、`platforms\qwindows.dll`（2 行）、`imageformats` 20 处、`assets\` 32 处。
- 隐式导入审计（`audit_hidden_imports.py`）：7 个均为扩展/属性误报（jiter/meteorjson/pydantic/regex/requests/setuptools/zstandard），
  非真实缺口；`warn-pddbot.txt` 中 knowledge / llm.runner 相关行数 = 0；无新增第三方依赖。

## 6. 验收项对照（task-6 描述 1–5 + 本次增量要求）

| 项 | 状态 | 证据 |
| --- | --- | --- |
| 1 覆盖 knowledge 包/policy/runtime 新模块/三页/新表迁移；onefile+windowed；raw_chats 不进 _MEIPASS | PASS | §2/§5；B23–B29、C7、D10 |
| 2 重建覆盖 dist\pddbot.exe；记录命令/耗时/大小/SHA256/日志尾部；dist 无本地数据 | PASS | §1；`build_log.txt`；A1–A6 |
| 3 实机验证（无 Python PATH、windowed）：标题、旧入口+知识库入口、DB/logs 在持久目录、重启持久化、新表、EXE 内知识库链路、无 fatal/Traceback；源码 smoke 与 tests/knowledge 通过 | PASS | §4（B/C/D/E/F 全 PASS）；本次另有 tests/workflow 50/50 |
| 4 更新 `packaging\README.md`、`tests\packaging\report.md`（最终版，区分各历史版本与已知限制） | PASS | 两文档 + `evidence\task2_initial\`、`task6_v2\`、`task6_v3\` |
| 增量：最小回归（90/50/smoke）→ 再重建 → 更新哈希/报告 → 通知 qa-verifier/planner/lead | PASS | §1/§3/§4；本文件；消息已发 |

## 7. 已知限制与说明（如实保留）

1. **未内置 Chromium**：默认 `browser.channel=chrome` 依赖系统 Chrome（本机 159）。冻结环境只实测 Playwright driver 可启动，
   **未实测**从 EXE 启动 Chrome/Chromium 或回退（回退依赖用户缓存中匹配 playwright 1.48 的 Chromium）；知识库/边界/界面功能完全离线。
2. **WBChat 加密库**只读识别（magic/文件头），不解密、不直接读取、不写工作台目录；Workbench API 线索仅本地只读发现、**未在线验证**；
   `runtime/targets` 的 client CDP 探测无客户端时如实显示不可用，`client_import` 仅导入不发送，不附着、不控制客户端。
3. **EXE 内验证覆盖范围**：冻结 EXE 内真实执行了 `knowledge.service` 导入/归档/种子品类包/离线草稿生成/审核通过/分类隔离检索/边界判定，
   并真实点击 GUI 打开知识库页、切遍 10 页、等后台线程结束、读回状态与统计卡。未在 EXE 内逐按钮点击「生成草稿」「导入文件」「编辑弹窗」等
   （由源码 `tests/ui` / `tests/knowledge` 覆盖）；多商品歧义阈值（`<=3.0`）与混合店 fulfillment 精确命中由源码 `tests/knowledge` 90 项覆盖，
   e2e 冻结内只覆盖单品类花椒/面包检索与退款/问候边界。
4. onefile 每次启动解压到 `%TEMP%\_MEIxxxx`，实测启动到窗口 6.5–7.4 s（探针 run1 17.2 s 含 5 s 定时+自检+关窗等待）；退出后临时目录自动清理。
5. 未做代码签名（可能 SmartScreen）；默认数据目录=exe 同目录需可写（只读位置设 `PDDBOT_DATA_DIR`）；不强制单实例。
6. 验收用 `e2e_exe.py` 会让 exe 短暂弹出主窗口数秒并自动关闭；测试数据全部在 `tests\packaging\evidence\` 隔离目录。
   真实用户数据核对（本轮到 02:31）：`db\pddbot.db` 270,336 bytes / mtime 2026-12-20 02:12:13（早于本轮开始 02:14:48，本轮未写入）、
   `.env` 669 bytes / 2026-12-19 23:15:42、`logs\` 仍为 23:16–23:19、仓库根无 `raw_chats\`；
   02:29:35 起有 `qa\artifacts\exe_run\pddbot.exe` 的 2 个进程在运行（QA 自己的副本，非本次 e2e 遗留，未干扰）。
7. `tests\packaging\evidence\default_install\pddbot.exe` 副本核对后已删除（脚本重跑会重新复制）。

## 8. 复现步骤

```powershell
# 1) 源码最小回归（smoke + tests/knowledge + tests/workflow；约 90 s）
.venv\Scripts\python.exe tests\packaging\run_source_suites.py

# 2) 构建（约 105–120 s）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_exe.ps1

# 3) 端到端验收（约 2–3 分钟，69 项）
.venv\Scripts\python.exe tests\packaging\e2e_exe.py

# 4) 手动试跑（隔离数据目录；不设则默认 exe 同目录）
$env:PDDBOT_DATA_DIR="$env:TEMP\pddbot-data"; .\dist\pddbot.exe
```
