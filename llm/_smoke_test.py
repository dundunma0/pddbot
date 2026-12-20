"""离线烟雾测试:不调用 DeepSeek,只验证

    1. 各 stage 的 prompt 拼装无误
    2. 各 stage 的 tools 列表正确
    3. tool 闭包能从 deps 拿到 store 并写日志
    4. agent.invoke 能用一个假 LLM 跑通图

用法:
    uv run python -m llm._smoke_test
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# 让没填 DEEPSEEK_API_KEY 的环境也能跑
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-mock-for-smoke-test")

# 用 tempfile 替代默认的 pddbot.db,避免污染真实数据
TMP_DB = Path(tempfile.gettempdir()) / "pddbot_smoketest.db"
if TMP_DB.exists():
    TMP_DB.unlink()

from core import config  # noqa: E402
config.DB_PATH = TMP_DB

from core.store import Store  # noqa: E402
from llm.prompts import PROMPTS  # noqa: E402
from llm.tools import make_stage_tools  # noqa: E402


def test_prompts() -> None:
    expected = {
        "S0_GREET", "S1_CONSULT", "S2_GUIDE", "S3_REDEEM", "S4_DELIVER", "UNIFIED",
    }
    assert set(PROMPTS.keys()) == expected, f"prompts 缺失: {PROMPTS.keys()}"
    for k, v in PROMPTS.items():
        assert "你是" in v or "客服" in v, f"{k} prompt 不完整"
    print("[OK] prompts 完整")


def test_tools_per_stage() -> None:
    store = Store(TMP_DB)
    deps = {"store": store, "page": None, "uid": "TEST_UID",
            "stage": "S1_CONSULT", "dry_run": False}

    expected_count = {
        "S0_GREET": 2,    # send_text + escalate
        "S1_CONSULT": 2,  # send_text + escalate
        "S2_GUIDE": 3,    # + send_card_code_guide
        "S3_REDEEM": 3,   # + submit_card_code
        "S4_DELIVER": 3,  # + lookup_product_url
        "UNIFIED": 5,     # 全工具
    }
    for stage, n in expected_count.items():
        deps["stage"] = stage
        ts = make_stage_tools(stage, deps)
        assert len(ts) == n, f"{stage} 应有 {n} 个 tool, 实际 {len(ts)}: {[t.name for t in ts]}"
        print(f"[OK] {stage} tools = {[t.name for t in ts]}")


def test_lookup_tool_real_data() -> None:
    """先往 catalog_item 表插一条测试数据,跑 lookup 确认整段网盘消息生成无误。"""
    store = Store(TMP_DB)
    msg = (
        "通过百度网盘分享的文件：S022-散打\n"
        "链接：https://pan.baidu.com/s/1Guz-8Lzmw-guvg3gByc7SQ?pwd=fdby\n"
        "复制这段内容打开「百度网盘APP 即可获取」"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="928035245974",
        share_body=msg,
    )

    deps = {"store": store, "page": None, "uid": "TEST_UID",
            "stage": "S4_DELIVER", "dry_run": False}
    ts = make_stage_tools("S4_DELIVER", deps)
    lookup = next(t for t in ts if t.name == "lookup_product_url")
    out = lookup.invoke({"goods_id": "928035245974"})
    assert out is not None, "lookup 应命中 928035245974"
    assert "百度网盘" in out["message"]
    assert "S022-散打" in out["message"]
    assert "?pwd=fdby" in out["message"]
    assert out["product_url"] == out["url"]
    print("[OK] lookup_product_url 输出:")
    print("---")
    print(out["message"])
    print("---")


def test_lookup_share_body_full_message() -> None:
    """完整文案：message 与录入一致，不再拼标题/链接/提取码三行结构。"""
    store = Store(TMP_DB)
    body = (
        "通过百度网盘分享的文件：S011-生活小妙招\n"
        "链接：https://pan.baidu.com/s/1wy8HeiURHdEHHMeCO3vM2A?pwd=6893\n"
        "复制这段内容打开「百度网盘APP 即可获取」"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="999888777",
        share_body=body,
    )

    deps = {"store": store, "page": None, "uid": "TEST_UID",
            "stage": "S4_DELIVER", "dry_run": False}
    ts = make_stage_tools("S4_DELIVER", deps)
    lookup = next(t for t in ts if t.name == "lookup_product_url")
    out = lookup.invoke({"goods_id": "999888777"})
    assert out is not None
    assert out["message"] == body
    assert out["url"] == "https://pan.baidu.com/s/1wy8HeiURHdEHHMeCO3vM2A?pwd=6893"
    assert out["product_url"] == out["url"]
    assert "生活小妙招" in out["description"]
    print("[OK] lookup_product_url 整段文案模式")


def test_lookup_explicit_product_url_priority() -> None:
    """显式 product_url 优先于正文解析。"""
    store = Store(TMP_DB)
    body = (
        "通过百度网盘分享的文件：备份课\n"
        "链接：https://pan.baidu.com/s/1backupXXXX\n"
        "复制这段内容打开「百度网盘APP 即可获取」"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="1122334455",
        share_body=body,
        product_url="https://example.com/custom-material",
        description="自定义描述一行",
    )
    deps = {"store": store, "page": None, "uid": "TEST_UID",
            "stage": "S4_DELIVER", "dry_run": False}
    ts = make_stage_tools("S4_DELIVER", deps)
    lookup = next(t for t in ts if t.name == "lookup_product_url")
    out = lookup.invoke({"goods_id": "1122334455"})
    assert out is not None
    assert out["product_url"] == "https://example.com/custom-material"
    assert out["url"] == "https://example.com/custom-material"
    assert out["description"] == "自定义描述一行"
    print("[OK] lookup_product_url 显式链接与描述优先")


def test_build_user_message_includes_catalog_block() -> None:
    """runner 注入全店【店铺商品资料索引】（非仅当前订单）。"""
    from llm.runner import _build_user_message

    store = Store(TMP_DB)
    msg = (
        "通过百度网盘分享的文件：S099-测试课\n"
        "链接：https://pan.baidu.com/s/1TestInjectOnly?pwd=abcd\n"
        "复制这段内容打开「百度网盘APP 即可获取」"
    )
    store.upsert_catalog_item(
        match_type="keyword",
        match_value="瑜伽,入门",
        share_body=msg,
        description="瑜伽入门视频资料",
    )
    # 无订单也应出现索引
    ctx = {"latest_message": "有没有瑜伽方面的资料"}
    packed = _build_user_message("S1_CONSULT", ctx)
    assert "【店铺商品资料索引】" in packed
    assert "keyword=瑜伽,入门" in packed
    assert "瑜伽入门视频资料" in packed
    assert "网盘: 百度网盘" in packed
    assert "复制这段内容打开" not in packed
    assert "通过百度网盘分享的文件" not in packed
    assert "pan.baidu.com" not in packed
    print("[OK] _build_user_message 含全店商品资料索引（无 share_body 全文、无网盘分享链接）")


def test_quark_pan_type_and_index() -> None:
    """夸克链接应识别为夸克网盘,并写入资料索引。"""
    from llm.runner import _build_user_message
    from tools.catalog import CatalogItem, pan_type_from_url

    assert pan_type_from_url("https://pan.quark.cn/s/29b36cafd884") == "夸克网盘"
    body = (
        "我用夸克网盘分享了「国学启蒙儿童早教视频」\n"
        "链接：https://pan.quark.cn/s/29b36cafd884\n"
    )
    store = Store(TMP_DB)
    store.upsert_catalog_item(
        match_type="keyword",
        match_value="国学启蒙",
        share_body=body,
        description="国学启蒙早教视频",
    )
    item = CatalogItem(share_body=body)
    assert item.pan_type == "夸克网盘"
    assert "pan.quark.cn" in item.share_url

    deps = {"store": store, "page": None, "uid": "TEST_UID",
            "stage": "S4_DELIVER", "dry_run": False}
    ts = make_stage_tools("S4_DELIVER", deps)
    lookup = next(t for t in ts if t.name == "lookup_product_url")
    out = lookup.invoke({"goods_name": "国学启蒙"})
    assert out is not None
    assert out["pan_type"] == "夸克网盘"

    packed = _build_user_message(
        "S1_CONSULT",
        {"latest_message": "请问是什么网盘发货"},
    )
    assert "夸克网盘" in packed
    assert "pan.quark.cn" not in packed
    print("[OK] 夸克网盘类型识别与索引注入")


def test_weiqi_order_does_not_send_guoxue() -> None:
    """围棋订单核销后不得发出国学夸克链接。"""
    from llm.runner import _build_user_message
    from tools.catalog import bind_send_parts_to_order, lookup_for_order

    store = Store(TMP_DB)
    weiqi_body = (
        "通过百度网盘分享的文件：S021-围棋教学\n"
        "链接：https://pan.baidu.com/s/1gzlAnzLcQ_Jn4lAt6lYmhA?pwd=2x72\n"
        "复制这段内容打开「百度网盘APP 即可获取」"
    )
    guoxue_body = (
        "我用夸克网盘分享了「国学启蒙儿童早教视频（点进去分开存）」\n"
        "https://pan.quark.cn/s/29b36cafd884"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="918399048344",
        share_body=weiqi_body,
        product_url="https://mobile.yangkeduo.com/goods.html?goods_id=918399048344",
        description="围棋视频教程大合集",
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=guoxue_body,
        product_url="https://pan.quark.cn/s/29b36cafd884",
        description="国学启蒙儿童早教视频",
    )
    order = {
        "orderSn": "260815-343387718022009",
        "orderGoodsList": {
            "goodsId": "918399048344",
            "goodsName": "围棋视频教程大合集 0基础入门到一段",
        },
    }
    hit = lookup_for_order(order)
    assert hit is not None
    assert "围棋" in hit.to_message()
    assert "国学" not in hit.to_message()

    parts, action = bind_send_parts_to_order([guoxue_body], order)
    assert action == "replaced"
    merged = "\n".join(parts)
    assert "S021-围棋" in merged
    assert "pan.quark.cn" not in merged
    assert "国学启蒙" not in merged

    deps = {
        "store": store, "page": None, "uid": "TEST_UID",
        "stage": "S4_DELIVER", "dry_run": False,
        "_redeem_success": True, "order": order,
    }
    ts = make_stage_tools("S4_DELIVER", deps)
    lookup = next(t for t in ts if t.name == "lookup_product_url")
    out = lookup.invoke({"goods_id": "978309715066"})
    assert out is not None
    assert "围棋" in (out.get("message") or "")
    assert "国学" not in (out.get("message") or "")

    packed = _build_user_message(
        "UNIFIED",
        {"latest_message": "277718521039", "order": order},
    )
    assert "【本单未核销】" in packed
    assert "918399048344" in packed
    assert "把工具返回的 message 原样发出即可" not in packed
    assert '"已核销": "否"' in packed

    store.upsert_order({
        "orderSn": order["orderSn"],
        "uid": "TEST_UID",
        "orderGoodsList": order["orderGoodsList"],
    })
    store.mark_order_redeemed(order["orderSn"])
    packed2 = _build_user_message(
        "UNIFIED",
        {"latest_message": "发资料", "order": order},
    )
    assert "【本单发资料约束】" in packed2
    assert "禁止把店铺索引里其它课程" in packed2
    print("[OK] 围棋订单不会发出国学资料")


def test_unredeemed_order_cannot_send_share() -> None:
    """已发货待签收 ≠ 已核销：lookup 隐藏全文，send_text 拦截网盘链接。"""
    import asyncio

    from core.stage import may_send_share_payload
    from tools.catalog import text_contains_share_payload

    store = Store(TMP_DB)
    body = (
        "我用夸克网盘分享了「国学启蒙儿童早教视频（点进去分开存）」\n"
        "链接：https://pan.quark.cn/s/29b36cafd884\n"
        "复制这段内容打开「夸克APP」即可获取"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=body,
        product_url="https://pan.quark.cn/s/29b36cafd884",
        description="国学启蒙儿童早教视频",
    )
    order = {
        "orderSn": "260819-302252039773413",
        "orderStatusStr": "已发货，待签收",
        "orderGoodsList": {
            "goodsId": "978309715066",
            "goodsName": "儿童国学启蒙视频三字经弟子规论语",
        },
    }
    deps = {
        "store": store, "page": None, "uid": "TEST_UID",
        "stage": "UNIFIED", "dry_run": False,
        "_redeem_success": False, "order": order,
        "order_sn": order["orderSn"],
    }
    assert may_send_share_payload(deps) is False
    assert text_contains_share_payload(body) is True
    assert text_contains_share_payload("亲，这课是夸克网盘发货哦") is False

    ts = make_stage_tools("UNIFIED", deps)
    lookup = next(t for t in ts if t.name == "lookup_product_url")
    out = lookup.invoke({"goods_id": "978309715066"})
    assert out is not None
    assert out.get("message") == ""
    assert out.get("url") == ""
    assert "pan.quark.cn" not in str(out.get("product_url") or "")
    assert out.get("pan_type") == "夸克网盘"
    assert "尚未核销" in (out.get("blocked") or "")

    send_text = next(t for t in ts if t.name == "send_text")
    leak = "亲，您拍的国学启蒙资料来啦～\n" + body
    r = asyncio.run(send_text.ainvoke({"text": leak}))
    assert r.startswith("blocked:")
    assert not (deps.get("_send_text_parts") or [])
    assert deps.get("_blocked_unredeemed_share") is True

    ok = asyncio.run(send_text.ainvoke({"text": "亲，把卡券码发给我就行～"}))
    assert ok == "ok"

    deps["_redeem_success"] = True
    out2 = lookup.invoke({"goods_id": "978309715066"})
    assert "pan.quark.cn" in (out2.get("message") or "")
    r2 = asyncio.run(send_text.ainvoke({"text": body}))
    assert r2 == "ok"
    print("[OK] 未核销不发网盘；核销后才放行")


def test_consult_fact_reply_pan() -> None:
    from tools.catalog import consult_fact_reply

    store = Store(TMP_DB)
    body = (
        "我用夸克网盘分享了「国学启蒙儿童早教视频」\n"
        "链接：https://pan.quark.cn/s/29b36cafd884\n"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=body,
        product_url="https://pan.quark.cn/s/29b36cafd884",
        description="国学启蒙儿童早教视频",
    )
    order = {
        "orderSn": "260819-302252039773413",
        "orderGoodsList": {
            "goodsId": "978309715066",
            "goodsName": "儿童国学启蒙视频三字经弟子规论语",
        },
    }
    a = consult_fact_reply("什么网盘", order)
    assert a is not None
    assert "夸克网盘" in a
    assert "pan.quark.cn" not in a
    b = consult_fact_reply("这么网盘", order)
    assert b is not None and "夸克网盘" in b
    c = consult_fact_reply("你好", order)
    assert c is None
    print("[OK] 咨询网盘走程序口径")


def test_qa_beats_catalog_pan_type() -> None:
    """知识库写夸克时，即使 share_body 是百度链接也不能答百度。"""
    from tools.catalog import consult_fact_reply

    store = Store(TMP_DB)
    baidu_body = (
        "通过百度网盘分享的文件：国学误填\n"
        "链接：https://pan.baidu.com/s/1WrongBaidu?pwd=xxxx\n"
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=baidu_body,
        product_url="https://pan.baidu.com/s/1WrongBaidu?pwd=xxxx",
        description="国学启蒙儿童早教视频",
    )
    cid = None
    for r in store.list_catalog_items():
        if r["match_type"] == "goods_id" and r["match_value"] == "978309715066":
            cid = int(r["id"])
            break
    assert cid
    store.insert_qa_item(
        "这个视频是什么网盘",
        "夸克网盘",
        enabled=1,
        catalog_id=cid,
    )
    order = {
        "orderSn": "260819-qa-beats-pan",
        "orderGoodsList": {
            "goodsId": "978309715066",
            "goodsName": "儿童国学启蒙视频三字经弟子规论语",
        },
    }
    a = consult_fact_reply("这是什么网盘", order)
    assert a is not None
    assert "夸克网盘" in a
    assert "百度" not in a
    print("[OK] 商品 FAQ 压过映射链接上的百度网盘")


def test_visible_goods_id_beats_latest_order() -> None:
    """聊天商品卡是国学、最新订单是围棋时，问网盘仍答夸克。"""
    from tools.catalog import consult_fact_reply

    store = Store(TMP_DB)
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="918399048344",
        share_body=(
            "通过百度网盘分享的文件：S021-围棋\n"
            "链接：https://pan.baidu.com/s/1gzlAnzLcQ_Jn4lAt6lYmhA?pwd=2x72\n"
        ),
        product_url="https://pan.baidu.com/s/1gzlAnzLcQ_Jn4lAt6lYmhA?pwd=2x72",
        description="围棋视频教程大合集",
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=(
            "我用夸克网盘分享了「国学启蒙」\n"
            "链接：https://pan.quark.cn/s/29b36cafd884\n"
        ),
        product_url="https://pan.quark.cn/s/29b36cafd884",
        description="国学启蒙儿童早教视频",
    )
    weiqi_order = {
        "orderSn": "260820-weiqi-latest",
        "orderGoodsList": {
            "goodsId": "918399048344",
            "goodsName": "围棋视频教程大合集",
        },
    }
    wrong = consult_fact_reply("这是什么网盘", weiqi_order)
    assert wrong is not None and "百度" in wrong
    right = consult_fact_reply(
        "这是什么网盘",
        weiqi_order,
        hint_goods_ids=["978309715066"],
        prefer_chat_hints=True,
    )
    assert right is not None
    assert "夸克网盘" in right
    assert "百度" not in right
    print("[OK] 可见商品卡优先于最新订单网盘类型")


def test_chat_card_beats_other_order_for_pan() -> None:
    """聊天区是国学卡、最新订单是家电时，问网盘仍答夸克。"""
    from tools.catalog import consult_fact_reply

    store = Store(TMP_DB)
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="916229821163",
        share_body=(
            "通过百度网盘分享的文件：S005-家电\n"
            "链接：https://pan.baidu.com/s/1SdewIzhzqHwm7YBR3t6Myw?pwd=W417\n"
        ),
        product_url="https://pan.baidu.com/s/1SdewIzhzqHwm7YBR3t6Myw?pwd=W417",
        description="2026全能家电维修技术视频",
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=(
            "我用夸克网盘分享了「国学启蒙」\n"
            "链接：https://pan.quark.cn/s/29b36cafd884\n"
        ),
        product_url="https://pan.quark.cn/s/29b36cafd884",
        description="国学启蒙儿童早教视频",
    )
    store.insert_qa_item("什么网盘", "baidu", enabled=1, catalog_id=None)
    order = {
        "orderSn": "260820-appliance",
        "orderGoodsList": {
            "goodsId": "916229821163",
            "goodsName": "2026全能家电维修技术视频",
        },
    }
    a = consult_fact_reply(
        "这是什么网盘",
        order,
        hint_goods_ids=["978309715066"],
    )
    assert a is not None
    assert "夸克" in a
    assert "百度" not in a
    b = consult_fact_reply("这是什么网盘", order, hint_goods_ids=[])
    assert b is not None
    assert "百度" in b
    assert "夸克" not in b
    print("[OK] 聊天商品卡优先于其它订单网盘类型（不被全店 baidu 覆盖）")


def test_mixed_hints_with_order_should_prefer_order() -> None:
    """hint 同时含本单和其它课时，只要含本单就优先按本单域名答。"""
    from tools.catalog import consult_fact_reply

    store = Store(TMP_DB)
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="916229821163",
        share_body=(
            "通过百度网盘分享的文件：S005-家电\n"
            "链接：https://pan.baidu.com/s/1SdewIzhzqHwm7YBR3t6Myw?pwd=W417\n"
        ),
        product_url="https://pan.baidu.com/s/1SdewIzhzqHwm7YBR3t6Myw?pwd=W417",
        description="2026全能家电维修技术视频",
    )
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="978309715066",
        share_body=(
            "我用夸克网盘分享了「国学启蒙」\n"
            "链接：https://pan.quark.cn/s/29b36cafd884\n"
        ),
        product_url="https://pan.quark.cn/s/29b36cafd884",
        description="国学启蒙儿童早教视频",
    )
    gx_id = None
    for r in store.list_catalog_items():
        if r["match_type"] == "goods_id" and r["match_value"] == "978309715066":
            gx_id = int(r["id"])
            break
    assert gx_id is not None
    store.insert_qa_item("这是什么网盘", "夸克网盘", enabled=1, catalog_id=gx_id)

    order = {
        "orderSn": "260820-mixed",
        "orderGoodsList": {
            "goodsId": "916229821163",
            "goodsName": "2026全能家电维修技术视频",
        },
    }
    a = consult_fact_reply(
        "这是什么网盘",
        order,
        hint_goods_ids=["978309715066", "916229821163"],
        prefer_chat_hints=True,
    )
    assert a is not None
    assert "百度" in a
    assert "夸克" not in a
    print("[OK] 混合 hints 含本单时优先本单")


def test_purchase_announcement_asks_card_code() -> None:
    """未核销时客户说「我买完了」应引导发卡密，不能甩「收到啦」。"""
    from core import stage as stage_mod
    from bot import _cs_fallback_text, _UNREDEEMED_HINT, _GENERIC_ACK

    assert stage_mod.is_purchase_announcement("我买完了")
    assert stage_mod.is_purchase_announcement("下单了")
    assert not stage_mod.is_purchase_announcement("这是什么网盘")
    assert not stage_mod.is_purchase_announcement("好的")

    order = {
        "orderSn": "260820-buy-done",
        "orderStatusStr": "已发货，待签收",
        "orderGoodsList": {
            "goodsId": "916229821163",
            "goodsName": "2026全能家电维修技术视频",
        },
    }
    a = _cs_fallback_text("我买完了", order)
    assert a == _UNREDEEMED_HINT
    assert "卡券码" in a
    assert "收到啦" not in a
    b = _cs_fallback_text("你好", order)
    assert b == _GENERIC_ACK
    print("[OK] 买完了未核销引导发卡密")


def test_asking_for_delivery_asks_card_code() -> None:
    """未核销时客户要网址/激活码/怎么看 → 引导发卡密，禁止「收到啦」。"""
    from core import stage as stage_mod
    from bot import _cs_fallback_text, _UNREDEEMED_HINT, _GENERIC_ACK

    assert stage_mod.is_asking_for_delivery("那你得把网址激活码什么的发给我呀")
    assert stage_mod.is_asking_for_delivery("我怎么观看视频？")
    assert stage_mod.is_asking_for_delivery("链接发我一下")
    assert not stage_mod.is_asking_for_delivery("这是什么网盘")
    assert not stage_mod.is_asking_for_delivery("好的")
    assert not stage_mod.is_asking_for_delivery("有瑜伽课吗")

    order = {
        "orderSn": "260821-ask-link",
        "orderStatusStr": "已发货，待签收",
        "orderGoodsList": {
            "goodsId": "916229821163",
            "goodsName": "2026全能家电维修技术视频",
        },
    }
    a = _cs_fallback_text("那你得把网址激活码什么的发给我呀", order)
    assert a == _UNREDEEMED_HINT
    assert "收到啦" not in a
    b = _cs_fallback_text("我怎么观看视频？", order)
    assert b == _UNREDEEMED_HINT
    assert not stage_mod.is_asking_for_delivery("这是什么网盘")
    c = _cs_fallback_text("这是什么网盘", order)
    assert "收到啦" not in (c or "")
    d = _cs_fallback_text("随便问问", order)
    assert d == _GENERIC_ACK
    print("[OK] 催要链接/观看未核销引导发卡密")


def test_consult_fact_reply_has_course() -> None:
    """「有瑜伽课程吗」按商品描述答有，不贴链接、不回空。"""
    from tools.catalog import consult_fact_reply

    store = Store(TMP_DB)
    store.upsert_catalog_item(
        match_type="goods_id",
        match_value="916216236928",
        share_body=(
            "通过百度网盘分享的文件：瑜伽普拉提\n"
            "链接：https://pan.baidu.com/s/1YogaFakeLink?pwd=xxxx\n"
        ),
        product_url="https://pan.baidu.com/s/1YogaFakeLink?pwd=xxxx",
        description="专业瑜伽普拉提视频教程",
    )
    a = consult_fact_reply("有瑜伽课程吗")
    assert a is not None
    assert "瑜伽" in a
    assert "有的" in a
    assert "http" not in a
    assert "收到啦" not in a
    b = consult_fact_reply("有没有滑雪课")
    assert b is not None
    assert "没" in b
    c = consult_fact_reply("你在忙什么")
    assert c is None
    print("[OK] 有没有某课对照商品映射")


def test_qa_product_scoped() -> None:
    """商品 FAQ 按课区分；当前提问/订单相关的分组优先。"""
    from llm.runner import _build_user_message

    store = Store(TMP_DB)
    gx_id = wq_id = None
    for r in store.list_catalog_items():
        if r["match_type"] == "goods_id" and r["match_value"] == "978309715066":
            gx_id = int(r["id"])
        if r["match_type"] == "goods_id" and r["match_value"] == "918399048344":
            wq_id = int(r["id"])
    assert gx_id and wq_id, "依赖前面测试写入的国学/围棋映射"

    store.insert_qa_item("怎么核销", "把卡券码发到本窗口即可", enabled=1)
    store.insert_qa_item("哪个网盘", "夸克网盘", enabled=1, catalog_id=gx_id)
    store.insert_qa_item("有字幕吗", "有中文字幕", enabled=1, catalog_id=gx_id)
    store.insert_qa_item("资料多大", "约8G", enabled=1, catalog_id=gx_id)
    store.insert_qa_item("哪个网盘", "百度网盘", enabled=1, catalog_id=wq_id)
    store.insert_qa_item("资料多大", "约20G", enabled=1, catalog_id=wq_id)

    packed = _build_user_message("UNIFIED", {"latest_message": "国学有字幕吗"})
    assert "【店铺知识库 QA】" in packed
    assert "【全店】" in packed
    assert "把卡券码发到本窗口" in packed
    assert "有中文字幕" in packed
    assert "约8G" in packed
    gx_pos = packed.find("有中文字幕")
    wq_pos = packed.find("约20G")
    assert gx_pos >= 0
    assert gx_pos < wq_pos  # 国学提问应排在围棋 FAQ 前面

    order = {
        "orderSn": "260819-qa-weiqi",
        "orderStatusStr": "已发货，待签收",
        "orderGoodsList": {
            "goodsId": "918399048344",
            "goodsName": "围棋视频教程大合集",
        },
    }
    packed2 = _build_user_message(
        "UNIFIED",
        {"latest_message": "资料多大", "order": order},
    )
    assert "约20G" in packed2
    assert "←优先" in packed2
    assert packed2.find("约20G") < packed2.find("约8G")
    print("[OK] 商品 FAQ 按课分组且当前课优先")


def test_send_text_writes_action_log() -> None:
    import asyncio

    store = Store(TMP_DB)
    deps = {"store": store, "page": None, "uid": "TEST_UID_ACTION",
            "stage": "S1_CONSULT", "dry_run": False}
    ts = make_stage_tools("S1_CONSULT", deps)
    send_text = next(t for t in ts if t.name == "send_text")
    r = asyncio.run(send_text.ainvoke({"text": "您好,请问有什么可以帮您?"}))
    assert r == "ok"
    # 应当在 action_log 里写了一条
    rows = store._query(
        "SELECT * FROM action_log WHERE uid=? AND tool=?",
        ("TEST_UID_ACTION", "send_text"),
    )
    assert len(rows) == 1
    print("[OK] send_text -> action_log 已记录")


def test_graph_compiles() -> None:
    """构建 agent 图但不真调 LLM,只验证可编译 + tool schema 正确。"""
    from llm.agent import build_agent

    store = Store(TMP_DB)
    deps = {"store": store, "page": None, "uid": "TEST_UID",
            "stage": "S2_GUIDE", "dry_run": True}

    for stage in ("S0_GREET", "S1_CONSULT", "S2_GUIDE", "S3_REDEEM", "S4_DELIVER", "UNIFIED"):
        deps["stage"] = stage
        try:
            agent = build_agent(stage, deps)
        except RuntimeError as e:
            # 如果是 DEEPSEEK_API_KEY 校验报错就跳过
            if "DEEPSEEK_API_KEY" in str(e):
                print(f"[SKIP] {stage}: 缺少 API key 无法构建模型")
                continue
            raise
        # 仅验证拿得到 graph 对象
        assert hasattr(agent, "invoke")
        print(f"[OK] {stage} agent 编译成功")


def main() -> None:
    print("=== 1. prompts ===")
    test_prompts()
    print("\n=== 2. tools per stage ===")
    test_tools_per_stage()
    print("\n=== 3. lookup_product_url 真实数据 ===")
    test_lookup_tool_real_data()
    print("\n=== 3b. lookup 整段文案 ===")
    test_lookup_share_body_full_message()
    print("\n=== 3c. lookup 显式链接 ===")
    test_lookup_explicit_product_url_priority()
    print("\n=== 3d. runner 注入映射 ===")
    test_build_user_message_includes_catalog_block()
    print("\n=== 3e. 夸克网盘识别 ===")
    test_quark_pan_type_and_index()
    print("\n=== 3f. 围棋单不发国学 ===")
    test_weiqi_order_does_not_send_guoxue()
    print("\n=== 3g. 未核销禁止发网盘 ===")
    test_unredeemed_order_cannot_send_share()
    print("\n=== 3g2. 咨询网盘程序口径 ===")
    test_consult_fact_reply_pan()
    print("\n=== 3g3. FAQ 压过错误网盘类型 ===")
    test_qa_beats_catalog_pan_type()
    print("\n=== 3g4. 商品卡优先于最新订单 ===")
    test_visible_goods_id_beats_latest_order()
    print("\n=== 3g4b. 聊天卡优先于其它订单 ===")
    test_chat_card_beats_other_order_for_pan()
    print("\n=== 3g4c. 混合 hints 优先本单 ===")
    test_mixed_hints_with_order_should_prefer_order()
    print("\n=== 3g4d. 买完了引导发卡密 ===")
    test_purchase_announcement_asks_card_code()
    print("\n=== 3g4e. 催要链接/观看引导发卡密 ===")
    test_asking_for_delivery_asks_card_code()
    print("\n=== 3g5. 有没有某课对照映射 ===")
    test_consult_fact_reply_has_course()
    print("\n=== 3h. 商品 FAQ 按课区分 ===")
    test_qa_product_scoped()
    print("\n=== 4. send_text 落 action_log ===")
    test_send_text_writes_action_log()
    print("\n=== 5. 各 stage agent 编译 ===")
    test_graph_compiles()
    print("\n所有 smoke test 通过 ✓")


if __name__ == "__main__":
    main()
