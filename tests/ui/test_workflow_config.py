"""task-10 工作流/双端/测试会话 GUI 自动化自测 + 截图取证（独立脚本，不依赖 pytest）。

运行（项目根目录）::

    .venv\\Scripts\\python.exe tests\\ui\\test_workflow_config.py

覆盖：
1. 隔离：临时 DB（scripts.ui_preview._isolate_data_dir）；真实 db/pddbot.db 全程只读校验（前后 SHA-256 一致）。
2. 阶段页：旧 5 个 stage 卡片/模式/模板/预览/恢复默认按钮保留；新工作流配置读写真实 workflow.* key；
   保存→重载→新实例回读；HH:MM / 时区 / 非工作时段文案非法输入被拒且不落库；链路/工具计划摘要来自真实后端。
3. 应用页：旧 URL/白名单保留；target 配置保存/校验；能力探测卡（后台线程，只读）与 static_clue 端点登记。
4. 首页：测试模式默认关闭；下拉选 UID / 手填 UID 保存/重载/关闭/清除；警示条开启/关闭文案；
   运行目标只读状态。
5. 会话页：旧列表/搜索/刷新/详情可用；选中会话→确认→设为唯一测试会话并开启；No/未选中路径不写库；
   与首页状态一致；取消测试模式。
6. 去网盘默认化文案扫描（4 页可见文案不得出现 百度网盘/网盘/卡券/资料库/未核销）。
7. 截图保存至 tests/ui/workflow_config_evidence/（PNG 清晰可读；供 read_image 目检）。
"""
from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
UI_DIR = ROOT / "tests" / "ui"
EVIDENCE = UI_DIR / "workflow_config_evidence"

PASS = 0
FAIL = 0
LINES: list[str] = []


