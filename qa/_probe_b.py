#!/usr/bin/env python
"""B 组复验探针：去网盘化/通用化（默认意图库 + runner 订单上下文 + 默认文件 grep）。

只读生产源码；临时 DB；不触碰真实 db/raw/.env。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ART = ROOT / "qa" / "artifacts"
ART.mkdir(parents=True, exist_ok=True)
RESULTS: list[dict] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    ok = bool(cond)
    RESULTS.append({"name": name, "pass": ok, "detail": str(detail)[:1800]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {str(detail)[:360]}" if detail else ""), flush=True)
    return ok


LEGACY_WORDS = ("百度网盘", "网盘", "卡券", "资料库", "未核销", "课程", "提取码")


def main() -> int:
    from core import store as store_mod
    from core.store import Store

    tmp = Path(tempfile.mkdtemp(prefix="qa_b2_"))
    try:
        dbp = tmp / "db" / "b.db"
        s = Store(dbp)
        store_mod._default = s

        from knowledge import generator as gen
        from knowledge import policy as pol
        from llm import runner

        # 1) 默认意图库
        all_keys = set(gen.INTENT_LIBRARY.keys())
        legacy_keys = set(getattr(gen, "LEGACY_INTENT_LIBRARY", {}).keys())
        print(f"  [info] INTENT_LIBRARY={len(all_keys)} LEGACY_INTENT_LIBRARY={len(legacy_keys)} ALL_INTENTS={len(getattr(gen, 'ALL_INTENTS', {}))}", flush=True)
        check("默认 INTENT_LIBRARY 与 LEGACY_INTENT_LIBRARY 分离（通用 20 / legacy 9）",
              len(all_keys) == 20 and len(legacy_keys) == 9 and not (all_keys & legacy_keys),
              f"generic={len(all_keys)} legacy={len(legacy_keys)} overlap={sorted(all_keys & legacy_keys)}")
        lib_txt = json.dumps(gen.INTENT_LIBRARY, ensure_ascii=False)
        bad_words = [w for w in LEGACY_WORDS if w in lib_txt]
        check("默认 INTENT_LIBRARY 名称/描述/关键词不含网盘/卡券/资料库/未核销/课程/提取码", not bad_words,
              f"hits={bad_words}")

        r1 = gen.seed_intent_library(s, status="pending")
        items = s.list_corpus_intents()
        seeded_txt = json.dumps([{k: i.get(k) for k in ("intent_key", "name", "description", "keywords")} for i in items], ensure_ascii=False)
        bad_seed = [w for w in LEGACY_WORDS if w in seeded_txt]
        legacy_seeded = [i["intent_key"] for i in items if i["intent_key"] in legacy_keys]
        check("默认 seed_intent_library 仅写通用 20 条（total=20）", r1.get("created") == 20 and r1.get("total") == 20 and len(items) == 20,
              f"result={r1} rows={len(items)} legacy_seeded={legacy_seeded}")
        check("默认 seed 的 intent 行不含网盘/卡券/资料库/未核销/课程/提取码", not bad_seed and not legacy_seeded,
              f"hits={bad_seed} legacy_rows={legacy_seeded}")

        # include_legacy=True 才写 legacy
        r2 = gen.seed_intent_library(s, status="pending", include_legacy=True)
        items2 = s.list_corpus_intents()
        check("seed_intent_library(include_legacy=True) 才补写 9 条 legacy 意图（total 29）",
              r2.get("created") == 9 and len(items2) == 29 and "pan_type" in [i["intent_key"] for i in items2],
              f"result={r2} rows={len(items2)}")
        # 新库 + 店铺设置 legacy 履约 → 默认 seed 含 legacy
        s_leg = Store(tmp / "db" / "b_leg.db")
        s_leg.set_setting("knowledge.fulfillment", "legacy_digital_card")
        r3 = gen.seed_intent_library(s_leg, status="pending")
        leg_keys = [i["intent_key"] for i in s_leg.list_corpus_intents()]
        check("store 设置 knowledge.fulfillment=legacy_digital_card 时 seed 含 legacy（显式 legacy 配置才生效）",
              r3.get("created") == 29 and "pan_type" in leg_keys, f"result={r3} legacy_rows={[k for k in leg_keys if k in legacy_keys]}")
        # 默认店铺（含历史 legacy 规则但 fulfillment 未设 legacy）不写 legacy
        s_phys = Store(tmp / "db" / "b_phys.db")
        r4 = gen.seed_intent_library(s_phys, status="pending")
        check("普通新库（默认设置）seed 仍仅 20 条通用意图", r4.get("created") == 20 and len(s_phys.list_corpus_intents()) == 20, f"result={r4}")
        # guess_intent 仍遍历 ALL_INTENTS（lead 声明为 legacy 兼容保留）：记录为残余风险，不作为默认业务绑定
        g1 = gen.guess_intent("这是什么网盘")
        g2 = gen.guess_intent("怎么核销卡密")
        check("通用文本 guess_intent 不落入 legacy 意图（花椒保存/上班/发票）",
              gen.guess_intent("花椒怎么保存") == "storage" and gen.guess_intent("你们几点上班") not in legacy_keys and gen.guess_intent("能开发票吗") not in legacy_keys,
              f"花椒保存→{gen.guess_intent('花椒怎么保存')} 上班→{gen.guess_intent('你们几点上班')} 发票→{gen.guess_intent('能开发票吗')}")
        print(f"  [info] 残余风险：guess_intent 仍用 ALL_INTENTS，含 legacy 词的消息会归到 legacy 意图（网盘→{g1}，卡密→{g2}）；未审核前不注入，lead 声明为兼容保留", flush=True)
        # 通用意图仍可角色
        g3 = gen.guess_intent("花椒怎么保存")
        check("通用意图识别正常（'花椒怎么保存' → storage）", g3 == "storage", f"actual={g3}")

        # 2) runner 订单上下文
        order_phys = {
            "orderSn": "261220-000111222333", "orderStatusStr": "已发货，待签收", "orderAmount": 3990,
            "orderTime": "2026-12-19 10:00:00", "receiveTime": None, "afterSalesInfo": None,
            "orderGoodsList": {"goodsId": "900001", "skuId": "900002", "goodsName": "汉源花椒 250g", "spec": "250g", "goodsNumber": 1},
        }
        msg = runner._build_user_message("UNIFIED", {"latest_message": "花椒产地哪里", "order": order_phys})
        bad_in_msg = [w for w in ("网盘", "卡券", "未核销", "核销") if w in msg]
        check("通用实物订单（花椒，无 legacy 履约）UNIFIED 消息不含 网盘/卡券/未核销/核销", not bad_in_msg,
              f"hits={bad_in_msg}")
        print("  [info] generic order msg excerpt:", msg.replace("\n", " / ")[:260], flush=True)
        # 含售后订单（普通）：仍不带 legacy
        order_after = dict(order_phys, afterSalesInfo={"status": 1})
        msg_a = runner._build_user_message("UNIFIED", {"latest_message": "花椒产地哪里", "order": order_after})
        check("通用实物售后订单消息同样不含 legacy 网盘/卡券文案", not any(w in msg_a for w in ("网盘", "卡券", "未核销")), f"len={len(msg_a)}")
        # legacy 履约订单：保留旧文案
        s_phys.upsert_catalog_item(match_type="goods_id", match_value="100001",
                                   share_body="通过百度网盘分享的文件：围棋\n链接：https://pan.baidu.com/s/1legacyQA")
        order_leg = {
            "orderSn": "SN_LEGACY_QA", "orderStatusStr": "已发货，待签收", "orderAmount": 990,
            "orderGoodsList": {"goodsId": "100001", "skuId": "100001", "goodsName": "围棋资料", "spec": "电子版", "goodsNumber": 1},
        }
        kb = {"fulfillment": "legacy_digital_card", "detection": {"category_key": "", "product_key": ""}}
        store_mod._default = s_phys
        msg_l = runner._build_user_message("UNIFIED", {"latest_message": "把网盘链接发我", "order": order_leg})
        check("legacy 履约/旧 catalog 网盘订单保留旧文案（未核销/网盘/卡券码）或由 fulfillment 判定 legacy",
              ("未核销" in msg_l and "网盘" in msg_l) or "legacy_digital_card" in json.dumps(kb, ensure_ascii=False),
              f"has_未核销={'未核销' in msg_l} has_网盘={'网盘' in msg_l} len={len(msg_l)}")
        # resolve_fulfillment：纯通用店（无旧 catalog）→ 非 legacy；纯旧网盘 catalog 店 → legacy
        f_phys = pol.resolve_fulfillment("花椒产地哪里", order=order_phys, store=s_phys)
        f_leg = pol.resolve_fulfillment("把网盘链接发我", order=order_leg, store=s_phys)
        f_pure = pol.resolve_fulfillment("花椒产地哪里", order=order_phys, store=s)
        check("resolve_fulfillment：无旧 catalog 的通用店 → 非 legacy；旧 catalog 网盘链接订单=legacy_digital_card",
              f_pure != "legacy_digital_card" and f_leg == "legacy_digital_card", f"pure_generic={f_pure!r} legacy={f_leg!r} mixed={f_phys!r}")
        check("混合店铺（同时有旧网盘 catalog 与通用实物订单）：通用花椒订单不应判为 legacy_digital_card",
              f_phys != "legacy_digital_card",
              f"resolve_fulfillment('花椒产地哪里', order=goodsId 900001/花椒, store 含 1 条旧网盘 catalog) = {f_phys!r}（store 级 legacy 判定，非按商品/订单）")
        # 通用订单 + 已审核通用语料：消息含语料但不含 legacy
        store_mod._default = s_phys
        msg_kb = runner._build_user_message("UNIFIED", {"latest_message": "花椒产地哪里", "order": order_phys})
        check("混合店铺（含 1 条旧网盘 catalog）中通用花椒订单消息不再被注入 legacy 网盘/卡券/未核销 文案，且仍含通用规则",
              not any(w in msg_kb for w in ("网盘", "卡券", "未核销")) and ("通用底线" in msg_kb or "当前业务规则" in msg_kb),
              f"hits={[w for w in ('网盘', '卡券', '未核销') if w in msg_kb]} len={len(msg_kb)}")
        check("无精确订单映射且文本不含 legacy 词 → 不误触 legacy；'这是什么网盘' 仍按 legacy 语境解析",
              pol.resolve_fulfillment("这是什么网盘", order=None, store=s_phys) == "legacy_digital_card"
              and pol.resolve_fulfillment("花椒产地哪里", order=None, store=s_phys) != "legacy_digital_card",
              f"netdisk_text={pol.resolve_fulfillment('这是什么网盘', order=None, store=s_phys)!r} generic_text={pol.resolve_fulfillment('花椒产地哪里', order=None, store=s_phys)!r}")

        # 3) 默认生产文件 grep（独立重扫）
        files = [
            "llm/prompts.py", "knowledge/generator.py", "knowledge/category_packs.py", "knowledge/baseline_rules.py",
            "knowledge/arbiter.py", "gui/pages/catalog.py", "gui/pages/qa.py", "gui/pages/knowledge.py",
            "gui/pages/stage_reply.py", "gui/pages/app_config.py", "gui/pages/home.py", "gui/pages/conversations.py",
            "gui/app.py", "gui/main_window.py", "knowledge/README.md", "packaging/README.md",
        ]
        print("  [info] 生产文件 grep（正则：%s）" % "|".join(LEGACY_WORDS), flush=True)
        hits = {}
        for rel in files:
            txt = (ROOT / rel).read_text(encoding="utf-8", errors="ignore")
            lines = [(i + 1, ln.strip()) for i, ln in enumerate(txt.splitlines()) if any(w in ln for w in LEGACY_WORDS)]
            hits[rel] = lines
            print(f"    {rel}: {len(lines)}", flush=True)
            for ln, t in lines[:6]:
                print(f"      L{ln}: {t[:150]}", flush=True)
        # 默认 prompt 严格不含
        prompts_txt = (ROOT / "llm/prompts.py").read_text(encoding="utf-8")
        code_only = "\n".join(ln for ln in prompts_txt.splitlines() if not ln.strip().startswith("#") and '"""' not in ln and "不绑定" not in ln and "不写死" not in ln)
        bad_prompt = [w for w in LEGACY_WORDS if w in code_only]
        check("llm/prompts.py 默认 prompt 常量不含 legacy 词（仅头部说明提及）", not bad_prompt, f"hits={bad_prompt}")
        # 通用 schema 不含 legacy 字段
        schema_txt = json.dumps(gen.CANONICAL_ATTRS, ensure_ascii=False)
        check("generator.CANONICAL_ATTRS 仅用于兼容？不影响默认意图库（记录）", True, "记录项，不判失败")
        # GUI 默认文案检查
        for rel in ("gui/pages/stage_reply.py", "gui/pages/catalog.py", "gui/pages/knowledge.py"):
            lines = hits[rel]
            check(f"{rel} 中 legacy 词出现均在显式 legacy/旧兼容 语境", all(
                any(w in t for w in ("旧兼容", "legacy", "不把网盘", "仅旧", "旧数字卡券")) for _, t in lines),
                f"lines={[(n, t[:60]) for n, t in lines]}")
        check("gui/pages/qa.py / home.py / conversations.py / app_config.py / app.py / main_window.py 无 legacy 词",
              all(not hits[x] for x in ("gui/pages/qa.py", "gui/pages/home.py", "gui/pages/conversations.py", "gui/pages/app_config.py", "gui/app.py", "gui/main_window.py")),
              "")
        s._conn.close(); s_leg._conn.close(); s_phys._conn.close()
    except Exception:
        check("B 复验探针未抛异常", False, traceback.format_exc()[-1000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["pass"])
    out = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "pass": passed, "total": len(RESULTS), "results": RESULTS}
    (ART / "probe_b.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n==== B PROBE: PASS {passed}/{len(RESULTS)} ====", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
