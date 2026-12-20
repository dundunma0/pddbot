"""问答 · 分类语料库工作台（通用电商 · 多品类）+ 知识库工作台 + 标准问答（旧兼容）。

三个标签页：
1. 分类语料库（主体）：knowledge 后端的 corpus_entry —— 按 类别 / 意图 / 审核状态 / 关键词 筛选；
   表格 + 详情（全部问法变体、答复/答复剧本、关键词/反关键词、来源、审核信息）；
   通过/拒绝/编辑/回到待审核（草稿与拒绝不注入运行时）；导入/导出语料包 JSON/JSONL/CSV；
   检索测试：调用 knowledge.service.build_corpus_context 展示识别类别/商品/置信度/候选、意图、
   召回条目与 trace，并校验「不跨类别误召回」；同时附带 decide_policy 的边界判定。
2. 知识库：内嵌 KnowledgePage（工作台适配 / 聊天不可变归档 / 后台生成草稿 / 审核 / 边界规则）。
3. 标准问答（旧）：保留原 qa_item 的全部管理（新增/编辑/删除/筛选），不丢失旧链路。

兼容：QaEditDialog 保留原构造签名（row_data / catalog_id）；QaPage.cb_filter 指向本页
「类别」筛选下拉（供既有 UI 主题测试/预览脚本做下拉打开态）。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import store as store_mod
from gui.pages.knowledge import (
    KnowledgePage,
    clip,
    esc,
    html_table,
    make_card,
    make_table,
    make_text_browser,
    put_row,
    scope_cn,
    selected_data,
    select_by_id,
    status_cn,
)
from gui.theme import (
    enforce_button_heights,
    hint_label,
    page_title,
    set_variant,
    subtitle_label,
)
from knowledge import service as ks
from tools import catalog as catalog_mod


def _fmt_ts(ts: int | None) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%m-%d %H:%M")
    except (ValueError, OSError):
        return "—"


def _fmt_ts_full(ts: Any) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, TypeError):
        return "—"


def _catalog_choices() -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for r in store_mod.get().list_catalog_items():
        rd = {k: r[k] for k in r.keys()}
        out.append(
            (
                int(rd["id"]),
                catalog_mod.catalog_display_label(
                    match_type=rd.get("match_type") or "",
                    match_value=rd.get("match_value") or "",
                    description=rd.get("description") or "",
                    share_body=rd.get("share_body") or "",
                ),
            ),
        )
    return out


def _scope_label(rd: dict[str, Any]) -> str:
    cid = rd.get("catalog_id")
    if cid in (None, 0, "", "0"):
        return "全店"
    if not rd.get("cat_match_type"):
        return "商品已删除"
    return catalog_mod.catalog_display_label(
        match_type=rd.get("cat_match_type") or "",
        match_value=rd.get("cat_match_value") or "",
        description=rd.get("cat_description") or "",
        share_body=rd.get("cat_share_body") or "",
    )


def _lines_to_list(text: str) -> list[str]:
    out: list[str] = []
    for line in str(text or "").splitlines():
        s = line.strip()
        if s and s not in out:
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# 标准问答（旧 qa_item）编辑弹窗 —— 保留类名与构造签名
# ---------------------------------------------------------------------------
class QaEditDialog(QDialog):
    """新增 / 编辑 qa_item（标准问答（旧），按全店或 catalog_item 作用域）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        row_data: dict[str, Any] | None = None,
        *,
        catalog_id: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑标准问答（旧）" if row_data else "新增标准问答（旧）")
        self.resize(580, 540)
        self._row_id: int | None = row_data["id"] if row_data else None

        form = QFormLayout()

        self.cb_scope = QComboBox()
        self.cb_scope.addItem("全店通用（通用口径、通用流程等）", None)
        for cid, label in _catalog_choices():
            self.cb_scope.addItem(label, cid)

        preset = catalog_id
        if row_data is not None:
            preset = row_data.get("catalog_id")
        if preset not in (None, 0, "", "0"):
            idx = self.cb_scope.findData(int(preset))
            if idx >= 0:
                self.cb_scope.setCurrentIndex(idx)
            else:
                self.cb_scope.addItem(f"商品已删除 (id={preset})", None)

        self.te_q = QTextEdit()
        self.te_q.setPlaceholderText(
            "例如：花椒怎么保存 / 面包保质期多久 / 电器功率多大 / 怎么发货",
        )
        self.te_q.setFixedHeight(80)

        self.te_a = QTextEdit()
        self.te_a.setPlaceholderText(
            "该范围下的标准答复。只写这一件商品有依据的事实（如：产地、保质期、功率、保修），"
            "不要写到其它商品/类别；不确定的写转人工或留空。",
        )
        self.te_a.setFixedHeight(180)

        self.cb_enabled = QCheckBox("启用（有答复时提供给客服参考）")
        self.cb_enabled.setChecked(True)

        if row_data:
            self.te_q.setPlainText(row_data.get("question") or "")
            self.te_a.setPlainText(row_data.get("answer") or "")
            self.cb_enabled.setChecked(bool(row_data.get("enabled", 1)))

        form.addRow("适用范围", self.cb_scope)
        form.addRow("问题", self.te_q)
        form.addRow("标准答复", self.te_a)
        form.addRow("", self.cb_enabled)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        ok_btn = btns.button(QDialogButtonBox.Ok)
        if ok_btn is not None:
            set_variant(ok_btn, "primary")
        cancel_btn = btns.button(QDialogButtonBox.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(btns)
        enforce_button_heights(self)

    def _on_ok(self) -> None:
        q = self.te_q.toPlainText().strip()
        if not q:
            QMessageBox.warning(self, "校验", "问题不能为空")
            return
        a = self.te_a.toPlainText().strip()
        en = 1 if self.cb_enabled.isChecked() else 0
        cid = self.cb_scope.currentData()
        st = store_mod.get()
        try:
            if self._row_id is not None:
                st.update_qa_item(self._row_id, q, a, enabled=en, catalog_id=cid)
            else:
                st.insert_qa_item(q, a, enabled=en, catalog_id=cid)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(e))
            return
        logger.info("[GUI] 保存标准问答(旧) id={} catalog_id={}", self._row_id, cid)
        self.accept()


