"""全局 UI 主题：强制浅色高对比（不继承 Windows 深色系统 palette）。

设计要点
--------
* ``apply_theme(app)`` 固定执行三步：``setStyle("Fusion")`` → 显式
  ``setPalette`` → 全局 QSS（``setStyleSheet``）。即使调用前 QApplication
  上是深色 palette（模拟系统深色主题），结果也是本文件的浅色高对比配色。
* 页面 / 对话框不再各自写死 ``color:#888`` / ``background:#fafafa`` 之类
  颜色，而是给控件打 ``role`` / ``variant`` 属性，由本文件的 QSS 统一控制。
* 颜色对比度全部按 WCAG 2.1 计算（见 ``contrast_ratio``），正文 ≥ 4.5:1。
"""
from __future__ import annotations

from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

APPLIED_BASE_STYLE = "Fusion"
LIGHT_THEME_PROPERTY = "pddbotLightTheme"

# ---------------------------------------------------------------------------
# 设计 token（颜色）
# ---------------------------------------------------------------------------
TOKENS: dict[str, str] = {
    # 页面 / 容器
    "BG": "#F2F4F8",            # 页面背景（浅冷灰）
    "SURFACE": "#FFFFFF",       # 卡片 / 输入框 / 表格 / 按钮底
    "SURFACE_ALT": "#F3F6FB",   # 表格隔行
    "SIDEBAR": "#E9EEF6",       # 左侧导航底色
    "PANEL": "#E4EBF5",         # 表头 / 状态栏
    "CODE_BG": "#EAF0F8",       # 占位符提示条
    "CONSOLE": "#EEF3FA",       # 只读输出区（日志 / 测试结果 / 会话流 / 预览）
    "READONLY": "#EEF2F8",      # 只读输入框
    # 边框
    "BORDER": "#C9D2E0",        # 卡片 / 分隔（装饰性）
    "BORDER_CONTROL": "#7E8FA8",  # 输入框 / 按钮边界（对白底 3.29:1）
    "BORDER_FOCUS": "#1D5BBF",
    # 文字
    "TEXT": "#172033",          # 正文（白底 16.27:1，页面底 14.77:1）
    "TEXT_SECONDARY": "#435266",  # 副标题 / 说明（白底 7.96:1，页面底 7.23:1）
    "TEXT_MUTED": "#556274",    # 计数 / 提示（白底 6.20:1，页面底 5.63:1）
    "TEXT_PLACEHOLDER": "#5F6F86",  # 占位符（白底 5.12:1）
    "TEXT_DISABLED": "#6E7A8C",  # 禁用文字（可辨，不参与正文 AA 断言）
    "LINK": "#1A4FA3",          # 链接（页面底 7.09:1）
    # 主色 / 语义色
    "PRIMARY": "#1D5BBF",       # 主按钮 / 导航选中（白字 6.36:1）
    "PRIMARY_HOVER": "#174AA0",  # 白字 8.32:1
    "PRIMARY_PRESSED": "#123D85",
    "PRIMARY_BORDER": "#174AA0",
    "ACCENT_BG": "#DCE8FB",     # 次级强调按钮底（文字 8.42:1）
    "ACCENT_BG_HOVER": "#CBDEF8",
    "ACCENT_BORDER": "#7FA4E0",
    "ACCENT_TEXT": "#123C86",
    "DANGER": "#C62828",        # 停止 / 危险（白字 5.62:1）
    "DANGER_HOVER": "#A51F1F",
    "DANGER_PRESSED": "#8E1B1B",
    "DANGER_TEXT": "#B42318",   # 白底 6.57:1
    "DANGER_SOFT": "#FDECEC",
    "DANGER_BORDER": "#D08A8A",
    "SUCCESS": "#17612F",       # 控制台绿字（CONSOLE 底 6.76:1）
    "WARNING": "#9A4A00",       # 控制台橙字（CONSOLE 底 5.62:1）
    # 导航四态
    "NAV_TEXT": "#1B2A41",       # 未选中（侧栏底 12.40:1）
    "NAV_HOVER_BG": "#D7E3F4",
    "NAV_HOVER_TEXT": "#12233F",  # 悬停（悬停底 12.10:1）
    "NAV_SELECTED_BG": "#1D5BBF",
    "NAV_SELECTED_TEXT": "#FFFFFF",  # 选中（6.36:1）
    "NAV_DISABLED_TEXT": "#5F6B7C",  # 禁用（侧栏底 4.64:1）
    # 禁用按钮
    "BTN_DISABLED_BG": "#E4E8EF",
    "BTN_DISABLED_BORDER": "#BFC9D8",
    "BTN_DISABLED_TEXT": "#6E7A8C",
    "BTN_PRIMARY_DISABLED_BG": "#DCE4F1",
    "BTN_PRIMARY_DISABLED_BORDER": "#BBC8DD",
    "BTN_PRIMARY_DISABLED_TEXT": "#4F5F79",
    # 表格 / 选中
    "TABLE_HEADER_BG": "#E4EBF5",
    "GRID": "#D5DEEA",
    "SELECTED_BG": "#1D5BBF",
    "SELECTED_TEXT": "#FFFFFF",
    "ROW_HOVER": "#E9F1FC",
    # 控制台日志等级色（CONSOLE 底）
    "LOG_DEBUG": "#475569",      # 6.80:1
    "LOG_INFO": "#172033",       # 14.59:1
    "LOG_SUCCESS": "#17612F",    # 6.76:1
    "LOG_WARNING": "#9A4A00",    # 5.62:1
    "LOG_ERROR": "#B42318",      # 5.90:1
    "LOG_CRITICAL": "#8E1B1B",   # 8.11:1
    # 会话角色色（CONSOLE 底）
    "ROLE_USER": "#17458F",       # 8.25:1
    "ROLE_CS": "#6B3F1D",         # 8.00:1
    "ROLE_BOT": "#17612F",        # 6.76:1
}

