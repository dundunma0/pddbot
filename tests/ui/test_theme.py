"""UI 主题自动化自测（独立脚本，无需 pytest；需要真实 windows 平台插件加载系统字体）。

运行（项目根目录）::

    .venv\\Scripts\\python.exe tests\\ui\\test_theme.py

覆盖：
1. apply_theme 后基础样式 Fusion、显式浅色高对比 QPalette（且能覆盖预先设置的深色 palette）。
2. 字体族（Microsoft YaHei UI / Microsoft YaHei / Segoe UI）与实际解析 family、字号。
3. 主窗口/对话框关键按钮 minimumHeight ≥ 36，首页启动按钮 58。
4. 导航四态 QSS 解析 + WCAG 对比度（未选中/悬停/选中/禁用）。
5. 逐页遍历 QLabel/QPushButton/QLineEdit/QTextEdit/QPlainTextEdit/QComboBox/
   QCheckBox/QRadioButton/QTableWidget/QGroupBox：实际 widget.palette() 前景 + 有效背景，
   计算相对亮度与对比度，逐项断言（正文 ≥4.5:1，大字号 ≥3.0:1；禁用 ≥3.0:1）。
6. 所有页面可实例化并完成切换截图（保存到 tests/ui/evidence/selftest/）。
7. 弹窗：CatalogEditDialog / QaEditDialog / QMessageBox / QComboBox 下拉打开态，
   校验背景/文字/主按钮颜色与按钮高度。
8. 深色系统 palette 覆盖证明：对比 evidence（正常）与 evidence/dark_precheck
   （先设深色 palette 再 apply_theme）的同名截图；像素差异 ≤0.15%（实测同主题
   两次进程截图因 ClearType 亚像素抗锯齿也有 0.034%–0.049% 差异，主色集合一致，
   弹窗截图为 0 差异）。

测试全程使用 tests/ui 下的临时 DB（结束后删除）；不读写真实 db/settings/.env。
"""
from __future__ import annotations

import re
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
UI_DIR = ROOT / "tests" / "ui"
EVIDENCE = UI_DIR / "evidence"
SELFTEST_DIR = EVIDENCE / "selftest"

from scripts import ui_preview as preview  # noqa: E402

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
    return cond


# ---------------------------------------------------------------------------
# 颜色/对比度工具
# ---------------------------------------------------------------------------
def _hex(color) -> str:
    return color.name().upper()


