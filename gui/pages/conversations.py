"""会话记录查看 - 左 uid 列表 + 右聊天流 + 测试会话（仅回复指定会话的隔离模式）

测试模式相关按钮读写与首页/后端相同的 settings key：
- bot.test_mode / bot.test_mode_uids / bot.test_mode_label
「设为测试会话」：选中左侧会话 → 确认 → 将其设为唯一测试会话并开启测试模式。
"""
from __future__ import annotations

from datetime import datetime

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QTextCharFormat, QTextCursor, QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import settings as settings_mod
from core import store as store_mod
from gui.theme import (
    TOKENS,
    enforce_button_heights,
    hint_label,
    muted_label,
    page_title,
)


ROLE_LABEL = {
    "user": "客户",
    "mall_cs": "人工客服",
    "bot": "Bot",
}
ROLE_COLOR = {
    "user": TOKENS["ROLE_USER"],   # 蓝
    "mall_cs": TOKENS["ROLE_CS"],  # 棕
    "bot": TOKENS["ROLE_BOT"],     # 绿
}


def _fmt_ts(ts: int | None) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


class ConversationsPage(QWidget):
    def __init__(self, main_window) -> None:
        super().__init__()
        self.main_window = main_window
        self._all_uids: list[dict] = []
        self._current_uid: str | None = None
        self._build_ui()
        self.refresh()
        self._refresh_test_status()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(10)

        outer.addWidget(page_title("会话记录"))

        bar = QHBoxLayout()
        self.le_search = QLineEdit()
        self.le_search.setPlaceholderText("按 uid 搜索 / 过滤")
        self.le_search.textChanged.connect(self._filter)
        bar.addWidget(self.le_search, 1)
        self.btn_refresh = QPushButton("🔄 刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        bar.addWidget(self.btn_refresh)
        self.lbl_total = muted_label("共 0 个会话")
        bar.addWidget(self.lbl_total)
        outer.addLayout(bar)

        # 测试会话操作行（隔离测试：仅回复指定会话，其余全部静默）
        test_row = QHBoxLayout()
        self.btn_set_test = QPushButton("🧪 设为测试会话")
        self.btn_set_test.setProperty("variant", "accent")
        self.btn_set_test.setToolTip(
            "选中左侧一个会话后点击：确认后把该会话设为唯一测试会话并开启测试模式；"
            "其他真实客户全部静默（不调用 LLM、不发送、不核销）。"
        )
        self.btn_set_test.clicked.connect(self._on_set_test)
        self.btn_clear_test = QPushButton("取消测试模式")
        self.btn_clear_test.setProperty("variant", "dangerOutline")
        self.btn_clear_test.clicked.connect(self._on_clear_test)
        self.btn_test_home = QPushButton("🏠 首页测试模式")
        self.btn_test_home.setToolTip("到首页「测试模式」卡片查看当前状态、手填 UID 或清除")
        self.btn_test_home.clicked.connect(self._go_home_test_mode)
        test_row.addWidget(self.btn_set_test)
        test_row.addWidget(self.btn_clear_test)
        test_row.addWidget(self.btn_test_home)
        test_row.addStretch(1)
        outer.addLayout(test_row)

        self.lbl_test_status = hint_label("测试模式未开启", wrap=True)
        outer.addWidget(self.lbl_test_status)

        # 左右分栏
        split = QSplitter(Qt.Horizontal)

        # 左:uid 表格
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["uid", "条数", "最近一条"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._on_select)
        split.addWidget(self.table)

        # 右:聊天流
        right = QWidget()
        rlay = QVBoxLayout(right)
        rlay.setContentsMargins(0, 0, 0, 0)
        rlay.setSpacing(6)
        self.lbl_uid = hint_label("← 在左边选一个 uid", wrap=False)
        rlay.addWidget(self.lbl_uid)
        self.te_chat = QTextEdit()
        self.te_chat.setObjectName("consoleOutput")
        self.te_chat.setReadOnly(True)
        rlay.addWidget(self.te_chat, 1)
        split.addWidget(right)

        split.setSizes([360, 800])
        outer.addWidget(split, 1)
        enforce_button_heights(self)

    # ---------- 数据 ----------
    def refresh(self) -> None:
        self._all_uids = store_mod.get().list_chat_uids(limit=500)
        self._render_uid_list(self._all_uids)
        self.lbl_total.setText(f"共 {len(self._all_uids)} 个会话")
        # 当前选中的 uid 仍存在则刷新右侧
        if self._current_uid:
            self._render_chat(self._current_uid)
        self._refresh_test_status()
        logger.info("[GUI] 会话页刷新, {} 个 uid", len(self._all_uids))

    def _filter(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            self._render_uid_list(self._all_uids)
        else:
            filt = [u for u in self._all_uids if text in str(u["uid"])]
            self._render_uid_list(filt)

    def _render_uid_list(self, uids: list[dict]) -> None:
        self.table.setRowCount(0)
        for u in uids:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self.table.setItem(r, 0, QTableWidgetItem(str(u["uid"])))
            self.table.setItem(r, 1, QTableWidgetItem(str(u["msg_count"])))
            preview = u.get("preview") or ""
            ts = _fmt_ts(u.get("last_ts"))
            last_item = QTableWidgetItem(f"{ts}  {preview}")
            last_item.setToolTip(f"{ts}  {preview}".strip())
            self.table.setItem(r, 2, last_item)
            self.table.item(r, 0).setData(Qt.UserRole, u["uid"])

    def _on_select(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.table.item(rows[0].row(), 0)
        if not item:
            return
        uid = item.data(Qt.UserRole)
        self._current_uid = str(uid)
        self._render_chat(self._current_uid)

    def _render_chat(self, uid: str) -> None:
        s = store_mod.get()
        msgs = s.list_chat_messages(uid, limit=2000)
        self.lbl_uid.setText(f"uid={uid}    共 {len(msgs)} 条")

        self.te_chat.clear()
        cursor = self.te_chat.textCursor()
        for m in msgs:
            role = m["role"] or "?"
            label = ROLE_LABEL.get(role, role)
            color = ROLE_COLOR.get(role, TOKENS["TEXT_SECONDARY"])
            ts = _fmt_ts(m["ts"])
            content = (m["content"] or "").rstrip()

            # 头部：[时间] 角色:
            head_fmt = QTextCharFormat()
            head_fmt.setForeground(QColor(color))
            head_fmt.setFontWeight(QFont.Bold)
            cursor.setCharFormat(head_fmt)
            cursor.insertText(f"[{ts}] {label}:\n")

            # 正文
            body_fmt = QTextCharFormat()
            body_fmt.setForeground(QColor(TOKENS["TEXT"]))
            cursor.setCharFormat(body_fmt)
            cursor.insertText(content + "\n\n")

        # 滚到底
        self.te_chat.moveCursor(QTextCursor.End)

    # ---------- 测试会话 ----------
    def _refresh_test_status(self) -> None:
        """按当前 settings 展示测试模式状态（与首页一致）。"""
        try:
            cfg = settings_mod.current_test_mode()
        except Exception as exc:  # noqa: BLE001
            self.lbl_test_status.setText(f"读取测试模式状态失败：{type(exc).__name__}: {exc}")
            return
        uids = list(cfg.get("uids") or [])
        label = str(cfg.get("label") or "")
        enabled = bool(cfg.get("enabled"))
        who = label or "、".join(uids)
        if enabled and uids:
            self.lbl_test_status.setText(
                f"测试模式已开启：仅回复会话 {who}（UID：{', '.join(uids)}），其他真实客户全部静默"
                "（不调用 LLM、不发送、不核销）。可在首页「测试模式」卡片修改或清除。"
            )
        elif enabled and not uids:
            self.lbl_test_status.setText(
                "测试模式已开启但未指定测试会话：所有真实客户全部静默。"
                "请选中左侧会话点「设为测试会话」，或到首页取消测试模式。"
            )
        else:
            self.lbl_test_status.setText(
                "测试模式未开启（默认关闭）。选中左侧会话后点「设为测试会话」，确认后将该会话设为唯一测试会话并开启测试模式；"
                "开启后仅回复该会话，其他真实客户全部静默。"
            )

    def _on_set_test(self) -> None:
        uid = self._current_uid
        if not uid and self.table.selectionModel().selectedRows():
            rows = self.table.selectionModel().selectedRows()
            item = self.table.item(rows[0].row(), 0)
            uid = item.data(Qt.UserRole) if item else None
        uid = str(uid or "").strip()
        if not uid:
            QMessageBox.information(self, "设为测试会话", "请先在左侧列表中选中一个会话，再点「设为测试会话」。")
            return
        ret = QMessageBox.question(
            self,
            "确认开启测试模式",
            f"将把会话 {uid} 设为唯一测试会话，并开启测试模式。\n\n"
            "开启后：仅回复该会话，其他真实客户全部静默（不调用 LLM、不发送、不核销）。\n"
            "可在首页「测试模式」卡片或本页「取消测试模式」关闭。\n\n确认开启？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        label = f"测试会话 {uid}"
        try:
            settings_mod.set("bot.test_mode", "true")
            settings_mod.set("bot.test_mode_uids", uid)
            settings_mod.set("bot.test_mode_label", label)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "设为测试会话", f"保存测试模式失败：{type(exc).__name__}: {exc}")
            return
        self._refresh_test_status()
        QMessageBox.information(
            self, "已设为测试会话",
            f"测试模式已开启：仅回复会话 {uid}，其他真实客户全部静默。\n可在首页「测试模式」卡片查看状态或清除。",
        )
        logger.info("[GUI] 会话页设为测试会话 uid={}", uid)

    def _on_clear_test(self) -> None:
        try:
            cfg = settings_mod.current_test_mode()
        except Exception:  # noqa: BLE001
            cfg = {"enabled": False, "uids": []}
        if not cfg.get("enabled") and not cfg.get("uids"):
            QMessageBox.information(self, "取消测试模式", "当前未开启测试模式。")
            self._refresh_test_status()
            return
        ret = QMessageBox.question(
            self,
            "取消测试模式",
            "确定取消测试模式吗？\n\n将关闭测试模式并清空测试会话设置，机器人恢复按正常规则处理所有会话。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        try:
            settings_mod.set("bot.test_mode", "false")
            settings_mod.set("bot.test_mode_uids", "")
            settings_mod.set("bot.test_mode_label", "")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "取消测试模式", f"取消失败：{type(exc).__name__}: {exc}")
            return
        self._refresh_test_status()
        QMessageBox.information(self, "取消测试模式", "已取消测试模式：机器人恢复处理全部会话。")
        logger.info("[GUI] 会话页取消测试模式")

    def _go_home_test_mode(self) -> None:
        """跳到首页（测试模式卡片所在页）。"""
        nav = getattr(self.main_window, "nav", None)
        if nav is None:
            return
        for i in range(nav.count()):
            if "首页" in nav.item(i).text():
                nav.setCurrentRow(i)
                return

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 事件名
        super().showEvent(event)
        self._refresh_test_status()