def log(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def check(cond: bool, name: str, detail: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        log(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        log(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))
    return bool(cond)


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def collect_page_texts(page) -> list[str]:
    """收集一页所有可见/静态文案（控件文本、占位符、下拉项、标签页标题、只读输出）。"""
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QTabWidget,
        QTextEdit,
    )

    texts: list[str] = []
    for w in page.findChildren(QLabel):
        texts.append(w.text() or "")
    for w in page.findChildren(QAbstractButton):
        texts.append(w.text() or "")
    for w in page.findChildren(QGroupBox):
        texts.append(w.title() or "")
    for w in page.findChildren(QLineEdit):
        texts.append(w.placeholderText() or "")
        texts.append(w.text() or "")
    for w in page.findChildren(QTextEdit):
        texts.append(w.placeholderText() or "")
        texts.append(w.toPlainText() or "")
    for w in page.findChildren(QPlainTextEdit):
        texts.append(w.placeholderText() or "")
        texts.append(w.toPlainText() or "")
    for w in page.findChildren(QComboBox):
        texts.append(" | ".join(w.itemText(i) for i in range(w.count())))
    for w in page.findChildren(QTabWidget):
        texts.append(" | ".join(w.tabText(i) for i in range(w.count())))
    return texts


def main() -> int:  # noqa: C901 - 单脚本顺序取证
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    real_db = ROOT / "db" / "pddbot.db"
    db_before = _sha256_file(real_db)

    log("=" * 78)
    log("pddbot 工作流/双端/测试会话 GUI 自测（tests/ui/test_workflow_config.py）")
    log("=" * 78)

    os.environ.setdefault("QT_QPA_PLATFORM", "windows")
    from scripts import ui_preview as preview

    tmp_dir = preview._isolate_data_dir()

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QScrollArea,
        QTabWidget,
        QTextEdit,
        QWidget,
        QApplication,
    )

    from core import settings as settings_mod
    from core import store as store_mod

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("pddbot")
    app.setOrganizationName("pddbot")
    from gui import theme
    from gui.main_window import MainWindow

    base_style = theme.apply_theme(app)
    app.processEvents()
    log(f"platform={app.platformName()} base_style={base_style} tmp={tmp_dir.name}")

    store = store_mod.get()
    # ---- 合成隔离样例会话（仅测试 uid；不含真实用户数据） ----
    seed_msgs = [
        ("t10-a-1", "demo_uid_alpha", "user", "花椒怎么保存", 1766000000),
        ("t10-a-2", "demo_uid_alpha", "mall_cs", "花椒建议密封阴凉干燥保存", 1766000020),
        ("t10-a-3", "demo_uid_alpha", "user", "产地哪里", 1766000040),
        ("t10-b-1", "demo_uid_beta", "user", "面包保质期多久", 1766000100),
        ("t10-b-2", "demo_uid_beta", "mall_cs", "面包保质期 7 天", 1766000120),
        ("t10-c-1", "demo_uid_gamma", "user", "电器功率多大", 1766000200),
    ]
    for msg_id, uid, role, content, ts in seed_msgs:
        store.upsert_chat_message(msg_id, uid, role, content, ts=ts)

    # ---------------- 消息框替身（不阻塞自动化） ----------------
    MSG: dict = {"info": [], "warn": [], "question": [], "next_question": None}
    orig_information = QMessageBox.information
    orig_warning = QMessageBox.warning
    orig_question = QMessageBox.question

    def fake_info(parent, title, text, *args, **kwargs):
        MSG["info"].append((str(title), str(text)))
        return QMessageBox.Ok

    def fake_warn(parent, title, text, *args, **kwargs):
        MSG["warn"].append((str(title), str(text)))
        return QMessageBox.Ok

    def fake_question(parent, title, text, *args, **kwargs):
        MSG["question"].append((str(title), str(text)))
        ans = MSG["next_question"]
        MSG["next_question"] = None
        return QMessageBox.Yes if ans is None else ans

    QMessageBox.information = fake_info
    QMessageBox.warning = fake_warn
    QMessageBox.question = fake_question

    win = MainWindow()
    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    win.resize(1200, 760)
    win.show()
    QTest.qWait(200)

    def _grab(widget, name: str, wait_ms: int = 160) -> tuple[bool, str]:
        widget.repaint()
        app.processEvents()
        QTest.qWait(wait_ms)
        pix = widget.grab()
        path = EVIDENCE / name
        ok = bool(pix.save(str(path)))
        return ok, f"{path.name} {pix.width()}x{pix.height()}"

    def _show_page(nav_text_part: str, wait_ms: int = 160):
        for i in range(win.nav.count()):
            if nav_text_part in win.nav.item(i).text():
                win.nav.setCurrentRow(i)
                QTest.qWait(wait_ms)
                return win.stack.currentWidget()
        return None

    def _find_store_row(table, uid: str) -> int:
        for r in range(table.rowCount()):
            item = table.item(r, 0)
            if item is not None and item.text() == str(uid):
                return r
        return -1

    stage_page = _show_page("阶段")
    app_page = _show_page("应用")
    home_page = _show_page("首页")
    conv_page = _show_page("会话")

    # ==================================================================
    log("\n[1] 页面结构 / 旧控件保留")
    check(
        set(stage_page.cards.keys()) == {"S0_GREET", "S1_CONSULT", "S2_GUIDE", "S3_REDEEM", "S4_DELIVER"},
        "阶段页保留旧 5 个 stage 卡片",
        ",".join(stage_page.cards.keys()),
    )
    cards_ok = all(
        hasattr(c, "rb_auto") and hasattr(c, "rb_template") and hasattr(c, "btn_use_default")
        and hasattr(c, "te_template") and c.objectName() == "stageCard"
        for c in stage_page.cards.values()
    )
    check(cards_ok, "每张 stage 卡片保留 智能/模板 单选、使用默认模板、模板编辑框（stageCard 对象名）")
    check(
        all(hasattr(stage_page, n) for n in ("btn_save", "btn_reset", "btn_preview"))
        and hasattr(stage_page, "tabs"),
        "阶段页保留 保存全部/重新载入/预览渲染 按钮",
    )
    new_stage_attrs = (
        "flow_label", "cb_fastlane_enabled", "sp_fastlane_min_score", "cb_business_hours_enabled",
        "le_biz_start", "le_biz_end", "le_biz_tz", "cb_night_mode_enabled", "le_night_start",
        "le_night_end", "cb_off_hours_action", "le_off_hours_reply", "cb_arbiter_llm",
        "sp_arbiter_timeout", "sp_low_conf", "cb_low_conf_action", "sp_unresolved",
        "cb_output_guard", "sp_reply_max_len", "sp_retries", "cb_handoff_ticket",
        "cb_handoff_feishu", "lbl_guard_rules", "plan_label",
    )
    check(all(hasattr(stage_page, a) for a in new_stage_attrs),
          f"阶段页新增工作流配置控件齐全（{len(new_stage_attrs)} 项）")
    tabs_text = [stage_page.tabs.tabText(i) for i in range(stage_page.tabs.count())]
    check(stage_page.tabs.count() == 2 and "通用工作流" in tabs_text[0] and "旧兼容" in tabs_text[1],
          "阶段页 2 个标签：通用工作流（v2） / 旧版阶段模板（旧兼容）", " / ".join(tabs_text))

    check(
        all(hasattr(app_page, a) for a in (
            "le_chat", "le_login", "le_redeem", "le_order_api", "te_whitelist",
            "btn_save", "btn_reload", "btn_open_root",
        )),
        "应用页保留旧 URL/白名单控件与保存/重载/打开目录按钮",
    )
    app_new_attrs = (
        "cb_target_mode", "le_cdp_endpoint", "le_workbench_path", "le_workbench_udir",
        "sp_cdp_timeout", "btn_probe_refresh", "te_probe", "te_endpoints", "lbl_probe_status",
    )
    check(all(hasattr(app_page, a) for a in app_new_attrs), f"应用页新增 target/探测控件齐全（{len(app_new_attrs)} 项）")
    modes = [app_page.cb_target_mode.itemData(i) for i in range(app_page.cb_target_mode.count())]
    check(modes == ["auto", "web", "client_cdp", "client_import"], "target 模式下拉含 auto/web/client_cdp/client_import", str(modes))

    check(
        all(hasattr(home_page, a) for a in (
            "cb_login_mode", "btn", "btn_save_login", "btn_clear_login", "lbl_today",
            "lbl_escalate", "lbl_uids", "lbl_browser", "lbl_status",
        )),
        "首页保留登录方式/启动停止/保存清除登录态/统计卡/状态标签",
    )
    check(
        all(hasattr(home_page, a) for a in (
            "cb_test_mode", "cb_test_uid", "le_test_uid", "btn_test_save", "btn_test_clear",
            "btn_test_uid_refresh", "lbl_test_banner", "lbl_test_current", "lbl_runtime_status",
        )),
        "首页新增测试模式卡片控件与只读运行状态标签",
    )
    home_old_texts = [home_page.btn.text(), home_page.btn_save_login.text(), home_page.btn_clear_login.text()]
    check(
        home_page.btn.objectName() == "startButton" and home_page.btn.minimumHeight() == 58,
        "首页启动/停止按钮保留 startButton 语义与 58px 高度", f"{home_page.btn.text()} / {home_page.btn.minimumHeight()}px",
    )

    check(
        all(hasattr(conv_page, a) for a in (
            "table", "le_search", "btn_refresh", "te_chat", "lbl_uid", "lbl_total",
            "btn_set_test", "btn_clear_test", "btn_test_home", "lbl_test_status",
        )),
        "会话页保留列表/搜索/刷新/聊天流，并新增设为测试会话/取消测试模式/首页入口/状态标签",
    )

    # ==================================================================
    log("\n[2] 去网盘默认化：4 页可见文案扫描 + legacy 标注")
    banned = ["百度网盘", "网盘", "卡券", "资料库", "未核销"]
    hits: list[tuple[str, str, str]] = []
    for pname, page in (("stage", stage_page), ("app", app_page), ("home", home_page), ("conv", conv_page)):
        for text in collect_page_texts(page):
            for b in banned:
                if b in text:
                    hits.append((pname, b, text.replace("\n", " ")[:80]))
    check(not hits, "4 页可见文案/占位符/下拉项不含 百度网盘/网盘/卡券/资料库/未核销", "; ".join(map(str, hits))[:200])
    card_titles = [
        lbl.text() for lbl in stage_page.cards["S0_GREET"].findChildren(QLabel)
        if "S0 首次问候" in (lbl.text() or "")
    ]
    check(bool(card_titles) and "（旧兼容）" in card_titles[0], "旧 stage 卡片标题明确标注（旧兼容）", card_titles[0] if card_titles else "未找到")

    # ==================================================================
    log("\n[3] 阶段页：真实后端链路/工具计划摘要只读展示")
    try:
        from knowledge import pipeline as pipeline_mod
        from knowledge import scenes as scenes_mod
    except Exception as exc:  # noqa: BLE001
        pipeline_mod = None
        scenes_mod = None
        log(f"  无法导入 knowledge 后端：{type(exc).__name__}: {exc}")
    flow = stage_page.flow_label.text()
    tokens = ["统一事件", "测试模式硬门禁", "通用硬底线 policy", "LLM 动态边界 arbiter", "快通道", "场景路由",
              "三层 RAG", "受控工具", "输出校验", "回执", "转人工", "摘要"]
    check(all(t in flow for t in tokens), "链路标签含全部关键环节", f"{len(tokens)} 个环节")
    if pipeline_mod is not None:
        doc = pipeline_mod.__doc__ or ""
        chain_tokens = ("统一事件", "硬门禁", "快通道（", "场景路由（", "三层 RAG",
                        "受控工具", "输出校验（禁词", "回执", "转人工（", "摘要")
        doc_idx = [doc.find(t) for t in chain_tokens]
        ui_idx = [flow.find(t) for t in chain_tokens]
        check(all(i >= 0 for i in doc_idx) and doc_idx == sorted(doc_idx)
              and all(i >= 0 for i in ui_idx) and ui_idx == sorted(ui_idx),
              "链路顺序与 knowledge/pipeline.py 模块文档（真实后端顺序）一致",
              f"doc_idx={doc_idx} ui_idx={ui_idx}")
        plan_txt = stage_page.plan_label.text()
        presale_line = next((ln for ln in plan_txt.splitlines() if "（presale）" in ln), "")
        insale_line = next((ln for ln in plan_txt.splitlines() if "（insale）" in ln), "")
        aftersale_line = next((ln for ln in plan_txt.splitlines() if "（aftersale）" in ln), "")
        check("product_card" in presale_line and "send_text" in presale_line and "submit_card_code" not in presale_line,
              "售前工具计划：含 send_text/product_card、不含旧卡密工具", presale_line[:120])
        check("query_order" in insale_line and "query_logistics" in insale_line and "refund_status" not in insale_line,
              "售中工具计划：含查单/物流、不含退款查询", insale_line[:120])
        check("refund_status" in aftersale_line and "refund_request_ticket" in aftersale_line and "product_card" in aftersale_line,
              "售后工具计划：含退款(只读)/退款工单/商品卡", aftersale_line[:140])
        check("仅 legacy_digital_card" in plan_txt, "旧兼容卡密类工具明确标注仅 legacy_digital_card 履约开放")
        # 与后端实时授权结果一致（独立重算）
        try:
            auth = {x["tool"]: x["allowed"] for x in pipeline_mod.tool_plan("presale", fulfillment="")}
            check(auth.get("submit_card_code") is False and auth.get("product_card") is True,
                  "plan_label 与后端 tool_plan('presale') 授权结果一致", str({k: auth.get(k) for k in ("send_text", "product_card", "submit_card_code")}))
        except Exception as exc:  # noqa: BLE001
            check(False, "后端 tool_plan 实时重算", f"{type(exc).__name__}: {exc}")
    else:
        check(False, "knowledge.pipeline 可导入（用于链路/工具计划对齐校验）")

    # ==================================================================
    log("\n[4] 阶段页：旧 stage_config 兼容 + 工作流配置保存/重载/非法输入")
    stage_page.tabs.setCurrentIndex(1)  # 旧兼容标签
    QTest.qWait(80)
    store.set_stage_config("S2_GUIDE", "template", "旧兼容模板 order={order_sn}")
    stage_page._load()
    QTest.qWait(60)
    card = stage_page.cards["S2_GUIDE"]
    check(card.rb_template.isChecked() and card.te_template.toPlainText() == "旧兼容模板 order={order_sn}"
          and card.te_template.isEnabled(),
          "旧 stage_config(template) 可被页面载入（旧功能保留）", card.te_template.toPlainText())
    auto_card = stage_page.cards["S0_GREET"]
    check(auto_card.rb_auto.isChecked() and not auto_card.te_template.isEnabled(),
          "旧 stage 默认 auto 模式仍禁用模板编辑框（禁用态保持原逻辑）")
    auto_card.rb_template.setChecked(True)
    auto_card.te_template.setPlainText("")
    MSG["warn"].clear(); MSG["info"].clear()
    stage_page._save_all()
    check(len(MSG["warn"]) == 1 and "模板为空" in MSG["warn"][0][1],
          "旧校验仍生效：template 模式空模板被拒", MSG["warn"][0][1] if MSG["warn"] else "未提示")
    auto_card.rb_auto.setChecked(True)
    stage_page.tabs.setCurrentIndex(0)  # 回到工作流标签
    QTest.qWait(80)

    stage_page._load()
    stage_page.cb_fastlane_enabled.setChecked(False)
    stage_page.sp_fastlane_min_score.setValue(0.70)
    stage_page.cb_business_hours_enabled.setChecked(True)
    stage_page.le_biz_start.setText("8:05")      # 应规范化为 08:05
    stage_page.le_biz_end.setText("21:30")
    stage_page.le_biz_tz.setText("UTC")
    stage_page.cb_night_mode_enabled.setChecked(True)
    stage_page.le_night_start.setText("23:00")
    stage_page.le_night_end.setText("06:15")
    idx = stage_page.cb_off_hours_action.findData("handoff")
    stage_page.cb_off_hours_action.setCurrentIndex(idx)
    stage_page.le_off_hours_reply.setText("夜间留言，明天工作时间回复您")
    stage_page.cb_arbiter_llm.setChecked(False)
    stage_page.sp_arbiter_timeout.setValue(12.5)
    stage_page.sp_low_conf.setValue(0.50)
    stage_page.cb_low_conf_action.setCurrentIndex(stage_page.cb_low_conf_action.findData("handoff"))
    stage_page.sp_unresolved.setValue(3)
    stage_page.cb_output_guard.setChecked(False)
    stage_page.sp_reply_max_len.setValue(200)
    stage_page.sp_retries.setValue(2)
    stage_page.cb_handoff_ticket.setChecked(False)
    stage_page.cb_handoff_feishu.setChecked(False)
    MSG["warn"].clear(); MSG["info"].clear()
    stage_page._save_all()
    check(not MSG["warn"] and len(MSG["info"]) == 1, "阶段页保存成功且无校验错误", MSG["info"][0][1] if MSG["info"] else "")

    expected = {
        "workflow.fastlane_enabled": "false",
        "workflow.fastlane_min_score": "0.70",
        "workflow.business_hours_enabled": "true",
        "workflow.business_hours_start": "08:05",
        "workflow.business_hours_end": "21:30",
        "workflow.business_tz": "UTC",
        "workflow.night_mode_enabled": "true",
        "workflow.night_start": "23:00",
        "workflow.night_end": "06:15",
        "workflow.off_hours_action": "handoff",
        "workflow.off_hours_reply": "夜间留言，明天工作时间回复您",
        "workflow.arbiter_llm_enabled": "false",
        "workflow.arbiter_timeout_s": "12.5",
        "workflow.low_confidence_threshold": "0.50",
        "workflow.low_confidence_action": "handoff",
        "workflow.unresolved_threshold": "3",
        "workflow.output_guard_enabled": "false",
        "workflow.reply_max_len": "200",
        "workflow.llm_max_retries": "2",
        "workflow.handoff_ticket_enabled": "false",
        "workflow.handoff_feishu_enabled": "false",
    }
    bad = {k: (store.get_setting(k), v) for k, v in expected.items() if store.get_setting(k) != v}
    check(not bad, f"工作流配置 {len(expected)} 个真实 workflow.* key 持久化值正确", str(bad)[:240] if bad else "全部一致")
    s2 = (store.all_stage_configs() or {}).get("S2_GUIDE") or {}
    check(s2.get("mode") == "template" and s2.get("template") == "旧兼容模板 order={order_sn}",
          "保存全部时旧 stage_config 一并保存（兼容）", str(s2)[:120])

    # 打乱控件后重载，确认从 DB 恢复
    stage_page.cb_fastlane_enabled.setChecked(True)
    stage_page.le_biz_start.setText("00:00")
    stage_page.le_biz_tz.setText("Asia/Tokyo")
    stage_page.sp_unresolved.setValue(9)
    stage_page.cb_handoff_feishu.setChecked(True)
    stage_page.cb_low_conf_action.setCurrentIndex(stage_page.cb_low_conf_action.findData("clarify"))
    stage_page.sp_reply_max_len.setValue(55)
    stage_page._load()
    QTest.qWait(60)
    reload_ok = (
        stage_page.cb_fastlane_enabled.isChecked() is False
        and stage_page.le_biz_start.text() == "08:05"
        and stage_page.le_biz_tz.text() == "UTC"
        and stage_page.sp_unresolved.value() == 3
        and stage_page.cb_handoff_feishu.isChecked() is False
        and stage_page.cb_low_conf_action.currentData() == "handoff"
        and stage_page.sp_reply_max_len.value() == 200
        and stage_page.le_off_hours_reply.text() == "夜间留言，明天工作时间回复您"
        and stage_page.cb_off_hours_action.currentData() == "handoff"
        and abs(stage_page.sp_fastlane_min_score.value() - 0.70) < 1e-9
        and abs(stage_page.sp_arbiter_timeout.value() - 12.5) < 1e-9
    )
    check(reload_ok, "打乱控件后「重新载入」从 settings 恢复保存值（全部控件一致）")

    # 新实例回读（持久化而非仅内存）
    try:
        from gui.pages.stage_reply import StageReplyPage

        p2 = StageReplyPage(win)
        QTest.qWait(60)
        persisted_ok = (
            p2.le_biz_start.text() == "08:05" and p2.le_biz_tz.text() == "UTC"
            and p2.sp_reply_max_len.value() == 200 and p2.sp_retries.value() == 2
            and p2.cb_fastlane_enabled.isChecked() is False
            and p2.le_off_hours_reply.text() == "夜间留言，明天工作时间回复您"
        )
        check(persisted_ok, "新建 StageReplyPage 实例回读到已保存配置（持久化）")
        p2.deleteLater()
        app.processEvents()
    except Exception as exc:  # noqa: BLE001
        check(False, "新建 StageReplyPage 实例回读", f"{type(exc).__name__}: {exc}")

    def _wf_snapshot() -> dict:
        return {k: store.get_setting(k) for k in expected}

    snap = _wf_snapshot()
    # 非法 HH:MM
    stage_page.le_biz_start.setText("24:00")
    MSG["warn"].clear(); MSG["info"].clear()
    stage_page._save_all()
    check(
        len(MSG["warn"]) == 1 and "workflow.business_hours_start" in MSG["warn"][0][1] and "HH:MM" in MSG["warn"][0][1],
        "非法 HH:MM（24:00）被拒并给出可读错误", MSG["warn"][0][1][:120] if MSG["warn"] else "未提示",
    )
    check(_wf_snapshot() == snap and not MSG["info"], "非法输入时不落库（工作流 key 全部不变、无保存成功提示）")
    stage_page.le_biz_start.setText("08:05")
    # 非法时区
    stage_page.le_biz_tz.setText("Mars/Olympus")
    MSG["warn"].clear()
    stage_page._save_all()
    check(len(MSG["warn"]) == 1 and "business_tz" in MSG["warn"][0][1],
          "非法时区被拒并给出可读错误", MSG["warn"][0][1][:120] if MSG["warn"] else "未提示")
    check(_wf_snapshot() == snap, "非法时区不落库")
    stage_page.le_biz_tz.setText("UTC")
    # 非工作时段文案为空（动作为 reply 且启用营业时间）
    stage_page.cb_off_hours_action.setCurrentIndex(stage_page.cb_off_hours_action.findData("reply"))
    stage_page.le_off_hours_reply.setText("")
    MSG["warn"].clear()
    stage_page._save_all()
    check(len(MSG["warn"]) == 1 and "off_hours_reply" in MSG["warn"][0][1],
          "启用营业时间且 reply 时文案为空被拒", MSG["warn"][0][1][:140] if MSG["warn"] else "未提示")
    check(_wf_snapshot() == snap, "空文案不落库")
    # 恢复有效值并保存（保留 handoff 动作）
    stage_page.le_off_hours_reply.setText("夜间留言，明天工作时间回复您")
    stage_page.cb_off_hours_action.setCurrentIndex(stage_page.cb_off_hours_action.findData("handoff"))
    MSG["warn"].clear(); MSG["info"].clear()
    stage_page._save_all()
    check(not MSG["warn"] and len(MSG["info"]) == 1, "恢复合法输入后可正常保存")
    snap2 = _wf_snapshot()

    # ---- 截图：阶段页工作流配置区 ----
    stage_page = _show_page("阶段")
    QTest.qWait(120)
    stage_page.tabs.setCurrentIndex(0)
    wf_scroll = stage_page.findChild(QScrollArea, "workflowScroll")
    if wf_scroll is not None:
        wf_scroll.verticalScrollBar().setValue(0)
    QTest.qWait(120)
    ok, info = _grab(win, "01_stage_workflow_top.png")
    check(ok, "截图 01_stage_workflow_top.png（阶段页·链路+快通道/营业时间配置）", info)
    if wf_scroll is not None:
        # 滚到快通道/营业时间配置组，截取配置表单
        target_y = stage_page.g_fast.mapTo(wf_scroll.widget(), stage_page.g_fast.rect().topLeft()).y()
        wf_scroll.verticalScrollBar().setValue(max(0, target_y - 8))
        QTest.qWait(120)
        ok, info = _grab(win, "01b_stage_workflow_form.png")
        check(ok, "截图 01b_stage_workflow_form.png（阶段页·快通道/营业时间/夜间模式配置表单）", info)
        wf_scroll.verticalScrollBar().setValue(wf_scroll.verticalScrollBar().maximum())
    QTest.qWait(120)
    ok, info = _grab(win, "02_stage_workflow_bottom.png")
    check(ok, "截图 02_stage_workflow_bottom.png（阶段页·校验/转人工/工具计划摘要）", info)
    if wf_scroll is not None:
        wf_scroll.verticalScrollBar().setValue(0)

    # ==================================================================
    log("\n[5] 应用页：target 配置保存/重载/非法输入 + 只读探测卡")
    app_page._load()
    app_page.le_chat.setText("https://mms.pinduoduo.com/chat-merchant-demo")
    app_page.le_login.setText("https://mms.pinduoduo.com/login-demo")
    app_page.le_redeem.setText("")
    app_page.le_order_api.setText("https://mms.pinduoduo.com/order-demo")
    app_page.te_whitelist.setPlainText("buyer_a\nbuyer_b, buyer_c")
    app_page.cb_target_mode.setCurrentIndex(app_page.cb_target_mode.findData("client_import"))
    app_page.le_cdp_endpoint.setText("127.0.0.1:9333")
    app_page.le_workbench_path.setText("C:/Program Files (x86)/pinduoduo/PddWorkbench.exe")
    app_page.le_workbench_udir.setText("C:/Users/Public/PDD/PddBrowser104/User Data")
    app_page.sp_cdp_timeout.setValue(20000)
    MSG["warn"].clear(); MSG["info"].clear()
    app_page._save()
    check(not MSG["warn"] and len(MSG["info"]) == 1, "应用页保存成功（settings.validate_app_settings 校验通过）",
          MSG["warn"][0][1] if MSG["warn"] else (MSG["info"][0][1] if MSG["info"] else ""))
    exp_app = {
        "app.chat_url": "https://mms.pinduoduo.com/chat-merchant-demo",
        "app.login_url": "https://mms.pinduoduo.com/login-demo",
        "app.redeem_page_url": "",
        "app.order_list_api": "https://mms.pinduoduo.com/order-demo",
        "app.target_mode": "client_import",
        "app.workbench_cdp_endpoint": "http://127.0.0.1:9333",
        "app.workbench_path": "C:/Program Files (x86)/pinduoduo/PddWorkbench.exe",
        "app.workbench_user_data_dir": "C:/Users/Public/PDD/PddBrowser104/User Data",
        "app.workbench_cdp_timeout_ms": "20000",
        "bot.whitelist_uids": "buyer_a,buyer_b,buyer_c",
    }
    bad_app = {k: (store.get_setting(k), v) for k, v in exp_app.items() if store.get_setting(k) != v}
    check(not bad_app, "旧 URL/白名单 key 未丢，新 target key 全部规范化持久化", str(bad_app)[:240] if bad_app else "全部一致")
    app_page.le_chat.setText("junk")
    app_page.cb_target_mode.setCurrentIndex(app_page.cb_target_mode.findData("web"))
    app_page.le_cdp_endpoint.setText("junk")
    app_page.sp_cdp_timeout.setValue(5000)
    app_page._load()
    QTest.qWait(60)
    check(
        app_page.le_chat.text() == exp_app["app.chat_url"]
        and app_page.cb_target_mode.currentData() == "client_import"
        and app_page.le_cdp_endpoint.text() == "http://127.0.0.1:9333"
        and app_page.sp_cdp_timeout.value() == 20000
        and "buyer_a" in app_page.te_whitelist.toPlainText(),
        "打乱控件后应用页「重新载入」恢复保存值",
    )

    def _app_snapshot() -> dict:
        return {k: store.get_setting(k) for k in exp_app}

    snap_app = _app_snapshot()
    app_page.le_chat.setText("not-a-url")
    MSG["warn"].clear(); MSG["info"].clear()
    app_page._save()
    check(len(MSG["warn"]) == 1 and "app.chat_url" in MSG["warn"][0][1], "非法 URL 被拒并指出字段名",
          MSG["warn"][0][1][:120] if MSG["warn"] else "未提示")
    check(_app_snapshot() == snap_app and not MSG["info"], "非法 URL 时整页不落库（无部分保存）")
    app_page.le_chat.setText(exp_app["app.chat_url"])
    app_page.le_cdp_endpoint.setText("ws://127.0.0.1:9222")
    MSG["warn"].clear()
    app_page._save()
    check(len(MSG["warn"]) == 1 and "workbench_cdp_endpoint" in MSG["warn"][0][1], "非法 CDP 端点被拒",
          MSG["warn"][0][1][:120] if MSG["warn"] else "未提示")
    check(_app_snapshot() == snap_app, "非法 CDP 端点不落库")
    app_page.le_cdp_endpoint.setText("127.0.0.1:9333")
    app_page.le_chat.setText(exp_app["app.chat_url"])

    # 探测卡：真实只读探测（后台线程）
    app_page.refresh_probe()
    done = app_page.wait_for_probe(15000)
    check(done, "应用页后台只读探测完成（probe_targets，短超时，不阻塞 GUI）")
    probe_txt = app_page.te_probe.toPlainText()
    check(
        "【双端能力探测 · 只读】" in probe_txt and "[client]" in probe_txt and "client_import" in probe_txt
        and "不可用不会静默切 web" not in probe_txt and "仅 client_import 可用" in probe_txt,
        "探测卡渲染双端字段，并明确「仅 client_import 可用；不静默切 web；仅导入不自动发送」",
        probe_txt.replace("\n", " | ")[:200],
    )
    check("解析结果（resolved_mode）：client_import" in probe_txt,
          "探测卡按当前 app.target_mode=client_import 给出解析结果", "resolved")
    ep_txt = app_page.te_endpoints.toPlainText()
    check(
        "static_clue（未在线验证）" in ep_txt and "/web/view/xiaoerweb/index.html" in ep_txt
        and "registry_summary" in ep_txt and "未在线调用" in ep_txt,
        "关键 endpoint 卡展示真实登记并标注 static_clue（未在线验证）",
        ep_txt.replace("\n", " | ")[:160],
    )
    # 纯函数：非法/不可用决策时的文案（不静默切 web 说明）
    try:
        from gui.pages import app_config as app_config_mod

        synthetic = {
            "requested_mode": "client_cdp",
            "resolved_mode": None,
            "web": {"installed": True, "running": None, "channel": "chrome",
                    "capabilities": {"can_observe_chat": True, "can_send": True, "can_import": True}},
            "client": {"installed": True, "running": True, "cdp_endpoint": "http://127.0.0.1:1",
                       "cdp_reachable": False, "cdp_target_found": False, "cdp_target_kind": None,
                       "cdp_error": "connect ECONNREFUSED", "supported_modes": ["client_import"],
                       "fallback_hint": "CDP 不可达"},
            "capabilities": {"client_cdp": {"can_observe_chat": False, "can_send": False, "can_import": True},
                             "client_import": {"can_observe_chat": False, "can_send": False, "can_import": True}},
            "decision": {"ok": False, "fallback_used": False, "reason": "client_cdp 不可用：端点不可达；不回退 web",
                         "trace": ["请求 target 模式: client_cdp", "client_cdp 端点不可达"]},
        }
        rep = app_config_mod.format_probe_report(synthetic)
        check("不可用" in rep and "不回退 web" in rep and "仅 client_import 可用" in rep and "未配置密钥" not in rep,
              "探测文案纯函数：显式 client_cdp 不可用 → 不回退 web、仅 client_import 可用（不输出任何密钥字段）")
        rep2 = app_config_mod.format_probe_report({"weird": "x"})
        check("请求模式" in rep2, "探测文案纯函数对缺字段结果不崩溃")
    except Exception as exc:  # noqa: BLE001
        check(False, "探测文案纯函数", f"{type(exc).__name__}: {exc}")

    # 截图：应用页（双端能力卡）
    app_page = _show_page("应用")
    QTest.qWait(150)
    app_scrolls = app_page.findChildren(QScrollArea)
    if app_scrolls:
        app_scrolls[0].verticalScrollBar().setValue(0)
    QTest.qWait(120)
    ok, info = _grab(win, "03_app_target_probe.png")
    check(ok, "截图 03_app_target_probe.png（应用页·target 配置+能力探测卡）", info)
    if app_scrolls:
        app_scrolls[0].verticalScrollBar().setValue(max(0, app_scrolls[0].verticalScrollBar().maximum() - 0))
        QTest.qWait(120)
        ok, info = _grab(win, "04_app_endpoints_old_urls.png")
        check(ok, "截图 04_app_endpoints_old_urls.png（应用页·endpoint 登记+旧 URL/白名单）", info)
        app_scrolls[0].verticalScrollBar().setValue(0)

    # ==================================================================
    log("\n[6] 首页：测试模式默认关闭 / UID 选择 / 保存 / 重载 / 警示条 / 清除")
    home_page = _show_page("首页")
    QTest.qWait(150)
    home_page.refresh_test_mode()
    QTest.qWait(60)

    def _tm() -> dict:
        return settings_mod.current_test_mode()

    cfg0 = _tm()
    check(
        home_page.cb_test_mode.isChecked() is False and "测试模式未开启（默认关闭）" in home_page.lbl_test_banner.text()
        and cfg0["enabled"] is False and not cfg0["uids"] and not cfg0["label"],
        "测试模式默认关闭（bot.test_mode 默认 false；无 UID/标签）",
        f"enabled={cfg0['enabled']} uids={cfg0['uids']}",
    )
    home_scroll = home_page.findChild(QScrollArea, "homeScroll")
    if home_scroll is not None:
        home_scroll.ensureWidgetVisible(home_page.cb_test_mode, 0, 110)
    QTest.qWait(120)
    ok, info = _grab(win, "05_home_test_mode_off.png")
    check(ok, "截图 05_home_test_mode_off.png（首页·测试模式关闭态+默认说明）", info)

    check(home_page.cb_test_uid.findData("demo_uid_alpha") >= 0 and home_page.cb_test_uid.findData("demo_uid_beta") >= 0,
          "首页下拉从 Store 已存会话列出 UID（可刷新）",
          " / ".join(home_page.cb_test_uid.itemText(i) for i in range(min(4, home_page.cb_test_uid.count()))))
    # 刷新按钮存在且可重跑
    home_page.btn_test_uid_refresh.click()
    QTest.qWait(60)
    check(home_page.cb_test_uid.count() >= 4, "「刷新会话」重建下拉后仍包含已存会话", f"count={home_page.cb_test_uid.count()}")

    # 下拉选择 demo_uid_alpha + 开启 + 保存
    home_page.cb_test_uid.setCurrentIndex(home_page.cb_test_uid.findData("demo_uid_alpha"))
    home_page.cb_test_mode.setChecked(True)
    QTest.qWait(60)
    pre_banner = home_page.lbl_test_banner.text()
    MSG["warn"].clear(); MSG["info"].clear()
    home_page._save_test_mode()
    cfg1 = _tm()
    check(
        not MSG["warn"] and cfg1["enabled"] and cfg1["uids"] == ["demo_uid_alpha"]
        and cfg1["label"] == "测试会话 demo_uid_alpha",
        "首页：下拉选 UID + 开启 + 保存 → bot.test_mode/bot.test_mode_uids/bot.test_mode_label 正确持久化",
        f"enabled={cfg1['enabled']} uids={cfg1['uids']} label={cfg1['label']}",
    )
    banner_on = home_page.lbl_test_banner.text()
    check(
        "⚠" in banner_on and "测试模式开启：仅回复会话 测试会话 demo_uid_alpha" in banner_on
        and "其他真实客户全部静默（不调用 LLM、不发送、不核销）" in banner_on,
        "开启后显示醒目警示条（含 UID/标签 + 不调用 LLM、不发送、不核销）", banner_on[:120],
    )
    check("未保存" not in banner_on and "已开启" in home_page.lbl_test_current.text(),
          "保存后状态行显示已开启且无未保存提示", home_page.lbl_test_current.text()[:100])
    check("⚠" in pre_banner and "demo_uid_alpha" in pre_banner,
          "勾选开关/选择 UID 时警示条即时刷新（保存前即可见）", pre_banner[:100])
    if home_scroll is not None:
        home_scroll.ensureWidgetVisible(home_page.lbl_test_banner, 0, 110)
    QTest.qWait(120)
    ok, info = _grab(win, "06_home_test_mode_on.png")
    check(ok, "截图 06_home_test_mode_on.png（首页·测试模式开启态+警示条）", info)

    # 重载（模拟重新进入页面）：改控件后 refresh_test_mode 从 settings 恢复
    home_page.cb_test_mode.setChecked(False)
    home_page.le_test_uid.setText("garbage_uid")
    home_page.refresh_test_mode()
    QTest.qWait(50)
    check(
        home_page.cb_test_mode.isChecked() is True
        and home_page.cb_test_uid.currentData() == "demo_uid_alpha"
        and "demo_uid_alpha" in home_page.lbl_test_banner.text(),
        "首页 refresh_test_mode() 从 settings 重新载入并恢复控件（重载一致）",
    )

    # 关闭但保留 UID（保存为关闭）
    home_page.cb_test_mode.setChecked(False)
    MSG["warn"].clear(); MSG["info"].clear()
    home_page._save_test_mode()
    cfg2 = _tm()
    check(
        cfg2["enabled"] is False and cfg2["uids"] == ["demo_uid_alpha"] and not MSG["warn"]
        and "测试模式未开启（默认关闭）" in home_page.lbl_test_banner.text(),
        "关闭开关并保存 → bot.test_mode=false，UID 保留、警示条回到关闭说明",
        f"enabled={cfg2['enabled']} uids={cfg2['uids']}",
    )

    # 启用但无 UID：拒绝保存
    home_page.cb_test_uid.setCurrentIndex(0)
    home_page.le_test_uid.clear()
    home_page.cb_test_mode.setChecked(True)
    MSG["warn"].clear(); MSG["info"].clear()
    home_page._save_test_mode()
    cfg3 = _tm()
    check(
        len(MSG["warn"]) == 1 and "至少一个测试会话 UID" in MSG["warn"][0][1]
        and cfg3["enabled"] is False and cfg3["uids"] == ["demo_uid_alpha"] and not MSG["info"],
        "开启但未选择/手填 UID → 被拒且不落库（仍保持已保存的关闭状态）",
        MSG["warn"][0][1][:80] if MSG["warn"] else "未提示",
    )

    # 手填 UID（不需要已有会话消息）
    home_page.cb_test_mode.setChecked(True)
    home_page.le_test_uid.setText("fill_uid_999，fill_uid_1000")  # 中文逗号不是分隔符 → 视为一个 UID
    home_page.le_test_uid.setText("fill_uid_999, fill_uid_1000")
    QTest.qWait(40)
    MSG["warn"].clear(); MSG["info"].clear()
    home_page._save_test_mode()
    cfg4 = _tm()
    check(
        not MSG["warn"] and cfg4["enabled"] and cfg4["uids"] == ["fill_uid_999", "fill_uid_1000"]
        and cfg4["label"] == "测试会话（2 个）",
        "手填多个 UID（无需已有会话）→ 规范化逗号分隔并保存",
        f"uids={cfg4['uids']} label={cfg4['label']}",
    )
    check(
        "测试模式开启：仅回复会话 测试会话（2 个）" in home_page.lbl_test_banner.text()
        and home_page.le_test_uid.text().replace(" ", "") == "fill_uid_999,fill_uid_1000",
        "多 UID 手填后控件保留且警示条显示标签", home_page.lbl_test_banner.text()[:90],
    )

    # 清除测试模式
    MSG["next_question"] = QMessageBox.Yes
    MSG["info"].clear(); MSG["question"].clear()
    home_page._clear_test_mode()
    cfg5 = _tm()
    check(
        cfg5["enabled"] is False and not cfg5["uids"] and not cfg5["label"]
        and "测试模式未开启（默认关闭）" in home_page.lbl_test_banner.text()
        and home_page.cb_test_mode.isChecked() is False,
        "清除测试模式 → 关闭 + 清空 UID/标签，警示条消失", f"enabled={cfg5['enabled']} uids={cfg5['uids']}",
    )

    # ==================================================================
    log("\n[7] 会话页：旧功能 + 设为测试会话（确认/取消/与首页一致）")
    conv_page = _show_page("会话")
    QTest.qWait(150)
    conv_page.refresh()
    QTest.qWait(80)
    check(conv_page.table.rowCount() == 3 and "共 3 个会话" in conv_page.lbl_total.text(),
          "会话页刷新后显示 3 个隔离样例会话（旧列表功能）", conv_page.lbl_total.text())
    conv_page.le_search.setText("beta")
    QTest.qWait(60)
    check(conv_page.table.rowCount() == 1 and conv_page.table.item(0, 0).text() == "demo_uid_beta",
          "会话页搜索过滤仍可用（beta → 1 行）")
    conv_page.le_search.setText("")
    QTest.qWait(60)
    row_beta = _find_store_row(conv_page.table, "demo_uid_beta")
    check(row_beta >= 0, "会话列表含 demo_uid_beta 行")
    conv_page.table.selectRow(row_beta)
    QTest.qWait(100)
    check(
        conv_page._current_uid == "demo_uid_beta" and "demo_uid_beta" in conv_page.lbl_uid.text()
        and "面包保质期多久" in conv_page.te_chat.toPlainText(),
        "选中会话后右侧聊天流正常渲染（旧选择逻辑未被破坏）",
        conv_page.lbl_uid.text(),
    )

    # 未选中路径：不写库、提示
    conv_page.table.clearSelection()
    conv_page._current_uid = None
    MSG["info"].clear()
    conv_page.btn_set_test.click()
    check(len(MSG["info"]) == 1 and "请先在左侧列表中选中" in MSG["info"][0][1],
          "未选中会话点「设为测试会话」→ 提示先选中，不写库", MSG["info"][0][1][:40] if MSG["info"] else "未提示")

    # 重新选中 beta；先测 No 路径
    row_beta = _find_store_row(conv_page.table, "demo_uid_beta")
    conv_page.table.selectRow(row_beta)
    QTest.qWait(100)
    check(conv_page._current_uid == "demo_uid_beta", "重新选中 demo_uid_beta 成功")
    MSG["next_question"] = QMessageBox.No
    MSG["question"].clear()
    conv_page.btn_set_test.click()
    cfg_no = _tm()
    check(
        cfg_no["enabled"] is False and not cfg_no["uids"] and len(MSG["question"]) == 1
        and "demo_uid_beta" in MSG["question"][0][1] and "仅回复该会话" in MSG["question"][0][1],
        "确认框选「否」→ 不写库，状态保持未开启；确认文案写明仅回复该会话/其他客户静默",
        MSG["question"][0][1].replace("\n", " ")[:110] if MSG["question"] else "未弹确认",
    )

    ok, info = _grab(win, "07_conversations_before_set.png")
    check(ok, "截图 07_conversations_before_set.png（会话页·选中会话+设为测试会话按钮）", info)

    # 真实模态确认框：QTimer 抓图后点 Yes
    modal_shot = {"ok": False}
    QMessageBox.question = orig_question

    def _grab_modal() -> None:
        w = app.activeModalWidget()
        if w is None:
            return
        try:
            pix = w.grab()
            modal_shot["ok"] = bool(pix.save(str(EVIDENCE / "08_conversation_confirm_dialog.png")))
        except Exception:  # noqa: BLE001
            pass
        try:
            yes = w.button(QMessageBox.Yes)
            if yes is not None:
                yes.click()
            else:
                w.accept()
        except Exception:  # noqa: BLE001
            try:
                w.accept()
            except Exception:  # noqa: BLE001
                pass

    QTimer.singleShot(300, _grab_modal)
    conv_page.btn_set_test.click()  # 阻塞在模态确认框，QTimer 抓图并点 Yes
    QMessageBox.question = fake_question
    QTest.qWait(120)
    cfg6 = _tm()
    check(
        cfg6["enabled"] is True and cfg6["uids"] == ["demo_uid_beta"] and cfg6["label"] == "测试会话 demo_uid_beta",
        "会话页确认后 → 设为唯一测试会话并开启测试模式（key 与首页同源）",
        f"enabled={cfg6['enabled']} uids={cfg6['uids']} label={cfg6['label']}",
    )
    check(modal_shot["ok"], "截图 08_conversation_confirm_dialog.png（真实确认框）")
    st_txt = conv_page.lbl_test_status.text()
    check(
        "测试模式已开启：仅回复会话 测试会话 demo_uid_beta" in st_txt
        and "其他真实客户全部静默" in st_txt and "不调用 LLM、不发送、不核销" in st_txt,
        "会话页状态提示更新（仅回复该会话；其他客户静默）", st_txt[:110],
    )
    ok, info = _grab(win, "09_conversations_test_mode_on.png")
    check(ok, "截图 09_conversations_test_mode_on.png（会话页·开启后状态）", info)

    # 切回首页：showEvent 重新读取设置 → 与会话页一致
    home_page = _show_page("首页")
    QTest.qWait(200)
    home_page.refresh_test_mode()
    QTest.qWait(60)
    check(
        home_page.cb_test_mode.isChecked() is True
        and home_page.cb_test_uid.currentData() == "demo_uid_beta"
        and "测试模式开启：仅回复会话 测试会话 demo_uid_beta" in home_page.lbl_test_banner.text(),
        "会话页设为测试会话后，切回首页显示一致（开关/UID/警示条）",
        home_page.lbl_test_banner.text()[:100],
    )
    if home_scroll is not None:
        home_scroll.ensureWidgetVisible(home_page.lbl_test_banner, 0, 110)
    QTest.qWait(120)
    ok, info = _grab(win, "10_home_synced_from_conversations.png")
    check(ok, "截图 10_home_synced_from_conversations.png（会话页设置后首页一致态）", info)

    # 会话页取消测试模式
    conv_page = _show_page("会话")
    QTest.qWait(150)
    MSG["next_question"] = QMessageBox.Yes
    MSG["info"].clear()
    conv_page.btn_clear_test.click()
    cfg7 = _tm()
    check(
        cfg7["enabled"] is False and not cfg7["uids"] and not cfg7["label"]
        and "测试模式未开启（默认关闭）" in conv_page.lbl_test_status.text(),
        "会话页「取消测试模式」→ 关闭并清空，状态回到未开启", conv_page.lbl_test_status.text()[:80],
    )
    # 首页入口按钮能跳回首页
    conv_page.btn_test_home.click()
    QTest.qWait(120)
    check("首页" in win.nav.currentItem().text(), "会话页「首页测试模式」可跳回首页", win.nav.currentItem().text())

    # ==================================================================
    log("\n[8] 首页只读运行目标状态（来自 runtime.targets 探测）")
    home_page._maybe_refresh_probe()
    home_page.wait_for_probe(12000)
    QTest.qWait(80)
    rt = home_page.lbl_runtime_status.text()
    check(
        "运行目标：" in rt and "客户端仅导入" in rt and "仅导入、不发送" in rt
        and "客户端 CDP 不可用" in rt and "工作流：" in rt and "探测中" not in rt,
        "首页只读运行状态：显示运行目标=客户端仅导入（client_import）、仅导入不发送、CDP 不可用、工作流开关摘要",
        rt[:180],
    )
    check(
        "快通道关" in rt and "边界仲裁关" in rt and "输出校验关" in rt,
        "首页只读工作流开关摘要与阶段页已保存的 workflow.* 值一致（均为关）", rt[-60:],
    )

    # ==================================================================
    log("\n[9] 按钮高度（新增控件 ≥36 / 主操作 ≥44）")
    bad_btn: list[str] = []
    cnt = 0
    for pname, page in (("stage", stage_page), ("app", app_page), ("home", home_page), ("conv", conv_page)):
        for b in page.findChildren(QPushButton):
            cnt += 1
            need = 44 if b.property("variant") in ("primary", "accent") else 36
            if b.objectName() == "startButton":
                need = 58
            if b.minimumHeight() < need:
                bad_btn.append(f"{pname}:{b.text()}={b.minimumHeight()}<{need}")
    check(not bad_btn, f"4 页全部按钮最小高度达标（共 {cnt} 个；主操作≥44，次要≥36，启动 58）", "; ".join(bad_btn)[:200])

    # 收尾：还原/清理（临时 DB 由 isolation 目录承载）
    win.close()
    app.processEvents()
    QTest.qWait(150)

    db_after = _sha256_file(real_db)
    check(db_before == db_after, "真实 db/pddbot.db 未被触碰（前后 SHA-256 一致）",
          f"before={str(db_before)[:12]} after={str(db_after)[:12]}")

    log("\n" + "=" * 78)
    log(f"结果：PASS {PASS} / {PASS + FAIL}（FAIL {FAIL}）")
    log("=" * 78)
    log_path = EVIDENCE / "test_run.log"
    log_path.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    # 关闭临时 DB 连接后删除隔离临时目录（不触碰真实 db）
    try:
        store_mod._default._conn.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
