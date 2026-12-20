"""商品知识工作台（通用电商 · 多品类）+ 旧「发货 / 履约绑定」兼容页。

两个标签页：
1. 商品知识：管理 knowledge 后端的 product_category / product_profile —— 类别、别名/关键词、
   结构化属性（值/状态/证据/来源/置信度）、摘要、卖点、约束、版本、来源、审核状态；
   支持按 类别 / 状态 / 关键词 筛选，详情面板，新增/编辑/通过/拒绝/回到待审核，
   导入/导出语料包（含商品/类别），并可把旧 catalog_item 发货绑定显式关联到商品档案。
2. 发货 / 履约绑定（旧兼容）：保留 pddbot 原有 catalog_item 增删改查 + 命中测试 + 商品问答，
   字段语义不变（仅把可见文案改成通用的「交付/履约文本」，不把网盘/课程当默认）。

所有业务写入都调用 knowledge.service（审核/编辑）或 Store 的公开插入方法；本文件不改后端逻辑。
"""
from __future__ import annotations

import json
import re
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import store as store_mod
from gui.pages.knowledge import (
    attr_status_cn,
    clip,
    esc,
    html_table,
    make_card,
    make_table,
    make_text_browser,
    put_row,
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
from knowledge.category_packs import attr_label
from tools import catalog as catalog_mod


MATCH_TYPE_LABELS: dict[str, str] = {
    "goods_id": "商品 ID",
    "sku_id": "SKU ID",
    "keyword": "关键字",
}

_SPLIT_RE = re.compile(r"[,，、;；\n]+")


def _split_terms(text: str) -> list[str]:
    out: list[str] = []
    for part in _SPLIT_RE.split(str(text or "")):
        s = part.strip()
        if s and s not in out:
            out.append(s)
    return out


def _split_lines(text: str) -> list[str]:
    out: list[str] = []
    for line in str(text or "").splitlines():
        s = line.strip()
        if s and s not in out:
            out.append(s)
    return out


def _normalize_attributes(obj: Any) -> dict[str, dict[str, Any]]:
    """把属性编辑框里的 JSON 规范化为后端属性结构（保留/补齐证据字段）。"""
    if not isinstance(obj, dict):
        raise ValueError("属性必须是 JSON 对象（键=属性名，值=属性详情）")
    out: dict[str, dict[str, Any]] = {}
    for key, val in obj.items():
        k = str(key).strip()
        if not k:
            continue
        if isinstance(val, dict):
            value = val.get("value", "")
            value = "" if value is None else str(value)
            status = str(val.get("status") or "").strip().lower()
            if not status:
                status = "inferred" if value.strip() else "unknown"
            refs = val.get("source_refs") or []
            if not isinstance(refs, list):
                refs = [str(refs)]
            try:
                conf = float(val.get("confidence", 0.0) or 0.0)
            except (TypeError, ValueError):
                conf = 0.0
            out[k] = {
                "value": value,
                "status": status,
                "evidence": str(val.get("evidence") or ""),
                "source_refs": [str(x) for x in refs if str(x).strip()],
                "confidence": max(0.0, min(1.0, conf)),
            }
        elif val is None:
            out[k] = {
                "value": "",
                "status": "unknown",
                "evidence": "",
                "source_refs": [],
                "confidence": 0.0,
            }
        else:
            s = str(val)
            out[k] = {
                "value": s,
                "status": "inferred" if s.strip() else "unknown",
                "evidence": "",
                "source_refs": [],
                "confidence": 0.6 if s.strip() else 0.0,
            }
    return out


# ---------------------------------------------------------------------------
# 旧 catalog_item 编辑弹窗（保留类名/按钮契约；文案通用化）
# ---------------------------------------------------------------------------
class CatalogEditDialog(QDialog):
    """新增 / 编辑 一条 catalog_item（发货 / 履约绑定）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        row_data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑发货 / 履约绑定" if row_data else "新增发货 / 履约绑定")
        self.resize(580, 540)
        self._row_id: int | None = int(row_data["id"]) if row_data and row_data.get("id") else None

        form = QFormLayout()

        self.cb_type = QComboBox()
        for k, v in MATCH_TYPE_LABELS.items():
            self.cb_type.addItem(v, k)
        if row_data:
            idx = self.cb_type.findData(row_data.get("match_type"))
            if idx >= 0:
                self.cb_type.setCurrentIndex(idx)

        self.le_value = QLineEdit()
        self.le_value.setPlaceholderText(
            "goods_id / sku_id 直接填数字或商品键；关键字用逗号分隔，例如：花椒,红花椒"
        )
        if row_data:
            self.le_value.setText(row_data.get("match_value") or "")

        self.te_share = QTextEdit()
        self.te_share.setPlaceholderText(
            "发给客户的整段交付 / 履约说明。\n"
            "例如实物商品的发货说明、虚拟商品的领取方式与注意事项；请勿填写未核实或敏感信息。"
        )
        self.te_share.setFixedHeight(210)
        if row_data:
            self.te_share.setPlainText(row_data.get("share_body") or "")

        self.le_product_url = QLineEdit()
        self.le_product_url.setPlaceholderText("可选。关联商品链接（http/https）")
        self.le_description = QLineEdit()
        self.le_description.setPlaceholderText(
            "可选。简要说明（咨询时可能与「商品链接」一起提供给客服参考；整段交付文本仅按履约规则使用）"
        )
        if row_data:
            self.le_product_url.setText(row_data.get("product_url") or "")
            self.le_description.setText(row_data.get("description") or "")

        form.addRow("匹配类型", self.cb_type)
        form.addRow("匹配值", self.le_value)
        form.addRow("商品链接", self.le_product_url)
        form.addRow("说明", self.le_description)
        form.addRow("交付 / 履约文本", self.te_share)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        ok_btn = btns.button(QDialogButtonBox.Ok)
        if ok_btn is not None:
            set_variant(ok_btn, "primary")

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(btns)
        enforce_button_heights(self)

    def _on_ok(self) -> None:
        match_type = self.cb_type.currentData()
        match_value = self.le_value.text().strip()
        share_body = self.te_share.toPlainText().strip()
        product_url = self.le_product_url.text().strip()
        description = self.le_description.text().strip()

        if not match_value:
            QMessageBox.warning(self, "校验", "匹配值不能为空")
            return
        if not share_body:
            QMessageBox.warning(self, "校验", "交付 / 履约文本不能为空")
            return

        try:
            store_mod.get().upsert_catalog_item(
                match_type=match_type,
                match_value=match_value,
                share_body=share_body,
                item_id=self._row_id,
                product_url=product_url,
                description=description,
            )
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(e))
            return

        logger.info("[GUI] 保存发货/履约绑定 type={} value={}", match_type, match_value)
        self.accept()


# ---------------------------------------------------------------------------
# 商品知识编辑弹窗
# ---------------------------------------------------------------------------
class ProductKnowledgeDialog(QDialog):
    """新增 / 编辑 product_profile 商品知识（保存后回到待审核）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        product: dict[str, Any] | None = None,
        *,
        categories: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._product = dict(product or {})
        self._id: int | None = int(self._product["id"]) if self._product.get("id") else None
        self.setWindowTitle("编辑商品知识（保存后回到待审核）" if self._id else "新增商品知识")
        self.resize(700, 760)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.le_pk = QLineEdit(str(self._product.get("product_key") or ""))
        self.le_pk.setPlaceholderText("商品唯一键 product_key，例如：花椒 / 面包 / 电器 / 具体商品名")

        self.cb_cat = QComboBox()
        self.cb_cat.setEditable(True)
        self.cb_cat.addItem("")
        for c in categories or []:
            self.cb_cat.addItem(str(c))
        cur_cat = str(self._product.get("category_key") or "")
        if cur_cat:
            idx = self.cb_cat.findText(cur_cat)
            if idx >= 0:
                self.cb_cat.setCurrentIndex(idx)
            else:
                self.cb_cat.setEditText(cur_cat)
        self.cb_cat.setToolTip("类别 key；新类别在保存时会先写入一条待审核类别记录（不直接生效）")

        self.le_title = QLineEdit(str(self._product.get("title") or ""))
        self.le_title.setPlaceholderText("商品标题（可见名称）")

        self.le_aliases = QLineEdit("、".join(str(x) for x in (self._product.get("aliases") or [])))
        self.le_aliases.setPlaceholderText("别名，用逗号/顿号分隔，例如：红花椒、藤椒")
        self.le_keywords = QLineEdit("、".join(str(x) for x in (self._product.get("keywords") or [])))
        self.le_keywords.setPlaceholderText("检索关键词，用逗号/顿号分隔，例如：花椒、香辛料")

        self.le_source = QLineEdit(str(self._product.get("source") or "manual:gui"))
        self.le_source.setPlaceholderText("来源标记，例如 manual:gui / chat / import")

        self.sp_confidence = QDoubleSpinBox()
        self.sp_confidence.setRange(0.0, 1.0)
        self.sp_confidence.setSingleStep(0.05)
        self.sp_confidence.setDecimals(2)
        self.sp_confidence.setMinimumHeight(36)
        try:
            self.sp_confidence.setValue(float(self._product.get("confidence") or 0.8))
        except (TypeError, ValueError):
            self.sp_confidence.setValue(0.8)

        self.te_summary = QTextEdit()
        self.te_summary.setPlaceholderText("商品摘要（只写有依据的事实；没有依据留空）")
        self.te_summary.setFixedHeight(64)
        self.te_summary.setPlainText(str(self._product.get("summary") or ""))

        self.te_points = QTextEdit()
        self.te_points.setPlaceholderText("卖点 / 要点，每行一条（无依据就不写，不得编造价格/库存/功效承诺）")
        self.te_points.setFixedHeight(64)
        self.te_points.setPlainText("\n".join(str(x) for x in (self._product.get("selling_points") or [])))

        self.te_constraints = QTextEdit()
        self.te_constraints.setPlaceholderText("约束 / 注意事项，每行一条，例如：不承诺当天发货；以页面标价为准")
        self.te_constraints.setFixedHeight(56)
        self.te_constraints.setPlainText("\n".join(str(x) for x in (self._product.get("constraints") or [])))

        attrs = self._product.get("attributes")
        attrs_txt = json.dumps(attrs if isinstance(attrs, dict) else {}, ensure_ascii=False, indent=2)
        self.te_attrs = QTextEdit()
        self.te_attrs.setObjectName("attrsEditor")
        self.te_attrs.setProperty("mono", "true")
        self.te_attrs.setPlaceholderText(
            '属性 JSON 对象（键=属性名）。完整写法：\n'
            '{\n  "origin": {"value": "四川汉源", "status": "verified",\n'
            '             "evidence": "商品页/聊天记录", "confidence": 0.9}\n}\n'
            '也可简写：{"origin": "四川汉源"}（自动记为 inferred）'
        )
        self.te_attrs.setPlainText(attrs_txt)
        self.te_attrs.setFixedHeight(150)

        form.addRow("商品键 product_key", self.le_pk)
        form.addRow("类别 category_key", self.cb_cat)
        form.addRow("标题", self.le_title)
        form.addRow("别名", self.le_aliases)
        form.addRow("关键词", self.le_keywords)
        form.addRow("来源", self.le_source)
        form.addRow("置信度", self.sp_confidence)
        form.addRow("摘要", self.te_summary)
        form.addRow("卖点（每行一条）", self.te_points)
        form.addRow("约束（每行一条）", self.te_constraints)
        form.addRow("结构化属性（JSON）", self.te_attrs)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_ok)
        btns.rejected.connect(self.reject)
        ok_btn = btns.button(QDialogButtonBox.Ok)
        if ok_btn is not None:
            set_variant(ok_btn, "primary")
            ok_btn.setText("保存（回到待审核）" if self._id else "创建（待审核）")
        cancel_btn = btns.button(QDialogButtonBox.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(btns)
        enforce_button_heights(self)

    def _on_ok(self) -> None:
        st = store_mod.get()
        pk = self.le_pk.text().strip()
        title = self.le_title.text().strip()
        if not pk:
            QMessageBox.warning(self, "校验", "商品键 product_key 不能为空")
            return
        if not title:
            QMessageBox.warning(self, "校验", "商品标题不能为空")
            return
        attrs_txt = self.te_attrs.toPlainText().strip()
        if attrs_txt:
            try:
                attrs_obj = json.loads(attrs_txt)
            except json.JSONDecodeError as e:
                QMessageBox.warning(
                    self, "校验", f"属性 JSON 解析失败（第 {e.lineno} 行）：{e.msg}"
                )
                return
            try:
                attrs = _normalize_attributes(attrs_obj)
            except ValueError as e:
                QMessageBox.warning(self, "校验", str(e))
                return
        else:
            attrs = {}

        category_key = self.cb_cat.currentText().strip()
        fields = {
            "product_key": pk,
            "category_key": category_key,
            "title": title,
            "aliases": _split_terms(self.le_aliases.text()),
            "keywords": _split_terms(self.le_keywords.text()),
            "summary": self.te_summary.toPlainText().strip(),
            "selling_points": _split_lines(self.te_points.toPlainText()),
            "constraints": _split_lines(self.te_constraints.toPlainText()),
            "attributes": attrs,
            "confidence": round(float(self.sp_confidence.value()), 2),
            "source": self.le_source.text().strip() or "manual:gui",
        }

        if self._id is not None:
            res = ks.edit_product(st, int(self._id), fields)
            if not res.get("ok"):
                QMessageBox.warning(self, "保存失败", str(res.get("error") or "未知错误"))
                return
            logger.info("[GUI] 编辑商品知识 id={} → pending", self._id)
            self.accept()
            return

        # 新类别先落一条待审核类别记录（不直接生效；已存在则忽略）
        if category_key:
            try:
                exists = any(
                    str(c.get("category_key") or "") == category_key
                    for c in st.list_product_categories()
                )
                if not exists:
                    st.insert_product_category({
                        "category_key": category_key,
                        "name": category_key,
                        "aliases": [category_key],
                        "keywords": [category_key],
                        "status": "pending",
                        "source": fields["source"],
                        "confidence": 0.5,
                    })
            except Exception as e:  # noqa: BLE001
                logger.warning("[GUI] 创建待审核类别失败: {}", e)
        try:
            new_id, created = st.insert_product_profile({
                **fields,
                "related_resources": [],
                "source_refs": [],
                "risk_flags": [],
                "status": "pending",
                "version": 1,
            })
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(e))
            return
        if not created:
            QMessageBox.warning(
                self, "未新建",
                f"已存在相同商品知识档案（id={new_id}）：请直接编辑已有档案，或修改 product_key / 标题。",
            )
            return
        logger.info("[GUI] 新增商品知识 id={} product_key={} → pending", new_id, pk)
        self.accept()


