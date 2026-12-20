# pddbot UI 主题与可读性升级报告（task-1）

> 范围：仅修改 `gui/**`、新增 `scripts/ui_preview.py` 与 `tests/ui/**`。未改业务逻辑、`core/**`、`runtime/**`、`llm/**`、`tools/**`、`db/**`、`.env`、`qa/**`、`packaging/**`、`dist/**`；未创建 git commit。
> 自测全程使用 `tests/ui/.tmp_*` 下的临时数据库/临时登录态路径，结束后删除；真实 `db/pddbot.db` 只做 SHA-256 只读校验（前后一致）。

## 1. 结论摘要

- **验收项：10 / 10 达成**（见第 6 节逐项证据）。
- 主题：`Fusion` + 显式浅色高对比 `QPalette` + 全局 QSS；即使调用前 `QApplication` 已被设为深色 palette（模拟 Windows 深色系统主题），`apply_theme(app)` 后仍为同一套浅色高对比主题。
- 自动化自测：**断言 PASS 43 / 43**，**控件对比度 173 / 173**，**导航四态 4 / 4**，**页面切换截图 10 / 10**。
- 既有离线 smoke：`.venv\Scripts\python.exe -m llm._smoke_test` → `所有 smoke test 通过 ✓`（退出码 0）。
- 全量截图（10 页 + 2 张空态 + 4 张弹窗/下拉 + 10 张 dark_precheck + 10 张 selftest）已人工逐张目检（`read_image`）。

## 2. 改动清单

| 文件 | 类型 | 说明 |
|---|---|---|
| `gui/theme.py` | 新增 | 设计 token（`TOKENS`）、`FONT_FAMILIES`、`FONT_SIZES`、`SIZES`；`build_palette()`、`build_stylesheet()`、`apply_theme()`、`applied_style_name()`、`contrast_ratio()`、`set_variant()`、`enforce_button_heights()`、`page_title()/subtitle_label()/hint_label()/muted_label()/make_console_edit()` |
| `gui/app.py` | 修改 | `QApplication` 创建后立即 `apply_theme(app)`（在 `MainWindow()` 之前） |
| `gui/main_window.py` | 修改 | 主窗口 `resize(1240, 800)`、最小 1120×700；导航 objectName=`navList`、宽 176，删除内联 QSS；每页构造后调用 `enforce_button_heights(page)`；状态栏标签走全局 QSS |
| `gui/pages/home.py` | 修改 | 删除按钮/统计卡片内联 QSS；标题/提示改 role；启动/停止按钮 objectName=`startButton` + `variant` 切换（primary 蓝 / danger 红），保留全部信号与逻辑；保存/清除登录态按钮改 accent / dangerOutline |
| `gui/pages/catalog.py` | 修改 | 删除 `QFont("",16)` 与 `#888` 内联样式；标题/说明/计数改 role；按钮加 variant（新增 primary、删除 dangerOutline、命中测试/商品问答 accent）；对话框 OK 按钮 primary、console 输出区 objectName=`consoleOutput`；对话框按钮高度统一 |
| `gui/pages/qa.py` | 修改 | 同 Catalog：去内联样式/`QFont`，标题/说明/计数 role，按钮 variant，`QaEditDialog` 的 OK primary + 按钮高度 |
| `gui/pages/model.py` | 修改 | 去内联样式与 `QFont`；标题/说明 role；Provider 只读框改用全局 `QLineEdit[readOnly="true"]`；保存 primary、测试连接 accent；输出区 `consoleOutput`；SpinBox 保留原生 Fusion 箭头并显式 36px 高 |
| `gui/pages/notify.py` | 修改 | 同 Model：去内联样式/`QFont`，标题/说明 role，保存 primary、测试发送 accent，输出区 `consoleOutput` |
| `gui/pages/settings.py` | 修改 | 去内联样式/`QFont`；标题/副标题/提示 role；保存路径 primary、打开目录 secondary、页内跳转按钮 accent；新增 `_default_path_text()`，默认路径位于项目根外时显示绝对路径（隔离数据目录兼容，无业务影响）；按钮高度统一 |
| `gui/pages/app_config.py` | 修改 | 去内联样式/`QFont`；标题/说明 role；保存 primary；按钮高度统一 |
| `gui/pages/stage_reply.py` | 修改 | 去内联样式/`QFont`；卡片 objectName=`stageCard`、标题 role=`cardTitle`、提示 role=`hint`；占位符提示条 role=`codeHint`；模板编辑框 `mono` 属性；滚动区/内层去 `#fafafa`；预览输出区 `consoleOutput`；保存 primary、预览 accent；对话框按钮高度 |
| `gui/pages/logs.py` | 修改 | 日志等级色改用 token（DEBUG/INFO/SUCCESS/WARNING/ERROR/CRITICAL 在 `#EEF3FA` 上全部 ≥4.5:1）；编辑器 objectName=`consoleOutput`，去内联 12px/`#fafafa`；清空按钮 dangerOutline |
| `gui/pages/conversations.py` | 修改 | 角色色改用 token；标题/计数/uid 提示 role；聊天流 `consoleOutput`；去内联 `#fafafa`；正文 `#172033` |
| `scripts/ui_preview.py` | 新增 | 隔离临时 DB 的截图脚本；真实 `windows` 平台 + `WA_DontShowOnScreen`（保证 Windows 字体/样式真实加载且不弹窗）；`--dark-precheck` 模拟系统深色 palette 后再 `apply_theme`；截图清单、真实 DB 前后 SHA-256 校验 |
| `tests/ui/test_theme.py` | 新增 | 独立自测脚本（venv 无 pytest）：主题/字体/按钮/导航四态/对比度审计/逐页切换截图/弹窗/深色覆盖对比 43 项断言 |
| `tests/ui/report.md` | 新增 | 本报告 |
| `tests/ui/evidence/**` | 新增 | 全部截图（见第 5 节） |
| `tests/ui/*.log` | 新增 | 实际运行日志：`preview_stdout.log`、`preview_stderr.log`、`dark_precheck_stdout.log`、`test_run.log`、`llm_smoke.log` |