def _luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def ratio(fg: str, bg: str) -> float:
    la, lb = _luminance(fg), _luminance(bg)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def qss_block(qss: str, selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", qss, re.S)
    return m.group(1) if m else ""


def qss_prop(block: str, prop: str) -> str:
    m = re.search(r"(?:^|[;\s])" + re.escape(prop) + r"\s*:\s*([^;]+);", block)
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------------------
# 控件背景/前景解析
# ---------------------------------------------------------------------------
def _card_ancestor_bg(widget):
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QDialog, QGroupBox, QMainWindow

    p = widget.parentWidget()
    while p is not None:
        if p.objectName() in ("statCard", "stageCard") or isinstance(p, QGroupBox):
            c = p.palette().color(QPalette.Window)
            if c.alpha() == 255:
                return c
        if isinstance(p, (QDialog, QMainWindow)):
            break
        p = p.parentWidget()
    return None


def resolve_pair(widget):
    """返回 (kind, fg_hex, bg_hex, pixel_size, weight, disabled, note)。"""
    from PySide6.QtGui import QFontInfo, QPalette
    from PySide6.QtWidgets import (
        QAbstractButton,
        QCheckBox,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QRadioButton,
        QTableWidget,
        QTextEdit,
    )

    t = None
    try:
        from gui import theme
        t = theme.TOKENS
    except Exception:
        pass

    pal = widget.palette()
    fi = QFontInfo(widget.font())
    px = fi.pixelSize()
    weight = int(widget.font().weight())
    disabled = not widget.isEnabled()
    role = widget.property("role")
    variant = widget.property("variant")

    if isinstance(widget, QLabel):
        fg = pal.color(QPalette.WindowText)
        if role == "codeHint":
            bg = pal.color(QPalette.Window)
        else:
            bg = _card_ancestor_bg(widget) or pal.color(QPalette.Window)
        detail = f"QLabel role={role or '默认'}"
    elif isinstance(widget, (QCheckBox, QRadioButton)):
        fg = pal.color(QPalette.ButtonText)
        bg = _card_ancestor_bg(widget) or (widget.parentWidget().palette().color(QPalette.Window)
                                           if widget.parentWidget() else pal.color(QPalette.Window))
        detail = f"{type(widget).__name__}"
    elif isinstance(widget, QAbstractButton):
        fg = pal.color(QPalette.ButtonText)
        bg = pal.color(QPalette.Button)
        detail = f"{type(widget).__name__} variant={variant or 'secondary'}" + (
            " startButton" if widget.objectName() == "startButton" else "")
    elif isinstance(widget, QComboBox):
        fg = pal.color(QPalette.Text)
        bg = pal.color(QPalette.Base)
        detail = "QComboBox"
    elif isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit)):
        fg = pal.color(QPalette.Text)
        bg = pal.color(QPalette.Base)
        if widget.objectName() == "consoleOutput":
            detail = f"{type(widget).__name__} consoleOutput"
        elif isinstance(widget, QLineEdit) and widget.isReadOnly():
            detail = "QLineEdit readOnly"
        else:
            detail = type(widget).__name__
    elif isinstance(widget, QTableWidget):
        fg = pal.color(QPalette.Text)
        bg = pal.color(QPalette.Base)
        detail = "QTableWidget"
    elif isinstance(widget, QGroupBox):
        fg = pal.color(QPalette.WindowText)
        bg = pal.color(QPalette.Window)
        detail = "QGroupBox"
    else:
        return None
    return (type(widget).__name__, _hex(fg), _hex(bg), px, weight, disabled, detail)


def iter_audit_widgets(root):
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QTableWidget,
        QTextEdit,
        QWidget,
    )

    wanted = (QLabel, QAbstractButton, QLineEdit, QTextEdit, QPlainTextEdit,
              QComboBox, QTableWidget, QGroupBox)
    for w in root.findChildren(QWidget):
        if not isinstance(w, wanted):
            continue
        if not w.isVisible():
            continue
        if isinstance(w, (QLabel, QAbstractButton)):
            text = w.text() if hasattr(w, "text") else ""
            if not str(text).strip():
                continue
        yield w


