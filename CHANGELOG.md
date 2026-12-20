# Changelog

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