所有页面已无内联颜色/字号硬编码：`Select-String -Path gui\*.py,gui\pages\*.py -Pattern 'setStyleSheet|QFont\(""|#888|#666|#fafafa'` 除 `gui/theme.py` 的注释/`apply_theme` 外无命中。

## 3. 设计 token

### 3.1 颜色（`gui/theme.py: TOKENS`）

| 用途 | token | 色值 |
|---|---|---|
| 页面背景 | `BG` | `#F2F4F8` |
| 卡片/输入/表格/按钮底 | `SURFACE` | `#FFFFFF` |
| 表格隔行 | `SURFACE_ALT` | `#F3F6FB` |
| 左侧导航底 | `SIDEBAR` | `#E9EEF6` |
| 表头/状态栏 | `PANEL` | `#E4EBF5` |
| 占位符提示条 | `CODE_BG` | `#EAF0F8` |
| 只读输出区（日志/测试结果/会话流/预览） | `CONSOLE` | `#EEF3FA` |
| 只读输入框 | `READONLY` | `#EEF2F8` |
| 正文文字 | `TEXT` | `#172033` |
| 副标题/说明 | `TEXT_SECONDARY` | `#435266` |
| 计数/提示 | `TEXT_MUTED` | `#556274` |
| 占位符文字 | `TEXT_PLACEHOLDER` | `#5F6F86` |
| 禁用文字 | `TEXT_DISABLED` | `#6E7A8C` |
| 链接 | `LINK` | `#1A4FA3` |
| 主色（主按钮/导航选中/默认按钮） | `PRIMARY` | `#1D5BBF` |
| 主色 hover / pressed | `PRIMARY_HOVER` / `PRIMARY_PRESSED` | `#174AA0` / `#123D85` |
| 次级强调按钮（保存登录态/测试发送/命中测试等） | `ACCENT_BG` / `ACCENT_BORDER` / `ACCENT_TEXT` | `#DCE8FB` / `#7FA4E0` / `#123C86` |
| 危险/停止 | `DANGER` / `DANGER_HOVER` / `DANGER_PRESSED` | `#C62828` / `#A51F1F` / `#8E1B1B` |
| 危险描边（删除/清空/清除登录态） | `DANGER_TEXT` / `DANGER_BORDER` / `DANGER_SOFT` | `#B42318` / `#D08A8A` / `#FDECEC` |
| 卡片/分组框边框 | `BORDER` | `#C9D2E0` |
| 输入/按钮边界 | `BORDER_CONTROL` | `#7E8FA8` |
| 焦点/高亮 | `BORDER_FOCUS` | `#1D5BBF` |
| 导航未选中 / hover | `NAV_TEXT` / `NAV_HOVER_BG` + `NAV_HOVER_TEXT` | `#1B2A41` / `#D7E3F4` + `#12233F` |
| 导航选中 | `NAV_SELECTED_BG` / `NAV_SELECTED_TEXT` | `#1D5BBF` / `#FFFFFF` |
| 导航禁用 | `NAV_DISABLED_TEXT` | `#5F6B7C` |
| 禁用按钮 | `BTN_DISABLED_BG` / `BTN_DISABLED_BORDER` / `BTN_DISABLED_TEXT` | `#E4E8EF` / `#BFC9D8` / `#6E7A8C` |
| 表头/选中/隔行 | `TABLE_HEADER_BG` / `SELECTED_BG` + `SELECTED_TEXT` / `GRID` / `ROW_HOVER` | `#E4EBF5` / `#1D5BBF` + `#FFFFFF` / `#D5DEEA` / `#E9F1FC` |
| 日志等级（`CONSOLE` 底） | `LOG_DEBUG` `LOG_INFO` `LOG_SUCCESS` `LOG_WARNING` `LOG_ERROR` `LOG_CRITICAL` | `#475569` `#172033` `#17612F` `#9A4A00` `#B42318` `#8E1B1B` |
| 会话角色（`CONSOLE` 底） | `ROLE_USER` / `ROLE_CS` / `ROLE_BOT` | `#17458F` / `#6B3F1D` / `#17612F` |

### 3.2 字体 / 字号（px）

- 字体族优先级：`Microsoft YaHei UI` → `Microsoft YaHei` → `Segoe UI` → `Noto Sans CJK SC` → `sans-serif`（`QFont.setFamilies` + QSS `font-family`）；等宽：`Cascadia Mono` → `Consolas` → `Courier New` → `monospace`。
- 实际解析：`QFontInfo(正文 QLabel).family() == "Microsoft YaHei"`；`QFontDatabase` 中 `Microsoft YaHei UI`、`Microsoft YaHei`、`Segoe UI` 均存在（详见 `test_run.log` [2]）。