def run_contrast_audit(win, log_rows: bool = True):
    """遍历主窗口所有页面控件，返回 (总检查数, 通过数, 失败列表, 聚合行)。"""
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QTableWidget
    from gui import theme

    total = 0
    ok = 0
    failures: list[str] = []
    agg: dict[tuple, dict] = {}

    def add(page_name: str, label: str, fg: str, bg: str, px: int, weight: int,
            disabled: bool, extra_threshold: float | None = None):
        nonlocal total, ok
        if bg.upper() == "#000000" or len(bg) != 7:
            bg = "#F2F4F8"
        large = px >= 24 or (px >= 18.66 and weight >= 600)
        need = 3.0 if large else 4.5
        if disabled:
            need = 3.0
        if extra_threshold is not None:
            need = extra_threshold
        r = ratio(fg, bg)
        passed = r >= need - 1e-9
        total += 1
        ok += 1 if passed else 0
        key = (label, fg, bg, px, weight, disabled, need)
        if key not in agg:
            agg[key] = {"count": 0, "ratio": r, "passed": passed, "pages": set()}
        agg[key]["count"] += 1
        agg[key]["pages"].add(page_name)
        if not passed:
            failures.append(f"{page_name} | {label} | fg {fg} on bg {bg} | ratio {r:.2f} < {need}")

    from PySide6.QtTest import QTest

    for page in win.pages.values():
        idx = win.stack.indexOf(page)
        if idx >= 0:
            win.nav.setCurrentRow(idx)
            QTest.qWait(90)
        page_name = type(page).__name__
        for w in iter_audit_widgets(page):
            pair = resolve_pair(w)
            if pair is None:
                continue
            kind, fg, bg, px, weight, disabled, detail = pair
            label = f"{page_name} · {detail}"
            add(page_name, f"{kind} {detail}", fg, bg, px, weight, disabled)
            if isinstance(w, QTableWidget):
                pal = w.palette()
                add(page_name, "QTableWidget 隔行", _hex(pal.color(QPalette.Text)),
                    _hex(pal.color(QPalette.AlternateBase)), px, weight, False)
                add(page_name, "QTableWidget 选中行", _hex(pal.color(QPalette.HighlightedText)),
                    _hex(pal.color(QPalette.Highlight)), px, weight, False)
                # 表头：用主题 token（QSS 实际生效值）
                if "TABLE_HEADER_BG" in theme.TOKENS:
                    add(page_name, "QHeaderView（QSS token）", theme.TOKENS["TEXT"],
                        theme.TOKENS["TABLE_HEADER_BG"], 13, 600, False)

    if log_rows:
        log("  聚合对比度表（按 控件/角色 + 前景/背景 + 字号 聚合）：")
        log("  | 控件/角色 | 前景 | 背景 | 字号px | 期望 | 对比度 | 实例数 | 结果 |")
        log("  |---|---|---|---|---|---|---|---|")
        for (label, fg, bg, px, weight, disabled, need), v in sorted(
                agg.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            log(f"  | {label} | {fg} | {bg} | {px} | {need:.1f} | {v['ratio']:.2f}:1 | "
                f"{v['count']} | {'PASS' if v['passed'] else 'FAIL'} |")
    return total, ok, failures, agg


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    log("=" * 78)
    log("pddbot UI 主题自测（tests/ui/test_theme.py）")
    log("=" * 78)

    real_db = ROOT / "db" / "pddbot.db"
    db_before = preview._sha256(real_db)
    tmp_dir = preview._isolate_data_dir()
    SELFTEST_DIR.mkdir(parents=True, exist_ok=True)

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFontDatabase, QFontInfo, QPalette
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QDialogButtonBox,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPushButton,
        QStyleFactory,
        QWidget,
    )

    from gui import theme
    from gui.main_window import NAV_ITEMS, MainWindow
    from gui.pages.catalog import CatalogEditDialog
    from gui.pages.qa import QaEditDialog
    from gui.theme import TOKENS

    # ---------------- 1. 先设深色系统 palette，再 apply_theme ----------------
    log("\n[1] 主题覆盖：预先设置深色系统 palette → apply_theme")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("pddbot")
    app.setOrganizationName("pddbot")
    preview._set_dark_system_palette(app)
    pre_window = app.palette().color(QPalette.Window).name().upper()
    check(pre_window == "#1E1E1E", "调用 apply_theme 前 QApplication palette 为模拟深色",
          f"Window={pre_window}")

    style_ret = theme.apply_theme(app)
    app.processEvents()
    check(style_ret.lower() == "fusion", "基础样式固定为 Fusion（theme.apply_theme 返回）", style_ret)
    check(theme.applied_style_name(app).lower() == "fusion", "applied_style_name == fusion")
    check("Fusion" in QStyleFactory.keys(), "QStyleFactory 可用 Fusion")
    check(app.style().metaObject().className() in ("QFusionStyle", "QStyleSheetStyle"),
          "app.style() 基础样式为 Fusion / 被 QSS 包装为 QStyleSheetStyle",
          app.style().metaObject().className())
    check(bool(app.styleSheet().strip()), "全局 QSS 已生效", f"{len(app.styleSheet())} chars")

    # 独立验证：不挂 QSS 的临时 QApplication 已不可得，这里检查 setStyle 后的记录 + Fusion 存在
    pal = app.palette()
    pal_checks = [
        ("Window", QPalette.Window, TOKENS["BG"]),
        ("WindowText", QPalette.WindowText, TOKENS["TEXT"]),
        ("Base", QPalette.Base, TOKENS["SURFACE"]),
        ("AlternateBase", QPalette.AlternateBase, TOKENS["SURFACE_ALT"]),
        ("Text", QPalette.Text, TOKENS["TEXT"]),
        ("Button", QPalette.Button, TOKENS["SURFACE"]),
        ("ButtonText", QPalette.ButtonText, TOKENS["TEXT"]),
        ("Highlight", QPalette.Highlight, TOKENS["PRIMARY"]),
        ("HighlightedText", QPalette.HighlightedText, "#FFFFFF"),
        ("ToolTipBase", QPalette.ToolTipBase, TOKENS["TEXT"]),
        ("ToolTipText", QPalette.ToolTipText, "#FFFFFF"),
        ("PlaceholderText", QPalette.PlaceholderText, TOKENS["TEXT_PLACEHOLDER"]),
        ("Link", QPalette.Link, TOKENS["LINK"]),
    ]
    bad_pal = []
    for name, role, expect in pal_checks:
        actual = pal.color(role).name().upper()
        if actual != expect.upper():
            bad_pal.append(f"{name}: {actual} != {expect}")
    check(not bad_pal, "关键 QPalette 角色与浅色主题一致（深色预设被覆盖）",
          "；".join(bad_pal) if bad_pal else f"共 {len(pal_checks)}/{len(pal_checks)} 项")
    check(not pal.color(QPalette.Window).lightness() < 128,
          "palette Window 为浅色", f"L={pal.color(QPalette.Window).lightness()}")

    # ---------------- 2. 字体 ----------------
    log("\n[2] 字体族 / 字号")
    fams = app.font().families()
    check("Microsoft YaHei UI" in fams and "Microsoft YaHei" in fams and "Segoe UI" in fams,
          "应用字体族优先级包含 Microsoft YaHei UI / Microsoft YaHei / Segoe UI", str(fams))
    db_fams = QFontDatabase.families()
    check("Microsoft YaHei UI" in db_fams and "Segoe UI" in db_fams,
          "系统 QFontDatabase 可用 Microsoft YaHei UI / Segoe UI")
    check(QFontInfo(app.font()).pixelSize() == 14, "应用基础字号 14px",
          f"{QFontInfo(app.font()).pixelSize()}px")

    # ---------------- 构建主窗口（临时 DB 空态 → 写入样例 → 刷新） ----------------
    win = MainWindow()
    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    win.resize(1280, 820)
    win.show()
    QTest.qWait(150)
    check(win.width() == 1280 and win.height() == 820, "主窗口默认逻辑尺寸 1280x820（≥1200x760）",
          f"{win.width()}x{win.height()}")

    preview._seed_sample_data()
    preview._refresh_all(win)
    preview._decorate_outputs(win)
    QTest.qWait(120)

    body_label = None
    for lbl in win.findChildren(QLabel):
        if lbl.property("role") == "subtitle":
            body_label = lbl
            break
    resolved_family = QFontInfo(body_label.font()).family() if body_label else ""
    check(resolved_family in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"),
          "实际解析到的正文字体 family ∈ 要求的字体集合", resolved_family)
    check(QFontInfo(body_label.font()).pixelSize() == 14, "正文实际字号 14px",
          f"{QFontInfo(body_label.font()).pixelSize()}px")
    title_lbl = next((l for l in win.findChildren(QLabel) if l.property("role") == "pageTitle"), None)
    check(title_lbl is not None and QFontInfo(title_lbl.font()).pixelSize() == 22,
          "页面标题实际字号 22px", str(QFontInfo(title_lbl.font()).pixelSize()) if title_lbl else "n/a")
    nav_font_px = QFontInfo(win.nav.font()).pixelSize()
    check(14 <= nav_font_px <= 15, "导航字号 14–15px", f"{nav_font_px}px")

    # ---------------- 3. 按钮高度 ----------------
    log("\n[3] 按钮最小高度 / 层级")
    btn_checks = []
    for b in win.findChildren(QPushButton):
        if not b.isVisible():
            continue
        btn_checks.append((b.text(), b.objectName(), b.minimumHeight(), b.property("variant")))
    bad_btns = [x for x in btn_checks if x[2] < 36]
    check(not bad_btns, f"主窗口全部可见按钮 minimumHeight ≥36（共 {len(btn_checks)} 个）",
          f"失败: {bad_btns}" if bad_btns else "全部通过")
    main_btns = [x for x in btn_checks if x[1] != "startButton" and x[3] in ("primary", "accent")]
    bad_main = [x for x in main_btns if x[2] < 44 or x[2] > 58]
    check(not bad_main, f"主操作按钮（保存/测试/新增等）minimumHeight ∈ [44,58]（共 {len(main_btns)} 个）",
          f"失败: {bad_main}" if bad_main else "全部通过: " + ", ".join(f"{x[0]}={x[2]}px" for x in main_btns))
    start_btn = win.pages[next(iter(win.pages))].btn if hasattr(win.pages[next(iter(win.pages))], "btn") else None
    check(start_btn is not None and start_btn.objectName() == "startButton" and start_btn.minimumHeight() == 58,
          "首页启动按钮保留 startButton 语义且 minimumHeight == 58",
          f"{start_btn.minimumHeight() if start_btn else 'n/a'}px")
    check("startButton" in [x[1] for x in btn_checks], "可见按钮集合包含 startButton")
    variants = {x[3] for x in btn_checks}
    check("primary" in variants and "accent" in variants,
          "主操作(primary)与次级强调(accent)/默认按钮层级存在", str(sorted(str(v) for v in variants)))

    # ---------------- 4. 导航四态 ----------------
    log("\n[4] 左侧导航四态 QSS 解析 + 对比度")
    qss = theme.build_stylesheet()
    nav_rules = [
        ("未选中", "QListWidget#navList::item", TOKENS["SIDEBAR"]),
        ("悬停", "QListWidget#navList::item:hover:!selected", None),
        ("选中", "QListWidget#navList::item:selected", None),
        ("禁用", "QListWidget#navList::item:disabled", TOKENS["SIDEBAR"]),
    ]
    nav_ok = 0
    for state, sel, default_bg in nav_rules:
        block = qss_block(qss, sel)
        fg = qss_prop(block, "color")
        bg = qss_prop(block, "background-color") or default_bg or ""
        if bg in ("transparent", ""):
            bg = TOKENS["SIDEBAR"]
        r = ratio(fg, bg) if fg and bg else 0.0
        passed = r >= 4.5
        nav_ok += 1 if passed else 0
        log(f"  [{ 'PASS' if passed else 'FAIL' }] 导航·{state}: 前景 {fg} / 背景 {bg} → {r:.2f}:1 (需 ≥4.5)")
        check(passed, f"导航·{state} 对比度 ≥4.5:1", f"{r:.2f}:1")
    check(nav_ok == 4, "导航四态全部达标", f"{nav_ok}/4")

    # ---------------- 5. 逐页控件对比度 ----------------
    log("\n[5] 逐页控件对比度审计（实际 widget.palette() 前景 / 有效背景）")
    total, ok, failures, agg = run_contrast_audit(win)
    check(not failures, f"控件对比度全部通过：{ok}/{total}",
          "；".join(failures[:8]) if failures else "无失败项")
    check(total >= 100, "审计覆盖足够多的控件实例", f"{total} 个")

    # ---------------- 6. 页面切换截图 ----------------
    log("\n[6] 全部页面实例化 / 切换 / 截图")
    page_shot_names = {
        "HomePage": "01_home.png", "CatalogPage": "03_catalog.png", "QaPage": "04_qa.png",
        "ModelPage": "02_model.png", "StageReplyPage": "08_stage_reply.png",
        "NotifyPage": "09_notify.png", "AppConfigPage": "10_app_config.png",
        "ConversationsPage": "07_conversations.png", "LogsPage": "06_logs.png",
        "SettingsPage": "05_settings.png",
    }
    check(len(win.pages) == len(NAV_ITEMS) == 10, "导航 10 项全部保留", f"{len(win.pages)} 页")
    switched = 0
    for i in range(win.nav.count()):
        win.nav.setCurrentRow(i)
        QTest.qWait(120)
        win.repaint()
        app.processEvents()
        pix = win.grab()
        page = win.stack.currentWidget()
        name = page_shot_names.get(type(page).__name__, f"page_{i}.png")
        saved = pix.save(str(SELFTEST_DIR / name))
        good = (not pix.isNull()) and saved and pix.width() >= 1280 and pix.height() >= 800
        switched += 1 if good else 0
        if not good:
            log(f"  [FAIL] 页面 {type(page).__name__} 切换/截图异常 size={pix.width()}x{pix.height()} saved={saved}")
    check(switched == 10, "10 个页面切换并成功截图", f"{switched}/10 → {SELFTEST_DIR}")

    # ---------------- 7. 弹窗 / 下拉 ----------------
    log("\n[7] 弹窗 / 下拉打开态（主题继承）")
    from core import store as store_mod
    st = store_mod.get()
    rows = st.list_catalog_items()
    row_data = dict(rows[0]) if rows else None

    dlg = CatalogEditDialog(win, row_data=row_data)
    dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg.show()
    QTest.qWait(120)
    ok_btn = dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
    dlg_btn_ok = (ok_btn is not None and ok_btn.minimumHeight() >= 36
                  and ok_btn.property("variant") == "primary"
                  and ok_btn.palette().color(QPalette.Button).name().upper() == TOKENS["PRIMARY"])
    check(dlg_btn_ok, "CatalogEditDialog 的 OK 按钮为 primary 蓝色且 minimumHeight ≥36",
          f"minH={ok_btn.minimumHeight() if ok_btn else 'n/a'} bg={ok_btn.palette().color(QPalette.Button).name() if ok_btn else 'n/a'}")
    all_dlg_btns = [b for b in dlg.findChildren(QPushButton)]
    check(all(b.minimumHeight() >= 36 for b in all_dlg_btns),
          f"CatalogEditDialog 内 {len(all_dlg_btns)} 个按钮 minimumHeight ≥36")
    dlg_img = dlg.grab().toImage()
    dlg_bg = dlg_img.pixelColor(4, 4).name().upper()
    check(dlg_bg == TOKENS["BG"], "CatalogEditDialog 窗口背景为浅色 BG（非系统深色）", dlg_bg)
    dlg.close()

    qa_dlg = QaEditDialog(win, catalog_id=(row_data or {}).get("id"))
    qa_dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    qa_dlg.show()
    QTest.qWait(120)
    qa_ok = qa_dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
    check(qa_ok is not None and qa_ok.minimumHeight() >= 36 and qa_ok.property("variant") == "primary",
          "QaEditDialog 的 OK 按钮为 primary 且 minimumHeight ≥36",
          f"minH={qa_ok.minimumHeight() if qa_ok else 'n/a'}")
    check(all(b.minimumHeight() >= 36 for b in qa_dlg.findChildren(QPushButton)),
          "QaEditDialog 内全部按钮 minimumHeight ≥36")
    qa_dlg.close()

    # QMessageBox 继承 app palette / QSS
    box = QMessageBox(QMessageBox.Warning, "校验", "匹配值不能为空", QMessageBox.Ok, win)
    box.setAttribute(Qt.WA_DontShowOnScreen, True)
    box.show()
    QTest.qWait(120)
    box_pix = box.grab()
    box_img = box_pix.toImage()
    box_btn = box.findChild(QPushButton)
    from collections import Counter
    colors = Counter()
    for y in range(0, box_img.height(), 2):
        for x in range(0, box_img.width(), 2):
            colors[box_img.pixelColor(x, y).name().upper()] += 1
    box_bg_ok = colors.get(TOKENS["BG"], 0) > 100
    box_primary_ok = colors.get("#1D5BBF", 0) > 100
    box_text_ok = colors.get(TOKENS["TEXT"], 0) > 10
    check(box_bg_ok and box_primary_ok and box_text_ok,
          "QMessageBox 继承浅色主题（BG 底 + 深色字 + 主色默认按钮）",
          f"bg={colors.get(TOKENS['BG'], 0)} primary={colors.get('#1D5BBF', 0)} text={colors.get(TOKENS['TEXT'], 0)} px")
    check(box_btn is not None and box_btn.height() >= 36,
          "QMessageBox 默认按钮渲染高度 ≥36", f"{box_btn.height() if box_btn else 'n/a'}px")
    box.close()

    # 下拉打开态
    from gui.pages.qa import QaPage
    qa_page = next(p for p in win.pages.values() if isinstance(p, QaPage))
    win.nav.setCurrentRow(win.stack.indexOf(qa_page))
    QTest.qWait(100)
    combo = qa_page.cb_filter
    combo.showPopup()
    QTest.qWait(200)
    popup = combo.view().window()
    pop_img = popup.grab().toImage()
    pop_colors = Counter()
    for y in range(0, pop_img.height(), 2):
        for x in range(0, pop_img.width(), 2):
            pop_colors[pop_img.pixelColor(x, y).name().upper()] += 1
    pop_ok = (pop_colors.get(TOKENS["SURFACE"], 0) > 100
              and pop_colors.get(TOKENS["PRIMARY"], 0) > 50
              and pop_colors.get("#FFFFFF", 0) > 20)
    check(pop_ok, "QComboBox 下拉列表为浅色高对比（白底 + 蓝底白字选中）",
          f"surface={pop_colors.get(TOKENS['SURFACE'], 0)} primary={pop_colors.get(TOKENS['PRIMARY'], 0)} white={pop_colors.get('#FFFFFF', 0)}")
    if not pop_ok:
        pop_img.save(str(SELFTEST_DIR / "combobox_popup_failed.png"))
    combo.hidePopup()
    QTest.qWait(80)

    # 禁用态可辨：阶段模板编辑框（auto 模式被禁用）
    from gui.pages.stage_reply import StageReplyPage
    stage_page = next(p for p in win.pages.values() if isinstance(p, StageReplyPage))
    disabled_edits = [w for w in stage_page.findChildren(QWidget)
                      if hasattr(w, "isEnabled") and not w.isEnabled()
                      and isinstance(w, type(stage_page.cards["S0_GREET"].te_template))]
    dis_ok = True
    dis_info = []
    for w in disabled_edits:
        r = ratio(_hex(w.palette().color(QPalette.Text)), _hex(w.palette().color(QPalette.Base)))
        dis_info.append(f"{r:.2f}:1")
        if r < 3.0:
            dis_ok = False
    check(dis_ok, f"禁用态输入控件保持可辨（≥3.0，共 {len(disabled_edits)} 个）", ", ".join(dis_info))

    # ---------------- 8. 深色系统主题覆盖：截图对比 ----------------
    log("\n[8] 深色系统 palette 覆盖证明：正常截图 vs 先设深色再 apply_theme 截图")
    cmp_names = ["01_home.png", "02_model.png", "03_catalog.png", "08_stage_reply.png",
                 "10_app_config.png", "11_catalog_edit_dialog.png", "12_qa_edit_dialog.png",
                 "13_messagebox.png", "14_combobox_popup.png"]
    dark_dir = EVIDENCE / "dark_precheck"
    if not dark_dir.is_dir():
        check(False, "dark_precheck 证据目录存在",
              "缺少 tests/ui/evidence/dark_precheck，请先运行 scripts/ui_preview.py --dark-precheck")
    else:
        from PySide6.QtGui import QImage
        from collections import Counter

        def _top_colors(img, k: int = 12) -> set[str]:
            c = Counter()
            for y in range(0, img.height(), 4):
                for x in range(0, img.width(), 4):
                    c[img.pixelColor(x, y).name().upper()] += 1
            return {name for name, _ in c.most_common(k)}

        # 同主题两次进程截图也会因 ClearType 亚像素抗锯齿（窗口位置不同）产生
        # 约 0.034%–0.049% 的像素级差异（实测 normal-vs-normal），因此允许
        # ≤0.15% 的像素差异，并额外要求主色集合完全一致。
        TOL = 0.0015
        all_ok = True
        all_dominant = True
        for name in cmp_names:
            a_path, b_path = EVIDENCE / name, dark_dir / name
            if not (a_path.is_file() and b_path.is_file()):
                check(False, f"{name} 对比文件存在", f"{a_path.is_file()=} {b_path.is_file()=}")
                all_ok = False
                continue
            a, b = QImage(str(a_path)), QImage(str(b_path))
            if a.size() != b.size():
                check(False, f"{name} 尺寸一致", f"{a.size()} vs {b.size()}")
                all_ok = False
                continue
            diff = 0
            max_delta = 0
            for y in range(a.height()):
                for x in range(a.width()):
                    ca, cb = a.pixelColor(x, y), b.pixelColor(x, y)
                    if ca != cb:
                        diff += 1
                        max_delta = max(max_delta, abs(ca.red() - cb.red()),
                                        abs(ca.green() - cb.green()), abs(ca.blue() - cb.blue()))
            ratio_diff = diff / (a.width() * a.height())
            passed = ratio_diff <= TOL
            all_ok = all_ok and passed
            dom_same = _top_colors(a) == _top_colors(b)
            all_dominant = all_dominant and dom_same
            log(f"  [{'PASS' if passed else 'FAIL'}] {name}: 差异像素 {diff}/{a.width()*a.height()} "
                f"({ratio_diff*100:.4f}%), 最大通道差 {max_delta}, 主色集合一致={dom_same}")
        check(all_ok, f"深色 palette 预设下截图与正常主题一致（像素差异 ≤{TOL*100:.2f}%，" 
              "与同主题运行间 ClearType 噪声 0.034–0.049% 同量级）",
              f"{len(cmp_names)} 张对比")
        check(all_dominant, "9 张对比图主色集合（top-12，抽样每 4 像素）完全一致",
              "正常主题与先设深色 palette 后 apply_theme 的主色一致")

    # 再次确认调色板在 apply_theme 后不被深色污染（调用点之后读取）
    preview._set_dark_system_palette(app)
    theme.apply_theme(app)
    pal2 = app.palette()
    check(pal2.color(QPalette.Window).name().upper() == TOKENS["BG"]
          and pal2.color(QPalette.WindowText).name().upper() == TOKENS["TEXT"]
          and pal2.color(QPalette.Base).name().upper() == TOKENS["SURFACE"],
          "重复 apply_theme 后可再次覆盖深色 palette（Window/WindowText/Base）",
          f"{pal2.color(QPalette.Window).name()} / {pal2.color(QPalette.WindowText).name()} / {pal2.color(QPalette.Base).name()}")

    # 清理
    win.close()
    app.processEvents()
    try:
        store_mod._default._conn.close()
    except Exception:
        pass
    shutil.rmtree(tmp_dir, ignore_errors=True)

    db_after = preview._sha256(real_db)
    check(db_before == db_after, "真实 db/pddbot.db 未被修改（SHA-256 前后一致）",
          f"{(db_before or 'none')[:12]}...")

    # ---------------- 汇总 ----------------
    log("\n" + "=" * 78)
    log(f"断言结果：PASS {PASS} / {PASS + FAIL}" + ("（全部通过）" if FAIL == 0 else f"，FAIL {FAIL}"))
    log(f"控件对比度：{ok}/{total}" + ("（全部通过）" if ok == total else "（存在失败）"))
    log(f"导航四态：{nav_ok}/4；页面切换截图：{switched}/10")
    log(f"自测截图目录：{SELFTEST_DIR}")
    log("=" * 78)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
