# pddbot Windows EXE 打包说明（PyInstaller onefile + windowed）— 最终版

本目录 + 仓库根下几个文件组成 EXE 打包方案；产物是 `dist\pddbot.exe`（单文件、无控制台窗口、
带应用图标）。目标：把「源码双击 `start.bat` / `uv run python -m gui.app`」变成「双击一个 exe」，
同时保证**数据库、日志、登录态、raw_chats、.env 等可变数据永远落在可持久目录，不写进 onefile 的临时解包目录**。

> **增量重建（2026-12-20 13:52:05，模拟会话独立窗口）**：
> 模拟会话/商品问答管理移出问答页标签，改为主窗口侧边栏「🧪 模拟会话」或问答页右上角按钮打开的
> 独立非模态窗口（`gui/pages/studio_window.py`）；问答页恢复 3 个标签。
> 知识库 104/104、工作流 50/50、知识库 UI 140/140、模拟台 UI 2/2、主题 43/43（对比度 265/265）、
> runtime 13/13 + hidden 4/4。新 EXE `101,326,614` bytes，sha256
> `77c261d758da29179653a8f24bdf226c07233f5bd196ee762bdfc2f652fbd827`。
>
> **上一增量（2026-12-20 13:34:15，整套工作流沙箱模拟 + 平台快照样例 + 真实标签规则）**：
> 模拟会话在独立 SQLite 沙箱中真实运行 `run_pipeline`（工单/飞书 payload/回执/动作日志，不真实发送、
> 不写主库、不调 LLM）；跨商品边界进入管线硬转人工；样例商品改为模拟商家后台快照（平台商品ID/
> 店铺/价格/库存/销量/SKU/发货）但固定 test；只有登录账号/平台同步来源商品可标为真实。
> 知识库 104/104、工作流 50/50、知识库 UI 137/137、模拟台 UI 2/2、主题 43/43（对比度 264/264）、
> runtime 13/13 + hidden 4/4。新 EXE `101,322,964` bytes，sha256
> `fad4154cd09caceb45e1f34a5d618585b27e3aa3a7d7026adfb099ad00d6ab32`。
>
> **上一增量（2026-12-20 12:41:16，商品问答管理器 + 测试样例 + 模拟会话）**：
> 新增「商品问答管理 · 模拟会话」标签页、`knowledge/sample_data.py`、`knowledge/simulator.py`；
> `product_profile` / `corpus_entry` 增加真实/测试标签与按项加载开关；运行时固定真实来源，
> 绑定商品后拒绝跨品召回。知识库测试 103/103、工作流 50/50、知识库 UI 137/137、
> 模拟台 UI 2/2、主题 43/43、runtime 13/13 + hidden 4/4。
> 新 EXE `101,311,395` bytes，sha256 `4a681e80b5ade31ce13970694bba0bb7485e17c19e0539d72f3a727750c9c7fb`。
>
> **上一增量（2026-12-20 11:58:13，修复首页 tasklist 控制台弹窗）**：新增 `core/subproc.py`
> （`CREATE_NO_WINDOW` 隐藏子进程），`runtime/workbench_bridge.py` 与 `knowledge/workbench.py`
> 的只读进程探测统一走 `run_hidden`；新增 4 个隐藏子进程测试，runtime 回归 13/13。
> 新 EXE `101,257,981` bytes，sha256 `2a140f2e24bab7a8800dbb6c9b26fb9707c20bd5746520c239ffa0e9f4c769a0`。
>
> **上一增量（2026-12-20 11:34:32，聊天记录固定导出入口）**：新增 `knowledge/chat_export.py`
> + `knowledge/service.py::export_chat_records` + 知识库页「导出聊天记录」按钮。固定入口自动探测
> pddbot `chat_message`、WBChat 明文 `-mmbak` 备份/明文 SQLite（不读取、不解密 SQLCipher 加密库），
> 0 条也生成 `chat_exports/<stamp>/messages.jsonl` + `report.json` 并在界面反馈；有记录自动走既有
> 不可变归档/脱敏/配对导入。验证：新增 6 个单元测试 + knowledge 96/96 + UI knowledge 137/137；
> 新 EXE `101,259,345` bytes，sha256 `cd639b9bf2393c992080cf7a2f00188b0a6d122c4140c62438dd5cc92da98851`；
> 本次增量覆盖 02:26:12 的 `8ed7cfa7…` 版本，以下 task-6 说明保留为上一版历史记录。
>
> **上一版状态：task-6 最终重打包（2026-12-20 02:26:12）**——源码此后以本次聊天导出增量为准。
> 相对 01:55:34 的重建版（sha256 `3760385f…`）与 02:19:11 的增量版（sha256 `c497630c…`），本次纳入全部 QA 缺陷修复：
> ① `knowledge/generator.py` 默认意图库拆为**通用 20 条 + legacy 9 条**，`seed_intent_library` 默认只写通用
> （`include_legacy=True` 或 `fulfillment=legacy_digital_card` 才写 legacy）；
> ② `llm/runner.py` 订单上下文**仅 legacy 数字履约**才注入核销/网盘/卡券话术（新增 `_order_is_legacy_digital`），
> `_build_user_message` 的 catalog 旧资料索引同样仅 legacy 上下文注入，普通实物订单上下文干净；
> ③ `knowledge/policy.py::resolve_fulfillment` 的 catalog 兜底改为**订单/商品精确命中才判 legacy**（不再因店铺任一网盘
> catalog 污染混合店），且仅文本明确旧履约词时才兜底；
> ④ `knowledge/corpus.py::detect_product_context` 多商品候选分差阈值由 `<3.0` 改为 `<=3.0`（修「茉莉花茶和台灯哪个好」
> 误识别，歧义不召回）；
> ⑤ 旧 5 阶段默认模板去课程/资料默认文案、旧 catalog 标签说明去网盘/课程、knowledge fulfillment placeholder 去「网盘」的文案清理。
> 更早的 task-2 初版（2026-12-19 23:44:24）与中间两次重建（2026-12-20 01:55:34、02:19:11）均已被本次覆盖，
> 历史报告/证据归档于 `tests\packaging\evidence\task2_initial\`、`task6_v2\`、`task6_v3\`。
>
> 在 task-2 初版之后，最终源码新增/升级了 `knowledge/` 整包（工作台适配/归档/脱敏/语料/生成/边界/仲裁/快速通道/场景/输出守卫/交接/服务）、
> `runtime/targets.py`、`runtime/endpoints.py`、`runtime/workbench_bridge.py`、`gui/pages/knowledge.py`、
> 升级后的商品页（商品知识工作台）、问答页（分类语料库工作台，内嵌知识库标签）及主题；本 EXE 已全部包含并实测。

## 文件清单

| 路径 | 作用 |
| --- | --- |
| `pddbot_entry.py` | 源码/EXE 共用入口。windowed 下先把 `sys.stdout/sys.stderr` 绑定到 `<数据目录>\logs\exe_console.log`（失败退 `os.devnull`），再导入 `gui.app` 调 `main()`（`gui/app.py` 里的 `logger.add(sys.stderr, ...)` 因此不会崩）。内置可选 E2E 探针（`PDDBOT_E2E_*`，见下）。 |
| `pddbot.spec` | PyInstaller 配置：入口、assets、Playwright driver、metadata、hiddenimports（含 `knowledge` 整包、`runtime`、`gui.pages`、`llm`、`tools`、`bot`）、排除项、图标、`console=False`（windowed）。 |
| `core/config.py` | 路径根拆分：`RESOURCE_DIR`（只读资源）与 `DATA_DIR`（可写数据）；`ROOT = DATA_DIR` 兼容旧代码；`load_dotenv(DATA_DIR/.env)`。源码模式行为不变。 |
| `requirements-build.txt` | 构建期依赖（PyInstaller 6.22.3、pyinstaller-hooks-contrib 2026.11）。 |
| `scripts/build_exe.ps1` | 可重复执行的构建脚本：检查/安装 PyInstaller → 清理旧产物 → 调 `python -m PyInstaller` → 写 `dist\BUILD_INFO.json`。 |
| `packaging/pddbot.ico`、`packaging/make_icon.py` | 由 `assets/@assets/icon.png` 用 Qt 生成 256×256 图标（`python packaging\make_icon.py` 可重新生成）。 |
| `packaging/README.md` | 本说明。 |
| `tests/packaging/e2e_exe.py` | 端到端验收脚本（真进程、真窗口、真 SQLite、冻结内自检），证据写到 `tests\packaging\evidence\`。 |
| `tests/packaging/run_source_suites.py` | 源码回归套件运行器：`llm._smoke_test` + `tests/knowledge` + `tests/workflow`，输出 `evidence\source_suites.json/.txt`。 |
| `tests/packaging/report.md` | **最终版**验证记录（命令、结果、证据路径、限制、版本沿革）。 |
| `tests/packaging/audit_hidden_imports.py` | 解析 `build\pyinstaller\pddbot\warn-pddbot.txt` 排查真实隐式导入缺口。 |
| `dist/pddbot.exe`、`dist/BUILD_INFO.json` | 构建产物（大小/SHA256/耗时/时间）。 |

## 最终产物（task-6 最终重打包，2026-12-20 02:26:12）

| 项 | 值 |
| --- | --- |
| 路径 | `C:\Users\myy24\Downloads\pddbot\dist\pddbot.exe` |
| 大小 | **101,232,315 bytes（96.54 MB）** |
| SHA256 | **`8ed7cfa7ba15e7a2eb4e9e78c074164298a1f8565d82fb681af82b73ab6d17cd`** |
| 构建时间 / 耗时 | **2026-12-20 02:26:12 / 107.1 s** |
| 构建器 | PyInstaller 6.22.3（hooks-contrib 2026.11）/ Python 3.11.18 |
| 模式 | onefile + windowed（`console=False`），图标 `packaging/pddbot.ico` |
| dist 内容 | 仅 `pddbot.exe`、`BUILD_INFO.json` |

历史版本（均已被覆盖，归档见 `tests\packaging\evidence\`）：
`task2_initial`（2026-12-19 23:44:24，100,695,832 bytes，`ccff73f1…`，缺 knowledge 包与后续 UI）；
`task6_v2`（2026-12-20 01:55:34，101,230,446 bytes，`3760385f…`，含 knowledge 包但未含 QA 修复）；
`task6_v3`（2026-12-20 02:19:11，101,231,542 bytes，`c497630c…`，含意图库/订单上下文修复，未含最后三处冻结修复）。

源码冻结快照哈希（构建前记录，`tests\packaging\evidence\frozen_source_sha256.txt`）：
`knowledge\policy.py 8df5abaf…`、`llm\runner.py fb009125…`、`knowledge\corpus.py 1d08e510…`、
`knowledge\generator.py 8d38fd49…`、`llm\prompts.py 8d00306d…`、`llm\tools.py c2a0a143…`、`core\store.py 3c15c26c…`。

## 构建

环境：Windows x64、Python 3.11.18（`.venv`，由 uv 创建）、系统 Chrome 可用。

```powershell
# 项目根目录；可重复执行，覆盖 dist\pddbot.exe
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_exe.ps1
# 可选：-InstallDeps 强制重装 requirements-build.txt
```

脚本内部做的事（可复现）：

1. 检查 `.venv\Scripts\python.exe`；若 `import PyInstaller` 失败（或带 `-InstallDeps`），
   用 `uv pip install --python .venv\Scripts\python.exe -r requirements-build.txt` 安装
   （uv 默认镜像（tuna）对 pyinstaller 返回 403 时自动改用 `--default-index https://pypi.org/simple`）。
   本机安装结果：`pyinstaller==6.22.3`、`pyinstaller-hooks-contrib==2026.11`（附带 `altgraph`、
   `pefile`、`pywin32-ctypes`、`setuptools`）。