| 角色 | 字号 | 字重 |
|---|---|---|
| 正文 / 表单 / 按钮 / 输入框 | 14px | 400（按钮 500，主按钮 600） |
| 提示/计数/表头/日志控制台/等宽区 | 13px | 400（表头 600） |
| 页面标题 `role=pageTitle` | 22px | 600 |
| 统计卡片数值 `role=statValue` | 24px | 600 |
| 卡片标题 `role=cardTitle` / GroupBox 标题 | 15px | 600 |
| 导航 | 15px | 400（选中 600） |
| 首页启动/停止 | 18px | 600 |

### 3.3 尺寸 / 间距

| 项 | 值 |
|---|---|
| 全局按钮最小高度 | 38px（QSS `min-height:36px` + 上下边框 2px；≥36 要求） |
| 主操作按钮（`variant=primary/accent`：保存/测试/新增/保存登录态） | 44px（QSS `min-height:42px` + 边框 2px） |
| 首页启动/停止 `startButton` | 58px（QSS `min-height:56px` + 边框 2px） |
| 按钮水平内边距 | 16px（首页大按钮 20px） |
| 输入框 / 下拉框 / 只读框 | 高约 38px（`min-height:22px` + 上下 padding 12 + 边框 2） |
| SpinBox | 显式 `setMinimumHeight(36)`，保留原生 Fusion 上下箭头 |
| 圆角 | 控件/按钮 6px，卡片/GroupBox 10px，表格/控制台 8px |
| 导航宽度 | 176px（原 160px） |
| 主窗口初始逻辑尺寸 | 1280×820（原 1200×760；`MainWindow()` 默认 `resize(1240,800)`，预览脚本统一 1280×820），最小 1120×700 |
| 页面边距 | 沿用原 16/20/28px，未改动页面结构 |

### 3.4 QSS 覆盖的控件

`QWidget` 基础字体/颜色；`QMainWindow/QDialog/QStackedWidget`；`QLabel`（role：`pageTitle`/`subtitle`/`hint`/`muted`/`statTitle`/`statValue`/`codeHint`/`link`/`cardTitle`）；`QFrame#statCard`/`QFrame#stageCard`；`QPushButton`（默认 / `variant=primary|accent|danger|dangerOutline` / `#startButton` / `:hover` `:pressed` `:focus` `:disabled`）；`QLineEdit/QTextEdit/QPlainTextEdit/QComboBox`（含 `placeholder-text-color`、`readOnly`、`disabled`、`#consoleOutput`、`[mono="true"]`）；`QComboBox QAbstractItemView`（含 `::item` / `::item:selected`）；`QCheckBox/QRadioButton`（indicator 各态）；`QGroupBox` + `::title`；`QScrollArea`；`QSplitter::handle`；`QTableView/QTableWidget`（item/selected/hover/alternate）、`QHeaderView::section`、`QTableCornerButton::section`；`QListWidget#navList`（item/hover/selected/disabled）；`QStatusBar`；`QMenu`（item/selected/disabled/separator）；`QToolTip`；`QMessageBox`（Label / 默认按钮 / 其它按钮）；`QTabWidget/QTabBar/QToolButton`（防御性覆盖）；纵向/横向 `QScrollBar`（track/handle/hover/去掉箭头按钮）；`QAbstractScrollArea::corner`。
`QMessageBox` 不单独设 palette，直接继承 `QApplication` 的浅色高对比 palette + QSS；实测截图与像素统计见第 5 节与 `test_run.log` [7]。

## 4. 对比度表（WCAG 2.1，`L` 为相对亮度）

### 4.1 关键颜色对

