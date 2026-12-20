"""阶段与工作流策略页

两个标签页：
1. 「通用工作流（v2）」：只读链路可视化 + 通用工作流配置（写 core/settings 的真实 workflow.* key）
   + 只读 pipeline / 场景→受控工具计划摘要（来自 knowledge.pipeline / knowledge.scenes 实时计算）。
2. 「旧版阶段模板（旧兼容）」：保留旧 5 个 stage 卡片、智能/模板模式、模板预览、恢复默认与
   stage_config 兼容；旧卡密/核销/交付话术只在这里以「旧兼容」语义出现，不再主导通用流程。
"""
from __future__ import annotations

import re

from loguru import logger
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import settings as settings_mod
from core import store as store_mod
from gui.theme import (
    enforce_button_heights,
    hint_label,
    page_title,
    subtitle_label,
)
from llm.runner import TEMPLATE_PLACEHOLDERS, render_template


# 5 个旧阶段（旧兼容）：(stage_key, 中文名, 业务说明, 默认 auto 时 LLM 干啥, 默认模板示例)
# stage_key 与默认模板内容保持不变（stage_config 兼容）；显示名追加「旧兼容」标注。
STAGES: list[tuple[str, str, str, str, str]] = [
    (
        "S0_GREET",
        "S0 首次问候（旧兼容）",
        "旧兼容：首次接待该客户，用于打招呼",
        "智能：让 LLM 生成一句自然问候",
        "您好，感谢咨询。请问有什么可以帮您？",
    ),
    (
        "S1_CONSULT",
        "S1 咨询答疑（旧兼容）",
        "旧兼容：客户尚未下单，咨询商品/价格/规格",
        "智能：让 LLM 根据问题答疑、引导下单",
        "您好，我们的【{goods_name}】支持按页面说明下单，具体规格与履约方式以商品页为准。\n如有疑问可以随时告诉我～",
    ),
    (
        "S2_GUIDE",
        "S2 履约指引（旧兼容）",
        "旧兼容：客户已下单但尚未完成旧式核销流程，引导发送卡密图片（仅 legacy 数字履约）",
        "智能：让 LLM 引导客户发送卡密图片",
        "您好，您已成功购买【{goods_name}】(订单号 {order_sn})。\n请按照下方截图获取并发送 16 位卡密给我，核销后立即发资料~",
    ),
    (
        "S3_REDEEM",
        "S3 收码核销（旧兼容）",
        "旧兼容：已收到客户发的卡密，调用旧核销接口（仅 legacy 数字履约）",
        "智能：让 LLM 调 submit_card_code 工具",
        "已收到您的卡密，正在为您核销，请稍等几秒~",
    ),
    (
        "S4_DELIVER",
        "S4 交付内容（旧兼容）",
        "旧兼容：核销成功后按商品映射发送交付内容（仅 legacy 数字履约）",
        "智能：让 LLM 调 lookup_product_url 工具",
        "您好，您的【{goods_name}】已为您处理好了~\n{material_message}\n有问题随时找我！",
    ),
]


# ---------------------------------------------------------------------------
# 通用工作流 v2（只读链路 / 配置校验 / 摘要渲染）
# ---------------------------------------------------------------------------
# 顺序与 knowledge/pipeline.py 模块文档（真实后端链路）一致，仅作展示，不参与任何决策。
FLOW_STEPS: list[str] = [
    "统一事件（规范化 · msg_id 幂等去重 · 同 UID 串行）",
    "测试模式硬门禁（仅测试会话 UID，其余静默）",
    "通用硬底线 policy（数据化基线 + 已审核品类/商品/履约规则）",
    "LLM 动态边界 arbiter（无 Key / 失败 → 确定性 fallback）",
    "快通道（营业时间 / 夜间模式 / 已审核 FAQ / 关键词；命中仍过 policy + 输出校验）",
    "场景路由（售前 / 售中 / 售后）",
    "三层 RAG（商品 > 类别 > 全店，仅已审核知识）",
    "LLM 生成候选 + 受控工具（查单 / 物流 / 退款状态 / 退款工单 / 商品卡 / 转人工）",
    "输出校验（禁词 · 价格幻觉 · 长度 · 重复 · 第三人称 · 内部泄露；失败重试一次）",
    "发送 + 回执（action_log tool='receipt'）",
    "转人工（退款 / 投诉 / 边界 escalate / 低置信 / 连续两轮未解决 / 工具失败）",
    "摘要 + 槽位 → handoff 本地工单 + 飞书 payload",
]

