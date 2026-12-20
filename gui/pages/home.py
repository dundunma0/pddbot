"""首页：启动/停止按钮 + 状态卡片 + 实时统计 + 测试模式（仅回复指定测试会话）

测试模式卡片读写真实 settings key（core.settings）：
- bot.test_mode         "true"/"false"
- bot.test_mode_uids    逗号分隔 UID（开启后仅这些 UID 可被处理；其余全部静默）
- bot.test_mode_label   展示用标签
默认关闭（bot.test_mode=false），不改变 DRY_RUN 语义。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt, QTimer, QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)

from core import settings, store as store_mod
from gui.theme import (
    enforce_button_heights,
    hint_label,
    page_title,
    set_variant,
)

TEST_MODE_HINT_OFF = (
    "测试模式未开启（默认关闭）：机器人按正常规则处理所有会话。开启后仅回复指定测试会话，"
    "其他真实客户全部静默（不调用 LLM、不发送、不核销）。"
)
TEST_MODE_HINT_ON_FMT = (
    "测试模式开启：仅回复会话 {who}，其他真实客户全部静默（不调用 LLM、不发送、不核销）"
)
TEST_MODE_HINT_ON_EMPTY = (
    "测试模式已开启但未指定测试会话：所有真实客户全部静默（不调用 LLM、不发送、不核销）。"
    "请选择或手填测试会话 UID 后保存。"
)
TARGET_MODE_CN = {
    "auto": "自动",
    "web": "网页版",
    "client_cdp": "客户端 CDP",
    "client_import": "客户端仅导入",
}


def _stat_card(title: str, value: str = "—") -> tuple[QFrame, QLabel]:
    f = QFrame()
    f.setObjectName("statCard")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(6)

    lbl_t = QLabel(title)
    lbl_t.setProperty("role", "statTitle")
    lbl_v = QLabel(value)
    lbl_v.setProperty("role", "statValue")

    lay.addWidget(lbl_t)
    lay.addWidget(lbl_v)
    return f, lbl_v


def _label_for_uids(uids: list[str]) -> str:
    if not uids:
        return ""
    if len(uids) == 1:
        return f"测试会话 {uids[0]}"
    return f"测试会话（{len(uids)} 个）"


class _HomeProbeSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class HomePage(QWidget):
    PROBE_TIMEOUT_S = 0.5

    def __init__(self, main_window) -> None:
        super().__init__()
        self.main_window = main_window
        self._updating_test_ui = False
        self._stored_test_uids: list[str] = []
        self._stored_test_label = ""
        self._stored_test_enabled = False
        self._probe_thread: threading.Thread | None = None
        self._probe_done = False
        self._last_probe_result: Any | None = None
        self._probe_signals = _HomeProbeSignals(self)
        self._probe_signals.finished.connect(self._on_probe_result)
        self._probe_signals.failed.connect(self._on_probe_error)

        self._build()
        self.main_window.bot_state_changed.connect(self._on_state)

        self.refresh_test_mode()

        # 每 5 秒刷新一次统计
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh_stats)
        self._timer.start(5000)
        self.refresh_stats()

    # ---------------- UI ----------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("homeScroll")
        inner = QWidget()
        inner.setObjectName("homeInner")
        body = QVBoxLayout(inner)
        body.setContentsMargins(28, 24, 28, 24)
        body.setSpacing(14)

        body.addWidget(page_title("控制台"))

        # 登录方式下拉(放在启动按钮上方,启动后禁用)
        login_row = QHBoxLayout()
        login_label = QLabel("登录方式:")
        self.cb_login_mode = QComboBox()
        self.cb_login_mode.addItem("使用上次扫码的登录态(推荐)", "reuse")
        self.cb_login_mode.addItem("重新扫码登录(忽略已保存的)", "fresh")
        self.cb_login_mode.setMinimumHeight(36)
        # 没有 storage_state.json 时,默认就走"重新扫码登录",免得用户再去切
        if not settings.storage_state_path().exists():
            self.cb_login_mode.setCurrentIndex(1)
        self.cb_login_mode.currentIndexChanged.connect(self._refresh_login_hint)

        self.lbl_login_hint = hint_label("")

        login_row.addWidget(login_label)
        login_row.addWidget(self.cb_login_mode, 1)
        body.addLayout(login_row)
        body.addWidget(self.lbl_login_hint)
        self._refresh_login_hint()

        # 启动/停止按钮
        self.btn = QPushButton("▶  启动机器人")
        self.btn.setObjectName("startButton")
        self.btn.setMinimumHeight(58)
        self.btn.setProperty("variant", "primary")
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.clicked.connect(self._on_btn_click)
        body.addWidget(self.btn)

        # 辅助按钮行(保存登录态/清除登录态)
        aux_row = QHBoxLayout()
        self.btn_save_login = QPushButton("💾 立即保存登录态")
        self.btn_save_login.setProperty("variant", "accent")
        self.btn_save_login.setToolTip(
            "把当前浏览器里的 cookies 写回 storage_state.json,"
            "下次启动免再扫码。Bot 运行中也会每 5 分钟自动保存一次。"
        )
        self.btn_save_login.clicked.connect(self._on_save_login)

        self.btn_clear_login = QPushButton("🗑 清除已保存的登录态")
        self.btn_clear_login.setProperty("variant", "dangerOutline")
        self.btn_clear_login.setToolTip(
            "删除 storage_state.json,下次启动会自动跳到登录页等扫码。"
        )
        self.btn_clear_login.clicked.connect(self._on_clear_login)

        aux_row.addWidget(self.btn_save_login)
        aux_row.addWidget(self.btn_clear_login)
        aux_row.addStretch(1)
        body.addLayout(aux_row)

        link_set = QLabel(
            '<a href="#settings">⚙ Bot 总开关、干跑与新消息唤醒 → 打开「设置」页</a>'
        )
        link_set.setTextFormat(Qt.RichText)
        link_set.setTextInteractionFlags(Qt.TextBrowserInteraction)
        link_set.linkActivated.connect(lambda _u: self.main_window.open_settings_page())
        link_set.setProperty("role", "link")
        body.addWidget(link_set)

        # 测试模式卡片（仅回复指定测试会话）
        body.addWidget(self._build_test_mode_card())

        # 运行目标 / 工作流只读状态
        self.lbl_runtime_status = hint_label("运行目标：探测中…（只读）")
        body.addWidget(self.lbl_runtime_status)

        # 统计卡片
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)

        c1, self.lbl_today = _stat_card("今日自动回复", "0")
        c2, self.lbl_escalate = _stat_card("今日转人工", "0")
        c3, self.lbl_uids = _stat_card("活跃客户数", "0")
        c4, self.lbl_browser = _stat_card("浏览器", "未启动")

        grid.addWidget(c1, 0, 0)
        grid.addWidget(c2, 0, 1)
        grid.addWidget(c3, 0, 2)
        grid.addWidget(c4, 0, 3)
        body.addLayout(grid)

        # 状态描述
        self.lbl_status = hint_label("点击上方按钮启动机器人", wrap=False)
        body.addWidget(self.lbl_status)

        body.addItem(QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Expanding))
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)
        enforce_button_heights(self)

    def _build_test_mode_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("stageCard")  # 复用主题里的卡片外观
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(8)

        title = QLabel("测试模式（仅回复指定测试会话）")
        title.setProperty("role", "cardTitle")
        cl.addWidget(title)

        self.cb_test_mode = QCheckBox("开启测试模式（仅处理下面指定的测试会话 UID；其他会话不调用 LLM、不发送、不核销）")
        self.cb_test_mode.toggled.connect(self._on_test_mode_toggled)
        cl.addWidget(self.cb_test_mode)

        row = QHBoxLayout()
        row.addWidget(QLabel("从已存会话选择："))
        self.cb_test_uid = QComboBox()
        self.cb_test_uid.setMinimumHeight(36)
        self.cb_test_uid.setMinimumWidth(280)
        self.cb_test_uid.currentIndexChanged.connect(self._on_test_uid_combo_changed)
        row.addWidget(self.cb_test_uid, 1)
        self.btn_test_uid_refresh = QPushButton("🔄 刷新会话")
        self.btn_test_uid_refresh.clicked.connect(lambda _checked=False: self._refresh_test_uid_choices())
        row.addWidget(self.btn_test_uid_refresh)
        cl.addLayout(row)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("或手填 UID："))
        self.le_test_uid = QLineEdit()
        self.le_test_uid.setPlaceholderText("手填测试会话 UID（多个用逗号分隔；填写后优先于下拉选择）")
        self.le_test_uid.textChanged.connect(self._refresh_test_banner)
        row2.addWidget(self.le_test_uid, 1)
        cl.addLayout(row2)

        row3 = QHBoxLayout()
        self.btn_test_save = QPushButton("💾 保存测试模式")
        self.btn_test_save.setProperty("variant", "primary")
        self.btn_test_save.clicked.connect(self._save_test_mode)
        self.btn_test_clear = QPushButton("🧹 清除测试模式")
        self.btn_test_clear.setProperty("variant", "dangerOutline")
        self.btn_test_clear.clicked.connect(self._clear_test_mode)
        row3.addWidget(self.btn_test_save)
        row3.addWidget(self.btn_test_clear)
        row3.addStretch(1)
        cl.addLayout(row3)

        self.lbl_test_banner = QLabel("")
        self.lbl_test_banner.setProperty("role", "codeHint")
        self.lbl_test_banner.setWordWrap(True)
        cl.addWidget(self.lbl_test_banner)

        self.lbl_test_current = hint_label("当前测试模式：未开启")
        cl.addWidget(self.lbl_test_current)
        return card

    # ---------------- 测试模式：读取/展示 ----------------
    def showEvent(self, event) -> None:  # noqa: N802 - Qt 事件名
        super().showEvent(event)
        # 从会话页/其它页返回首页时，重新读取存储的测试模式状态，保持前后端一致
        self.refresh_test_mode()
        self._preview_runtime_status()
        self._maybe_refresh_probe()

    def refresh_test_mode(self) -> None:
        """从 settings 重新读取测试模式并同步卡片控件（不写库）。"""
        self._updating_test_ui = True
        try:
            cfg = settings.current_test_mode()
            uids = list(cfg.get("uids") or [])
            self._stored_test_uids = uids
            self._stored_test_label = str(cfg.get("label") or "")
            self._stored_test_enabled = bool(cfg.get("enabled"))
            self.cb_test_mode.setChecked(bool(cfg.get("enabled")))
            self._apply_uids_to_ui(uids)
        except Exception as exc:  # noqa: BLE001 - 读取失败保持可用
            self.lbl_test_current.setText(f"读取测试模式失败：{type(exc).__name__}: {exc}")
        finally:
            self._updating_test_ui = False
        self._refresh_test_banner()

    def _apply_uids_to_ui(self, uids: list[str]) -> None:
        """把给定 UID 列表同步到下拉/手填控件（调用方负责 _updating_test_ui 保护）。"""
        self._refresh_test_uid_choices(preserve=uids)
        if len(uids) == 1:
            self.le_test_uid.clear()
        else:
            self.le_test_uid.setText(",".join(uids))

    def _refresh_test_uid_choices(self, preserve: list[str] | None = None) -> None:
        """从 Store 当前已存会话列表重建下拉（保留当前/已存储的单选 UID）。"""
        if isinstance(preserve, bool):  # Qt clicked(bool) 误传保护
            preserve = None
        current = str(self.cb_test_uid.currentData() or "") if self.cb_test_uid.count() else ""
        if preserve is not None:
            wanted = list(preserve)
        else:
            manual = settings.parse_uid_list(self.le_test_uid.text())
            wanted = manual if manual else ([current] if current else [])
        prev_updating = self._updating_test_ui
        self._updating_test_ui = True
        try:
            self.cb_test_uid.clear()
            self.cb_test_uid.addItem("（不指定，使用右侧手填 UID）", "")
            convs: list[dict[str, Any]] = []
            try:
                convs = store_mod.get().list_chat_uids(limit=500) or []
            except Exception as exc:  # noqa: BLE001 - 读取失败不崩
                logger.warning("[GUI] 读取会话列表失败: {}", exc)
            seen: set[str] = set()
            for c in convs:
                uid = str(c.get("uid") or "").strip()
                if not uid or uid in seen:
                    continue
                seen.add(uid)
                self.cb_test_uid.addItem(f"{uid}  ·  {c.get('msg_count', 0)} 条消息", uid)
            for uid in wanted:
                if uid and uid not in seen:
                    self.cb_test_uid.addItem(f"{uid}  ·  （暂无已存消息）", uid)
                    seen.add(uid)
            if len(wanted) == 1:
                idx = self.cb_test_uid.findData(wanted[0])
                self.cb_test_uid.setCurrentIndex(idx if idx >= 0 else 0)
            elif preserve is not None:
                self.cb_test_uid.setCurrentIndex(0)
            else:
                idx = self.cb_test_uid.findData(str(current or ""))
                self.cb_test_uid.setCurrentIndex(idx if idx > 0 else 0)
        finally:
            self._updating_test_ui = prev_updating

    def _on_test_uid_combo_changed(self, *_args) -> None:
        if self._updating_test_ui:
            return
        if self.cb_test_uid.currentData():
            # 选了具体会话 → 清空手填，避免两处冲突（手填优先）
            prev_updating = self._updating_test_ui
            self._updating_test_ui = True
            try:
                self.le_test_uid.clear()
            finally:
                self._updating_test_ui = prev_updating
        self._refresh_test_banner()

    def _on_test_mode_toggled(self, _checked: bool) -> None:
        self._refresh_test_banner()

    def _form_test_uids(self) -> list[str]:
        manual = settings.parse_uid_list(self.le_test_uid.text())
        if manual:
            return manual
        data = self.cb_test_uid.currentData()
        return settings.parse_uid_list(str(data or ""))

    def _refresh_test_banner(self, *_args) -> None:
        if self._updating_test_ui:
            return
        enabled = self.cb_test_mode.isChecked()
        uids = self._form_test_uids()
        stored_same = (
            enabled == self._stored_test_enabled and list(uids) == list(self._stored_test_uids)
        )
        if not enabled:
            self.lbl_test_banner.setText("ℹ " + TEST_MODE_HINT_OFF)
            if self._stored_test_uids:
                stored = f"已保存测试会话：{', '.join(self._stored_test_uids)}（未生效，测试模式关闭）"
            else:
                stored = "当前测试模式：未开启"
            dirty = "" if stored_same else " ｜ 有未保存改动，点保存后生效"
            self.lbl_test_current.setText(stored + dirty)
            return
        if not uids:
            self.lbl_test_banner.setText("⚠ " + TEST_MODE_HINT_ON_EMPTY)
            self.lbl_test_current.setText("当前测试模式：未指定测试会话（保存将不生效/全部静默）")
            return
        # 与已保存的一致时沿用已存标签，否则按表单给出临时标签
        same = stored_same and self._stored_test_label
        who = self._stored_test_label if same else _label_for_uids(uids)
        self.lbl_test_banner.setText("⚠ " + TEST_MODE_HINT_ON_FMT.format(who=who))
        dirty = "" if same else " ｜ 有未保存改动，点保存后生效"
        self.lbl_test_current.setText(
            f"当前测试模式：{'已开启' if enabled else '未开启'} ｜ 测试会话 UID：{', '.join(uids)} ｜ 标签：{who}{dirty}"
        )

    # ---------------- 测试模式：保存/清除 ----------------
    def _save_test_mode(self) -> None:
        enabled = self.cb_test_mode.isChecked()
        uids = self._form_test_uids()
        if enabled and not uids:
            QMessageBox.warning(
                self, "测试模式",
                "开启测试模式前，请先从已存会话选择一个 UID，或在右侧手填至少一个测试会话 UID。",
            )
            return
        if not uids:
            # 关闭状态下未重新选择时保留已保存的 UID 列表，避免误清空
            uids = list(self._stored_test_uids)
        stored_uids = list(self._stored_test_uids)
        if uids == stored_uids and self._stored_test_label:
            label = self._stored_test_label
        else:
            label = _label_for_uids(uids)
        settings.set("bot.test_mode", "true" if enabled else "false")
        settings.set("bot.test_mode_uids", ",".join(uids))
        settings.set("bot.test_mode_label", label)
        self._stored_test_uids = uids
        self._stored_test_label = label
        self._stored_test_enabled = enabled
        self._updating_test_ui = True
        try:
            self._apply_uids_to_ui(uids)
        finally:
            self._updating_test_ui = False
        self._refresh_test_banner()
        if enabled:
            msg = f"测试模式已保存并开启：仅回复会话 {label or ', '.join(uids)}，其他真实客户全部静默。"
        else:
            msg = "测试模式已保存为关闭：机器人恢复处理全部会话（测试会话 UID 已保留，便于下次开启）。"
        QMessageBox.information(self, "测试模式", msg)
        logger.info("[GUI] 测试模式已保存 enabled={} uids={}", enabled, uids)

    def _clear_test_mode(self) -> None:
        ret = QMessageBox.question(
            self, "清除测试模式",
            "确定清除测试模式吗？\n\n将关闭测试模式并清空测试会话 UID 与标签，机器人恢复按正常规则处理所有会话。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        settings.set("bot.test_mode", "false")
        settings.set("bot.test_mode_uids", "")
        settings.set("bot.test_mode_label", "")
        self._stored_test_uids = []
        self._stored_test_label = ""
        self._stored_test_enabled = False
        self._updating_test_ui = True
        try:
            self.cb_test_mode.setChecked(False)
            self.le_test_uid.clear()
            self._apply_uids_to_ui([])
        finally:
            self._updating_test_ui = False
        self._refresh_test_banner()
        QMessageBox.information(self, "测试模式", "已清除测试模式：默认关闭，机器人恢复处理全部会话。")
        logger.info("[GUI] 测试模式已清除")

    # ---------------- 运行目标 / 工作流只读状态 ----------------
    def _preview_runtime_status(self) -> None:
        """显式 web / client_import 模式的解析结果不依赖探测，先用后端纯函数立即展示。"""
        try:
            mode = (settings.get("app.target_mode", "web") or "web").strip().lower()
        except Exception:  # noqa: BLE001
            mode = "web"
        if mode not in ("web", "client_import"):
            return
        try:
            from runtime import targets as targets_mod

            dec = targets_mod.decide_target_mode(mode, probe={"client": {}})
        except Exception:  # noqa: BLE001
            return
        cached = self._last_probe_result if isinstance(self._last_probe_result, dict) else {}
        client = cached.get("client") if cached.get("requested_mode") == mode else {}
        self._refresh_runtime_status({
            "requested_mode": mode,
            "resolved_mode": dec.resolved_mode,
            "decision": dec.to_dict(),
            "client": client if isinstance(client, dict) else {},
        })

    def _maybe_refresh_probe(self) -> None:
        if self._probe_thread is not None and self._probe_thread.is_alive():
            return
        self._probe_done = False
        sig = self._probe_signals

        def _work() -> None:
            try:
                from runtime import targets as targets_mod

                result = targets_mod.probe_targets(timeout=self.PROBE_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001
                sig.failed.emit(f"{type(exc).__name__}: {exc}")
                return
            sig.finished.emit(result)

        th = threading.Thread(target=_work, name="pddbot-home-probe", daemon=True)
        self._probe_thread = th
        th.start()

    def _refresh_runtime_status(self, result: Any | None, error: str = "") -> None:
        try:
            mode = (settings.get("app.target_mode", "web") or "web").strip().lower()
        except Exception:  # noqa: BLE001
            mode = "web"
        mode_cn = TARGET_MODE_CN.get(mode, mode)
        wf_parts: list[str] = []
        try:
            wf_parts.append("快通道" + ("开" if settings.get_bool("workflow.fastlane_enabled", True) else "关"))
            wf_parts.append("边界仲裁" + ("开" if settings.get_bool("workflow.arbiter_llm_enabled", True) else "关"))
            wf_parts.append("输出校验" + ("开" if settings.get_bool("workflow.output_guard_enabled", True) else "关"))
        except Exception:  # noqa: BLE001
            pass
        wf_text = " · ".join(wf_parts) if wf_parts else "—"
        if error:
            self.lbl_runtime_status.setText(
                f"运行目标：{mode_cn}（{mode}）｜探测失败：{error} ｜ 工作流：{wf_text}"
            )
            return
        if not isinstance(result, dict):
            self.lbl_runtime_status.setText(
                f"运行目标：{mode_cn}（{mode}）｜探测中… ｜ 工作流：{wf_text}"
            )
            return
        decision = result.get("decision") if isinstance(result.get("decision"), dict) else {}
        resolved = result.get("resolved_mode") or "—"
        client = result.get("client") if isinstance(result.get("client"), dict) else {}
        if decision.get("ok", True):
            dec_text = f"解析为 {resolved}" + ("（已回退网页版）" if decision.get("fallback_used") else "")
            if resolved == "client_import":
                dec_text += "，仅导入、不发送"
        else:
            dec_text = "需配置或切换（当前模式不可用）"
        cdp_text = "客户端 CDP 可用" if client.get("cdp_target_found") else "客户端 CDP 不可用（仅 client_import 可导入）"
        self.lbl_runtime_status.setText(
            f"运行目标：{mode_cn}（{mode}）→ {dec_text} ｜ {cdp_text} ｜ 工作流：{wf_text}"
        )

    def _on_probe_result(self, result: Any) -> None:
        self._probe_done = True
        self._last_probe_result = result
        self._refresh_runtime_status(result)

    def _on_probe_error(self, message: str) -> None:
        self._probe_done = True
        self._refresh_runtime_status(None, message)

    def wait_for_probe(self, timeout_ms: int = 10000) -> bool:
        """处理事件循环直到后台探测结束（测试用）。"""
        from PySide6.QtWidgets import QApplication

        deadline = time.time() + max(0.1, timeout_ms / 1000.0)
        app = QApplication.instance()
        while time.time() < deadline:
            if app is not None:
                app.processEvents()
            if self._probe_thread is None or not self._probe_thread.is_alive():
                if app is not None:
                    app.processEvents()
                break
            time.sleep(0.02)
        return self._probe_done

    # ---------------- 旧行为（保持） ----------------
    # 首页大按钮语义色：启动=主色蓝，停止/取消=危险红（均由全局 QSS 渲染）
    START_VARIANT = "primary"
    STOP_VARIANT = "danger"

    def _on_btn_click(self) -> None:
        if self.main_window.bot_state in ("stopped",):
            mode = self.cb_login_mode.currentData()
            force_relogin = (mode == "fresh")
            self.main_window.request_start_bot(force_relogin=force_relogin)
        elif self.main_window.bot_state in ("running", "awaiting_login"):
            self.main_window.request_stop_bot()

    def _refresh_login_hint(self) -> None:
        """根据当前选项 + storage_state.json 是否存在,刷新下方提示文案。"""
        mode = self.cb_login_mode.currentData()
        has_state = settings.storage_state_path().exists()
        if mode == "fresh":
            self.lbl_login_hint.setText(
                "启动后浏览器会跳到登录页,请用手机扫码;扫完会自动保存,"
                "下次切回「使用上次扫码的登录态」就能免扫码。"
            )
        else:
            if has_state:
                self.lbl_login_hint.setText(
                    "将复用 storage_state.json 里的 cookies 直接进入聊天页;"
                    "若已过期,会自动跳到登录页等扫码。"
                )
            else:
                self.lbl_login_hint.setText(
                    "⚠️ 还没有保存过登录态,启动后仍需扫码;"
                    "建议直接选「重新扫码登录」更省事。"
                )

    def _on_state(self, state: str) -> None:
        if state == "stopped":
            self.btn.setText("▶  启动机器人")
            set_variant(self.btn, self.START_VARIANT)
            self.btn.setEnabled(True)
            self.cb_login_mode.setEnabled(True)
            self.btn_clear_login.setEnabled(True)
            self.lbl_status.setText("点击上方按钮启动机器人")
            self.lbl_browser.setText("未启动")
            self._refresh_login_hint()
        elif state == "starting":
            self.btn.setText("启动中…")
            self.btn.setEnabled(False)
            self.cb_login_mode.setEnabled(False)
            self.btn_clear_login.setEnabled(False)
            self.lbl_status.setText("正在启动浏览器、加载登录态…")
            self.lbl_browser.setText("启动中")
        elif state == "awaiting_login":
            self.btn.setText("■  取消(关闭浏览器)")
            set_variant(self.btn, self.STOP_VARIANT)
            self.btn.setEnabled(True)
            self.cb_login_mode.setEnabled(False)
            self.lbl_status.setText(
                "🟡 等你在浏览器里手机扫码登录…扫完会自动保存,机器人接着进入聊天页。"
            )
            self.lbl_browser.setText("等待扫码")
        elif state == "running":
            self.btn.setText("■  停止机器人")
            set_variant(self.btn, self.STOP_VARIANT)
            self.btn.setEnabled(True)
            self.cb_login_mode.setEnabled(False)
            dry = settings.get_bool("bot.dry_run", False)
            extra = "  (DRY_RUN 干跑)" if dry else ""
            self.lbl_status.setText("机器人运行中,按 GUI 配置自动接待客户" + extra)
            self.lbl_browser.setText("运行中" + (" / DRY_RUN" if dry else ""))
        elif state == "stopping":
            self.btn.setText("停止中…")
            self.btn.setEnabled(False)
            self.lbl_status.setText("正在关闭浏览器…")
            self.lbl_browser.setText("关闭中")

    def refresh_stats(self) -> None:
        try:
            s = store_mod.get().stats_today()
        except Exception:
            return
        self.lbl_today.setText(str(s.get("replies_today", 0)))
        self.lbl_escalate.setText(str(s.get("escalates_today", 0)))
        self.lbl_uids.setText(str(s.get("active_uids_24h", 0)))

    def _on_clear_login(self) -> None:
        """删掉 storage_state.json,下次启动会自动重新登录。"""
        if self.main_window.bot_state != "stopped":
            QMessageBox.information(
                self, "清除登录态",
                "请先停止 Bot 再清除登录态。",
            )
            return
        path = settings.storage_state_path()
        if not path.exists():
            QMessageBox.information(
                self, "清除登录态",
                f"未找到 {path.name},无需清除。下次启动会自动跳到登录页。",
            )
            self._refresh_login_hint()
            return
        ret = QMessageBox.question(
            self, "确认清除",
            f"确定要删除 {path.name} 吗?\n\n下次启动会重新跳到登录页,需要再次扫码。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        try:
            path.unlink()
            QMessageBox.information(self, "清除登录态", "✅ 已删除")
        except Exception as e:
            QMessageBox.warning(self, "清除登录态", f"❌ 删除失败:{e}")
        # 切到"重新登录"模式,免得用户再去切
        self.cb_login_mode.setCurrentIndex(1)
        self._refresh_login_hint()

    def _on_save_login(self) -> None:
        """把当前浏览器登录态主动写回磁盘。"""
        worker = getattr(self.main_window, "_bot_worker", None)
        if worker is None or not worker.isRunning():
            QMessageBox.information(
                self,
                "保存登录态",
                "Bot 未运行,无法保存。请先启动 Bot 并完成扫码,再点保存。",
            )
            return

        # 一次性连接 save_done,出结果就提示
        def _on_done(ok: bool) -> None:
            try:
                worker.save_done.disconnect(_on_done)
            except Exception:
                pass
            if ok:
                QMessageBox.information(
                    self, "保存登录态",
                    "✅ 登录态已保存到 storage_state.json,下次启动免扫码"
                )
            else:
                QMessageBox.warning(
                    self, "保存登录态",
                    "❌ 保存失败,详情见日志页"
                )

        worker.save_done.connect(_on_done)
        ok = self.main_window.request_save_storage_state()
        if not ok:
            try:
                worker.save_done.disconnect(_on_done)
            except Exception:
                pass
