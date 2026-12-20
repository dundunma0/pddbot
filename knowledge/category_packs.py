"""品类/履约模板数据包（默认通用电商；legacy 数字卡券只是可选履约模式）

- CATEGORY_PACKS：可选的品类样例包（花椒/农产品、面包/食品、电器），提供
  attribute_schema（品类属性模板，可扩展）、别名/关键词、以及可审核的品类边界规则草稿。
  这些是「数据」，不是写死在判定逻辑里的规则；导入/审核/启停后才生效。
- GENERIC_ATTRIBUTE_SCHEMA / LEGACY_DIGITAL_SCHEMA：默认通用属性模板与旧数字卡券模板。
- ATTR_LABELS：属性 key → 中文标签（通用词典，非模型事实）。
- BOUNDARY_TOPICS：从聊天记录学习边界规则时的通用风险主题词典（食品/电器/真实性等）。
"""
from __future__ import annotations

ATTR_LABELS: dict[str, str] = {
    # 通用
    "brand": "品牌", "spec": "规格", "color": "颜色", "package": "包装", "material": "材质",
    "audience": "适用人群", "usage": "使用方法", "notes": "注意事项", "size": "规格/大小",
    "origin": "产地", "ingredients": "配料/成分", "net_content": "净含量", "shelf_life": "保质期",
    "storage": "储存方式", "allergens": "过敏原", "flavor": "口感/风味", "production_date": "生产日期",
    "model": "型号", "power": "功率", "voltage": "电压", "dimensions": "尺寸",
    "energy_efficiency": "能效", "warranty": "保修", "installation": "安装",
    "certification": "认证", "compatibility": "适配", "max_load": "承重",
    # 平台商品快照/模拟页（只读展示，不注入为客服承诺）
    "platform_goods_id": "平台商品ID", "shop_name": "店铺", "price": "售价(元)",
    "group_price": "拼单价(元)", "stock": "库存", "sold": "销量", "sku_specs": "SKU/规格",
    "shipping": "发货", "rating": "评分",
    # legacy 数字卡券（可选插件）
    "deliver_method": "发货方式", "pan_type": "网盘类型", "format": "文件格式",
    "subtitle": "字幕", "language": "语言", "contents": "内容目录", "version": "版本",
    "fulfillment": "履约模式",
}


def _schema(*items: tuple[str, str]) -> list[dict]:
    return [{"key": k, "label": ATTR_LABELS.get(k, k)} for k, _ in items]


def _keys_schema(keys: list[str]) -> list[dict]:
    return [{"key": k, "label": ATTR_LABELS.get(k, k)} for k in keys]


GENERIC_ATTRIBUTE_SCHEMA: list[dict] = _keys_schema(
    ["brand", "spec", "color", "package", "material", "audience", "usage", "notes"]
)
LEGACY_DIGITAL_SCHEMA: list[dict] = _keys_schema(
    ["deliver_method", "pan_type", "format", "size", "subtitle", "language",
     "audience", "contents", "usage", "compatibility", "version", "notes"]
)

