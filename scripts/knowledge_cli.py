"""知识库 CLI（JSON 输出，便于脚本/GUI 之外的命令行复核）

用法：
    python scripts/knowledge_cli.py --db path/to.db --raw-dir path/to/raw_chats <cmd> ...
常用：
    probe / api-clues
    import-chat --uid U1 --from TS --to TS
    import-file chat.json --source workbench_export
    corpus-import pack.json [--conflict-policy skip|update|error]
    corpus-export out.json --format json|jsonl|csv
    generate-corpus [--llm] / generate-products [--llm]
    list-corpus [--status pending|approved|rejected]
    review-corpus ID approve|reject|reset [--by NAME] [--note TEXT]
    list-products / review-product ID approve|reject|reset
    classify TEXT [--goods-id G] [--sku-id S]
    preview TEXT [--goods-id G] [--sku-id S]
    policy TEXT [--redeemed yes|no]
    stats

不指定 --db 时使用 pddbot 默认数据库（只读命令安全；导入会写入默认 DB 与 raw_chats）。
测试/演示请显式指定 --db 临时库与 --raw-dir 临时目录。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.store import Store  # noqa: E402
from knowledge import policy as policy_mod  # noqa: E402
from knowledge import service as ks  # noqa: E402


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _parse_int(v: str | None) -> int | None:
    if v is None or str(v).strip() == "":
        return None
    try:
        return int(v)
    except ValueError:
        raise SystemExit(f"参数需要整数: {v!r}")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="pddbot 知识库命令行（JSON 输出）")
    ap.add_argument("--db", default=None, help="临时/指定 SQLite 路径（缺省用默认库）")
    ap.add_argument("--raw-dir", default=None, help="raw_chats 归档根目录（缺省默认）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="只读探测 PddWorkbench")
    p.add_argument("--no-process", action="store_true")
    p.add_argument("--no-scan", action="store_true")
    p.add_argument("--exe", default=None)
    p.add_argument("--version-dir", default=None)
    p.add_argument("--user-data-dir", default=None)
    p.add_argument("--wbchat-data-dir", default=None)

    sub.add_parser("api-clues", help="只读扫描插件 JS 的 API 端点线索")

    p = sub.add_parser("import-chat", help="从 pddbot chat_message 导出不可变快照并派生")
    p.add_argument("--uid", default=None)
    p.add_argument("--from", dest="ts_from", default=None)
    p.add_argument("--to", dest="ts_to", default=None)
    p.add_argument("--limit", default=None)

    p = sub.add_parser("import-file", help="导入聊天导出文件 JSON/JSONL/CSV/TXT")
    p.add_argument("path")
    p.add_argument("--source", default=None)
    p.add_argument("--format", dest="fmt", default=None)

    p = sub.add_parser("import-text", help="导入剪贴板/纯文本")
    p.add_argument("--file", required=True, help="含文本的文件（UTF-8）")
    p.add_argument("--source", default="clipboard")
    p.add_argument("--name", default="clipboard.txt")

    p = sub.add_parser("corpus-import", help="导入语料包 JSON/JSONL/CSV")
    p.add_argument("path")
    p.add_argument("--format", dest="fmt", default=None)
    p.add_argument("--status", default="pending", help="包内未声明状态时的默认状态")
    p.add_argument("--force-status", default=None, choices=["pending", "approved", "rejected"])
    p.add_argument("--conflict-policy", default="skip", choices=["skip", "update", "error"])
    p.add_argument("--pack-key", default=None)
    p.add_argument("--pack-name", default=None)
    p.add_argument("--pack-version", default=None)

    p = sub.add_parser("corpus-export", help="导出语料包")
    p.add_argument("out")
    p.add_argument("--format", dest="fmt", default=None, choices=["json", "jsonl", "csv"])
    p.add_argument("--status", default=None)
    p.add_argument("--category-key", default=None)
    p.add_argument("--product-key", default=None)
    p.add_argument("--pack-key", default="local")
    p.add_argument("--pack-name", default="店铺语料包")
    p.add_argument("--pack-version", default="1.0")

    p = sub.add_parser("generate-corpus", help="从配对聚类生成语料条目草稿")
    p.add_argument("--llm", action="store_true")
    p = sub.add_parser("generate-products", help="生成/补全商品知识草稿")
    p.add_argument("--llm", action="store_true")
    p = sub.add_parser("generate-all", help="顺序生成商品+语料草稿")
    p.add_argument("--llm", action="store_true")

    p = sub.add_parser("list-corpus", help="列出语料条目")
    p.add_argument("--status", default=None)
    p.add_argument("--category-key", default=None)
    p.add_argument("--product-key", default=None)
    p.add_argument("--intent-key", default=None)

    p = sub.add_parser("review-corpus", help="审核语料条目")
    p.add_argument("id", type=int)
    p.add_argument("action", choices=["approve", "reject", "reset"])
    p.add_argument("--by", default="cli")
    p.add_argument("--note", default="")

    p = sub.add_parser("edit-corpus", help="编辑语料条目（fields-json，编辑后回 pending）")
    p.add_argument("id", type=int)
    p.add_argument("--fields-json", required=True)

    p = sub.add_parser("list-products", help="列出商品档案")
    p.add_argument("--status", default=None)
    p.add_argument("--category-key", default=None)

    p = sub.add_parser("review-product", help="审核商品档案")
    p.add_argument("id", type=int)
    p.add_argument("action", choices=["approve", "reject", "reset"])
    p.add_argument("--by", default="cli")
    p.add_argument("--note", default="")

    p = sub.add_parser("edit-product", help="编辑商品档案（fields-json）")
    p.add_argument("id", type=int)
    p.add_argument("--fields-json", required=True)

    sub.add_parser("list-categories", help="列出商品类别")
    sub.add_parser("list-intents", help="列出意图")
    p = sub.add_parser("list-gaps", help="列出数据缺口/冲突")
    p.add_argument("--status", default=None)
    p.add_argument("--kind", default=None)

    p = sub.add_parser("resolve-gap", help="标记缺口/冲突状态")
    p.add_argument("id", type=int)
    p.add_argument("status", choices=["open", "resolved", "dismissed"])

    p = sub.add_parser("review-intent", help="审核意图")
    p.add_argument("id", type=int)
    p.add_argument("action", choices=["approve", "reject", "reset"])
    p.add_argument("--by", default="cli")
    p.add_argument("--note", default="")

    p = sub.add_parser("review-category", help="审核类别")
    p.add_argument("id", type=int)
    p.add_argument("action", choices=["approve", "reject", "reset"])
    p.add_argument("--by", default="cli")
    p.add_argument("--note", default="")

    p = sub.add_parser("classify", help="商品上下文 + 意图识别")
    p.add_argument("text")
    p.add_argument("--goods-id", default="")
    p.add_argument("--sku-id", default="")

    p = sub.add_parser("preview", help="注入预览（与 runner 相同检索）")
    p.add_argument("text")
    p.add_argument("--goods-id", default="")
    p.add_argument("--sku-id", default="")

    p = sub.add_parser("policy", help="边界策略评估")
    p.add_argument("text")
    p.add_argument("--redeemed", choices=["yes", "no"], default=None)
    p.add_argument("--category-key", default="")
    p.add_argument("--product-key", default="")
    p.add_argument("--fulfillment", default="")

    p = sub.add_parser("seed-packs", help="导入可选内置品类样例包（花椒/面包/电器）")
    p.add_argument("--status", default="pending", choices=["pending", "approved"])

    p = sub.add_parser("generate-policy", help="从聊天记录学习边界规则草稿（待审核）")

    p = sub.add_parser("list-policy", help="列出边界规则（通用底线/品类/商品/店铺/LLM建议）")
    p.add_argument("--status", default=None)
    p.add_argument("--scope", default=None)
    p.add_argument("--category-key", default=None)
    p.add_argument("--fulfillment", default=None)

    p = sub.add_parser("review-policy", help="审核边界规则")
    p.add_argument("id", type=int)
    p.add_argument("action", choices=["approve", "reject", "reset"])
    p.add_argument("--by", default="cli")
    p.add_argument("--note", default="")

    p = sub.add_parser("enable-policy", help="启用/停用边界规则")
    p.add_argument("id", type=int)
    p.add_argument("--on", action="store_true")

    p = sub.add_parser("edit-policy", help="编辑边界规则（fields-json）")
    p.add_argument("id", type=int)
    p.add_argument("--fields-json", required=True)

    p = sub.add_parser("policy-export", help="导出边界规则包")
    p.add_argument("out")
    p.add_argument("--format", dest="fmt", default=None, choices=["json", "jsonl", "csv"])
    p.add_argument("--status", default=None)
    p.add_argument("--scope", default=None)
    p.add_argument("--category-key", default=None)
    p.add_argument("--fulfillment", default=None)
    p.add_argument("--pack-key", default="policy")
    p.add_argument("--pack-name", default="边界规则包")
    p.add_argument("--pack-version", default="1.0")

    p = sub.add_parser("policy-import", help="导入边界规则包（默认 pending）")
    p.add_argument("path")
    p.add_argument("--format", dest="fmt", default=None, choices=["json", "jsonl", "csv"])
    p.add_argument("--status", default="pending")
    p.add_argument("--conflict-policy", default="skip", choices=["skip", "update", "error"])

    p = sub.add_parser("adjudicate", help="LLM 动态边界判定（需 API key；--offline 走确定性 fallback）")
    p.add_argument("text")
    p.add_argument("--category-key", default="")
    p.add_argument("--product-key", default="")
    p.add_argument("--fulfillment", default="")
    p.add_argument("--offline", action="store_true")
    p.add_argument("--record", action="store_true")

    p = sub.add_parser("stats", help="知识库统计")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    store = Store(args.db) if args.db else None
    raw_dir = args.raw_dir
    s = store if store is not None else ks._s(None)
    try:
        cmd = args.cmd
        if cmd == "probe":
            out = ks.workbench_status(
                exe_path=args.exe, version_dir=args.version_dir,
                user_data_dir=args.user_data_dir, wbchat_data_dir=args.wbchat_data_dir,
                process_check=not args.no_process, scan_api=not args.no_scan,
            )
        elif cmd == "api-clues":
            out = ks.discover_api_clues_detail()
        elif cmd == "import-chat":
            out = ks.import_chat_messages(
                store=s, uid=args.uid, ts_from=_parse_int(args.ts_from),
                ts_to=_parse_int(args.ts_to), limit=_parse_int(args.limit),
                archive_root=raw_dir,
            )
        elif cmd == "import-file":
            out = ks.import_file(args.path, store=s, source=args.source, archive_root=raw_dir, fmt=args.fmt)
        elif cmd == "import-text":
            text = Path(args.file).read_text(encoding="utf-8")
            out = ks.import_text(text, store=s, source=args.source, original_name=args.name, archive_root=raw_dir)
        elif cmd == "corpus-import":
            meta = {}
            if args.pack_key:
                meta["pack_key"] = args.pack_key
            if args.pack_name:
                meta["name"] = args.pack_name
            if args.pack_version:
                meta["version"] = args.pack_version
            out = ks.import_corpus_pack(
                s, path=args.path, fmt=args.fmt, default_status=args.status,
                force_status=args.force_status, conflict_policy=args.conflict_policy,
                pack_meta=meta or None, imported_by="cli",
            )
        elif cmd == "corpus-export":
            path = ks.export_corpus_pack_to_file(
                args.out, s, fmt=args.fmt, status=args.status,
                category_key=args.category_key, product_key=args.product_key,
                pack_key=args.pack_key, pack_name=args.pack_name, pack_version=args.pack_version,
            )
            out = {"ok": True, "path": path}
        elif cmd == "generate-corpus":
            out = ks.generate_corpus_drafts(s, use_llm=args.llm)
        elif cmd == "generate-products":
            out = ks.generate_product_drafts(s, use_llm=args.llm)
        elif cmd == "generate-all":
            out = ks.generate_all_drafts(s, use_llm=args.llm)
        elif cmd == "list-corpus":
            out = ks.list_corpus(
                s, status=args.status, category_key=args.category_key,
                product_key=args.product_key, intent_key=args.intent_key,
            )
        elif cmd == "review-corpus":
            out = ks.review_corpus(s, args.id, args.action, reviewer=args.by, note=args.note)
        elif cmd == "edit-corpus":
            out = ks.edit_corpus(s, args.id, json.loads(args.fields_json))
        elif cmd == "list-products":
            out = ks.list_products(s, status=args.status, category_key=args.category_key)
        elif cmd == "review-product":
            out = ks.review_product(s, args.id, args.action, reviewer=args.by, note=args.note)
        elif cmd == "edit-product":
            out = ks.edit_product(s, args.id, json.loads(args.fields_json))
        elif cmd == "list-categories":
            out = ks.list_categories(s)
        elif cmd == "list-intents":
            out = ks.list_intents(s)
        elif cmd == "list-gaps":
            out = ks.list_gaps(s, status=args.status, kind=args.kind)
        elif cmd == "resolve-gap":
            out = ks.resolve_gap(s, args.id, args.status)
        elif cmd == "review-intent":
            out = ks.review_intent(s, args.id, args.action, reviewer=args.by, note=args.note)
        elif cmd == "review-category":
            out = ks.review_category(s, args.id, args.action, reviewer=args.by, note=args.note)
        elif cmd == "classify":
            out = ks.classify(args.text, goods_id=args.goods_id, sku_id=args.sku_id, store=s)
        elif cmd == "preview":
            out = ks.preview_injection(s, args.text, goods_id=args.goods_id, sku_id=args.sku_id)
        elif cmd == "policy":
            redeemed = None if args.redeemed is None else (args.redeemed == "yes")
            out = ks.decide_policy(
                args.text,
                {
                    "redeemed": redeemed, "category_key": args.category_key,
                    "product_key": args.product_key, "fulfillment": args.fulfillment or None,
                    "store": s,
                },
                store=s,
            )
        elif cmd == "seed-packs":
            out = ks.seed_category_packs(s, status=args.status)
        elif cmd == "generate-policy":
            out = ks.generate_policy_drafts(s)
        elif cmd == "list-policy":
            out = ks.list_policy_rules(
                s, status=args.status, scope=args.scope,
                category_key=args.category_key, fulfillment=args.fulfillment,
            )
        elif cmd == "review-policy":
            out = ks.review_policy_rule(s, args.id, args.action, reviewer=args.by, note=args.note)
        elif cmd == "enable-policy":
            out = ks.set_policy_rule_enabled(s, args.id, bool(args.on))
        elif cmd == "edit-policy":
            out = ks.edit_policy_rule(s, args.id, json.loads(args.fields_json))
        elif cmd == "policy-export":
            path = ks.export_policy_pack_to_file(
                args.out, s, fmt=args.fmt, status=args.status, scope=args.scope,
                category_key=args.category_key, fulfillment=args.fulfillment,
                pack_key=args.pack_key, pack_name=args.pack_name, pack_version=args.pack_version,
            )
            out = {"ok": True, "path": path, "format": args.fmt or Path(args.out).suffix.lstrip(".") or "json"}
        elif cmd == "policy-import":
            out = ks.import_policy_pack(
                s, path=args.path, fmt=args.fmt, default_status=args.status,
                conflict_policy=args.conflict_policy, imported_by="cli",
            )
        elif cmd == "adjudicate":
            ctx = {
                "category_key": args.category_key, "product_key": args.product_key,
                "fulfillment": args.fulfillment or None, "uid": "cli",
            }
            if args.record:
                out = ks.adjudicate_and_record(
                    args.text, ctx, use_llm=not args.offline, store=s,
                )
            else:
                out = ks.adjudicate_boundary(
                    args.text, ctx, use_llm=not args.offline, store=s,
                )
        elif cmd == "stats":
            out = ks.stats(s)
        else:
            raise SystemExit(f"未知命令: {cmd}")
        _print(out)
        ok = out.get("ok", True) if isinstance(out, dict) else True
        return 0 if ok else 1
    except SystemExit:
        raise
    except Exception as e:
        _print({"ok": False, "error": f"{type(e).__name__}: {e}"})
        return 1
    finally:
        if store is not None:
            try:
                store._conn.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
