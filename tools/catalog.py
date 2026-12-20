"""商品 → 资料全文 映射查询（数据源:SQLite catalog_item 表）

查询优先级:goods_id > sku_id > keyword（最长命中）

每条映射存 ``share_body``（发给客户的整段网盘话术），另可有可选字段
``product_url`` / ``description`` 供 LLM 与 GUI；未填时仍可从 ``share_body`` 解析链接与首行摘要。

使用方式:
    from tools import catalog
    item = catalog.lookup(goods_id=928035245974)
    print(item.to_message())
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from core import store as store_mod

# 常见网盘域名 → 对外称呼（客户问「什么网盘」时据实回复）
_PAN_HOST_LABELS: tuple[tuple[str, str], ...] = (
    ("pan.baidu.com", "百度网盘"),
    ("pan.quark.cn", "夸克网盘"),
    ("quark.cn", "夸克网盘"),
    ("alipan.com", "阿里云盘"),
    ("aliyundrive.com", "阿里云盘"),
    ("pan.xunlei.com", "迅雷网盘"),
    ("123pan.com", "123云盘"),
    ("lanzoux.com", "蓝奏云"),
    ("lanzou.com", "蓝奏云"),
)

# 优先匹配已知分享路径；再兜底任意 https 链接（便于新网盘）
_KNOWN_SHARE_LINK_RE = re.compile(
    r"https?://(?:"
    r"pan\.baidu\.com/s/[a-zA-Z0-9_-]+|"
    r"pan\.quark\.cn/s/[a-zA-Z0-9_-]+|"
    r"(?:www\.)?(?:alipan|aliyundrive)\.com/s/[a-zA-Z0-9_-]+|"
    r"pan\.xunlei\.com/s/[a-zA-Z0-9_-]+|"
    r"(?:www\.)?123pan\.com/s/[a-zA-Z0-9_-]+"
    r")(?:\?[^\s]*)?",
    re.IGNORECASE,
)
_ANY_HTTPS_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_PWD_IN_URL_RE = re.compile(r"[?&]pwd=([^&\s]+)", re.IGNORECASE)


def extract_share_url(text: str) -> str:
    """从正文抽出第一条网盘/资料分享链接（已知域名优先）。"""
    t = (text or "").strip()
    if not t:
        return ""
    m = _KNOWN_SHARE_LINK_RE.search(t)
    if m:
        return m.group(0).rstrip(".,;，。）)")
    m2 = _ANY_HTTPS_RE.search(t)
    if m2:
        return m2.group(0).rstrip(".,;，。）)")
    return ""


def catalog_display_label(
    *,
    match_type: str = "",
    match_value: str = "",
    description: str = "",
    share_body: str = "",
) -> str:
    """商品映射在 GUI / QA 范围下拉里的展示名。"""
    return store_mod.Store._qa_product_label(
        match_type, match_value, description, share_body,
    )


def pan_type_from_url(url: str) -> str:
    """根据链接域名返回网盘名称；无法识别时返回空串。"""
    u = (url or "").strip()
    if not u:
        return ""
    try:
        host = (urlparse(u).hostname or "").lower()
    except Exception:
        host = ""
    if not host:
        low = u.lower()
        for domain, label in _PAN_HOST_LABELS:
            if domain in low:
                return label
        return ""
    for domain, label in _PAN_HOST_LABELS:
        if host == domain or host.endswith("." + domain):
            return label
    return ""


def extract_known_share_url(text: str) -> str:
    """只抽已知网盘分享链接（不含任意 https 兜底，避免误伤商品页链接）。"""
    t = (text or "").strip()
    if not t:
        return ""
    m = _KNOWN_SHARE_LINK_RE.search(t)
    if m:
        return m.group(0).rstrip(".,;，。）)")
    return ""


def text_contains_share_payload(text: str) -> bool:
    """是否含网盘发货话术/分享链接。

    比 ``text_looks_like_share_delivery`` 更严：只提「夸克网盘」不应命中，
    以便咨询阶段据实回答网盘类型；真正的分享 URL / 复制全文才拦截。
    """
    c = str(text or "")
    if not c.strip():
        return False
    if extract_known_share_url(c):
        return True
    markers = (
        "通过百度网盘分享的文件",
        "我用夸克网盘分享",
        "复制这段内容打开",
        "链接：https://pan.",
        "链接:https://pan.",
        "链接：http://pan.",
        "链接:http://pan.",
    )
    return any(m in c for m in markers)


def text_looks_like_share_delivery(text: str) -> bool:
    """客服气泡是否像已发出的网盘/资料链接（多网盘）。"""
    c = str(text or "")
    if not c:
        return False
    if extract_share_url(c):
        return True
    markers = (
        "百度网盘",
        "夸克网盘",
        "阿里云盘",
        "迅雷网盘",
        "123云盘",
        "蓝奏云",
        "通过百度网盘分享",
        "我用夸克网盘分享",
        "提取码",
    )
    return any(m in c for m in markers)


@dataclass
class CatalogItem:
    share_body: str
    explicit_product_url: str = ""
    explicit_description: str = ""

    @property
    def title(self) -> str:
        """首行摘要，供模板变量 ``title`` / 日志。"""
        for line in (self.share_body or "").split("\n"):
            t = line.strip()
            if t:
                return t[:160]
        return ""

    @property
    def share_url(self) -> str:
        """从正文正则抽出第一条分享链接。"""
        return extract_share_url(self.share_body or "")

    @property
    def product_url(self) -> str:
        """对外使用的资料链接：库内显式字段优先，否则退回正文解析。"""
        u = (self.explicit_product_url or "").strip()
        return u if u else self.share_url

    @property
    def description(self) -> str:
        """简短描述：库内显式字段优先，否则退回首行摘要。"""
        d = (self.explicit_description or "").strip()
        return d if d else self.title

    @property
    def pwd(self) -> str:
        """从 ``product_url`` 查询串解析提取码（若有）。"""
        u = self.product_url
        m = _PWD_IN_URL_RE.search(u)
        return m.group(1) if m else ""

    @property
    def pan_type(self) -> str:
        """资料实际所在网盘名称（显式链接优先，否则正文分享链接）。"""
        return pan_type_from_url(self.product_url) or pan_type_from_url(self.share_url)

    def to_message(self) -> str:
        return (self.share_body or "").strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.product_url,
            "product_url": self.product_url,
            "description": self.description,
            "pwd": self.pwd,
            "pan_type": self.pan_type,
            "message": self.to_message(),
        }

    @classmethod
    def from_row(cls, row: Any) -> "CatalogItem":
        rd = {k: row[k] for k in row.keys()}
        return cls(
            share_body=(rd.get("share_body") or ""),
            explicit_product_url=(rd.get("product_url") or "").strip(),
            explicit_description=(rd.get("description") or "").strip(),
        )


def extract_order_goods(order: Any) -> dict[str, str]:
    """从拼多多订单取出 goods_id / sku_id / goods_name（orderGoodsList 多为单对象）。"""
    empty = {"goods_id": "", "sku_id": "", "goods_name": ""}
    if not isinstance(order, dict):
        return empty
    g = order.get("orderGoodsList") or {}
    if isinstance(g, list):
        g = g[0] if g else {}
    if not isinstance(g, dict):
        g = {}

    def _s(v: Any) -> str:
        t = str(v or "").strip()
        return "" if t in ("None", "null") else t

    return {
        "goods_id": _s(g.get("goodsId") or g.get("goods_id") or g.get("goodsID")),
        "sku_id": _s(g.get("skuId") or g.get("sku_id")),
        "goods_name": _s(g.get("goodsName") or g.get("goods_name")),
    }


def lookup(
    goods_id: int | str | None = None,
    sku_id: int | str | None = None,
    goods_name: str | None = None,
) -> CatalogItem | None:
    """按优先级查找映射:goods_id > sku_id > keyword(最长命中)。"""
    s = store_mod.get()
    row = s.find_catalog(goods_id=goods_id, sku_id=sku_id, goods_name=goods_name)
    if row is None:
        return None
    return CatalogItem.from_row(row)


def hint_goods_ids_from_text(text: str) -> list[str]:
    """从页面/聊天文案里抽出已配置映射的 goods_id（聊天商品卡常带 ID）。"""
    blob = str(text or "")
    if not blob:
        return []
    try:
        known = {
            str(r["match_value"] or "").strip()
            for r in store_mod.get().list_catalog_items()
            if (r["match_type"] or "") == "goods_id"
        }
    except Exception:
        return []
    known.discard("")
    found: list[str] = []
    for m in re.findall(r"\d{11,16}", blob):
        if m in known and m not in found:
            found.append(m)
    return found


async def collect_visible_goods_ids(page: Any) -> list[str]:
    """优先从聊天区商品卡收集 goods_id；未命中再兜底其它区域。"""
    if page is None:
        return []
    for sel in (".chat-content", "#chat-panel"):
        try:
            loc = page.locator(sel).first
            t = await loc.inner_text(timeout=900)
            ids = hint_goods_ids_from_text(str(t or ""))
            if ids:
                return ids
        except Exception:
            continue
    chunks: list[str] = []
    for sel in ("#right-panel", "body"):
        try:
            loc = page.locator(sel).first
            t = await loc.inner_text(timeout=900)
            if t:
                chunks.append(str(t))
        except Exception:
            continue
    return hint_goods_ids_from_text("\n".join(chunks))


def _ordered_consult_goods_ids(
    order: Any,
    hint_goods_ids: list[str] | None,
    *,
    prefer_chat_hints: bool = False,
) -> list[str]:
    """拼咨询用的 goods_id 顺序。

    默认本单 goods_id 优先（已下单问网盘时信订单，不信整页误扫到的其它课）。
    纯咨询 S1 且聊天区有商品卡时，``prefer_chat_hints=True`` 让聊天卡优先于历史订单。
    """
    f = extract_order_goods(order)
    order_gid = (f["goods_id"] or "").strip()
    hints: list[str] = []
    for h in hint_goods_ids or []:
        hs = str(h or "").strip()
        if hs and hs not in hints:
            hints.append(hs)
    if prefer_chat_hints and hints:
        gids = hints[:]
        if order_gid and order_gid not in gids:
            gids.append(order_gid)
        return gids
    gids: list[str] = []
    if order_gid:
        gids.append(order_gid)
    for h in hints:
        if h not in gids:
            gids.append(h)
    return gids


_PAN_ANSWER_ALIASES: dict[str, str] = {
    "baidu": "百度网盘",
    "百度": "百度网盘",
    "百度盘": "百度网盘",
    "quark": "夸克网盘",
    "夸克": "夸克网盘",
    "夸克盘": "夸克网盘",
}


def _normalize_qa_pan_line(text: str) -> str:
    t = (text or "").strip()
    if not t:
        return t
    key = t.lower()
    if key in _PAN_ANSWER_ALIASES:
        return _PAN_ANSWER_ALIASES[key]
    if t in _PAN_ANSWER_ALIASES:
        return _PAN_ANSWER_ALIASES[t]
    return t


def _qa_score_for_text(r: Any, t: str) -> int:
    a = (r["answer"] or "").strip()
    if not a or text_contains_share_payload(a):
        return 0
    q = (r["question"] or "").strip()
    score = 0
    blob = q + a
    if _is_pan_question(t) and ("网盘" in blob or "百度" in blob or "夸克" in blob):
        score += 3
    if _is_size_question(t) and any(k in blob for k in ("G", "g", "体积", "多大")):
        score += 3
    if _is_subtitle_question(t) and ("字幕" in blob or "配音" in blob):
        score += 3
    if q and (q[:6] in t or t[:6] in q):
        score += 2
    return score


def _qa_answer_storewide(text: str) -> str:
    """全店 FAQ（catalog_id 为空）兜底，如「什么网盘→百度网盘」。"""
    try:
        rows = store_mod.get().list_qa_items()
    except Exception:
        return ""
    t = (text or "").strip()
    best = ""
    best_score = 0
    for r in rows:
        if not r["enabled"]:
            continue
        if r["catalog_id"] not in (None, 0, "", "0"):
            continue
        score = _qa_score_for_text(r, t)
        if score > best_score:
            best_score = score
            best = (r["answer"] or "").strip()
    return best if best_score > 0 else ""


def lookup_for_order(order: Any) -> CatalogItem | None:
    """按当前订单商品查映射，避免模型从全店索引误发其它课的资料。"""
    f = extract_order_goods(order)
    if not (f["goods_id"] or f["sku_id"] or f["goods_name"]):
        return None
    return lookup(
        goods_id=f["goods_id"] or None,
        sku_id=f["sku_id"] or None,
        goods_name=f["goods_name"] or None,
    )


def _is_pan_question(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if "网盘" in t:
        return True
    return any(k in t for k in ("百度还是夸克", "夸克还是百度", "什么盘"))


def _is_size_question(text: str) -> bool:
    t = (text or "").strip()
    return any(k in t for k in ("多大", "多少g", "多少G", "几g", "几G", "体积", "多大"))


def _is_subtitle_question(text: str) -> bool:
    t = (text or "").strip()
    return any(k in t for k in ("字幕", "配音"))


_AVAIL_PREFIX_RE = re.compile(
    r"^(请问|亲|你好|您好)?(店里|店铺|你们)?(有没有|有无|还有|有)",
)
_AVAIL_SUFFIX_RE = re.compile(r"(课程|课|资料|视频|教程|全套)?(吗|么|嘛)?$")
_STOCK_ONLY_RE = re.compile(r"^(还有货|有货|现货)(吗|么|嘛)?$")


def _is_availability_question(text: str) -> bool:
    """「有瑜伽课吗 / 有没有围棋」——按商品映射答有没有，不要回「收到啦」。"""
    t = re.sub(r"[?？！!。.\s]+", "", (text or "").strip())
    if not t:
        return False
    if _is_pan_question(t) or _is_size_question(t) or _is_subtitle_question(t):
        return False
    if _STOCK_ONLY_RE.fullmatch(t):
        return False
    if any(k in t for k in ("有没有", "有无", "卖不卖", "能买到")):
        return True
    return bool(re.match(r"^有.{1,24}(课|课程|资料|视频|教程)?(吗|么|嘛)$", t))


def _availability_topic(text: str) -> str:
    t = re.sub(r"[?？！!。.\s]+", "", (text or "").strip())
    t = _AVAIL_PREFIX_RE.sub("", t)
    t = _AVAIL_SUFFIX_RE.sub("", t)
    for noise in ("这个", "那种", "相关"):
        t = t.replace(noise, "")
    return t.strip()


def _catalog_short_title(item: CatalogItem) -> str:
    d = re.sub(r"https?://\S+", "", (item.description or item.title or "")).strip()
    d = d.split("\n")[0].strip()
    if len(d) > 28:
        d = d[:28]
    return d or "相关课程"


def lookup_by_topic(topic: str) -> CatalogItem | None:
    """用客户说的主题词在 description / share_body / 关键字里找一门课。"""
    topic = (topic or "").strip()
    if len(topic) < 2:
        return None
    try:
        rows = store_mod.get().list_catalog_items()
    except Exception:
        return None
    best_row = None
    best_score = 0
    for r in rows:
        hay = " ".join(
            [
                str(r["description"] or ""),
                str(r["share_body"] or ""),
                str(r["match_value"] or ""),
            ],
        )
        score = 0
        if topic in hay:
            score = 10 + len(topic)
        if str(r["match_type"] or "") == "keyword":
            for kw in str(r["match_value"] or "").split(","):
                k = kw.strip()
                if k and (k in topic or topic in k):
                    score = max(score, 20 + len(k))
        if score > best_score:
            best_score = score
            best_row = r
    if best_row is None or best_score < 10:
        return None
    return CatalogItem.from_row(best_row)


def _qa_row_matches_product(
    r: Any,
    *,
    catalog_id: int | None,
    goods_id: str,
    sku_id: str,
    goods_name: str,
) -> bool:
    """FAQ 是否绑在当前订单/映射商品上（按 catalog 主键或 goods_id/sku/关键字）。"""
    cid = r["catalog_id"]
    if cid in (None, 0, "", "0"):
        return False
    if catalog_id is not None and int(cid) == int(catalog_id):
        return True
    mt = str(r["cat_match_type"] or "").strip()
    mv = str(r["cat_match_value"] or "").strip()
    if not mt or not mv:
        return False
    gid = (goods_id or "").strip()
    sid = (sku_id or "").strip()
    name = (goods_name or "").strip()
    if gid and mt == "goods_id" and mv == gid:
        return True
    if sid and mt == "sku_id" and mv == sid:
        return True
    if mt == "keyword" and name:
        for kw in mv.split(","):
            k = kw.strip()
            if k and k in name:
                return True
    return False


def _qa_answer_for_catalog(
    text: str,
    *,
    catalog_id: int | None = None,
    goods_id: str = "",
    sku_id: str = "",
    goods_name: str = "",
) -> str:
    """从该商品 FAQ 里挑一条最贴问题的答复（不含网盘链接）。

    用 goods_id 对齐问答绑定，避免 find_catalog 没命中时丢掉知识库。
    """
    try:
        rows = store_mod.get().list_qa_items()
    except Exception:
        return ""
    t = (text or "").strip()
    best = ""
    best_score = 0
    for r in rows:
        if not r["enabled"]:
            continue
        if not _qa_row_matches_product(
            r,
            catalog_id=catalog_id,
            goods_id=goods_id,
            sku_id=sku_id,
            goods_name=goods_name,
        ):
            continue
        a = (r["answer"] or "").strip()
        if not a or text_contains_share_payload(a):
            continue
        q = (r["question"] or "").strip()
        score = _qa_score_for_text(r, t)
        if score > best_score:
            best_score = score
            best = a
    return best if best_score > 0 else ""


def consult_fact_reply(
    text: str,
    order: Any = None,
    *,
    hint_goods_ids: list[str] | None = None,
    prefer_chat_hints: bool = False,
) -> str | None:
    """咨询类事实问（有没有某课 / 网盘 / 字幕 / 体积）的程序口径。

    默认本单 goods_id 优先；纯咨询且聊天区有商品卡时可 ``prefer_chat_hints=True``。
    该商品 FAQ 优先；没有 FAQ 才用该 goods_id 映射的网盘类型；再无则全店 FAQ。
    """
    t = (text or "").strip()
    if not t:
        return None
    if _is_availability_question(t):
        topic = _availability_topic(t)
        item = lookup_by_topic(topic)
        if item is not None:
            title = _catalog_short_title(item)
            return f"亲，有的，店里有「{title}」，搜这个拍下核销就能拿资料～"
        return "亲，店里暂时没看到这个主题，您可以说说想学哪类～"
    if not (
        _is_pan_question(t) or _is_size_question(t) or _is_subtitle_question(t)
    ):
        return None
    f = extract_order_goods(order)
    gids = _ordered_consult_goods_ids(
        order, hint_goods_ids, prefer_chat_hints=prefer_chat_hints,
    )
    s = None
    try:
        s = store_mod.get()
    except Exception:
        s = None

    def _row_for(gid: str):
        if s is None:
            return None
        try:
            return s.find_catalog(
                goods_id=gid or None,
                sku_id=(f["sku_id"] or None) if gid == f["goods_id"] else None,
                goods_name=(f["goods_name"] or None) if gid == f["goods_id"] else None,
            )
        except Exception:
            return None

    order_gid = (f["goods_id"] or "").strip()
    order_row = _row_for(order_gid) if order_gid else None
    hint_list: list[str] = []
    for h in hint_goods_ids or []:
        hs = str(h or "").strip()
        if hs and hs not in hint_list:
            hint_list.append(hs)
    if prefer_chat_hints and hint_list:
        if order_gid and order_gid in hint_list:
            # 同一屏里混入多个商品 ID 时，只要包含本单且本单有映射，锁定本单，避免其它课 FAQ 抢答。
            if order_row is not None:
                fact_gids = [order_gid]
            else:
                fact_gids = hint_list + ([order_gid] if order_gid not in hint_list else [])
        else:
            fact_gids = hint_list + ([order_gid] if order_gid and order_gid not in hint_list else [])
    elif hint_list and order_gid and order_gid not in hint_list:
        # 聊天区商品卡与最新订单不是同一课 → 按聊天卡答（看国学卡问网盘不能答成上一单百度）
        fact_gids = hint_list + ([order_gid] if order_gid not in hint_list else [])
    elif order_gid and order_row is not None:
        fact_gids = [order_gid]
    elif order_gid:
        fact_gids = [order_gid]
    else:
        fact_gids = gids if gids else hint_list

    for gid in fact_gids:
        row = _row_for(gid)
        cid = int(row["id"]) if row is not None else None
        qa = _qa_answer_for_catalog(
            t,
            catalog_id=cid,
            goods_id=gid,
            sku_id=f["sku_id"] if gid == f["goods_id"] else "",
            goods_name=f["goods_name"] if gid == f["goods_id"] else "",
        )
        if qa:
            line = _normalize_qa_pan_line(qa.splitlines()[0].strip())
            if len(line) > 40:
                line = line[:40]
            return f"亲，{line}～" if not line.startswith("亲") else line

    for gid in fact_gids:
        row = _row_for(gid)
        item = CatalogItem.from_row(row) if row is not None else None
        if _is_pan_question(t) and item and item.pan_type:
            return f"亲，这课是{item.pan_type}发货哦～拍下核销后再发链接～"

    if not fact_gids:
        item = lookup_for_order(order)
        if _is_pan_question(t):
            if item and item.pan_type:
                return f"亲，这课是{item.pan_type}发货哦～拍下核销后再发链接～"
            sw = _qa_answer_storewide(t)
            if sw:
                line = _normalize_qa_pan_line(sw.splitlines()[0].strip())
                return f"亲，{line}～" if not line.startswith("亲") else line
            return "亲，按商品发对应网盘，拍下核销后发链接哦～"
    has_goods_context = bool(order_gid or hint_list or fact_gids)
    if _is_pan_question(t):
        if has_goods_context:
            return "亲，按商品发对应网盘，拍下核销后发链接哦～"
        sw = _qa_answer_storewide(t)
        if sw:
            line = _normalize_qa_pan_line(sw.splitlines()[0].strip())
            return f"亲，{line}～" if not line.startswith("亲") else line
        return "亲，按商品发对应网盘，拍下核销后发链接哦～"
    if _is_subtitle_question(t) or _is_size_question(t):
        return "亲，这课的字幕和体积以网盘里显示为准哦～"
    return None


def _share_url_key(text: str) -> str:
    u = extract_share_url(text)
    if not u:
        return ""
    return u.split("?", 1)[0].rstrip("/").lower()


def bind_send_parts_to_order(
    parts: list[str],
    order: Any,
) -> tuple[list[str], str]:
    """核销后：队列里必须是本单映射的 share_body，不得夹带其它商品网盘。

    返回 ``(新队列, 动作)``，动作为 ``kept`` / ``injected`` / ``replaced`` / ``miss``。
    """
    item = lookup_for_order(order)
    src = [p for p in (parts or []) if (p or "").strip()]
    if item is None:
        return src, "miss"
    correct = item.to_message()
    want = _share_url_key(correct) or _share_url_key(item.product_url)
    keep: list[str] = []
    shares: list[str] = []
    for p in src:
        if text_looks_like_share_delivery(p):
            shares.append(p)
        else:
            keep.append(p)
    if shares and want and all(_share_url_key(p) == want for p in shares):
        return src, "kept"
    keep.append(correct)
    return keep, ("replaced" if shares else "injected")


def all_items() -> list[dict[str, Any]]:
    """GUI 商品页 + 调试用。"""
    s = store_mod.get()
    out: list[dict[str, Any]] = []
    for r in s.list_catalog_items():
        rd = {k: r[k] for k in r.keys()}
        out.append(
            {
                "id": rd["id"],
                "match_type": rd["match_type"],
                "match_value": rd["match_value"],
                "share_body": rd.get("share_body") or "",
                "product_url": rd.get("product_url") or "",
                "description": rd.get("description") or "",
                "updated_at": rd["updated_at"],
            },
        )
    return out
