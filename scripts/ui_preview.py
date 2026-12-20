"""UI 主题截图预览脚本（隔离临时数据库，不读写真实 db / settings）。

用法（在项目根目录执行）::

    .venv\\Scripts\\python.exe scripts\\ui_preview.py
    .venv\\Scripts\\python.exe scripts\\ui_preview.py --out tests\\ui\\evidence --dark-precheck

说明
----
* 不使用 ``QT_QPA_PLATFORM=offscreen``：该平台在 Windows 上不加载系统字体
  （中文会缺字 / 字体族解析为空）。本脚本使用真实的 ``windows`` 平台插件，
  但给窗口设置 ``WA_DontShowOnScreen``，因此字体、样式与真实运行完全一致，
  又不会在桌面上弹出窗口干扰用户已打开的 pddbot 实例。
* 数据库重定向到临时目录：``core.config.DB_PATH`` 在使用前被替换，
  ``core.store`` 单例也用临时 DB 重新创建；真实 ``db/pddbot.db`` 只做
  SHA-256 只读校验，确保前后未变化。
* 截图全部基于占位示例数据（example.invalid 域名、demo_buyer_xxx 假 uid），
  不含任何真实密钥 / webhook / 买家信息。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _prepare_safe_env() -> None:
    """在导入 core.config 之前把 .env 可能灌入的敏感项设为空。

    core.config 使用 ``load_dotenv(override=False)``，先占位的变量不会被 .env 覆盖，
    这样即使在隔离 DB 里回退到环境变量，也绝不会把真实 Key / webhook 显示到界面。
    """
    safe = {
        "DEEPSEEK_API_KEY": "",
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
        "DEEPSEEK_MODEL": "deepseek-chat",
        "ESCALATE_WEBHOOK": "",
        "BOT_ENABLED": "true",
        "DRY_RUN": "true",
        "WHITELIST_UIDS": "",
    }
    for k, v in safe.items():
        os.environ[k] = v


def _isolate_data_dir() -> Path:
    """把 config 的数据库/登录态/抓包路径重定向到临时目录。"""
    _prepare_safe_env()
    import core.config as config

    ui_dir = ROOT / "tests" / "ui"
    ui_dir.mkdir(parents=True, exist_ok=True)
    # 放在 tests/ui 下的临时目录：位于项目根内，默认路径展示为相对路径，
    # 且不包含系统用户名；脚本结束（非 --keep-temp）即删除。
    tmp = Path(tempfile.mkdtemp(prefix=".tmp_preview_", dir=str(ui_dir)))
    config.DB_DIR = tmp
    config.DB_PATH = tmp / "pddbot.db"
    config.STORAGE_STATE_PATH = tmp / "storage_state.json"
    config.CAPTURES_DIR = tmp / "captures"
    config.CAPTURES_DIR.mkdir(parents=True, exist_ok=True)
    config.LOGS_DIR = tmp / "logs"
    config.LOGS_DIR.mkdir(parents=True, exist_ok=True)

    from core import store as store_mod

    store_mod._default = store_mod.Store(config.DB_PATH)
    return tmp


def _seed_sample_data() -> None:
    """往临时 DB 写入无敏感占位数据（仅用于截图展示表格/会话/统计）。"""
    from core import store as store_mod

    st = store_mod.get()
    now = st.now()

    # 商品映射（占位域名，非真实链接；不要出现真实商品/买家信息）
    cid1 = st.upsert_catalog_item(
        match_type="goods_id",
        match_value="100000000001",
        share_body=(
            "【示例文案·非真实资料】\n"
            "感谢购买「示例课程 A」。资料领取占位地址：https://example.invalid/share/demo-a\n"
            "（本段仅为界面演示数据）"
        ),
        product_url="https://example.invalid/item/demo-a",
        description="示例课程 A · 基础入门（含中文字幕）",
    )
    cid2 = st.upsert_catalog_item(
        match_type="sku_id",
        match_value="200000000002",
        share_body=(
            "【示例文案·非真实资料】\n"
            "感谢购买「示例课程 B」。资料领取占位地址：https://example.invalid/share/demo-b\n"
            "（本段仅为界面演示数据）"
        ),
        product_url="",
        description="示例课程 B · 进阶实操（资料约 8G）",
    )
    st.upsert_catalog_item(
        match_type="keyword",
        match_value="示例,入门",
        share_body=(
            "【示例文案·非真实资料】\n"
            "关键字命中示例：资料领取占位地址 https://example.invalid/share/demo-keyword\n"
            "（本段仅为界面演示数据）"
        ),
        product_url="",
        description="",
    )

    # 店铺 QA（全店 + 按商品；留一条空答复展示「待填写」状态）
    st.insert_qa_item(
        "核销后多久能收到资料？",
        "示例答复：核销成功后系统会自动发送资料链接，通常几秒内到账。",
        enabled=1,
    )
    st.insert_qa_item(
        "如何获取 16 位卡密？",
        "示例答复：进入订单详情页，按页面引导获取卡密并发送给客服。",
        enabled=1,
    )
    st.insert_qa_item(
        "示例课程 A 是哪个网盘？",
        "示例答复：夸克网盘（界面演示数据）。",
        enabled=1,
        catalog_id=cid1,
    )
    st.insert_qa_item(
        "示例课程 A 有字幕吗？",
        "示例答复：有中文字幕。",
        enabled=1,
        catalog_id=cid1,
    )
    st.insert_qa_item(
        "示例课程 B 资料多大？",
        "",
        enabled=1,
        catalog_id=cid2,
    )

    # 会话记录（假 uid + 演示文案）
    chats = [
        ("demo-msg-001", "demo_buyer_001", "user", "你好，请问示例课程 A 有字幕吗？", now - 600),
        ("demo-msg-002", "demo_buyer_001", "bot", "您好，示例课程 A 包含中文字幕，下单后系统会自动发送资料链接。", now - 590),
        ("demo-msg-003", "demo_buyer_001", "mall_cs", "人工客服：您好，已为您核对，资料领取方式见订单页。", now - 560),
        ("demo-msg-004", "demo_buyer_001", "user", "好的，谢谢！", now - 540),
        ("demo-msg-005", "demo_buyer_002", "user", "核销码在哪里查看？", now - 400),
        ("demo-msg-006", "demo_buyer_002", "bot", "请在订单详情页按引导图查看 16 位卡密，核销后会自动发送资料。", now - 390),
    ]
    for msg_id, uid, role, content, ts in chats:
        st._exec(
            "INSERT INTO chat_message(msg_id, uid, role, msg_type, content, ts, raw_json)"
            " VALUES(?,?,?,?,?,?,?)",
            (msg_id, uid, role, 1, content, ts, None),
        )

    # 今日统计演示数据：12 条自动回复 / 2 次转人工
    for i in range(12):
        st._exec(
            "INSERT INTO action_log(uid, stage, tool, payload, success, error_msg, ts)"
            " VALUES(?,?,?,?,?,?,?)",
            ("demo_buyer_001", "S1_CONSULT", "llm_reply", "{}", 1, None, now - 300 + i),
        )
    for i in range(2):
        st._exec(
            "INSERT INTO action_log(uid, stage, tool, payload, success, error_msg, ts)"
            " VALUES(?,?,?,?,?,?,?)",
            ("demo_buyer_002", "S1_CONSULT", "escalate", "{}", 1, None, now - 200 + i),
        )

    # 阶段回复：一个自定义模板 + 其余默认智能模式
    st.set_stage_config(
        "S1_CONSULT",
        "template",
        "您好，感谢咨询【{goods_name}】！\n"
        "本课程包含完整视频与配套资料，下单后系统会自动发送领取方式。\n"
        "如已下单，请按指引发送 16 位卡密，我们会尽快为您核销并发资料。",
    )


def _set_dark_system_palette(app) -> None:
    """模拟 Windows 深色主题：在应用主题前给 QApplication 挂深色 palette。"""
    from PySide6.QtGui import QColor, QPalette

    app.setStyle("Fusion")
    dark = QPalette()
    for role, value in {
        QPalette.Window: "#1E1E1E",
        QPalette.WindowText: "#F3F3F3",
        QPalette.Base: "#252526",
        QPalette.AlternateBase: "#2D2D30",
        QPalette.Text: "#F3F3F3",
        QPalette.Button: "#3A3A3D",
        QPalette.ButtonText: "#F3F3F3",
        QPalette.Highlight: "#0A84FF",
        QPalette.HighlightedText: "#FFFFFF",
        QPalette.ToolTipBase: "#252526",
        QPalette.ToolTipText: "#F3F3F3",
        QPalette.PlaceholderText: "#A0A0A0",
    }.items():
        dark.setColor(role, QColor(value))
    app.setPalette(dark)


def _refresh_all(win) -> None:
    from gui.pages.app_config import AppConfigPage
    from gui.pages.catalog import CatalogPage
    from gui.pages.conversations import ConversationsPage
    from gui.pages.home import HomePage
    from gui.pages.model import ModelPage
    from gui.pages.notify import NotifyPage
    from gui.pages.qa import QaPage
    from gui.pages.settings import SettingsPage
    from gui.pages.stage_reply import StageReplyPage

    for page in win.pages.values():
        if isinstance(page, HomePage):
            page.refresh_stats()
        elif isinstance(page, (CatalogPage, QaPage, ConversationsPage)):
            page.refresh()
        elif isinstance(page, (ModelPage, NotifyPage, StageReplyPage, AppConfigPage)):
            page._load()
        elif isinstance(page, SettingsPage):
            page._sync_from_store()


def _decorate_outputs(win) -> None:
    """给只读输出区填入“界面演示数据”，展示控制台底色/等宽字体/日志等级色。"""
    from gui.pages.conversations import ConversationsPage
    from gui.pages.logs import LogsPage
    from gui.pages.model import ModelPage
    from gui.pages.notify import NotifyPage

    for page in win.pages.values():
        if isinstance(page, ModelPage):
            page.out.setPlainText(
                "✅ 连接成功 model=deepseek-chat\n"
                "回复: 'pong'\n\n"
                "用量 prompt=8 completion=1\n"
                "（界面演示数据，非真实请求结果）"
            )
        elif isinstance(page, NotifyPage):
            page.out.setPlainText(
                "✅ 发送成功\n"
                "响应:\n"
                '{"code": 0, "msg": "success"}\n'
                "（界面演示数据，非真实发送结果）"
            )
        elif isinstance(page, LogsPage):
            page.editor.clear()
            for level, line in [
                ("DEBUG", "12:00:00 | DEBUG    | [示例] 调试信息：配置已加载"),
                ("INFO", "12:00:01 | INFO     | [示例] 数据库已就绪（隔离临时目录）"),
                ("SUCCESS", "12:00:02 | SUCCESS  | [示例] 连接测试通过"),
                ("WARNING", "12:00:03 | WARNING  | [示例] 登录态不存在，启动后将进入扫码登录"),
                ("ERROR", "12:00:04 | ERROR    | [示例] 示例错误：网络请求超时（演示数据）"),
                ("CRITICAL", "12:00:05 | CRITICAL | [示例] 示例严重错误（演示数据）"),
            ]:
                page._append_line(level, line)
        elif isinstance(page, ConversationsPage):
            if page.table.rowCount() > 0:
                page.table.selectRow(0)


def capture_dialogs(app, win, out_dir: Path) -> list[dict]:
    """截取弹窗 / 下拉打开态。返回每张图的描述。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox

    from core import store as store_mod
    from gui.pages.catalog import CatalogEditDialog
    from gui.pages.qa import QaEditDialog, QaPage

    results: list[dict] = []
    st = store_mod.get()

    def _grab_window(widget, path: Path, desc: str) -> None:
        widget.repaint()
        app.processEvents()
        QTest.qWait(120)
        pix = widget.grab()
        ok = pix.save(str(path))
        results.append({"file": path.name, "size": f"{pix.width()}x{pix.height()}",
                        "saved": bool(ok), "desc": desc})

    # 1) 商品映射编辑对话框
    rows = st.list_catalog_items()
    row_data = dict(rows[0]) if rows else None
    dlg = CatalogEditDialog(win, row_data=row_data)
    dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg.show()
    _grab_window(dlg, out_dir / "11_catalog_edit_dialog.png", "商品映射编辑对话框（QDialog + QFormLayout + QComboBox）")
    dlg.close()

    # 2) 问答编辑对话框
    qa_dlg = QaEditDialog(win, catalog_id=(row_data or {}).get("id"))
    qa_dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    qa_dlg.show()
    _grab_window(qa_dlg, out_dir / "12_qa_edit_dialog.png", "问答编辑对话框（多行输入 + 复选框 + 按钮框）")
    qa_dlg.close()

    # 3) QMessageBox（继承应用主题）
    box = QMessageBox(
        QMessageBox.Warning,
        "校验",
        "匹配值不能为空",
        QMessageBox.Ok,
        win,
    )
    box.setAttribute(Qt.WA_DontShowOnScreen, True)
    box.show()
    _grab_window(box, out_dir / "13_messagebox.png", "QMessageBox 警告弹窗（继承 app palette / QSS）")
    box.close()

    # 4) QComboBox 下拉打开态（QA 页筛选框）
    qa_page = next((p for p in win.pages.values() if isinstance(p, QaPage)), None)
    if qa_page is not None:
        win.nav.setCurrentRow(win.stack.indexOf(qa_page))
        QTest.qWait(120)
        combo = qa_page.cb_filter
        combo.showPopup()
        QTest.qWait(250)
        popup = combo.view().window()
        if popup is not None and popup is not combo:
            pix = popup.grab()
            if pix.width() > 10 and pix.height() > 10:
                path = out_dir / "14_combobox_popup.png"
                pix.save(str(path))
                results.append({"file": path.name, "size": f"{pix.width()}x{pix.height()}",
                                "saved": True, "desc": "QComboBox 下拉列表打开态（QAbstractItemView 配色）"})
            else:
                results.append({"file": "14_combobox_popup.png", "size": f"{pix.width()}x{pix.height()}",
                                "saved": False, "desc": "下拉弹窗抓取尺寸异常"})
        else:
            results.append({"file": "14_combobox_popup.png", "size": "0x0",
                            "saved": False, "desc": "未能取得下拉弹窗窗口"})
        combo.hidePopup()
        QTest.qWait(80)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="pddbot UI 主题截图预览（隔离临时数据）")
    parser.add_argument("--out", default=str(ROOT / "tests" / "ui" / "evidence"),
                        help="截图输出目录")
    parser.add_argument("--dark-precheck", action="store_true",
                        help="模拟系统深色 palette 后再 apply_theme，用于对比验证主题覆盖")
    parser.add_argument("--no-empty-shots", action="store_true", help="不截表格空态图")
    parser.add_argument("--keep-temp", action="store_true", help="保留临时 DB 目录（调试用）")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    real_db = ROOT / "db" / "pddbot.db"
    real_db_before = _sha256(real_db)

    tmp_dir = _isolate_data_dir()

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from gui import theme
    from gui.main_window import MainWindow
    from gui.pages.app_config import AppConfigPage
    from gui.pages.catalog import CatalogPage
    from gui.pages.conversations import ConversationsPage
    from gui.pages.home import HomePage
    from gui.pages.logs import LogsPage
    from gui.pages.model import ModelPage
    from gui.pages.notify import NotifyPage
    from gui.pages.qa import QaPage
    from gui.pages.settings import SettingsPage
    from gui.pages.stage_reply import StageReplyPage

    app = QApplication(sys.argv[:1])
    app.setApplicationName("pddbot")
    app.setOrganizationName("pddbot")

    if args.dark_precheck:
        _set_dark_system_palette(app)

    base_style = theme.apply_theme(app)
    app.processEvents()

    print(f"platform={app.platformName()} base_style={base_style} "
          f"app_style_class={app.style().metaObject().className()}")
    print(f"font_families={app.font().families()}")
    print(f"font_db has YaHei UI={'Microsoft YaHei UI' in QFontDatabase.families()} "
          f"YaHei={'Microsoft YaHei' in QFontDatabase.families()} "
          f"SegoeUI={'Segoe UI' in QFontDatabase.families()}")
    print(f"dark_precheck={args.dark_precheck}")

    win = MainWindow()
    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    win.resize(1280, 820)
    win.show()
    QTest.qWait(200)

    shots: list[dict] = []

    def _capture_page(page_cls, fname: str, path_dir: Path) -> None:
        page = next((p for p in win.pages.values() if isinstance(p, page_cls)), None)
        if page is None:
            print(f"[SKIP] page not found: {page_cls.__name__}")
            return
        idx = win.stack.indexOf(page)
        win.nav.setCurrentRow(idx)
        app.processEvents()
        QTest.qWait(160)
        win.repaint()
        app.processEvents()
        pix = win.grab()
        path = path_dir / fname
        pix.save(str(path))
        shots.append({"file": path.name, "page": page_cls.__name__,
                      "size": f"{pix.width()}x{pix.height()}",
                      "logical": f"{win.width()}x{win.height()}",
                      "dpr": f"{pix.width() / max(win.width(), 1):.2f}"})
        print(f"[SHOT] {path} {pix.width()}x{pix.height()} logical={win.width()}x{win.height()}")

    # ---- 空态截图（Catalog / QA）----
    if not args.no_empty_shots:
        _capture_page(CatalogPage, "03a_catalog_empty.png", out_dir)
        _capture_page(QaPage, "04a_qa_empty.png", out_dir)

    # ---- 写入占位样例数据并刷新各页 ----
    _seed_sample_data()
    _refresh_all(win)
    _decorate_outputs(win)
    QTest.qWait(120)

    page_shots = [
        (HomePage, "01_home.png"),
        (ModelPage, "02_model.png"),
        (CatalogPage, "03_catalog.png"),
        (QaPage, "04_qa.png"),
        (SettingsPage, "05_settings.png"),
        (LogsPage, "06_logs.png"),
        (ConversationsPage, "07_conversations.png"),
        (StageReplyPage, "08_stage_reply.png"),
        (NotifyPage, "09_notify.png"),
        (AppConfigPage, "10_app_config.png"),
    ]
    for cls, fname in page_shots:
        _capture_page(cls, fname, out_dir)

    # 会话页保持选中态
    conv = next((p for p in win.pages.values() if isinstance(p, ConversationsPage)), None)
    if conv is not None and conv.table.rowCount() > 0:
        win.nav.setCurrentRow(win.stack.indexOf(conv))
        conv.table.selectRow(0)
        QTest.qWait(160)
        pix = win.grab()
        pix.save(str(out_dir / "07_conversations.png"))
        for s in shots:
            if s["file"] == "07_conversations.png":
                s["size"] = f"{pix.width()}x{pix.height()}"

    dialog_results = capture_dialogs(app, win, out_dir)

    # 窗口截图尺寸检查
    bad = [s for s in shots if s["logical"] != "1280x820"]
    if bad:
        print(f"[WARN] non-1280x820 logical shots: {bad}")

    win.close()
    app.processEvents()

    real_db_after = _sha256(real_db)
    unchanged = real_db_before == real_db_after
    print(f"real_db_unchanged={unchanged} (exists={real_db.is_file()})")
    if not args.keep_temp:
        try:
            from core import store as store_mod
            store_mod._default._conn.close()
        except Exception:
            pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        print(f"temp_dir_kept={tmp_dir}")

    print("--- shot manifest ---")
    for s in shots:
        print(f"PAGE {s['file']} {s['size']} logical={s['logical']} dpr={s['dpr']} {s['page']}")
    for d in dialog_results:
        print(f"DIALOG {d['file']} {d['size']} saved={d['saved']} {d['desc']}")
    if not unchanged:
        print("[ERROR] 真实数据库文件发生了变化！")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