# 低置信动作：后端 knowledge/pipeline.py 读取 workflow.low_confidence_action（默认 clarify）
LOW_CONF_ACTIONS: list[tuple[str, str]] = [
    ("clarify", "先澄清/继续追问（clarify）"),
    ("handoff", "立即转人工（handoff）"),
]
OFF_HOURS_ACTIONS: list[tuple[str, str]] = [
    ("reply", "回复非工作时段文案（reply）"),
    ("handoff", "转人工（handoff）"),
]

# 与 knowledge/fastlane.py 的固定偏移兜底保持一致（Windows 无 tzdata 时常用时区仍可用）
TZ_FALLBACKS = (
    "Asia/Shanghai", "Asia/Chongqing", "PRC", "Asia/Hong_Kong",
    "Asia/Tokyo", "UTC", "Etc/UTC",
)

_HHMM_RE = re.compile(r"^\s*([01]?\d|2[0-3]):([0-5]\d)\s*$")

GUARD_RULE_CN = {
    "refund_promise": "退款承诺/到账承诺",
    "compensation_promise": "赔付/补偿承诺",
    "price_absolute": "绝对化价格/绝对化保证",
    "effect_promise": "效果/时效承诺",
    "off_platform": "站外交易引导",
    "secret_leak": "密钥/系统提示词/内部配置泄露",
}


def _norm_hhmm(raw: str) -> str | None:
    m = _HHMM_RE.match(str(raw or ""))
    if not m:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def validate_timezone(tz: str) -> str:
    """校验时区名；非法抛 ValueError（中文可读原因）。"""
    name = (tz or "").strip()
    if not name:
        raise ValueError("营业时区 workflow.business_tz 不能为空（示例：Asia/Shanghai）")
    if name in TZ_FALLBACKS:
        return name
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001 - 统一转成用户可读错误
        raise ValueError(
            f"营业时区 workflow.business_tz 无效：{name!r}（示例：Asia/Shanghai / UTC；"
            f"当前环境缺少该时区数据时请使用 {', '.join(TZ_FALLBACKS[:3])} 等内置时区）"
        ) from exc
    return name


def _flow_text() -> str:
    parts: list[str] = []
    for i, step in enumerate(FLOW_STEPS, 1):
        parts.append(f"{i:02d}. {step}")
    return "只读链路（与 knowledge/pipeline.py 模块文档的真实顺序一致；箭头向下依次执行）：\n" + "\n    ↓\n".join(parts)


def build_plan_summary() -> str:
    """只读展示：场景 → 受控工具计划摘要（实时调用后端 tool_plan 计算，不写死规则）。"""
    try:
        from knowledge import pipeline as pipeline_mod
        from knowledge import scenes as scenes_mod
    except Exception as exc:  # noqa: BLE001 - 后端不可用时给出可读提示，不崩 GUI
        return f"读取工作流后端失败：{type(exc).__name__}: {exc}"

    lines: list[str] = [
        "场景 → 受控工具计划（来自 knowledge.pipeline.tool_plan 实时授权计算；按“已有订单上下文、"
        "通用履约 fulfillment=''”展示，实际运行按真实订单 / policy / 履约收窄）："
    ]
    try:
        for scene in scenes_mod.SCENES:
            # 传入一个“已有订单”的占位上下文，让需订单的只读工具（查单/物流/退款查询）也能展示授权结果；
            # 需要人工确认的工具仍会被后端拒绝，并如实列在“需人工确认”里。
            plan = pipeline_mod.tool_plan(scene, order={"__plan_preview__": True}, fulfillment="")
            allowed: list[str] = []
            need_confirm: list[str] = []
            for item in plan:
                if not item.get("allowed") and item.get("reason") == "needs_human_confirmation":
                    need_confirm.append(str(item.get("tool")))
                    continue
                if not item.get("allowed"):
                    continue
                marks: list[str] = []
                if item.get("read_only"):
                    marks.append("只读")
                if item.get("needs_order"):
                    marks.append("需订单")
                if item.get("needs_human_confirmation"):
                    marks.append("需人工确认")
                desc = str(item.get("desc") or "").strip()
                tail = f"；{'/'.join(marks)}" if marks else ""
                allowed.append(f"{item.get('tool')}（{desc}{tail}）")
            label = scenes_mod.SCENE_LABELS.get(scene, scene)
            line = f"• {label}（{scene}）：" + ("、".join(allowed) if allowed else "无可用工具")
            if need_confirm:
                line += " ｜ 需人工确认后才可用：" + "、".join(need_confirm)
            lines.append(line)
        legacy_names = [
            name for name, spec in pipeline_mod.TOOL_SPECS.items()
            if spec.get("requires_fulfillment")
        ]
        if legacy_names:
            lines.append(
                "旧兼容工具（仅 legacy_digital_card 履约开放，通用实物/食品/电器不开放）："
                + "、".join(legacy_names)
            )
        lines.append(
            "说明：以上假设已有订单上下文且无 policy 覆盖；未列出的工具在当前场景/履约下不可用；"
            "实际运行还会按 policy / 真实订单 / 履约 / 人工确认状态实时收窄，越权调用会被拒绝并记审计。"
        )
    except Exception as exc:  # noqa: BLE001
        lines.append(f"tool_plan 计算失败：{type(exc).__name__}: {exc}")
    return "\n".join(lines)


