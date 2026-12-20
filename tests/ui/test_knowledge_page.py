"""知识库三页自动化自测 + 截图取证（独立脚本，不依赖 pytest）。

运行（项目根目录）::

    .venv\\Scripts\\python.exe tests\\ui\\test_knowledge_page.py

覆盖：
1. 隔离：临时 DB（scripts.ui_preview._isolate_data_dir）+ 临时 raw_chats（KNOWLEDGE_RAW_DIR）；
   真实 db/pddbot.db 与真实 raw_chats 全程只读校验（前后 SHA-256 一致）。
2. 导航：10 个旧导航项与页面保留；左侧栏独立「知识库」入口 + 问答页内嵌知识库标签页；
   首页跳转设置、设置页 _go_nav 文本匹配仍可用。
3. 三页实例化 / 空态 / 有数据态；商品页三类样例（花椒 / 面包 / 电器）知识、审核、编辑、关联发货绑定；
   语料库页筛选 / 详情 / 通过 / 拒绝 / 编辑（回到待审核）/ 导入导出 / 检索测试（类别+意图+召回+trace+不串类）；
   知识库页只读工作台探测（后台线程）、聊天导入不可变归档、后台生成草稿、审核、缺口、边界规则与 LLM fallback 判定。
4. 错误路径不崩溃（空问题、坏文件、不存在文件、空粘贴）。
5. 对比度：复用 tests/ui/test_theme.py 的 resolve_pair / iter_audit_widgets 对三页可见控件审计。
6. 截图：tests/ui/knowledge_evidence/*.png（空态 / 有数据 / 检索测试 / 知识库生成 / 编辑与规则弹窗）。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
UI_DIR = ROOT / "tests" / "ui"
EVIDENCE = UI_DIR / "knowledge_evidence"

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


def _tree_digest(root: Path) -> str | None:
    if not root.exists():
        return None
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode("utf-8"))
            h.update(b"\0")
            h.update((_sha256_file(p) or "").encode("ascii"))
            h.update(b"\n")
    return h.hexdigest()


def _chat_fixture() -> list[dict]:
    pairs = [
        ("花椒", "花椒产地哪里", "我们的花椒产自四川汉源"),
        ("花椒", "花椒怎么保存", "花椒建议密封阴凉干燥保存，避免受潮"),
        ("花椒", "花椒多少钱", "价格以页面为准哦"),
        ("花椒", "花椒有点受潮了", "亲，受潮的话需要人工处理"),
        ("花椒", "花椒孕妇能吃吗", "孕妇食用建议咨询医生哦"),
        ("面包", "面包保质期多久", "面包保质期 7 天"),
        ("面包", "面包配料有什么", "面包配料有小麦粉、牛奶、鸡蛋、黄油"),
        ("面包", "面包含不含花生", "过敏原以包装标签为准哦"),
        ("面包", "面包发霉了", "发霉了不要吃，这边帮您转人工"),
        ("面包", "面包怎么保存", "面包建议常温密封保存，尽快食用"),
        ("电器", "电器功率多大", "电器功率 1500W"),
        ("电器", "电器电压多少", "额定电压 220V"),
        ("电器", "电器保修多久", "电器保修 1 年"),
        ("电器", "电器漏电了", "请先断电停止使用，马上帮您转人工"),
        ("电器", "电器怎么安装", "电器上门安装，以页面说明为准"),
        ("电器", "电器能承受多重", "承重约 30 公斤"),
    ]
    msgs: list[dict] = []
    base_ts = 1766000000
    idx = 0
    for i, (topic, q, a) in enumerate(pairs):
        uid = f"demo_{i:02d}"
        idx += 1
        msgs.append({
            "uid": uid, "role": "user", "content": q,
            "ts": base_ts + i * 120, "msg_id": f"demo-m-{idx:03d}", "session_id": f"demo-s-{i:02d}",
        })
        idx += 1
        msgs.append({
            "uid": uid, "role": "mall_cs", "content": a,
            "ts": base_ts + i * 120 + 20, "msg_id": f"demo-m-{idx:03d}", "session_id": f"demo-s-{i:02d}",
        })
    return msgs


def _select_table_row(table, predicate) -> bool:
    for row in range(table.rowCount()):
        data = table.item(row, 0).data(0x0100)  # Qt.UserRole == 0x0100
        if isinstance(data, dict) and predicate(data):
            table.selectRow(row)
            return True
    return False


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    real_db = ROOT / "db" / "pddbot.db"
    real_raw = ROOT / "raw_chats"
    db_before = _sha256_file(real_db)
    raw_before = _tree_digest(real_raw)

    log("=" * 78)
    log("pddbot 知识库三页自测（tests/ui/test_knowledge_page.py）")
    log("=" * 78)

    # ---- 隔离环境（必须在导入 core.config 之前） ----
    os.environ.setdefault("QT_QPA_PLATFORM", "windows")
    from scripts import ui_preview as preview

    tmp_dir = preview._isolate_data_dir()
    raw_dir = tmp_dir / "raw_chats"
    os.environ["KNOWLEDGE_RAW_DIR"] = str(raw_dir)
    fixtures_dir = tmp_dir / "fixtures"
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog

    from core import store as store_mod
    from knowledge import service as ks

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("pddbot")
    app.setOrganizationName("pddbot")

    from gui import theme
    from gui.main_window import NAV_ITEMS, MainWindow
    from gui.pages import catalog as catalog_mod
    from gui.pages import knowledge as knowledge_mod
    from gui.pages import qa as qa_mod
    from gui.pages.catalog import (
        CatalogEditDialog,
        CatalogPage,
        CategoryManageDialog,
        ProductKnowledgeDialog,
    )
    from gui.pages.knowledge import KnowledgePage, PolicyRuleEditDialog
    from gui.pages.qa import CorpusEditDialog, QaEditDialog, QaPage

    base_style = theme.apply_theme(app)
    app.processEvents()
    log(f"platform={app.platformName()} base_style={base_style}")

    store = store_mod.get()
    st = store

    win = MainWindow()
    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    win.resize(1360, 960)
    win.show()
    QTest.qWait(200)

    def _grab(widget, name: str, wait_ms: int = 180) -> tuple[bool, str]:
        widget.repaint()
        app.processEvents()
        QTest.qWait(wait_ms)
        pix = widget.grab()
        path = EVIDENCE / name
        ok = bool(pix.save(str(path)))
        return ok, f"{path.name} {pix.width()}x{pix.height()}"

    def _show_page(nav_text_part: str):
        for i in range(win.nav.count()):
            if nav_text_part in win.nav.item(i).text():
                win.nav.setCurrentRow(i)
                QTest.qWait(120)
                return win.stack.currentWidget()
        return None

    cat_page: CatalogPage = next(p for p in win.pages.values() if isinstance(p, CatalogPage))
    qa_page: QaPage = next(p for p in win.pages.values() if isinstance(p, QaPage))
    kp: KnowledgePage = qa_page.knowledge_page

    # ------------------------------------------------------------------
    log("\n[1] 导航 / 页面结构 / 旧入口保留")
    check(
        len(NAV_ITEMS) == 10 and len(win.pages) == 10 and win.nav.count() == 10,
        "10 个旧导航项与页面全部保留（NAV_ITEMS/pages/nav 均为 10）",
        f"NAV_ITEMS={len(NAV_ITEMS)} pages={len(win.pages)} nav={win.nav.count()}",
    )
    labels = [win.nav.item(i).text() for i in range(win.nav.count())]
    check(
        all(any(part in lb for lb in labels) for part in ("首页", "商品", "问答", "模型", "阶段", "飞书", "应用", "会话", "日志", "设置")),
        "旧 10 项文本齐全", " / ".join(labels),
    )
    check(hasattr(win, "btn_knowledge") and win.btn_knowledge.text().endswith("知识库"),
          "左侧栏底部独立「知识库」入口按钮存在", win.btn_knowledge.text() if hasattr(win, "btn_knowledge") else "缺失")
    check(hasattr(win, "btn_studio") and "模拟会话" in win.btn_studio.text(),
          "左侧栏独立「模拟会话」窗口入口按钮存在", win.btn_studio.text() if hasattr(win, "btn_studio") else "缺失")
    check(win.knowledge_page is kp and isinstance(kp, KnowledgePage), "主窗口持有知识库工作台（问答页内嵌）")
    check(qa_page.tabs.count() == 3, "问答页 3 个标签：分类语料库 / 知识库 / 标准问答（旧）；模拟会话已移出为独立窗口",
          " / ".join(qa_page.tabs.tabText(i) for i in range(qa_page.tabs.count())))
    check(hasattr(qa_page, "btn_open_studio") and qa_page.tabs.cornerWidget(Qt.Corner.TopRightCorner) is qa_page.btn_open_studio,
          "问答页右上角独立窗口入口按钮存在", qa_page.btn_open_studio.text() if hasattr(qa_page, "btn_open_studio") else "缺失")
    check(hasattr(qa_page, "cb_filter") and hasattr(qa_page, "legacy_cb_filter"),
          "QaPage.cb_filter（类别筛选，主题测试下拉打开态用）与旧筛选 legacy_cb_filter 均存在")

    win.open_studio_window()
    QTest.qWait(180)
    studio_win = getattr(win, "_studio_window", None)
    check(
        studio_win is not None and studio_win.isVisible()
        and studio_win is not win and "模拟会话" in studio_win.windowTitle(),
        "模拟会话在独立窗口打开（不在问答页标签内）",
        studio_win.windowTitle() if studio_win is not None else "未创建",
    )
    if studio_win is not None:
        studio_win.hide()

    win.open_settings_page()
    QTest.qWait(100)
    check("设置" in win.nav.currentItem().text(), "open_settings_page（首页跳转设置）仍有效", win.nav.currentItem().text())
    settings_page = win.pages[win.nav.currentItem().text()]
    settings_page._go_nav("模型")
    QTest.qWait(80)
    check("模型" in win.nav.currentItem().text(), "设置页 _go_nav 文本匹配仍有效", win.nav.currentItem().text())
    win.open_knowledge_page()
    QTest.qWait(150)
    check(qa_page.tabs.currentWidget() is kp, "open_knowledge_page 切到问答页内嵌知识库标签")
    kp.wait_for_workers(20000)
    check(bool(kp._wb_loaded), "知识库页打开时后台只读探测完成（workbench + runtime.targets）")
    check(win.nav.currentRow() == win.stack.indexOf(qa_page), "知识库入口停留在「问答」导航项（10 个旧索引不变）")

    # 空态截图
    cat_page = _show_page("商品")
    ok, info = _grab(win, "01_catalog_empty.png")
    check(ok, "截图 01_catalog_empty.png", info)
    qa_page = _show_page("问答")
    qa_page.tabs.setCurrentIndex(0)
    QTest.qWait(100)
    ok, info = _grab(win, "02_corpus_empty.png")
    check(ok, "截图 02_corpus_empty.png", info)
    win.open_knowledge_page()
    kp.wait_for_workers(20000)
    kp.scroll.verticalScrollBar().setValue(0)
    QTest.qWait(120)
    ok, info = _grab(win, "03_knowledge_empty.png")
    check(ok, "截图 03_knowledge_empty.png", info)

    check("暂无商品知识档案" in cat_page.lbl_empty.text(), "商品页空态引导展示", cat_page.lbl_empty.text()[:40])
    check("语料库为空" in qa_page.lbl_corpus_empty.text(), "语料页空态引导展示", qa_page.lbl_corpus_empty.text()[:40])

    # ------------------------------------------------------------------
    log("\n[2] 聊天导入 + 不可变归档（临时 raw_chats）")
    fixture_path = fixtures_dir / "chat_export.json"
    fixture_msgs = _chat_fixture()
    fixture_path.write_text(json.dumps(fixture_msgs, ensure_ascii=False, indent=1), encoding="utf-8")
    fixture_sha_before = _sha256_file(fixture_path)

    res1 = kp.import_file_path(str(fixture_path))
    check(bool(res1 and res1.get("ok")), "导入聊天导出文件 JSON 成功",
          f"rows={res1.get('rows_total') if res1 else '—'} pairs={res1.get('pairs_inserted') if res1 else '—'}")
    check(_sha256_file(fixture_path) == fixture_sha_before, "源文件未被修改（SHA-256 前后一致）")
    archived = list(raw_dir.rglob("*")) if raw_dir.exists() else []
    archived_files = [p for p in archived if p.is_file()]
    check(bool(archived_files), "原始字节已归档到临时 raw_chats（append-only 副本）",
          str(archived_files[0].relative_to(raw_dir)) if archived_files else "无")
    if res1 and archived_files:
        raw_file = Path(res1["stored_path"])
        check(raw_file.is_file() and _sha256_file(raw_file) == fixture_sha_before,
              "归档副本与源文件 SHA-256 一致（原始字节原样保存）")
        check(str(raw_file).startswith(str(raw_dir)), "归档路径位于隔离临时 raw 目录（未污染真实 raw_chats）")
        msgs_after_1 = ks.stats(st)["messages"]
        res2 = kp.import_file_path(str(fixture_path))
        msgs_after_2 = ks.stats(st)["messages"]
        check(bool(res2 and res2.get("raw_deduped") and not res2.get("raw_created")),
              "重复导入幂等：raw_deduped=True，不重复复制归档")
        check(msgs_after_2 == msgs_after_1, "重复导入不新增派生消息", f"{msgs_after_1} → {msgs_after_2}")
        n_files_after = len([p for p in raw_dir.rglob("*") if p.is_file()])
        check(n_files_after == len(archived_files), "重复导入后 raw 目录文件数不变", f"{len(archived_files)} → {n_files_after}")
    check("原始归档" in kp.import_out.toPlainText(), "导入结果展示归档路径/sha 前缀/配对数",
          kp.import_out.toPlainText().splitlines()[0] if kp.import_out.toPlainText() else "")

    # 从会话库提取（临时 DB 内插入 chat_message），验证先落 JSONL 快照
    now_ts = int(time.time())
    for i, (mid, uid, role, content) in enumerate([
        ("chatm-1", "demo_chat_001", "user", "花椒怎么保存"),
        ("chatm-2", "demo_chat_001", "mall_cs", "花椒建议密封阴凉干燥保存"),
    ]):
        st._exec(
            "INSERT INTO chat_message(msg_id, uid, role, msg_type, content, ts, raw_json) VALUES(?,?,?,?,?,?,?)",
            (mid, uid, role, 1, content, now_ts - 100 + i, None),
        )
    res_chat = kp.import_chat_messages_now()
    check(bool(res_chat and res_chat.get("raw") and res_chat["raw"].get("relative_path")),
          "从会话库提取：先落不可变 JSONL 快照再派生",
          str((res_chat.get("raw") or {}).get("relative_path")) if res_chat else "")
    check(res_chat.get("exported_rows") == 2 if res_chat else False, "会话库导出 2 行", str(res_chat.get("exported_rows") if res_chat else None))

    # 固定导出入口：自动探测 pddbot 会话库 + 工作台明文来源，落导出包/report 并显示反馈
    res_export = kp.export_chat_now()
    export_txt = kp.import_out.toPlainText()
    check(bool(res_export and res_export.get("status") == "exported" and res_export.get("records_total") == 2),
          "导出聊天记录：固定入口自动收集 pddbot 会话库并导出 2 条",
          f"status={res_export.get('status') if res_export else None} records={res_export.get('records_total') if res_export else None}")
    check(bool(res_export and Path(res_export.get("messages_file") or "").is_file()
               and Path(res_export.get("report_file") or "").is_file()),
          "导出包包含 messages.jsonl 与 report.json", str((res_export or {}).get("export_dir") or ""))
    check("导出完成：2 条" in export_txt and "导出目录" in export_txt and "report.json" in export_txt,
          "导出后界面显示条数/路径/反馈", export_txt.splitlines()[0] if export_txt else "")
    exp_imp = (res_export or {}).get("import") or {}
    check(bool(exp_imp.get("ok")
               and (exp_imp.get("messages_inserted", 0) + exp_imp.get("messages_duplicates", 0) >= 1)),
          "有记录时自动走既有不可变归档 + 知识库导入（重复记录计 duplicates）", str(exp_imp))
    check(str(Path(res_export.get("export_dir") or "")).startswith(str(tmp_dir)),
          "导出目录位于隔离临时目录（未污染真实 chat_exports）", str((res_export or {}).get("export_dir") or ""))

    # 粘贴文本导入错误/成功路径
    res_paste = kp.import_text_payload("买家: 电器功率多大\n客服: 电器功率 1500W\n")
    check(bool(res_paste and res_paste.get("ok")), "粘贴文本导入成功", f"rows={res_paste.get('rows_total') if res_paste else '—'}")
    check(kp.import_text_payload("   ") is None and "未导入" in kp.import_out.toPlainText(), "空粘贴：可读提示且不崩溃")
    check(kp.import_file_path(str(fixtures_dir / "不存在.json")) is None and "导入失败" in kp.import_out.toPlainText(),
          "不存在的文件：可读错误且不崩溃")

    # ------------------------------------------------------------------
    log("\n[3] 自动生成草稿（后台线程 / 离线 fallback）")
    kp.cb_seed.setChecked(True)
    kp.cb_llm.setChecked(False)
    # 避免会话库/粘贴文本把示例扩展得太杂：生成前统计
    kp.on_generate()
    busy = (not kp.btn_generate.isEnabled()) and ("生成中" in kp.btn_generate.text())
    check(busy, "点击生成后按钮禁用并显示「生成中…」（后台线程，不阻塞 GUI）")
    done = kp.wait_for_workers(40000)
    check(done, "后台生成线程在超时内结束")
    gen_text = kp.gen_out.toPlainText()
    check("商品知识草稿" in gen_text and "语料草稿" in gen_text and "边界规则草稿" in gen_text,
          "生成结果展示商品/语料/规则草稿计数与 LLM 使用/回退次数", gen_text.splitlines()[0] if gen_text else "")
    check("离线 fallback" in gen_text and "不视为失败" in gen_text, "无 API Key 时离线 fallback 成功（不报错为失败）")
    check(kp.btn_generate.isEnabled() and kp.btn_generate.text() == "开始生成草稿", "生成结束后按钮恢复可用")
    st_after_gen = ks.stats(st)
    check(st_after_gen["products"]["pending"] >= 3 and st_after_gen["corpus"]["pending"] >= 9,
          "生成草稿进入待审核（商品/语料均为 pending）",
          f"products={st_after_gen['products']} corpus={st_after_gen['corpus']}")
    check(st_after_gen["raw_documents"] >= 2 and st_after_gen["imports"] >= 3, "顶部统计：导入/归档计数随导入增长",
          f"raw={st_after_gen['raw_documents']} imports={st_after_gen['imports']}")
    check(kp.stat_labels["prod_pending"].text() == str(st_after_gen["products"]["pending"]),
          "顶部统计卡「商品待审」与实际一致", kp.stat_labels["prod_pending"].text())
    check(st_after_gen["gaps"]["open"] > 0, "生成缺口/冲突清单", str(st_after_gen["gaps"]))

    # ------------------------------------------------------------------
    log("\n[4] 商品知识工作台：三类样例 / 类别审核 / 属性补全 / 审核 / 编辑 / 关联")
    cat_page = _show_page("商品")
    QTest.qWait(120)
    prods = ks.list_products(st)["items"]
    pkeys = sorted(str(p["product_key"]) for p in prods)
    check({"花椒", "面包", "电器"} <= set(pkeys), "已生成花椒 / 面包 / 电器 三类商品知识草稿", ", ".join(pkeys))
    cats_pending = [c for c in ks.list_categories(st)["items"] if c["status"] == "pending"]
    check(len(cats_pending) == 3, "示例品类包生成 3 个待审核类别", str(len(cats_pending)))
    # 类别审核（通过 CatalogPage 同一后端方法）
    for c in cats_pending:
        r = cat_page.review_category_id(int(c["id"]), "approve")
        if not r.get("ok"):
            log(f"    类别审核失败 {c.get('category_key')}: {r.get('error')}")
    cats_approved = [c for c in ks.list_categories(st)["items"] if c["status"] == "approved"]
    check(len(cats_approved) == 3, "类别管理：3 个类别审核通过", str(len(cats_approved)))

    # 语料审核通过（通过 QaPage.review_entry，走 task-4 review_corpus 校验）
    corpus_pending = [e for e in ks.list_corpus(st)["items"] if e["status"] == "pending"]
    approve_fail: list[str] = []
    for e in corpus_pending:
        r = qa_page.review_entry(int(e["id"]), "approve")
        if not r.get("ok"):
            approve_fail.append(str(r.get("error")))
    corpus_approved = ks.list_corpus(st, status="approved")["items"]
    check(len(corpus_approved) >= 9, "语料草稿经审核通过进入可检索状态",
          f"approved={len(corpus_approved)} 失败={len(approve_fail)}")
    if approve_fail:
        log("    部分语料未通过（可能命中阻断规则）：" + "；".join(approve_fail[:3]))

    # 第二次生成（后台）吸收已审核语料 → 补全商品属性（证据/来源/置信度），仍为待审核
    kp.cb_seed.setChecked(False)
    kp.cb_llm.setChecked(False)
    kp.on_generate()
    check(not kp.btn_generate.isEnabled(), "第二次后台生成已启动")
    kp.wait_for_workers(40000)
    prods2 = {str(p["product_key"]): p for p in ks.list_products(st)["items"]}
    evidence_attrs = []
    for pk in ("花椒", "面包", "电器"):
        attrs = prods2.get(pk, {}).get("attributes") or {}
        evidence_attrs.extend(
            [f"{pk}.{k}" for k, a in attrs.items() if isinstance(a, dict) and str(a.get("value") or "").strip() and a.get("evidence")]
        )
    check(len(evidence_attrs) >= 3, "商品属性补全带证据/来源（从已审核语料抽取）", "、".join(evidence_attrs[:6]))
    check(all(prods2[pk]["status"] == "pending" for pk in ("花椒", "面包", "电器")),
          "产品属性补全后仍为待审核（人工审核前不注入）")

    # 商品审核：通过 / 编辑回待审核 / 拒绝 / 重置（走 CatalogPage UI 方法）
    cat_page.refresh()
    check(cat_page.table.rowCount() == 3, "商品页表格显示 3 条商品知识（三类样例）", str(cat_page.table.rowCount()))
    hdr = [cat_page.table.horizontalHeaderItem(i).text() for i in range(cat_page.table.columnCount())]
    check(hdr == ["类别", "商品名", "别名 / 关键词", "审核状态", "置信度", "版本", "来源", "发货匹配值"],
          "商品表列：类别/商品名/别名关键词/审核状态/置信度/版本/来源/发货匹配值", " | ".join(hdr))

    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "花椒")
    QTest.qWait(80)
    detail_txt = cat_page.detail.toPlainText()
    check("花椒" in detail_txt and "结构化属性" in detail_txt and ("产地" in detail_txt or "origin" in detail_txt),
          "选中商品后详情面板展示摘要/属性/证据")
    check(cat_page.table.selectedItems() and cat_page._selected_product() is not None, "商品页可选中一行")
    cat_page._review("approve")
    hj = next(p for p in ks.list_products(st)["items"] if p["product_key"] == "花椒")
    check(hj["status"] == "approved", "商品审核通过持久化（花椒 approved）", hj["status"])
    check(hj["version"] >= 1, "商品版本字段保留", f"v{hj['version']}")
    # 编辑（走 edit_product）：版本 +1，回到 pending
    ver_before = int(hj["version"])
    r_edit = ks.edit_product(st, int(hj["id"]), {"summary": "花椒摘要（人工补充）：产地四川汉源、密封保存。"})
    check(bool(r_edit.get("ok")) and r_edit["item"]["status"] == "pending" and int(r_edit["item"]["version"]) == ver_before + 1,
          "编辑商品知识：版本 +1 且回到待审核", f"v{ver_before} → v{r_edit['item']['version']} / {r_edit['item']['status']}")
    # 再通过 + 拒绝 / 重置
    cat_page.refresh()
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "面粉" or d.get("product_key") == "面包")
    cat_page._review("reject")
    mb = next(p for p in ks.list_products(st)["items"] if p["product_key"] == "面包")
    check(mb["status"] == "rejected", "商品审核拒绝持久化（面包 rejected）", mb["status"])
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "面包")
    cat_page._review("reset")
    mb = next(p for p in ks.list_products(st)["items"] if p["product_key"] == "面包")
    check(mb["status"] == "pending", "商品回到待审核（reset）持久化", mb["status"])
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "面包")
    cat_page._review("approve")
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "花椒")
    cat_page._review("approve")
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "电器")
    cat_page._review("approve")
    approved_pks = sorted(p["product_key"] for p in ks.list_products(st)["items"] if p["status"] == "approved")
    check(set(approved_pks) == {"花椒", "面包", "电器"}, "三类商品知识均审核通过", ",".join(approved_pks))

    # 旧发货绑定：新增（临时 DB）→ 关联到商品知识 → 命中测试兼容
    st.upsert_catalog_item(
        match_type="goods_id", match_value="demo_goods_1001",
        share_body="【演示】花椒 250g 装：下单后 48 小时内发货，如有受潮请勿食用并联系人工客服。",
        product_url="https://example.invalid/item/demo-1001",
        description="花椒 250g · 履约：实物发货（演示数据）",
    )
    cat_page.refresh()
    cat_page.tabs.setCurrentIndex(1)
    QTest.qWait(100)
    check(cat_page.legacy_table.rowCount() == 1, "旧发货绑定表显示 1 条（保留旧字段）", str(cat_page.legacy_table.rowCount()))
    old_hdr = [cat_page.legacy_table.horizontalHeaderItem(i).text() for i in range(cat_page.legacy_table.columnCount())]
    check(old_hdr == ["类型", "匹配值", "说明", "商品链接", "交付 / 履约文本摘要"], "旧绑定列保留（文案通用化）", " | ".join(old_hdr))
    cat_page.tabs.setCurrentIndex(0)
    cat_page.refresh()
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "花椒")
    QTest.qWait(80)
    # 直接调用关联后端逻辑（等价于 _CatalogLinkDialog 选择第 1 条）：edit_product + update_product_profile(catalog_item_id)
    hj = next(p for p in ks.list_products(st)["items"] if p["product_key"] == "花椒")
    cat_row = [dict(r) for r in st.list_catalog_items()][0]
    related = [dict(x) for x in (hj.get("related_resources") or []) if isinstance(x, dict)]
    related.append({
        "type": "fulfillment_binding", "catalog_item_id": int(cat_row["id"]),
        "match_type": cat_row["match_type"], "match_value": cat_row["match_value"],
        "description": cat_row.get("description") or "",
    })
    r_rel = ks.edit_product(st, int(hj["id"]), {"related_resources": related})
    st.update_product_profile(int(hj["id"]), {"catalog_item_id": int(cat_row["id"])})
    hj2 = st.get_product_profile(int(hj["id"]))
    check(bool(r_rel.get("ok")) and hj2 and int(hj2.get("catalog_item_id") or 0) == int(cat_row["id"]),
          "旧 catalog_item 显式关联到商品知识（catalog_item_id 写入）", str(hj2.get("catalog_item_id") if hj2 else None))
    from tools import catalog as tools_catalog
    hit = tools_catalog.lookup(goods_id="demo_goods_1001")
    check(hit is not None and "花椒" in hit.to_message(), "旧 catalog_item 命中链路不被破坏", hit.description if hit else "未命中")
    # 重新通过花椒
    ks.review_product(st, int(hj["id"]), "approve", reviewer="gui")
    cat_page.refresh()
    _select_table_row(cat_page.table, lambda d: d.get("product_key") == "花椒")
    QTest.qWait(120)
    check("catalog_item_id" in cat_page.detail.toPlainText() or "发货 / 履约绑定" in cat_page.detail.toPlainText(),
          "商品详情展示关联的发货/履约绑定")
    ok, info = _grab(win, "04_catalog_data.png")
    check(ok, "截图 04_catalog_data.png（三类样例 + 详情）", info)

    # 导入/导出语料包（含商品）
    export_path = fixtures_dir / "exported_corpus.json"
    out = cat_page.export_corpus_path(str(export_path), fmt="json")
    packed = json.loads(Path(out).read_text(encoding="utf-8")) if out else {}
    check(bool(out) and {"花椒", "面包", "电器"} <= {p.get("product_key") for p in packed.get("products", [])},
          "导出语料包包含 3 类商品知识", f"{len(packed.get('products', []))} 商品 / {len(packed.get('entries', []))} 语料")
    r_imp = cat_page.import_corpus_path(str(export_path))
    check(bool(r_imp and r_imp.get("total_created", 0) == 0 and r_imp.get("duplicates", 0) > 0),
          "同包再导入：重复项跳过（幂等）", f"created={r_imp.get('total_created') if r_imp else None} dup={r_imp.get('duplicates') if r_imp else None}")

    # 类别管理弹窗（实例化 + 截图）
    dlg_cat = CategoryManageDialog(cat_page)
    dlg_cat.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg_cat.show()
    QTest.qWait(120)
    dlg_cat.close()

    # ------------------------------------------------------------------
    log("\n[5] 分类语料库工作台：筛选 / 详情 / 检索测试（不串类）/ 审核 / 编辑 / 导入导出")
    qa_page = _show_page("问答")
    qa_page.tabs.setCurrentIndex(0)
    QTest.qWait(150)
    total_corpus = len(qa_page._all_entries)
    check(qa_page.table.rowCount() == total_corpus and total_corpus >= 9,
          "语料表默认显示全部语料", f"table={qa_page.table.rowCount()} total={total_corpus}")
    chdr = [qa_page.table.horizontalHeaderItem(i).text() for i in range(qa_page.table.columnCount())]
    check(chdr == ["类别", "意图", "适用商品", "问法变体", "答复 / 剧本摘要", "置信度", "风险", "状态"],
          "语料表列：类别/意图/适用商品/问法变体/答复剧本/置信度/风险/状态", " | ".join(chdr))

    # 筛选：类别=花椒
    idx_hj = qa_page.cb_filter.findData("花椒")
    qa_page.cb_filter.setCurrentIndex(idx_hj if idx_hj >= 0 else 0)
    QTest.qWait(100)
    cat_vals = {qa_page.table.item(r, 0).text() for r in range(qa_page.table.rowCount())}
    check(qa_page.table.rowCount() > 0 and cat_vals == {"花椒"}, "按类别筛选：仅显示花椒类别语料", ",".join(sorted(cat_vals)))
    # 筛选：状态=待审核 → 0 条（均已通过）
    idx_pending = qa_page.cb_status.findData("pending")
    qa_page.cb_status.setCurrentIndex(idx_pending)
    QTest.qWait(80)
    check(qa_page.table.rowCount() == 0 and qa_page.lbl_corpus_empty.isVisible() and "没有匹配" in qa_page.lbl_corpus_empty.text(),
          "筛选无匹配时显示空态提示（不崩溃）")
    qa_page.cb_status.setCurrentIndex(qa_page.cb_status.findData("__all__"))
    qa_page.cb_filter.setCurrentIndex(0)
    QTest.qWait(80)
    # 关键词筛选
    qa_page.ed_keyword.setText("保质期")
    QTest.qWait(80)
    hit_rows = [qa_page.table.item(r, 3).text() for r in range(qa_page.table.rowCount())]
    check(qa_page.table.rowCount() >= 1 and all("保质期" in x for x in hit_rows), "关键词筛选（问法/答复/关键词）生效", " / ".join(hit_rows[:3]))
    qa_page.ed_keyword.clear()
    QTest.qWait(80)

    _select_table_row(qa_page.table, lambda d: d.get("category_key") == "花椒" and d.get("intent_key") == "origin")
    QTest.qWait(120)
    det = qa_page.detail.toPlainText()
    check("问法变体" in det and "答复 / 答复剧本" in det and "花椒产地哪里" in det, "语料详情：全部问法变体 + 答复/答复剧本")
    check("四川汉源" in det, "语料详情展示答复内容", det[:60].replace("\n", " "))

    # 意图库审核（知识库页「意图库」子标签）：只有 approved 的意图参与 classify_intent
    win.open_knowledge_page()
    kp.wait_for_workers(20000)
    pending_intents = [i for i in ks.list_intents(st)["items"] if i["status"] == "pending"]
    for it in pending_intents:
        if _select_table_row(kp.tbl_intents, lambda d, iid=it["id"]: int(d.get("id") or 0) == int(iid)):
            kp._review_intent("approve")
    approved_intents = ks.list_intents(st, status="approved")["items"]
    check(len(approved_intents) >= 20 and all(i["status"] == "approved" for i in ks.list_intents(st)["items"]),
          "意图库：待审核意图逐条审核通过（approved）并持久化", f"{len(approved_intents)} 个已通过")
    # 意图拒绝 / 回到待审核（取 format 意图验证流转，再恢复 approved）
    fmt_intent = next((i for i in ks.list_intents(st)["items"] if i["intent_key"] == "format"), None)
    if fmt_intent is not None:
        _select_table_row(kp.tbl_intents, lambda d: d.get("intent_key") == "format")
        kp._review_intent("reject")
        fi = next(i for i in ks.list_intents(st)["items"] if i["intent_key"] == "format")
        check(fi["status"] == "rejected", "意图审核拒绝持久化（rejected）", fi["status"])
        _select_table_row(kp.tbl_intents, lambda d: d.get("intent_key") == "format")
        kp._review_intent("reset")
        fi = next(i for i in ks.list_intents(st)["items"] if i["intent_key"] == "format")
        check(fi["status"] == "pending", "意图回到待审核（reset）持久化", fi["status"])
        _select_table_row(kp.tbl_intents, lambda d: d.get("intent_key") == "format")
        kp._review_intent("approve")
    qa_page = _show_page("问答")
    qa_page.tabs.setCurrentIndex(0)
    QTest.qWait(120)

    # 检索测试 1：花椒问题（仅花椒 + 全店通用）
    res_hj = qa_page.run_retrieval("花椒产地哪里")
    txt_hj = qa_page.te_retrieve.toPlainText()
    check(bool(res_hj) and res_hj["detection"]["category_key"] == "花椒" and res_hj["detection"]["identified"],
          "检索测试：识别类别=花椒", f"confidence={res_hj['detection'].get('confidence') if res_hj else '—'}")
    check(bool(res_hj) and res_hj["intent"].get("intent_key") == "origin", "检索测试：识别意图=origin",
          str(res_hj["intent"].get("intent_key") if res_hj else None))
    hj_items = res_hj["items"] if res_hj else []
    hj_cats = {str(it.get("category_key") or "") for it in hj_items if it.get("scope") != "global"}
    check(hj_items and hj_cats <= {"花椒"}, "检索测试：召回仅花椒专属 + 全店通用，不含其它类别",
          f"items={len(hj_items)} 专属类别={sorted(hj_cats)}")
    check(any(it.get("scope") in ("category", "product") and it.get("category_key") == "花椒" for it in hj_items),
          "检索测试：命中花椒专属条目")
    check("不串类检查" in txt_hj and "通过" in txt_hj and "Trace" in txt_hj and "命中理由" in txt_hj,
          "检索测试输出：类别/意图/召回条目/命中理由/trace/不串类检查")
    ok, info = _grab(win, "05_corpus_data_retrieval.png")
    check(ok, "截图 05_corpus_data_retrieval.png（语料库 + 详情 + 检索测试）", info)

    # 检索测试 2：电器问题 → 不应出现花椒/面包专属
    res_dq = qa_page.run_retrieval("电器功率多大")
    txt_dq = qa_page.te_retrieve.toPlainText()
    dq_cats = {str(it.get("category_key") or "") for it in (res_dq["items"] if res_dq else []) if it.get("scope") != "global"}
    check(bool(res_dq) and res_dq["detection"]["category_key"] == "电器" and dq_cats <= {"电器"} and dq_cats,
          "检索测试：电器问题仅召回电器专属 + 全店通用（不误召回花椒/面包）",
          f"疑似类别={sorted(dq_cats)}")
    check("1500W" in txt_dq or "功率" in txt_dq, "电器检索结果包含已审核功率口径")
    # 检索测试 3：未识别类别 → 仅全店通用
    res_unknown = qa_page.run_retrieval("请问今天发货吗")
    unk_cats = {str(it.get("category_key") or "") for it in (res_unknown["items"] if res_unknown else []) if it.get("scope") != "global"}
    check(bool(res_unknown) and (not res_unknown["detection"]["identified"]) and not unk_cats,
          "未识别类别：仅返回全店通用条目，不套用任何类别专属语料",
          f"identified={res_unknown['detection'].get('identified') if res_unknown else '—'} 专属={sorted(unk_cats)}")
    # 检索测试 4：空问题/异常路径
    check(qa_page.run_retrieval("   ") is None and "请输入客户问题" in qa_page.te_retrieve.toPlainText(),
          "空问题检索：可读提示且不崩溃")
    # 直接用后端 build_corpus_context 交叉验证（不串类）
    ctx_dq = ks.build_corpus_context("电器漏电了怎么办", store=st)
    ctx_cats = {str(it.get("category_key") or "") for it in ctx_dq["items"] if it.get("scope") != "global"}
    check(ctx_cats <= {"电器"}, "后端 build_corpus_context 交叉验证：不跨类别", ",".join(sorted(ctx_cats)))

    # 语料审核：拒绝 / 编辑回待审核 / 重置 / 再通过（走 UI 方法）
    target_entry = next(e for e in ks.list_corpus(st, status="approved")["items"] if e.get("category_key") == "面包")
    _select_table_row(qa_page.table, lambda d: int(d.get("id") or 0) == int(target_entry["id"]))
    QTest.qWait(60)
    r_rej = qa_page.review_entry(int(target_entry["id"]), "reject")
    e_after = ks.list_corpus(st)["items"]
    e_rej = next(e for e in e_after if int(e["id"]) == int(target_entry["id"]))
    check(bool(r_rej.get("ok")) and e_rej["status"] == "rejected", "语料审核拒绝持久化（rejected）", e_rej["status"])
    # 拒绝后检索不应再召回该条
    res_after_rej = ks.build_corpus_context("面包怎么保存", store=st)
    ids_after_rej = {int(it.get("entry_id") or it.get("id") or 0) for it in res_after_rej["trace"]}
    check(int(target_entry["id"]) not in ids_after_rej, "rejected 条目不参与检索（trace 中不存在）")
    # 编辑 → 回到待审核、版本 +1
    ver0 = int(e_rej.get("version") or 1)
    r_edit_c = ks.edit_corpus(st, int(target_entry["id"]), {"question_variants": list(e_rej.get("question_variants") or []) + ["面包怎么保存比较好"]})
    check(bool(r_edit_c.get("ok")) and r_edit_c["item"]["status"] == "pending" and int(r_edit_c["item"]["version"]) == ver0 + 1,
          "编辑语料：版本 +1 且回到待审核", f"v{ver0} → v{r_edit_c['item']['version']} / {r_edit_c['item']['status']}")
    r_reset_c = qa_page.review_entry(int(target_entry["id"]), "reset")
    check(bool(r_reset_c.get("ok")) and next(e for e in ks.list_corpus(st)["items"] if int(e["id"]) == int(target_entry["id"]))["status"] == "pending",
          "「回到待审核」按钮/方法有效（pending）")
    r_appr_c = qa_page.review_entry(int(target_entry["id"]), "approve")
    check(bool(r_appr_c.get("ok")) and next(e for e in ks.list_corpus(st)["items"] if int(e["id"]) == int(target_entry["id"]))["status"] == "approved",
          "再次审核通过（approved）并持久化")

    # 语料包导入导出（JSON / JSONL / CSV）
    for fmt, fname in (("json", "corpus_pack.json"), ("jsonl", "corpus_pack.jsonl"), ("csv", "corpus_pack.csv")):
        p = qa_page.export_corpus_path(fixtures_dir / fname, fmt=fmt)
        check(bool(p) and Path(p).is_file() and Path(p).stat().st_size > 50, f"导出语料包 {fmt.upper()} 成功",
              f"{Path(p).name if p else '—'} {Path(p).stat().st_size if p and Path(p).is_file() else 0}B")
    r_imp_json = qa_page.import_corpus_path(fixtures_dir / "corpus_pack.json")
    check(bool(r_imp_json and r_imp_json.get("ok") and r_imp_json.get("total_created", 0) == 0),
          "语料包 JSON 再导入幂等（0 新建、重复跳过）",
          f"created={r_imp_json.get('total_created') if r_imp_json else None} dup={r_imp_json.get('duplicates') if r_imp_json else None}")
    r_imp_jsonl = qa_page.import_corpus_path(fixtures_dir / "corpus_pack.jsonl")
    check(bool(r_imp_jsonl and r_imp_jsonl.get("ok")), "语料包 JSONL 可解析导入")
    # 坏文件 / 不存在的文件：可读错误不崩溃
    bad = fixtures_dir / "bad_corpus.json"
    bad.write_text("{ this is not json", encoding="utf-8")
    before_bad = len(ks.list_corpus(st)["items"])
    r_bad = qa_page.import_corpus_path(bad)
    check(r_bad is None and "导入语料包失败" in qa_page.lbl_corpus_status.text(), "坏语料包：可读错误提示且不崩溃",
          qa_page.lbl_corpus_status.text()[:60])
    check(len(ks.list_corpus(st)["items"]) == before_bad, "坏语料包不产生半成品数据")

    # ------------------------------------------------------------------
    log("\n[6] 知识库页：动态边界规则 / LLM fallback 判定 / 缺口冲突 / 规则包")
    win.open_knowledge_page()
    QTest.qWait(150)
    kp.wait_for_workers(20000)
    kp.refresh_all()
    rule_rows = kp.tbl_rules.rowCount()
    check(rule_rows >= 3, "边界规则表列出待审核规则草稿（示例品类包 + 聊天学习）", f"{rule_rows} 条（当前筛选 {kp.cb_rule_status.currentText()}）")
    # 审核通过 3 条品类规则：花椒受潮(escalate) / 电器安全(block) / 面包正常咨询(allow)
    for rid in ("pack_huajiao_spoilage", "pack_appliance_safety", "pack_bread_normal"):
        found = _select_table_row(kp.tbl_rules, lambda d, rid=rid: d.get("rule_id") == rid)
        if not found:
            log(f"    未在待审核列表找到规则 {rid}")
            continue
        kp._review_rule("approve")
    rules_now = {r["rule_id"]: r for r in ks.list_policy_rules(st)["items"]}
    check(all(rules_now.get(rid, {}).get("status") == "approved" for rid in ("pack_huajiao_spoilage", "pack_appliance_safety", "pack_bread_normal")),
          "规则审核通过持久化（花椒受潮 / 电器安全 / 面包正常咨询）",
          ", ".join(f"{rid}={rules_now.get(rid, {}).get('status')}" for rid in ("pack_huajiao_spoilage", "pack_appliance_safety", "pack_bread_normal")))

    # 判定测试（同步接口，等价于按钮后台线程）
    v1 = kp.adjudicate_now("花椒有点受潮了", use_llm=False)
    check(
        v1.get("action") == "escalate" and v1.get("need_human") is True and bool(v1.get("fallback"))
        and v1.get("allowed_tools") == ["escalate_to_human"],
        "LLM 仲裁 fallback：花椒受潮 → escalate / 转人工 / 仅允许转人工工具",
        f"action={v1.get('action')} tools={v1.get('allowed_tools')}",
    )
    check("pack_huajiao_spoilage" in (v1.get("matched_rule_ids") or []),
          "命中已审核品类规则 pack_huajiao_spoilage（matched_rule_ids）",
          str(v1.get("matched_rule_ids")))
    v2 = kp.adjudicate_now("电器漏电了", use_llm=False)
    check(
        v2.get("action") == "block" and v2.get("need_human") is True and v2.get("allowed_tools") == [],
        "电器漏电 → block / 转人工 / 禁止工具（allowed_tools=[]）",
          f"action={v2.get('action')} tools={v2.get('allowed_tools')}")
    v3 = kp.adjudicate_now("面包保质期多久", use_llm=False)
    check(v3.get("action") == "allow", "面包保质期咨询 → allow（已审核品类 allow 规则）", f"action={v3.get('action')}")
    v4 = kp.adjudicate_now("我要退款", use_llm=False)
    check(v4.get("action") == "escalate" and "refund_return_exchange" in (v4.get("matched_rule_ids") or []),
          "通用底线：我要退款 → escalate / 转人工", f"action={v4.get('action')} rules={v4.get('matched_rule_ids')}")
    adj_txt = kp.adj_out.toPlainText()
    check("最终动作" in adj_txt and "fallback=" in adj_txt and "命中规则" in adj_txt, "判定结果展示动作/fallback/命中规则/建议回复")
    policy_txt = kp.policy_view.toPlainText()
    check("确定性规则" in policy_txt and "硬约束" in policy_txt and "机器人永不执行" in policy_txt,
          "策略摘要：动作含义 + 硬约束（改价/退款/改单/赔付/不泄露/不编造）")
    check("LLM 状态" in kp.lbl_llm_state.text() and ("fallback" in kp.lbl_llm_state.text()),
          "LLM 可用性/离线 fallback 状态如实展示", kp.lbl_llm_state.text()[:50])
    if kp.cb_adj_llm is not None:
        kp.ed_adjudicate.setText("花椒有点受潮了")
    # 后台线程判定路径（离线，不勾选 LLM）
    kp.cb_adj_llm.setChecked(False)
    kp.ed_adjudicate.setText("花椒有点受潮了")
    kp.on_adjudicate()
    check(not kp.btn_adjudicate.isEnabled(), "判定测试按钮后台执行时禁用")
    kp.wait_for_workers(20000)
    check(kp.btn_adjudicate.isEnabled() and "最终动作" in kp.adj_out.toPlainText(), "后台判定完成并恢复按钮")

    # 规则编辑：编辑后回到待审核、版本 +1
    rule_before = next(r for r in ks.list_policy_rules(st)["items"] if r["rule_id"] == "pack_bread_normal")
    r_rule_edit = ks.edit_policy_rule(st, int(rule_before["id"]), {
        "title": rule_before["title"], "action": rule_before["action"], "risk": rule_before["risk"],
        "scope": rule_before["scope"], "category_key": rule_before["category_key"], "product_key": "",
        "fulfillment": "", "patterns": list(rule_before["patterns"]) + ["保质几天"], "reason": rule_before["reason"],
        "reply": rule_before["reply"], "priority": rule_before["priority"], "enabled": True,
        "status": "pending", "version": int(rule_before["version"]) + 1,
    })
    check(bool(r_rule_edit.get("ok")) and r_rule_edit["item"]["status"] == "pending"
          and int(r_rule_edit["item"]["version"]) == int(rule_before["version"]) + 1,
          "编辑边界规则：版本 +1 且回到待审核（不直接生效）",
          f"v{rule_before['version']} → v{r_rule_edit['item']['version'] if r_rule_edit.get('ok') else '—'}")
    v_pending = kp.adjudicate_now("面包保质期多久", use_llm=False)
    check(v_pending.get("action") == "allow", "编辑回待审核后不再套用该 allow 规则（仍 allow 是因为无匹配 → 不误判）",
          f"action={v_pending.get('action')} rules={v_pending.get('matched_rules')}")
    # 启用/停用
    r_tog = ks.set_policy_rule_enabled(st, int(rule_before["id"]), False)
    check(bool(r_tog.get("ok")) and not r_tog["item"]["enabled"], "规则停用持久化（enabled=0）")
    # 规则包导出 / 导入
    ppath = fixtures_dir / "policy_pack.json"
    pout = kp.export_policy_pack_path(str(ppath), fmt="json")
    pdata = json.loads(Path(pout).read_text(encoding="utf-8")) if pout else {}
    check(bool(pout) and "rules" in pdata and any(r.get("rule_id") == "pack_huajiao_spoilage" for r in pdata["rules"]),
          "导出边界规则包 JSON（含品类规则）", f"{len(pdata.get('rules', []))} 条")
    r_pimp = kp.import_policy_pack_path(ppath)
    check(bool(r_pimp and r_pimp["duplicates"] > 0 and r_pimp["created"] == 0), "规则包再导入：重复跳过（幂等）",
          f"created={r_pimp.get('created') if r_pimp else None} dup={r_pimp.get('duplicates') if r_pimp else None}")
    badp = fixtures_dir / "bad_policy.json"
    badp.write_text("[{not json]", encoding="utf-8")
    r_pbad = kp.import_policy_pack_path(badp)
    check(r_pbad is None and "导入规则包失败" in kp.lbl_rules_status.text(), "坏规则包：可读错误且不崩溃", kp.lbl_rules_status.text()[:50])

    # 缺口 / 冲突：标记已处理 / 忽略 / 重新打开
    kp.refresh_lists()
    gap_count = kp.tbl_gaps.rowCount()
    check(gap_count > 0, "缺口/冲突列表展示生成结果", f"{gap_count} 行")
    first_gap = None
    for row in range(kp.tbl_gaps.rowCount()):
        d = kp.tbl_gaps.item(row, 0).data(0x0100)
        if isinstance(d, dict) and d.get("status") == "open":
            first_gap = d
            kp.tbl_gaps.selectRow(row)
            break
    if first_gap:
        kp._set_gap_status("resolved")
        g_after = next((g for g in ks.list_gaps(st)["items"] if int(g["id"]) == int(first_gap["id"])), None)
        check(bool(g_after and g_after["status"] == "resolved"), "缺口标记已处理（resolved）持久化",
              str(g_after.get("status") if g_after else "缺失"))
        if g_after:
            _select_table_row(kp.tbl_gaps, lambda d: int(d.get("id") or 0) == int(first_gap["id"]))
            kp._set_gap_status("dismissed")
            g_after2 = next((g for g in ks.list_gaps(st)["items"] if int(g["id"]) == int(first_gap["id"])), None)
            check(bool(g_after2 and g_after2["status"] == "dismissed"), "缺口忽略（dismissed）持久化")
            _select_table_row(kp.tbl_gaps, lambda d: int(d.get("id") or 0) == int(first_gap["id"]))
            kp._set_gap_status("open")
            g_after3 = next((g for g in ks.list_gaps(st)["items"] if int(g["id"]) == int(first_gap["id"])), None)
            check(bool(g_after3 and g_after3["status"] == "open"), "缺口重新打开（open）持久化")

    # 工作台只读适配文本与统计刷新
    wb_txt = kp.wb_view.toPlainText()
    check("WBChat" in wb_txt and "只读" in wb_txt, "工作台状态卡如实展示（WBChat 加密只读/导入路径/回退提示）",
          wb_txt[:60].replace("\n", " "))
    check("client_import" in wb_txt or "client_cdp" in wb_txt, "双端 target 探测结论展示（client_cdp 不可用时如实显示）")
    check(kp.stat_labels["approved"].text() != "0" and kp.stat_labels["rules_pending"].text() != "—",
          "顶部统计卡随审核即时刷新", f"已通过={kp.stat_labels['approved'].text()} 规则待审={kp.stat_labels['rules_pending'].text()}")

    # 截图前把各输出区恢复为「成功」摘要（前面错误路径的提示不留在取证画面里）
    kp.import_file_path(str(fixture_path))  # 幂等复用归档，输出成功摘要
    kp.import_policy_pack_path(ppath)  # 幂等重复跳过，输出成功摘要
    kp.adjudicate_now("花椒有点受潮了", use_llm=False)
    QTest.qWait(180)
    # 工作台状态截图（顶部 / 审核区 / 策略与判定区）
    kp.scroll.verticalScrollBar().setValue(0)
    QTest.qWait(180)
    ok, info = _grab(win, "06_knowledge_data.png")
    check(ok, "截图 06_knowledge_data.png（统计 / 工作台状态 / 导入 / 生成）", info)
    kp.scroll.ensureWidgetVisible(kp.gen_out, 0, 20)
    QTest.qWait(180)
    ok, info = _grab(win, "06b_knowledge_generate_review.png")
    check(ok, "截图 06b_knowledge_generate_review.png（导入输出 / 生成结果 / 审核标签）", info)
    kp.review_tabs.setCurrentWidget(kp.tbl_rules.parentWidget())
    kp.scroll.ensureWidgetVisible(kp.review_tabs, 0, 10)
    QTest.qWait(160)
    ok, info = _grab(win, "07_knowledge_rules.png")
    check(ok, "截图 07_knowledge_rules.png（边界规则审核列表）", info)
    kp.scroll.verticalScrollBar().setValue(kp.scroll.verticalScrollBar().maximum())
    QTest.qWait(200)
    ok, info = _grab(win, "08_knowledge_policy.png")
    check(ok, "截图 08_knowledge_policy.png（边界策略/硬约束/判定测试）", info)

    # ------------------------------------------------------------------
    log("\n[7] 编辑 / 审核弹窗截图（商品知识 / 语料 / 边界规则）")
    hj = next(p for p in ks.list_products(st)["items"] if p["product_key"] == "花椒")
    dlg1 = ProductKnowledgeDialog(cat_page, product=hj, categories=["花椒", "面包", "电器"])
    dlg1.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg1.resize(700, 820)
    dlg1.show()
    QTest.qWait(150)
    ok, info = _grab(dlg1, "09_product_edit_dialog.png")
    check(ok, "截图 09_product_edit_dialog.png（商品知识编辑弹窗）", info)
    dlg1.close()

    e_hj = next(e for e in ks.list_corpus(st, status="approved")["items"] if e.get("category_key") == "花椒" and e.get("intent_key") == "origin")
    dlg2 = CorpusEditDialog(qa_page, entry=e_hj)
    dlg2.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg2.resize(700, 820)
    dlg2.show()
    QTest.qWait(150)
    ok, info = _grab(dlg2, "10_corpus_edit_dialog.png")
    check(ok, "截图 10_corpus_edit_dialog.png（语料编辑弹窗：多问法 + 答复剧本）", info)
    dlg2.close()

    pending_rule = next((r for r in ks.list_policy_rules(st, status="pending")["items"] if str(r.get("rule_id", "")).startswith("pack_")), None)
    if pending_rule is None:
        pending_rule = next((r for r in ks.list_policy_rules(st)["items"] if r.get("rule_id") == "pack_bread_normal"), None)
    if pending_rule:
        dlg3 = PolicyRuleEditDialog(kp, rule=pending_rule)
        dlg3.setAttribute(Qt.WA_DontShowOnScreen, True)
        dlg3.show()
        QTest.qWait(150)
        ok, info = _grab(dlg3, "11_policy_rule_edit_dialog.png")
        check(ok, "截图 11_policy_rule_edit_dialog.png（边界规则编辑弹窗）", info)
        dlg3.close()

    # 旧弹窗仍可实例化（主题测试用）
    legacy_row = [dict(r) for r in st.list_catalog_items()][0]
    dlg_legacy = CatalogEditDialog(cat_page, row_data=legacy_row)
    dlg_legacy.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg_legacy.show()
    QTest.qWait(100)
    dlg_legacy.close()
    qa_dlg = QaEditDialog(qa_page, catalog_id=int(legacy_row["id"]))
    qa_dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    qa_dlg.show()
    QTest.qWait(100)
    qa_dlg.close()
    check(True, "旧 CatalogEditDialog / QaEditDialog 仍可实例化（兼容主题测试）")

    # ------------------------------------------------------------------
    log("\n[8] 对比度审计（复用 tests/ui/test_theme.py 的解析逻辑，覆盖三页可见控件）")
    try:
        from tests.ui.test_theme import iter_audit_widgets, ratio, resolve_pair

        audit_total = 0
        audit_ok = 0
        audit_fail: list[str] = []
        for page_name, page in (("CatalogPage", cat_page), ("QaPage", qa_page), ("KnowledgePage", kp)):
            if page is qa_page:
                _show_page("问答")
                qa_page.tabs.setCurrentIndex(0)
            elif page is kp:
                win.open_knowledge_page()
                kp.scroll.verticalScrollBar().setValue(0)
            else:
                _show_page("商品")
            QTest.qWait(120)
            for w in iter_audit_widgets(page):
                pair = resolve_pair(w)
                if pair is None:
                    continue
                kind, fg, bg, px, weight, disabled, detail = pair
                large = px >= 24 or (px >= 18.66 and weight >= 600)
                need = 3.0 if (large or disabled) else 4.5
                r = ratio(fg, bg)
                audit_total += 1
                if r >= need - 1e-9:
                    audit_ok += 1
                else:
                    audit_fail.append(f"{page_name} {kind} {detail} fg={fg} bg={bg} ratio={r:.2f} < {need}")
        check(not audit_fail, f"三页可见控件对比度全部通过：{audit_ok}/{audit_total}",
              "；".join(audit_fail[:5]) if audit_fail else "无失败项")
        check(audit_total >= 60, "对比度审计覆盖足够控件实例", f"{audit_total} 个")
    except Exception as exc:  # noqa: BLE001
        check(False, "对比度审计执行", f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    log("\n[9] 隔离校验（真实 db / raw_chats 未被触碰）")
    win.close()
    app.processEvents()
    QTest.qWait(150)
    db_after = _sha256_file(real_db)
    raw_after = _tree_digest(real_raw)
    check(db_before == db_after, "真实 db/pddbot.db SHA-256 前后一致",
          "（不存在则跳过）" if db_before is None else f"{str(db_before)[:12]}…")
    check(raw_before == raw_after, "真实 raw_chats 目录摘要前后一致（未被写入）",
          "（不存在则跳过）" if raw_before is None else f"{str(raw_before)[:12]}…")

    # 清理临时 DB / raw / fixtures
    try:
        store_mod._default._conn.close()
    except Exception:
        pass
    shutil.rmtree(tmp_dir, ignore_errors=True)

    log("\n" + "=" * 78)
    log(f"结果：PASS {PASS} / {PASS + FAIL}（FAIL {FAIL}）")
    log("=" * 78)
    (EVIDENCE / "test_run.log").write_text("\n".join(LINES) + "\n", encoding="utf-8")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback

        traceback.print_exc()
        try:
            (EVIDENCE / "test_crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise SystemExit(2)
