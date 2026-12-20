"""知识库工作台（通用电商 · 多品类）

功能分区（全部复用 knowledge.service / knowledge.policy 后端，本文件不改后端逻辑）：
1. 顶部统计卡：导入/归档、消息/配对、商品知识待审、语料待审、已通过、缺口/冲突、规则待审。
2. 工作台只读适配：PddWorkbench 安装/运行、WBChat 加密库（只读识别文件头，不解密不直接读取）、
   可用提取路径、API 线索摘要；并异步附带 runtime.targets 的双端探测（client_cdp 不可用时
   如实显示，client_import 仅导入不发送）。本页不附着、不控制客户端。
3. 聊天导入与不可变归档：从 pddbot 会话库提取（先落不可变 JSONL 快照）、导入文件
   JSON/JSONL/TXT/CSV、粘贴文本导入；展示导入条数、归档路径/sha 前缀、配对数、丢弃数、去重数。
4. 自动生成草稿（后台 QThread）：示例品类包（花椒/面包/电器，进入待审核）+ 商品知识/语料/
   边界规则草稿/缺口冲突；离线 fallback 成功；LLM 可选。
5. 审核工作台（子标签）：商品知识 / 语料 / 边界规则（策略）/ 缺口冲突。
   编辑弹窗由 catalog.py / qa.py 提供（延迟导入避免循环）。
6. 边界策略与 LLM 动态判定摘要 + 判定测试（离线 fallback / 允许 LLM 可选）。

线程安全：后台任务只通过 _CallWorker 执行；关闭窗口由 MainWindow.closeEvent 调 shutdown() 等待退出。
"""
from __future__ import annotations

import html
import time
from pathlib import Path
from typing import Any, Callable

from loguru import logger
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import settings as settings_mod
from core import store as store_mod
from gui.theme import (
    enforce_button_heights,
    hint_label,
    page_title,
    set_variant,
    subtitle_label,
)
from knowledge import policy as policy_mod
from knowledge import service as ks

# ---------------------------------------------------------------------------
# 文案映射（仅展示层；规则/状态以后端为准）
# ---------------------------------------------------------------------------
STATUS_CN = {"pending": "待审核", "approved": "已通过", "rejected": "已拒绝"}
ACTION_CN = {"allow": "允许", "review": "复核", "escalate": "转人工", "block": "阻断"}
ACTION_DESC = {
    "allow": "允许：正常咨询可直接按已审核语料答复",
    "review": "复核：需人工复核/转人工，不自动发送",
    "escalate": "转人工：强制转接人工（改价/退款/改单/赔付/被问是否 AI 等）",
    "block": "阻断：拦截自动发送（提示词注入/违法/站外交易/索要他人隐私等）",
}
SCOPE_CN = {
    "baseline": "通用底线",
    "shop": "全店",
    "category": "类别",
    "product": "商品",
    "global": "全店通用",
}
ATTR_STATUS_CN = {
    "verified": "已核实",
    "inferred": "推断·待核实",
    "unknown": "待补全",
    "conflict": "冲突",
    "confirmed": "已确认",
    "approved": "已确认",
}
RISK_CN = {"none": "无", "low": "低", "medium": "中", "high": "高", "critical": "严重"}
EXTRACTION_PATH_CN = {
    "pddbot_chat_message": "从 pddbot 会话库（chat_message）提取：先落不可变 JSONL 快照，再派生",
    "workbench_export_file": "导入工作台/人工导出的聊天文件：JSON / JSONL / TXT / CSV",
    "clipboard_text": "粘贴文本导入（剪贴板 / 多行文本）",
    "chat_list_capture_json": "导入 chat/list 抓包 JSON（按文件导入同一解析路径）",
}
WBCHAT_STATE_CN = {
    "encrypted": "已发现，加密（SQLCipher）：只读识别文件头，不尝试解密、不直接读取",
    "sqlite_plain": "已发现，SQLite 明文（仍仅只读探测，不以此作为主提取路径）",
    "mixed": "混合（部分加密）",
    "missing": "未发现本地库",
}


# ---------------------------------------------------------------------------
# 通用小工具（catalog.py / qa.py 复用）
# ---------------------------------------------------------------------------
def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def clip(text: Any, limit: int = 44) -> str:
    s = " ".join(("" if text is None else str(text)).split())
    if limit <= 0:
        return s
    return s if len(s) <= limit else s[: max(1, limit - 1)] + "…"


def status_cn(status: Any) -> str:
    s = str(status or "pending")
    return STATUS_CN.get(s, s)


def action_cn(action: Any) -> str:
    a = str(action or "")
    return ACTION_CN.get(a, a or "—")


def scope_cn(scope: Any) -> str:
    s = str(scope or "")
    return SCOPE_CN.get(s, s or "—")


def attr_status_cn(status: Any) -> str:
    s = str(status or "unknown")
    return ATTR_STATUS_CN.get(s, s)


def fmt_ts(ts: Any) -> str:
    if not ts:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except (ValueError, OSError, TypeError):
        return "—"


def list_text(values: Any, sep: str = "、") -> str:
    if isinstance(values, str):
        return values
    try:
        return sep.join(str(v) for v in (values or []) if str(v))
    except TypeError:
        return str(values)


def yaml_none(value: Any) -> str:
    s = str(value or "").strip()
    return s or "—"


def llm_configured() -> bool:
    """是否已配置 LLM API Key（不读取/不显示密钥本身）。"""
    try:
        return bool(str(settings_mod.get("llm.api_key", "") or "").strip())
    except Exception:
        return False


def make_table(headers: list[str], *, stretch_cols: tuple[int, ...] = ()) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setSelectionMode(QTableWidget.SingleSelection)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.setMinimumHeight(150)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    for col in range(len(headers)):
        header.setSectionResizeMode(
            col, QHeaderView.Stretch if col in stretch_cols else QHeaderView.ResizeToContents
        )
    return table


def put_row(
    table: QTableWidget,
    values: list[Any],
    data: Any,
    *,
    tooltips: list[Any] | None = None,
) -> int:
    row = table.rowCount()
    table.insertRow(row)
    for col, value in enumerate(values):
        item = QTableWidgetItem("" if value is None else str(value))
        if tooltips and col < len(tooltips) and tooltips[col]:
            item.setToolTip(str(tooltips[col]))
        table.setItem(row, col, item)
    table.item(row, 0).setData(Qt.UserRole, data)
    return row


def selected_data(table: QTableWidget) -> Any:
    sel = table.selectionModel().selectedRows()
    if not sel:
        return None
    item = table.item(sel[0].row(), 0)
    return item.data(Qt.UserRole) if item is not None else None


def select_by_id(table: QTableWidget, item_id: Any, *, id_key: str = "id") -> None:
    if item_id is None:
        return
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        data = item.data(Qt.UserRole) if item is not None else None
        if isinstance(data, dict) and str(data.get(id_key)) == str(item_id):
            table.selectRow(row)
            return


def make_text_browser(
    *, console: bool = False, min_height: int = 80, max_height: int | None = None
) -> QTextBrowser:
    view = QTextBrowser()
    view.setReadOnly(True)
    view.setOpenExternalLinks(False)
    view.setOpenLinks(False)
    if console:
        view.setObjectName("consoleOutput")
    if min_height:
        view.setMinimumHeight(min_height)
    if max_height:
        view.setMaximumHeight(max_height)
    return view


def make_card(title: str | None = None, *, object_name: str = "statCard"):
    frame = QFrame()
    frame.setObjectName(object_name)
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(6)
    if title:
        lbl = QLabel(title)
        lbl.setProperty("role", "cardTitle")
        lay.addWidget(lbl)
    return frame, lay


def make_stat_card(title: str) -> tuple[QFrame, QLabel]:
    frame, lay = make_card(object_name="statCard")
    title_lbl = QLabel(title)
    title_lbl.setProperty("role", "statTitle")
    value_lbl = QLabel("—")
    value_lbl.setProperty("role", "statValue")
    lay.addWidget(title_lbl)
    lay.addWidget(value_lbl)
    frame.setMinimumWidth(104)
    return frame, value_lbl