# 字体
FONT_FAMILIES = ["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Noto Sans CJK SC"]
FONT_STACK = ', '.join(f'"{f}"' for f in FONT_FAMILIES) + ", sans-serif"
MONO_FONT_FAMILIES = ["Cascadia Mono", "Consolas", "Courier New"]
MONO_FONT_STACK = ', '.join(f'"{f}"' for f in MONO_FONT_FAMILIES) + ", monospace"

# 字号 token（px）
FONT_SIZES = {
    "base": 14,
    "small": 13,
    "title": 22,
    "stat_value": 24,
    "nav": 15,
    "button": 14,
    "group_title": 15,
    "start_button": 18,
    "console": 13,
}

# 尺寸 token
SIZES = {
    "button_min_height": 38,   # 全局按钮最小高度（≥36）
    "primary_button_min_height": 44,  # 主操作（保存/测试/新增等）最小高度 44–58
    "start_button_height": 58,  # 首页启动/停止
    "nav_width": 176,
    "input_min_height": 36,
    "radius": 6,
    "radius_card": 10,
    "button_padding_x": 16,
}

_LIGHT = TOKENS

_QSS = Template(
    r"""
/* ========== 基础 ========== */
QWidget {
    color: $TEXT;
    font-family: $FONT_STACK;
    font-size: 14px;
}
QMainWindow, QDialog {
    background-color: $BG;
}
QStackedWidget {
    background-color: $BG;
}
QStackedWidget > QWidget {
    background-color: $BG;
}

/* ========== 文字角色 ========== */
QLabel[role="pageTitle"] {
    color: $TEXT;
    font-size: 22px;
    font-weight: 600;
    padding-bottom: 2px;
}
QLabel[role="subtitle"] {
    color: $TEXT_SECONDARY;
    font-size: 14px;
}
QLabel[role="hint"] {
    color: $TEXT_MUTED;
    font-size: 13px;
}
QLabel[role="muted"] {
    color: $TEXT_MUTED;
    font-size: 13px;
}
QLabel[role="statTitle"] {
    color: $TEXT_SECONDARY;
    font-size: 13px;
    font-weight: 500;
}
QLabel[role="statValue"] {
    color: $TEXT;
    font-size: 24px;
    font-weight: 600;
}
QLabel[role="codeHint"] {
    background-color: $CODE_BG;
    border: 1px solid $BORDER;
    border-radius: 6px;
    padding: 10px 14px;
    color: #1B2A41;
    font-family: $MONO_FONT_STACK;
    font-size: 13px;
}
QLabel[role="link"] {
    color: $LINK;
    font-size: 14px;
}
QLabel[role="cardTitle"] {
    color: $TEXT;
    font-size: 15px;
    font-weight: 600;
}
QFrame#statCard {
    background-color: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 10px;
}
QFrame#stageCard {
    background-color: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 10px;
}

/* ========== 按钮 ========== */
QPushButton {
    min-height: 36px;
    padding: 0 16px;
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_CONTROL;
    border-radius: 6px;
    font-size: 14px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: $ROW_HOVER;
    border-color: $PRIMARY;
    color: $ACCENT_TEXT;
}
QPushButton:pressed {
    background-color: $ACCENT_BG_HOVER;
}
QPushButton:focus {
    border: 2px solid $BORDER_FOCUS;
}
QPushButton:disabled {
    background-color: $BTN_DISABLED_BG;
    border-color: $BTN_DISABLED_BORDER;
    color: $BTN_DISABLED_TEXT;
}
/* 主操作（保存/测试/新增）与次级强调：实际最小高度 = 42 + 上下边框 2 = 44px */
QPushButton[variant="primary"], QPushButton[variant="accent"] {
    min-height: 42px;
}
QPushButton[variant="primary"] {
    background-color: $PRIMARY;
    border-color: $PRIMARY_BORDER;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[variant="primary"]:hover {
    background-color: $PRIMARY_HOVER;
    border-color: $PRIMARY_PRESSED;
    color: #FFFFFF;
}
QPushButton[variant="primary"]:pressed {
    background-color: $PRIMARY_PRESSED;
}
QPushButton[variant="primary"]:disabled {
    background-color: $BTN_PRIMARY_DISABLED_BG;
    border-color: $BTN_PRIMARY_DISABLED_BORDER;
    color: $BTN_PRIMARY_DISABLED_TEXT;
}
QPushButton[variant="accent"] {
    background-color: $ACCENT_BG;
    border-color: $ACCENT_BORDER;
    color: $ACCENT_TEXT;
    font-weight: 600;
}
QPushButton[variant="accent"]:hover {
    background-color: $ACCENT_BG_HOVER;
    border-color: $PRIMARY;
    color: $ACCENT_TEXT;
}
QPushButton[variant="accent"]:pressed {
    background-color: #B9D1F5;
}
QPushButton[variant="accent"]:disabled {
    background-color: #E8EEF6;
    border-color: #C9D3E2;
    color: $TEXT_DISABLED;
}
QPushButton[variant="dangerOutline"] {
    background-color: $SURFACE;
    border-color: $DANGER_BORDER;
    color: $DANGER_TEXT;
}
QPushButton[variant="dangerOutline"]:hover {
    background-color: $DANGER_SOFT;
    border-color: $DANGER_TEXT;
    color: #9B1C14;
}
QPushButton[variant="danger"] {
    background-color: $DANGER;
    border-color: $DANGER_HOVER;
    color: #FFFFFF;
    font-weight: 600;
}
QPushButton[variant="danger"]:hover {
    background-color: $DANGER_HOVER;
    border-color: $DANGER_HOVER;
    color: #FFFFFF;
}
QPushButton[variant="danger"]:pressed {
    background-color: $DANGER_PRESSED;
}
QPushButton[variant="danger"]:disabled {
    background-color: #D9B6B6;
    border-color: #C9A3A3;
    color: #5E3A3A;
}
/* 首页启动/停止大按钮：保留语义色，跟随主题 */
QPushButton#startButton {
    /* Qt 盒模型：实际最小高度 = min-height + 上下边框 2px = 58px */
    min-height: 56px;
    font-size: 18px;
    font-weight: 600;
    border-radius: 10px;
    padding: 0 20px;
}
QPushButton#startButton[variant="primary"] {
    background-color: $PRIMARY;
    border-color: $PRIMARY_BORDER;
    color: #FFFFFF;
}
QPushButton#startButton[variant="primary"]:hover {
    background-color: $PRIMARY_HOVER;
    border-color: $PRIMARY_PRESSED;
}
QPushButton#startButton[variant="danger"] {
    background-color: $DANGER;
    border-color: $DANGER_HOVER;
    color: #FFFFFF;
}
QPushButton#startButton[variant="danger"]:hover {
    background-color: $DANGER_HOVER;
}
QPushButton#startButton:disabled {
    background-color: $BTN_DISABLED_BG;
    border-color: $BTN_DISABLED_BORDER;
    color: $BTN_DISABLED_TEXT;
}

/* ========== 输入类 ========== */
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_CONTROL;
    border-radius: 6px;
    selection-background-color: $SELECTED_BG;
    selection-color: $SELECTED_TEXT;
    placeholder-text-color: $TEXT_PLACEHOLDER;
    padding: 6px 10px;
    font-size: 14px;
}
QLineEdit, QComboBox {
    min-height: 22px;
}
QComboBox {
    padding-right: 28px;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border: 2px solid $BORDER_FOCUS;
}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled,
QComboBox:disabled {
    background-color: $BTN_DISABLED_BG;
    color: $TEXT_DISABLED;
    border-color: $BTN_DISABLED_BORDER;
}
QLineEdit[readOnly="true"] {
    background-color: $READONLY;
    color: #33445C;
}
QTextEdit#consoleOutput, QPlainTextEdit#consoleOutput {
    background-color: $CONSOLE;
    color: $TEXT;
    border: 1px solid #9FB0C8;
    border-radius: 8px;
    padding: 10px 12px;
    font-family: $MONO_FONT_STACK;
    font-size: 13px;
}
QTextEdit[mono="true"], QPlainTextEdit[mono="true"] {
    font-family: $MONO_FONT_STACK;
    font-size: 13px;
}

/* 下拉框弹出列表：必须显式配色（否则会跟随系统深色/浅色） */
QComboBox QAbstractItemView {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_CONTROL;
    border-radius: 6px;
    outline: 0;
    padding: 4px;
    selection-background-color: $SELECTED_BG;
    selection-color: $SELECTED_TEXT;
}
QComboBox QAbstractItemView::item {
    min-height: 30px;
    padding: 4px 8px;
}
QComboBox QAbstractItemView::item:selected {
    background-color: $SELECTED_BG;
    color: $SELECTED_TEXT;
}

/* ========== 勾选 / 单选 ========== */
QCheckBox, QRadioButton {
    color: $TEXT;
    spacing: 8px;
    padding: 4px 0;
    background: transparent;
}
QCheckBox:disabled, QRadioButton:disabled {
    color: $TEXT_DISABLED;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 18px;
    height: 18px;
    border: 1px solid $BORDER_CONTROL;
    background-color: $SURFACE;
}
QCheckBox::indicator {
    border-radius: 4px;
}
QRadioButton::indicator {
    border-radius: 9px;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {
    border-color: $PRIMARY;
}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {
    background-color: $PRIMARY;
    border-color: $PRIMARY_BORDER;
}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {
    background-color: $BTN_DISABLED_BG;
    border-color: $BTN_DISABLED_BORDER;
}
QCheckBox::indicator:checked:disabled, QRadioButton::indicator:checked:disabled {
    background-color: #9FB4D8;
    border-color: #8FA4C8;
}

/* ========== 分组框 ========== */
QGroupBox {
    background-color: $SURFACE;
    border: 1px solid $BORDER;
    border-radius: 10px;
    margin-top: 14px;
    padding: 16px 14px 12px 14px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    color: $TEXT;
    background-color: $BG;
    font-size: 15px;
    font-weight: 600;
}

/* ========== 滚动区 / 分栏 ========== */
QScrollArea {
    border: none;
    background: transparent;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QSplitter::handle {
    background-color: #C3CEDF;
}
QSplitter::handle:horizontal {
    width: 6px;
    margin: 0 2px;
    border-radius: 3px;
}
QSplitter::handle:vertical {
    height: 6px;
    margin: 2px 0;
    border-radius: 3px;
}
QSplitter::handle:hover {
    background-color: $PRIMARY;
}

/* ========== 表格 ========== */
QTableView, QTableWidget {
    background-color: $SURFACE;
    alternate-background-color: $SURFACE_ALT;
    color: $TEXT;
    gridline-color: $GRID;
    border: 1px solid $BORDER;
    border-radius: 8px;
    selection-background-color: $SELECTED_BG;
    selection-color: $SELECTED_TEXT;
    outline: 0;
}
QTableView::item, QTableWidget::item {
    padding: 6px 8px;
    border: none;
}
QTableView::item:selected, QTableWidget::item:selected {
    background-color: $SELECTED_BG;
    color: $SELECTED_TEXT;
}
QTableView::item:hover:!selected, QTableWidget::item:hover:!selected {
    background-color: $ROW_HOVER;
}
QHeaderView {
    background-color: transparent;
}
QHeaderView::section {
    background-color: $TABLE_HEADER_BG;
    color: $TEXT;
    padding: 8px 10px;
    border: none;
    border-right: 1px solid $BORDER;
    border-bottom: 1px solid $BORDER;
    font-weight: 600;
    font-size: 13px;
}
QTableCornerButton::section {
    background-color: $TABLE_HEADER_BG;
    border: none;
    border-right: 1px solid $BORDER;
    border-bottom: 1px solid $BORDER;
}

/* ========== 列表 / 导航 ========== */
QListWidget#navList {
    background-color: $SIDEBAR;
    border: none;
    border-right: 1px solid #C3CEDF;
    outline: 0;
    padding: 10px 8px;
    font-size: 15px;
}
QListWidget#navList::item {
    color: $NAV_TEXT;
    background-color: transparent;
    padding: 12px 12px;
    margin: 3px 0;
    border-radius: 8px;
    font-size: 15px;
}
QListWidget#navList::item:hover:!selected {
    background-color: $NAV_HOVER_BG;
    color: $NAV_HOVER_TEXT;
}
QListWidget#navList::item:selected {
    background-color: $NAV_SELECTED_BG;
    color: $NAV_SELECTED_TEXT;
    font-weight: 600;
}
QListWidget#navList::item:disabled {
    color: $NAV_DISABLED_TEXT;
    background-color: transparent;
}

/* ========== 状态栏 ========== */
QStatusBar {
    background-color: $PANEL;
    color: $NAV_TEXT;
    border-top: 1px solid #C3CEDF;
    font-size: 13px;
}
QStatusBar::item {
    border: none;
}
QStatusBar QLabel {
    color: $NAV_TEXT;
    font-size: 13px;
    padding: 2px 6px;
    background: transparent;
}

/* ========== 菜单 / 提示 / 弹窗 ========== */
QMenu {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_CONTROL;
    border-radius: 6px;
    padding: 6px;
}
QMenu::item {
    padding: 8px 24px 8px 12px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: $SELECTED_BG;
    color: $SELECTED_TEXT;
}
QMenu::item:disabled {
    color: $TEXT_DISABLED;
}
QMenu::separator {
    height: 1px;
    background: $BORDER;
    margin: 4px 8px;
}
QToolTip {
    background-color: $TEXT;
    color: #FFFFFF;
    border: 1px solid $TEXT;
    padding: 6px 8px;
    font-size: 13px;
}
QMessageBox {
    background-color: $BG;
}
QMessageBox QLabel {
    color: $TEXT;
    font-size: 14px;
    background: transparent;
}
QMessageBox QPushButton {
    min-width: 88px;
}
QMessageBox QPushButton:default {
    background-color: $PRIMARY;
    border-color: $PRIMARY_BORDER;
    color: #FFFFFF;
    font-weight: 600;
}
QMessageBox QPushButton:default:hover {
    background-color: $PRIMARY_HOVER;
}
QDialog QLabel {
    color: $TEXT;
}

/* ========== 选项卡 / 工具按钮（覆盖用） ========== */
QTabWidget::pane {
    border: 1px solid $BORDER;
    border-radius: 8px;
    background-color: $SURFACE;
    top: -1px;
}
QTabBar::tab {
    background-color: $PANEL;
    color: $NAV_TEXT;
    padding: 8px 16px;
    border: 1px solid $BORDER;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background-color: $SURFACE;
    color: $TEXT;
    font-weight: 600;
}
QToolButton {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid $BORDER_CONTROL;
    border-radius: 6px;
    padding: 6px 10px;
}

/* ========== 滚动条 ========== */
QScrollBar:vertical {
    background: #EDF1F7;
    width: 12px;
    margin: 0;
    border-radius: 6px;
}
QScrollBar::handle:vertical {
    background: #A7B5CA;
    min-height: 32px;
    border-radius: 6px;
    margin: 2px;
}
QScrollBar::handle:vertical:hover {
    background: #7E90AB;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
    background: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: #EDF1F7;
    height: 12px;
    margin: 0;
    border-radius: 6px;
}
QScrollBar::handle:horizontal {
    background: #A7B5CA;
    min-width: 32px;
    border-radius: 6px;
    margin: 2px;
}
QScrollBar::handle:horizontal:hover {
    background: #7E90AB;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
    background: none;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
}
QAbstractScrollArea::corner {
    background: transparent;
}
"""
)