| 用途 | 前景 | 背景 | 相对亮度（fg / bg） | 对比度 | 要求 | 结果 |
|---|---|---|---|---|---|---|
| 正文（白底） | `#172033` | `#FFFFFF` | 0.0145 / 1.0000 | 16.27:1 | ≥4.5 | PASS |
| 正文（页面底） | `#172033` | `#F2F4F8` | 0.0145 / 0.9036 | 14.77:1 | ≥4.5 | PASS |
| 副标题（白底） | `#435266` | `#FFFFFF` | 0.0819 / 1.0000 | 7.96:1 | ≥4.5 | PASS |
| 副标题（页面底） | `#435266` | `#F2F4F8` | 0.0819 / 0.9036 | 7.23:1 | ≥4.5 | PASS |
| 提示/计数（白底） | `#556274` | `#FFFFFF` | 0.1193 / 1.0000 | 6.20:1 | ≥4.5 | PASS |
| 提示/计数（页面底） | `#556274` | `#F2F4F8` | 0.1193 / 0.9036 | 5.63:1 | ≥4.5 | PASS |
| 占位符（白底） | `#5F6F86` | `#FFFFFF` | 0.1552 / 1.0000 | 5.12:1 | ≥4.5 | PASS |
| 占位符（页面底） | `#5F6F86` | `#F2F4F8` | 0.1552 / 0.9036 | 4.65:1 | ≥4.5 | PASS |
| 链接（页面底） | `#1A4FA3` | `#F2F4F8` | 0.0846 / 0.9036 | 7.09:1 | ≥4.5 | PASS |
| 主按钮白字 | `#FFFFFF` | `#1D5BBF` | 1.0000 / 0.1150 | 6.36:1 | ≥4.5 | PASS |
| 主按钮 hover | `#FFFFFF` | `#174AA0` | 1.0000 / 0.0762 | 8.32:1 | ≥4.5 | PASS |
| 危险/停止按钮白字 | `#FFFFFF` | `#C62828` | 1.0000 / 0.1368 | 5.62:1 | ≥4.5 | PASS |
| 危险 hover | `#FFFFFF` | `#A51F1F` | 1.0000 / 0.0908 | 7.46:1 | ≥4.5 | PASS |
| 强调按钮文字 | `#123C86` | `#DCE8FB` | 0.0508 / 0.7989 | 8.42:1 | ≥4.5 | PASS |
| 危险描边按钮文字 | `#B42318` | `#FFFFFF` | 0.1097 / 1.0000 | 6.57:1 | ≥4.5 | PASS |
| 危险描边 hover | `#B42318` | `#FDECEC` | 0.1097 / 0.8693 | 5.76:1 | ≥4.5 | PASS |
| 只读输入框文字 | `#33445C` | `#EEF2F8` | 0.0561 / 0.8846 | 8.81:1 | ≥4.5 | PASS |
| 控制台输出文字 | `#172033` | `#EEF3FA` | 0.0145 / 0.8918 | 14.59:1 | ≥4.5 | PASS |
| 代码提示条文字 | `#1B2A41` | `#EAF0F8` | 0.0227 / 0.8659 | 12.60:1 | ≥4.5 | PASS |
| 禁用按钮文字 | `#6E7A8C` | `#E4E8EF` | 0.1913 / 0.8044 | 3.54:1 | ≥3.0（禁用可辨） | PASS |
| 输入/按钮边界（对白底，非文本 3:1） | `#7E8FA8` | `#FFFFFF` | 0.2691 / 1.0000 | 3.29:1 | ≥3.0（非文本） | PASS |
| 表头文字 | `#172033` | `#E4EBF5` | 0.0145 / 0.8250 | 13.56:1 | ≥4.5 | PASS |
| 表格隔行文字 | `#172033` | `#F3F6FB` | 0.0145 / 0.9193 | 15.02:1 | ≥4.5 | PASS |
| 表格选中行 | `#FFFFFF` | `#1D5BBF` | 1.0000 / 0.1150 | 6.36:1 | ≥4.5 | PASS |
| 日志 DEBUG | `#475569` | `#EEF3FA` | 0.0886 / 0.8918 | 6.80:1 | ≥4.5 | PASS |
| 日志 INFO | `#172033` | `#EEF3FA` | 0.0145 / 0.8918 | 14.59:1 | ≥4.5 | PASS |
| 日志 SUCCESS | `#17612F` | `#EEF3FA` | 0.0894 / 0.8918 | 6.76:1 | ≥4.5 | PASS |
| 日志 WARNING | `#9A4A00` | `#EEF3FA` | 0.1177 / 0.8918 | 5.62:1 | ≥4.5 | PASS |
| 日志 ERROR | `#B42318` | `#EEF3FA` | 0.1097 / 0.8918 | 5.90:1 | ≥4.5 | PASS |
| 日志 CRITICAL | `#8E1B1B` | `#EEF3FA` | 0.0661 / 0.8918 | 8.11:1 | ≥4.5 | PASS |
| 会话角色·客户 | `#17458F` | `#EEF3FA` | 0.0642 / 0.8918 | 8.25:1 | ≥4.5 | PASS |
| 会话角色·人工客服 | `#6B3F1D` | `#EEF3FA` | 0.0677 / 0.8918 | 8.00:1 | ≥4.5 | PASS |
| 会话角色·Bot | `#17612F` | `#EEF3FA` | 0.0894 / 0.8918 | 6.76:1 | ≥4.5 | PASS |

### 4.2 左侧导航四态（从实际 `theme.build_stylesheet()` 解析 QSS，`test_run.log` [4]）

| 状态 | 选择器 | 前景 | 背景 | 对比度 | 要求 | 结果 |
|---|---|---|---|---|---|---|
| 未选中 | `QListWidget#navList::item` | `#1B2A41` | `#E9EEF6` | 12.40:1 | ≥4.5 | PASS |
| 悬停 | `QListWidget#navList::item:hover:!selected` | `#12233F` | `#D7E3F4` | 12.10:1 | ≥4.5 | PASS |
| 选中 | `QListWidget#navList::item:selected` | `#FFFFFF` | `#1D5BBF` | 6.36:1 | ≥4.5 | PASS |
| 禁用 | `QListWidget#navList::item:disabled` | `#5F6B7C` | `#E9EEF6` | 4.64:1 | ≥4.5 | PASS |

### 4.3 逐控件运行时审计（`test_run.log` [5]）

`tests/ui/test_theme.py` 切换到 10 个页面，遍历 **当前可见** 的 `QLabel / QPushButton / QLineEdit / QTextEdit / QPlainTextEdit / QComboBox / QCheckBox / QRadioButton / QTableWidget / QGroupBox`，前景色读取 **控件真实 `palette()`**（经 QSS 生效后），背景色按控件类型/父级卡片（`statCard` / `stageCard` / `QGroupBox`）解析；按字号与字重判定大文本（24px 或 ≥18.66px 且字重 ≥600 → 阈值 3.0；禁用 → 3.0；其余 4.5）。**173 / 173 通过**，聚合行如下：

