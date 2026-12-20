"""商品与问答管理器 · 测试会话模拟台。

- 左侧：商品档案（加载开关 + 真实/测试标签）；右侧上：问答语料（加载开关 + 真实/测试标签）；
- 右侧下：离线模拟会话（不发送、不写库、不调用 LLM），用于验证边界、规则与商品不串；
- 样例数据全部写入 origin=test；真实客户链路只读 origin=real 且 loaded=1 的数据。
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import store as store_mod
from gui.theme import (
    enforce_button_heights,
    hint_label,
    set_variant,
    subtitle_label,
)
from knowledge import service as ks

ORIGIN_LABEL = {"real": "真实", "test": "测试"}
STATUS_LABEL = {"pending": "待审核", "approved": "已通过", "rejected": "已拒绝"}
ACTION_LABEL = {
    "reply": "自动回复（模拟）",
    "handoff": "转人工/复核（模拟）",
    "clarify": "追问澄清（模拟）",
    "blocked": "已拦截（模拟）",
    "error": "错误（模拟）",
}


class KnowledgeStudioPage(QWidget):
    """QaPage 内嵌标签页：管理加载项 + 模拟会话。"""

    def __init__(self, main_window=None) -> None:
        super().__init__()
        self.main_window = main_window
        self._filling = False
        self._history: list[dict[str, str]] = []
        self._sample_index = 0
        self._last_result: dict[str, Any] | None = None
        self._sim_product_map: dict[str, str] = {}
        self._build_ui()
        self.refresh_all()

    # ---------- helpers ----------
    @staticmethod
    def _store() -> Any:
        return store_mod.get()

    def _set_status(self, text: str) -> None:
        self.lbl_studio_status.setText(str(text or ""))

    def _clear_table(self, table: QTableWidget) -> None:
        table.setRowCount(0)

    def _check_item(self, checked: bool, text: str = "") -> QTableWidgetItem:
        it = QTableWidgetItem(text)
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        return it

    # ---------- UI ----------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 10)
        root.setSpacing(8)

        root.addWidget(subtitle_label(
            "商品和问答都可以单独决定“是否加载”；每项都有真实/测试标签。"
            "真实客户流程只使用「真实 + 已加载 + 已通过」的数据，测试数据只在模拟会话里使用。"
            "模拟会话在独立沙箱真实运行整套工作流（工单/飞书通知/回执），不真实发送、不写主库、不调用 LLM。"
            "编辑问法/答复请到「分类语料库」标签，编辑商品属性请到左侧「商品」页；本页负责加载选择与标签管理。"
        ))

        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_studio_refresh = QPushButton("🔄 刷新")
        self.btn_install_samples = QPushButton("🧪 载入/重置示例测试数据")
        set_variant(self.btn_install_samples, "primary")
        self.btn_studio_refresh.clicked.connect(self.refresh_all)
        self.btn_install_samples.clicked.connect(self.on_install_samples)
        top.addWidget(self.btn_studio_refresh)
        top.addWidget(self.btn_install_samples)
        top.addWidget(QLabel("商品标签"))
        self.cb_prod_origin = QComboBox()
        self.cb_prod_origin.addItem("全部", None)
        self.cb_prod_origin.addItem("真实商品", "real")
        self.cb_prod_origin.addItem("测试商品", "test")
        self.cb_prod_origin.currentIndexChanged.connect(self._fill_products)
        top.addWidget(self.cb_prod_origin)
        self.cb_prod_loaded = QComboBox()
        self.cb_prod_loaded.addItem("加载：全部", None)
        self.cb_prod_loaded.addItem("已加载", True)
        self.cb_prod_loaded.addItem("未加载", False)
        self.cb_prod_loaded.currentIndexChanged.connect(self._fill_products)
        top.addWidget(self.cb_prod_loaded)
        top.addStretch(1)
        self.lbl_studio_status = hint_label("")
        top.addWidget(self.lbl_studio_status, 3)
        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        # ===== 商品管理 =====
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)
        g_prod = QGroupBox("商品管理器（勾选 = 加载；可按需选择）")
        gp = QVBoxLayout(g_prod)
        gp.setSpacing(6)
        gp.addWidget(hint_label(
            "真实标签：仅登录账号/平台同步来源的商品可标为真实（source 以 platform_account:/pdd_account:/platform_sync: 开头）；"
            "示例与模拟商品固定测试标签、模拟平台快照信息。加载状态可逐项调整。"
        ))
        self.tbl_products = QTableWidget(0, 6)
        self.tbl_products.setHorizontalHeaderLabels(["加载", "标签", "商品", "类别", "状态", "问答(已加载/总数)"])
        self.tbl_products.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_products.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_products.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_products.verticalHeader().setVisible(False)
        self.tbl_products.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_products.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_products.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_products.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_products.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_products.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_products.itemChanged.connect(self._on_product_item_changed)
        gp.addWidget(self.tbl_products, 1)
        self.txt_product_detail = QTextEdit()
        self.txt_product_detail.setReadOnly(True)
        self.txt_product_detail.setMinimumHeight(92)
        self.txt_product_detail.setMaximumHeight(130)
        self.txt_product_detail.setPlaceholderText("选中商品后显示平台快照信息（商品ID/店铺/价格/库存/销量/SKU/发货）；示例均为测试标签")
        self.tbl_products.itemSelectionChanged.connect(self._show_product_detail)
        gp.addWidget(self.txt_product_detail)
        pr = QHBoxLayout()
        pr.setSpacing(6)
        self.btn_prod_load = QPushButton("加载选中")
        self.btn_prod_unload = QPushButton("取消选中")
        self.btn_prod_real = QPushButton("标为真实")
        self.btn_prod_test = QPushButton("标为测试")
        for b in (self.btn_prod_load, self.btn_prod_unload, self.btn_prod_real, self.btn_prod_test):
            set_variant(b, "accent")
            pr.addWidget(b)
        self.btn_prod_load.clicked.connect(lambda: self._batch_product_loaded(True))
        self.btn_prod_unload.clicked.connect(lambda: self._batch_product_loaded(False))
        self.btn_prod_real.clicked.connect(lambda: self._batch_product_origin("real"))
        self.btn_prod_test.clicked.connect(lambda: self._batch_product_origin("test"))
        pr.addStretch(1)
        gp.addLayout(pr)
        lv.addWidget(g_prod, 1)

        # ===== 问答管理器 =====
        g_qa = QGroupBox("问答/语料管理器（勾选 = 加载；按商品与真实/测试过滤）")
        gq = QVBoxLayout(g_qa)
        gq.setSpacing(6)
        fr = QHBoxLayout()
        fr.addWidget(QLabel("商品"))
        self.cb_qa_product = QComboBox()
        self.cb_qa_product.setMinimumWidth(140)
        self.cb_qa_product.currentIndexChanged.connect(self._fill_entries)
        fr.addWidget(self.cb_qa_product)
        fr.addWidget(QLabel("标签"))
        self.cb_qa_origin = QComboBox()
        self.cb_qa_origin.addItem("全部", None)
        self.cb_qa_origin.addItem("真实", "real")
        self.cb_qa_origin.addItem("测试", "test")
        self.cb_qa_origin.currentIndexChanged.connect(self._fill_entries)
        fr.addWidget(self.cb_qa_origin)
        fr.addWidget(QLabel("加载"))
        self.cb_qa_loaded = QComboBox()
        self.cb_qa_loaded.addItem("全部", None)
        self.cb_qa_loaded.addItem("已加载", True)
        self.cb_qa_loaded.addItem("未加载", False)
        self.cb_qa_loaded.currentIndexChanged.connect(self._fill_entries)
        fr.addWidget(self.cb_qa_loaded)
        fr.addStretch(1)
        gq.addLayout(fr)
        self.tbl_entries = QTableWidget(0, 7)
        self.tbl_entries.setHorizontalHeaderLabels(["加载", "标签", "商品", "意图", "问法", "状态", "来源"])
        self.tbl_entries.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_entries.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_entries.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_entries.verticalHeader().setVisible(False)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_entries.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_entries.itemChanged.connect(self._on_entry_item_changed)
        gq.addWidget(self.tbl_entries, 1)
        qr = QHBoxLayout()
        qr.setSpacing(6)
        self.btn_qa_load = QPushButton("加载选中")
        self.btn_qa_unload = QPushButton("取消选中")
        self.btn_qa_real = QPushButton("标为真实")
        self.btn_qa_test = QPushButton("标为测试")
        for b in (self.btn_qa_load, self.btn_qa_unload, self.btn_qa_real, self.btn_qa_test):
            set_variant(b, "accent")
            qr.addWidget(b)
        self.btn_qa_load.clicked.connect(lambda: self._batch_entry_loaded(True))
        self.btn_qa_unload.clicked.connect(lambda: self._batch_entry_loaded(False))
        self.btn_qa_real.clicked.connect(lambda: self._batch_entry_origin("real"))
        self.btn_qa_test.clicked.connect(lambda: self._batch_entry_origin("test"))
        qr.addStretch(1)
        gq.addLayout(qr)
        lv.addWidget(g_qa, 1)

        # ===== 模拟会话 =====
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)
        g_sim = QGroupBox("模拟会话（测试/规则；不真实发送、不落库）")
        gs = QVBoxLayout(g_sim)
        gs.setSpacing(6)
        sr = QHBoxLayout()
        sr.addWidget(QLabel("数据来源"))
        self.cb_sim_origin = QComboBox()
        self.cb_sim_origin.addItem("测试数据", "test")
        self.cb_sim_origin.addItem("真实数据", "real")
        self.cb_sim_origin.currentIndexChanged.connect(self._refresh_sim_products)
        sr.addWidget(self.cb_sim_origin)
        sr.addWidget(QLabel("绑定商品（先选商品可强制不串）"))
        self.cb_sim_product = QComboBox()
        self.cb_sim_product.setMinimumWidth(230)
        sr.addWidget(self.cb_sim_product, 1)
        gs.addLayout(sr)

        sr2 = QHBoxLayout()
        sr2.addWidget(QLabel("示例会话"))
        self.cb_sample_chat = QComboBox()
        self.cb_sample_chat.setMinimumWidth(220)
        for chat in ks.list_sample_chats():
            self.cb_sample_chat.addItem(str(chat.get("title") or chat.get("session_id")), chat.get("session_id"))
        self.cb_sample_chat.currentIndexChanged.connect(self._reset_sample_index)
        sr2.addWidget(self.cb_sample_chat, 1)
        self.btn_sample_fill = QPushButton("填入下一条买家消息")
        self.btn_sample_replay = QPushButton("回放整段")
        sr2.addWidget(self.btn_sample_fill)
        sr2.addWidget(self.btn_sample_replay)
        self.btn_sample_fill.clicked.connect(self.load_next_sample_message)
        self.btn_sample_replay.clicked.connect(self.replay_sample_chat)
        gs.addLayout(sr2)

        self.txt_sim_transcript = QTextEdit()
        self.txt_sim_transcript.setReadOnly(True)
        self.txt_sim_transcript.setPlaceholderText("模拟会话记录会显示在这里（买家消息 / 模拟客服回复 / 边界拦截）")
        self.txt_sim_transcript.setMinimumHeight(150)
        gs.addWidget(self.txt_sim_transcript, 3)

        self.txt_sim_detail = QTextEdit()
        self.txt_sim_detail.setReadOnly(True)
        self.txt_sim_detail.setPlaceholderText("最近一条消息的判定明细：来源/商品识别/跨商品边界/策略/仲裁/快通道/RAG")
        self.txt_sim_detail.setMinimumHeight(150)
        gs.addWidget(self.txt_sim_detail, 3)

        inp = QHBoxLayout()
        self.edt_sim_input = QLineEdit()
        self.edt_sim_input.setPlaceholderText("输入买家消息，例如：汉源红花椒怎么保存？")
        self.edt_sim_input.returnPressed.connect(self.on_send_sim)
        inp.addWidget(self.edt_sim_input, 1)
        self.btn_sim_send = QPushButton("发送（模拟）")
        set_variant(self.btn_sim_send, "primary")
        self.btn_sim_clear = QPushButton("清空会话")
        self.btn_sim_send.clicked.connect(self.on_send_sim)
        self.btn_sim_clear.clicked.connect(self.clear_conversation)
        inp.addWidget(self.btn_sim_send)
        inp.addWidget(self.btn_sim_clear)
        gs.addLayout(inp)
        gs.addWidget(hint_label(
            "整套系统模拟：每条消息在独立沙箱里真实运行工作流 v2（策略/仲裁/快通道/RAG/输出校验/"
            "模拟发送回执/工单/飞书通知 payload/动作日志），不调用 DeepSeek、不真实发消息、不写主库；"
            "选择商品后整段会话绑定该商品，文本提到其它商品会触发跨商品边界并转人工。"
        ))
        rv.addWidget(g_sim, 1)
        enforce_button_heights(self)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([560, 700])

    # ---------- data refresh ----------
    def refresh_all(self) -> None:
        self._fill_products()
        self._fill_entry_product_filter()
        self._fill_entries()
        self._refresh_sim_products()

    def _product_filters(self) -> tuple[str | None, bool | None]:
        origin = self.cb_prod_origin.currentData() if hasattr(self, "cb_prod_origin") else None
        loaded = self.cb_prod_loaded.currentData() if hasattr(self, "cb_prod_loaded") else None
        return origin, loaded

    def _fill_products(self) -> None:
        if not hasattr(self, "tbl_products"):
            return
        s = self._store()
        origin, loaded = self._product_filters()
        try:
            items = ks.list_products(s, origin=origin, loaded=loaded)["items"]
        except Exception as e:
            items = []
            self._set_status(f"读取商品失败：{e}")
        # 问答计数
        try:
            entries = ks.list_corpus(s)["items"]
        except Exception:
            entries = []
        counts: dict[str, list[int]] = {}
        for e in entries:
            pk = str(e.get("product_key") or "")
            if not pk:
                continue
            counts.setdefault(pk, [0, 0])
            counts[pk][1] += 1
            if e.get("loaded") and e.get("status") == "approved":
                counts[pk][0] += 1
        self._filling = True
        try:
            self.tbl_products.setRowCount(0)
            for r, p in enumerate(items):
                self.tbl_products.insertRow(r)
                chk = self._check_item(bool(p.get("loaded")))
                chk.setData(Qt.ItemDataRole.UserRole, int(p.get("id") or 0))
                self.tbl_products.setItem(r, 0, chk)
                origin_lbl = ORIGIN_LABEL.get(str(p.get("data_origin") or "real"), str(p.get("data_origin") or ""))
                tag = QTableWidgetItem(("🧪 " if p.get("data_origin") == "test" else "🏷 ") + origin_lbl)
                tag.setData(Qt.ItemDataRole.UserRole, int(p.get("id") or 0))
                self.tbl_products.setItem(r, 1, tag)
                self.tbl_products.setItem(r, 2, QTableWidgetItem(str(p.get("title") or p.get("product_key") or "")))
                self.tbl_products.setItem(r, 3, QTableWidgetItem(str(p.get("category_key") or "")))
                self.tbl_products.setItem(r, 4, QTableWidgetItem(STATUS_LABEL.get(str(p.get("status") or ""), str(p.get("status") or ""))))
                cnt = counts.get(str(p.get("product_key") or ""), [0, 0])
                self.tbl_products.setItem(r, 5, QTableWidgetItem(f"{cnt[0]} / {cnt[1]}"))
        finally:
            self._filling = False
        self._prod_rows = items
        self._show_product_detail()

    def _show_product_detail(self) -> None:
        if not hasattr(self, "txt_product_detail"):
            return
        rows = list(getattr(self, "_prod_rows", []) or [])
        row = self.tbl_products.currentRow() if hasattr(self, "tbl_products") else -1
        if row < 0 or row >= len(rows):
            self.txt_product_detail.setPlainText(
                "未选择商品。选择任意商品可查看平台快照；测试样例标题/规格模拟商家后台，但标签固定为测试。"
            )
            return
        p = rows[row] if isinstance(rows[row], dict) else {}
        attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}

        def av(key: str) -> str:
            v = attrs.get(key)
            if isinstance(v, dict):
                return str(v.get("value") or "—")
            return str(v or "—")

        src = str(p.get("source") or "")
        tag = str(p.get("data_origin") or "")
        if ks.product_can_be_real(p):
            real_state = "可标真实（登录账号/平台同步来源）"
        elif tag == "real":
            real_state = "真实标签（非登录账号来源，建议核查并改回测试）"
        else:
            real_state = "固定测试（非登录账号商品，不允许标真实）"
        lines = [
            f"商品：{p.get('title') or p.get('product_key') or ''}",
            f"标签：{ORIGIN_LABEL.get(tag, tag)}｜{real_state}｜source={src}",
            f"平台商品ID：{av('platform_goods_id')}｜店铺：{av('shop_name')}｜评分：{av('rating')}",
            f"售价：¥{av('price')}｜拼单价：¥{av('group_price')}｜库存：{av('stock')}｜销量：{av('sold')}",
            f"SKU/规格：{av('sku_specs')}｜发货：{av('shipping')}",
            f"摘要：{p.get('summary') or ''}",
        ]
        self.txt_product_detail.setPlainText("\n".join(lines))

    def _fill_entry_product_filter(self) -> None:
        if not hasattr(self, "cb_qa_product"):
            return
        cur = self.cb_qa_product.currentData() if self.cb_qa_product.count() else None
        self.cb_qa_product.blockSignals(True)
        try:
            self.cb_qa_product.clear()
            self.cb_qa_product.addItem("全部商品", None)
            for p in ks.list_products(self._store())["items"]:
                self.cb_qa_product.addItem(str(p.get("title") or p.get("product_key") or ""), str(p.get("product_key") or ""))
            idx = self.cb_qa_product.findData(cur)
            self.cb_qa_product.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cb_qa_product.blockSignals(False)

    def _entry_filters(self) -> tuple[str | None, str | None, bool | None]:
        pk = self.cb_qa_product.currentData() if hasattr(self, "cb_qa_product") else None
        origin = self.cb_qa_origin.currentData() if hasattr(self, "cb_qa_origin") else None
        loaded = self.cb_qa_loaded.currentData() if hasattr(self, "cb_qa_loaded") else None
        return pk, origin, loaded

    def _fill_entries(self) -> None:
        if not hasattr(self, "tbl_entries"):
            return
        pk, origin, loaded = self._entry_filters()
        try:
            entries = ks.list_corpus(
                self._store(), product_key=pk, origin=origin, loaded=loaded,
            )["items"]
        except Exception as e:
            entries = []
            self._set_status(f"读取问答失败：{e}")
        self._filling = True
        try:
            self.tbl_entries.setRowCount(0)
            for r, e in enumerate(entries):
                self.tbl_entries.insertRow(r)
                chk = self._check_item(bool(e.get("loaded")))
                chk.setData(Qt.ItemDataRole.UserRole, int(e.get("id") or 0))
                self.tbl_entries.setItem(r, 0, chk)
                origin_lbl = ORIGIN_LABEL.get(str(e.get("data_origin") or "real"), str(e.get("data_origin") or ""))
                tag = QTableWidgetItem(("🧪 " if e.get("data_origin") == "test" else "🏷 ") + origin_lbl)
                tag.setData(Qt.ItemDataRole.UserRole, int(e.get("id") or 0))
                self.tbl_entries.setItem(r, 1, tag)
                self.tbl_entries.setItem(r, 2, QTableWidgetItem(str(e.get("product_key") or "（全店/类别）")))
                self.tbl_entries.setItem(r, 3, QTableWidgetItem(str(e.get("intent_key") or "—")))
                variants = e.get("question_variants") or []
                self.tbl_entries.setItem(r, 4, QTableWidgetItem(str(variants[0] if variants else e.get("question") or "")))
                self.tbl_entries.setItem(r, 5, QTableWidgetItem(STATUS_LABEL.get(str(e.get("status") or ""), str(e.get("status") or ""))))
                self.tbl_entries.setItem(r, 6, QTableWidgetItem(str(e.get("source") or "")))
        finally:
            self._filling = False

    def _refresh_sim_products(self) -> None:
        if not hasattr(self, "cb_sim_product"):
            return
        origin = str(self.cb_sim_origin.currentData() or "test")
        cur = self.cb_sim_product.currentData() if self.cb_sim_product.count() else ""
        self.cb_sim_product.blockSignals(True)
        try:
            self.cb_sim_product.clear()
            self.cb_sim_product.addItem("自动识别（仅当前来源的已加载商品）", "")
            self._sim_product_map = {"": ""}
            for p in ks.list_products(
                self._store(), status="approved", origin=origin, loaded=True,
            )["items"]:
                pk = str(p.get("product_key") or "")
                label = f"[{ORIGIN_LABEL.get(origin, origin)}] {p.get('title') or pk} ({pk})"
                self.cb_sim_product.addItem(label, pk)
                self._sim_product_map[pk] = label
            idx = self.cb_sim_product.findData(cur)
            self.cb_sim_product.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.cb_sim_product.blockSignals(False)

    # ---------- product/entry actions ----------
    def _on_product_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 0:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if pid is None:
            return
        try:
            res = ks.set_product_loaded(self._store(), int(pid), item.checkState() == Qt.CheckState.Checked)
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "更新失败")
            self._set_status("已更新商品加载状态")
        except Exception as e:
            self._set_status(f"更新商品加载失败：{e}")
        self._refresh_sim_products()

    def _on_entry_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 0:
            return
        eid = item.data(Qt.ItemDataRole.UserRole)
        if eid is None:
            return
        try:
            res = ks.set_corpus_loaded(self._store(), int(eid), item.checkState() == Qt.CheckState.Checked)
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "更新失败")
            self._set_status("已更新问答加载状态")
        except Exception as e:
            self._set_status(f"更新问答加载失败：{e}")

    def _selected_ids(self, table: QTableWidget) -> list[int]:
        ids: list[int] = []
        for row in sorted({i.row() for i in table.selectedIndexes()}):
            it = table.item(row, 0)
            if it is None:
                continue
            v = it.data(Qt.ItemDataRole.UserRole)
            if v is not None:
                ids.append(int(v))
        return ids

    def _batch_product_loaded(self, loaded: bool) -> None:
        ids = self._selected_ids(self.tbl_products)
        if not ids:
            self._set_status("请先在商品表中选择一行或多行")
            return
        for pid in ids:
            ks.set_product_loaded(self._store(), pid, loaded)
        self._set_status(f"已{'加载' if loaded else '取消加载'} {len(ids)} 个商品")
        self._fill_products()
        self._fill_entry_product_filter()
        self._fill_entries()
        self._refresh_sim_products()

    def _batch_entry_loaded(self, loaded: bool) -> None:
        ids = self._selected_ids(self.tbl_entries)
        if not ids:
            self._set_status("请先在问答表中选择一行或多行")
            return
        for eid in ids:
            ks.set_corpus_loaded(self._store(), eid, loaded)
        self._set_status(f"已{'加载' if loaded else '取消加载'} {len(ids)} 条问答")
        self._fill_products()
        self._fill_entries()

    def _batch_product_origin(self, origin: str) -> None:
        ids = self._selected_ids(self.tbl_products)
        if not ids:
            self._set_status("请先在商品表中选择一行或多行")
            return
        ok_n = 0
        errors: list[str] = []
        for pid in ids:
            r = ks.set_product_origin(self._store(), pid, origin)
            if r.get("ok"):
                ok_n += 1
            else:
                errors.append(str(r.get("error") or "更新失败"))
        msg = f"已将 {ok_n}/{len(ids)} 个商品标为「{ORIGIN_LABEL.get(origin, origin)}」"
        if errors and ok_n < len(ids):
            msg += f"；{len(ids) - ok_n} 个被拒绝：{errors[0][:110]}"
        self._set_status(msg)
        self.refresh_all()

    def _batch_entry_origin(self, origin: str) -> None:
        ids = self._selected_ids(self.tbl_entries)
        if not ids:
            self._set_status("请先在问答表中选择一行或多行")
            return
        ok_n = 0
        errors: list[str] = []
        for eid in ids:
            r = ks.set_corpus_origin(self._store(), eid, origin)
            if r.get("ok"):
                ok_n += 1
            else:
                errors.append(str(r.get("error") or "更新失败"))
        msg = f"已将 {ok_n}/{len(ids)} 条问答标为「{ORIGIN_LABEL.get(origin, origin)}」"
        if errors and ok_n < len(ids):
            msg += f"；{len(ids) - ok_n} 条被拒绝：{errors[0][:110]}"
        self._set_status(msg)
        self.refresh_all()

    def on_install_samples(self) -> dict[str, Any]:
        try:
            res = ks.install_sample_data(self._store())
        except Exception as e:
            self._set_status(f"安装测试数据失败：{type(e).__name__}: {e}")
            return {"ok": False, "error": str(e)}
        self._set_status(
            f"测试数据已安装：商品 +{res.get('products_created', 0)}/更新{res.get('products_updated', 0)}，"
            f"问答 +{res.get('entries_created', 0)}/更新{res.get('entries_updated', 0)}，"
            f"示例会话 {res.get('chats', 0)} 组；全部标记测试"
        )
        self.refresh_all()
        if res.get("chat_file"):
            self._set_status(self.lbl_studio_status.text() + f"；聊天样例：{res['chat_file']}")
        return res

    # ---------- simulator ----------
    def _sim_origin(self) -> str:
        return str(self.cb_sim_origin.currentData() or "test")

    def _sim_product(self) -> str:
        return str(self.cb_sim_product.currentData() or "")

    def _append_transcript(self, role: str, text: str) -> None:
        who = {"user": "买家", "mall_cs": "模拟客服", "sys": "系统"}.get(role, role)
        self.txt_sim_transcript.append(f"[{who}] {text}")

    def simulate_text(self, text: str) -> dict[str, Any]:
        """同步执行一条模拟消息（供 UI 与测试调用）。"""
        origin = self._sim_origin()
        pinned = self._sim_product()
        res = ks.simulate_message(
            text, store=self._store(), origin=origin, product_key=pinned,
            history=list(self._history),
        )
        self._last_result = res
        self._history.append({"role": "user", "content": str(text or "")})
        reply = str(res.get("reply") or res.get("error") or "")
        if reply:
            self._history.append({"role": "mall_cs", "content": reply})
            self._append_transcript("user", str(text or ""))
            self._append_transcript("sys", f"{ACTION_LABEL.get(str(res.get('action') or ''), str(res.get('action') or ''))} · 来源={res.get('source')}")
            self._append_transcript("mall_cs", reply)
            if res.get("ticket_count"):
                self._append_transcript("sys", f"沙箱已生成模拟工单 {res.get('ticket_count')} 张（未写入主库）")
            if res.get("feishu_count"):
                self._append_transcript("sys", f"沙箱已生成模拟飞书通知 {res.get('feishu_count')} 条（未真实发送）")
        else:
            self._append_transcript("user", str(text or ""))
            self._append_transcript("sys", f"未产生回复：{res.get('error') or res.get('action')}")
        self._show_detail(res)
        return res

    def _show_detail(self, res: dict[str, Any]) -> None:
        if not isinstance(res, dict):
            self.txt_sim_detail.setPlainText("")
            return
        det = res.get("detection") if isinstance(res.get("detection"), dict) else {}
        pol = res.get("policy") if isinstance(res.get("policy"), dict) else {}
        arb = res.get("arbiter") if isinstance(res.get("arbiter"), dict) else {}
        rag = res.get("rag") if isinstance(res.get("rag"), dict) else {}
        fl = res.get("fastlane") if isinstance(res.get("fastlane"), dict) else {}
        lines = [
            f"【结果】action={res.get('action')} / source={res.get('source')} / reply={res.get('reply') or res.get('error') or ''}",
            f"【数据来源】{ORIGIN_LABEL.get(str(res.get('origin')), res.get('origin'))}；仅加载 approved + loaded=1；"
            "运行于独立沙箱（主库未写入）",
            f"【商品】pinned={res.get('product_key') or '-'} / title={res.get('product_title') or '-'}",
            f"【识别】identified={bool(det.get('identified'))} product={det.get('product_key') or '-'} "
            f"source={det.get('source') or '-'} ambiguous={bool(det.get('ambiguous'))} "
            f"cross_product={bool(det.get('cross_product'))}",
            f"【原因】{det.get('reason') or '-'}",
            f"【策略】category={pol.get('category')} rules={pol.get('matched_rules') or []} "
            f"requires_handoff={bool(pol.get('requires_handoff'))}",
            f"【仲裁】action={arb.get('action')} scene={arb.get('scene')} need_human={arb.get('need_human')} "
            f"rules={arb.get('matched_rule_ids') or []}",
            f"【快通道】matched={bool(fl.get('matched'))} action={fl.get('action')} entry={fl.get('entry_id')} reason={fl.get('reason')}",
            "【召回条目】",
        ]
        items = rag.get("items") or []
        if not items:
            lines.append("  （无；未跨商品/跨类别召回）")
        for it in items[:8]:
            pb = it.get("answer_playbook") if isinstance(it.get("answer_playbook"), dict) else {}
            lines.append(
                f"  - #{it.get('entry_id') or it.get('id')} scope={it.get('scope')} "
                f"product={it.get('product_key') or '-'} intent={it.get('intent_key') or '-'} "
                f"score={it.get('score')} | {(it.get('question_variants') or [''])[0]} => "
                f"{str(pb.get('answer') or '')[:90]}"
            )
        lines.append(f"【商品知识注入】{'有（仅当前绑定/识别商品）' if rag.get('product_knowledge') else '无'}")
        receipt = res.get("receipt") if isinstance(res.get("receipt"), dict) else {}
        sends = res.get("simulated_send_messages") or []
        lines.append(
            f"【模拟发送】sent 回调={len(sends)} 条；真实发送=False；"
            f"回执 via={receipt.get('via') or '-'} ok={receipt.get('ok')} "
            f"sandbox_sent={receipt.get('sandbox_sent')} message_id={receipt.get('message_id') or '-'}"
        )
        tickets = res.get("tickets") or []
        lines.append(f"【工单】沙箱 ticket={len(tickets)} 张")
        for tk in tickets[-3:]:
            lines.append(
                f"  - ticket#{tk.get('id')} status={tk.get('status')} scene={tk.get('scene')} "
                f"source={tk.get('source')} feishu_sent={tk.get('feishu_sent')} "
                f"reason={str(tk.get('reason') or '')[:120]}"
            )
        feishu = res.get("feishu") if isinstance(res.get("feishu"), dict) else {}
        calls = feishu.get("calls") or []
        lines.append(f"【飞书通知】simulated={feishu.get('simulated')} 调用={len(calls)} 条；真实发送=False")
        if calls:
            lines.append("  payload标题=" + str(calls[-1].get("title") or ""))
            lines.append("  payload正文=" + str(calls[-1].get("text") or "")[:600].replace("\n", " / "))
        logs = res.get("action_logs") or []
        lines.append(f"【动作日志】沙箱 action_log={len(logs)} 条")
        for a in logs[-8:]:
            lines.append(f"  - {a.get('stage')}/{a.get('tool')} success={a.get('success')}")
        for t in res.get("trace") or []:
            lines.append("  · " + str(t))
        self.txt_sim_detail.setPlainText("\n".join(lines))

    def on_send_sim(self) -> None:
        text = self.edt_sim_input.text().strip()
        if not text:
            self._set_status("请输入要模拟的买家消息")
            return
        self.simulate_text(text)
        self.edt_sim_input.clear()

    def _reset_sample_index(self) -> None:
        self._sample_index = 0

    def load_next_sample_message(self) -> str:
        chat_id = str(self.cb_sample_chat.currentData() or "")
        for chat in ks.list_sample_chats():
            if str(chat.get("session_id") or "") != chat_id:
                continue
            buyer = [str(m.get("content") or "") for m in (chat.get("messages") or []) if m.get("role") == "user"]
            if not buyer:
                return ""
            msg = buyer[self._sample_index % len(buyer)]
            self._sample_index = (self._sample_index + 1) % len(buyer)
            self.edt_sim_input.setText(msg)
            # 选中该会话绑定的商品（若当前来源中已加载）
            pk = str(chat.get("product_key") or "")
            idx = self.cb_sim_product.findData(pk)
            if idx >= 0:
                self.cb_sim_product.setCurrentIndex(idx)
            self._set_status(f"已填入下一条示例消息（{self._sample_index}/{len(buyer)}）")
            return msg
        return ""

    def replay_sample_chat(self) -> list[dict[str, Any]]:
        chat_id = str(self.cb_sample_chat.currentData() or "")
        chat = next((c for c in ks.list_sample_chats() if c.get("session_id") == chat_id), None)
        if chat is None:
            self._set_status("请选择示例会话")
            return []
        pk = str(chat.get("product_key") or "")
        idx = self.cb_sim_product.findData(pk)
        if idx >= 0:
            self.cb_sim_product.setCurrentIndex(idx)
        self.clear_conversation()
        results: list[dict[str, Any]] = []
        for m in chat.get("messages") or []:
            if m.get("role") != "user":
                continue
            results.append(self.simulate_text(str(m.get("content") or "")))
        self._set_status(f"已回放示例会话「{chat.get('title')}」：{len(results)} 条买家消息（未发送、未落库）")
        return results

    def clear_conversation(self) -> None:
        self._history = []
        self._last_result = None
        self.txt_sim_transcript.clear()
        self.txt_sim_detail.clear()
        self.edt_sim_input.clear()


__all__ = ["KnowledgeStudioPage", "ORIGIN_LABEL"]
