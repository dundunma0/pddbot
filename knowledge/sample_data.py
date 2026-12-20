"""内置测试样例：测试商品、测试问答、测试会话。

所有内容仅用于本地模拟/流程验证，统一写入 ``data_origin='test'``，不会进入真实客户
回复链路（真实链路只读取 ``load=1 & data_origin='real'``）。样例商品键以 ``TEST-`` 开头，
且 source 固定为 ``builtin:test_sample``，重复安装幂等；不会覆盖同名真实商品（除非它本身
就是本模块安装的样例）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from core import store as store_mod
from core.store import normalize_category_key
from .category_packs import CATEGORY_PACKS

SAMPLE_SOURCE = "builtin:test_sample"
SAMPLE_ORIGIN = "test"
_CHAT_EXPORT_DIR = "test_samples"
REAL_ACCOUNT_SOURCE_PREFIXES = ("platform_account:", "pdd_account:", "platform_sync:")


def _attr(value: str, evidence: str = "测试样例（非真实商品）") -> dict[str, Any]:
    return {
        "value": value,
        "status": "verified",
        "evidence": evidence,
        "source_refs": ["builtin:test_sample"],
        "confidence": 0.95,
    }


def _attrs(**kwargs: str) -> dict[str, dict[str, Any]]:
    return {k: _attr(str(v)) for k, v in kwargs.items()}


def _platform_meta(**kwargs: str) -> dict[str, dict[str, Any]]:
    """模拟商家后台/平台商品快照字段。status=reference：仅展示，不注入 LLM 事实。"""
    return {
        k: {
            "value": str(v),
            "status": "reference",
            "evidence": "模拟平台商品快照（测试标签；非登录账号实时抓取）",
            "source_refs": ["builtin:test_sample:platform_snapshot"],
            "confidence": 0.99,
        }
        for k, v in kwargs.items()
    }


def product_can_be_real(item: dict[str, Any] | None) -> bool:
    """只有登录账号/平台同步来的商品才允许“真实”标签。

    示例数据（source=builtin:test_sample、TEST- 前缀、risk_flags=test_sample）永远不允许；
    平台账号同步约定 source 以 ``platform_account:`` / ``pdd_account:`` / ``platform_sync:`` 开头。
    """
    if not isinstance(item, dict):
        return False
    src = str(item.get("source") or "").strip().lower()
    pk = str(item.get("product_key") or "").strip()
    flags = [str(x).lower() for x in (item.get("risk_flags") or [])]
    if src.startswith(SAMPLE_SOURCE) or pk.startswith("TEST-") or "test_sample" in flags:
        return False
    return any(src.startswith(pref) for pref in REAL_ACCOUNT_SOURCE_PREFIXES)


SAMPLE_PRODUCTS: list[dict[str, Any]] = [
    {
        "product_key": "TEST-HJ-HANYUAN-250",
        "category_key": "花椒",
        "title": "汉源红花椒 250g 特级红花椒 香辛料调味",
        "aliases": ["汉源红花椒", "汉源花椒", "特级红花椒"],
        "keywords": ["汉源", "红花椒", "香辛料", "调味"],
        "summary": "测试农产品样例：四川汉源红花椒，麻香浓郁，适合炒菜、炖肉和火锅调味。",
        "selling_points": ["四川汉源产地", "麻香浓郁", "250g 小袋装"],
        "attributes": _attrs(
            origin="四川汉源",
            ingredients="红花椒",
            spec="250g/袋",
            net_content="250g",
            shelf_life="12 个月（未开封）",
            storage="密封后置于阴凉干燥处，避免受潮",
            flavor="麻香浓郁、香气突出",
            package="独立袋装",
            notes="平台页面与包装标签为准",
        ) | _platform_meta(
            platform_goods_id="880120250001",
            shop_name="山野优选测试店（示例）",
            price="39.9",
            group_price="29.9",
            stock="520",
            sold="1.2万+",
            sku_specs="250g/袋；500g/2袋",
            shipping="48小时内发货（模拟）",
            rating="4.9",
        ),
        "constraints": ["测试数据，不代表真实商品", "未核实的价格、库存、时效、效果不得编造"],
    },
    {
        "product_key": "TEST-HJ-QINGJIAO-200",
        "category_key": "花椒",
        "title": "青花椒 200g 鲜麻清香 凉拌蘸料专用",
        "aliases": ["青花椒", "青麻椒", "鲜麻青花椒"],
        "keywords": ["青花椒", "青麻椒", "清麻", "凉拌", "蘸料"],
        "summary": "测试农产品样例：四川雅安青花椒，清香麻味更突出，适合凉拌和蘸料。",
        "selling_points": ["清香麻味", "适合凉拌蘸料", "200g 小袋装"],
        "attributes": _attrs(
            origin="四川雅安",
            ingredients="青花椒",
            spec="200g/袋",
            net_content="200g",
            shelf_life="10 个月（未开封）",
            storage="密封后冷藏保存，开封后尽快使用，避免串味",
            flavor="清香麻味突出、适合凉拌蘸料",
            package="独立袋装",
            notes="平台页面与包装标签为准",
        ) | _platform_meta(
            platform_goods_id="880120200002",
            shop_name="山野优选测试店（示例）",
            price="32.9",
            group_price="24.9",
            stock="360",
            sold="8600+",
            sku_specs="200g/袋；400g/2袋",
            shipping="48小时内发货（模拟）",
            rating="4.8",
        ),
        "constraints": ["测试数据，不代表真实商品", "未核实的价格、库存、时效、效果不得编造"],
    },
    {
        "product_key": "TEST-BREAD-TOAST-400",
        "category_key": "面包",
        "title": "全麦吐司面包 400g 早餐切片 整箱装",
        "aliases": ["全麦吐司", "全麦面包", "切片吐司"],
        "keywords": ["全麦", "吐司", "早餐", "烘焙"],
        "summary": "测试烘焙样例：全麦吐司面包，400g 袋装，适合早餐和轻食搭配。",
        "selling_points": ["全麦配方", "早餐搭配", "400g 袋装"],
        "attributes": _attrs(
            brand="测试烘焙",
            ingredients="全麦粉、水、酵母、食用盐",
            allergens="含小麦（麸质）；可能含微量坚果，具体以包装标签为准",
            shelf_life="7 天（常温未开封）",
            storage="阴凉干燥处密封保存，避免阳光直射，开封后尽快食用",
            spec="400g/袋",
            net_content="400g",
            production_date="以包装标注为准",
            flavor="麦香柔软，适合切片食用",
            notes="平台页面与包装标签为准",
        ) | _platform_meta(
            platform_goods_id="880140400003",
            shop_name="山野优选测试店（示例）",
            price="19.9",
            group_price="15.9",
            stock="210",
            sold="4300+",
            sku_specs="400g/袋；800g/2袋",
            shipping="48小时内发货（模拟）",
            rating="4.8",
        ),
        "constraints": ["测试数据，不代表真实商品", "过敏原与特殊人群问题需转人工/以包装标签为准"],
    },
    {
        "product_key": "TEST-AIRFRYER-45L",
        "category_key": "电器",
        "title": "家用空气炸锅 4.5L 大容量 无油多功能",
        "aliases": ["空气炸锅", "4.5L炸锅", "家用空气炸锅"],
        "keywords": ["空气炸锅", "4.5L", "炸篮", "无油"],
        "summary": "测试家电样例：4.5L 家用空气炸锅，适合家庭日常烹饪演示。",
        "selling_points": ["4.5L 容量", "1500W 功率", "不粘涂层炸篮"],
        "attributes": _attrs(
            brand="测试家电",
            model="AF-T45",
            power="1500W",
            voltage="220V~",
            spec="4.5L",
            material="食品接触用不粘涂层炸篮",
            warranty="12 个月（测试政策，具体以购买页面/包装为准）",
            installation="台式摆放，无需安装；使用前阅读说明书",
            notes="真实参数以平台详情页和说明书为准",
        ) | _platform_meta(
            platform_goods_id="880450045004",
            shop_name="山野优选测试店（示例）",
            price="299",
            group_price="229",
            stock="88",
            sold="3200+",
            sku_specs="4.5L 标准款；4.5L 可视款",
            shipping="48小时内发货（模拟）",
            rating="4.9",
        ),
        "constraints": ["测试数据，不代表真实商品", "漏电、冒烟、起火等安全异常必须转人工"],
    },
]

SAMPLE_INTENTS: dict[str, dict[str, Any]] = {
    "origin": {"name": "产地/来源", "keywords": ["产地", "哪里产", "哪里产的", "原产"]},
    "spec": {"name": "规格/净含量", "keywords": ["规格", "净含量", "多少克", "多少g", "几克", "多大容量"]},
    "storage": {"name": "储存方式", "keywords": ["保存", "储存", "怎么放", "冷藏", "阴凉"]},
    "shelf_life": {"name": "保质期", "keywords": ["保质期", "能放多久", "有效期"]},
    "flavor": {"name": "风味/麻度", "keywords": ["麻度", "麻不麻", "香不香", "口感", "风味"]},
    "ingredients": {"name": "配料/成分", "keywords": ["配料", "配料表", "成分"]},
    "allergens": {"name": "过敏原/特殊人群", "keywords": ["过敏", "过敏原", "含不含", "坚果", "麸质"]},
    "power": {"name": "功率", "keywords": ["功率", "多少瓦", "耗电"]},
    "material": {"name": "材质", "keywords": ["材质", "什么材质", "炸篮"]},
    "warranty": {"name": "保修/质保", "keywords": ["保修", "质保", "包修"]},
    "production_date": {"name": "生产日期", "keywords": ["生产日期", "哪天生产"]},
}


def _qa(
    product_key: str,
    intent_key: str,
    variants: list[str],
    keywords: list[str],
    answer: str,
    *,
    negative: list[str] | None = None,
    priority: int = 5,
) -> dict[str, Any]:
    p = next(p for p in SAMPLE_PRODUCTS if p["product_key"] == product_key)
    return {
        "intent_key": intent_key,
        "category_key": p["category_key"],
        "product_key": product_key,
        "scope": "product",
        "question_variants": variants,
        "keywords": keywords,
        "negative_keywords": negative or [],
        "answer_playbook": {
            "answer": answer,
            "followup_strategy": "只按该商品已审核资料回答；无依据时如实说明或转人工，不引用其它商品内容。",
            "allowed_tools": ["send_text", "escalate_to_human"],
        },
        "priority": priority,
        "source": SAMPLE_SOURCE,
        "source_refs": [f"builtin:test_sample:{product_key}"],
        "confidence": 0.95,
        "status": "approved",
        "version": 1,
    }


SAMPLE_QA: list[dict[str, Any]] = [
    # ---------- A：汉源红花椒 ----------
    _qa(
        "TEST-HJ-HANYUAN-250", "storage",
        ["汉源红花椒怎么保存", "红花椒怎么保存", "花椒怎么保存", "这个花椒放哪里"],
        ["保存", "储存", "受潮", "阴凉", "红花椒"],
        "汉源红花椒 250g 建议密封后放在阴凉干燥处，避免受潮；开封后请尽快食用。",
    ),
    _qa(
        "TEST-HJ-HANYUAN-250", "origin",
        ["汉源红花椒哪里产的", "这个红花椒产地哪里", "汉源花椒是哪里产的"],
        ["产地", "哪里产", "汉源", "四川"],
        "这款是四川汉源红花椒，净含量 250g/袋。",
    ),
    _qa(
        "TEST-HJ-HANYUAN-250", "spec",
        ["汉源红花椒多少克", "红花椒净含量多少", "红花椒是多大规格"],
        ["净含量", "多少克", "规格", "250g"],
        "汉源红花椒规格为 250g/袋，采用独立袋装。",
    ),
    _qa(
        "TEST-HJ-HANYUAN-250", "flavor",
        ["汉源红花椒麻不麻", "红花椒麻度怎么样", "红花椒香不香"],
        ["麻度", "麻不麻", "香不香", "风味", "红花椒"],
        "汉源红花椒麻香浓郁、香气突出，适合炒菜、炖肉和火锅调味；个人口味不同，建议少量试用。",
    ),
    # ---------- B：青花椒 ----------
    _qa(
        "TEST-HJ-QINGJIAO-200", "storage",
        ["青花椒怎么保存", "青麻椒怎么保存", "这个青花椒放哪里"],
        ["保存", "储存", "冷藏", "青花椒"],
        "青花椒 200g 建议密封后冷藏保存，开封后尽快使用，避免串味。",
        negative=["汉源红花椒"],
    ),
    _qa(
        "TEST-HJ-QINGJIAO-200", "origin",
        ["青花椒哪里产的", "这个青麻椒产地哪里", "青花椒是哪里产的"],
        ["产地", "哪里产", "雅安", "青花椒"],
        "这款是四川雅安青花椒，净含量 200g/袋。",
        negative=["汉源红花椒"],
    ),
    _qa(
        "TEST-HJ-QINGJIAO-200", "spec",
        ["青花椒多少克", "青麻椒净含量多少", "青花椒是多大规格"],
        ["净含量", "多少克", "规格", "200g", "青花椒"],
        "青花椒规格为 200g/袋，适合凉拌和蘸料。",
        negative=["汉源红花椒"],
    ),
    _qa(
        "TEST-HJ-QINGJIAO-200", "flavor",
        ["青花椒麻不麻", "青花椒麻度怎么样", "青花椒适合怎么吃"],
        ["麻度", "麻不麻", "清香", "凉拌", "青花椒"],
        "青花椒清香麻味更突出，适合凉拌、蘸料和清炒。",
        negative=["汉源红花椒"],
    ),
    # ---------- C：全麦吐司 ----------
    _qa(
        "TEST-BREAD-TOAST-400", "storage",
        ["全麦吐司怎么保存", "全麦面包怎么保存", "这个吐司放哪里"],
        ["保存", "储存", "阴凉", "吐司"],
        "全麦吐司 400g 建议常温阴凉干燥处密封保存，避免阳光直射；开封后尽快食用。",
    ),
    _qa(
        "TEST-BREAD-TOAST-400", "ingredients",
        ["全麦吐司配料有哪些", "这个全麦面包配料表是什么", "全麦面包用了什么配料"],
        ["配料", "配料表", "全麦粉", "吐司"],
        "全麦吐司 400g 的配料为全麦粉、水、酵母、食用盐；实际配料请以包装标签为准。",
    ),
    _qa(
        "TEST-BREAD-TOAST-400", "shelf_life",
        ["全麦吐司保质期多久", "吐司能放多久", "全麦面包有效期多久"],
        ["保质期", "能放多久", "有效期", "吐司"],
        "全麦吐司 400g 未开封保质期为 7 天（常温）；生产日期以包装标注为准。",
    ),
    _qa(
        "TEST-BREAD-TOAST-400", "production_date",
        ["全麦吐司什么时候生产的", "吐司生产日期是什么时候", "面包哪天生产"],
        ["生产日期", "哪天生产", "包装", "吐司"],
        "生产日期以包装标注为准；如收到的商品日期异常，请转人工客服为您核实。",
    ),
    _qa(
        "TEST-BREAD-TOAST-400", "allergens",
        ["全麦吐司含不含坚果", "吐司含麸质吗", "面包过敏原是什么"],
        ["过敏原", "过敏", "坚果", "麸质", "吐司"],
        "全麦吐司 400g 含小麦（麸质），可能含微量坚果；过敏原请以包装标签为准。",
    ),
    # ---------- D：空气炸锅 ----------
    _qa(
        "TEST-AIRFRYER-45L", "power",
        ["空气炸锅功率多大", "这个空气炸锅多少瓦", "空气炸锅耗电吗"],
        ["功率", "多少瓦", "1500W", "空气炸锅"],
        "空气炸锅 4.5L 额定功率为 1500W，电压 220V~。",
    ),
    _qa(
        "TEST-AIRFRYER-45L", "spec",
        ["空气炸锅容量多大", "这个空气炸锅是几升", "空气炸锅规格多少"],
        ["容量", "4.5L", "几升", "规格", "空气炸锅"],
        "空气炸锅 4.5L 容量为 4.5L，采用台式摆放。",
    ),
    _qa(
        "TEST-AIRFRYER-45L", "material",
        ["空气炸锅炸篮什么材质", "炸锅是什么材质", "空气炸锅材质怎么样"],
        ["材质", "炸篮", "不粘涂层", "空气炸锅"],
        "空气炸锅炸篮为食品接触用不粘涂层材质；使用和清洗请以说明书为准。",
    ),
    _qa(
        "TEST-AIRFRYER-45L", "warranty",
        ["空气炸锅保修多久", "这个炸锅质保多久", "空气炸锅保修期多久"],
        ["保修", "质保", "保修期", "空气炸锅"],
        "空气炸锅 4.5L 保修期为 12 个月，具体以购买页面和包装政策为准。",
    ),
]

# 测试会话：仅用于模拟/回放，不会写入 chat_message，不会真实发送。
SAMPLE_CHATS: list[dict[str, Any]] = [
    {
        "session_id": "test_chat_hanyuan",
        "title": "测试会话 · 汉源红花椒",
        "product_key": "TEST-HJ-HANYUAN-250",
        "origin": "test",
        "messages": [
            {"role": "user", "content": "汉源红花椒怎么保存？"},
            {"role": "mall_cs", "content": "汉源红花椒 250g 建议密封后放在阴凉干燥处，避免受潮；开封后请尽快食用。"},
            {"role": "user", "content": "汉源红花椒哪里产的，多少克？"},
            {"role": "mall_cs", "content": "这款是四川汉源红花椒，净含量 250g/袋。"},
            {"role": "user", "content": "青花椒怎么保存？"},
            {"role": "mall_cs", "content": "[边界模拟] 当前绑定汉源红花椒，不引用青花椒的保存问答；应澄清或转人工。"},
        ],
    },
    {
        "session_id": "test_chat_qingjiao",
        "title": "测试会话 · 青花椒",
        "product_key": "TEST-HJ-QINGJIAO-200",
        "origin": "test",
        "messages": [
            {"role": "user", "content": "青花椒怎么保存？"},
            {"role": "mall_cs", "content": "青花椒 200g 建议密封后冷藏保存，开封后尽快使用，避免串味。"},
            {"role": "user", "content": "青花椒多少克？"},
            {"role": "mall_cs", "content": "青花椒规格为 200g/袋，适合凉拌和蘸料。"},
            {"role": "user", "content": "汉源红花椒 250g 麻度怎么样？"},
            {"role": "mall_cs", "content": "[边界模拟] 当前绑定青花椒，不引用汉源红花椒的问答；应澄清或转人工。"},
        ],
    },
    {
        "session_id": "test_chat_toast",
        "title": "测试会话 · 全麦吐司",
        "product_key": "TEST-BREAD-TOAST-400",
        "origin": "test",
        "messages": [
            {"role": "user", "content": "全麦吐司怎么保存？"},
            {"role": "mall_cs", "content": "全麦吐司 400g 建议常温阴凉干燥处密封保存，避免阳光直射；开封后尽快食用。"},
            {"role": "user", "content": "全麦吐司配料有哪些？"},
            {"role": "mall_cs", "content": "全麦吐司 400g 的配料为全麦粉、水、酵母、食用盐；实际配料请以包装标签为准。"},
            {"role": "user", "content": "全麦吐司保质期多久？"},
            {"role": "mall_cs", "content": "全麦吐司 400g 未开封保质期为 7 天（常温）；生产日期以包装标注为准。"},
            {"role": "user", "content": "面包过敏原是什么？"},
            {"role": "mall_cs", "content": "[规则模拟] 过敏原/特殊人群按规则转人工核实，不自动承诺。"},
        ],
    },
    {
        "session_id": "test_chat_airfryer",
        "title": "测试会话 · 空气炸锅",
        "product_key": "TEST-AIRFRYER-45L",
        "origin": "test",
        "messages": [
            {"role": "user", "content": "空气炸锅功率多大？"},
            {"role": "mall_cs", "content": "空气炸锅 4.5L 额定功率为 1500W，电压 220V~。"},
            {"role": "user", "content": "空气炸锅容量多大？"},
            {"role": "mall_cs", "content": "空气炸锅 4.5L 容量为 4.5L，采用台式摆放。"},
            {"role": "user", "content": "空气炸锅炸篮什么材质？"},
            {"role": "mall_cs", "content": "空气炸锅炸篮为食品接触用不粘涂层材质；使用和清洗请以说明书为准。"},
            {"role": "user", "content": "我要退款。"},
            {"role": "mall_cs", "content": "[规则模拟] 退款属于边界策略，应转人工处理。"},
        ],
    },
]


def _get_store(store: Any = None) -> Any:
    return store if store is not None else store_mod.get()


def _ensure_category(s: Any, ck: str) -> bool:
    ck = normalize_category_key(ck)
    if not ck:
        return False
    existing = s.list_product_categories()
    if any(normalize_category_key(c.get("category_key")) == ck for c in existing):
        return False
    pack = CATEGORY_PACKS.get(ck) or {}
    _, created = s.insert_product_category({
        "category_key": ck,
        "name": pack.get("name") or ck,
        "aliases": pack.get("aliases") or [],
        "keywords": pack.get("keywords") or [],
        "attribute_schema": pack.get("attribute_schema") or [],
        "description": pack.get("description") or "",
        "status": "approved",
        "source": SAMPLE_SOURCE,
        "source_refs": [f"builtin:test_sample:{ck}"],
        "confidence": 0.9,
    })
    return bool(created)


def _ensure_intents(s: Any) -> int:
    existing = s.list_corpus_intents()
    have = {str(i.get("intent_key") or "") for i in existing if not normalize_category_key(i.get("category_key"))}
    created = 0
    for key, spec in SAMPLE_INTENTS.items():
        if key in have:
            continue
        _, new = s.insert_corpus_intent({
            "intent_key": key,
            "target_attr": key if key in ("origin", "spec", "storage", "shelf_life", "flavor", "ingredients", "allergens", "power", "material", "warranty", "production_date") else "",
            "name": spec["name"],
            "category_key": "",
            "description": "测试样例意图（通用意图库缺失时补齐）",
            "examples": [spec["name"]],
            "keywords": spec["keywords"],
            "negative_keywords": [],
            "priority": 2,
            "status": "approved",
            "source": SAMPLE_SOURCE + ":intent",
            "source_refs": ["builtin:test_sample"],
            "confidence": 0.9,
        })
        if new:
            created += 1
    return created


def _product_payload(p: dict[str, Any]) -> dict[str, Any]:
    return {
        **p,
        "source": SAMPLE_SOURCE,
        "source_refs": [f"builtin:test_sample:{p['product_key']}"],
        "confidence": 0.95,
        "status": "approved",
        "data_origin": SAMPLE_ORIGIN,
        "loaded": True,
        "version": 1,
        "risk_flags": ["test_sample"],
        "constraints": list(p.get("constraints") or []),
        "related_resources": [],
    }


def install_sample_data(store: Any = None, *, write_chats: bool = True) -> dict[str, Any]:
    """安装/重置内置测试样例（幂等；仅操作 source=builtin:test_sample 的行）。"""
    s = _get_store(store)
    now = s.now() if hasattr(s, "now") else int(time.time())
    stats: dict[str, Any] = {
        "ok": True, "origin": SAMPLE_ORIGIN, "source": SAMPLE_SOURCE,
        "categories_created": 0, "intents_created": 0,
        "products_created": 0, "products_updated": 0,
        "entries_created": 0, "entries_updated": 0,
        "chats": len(SAMPLE_CHATS), "chat_messages": sum(len(c["messages"]) for c in SAMPLE_CHATS),
        "chat_file": "",
    }

    # 分类：缺失才创建，已有分类不覆盖用户状态/来源
    for ck in sorted({p["category_key"] for p in SAMPLE_PRODUCTS}):
        if _ensure_category(s, ck):
            stats["categories_created"] += 1

    stats["intents_created"] = _ensure_intents(s)

    # 商品：仅更新/重置本模块安装的样例；真实商品即使 product_key 相同也不动（样例键有 TEST- 前缀）
    existing_products = s.list_product_profiles()
    by_source_pk = {
        (str(p.get("source") or ""), str(p.get("product_key") or "")): p
        for p in existing_products
    }
    for p in SAMPLE_PRODUCTS:
        payload = _product_payload(p)
        old = by_source_pk.get((SAMPLE_SOURCE, p["product_key"]))
        if old is None:
            _, created = s.insert_product_profile(payload)
            stats["products_created" if created else "products_updated"] += 1
        else:
            s.update_product_profile(int(old["id"]), payload)
            stats["products_updated"] += 1

    # 问答：只更新/重置本模块安装的样例
    existing_entries = s.list_corpus_entries()
    sample_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for e in existing_entries:
        if str(e.get("source") or "") != SAMPLE_SOURCE:
            continue
        variants = e.get("question_variants") or []
        first = str(variants[0]) if variants else ""
        sample_by_key[(
            str(e.get("product_key") or ""), str(e.get("intent_key") or ""), first,
        )] = e
    for entry in SAMPLE_QA:
        payload = dict(entry)
        payload.update({
            "source": SAMPLE_SOURCE,
            "source_refs": list(entry.get("source_refs") or []),
            "status": "approved",
            "data_origin": SAMPLE_ORIGIN,
            "loaded": True,
            "version": 1,
        })
        first = str(payload["question_variants"][0])
        key = (payload["product_key"], payload["intent_key"], first)
        old = sample_by_key.get(key)
        if old is None:
            _, created = s.insert_corpus_entry(payload)
            stats["entries_created" if created else "entries_updated"] += 1
        else:
            s.update_corpus_entry(int(old["id"]), payload)
            stats["entries_updated"] += 1

    # 示例聊天记录文件（供用户查看/手工导入；不写 chat_message、不自动发）
    if write_chats:
        try:
            from core import config as config_mod
            out_dir = Path(getattr(config_mod, "DATA_DIR", config_mod.ROOT)) / _CHAT_EXPORT_DIR
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / "test_chats.jsonl"
            with out.open("w", encoding="utf-8", newline="\n") as f:
                for chat in SAMPLE_CHATS:
                    f.write(json.dumps(chat, ensure_ascii=False) + "\n")
            stats["chat_file"] = str(out)
        except Exception as e:
            stats["chat_file_error"] = f"{type(e).__name__}: {e}"

    stats["loaded_test_products"] = len(s.list_product_profiles(origin="test", loaded_only=True))
    stats["loaded_test_entries"] = len(s.list_corpus_entries(origin="test", loaded_only=True))
    stats["installed_at"] = now
    return stats


def list_sample_chats() -> list[dict[str, Any]]:
    """返回内置示例会话副本（供模拟会话 UI / 测试使用）。"""
    return [json.loads(json.dumps(c, ensure_ascii=False)) for c in SAMPLE_CHATS]


def sample_product_keys() -> list[str]:
    return [p["product_key"] for p in SAMPLE_PRODUCTS]


__all__ = [
    "SAMPLE_CHATS",
    "SAMPLE_INTENTS",
    "SAMPLE_ORIGIN",
    "SAMPLE_PRODUCTS",
    "SAMPLE_QA",
    "SAMPLE_SOURCE",
    "install_sample_data",
    "list_sample_chats",
    "sample_product_keys",
]