| 控件/角色 | 前景 | 背景 | 字号px | 阈值 | 对比度 | 实例数 | 结果 |
|---|---|---|---|---|---|---|---|
| QCheckBox | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 7 | PASS |
| QComboBox | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 3 | PASS |
| QGroupBox | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 7 | PASS |
| QHeaderView（QSS token） | `#172033` | `#E4EBF5` | 13 | 4.5 | 13.56:1 | 3 | PASS |
| QLabel role=cardTitle | `#172033` | `#FFFFFF` | 15 | 4.5 | 16.27:1 | 5 | PASS |
| QLabel role=codeHint | `#1B2A41` | `#EAF0F8` | 13 | 4.5 | 12.60:1 | 1 | PASS |
| QLabel role=hint | `#556274` | `#F2F4F8` | 13 | 4.5 | 5.63:1 | 3 | PASS |
| QLabel role=hint | `#556274` | `#FFFFFF` | 13 | 4.5 | 6.20:1 | 12 | PASS |
| QLabel role=link | `#1A4FA3` | `#F2F4F8` | 14 | 4.5 | 7.09:1 | 1 | PASS |
| QLabel role=muted | `#556274` | `#F2F4F8` | 13 | 4.5 | 5.63:1 | 3 | PASS |
| QLabel role=pageTitle | `#172033` | `#F2F4F8` | 22 | 3.0 | 14.77:1 | 9 | PASS |
| QLabel role=statTitle | `#435266` | `#FFFFFF` | 13 | 4.5 | 7.96:1 | 4 | PASS |
| QLabel role=statValue | `#172033` | `#FFFFFF` | 24 | 3.0 | 16.27:1 | 4 | PASS |
| QLabel role=subtitle | `#435266` | `#F2F4F8` | 14 | 4.5 | 7.23:1 | 7 | PASS |
| QLabel 默认 | `#172033` | `#F2F4F8` | 14 | 4.5 | 14.77:1 | 9 | PASS |
| QLabel 默认 | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 13 | PASS |
| QLineEdit | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 14 | PASS |
| QLineEdit readOnly | `#33445C` | `#EEF2F8` | 14 | 4.5 | 8.81:1 | 1 | PASS |
| QPlainTextEdit consoleOutput | `#172033` | `#EEF3FA` | 13 | 4.5 | 14.59:1 | 1 | PASS |
| QPushButton accent | `#123C86` | `#DCE8FB` | 14 | 4.5 | 8.42:1 | 8 | PASS |
| QPushButton dangerOutline | `#B42318` | `#FFFFFF` | 14 | 4.5 | 6.57:1 | 4 | PASS |
| QPushButton primary | `#FFFFFF` | `#1D5BBF` | 14 | 4.5 | 6.36:1 | 7 | PASS |
| QPushButton primary `startButton` | `#FFFFFF` | `#1D5BBF` | 18 | 4.5 | 6.36:1 | 1 | PASS |
| QPushButton secondary | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 18 | PASS |
| QRadioButton | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 10 | PASS |
| QTableWidget | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 3 | PASS |
| QTableWidget 选中行 | `#FFFFFF` | `#1D5BBF` | 14 | 4.5 | 6.36:1 | 3 | PASS |
| QTableWidget 隔行 | `#172033` | `#F3F6FB` | 14 | 4.5 | 15.02:1 | 3 | PASS |
| QTextEdit（QaEditDialog 内） | `#172033` | `#FFFFFF` | 13 | 4.5 | 16.27:1 | 1 | PASS |
| QTextEdit 可编辑 | `#172033` | `#FFFFFF` | 14 | 4.5 | 16.27:1 | 1 | PASS |
| QTextEdit 禁用（阶段模板） | `#6E7A8C` | `#E4E8EF` | 13 | 3.0 | 3.54:1 | 4 | PASS |
| QTextEdit consoleOutput | `#172033` | `#EEF3FA` | 13 | 4.5 | 14.59:1 | 3 | PASS |

注：`QTextEdit` 13px/白底 1 条为 `QaEditDialog` 内的多行输入框（在弹窗检查时 QSS 生效，随后被截图验证）；`QComboBox` 下拉项选中/未选中的对比度见 4.1/4.2 及第 5 节下拉截图。

## 5. 逐页截图与目检结论

环境：1280×820 逻辑像素，Windows 125% 缩放 → 截图 **1600×1025** 物理像素（DPR 1.25）；真实 `windows` 平台 + `WA_DontShowOnScreen`（`QFontDatabase` 可用 Microsoft YaHei UI / Segoe UI；不使用 `offscreen`，因为该插件在 Windows 上找不到字体目录、中文会缺字）。全部截图由 `scripts/ui_preview.py` 使用隔离临时库生成，含无敏感占位样例数据（`example.invalid` 域名、`demo_buyer_xxx` 假 uid）。