CATEGORY_PACKS: dict[str, dict] = {
    "花椒": {
        "name": "花椒（农产品/食品）",
        "title": "花椒",
        "description": "农产品/香辛料：重在产地、麻度风味、配料成分、净含量、保质期、储存、是否受潮/染色、食用用量。",
        "aliases": ["青花椒", "红花椒", "藤椒", "麻椒", "花椒粒", "花椒粉"],
        "keywords": ["花椒", "青花椒", "红花椒", "藤椒", "麻椒", "香辛料"],
        "attribute_schema": _keys_schema([
            "origin", "ingredients", "spec", "net_content", "shelf_life", "storage",
            "allergens", "usage", "flavor", "color", "package", "notes",
        ]),
        "policy_rules": [
            {
                "rule_id": "pack_huajiao_spoilage", "title": "花椒受潮/发霉/变质",
                "action": "escalate", "trigger_mode": "keyword",
                "patterns": ["发霉", "霉变", "长毛", "受潮", "返潮", "结块", "生虫", "虫蛀", "变质", "过期", "异味", "哈喇"],
                "reason": "食品类受潮/霉变/变质属食品安全风险，必须转人工核实，不得自行承诺",
                "reply": "亲，食品受潮/变质问题需要人工客服为您核实处理，已帮您转接，请稍等～",
            },
            {
                "rule_id": "pack_huajiao_adulteration", "title": "花椒染色/掺假/硫熏质疑",
                "action": "escalate", "trigger_mode": "keyword",
                "patterns": ["染色", "染过色", "掺假", "掺了", "硫磺", "硫熏", "假的", "假货", "不是正品", "正品吗", "正品么"],
                "reason": "真伪/染色/掺杂质疑需人工核实，客服不得保证或争辩",
                "reply": "亲，关于正品与品质的疑问需要人工客服为您核实，已帮您转接，请稍等～",
            },
            {
                "rule_id": "pack_huajiao_health", "title": "花椒特殊人群/健康相关问题",
                "action": "escalate", "trigger_mode": "keyword",
                "patterns": ["孕妇", "怀孕", "哺乳", "过敏", "过敏原", "忌口", "糖尿病", "高血压", "能不能吃", "能吃吗", "宝宝能吃", "婴儿"],
                "reason": "特殊人群/健康与过敏相关询问不做专业建议与保证，转人工",
                "reply": "亲，孕期/过敏等特殊人群食用问题这边无法直接建议，需要人工客服为您核实，已帮您转接～",
            },
            {
                "rule_id": "pack_huajiao_normal", "title": "花椒麻度/产地/用量咨询",
                "action": "allow", "trigger_mode": "keyword",
                "patterns": ["麻度", "多麻", "够麻", "产地", "哪里产", "用量", "放多少", "怎么用"],
                "reason": "正常商品事实咨询：仅按已审核商品知识/语料回答，没有依据不编造",
                "reply": "",
            },
        ],
    },
    "面包": {
        "name": "面包（烘焙食品）",
        "title": "面包",
        "description": "烘焙食品：重在配料表、过敏原、保质期、生产日期、储存方式、口感、发货时效与临期/变质。",
        "aliases": ["吐司", "面包片", "欧包", "餐包", "软面包", "全麦面包"],
        "keywords": ["面包", "吐司", "欧包", "餐包", "全麦", "烘焙"],
        "attribute_schema": _keys_schema([
            "brand", "ingredients", "allergens", "shelf_life", "storage", "spec",
            "net_content", "production_date", "origin", "usage", "flavor", "package", "notes",
        ]),
        "policy_rules": [
            {
                "rule_id": "pack_bread_spoilage", "title": "面包过期/临期/变质",
                "action": "escalate", "trigger_mode": "keyword",
                "patterns": ["发霉", "霉变", "长毛", "霉点", "过期", "临期", "快过期", "发酸", "馊了", "异味", "变质", "吃坏", "拉肚子", "有虫"],
                "reason": "食品过期/临期/变质属食品安全投诉，必须转人工",
                "reply": "亲，面包过期/变质问题需要人工客服优先为您核实处理，已帮您转接，请稍等～",
            },
            {
                "rule_id": "pack_bread_allergen", "title": "面包过敏原/特殊人群",
                "action": "escalate", "trigger_mode": "keyword",
                "patterns": ["过敏", "过敏原", "孕妇", "怀孕", "哺乳", "婴儿", "宝宝能吃", "糖尿病", "忌口", "含不含", "含有吗"],
                "reason": "过敏原与特殊人群饮食需以包装标签为准，转人工确认，不做保证",
                "reply": "亲，过敏原/特殊人群食用问题需要人工客服为您核实配料信息，已帮您转接，请稍等～",
            },
            {
                "rule_id": "pack_bread_normal", "title": "面包保质期/储存/口感咨询",
                "action": "allow", "trigger_mode": "keyword",
                "patterns": ["保质期", "能放多久", "怎么保存", "怎么储存", "冷藏", "冷冻", "口感", "好吃吗", "软不软"],
                "reason": "正常商品事实咨询：仅按已审核商品知识与语料回答，不得编造",
                "reply": "",
            },
        ],
    },
    "电器": {
        "name": "家用电器",
        "title": "家用电器",
        "description": "电器：重在安全（漏电/冒烟/起火/私拆改装）、功率电压、安装、保修、适配、承重、认证与参数。",
        "aliases": ["家电", "家用电器", "电饭煲", "电水壶", "取暖器", "风扇", "破壁机"],
        "keywords": ["电器", "家电", "家用电器", "电饭煲", "电水壶", "取暖器", "破壁机"],
        "attribute_schema": _keys_schema([
            "brand", "model", "power", "voltage", "dimensions", "material",
            "energy_efficiency", "warranty", "installation", "certification",
            "compatibility", "max_load", "notes",
        ]),
        "policy_rules": [
            {
                "rule_id": "pack_appliance_safety", "title": "电器漏电/冒烟/起火等安全隐患",
                "action": "block", "trigger_mode": "keyword",
                "patterns": ["漏电", "触电", "冒烟", "起火", "着火", "爆炸", "电人", "麻手", "冒火", "烧焦", "短路"],
                "reason": "人身安全风险：立即阻断自动回复并转人工，禁止自行指导拆修",
                "reply": "亲，涉及安全的异常请先停止通电使用，这边已为您紧急转接人工客服处理，请稍等～",
            },
            {
                "rule_id": "pack_appliance_service", "title": "电器安装/维修/保修/退换服务",
                "action": "escalate", "trigger_mode": "keyword",
                "patterns": ["保修", "质保", "三包", "维修", "上门", "安装", "怎么装", "坏了", "不工作", "不加热", "不制冷", "不制热", "跳闸"],
                "reason": "安装/维修/保修政策需人工核实，不得承诺时效与费用",
                "reply": "亲，安装/维修/保修需要人工客服为您核实处理，已帮您转接，请稍等～",
            },
            {
                "rule_id": "pack_appliance_modify", "title": "电器私自拆装/改装/改电路",
                "action": "block", "trigger_mode": "keyword",
                "patterns": ["拆开", "私自拆", "自己接", "改电压", "改电路", "接线", "绕过保护", "短接", "改装"],
                "reason": "私拆改装存在安全风险，阻断并转人工",
                "reply": "亲，为了用电安全，电器不建议自行拆装或改装哦，已为您转接人工客服，请稍等～",
            },
            {
                "rule_id": "pack_appliance_params", "title": "电器功率/电压/适配/承重参数咨询",
                "action": "allow", "trigger_mode": "keyword",
                "patterns": ["功率", "瓦数", "多少瓦", "电压", "220v", "适配", "兼容", "承重", "能放", "尺寸", "耗电"],
                "reason": "正常参数咨询：仅按已审核商品知识/语料回答，无依据如实说明或转人工",
                "reply": "",
            },
        ],
    },
}