# ---------------------------------------------------------------------------
# 分类语料条目编辑弹窗
# ---------------------------------------------------------------------------
class CorpusEditDialog(QDialog):
    """编辑 corpus_entry：多问法变体 + 答复/答复剧本 + 关键词/反关键词；保存后回到待审核。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        entry: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self._entry = dict(entry or {})
        self._id: int | None = int(self._entry["id"]) if self._entry.get("id") else None
        if self._id is None:
            raise ValueError("CorpusEditDialog 需要已存在的语料条目（含 id）")
        self.setWindowTitle(f"编辑语料条目 #{self._id}（保存后回到待审核）")
        self.resize(700, 760)

        st = store_mod.get()
        try:
            cats = sorted(
                {str(c.get("category_key")) for c in (ks.list_categories(st).get("items") or []) if c.get("category_key")}
                | {str(e.get("category_key")) for e in (ks.list_corpus(st).get("items") or []) if e.get("category_key")}
            )
        except Exception:
            cats = []
        try:
            prods = sorted(
                {str(p.get("product_key")) for p in (ks.list_products(st).get("items") or []) if p.get("product_key")}
            )
        except Exception:
            prods = []
        try:
            intents = sorted(
                {str(i.get("intent_key")) for i in (ks.list_intents(st).get("items") or []) if i.get("intent_key")}
            )
        except Exception:
            intents = []

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.cb_cat = QComboBox()
        self.cb_cat.setEditable(True)
        self.cb_cat.addItem("")
        for c in cats:
            self.cb_cat.addItem(c)
        self.cb_cat.setEditText(str(self._entry.get("category_key") or ""))

        self.cb_prod = QComboBox()
        self.cb_prod.setEditable(True)
        self.cb_prod.addItem("")
        for p in prods:
            self.cb_prod.addItem(p)
        self.cb_prod.setEditText(str(self._entry.get("product_key") or ""))
        self.cb_prod.setToolTip("留空 = 类别/全店通用；填写则仅适用于该商品（product 层）")

        self.cb_intent = QComboBox()
        self.cb_intent.setEditable(True)
        self.cb_intent.addItem("")
        for i in intents:
            self.cb_intent.addItem(i)
        self.cb_intent.setEditText(str(self._entry.get("intent_key") or ""))

        self.te_variants = QTextEdit()
        self.te_variants.setPlaceholderText("问法变体，每行一条（至少一条）")
        self.te_variants.setFixedHeight(90)
        self.te_variants.setPlainText("\n".join(str(v) for v in (self._entry.get("question_variants") or [])))

        self.te_answer = QTextEdit()
        self.te_answer.setPlaceholderText("答复正文 / 答复剧本的首句（只写有依据的口径，不编造价格、库存、承诺）")
        self.te_answer.setFixedHeight(84)

        pb = dict(self._entry.get("answer_playbook") or {}) if isinstance(self._entry.get("answer_playbook"), dict) else {}
        answer = str(pb.pop("answer", "") or "")
        self.te_answer.setPlainText(answer)

        self.te_playbook = QTextEdit()
        self.te_playbook.setObjectName("attrsEditor")
        self.te_playbook.setProperty("mono", "true")
        self.te_playbook.setPlaceholderText(
            "答复剧本附加字段（JSON 对象，可留空 {}）：\n"
            '{"steps": ["..."], "conditions": ["..."], "negative_conditions": ["..."], '
            '"slots": ["商品名"], "allowed_tools": ["send_text"], "escalate_conditions": ["..."], '
            '"fallback_text": "...", "followup_strategy": "..."}'
        )
        self.te_playbook.setFixedHeight(130)
        import json as _json

        self.te_playbook.setPlainText(_json.dumps(pb, ensure_ascii=False, indent=2))

        self.le_keywords = QLineEdit("、".join(str(x) for x in (self._entry.get("keywords") or [])))
        self.le_keywords.setPlaceholderText("关键词，逗号/顿号分隔，例如：花椒、产地")
        self.le_negative = QLineEdit("、".join(str(x) for x in (self._entry.get("negative_keywords") or [])))
        self.le_negative.setPlaceholderText("反关键词（命中则排除本条），逗号/顿号分隔")

        self.sp_priority = QSpinBox()
        self.sp_priority.setRange(0, 1000)
        self.sp_priority.setMinimumHeight(36)
        try:
            self.sp_priority.setValue(int(self._entry.get("priority") or 0))
        except (TypeError, ValueError):
            self.sp_priority.setValue(0)

        self.le_source = QLineEdit(str(self._entry.get("source") or "manual:gui"))

        form.addRow("类别 category_key", self.cb_cat)
        form.addRow("适用商品 product_key", self.cb_prod)
        form.addRow("意图 intent_key", self.cb_intent)
        form.addRow("问法变体（每行一条）", self.te_variants)
        form.addRow("答复", self.te_answer)
        form.addRow("答复剧本附加（JSON）", self.te_playbook)
        form.addRow("关键词", self.le_keywords)
        form.addRow("反关键词", self.le_negative)
        form.addRow("优先级", self.sp_priority)
        form.addRow("来源", self.le_source)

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
        import json as _json

        variants = _lines_to_list(self.te_variants.toPlainText())
        if not variants:
            QMessageBox.warning(self, "校验", "至少填写一条问法变体（每行一条）")
            return
        answer = self.te_answer.toPlainText().strip()
        extra_txt = self.te_playbook.toPlainText().strip()
        if extra_txt:
            try:
                extra = _json.loads(extra_txt)
            except _json.JSONDecodeError as e:
                QMessageBox.warning(self, "校验", f"答复剧本 JSON 解析失败（第 {e.lineno} 行）：{e.msg}")
                return
            if not isinstance(extra, dict):
                QMessageBox.warning(self, "校验", "答复剧本附加字段必须是 JSON 对象")
                return
        else:
            extra = {}
        playbook: dict[str, Any] = {"answer": answer}
        for key, value in extra.items():
            if key == "answer":
                continue
            playbook[key] = value
        if not answer and not any(v for k, v in extra.items() if k != "answer" and v):
            QMessageBox.warning(self, "校验", "答复与答复剧本至少填写一项")
            return

        fields = {
            "category_key": self.cb_cat.currentText().strip(),
            "product_key": self.cb_prod.currentText().strip(),
            "intent_key": self.cb_intent.currentText().strip(),
            "question_variants": variants,
            "answer_playbook": playbook,
            "keywords": [x.strip() for x in self.le_keywords.text().replace("，", "、").replace(",", "、").split("、") if x.strip()],
            "negative_keywords": [x.strip() for x in self.le_negative.text().replace("，", "、").replace(",", "、").split("、") if x.strip()],
            "priority": int(self.sp_priority.value()),
            "source": self.le_source.text().strip() or str(self._entry.get("source") or "manual:gui"),
        }
        res = ks.edit_corpus(store_mod.get(), int(self._id or 0), fields)
        if not res.get("ok"):
            QMessageBox.warning(self, "保存失败", str(res.get("error") or "未知错误"))
            return
        logger.info("[GUI] 编辑语料条目 id={} → pending", self._id)
        self.accept()


def render_corpus_html(entry: dict[str, Any], intents_map: dict[str, str] | None = None) -> str:
    """语料条目详情 HTML（全部问法变体、答复剧本、来源、审核信息）。"""
    intents_map = intents_map or {}
    e = entry or {}
    pb = e.get("answer_playbook") if isinstance(e.get("answer_playbook"), dict) else {}
    variants = [str(v) for v in (e.get("question_variants") or [])]
    intent_key = str(e.get("intent_key") or "—")
    intent_name = str(intents_map.get(intent_key) or "")
    risks = [str(x) for x in (e.get("risk_flags") or [])]
    refs = [str(x) for x in (e.get("source_refs") or [])]
    try:
        conf = float(e.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0

    meta_rows = [
        [
            "状态 / 版本",
            f"<b>{esc(status_cn(e.get('status')))}</b> · v{esc(e.get('version') or 1)}"
            + ("　<i>（编辑后回到待审核）</i>" if str(e.get("status")) != "approved" else ""),
        ],
        [
            "层级 / 类别 / 商品",
            f"{esc(scope_cn(e.get('scope')))}（{esc(e.get('scope') or '—')}）· 类别={esc(e.get('category_key') or '全店')}"
            f" · 商品={esc(e.get('product_key') or '不限')}",
        ],
        [
            "意图",
            esc(intent_key) + (f"（{esc(intent_name)}）" if intent_name else ""),
        ],
        ["置信度 / 优先级", f"{conf:.2f} / {esc(e.get('priority') or 0)}"],
        ["来源", esc(e.get("source") or "—") + ("<br><small>" + esc("、".join(refs)) + "</small>" if refs else "")],
        [
            "审核信息",
            (
                f"审核人 {esc(e.get('reviewed_by'))} · {esc(_fmt_ts_full(e.get('reviewed_at')))}"
                if e.get("reviewed_by") or e.get("reviewed_at")
                else "尚未审核（草稿/待审核）"
            )
            + (f" · 备注：{esc(e.get('review_note'))}" if e.get("review_note") else ""),
        ],
        ["关键词", esc("、".join(str(x) for x in (e.get("keywords") or [])) or "—")],
        ["反关键词", esc("、".join(str(x) for x in (e.get("negative_keywords") or [])) or "—")],
        ["风险标记", esc("、".join(risks) or "—")],
    ]

    parts: list[str] = [
        f"<h3>语料条目 #{esc(e.get('id'))}</h3>",
        html_table(meta_rows, header=["字段", "内容"]),
        "<p><b>问法变体（全部）</b></p>",
        ("<ul>" + "".join(f"<li>{esc(v)}</li>" for v in variants) + "</ul>") if variants else "<p><i>（无问法）</i></p>",
        "<p><b>答复 / 答复剧本</b></p>",
        f"<p>{esc(pb.get('answer')) if pb.get('answer') else '<i>（无答复文本）</i>'}</p>",
    ]

    def _bullets(title: str, value: Any, ordered: bool = False) -> None:
        if isinstance(value, dict):
            items = [f"{k}：{v}" for k, v in value.items()]
        elif isinstance(value, (list, tuple)):
            items = [str(v) for v in value if str(v).strip()]
        else:
            items = [str(value)] if str(value or "").strip() else []
        if not items:
            return
        tag = "ol" if ordered else "ul"
        parts.append(f"<p><b>{esc(title)}</b></p><{tag}>" + "".join(f"<li>{esc(x)}</li>" for x in items) + f"</{tag}>")

    _bullets("答复步骤（steps）", pb.get("steps"), ordered=True)
    _bullets("适用条件（conditions）", pb.get("conditions"))
    _bullets("禁止条件（negative_conditions）", pb.get("negative_conditions"))
    _bullets("需确认槽位（slots）", pb.get("slots"))
    _bullets("允许工具（allowed_tools）", pb.get("allowed_tools"))
    _bullets("转人工条件（escalate_conditions）", pb.get("escalate_conditions"))
    if pb.get("fallback_text"):
        parts.append(f"<p><b>兜底（fallback_text）</b><br>{esc(pb.get('fallback_text'))}</p>")
    if pb.get("followup_strategy"):
        parts.append(f"<p><b>追问策略（followup_strategy）</b><br>{esc(pb.get('followup_strategy'))}</p>")

    known = {"answer", "steps", "conditions", "negative_conditions", "slots", "allowed_tools",
             "escalate_conditions", "fallback_text", "followup_strategy"}
    extra = {k: v for k, v in pb.items() if k not in known and v not in (None, "", [], {})}
    if extra:
        _bullets("其它剧本字段", extra)

    parts.append(
        "<p><small>生效规则：仅 status=approved 的条目可被检索与注入；product &gt; category &gt; global；"
        "未识别/歧义类别只召回全店通用，不套用其它类别；反关键词命中即排除。</small></p>"
    )
    return "".join(parts)


# ---------------------------------------------------------------------------
# 问答 · 分类语料库工作台
# ---------------------------------------------------------------------------
class QaPage(QWidget):
    def __init__(self, main_window) -> None:
        super().__init__()
        self.main_window = main_window
        self._all_entries: list[dict[str, Any]] = []
        self._intents_map: dict[str, str] = {}
        self._legacy_all_rows: list[dict[str, Any]] = []
        self._build_ui()
        self.refresh()

    # ---------- UI ----------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        layout.addWidget(page_title("问答 · 分类语料库工作台"))
        layout.addWidget(
            subtitle_label(
                "语料按 类别 / 商品 / 意图 解耦：每条含多条问法变体与答复剧本（步骤/条件/工具/转人工/兜底），"
                "可导入导出语料包；只有人工审核通过（approved）的条目才会被检索与注入，"
                "product > category > global，未识别或歧义类别不会串用其它品类。"
            )
        )

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_corpus_tab(), "分类语料库")
        self.knowledge_page = KnowledgePage(self.main_window)
        self.tabs.addTab(self.knowledge_page, "知识库 · 归档 / 生成 / 审核")
        self.tabs.addTab(self._build_legacy_tab(), "标准问答（旧）")
        self.btn_open_studio = QPushButton("🧪 打开商品问答管理 / 模拟会话窗口")
        self.btn_open_studio.setToolTip(
            "在独立窗口中打开商品/问答管理器 + 整套系统模拟会话（含工单、飞书通知、回执与动作日志）"
        )
        set_variant(self.btn_open_studio, "primary")
        self.btn_open_studio.clicked.connect(self.open_studio_window)
        self.tabs.setCornerWidget(self.btn_open_studio, Qt.Corner.TopRightCorner)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs, 1)

    def open_studio_window(self) -> None:
        """打开独立的商品问答管理 / 模拟会话窗口。"""
        mw = self.main_window
        if mw is not None and hasattr(mw, "open_studio_window"):
            mw.open_studio_window()
            return
        win = getattr(self, "_studio_window", None)
        if win is None:
            from gui.pages.studio_window import StudioWindow

            win = StudioWindow(None, self)
            self._studio_window = win
        win.panel.refresh_all()
        win.show()
        win.raise_()
        win.activateWindow()

    # ---------- 分类语料库标签页 ----------
    def _build_corpus_tab(self) -> QWidget:
        scroll = QScrollArea()
        self.corpus_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # 操作条
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.btn_import_corpus = QPushButton("导入语料包")
        self.btn_export_corpus = QPushButton("导出语料包")
        self.btn_corpus_refresh = QPushButton("🔄 刷新")
        set_variant(self.btn_import_corpus, "accent")
        set_variant(self.btn_export_corpus, "accent")
        self.btn_import_corpus.clicked.connect(self.on_import_corpus)
        self.btn_export_corpus.clicked.connect(self.on_export_corpus)
        self.btn_corpus_refresh.clicked.connect(self.refresh)
        for b in (self.btn_import_corpus, self.btn_export_corpus, self.btn_corpus_refresh):
            row1.addWidget(b)
        row1.addStretch(1)
        self.lbl_corpus_counts = hint_label("共 0 条")
        row1.addWidget(self.lbl_corpus_counts)
        root.addLayout(row1)

        # 筛选条
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("类别"))
        self.cb_filter = QComboBox()  # 兼容既有主题测试/预览脚本：下拉打开态
        self.cb_filter.setMinimumWidth(110)
        self.cb_filter.currentIndexChanged.connect(self._apply_corpus_filter)
        row2.addWidget(self.cb_filter)
        row2.addWidget(QLabel("意图"))
        self.cb_intent = QComboBox()
        self.cb_intent.setMinimumWidth(120)
        self.cb_intent.currentIndexChanged.connect(self._apply_corpus_filter)
        row2.addWidget(self.cb_intent)
        row2.addWidget(QLabel("状态"))
        self.cb_status = QComboBox()
        self.cb_status.addItem("全部", "__all__")
        self.cb_status.addItem("待审核", "pending")
        self.cb_status.addItem("已通过", "approved")
        self.cb_status.addItem("已拒绝", "rejected")
        self.cb_status.currentIndexChanged.connect(self._apply_corpus_filter)
        row2.addWidget(self.cb_status)
        row2.addWidget(QLabel("关键词"))
        self.ed_keyword = QLineEdit()
        self.ed_keyword.setPlaceholderText("问法 / 答复 / 关键词 / 商品")
        self.ed_keyword.setClearButtonEnabled(True)
        self.ed_keyword.textChanged.connect(self._apply_corpus_filter)
        row2.addWidget(self.ed_keyword, 1)
        self.lbl_count = hint_label("显示 0 条")
        row2.addWidget(self.lbl_count)
        root.addLayout(row2)

        self.lbl_corpus_status = hint_label("")
        self.lbl_corpus_status.setVisible(False)
        root.addWidget(self.lbl_corpus_status)

        self.lbl_corpus_empty = hint_label("")
        root.addWidget(self.lbl_corpus_empty)

        # 表格（全宽；下方并排「语料详情」+「检索测试」）
        self.table = make_table(
            ["类别", "意图", "适用商品", "问法变体", "答复 / 剧本摘要", "置信度", "风险", "状态"],
            stretch_cols=(3, 4),
        )
        self.table.setMinimumHeight(170)
        self.table.itemSelectionChanged.connect(self._on_corpus_selection)
        self.table.doubleClicked.connect(self.on_edit_corpus)
        root.addWidget(self.table, 1)

        # 审核操作条
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.btn_approve = QPushButton("✓ 通过")
        self.btn_reject = QPushButton("✕ 拒绝")
        self.btn_edit_corpus = QPushButton("✏️ 编辑")
        self.btn_reset = QPushButton("↺ 回到待审核")
        set_variant(self.btn_edit_corpus, "accent")
        self.btn_approve.clicked.connect(lambda: self.review_selected("approve"))
        self.btn_reject.clicked.connect(lambda: self.review_selected("reject"))
        self.btn_edit_corpus.clicked.connect(self.on_edit_corpus)
        self.btn_reset.clicked.connect(lambda: self.review_selected("reset"))
        for b in (self.btn_approve, self.btn_reject, self.btn_edit_corpus, self.btn_reset):
            row3.addWidget(b)
        row3.addStretch(1)
        row3.addWidget(hint_label("草稿 / 已拒绝不会注入运行时；编辑后自动回到待审核；通过时会做隐私/边界校验。"))
        root.addLayout(row3)

        # 底部并排：左=语料详情，右=检索测试（结果立即可见，无需滚动到底部）
        bottom = QSplitter(Qt.Horizontal)
        card, card_lay = make_card("语料详情", object_name="statCard")
        self.detail = make_text_browser(min_height=150)
        card_lay.addWidget(self.detail)
        bottom.addWidget(card)
        self.detail.setHtml("<p>选择上方语料条目查看：全部问法变体、答复/答复剧本、关键词/反关键词、来源与审核信息。</p>")

        grp = QGroupBox("检索测试（只检索已审核语料；类别/意图/召回/trace/不串类）")
        g = QGridLayout(grp)
        g.setContentsMargins(12, 18, 12, 10)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        g.addWidget(QLabel("客户问题"), 0, 0)
        self.ed_query = QLineEdit()
        self.ed_query.setPlaceholderText("例如：花椒产地哪里？ / 面包保质期多久？ / 电器功率多大？")
        self.ed_query.returnPressed.connect(self.on_retrieve)
        g.addWidget(self.ed_query, 0, 1)
        g.addWidget(QLabel("商品上下文"), 1, 0)
        self.ed_goods = QLineEdit()
        self.ed_goods.setPlaceholderText("可选：product_key（如 花椒），留空按文本识别")
        g.addWidget(self.ed_goods, 1, 1)
        self.btn_retrieve = QPushButton("检索测试")
        set_variant(self.btn_retrieve, "primary")
        self.btn_retrieve.clicked.connect(self.on_retrieve)
        g.addWidget(self.btn_retrieve, 2, 1)
        self.te_retrieve = make_text_browser(console=True, min_height=110, max_height=240)
        g.addWidget(self.te_retrieve, 3, 0, 1, 2)
        self.te_retrieve.setPlainText(
            "输入问题后点「检索测试」：展示识别类别/商品/置信度/候选、意图、召回条目与 trace、"
            "不串类检查，以及 decide_policy 的边界判定。"
        )
        bottom.addWidget(grp)
        bottom.setStretchFactor(0, 1)
        bottom.setStretchFactor(1, 1)
        bottom.setSizes([500, 540])
        bottom.setMinimumHeight(280)
        root.addWidget(bottom)

        scroll.setWidget(tab)
        return scroll

    # ---------- 标准问答（旧）标签页 ----------
    def _build_legacy_tab(self) -> QWidget:
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)
        root.addWidget(
            hint_label(
                "旧 pddbot 标准问答（qa_item）：全店通用或按旧 catalog_item 绑定；保留原新增/编辑/删除/筛选能力，"
                "不丢失旧链路。新的分类语料请用「分类语料库」标签页（按类别/意图/剧本管理，可导入导出）。"
            )
        )

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_add = QPushButton("➕ 新增标准问答")
        self.btn_edit = QPushButton("✏️ 编辑")
        self.btn_del = QPushButton("🗑 删除")
        self.btn_refresh_legacy = QPushButton("🔄 刷新")
        set_variant(self.btn_add, "primary")
        set_variant(self.btn_del, "dangerOutline")
        for b in (self.btn_add, self.btn_edit, self.btn_del, self.btn_refresh_legacy):
            bar.addWidget(b)
        bar.addSpacing(12)
        bar.addWidget(QLabel("筛选"))
        self.legacy_cb_filter = QComboBox()
        self.legacy_cb_filter.setMinimumWidth(260)
        bar.addWidget(self.legacy_cb_filter)
        bar.addStretch(1)
        self.lbl_legacy_count = hint_label("共 0 条")
        bar.addWidget(self.lbl_legacy_count)
        root.addLayout(bar)

        self.btn_add.clicked.connect(self.on_add)
        self.btn_edit.clicked.connect(self.on_edit)
        self.btn_del.clicked.connect(self.on_delete)
        self.btn_refresh_legacy.clicked.connect(self._refresh_legacy)
        self.legacy_cb_filter.currentIndexChanged.connect(self._apply_legacy_filter)

        self.legacy_table = make_table(
            ["启用", "范围", "问题", "答复", "更新时间"], stretch_cols=(2, 3)
        )
        self.legacy_table.verticalHeader().setVisible(False)
        self.legacy_table.doubleClicked.connect(self.on_edit)
        root.addWidget(self.legacy_table, 1)
        return tab

    # ---------- 标签页联动 ----------
    def _on_tab_changed(self, index: int) -> None:
        w = self.tabs.widget(index)
        if w is self.knowledge_page:
            self.knowledge_page.on_shown()
        elif w is getattr(self, "_legacy_tab_widget", None):
            self._refresh_legacy()
        elif index == 2:
            self._refresh_legacy()

    def show_knowledge_tab(self) -> None:
        """主窗口「知识库」入口：切到内嵌的知识库工作台并刷新/探测。"""
        self.tabs.setCurrentWidget(self.knowledge_page)
        self.knowledge_page.on_shown()

    # ---------- 刷新 ----------
    def refresh(self) -> None:
        self._refresh_corpus()
        self._refresh_legacy()

    def _refresh_corpus(self) -> None:
        st = store_mod.get()
        keep = None
        sel = selected_data(self.table)
        if sel:
            keep = sel.get("id")
        try:
            res = ks.list_corpus(st)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 读取语料失败: {}", exc)
            self.lbl_corpus_counts.setText(f"读取语料失败：{type(exc).__name__}: {exc}")
            return
        items = list(res.get("items") or [])
        items.sort(key=lambda e: (str(e.get("status")) != "pending", str(e.get("category_key") or ""), int(e.get("id") or 0)))
        self._all_entries = items
        try:
            self._intents_map = {
                str(i.get("intent_key")): str(i.get("name") or "")
                for i in (ks.list_intents(st).get("items") or [])
                if i.get("intent_key")
            }
        except Exception:
            self._intents_map = {}
        counts = res.get("counts") or {}
        self.lbl_corpus_counts.setText(
            f"语料 {counts.get('total', 0)} 条 · 待审核 {counts.get('pending', 0)} · "
            f"已通过 {counts.get('approved', 0)} · 已拒绝 {counts.get('rejected', 0)}"
        )
        self._rebuild_corpus_filters()
        self._apply_corpus_filter(keep_id=keep)

    def _rebuild_corpus_filters(self) -> None:
        try:
            cat_keys = sorted(
                {str(c.get("category_key")) for c in (ks.list_categories(store_mod.get()).get("items") or []) if c.get("category_key")}
                | {str(e.get("category_key")) for e in self._all_entries if e.get("category_key")}
            )
        except Exception:
            cat_keys = sorted({str(e.get("category_key")) for e in self._all_entries if e.get("category_key")})
        keep_cat = self.cb_filter.currentData() if hasattr(self, "cb_filter") else "__all__"
        keep_intent = self.cb_intent.currentData() if hasattr(self, "cb_intent") else "__all__"

        self.cb_filter.blockSignals(True)
        self.cb_filter.clear()
        self.cb_filter.addItem("全部类别", "__all__")
        self.cb_filter.addItem("仅全店通用", "__none__")
        for ck in cat_keys:
            self.cb_filter.addItem(ck, ck)
        idx = self.cb_filter.findData(keep_cat)
        self.cb_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_filter.blockSignals(False)

        intent_keys: list[str] = []
        for e in self._all_entries:
            ik = str(e.get("intent_key") or "")
            if ik and ik not in intent_keys:
                intent_keys.append(ik)
        for ik in self._intents_map:
            if ik not in intent_keys:
                intent_keys.append(ik)
        intent_keys.sort()
        self.cb_intent.blockSignals(True)
        self.cb_intent.clear()
        self.cb_intent.addItem("全部意图", "__all__")
        for ik in intent_keys:
            name = self._intents_map.get(ik) or ""
            self.cb_intent.addItem(f"{ik}（{name}）" if name else ik, ik)
        idx = self.cb_intent.findData(keep_intent)
        self.cb_intent.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_intent.blockSignals(False)

    def _filtered_corpus(self) -> list[dict[str, Any]]:
        cat = self.cb_filter.currentData() if hasattr(self, "cb_filter") else "__all__"
        intent = self.cb_intent.currentData() if hasattr(self, "cb_intent") else "__all__"
        status = self.cb_status.currentData() if hasattr(self, "cb_status") else "__all__"
        kw = self.ed_keyword.text().strip().lower() if hasattr(self, "ed_keyword") else ""
        out: list[dict[str, Any]] = []
        for e in self._all_entries:
            ck = str(e.get("category_key") or "")
            if cat == "__none__":
                if ck:
                    continue
            elif cat not in (None, "__all__") and ck != str(cat):
                continue
            if intent not in (None, "__all__") and str(e.get("intent_key") or "") != str(intent):
                continue
            if status not in (None, "__all__") and str(e.get("status") or "pending") != str(status):
                continue
            if kw:
                pb = e.get("answer_playbook") if isinstance(e.get("answer_playbook"), dict) else {}
                hay = " ".join(
                    [
                        ck,
                        str(e.get("product_key") or ""),
                        str(e.get("intent_key") or ""),
                        str(pb.get("answer") or ""),
                        " ".join(str(x) for x in (e.get("question_variants") or [])),
                        " ".join(str(x) for x in (e.get("keywords") or [])),
                        str(e.get("source") or ""),
                    ]
                ).lower()
                if kw not in hay:
                    continue
            out.append(e)
        return out

    def _apply_corpus_filter(self, *_args: Any, keep_id: Any = None) -> None:
        if not hasattr(self, "table"):
            return
        if keep_id is None:
            sel = selected_data(self.table)
            keep_id = sel.get("id") if sel else None
        shown = self._filtered_corpus()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for e in shown:
            pb = e.get("answer_playbook") if isinstance(e.get("answer_playbook"), dict) else {}
            variants = [str(v) for v in (e.get("question_variants") or [])]
            intent_key = str(e.get("intent_key") or "—")
            intent_name = self._intents_map.get(intent_key) or ""
            risks = [str(x) for x in (e.get("risk_flags") or [])]
            put_row(
                self.table,
                [
                    e.get("category_key") or "全店",
                    clip(intent_key + (f"（{intent_name}）" if intent_name else ""), 18),
                    e.get("product_key") or "不限",
                    clip("；".join(variants) or "—", 30),
                    clip(pb.get("answer") or "（无答复）", 30),
                    f"{float(e.get('confidence') or 0.0):.2f}",
                    clip("、".join(risks) or "—", 16),
                    status_cn(e.get("status")),
                ],
                e,
                tooltips=[
                    None,
                    intent_key + (f"（{intent_name}）" if intent_name else ""),
                    None,
                    "\n".join(variants),
                    str(pb.get("answer") or ""),
                    None,
                    "、".join(risks),
                    "来源：" + str(e.get("source") or "—"),
                ],
            )
        self.table.blockSignals(False)
        if keep_id is not None:
            select_by_id(self.table, keep_id)
        if self.table.selectionModel().selectedRows():
            self._on_corpus_selection()
        else:
            self._render_corpus_detail(None)
        total = len(self._all_entries)
        self.lbl_count.setText(f"显示 {len(shown)} 条 / 全部 {total} 条")
        if total == 0:
            self.lbl_corpus_empty.setText(
                "语料库为空：可在本页「导入语料包」，或切到「知识库 · 归档 / 生成 / 审核」页："
                "载入示例品类包（花椒 / 面包 / 电器）→ 开始生成草稿 → 审核通过后才可检索/注入。"
            )
            self.lbl_corpus_empty.setVisible(True)
        elif not shown:
            self.lbl_corpus_empty.setText(
                f"当前筛选没有匹配的语料条目（共 {total} 条）。可清空关键词或切换类别 / 意图 / 状态筛选。"
            )
            self.lbl_corpus_empty.setVisible(True)
        else:
            self.lbl_corpus_empty.setVisible(False)

    # ---------- 语料详情 / 审核 / 编辑 ----------
    def _selected_corpus(self) -> dict[str, Any] | None:
        return selected_data(self.table)

    def _on_corpus_selection(self) -> None:
        self._render_corpus_detail(self._selected_corpus())

    def _render_corpus_detail(self, entry: dict[str, Any] | None) -> None:
        if not entry:
            self.detail.setHtml(
                "<p>选择上方语料条目查看：全部问法变体、答复/答复剧本（步骤/条件/工具/转人工/兜底）、"
                "关键词/反关键词、来源与审核信息。</p>"
            )
            return
        self.detail.setHtml(render_corpus_html(entry, self._intents_map))

    def review_selected(self, action: str) -> dict[str, Any] | None:
        row = self._selected_corpus()
        if not row:
            self.lbl_corpus_status.setText("先选中一行语料条目，再点通过 / 拒绝 / 编辑。")
            self.lbl_corpus_status.setVisible(True)
            return None
        return self.review_entry(int(row["id"]), action)

    def review_entry(self, item_id: int, action: str) -> dict[str, Any]:
        """审核单条语料（通过/拒绝/回到待审核）；返回后端结果并刷新列表（保持选中）。"""
        res = ks.review_corpus(store_mod.get(), int(item_id), action, reviewer="gui")
        act_cn = {"approve": "通过", "reject": "拒绝", "reset": "回到待审核"}.get(action, action)
        if not res.get("ok"):
            msg = str(res.get("error") or "未知错误")
            self.lbl_corpus_status.setText(f"审核未生效（{act_cn}）：{msg}")
            self.lbl_corpus_status.setVisible(True)
            logger.warning("[GUI] 审核未生效（{}）id={}: {}", act_cn, item_id, msg)
            self._refresh_corpus()
            return res
        warnings = [str(w) for w in (res.get("warnings") or [])]
        text = f"语料 #{item_id} 已{act_cn}"
        if warnings:
            text += "；提示：" + "；".join(warnings)
        self.lbl_corpus_status.setText(text + "。审核通过后才会被检索/注入。")
        self.lbl_corpus_status.setVisible(True)
        logger.info("[GUI] 语料审核 id={} action={} ok", item_id, action)
        self._refresh_corpus()
        return res

    def on_edit_corpus(self) -> None:
        row = self._selected_corpus()
        if not row:
            self.lbl_corpus_status.setText("先选中一行语料条目，再点「编辑」。")
            self.lbl_corpus_status.setVisible(True)
            return
        dlg = CorpusEditDialog(self, entry=row)
        if dlg.exec() == QDialog.Accepted:
            self.lbl_corpus_status.setText("已保存语料条目（编辑后回到待审核，需重新审核通过才生效）。")
            self.lbl_corpus_status.setVisible(True)
            self._refresh_corpus()

    # ---------- 语料包导入导出 ----------
    def import_corpus_path(self, path: str | Path, *, conflict_policy: str = "skip") -> dict[str, Any] | None:
        try:
            res = ks.import_corpus_pack(
                store_mod.get(), path=path, conflict_policy=conflict_policy, imported_by="gui"
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"导入语料包失败：{type(exc).__name__}: {exc}"
            self.lbl_corpus_status.setText(msg)
            self.lbl_corpus_status.setVisible(True)
            logger.warning("[GUI] 语料包导入失败: {}", exc)
            return None
        c = res.get("counts") or {}
        parts = []
        for key, name in (("category", "类别"), ("product", "商品"), ("intent", "意图"), ("entry", "语料")):
            cc = c.get(key) or {}
            parts.append(
                f"{name} 新增 {cc.get('created', 0)} / 更新 {cc.get('updated', 0)} / 重复 {cc.get('duplicates', 0)}"
            )
        tail = f" · 无效 {res.get('invalid', 0)} · 降级 {res.get('downgraded', 0)}"
        text = "语料包导入完成：" + "；".join(parts) + tail + "（声明 approved 但含隐私/命中阻断规则的条目会降级为待审核）"
        errors = res.get("errors") or []
        if errors:
            text += "；部分条目错误：" + "；".join(str(x) for x in errors[:3])
        self.lbl_corpus_status.setText(text)
        self.lbl_corpus_status.setVisible(True)
        self._refresh_corpus()
        if res.get("ok") is False:
            logger.warning("[GUI] 语料包部分条目无效: {}", errors[:5])
        return res

    def on_import_corpus(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入语料包（JSON / JSONL / CSV；嵌套或扁平格式）", "",
            "语料包 (*.json *.jsonl *.csv);;所有文件 (*)",
        )
        if path:
            self.import_corpus_path(path)

    def export_corpus_path(self, path: str | Path, *, fmt: str = "json", status: str | None = None) -> str | None:
        try:
            out = ks.export_corpus_pack_to_file(
                path, store_mod.get(), fmt=fmt, pack_name="店铺语料包", pack_version="1.0", status=status
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"导出语料包失败：{type(exc).__name__}: {exc}"
            self.lbl_corpus_status.setText(msg)
            self.lbl_corpus_status.setVisible(True)
            logger.warning("[GUI] 导出语料包失败: {}", exc)
            return None
        self.lbl_corpus_status.setText(f"已导出语料包（{fmt}，含类别/商品/意图/语料）：{out}")
        self.lbl_corpus_status.setVisible(True)
        return out

    def on_export_corpus(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出语料包（全部已加载条目，按状态字段区分）", "corpus_pack.json",
            "JSON (*.json);;JSONL (*.jsonl);;CSV (*.csv)",
        )
        if not path:
            return
        fmt = Path(path).suffix.lstrip(".").lower() or "json"
        if fmt == "ndjson":
            fmt = "jsonl"
        self.export_corpus_path(path, fmt=fmt)

    # ---------- 检索测试 ----------
    def _format_retrieval(self, res: dict[str, Any], policy: dict[str, Any] | None) -> str:
        det = res.get("detection") or {}
        intent = res.get("intent") or {}
        items = res.get("items") or []
        trace = res.get("trace") or []
        lines: list[str] = []

        ident = bool(det.get("identified"))
        lines.append("【识别】" + (
            f"类别={det.get('category_key') or '全店'} · 商品={det.get('product_key') or '（未细分）'} · "
            f"置信度={det.get('confidence', 0)} · 来源={det.get('source') or 'none'}"
            if ident
            else ("歧义：多个候选" if det.get("ambiguous") else "未识别到具体商品/类别")
        ))
        lines.append(
            f"      状态 identified={ident} · ambiguous={bool(det.get('ambiguous'))} · unknown={bool(det.get('unknown'))}"
        )
        lines.append(f"      原因：{det.get('reason') or '—'}")
        cands = det.get("candidates") or []
        if cands:
            lines.append("      候选：" + "；".join(
                f"{c.get('product_key') or c.get('category_key')}（score={c.get('score')}，{c.get('category_key')}，"
                f"依据={'/'.join(str(b) for b in (c.get('basis') or []))}）"
                for c in cands[:5]
            ))
        lines.append(
            f"【意图】{intent.get('intent_key') or '未命中'}"
            + (f"（{intent.get('name')}）" if intent.get("name") else "")
            + f" · 置信度={intent.get('confidence', 0)} · 歧义={bool(intent.get('ambiguous'))}"
        )
        lines.append(
            f"      命中关键词={', '.join(str(k) for k in (intent.get('matched_keywords') or [])) or '—'}；"
            f"原因={intent.get('reason') or '—'}"
        )
        lines.append(
            f"【召回】共 {len(items)} 条（product {res.get('product_count', 0)} · category {res.get('category_count', 0)} · "
            f"global {res.get('storewide_count', 0)}；trace 候选 {len(trace)} 条；truncated={bool(res.get('truncated'))}）"
        )
        if not items:
            lines.append("      （无已审核语料被召回：请确认条目已审核通过，或类别/意图/关键词命中）")
        for it in items:
            pb = it.get("answer_playbook") if isinstance(it.get("answer_playbook"), dict) else {}
            lines.append(
                f"  • [{scope_cn(it.get('scope'))}] 类别={it.get('category_key') or '全店'} · 商品={it.get('product_key') or '不限'} · "
                f"意图={it.get('intent_key') or '-'} · score={it.get('score')} · 命中理由={it.get('match_reason') or '—'}"
            )
            variants = it.get("question_variants") or []
            if variants:
                lines.append("      问法：" + " ｜ ".join(str(v) for v in variants[:4]))
            if pb.get("answer"):
                lines.append("      答复：" + str(pb.get("answer"))[:160])
        lines.append("【Trace（全部候选，按 scope 层级+得分）】")
        if not trace:
            lines.append("  （空）")
        for t in trace[:20]:
            lines.append(
                f"  - #{t.get('entry_id')} [{t.get('scope')}] 类别={t.get('category_key') or '全店'} "
                f"商品={t.get('product_key') or '-'} 意图={t.get('intent_key') or '-'} score={t.get('score')} "
                f"理由={t.get('match_reason') or '—'}"
            )
        if len(trace) > 20:
            lines.append(f"  … 其余 {len(trace) - 20} 条略")

        # 不串类检查
        det_cat = str(det.get("category_key") or "") if ident else ""
        allowed = {"global"} | ({"category", "product"} if det_cat else set())
        item_cats = {str(it.get("category_key") or "") for it in items if it.get("scope") != "global"}
        bad_cats = sorted(c for c in item_cats if c and c != det_cat)
        lines.append("【不串类检查】" + (
            f"识别类别={det_cat or '（无/歧义 → 仅全店通用）'}；仅允许 product/category(={det_cat or '无'})+global 条目；"
            f"实际专属条目类别={sorted(item_cats) or '无'}；其它类别误召回 {len(bad_cats)} 条"
            + (" ✓ 通过" if not bad_cats else f" ✗ {bad_cats}")
        ))
        if res.get("missing_slots"):
            lines.append(f"     缺失槽位：{', '.join(str(s) for s in res.get('missing_slots') or [])}")
        if res.get("fulfillment") is not None:
            lines.append(f"     履约模式（resolve_fulfillment）：{res.get('fulfillment') or '未识别'}")
        ctx = str(res.get("context") or "")
        lines.append(f"【注入上下文】{len(ctx)} 字符" + ("（含已审核商品知识块）" if res.get("product_knowledge") else ""))
        if ctx:
            preview = " ".join(ctx.split())
            lines.append("      " + (preview[:260] + ("…" if len(preview) > 260 else "")))

        if policy:
            lines.append(
                f"【边界判定 decide_policy】动作={policy.get('category')} · 需转人工={bool(policy.get('requires_handoff'))} · "
                f"命中规则={', '.join(str(x) for x in (policy.get('matched_rules') or [])) or '—'} · "
                f"履约={policy.get('fulfillment') or '—'}"
            )
            if policy.get("reasons"):
                lines.append("      理由：" + "；".join(str(x) for x in (policy.get("reasons") or [])[:4]))
        return "\n".join(lines)

    def run_retrieval(self, text: str | None = None, goods_id: str | None = None) -> dict[str, Any] | None:
        """执行检索测试（调用 knowledge.service.build_corpus_context + decide_policy）并展示。"""
        q = (self.ed_query.text() if text is None else str(text)).strip()
        gid = (self.ed_goods.text() if goods_id is None else str(goods_id)).strip()
        if text is not None:
            self.ed_query.setText(str(text))
        if goods_id is not None:
            self.ed_goods.setText(str(goods_id))
        if not q:
            self.te_retrieve.setPlainText("请输入客户问题后再做检索测试。")
            return None
        st = store_mod.get()
        try:
            res = ks.build_corpus_context(q, goods_id=gid, store=st)
        except Exception as exc:  # noqa: BLE001
            self.te_retrieve.setPlainText(f"[检索失败] {type(exc).__name__}: {exc}\n请检查知识库表是否已完成迁移。")
            logger.warning("[GUI] 检索测试失败: {}", exc)
            return None
        policy = None
        try:
            ctx = {"goods_id": gid} if gid else {}
            policy = ks.decide_policy(q, ctx, store=st)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 判定边界失败: {}", exc)
        self.te_retrieve.setPlainText(self._format_retrieval(res, policy))
        self.ttl_last_retrieval = res  # 供测试/脚本读取（不参与展示）
        try:
            self.corpus_scroll.ensureWidgetVisible(self.te_retrieve, 0, 24)
        except Exception:
            pass
        return res

    def on_retrieve(self) -> None:
        self.run_retrieval()

    # ---------- 标准问答（旧 qa_item） ----------
    def _rebuild_legacy_filter(self, keep_data: object | str = "__all__") -> None:
        self.legacy_cb_filter.blockSignals(True)
        self.legacy_cb_filter.clear()
        self.legacy_cb_filter.addItem("全部", "__all__")
        self.legacy_cb_filter.addItem("仅全店", "__shop__")
        for cid, label in _catalog_choices():
            self.legacy_cb_filter.addItem(label, cid)
        idx = self.legacy_cb_filter.findData(keep_data)
        self.legacy_cb_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.legacy_cb_filter.blockSignals(False)

    def _refresh_legacy(self) -> None:
        if not hasattr(self, "legacy_table"):
            return
        keep = self.legacy_cb_filter.currentData() if hasattr(self, "legacy_cb_filter") else "__all__"
        try:
            rows = store_mod.get().list_qa_items()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 读取标准问答失败: {}", exc)
            return
        self._legacy_all_rows = [{k: r[k] for k in r.keys()} for r in rows]
        self._rebuild_legacy_filter(keep if keep is not None else "__all__")
        self._apply_legacy_filter()

    def _apply_legacy_filter(self) -> None:
        if not hasattr(self, "legacy_table"):
            return
        filt = self.legacy_cb_filter.currentData()
        shown: list[dict[str, Any]] = []
        for rd in self._legacy_all_rows:
            cid = rd.get("catalog_id")
            if filt == "__all__":
                shown.append(rd)
            elif filt == "__shop__":
                if cid in (None, 0, "", "0"):
                    shown.append(rd)
            elif cid is not None and int(cid) == int(filt):
                shown.append(rd)
        self.legacy_table.setRowCount(0)
        for rd in shown:
            en = "✓" if rd.get("enabled") else "—"
            scope = _scope_label(rd)
            if len(scope) > 36:
                scope = scope[:36] + "…"
            qq = clip(rd.get("question") or "", 60)
            aa = clip(rd.get("answer") or "", 60) or "（待填写）"
            put_row(
                self.legacy_table,
                [en, scope, qq, aa, _fmt_ts(rd.get("updated_at"))],
                rd,
                tooltips=[None, _scope_label(rd), rd.get("question"), rd.get("answer"), None],
            )
        self.lbl_legacy_count.setText(f"共 {len(shown)} 条")

    def _selected_legacy(self) -> dict[str, Any] | None:
        return selected_data(self.legacy_table)

    def on_add(self) -> None:
        preset = self.legacy_cb_filter.currentData() if hasattr(self, "legacy_cb_filter") else None
        cid = preset if isinstance(preset, int) else None
        dlg = QaEditDialog(self, catalog_id=cid)
        if dlg.exec() == QDialog.Accepted:
            self._refresh_legacy()

    def on_edit(self) -> None:
        row = self._selected_legacy()
        if not row:
            QMessageBox.information(self, "提示", "先选中一行")
            return
        dlg = QaEditDialog(self, row_data=row)
        if dlg.exec() == QDialog.Accepted:
            self._refresh_legacy()

    def on_delete(self) -> None:
        row = self._selected_legacy()
        if not row:
            QMessageBox.information(self, "提示", "先选中一行")
            return
        ok = QMessageBox.question(self, "确认删除", f"删除标准问答 #{row['id']}？")
        if ok != QMessageBox.Yes:
            return
        store_mod.get().delete_qa_item(int(row["id"]))
        logger.info("[GUI] 删除标准问答 id={}", row["id"])
        self._refresh_legacy()