| 序号 | 截图路径（`tests/ui/evidence/`） | 页面/状态 | 目检结论 |
|---|---|---|---|
| 1 | `01_home.png` | Home | 浅灰页底 + 白色统计卡片；导航选中蓝底白字、未选深字清晰；启动按钮 58px 白字蓝底；保存登录态/清除登录态层级清楚；链接深蓝可读；无裁切/重叠。 |
| 2 | `02_model.png` | Model | 标题/说明/表单标签均为深色；Provider 只读框为浅灰底深字；API Key 仅显示 `sk-...` 占位；保存（主蓝）/测试连接（浅蓝）/重新载入（白）层级明确；SpinBox 原生上下箭头可见；控制台输出区为 `#EEF3FA` 浅蓝灰底而非刺眼纯白，等宽字体、文字清晰。 |
| 3 | `03_catalog.png` | Catalog（3 条样例数据） | 表头深字浅蓝底、行文字深色、隔行微弱区分；操作按钮新增主蓝、删除红描边、命中测试/商品问答浅蓝；说明文字 14px 次级色清晰；无溢出。 |
| 4 | `03a_catalog_empty.png` | Catalog 空态 | 表头 + 空表体，无异常白块/错位；「共 0 条」灰蓝字可读。 |
| 5 | `04_qa.png` | QA（5 条样例数据，含 1 条「待填写」） | 表格列宽合理、选中/隔行配色协调；筛选下拉白底深字；按钮层级清楚；无裁切。 |
| 6 | `04a_qa_empty.png` | QA 空态 | 空表干净，控件对齐正常。 |
| 7 | `05_settings.png` | Settings | 三个 GroupBox 白底浅边框、标题嵌在边框上（标题底与页面底色一致）；复选框选中为实心蓝色、未选中为白底描边，状态区分明确；只读说明/路径占位文字可读；「保存路径」主蓝与「打开项目目录」白底区分；无溢出。 |
| 8 | `06_logs.png` | Logs（示例 6 级日志） | 控制台浅蓝灰底 `#EEF3FA`，DEBUG/INFO/SUCCESS/WARNING/ERROR/CRITICAL 六色全部清晰可辨；工具栏下拉与两个按钮对齐良好；无刺眼纯白。 |
| 9 | `07_conversations.png` | Conversations（2 个样例会话，选中第一行） | 搜索框、刷新按钮、计数清晰；左侧表格选中行蓝底白字；右侧会话流 `consoleOutput` 浅蓝灰底，客户/Bot 角色色与正文 `#172033` 可读；分隔条可见。 |
| 10 | `08_stage_reply.png` | StageReply | 占位符提示条 `#EAF0F8` 等宽字体清晰；5 张卡片白底圆角、标题/说明/提示层级明确；单选按钮选中为实心蓝；auto 模式下模板框灰底禁用且占位文字可辨；滚动条样式正常。 |
| 11 | `09_notify.png` | Notify | GroupBox 内复选框、Webhook 输入框、占位文字可读；保存/测试发送/重新载入层级清楚；测试结果控制台区浅蓝灰底；无异常白块。 |
| 12 | `10_app_config.png` | AppConfig | 滚动区透明融入页底，GroupBox 白卡；四行 URL 输入框与占位文字清晰；按钮行层级明确；无裁切。 |
| 13 | `11_catalog_edit_dialog.png` | CatalogEditDialog（弹窗） | QDialog 背景 `#F2F4F8`；QComboBox 白底深字带箭头；文本框白底深字、占位/内容可读；OK 主蓝 44px、Cancel 白底 38px；无溢出。 |
| 14 | `12_qa_edit_dialog.png` | QaEditDialog（弹窗） | 同主题；多行输入框、复选框（蓝底选中）、OK/Cancel 按钮清晰；无文字被裁切。 |
| 15 | `13_messagebox.png` | QMessageBox 警告（弹窗） | 浅色底、深色「匹配值不能为空」、黄色警告图标、默认 OK 蓝色按钮；继承应用主题正常。 |
| 16 | `14_combobox_popup.png` | QComboBox 下拉打开态（QA 筛选） | 弹出列表白底深字，选中项蓝底白字；边框/圆角与主题一致；长选项完整显示。 |
| 17 | `dark_precheck/*.png`（10 张：`01_home.png` … `10_app_config.png` 同名；另 4 张弹窗） | 先设置深色系统 palette 再 `apply_theme` | 与正常主题同名截图对照，主色集合完全一致；4 张弹窗差异像素 0；页面仅 0.008%–0.028% 的抗锯齿字形边缘差异（见第 7 节说明）。 |
| 18 | `selftest/*.png`（10 张） | `test_theme.py` 内页面切换时自动抓取 | 10/10 成功、非空、≥1280×800；无异常。 |

预览脚本渲染的说明文字里出现了隔离目录路径（`tests\ui\.tmp_preview_*\...`），这是隔离数据目录的正常表现；真实运行显示项目根内相对默认路径。

## 6. 验收项逐条状态（10 / 10）