def build_stylesheet() -> str:
    """返回全局 QSS（token 已代入）。"""
    mapping = dict(TOKENS)
    mapping["FONT_STACK"] = FONT_STACK
    mapping["MONO_FONT_STACK"] = MONO_FONT_STACK
    return _QSS.substitute(mapping)


def build_palette() -> QPalette:
    """显式浅色高对比 QPalette（所有角色都设定，不继承系统深色）。"""
    t = _LIGHT
    pal = QPalette()
    roles = {
        QPalette.Window: t["BG"],
        QPalette.WindowText: t["TEXT"],
        QPalette.Base: t["SURFACE"],
        QPalette.AlternateBase: t["SURFACE_ALT"],
        QPalette.ToolTipBase: t["TEXT"],
        QPalette.ToolTipText: "#FFFFFF",
        QPalette.Text: t["TEXT"],
        QPalette.Button: t["SURFACE"],
        QPalette.ButtonText: t["TEXT"],
        QPalette.BrightText: "#FFFFFF",
        QPalette.Light: "#FFFFFF",
        QPalette.Midlight: t["PANEL"],
        QPalette.Mid: "#9FB0C8",
        QPalette.Dark: t["TEXT_MUTED"],
        QPalette.Shadow: "#3B4A61",
        QPalette.Highlight: t["PRIMARY"],
        QPalette.HighlightedText: "#FFFFFF",
        QPalette.Link: t["LINK"],
        QPalette.LinkVisited: "#5B3FA3",
        QPalette.PlaceholderText: t["TEXT_PLACEHOLDER"],
    }
    for role, value in roles.items():
        pal.setColor(role, QColor(value))
    # 禁用组：保持可辨
    for role, value in {
        QPalette.WindowText: t["NAV_DISABLED_TEXT"],
        QPalette.Text: t["NAV_DISABLED_TEXT"],
        QPalette.ButtonText: t["NAV_DISABLED_TEXT"],
        QPalette.Base: t["READONLY"],
        QPalette.Button: t["BTN_DISABLED_BG"],
        QPalette.Highlight: "#B8C6DA",
        QPalette.HighlightedText: "#3C4A60",
    }.items():
        pal.setColor(QPalette.Disabled, role, QColor(value))
    # Qt 6.6+：Accent 角色存在则一并设置
    accent_role = getattr(QPalette, "Accent", None)
    if accent_role is not None:
        pal.setColor(accent_role, QColor(t["PRIMARY"]))
        if hasattr(QPalette, "Accent"):
            try:
                pal.setColor(QPalette.Disabled, accent_role, QColor("#9FB4D8"))
            except Exception:
                pass
    return pal