def _guard_rules_text() -> str:
    try:
        from knowledge import output_guard as guard_mod

        names = [key for key, _ in guard_mod.FORBIDDEN_PATTERNS]
        labels = [GUARD_RULE_CN.get(key, key) for key in names]
        forbidden = "、".join(labels)
    except Exception as exc:  # noqa: BLE001
        forbidden = f"（读取内置规则失败：{type(exc).__name__}: {exc}）"
    return (
        "内置禁词/违规承诺（只读，来自 knowledge.output_guard）：" + forbidden + "。\n"
        "另含：价格幻觉（回复中的金额必须能在本轮上下文/已审核知识/工具结果中找到依据）、"
        "空回复/重复/超长/第三人称执行报告/内部工具与规则泄露/AI 身份不否认；"
        "校验失败按重试次数安全重试，仍失败则安全模板或转人工，不发送原候选。"
    )


def _dspin(lo: float, hi: float, step: float, decimals: int = 2, suffix: str = "") -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(lo, hi)
    sb.setSingleStep(step)
    sb.setDecimals(decimals)
    if suffix:
        sb.setSuffix(suffix)
    sb.setMinimumHeight(36)
    sb.setMaximumWidth(180)
    return sb


def _ispin(lo: int, hi: int, suffix: str = "") -> QSpinBox:
    sb = QSpinBox()
    sb.setRange(lo, hi)
    if suffix:
        sb.setSuffix(suffix)
    sb.setMinimumHeight(36)
    sb.setMaximumWidth(180)
    return sb