| # | 验收项 | 状态 | 证据 |
|---|---|---|---|
| 1 | 统一主题：Fusion + 明确浅色高对比 QPalette + 全局 QSS，不继承 Windows 深色；修复页面内联浅色底；输出区/文本框/表格/日志区协调 | **PASS** | `gui/theme.py` `apply_theme()`；`gui/app.py` 启动即调用；QSS 12660+ chars 覆盖全部控件；无页面内联颜色；`test_run.log` [1] 8 项 + 截图 01/02/06/07/08/09/13/14/15/16 |
| 2 | 左侧导航固定背景与文字色，选中/未选中/悬停/禁用四态清晰，选中高亮 ≥4.5:1 | **PASS** | `QListWidget#navList` 规则；四态实测 12.40 / 12.10 / 6.36 / 4.64 :1；`test_run.log` [4]；截图 01–10 左侧栏 |
| 3 | 正文与次级说明达到 WCAG AA（正文 ≥4.5、大字号 ≥3.0）；不再用 #888/#999 当正文；禁用/占位保持可辨 | **PASS** | 4.1–4.3；173/173 控件通过；最弱正文类为 `hint` 5.63:1，占位符 5.12:1（白底）；禁用 3.54:1；全仓库 `#888/#666/#999` 内联文字 0 处 |
| 4 | 字体：中文 Microsoft YaHei UI / Microsoft YaHei、西文 Segoe UI；基础 13–14px、标题 20–24px、导航 14–15px、按钮 14px；去掉零散 `QFont("",16)` | **PASS** | `QFontDatabase` 可用；实际解析 `Microsoft YaHei`；14/22/15/14px；`QFont("",…` 0 处（`QFont.Bold` 仅用于富文本字重）；`test_run.log` [2] |
| 5 | 按钮：全局最小高度 ≥36（主操作 44–58）；水平内边距 16（QSS）；主/次层级明确；禁用态可辨；首页启动/停止保留语义色且协调 | **PASS** | 主窗口按钮 ≥38（QSS `min-height:36`+2 边框）；`variant=primary/accent` → `min-height:42`+2 = 44px，且 `enforce_button_heights` 显式 ≥44；`startButton` 58px（显式 + QSS 56+2）；主蓝/浅蓝/白底/红描边/危险红分级；截图 01/02/03/05/09/11 |
| 6 | 控件覆盖（LineEdit/TextEdit/PlainTextEdit/ComboBox/SpinBox/TableView/TableWidget/HeaderView/CheckBox/RadioButton/GroupBox/ScrollArea/Splitter/StatusBar/Dialog/MessageBox/Menu/ToolTip/滚动条）；弹窗与下拉可读 | **PASS** | QSS 覆盖清单见 3.4；截图 06/07/08/10/11/12/13/14/16；QMessageBox 像素统计（BG 5856、PRIMARY 1481、TEXT 96 采样）与下拉（SURFACE 19424、PRIMARY 4045、WHITE 19424）见 `test_run.log` [7]；菜单/提示/选项卡由同一 QSS 定义 |
| 7 | 逐页截图：Home、Model、Catalog、QA、Settings、Logs、Conversations、StageReply、Notify、AppConfig（+ 弹窗/下拉；Catalog/QA 空态与有数据态） | **PASS** | 第 5 节表：10 页 + 2 空态 + 4 弹窗/下拉；全部 1600×1025（逻辑 1280×820），已逐张 `read_image` 目检 |
| 8 | 亮/暗系统主题证明：先设深色 QPalette 再 apply_theme，palette 仍为浅色且对比度一致；截图或像素证明 | **PASS** | `test_run.log` [1]：预置 Window=`#1E1E1E` 后 13/13 palette 角色被覆盖、Window 亮度 245；[8]：9 张同名截图对比，4 张弹窗 0 差异，页面差异 0.008%–0.028%（≤0.15%，与同主题两次运行 ClearType 噪声 0.034%–0.049% 同量级），top-12 主色集合 9/9 一致；重复 `apply_theme` 再次覆盖深色 palette 通过 |
| 9 | 自动化自测：Fusion/palette、逐页控件对比度 N/N、导航四态、按钮高度、字体族解析、页面实例化切换截图、无异常；既有 smoke 通过 | **PASS** | `test_run.log`：断言 43/43、控件 173/173、导航 4/4、页面 10/10；consistent `llm._smoke_test` 退出 0（`tests/ui/llm_smoke.log`） |
| 10 | 视觉复核：逐页确认无明显裁切/文字溢出/低对比/白块突兀 | **PASS** | 第 5 节目检结论；发现的 3 个问题（对话框 OK 未变主色、SpinBox 箭头不可见、主操作按钮高度不足 44）均已修复后重新出图并复测 |

## 7. 实际验证命令与结果

环境：`C:\Users\myy24\Downloads\pddbot`，`.venv\Scripts\python.exe`（Python 3.11.18），PySide6 6.8.0.2，Windows 125% DPI。无 pytest，自测为独立脚本。

```powershell
# 1) 语法编译（0 错）
$files = @('gui\theme.py','gui\app.py','gui\main_window.py','scripts\ui_preview.py','tests\ui\test_theme.py') + (Get-ChildItem gui\pages\*.py | % FullName)
.venv\Scripts\python.exe -m py_compile @files        # exit 0

# 2) 逐页截图（隔离临时 DB；真实 DB SHA-256 前后一致）
.venv\Scripts\python.exe scripts\ui_preview.py 1> tests\ui\preview_stdout.log 2> tests\ui\preview_stderr.log   # exit 0
#    → real_db_unchanged=True；12 张 PAGE（1600x1025 logical 1280x820）+ 4 张 DIALOG

# 3) 深色系统 palette 模拟截图（同隔离目录；不截空态）
.venv\Scripts\python.exe scripts\ui_preview.py --dark-precheck --out tests\ui\evidence\dark_precheck --no-empty-shots 1> tests\ui\dark_precheck_stdout.log 2> tests\ui\dark_precheck_stderr.log   # exit 0

# 4) 主题自动化自测
.venv\Scripts\python.exe tests\ui\test_theme.py 1> tests\ui\test_run.log 2> tests\ui\test_stderr.log   # exit 0
#    → 断言结果：PASS 43 / 43（全部通过）
#    → 控件对比度：173/173（全部通过）
#    → 导航四态：4/4；页面切换截图：10/10

# 5) 既有离线 smoke（回归）
.venv\Scripts\python.exe -m llm._smoke_test *> tests\ui\llm_smoke.log   # exit 0，末尾 “所有 smoke test 通过 ✓”
```

`test_run.log` [8] 末次像素对比（正常截图 vs dark_precheck）：