def html_table(rows: list[list[str]], *, header: list[str] | None = None, wrap: bool = True) -> str:
    """生成 QTextBrowser 可读的 HTML 表格。单元格内容按 HTML 原样插入（调用方自行 esc）。"""
    parts = ['<table border="1" cellspacing="0" cellpadding="4" width="100%">']
    if header:
        parts.append("<tr>" + "".join(f"<th align='left'>{esc(h)}</th>" for h in header) + "</tr>")
    td_attr = " style=\"white-space:pre-wrap\"" if wrap else ""
    for cells in rows:
        parts.append(
            "<tr>"
            + "".join(f"<td valign='top'{td_attr}>{c}</td>" for c in cells)
            + "</tr>"
        )
    parts.append("</table>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# 后台线程
# ---------------------------------------------------------------------------
class _CallWorker(QThread):
    """在后台线程执行无参 callable，结果/异常通过信号回到 GUI 线程。"""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:  # noqa: D401 - Qt entry
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001 - 可读错误回传 GUI
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        self.succeeded.emit(result)


# ---------------------------------------------------------------------------
# 边界规则编辑弹窗
# ---------------------------------------------------------------------------
class PolicyRuleEditDialog(QDialog):
    """编辑 policy_rule；保存后回到待审核（status=pending），不会直接生效。"""

    def __init__(self, parent: QWidget | None = None, rule: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self._rule = dict(rule or {})
        self.setWindowTitle("编辑边界规则（保存后回到待审核）")
        self.resize(660, 640)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.le_title = QLineEdit(str(self._rule.get("title") or ""))

        self.cb_action = QComboBox()
        for key in ("allow", "review", "escalate", "block"):
            self.cb_action.addItem(f"{ACTION_CN[key]}（{key}）", key)
        idx = self.cb_action.findData(str(self._rule.get("action") or "escalate"))
        self.cb_action.setCurrentIndex(max(0, idx))

        self.cb_risk = QComboBox()
        for key in ("none", "low", "medium", "high", "critical"):
            self.cb_risk.addItem(f"{RISK_CN[key]}（{key}）", key)
        idx = self.cb_risk.findData(str(self._rule.get("risk") or "medium"))
        self.cb_risk.setCurrentIndex(max(0, idx))

        self.cb_scope = QComboBox()
        for key in ("baseline", "shop", "category", "product"):
            self.cb_scope.addItem(f"{scope_cn(key)}（{key}）", key)
        idx = self.cb_scope.findData(str(self._rule.get("scope") or "shop"))
        self.cb_scope.setCurrentIndex(max(0, idx))

        self.le_category = QLineEdit(str(self._rule.get("category_key") or ""))
        self.le_category.setPlaceholderText("scope=category/product 时填写，如 花椒 / 面包 / 电器")
        self.le_product = QLineEdit(str(self._rule.get("product_key") or ""))
        self.le_product.setPlaceholderText("scope=product 时填写 product_key")
        self.le_fulfillment = QLineEdit(str(self._rule.get("fulfillment") or ""))
        self.le_fulfillment.setPlaceholderText("留空=任何履约；legacy_digital_card=仅旧数字卡券履约")

        self.te_patterns = QTextEdit()
        self.te_patterns.setPlaceholderText("每行一个触发模式（keyword 为子串；regex 为正则表达式）")
        self.te_patterns.setPlainText(
            "\n".join(str(p) for p in (self._rule.get("patterns") or []))
        )
        self.te_patterns.setFixedHeight(110)

        self.le_reason = QLineEdit(str(self._rule.get("reason") or ""))

        self.te_reply = QTextEdit()
        self.te_reply.setPlaceholderText("建议回复/转人工话术（可选）")
        self.te_reply.setPlainText(str(self._rule.get("reply") or ""))
        self.te_reply.setFixedHeight(70)

        self.sp_priority = QSpinBox()
        self.sp_priority.setRange(0, 1000)
        self.sp_priority.setMinimumHeight(36)
        try:
            self.sp_priority.setValue(int(self._rule.get("priority") or 0))
        except (TypeError, ValueError):
            self.sp_priority.setValue(0)

        self.cb_enabled = QCheckBox("启用（仍须审核通过 status=approved 才生效）")
        self.cb_enabled.setChecked(bool(self._rule.get("enabled", True)))

        form.addRow("规则标题", self.le_title)
        form.addRow("动作", self.cb_action)
        form.addRow("风险级别", self.cb_risk)
        form.addRow("作用范围", self.cb_scope)
        form.addRow("类别 category_key", self.le_category)
        form.addRow("商品 product_key", self.le_product)
        form.addRow("履约 fulfillment", self.le_fulfillment)
        form.addRow("触发模式（每行一条）", self.te_patterns)
        form.addRow("原因/说明", self.le_reason)
        form.addRow("建议回复", self.te_reply)
        form.addRow("优先级", self.sp_priority)
        form.addRow("", self.cb_enabled)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        ok_btn = btns.button(QDialogButtonBox.Ok)
        if ok_btn is not None:
            set_variant(ok_btn, "primary")
            ok_btn.setText("保存（回到待审核）")
        cancel_btn = btns.button(QDialogButtonBox.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(btns)
        enforce_button_heights(self)

    def _on_ok(self) -> None:
        title = self.le_title.text().strip()
        if not title:
            QMessageBox.warning(self, "校验", "规则标题不能为空")
            return
        patterns = [ln.strip() for ln in self.te_patterns.toPlainText().splitlines() if ln.strip()]
        if not patterns:
            QMessageBox.warning(self, "校验", "至少填写一条触发模式")
            return
        scope = str(self.cb_scope.currentData() or "shop")
        category_key = self.le_category.text().strip()
        if scope in ("category", "product") and not category_key:
            QMessageBox.warning(self, "校验", "scope 为 category/product 时需填写类别 category_key")
            return
        rule_id = self._rule.get("id")
        if rule_id is None:
            QMessageBox.warning(self, "校验", "缺少规则 id，无法保存")
            return
        fields = {
            "title": title,
            "action": str(self.cb_action.currentData() or "escalate"),
            "risk": str(self.cb_risk.currentData() or "medium"),
            "scope": scope,
            "category_key": category_key,
            "product_key": self.le_product.text().strip(),
            "fulfillment": self.le_fulfillment.text().strip(),
            "patterns": patterns,
            "reason": self.le_reason.text().strip(),
            "reply": self.te_reply.toPlainText().strip(),
            "priority": int(self.sp_priority.value()),
            "enabled": bool(self.cb_enabled.isChecked()),
            "status": "pending",
            "version": int(self._rule.get("version") or 1) + 1,
        }
        res = ks.edit_policy_rule(store_mod.get(), int(rule_id), fields)
        if not res.get("ok"):
            QMessageBox.warning(self, "保存失败", str(res.get("error") or "未知错误"))
            return
        logger.info("[GUI] 编辑边界规则 id={} → pending", rule_id)
        self.accept()


# ---------------------------------------------------------------------------
# 知识库工作台页面
# ---------------------------------------------------------------------------
class KnowledgePage(QWidget):
    def __init__(
        self,
        main_window: QWidget | None = None,
        parent: QWidget | None = None,
        *,
        archive_root: str | Path | None = None,
    ) -> None:
        super().__init__(parent or main_window)
        self.main_window = main_window
        self._archive_root_override = archive_root
        self._workers: list[_CallWorker] = []
        self._wb_data: dict[str, Any] | None = None
        self._targets_data: dict[str, Any] | None = None
        self._wb_loaded = False
        self._wb_worker_running = False
        self._chat_export_running = False
        self._last_chat_export: dict[str, Any] | None = None
        self._gen_running = False
        self._adj_running = False
        self._build_ui()
        self.refresh_stats()
        self.refresh_lists()
        self._render_policy_summary()

    # ---------- 路径/线程辅助 ----------
    def _archive_root(self):
        return self._archive_root_override

    def _store(self):
        return store_mod.get()

    def _run_worker(
        self,
        fn: Callable[[], Any],
        on_ok: Callable[[Any], None],
        on_err: Callable[[str], None],
    ) -> _CallWorker:
        worker = _CallWorker(fn, self)
        self._workers.append(worker)

        def _cleanup(w=worker) -> None:
            if w in self._workers:
                self._workers.remove(w)

        def _ok(result: Any, w=worker) -> None:
            _cleanup(w)
            on_ok(result)

        def _err(message: str, w=worker) -> None:
            _cleanup(w)
            on_err(message)

        worker.succeeded.connect(_ok)
        worker.failed.connect(_err)
        worker.finished.connect(_cleanup)
        worker.start()
        return worker

    def wait_for_workers(self, timeout_ms: int = 30000) -> bool:
        """处理事件循环直到所有后台任务结束（测试/关闭窗口用）。返回是否全部结束。"""
        deadline = time.time() + max(0.1, timeout_ms / 1000.0)
        app = QApplication.instance()
        while self._workers and time.time() < deadline:
            if app is not None:
                app.processEvents()
            time.sleep(0.02)
        if app is not None:
            app.processEvents()
        return not self._workers

    def shutdown(self) -> None:
        """等待后台线程退出（MainWindow.closeEvent 调用），避免线程被销毁时仍在运行。"""
        for worker in list(self._workers):
            try:
                if worker.isRunning():
                    worker.wait(5000)
            except Exception:
                pass
        if QApplication.instance() is not None:
            QApplication.instance().processEvents()

    # ---------- UI 构建 ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(10)

        root.addWidget(page_title("知识库工作台"))
        root.addWidget(
            subtitle_label(
                "通用电商知识管线（示例品类：花椒 / 面包 / 电器）：聊天不可变归档 → 离线/LLM 生成草稿 → "
                "人工审核 → 分类检索与动态边界判定。草稿与未审核规则不会进入客服。"
            )
        )

        # 顶部统计卡
        stats_row = QHBoxLayout()
        stats_row.setSpacing(8)
        self.stat_labels: dict[str, QLabel] = {}
        stat_defs = [
            ("import", "导入 / 原始归档"),
            ("msg", "消息 / 配对"),
            ("prod_pending", "商品待审"),
            ("corpus_pending", "语料待审"),
            ("approved", "已通过(商品+语料)"),
            ("gaps", "缺口 / 冲突(待处理)"),
            ("rules_pending", "规则待审"),
        ]
        for key, title in stat_defs:
            frame, value = make_stat_card(title)
            self.stat_labels[key] = value
            stats_row.addWidget(frame, 1)
        root.addLayout(stats_row)

        scroll = QScrollArea()
        self.scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(0, 0, 6, 0)
        v.setSpacing(12)

        v.addWidget(self._build_workbench_group())
        v.addWidget(self._build_import_group())
        v.addWidget(self._build_generate_group())
        v.addWidget(self._build_review_group())
        v.addWidget(self._build_policy_group())
        v.addStretch(1)

        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

    def _build_workbench_group(self) -> QGroupBox:
        grp = QGroupBox("工作台适配状态（只读探测 · 明文备份可导出，不附着/不控制客户端）")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)

        self.wb_view = make_text_browser(min_height=120)
        lay.addWidget(self.wb_view)

        row = QHBoxLayout()
        self.btn_wb_refresh = QPushButton("刷新状态")
        set_variant(self.btn_wb_refresh, "accent")
        self.btn_wb_refresh.clicked.connect(self.refresh_workbench_async)
        row.addWidget(self.btn_wb_refresh)
        self.lbl_wb_state = hint_label(
            "打开本标签页或点击「刷新状态」时后台探测（PddWorkbench 安装/运行、WBChat 加密库只读识别、"
            "API 静态线索、双端 target 能力）。「导出聊天记录」自动收集可读来源并给出报告；"
            "不读取/不解密 WBChat 加密库，不写工作台目录。"
        )
        self.lbl_wb_state.setWordWrap(True)
        row.addWidget(self.lbl_wb_state, 1)
        lay.addLayout(row)

        self.wb_view.setHtml(
            "<p>尚未探测。点击「刷新状态」或稍候自动探测；也可在「应用」页查看双端 target 的 CDP 配置。</p>"
        )
        return grp

    def _build_import_group(self) -> QGroupBox:
        grp = QGroupBox("聊天导入与不可变归档（原始副本 append-only，不修改源文件）")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)

        row1 = QHBoxLayout()
        self.btn_export_chat = QPushButton("导出聊天记录")
        set_variant(self.btn_export_chat, "accent")
        self.btn_export_chat.setToolTip(
            "固定导出入口：自动探测 pddbot 会话库与 PddWorkbench 明文备份并导出 JSONL 包；"
            "0 条也会生成空导出包和 report.json，并在这里显示反馈"
        )
        self.btn_export_chat.clicked.connect(self.on_export_chat)
        row1.addWidget(self.btn_export_chat)

        self.btn_import_chat = QPushButton("从会话库提取并归档")
        set_variant(self.btn_import_chat, "accent")
        self.btn_import_chat.setToolTip(
            "从 pddbot 已落库的 chat_message 导出：先写不可变 JSONL 快照到 raw_chats，再从归档副本派生"
        )
        self.btn_import_chat.clicked.connect(self.on_import_chat_messages)
        row1.addWidget(self.btn_import_chat)

        self.btn_import_file = QPushButton("导入文件 (JSON/JSONL/TXT/CSV)")
        set_variant(self.btn_import_file, "accent")
        self.btn_import_file.clicked.connect(self.on_import_file)
        row1.addWidget(self.btn_import_file)

        row1.addWidget(
            hint_label(
                "原始字节先归档到 raw_chats/<source>/<时间戳>_<sha12>_<文件名>（重复内容不重复复制）；"
                "解析只读归档副本；不修改源文件。"
            ),
            1,
        )
        lay.addLayout(row1)

        self.txt_paste = QPlainTextEdit()
        self.txt_paste.setPlaceholderText(
            "在此粘贴聊天文本：支持「买家:」「客服:」或 [买家]/[客服] 前缀逐行对话，也支持 JSON / JSONL / CSV 文本。"
        )
        self.txt_paste.setFixedHeight(72)
        lay.addWidget(self.txt_paste)

        row2 = QHBoxLayout()
        self.btn_import_paste = QPushButton("导入上方粘贴文本")
        set_variant(self.btn_import_paste, "primary")
        self.btn_import_paste.clicked.connect(self.on_import_paste)
        row2.addWidget(self.btn_import_paste)
        row2.addStretch(1)
        lay.addLayout(row2)

        self.import_out = make_text_browser(console=True, min_height=86, max_height=150)
        lay.addWidget(self.import_out)
        return grp

    def _build_generate_group(self) -> QGroupBox:
        grp = QGroupBox("自动生成草稿（后台线程 · 离线 fallback 可用）")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)

        opts = QHBoxLayout()
        self.cb_seed = QCheckBox("先载入示例品类包（花椒 / 面包 / 电器，仅写入待审核）")
        self.cb_seed.setChecked(True)
        opts.addWidget(self.cb_seed)
        self.cb_llm = QCheckBox("允许 LLM 辅助（无 Key 或失败时自动离线 fallback，不视为失败）")
        opts.addWidget(self.cb_llm)
        opts.addStretch(1)
        self.btn_generate = QPushButton("开始生成草稿")
        set_variant(self.btn_generate, "primary")
        self.btn_generate.clicked.connect(self.on_generate)
        opts.addWidget(self.btn_generate)
        lay.addLayout(opts)

        self.lbl_gen_status = hint_label("空闲。生成结果全部为待审核（pending），通过且启用后才进入运行时。")
        lay.addWidget(self.lbl_gen_status)

        self.gen_out = make_text_browser(console=True, min_height=96, max_height=170)
        lay.addWidget(self.gen_out)
        return grp

    def _build_review_group(self) -> QGroupBox:
        grp = QGroupBox("审核与草稿（商品知识 / 语料 / 边界规则 / 缺口冲突）")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)

        self.lbl_review_status = hint_label("")
        lay.addWidget(self.lbl_review_status)
        self.review_tabs = QTabWidget()
        self.review_tabs.addTab(self._build_product_review_tab(), "商品知识")
        self.review_tabs.addTab(self._build_corpus_review_tab(), "语料草稿")
        self.review_tabs.addTab(self._build_intent_review_tab(), "意图库")
        self.review_tabs.addTab(self._build_rule_review_tab(), "边界规则")
        self.review_tabs.addTab(self._build_gap_review_tab(), "缺口 / 冲突")
        lay.addWidget(self.review_tabs)
        return grp

    def _notify(self, text: str) -> None:
        """审核/操作反馈统一写状态标签 + 日志（非模态，不阻塞界面/自动化）。"""
        self.lbl_review_status.setText(text)
        logger.info("[GUI][knowledge] {}", text)

    def _review_toolbar(self, buttons: list[QPushButton]) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        for btn in buttons:
            row.addWidget(btn)
        row.addStretch(1)
        return row

    def _review_tab(self) -> tuple[QWidget, QVBoxLayout]:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)
        return tab, lay

    def _build_product_review_tab(self) -> QWidget:
        tab, lay = self._review_tab()
        self.btn_pr_approve = QPushButton("通过")
        self.btn_pr_reject = QPushButton("拒绝")
        self.btn_pr_edit = QPushButton("编辑")
        self.btn_pr_reset = QPushButton("回到待审核")
        self.btn_pr_refresh = QPushButton("刷新")
        set_variant(self.btn_pr_edit, "accent")
        self.btn_pr_approve.clicked.connect(lambda: self._review_product("approve"))
        self.btn_pr_reject.clicked.connect(lambda: self._review_product("reject"))
        self.btn_pr_edit.clicked.connect(self._edit_product)
        self.btn_pr_reset.clicked.connect(lambda: self._review_product("reset"))
        self.btn_pr_refresh.clicked.connect(self.refresh_lists)
        row = self._review_toolbar(
            [self.btn_pr_approve, self.btn_pr_reject, self.btn_pr_edit, self.btn_pr_reset, self.btn_pr_refresh]
        )
        self.lbl_prod_counts = hint_label("")
        row.addWidget(self.lbl_prod_counts)
        lay.addLayout(row)
        self.tbl_prod = make_table(
            ["ID", "类别", "商品", "标题", "置信度", "版本", "来源", "状态"], stretch_cols=(3, 6)
        )
        self.tbl_prod.setMinimumHeight(170)
        lay.addWidget(self.tbl_prod)
        return tab

    def _build_corpus_review_tab(self) -> QWidget:
        tab, lay = self._review_tab()
        self.btn_cr_approve = QPushButton("通过")
        self.btn_cr_reject = QPushButton("拒绝")
        self.btn_cr_edit = QPushButton("编辑")
        self.btn_cr_reset = QPushButton("回到待审核")
        self.btn_cr_refresh = QPushButton("刷新")
        set_variant(self.btn_cr_edit, "accent")
        self.btn_cr_approve.clicked.connect(lambda: self._review_corpus("approve"))
        self.btn_cr_reject.clicked.connect(lambda: self._review_corpus("reject"))
        self.btn_cr_edit.clicked.connect(self._edit_corpus)
        self.btn_cr_reset.clicked.connect(lambda: self._review_corpus("reset"))
        self.btn_cr_refresh.clicked.connect(self.refresh_lists)
        row = self._review_toolbar(
            [self.btn_cr_approve, self.btn_cr_reject, self.btn_cr_edit, self.btn_cr_reset, self.btn_cr_refresh]
        )
        self.lbl_corpus_rev_counts = hint_label("")
        row.addWidget(self.lbl_corpus_rev_counts)
        lay.addLayout(row)
        self.tbl_corpus_rev = make_table(
            ["ID", "类别", "意图", "问法（首条）", "答复摘要", "置信度", "来源", "状态"],
            stretch_cols=(3, 4, 6),
        )
        self.tbl_corpus_rev.setMinimumHeight(170)
        lay.addWidget(self.tbl_corpus_rev)
        return tab

    def _build_rule_review_tab(self) -> QWidget:
        tab, lay = self._review_tab()
        top = QHBoxLayout()
        top.addWidget(QLabel("状态"))
        self.cb_rule_status = QComboBox()
        self.cb_rule_status.addItem("全部", "__all__")
        self.cb_rule_status.addItem("待审核", "pending")
        self.cb_rule_status.addItem("已通过", "approved")
        self.cb_rule_status.addItem("已拒绝", "rejected")
        self.cb_rule_status.setCurrentIndex(1)  # 默认看待审核草稿
        self.cb_rule_status.currentIndexChanged.connect(self._refresh_rules)
        top.addWidget(self.cb_rule_status)
        top.addStretch(1)
        self.lbl_rules_counts = hint_label("")
        top.addWidget(self.lbl_rules_counts)
        lay.addLayout(top)

        self.btn_ru_approve = QPushButton("通过")
        self.btn_ru_reject = QPushButton("拒绝")
        self.btn_ru_edit = QPushButton("编辑")
        self.btn_ru_toggle = QPushButton("启用 / 停用")
        self.btn_ru_import = QPushButton("导入规则包")
        self.btn_ru_export = QPushButton("导出规则包")
        self.btn_ru_refresh = QPushButton("刷新")
        set_variant(self.btn_ru_edit, "accent")
        set_variant(self.btn_ru_import, "accent")
        set_variant(self.btn_ru_export, "accent")
        self.btn_ru_approve.clicked.connect(lambda: self._review_rule("approve"))
        self.btn_ru_reject.clicked.connect(lambda: self._review_rule("reject"))
        self.btn_ru_edit.clicked.connect(self._edit_rule)
        self.btn_ru_toggle.clicked.connect(self._toggle_rule)
        self.btn_ru_import.clicked.connect(self.on_import_policy_pack)
        self.btn_ru_export.clicked.connect(self.on_export_policy_pack)
        self.btn_ru_refresh.clicked.connect(self._refresh_rules)
        lay.addLayout(
            self._review_toolbar(
                [
                    self.btn_ru_approve,
                    self.btn_ru_reject,
                    self.btn_ru_edit,
                    self.btn_ru_toggle,
                    self.btn_ru_import,
                    self.btn_ru_export,
                    self.btn_ru_refresh,
                ]
            )
        )
        self.lbl_rules_status = hint_label("")
        lay.addWidget(self.lbl_rules_status)
        self.tbl_rules = make_table(
            ["ID", "规则", "动作", "范围 / 类别", "触发", "风险", "启用", "状态", "来源"],
            stretch_cols=(1, 3, 4, 8),
        )
        self.tbl_rules.setMinimumHeight(190)
        lay.addWidget(self.tbl_rules)
        return tab

    def _build_intent_review_tab(self) -> QWidget:
        tab, lay = self._review_tab()
        self.btn_in_approve = QPushButton("通过")
        self.btn_in_reject = QPushButton("拒绝")
        self.btn_in_reset = QPushButton("回到待审核")
        self.btn_in_refresh = QPushButton("刷新")
        self.btn_in_approve.clicked.connect(lambda: self._review_intent("approve"))
        self.btn_in_reject.clicked.connect(lambda: self._review_intent("reject"))
        self.btn_in_reset.clicked.connect(lambda: self._review_intent("reset"))
        self.btn_in_refresh.clicked.connect(self.refresh_lists)
        row = self._review_toolbar(
            [self.btn_in_approve, self.btn_in_reject, self.btn_in_reset, self.btn_in_refresh]
        )
        self.lbl_intent_counts = hint_label("")
        row.addWidget(self.lbl_intent_counts)
        lay.addLayout(row)
        self.lbl_intent_hint = hint_label(
            "意图库用于检索测试与运行时「意图识别」：只有审核通过（approved）的意图参与 classify_intent；"
            "生成器/导入包新增的意图默认待审核。语料条目本身仍按关键词/问法相似度检索，不依赖意图是否审核。"
        )
        lay.addWidget(self.lbl_intent_hint)
        self.tbl_intents = make_table(
            ["ID", "意图", "名称", "类别", "关键词 / 负向词", "目标属性", "示例数", "状态"],
            stretch_cols=(2, 4),
        )
        self.tbl_intents.setMinimumHeight(170)
        lay.addWidget(self.tbl_intents)
        return tab

    def _build_gap_review_tab(self) -> QWidget:
        tab, lay = self._review_tab()
        self.btn_gp_resolve = QPushButton("标记已处理")
        self.btn_gp_dismiss = QPushButton("忽略")
        self.btn_gp_reopen = QPushButton("重新打开")
        self.btn_gp_refresh = QPushButton("刷新")
        self.btn_gp_resolve.clicked.connect(lambda: self._set_gap_status("resolved"))
        self.btn_gp_dismiss.clicked.connect(lambda: self._set_gap_status("dismissed"))
        self.btn_gp_reopen.clicked.connect(lambda: self._set_gap_status("open"))
        self.btn_gp_refresh.clicked.connect(self.refresh_lists)
        row = self._review_toolbar(
            [self.btn_gp_resolve, self.btn_gp_dismiss, self.btn_gp_reopen, self.btn_gp_refresh]
        )
        self.lbl_gap_counts = hint_label("")
        row.addWidget(self.lbl_gap_counts)
        lay.addLayout(row)
        self.tbl_gaps = make_table(
            ["ID", "类型", "主题", "问题", "类别", "商品", "严重度", "状态", "详情"],
            stretch_cols=(3, 8),
        )
        self.tbl_gaps.setMinimumHeight(190)
        lay.addWidget(self.tbl_gaps)
        return tab

    def _build_policy_group(self) -> QGroupBox:
        grp = QGroupBox("边界策略与 LLM 动态判定（摘要来自 knowledge.policy / knowledge.arbiter）")
        lay = QVBoxLayout(grp)
        lay.setSpacing(8)
        self.policy_view = make_text_browser(min_height=150)
        lay.addWidget(self.policy_view)

        self.lbl_llm_state = hint_label("")
        lay.addWidget(self.lbl_llm_state)

        row = QHBoxLayout()
        row.addWidget(QLabel("判定测试"))
        self.ed_adjudicate = QLineEdit()
        self.ed_adjudicate.setPlaceholderText(
            "输入客户消息，例如：花椒有点受潮了 / 电器漏电了 / 我要退款 / 面包保质期多久"
        )
        self.ed_adjudicate.returnPressed.connect(self.on_adjudicate)
        row.addWidget(self.ed_adjudicate, 1)
        self.cb_adj_llm = QCheckBox("允许 LLM 仲裁")
        self.cb_adj_llm.setToolTip("无 Key/超时/解析失败时自动回退确定性 fallback；LLM 只能加严硬底线")
        row.addWidget(self.cb_adj_llm)
        self.btn_adjudicate = QPushButton("判定测试")
        set_variant(self.btn_adjudicate, "accent")
        self.btn_adjudicate.clicked.connect(self.on_adjudicate)
        row.addWidget(self.btn_adjudicate)
        lay.addLayout(row)

        self.adj_out = make_text_browser(console=True, min_height=96, max_height=180)
        lay.addWidget(self.adj_out)
        self.adj_out.setPlainText(
            "判定测试调用 knowledge.service.adjudicate_boundary：未勾选 LLM 时走确定性 fallback（离线，不联网）。"
        )
        return grp

    # ---------- 统计 / 列表刷新 ----------
    def refresh_stats(self) -> None:
        try:
            s = ks.stats(self._store())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 知识库统计失败: {}", exc)
            for lbl in self.stat_labels.values():
                lbl.setText("—")
            return
        products = s.get("products") or {}
        corpus = s.get("corpus") or {}
        gaps = s.get("gaps") or {}
        self.stat_labels["import"].setText(f"{s.get('imports', 0)} / {s.get('raw_documents', 0)}")
        self.stat_labels["msg"].setText(f"{s.get('messages', 0)} / {s.get('pairs', 0)}")
        self.stat_labels["prod_pending"].setText(str(products.get("pending", 0)))
        self.stat_labels["corpus_pending"].setText(str(corpus.get("pending", 0)))
        self.stat_labels["approved"].setText(
            str(int(products.get("approved", 0)) + int(corpus.get("approved", 0)))
        )
        self.stat_labels["gaps"].setText(str(gaps.get("open", 0)))
        try:
            counts = ks.list_policy_rules(self._store())["counts"]
            self.stat_labels["rules_pending"].setText(str(counts.get("pending", 0)))
        except Exception:
            self.stat_labels["rules_pending"].setText("—")

    def refresh_all(self) -> None:
        self.refresh_stats()
        self.refresh_lists()
        self._render_policy_summary()

    def refresh_lists(self) -> None:
        self._refresh_products()
        self._refresh_corpus_review()
        self._refresh_intents()
        self._refresh_rules()
        self._refresh_gaps()

    def _counts_text(self, counts: dict[str, Any]) -> str:
        return (
            f"待审核 {counts.get('pending', 0)} · 已通过 {counts.get('approved', 0)} · "
            f"已拒绝 {counts.get('rejected', 0)} · 共 {counts.get('total', 0)}"
        )

    def _refresh_products(self) -> None:
        table = self.tbl_prod
        keep = None
        sel = selected_data(table)
        if sel:
            keep = sel.get("id")
        try:
            res = ks.list_products(self._store())
        except Exception as exc:  # noqa: BLE001
            self.lbl_prod_counts.setText(f"读取失败: {exc}")
            return
        items = res.get("items") or []
        items.sort(key=lambda p: (str(p.get("status")) != "pending", -int(p.get("id") or 0)))
        table.setRowCount(0)
        for p in items:
            pb = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
            attrs_n = len(pb)
            put_row(
                table,
                [
                    p.get("id"),
                    p.get("category_key") or "—",
                    p.get("product_key") or "—",
                    clip(p.get("title") or "—", 30),
                    f"{float(p.get('confidence') or 0.0):.2f}",
                    f"v{p.get('version') or 1}",
                    clip(p.get("source") or "—", 18),
                    status_cn(p.get("status")),
                ],
                p,
                tooltips=[
                    None,
                    None,
                    f"{p.get('product_key')}（{attrs_n} 个属性）",
                    p.get("title"),
                    None,
                    None,
                    p.get("source"),
                    None,
                ],
            )
        select_by_id(table, keep)
        self.lbl_prod_counts.setText(
            self._counts_text(res.get("counts") or {}) + "（审核通过后才注入运行时）"
        )

    def _refresh_corpus_review(self) -> None:
        table = self.tbl_corpus_rev
        sel = selected_data(table)
        keep = sel.get("id") if sel else None
        try:
            res = ks.list_corpus(self._store())
        except Exception as exc:  # noqa: BLE001
            self.lbl_corpus_rev_counts.setText(f"读取失败: {exc}")
            return
        items = res.get("items") or []
        items.sort(key=lambda e: (str(e.get("status")) != "pending", -int(e.get("id") or 0)))
        intents = {}
        try:
            intents = {
                str(i.get("intent_key")): str(i.get("name") or "")
                for i in (ks.list_intents(self._store()).get("items") or [])
            }
        except Exception:
            intents = {}
        table.setRowCount(0)
        for e in items:
            variants = e.get("question_variants") or []
            pb = e.get("answer_playbook") or {}
            intent_key = str(e.get("intent_key") or "—")
            intent_disp = f"{intent_key}（{intents.get(intent_key, '')}）" if intents.get(intent_key) else intent_key
            put_row(
                table,
                [
                    e.get("id"),
                    e.get("category_key") or "全店",
                    clip(intent_disp, 16),
                    clip(variants[0] if variants else "—", 28),
                    clip(pb.get("answer") or "（无答复）", 30),
                    f"{float(e.get('confidence') or 0.0):.2f}",
                    clip(e.get("source") or "—", 18),
                    status_cn(e.get("status")),
                ],
                e,
                tooltips=[
                    None,
                    None,
                    intent_disp,
                    "；".join(str(v) for v in variants),
                    str(pb.get("answer") or ""),
                    None,
                    e.get("source"),
                    None,
                ],
            )
        select_by_id(table, keep)
        self.lbl_corpus_rev_counts.setText(
            self._counts_text(res.get("counts") or {}) + "（草稿/拒绝不注入）"
        )

    def _refresh_rules(self) -> None:
        table = self.tbl_rules
        sel = selected_data(table)
        keep = sel.get("id") if sel else None
        filt = self.cb_rule_status.currentData() if hasattr(self, "cb_rule_status") else "__all__"
        status = None if filt in (None, "__all__") else str(filt)
        try:
            res = ks.list_policy_rules(self._store(), status=status)
        except Exception as exc:  # noqa: BLE001
            self.lbl_rules_counts.setText(f"读取失败: {exc}")
            return
        items = res.get("items") or []
        items.sort(
            key=lambda r: (str(r.get("status")) != "pending", -int(r.get("priority") or 0), int(r.get("id") or 0))
        )
        table.setRowCount(0)
        for r in items:
            patterns = r.get("patterns") or []
            scope_txt = scope_cn(r.get("scope"))
            if r.get("category_key"):
                scope_txt += f": {r.get('category_key')}"
            if r.get("product_key"):
                scope_txt += f" / {r.get('product_key')}"
            if r.get("fulfillment"):
                scope_txt += f" [{r.get('fulfillment')}]"
            put_row(
                table,
                [
                    r.get("id"),
                    clip(r.get("title") or "—", 28),
                    action_cn(r.get("action")),
                    clip(scope_txt, 26),
                    f"{r.get('trigger_mode') or 'regex'} · {len(patterns)} 条",
                    RISK_CN.get(str(r.get("risk") or ""), str(r.get("risk") or "—")),
                    "✓" if r.get("enabled") else "—",
                    status_cn(r.get("status")),
                    clip(r.get("source") or "—", 20),
                ],
                r,
                tooltips=[
                    None,
                    r.get("title"),
                    f"{action_cn(r.get('action'))}：{ACTION_DESC.get(str(r.get('action')), '')}",
                    scope_txt,
                    "\n".join(str(p) for p in patterns),
                    None,
                    "启用" if r.get("enabled") else "停用",
                    None,
                    r.get("source"),
                ],
            )
        select_by_id(table, keep)
        counts = res.get("counts") or {}
        self.lbl_rules_counts.setText(
            f"全部规则 {counts.get('total', 0)} · 待审核 {counts.get('pending', 0)} · "
            f"已通过 {counts.get('approved', 0)} · 已拒绝 {counts.get('rejected', 0)}（仅 approved+启用 生效）"
        )

    def _refresh_intents(self) -> None:
        table = self.tbl_intents
        sel = selected_data(table)
        keep = sel.get("id") if sel else None
        try:
            res = ks.list_intents(self._store())
        except Exception as exc:  # noqa: BLE001
            self.lbl_intent_counts.setText(f"读取失败: {exc}")
            return
        items = res.get("items") or []
        items.sort(key=lambda i: (str(i.get("status")) != "pending", str(i.get("intent_key") or "")))
        table.setRowCount(0)
        for it in items:
            kw = "、".join(str(x) for x in (it.get("keywords") or [])) or "—"
            neg = "、".join(str(x) for x in (it.get("negative_keywords") or [])) or "—"
            ex = it.get("examples") or []
            put_row(
                table,
                [
                    it.get("id"),
                    it.get("intent_key") or "—",
                    clip(it.get("name") or "—", 24),
                    it.get("category_key") or "（通用）",
                    clip(f"{kw} / {neg}", 40),
                    it.get("target_attr") or "—",
                    str(len(ex) if isinstance(ex, list) else 0),
                    status_cn(it.get("status")),
                ],
                it,
                tooltips=[
                    None,
                    it.get("intent_key"),
                    it.get("name"),
                    None,
                    f"关键词：{kw}\n负向词：{neg}\n示例：{'；'.join(str(x) for x in (ex or []))}",
                    None,
                    None,
                    "来源：" + str(it.get("source") or "—"),
                ],
            )
        select_by_id(table, keep)
        self.lbl_intent_counts.setText(self._counts_text(res.get("counts") or {}) + "（仅 approved 参与意图识别）")

    def _review_intent(self, action: str) -> None:
        row = selected_data(self.tbl_intents)
        if not row:
            self._notify("先在「意图库」列表选中一行，再点通过 / 拒绝 / 回到待审核。")
            return
        res = ks.review_intent(self._store(), int(row["id"]), action, reviewer="gui")
        if not res.get("ok"):
            self._notify(f"意图审核未生效（{action}）：{res.get('error') or '未知错误'}")
            return
        self.refresh_all()
        self._notify(f"意图「{row.get('intent_key')}」审核动作 {action} 已生效（approved 后才参与 classify_intent）。")

    def _refresh_gaps(self) -> None:
        table = self.tbl_gaps
        sel = selected_data(table)
        keep = sel.get("id") if sel else None
        try:
            res = ks.list_gaps(self._store())
        except Exception as exc:  # noqa: BLE001
            self.lbl_gap_counts.setText(f"读取失败: {exc}")
            return
        items = res.get("items") or []
        items.sort(key=lambda g: (str(g.get("status")) != "open", -int(g.get("id") or 0)))
        table.setRowCount(0)
        kind_cn = {"gap": "缺口", "conflict": "冲突"}
        gap_status_cn = {"open": "待处理", "resolved": "已处理", "dismissed": "已忽略"}
        for g in items:
            put_row(
                table,
                [
                    g.get("id"),
                    kind_cn.get(str(g.get("kind")), str(g.get("kind") or "—")),
                    g.get("topic") or "—",
                    clip(g.get("question") or "—", 30),
                    g.get("category_key") or "—",
                    g.get("product_key") or "—",
                    g.get("severity") or "—",
                    gap_status_cn.get(str(g.get("status")), str(g.get("status") or "—")),
                    clip(g.get("detail") or "—", 60),
                ],
                g,
                tooltips=[
                    None,
                    None,
                    None,
                    g.get("question"),
                    None,
                    None,
                    None,
                    None,
                    g.get("detail"),
                ],
            )
        select_by_id(table, keep)
        c = res.get("counts") or {}
        self.lbl_gap_counts.setText(
            f"待处理 {c.get('open', 0)} · 已处理 {c.get('resolved', 0)} · 已忽略 {c.get('dismissed', 0)} · "
            f"共 {c.get('total', 0)}（缺口 {c.get('gap', 0)} / 冲突 {c.get('conflict', 0)}）"
        )

    # ---------- 工作台只读状态 ----------
    def _probe_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"workbench": None, "targets": None, "errors": []}
        try:
            payload["workbench"] = ks.workbench_status()
        except Exception as exc:  # noqa: BLE001
            payload["errors"].append(f"workbench_status: {type(exc).__name__}: {exc}")
        try:
            from runtime import targets as targets_mod

            payload["targets"] = targets_mod.probe_targets(timeout=0.6)
        except Exception as exc:  # noqa: BLE001
            payload["errors"].append(f"probe_targets: {type(exc).__name__}: {exc}")
        return payload

    def refresh_workbench_async(self) -> None:
        if self._wb_worker_running:
            return
        self._wb_worker_running = True
        self.btn_wb_refresh.setEnabled(False)
        self.lbl_wb_state.setText("探测中…（后台线程：PddWorkbench 只读探测 + 双端 target 能力）")

        def _ok(payload: dict[str, Any]) -> None:
            self._wb_worker_running = False
            self.btn_wb_refresh.setEnabled(True)
            self._wb_data = payload.get("workbench")
            self._targets_data = payload.get("targets")
            self._wb_loaded = True
            self._render_workbench(payload.get("errors") or [])
            self.lbl_wb_state.setText(
                "只读探测完成：不读取/不解密 WBChat，不写工作台目录；本页只做导入/归档与知识管理，"
                "不附着、不控制客户端。"
            )

        def _err(message: str) -> None:
            self._wb_worker_running = False
            self.btn_wb_refresh.setEnabled(True)
            self.wb_view.setHtml(
                "<p><b>探测失败（可重试）：</b> " + esc(message) + "</p>"
                "<p>WBChat 为加密库时仍可走导入路径：从会话库提取 / 导入文件 / 粘贴文本。</p>"
            )
            self.lbl_wb_state.setText("探测失败，可点击「刷新状态」重试。")

        self._run_worker(self._probe_payload, _ok, _err)

    def refresh_workbench_sync(self) -> None:
        """同步探测（测试/脚本用）；GUI 交互一律走 refresh_workbench_async。"""
        payload = self._probe_payload()
        self._wb_data = payload.get("workbench")
        self._targets_data = payload.get("targets")
        self._wb_loaded = True
        self._render_workbench(payload.get("errors") or [])

    def _render_workbench(self, errors: list[str]) -> None:
        wb = self._wb_data or {}
        tg = self._targets_data or {}
        if not wb and not tg:
            self.wb_view.setHtml(
                "<p>未取得探测结果。" + esc("；".join(errors) if errors else "") + "</p>"
            )
            return

        rows: list[list[str]] = []
        if wb:
            installed = bool(wb.get("installed"))
            version_dir = Path(str(wb.get("version_dir") or "")).name if wb.get("version_dir") else ""
            rows.append(
                [
                    "PddWorkbench 安装",
                    "已安装" + (f"（版本目录 {esc(version_dir)}）" if version_dir else "")
                    if installed
                    else "未发现安装路径",
                ]
            )
            running = wb.get("running")
            rows.append(
                [
                    "运行状态",
                    "运行中" if running is True else ("未运行" if running is False else "未检测"),
                ]
            )
            state = str(wb.get("chat_db_state") or "missing")
            rows.append(
                [
                    "WBChat 本地库",
                    esc(WBCHAT_STATE_CN.get(state, state))
                    + ("；可直接读取：" + ("是" if wb.get("wbchat_direct_read_supported") else "否"))
                    if wb.get("chat_db_exists")
                    else esc(WBCHAT_STATE_CN.get("missing", "未发现本地库")),
                ]
            )
            paths = wb.get("extraction_paths_available") or {}
            avail = [
                EXTRACTION_PATH_CN.get(str(k), str(k))
                for k, ok in paths.items()
                if ok
            ]
            rows.append(["可用提取路径", "<br>".join("• " + esc(x) for x in avail) or "—"])
            rows.append(["回退提示", esc(wb.get("fallback_hint") or "—")])

            clues = wb.get("api_clues") or {}
            endpoints = clues.get("endpoints") or []
            known = wb.get("known_endpoints") or []
            clue_lines = []
            for ep in endpoints[:6]:
                clue_lines.append(
                    f"• {esc(ep.get('path'))}（{esc(ep.get('group') or 'clue')}；"
                    f"{'已知线索' if ep.get('known') else '静态线索'}）"
                )
            if len(endpoints) > 6:
                clue_lines.append(f"• … 其余 {len(endpoints) - 6} 个略")
            clue_txt = (
                f"静态线索 {len(endpoints)} 个 · 已知端点 {len(known)} 个"
                + ("<br>" + "<br>".join(clue_lines) if clue_lines else "")
                + "<br><span>"
                + esc(wb.get("api_clues_disclaimer") or clues.get("disclaimer") or "")
                + "</span>"
            )
            rows.append(["API 线索（只读静态扫描）", clue_txt])

        if tg:
            client = tg.get("client") or {}
            caps = client.get("capabilities") or {}
            imp = client.get("import_capabilities") or {}
            decision = tg.get("decision") or {}
            resolved = tg.get("resolved_mode") or decision.get("resolved_mode") or "—"
            cdp_ok = bool(client.get("cdp_reachable")) and bool(client.get("cdp_target_found"))
            lines = [
                f"客户端 CDP（client_cdp）：{'可用' if cdp_ok else '不可用'}"
                + (
                    ""
                    if cdp_ok
                    else f"（{esc(str(client.get('cdp_error') or 'CDP 端点不可达/未找到聊天页')[:160])}）"
                ),
                f"client_import 导入模式：{'可用' if imp.get('can_import') else '不可用'}（仅导入聊天/知识归档，"
                f"可观察={bool(imp.get('can_observe_chat'))} / 可发送={bool(imp.get('can_send'))}）",
                f"PddWorkbench 安装={'是' if client.get('installed') else '否'} · "
                f"运行={'是' if client.get('running') else ('否' if client.get('running') is False else '未检测')} · "
                f"当前解析模式={esc(str(resolved))}",
                esc(str(client.get('fallback_hint') or tg.get('fallback_hint') or "")),
            ]
            rows.append(["双端 target 探测（runtime.targets）", "<br>".join("• " + x if i < 3 else x for i, x in enumerate(lines))])

        if errors:
            rows.append(["探测提示", esc("；".join(errors))])

        html_parts = [
            "<p><b>只读适配结论：</b>WBChat 加密库不读取、不解密、不写工作台目录；"
            "聊天记录走「会话库提取 / 导入文件 / 粘贴文本」路径。本页不承诺也不执行对客户端的直接控制。</p>",
            html_table(rows, header=["项目", "状态 / 说明"]),
            "<p><b>catalog_item 兼容：</b>旧发货/履约绑定在「商品」页第二个标签页保留，"
            "并可在商品知识详情里显式关联；不会作为默认客服口径。</p>",
        ]
        self.wb_view.setHtml("".join(html_parts))
        QTimer.singleShot(0, lambda: self._fit_browser(self.wb_view, 120, 640))

    def _fit_browser(self, view: QTextBrowser, min_h: int, max_h: int) -> None:
        """按内容高度调整只读富文本框高度（避免嵌套滚动条/截断；超长时仍有外层滚动）。"""
        try:
            vw = view.viewport().width()
            if vw < 80:
                vw = max(420, self.width() - 140)
            doc = view.document()
            doc.setTextWidth(vw)
            h = int(doc.size().height()) + 16
            view.setFixedHeight(max(min_h, min(max_h, h)))
        except Exception:
            pass

    # ---------- 聊天导入 ----------
    def _format_import_result(self, res: dict[str, Any]) -> str:
        if not res:
            return ""
        if res.get("rows_total") == 0 and not res.get("import_id"):
            return f"未导入：{res.get('message') or '没有可导入的记录'}（未生成归档文件）"
        dropped = res.get("dropped") or {}
        dropped_txt = "、".join(f"{k}={v}" for k, v in dropped.items() if v) or "0"
        lines = [
            f"导入 #{res.get('import_id')} 完成 · 格式={res.get('format')} · 来源={res.get('source')} · 原始文件={res.get('original_name')}",
            f"行数 {res.get('rows_total')} → 接受 {res.get('records_accepted')}；"
            f"消息新增 {res.get('messages_inserted')}（重复 {res.get('messages_duplicates')}）；"
            f"配对新增 {res.get('pairs_inserted')}（重复 {res.get('pairs_duplicates')}）",
            f"丢弃/跳过：{dropped_txt}",
            f"原始归档：{res.get('relative_path')}（sha256 前12位 {str(res.get('sha256') or '')[:12]}；"
            f"{'新建归档' if res.get('raw_created') else '复用已有归档（未重复复制）'}；{res.get('byte_size')} 字节）",
        ]
        if res.get("exported_rows") is not None:
            lines.append(f"会话库导出 {res.get('exported_rows')} 条 → 先写不可变 JSONL 快照，再派生")
        risks = res.get("risk_flags") or {}
        if risks:
            lines.append("脱敏/风险标记计数：" + "、".join(f"{k}={v}" for k, v in risks.items()))
        lines.append("源文件与归档文件均未被修改；原始归档仅供追溯，未脱敏内容不写入语料/商品知识表。")
        return "\n".join(lines)

    def _after_import(self, res: dict[str, Any] | None) -> None:
        if res:
            self.import_out.setPlainText(self._format_import_result(res))
        self.refresh_all()

    def _format_chat_export_result(self, res: dict[str, Any]) -> str:
        """固定导出入口的反馈文案：无论 0 条还是 N 条都给出路径、来源与原因。"""
        if not res:
            return "导出聊天记录：未返回结果。"
        status = str(res.get("status") or "")
        total = int(res.get("records_total") or 0)
        lines = [
            f"导出聊天记录：{total} 条（{ '已导出' if total else '空导出包' }）",
            f"反馈：{res.get('feedback') or ''}",
            f"导出目录：{res.get('export_dir') or ''}",
            f"消息文件：{res.get('messages_file') or ''}（{res.get('messages_bytes', 0)} 字节）",
            f"报告文件：{res.get('report_file') or ''}",
            f"状态：{status}",
        ]
        sources = res.get("sources") or {}
        pdd = sources.get("pddbot_chat_message") or {}
        wb = sources.get("workbench_plain") or {}
        lines.append(
            f"来源计数：pddbot 会话库 {pdd.get('exported', 0)} 条"
            f"（表内 {pdd.get('rows_total', 0)} 条）；"
            f"工作台明文来源 {wb.get('records_exported', 0)} 条"
            f"（备份文件 {len(wb.get('backup_files') or [])} 个 / INSERT {wb.get('backup_insert_count', 0)} 条）"
        )
        imp = res.get("import")
        if imp and imp.get("ok"):
            lines.append(
                f"知识库归档导入：导入 #{imp.get('import_id')}；"
                f"消息新增 {imp.get('messages_inserted', 0)} / 重复 {imp.get('messages_duplicates', 0)}；"
                f"问答对新增 {imp.get('pairs_inserted', 0)}；"
                f"归档 {imp.get('raw_relative_path') or imp.get('raw_stored_path') or ''}"
            )
        elif imp:
            lines.append(f"知识库归档导入失败：{imp.get('error') or '未知错误'}")
        else:
            lines.append("知识库归档导入：未执行（没有可导入的消息）")
        reasons = res.get("empty_reasons") or []
        if reasons:
            lines.append("空记录原因：" + "；".join(str(x) for x in reasons))
        warns = res.get("warnings") or []
        if warns:
            lines.append("提示：" + "；".join(str(x) for x in warns[:3]))
        return "\n".join(lines)

    def _apply_chat_export_result(self, res: dict[str, Any]) -> None:
        self._last_chat_export = res
        self._chat_export_running = False
        try:
            self.btn_export_chat.setEnabled(True)
        except Exception:
            pass
        try:
            self.import_out.setPlainText(self._format_chat_export_result(res))
        except Exception:
            pass
        self.refresh_all()

    def export_chat_now(self) -> dict[str, Any]:
        """同步导出聊天记录（测试/脚本用）；GUI 点击走后台线程。"""
        res = ks.export_chat_records(store=self._store(), archive_root=self._archive_root())
        self._apply_chat_export_result(res)
        return res

    def _on_chat_export_ok(self, res: dict[str, Any]) -> None:
        self._apply_chat_export_result(res)
        logger.info(
            "[GUI] 导出聊天记录完成 records={} status={}",
            (res or {}).get("records_total"), (res or {}).get("status"),
        )

    def _on_chat_export_failed(self, message: str) -> None:
        self._chat_export_running = False
        try:
            self.btn_export_chat.setEnabled(True)
        except Exception:
            pass
        self.import_out.setPlainText(f"[导出聊天记录失败] {message}\n未生成有效导出包；可重试或查看日志。")
        logger.warning("[GUI] 导出聊天记录失败: {}", message)

    def on_export_chat(self) -> None:
        if self._chat_export_running:
            return
        self._chat_export_running = True
        self.btn_export_chat.setEnabled(False)
        self.import_out.setPlainText(
            "正在导出聊天记录：探测 pddbot 会话库与 PddWorkbench 明文来源，生成导出包和 report.json…"
        )
        self._run_worker(
            lambda: ks.export_chat_records(store=self._store(), archive_root=self._archive_root()),
            self._on_chat_export_ok,
            self._on_chat_export_failed,
        )

    def import_chat_messages_now(self) -> dict[str, Any]:
        res = ks.import_chat_messages(store=self._store(), archive_root=self._archive_root())
        self._after_import(res)
        return res

    def on_import_chat_messages(self) -> None:
        try:
            res = self.import_chat_messages_now()
        except Exception as exc:  # noqa: BLE001
            msg = f"[导入失败] {type(exc).__name__}: {exc}"
            self.import_out.setPlainText(msg)
            logger.warning("[GUI] 会话库导入失败: {}", exc)
            return
        logger.info("[GUI] 会话库导入完成 import_id={}", res.get("import_id"))

    def import_file_path(self, path: str | Path) -> dict[str, Any] | None:
        try:
            res = ks.import_file(path, store=self._store(), archive_root=self._archive_root())
        except Exception as exc:  # noqa: BLE001
            self.import_out.setPlainText(
                f"[导入失败] {type(exc).__name__}: {exc}\n源文件未被修改；请检查文件格式（JSON/JSONL/TXT/CSV）。"
            )
            logger.warning("[GUI] 文件导入失败 path={}: {}", path, exc)
            return None
        self._after_import(res)
        return res

    def on_import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择聊天导出文件（只读导入，不修改源文件）",
            "",
            "聊天导出 (*.json *.jsonl *.txt *.csv);;所有文件 (*)",
        )
        if path:
            self.import_file_path(path)

    def import_text_payload(self, text: str) -> dict[str, Any] | None:
        if not str(text or "").strip():
            self.import_out.setPlainText("[未导入] 粘贴内容为空。")
            return None
        try:
            res = ks.import_text(
                text,
                store=self._store(),
                source="clipboard",
                original_name="paste.txt",
                archive_root=self._archive_root(),
            )
        except Exception as exc:  # noqa: BLE001
            self.import_out.setPlainText(f"[导入失败] {type(exc).__name__}: {exc}")
            logger.warning("[GUI] 粘贴文本导入失败: {}", exc)
            return None
        self._after_import(res)
        return res

    def on_import_paste(self) -> None:
        self.import_text_payload(self.txt_paste.toPlainText())

    # ---------- 自动生成（后台线程） ----------
    def _generate_core(self, use_llm: bool, seed: bool) -> dict[str, Any]:
        store = self._store()
        out: dict[str, Any] = {"seed": None, "all": None}
        if seed:
            out["seed"] = ks.seed_category_packs(store, status="pending")
        out["all"] = ks.generate_all_drafts(store, use_llm=bool(use_llm))
        return out

    def _format_generate_result(self, res: dict[str, Any]) -> str:
        res = res or {}
        seed = res.get("seed") or {}
        allr = res.get("all") or {}
        prod = allr.get("products") or {}
        corp = allr.get("corpus") or {}
        pol = allr.get("policy") or {}
        prod2 = allr.get("products_followup") or {}
        lines: list[str] = []
        if seed:
            lines.append(
                f"示例品类包（仅待审核）：新增类别 {seed.get('categories_created', 0)} · "
                f"新增规则 {seed.get('rules_created', 0)}（重复 {seed.get('rules_duplicates', 0)}）"
            )
        lines.append(
            f"商品知识草稿：新建 {prod.get('profiles_created', 0)} · 更新 {prod.get('profiles_updated', 0)} · "
            f"属性补全 {int(prod.get('attributes_filled', 0)) + int(prod2.get('attributes_filled', 0))} · "
            f"缺口 {int(prod.get('gaps_created', 0)) + int(prod2.get('gaps_created', 0))}"
        )
        lines.append(
            f"语料草稿：新建 {corp.get('entries_created', 0)}（重复 {corp.get('entries_duplicates', 0)}）· "
            f"新增意图 {corp.get('intents_created', 0)}（重复 {corp.get('intents_duplicates', 0)}）· "
            f"缺口 {corp.get('gaps_created', 0)} · 冲突 {corp.get('conflicts_created', 0)}"
        )
        lines.append(
            f"边界规则草稿：新增 {pol.get('rules_created', 0)}（重复 {pol.get('rules_duplicates', 0)}）· "
            f"边界缺口 {pol.get('gaps_created', 0)}"
        )
        lines.append(
            f"LLM：使用 {int(corp.get('llm_used', 0)) + int(prod.get('llm_used', 0))} 次 · "
            f"失败回退 {int(corp.get('llm_failed', 0)) + int(prod.get('llm_failed', 0))} 次"
            "（离线 fallback 成功，不视为失败）"
        )
        lines.append("所有生成结果均为待审核（pending）；审核通过且启用后才进入检索/注入/边界判定。")
        return "\n".join(lines)

    def _on_generate_done(self, res: dict[str, Any]) -> None:
        self._gen_running = False
        self.btn_generate.setEnabled(True)
        self.btn_generate.setText("开始生成草稿")
        self.gen_out.setPlainText(self._format_generate_result(res))
        self.lbl_gen_status.setText("生成完成（后台线程）：草稿与规则均为待审核，请在下方「审核与草稿」里人工通过/拒绝/编辑。")
        self.refresh_all()

    def _on_generate_failed(self, message: str) -> None:
        self._gen_running = False
        self.btn_generate.setEnabled(True)
        self.btn_generate.setText("开始生成草稿")
        self.gen_out.setPlainText(f"[生成失败] {message}\n可重试；离线 fallback 已启用时不会因无 API Key 报错。")
        self.lbl_gen_status.setText("生成失败（后台线程），详情见输出区。")

    def on_generate(self) -> None:
        if self._gen_running:
            return
        self._gen_running = True
        self.btn_generate.setEnabled(False)
        self.btn_generate.setText("生成中…")
        self.lbl_gen_status.setText("后台生成中…（不阻塞界面；结果全部进入待审核）")
        use_llm = bool(self.cb_llm.isChecked())
        seed = bool(self.cb_seed.isChecked())
        self._run_worker(
            lambda: self._generate_core(use_llm, seed),
            self._on_generate_done,
            self._on_generate_failed,
        )

    def generate_now(self, *, use_llm: bool = False, seed: bool = True) -> dict[str, Any]:
        """同步生成（测试/脚本用）。"""
        res = self._generate_core(use_llm, seed)
        self._on_generate_done(res)
        return res

    # ---------- 审阅：商品知识 ----------
    def _review_product(self, action: str) -> None:
        row = selected_data(self.tbl_prod)
        if not row:
            self._notify("先在「商品知识」列表选中一行，再点通过 / 拒绝 / 编辑 / 回到待审核。")
            return
        res = ks.review_product(self._store(), int(row["id"]), action, reviewer="gui")
        if not res.get("ok"):
            self._notify(f"商品知识审核未生效（{action}）：{res.get('error') or '未知错误'}")
            return
        warnings = res.get("warnings") or []
        self.refresh_all()
        self._notify(
            f"商品知识 #{row['id']} 审核动作 {action} 已生效"
            + ("；提示：" + "；".join(str(w) for w in warnings) if warnings else "")
        )

    def _edit_product(self) -> None:
        row = selected_data(self.tbl_prod)
        if not row:
            self._notify("先在「商品知识」列表选中一行，再点「编辑」。")
            return
        from gui.pages.catalog import ProductKnowledgeDialog  # 延迟导入，避免循环

        dlg = ProductKnowledgeDialog(self, product=row)
        if dlg.exec() == QDialog.Accepted:
            self.refresh_all()

    # ---------- 审阅：语料草稿 ----------
    def _review_corpus(self, action: str) -> None:
        row = selected_data(self.tbl_corpus_rev)
        if not row:
            self._notify("先在「语料草稿」列表选中一行，再点通过 / 拒绝 / 编辑 / 回到待审核。")
            return
        res = ks.review_corpus(self._store(), int(row["id"]), action, reviewer="gui")
        if not res.get("ok"):
            self._notify(f"语料审核未生效（{action}）：{res.get('error') or '未知错误'}")
            return
        warnings = res.get("warnings") or []
        self.refresh_all()
        self._notify(
            f"语料 #{row['id']} 审核动作 {action} 已生效"
            + ("；提示：" + "；".join(str(w) for w in warnings) if warnings else "")
        )

    def _edit_corpus(self) -> None:
        row = selected_data(self.tbl_corpus_rev)
        if not row:
            self._notify("先在「语料草稿」列表选中一行，再点「编辑」。")
            return
        from gui.pages.qa import CorpusEditDialog  # 延迟导入，避免循环

        dlg = CorpusEditDialog(self, entry=row)
        if dlg.exec() == QDialog.Accepted:
            self.refresh_all()

    # ---------- 审阅：边界规则 ----------
    def _review_rule(self, action: str) -> None:
        row = selected_data(self.tbl_rules)
        if not row:
            self._notify("先在「边界规则」列表选中一行，再点通过 / 拒绝。")
            return
        res = ks.review_policy_rule(self._store(), int(row["id"]), action, reviewer="gui")
        if not res.get("ok"):
            self._notify(f"边界规则审核未生效（{action}）：{res.get('error') or '未知错误'}")
            return
        self.refresh_all()
        self._notify(f"边界规则「{row.get('title')}」审核动作 {action} 已生效（仅 approved 且启用才参与判定）。")

    def _edit_rule(self) -> None:
        row = selected_data(self.tbl_rules)
        if not row:
            self._notify("先在「边界规则」列表选中一行，再点「编辑」。")
            return
        dlg = PolicyRuleEditDialog(self, rule=row)
        if dlg.exec() == QDialog.Accepted:
            self.refresh_all()

    def _toggle_rule(self) -> None:
        row = selected_data(self.tbl_rules)
        if not row:
            self._notify("先在「边界规则」列表选中一行，再点「启用 / 停用」。")
            return
        res = ks.set_policy_rule_enabled(self._store(), int(row["id"]), not bool(row.get("enabled")))
        if not res.get("ok"):
            self._notify(f"启用/停用未生效：{res.get('error') or '未知错误'}")
            return
        self.refresh_all()
        self._notify(f"边界规则「{row.get('title')}」已{'停用' if row.get('enabled') else '启用'}。")

    def import_policy_pack_path(self, path: str | Path, *, conflict_policy: str = "skip") -> dict[str, Any] | None:
        try:
            res = ks.import_policy_pack(
                self._store(), path=path, conflict_policy=conflict_policy, imported_by="gui"
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"[导入规则包失败] {type(exc).__name__}: {exc}"
            self.lbl_rules_status.setText(msg)
            logger.warning("[GUI] 规则包导入失败: {}", exc)
            return None
        self.lbl_rules_status.setText(
            f"规则包导入完成：共 {res.get('total', 0)} 条 · 新增 {res.get('created', 0)} · "
            f"更新 {res.get('updated', 0)} · 重复 {res.get('duplicates', 0)} · 无效 {res.get('invalid', 0)} · "
            f"降级 {res.get('downgraded', 0)}（规则默认进入待审核）"
        )
        self.refresh_all()
        return res

    def on_import_policy_pack(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择边界规则包（JSON / JSONL / CSV）",
            "",
            "边界规则包 (*.json *.jsonl *.csv);;所有文件 (*)",
        )
        if path:
            self.import_policy_pack_path(path)

    def export_policy_pack_path(self, path: str | Path, *, fmt: str = "json") -> str | None:
        try:
            out = ks.export_policy_pack_to_file(path, self._store(), fmt=fmt)
        except Exception as exc:  # noqa: BLE001
            self.lbl_rules_status.setText(f"[导出规则包失败] {type(exc).__name__}: {exc}")
            return None
        self.lbl_rules_status.setText(f"已导出边界规则包：{out}（格式 {fmt}）")
        return out

    def on_export_policy_pack(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出边界规则包",
            "policy_pack.json",
            "JSON (*.json);;JSONL (*.jsonl);;CSV (*.csv)",
        )
        if not path:
            return
        fmt = Path(path).suffix.lstrip(".").lower() or "json"
        if fmt == "ndjson":
            fmt = "jsonl"
        self.export_policy_pack_path(path, fmt=fmt)

    # ---------- 缺口 / 冲突 ----------
    def _set_gap_status(self, status: str) -> None:
        row = selected_data(self.tbl_gaps)
        if not row:
            self._notify("先在「缺口 / 冲突」列表选中一行，再点 标记已处理 / 忽略 / 重新打开。")
            return
        res = ks.resolve_gap(self._store(), int(row["id"]), status)
        if not res.get("ok"):
            self._notify(f"缺口状态更新未生效：{res.get('error') or '未知错误'}")
            return
        self.refresh_all()
        self._notify(f"缺口/冲突 #{row['id']} 状态已更新为 {status}。")

    # ---------- 策略摘要 / 判定 ----------
    def _render_policy_summary(self) -> None:
        try:
            summary = policy_mod.summary(self._store())
        except Exception as exc:  # noqa: BLE001
            self.policy_view.setHtml("<p>策略摘要读取失败：" + esc(exc) + "</p>")
            self.lbl_llm_state.setText("")
            return
        counts = summary.get("counts") or {}
        hard = summary.get("hard_constraints") or {}
        configured = llm_configured()

        rows: list[list[str]] = []
        for cat in ("allow", "review", "escalate", "block"):
            rows.append([f"<b>{esc(action_cn(cat))}</b>（{esc(cat)}）", str(counts.get(cat, 0)), esc(ACTION_DESC.get(cat, ""))])
        rows.append(["合计", str(counts.get("total", 0)), "规则生效条件：status=approved 且 enabled=True；编辑/建议规则后回到待审核"])

        never = hard.get("never_actions") or []
        hard_rows = [
            ["机器人永不执行", esc("、".join(str(x) for x in never))],
            ["被问是否 AI", esc(hard.get("ai_identity") or "—")],
            ["不泄露", esc(hard.get("no_leak") or "—")],
            ["不编造", esc(hard.get("no_fabrication") or "—")],
            ["LLM 动态仲裁", esc(hard.get("llm_arbiter") or "—")],
            ["legacy 可选包", esc(hard.get("legacy_optional") or "—")],
        ]
        sample = summary.get("sample_replies") or {}
        if sample:
            hard_rows.append(["示例话术", "<br>".join(f"• {esc(k)}：{esc(v)}" for k, v in sample.items())])

        html_parts = [
            "<p><b>确定性规则 + LLM 动态仲裁：</b>边界判定由确定性通用底线/已审核品类规则给出地板，"
            "LLM 仲裁（knowledge.arbiter）结合聊天、商品知识与规则只能加严（不能降级/取消）；"
            "LLM 的 suggested_rule 先写入待审核规则草稿，人工通过并启用后才生效。</p>",
            html_table(rows, header=["动作", "规则数", "含义"]),
            "<p><b>硬约束（来自后端 policy.summary.hard_constraints）</b></p>",
            html_table(hard_rows),
        ]
        self.policy_view.setHtml("".join(html_parts))
        QTimer.singleShot(0, lambda: self._fit_browser(self.policy_view, 150, 780))

        if configured:
            llm_txt = (
                "LLM 状态：已配置 API Key → 仲裁/GUI 生成可选「允许 LLM」（结果经硬底线地板校验，失败/超时/非 JSON "
                "自动回退确定性 fallback）。"
            )
        else:
            llm_txt = (
                "LLM 状态：未配置 API Key → 判定/生成走离线确定性 fallback（adjudicate_boundary 返回 fallback=True、"
                "fallback_reason=llm_unavailable/llm_disabled），离线 fallback 成功不视为失败。"
            )
        self.lbl_llm_state.setText(llm_txt)

    def _format_verdict(self, verdict: dict[str, Any]) -> str:
        v = verdict or {}
        action = str(v.get("action") or "")
        lines = [
            f"最终动作：{action_cn(action)}（{action}）· 需转人工：{'是' if v.get('need_human') else '否'}",
            f"是否使用 LLM：{'是' if v.get('llm_used') else '否'}"
            + (
                f"（fallback={v.get('fallback')}，原因={v.get('fallback_reason') or '—'}）"
                if not v.get("llm_used")
                else ""
            ),
            f"场景={v.get('scene') or '—'} · 风险={v.get('risk_level') or '—'} · 置信度={v.get('confidence')}",
            f"命中规则：{', '.join(str(x) for x in (v.get('matched_rule_ids') or v.get('matched_rules') or [])) or '—'}",
            f"理由：{'；'.join(str(x) for x in (v.get('reasons') or [])) or '—'}",
        ]
        if v.get("suggested_reply"):
            lines.append(f"建议回复：{v.get('suggested_reply')}")
        if v.get("clarifying_question"):
            lines.append(f"澄清追问：{v.get('clarifying_question')}")
        if v.get("forbidden_actions"):
            lines.append(f"禁止动作：{'、'.join(str(x) for x in v.get('forbidden_actions') or [])}")
        if v.get("allowed_tools"):
            lines.append(f"允许工具：{'、'.join(str(x) for x in v.get('allowed_tools') or [])}")
        if v.get("overridden_by_floor"):
            lines.append("提示：LLM 判定被确定性硬底线加严（overridden_by_floor=True）")
        if v.get("recorded_rule_id"):
            lines.append(
                f"建议规则已记录：{v.get('recorded_rule_id')}（{v.get('recorded_rule_status') or 'pending'}）"
            )
        return "\n".join(lines)

    def _on_adjudicate_done(self, verdict: dict[str, Any]) -> None:
        self._adj_running = False
        self.btn_adjudicate.setEnabled(True)
        self.btn_adjudicate.setText("判定测试")
        shown = dict(verdict or {})
        # 做展示用副本：审计记录与返回值不打印任何密钥/隐私（后端已脱敏）
        self.adj_out.setPlainText(self._format_verdict(shown))
        self.refresh_stats()

    def _on_adjudicate_failed(self, message: str) -> None:
        self._adj_running = False
        self.btn_adjudicate.setEnabled(True)
        self.btn_adjudicate.setText("判定测试")
        self.adj_out.setPlainText(f"[判定失败] {message}")

    def on_adjudicate(self) -> None:
        if self._adj_running:
            return
        text = self.ed_adjudicate.text().strip()
        if not text:
            QMessageBox.information(self, "提示", "先输入一条客户消息再做边界判定")
            return
        allow_llm = bool(self.cb_adj_llm.isChecked())
        self._adj_running = True
        self.btn_adjudicate.setEnabled(False)
        self.btn_adjudicate.setText("判定中…")
        self.adj_out.setPlainText("边界仲裁中…（后台线程；未勾选 LLM 时走确定性 fallback）")
        self._run_worker(
            lambda: ks.adjudicate_boundary(text, {}, use_llm=allow_llm, store=self._store()),
            self._on_adjudicate_done,
            self._on_adjudicate_failed,
        )

    def adjudicate_now(self, text: str, *, use_llm: bool = False) -> dict[str, Any]:
        """同步判定（测试/脚本用）。"""
        verdict = ks.adjudicate_boundary(text, {}, use_llm=use_llm, store=self._store())
        self._on_adjudicate_done(verdict)
        return verdict

    # ---------- 生命周期 ----------
    def on_shown(self) -> None:
        """标签页被切到前台时调用：刷新统计；首次显示时异步探测工作台状态。"""
        self.refresh_all()
        if not self._wb_loaded and not self._wb_worker_running:
            self.refresh_workbench_async()
