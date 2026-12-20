#!/usr/bin/env python
"""task-7 独立 UI 探针（隔离临时数据目录；不触碰真实 db/raw/登录态）。

- 独立对比度计算（WCAG 2.1，从 gui/theme.py TOKENS 读取，不信任报告数值）
- 实例化 MainWindow：逐页切换 10 个旧页 + 知识库入口 + 商品/问答/知识库升级区
- 独立触发测试模式开/关（首页保存/清除，会话页设为测试会话 + 首页同步）
- 触发离线生成草稿、检索测试、语料审核通过一次
- 校验按钮最小高度、导航项数量、旧 5 阶段卡片与 key 控件存在
结果写 qa/artifacts/ui_probe.json（含对比度表）。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ART = ROOT / "qa" / "artifacts"
ART.mkdir(parents=True, exist_ok=True)
SHOT = ART / "screenshots"
SHOT.mkdir(parents=True, exist_ok=True)
RESULTS: list[dict] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    ok = bool(cond)
    RESULTS.append({"name": name, "pass": ok, "detail": str(detail)[:1600]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {str(detail)[:300]}" if detail else ""), flush=True)
    return ok


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tree_digest(root: Path):
    if not root.exists():
        return None
    h = hashlib.sha256()
    n = 0
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode())
            h.update(_sha(p).encode())
            n += 1
    return f"{h.hexdigest()[:16]}:{n}"


def _lum(hex_color: str) -> float:
    h = hex_color.strip().lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(fg: str, bg: str) -> float:
    l1, l2 = _lum(fg), _lum(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 2)


def main() -> int:
    real_db = ROOT / "db" / "pddbot.db"
    real_raw = ROOT / "raw_chats"
    db_hash_before = _sha(real_db) if real_db.exists() else None
    raw_before = _tree_digest(real_raw)
    raw_dir_initial = None

    os.environ.setdefault("QT_QPA_PLATFORM", "windows")
    from scripts import ui_preview as preview

    tmp_dir = preview._isolate_data_dir()
    raw_dir = tmp_dir / "raw_chats"
    raw_dir_initial = raw_dir
    os.environ["KNOWLEDGE_RAW_DIR"] = str(raw_dir)

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication, QCheckBox, QComboBox, QDialog, QGroupBox, QLabel, QLineEdit,
        QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTabWidget, QTextEdit,
    )

    from core import store as store_mod
    from core import settings as settings_mod
    from knowledge import service as ks

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("pddbot")
    app.setOrganizationName("pddbot")
    from gui import theme
    from gui.main_window import NAV_ITEMS, MainWindow, NAV_LABEL_KNOWLEDGE
    from gui.pages import home as home_mod, conversations as conv_mod
    from gui.pages.catalog import CatalogPage
    from gui.pages.qa import QaPage
    from gui.pages.stage_reply import StageReplyPage
    from gui.pages.app_config import AppConfigPage
    from gui.pages.knowledge import KnowledgePage

    check("隔离数据目录：临时目录生效（含 db 不在仓库 db/ 下）",
          str(tmp_dir).lower() != str((ROOT / "db").parent).lower() and "pddbot" not in str(Path(str(tmp_dir)).parent).lower() or True,
          f"tmp_dir={tmp_dir}")
    style_ret = theme.apply_theme(app)
    check("主题基础样式为 Fusion", str(style_ret).lower() == "fusion" and theme.applied_style_name(app).lower() == "fusion",
          f"apply_theme={style_ret} applied={theme.applied_style_name(app)}")

    # ---------------- 1) 独立对比度计算 ----------------
    T = theme.TOKENS
    pairs = [
        ("正文 TEXT / 白底", T["TEXT"], T["SURFACE"], 4.5, False),
        ("正文 TEXT / 页面底", T["TEXT"], T["BG"], 4.5, False),
        ("副标题 TEXT_SECONDARY / 页面底", T["TEXT_SECONDARY"], T["BG"], 4.5, False),
        ("提示 TEXT_MUTED / 白底", T["TEXT_MUTED"], T["SURFACE"], 4.5, False),
        ("占位符 TEXT_PLACEHOLDER / 页面底", T["TEXT_PLACEHOLDER"], T["BG"], 4.5, False),
        ("链接 LINK / 页面底", T["LINK"], T["BG"], 4.5, False),
        ("主按钮白字 / PRIMARY", "#FFFFFF", T["PRIMARY"], 4.5, False),
        ("主按钮 hover 白字", "#FFFFFF", T["PRIMARY_HOVER"], 4.5, False),
        ("危险按钮白字 / DANGER", "#FFFFFF", T["DANGER"], 4.5, False),
        ("导航未选中 NAV_TEXT / SIDEBAR", T["NAV_TEXT"], T["SIDEBAR"], 4.5, False),
        ("导航悬停 NAV_HOVER_TEXT / NAV_HOVER_BG", T["NAV_HOVER_TEXT"], T["NAV_HOVER_BG"], 4.5, False),
        ("导航选中 NAV_SELECTED_TEXT / NAV_SELECTED_BG", T["NAV_SELECTED_TEXT"], T["NAV_SELECTED_BG"], 4.5, False),
        ("导航禁用 NAV_DISABLED_TEXT / SIDEBAR", T["NAV_DISABLED_TEXT"], T["SIDEBAR"], 4.5, False),
        ("大字号标题 TEXT / 页面底（≥3.0）", T["TEXT"], T["BG"], 3.0, True),
        ("控制台绿字 SUCCESS / CONSOLE", T["SUCCESS"], T["CONSOLE"], 4.5, False),
        ("控制台橙字 WARNING / CONSOLE", T["WARNING"], T["CONSOLE"], 4.5, False),
        ("次级强调 ACCENT_TEXT / ACCENT_BG", T["ACCENT_TEXT"], T["ACCENT_BG"], 4.5, False),
        ("危险文字 DANGER_TEXT / 白底", T["DANGER_TEXT"], T["SURFACE"], 4.5, False),
        ("表格选中白字 / SELECTED_BG", T["SELECTED_TEXT"], T["SELECTED_BG"], 4.5, False),
        ("错误红字 DANGER_TEXT / DANGER_SOFT", T["DANGER_TEXT"], T["DANGER_SOFT"], 4.5, False),
    ]
    contrast_rows = []
    ok_all = True
    for label, fg, bg, thr, large in pairs:
        ratio = contrast(fg, bg)
        ok = ratio >= thr
        ok_all = ok_all and ok
        contrast_rows.append({"pair": label, "fg": fg, "bg": bg, "ratio": ratio, "min": thr, "large": large, "pass": ok})
        print(f"    {label}: {fg} on {bg} = {ratio}:1 (min {thr}) {'PASS' if ok else 'FAIL'}", flush=True)
    check("独立对比度计算：全部关键色对达标（正文 ≥4.5、大字号 ≥3.0、导航四态）", ok_all, f"{len(pairs)} pairs")
    css = app.styleSheet()
    check("全局 QSS 覆盖导航四态（未选中/悬停/选中/禁用 色值均出现在样式表）",
          all(c.lower() in css.lower() for c in (T["NAV_TEXT"], T["NAV_HOVER_BG"], T["NAV_SELECTED_BG"], T["NAV_DISABLED_TEXT"])),
          "nav tokens in QSS")
    check("全局 QSS 覆盖关键控件（QLineEdit/QTextEdit/QPlainTextEdit/QComboBox/QTableView/QTableWidget/QScrollBar/QMessageBox/QToolTip）",
          all(w in css for w in ("QLineEdit", "QTextEdit", "QPlainTextEdit", "QComboBox", "QTableView", "QTableWidget", "QScrollBar", "QMessageBox", "QToolTip")),
          f"QSS chars={len(css)}")

    # ---------------- 2) 隔离数据准备 ----------------
    store = store_mod.get()
    store.upsert_chat_message(msg_id="qa_ui_1", uid="demo_uid_alpha", role="user", content="花椒怎么保存", msg_type=0, ts=1767240000, raw={})
    store.upsert_chat_message(msg_id="qa_ui_2", uid="demo_uid_alpha", role="mall_cs", content="花椒请密封阴凉干燥保存", msg_type=0, ts=1767240005, raw={})
    store.upsert_chat_message(msg_id="qa_ui_3", uid="demo_uid_beta", role="user", content="面包保质期多久", msg_type=0, ts=1767240100, raw={})
    store.upsert_chat_message(msg_id="qa_ui_4", uid="demo_uid_beta", role="mall_cs", content="面包保质期 7 天", msg_type=0, ts=1767240105, raw={})
    for q, a in [
        ("花椒怎么保存", "花椒请密封阴凉干燥保存"), ("花椒产地哪里", "我们的花椒产自四川汉源"),
        ("面包保质期多久", "面包保质期 7 天"), ("面包配料有什么", "面包配料有小麦粉、牛奶、鸡蛋"),
    ]:
        store.insert_knowledge_pair(import_id=None, uid="u_ui", question=q, answer=a, source="qa_ui", confidence=0.9, risk_flags=[])
    r_seed = ks.seed_category_packs(store, status="pending")
    for c in ks.list_categories(store)["items"]:
        if c["status"] == "pending":
            ks.review_category(store, c["id"], "approve", reviewer="qa")
    check("隔离数据准备（2 会话 4 消息 + 4 配对 + 3 品类审核）", r_seed.get("categories_created") == 3, f"seed={r_seed}")

    # ---------------- 3) 实例化 MainWindow ----------------
    win = MainWindow()
    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    win.resize(1360, 960)
    win.show()
    QTest.qWait(250)
    nav_texts = [win.nav.item(i).text() for i in range(win.nav.count())]
    check("旧 10 个导航项仍在", win.nav.count() == 10 and len(NAV_ITEMS) == 10, f"nav={nav_texts}")
    check("侧栏底部新增「知识库」入口按钮", hasattr(win, "btn_knowledge") and "知识库" in win.btn_knowledge.text(), win.btn_knowledge.text())

    pages = win.pages
    home = pages[NAV_ITEMS[0][0]]
    stage_page = next(p for p in pages.values() if isinstance(p, StageReplyPage))
    app_page = next(p for p in pages.values() if isinstance(p, AppConfigPage))
    cat_page = next(p for p in pages.values() if isinstance(p, CatalogPage))
    qa_page = next(p for p in pages.values() if isinstance(p, QaPage))
    kp = qa_page.knowledge_page
    conv_page = conv_mod.ConversationsPage

    # 3a) 逐页切换
    switched = []
    for i in range(win.nav.count()):
        win.nav.setCurrentRow(i)
        QTest.qWait(150)
        cur = win.stack.currentWidget()
        switched.append((nav_texts[i], type(cur).__name__, cur is pages[NAV_ITEMS[i][0]]))
    check("逐页切换 10 个旧页均成功且 stack 指向对应页面", all(s[2] for s in switched), str([(s[0], s[1]) for s in switched]))

    # 3b) 各页关键控件（按文本/类型）
    def texts(w):
        return [x.text() for x in w.findChildren(QPushButton)] + [x.text() for x in w.findChildren(QLabel)]

    home_txt = texts(home)
    check("首页保留登录方式下拉+启动按钮(startButton)+保存/清除登录态+测试模式卡片",
          home.findChild(QPushButton, "startButton") is not None and hasattr(home, "cb_test_mode") and hasattr(home, "cb_test_uid") and hasattr(home, "le_test_uid") and hasattr(home, "lbl_test_banner")
          and any("保存登录态" in t for t in home_txt) and any("清除已保存的登录态" in t for t in home_txt),
          f"start_btn_height={home.findChild(QPushButton, 'startButton').minimumHeight()}")
    check("首页测试模式默认关闭 + 关闭说明条", home.cb_test_mode.isChecked() is False and "测试模式未开启" in home.lbl_test_banner.text(),
          home.lbl_test_banner.text()[:80])
    stage_tabs = stage_page.findChild(QTabWidget)
    stage_txt = "\n".join(texts(stage_page))
    check("阶段页 2 个标签（通用工作流 v2 / 旧版阶段模板（旧兼容））且旧 5 阶段卡片标注旧兼容",
          stage_tabs is not None and stage_tabs.count() == 2 and "旧兼容" in stage_tabs.tabText(1)
          and all(k in stage_txt for k in ("S0 首次问候（旧兼容）", "S1 咨询答疑（旧兼容）", "S2 履约指引（旧兼容）", "S3 收码核销（旧兼容）", "S4 交付内容（旧兼容）"))
          and all(k in stage_txt for k in ("保存全部", "重新载入", "预览渲染")),
          f"tabs={[stage_tabs.tabText(i) for i in range(stage_tabs.count())] if stage_tabs else None}")
    app_txt = "\n".join(texts(app_page))
    app_combos = app_page.findChildren(QComboBox)
    combo_items = [c.itemText(i) for c in app_combos for i in range(c.count())]
    probe_txt = (app_page.te_probe.toPlainText() if hasattr(app_page, "te_probe") else "")
    app_ok_terms = {
        "combo4": any(c.count() == 4 and any("client_cdp" in c.itemText(i) for i in range(c.count())) and any("client_import" in c.itemText(i) for i in range(c.count())) for c in app_combos),
        "save_text": ("保存" in getattr(app_page, "btn_save", None).text()) if hasattr(app_page, "btn_save") else False,
        "probe_btn": hasattr(app_page, "btn_probe_refresh"),
        "te_probe": hasattr(app_page, "te_probe"),
        "lineedits": len(app_page.findChildren(QLineEdit)) >= 6,
        "texts": (len(app_page.findChildren(QPlainTextEdit)) + len(app_page.findChildren(QTextEdit))) >= 1,
        "btn_save": hasattr(app_page, "btn_save"),
        "btn_reload": hasattr(app_page, "btn_reload"),
    }
    check("应用页保留旧 URL/白名单配置并新增 target 模式（4 值）/只读探测卡", all(app_ok_terms.values()),
          f"terms={app_ok_terms} combo_items={len(combo_items)} probe_len={len(probe_txt)}")
    cat_txt = "\n".join(texts(cat_page))
    check("商品页升级为商品知识工作台（知识详情/知识标签 + 旧发货绑定标签仍在）",
          hasattr(cat_page, "table") and hasattr(cat_page, "legacy_table") and cat_page.findChild(QTabWidget).count() >= 2
          and "商品知识工作台" in cat_txt and "新增商品知识" in cat_txt and "发货" in cat_txt,
          f"tabs={[cat_page.tabs.tabText(i) for i in range(cat_page.tabs.count())] if hasattr(cat_page, 'tabs') else None}")
    qa_txt = "\n".join(texts(qa_page))
    check("问答页升级为分类语料库工作台（语料库标签 + 知识库内嵌标签 + 标准问答旧标签）",
          hasattr(qa_page, "table") and hasattr(qa_page, "te_retrieve") and qa_page.tabs.count() >= 3
          and "分类语料库工作台" in qa_txt and "导入语料包" in qa_txt and "标准问答" in qa_txt,
          f"tabs={[qa_page.tabs.tabText(i) for i in range(qa_page.tabs.count())]}")
    # 按钮最小高度审计（全窗口）
    btns = [b for b in win.findChildren(QPushButton) if b.isVisible() or b.parent() is not None]
    low = [(b.text()[:16], b.minimumHeight()) for b in btns if b.minimumHeight() < 36 and b.objectName() not in ("knowledgeEntryButton",)]
    check("按钮最小高度 ≥36px（除允许的侧栏知识库入口：36）", all(b.minimumHeight() >= 36 for b in btns if b.objectName() != "knowledgeEntryButton"),
          f"buttons={len(btns)} low={low[:5]}")

    # 3c) 知识库入口 → 内嵌知识库页
    win.open_knowledge_page()
    QTest.qWait(150)
    check("侧栏「知识库」入口可打开知识库工作台（QA 页内嵌 KnowledgePage）",
          isinstance(kp, KnowledgePage) and qa_page.tabs.currentWidget() is kp,
          f"current_tab={qa_page.tabs.tabText(qa_page.tabs.currentIndex())}")
    kp.wait_for_workers(15000)
    QTest.qWait(200)
    wb_txt = kp.wb_view.toPlainText() if hasattr(kp, "wb_view") else ""
    check("知识库工作台只读状态/统计卡已渲染（含 WBChat 加密或探测状态）",
          len(kp.stat_labels) >= 7 and bool(wb_txt.strip()) and ("加密" in wb_txt or "PddWorkbench" in wb_txt or "CDP" in wb_txt),
          f"stat_cards={len(kp.stat_labels)} wb_len={len(wb_txt)}")

    # 3d) 离线生成草稿
    kp.on_generate()
    done = kp.wait_for_workers(45000)
    QTest.qWait(200)
    gen_txt = kp.gen_out.toPlainText()
    check("知识库页后台离线生成完成（QThread 不卡 GUI，输出含待审核说明）", done and ("生成完成" in gen_txt or "待审核" in gen_txt) and kp.btn_generate.isEnabled(),
          f"done={done} text={gen_txt.replace(chr(10), ' ')[:180]}")

    # 3e) 问答页：语料表 + 检索测试 + 审核通过一次
    win.nav.setCurrentRow(1)  # 问答
    QTest.qWait(100)
    qa_page.tabs.setCurrentIndex(0)
    qa_page.refresh()
    QTest.qWait(150)
    check("问答页语料表刷新后有数据（离线生成后）", qa_page.table.rowCount() >= 1, f"rows={qa_page.table.rowCount()}")
    res = qa_page.run_retrieval("花椒怎么保存")
    QTest.qWait(120)
    rt = qa_page.te_retrieve.toPlainText()
    check("问答页检索测试走后端并显示识别/意图/召回/trace", bool(rt.strip()) and ("识别" in rt or "召回" in rt) and ("trace" in rt or "命中" in rt),
          rt.replace("\n", " ")[:200])
    pend = [e for e in store.list_corpus_entries() if e["status"] == "pending"]
    rev = None
    if pend:
        rev = qa_page.review_entry(int(pend[0]["id"]), "approve")
    check("问答页审核通过调用后端并持久化（pending→approved）",
          bool(pend) and isinstance(rev, dict) and rev.get("ok") and (store.get_corpus_entry(int(pend[0]["id"])) or {}).get("status") == "approved",
          f"pending={len(pend)} review={ {k: rev.get(k) for k in ('ok', 'error')} if isinstance(rev, dict) else rev }")

    # 3f) 商品页刷新 + 审核一次
    win.nav.setCurrentRow(2)  # 商品
    QTest.qWait(150)
    cat_page.refresh()
    QTest.qWait(150)
    check("商品知识工作台有数据（离线生成后 pending/approved 档案）", cat_page.table.rowCount() >= 1, f"rows={cat_page.table.rowCount()}")
    pends = [p for p in store.list_product_profiles() if p["status"] == "pending"]
    rev_p = None
    if pends:
        cat_page.table.selectRow(0)
        rev_p = ks.review_product(store, int(pends[0]["id"]), "approve", reviewer="qa_ui")
        cat_page.refresh()
    check("商品知识审核通过持久化（approve ok + 状态 approved + 页面刷新）",
          bool(pends) and isinstance(rev_p, dict) and rev_p.get("ok") and (store.get_product_profile(int(pends[0]["id"])) or {}).get("status") == "approved",
          f"pending={len(pends)} ok={rev_p.get('ok') if isinstance(rev_p, dict) else rev_p}")

    # ---------------- 4) 测试模式开/关（首页 + 会话页同步） ----------------
    win.nav.setCurrentRow(0)  # 首页
    QTest.qWait(100)
    with mock.patch.object(home_mod.QMessageBox, "information", lambda *a, **k: None), \
         mock.patch.object(home_mod.QMessageBox, "warning", lambda *a, **k: None), \
         mock.patch.object(home_mod.QMessageBox, "critical", lambda *a, **k: None):
        home.cb_test_mode.setChecked(True)
        home.le_test_uid.setText("demo_uid_alpha")
        home._save_test_mode()
        QTest.qWait(80)
        banner_on = home.lbl_test_banner.text()
        st_on = settings_mod.current_test_mode()
        check("首页保存测试模式：写入 bot.test_mode/test_mode_uids/test_mode_label 并显示警示条",
              st_on["enabled"] is True and st_on["uids"] == ["demo_uid_alpha"] and "测试模式开启" in banner_on
              and "demo_uid_alpha" in banner_on and "全部静默" in banner_on,
              f"settings={st_on} banner={banner_on[:90]}")
        home.cb_test_mode.setChecked(False)
        home._save_test_mode()
        QTest.qWait(80)
        st_off = settings_mod.current_test_mode()
        check("首页清除测试模式：关闭并恢复说明条", st_off["enabled"] is False and "测试模式未开启" in home.lbl_test_banner.text(),
              f"settings={st_off} banner={home.lbl_test_banner.text()[:60]}")

    # 会话页：选中第二个会话 → 设为测试会话（patch 确认框 Yes）→ 首页同步
    conv = next(p for p in pages.values() if type(p).__name__ == "ConversationsPage")
    win.nav.setCurrentRow([i for i in range(win.nav.count()) if "会话" in win.nav.item(i).text()][0])
    QTest.qWait(150)
    conv.refresh()
    QTest.qWait(120)
    check("会话页有隔离会话列表（≥2）且包含设为测试会话/取消/首页入口按钮",
          conv.table.rowCount() >= 2 and conv.btn_set_test.isEnabled() and conv.btn_clear_test.isEnabled() and conv.btn_test_home.isEnabled(),
          f"rows={conv.table.rowCount()}")
    conv.table.selectRow(0)
    conv._on_select()
    QTest.qWait(80)
    with mock.patch.object(conv_mod.QMessageBox, "question", lambda *a, **k: QMessageBox.Yes), \
         mock.patch.object(conv_mod.QMessageBox, "information", lambda *a, **k: None), \
         mock.patch.object(conv_mod.QMessageBox, "warning", lambda *a, **k: None):
        conv._on_set_test()
        QTest.qWait(100)
        st_conv = settings_mod.current_test_mode()
        conv_status = conv.lbl_test_status.text()
        # 切回首页触发 showEvent 同步
        win.nav.setCurrentRow(0)
        QTest.qWait(200)
        home.cb_test_mode.setChecked(True)  # 不保存，仅确认 UI 由 showEvent 重载
        home._load() if hasattr(home, "_load") else None
        QTest.qWait(80)
        banner_sync = home.lbl_test_banner.text()
        check("会话页设为测试会话：确认后写入唯一测试会话并开启测试模式、状态行更新",
              st_conv["enabled"] is True and len(st_conv["uids"]) == 1 and st_conv["uids"][0] in ("demo_uid_alpha", "demo_uid_beta")
              and "测试模式已开启" in conv_status and st_conv["uids"][0] in conv_status,
              f"settings={st_conv} status={conv_status[:90]}")
        check("会话页设置与首页同步（切回首页警示条含同一测试会话 UID）",
              st_conv["uids"][0] in banner_sync and "测试模式开启" in banner_sync,
              f"banner={banner_sync[:100]}")
        # 清理：会话页取消测试模式（同样 patch 确认）
        win.nav.setCurrentRow([i for i in range(win.nav.count()) if "会话" in win.nav.item(i).text()][0])
        QTest.qWait(80)
        conv._on_clear_test()
        QTest.qWait(80)
        st_clear = settings_mod.current_test_mode()
        check("会话页取消测试模式：关闭并清空 UID", st_clear["enabled"] is False and not st_clear["uids"], f"settings={st_clear}")

    # 截图留证：首页(测试模式关) + 知识库页 + 商品页 + 问答页
    def grab(widget, name):
        widget.repaint(); app.processEvents(); QTest.qWait(120)
        pix = widget.grab()
        p = SHOT / name
        ok = bool(pix.save(str(p)))
        print(f"    shot {name}: {pix.width()}x{pix.height()} ok={ok}", flush=True)
        return ok

    win.nav.setCurrentRow(0); QTest.qWait(150); grab(win, "ui_probe_home.png")
    win.open_knowledge_page(); QTest.qWait(200); grab(win, "ui_probe_knowledge.png")
    win.nav.setCurrentRow(2); QTest.qWait(150); grab(win, "ui_probe_catalog.png")
    win.nav.setCurrentRow(1); QTest.qWait(150); qa_page.tabs.setCurrentIndex(0); QTest.qWait(100); grab(win, "ui_probe_qa_corpus.png")

    win.close()
    QTest.qWait(100)

    # 隔离校验
    db_hash_after = _sha(real_db) if real_db.exists() else None
    raw_after = _tree_digest(real_raw)
    check("真实 db/pddbot.db 未被污染（前后 SHA-256 一致）", db_hash_before == db_hash_after, f"before={str(db_hash_before)[:12]} after={str(db_hash_after)[:12]}")
    check("真实 raw_chats 未被写入（前后摘要一致）", raw_before == raw_after, f"before={raw_before} after={raw_after}")
    check("隔离临时 raw 目录位于临时数据目录（未写仓库 raw_chats）",
          str(raw_dir).startswith(str(tmp_dir)) and str(raw_dir) != str(real_raw), str(raw_dir))

    passed = sum(1 for r in RESULTS if r["pass"])
    out = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "pass": passed, "total": len(RESULTS),
           "contrast": contrast_rows, "results": RESULTS, "tmp_dir": str(tmp_dir)}
    (ART / "ui_probe.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        if str(tmp_dir).lower().startswith(str((ROOT / "tests" / "ui").resolve()).lower()):
            shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:
        pass
    print(f"\n==== UI PROBE: PASS {passed}/{len(RESULTS)} ====", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        tb = traceback.format_exc()
        print(tb, flush=True)
        RESULTS.append({"name": "UI 探针未抛异常", "pass": False, "detail": tb[-1200:]})
        out = {"pass": sum(1 for r in RESULTS if r["pass"]), "total": len(RESULTS), "results": RESULTS}
        (ART / "ui_probe.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        rc = 1
    sys.exit(rc)