| 文件 | 差异像素 | 比例 | 主色集合一致 |
|---|---|---|---|
| 01_home.png | 285 / 1640000 | 0.0174% | 是 |
| 02_model.png | 339 / 1640000 | 0.0207% | 是 |
| 03_catalog.png | 459 / 1640000 | 0.0280% | 是 |
| 08_stage_reply.png | 132 / 1640000 | 0.0080% | 是 |
| 10_app_config.png | 229 / 1640000 | 0.0140% | 是 |
| 11_catalog_edit_dialog.png | 0 / 455000 | 0.0000% | 是 |
| 12_qa_edit_dialog.png | 0 / 489375 | 0.0000% | 是 |
| 13_messagebox.png | 0 / 33462 | 0.0000% | 是 |
| 14_combobox_popup.png | 0 / 110740 | 0.0000% | 是 |

同主题两次正常运行之间的基线像素差异实测为 0.0337%（Catalog）/ 0.0490%（Home），来源为不同进程窗口位置导致的 ClearType 亚像素抗锯齿色边差异（差异集中在字形/emoji 边缘，背景色块与主色集合完全一致），因此测试采用 ≤0.15% 的像素容差 + top-12 主色集合一致性双重判定；弹窗截图为严格 0 差异。

## 8. 已知问题 / 未验证项

1. **未真实切换 Windows 系统主题**：只在进程内模拟了系统深色 `QPalette`（先 `setStyle("Fusion")` + 深色 palette，再 `apply_theme`），没有修改注册表或系统设置；Windows 高对比度模式、系统对比度主题、窗口原生标题栏的深色/浅色表现未实测（Qt 6.8 已调用 `styleHints().setColorScheme(Qt.ColorScheme.Light)` 请求浅色标题栏；本脚本抓取的是窗口客户区，不含原生标题栏）。
2. **`QApplication.style()` 的 Qt 行为**：全局 `setStyleSheet` 后 Qt 用 `QStyleSheetStyle` 包装基础样式，`app.style().objectName()` 为空；`theme.apply_theme()` 在设置 QSS 之前通过 `setStyle("Fusion")` 固定基础样式并记录 `theme.applied_style_name(app) == "fusion"`（`test_run.log` [1] 同时断言 `QStyleFactory` 存在 Fusion 且 `app.style()` 为 Fusion/QStyleSheetStyle）。这是 Qt + 全局 QSS 的固有行为，并非未使用 Fusion。
3. **SpinBox 采用原生 Fusion 绘制**（Temperature / Max Tokens）：为保留清晰可用的上下箭头，未对 `QSpinBox/QDoubleSpinBox` 整体套 QSS 盒模型，仅由 palette 控制浅色并显式设置 36px 高度；其边框观感与其它 QSS 输入框略有差异（截图 02 可见，功能与可读性正常）。
4. **复选框/单选按钮选中态为实心蓝色填充**（蓝底圆/方），未使用勾选/圆点图标资源（不引入二进制资产）；选中/未选中/禁用区分明确，但与系统原生勾号观感不同。
5. **Emoji 图标**依赖系统 `Segoe UI Emoji` 字体渲染；不同 Windows 版本/字体更新下观感可能略有差别（部分为彩色、部分为单色字形）。这也是不同进程截图存在 0.008%–0.049% 像素差异的主要来源。
6. **`QDialogButtonBox` 标准按钮文本为英文 “OK / Cancel”**：Qt 内置标准按钮在未加载翻译器时的既有表现，非本次主题改动；未改按钮文本，以免影响既有交互习惯。
7. **主窗口默认尺寸有两处**：`MainWindow()` 默认 `resize(1240, 800)`，预览脚本统一设为 1280×820 出图（均 ≥1200×760）。主窗口最小尺寸设为 1120×700，小屏时可继续缩放，但未逐一测试所有页面在 1120×700 下的布局溢出（本次截图验证 1280×820）。
8. **应用入口 `gui.app.main()` 未直接整进程启动**：因其会向真实 `logs/` 写日志并初始化真实 DB/settings；主题应用路径通过在自测中调用同一个 `QApplication` + `apply_theme` + `MainWindow` 覆盖，`gui/app.py` 仅新增两行调用并完成语法编译检查。QA 可在隔离数据目录下做完整入口启动验收。
9. **`QTextEdit` 13px/白底**审计行来自弹窗检查（`QaEditDialog`）；逐页审计只统计主窗口各页面控件。
10. **验证期间环境备注**：约 23:55–23:57 期间 `core/store.py` 被其它并行任务更新，瞬时出现 `Store.__init__` 调用尚无 `_migrate_knowledge` 的中间态；随后文件补齐，本报告所有最终命令均在补齐后重新执行通过。UI 侧未修改 `core/**`。

## 9. 交付物路径

- 主题实现：`gui/theme.py`
- 主题接入：`gui/app.py`、`gui/main_window.py`、`gui/pages/*.py`
- 预览/截图脚本：`scripts/ui_preview.py`
- 自测脚本：`tests/ui/test_theme.py`
- 截图：`tests/ui/evidence/`（10 页面 + 2 空态 + 4 弹窗/下拉 + `dark_precheck/` + `selftest/`）
- 运行日志：`tests/ui/test_run.log`、`tests/ui/preview_stdout.log`、`tests/ui/preview_stderr.log`、`tests/ui/dark_precheck_stdout.log`、`tests/ui/llm_smoke.log`
- 本报告：`tests/ui/report.md`