def build_font() -> QFont:
    font = QFont()
    font.setFamilies(list(FONT_FAMILIES))
    font.setPixelSize(FONT_SIZES["base"])
    font.setStyleStrategy(QFont.PreferAntialias)
    return font


def apply_theme(app: QApplication | None = None) -> str:
    """把 Fusion + 浅色 palette + 全局 QSS 应用到 QApplication。

    可重复调用；每次都会覆盖当前 palette/stylesheet，确保结果与调用前
    QApplication 上是否挂着系统深色 palette 无关。返回实际样式名。
    """
    app = app or QApplication.instance()
    if app is None:
        raise RuntimeError("QApplication 尚未创建，无法应用主题")
    # 1) 请求 Qt 使用浅色标题栏/配色（Qt 6.8+；低版本忽略）
    hints = app.styleHints()
    setter = getattr(hints, "setColorScheme", None)
    if setter is not None:
        try:
            setter(Qt.ColorScheme.Light)
        except Exception:
            pass
    global APPLIED_BASE_STYLE
    # 2) 固定 Fusion 风格（不随系统主题变化）；先记录基础样式名，
    #    随后 setStyleSheet 会让 Qt 用 QStyleSheetStyle 包装它。
    app.setStyle("Fusion")
    APPLIED_BASE_STYLE = app.style().objectName() or "fusion"
    # 3) 显式 palette（覆盖系统深色）
    app.setPalette(build_palette())
    # 4) 应用字体
    app.setFont(build_font())
    # 5) 全局 QSS
    app.setStyleSheet(build_stylesheet())
    app.setProperty(LIGHT_THEME_PROPERTY, "true")
    app.setProperty("pddbotBaseStyle", APPLIED_BASE_STYLE)
    return APPLIED_BASE_STYLE


