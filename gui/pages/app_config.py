"""应用级配置：双端运行目标（网页版 / PddWorkbench 客户端）+ 页面 URL + UID 白名单

- 旧 URL / 白名单配置保持不变（key 不变，保存时同样经 settings.validate_app_settings 校验）。
- 新增 target 配置：app.target_mode / app.workbench_cdp_endpoint / app.workbench_path /
  app.workbench_user_data_dir / app.workbench_cdp_timeout_ms（默认 web 保持旧行为）。
- 只读「双端能力探测」卡：后台线程调用 runtime.targets.probe_targets(timeout=短超时)，
  不附着、不控制客户端、不展示密钥/隐私；static_clue 端点明确标注「未在线验证」。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from loguru import logger
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import config
from core import settings
from gui.theme import enforce_button_heights, hint_label, page_title, subtitle_label

TARGET_MODE_LABELS: list[tuple[str, str]] = [
    ("auto", "auto — 自动（客户端 CDP 可用则用，否则网页版）"),
    ("web", "web — 网页版（Playwright 启动浏览器，默认）"),
    ("client_cdp", "client_cdp — 附着已开启调试端口的客户端（不可用不静默回退）"),
    ("client_import", "client_import — 客户端仅导入归档（不发送）"),
]

PROBE_NOTE = (
    "当前 PddWorkbench 客户端默认无法开启 CDP（只读核验无调试端口），仅 client_import 可用（只导入、不自动发送）；"
    "显式 client_cdp 不可用时不会静默切 web。"
)


class _ProbeSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


def _yn(value: Any) -> str:
    if value is True:
        return "是"
    if value is False:
        return "否"
    return "未知"


def _caps(c: Any) -> str:
    if not isinstance(c, dict):
        return "—"
    return (
        f"可观察={'是' if c.get('can_observe_chat') else '否'}"
        f" / 可发送={'是' if c.get('can_send') else '否'}"
        f" / 可导入={'是' if c.get('can_import') else '否'}"
    )


def format_probe_report(result: Any) -> str:
    """把 probe_targets() 结果渲染成只读文本（只取白名单字段，不输出 URL 查询串/凭据/隐私）。"""
    if not isinstance(result, dict):
        return "探测结果格式异常（非 dict），未展示任何字段。"
    web = result.get("web") if isinstance(result.get("web"), dict) else {}
    client = result.get("client") if isinstance(result.get("client"), dict) else {}
    caps = result.get("capabilities") if isinstance(result.get("capabilities"), dict) else {}
    decision = result.get("decision") if isinstance(result.get("decision"), dict) else {}
    lines: list[str] = []
    lines.append("【双端能力探测 · 只读】不附着页面、不控制客户端、不改工作台文件")
    lines.append(
        f"请求模式：{result.get('requested_mode') or '—'} ｜ 解析结果（resolved_mode）："
        f"{result.get('resolved_mode') or '—（需配置或切换）'} ｜ 回退 web：{_yn(bool(decision.get('fallback_used')))}"
    )
    if decision:
        lines.append(
            f"决策：{'可用' if decision.get('ok', True) else '不可用'} ｜ 依据：{decision.get('reason') or '—'}"
        )
        for step in (decision.get("trace") or [])[:6]:
            lines.append(f"  · {step}")
    lines.append(
        f"[web] 已安装={_yn(web.get('installed'))} 运行={_yn(web.get('running'))} ｜ {_caps(web.get('capabilities'))}"
        f" ｜ 渠道={web.get('channel') or '—'}"
    )
    lines.append(
        f"[client] 已安装={_yn(client.get('installed'))} 运行={_yn(client.get('running'))} ｜ "
        f"CDP 端点={client.get('cdp_endpoint') or client.get('cdp_endpoint_raw') or '—'} ｜ "
        f"CDP 可达={_yn(client.get('cdp_reachable'))} 目标页找到={_yn(client.get('cdp_target_found'))}"
        f"（类型 {client.get('cdp_target_kind') or '—'}）"
    )
    lines.append(
        "[client] 能力："
        + _caps((caps.get("client_cdp") if isinstance(caps.get("client_cdp"), dict) else None))
        + " ｜ 支持模式："
        + "、".join(client.get("supported_modes") or [])
    )
    lines.append(
        "[client_import] 能力："
        + _caps((caps.get("client_import") if isinstance(caps.get("client_import"), dict) else None))
        + "（仅导入已授权聊天/知识归档，不建立可发送页面）"
    )
    cdp_err = str(client.get("cdp_error") or "").strip()
    if cdp_err:
        lines.append(f"CDP 探测提示：{cdp_err}")
    hint = str(client.get("fallback_hint") or result.get("fallback_hint") or "").strip()
    if hint:
        lines.append(f"提示：{hint}")
    lines.append(f"说明：{PROBE_NOTE}")
    return "\n".join(lines)


def format_endpoints_report(summary: Any) -> str:
    """渲染 runtime.endpoints.registry_summary() 的只读端点登记（明确标注 static_clue 未在线验证）。"""
    if not isinstance(summary, dict):
        return "端点登记不可用。"
    items = summary.get("endpoints") or []
    lines = ["【关键 endpoint 登记】来自 runtime.endpoints.registry_summary；static_clue = 本地静态线索，未在线验证"]
    for e in items:
        if not isinstance(e, dict):
            continue
        src = "static_clue（未在线验证）" if e.get("source") == "static_clue" else "config 默认入口"
        lines.append(
            f"· {e.get('label') or e.get('key')} [{e.get('surface')}/{e.get('kind')}] "
            f"{e.get('url') or e.get('path')} ｜ {src}"
        )
    lines.append(
        f"计数：{summary.get('count', len(items))} 个端点，其中 static_clue {summary.get('static_clue_count', 0)} 个。"
        + str(summary.get("disclaimer") or "")
    )
    return "\n".join(lines)


class AppConfigPage(QWidget):
    PROBE_TIMEOUT_S = 0.6

    def __init__(self, main_window) -> None:
        super().__init__()
        self.main_window = main_window
        self._probe_thread: threading.Thread | None = None
        self._probe_done = False
        self._probe_signals = _ProbeSignals(self)
        self._probe_signals.finished.connect(self._on_probe_result)
        self._probe_signals.failed.connect(self._on_probe_error)
        self._build()
        self._load()
        # 打开应用页即异步做一次只读探测（不阻塞 GUI）；也可点「刷新探测」重跑
        self.refresh_probe()

    # ---------------- UI ----------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        root.addWidget(page_title("应用与运行目标"))
        root.addWidget(subtitle_label(
            "配置网页版 / 拼多多工作台客户端双端运行目标、页面 URL 与 UID 白名单；"
            "默认 target_mode=web 保持旧行为。以下项保存在数据库 settings 表，优先级高于 .env。"
            f"登录态路径、抓包目录见左侧「设置」。项目根: {config.ROOT}"
        ))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setSpacing(14)

        # ---- 双端运行目标 ----
        g_target = QGroupBox("双端运行目标（网页版 / PddWorkbench 客户端）")
        f_target = QFormLayout(g_target)
        self.cb_target_mode = QComboBox()
        self.cb_target_mode.setMinimumHeight(36)
        for value, text in TARGET_MODE_LABELS:
            self.cb_target_mode.addItem(text, value)
        self.le_cdp_endpoint = QLineEdit()
        self.le_cdp_endpoint.setPlaceholderText("默认: http://127.0.0.1:9222（仅 http://host:port 或 host:port）")
        self.le_workbench_path = QLineEdit()
        self.le_workbench_path.setPlaceholderText("可空 = 自动探测 PddWorkbench.exe；或填 PddWorkbench.exe 完整路径")
        self.le_workbench_udir = QLineEdit()
        self.le_workbench_udir.setPlaceholderText("可空 = 默认 CEF 用户数据目录；仅只读探测 DevToolsActivePort，不写工作台目录")
        self.sp_cdp_timeout = QSpinBox()
        self.sp_cdp_timeout.setRange(1000, 120000)
        self.sp_cdp_timeout.setSingleStep(500)
        self.sp_cdp_timeout.setSuffix(" ms")
        self.sp_cdp_timeout.setMinimumHeight(36)
        self.sp_cdp_timeout.setMaximumWidth(180)
        f_target.addRow("运行目标 app.target_mode", self.cb_target_mode)
        f_target.addRow("客户端 CDP 端点 app.workbench_cdp_endpoint", self.le_cdp_endpoint)
        f_target.addRow("工作台程序路径 app.workbench_path", self.le_workbench_path)
        f_target.addRow("客户端用户数据目录 app.workbench_user_data_dir", self.le_workbench_udir)
        f_target.addRow("CDP 附着超时 app.workbench_cdp_timeout_ms", self.sp_cdp_timeout)
        lay.addWidget(g_target)

        # ---- 双端能力探测（只读） ----
        g_probe = QGroupBox("双端能力探测（只读）")
        v_probe = QVBoxLayout(g_probe)
        note = QLabel(PROBE_NOTE)
        note.setProperty("role", "codeHint")
        note.setWordWrap(True)
        v_probe.addWidget(note)
        row = QHBoxLayout()
        self.lbl_probe_status = hint_label("尚未探测")
        self.btn_probe_refresh = QPushButton("🔄 刷新探测（只读）")
        self.btn_probe_refresh.clicked.connect(self.refresh_probe)
        row.addWidget(self.lbl_probe_status, 1)
        row.addWidget(self.btn_probe_refresh)
        v_probe.addLayout(row)
        self.te_probe = QTextEdit()
        self.te_probe.setObjectName("consoleOutput")
        self.te_probe.setReadOnly(True)
        self.te_probe.setProperty("mono", "true")
        self.te_probe.setMinimumHeight(250)
        self.te_probe.setPlainText("探测中…（后台只读探测，短超时；不附着、不发送）")
        v_probe.addWidget(self.te_probe)
        self.lbl_probe_updated = hint_label("")
        v_probe.addWidget(self.lbl_probe_updated)
        lay.addWidget(g_probe)

        # ---- 关键 endpoint 线索（只读） ----
        g_ep = QGroupBox("关键 endpoint 登记（只读）")
        v_ep = QVBoxLayout(g_ep)
        self.te_endpoints = QTextEdit()
        self.te_endpoints.setObjectName("consoleOutput")
        self.te_endpoints.setReadOnly(True)
        self.te_endpoints.setProperty("mono", "true")
        self.te_endpoints.setMinimumHeight(170)
        self.te_endpoints.setPlainText("读取端点登记中…")
        v_ep.addWidget(self.te_endpoints)
        lay.addWidget(g_ep)

        # ---- 旧 URL 配置（key 不变） ----
        g_url = QGroupBox("页面 URL（旧配置保留；留空使用内置默认）")
        f_url = QFormLayout(g_url)
        self.le_chat = QLineEdit()
        self.le_chat.setPlaceholderText(f"默认: {config.CHAT_URL}")
        self.le_login = QLineEdit()
        self.le_login.setPlaceholderText(f"默认: {config.LOGIN_URL}")
        self.le_redeem = QLineEdit()
        self.le_redeem.setPlaceholderText(f"默认: {config.REDEEM_PAGE_URL}")
        self.le_order_api = QLineEdit()
        self.le_order_api.setPlaceholderText(f"默认: {config.ORDER_LIST_API}")
        f_url.addRow("聊天页 app.chat_url", self.le_chat)
        f_url.addRow("登录页 app.login_url", self.le_login)
        f_url.addRow("旧兼容·核销页 app.redeem_page_url", self.le_redeem)
        f_url.addRow("订单接口 app.order_list_api", self.le_order_api)
        lay.addWidget(g_url)

        g_bot = QGroupBox("Bot 其它（旧配置保留）")
        f_bot = QFormLayout(g_bot)
        self.te_whitelist = QTextEdit()
        self.te_whitelist.setPlaceholderText(
            "仅处理这些买家 uid，逗号或换行分隔；留空=不限制（测试模式另有 bot.test_mode_uids 硬门禁）"
        )
        self.te_whitelist.setMaximumHeight(72)
        f_bot.addRow("UID 白名单 bot.whitelist_uids", self.te_whitelist)
        lay.addWidget(g_bot)

        lay.addStretch()
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

        bar = QHBoxLayout()
        self.btn_save = QPushButton("💾 保存")
        self.btn_save.setProperty("variant", "primary")
        self.btn_reload = QPushButton("↺ 重新载入")
        self.btn_open_root = QPushButton("📂 打开项目目录")
        bar.addWidget(self.btn_save)
        bar.addWidget(self.btn_reload)
        bar.addWidget(self.btn_open_root)
        bar.addStretch()
        root.addLayout(bar)

        self.btn_save.clicked.connect(self._save)
        self.btn_reload.clicked.connect(self._load)
        self.btn_open_root.clicked.connect(self._open_root)
        enforce_button_heights(self)

    # ---------------- 保存 / 载入 ----------------
    def _load(self) -> None:
        self.le_chat.setText(settings.get("app.chat_url", ""))
        self.le_login.setText(settings.get("app.login_url", ""))
        self.le_redeem.setText(settings.get("app.redeem_page_url", ""))
        self.le_order_api.setText(settings.get("app.order_list_api", ""))
        wl = settings.get("bot.whitelist_uids", "")
        self.te_whitelist.setPlainText(wl.replace(",", "\n") if wl else "")

        mode = (settings.get("app.target_mode", "web") or "web").strip().lower()
        idx = self.cb_target_mode.findData(mode)
        self.cb_target_mode.setCurrentIndex(idx if idx >= 0 else self.cb_target_mode.findData("web"))
        self.le_cdp_endpoint.setText(settings.get("app.workbench_cdp_endpoint", "") or "")
        self.le_workbench_path.setText(settings.get("app.workbench_path", "") or "")
        self.le_workbench_udir.setText(settings.get("app.workbench_user_data_dir", "") or "")
        try:
            timeout = int(settings.get("app.workbench_cdp_timeout_ms", "10000") or "10000")
        except (TypeError, ValueError):
            timeout = 10000
        self.sp_cdp_timeout.setValue(max(1000, min(120000, timeout)))
        self._load_endpoints()
        logger.info("[GUI] 应用配置已载入")

    def _load_endpoints(self) -> None:
        try:
            from runtime import endpoints as endpoints_mod

            summary = endpoints_mod.registry_summary()
            self.te_endpoints.setPlainText(format_endpoints_report(summary))
        except Exception as exc:  # noqa: BLE001 - 可读错误，不崩 GUI
            self.te_endpoints.setPlainText(f"读取端点登记失败：{type(exc).__name__}: {exc}")

    def _collect_overrides(self) -> dict[str, str]:
        return {
            "app.chat_url": self.le_chat.text().strip(),
            "app.login_url": self.le_login.text().strip(),
            "app.redeem_page_url": self.le_redeem.text().strip(),
            "app.order_list_api": self.le_order_api.text().strip(),
            "app.target_mode": str(self.cb_target_mode.currentData() or "web"),
            "app.workbench_cdp_endpoint": self.le_cdp_endpoint.text().strip(),
            "app.workbench_path": self.le_workbench_path.text().strip(),
            "app.workbench_user_data_dir": self.le_workbench_udir.text().strip(),
            "app.workbench_cdp_timeout_ms": str(int(self.sp_cdp_timeout.value())),
        }

    def _save(self) -> None:
        # 先整体校验（复用 core.settings.validate_app_settings），通过后再写任何 key
        try:
            normalized = settings.validate_app_settings(self._collect_overrides())
        except ValueError as exc:
            QMessageBox.warning(self, "校验未通过", str(exc))
            return
        for key, value in normalized.items():
            settings.set(key, value)
        raw = self.te_whitelist.toPlainText()
        parts = [p.strip() for p in raw.replace(",", "\n").split() if p.strip()]
        settings.set("bot.whitelist_uids", ",".join(parts))
        QMessageBox.information(self, "已保存", "应用配置已写入 settings 表（新会话生效）。")
        logger.info("[GUI] 应用配置已保存")

    def _open_root(self) -> None:
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(config.ROOT)))

    # ---------------- 只读能力探测（后台线程） ----------------
    def refresh_probe(self) -> None:
        """启动后台只读探测；已有探测在跑则忽略。"""
        if self._probe_thread is not None and self._probe_thread.is_alive():
            return
        self._probe_done = False
        self.btn_probe_refresh.setEnabled(False)
        self.lbl_probe_status.setText("探测中…（只读，短超时）")
        sig = self._probe_signals

        def _work() -> None:
            try:
                from runtime import targets as targets_mod

                result = targets_mod.probe_targets(timeout=self.PROBE_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001
                sig.failed.emit(f"{type(exc).__name__}: {exc}")
                return
            sig.finished.emit(result)

        th = threading.Thread(target=_work, name="pddbot-app-probe", daemon=True)
        self._probe_thread = th
        th.start()

    def _on_probe_result(self, result: Any) -> None:
        self._probe_done = True
        self.btn_probe_refresh.setEnabled(True)
        self.te_probe.setPlainText(format_probe_report(result))
        self.lbl_probe_status.setText("探测完成（只读结果如下）")
        self.lbl_probe_updated.setText("最近探测：" + time.strftime("%Y-%m-%d %H:%M:%S"))
        self._load_endpoints()

    def _on_probe_error(self, message: str) -> None:
        self._probe_done = True
        self.btn_probe_refresh.setEnabled(True)
        self.te_probe.setPlainText(f"探测失败（只读探测异常，不影响配置保存）：{message}")
        self.lbl_probe_status.setText("探测失败")

    def wait_for_probe(self, timeout_ms: int = 12000) -> bool:
        """处理事件循环直到后台探测结束（测试用）。返回后台线程是否已结束。"""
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

    def shutdown(self) -> None:
        th = self._probe_thread
        if th is not None and th.is_alive():
            th.join(timeout=3.0)