class _CatalogLinkDialog(QDialog):
    """选择一条旧 catalog_item 发货/履约绑定关联到商品知识。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        items: list[dict[str, Any]],
        linked_id: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("关联发货 / 履约绑定")
        self.resize(600, 240)
        lay = QVBoxLayout(self)
        info = hint_label(
            "选择一条旧 catalog_item 绑定：会把绑定信息写入商品知识的「关联资料」，"
            "并把商品档案的 catalog_item_id 指向它（商品档案回到待审核）。不会修改旧字段语义。"
        )
        lay.addWidget(info)
        self.cb = QComboBox()
        self._items = list(items)
        for it in self._items:
            label = (
                f"#{it.get('id')} {MATCH_TYPE_LABELS.get(it.get('match_type'), it.get('match_type'))}"
                f" = {it.get('match_value')} · {clip(it.get('description') or it.get('share_body') or '', 32)}"
            )
            self.cb.addItem(label, int(it["id"]))
        if linked_id is not None:
            idx = self.cb.findData(int(linked_id))
            if idx >= 0:
                self.cb.setCurrentIndex(idx)
        lay.addWidget(self.cb)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        ok_btn = btns.button(QDialogButtonBox.Ok)
        if ok_btn is not None:
            set_variant(ok_btn, "primary")
            ok_btn.setText("关联")
        cancel_btn = btns.button(QDialogButtonBox.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        lay.addWidget(btns)
        enforce_button_heights(self)

    def chosen_id(self) -> int | None:
        data = self.cb.currentData()
        return int(data) if data is not None else None


# ---------------------------------------------------------------------------
# 类别管理弹窗（类别审核 / 属性模板查看）
# ---------------------------------------------------------------------------
class CategoryManageDialog(QDialog):
    """类别列表 + 审核（通过/拒绝）。类别通过后才参与识别与类别级规则/语料。"""

    def __init__(self, parent: QWidget | None = None, *, on_changed=None) -> None:
        super().__init__(parent)
        self._on_changed = on_changed
        self.setWindowTitle("类别管理（类别审核 · 属性模板）")
        self.resize(760, 500)

        lay = QVBoxLayout(self)
        lay.addWidget(
            hint_label(
                "类别来源：示例品类包（花椒/面包/电器）/ 语料包导入 / 手工新增（均为待审核）。审核通过（approved）后"
                "类别关键词与属性模板才参与运行时识别；类别级边界规则仍需在「知识库 → 边界规则」单独审核。"
            )
        )
        self.table = make_table(["类别", "名称", "别名 / 关键词", "属性模板", "状态"], stretch_cols=(2,))
        lay.addWidget(self.table, 1)

        row = QHBoxLayout()
        self.btn_approve = QPushButton("通过")
        self.btn_reject = QPushButton("拒绝")
        self.btn_refresh = QPushButton("刷新")
        set_variant(self.btn_approve, "accent")
        self.btn_approve.clicked.connect(lambda: self._act("approve"))
        self.btn_reject.clicked.connect(lambda: self._act("reject"))
        self.btn_refresh.clicked.connect(self.refresh)
        for b in (self.btn_approve, self.btn_reject, self.btn_refresh):
            row.addWidget(b)
        row.addStretch(1)
        self.lbl_counts = hint_label("")
        row.addWidget(self.lbl_counts)
        lay.addLayout(row)

        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btns.rejected.connect(self.reject)
        close_btn = btns.button(QDialogButtonBox.Close)
        if close_btn is not None:
            close_btn.setText("关闭")
        lay.addWidget(btns)
        enforce_button_heights(self)
        self.refresh()

    def refresh(self) -> None:
        try:
            res = ks.list_categories(store_mod.get())
        except Exception as exc:  # noqa: BLE001
            self.lbl_counts.setText(f"读取失败：{type(exc).__name__}: {exc}")
            return
        items = res.get("items") or []
        items.sort(key=lambda c: (str(c.get("status")) != "pending", str(c.get("category_key") or "")))
        self.table.setRowCount(0)
        for c in items:
            schema = c.get("attribute_schema")
            n_schema = len(schema) if isinstance(schema, list) else 0
            put_row(
                self.table,
                [
                    c.get("category_key") or "—",
                    c.get("name") or "—",
                    clip(
                        "、".join(str(x) for x in (c.get("aliases") or []))
                        + " / "
                        + "、".join(str(x) for x in (c.get("keywords") or [])),
                        46,
                    ),
                    f"{n_schema} 个属性",
                    status_cn(c.get("status")),
                ],
                c,
                tooltips=[
                    None,
                    c.get("name"),
                    "别名：" + "、".join(str(x) for x in (c.get("aliases") or []))
                    + "\n关键词：" + "、".join(str(x) for x in (c.get("keywords") or [])),
                    "、".join(
                        str(x.get("label") or x.get("key")) for x in (schema or []) if isinstance(x, dict)
                    ),
                    None,
                ],
            )
        counts = res.get("counts") or {}
        self.lbl_counts.setText(
            f"待审核 {counts.get('pending', 0)} · 已通过 {counts.get('approved', 0)} · "
            f"已拒绝 {counts.get('rejected', 0)} · 共 {counts.get('total', 0)}"
        )

    def _act(self, action: str) -> None:
        row = selected_data(self.table)
        if not row:
            QMessageBox.information(self, "提示", "先选中一个类别")
            return
        res = ks.review_category(store_mod.get(), int(row["id"]), action, reviewer="gui")
        if not res.get("ok"):
            QMessageBox.warning(self, "审核未生效", str(res.get("error") or "未知错误"))
            return
        self.refresh()
        if self._on_changed is not None:
            try:
                self._on_changed()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 商品知识工作台页面
# ---------------------------------------------------------------------------
class CatalogPage(QWidget):
    def __init__(self, main_window) -> None:
        super().__init__()
        self.main_window = main_window
        self._products: list[dict[str, Any]] = []
        self._catalog_items: list[dict[str, Any]] = []
        self._catalog_by_id: dict[int, dict[str, Any]] = {}
        self._category_keys: list[str] = []
        self._cat_schema: dict[str, list[str]] = {}
        self._legacy_all_rows: list[dict[str, Any]] = []
        self._build_ui()
        self.refresh()

    # ---------- UI ----------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        layout.addWidget(page_title("商品知识工作台"))
        layout.addWidget(
            subtitle_label(
                "按类别 / 别名 / 属性 / 证据 / 置信度 / 版本管理商品知识（示例品类：花椒 · 面包 · 电器）。"
                "商品档案审核通过后才注入客服；未知属性明确标为「待补全」，不编造价格、库存、时效或效果承诺。"
                "旧「发货 / 履约绑定（catalog_item）」在第二个标签页完整保留。"
            )
        )

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_knowledge_tab(), "商品知识")
        self.tabs.addTab(self._build_legacy_tab(), "发货 / 履约绑定（旧兼容）")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs, 1)

    def _build_knowledge_tab(self) -> QWidget:
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self.lbl_stats = subtitle_label("")
        root.addWidget(self.lbl_stats)

        # 筛选条
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("类别"))
        self.cb_cat = QComboBox()
        self.cb_cat.setMinimumWidth(120)
        self.cb_cat.currentIndexChanged.connect(self._apply_filter)
        row1.addWidget(self.cb_cat)
        row1.addWidget(QLabel("状态"))
        self.cb_status = QComboBox()
        self.cb_status.addItem("全部", "__all__")
        self.cb_status.addItem("待审核", "pending")
        self.cb_status.addItem("已通过", "approved")
        self.cb_status.addItem("已拒绝", "rejected")
        self.cb_status.currentIndexChanged.connect(self._apply_filter)
        row1.addWidget(self.cb_status)
        row1.addWidget(QLabel("搜索"))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("商品名 / 别名 / 关键词 / product_key")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(self._apply_filter)
        row1.addWidget(self.ed_search, 1)
        self.lbl_count = hint_label("共 0 条")
        row1.addWidget(self.lbl_count)
        root.addLayout(row1)

        # 操作条 1
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.btn_add = QPushButton("➕ 新增商品知识")
        self.btn_edit = QPushButton("✏️ 编辑")
        self.btn_approve = QPushButton("✓ 通过")
        self.btn_reject = QPushButton("✕ 拒绝")
        self.btn_reset = QPushButton("↺ 回到待审核")
        self.btn_refresh = QPushButton("🔄 刷新")
        set_variant(self.btn_add, "primary")
        set_variant(self.btn_edit, "accent")
        self.btn_add.clicked.connect(self.on_add)
        self.btn_edit.clicked.connect(self.on_edit)
        self.btn_approve.clicked.connect(lambda: self._review("approve"))
        self.btn_reject.clicked.connect(lambda: self._review("reject"))
        self.btn_reset.clicked.connect(lambda: self._review("reset"))
        self.btn_refresh.clicked.connect(self.refresh)
        for b in (self.btn_add, self.btn_edit, self.btn_approve, self.btn_reject, self.btn_reset, self.btn_refresh):
            row2.addWidget(b)
        row2.addStretch(1)
        root.addLayout(row2)

        # 操作条 2
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.btn_link = QPushButton("🔗 关联发货绑定")
        self.btn_categories = QPushButton("🏷 类别管理")
        self.btn_import = QPushButton("导入语料包")
        self.btn_export = QPushButton("导出语料包")
        self.btn_add_qa = QPushButton("📝 为该商品写标准问答")
        set_variant(self.btn_link, "accent")
        set_variant(self.btn_categories, "accent")
        set_variant(self.btn_import, "accent")
        set_variant(self.btn_export, "accent")
        self.btn_link.clicked.connect(self.on_link_catalog)
        self.btn_categories.clicked.connect(self.on_manage_categories)
        self.btn_import.clicked.connect(self.on_import_corpus)
        self.btn_export.clicked.connect(self.on_export_corpus)
        self.btn_add_qa.clicked.connect(self.on_add_product_qa)
        for b in (self.btn_link, self.btn_categories, self.btn_import, self.btn_export, self.btn_add_qa):
            row3.addWidget(b)
        row3.addStretch(1)
        self.lbl_status = hint_label("")
        row3.addWidget(self.lbl_status, 1)
        root.addLayout(row3)

        self.lbl_empty = hint_label("")
        root.addWidget(self.lbl_empty)

        splitter = QSplitter(Qt.Vertical)
        self.table = make_table(
            ["类别", "商品名", "别名 / 关键词", "审核状态", "置信度", "版本", "来源", "发货匹配值"],
            stretch_cols=(1, 2),
        )
        self.table.setMinimumHeight(170)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(self.on_edit)
        splitter.addWidget(self.table)

        card, card_lay = make_card("知识详情", object_name="statCard")
        self.detail = make_text_browser(min_height=170)
        card_lay.addWidget(self.detail)
        splitter.addWidget(card)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([240, 220])
        root.addWidget(splitter, 1)
        self.detail.setHtml("<p>选择左侧商品查看知识详情。</p>")
        return tab

    def _build_legacy_tab(self) -> QWidget:
        tab = QWidget()
        root = QVBoxLayout(tab)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        root.addWidget(
            hint_label(
                "旧 pddbot 发货 / 履约绑定（catalog_item）：匹配优先级 商品 ID → SKU ID → 关键字（最长命中）。"
                "「交付 / 履约文本」是发给客户的整段说明；如为虚拟商品，多为领取方式与使用说明。"
                "本页字段与行为保持兼容，默认按通用商品履约口径展示。"
            )
        )

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btn_add_legacy = QPushButton("➕ 新增绑定")
        self.btn_edit_legacy = QPushButton("✏️ 编辑")
        self.btn_del = QPushButton("🗑 删除")
        self.btn_refresh_legacy = QPushButton("🔄 刷新")
        self.btn_test = QPushButton("🔎 命中测试")
        self.btn_qa = QPushButton("📝 写标准问答")
        set_variant(self.btn_add_legacy, "primary")
        set_variant(self.btn_del, "dangerOutline")
        set_variant(self.btn_test, "accent")
        set_variant(self.btn_qa, "accent")
        self.btn_add_legacy.clicked.connect(self.on_add_legacy)
        self.btn_edit_legacy.clicked.connect(self.on_edit_legacy)
        self.btn_del.clicked.connect(self.on_delete_legacy)
        self.btn_refresh_legacy.clicked.connect(self._refresh_legacy)
        self.btn_test.clicked.connect(self.on_test_match)
        self.btn_qa.clicked.connect(self.on_add_product_qa)
        for b in (self.btn_add_legacy, self.btn_edit_legacy, self.btn_del, self.btn_refresh_legacy, self.btn_test, self.btn_qa):
            bar.addWidget(b)
        bar.addStretch(1)
        self.lbl_legacy_count = hint_label("共 0 条")
        bar.addWidget(self.lbl_legacy_count)
        root.addLayout(bar)

        self.legacy_table = make_table(
            ["类型", "匹配值", "说明", "商品链接", "交付 / 履约文本摘要"],
            stretch_cols=(2, 3, 4),
        )
        self.legacy_table.verticalHeader().setVisible(False)
        self.legacy_table.doubleClicked.connect(self.on_edit_legacy)
        root.addWidget(self.legacy_table, 1)
        return tab

    # ---------- 刷新 ----------
    def refresh(self) -> None:
        self._refresh_knowledge()
        self._refresh_legacy()

    def _on_tab_changed(self, index: int) -> None:
        if index == 1:
            self._refresh_legacy()

    def _refresh_knowledge(self) -> None:
        st = store_mod.get()
        try:
            res = ks.list_products(st)
            cats = ks.list_categories(st).get("items") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 读取商品知识失败: {}", exc)
            self.lbl_stats.setText(f"读取商品知识失败：{type(exc).__name__}: {exc}")
            return
        items = res.get("items") or []
        # 待审核优先、其余按更新倒序
        items.sort(key=lambda p: (str(p.get("status")) != "pending", -int(p.get("id") or 0)))
        self._products = items
        self._category_keys = sorted({str(c.get("category_key")) for c in cats if c.get("category_key")})
        self._cat_schema = {}
        for c in cats:
            schema = c.get("attribute_schema")
            if isinstance(schema, list):
                self._cat_schema[str(c.get("category_key") or "")] = [
                    str(x.get("key")) for x in schema if isinstance(x, dict) and x.get("key")
                ]
        try:
            self._catalog_items = [dict(r) for r in st.list_catalog_items()]
        except Exception:
            self._catalog_items = []
        self._catalog_by_id = {int(r["id"]): r for r in self._catalog_items}
        counts = res.get("counts") or {}
        self.lbl_stats.setText(
            f"商品知识档案 {counts.get('total', 0)}（待审核 {counts.get('pending', 0)} · "
            f"已通过 {counts.get('approved', 0)} · 已拒绝 {counts.get('rejected', 0)}） · "
            f"已登记类别 {len(self._category_keys)} · 旧发货绑定 {len(self._catalog_items)}"
        )
        self._rebuild_category_filter()
        self._apply_filter()

    def _rebuild_category_filter(self) -> None:
        keep = self.cb_cat.currentData() if hasattr(self, "cb_cat") else "__all__"
        keys = list(self._category_keys)
        for p in self._products:
            ck = str(p.get("category_key") or "")
            if ck and ck not in keys:
                keys.append(ck)
        self.cb_cat.blockSignals(True)
        self.cb_cat.clear()
        self.cb_cat.addItem("全部类别", "__all__")
        for ck in keys:
            self.cb_cat.addItem(ck, ck)
        idx = self.cb_cat.findData(keep)
        self.cb_cat.setCurrentIndex(idx if idx >= 0 else 0)
        self.cb_cat.blockSignals(False)

    def _filtered_products(self) -> list[dict[str, Any]]:
        cat = self.cb_cat.currentData() if hasattr(self, "cb_cat") else "__all__"
        status = self.cb_status.currentData() if hasattr(self, "cb_status") else "__all__"
        kw = self.ed_search.text().strip().lower() if hasattr(self, "ed_search") else ""
        out: list[dict[str, Any]] = []
        for p in self._products:
            if cat not in (None, "__all__") and str(p.get("category_key") or "") != str(cat):
                continue
            if status not in (None, "__all__") and str(p.get("status") or "pending") != str(status):
                continue
            if kw:
                hay = " ".join(
                    [
                        str(p.get("product_key") or ""),
                        str(p.get("category_key") or ""),
                        str(p.get("title") or ""),
                        " ".join(str(x) for x in (p.get("aliases") or [])),
                        " ".join(str(x) for x in (p.get("keywords") or [])),
                        str(p.get("summary") or ""),
                    ]
                ).lower()
                if kw not in hay:
                    continue
            out.append(p)
        return out

    def _apply_filter(self) -> None:
        if not hasattr(self, "table"):
            return
        keep = None
        sel = selected_data(self.table)
        if sel:
            keep = sel.get("id")
        shown = self._filtered_products()
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for p in shown:
            catalog_match = self._catalog_match_text(p)
            aliases = "、".join(str(x) for x in (p.get("aliases") or []))
            keywords = "、".join(str(x) for x in (p.get("keywords") or []))
            alias_kw = aliases or keywords or "—"
            put_row(
                self.table,
                [
                    p.get("category_key") or "—",
                    clip(p.get("title") or p.get("product_key") or "—", 34),
                    clip(alias_kw, 30),
                    status_cn(p.get("status")),
                    f"{float(p.get('confidence') or 0.0):.2f}",
                    f"v{p.get('version') or 1}",
                    clip(p.get("source") or "—", 20),
                    clip(catalog_match, 26),
                ],
                p,
                tooltips=[
                    None,
                    f"{p.get('title') or ''}（product_key={p.get('product_key')}）",
                    f"别名：{aliases or '—'}\n关键词：{keywords or '—'}",
                    None,
                    None,
                    None,
                    p.get("source"),
                    catalog_match,
                ],
            )
        self.table.blockSignals(False)
        if keep is not None:
            select_by_id(self.table, keep)
        if self.table.selectionModel().selectedRows():
            self._on_selection_changed()
        else:
            self._render_detail(None)
        self.lbl_count.setText(f"共 {len(shown)} 条 / 全部 {len(self._products)} 条")
        total = len(self._products)
        if total == 0:
            self.lbl_empty.setText(
                "暂无商品知识档案：点击「新增商品知识」手工创建，或到「问答 → 知识库」页导入聊天并生成草稿，"
                "也可用「导入语料包」载入含类别/商品的语料包（示例：花椒、面包、电器）。"
            )
            self.lbl_empty.setVisible(True)
        elif not shown:
            self.lbl_empty.setText(f"当前筛选没有匹配的商品知识（共 {total} 条）。可调整类别 / 状态 / 搜索关键词。")
            self.lbl_empty.setVisible(True)
        else:
            self.lbl_empty.setVisible(False)

    def _catalog_match_text(self, p: dict[str, Any]) -> str:
        cid = p.get("catalog_item_id")
        try:
            cid_int = int(cid) if cid not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            cid_int = None
        if cid_int is not None and cid_int in self._catalog_by_id:
            c = self._catalog_by_id[cid_int]
            return f"{MATCH_TYPE_LABELS.get(c.get('match_type'), c.get('match_type'))}={c.get('match_value')}"
        # 回退：related_resources 里的显式关联
        for rel in p.get("related_resources") or []:
            if isinstance(rel, dict) and rel.get("type") == "fulfillment_binding":
                return str(rel.get("match_value") or f"catalog#{rel.get('catalog_item_id')}")
        return "—"

    def _on_selection_changed(self) -> None:
        row = selected_data(self.table)
        self._render_detail(row)

    def _render_detail(self, p: dict[str, Any] | None) -> None:
        if not p:
            self.detail.setHtml(
                "<p>选择上方商品查看知识详情（摘要、卖点、结构化属性/证据/来源/置信度/状态、约束、关联资料）。</p>"
            )
            return
        attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
        schema = self._cat_schema.get(str(p.get("category_key") or ""), [])
        ordered = [k for k in schema if k in attrs] + [k for k in attrs if k not in schema]

        meta_rows = [
            ["类别", esc(p.get("category_key") or "—")],
            ["商品键 product_key", esc(p.get("product_key") or "—")],
            [
                "审核状态 / 版本",
                f"<b>{esc(status_cn(p.get('status')))}</b> · v{esc(p.get('version') or 1)} · "
                f"置信度 {float(p.get('confidence') or 0.0):.2f}",
            ],
            ["来源 / 审核信息", esc(p.get("source") or "—") + (
                f" · 审核人 {esc(p.get('reviewed_by'))} · {esc(fmt_ts_cn(p.get('reviewed_at')))}"
                if p.get("reviewed_by") or p.get("reviewed_at") else " · 尚未审核"
            ) + (f" · 备注：{esc(p.get('review_note'))}" if p.get("review_note") else "")],
            ["别名 / 关键词", esc("、".join(str(x) for x in (p.get("aliases") or [])) or "—") + " / "
             + esc("、".join(str(x) for x in (p.get("keywords") or [])) or "—")],
            ["发货 / 履约绑定", esc(self._catalog_match_text(p))],
        ]

        attr_rows: list[list[str]] = []
        for key in ordered:
            a = attrs.get(key)
            if not isinstance(a, dict):
                a = {"value": a}
            value = str(a.get("value") or "").strip()
            st = str(a.get("status") or ("unknown" if not value else "inferred"))
            ev = str(a.get("evidence") or "").strip()
            refs = [str(x) for x in (a.get("source_refs") or []) if str(x).strip()]
            try:
                conf = float(a.get("confidence") or 0.0)
            except (TypeError, ValueError):
                conf = 0.0
            val_html = esc(value) if value else "<i>待补全（未知）</i>"
            ev_html = esc(ev) if ev else "—"
            if refs:
                ev_html += "<br><small>来源：" + esc("、".join(refs)) + "</small>"
            attr_rows.append(
                [
                    f"<b>{esc(attr_label(key))}</b><br><small>{esc(key)}</small>",
                    val_html,
                    esc(attr_status_cn(st)),
                    ev_html,
                    f"{conf:.2f}" if (value or conf) else "—",
                ]
            )
        if not attr_rows:
            attr_html = "<p><i>尚无属性模板/属性条目：编辑商品时可添加（如 产地、保质期、功率、保修、配料等）。</i></p>"
        else:
            attr_html = html_table(attr_rows, header=["属性", "值", "状态", "证据 / 来源", "置信度"])

        parts: list[str] = [
            f"<h3>{esc(p.get('title') or p.get('product_key') or '（无标题）')}</h3>",
            html_table(meta_rows, header=["字段", "内容"]),
            "<p><b>摘要</b><br>" + (esc(p.get("summary")) if p.get("summary") else "<i>待补全</i>") + "</p>",
        ]
        points = p.get("selling_points") or []
        parts.append(
            "<p><b>卖点</b></p>"
            + ("<ul>" + "".join(f"<li>{esc(x)}</li>" for x in points) + "</ul>" if points else "<p><i>暂无（不得无依据编造）</i></p>")
        )
        parts.append("<p><b>结构化属性（值 / 状态 / 证据 / 来源 / 置信度）</b></p>" + attr_html)
        constraints = p.get("constraints") or []
        parts.append(
            "<p><b>约束 / 注意事项</b></p>"
            + ("<ul>" + "".join(f"<li>{esc(x)}</li>" for x in constraints) + "</ul>" if constraints else "<p><i>暂无</i></p>")
        )
        related = p.get("related_resources") or []
        if related:
            rel_lines = []
            for rel in related:
                if isinstance(rel, dict) and rel.get("type") == "fulfillment_binding":
                    rel_lines.append(
                        f"<li>发货 / 履约绑定：{esc(MATCH_TYPE_LABELS.get(rel.get('match_type'), rel.get('match_type')))}"
                        f" = {esc(rel.get('match_value'))}（catalog #{esc(rel.get('catalog_item_id'))}）</li>"
                    )
                else:
                    rel_lines.append(f"<li>{esc(json.dumps(rel, ensure_ascii=False) if not isinstance(rel, str) else rel)}</li>")
            parts.append("<p><b>关联资料</b></p><ul>" + "".join(rel_lines) + "</ul>")
        refs = [str(x) for x in (p.get("source_refs") or []) if str(x).strip()]
        risks = [str(x) for x in (p.get("risk_flags") or []) if str(x).strip()]
        if refs or risks:
            tail = []
            if refs:
                tail.append("来源引用：" + esc("、".join(refs)))
            if risks:
                tail.append("风险标记：" + esc("、".join(risks)))
            parts.append("<p><small>" + "<br>".join(tail) + "</small></p>")
        if p.get("catalog_item_id"):
            parts.append(
                f"<p><small>关联 catalog_item_id={esc(p.get('catalog_item_id'))}（旧发货绑定仅按履约规则使用，不作为默认客服口径）。</small></p>"
            )
        self.detail.setHtml("".join(parts))

    # ---------- 商品知识操作 ----------
    def _selected_product(self) -> dict[str, Any] | None:
        return selected_data(self.table)

    def _category_choices(self) -> list[str]:
        return list(self._category_keys)

    def on_add(self) -> None:
        dlg = ProductKnowledgeDialog(self, product=None, categories=self._category_choices())
        if dlg.exec() == QDialog.Accepted:
            self.lbl_status.setText("已创建商品知识（待审核）。通过后才会注入客服。")
            self.refresh()

    def on_edit(self) -> None:
        row = self._selected_product()
        if not row:
            self.lbl_status.setText("先选中一行商品知识，再点「编辑」。")
            return
        dlg = ProductKnowledgeDialog(self, product=row, categories=self._category_choices())
        if dlg.exec() == QDialog.Accepted:
            self.lbl_status.setText("已保存商品知识：编辑后回到待审核。")
            self.refresh()

    def _review(self, action: str) -> None:
        row = self._selected_product()
        if not row:
            self.lbl_status.setText("先选中一行商品知识，再点 通过 / 拒绝 / 回到待审核。")
            return
        res = ks.review_product(store_mod.get(), int(row["id"]), action, reviewer="gui")
        if not res.get("ok"):
            self.lbl_status.setText(f"审核未生效：{res.get('error') or '未知错误'}")
            logger.warning("[GUI] 商品知识审核未生效 id={} action={}: {}", row.get("id"), action, res.get("error"))
            return
        warnings = [str(w) for w in (res.get("warnings") or [])]
        self.lbl_status.setText(
            f"商品知识 #{row['id']} 已{ {'approve': '通过', 'reject': '拒绝', 'reset': '回到待审核'}.get(action, action) }"
            + ("；提示：" + "；".join(warnings) if warnings else "")
        )
        self.refresh()

    def on_link_catalog(self) -> None:
        row = self._selected_product()
        if not row:
            QMessageBox.information(self, "提示", "先选中一行商品知识，再关联旧发货 / 履约绑定")
            return
        if not self._catalog_items:
            QMessageBox.information(
                self, "提示", "还没有旧发货 / 履约绑定：请先到「发货 / 履约绑定（旧兼容）」标签页新增一条。"
            )
            return
        linked = row.get("catalog_item_id")
        try:
            linked_id = int(linked) if linked not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            linked_id = None
        dlg = _CatalogLinkDialog(self, items=self._catalog_items, linked_id=linked_id)
        if dlg.exec() != QDialog.Accepted:
            return
        cid = dlg.chosen_id()
        if cid is None:
            return
        cat = self._catalog_by_id.get(int(cid))
        if not cat:
            return
        st = store_mod.get()
        related = [dict(x) for x in (row.get("related_resources") or []) if isinstance(x, dict)]
        related = [
            x for x in related
            if not (x.get("type") == "fulfillment_binding" and str(x.get("catalog_item_id")) == str(cid))
        ]
        related.append({
            "type": "fulfillment_binding",
            "catalog_item_id": int(cid),
            "match_type": cat.get("match_type"),
            "match_value": cat.get("match_value"),
            "description": cat.get("description") or "",
        })
        res = ks.edit_product(st, int(row["id"]), {"related_resources": related})
        if not res.get("ok"):
            QMessageBox.warning(self, "关联失败", str(res.get("error") or "未知错误"))
            return
        try:
            # 显式写入 catalog_item_id（Store 公开方法 update_product_profile 支持该字段）
            st.update_product_profile(int(row["id"]), {"catalog_item_id": int(cid)})
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "关联失败", f"写入 catalog_item_id 失败：{exc}")
            return
        self.lbl_status.setText(
            f"已关联发货绑定 #{cid}（{MATCH_TYPE_LABELS.get(cat.get('match_type'), cat.get('match_type'))}"
            f"={cat.get('match_value')}）→ 商品知识「{row.get('title') or row.get('product_key')}」；档案回到待审核。"
        )
        self.refresh()

    def on_manage_categories(self) -> None:
        dlg = CategoryManageDialog(self, on_changed=self.refresh)
        dlg.exec()
        self.refresh()

    def review_category_id(self, cat_id: int, action: str) -> dict[str, Any]:
        """类别审核（供脚本/测试直接用；UI 弹窗走同一后端）。"""
        res = ks.review_category(store_mod.get(), int(cat_id), action, reviewer="gui")
        self.refresh()
        return res

    def on_import_corpus(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入语料包（JSON / JSONL / CSV；含类别/商品/意图/条目）", "",
            "语料包 (*.json *.jsonl *.csv);;所有文件 (*)",
        )
        if path:
            self.import_corpus_path(path)

    def on_export_corpus(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出语料包（完整包：类别/商品/意图/条目）", "corpus_pack.json",
            "JSON (*.json);;JSONL (*.jsonl);;CSV (*.csv)",
        )
        if path:
            fmt = Path(path).suffix.lstrip(".").lower() or "json"
            if fmt == "ndjson":
                fmt = "jsonl"
            self.export_corpus_path(path, fmt=fmt)

    def import_corpus_path(self, path: str, *, conflict_policy: str = "skip") -> dict[str, Any] | None:
        try:
            res = ks.import_corpus_pack(
                store_mod.get(), path=path, conflict_policy=conflict_policy, imported_by="gui"
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"导入语料包失败：{type(exc).__name__}: {exc}"
            self.lbl_status.setText(msg)
            logger.warning("[GUI] 语料包导入失败: {}", exc)
            return None
        c = res.get("counts") or {}
        parts = []
        for key, name in (("category", "类别"), ("product", "商品"), ("intent", "意图"), ("entry", "条目")):
            cc = c.get(key) or {}
            parts.append(
                f"{name}: 新增 {cc.get('created', 0)} / 更新 {cc.get('updated', 0)} / 重复 {cc.get('duplicates', 0)}"
            )
        tail = f"；无效 {res.get('invalid', 0)} · 降级 {res.get('downgraded', 0)}" if res.get("invalid") or res.get("downgraded") else ""
        summary = "导入完成：" + "；".join(parts) + tail + "（新导入默认进入待审核）"
        self.lbl_status.setText(summary)
        self.refresh()
        return res

    def export_corpus_path(self, path: str, *, fmt: str = "json") -> str | None:
        try:
            out = ks.export_corpus_pack_to_file(
                path, store_mod.get(), fmt=fmt, pack_name="店铺语料包", pack_version="1.0"
            )
        except Exception as exc:  # noqa: BLE001
            self.lbl_status.setText(f"导出语料包失败：{type(exc).__name__}: {exc}")
            return None
        self.lbl_status.setText(f"已导出语料包（{fmt}）：{out}")
        return out

    def on_add_product_qa(self) -> None:
        """为当前选中商品写一条标准问答（旧 qa_item，兼容保留）。"""
        row = self._selected_product()
        if not row:
            QMessageBox.information(self, "提示", "先选中一个商品知识，再为它写标准问答")
            return
        catalog_id = row.get("catalog_item_id")
        try:
            catalog_id = int(catalog_id) if catalog_id not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            catalog_id = None
        if catalog_id is None:
            QMessageBox.information(
                self, "提示",
                "该商品知识尚未关联旧 catalog_item，标准问答（旧）按 catalog_item 作用域管理；"
                "请先在「关联发货绑定」里关联，或改用「问答 → 分类语料库」按类别/商品维护语料。",
            )
            return
        from gui.pages.qa import QaEditDialog

        dlg = QaEditDialog(self, catalog_id=catalog_id)
        if dlg.exec() == QDialog.Accepted:
            self.lbl_status.setText("已写入「标准问答（旧）」，可在「问答 → 标准问答（旧）」里继续维护。")

    # ---------- 旧 catalog_item（发货 / 履约绑定） ----------
    def _refresh_legacy(self) -> None:
        if not hasattr(self, "legacy_table"):
            return
        try:
            rows = store_mod.get().list_catalog_items()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GUI] 读取发货绑定失败: {}", exc)
            return
        self._legacy_all_rows = [{k: r[k] for k in r.keys()} for r in rows]
        self.legacy_table.setRowCount(0)
        for rd in self._legacy_all_rows:
            desc = (rd.get("description") or "").strip() or "—"
            pu = (rd.get("product_url") or "").strip() or "—"
            sb = " ".join((rd.get("share_body") or "").split()) or "—"
            put_row(
                self.legacy_table,
                [
                    MATCH_TYPE_LABELS.get(rd.get("match_type"), rd.get("match_type")),
                    rd.get("match_value") or "",
                    clip(desc, 44),
                    clip(pu, 44),
                    clip(sb, 64),
                ],
                rd,
                tooltips=[None, rd.get("match_value"), rd.get("description"), rd.get("product_url"), rd.get("share_body")],
            )
        self.lbl_legacy_count.setText(f"共 {len(self._legacy_all_rows)} 条")

    def _selected_legacy(self) -> dict[str, Any] | None:
        return selected_data(self.legacy_table)

    def on_add_legacy(self) -> None:
        dlg = CatalogEditDialog(self)
        if dlg.exec() == QDialog.Accepted:
            self.refresh()

    def on_edit_legacy(self) -> None:
        row = self._selected_legacy()
        if not row:
            QMessageBox.information(self, "提示", "先选中一行")
            return
        dlg = CatalogEditDialog(self, row_data=row)
        if dlg.exec() == QDialog.Accepted:
            self.refresh()

    def on_delete_legacy(self) -> None:
        row = self._selected_legacy()
        if not row:
            QMessageBox.information(self, "提示", "先选中一行")
            return
        ok = QMessageBox.question(
            self, "确认删除",
            f"删除 {MATCH_TYPE_LABELS.get(row['match_type'], row['match_type'])} = {row['match_value']}？\n"
            "（只删除发货绑定；关联的商品知识档案不会删除）",
        )
        if ok != QMessageBox.Yes:
            return
        store_mod.get().delete_catalog_item(row["id"])
        logger.info("[GUI] 删除发货绑定 id={}", row["id"])
        self.refresh()

    def on_test_match(self) -> None:
        """命中测试：输入 goods_id / sku_id / 商品名，看命中哪条绑定与交付说明。"""
        dlg = QDialog(self)
        dlg.setWindowTitle("命中测试（旧发货 / 履约绑定）")
        dlg.resize(580, 440)
        form = QFormLayout()
        le_g = QLineEdit()
        le_s = QLineEdit()
        le_n = QLineEdit()
        le_n.setPlaceholderText("商品名（关键字命中用）")
        form.addRow("goods_id", le_g)
        form.addRow("sku_id", le_s)
        form.addRow("商品名", le_n)
        out = QTextEdit()
        out.setObjectName("consoleOutput")
        out.setReadOnly(True)
        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btn_run = QPushButton("命中测试")
        set_variant(btn_run, "primary")
        btns.addButton(btn_run, QDialogButtonBox.ActionRole)

        def do_run() -> None:
            item = catalog_mod.lookup(
                goods_id=le_g.text().strip() or None,
                sku_id=le_s.text().strip() or None,
                goods_name=le_n.text().strip() or None,
            )
            if item is None:
                out.setPlainText("【未命中任何发货 / 履约绑定】")
            else:
                out.setPlainText(
                    f"说明：{item.description}\n"
                    f"商品链接(product_url)：{item.product_url}\n"
                    f"文本内解析链接(share_url)：{item.share_url}\n\n"
                    f"--- 交付 / 履约文本 ---\n"
                    f"{item.to_message()}"
                )

        btn_run.clicked.connect(do_run)
        btns.rejected.connect(dlg.reject)
        v = QVBoxLayout(dlg)
        v.addLayout(form)
        v.addWidget(out, 1)
        v.addWidget(btns)
        enforce_button_heights(dlg)
        dlg.exec()


def fmt_ts_cn(ts: Any) -> str:
    if not ts:
        return "—"
    try:
        import time as _time

        return _time.strftime("%Y-%m-%d %H:%M", _time.localtime(int(ts)))
    except (ValueError, OSError, TypeError):
        return "—"