def applied_style_name(app: QApplication | None = None) -> str:
    """返回主题固定的基础样式名（Fusion）。

    注意：apply_theme 设置了应用级 QSS 之后，Qt 的 ``app.style()`` 会返回
    一个 QStyleSheetStyle 包装器（其 objectName 为空）；基础样式仍是
    ``setStyle("Fusion")`` 设定的 Fusion。本函数返回记录下来的基础样式名。
    """
    app = app or QApplication.instance()
    if app is None:
        return APPLIED_BASE_STYLE
    base = app.property("pddbotBaseStyle")
    if base:
        return str(base)
    return app.style().objectName() or APPLIED_BASE_STYLE


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG 2.1 相对亮度对比度。"""

    def _lum(hex_color: str) -> float:
        h = hex_color.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

        def _lin(c: float) -> float:
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

        return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)

    la, lb = _lum(fg), _lum(bg)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def set_variant(widget: QWidget, variant: str) -> None:
    """设置按钮层级属性 ``variant`` 并重新 polish（QSS 立即切换）。"""
    widget.setProperty("variant", variant)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def enforce_button_heights(root: QWidget, min_height: int | None = None) -> None:
    """统一按钮最小高度。

    * 次要按钮（刷新/重新载入/打开目录…）：≥ 38px（全局 ≥36）
    * 主操作（``variant`` 为 primary / accent，含保存、测试、新增）：≥ 44px（44–58）
    * 首页启动/停止按钮 ``startButton``：58px
    """
    mh = SIZES["button_min_height"] if min_height is None else min_height
    for btn in root.findChildren(QPushButton):
        if btn.objectName() == "startButton":
            target = SIZES["start_button_height"]
        elif btn.property("variant") in ("primary", "accent"):
            target = SIZES["primary_button_min_height"]
        else:
            target = mh
        if btn.minimumHeight() < target:
            btn.setMinimumHeight(target)


def page_title(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("role", "pageTitle")
    return lbl


def subtitle_label(text: str, *, wrap: bool = True) -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("role", "subtitle")
    if wrap:
        lbl.setWordWrap(True)
    return lbl


def hint_label(text: str, *, wrap: bool = True) -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("role", "hint")
    if wrap:
        lbl.setWordWrap(True)
    return lbl


def muted_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("role", "muted")
    return lbl


def make_console_edit(cls, *, parent: QWidget | None = None):
    """创建只读控制台类输出控件（objectName=consoleOutput）。"""
    w = cls(parent) if parent is not None else cls()
    w.setObjectName("consoleOutput")
    w.setReadOnly(True)
    return w