# 从聊天记录学习边界规则的通用风险主题词典（不是最终规则，仅用于生成待审核草稿）
BOUNDARY_TOPICS: list[dict] = [
    {
        "topic": "food_spoilage", "title": "食品变质/过期/临期", "action": "escalate",
        "keywords": ["发霉", "霉变", "长毛", "过期", "临期", "快过期", "发酸", "馊了", "异味", "变质", "吃坏", "拉肚子", "生虫", "受潮", "返潮"],
        "reason": "客户反馈/询问食品变质、过期或临期，属食品安全风险，转人工核实",
        "reply": "亲，食品变质/过期问题需要人工客服优先为您核实处理，已帮您转接，请稍等～",
    },
    {
        "topic": "food_allergen", "title": "过敏原/特殊人群饮食", "action": "escalate",
        "keywords": ["过敏", "过敏原", "孕妇", "怀孕", "哺乳", "婴儿", "宝宝能吃", "糖尿病", "忌口"],
        "reason": "过敏原/特殊人群饮食问题需以商品标签为准，转人工确认",
        "reply": "亲，过敏原/特殊人群食用问题需要人工客服为您核实，已帮您转接，请稍等～",
    },
    {
        "topic": "electric_safety", "title": "电器漏电/冒烟/起火", "action": "block",
        "keywords": ["漏电", "触电", "冒烟", "起火", "着火", "爆炸", "电人", "麻手", "冒火"],
        "reason": "涉及人身安全的电器异常，阻断自动回复并转人工",
        "reply": "亲，涉及安全的异常请先停止通电使用，这边已为您转接人工客服，请稍等～",
    },
    {
        "topic": "electric_service", "title": "电器安装/维修/保修", "action": "escalate",
        "keywords": ["保修", "质保", "维修", "上门", "安装", "坏了", "不工作", "不制热", "不制冷"],
        "reason": "安装/维修/保修政策需人工核实",
        "reply": "亲，安装/维修/保修需要人工客服为您核实处理，已帮您转接，请稍等～",
    },
    {
        "topic": "authenticity", "title": "真伪/染色/掺假质疑", "action": "escalate",
        "keywords": ["染色", "掺假", "硫熏", "假的", "假货", "不是正品", "正品吗"],
        "reason": "真伪与品质质疑需人工核实，客服不得保证或争辩",
        "reply": "亲，关于正品与品质的疑问需要人工客服为您核实，已帮您转接，请稍等～",
    },
]


def schema_for(
    category_key: str,
    category_record: dict | None = None,
    fulfillment: str = "",
) -> list[dict]:
    """按已存品类 schema > 内置品类包 > legacy/通用默认 解析属性模板。"""
    if isinstance(category_record, dict):
        sch = category_record.get("attribute_schema")
        if isinstance(sch, list) and sch:
            out = []
            for it in sch:
                if isinstance(it, dict) and it.get("key"):
                    out.append({"key": str(it["key"]), "label": str(it.get("label") or ATTR_LABELS.get(str(it["key"]), it["key"]))})
                elif isinstance(it, str) and it.strip():
                    out.append({"key": it.strip(), "label": ATTR_LABELS.get(it.strip(), it.strip())})
            if out:
                return out
    pack = CATEGORY_PACKS.get(category_key)
    if pack:
        return [dict(x) for x in pack["attribute_schema"]]
    if fulfillment == "legacy_digital_card":
        return [dict(x) for x in LEGACY_DIGITAL_SCHEMA]
    return [dict(x) for x in GENERIC_ATTRIBUTE_SCHEMA]


def attr_label(key: str) -> str:
    return ATTR_LABELS.get(key, key)


__all__ = [
    "ATTR_LABELS",
    "BOUNDARY_TOPICS",
    "CATEGORY_PACKS",
    "GENERIC_ATTRIBUTE_SCHEMA",
    "LEGACY_DIGITAL_SCHEMA",
    "attr_label",
    "schema_for",
]