class StageCard(QFrame):
    """单个旧兼容 stage 的卡片：标题 + 模式选择 + 模板编辑（对象名/信号保持旧行为）"""

    def __init__(self, stage_key: str, name: str, desc: str,
                 auto_hint: str, default_template: str) -> None:
        super().__init__()
        self.stage_key = stage_key
        self.default_template = default_template

        self.setFrameShape(QFrame.StyledPanel)
        self.setObjectName("stageCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        # 标题
        head = QHBoxLayout()
        title = QLabel(name)
        title.setProperty("role", "cardTitle")
        head.addWidget(title)
        head.addStretch()
        head.addWidget(hint_label(desc, wrap=False))
        layout.addLayout(head)

        # 模式选择
        mode_box = QHBoxLayout()
        self.rb_auto = QRadioButton("智能(LLM)")
        self.rb_template = QRadioButton("自定义模板")
        bg = QButtonGroup(self)
        bg.addButton(self.rb_auto)
        bg.addButton(self.rb_template)
        mode_box.addWidget(self.rb_auto)
        mode_box.addWidget(self.rb_template)
        mode_box.addStretch()
        self.btn_use_default = QPushButton("使用默认模板")
        self.btn_use_default.clicked.connect(self._fill_default)
        mode_box.addWidget(self.btn_use_default)
        layout.addLayout(mode_box)

        self.lbl_hint = hint_label(auto_hint)
        layout.addWidget(self.lbl_hint)

        # 模板编辑
        self.te_template = QTextEdit()
        self.te_template.setPlaceholderText(
            "旧兼容自定义模板。可用占位符（{xxx}）见上方说明。\n"
            "切换到「智能」模式时此模板被忽略。"
        )
        self.te_template.setMinimumHeight(110)
        self.te_template.setProperty("mono", "true")
        layout.addWidget(self.te_template)

        # 联动：选 auto 时模板灰显
        self.rb_auto.toggled.connect(
            lambda checked: self.te_template.setEnabled(not checked)
        )

    def set_data(self, mode: str, template: str) -> None:
        if mode == "template":
            self.rb_template.setChecked(True)
            self.te_template.setEnabled(True)
        else:
            self.rb_auto.setChecked(True)
            self.te_template.setEnabled(False)
        self.te_template.setPlainText(template or "")

    def get_data(self) -> tuple[str, str]:
        mode = "template" if self.rb_template.isChecked() else "auto"
        template = self.te_template.toPlainText().strip()
        return mode, template

    def _fill_default(self) -> None:
        self.te_template.setPlainText(self.default_template)
        self.rb_template.setChecked(True)
        self.te_template.setEnabled(True)


class StageReplyPage(QWidget):
    def __init__(self, main_window) -> None:
        super().__init__()
        self.main_window = main_window
        self.cards: dict[str, StageCard] = {}
        self._build_ui()
        self._load()

    # ---------------- UI ----------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(10)

        outer.addWidget(page_title("阶段与工作流策略"))
        outer.addWidget(subtitle_label(
            "通用电商工作流（示例品类：花椒 / 面包 / 电器）：统一事件 → 快通道 → 动态边界 + 场景路由 → "
            "商品/品类 RAG → LLM + 受控工具 → 输出校验 → 发送回执 → 转人工摘要/工单。"
            "旧版 5 个 stage 模板仅作「旧兼容」保留。"
        ))

        # 操作按钮（保存/重载同时作用于工作流配置与旧 stage 配置；预览仅用于旧模板）
        bar = QHBoxLayout()
        self.btn_save = QPushButton("💾 保存全部")
        self.btn_reset = QPushButton("↺ 重新载入")
        self.btn_preview = QPushButton("👀 预览渲染")
        self.btn_save.setProperty("variant", "primary")
        self.btn_preview.setProperty("variant", "accent")
        bar.addWidget(self.btn_save)
        bar.addWidget(self.btn_reset)
        bar.addWidget(self.btn_preview)
        bar.addStretch()
        outer.addLayout(bar)

        self.btn_save.clicked.connect(self._save_all)
        self.btn_reset.clicked.connect(self._load)
        self.btn_preview.clicked.connect(self._preview)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("stageTabs")
        self.tabs.addTab(self._build_workflow_tab(), "通用工作流（v2）")
        self.tabs.addTab(self._build_legacy_tab(), "旧版阶段模板（旧兼容）")
        outer.addWidget(self.tabs, 1)
        enforce_button_heights(self)

    def _build_workflow_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("workflowScroll")
        inner = QWidget()
        inner.setObjectName("workflowTab")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(4, 8, 8, 8)
        lay.setSpacing(12)

        # 只读链路可视化
        g_flow = QGroupBox("工作流链路（只读）")
        f_flow = QVBoxLayout(g_flow)
        self.flow_label = QLabel(_flow_text())
        self.flow_label.setProperty("role", "codeHint")
        self.flow_label.setWordWrap(True)
        f_flow.addWidget(self.flow_label)
        lay.addWidget(g_flow)

        # 一、快通道 / 营业时间 / 夜间模式
        g_fast = QGroupBox("快通道 · 营业时间 · 夜间模式（workflow.fastlane_* / business_* / night_* / off_hours_*）")
        self.g_fast = g_fast
        f_fast = QFormLayout(g_fast)
        self.cb_fastlane_enabled = QCheckBox("启用快通道（营业时间/夜间模式/已审核 FAQ/关键词精确匹配；命中仍过 policy 与输出校验）")
        self.sp_fastlane_min_score = _dspin(0.0, 1.0, 0.05, 2)
        self.sp_fastlane_min_score.setToolTip("快通道最低匹配分（0–1，默认 0.85）：低于该分数不直接回复，转入场景路由")
        self.cb_business_hours_enabled = QCheckBox("启用营业时间（非工作时段按下方动作处理）")
        self.le_biz_start = QLineEdit()
        self.le_biz_start.setPlaceholderText("HH:MM，如 09:00")
        self.le_biz_end = QLineEdit()
        self.le_biz_end.setPlaceholderText("HH:MM，如 22:00")
        self.le_biz_start.setMaximumWidth(120)
        self.le_biz_end.setMaximumWidth(120)
        self.le_biz_tz = QLineEdit()
        self.le_biz_tz.setPlaceholderText("IANA 时区，如 Asia/Shanghai")
        biz_row = QHBoxLayout()
        biz_row.addWidget(QLabel("工作时段："))
        biz_row.addWidget(self.le_biz_start)
        biz_row.addWidget(QLabel("至"))
        biz_row.addWidget(self.le_biz_end)
        biz_row.addStretch()
        self.cb_night_mode_enabled = QCheckBox("启用夜间模式（夜间时段按下方动作处理）")
        self.le_night_start = QLineEdit()
        self.le_night_start.setPlaceholderText("HH:MM，如 22:00")
        self.le_night_end = QLineEdit()
        self.le_night_end.setPlaceholderText("HH:MM，如 08:00")
        self.le_night_start.setMaximumWidth(120)
        self.le_night_end.setMaximumWidth(120)
        night_row = QHBoxLayout()
        night_row.addWidget(QLabel("夜间时段："))
        night_row.addWidget(self.le_night_start)
        night_row.addWidget(QLabel("至"))
        night_row.addWidget(self.le_night_end)
        night_row.addStretch()
        self.cb_off_hours_action = QComboBox()
        self.cb_off_hours_action.setMinimumHeight(36)
        for value, text in OFF_HOURS_ACTIONS:
            self.cb_off_hours_action.addItem(text, value)
        self.le_off_hours_reply = QLineEdit()
        self.le_off_hours_reply.setPlaceholderText("非工作时段 / 夜间模式回复文案（off_hours_action=reply 时必填）")
        f_fast.addRow("快通道开关", self.cb_fastlane_enabled)
        f_fast.addRow("快通道最低分", self.sp_fastlane_min_score)
        f_fast.addRow("营业时间开关", self.cb_business_hours_enabled)
        f_fast.addRow("工作时段", biz_row)
        f_fast.addRow("营业时区", self.le_biz_tz)
        f_fast.addRow("夜间模式开关", self.cb_night_mode_enabled)
        f_fast.addRow("夜间时段", night_row)
        f_fast.addRow("非工作时段动作", self.cb_off_hours_action)
        f_fast.addRow("非工作时段文案", self.le_off_hours_reply)
        lay.addWidget(g_fast)

        # 二、边界仲裁 / 低置信 / 连续未解决
        g_route = QGroupBox("动态边界仲裁 · 低置信 · 连续未解决（workflow.arbiter_* / low_confidence_* / unresolved_*）")
        f_route = QFormLayout(g_route)
        self.cb_arbiter_llm = QCheckBox("启用 LLM 动态边界 arbiter（无 Key 或失败时自动确定性 fallback；硬底线 policy 永不被覆盖）")
        self.sp_arbiter_timeout = _dspin(1.0, 60.0, 1.0, 1, " 秒")
        self.sp_low_conf = _dspin(0.0, 1.0, 0.05, 2)
        self.cb_low_conf_action = QComboBox()
        self.cb_low_conf_action.setMinimumHeight(36)
        for value, text in LOW_CONF_ACTIONS:
            self.cb_low_conf_action.addItem(text, value)
        self.sp_unresolved = _ispin(1, 10, " 轮")
        f_route.addRow("arbiter 开关", self.cb_arbiter_llm)
        f_route.addRow("arbiter 超时", self.sp_arbiter_timeout)
        f_route.addRow("低置信阈值", self.sp_low_conf)
        f_route.addRow("低置信动作", self.cb_low_conf_action)
        f_route.addRow("连续未解决阈值", self.sp_unresolved)
        lay.addWidget(g_route)

        # 三、输出校验
        g_guard = QGroupBox("输出校验（workflow.output_guard_enabled / reply_max_len / llm_max_retries）")
        f_guard = QFormLayout(g_guard)
        self.cb_output_guard = QCheckBox("启用输出校验（禁词 · 价格幻觉 · 长度 · 重复 · 第三人称 · 内部泄露；发送前强制）")
        self.sp_reply_max_len = _ispin(20, 2000, " 字")
        self.sp_retries = _ispin(0, 2, " 次")
        self.lbl_guard_rules = QLabel(_guard_rules_text())
        self.lbl_guard_rules.setProperty("role", "codeHint")
        self.lbl_guard_rules.setWordWrap(True)
        f_guard.addRow("校验开关", self.cb_output_guard)
        f_guard.addRow("最大长度", self.sp_reply_max_len)
        f_guard.addRow("安全重试次数", self.sp_retries)
        f_guard.addRow("内置禁词/规则", self.lbl_guard_rules)
        lay.addWidget(g_guard)

        # 四、转人工 / 工单 / 飞书 / 本地记录
        g_hand = QGroupBox("转人工 · 工单 · 飞书 · 本地记录（workflow.handoff_*）")
        f_hand = QFormLayout(g_hand)
        self.cb_handoff_ticket = QCheckBox("启用转人工工单（workflow.handoff_ticket_enabled）")
        self.cb_handoff_feishu = QCheckBox("启用飞书通知（workflow.handoff_feishu_enabled；需在「飞书」页配置 webhook）")
        self.lbl_feishu_state = hint_label("飞书 webhook 状态：读取中…")
        self.lbl_local_record = QLabel(
            "本地记录：转人工统一生成摘要 + 槽位，写入本地 handoff 表 handoff_ticket 并在 action_log 留痕；"
            "飞书未配置或发送失败不影响本地工单。"
        )
        self.lbl_local_record.setProperty("role", "codeHint")
        self.lbl_local_record.setWordWrap(True)
        f_hand.addRow("工单开关", self.cb_handoff_ticket)
        f_hand.addRow("飞书通知", self.cb_handoff_feishu)
        f_hand.addRow("飞书状态", self.lbl_feishu_state)
        f_hand.addRow("本地记录", self.lbl_local_record)
        lay.addWidget(g_hand)

        # 五、只读 pipeline / 工具计划摘要
        g_plan = QGroupBox("场景 → 受控工具计划（只读，来自真实后端）")
        f_plan = QVBoxLayout(g_plan)
        self.plan_label = QLabel(build_plan_summary())
        self.plan_label.setProperty("role", "codeHint")
        self.plan_label.setWordWrap(True)
        f_plan.addWidget(self.plan_label)
        lay.addWidget(g_plan)

        lay.addStretch()
        scroll.setWidget(inner)
        return scroll

    def _build_legacy_tab(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(4, 8, 8, 8)
        v.setSpacing(8)

        v.addWidget(hint_label(
            "旧兼容：以下 5 个 stage 卡片的模式/模板写入旧 stage_config 表，旧对话流程仍可读取；"
            "通用工作流 v2 不再依赖它们。合法占位符见下方说明。"
        ))
        # 只展示旧版模板渲染器认识的占位符名（描述文案属于旧兼容细节，不在此复述）
        ph_names = "  ".join("{" + k + "}" for k in TEMPLATE_PLACEHOLDERS)
        ph_label = QLabel("旧兼容模板可用占位符（由旧版渲染器替换）：" + ph_names)
        ph_label.setProperty("role", "codeHint")
        ph_label.setWordWrap(True)
        v.addWidget(ph_label)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("stageScroll")
        inner = QWidget()
        inner.setObjectName("stageCards")
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        for stage_key, name, ddesc, auto_hint, default_tpl in STAGES:
            card = StageCard(stage_key, name, ddesc, auto_hint, default_tpl)
            self.cards[stage_key] = card
            layout.addWidget(card)
        layout.addStretch()
        scroll.setWidget(inner)
        v.addWidget(scroll, 1)
        return page

    # ---------------- 数据：旧 stage_config ----------------
    def _load(self) -> None:
        try:
            all_cfg = store_mod.get().all_stage_configs()
        except Exception as exc:  # noqa: BLE001
            all_cfg = {}
            logger.warning("[GUI] 读取阶段配置失败: {}", exc)
        for stage_key, card in self.cards.items():
            cfg = all_cfg.get(stage_key) or {}
            card.set_data(
                mode=cfg.get("mode") or "auto",
                template=cfg.get("template") or "",
            )
        self._load_workflow()
        logger.info("[GUI] 阶段与工作流配置已载入")

    # ---------------- 数据：workflow.* ----------------
    def _load_workflow(self) -> None:
        g = settings_mod.get
        self.cb_fastlane_enabled.setChecked(settings_mod.get_bool("workflow.fastlane_enabled", True))
        self.sp_fastlane_min_score.setValue(settings_mod.get_float("workflow.fastlane_min_score", 0.85))
        self.cb_business_hours_enabled.setChecked(settings_mod.get_bool("workflow.business_hours_enabled", False))
        self.le_biz_start.setText(g("workflow.business_hours_start", "09:00"))
        self.le_biz_end.setText(g("workflow.business_hours_end", "22:00"))
        self.le_biz_tz.setText(g("workflow.business_tz", "Asia/Shanghai"))
        self.cb_night_mode_enabled.setChecked(settings_mod.get_bool("workflow.night_mode_enabled", False))
        self.le_night_start.setText(g("workflow.night_start", "22:00"))
        self.le_night_end.setText(g("workflow.night_end", "08:00"))
        self._select_combo(self.cb_off_hours_action, g("workflow.off_hours_action", "reply") or "reply")
        self.le_off_hours_reply.setText(g("workflow.off_hours_reply", ""))
        self.cb_arbiter_llm.setChecked(settings_mod.get_bool("workflow.arbiter_llm_enabled", True))
        self.sp_arbiter_timeout.setValue(settings_mod.get_float("workflow.arbiter_timeout_s", 8.0))
        self.sp_low_conf.setValue(settings_mod.get_float("workflow.low_confidence_threshold", 0.35))
        self._select_combo(self.cb_low_conf_action, g("workflow.low_confidence_action", "clarify") or "clarify")
        self.sp_unresolved.setValue(settings_mod.get_int("workflow.unresolved_threshold", 2))
        self.cb_output_guard.setChecked(settings_mod.get_bool("workflow.output_guard_enabled", True))
        self.sp_reply_max_len.setValue(settings_mod.get_int("workflow.reply_max_len", 120))
        self.sp_retries.setValue(settings_mod.get_int("workflow.llm_max_retries", 1))
        self.cb_handoff_ticket.setChecked(settings_mod.get_bool("workflow.handoff_ticket_enabled", True))
        self.cb_handoff_feishu.setChecked(settings_mod.get_bool("workflow.handoff_feishu_enabled", True))
        # 只展示是否已配置，不回显 webhook 本身
        hook = ""
        try:
            hook = str(settings_mod.get("workflow.handoff_webhook", "") or "")
            if not hook:
                hook = str(settings_mod.get("notify.feishu_webhook", "") or "")
        except Exception:  # noqa: BLE001
            hook = ""
        self.lbl_feishu_state.setText(
            "飞书 webhook 状态：已配置（不回显；可在「飞书」页维护）" if hook.strip()
            else "飞书 webhook 状态：未配置（转人工只写本地工单，不推送飞书）"
        )

    @staticmethod
    def _select_combo(combo: QComboBox, value: str) -> None:
        idx = combo.findData(str(value))
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _collect_workflow(self) -> dict[str, str]:
        """校验并规范化工作流配置；非法抛 ValueError（中文可读错误，含字段名）。"""
        errors: list[str] = []

        def _hhmm(field: str, raw: str, required: bool = True) -> str:
            norm = _norm_hhmm(raw)
            if norm is None:
                if not required and not str(raw or "").strip():
                    return ""
                errors.append(f"{field} 需为 HH:MM（00:00–23:59），收到：{raw!r}")
                return ""
            return norm

        biz_start = _hhmm("营业开始时间 workflow.business_hours_start", self.le_biz_start.text())
        biz_end = _hhmm("营业结束时间 workflow.business_hours_end", self.le_biz_end.text())
        night_start = _hhmm("夜间开始时间 workflow.night_start", self.le_night_start.text())
        night_end = _hhmm("夜间结束时间 workflow.night_end", self.le_night_end.text())
        tz = ""
        try:
            tz = validate_timezone(self.le_biz_tz.text())
        except ValueError as exc:
            errors.append(str(exc))

        off_action = str(self.cb_off_hours_action.currentData() or "reply")
        if off_action not in ("reply", "handoff"):
            errors.append(f"非工作时段动作 workflow.off_hours_action 无效：{off_action!r}")
            off_action = "reply"
        off_reply = self.le_off_hours_reply.toPlainText().strip() if hasattr(self.le_off_hours_reply, "toPlainText") else self.le_off_hours_reply.text().strip()
        off_hours_active = self.cb_business_hours_enabled.isChecked() or self.cb_night_mode_enabled.isChecked()
        if off_hours_active and off_action == "reply" and not off_reply:
            errors.append("已启用营业时间/夜间模式且动作为 reply 时，非工作时段文案 workflow.off_hours_reply 不能为空")

        low_action = str(self.cb_low_conf_action.currentData() or "clarify")
        if low_action not in ("clarify", "handoff"):
            errors.append(f"低置信动作 workflow.low_confidence_action 无效：{low_action!r}")
            low_action = "clarify"

        if errors:
            raise ValueError("；\n".join(errors))

        return {
            "workflow.fastlane_enabled": "true" if self.cb_fastlane_enabled.isChecked() else "false",
            "workflow.fastlane_min_score": f"{self.sp_fastlane_min_score.value():.2f}",
            "workflow.business_hours_enabled": "true" if self.cb_business_hours_enabled.isChecked() else "false",
            "workflow.business_hours_start": biz_start,
            "workflow.business_hours_end": biz_end,
            "workflow.business_tz": tz,
            "workflow.night_mode_enabled": "true" if self.cb_night_mode_enabled.isChecked() else "false",
            "workflow.night_start": night_start,
            "workflow.night_end": night_end,
            "workflow.off_hours_action": off_action,
            "workflow.off_hours_reply": off_reply,
            "workflow.arbiter_llm_enabled": "true" if self.cb_arbiter_llm.isChecked() else "false",
            "workflow.arbiter_timeout_s": f"{self.sp_arbiter_timeout.value():.1f}",
            "workflow.low_confidence_threshold": f"{self.sp_low_conf.value():.2f}",
            "workflow.low_confidence_action": low_action,
            "workflow.unresolved_threshold": str(int(self.sp_unresolved.value())),
            "workflow.output_guard_enabled": "true" if self.cb_output_guard.isChecked() else "false",
            "workflow.reply_max_len": str(int(self.sp_reply_max_len.value())),
            "workflow.llm_max_retries": str(int(self.sp_retries.value())),
            "workflow.handoff_ticket_enabled": "true" if self.cb_handoff_ticket.isChecked() else "false",
            "workflow.handoff_feishu_enabled": "true" if self.cb_handoff_feishu.isChecked() else "false",
        }

    def _save_all(self) -> None:
        # 先校验工作流配置，再写任何东西（避免部分保存）
        try:
            wf_values = self._collect_workflow()
        except ValueError as exc:
            QMessageBox.warning(self, "校验未通过", str(exc))
            return
        stage_values: list[tuple[str, str, str | None]] = []
        for stage_key, card in self.cards.items():
            mode, tpl = card.get_data()
            if mode == "template" and not tpl:
                QMessageBox.warning(self, "校验", f"{stage_key} 选择了模板模式但模板为空")
                return
            stage_values.append((stage_key, mode, tpl if mode == "template" else None))

        s = store_mod.get()
        for stage_key, mode, tpl in stage_values:
            s.set_stage_config(stage_key, mode, tpl)
        for key, value in wf_values.items():
            settings_mod.set(key, value)
        QMessageBox.information(
            self, "已保存",
            "工作流配置与旧 stage 配置已写入 settings，新会话立即生效。",
        )
        logger.info("[GUI] 阶段与工作流配置已保存")

    def _preview(self) -> None:
        """预览旧兼容 stage 模板在示例 context 下的渲染结果（仅 template 模式有意义）。"""
        sample_ctx = {
            "latest_message": "你好，我想咨询一下商品",
            "order": {
                "orderSn": "240502123456",
                "orderStatusStr": "已发货",
                "orderGoodsList": {
                    "goodsId": "100000000001",
                    "skuId": "999",
                    "goodsName": "示例商品 A（花椒 500g）",
                },
            },
        }
        lines: list[str] = ["示例订单：示例商品 A / orderSn=240502123456（仅旧兼容模板预览）\n"]
        for stage_key, card in self.cards.items():
            mode, tpl = card.get_data()
            lines.append(f"--- {stage_key}  (mode={mode}) ---")
            if mode == "template":
                lines.append(render_template(tpl, sample_ctx))
            else:
                lines.append("(智能模式 - 实际由 LLM 实时生成,不在此处展示)")
            lines.append("")
        self._show_preview("\n".join(lines))

    def _show_preview(self, text: str) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox

        dlg = QDialog(self)
        dlg.setWindowTitle("渲染预览（旧兼容模板）")
        dlg.resize(680, 540)
        v = QVBoxLayout(dlg)
        out = QTextEdit()
        out.setObjectName("consoleOutput")
        out.setReadOnly(True)
        out.setPlainText(text)
        v.addWidget(out, 1)
        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btns.rejected.connect(dlg.reject)
        v.addWidget(btns)
        enforce_button_heights(dlg)
        dlg.exec()
