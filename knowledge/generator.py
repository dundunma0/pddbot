"""自动生成草稿（离线确定性 fallback 为主，LLM 可选仅做归纳/归并）

生成内容：
    1. corpus_intent 草稿（通用电商意图分类法，与商品无关）；
    2. corpus_entry 草稿：按“类别/商品 + 意图”聚类聊天配对，产出
       question_variants（多问法）+ answer_playbook（答复剧本：步骤/条件/槽位/
       允许工具/转人工条件/兜底文案/追问策略）+ keywords/negative_keywords；
    3. product_profile 草稿：商品属性库（attributes 每项 value/status/evidence/
       source_refs/confidence，未知留空）+ summary/selling_points/constraints；
    4. knowledge_gap：数据缺口（客户常问但无依据的事实）与答案冲突清单。

原则：
    - 机器生成一律 status='pending'，人工审核通过后才可注入；
    - 不得编造价格/库存/效果承诺/时效；无依据字段留空并记入 gap；
    - LLM 只在启用且可调用时做归纳/归并，产出必须通过依据校验，否则沿用确定性结果。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from core import store as store_mod
from core.store import _to_key_list, normalize_category_key

from . import corpus as corpus_mod
from . import policy as policy_mod
from .sanitize import clean_text, is_noise, mask_pii

# ---------------------------------------------------------------------
# legacy 数字履约专用意图（仅显式 legacy 场景/旧兼容测试使用）
# 默认 seed 不会写入；只有 fulfillment=legacy_digital_card 或显式 include_legacy 时才启用。
LEGACY_INTENT_LIBRARY: dict[str, dict[str, Any]] = {
    "redeem_guide": {
        "name": "如何核销/获取资料",
        "keywords": ["怎么核销", "怎么获取", "怎么领取", "如何获取", "如何核销", "怎么用卡", "卡密怎么", "怎么兑换", "怎么发卡密"],
        "negative_keywords": ["退款", "退货", "发票", "赔付"],
        "priority": 6,
        "slots": ["card_code"],
        "allowed_tools": ["send_text", "send_card_code_guide"],
        "followup_strategy": "客户未发卡券码时，请客户把卡券码发到本窗口并引导核销；未核销不得发网盘。",
    },
    "availability": {
        "name": "有没有某课程/商品",
        "keywords": ["有没有", "有卖", "有吗", "有货吗", "有木有", "卖不卖", "有没有卖", "有课程", "有资料"],
        "negative_keywords": [],
        "priority": 4,
        "slots": ["goods_name"],
        "allowed_tools": ["send_text"],
        "followup_strategy": "未明确商品名称时先追问客户具体要哪一门课程/资料，不要假设。",
    },
    "pan_type": {
        "name": "网盘类型",
        "keywords": ["网盘", "百度网盘", "夸克网盘", "阿里云盘", "迅雷网盘", "什么盘", "哪个盘"],
        "negative_keywords": ["链接失效", "打不开"],
        "priority": 3,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "只答网盘名称，不贴链接；以商品档案/已审核语料为准。",
    },
    "size": {
        "name": "资料大小",
        "keywords": ["多大", "多少g", "多少G", "几g", "几G", "体积", "大小", "占空间", "几个g"],
        "negative_keywords": [],
        "priority": 3,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "只按商品档案/已审核语料答，没有依据就说以页面为准或转人工。",
    },
    "format": {
        "name": "文件格式",
        "keywords": ["格式", "什么格式", "mp4", "pdf", "压缩包", "用什么看", "怎么播放"],
        "negative_keywords": ["播放不了", "看不了"],
        "priority": 3,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "只按商品档案/已审核语料答，不编造格式。",
    },
    "subtitle": {
        "name": "字幕",
        "keywords": ["字幕", "中文字幕", "英文字幕", "有字幕", "有没有字幕"],
        "negative_keywords": [],
        "priority": 3,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "有依据才答，没有依据如实说明或转人工。",
    },
    "content": {
        "name": "内容目录",
        "keywords": ["包含什么", "有哪些内容", "目录", "多少集", "几集", "讲什么", "内容", "有哪些", "多少节"],
        "negative_keywords": [],
        "priority": 2,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "按商品档案 content/contents 事实回答；不存在则如实说明。",
    },
    "delivery": {
        "name": "发货/交付方式",
        "keywords": ["怎么发货", "发货", "自动发货", "多久发货", "怎么发", "交付"],
        "negative_keywords": ["链接失效", "打不开", "下载不了", "没收到", "退款"],
        "priority": 3,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "说明自动发货/核销后发网盘；不承诺具体到账时效。",
    },
    "usage": {
        "name": "观看/使用方式",
        "keywords": ["怎么看", "如何观看", "怎么观看", "怎么下载", "如何下载", "怎么学", "使用"],
        "negative_keywords": ["打不开", "下载不了", "看不了"],
        "priority": 2,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "只说明资料内已有说明；无依据不承诺有效期。",
    },
}

# 通用电商客服意图分类法（品类无关；不含任何网盘/课程/卡券默认意图）
INTENT_LIBRARY: dict[str, dict[str, Any]] = {
    "after_sales": {
        "name": "售后/退款/退换",
        "keywords": ["退款", "退货", "换货", "售后", "补偿", "赔付", "退钱", "退单"],
        "negative_keywords": [],
        "priority": 1,
        "slots": [],
        "allowed_tools": ["escalate_to_human"],
        "followup_strategy": "一律转人工处理，不得承诺退款/赔付。",
        "escalate": True,
    },
    "price": {
        "name": "价格/优惠/改价",
        "keywords": ["多少钱", "价格", "便宜", "优惠", "折扣", "改价", "议价", "打折"],
        "negative_keywords": [],
        "priority": 1,
        "slots": [],
        "allowed_tools": ["escalate_to_human"],
        "followup_strategy": "价格以商品页面为准，不改价不承诺优惠；改价/议价转人工。",
        "escalate": True,
    },
    "invoice": {
        "name": "发票",
        "keywords": ["发票", "开票", "开发票"],
        "negative_keywords": [],
        "priority": 1,
        "slots": [],
        "allowed_tools": ["escalate_to_human"],
        "followup_strategy": "发票相关转人工处理。",
        "escalate": True,
    },
    "other": {
        "name": "其他咨询",
        "keywords": [],
        "negative_keywords": [],
        "priority": 0,
        "slots": [],
        "allowed_tools": ["send_text"],
        "followup_strategy": "先确认客户具体要咨询的商品/问题，再按已审核口径作答。",
    },
}

# 通用电商意图（品类无关；target_attr 指向可扩展的属性 key，不写死全局属性白名单）
_GENERIC_INTENTS: dict[str, dict[str, Any]] = {
    "origin": {"name": "产地/来源", "keywords": ["产地", "哪里产", "哪里的", "原产", "产自", "哪儿产"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的产地事实回答，没有依据不编造。", "target_attr": "origin"},
    "ingredients": {"name": "配料/成分", "keywords": ["配料", "配料表", "成分", "含什么", "添加", "添加剂"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "配料以包装标签/已审核商品知识为准，没有依据时如实说明或转人工。", "target_attr": "ingredients"},
    "shelf_life": {"name": "保质期/有效期", "keywords": ["保质期", "能放多久", "有效期", "生产日期", "什么时候生产", "能存多久"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的保质期/生产日期事实回答，不承诺。", "target_attr": "shelf_life"},
    "storage": {"name": "储存方式", "keywords": ["怎么保存", "怎么储存", "冷藏", "冷冻", "保存方法", "储存方式", "阴凉"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的储存方式回答，没有依据不编造。", "target_attr": "storage"},
    "allergens": {"name": "过敏原/特殊人群", "keywords": ["过敏", "过敏原", "含不含", "含有", "坚果", "花生", "牛奶", "鸡蛋", "麸质", "孕妇", "怀孕", "哺乳", "糖尿", "忌口"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "过敏原/特殊人群必须以包装标签与已审核商品知识为准，没有依据转人工，不做保证。", "target_attr": "allergens"},
    "flavor": {"name": "口感/风味/麻度", "keywords": ["麻度", "多麻", "够麻", "香不香", "口感", "味道", "风味", "香气", "好吃吗", "软不软"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的风味/口感事实回答，不夸大。", "target_attr": "flavor"},
    "power": {"name": "功率/耗电", "keywords": ["功率多大", "功率多少", "多少瓦", "功率", "瓦数", "耗电", "几千瓦"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的功率参数回答，没有依据不编造。", "target_attr": "power"},
    "voltage": {"name": "电压", "keywords": ["电压多少", "电压多大", "电压", "几伏", "220v", "110v", "220伏"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的电压参数回答，不保证适配；不确定转人工。", "target_attr": "voltage"},
    "installation": {"name": "安装", "keywords": ["怎么安装", "安装尺寸", "上门安装", "怎么装", "安装", "开孔", "打孔"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "安装方式/费用/时效以已审核规则与商品知识为准，不承诺；不确定转人工。", "target_attr": "installation"},
    "warranty": {"name": "保修/质保", "keywords": ["保修多久", "保修期多久", "保修期", "保修", "质保", "三包", "包修", "维修"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "保修政策只按已审核商品知识/规则回答，不承诺时效与费用。", "target_attr": "warranty"},
    "material": {"name": "材质", "keywords": ["材质", "什么材质", "面料", "材料", "用料"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的材质事实回答，没有依据不编造。", "target_attr": "material"},
    "spec": {"name": "规格/尺寸/净含量", "keywords": ["规格", "净含量", "多重", "多少克", "多少斤", "尺寸", "多大尺寸", "几件"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的规格参数回答，没有依据不编造。", "target_attr": "spec"},
    "compatibility": {"name": "适配/兼容", "keywords": ["适配", "兼容", "通用吗", "能不能用", "适用", "匹配"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的适配/兼容参数回答，不确定转人工，不做保证。", "target_attr": "compatibility"},
    "max_load": {"name": "承重", "keywords": ["能承受多重", "承受多重", "承重", "能承受", "载重", "能放多少"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识中的承重参数回答，不夸大。", "target_attr": "max_load"},
    "production_date": {"name": "生产日期", "keywords": ["生产日期", "哪天生产", "什么时候产的", "批次"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "只按商品知识/包装标签事实回答，不编造日期。", "target_attr": "production_date"},
    "delivery_time": {"name": "发货/到货时效", "keywords": ["多久发货", "几天到", "什么时候到", "发货时效", "多久能到"], "priority": 2, "slots": [], "allowed_tools": ["send_text"], "followup_strategy": "时效只按已审核规则/商品知识说明，不承诺具体到货时间。", "target_attr": "delivery_time"},
}
_LEGACY_TARGET_ATTR = {
    "size": "size", "format": "format", "subtitle": "subtitle", "pan_type": "pan_type",
    "delivery": "deliver_method", "content": "contents", "usage": "usage",
}
INTENT_LIBRARY.update(_GENERIC_INTENTS)
ALL_INTENTS: dict[str, dict[str, Any]] = {**INTENT_LIBRARY, **LEGACY_INTENT_LIBRARY}
for _k, _v in ALL_INTENTS.items():
    _v.setdefault("target_attr", _LEGACY_TARGET_ATTR.get(_k, ""))

# 意图 → 商品属性名（通用：从意图库数据读取；night 旧 key 兼容）
_INTENT_ATTR: dict[str, str] = {
    k: str(v.get("target_attr") or "") for k, v in ALL_INTENTS.items()
}
CANONICAL_ATTRS = (
    "deliver_method", "pan_type", "format", "size", "subtitle", "language",
    "audience", "contents", "usage", "compatibility", "version",
)
from .category_packs import (
    ATTR_LABELS as _ATTR_LABELS, BOUNDARY_TOPICS, CATEGORY_PACKS,
    schema_for as _schema_for,
)
_PAN_NAMES = ("百度网盘", "夸克网盘", "阿里云盘", "迅雷网盘", "123云盘")

# 客户常问但必须“有依据才答”的事实类问题（用于生成 gap 清单）
_FACT_GAP_RE: list[tuple[re.Pattern[str], str, re.Pattern[str]]] = [
    (re.compile(r"多大|多少g|几g|体积|占多大|占空间", re.I), "size", re.compile(r"\d")),
    (re.compile(r"多少集|几集|多少节|几节|多少讲|多少课"), "contents", re.compile(r"\d")),
    (re.compile(r"多少钱|价格|几块|多少元|怎么卖"), "price", re.compile(r"\d")),
    (re.compile(r"多久|时效|几天|什么时候到|发货时间|多长时间"), "delivery_time", re.compile(r"\d|小时|天|分钟|马上|立即|即发|秒发")),
    (re.compile(r"库存|有货|现货"), "stock", re.compile(r"有货|库存|现货|有\b|能拍|可以拍")),
]
_TOPIC_RE = re.compile(
    r"(?:有没有|有卖|有|想要|要买|请问有?|求)([\u4e00-\u9fa5A-Za-z0-9]{1,8}?)(?:的)?(?:课程|资料|视频|教程|课)"
)
_TOPIC_STOP = {"什么", "没有", "这", "那", "相关", "其它", "其他", "哪些", "啥", "别的", "这个", "那个", "一门", "课程", "资料", "视频", "教程", "课"}
_PROMISE_RE = re.compile(r"保证|百分百|100%|绝对|包过|稳过|一定能|必定|一定可以|无效果退款")

_STEP_SPLIT_RE = re.compile(r"[\n。；;]+|(?<=\d)[、.．](?=\D)")


def _get_store(store: Any = None) -> Any:
    return store if store is not None else store_mod.get()


def seed_intent_library(
    store: Any = None, *, status: str = "pending",
    include_legacy: bool | None = None,
) -> dict[str, Any]:
    """把通用意图分类法写入 corpus_intent 草稿（幂等；默认 pending 待审核）。

    默认只写通用多品类意图；legacy 数字卡券/网盘意图仅在
    ``include_legacy=True``，或店铺设置显式声明 legacy 数字履约时写入。
    """
    s = _get_store(store)
    if include_legacy is None:
        try:
            include_legacy = (
                str(s.get_setting("knowledge.fulfillment") or "").strip()
                == "legacy_digital_card"
            )
        except Exception:
            include_legacy = False
    items = dict(INTENT_LIBRARY)
    if include_legacy:
        items.update(LEGACY_INTENT_LIBRARY)
    created = duplicates = 0
    for key, d in items.items():
        _, is_new = s.insert_corpus_intent({
            "intent_key": key,
            "name": d["name"],
            "category_key": "",
            "description": d.get("followup_strategy") or d["name"],
            "examples": [],
            "keywords": d.get("keywords") or [],
            "negative_keywords": d.get("negative_keywords") or [],
            "priority": int(d.get("priority") or 0),
            "status": status,
            "source": "intent_library",
            "source_refs": ["builtin:intent_library"],
            "confidence": 0.5,
        })
        if is_new:
            created += 1
        else:
            duplicates += 1
    return {
        "created": created, "duplicates": duplicates, "total": len(items),
        "legacy_included": bool(include_legacy),
    }


def guess_intent(text: str) -> str:
    """确定性启发式意图（用于聚类；正式分类优先用已审核 corpus_intent）。"""
    t = str(text or "").strip()
    if not t:
        return "other"
    best_key = "other"
    best_score = 0.0
    for key, d in ALL_INTENTS.items():
        if key == "other":
            continue
        negs = d.get("negative_keywords") or []
        if any(n and n in t for n in negs):
            continue
        score = 0.0
        for kw in d.get("keywords") or []:
            if kw and kw.lower() in t.lower():
                score += 3.0 + min(len(kw), 6) * 0.1
        if score > best_score:
            best_score = score
            best_key = key
    return best_key


def _guess_topic(question: str) -> str:
    """从问句里抽取候选商品名（bootstrap；仅供生成草稿聚类，不用于运行时检索）。"""
    q = str(question or "")
    for m in _TOPIC_RE.finditer(q):
        t = m.group(1).strip()
        if len(t) >= 2 and t not in _TOPIC_STOP:
            return t
    return ""


def _guess_pack(question: str) -> str:
    """按内置品类数据包关键词识别可选品类键（花椒/面包/电器等；仅生成草稿聚类用）。"""
    q = str(question or "")
    for pack_key, pack in CATEGORY_PACKS.items():
        if any(str(k) in q for k in (pack.get("keywords") or []) + [pack_key]):
            return pack_key
    return ""


def _extract_keywords(question: str, answer: str, terms: list[str]) -> list[str]:
    out: list[str] = []
    src = f"{question}\n{answer}"
    for t in terms:
        t = str(t or "").strip()
        if t and t in src and t not in out:
            out.append(t)
    # 问句里的 2~4 字中文片段/英文数字词（去停用）
    for tok in re.findall(r"[\u4e00-\u9fa5]{2,4}|[A-Za-z][A-Za-z0-9]{1,12}", question or ""):
        if tok in ("什么", "怎么", "有没有", "请问", "一下", "这个", "那个", "可以", "多少"):
            continue
        if tok not in out:
            out.append(tok)
        if len(out) >= 10:
            break
    return out[:10]


_MASKED_CLAUSE_RE = re.compile(r"\[[^\[\]]*已隐藏\]|\[已隐藏\]")


def strip_masked_clauses(text: str) -> str:
    """去掉问法中夹带的已脱敏占位片段（如手机号/地址），保留业务问题本身。"""
    t = str(text or "").strip()
    if not t or not _MASKED_CLAUSE_RE.search(t):
        return t
    clauses = re.split(r"([，,；;。？！?!])", t)
    out: list[str] = []
    for i in range(0, len(clauses), 2):
        part = clauses[i]
        sep = clauses[i + 1] if i + 1 < len(clauses) else ""
        if _MASKED_CLAUSE_RE.search(part):
            # 形如「我的手机号 [手机号已隐藏]」整段去掉
            continue
        out.append(part + sep)
    res = "".join(out).strip("，,；; ")
    return res or t


def _split_steps(answer: str) -> list[str]:
    steps: list[str] = []
    for part in _STEP_SPLIT_RE.split(answer or ""):
        p = part.strip(" \t-•·")
        if p and len(p) >= 2 and p not in steps:
            steps.append(p[:120])
        if len(steps) >= 6:
            break
    if not steps and (answer or "").strip():
        steps = [(answer or "").strip()[:120]]
    return steps


def _default_llm_call(prompt: str) -> str:
    """可选 LLM 调用：仅当 settings 配置了 api_key 时可用。"""
    from core import settings as settings_mod

    api_key = settings_mod.get("llm.api_key", "")
    if not api_key:
        raise RuntimeError("llm.api_key 未配置，使用离线 fallback")
    from llm.client import get_chat_model

    resp = get_chat_model(temperature=0.1, max_tokens=600).invoke(prompt)
    content = getattr(resp, "content", resp)
    return content if isinstance(content, str) else str(content)


def _call_llm_json(llm_callable: Callable[[str], str] | None, prompt: str) -> dict[str, Any] | None:
    fn = llm_callable or _default_llm_call
    raw = fn(prompt)
    if not isinstance(raw, str):
        return None
    txt = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, re.S)
    if m:
        txt = m.group(1)
    else:
        i, j = txt.find("{"), txt.rfind("}")
        if i >= 0 and j > i:
            txt = txt[i:j + 1]
    try:
        obj = json.loads(txt)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _facts_grounded(new_text: str, source_text: str) -> bool:
    """LLM 产出的事实校验：不出现原文没有的数字/价格/时效/承诺。"""
    nt = str(new_text or "")
    if not nt.strip() or len(nt) > 400:
        return False
    src = str(source_text or "")
    nums_new = set(re.findall(r"\d+(?:\.\d+)?", nt))
    nums_src = set(re.findall(r"\d+(?:\.\d+)?", src))
    if not nums_new.issubset(nums_src):
        return False
    for m in _PROMISE_RE.finditer(nt):
        if m.group(0) not in src:
            return False
    for kw in ("元", "块钱", "折", "包邮", "库存", "现货", "小时", "分钟", "天内", "到账"):
        if kw in nt and kw not in src:
            return False
    return True


def _confidence_clamp(v: float) -> float:
    return round(max(0.2, min(0.95, float(v))), 2)


def _build_entry_playbook(
    intent_key: str,
    answer: str,
    *,
    category_key: str,
    product_key: str,
    policy_rules: list[str],
    policy_category: str,
) -> dict[str, Any]:
    idef = ALL_INTENTS.get(intent_key) or ALL_INTENTS["other"]
    conditions: list[str] = []
    if product_key:
        conditions.append(f"已识别商品 {product_key}" + (f"（类别 {category_key}）" if category_key else ""))
    elif category_key:
        conditions.append(f"已识别类别 {category_key}（未细分到具体商品）")
    else:
        conditions.append("未识别到具体商品类别时的全店通用口径")
    negative: list[str] = ["客户明确询问的是其它商品/类别时不得套用本口径"]
    if intent_key == "availability":
        negative.append("客户尚未说明具体商品名称时，不要假设是某一门课程")
    escalate: list[str] = []
    if idef.get("escalate"):
        escalate.append("涉及退款/改价/发票/赔付/投诉等 → 必须 escalate_to_human，不得自行承诺")
    if policy_category in ("escalate", "review", "block") or policy_rules:
        escalate.append("命中边界规则(" + ",".join(policy_rules[:4]) + ") → 转人工处理，不自动承诺")
    if intent_key in LEGACY_INTENT_LIBRARY and re.search(
        r"网盘|链接|资料|提取码|卡密|卡券|激活码|http", answer or "",
    ):
        escalate.append("未核销索要网盘/资料链接 → 仅引导客户发卡券码核销，严禁发链接/全文")
        negative.append("订单未核销时不得给出网盘链接/分享全文/提取码")
    tools = list(idef.get("allowed_tools") or ["send_text"])
    if escalate and "escalate_to_human" not in tools:
        tools.append("escalate_to_human")
    return {
        "answer": (answer or "").strip()[:1000],
        "steps": _split_steps(answer),
        "conditions": conditions,
        "negative_conditions": negative,
        "slots": list(idef.get("slots") or []),
        "allowed_tools": [t for t in tools if t in policy_mod.ALL_TOOLS],
        "escalate_conditions": escalate,
        "fallback_text": "如客户情况与上述口径不一致，请转人工客服处理。",
        "followup_strategy": str(idef.get("followup_strategy") or ""),
    }


def _llm_refine_entry(
    llm_callable: Callable[[str], str] | None,
    *,
    question: str,
    answer: str,
    variants: list[str],
    keywords: list[str],
) -> tuple[dict[str, Any] | None, bool]:
    """返回 (refinement, used)。refinement 仅含通过依据校验的字段。"""
    prompt = (
        "你是电商客服知识归纳助手。只允许归纳/改写，不得新增原文没有的事实、数字、价格、时效、承诺。\n"
        f"客户问题: {question}\n客服答复: {answer}\n"
        "输出 JSON: {\"question_variants\":[...最多5条], \"keywords\":[...最多8个], \"answer\":\"整理后的答复(必须保留原意与原数字)\"}"
    )
    try:
        obj = _call_llm_json(llm_callable, prompt)
    except Exception:
        return None, False
    if not obj:
        return None, False
    src = f"{question}\n{answer}"
    refined: dict[str, Any] = {}
    used = False
    new_variants = [str(v).strip() for v in (obj.get("question_variants") or []) if str(v).strip()]
    if new_variants:
        merged = list(variants)
        for v in new_variants:
            if len(v) <= 60 and v not in merged and _facts_grounded(v, src):
                merged.append(v)
        if len(merged) > len(variants):
            refined["question_variants"] = merged[:5]
            used = True
    new_kw = [str(k).strip() for k in (obj.get("keywords") or []) if str(k).strip()]
    if new_kw:
        merged_kw = list(keywords)
        for k in new_kw:
            if len(k) <= 20 and k in src and k not in merged_kw:
                merged_kw.append(k)
        if len(merged_kw) > len(keywords):
            refined["keywords"] = merged_kw[:10]
            used = True
    new_answer = obj.get("answer")
    if isinstance(new_answer, str) and new_answer.strip():
        na = clean_text(new_answer)
        if na and na != answer and _facts_grounded(na, src):
            refined["answer"] = na
            used = True
    return (refined or None), used


def _add_gap(s: Any, item: dict[str, Any]) -> bool:
    try:
        _, created = s.insert_knowledge_gap(item)
        return created
    except Exception:
        return False


def generate_corpus_drafts(
    store: Any = None,
    *,
    use_llm: bool = False,
    llm_callable: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """从 knowledge_pair 聚类生成语料条目草稿（pending）+ 意图草稿 + 缺口/冲突清单。"""
    s = _get_store(store)
    intents_created = intents_dup = 0
    try:
        seed = seed_intent_library(s, status="pending")
        intents_created, intents_dup = seed["created"], seed["duplicates"]
    except Exception:
        pass
    pairs = s.list_knowledge_pairs(limit=5000)
    result = {
        "ok": True,
        "pairs_total": len(pairs),
        "clusters": 0,
        "entries_created": 0,
        "entries_duplicates": 0,
        "intents_created": intents_created,
        "intents_duplicates": intents_dup,
        "skipped_risky": 0,
        "skipped_noise": 0,
        "llm_used": 0,
        "llm_failed": 0,
        "gaps_created": 0,
        "conflicts_created": 0,
    }
    clusters: dict[tuple[str, str, str], dict[str, Any]] = {}
    for p in pairs:
        q = strip_masked_clauses(mask_pii(clean_text(p.get("question") or "")))
        a = mask_pii(clean_text(p.get("answer") or ""))
        if not q or not a or is_noise(a):
            result["skipped_noise"] += 1
            continue
        pol = policy_mod.evaluate(q + "\n" + a)
        if pol["category"] == "block":
            result["skipped_risky"] += 1
            continue
        det = corpus_mod.detect_product_context(q, store=s, include_pending=True)
        if det.get("identified") and not det.get("ambiguous"):
            ck = normalize_category_key(det.get("category_key"))
            pk = str(det.get("product_key") or "")
        else:
            ck, pk = "", ""
        intent_key = guess_intent(q)
        key = (ck, pk, intent_key)
        c = clusters.setdefault(key, {
            "category_key": ck, "product_key": pk, "intent_key": intent_key,
            "questions": [], "answers": [], "pair_ids": [], "risk_flags": [],
            "policy_rules": [], "policy_category": "allow", "det_confidence": 0.0,
            "terms": [],
        })
        if q not in c["questions"]:
            c["questions"].append(q)
        c["answers"].append((p.get("id"), a))
        c["pair_ids"].append(int(p.get("id") or 0))
        for f in _to_key_list(p.get("risk_flags")):
            if f not in c["risk_flags"]:
                c["risk_flags"].append(f)
        for r in pol["matched_rules"]:
            if r not in c["policy_rules"]:
                c["policy_rules"].append(r)
        if policy_mod.CATEGORY_ORDER.get(pol["category"], 0) > policy_mod.CATEGORY_ORDER.get(c["policy_category"], 0):
            c["policy_category"] = pol["category"]
        if det.get("identified"):
            c["det_confidence"] = max(c["det_confidence"], float(det.get("confidence") or 0.0))
            for b in det.get("basis") or []:
                if ":" in b:
                    c["terms"].append(b.split(":", 1)[1])
        # 记录问句里检索到的商品词以便关键词
        t = _guess_topic(q)
        if t and t not in c["terms"]:
            c["terms"].append(t)

    result["clusters"] = len(clusters)
    for (ck, pk, intent_key), c in clusters.items():
        questions = c["questions"][:5]
        # 归并答案：按规范化文本计数
        ans_count: dict[str, int] = {}
        ans_first: dict[str, str] = {}
        for _pid, a in c["answers"]:
            norm_a = re.sub(r"\s+", " ", a).strip()
            ans_count[norm_a] = ans_count.get(norm_a, 0) + 1
            ans_first.setdefault(norm_a, a)
        distinct = list(ans_count.keys())
        conflict = len(distinct) > 1
        primary_norm = sorted(distinct, key=lambda x: (-ans_count[x], distinct.index(x)))[0]
        primary_answer = ans_first[primary_norm]
        variants = list(questions)
        keywords = _extract_keywords(questions[0], primary_answer, c["terms"])
        playbook = _build_entry_playbook(
            intent_key, primary_answer,
            category_key=ck, product_key=pk,
            policy_rules=c["policy_rules"], policy_category=c["policy_category"],
        )
        risk_flags = list(dict.fromkeys(
            list(c["risk_flags"]) + [f"policy:{r}" for r in c["policy_rules"]]
            + (["intent:" + intent_key] if intent_key != "other" else [])
            + (["conflict"] if conflict else [])
        ))
        confidence = 0.5 + 0.08 * min(len(c["answers"]), 3) + 0.12 * c["det_confidence"]
        if conflict:
            confidence -= 0.15
        if c["policy_category"] in ("escalate", "review"):
            confidence -= 0.08
        source = "auto:fallback"
        llm_used = False
        if use_llm:
            refined, used = _llm_refine_entry(
                llm_callable, question=questions[0], answer=primary_answer,
                variants=variants, keywords=keywords,
            )
            if used and refined:
                variants = refined.get("question_variants") or variants
                keywords = refined.get("keywords") or keywords
                if refined.get("answer"):
                    playbook = _build_entry_playbook(
                        intent_key, refined["answer"], category_key=ck, product_key=pk,
                        policy_rules=c["policy_rules"], policy_category=c["policy_category"],
                    )
                source = "auto:llm+fallback"
                llm_used = True
                confidence += 0.05
            elif refined is None:
                result["llm_failed"] += 1
        if llm_used:
            result["llm_used"] += 1

        item = {
            "category_key": ck,
            "product_key": pk,
            "intent_key": intent_key,
            "question_variants": variants[:5],
            "answer_playbook": playbook,
            "keywords": keywords,
            "negative_keywords": list((ALL_INTENTS.get(intent_key) or {}).get("negative_keywords") or []),
            "priority": int((ALL_INTENTS.get(intent_key) or {}).get("priority") or 0),
            "version": 1,
            "confidence": _confidence_clamp(confidence),
            "source": source,
            "source_refs": [f"pair:{pid}" for pid in c["pair_ids"]],
            "risk_flags": risk_flags,
            "status": "pending",
        }
        try:
            _eid, created = s.insert_corpus_entry(item)
        except Exception:
            created = False
        if created:
            result["entries_created"] += 1
        else:
            result["entries_duplicates"] += 1

        # 冲突清单
        if conflict:
            if _add_gap(s, {
                "kind": "conflict", "topic": f"{intent_key}",
                "question": variants[0], "category_key": ck, "product_key": pk,
                "intent_key": intent_key,
                "detail": "同一问题/意图存在多个不同答复，需人工确认统一口径后再审核通过",
                "evidence": [a[:80] for a in distinct[:4]],
                "source_refs": [f"pair:{pid}" for pid in c["pair_ids"]],
                "severity": "high",
            }):
                result["conflicts_created"] += 1

        # 事实缺口：客户问事实类问题，但答复缺少可核实数字/依据
        for q in variants[:2]:
            for rx, topic, evidence_rx in _FACT_GAP_RE:
                if rx.search(q) and not evidence_rx.search(primary_answer):
                    if _add_gap(s, {
                        "kind": "gap", "topic": topic, "question": q,
                        "category_key": ck, "product_key": pk, "intent_key": intent_key,
                        "detail": f"客户常问「{_ATTR_LABELS.get(_INTENT_ATTR.get(intent_key, ''), topic)}」，"
                                  "现有答复缺少可核实依据，需人工补充商品资料，不得编造",
                        "evidence": [primary_answer[:80]],
                        "source_refs": [f"pair:{pid}" for pid in c["pair_ids"]],
                        "severity": "medium",
                    }):
                        result["gaps_created"] += 1
                    break
        if c["policy_category"] in ("escalate", "review") and intent_key in ("after_sales", "price", "invoice"):
            if _add_gap(s, {
                "kind": "gap", "topic": f"policy_sensitive:{intent_key}",
                "question": variants[0], "category_key": ck, "product_key": pk,
                "intent_key": intent_key,
                "detail": "涉及退款/改价/赔付/发票等敏感承诺，人工审核前不得自动发送；须确认话术仅转人工",
                "evidence": [primary_answer[:80]],
                "source_refs": [f"pair:{pid}" for pid in c["pair_ids"]],
                "severity": "high",
            }):
                result["gaps_created"] += 1
    return result


def _empty_attributes(schema_keys: list[str] | None = None) -> dict[str, dict[str, Any]]:
    keys = list(schema_keys) if schema_keys else list(CANONICAL_ATTRS)
    return {
        name: {
            "value": "", "status": "unknown", "evidence": "",
            "source_refs": [], "confidence": 0.0,
        }
        for name in keys
    }


def _merge_attributes(existing: dict[str, Any], schema_keys: list[str] | None = None) -> dict[str, Any]:
    out = _empty_attributes(schema_keys)
    for k, v in (existing or {}).items():
        if isinstance(v, dict):
            out[str(k)] = {
                "value": str(v.get("value") or "").strip(),
                "status": str(v.get("status") or ("inferred" if v.get("value") else "unknown")),
                "evidence": str(v.get("evidence") or ""),
                "source_refs": _to_key_list(v.get("source_refs")),
                "confidence": float(v.get("confidence") or 0.0),
            }
    return out


def _fact_from_answer(intent_key: str, answer: str) -> str:
    a = clean_text(answer)
    if not a:
        return ""
    if intent_key == "pan_type":
        for pn in _PAN_NAMES:
            if pn in a:
                return pn
        first = _STEP_SPLIT_RE.split(a)[0].strip() if _STEP_SPLIT_RE.split(a) else a
        return first[:20] if "网盘" in first else ""
    target = str(_INTENT_ATTR.get(intent_key) or "")
    if not target:
        return ""
    # 非事实型答复（转人工/以包装/页面为准/咨询医生/无法确认）不得沉淀为商品属性
    if re.search(r"转人工|联系人工|人工客服|以包装|包装标签|以页面|页面为准|咨询医生|就医|无法|不确定|没有依据|暂时没有", a):
        return ""
    first = (_STEP_SPLIT_RE.split(a) or [a])[0].strip()
    first = re.sub(r"^(亲|亲亲|您好|你好)[，,！!~\s]*", "", first).strip()
    if not first:
        first = a
    if target in ("contents", "usage", "ingredients", "allergens", "installation", "warranty", "notes", "storage"):
        return first[:120]
    return first[:60]


def _ensure_category_draft(
    s: Any, key: str, ref: str, *, title: str | None = None,
    attribute_schema: list[dict] | None = None, aliases: list[str] | None = None,
    keywords: list[str] | None = None, description: str = "",
) -> bool:
    if not key:
        return False
    try:
        _, created = s.insert_product_category({
            "category_key": key,
            "name": title or key,
            "aliases": aliases if aliases is not None else [key],
            "keywords": keywords if keywords is not None else [key],
            "attribute_schema": list(attribute_schema or []),
            "description": description,
            "status": "pending",
            "source": "auto:draft",
            "source_refs": [ref],
            "confidence": 0.45,
        })
        return created
    except Exception:
        return False


def generate_product_drafts(
    store: Any = None,
    *,
    use_llm: bool = False,
    llm_callable: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """生成/补全商品知识草稿（pending）：属性带证据；不编造价格/库存/承诺。"""
    s = _get_store(store)
    result = {
        "ok": True,
        "profiles_created": 0,
        "profiles_updated": 0,
        "profiles_skipped_approved": 0,
        "categories_created": 0,
        "attributes_filled": 0,
        "selling_points_added": 0,
        "gaps_created": 0,
        "conflicts_created": 0,
        "llm_used": 0,
        "llm_failed": 0,
    }
    pairs = s.list_knowledge_pairs(limit=5000)
    # 生成商品属性只采用「已审核通过」的语料条目作为依据（未审核条目不作为事实依据）
    entries = s.list_corpus_entries(status="approved")

    # 1) 从聊天问句 topic 引导（无档案时 bootstrap）
    topic_pairs: dict[str, list[dict[str, Any]]] = {}
    for p in pairs:
        t = _guess_topic(p.get("question") or "") or _guess_pack(p.get("question") or "")
        if t:
            topic_pairs.setdefault(t, []).append(p)

    profiles = s.list_product_profiles()  # 全部状态
    by_key: dict[tuple[str, str], dict[str, Any]] = {
        (normalize_category_key(p.get("category_key")), str(p.get("product_key") or "")): p
        for p in profiles
    }
    existing_pks = {str(p.get("product_key") or "") for p in profiles}
    existing_titles = {str(p.get("title") or "") for p in profiles}

    for topic, plist in topic_pairs.items():
        if topic in existing_pks or topic in existing_titles:
            continue
        refs = [f"pair:{int(p.get('id') or 0)}" for p in plist]
        pack = CATEGORY_PACKS.get(topic) or {}
        cat_schema = [dict(x) for x in (pack.get("attribute_schema") or [])] or None
        cat_aliases = list(pack.get("aliases") or []) + [topic]
        cat_keywords = list(pack.get("keywords") or []) + [topic]
        # 已有商品档案（如 catalog_item 迁移出的草稿）标题/别名含该 topic → 关联到同一档案
        attached: dict[str, Any] | None = None
        for p in profiles:
            title = str(p.get("title") or "")
            if (
                topic in title
                or topic in [str(x) for x in (p.get("aliases") or [])]
                or topic in [str(x) for x in (p.get("keywords") or [])]
            ):
                attached = p
                break
        if attached is not None:
            if _ensure_category_draft(s, topic, refs[0] if refs else "pairs", title=topic,
                                      attribute_schema=cat_schema, aliases=cat_aliases,
                                      keywords=cat_keywords, description=str(pack.get("description") or "")):
                result["categories_created"] += 1
            if str(attached.get("status") or "pending") != "approved":
                ck = normalize_category_key(attached.get("category_key")) or topic
                kws = list(attached.get("keywords") or [])
                als = list(attached.get("aliases") or [])
                if topic not in kws:
                    kws.append(topic)
                if topic not in als:
                    als.append(topic)
                try:
                    s.update_product_profile(int(attached["id"]), {
                        "category_key": ck, "keywords": kws, "aliases": als,
                    })
                    attached["category_key"] = ck
                    attached["keywords"] = kws
                    attached["aliases"] = als
                    result["profiles_updated"] += 1
                except Exception:
                    pass
            continue
        if _ensure_category_draft(s, topic, refs[0] if refs else "pairs",
                                  title=str(pack.get("title") or topic),
                                  attribute_schema=cat_schema, aliases=cat_aliases,
                                  keywords=cat_keywords, description=str(pack.get("description") or "")):
            result["categories_created"] += 1
        schema = cat_schema or _schema_for(topic, None, "")
        attrs = _empty_attributes([x["key"] for x in schema if x.get("key")])
        base_constraints = [
            "未出现依据的价格/库存/时效/效果承诺一律留空，不得编造",
            "不确定的商品事实如实说明以页面为准或转人工，不得编造",
        ]
        item = {
            "product_key": topic,
            "category_key": topic,
            "title": str(pack.get("title") or topic),
            "aliases": list(pack.get("aliases") or []),
            "keywords": cat_keywords,
            "summary": f"「{topic}」商品知识草稿：由聊天问句聚类生成，属性待补充审核。",
            "selling_points": [],
            "attributes": attrs,
            "constraints": base_constraints,
            "related_resources": [],
            "source": "auto:topic:pairs",
            "source_refs": refs[:20],
            "confidence": 0.45,
            "risk_flags": [],
            "status": "pending",
            "version": 1,
        }
        try:
            pid, created = s.insert_product_profile(item)
        except Exception:
            continue
        if created:
            result["profiles_created"] += 1
            item["id"] = pid
            profiles.append(item)
            by_key[(topic, topic)] = {**item, "id": pid}

    # 2) 用语料条目答复中的事实补全 pending 档案属性
    def _entries_for_profile(prof: dict[str, Any]) -> list[dict[str, Any]]:
        ck = normalize_category_key(prof.get("category_key"))
        pk = str(prof.get("product_key") or "")
        out: list[dict[str, Any]] = []
        for e in entries:
            ec = normalize_category_key(e.get("category_key"))
            ep = str(e.get("product_key") or "")
            if ep and ep == pk:
                out.append(e)
            elif not ep and ec and ec == ck and (not pk):
                out.append(e)
            elif not ep and ec and ec == ck and ep == "" and pk:
                # 类别级条目也适用于该类别下商品（但避免把 store 通用当专属）
                if ec != "":
                    out.append(e)
        return out

    # 记录每个 profile 的客户常问意图（用于 gap）
    asked_intents: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for p in pairs:
        q = p.get("question") or ""
        det = corpus_mod.detect_product_context(q, store=s, include_pending=True)
        if not det.get("identified") or det.get("ambiguous"):
            continue
        k = (normalize_category_key(det.get("category_key")), str(det.get("product_key") or ""))
        if k in by_key:
            asked_intents.setdefault(k, []).append((guess_intent(q), q))

    for key, prof in list(by_key.items()):
        status = prof.get("status") or "pending"
        if status == "approved":
            result["profiles_skipped_approved"] += 1
            continue
        _cat_rec = s.get_product_category(normalize_category_key(prof.get("category_key")))
        _attrs0 = prof.get("attributes") if isinstance(prof.get("attributes"), dict) else {}
        _fv = _attrs0.get("fulfillment") if isinstance(_attrs0.get("fulfillment"), dict) else {}
        _fulfillment = str(_fv.get("value") or "")
        _schema = _schema_for(normalize_category_key(prof.get("category_key")), _cat_rec, _fulfillment)
        _schema_keys = [x["key"] for x in _schema if x.get("key")]
        for _k in _attrs0:
            if _k not in _schema_keys:
                _schema_keys.append(str(_k))
        legacy_mode = (
            _fulfillment == "legacy_digital_card"
            or "pan_type" in _schema_keys or "deliver_method" in _schema_keys
        )
        attrs = _merge_attributes(prof.get("attributes"), _schema_keys)
        selling = list(prof.get("selling_points") or [])
        refs = list(prof.get("source_refs") or [])
        constraints = list(prof.get("constraints") or [])
        changed = False
        llm_used_here = False
        known_before = sum(1 for a in attrs.values() if a.get("value"))

        for e in _entries_for_profile(prof):
            intent_key = str(e.get("intent_key") or "") or guess_intent(
                " ".join(e.get("question_variants") or [])
            )
            attr = _INTENT_ATTR.get(intent_key)
            if not attr:
                continue
            pb = e.get("answer_playbook") or {}
            answer = str(pb.get("answer") or "") or "；".join(pb.get("steps") or [])
            val = _fact_from_answer(intent_key, answer)
            ref = f"corpus_entry:{int(e.get('id') or 0)}"
            if not val:
                continue
            cur = attrs.get(attr) or {"value": "", "status": "unknown", "evidence": "", "source_refs": [], "confidence": 0.0}
            if not cur.get("value"):
                cur = {
                    "value": val,
                    "status": "inferred",
                    "evidence": answer[:100],
                    "source_refs": [ref],
                    "confidence": round(min(0.85, 0.55 + 0.05 * float(e.get("confidence") or 0.0)), 2),
                }
                attrs[attr] = cur
                changed = True
                result["attributes_filled"] += 1
                label = _ATTR_LABELS.get(attr, attr)
                sp = f"{label}：{val}"
                if sp not in selling and len(selling) < 8:
                    selling.append(sp)
                    result["selling_points_added"] += 1
            elif _norm_val(cur.get("value")) != _norm_val(val):
                # 冲突：保留原值，标记 conflict，并写冲突 gap
                if cur.get("status") != "conflict":
                    results_refs = list(cur.get("source_refs") or [])
                    if ref not in results_refs:
                        results_refs.append(ref)
                    cur["status"] = "conflict"
                    cur["source_refs"] = results_refs
                    cur["evidence"] = (str(cur.get("evidence") or "") + f" ｜ 冲突证据: {answer[:60]}")[:180]
                    attrs[attr] = cur
                    changed = True
                    if _add_gap(s, {
                        "kind": "conflict",
                        "topic": attr,
                        "question": " ".join(e.get("question_variants") or [])[:80],
                        "category_key": key[0], "product_key": key[1],
                        "intent_key": intent_key,
                        "detail": f"商品属性「{_ATTR_LABELS.get(attr, attr)}」存在不同答复，需人工确认",
                        "evidence": [str(cur.get("value") or "")[:60], val[:60]],
                        "source_refs": results_refs + [ref],
                        "severity": "high",
                    }):
                        result["conflicts_created"] += 1
            if ref not in refs:
                refs.append(ref)

        # LLM 可选：只在摘要/要点做归纳，且全部值必须能在证据原文中找到
        if use_llm and attrs:
            evidence_text = "\n".join(
                str(a.get("evidence") or "") + " " + str(a.get("value") or "")
                for a in attrs.values() if isinstance(a, dict) and a.get("value")
            )
            prompt = (
                "根据以下已归纳的商品属性证据，写一句不超过60字的商品摘要（不得新增证据中没有的数字/承诺/价格/时效）。\n"
                f"商品名: {prof.get('title')}\n证据:\n{evidence_text[:1200]}\n"
                "输出 JSON: {\"summary\":\"...\"}"
            )
            try:
                obj = _call_llm_json(llm_callable, prompt)
                new_summary = (obj or {}).get("summary") if isinstance(obj, dict) else None
                if isinstance(new_summary, str) and new_summary.strip() and _facts_grounded(new_summary, evidence_text):
                    prof["summary"] = new_summary.strip()[:120]
                    llm_used_here = True
                    changed = True
                elif obj is None:
                    result["llm_failed"] += 1
            except Exception:
                result["llm_failed"] += 1
        if llm_used_here:
            result["llm_used"] += 1

        # 缺口：客户常问但档案属性仍无依据
        for intent_key, q in asked_intents.get(key, []):
            attr = _INTENT_ATTR.get(intent_key)
            if attr and not (attrs.get(attr) or {}).get("value"):
                if _add_gap(s, {
                    "kind": "gap", "topic": attr, "question": q,
                    "category_key": key[0], "product_key": key[1],
                    "intent_key": intent_key,
                    "detail": f"客户常问{_ATTR_LABELS.get(attr, attr)}，但商品档案该属性无依据，需人工补充",
                    "evidence": [], "source_refs": [f"profile:{prof.get('id')}"],
                    "severity": "medium",
                }):
                    result["gaps_created"] += 1
            elif intent_key in ("price", "after_sales", "invoice"):
                if _add_gap(s, {
                    "kind": "gap", "topic": f"policy_sensitive:{intent_key}", "question": q,
                    "category_key": key[0], "product_key": key[1],
                    "intent_key": intent_key,
                    "detail": "价格/售后/发票类问题属敏感承诺，商品档案不编造，需人工提供口径（通常仅转人工）",
                    "evidence": [], "source_refs": [f"profile:{prof.get('id')}"],
                    "severity": "medium",
                }):
                    result["gaps_created"] += 1

        attrs = _merge_attributes(attrs, _schema_keys)
        known_after = sum(1 for a in attrs.values() if a.get("value"))
        if known_after > known_before:
            changed = True
        if not changed:
            continue
        # 摘要/约束/置信度
        summary = str(prof.get("summary") or "")
        if not summary:
            facts = [
                f"{_ATTR_LABELS.get(k, k)}={v.get('value')}"
                for k, v in attrs.items() if isinstance(v, dict) and v.get("value")
            ]
            summary = (
                f"「{prof.get('title')}」商品知识草稿："
                + ("；".join(facts[:4]) if facts else "暂无有依据属性")
                + "（待人工审核；未出现依据的价格/库存/承诺未填写）。"
            )
        if legacy_mode and "未核销严禁发送网盘链接/分享全文/提取码" not in constraints:
            constraints.append("未核销严禁发送网盘链接/分享全文/提取码")
        if "未出现依据的价格/库存/时效/效果承诺一律留空，不得编造" not in constraints:
            constraints.append("未出现依据的价格/库存/时效/效果承诺一律留空，不得编造")
        generic_c = "不确定的商品事实如实说明以页面为准或转人工，不得编造"
        if (not legacy_mode) and generic_c not in constraints:
            constraints.append(generic_c)
        confidence = _confidence_clamp(
            float(prof.get("confidence") or 0.0) + 0.05 * min(known_after - known_before, 4)
        )
        fields = {
            "attributes": attrs,
            "selling_points": selling[:8],
            "summary": summary,
            "constraints": constraints,
            "source_refs": refs[:40],
            "confidence": confidence,
        }
        try:
            s.update_product_profile(int(prof["id"]), fields)
            result["profiles_updated"] += 1
        except Exception:
            continue
    return result


def _norm_val(v: Any) -> str:
    return re.sub(r"\s+", "", str(v or "")).lower()


def seed_category_packs(store: Any = None, *, status: str = "pending") -> dict[str, Any]:
    """导入可选内置品类样例包（花椒/面包/电器）的类别草稿 + 边界规则草稿（待审核）。"""
    s = _get_store(store)
    cats_created = cats_dup = rules_created = rules_dup = 0
    for pack_key, pack in CATEGORY_PACKS.items():
        _, c_new = s.insert_product_category({
            "category_key": pack_key,
            "name": pack.get("title") or pack_key,
            "aliases": list(pack.get("aliases") or []),
            "keywords": list(pack.get("keywords") or []),
            "attribute_schema": list(pack.get("attribute_schema") or []),
            "description": str(pack.get("description") or ""),
            "status": status,
            "source": "builtin:category_pack",
            "source_refs": [f"pack:{pack_key}"],
            "confidence": 0.6,
        })
        cats_created += 1 if c_new else 0
        cats_dup += 0 if c_new else 1
        for rule in pack.get("policy_rules") or []:
            item = dict(rule)
            item.update({
                "scope": "category", "category_key": pack_key,
                "risk": {"allow": "none", "review": "medium", "escalate": "high", "block": "critical"}[
                    str(rule.get("action") or "escalate")
                ],
                "priority": 10, "status": status,
                "source": f"builtin:category_pack:{pack_key}",
                "source_refs": [f"pack:{pack_key}"],
                "confidence": 0.7, "version": 1,
            })
            try:
                _, r_new = s.insert_policy_rule(item)
                rules_created += 1 if r_new else 0
                rules_dup += 0 if r_new else 1
            except Exception:
                continue
    return {
        "ok": True, "categories_created": cats_created, "categories_duplicates": cats_dup,
        "rules_created": rules_created, "rules_duplicates": rules_dup,
    }


def generate_policy_drafts(store: Any = None) -> dict[str, Any]:
    """从聊天配对识别边界触发对话 → 待审核品类/店铺 policy_rule 草稿 + 边界缺口。"""
    s = _get_store(store)
    result = {"ok": True, "rules_created": 0, "rules_duplicates": 0, "gaps_created": 0}
    pairs = s.list_knowledge_pairs(limit=5000)
    for p in pairs:
        q = strip_masked_clauses(mask_pii(clean_text(p.get("question") or "")))
        a = mask_pii(clean_text(p.get("answer") or ""))
        if not q or not a:
            continue
        det = corpus_mod.detect_product_context(q, store=s, include_pending=True)
        ck = normalize_category_key(det.get("category_key")) if det.get("identified") and not det.get("ambiguous") else ""
        pk = str(det.get("product_key") or "") if ck else ""
        for topic in BOUNDARY_TOPICS:
            kws = [k for k in topic.get("keywords") or [] if k in q]
            if not kws:
                continue
            rule_id = f"learned_{topic['topic']}_{ck or 'shop'}"
            item = {
                "rule_id": rule_id, "title": f"{ck or '店铺'}·{topic['title']}（从聊天学习）",
                "scope": "category" if ck else "shop",
                "category_key": ck, "product_key": "",
                "fulfillment": "", "trigger_mode": "keyword",
                "patterns": list(topic.get("keywords") or []),
                "action": topic.get("action") or "escalate",
                "risk": {"escalate": "high", "block": "critical", "review": "medium", "allow": "none"}.get(
                    topic.get("action") or "escalate", "high"
                ),
                "reason": topic.get("reason") or "",
                "reply": topic.get("reply") or "亲，这个问题需要人工客服为您核实处理，已帮您转接，请稍等～",
                "priority": 5, "status": "pending", "source": "auto:pairs",
                "source_refs": [f"pair:{int(p.get('id') or 0)}"],
                "evidence": [a[:80]], "confidence": 0.55, "version": 1,
            }
            try:
                _, created = s.insert_policy_rule(item)
            except Exception:
                continue
            if created:
                result["rules_created"] += 1
            else:
                result["rules_duplicates"] += 1
            if _add_gap(s, {
                "kind": "gap", "topic": f"boundary:{topic['topic']}",
                "question": q, "category_key": ck, "product_key": pk,
                "intent_key": "",
                "detail": f"聊天中出现「{topic['title']}」边界场景，已生成规则草稿({rule_id})待人工审核；"
                          "请同时核对商品知识/标签依据是否齐全",
                "evidence": [a[:80]], "source_refs": [f"pair:{int(p.get('id') or 0)}"],
                "severity": "medium",
            }):
                result["gaps_created"] += 1
    return result


def generate_all_drafts(
    store: Any = None,
    *,
    use_llm: bool = False,
    llm_callable: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """先补全商品草稿，再生成语料条目草稿（顺序保证类别识别可用）。"""
    s = _get_store(store)
    products = generate_product_drafts(s, use_llm=use_llm, llm_callable=llm_callable)
    corpus = generate_corpus_drafts(s, use_llm=use_llm, llm_callable=llm_callable)
    policy = generate_policy_drafts(s)
    # 语料生成后再补一次商品属性（吸收新语料中的事实）
    products2 = generate_product_drafts(s, use_llm=False, llm_callable=None)
    return {"ok": True, "products": products, "corpus": corpus, "policy": policy, "products_followup": products2}


__all__ = [
    "CANONICAL_ATTRS",
    "ALL_INTENTS",
    "LEGACY_INTENT_LIBRARY",
    "INTENT_LIBRARY",
    "generate_all_drafts",
    "generate_corpus_drafts",
    "generate_policy_drafts",
    "generate_product_drafts",
    "guess_intent",
    "seed_category_packs",
    "seed_intent_library",
    "strip_masked_clauses",
]
