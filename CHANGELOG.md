# Changelog

## v2.2.0 — 2026-12-20

### 整套系统模拟

- 模拟会话升级：每条消息在**独立 SQLite 沙箱**里真实执行生产 `knowledge.pipeline.run_pipeline`
  （策略/仲裁/快通道/RAG/输出校验/工具授权/发送回执/handoff_ticket 工单/飞书通知 payload/action_log），
  并在界面展示工单号、场景、状态、原因、飞书标题与正文、模拟发送回执、动作日志；
- 发送与飞书均使用注入回调，只记录不调用平台/网络；不调用 DeepSeek（`use_llm=False`），
  沙箱结束即清理，不向主库写工单/消息/日志；
- 跨商品边界改为工作流 v2 硬转人工：`cross_product` 先于策略判定生成工单与飞书通知；
- 管线/bot/runner/arbiter 的召回加入严格意图校验，避免把同商品其它意图问答拿来做错误回答。

### 更真实的测试商品与真实标签规则

- 4 个测试商品改为更接近拼多多商家后台的模拟快照字段：平台商品ID、店铺、售价/拼单价、库存、销量、
  SKU/发货、评分（均存为 `reference` 快照，不注入 LLM 事实）；标题、规格、问答与示例聊天改为自然口径；
- 标签仍全部为 `test`（`source=builtin:test_sample`）；管理器新增选中商品详情区展示平台快照；
- **真实标签只允许登录账号/平台同步来源**：`source` 以 `platform_account:` / `pdd_account:` /
  `platform_sync:` 开头的商品才可标为「真实」；示例/模拟商品、其问答固定测试，管理器改标真实会被拒绝。

### 验证

- 知识库 104/104；工作流 50/50；知识库 UI 137/137；模拟台 UI 2/2；主题 43/43；
  runtime targets 13/13 + hidden subprocess 4/4。

## v2.1.0 — 2026-12-20

### 新增

- **商品与问答管理器**（问答页 →「商品问答管理 · 模拟会话」）：商品/问答逐项加载开关，
  真实/测试标签筛选与批量切换，问答计数与按商品过滤；真实平台数据默认 `real`，内置样例默认 `test`。
- **内置测试样例**：4 个测试商品（汉源红花椒 250g、青花椒 200g、全麦吐司 400g、空气炸锅 4.5L）、
  17 条对应问答、4 组示例聊天记录；全部写入 `origin=test` 并加载，不进入真实客户流程。
  示例聊天文件写出到 `<数据目录>/test_samples/test_chats.jsonl`，也可在模拟会话中逐条填入/回放。
- **模拟会话模块**：选择数据来源（测试/真实）、绑定商品，输入消息后展示
  识别 / 跨商品边界 / policy / arbiter / fastlane / RAG 来源 / 拟回复；不调用 LLM、不发送、不写库。
- **真实/测试隔离**：真实客户链路（bot 旧路径、工作流 v2、LLM runner、arbiter、fastlane）在检索时
  固定 `origin=real, loaded=1`；测试样例只在 `origin=test` 的模拟会话中可见。
- **商品不串边界**：显式绑定商品/订单 goods_id 的优先级高于文本识别；文本明显提到其它商品时标记
  `cross_product=True`，不召回任何商品/全店语料并转人工；商品级文本候选不再被共享类别词误判为歧义。
- 语料包导入导出保留 `data_origin` 与 `loaded`；旧数据库迁移自动补列（默认 `real` / `loaded=1`）。

### 验证

- 知识库测试 103/103；工作流测试 50/50；知识库 UI 回归 137/137；模拟台 UI 2/2；
  runtime targets 13/13 + hidden subprocess 4/4。

## v2.0.1 — 2026-12-20

### 修复

- **修复首页/工作台探测弹出黑色命令框**：从 `home` 页或知识库页触发 `tasklist` 只读进程探测时，
  Windows windowed EXE 会短暂显示 `C:\WINDOWS\SYSTEM32\tasklist.exe` 控制台窗口。
  新增 `core/subproc.py` 统一使用 `CREATE_NO_WINDOW` 启动探测子进程，并让
  `runtime/workbench_bridge.py`、`knowledge/workbench.py` 使用该辅助函数。
- 新增 `tests/runtime/test_hidden_subprocess.py`（4 项），并复跑 `tests/runtime/test_targets.py` 13/13。
- EXE 重新构建并验证启动时无控制台弹窗；其余功能与 v2.0.0 相同。

## v2.0.0 — 2026-12-20

首个公开的 v2 发行版：通用客服工作流内核 + 多品类知识库 + Windows 单文件 EXE。

### 新增与升级

- **通用化商品/边界/知识库**：花椒、面包、电器等多品类样例；商品知识、分类语料、边界规则均走
  `pending → approved/rejected` 审核后生效；旧网盘/卡密/课程流程默认退出通用路径，仅在显式 legacy 履约下兼容。
- **统一工作流 v2**：统一事件入口、场景路由（售前/售中/售后）、快通道已审核 FAQ、三层知识检索
  （商品 > 分类 > 全局，不跨类、歧义不召回）、受控工具、输出校验、结构化转人工。
- **动态 LLM 边界判定**：LLM 可辅助理解场景与加严，硬底线（退款、投诉、改价、隐私、站外、违法等）
  由确定性规则兜底；无 API Key 或输出非法时走离线 fallback。
- **测试模式与双端目标**：页面可开启测试模式并选择测试会话 UID，其他会话静默；支持网页端自动回复和
  `client_import` 导入模式；`DRY_RUN` 只记录不发送。
- **聊天记录导出**：知识库页新增“导出聊天记录”固定入口；自动探测 pddbot 会话库、工作台明文
  SQLite、工作台明文 `-mmbak` 备份；0 条也生成空包 + `report.json` 并显示反馈；有记录时自动走不可变归档、
  脱敏和配对导入。工作台 SQLCipher 加密库未解密。
- **Windows 单文件发行**：PyInstaller onefile + windowed，含 Qt 桌面界面；不内置 Chromium，运行时使用
  系统 Chrome；数据/日志/归档落在 EXE 所在目录。

### 验证

- 知识库全量测试 96/96；知识库页面 UI 回归 137/137；新增聊天导出测试 6/6。
- Windows EXE 构建成功并完成启动/重启/默认目录/数据库迁移/归档持久化检查；此前完整 QA 记录见
  [`qa/report.md`](qa/report.md)，本次增量见 [`qa/chat_export_report.md`](qa/chat_export_report.md)。

### 已知限制

- 当前环境未配置真实 DeepSeek Key，真实模型联网调用未验证（离线 fallback 与假 LLM 已验证）。
- PddWorkbench 客户端默认未开启 CDP；WBChat 为 SQLCipher 加密库，本版本不读取/不解密；客户端聊天
  自动导出取决于是否已有工作台明文备份或导出文件。
- 真实平台页面（网页端/客户端）DOM 交互范围受页面版本和登录态影响；新版本可能需调整选择器。
- 自动回复可能受平台规则限制，使用前请确认自有店铺和合规要求；建议先用测试模式/干跑验证。