2. 删除旧 `build\pyinstaller` 与 `dist\pddbot.exe`（只删项目内路径）。
3. 运行 `.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller pddbot.spec`。
4. 校验产物存在，写入 `dist\BUILD_INFO.json`（大小、SHA256、耗时、PyInstaller/Python 版本、构建时间）。

手动等价命令：

```powershell
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller pddbot.spec
```

构建日志：`tests\packaging\build_log.txt`。一次完整构建约 105–110 秒（onefile 单次压缩打包较长）。

## 运行

- 双击 `dist\pddbot.exe`，或命令行直接运行；无控制台窗口，主窗口标题 `pddbot - 拼多多客服自动回复`（1240×800，最小 1120×700）。
- 左侧导航固定 10 项保持不变（首页 / 商品 / 问答 / 模型 / 阶段 / 飞书 / 应用 / 会话 / 日志 / 设置），
  底部独立按钮 **「🗂 知识库」**：点击切到「问答」页并打开内嵌「知识库 · 归档 / 生成 / 审核」标签（不改动既有导航索引与文本匹配）。
- 首次启动在数据目录自动创建 `db\pddbot.db`（含全部新表迁移）、`logs\`、`captures\`；知识库归档目录 `raw_chats\` 在首次导入时创建于同一数据目录下。
- 数据目录可用环境变量覆盖（QA / 多环境隔离）：

```powershell
$env:PDDBOT_DATA_DIR = "D:\pddbot-data"; .\dist\pddbot.exe
# 可选：$env:KNOWLEDGE_RAW_DIR = "D:\pddbot-raw"   # 仅覆盖 raw_chats 归档根（默认 <DATA_DIR>\raw_chats）
```

- 同一数据目录不支持多个实例同时写（SQLite 单写者；脚本不强制单实例，勿多开）。

## 路径规则（源码模式 vs 冻结模式）

| 名称 | 源码模式 | EXE（PyInstaller onefile） |
| --- | --- | --- |
| `RESOURCE_DIR` 只读资源 | 仓库根 | `sys._MEIPASS`（临时解包目录，只读使用） |
| `DATA_DIR` 可写数据 | 仓库根 | exe 所在目录；`PDDBOT_DATA_DIR` 可覆盖（优先） |
| `ROOT`（兼容别名） | = 仓库根 | = `DATA_DIR` |
| `ASSETS_DIR` / 图标 / 卡券引导图 | `<仓库根>/assets` | `<RESOURCE_DIR>/assets`（随包） |
| `DB_PATH` | `<根>/db/pddbot.db` | `<DATA_DIR>/db/pddbot.db` |
| `LOGS_DIR` | `<根>/logs` | `<DATA_DIR>/logs` |
| `CAPTURES_DIR` | `<根>/captures` | `<DATA_DIR>/captures` |
| `STORAGE_STATE_PATH` | `<根>/storage_state.json` | `<DATA_DIR>/storage_state.json` |
| `raw_chats`（`KNOWLEDGE_RAW_DIR` 未设时） | `<根>/raw_chats` | `<DATA_DIR>/raw_chats`（`knowledge/archive.py` 用 `config.ROOT`，即 `DATA_DIR`） |
| `.env` | `<根>/.env`（可选，不存在不报错） | `<DATA_DIR>/.env`（可选；包内**没有** .env） |

- `core/settings.py` 的相对路径（`app.storage_state_path`、`app.captures_dir`、`logging.llm_message_file`）
  以 `config.ROOT`（= `DATA_DIR`）为基准，所以冻结后仍指向持久目录；GUI 设置页显示的「项目根」即数据目录。
- 首次启动的 `.env` 种子值只从 `DATA_DIR/.env` 读取；`db\pddbot.db` 已有 settings 行时不再覆盖。
- 源码模式行为不变：`ROOT == RESOURCE_DIR == DATA_DIR == 仓库根`，`.env`、`db`、`logs`、`assets`、`captures` 路径与改动前一致。

### 目录选择建议

- 默认（exe 同目录）要求 exe 所在目录可写。放在 `C:\Program Files` 等只读位置时请设置 `PDDBOT_DATA_DIR` 指向可写目录。
- 迁移数据：把旧仓库根的 `db\pddbot.db`、`storage_state.json`、`raw_chats\`（如有）以及需要的 `.env`（可选）复制到
  exe 同目录（或 `PDDBOT_DATA_DIR`）即可沿用原有配置/登录态/商品与问答/知识库数据。

## 包内包含 / 不包含

包含（由 `pddbot.spec` 控制；已用 `build\pyinstaller\pddbot\PYZ-00.toc` / `PKG-00.toc` 复核）：

- 应用代码：`pddbot_entry.py` + `core` / `gui`（含 `gui.theme`、升级后的 `catalog`/`qa`/`knowledge` 页面）/ `llm` / `runtime`（含 `targets`、`endpoints`、`workbench_bridge`）/ `tools` / `bot` / **`knowledge` 整包**
  （`arbiter`、`archive`、`baseline_rules`、`category_packs`、`corpus`、`fastlane`、`generator`、`handoff`、`importer`、`output_guard`、`pipeline`、`policy`、`sanitize`、`scenes`、`service`、`workbench`）。
  `knowledge` 包为纯 Python + SQLite，无额外数据文件（`README.md` 不随包，不需要）。
- PySide6：`QtCore` / `QtGui` / `QtWidgets` / `QtSvg` / `QtNetwork` 及其 `platforms\qwindows.dll`、
  `styles`、`imageformats`（qjpeg/qgif/qico/qsvg 等；冻结内实测 PNG 图标与 JPG 卡券图可加载）。
- Playwright Python 包 + `playwright\driver\node.exe` + `playwright\driver\package\*`（~77 MB）；
  冻结内实测 `async_playwright().start()` 可启动 driver。
- LLM 栈：`langchain` / `langchain-core` / `langchain-openai` / `langgraph` / `langsmith` / `openai` /
  `pydantic`(+core) / `packaging` / `tiktoken` / `httpx` / `httpcore` / `anyio` / `jiter` 等；冻结内实测
  `build_agent("UNIFIED", deps)` 能编译出 LangGraph 图。
- `assets\`（图标、卡券引导图、大方/二维码/guide.gif 等，只读）。
- `loguru`、`python-dotenv`、`certifi`、`sqlite3` 及关键 dist-info metadata。

不包含：

- **浏览器本体**：不打包 Chromium/Chrome（见下节）。
- 任何本地数据/密钥：`.env`、`.env.example`、`db\*.db`、`storage_state.json`、`logs\`、`captures\`、`raw_chats\`、
  `.venv\`、`build\`、`dist\`、`tests\`、`qa\`、`packaging\`、`knowledge\README.md` 均不在包内
  （`dist\` 每次构建后只应有 `pddbot.exe` 与 `BUILD_INFO.json`；`tests\packaging\e2e_exe.py` 会扫描校验）。
- 未使用的重型模块：`tkinter`、`numpy/pandas/PIL`、QtWebEngine/QtQuick/Qt3D/QtMultimedia/QtCharts 等（`excludes` 列表）。

## 最终版新增功能说明（知识库 / 商品知识 / 语料库 / 边界引擎）

- **商品页（🛍 商品）**：商品知识工作台——保留旧 `catalog_item` 发货绑定（新增/编辑/删除/命中测试），
  同时展示/管理 `product_category`、`product_profile` 知识（类别/审核状态/关键词筛选，属性证据/来源/置信度/状态，审核通过/拒绝/编辑）。
- **问答页（📚 问答）**：分类语料库工作台——顶部「分类语料库」为 `corpus_entry` 审核工作台（类别/意图/审核状态/关键词筛选、
  语料包导入导出、审核通过/拒绝/编辑、检索测试区），原有 `qa_item` 保留在「标准问答（旧）」标签。
- **知识库入口（🗂 知识库）**：切到问答页内嵌「知识库 · 归档 / 生成 / 审核」标签：工作台只读适配状态（PddWorkbench 安装/运行、
  WBChat 加密库只读识别、可用提取路径、API 线索摘要、双端 target 能力）、聊天导入与不可变归档、离线/LLM 生成草稿（默认离线 fallback，
  全部入 pending 待审核）、审核工作台（商品知识 / 语料 / 边界规则 / 缺口冲突）、边界规则摘要与判定测试。
  实际数据表：`product_category`、`product_profile`、`corpus_pack`、`corpus_intent`、`corpus_entry`、`policy_rule`、
  `knowledge_gap`、`knowledge_import`、`knowledge_raw_document`、`knowledge_message`、`knowledge_pair`（首次启动自动迁移，旧库幂等）。
- **意图库与订单上下文（QA 修复后）**：`seed_intent_library` 默认只写**通用 20 条**意图（`intents_created=20`）；legacy 9 条仅在
  `include_legacy=True` 或 `fulfillment=legacy_digital_card` 时写入。`llm/runner.py` 的订单上下文与 catalog 旧资料索引只在 legacy
  数字履约时注入核销/网盘/卡券话术，普通实物订单（花椒/面包/电器等）上下文干净，不会出现课程/资料/网盘默认文案；
  `resolve_fulfillment` 仅订单/商品精确命中 catalog 或文本明确旧履约词才判 legacy，混合店不被任一网盘 catalog 污染。
  多商品候选分差 `<=3.0` 视为歧义不召回（如「茉莉花茶和台灯哪个好」不再误识别）。
- **边界引擎**：`knowledge/policy.py`（+ `baseline_rules.py`/`arbiter.py`/`fastlane.py`/`output_guard.py`/`handoff.py`）在 `core/stage.py` 的
  `decide` 与提示词中接入：allow / review / escalate / block；退款、改价、改地址、索要他人信息、站外交易、提示词注入等硬约束不由 LLM 覆盖，
  必须转人工或拦截。冻结内实测：`我要退款` → `escalate`、`requires_handoff=True`、`block_auto_send=True`；`你好，请问在吗` → `allow`。
- **归档分层**：原始来源字节只进 `raw_chats\<source>\<时间>_<sha12>_<文件名>`（append-only，在 `DATA_DIR` 下，不在 `_MEIPASS`）；
  脱敏/配对/派生/审核数据只写 SQLite 的 `knowledge_*` / `corpus_*` / `product_*` 表。
- **已知边界**：WBChat 的 `message.db/session.db/search.db` 是加密库（magic 非 SQLite）——**只做只读识别，不解密、不直接读取**；
  工作台 API 线索（`/plateau/…`、`/latitude/…`）只做本地只读发现，**未在线验证**；`runtime/targets.py` 的客户端 CDP 探测在无可用客户端时
  如实显示不可用，`client_import` 仅导入不发送，不附着、不控制客户端。

## 日志与排障

- `<DATA_DIR>\logs\pddbot_YYYYMMDD.log`：主日志（loguru，INFO+，10MB 滚动，保留 14 天）。
- `<DATA_DIR>\logs\llm_message_YYYYMMDD.log`：LLM 交互专用日志。
- `<DATA_DIR>\logs\exe_console.log`：windowed 无控制台时，入口把 `sys.stdout/sys.stderr` 绑到该文件后，`gui.app` 的控制台 sink 输出（INFO+）也落在这里。
  **无控制台排障先看这个文件和 `pddbot_*.log`。**
- 启动失败且窗口不出现时：确认数据目录可写、是否被杀软拦截、是否有旧库损坏（可备份后删除 `db\pddbot.db` 让它重建；旧库迁移是幂等的）。

## 浏览器依赖与 Chromium 回退（重要限制）

- EXE **不内置** Chromium。默认配置 `browser.channel = chrome`（`core/settings.py` 默认值），
  运行时由 Playwright 驱动去启动**系统安装的 Google Chrome**（本机 Chrome 159 可用）。
- 回退逻辑（`runtime/browser.py`）：`channel=chrome` 启动失败时，会尝试本机 macOS 路径（对 Windows 无效）后
  `pw.chromium.launch()`，即找 Playwright 自己的 Chromium。冻结 EXE 里没有这个 Chromium，它只可能命中**用户缓存**
  （`%LOCALAPPDATA%\ms-playwright`）中与 `playwright==1.48.0` 匹配的 Chromium（本机已装 Chromium 130）。
  → 目标机器没装 Chrome 时，回退能否成功取决于该机器是否有匹配缓存的 Chromium；**本次未在冻结 EXE 中实测启动 Chrome/Chromium 浏览器**
  （只测了 driver 可启动），此限制保留。需要绝对可靠时：目标机安装 Chrome；或在有 `.venv` 的机器上 `python -m playwright install chromium`。
- 知识库/边界功能完全离线可用，不依赖浏览器；仅「启动机器人」后的聊天抓取/浏览器登录需要 Chrome。
- 本机源码 smoke、tests/knowledge、打包 e2e 均不联网、不改真实数据。

## 可选 E2E 探针（仅测试/QA 用，正常启动无影响）

入口读取以下环境变量：

| 变量 | 含义 |
| --- | --- |
| `PDDBOT_E2E_PROBE=<json 路径>` | 启用探针：仍走真实 `gui.app.main()`（真实 QApplication/事件循环/MainWindow），N 毫秒后采集窗口标题、`config` 路径、DB/日志是否存在、`_MEIPASS` 判定、settings 读写，关闭窗口并退出，写 JSON。 |
| `PDDBOT_E2E_AUTOQUIT_MS=<毫秒>` | 自动退出等待，默认 4000。 |
| `PDDBOT_E2E_SET=<key>=<value>` | 在事件循环内调用 `core.settings.set(key, value)`，用于验证 settings 跨重启持久化。**只对隔离数据目录使用，别写真实密钥。** |
| `PDDBOT_E2E_SELFTEST=1` | 额外自检：导入 `bot/llm/runtime/tools/knowledge` 全模块；`build_agent("UNIFIED", ...)`（需假 `DEEPSEEK_API_KEY` 环境变量）；启动 Playwright driver；用 Qt 加载包内 PNG/JPG；**冻结内跑知识库离线链路**（`import_text`→`raw_chats` 归档→`seed_category_packs`→离线生成草稿→审核→`classify`/`build_corpus_context` 分类隔离检索→`evaluate_policy` 退款/问候）；**真实主窗口切遍 10 个导航页并点击「🗂 知识库」按钮**，等待知识页后台线程结束并采集状态标签。 |

探针的 JSON 还会记录 `unhandled_exceptions`（通过 `sys.excepthook` 捕获 Qt 槽/线程内未处理异常）。

## 复现验证（最终版，69/69 PASS）

```powershell
# 源码回归三件套（smoke ~5 s/30 行 [OK]；knowledge 90 tests OK；workflow 50 tests OK；仅用临时 DB/临时 raw_chats）
.venv\Scripts\python.exe tests\packaging\run_source_suites.py
# 等价单条命令：
#   .venv\Scripts\python.exe -m llm._smoke_test
#   .venv\Scripts\python.exe -m unittest discover -s tests/knowledge -t .
#   .venv\Scripts\python.exe -m unittest discover -s tests/workflow -t .

# EXE 端到端验收（~2–3 分钟：隔离数据目录探针 + 重启 + 默认目录最小 PATH 两次 + 源码回归 + 知识库单测）
.venv\Scripts\python.exe tests\packaging\e2e_exe.py
```

最近一次结果（2026-12-20 02:22–02:30，冻结源码）：源码回归 smoke rc=0 / 30 [OK]、knowledge 90 OK、workflow 50 OK；EXE e2e
**69/69 PASS**（`tests\packaging\evidence\e2e_summary.json`、`tests\packaging\e2e_console.log`），详见 `tests\packaging\report.md`。
