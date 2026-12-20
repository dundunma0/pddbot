"""pddbot 启动入口(源码 / PyInstaller EXE 共用)。

源码模式(与 ``python -m gui.app`` 等价)::

    .venv\\Scripts\\python.exe pddbot_entry.py

冻结模式(PyInstaller onefile + windowed 产物 ``dist\\pddbot.exe``)::

    dist\\pddbot.exe

本入口只做三件事:

1. **windowed 下的标准流兜底**:PyInstaller ``--windowed`` (以及 Windows 的
   pythonw) 运行时 ``sys.stdout`` / ``sys.stderr`` 为 ``None``。``gui.app.main()``
   开头会执行 ``logger.add(sys.stderr, ...)``,Loguru 收到 ``None`` 会直接抛错。
   因此在导入 ``gui.app`` 之前把它们绑定到一个真实文本文件
   (``<数据目录>/logs/exe_console.log``,失败则 ``os.devnull``)。
2. 解析可写数据目录(规则与 ``core.config`` 完全一致,但不提前导入项目模块):
   ``PDDBOT_DATA_DIR`` > 冻结模式=exe 所在目录 > 源码模式=仓库根。
3. 调 ``gui.app.main()``。

可选的 E2E 探针(仅当设置环境变量 ``PDDBOT_E2E_PROBE`` 时启用,正常启动零影响):

* ``PDDBOT_E2E_PROBE=<json 路径>``  运行几秒后自动退出,把窗口/路径/数据库/自检观测写成 JSON;
* ``PDDBOT_E2E_AUTOQUIT_MS=<毫秒>`` 自动退出倒计时(默认 4000);
* ``PDDBOT_E2E_SET=<key>=<value>``  在真实事件循环内通过 ``core.settings.set`` 写一条记录
  (只用于隔离数据目录里的无害键,不要写真实密钥);
* ``PDDBOT_E2E_SELFTEST=1``        额外在冻结环境内导入 LLM/工具/运行时链路、编译一次
  agent 图并启动一次 Playwright driver(node)做自检,结果写入探针 JSON。

探针仍然走真实的 ``gui.app.main()``:真实 QApplication、真实事件循环、真实 MainWindow。
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path

APP_TITLE = "pddbot - 拼多多客服自动回复"
_CONSOLE_LOG_NAME = "exe_console.log"

# 记录进入本模块时(sys.stdout/stderr 尚未绑定前)的原始状态,探针报告用。
_ORIG_STDIO = {
    "stdout_is_none": sys.stdout is None,
    "stderr_is_none": sys.stderr is None,
    "stdin_is_none": sys.stdin is None,
    "frozen": bool(getattr(sys, "frozen", False)),
}


def _resolve_data_dir() -> Path:
    """与 core.config._resolve_data_dir 相同的规则(入口需在导入 core 之前使用)。"""
    override = (os.environ.get("PDDBOT_DATA_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _bind_std_streams(data_dir: Path) -> dict:
    """把为 None 的 stdout/stderr 绑定到安全文本 sink;返回绑定情况。"""
    info: dict = {"stdout": "unchanged", "stderr": "unchanged", "sink": None}
    if sys.stdout is not None and sys.stderr is not None:
        return info

    stream = None
    sink_path = data_dir / "logs" / _CONSOLE_LOG_NAME
    try:
        sink_path.parent.mkdir(parents=True, exist_ok=True)
        # 行缓冲文本文件:即使 windowed 进程被强杀,已写日志也尽量落盘。
        stream = open(sink_path, "a", encoding="utf-8", errors="replace", buffering=1)
        info["sink"] = str(sink_path)
    except Exception:
        try:
            stream = open(os.devnull, "w", encoding="utf-8")
            info["sink"] = os.devnull
        except Exception:
            stream = None

    if stream is None:
        return info
    if sys.stdout is None:
        sys.stdout = stream
        info["stdout"] = "file"
    if sys.stderr is None:
        sys.stderr = stream
        info["stderr"] = "file"
    # stdin 保持原样(None);本项目不读取交互式输入。
    return info


# ---------------------------------------------------------------------------
# 可选 E2E 探针(正常启动不会走到)
# ---------------------------------------------------------------------------

def _probe_config() -> dict | None:
    output = (os.environ.get("PDDBOT_E2E_PROBE") or "").strip()
    if not output:
        return None
    try:
        autoquit_ms = int(os.environ.get("PDDBOT_E2E_AUTOQUIT_MS") or "4000")
    except ValueError:
        autoquit_ms = 4000
    set_spec = (os.environ.get("PDDBOT_E2E_SET") or "").strip()
    set_key = set_value = ""
    if set_spec:
        set_key, _, set_value = set_spec.partition("=")
        set_key = set_key.strip()
    return {
        "output": output,
        "autoquit_ms": max(500, autoquit_ms),
        "set_key": set_key,
        "set_value": set_value,
        "selftest": (os.environ.get("PDDBOT_E2E_SELFTEST") or "").strip().lower()
        in ("1", "true", "yes", "on"),
    }


def _collect_windows() -> list[dict]:
    from PySide6.QtWidgets import QApplication

    rows: list[dict] = []
    for w in QApplication.topLevelWidgets():
        try:
            rows.append(
                {
                    "class": type(w).__name__,
                    "title": w.windowTitle(),
                    "visible": bool(w.isVisible()),
                    "width": int(w.width()),
                    "height": int(w.height()),
                }
            )
        except Exception as e:  # pragma: no cover - 探针兜底
            rows.append({"error": repr(e)})
    return rows


def _collect_config() -> dict:
    from core import config

    db = Path(config.DB_PATH)
    meipass = getattr(sys, "_MEIPASS", None)
    db_norm = os.path.normcase(str(db.resolve()))
    meipass_norm = os.path.normcase(str(Path(meipass).resolve())) if meipass else ""

    def _under_meipass(p: Path) -> bool:
        if not meipass_norm:
            return False
        try:
            return os.path.normcase(str(p.resolve())).startswith(meipass_norm + os.sep)
        except Exception:
            return False

    return {
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "meipass": meipass,
        "ROOT": str(config.ROOT),
        "RESOURCE_DIR": str(config.RESOURCE_DIR),
        "DATA_DIR": str(config.DATA_DIR),
        "ASSETS_DIR": str(config.ASSETS_DIR),
        "ASSETS_APP_ICON": str(config.ASSETS_APP_ICON),
        "ASSETS_APP_ICON_exists": Path(config.ASSETS_APP_ICON).is_file(),
        "CARD_CODE_GUIDE_IMAGE": str(config.CARD_CODE_GUIDE_IMAGE),
        "CARD_CODE_GUIDE_IMAGE_exists": Path(config.CARD_CODE_GUIDE_IMAGE).is_file(),
        "STORAGE_STATE_PATH": str(config.STORAGE_STATE_PATH),
        "CAPTURES_DIR": str(config.CAPTURES_DIR),
        "LOGS_DIR": str(config.LOGS_DIR),
        "DB_DIR": str(config.DB_DIR),
        "DB_PATH": str(config.DB_PATH),
        "DB_exists": db.is_file(),
        "DB_under_meipass": _under_meipass(db),
        "DATA_DIR_under_meipass": _under_meipass(Path(config.DATA_DIR)),
        "ASSETS_DIR_under_meipass": _under_meipass(Path(config.ASSETS_DIR)),
        "DB_SIZE": db.stat().st_size if db.is_file() else None,
        "LOGS_DIR_exists": Path(config.LOGS_DIR).is_dir(),
        "LOGS_entries": sorted(p.name for p in Path(config.LOGS_DIR).glob("*"))
        if Path(config.LOGS_DIR).is_dir()
        else [],
    }


def _run_selftest() -> dict:
    """冻结环境内的依赖完整性自检(只读/临时对象,不触网、不写业务数据)。"""
    out: dict = {}

    try:
        from PySide6.QtGui import QImage

        from core import config

        icon = QImage(str(config.ASSETS_APP_ICON))
        guide = QImage(str(config.CARD_CODE_GUIDE_IMAGE))
        out["qt_images"] = {
            "icon_loaded": not icon.isNull(),
            "icon_size": [icon.width(), icon.height()],
            "guide_png_loaded": not guide.isNull(),
            "guide_size": [guide.width(), guide.height()],
        }
    except Exception:
        out["qt_images_error"] = traceback.format_exc()

    try:
        import bot  # noqa: F401
        import knowledge.arbiter  # noqa: F401
        import knowledge.archive  # noqa: F401
        import knowledge.baseline_rules  # noqa: F401
        import knowledge.category_packs  # noqa: F401
        import knowledge.corpus  # noqa: F401
        import knowledge.fastlane  # noqa: F401
        import knowledge.generator  # noqa: F401
        import knowledge.handoff  # noqa: F401
        import knowledge.importer  # noqa: F401
        import knowledge.output_guard  # noqa: F401
        import knowledge.pipeline  # noqa: F401
        import knowledge.policy  # noqa: F401
        import knowledge.sanitize  # noqa: F401
        import knowledge.scenes  # noqa: F401
        import knowledge.service  # noqa: F401
        import knowledge.workbench  # noqa: F401
        import llm.agent  # noqa: F401
        import llm.runner  # noqa: F401
        import llm.tools  # noqa: F401
        import runtime.browser  # noqa: F401
        import runtime.endpoints  # noqa: F401
        import runtime.targets  # noqa: F401
        import runtime.workbench_bridge  # noqa: F401
        import tools.catalog  # noqa: F401
        import tools.messaging  # noqa: F401

        out["imports"] = "ok"
    except Exception:
        out["imports_error"] = traceback.format_exc()

    # 知识库/边界后端离线链路(在探测用的隔离数据目录里跑,不联网、不碰真实数据)。
    try:
        from core import store as store_mod
        from core import config as config_mod
        from knowledge import policy as policy_mod
        from knowledge import service as ks

        s = store_mod.get()

        def _brief(v):
            if isinstance(v, dict):
                return {
                    k: (x if isinstance(x, (int, float, bool, str)) and len(str(x)) < 160
                        else (f"<{type(x).__name__} len={len(x)}>" if hasattr(x, "__len__") else f"<{type(x).__name__}>"))
                    for k, x in list(v.items())[:12]
                }
            return str(v)[:160]

        k: dict = {}
        k["tables_before"] = sorted(
            r[0] for r in s._query("SELECT name FROM sqlite_master WHERE type='table'")
        )
        # 1) 原始聊天导入 → 不可变归档(raw_chats 必须落在 DATA_DIR,不能进 _MEIPASS)
        imp = ks.import_text(
            "客户：花椒怎么保存\n客服：花椒建议密封阴凉干燥保存，避免受潮\n"
            "客户：面包保质期多久\n客服：面包保质期 7 天\n"
            "客户：电器功率多大\n客服：电器功率 1500W\n",
            store=s, source="e2e_selftest", original_name="e2e_chat.txt",
        )
        stored_path = str(imp.get("stored_path") or "")
        data_norm = os.path.normcase(str(Path(config_mod.DATA_DIR).resolve()))
        meipass = getattr(sys, "_MEIPASS", None)
        meipass_norm = os.path.normcase(str(Path(meipass).resolve())) if meipass else ""
        k["import"] = {
            "messages_inserted": imp.get("messages_inserted"),
            "pairs_inserted": imp.get("pairs_inserted"),
            "sha256_prefix": str(imp.get("sha256") or "")[:12],
            "stored_path": stored_path,
            "stored_under_data_dir": os.path.normcase(stored_path).startswith(data_norm + os.sep),
            "stored_under_meipass": bool(meipass_norm) and os.path.normcase(stored_path).startswith(meipass_norm + os.sep),
            "stored_exists": bool(stored_path) and os.path.isfile(stored_path),
        }
        # 2) 品类包 → 审核品类 → 生成草稿 → 审核通过(全部离线 fallback)
        k["seed"] = _brief(ks.seed_category_packs(s, status="pending"))
        for cat in ks.list_categories(s).get("items", []):
            if cat.get("status") == "pending":
                ks.review_category(s, cat["id"], "approve", reviewer="e2e")
        k["product_drafts_1"] = _brief(ks.generate_product_drafts(s, use_llm=False))
        k["corpus_drafts"] = _brief(ks.generate_corpus_drafts(s, use_llm=False))
        for it in ks.list_corpus(s, status="pending").get("items", []):
            ks.review_corpus(s, it["id"], "approve", reviewer="e2e")
        k["product_drafts_2"] = _brief(ks.generate_product_drafts(s, use_llm=False))
        for it in ks.list_products(s, status="pending").get("items", []):
            ks.review_product(s, it["id"], "approve", reviewer="e2e")
        # 3) 分类检索:按类别隔离(花椒问题只召回花椒,不含面包)
        c_hj = ks.build_corpus_context("花椒怎么保存", "", "", store=s)
        c_mb = ks.build_corpus_context("面包保质期多久", "", "", store=s)
        k["retrieval"] = {
            "huajiao_context_len": len(c_hj.get("context") or ""),
            "huajiao_has_seal": "密封" in (c_hj.get("context") or ""),
            "huajiao_has_bread": ("面包" in (c_hj.get("context") or "")) or ("7 天" in (c_hj.get("context") or "")),
            "bread_context_len": len(c_mb.get("context") or ""),
            "bread_has_7days": "7 天" in (c_mb.get("context") or ""),
            "bread_has_pepper": "花椒" in (c_mb.get("context") or ""),
            "huajiao_items": len(c_hj.get("items") or []),
            "bread_items": len(c_mb.get("items") or []),
        }
        cls = ks.classify("花椒怎么保存", store=s)
        k["classify"] = {
            "category_key": (cls.get("detection") or {}).get("category_key"),
            "product_key": (cls.get("detection") or {}).get("product_key"),
            "intent": (cls.get("intent") or {}).get("intent_key"),
        }
        # 4) 边界判定:退款必须转人工/拦截;正常问候 allow;品类规则
        p_refund = ks.evaluate_policy("我要退款", redeemed=False)
        p_hello = ks.evaluate_policy("你好，请问在吗")
        p_spoil = policy_mod.evaluate(
            "花椒有点受潮了", category_key="花椒", fulfillment="physical", store=s
        )
        k["policy"] = {
            "refund_category": p_refund.get("category"),
            "refund_requires_handoff": bool(p_refund.get("requires_handoff")),
            "refund_block_auto_send": bool(p_refund.get("block_auto_send")),
            "hello_category": p_hello.get("category"),
            "spoil_category": p_spoil.get("category"),
            "spoil_rules": (p_spoil.get("matched_rules") or [])[:4],
        }
        k["stats_after"] = _brief(ks.stats(s))
        out["knowledge"] = k
    except Exception:
        out["knowledge_error"] = traceback.format_exc()

    try:
        from core import store as store_mod
        from llm.agent import build_agent

        deps = {
            "store": store_mod.get(),
            "page": None,
            "uid": "E2E_SELFTEST",
            "stage": "UNIFIED",
            "dry_run": True,
        }
        agent = build_agent("UNIFIED", deps)
        out["build_agent"] = type(agent).__name__
    except Exception:
        out["build_agent_error"] = traceback.format_exc()

    try:
        import asyncio

        from playwright._impl._driver import compute_driver_executable
        from playwright.async_api import async_playwright

        node, cli = compute_driver_executable()
        out["playwright_driver"] = {
            "node": node,
            "node_exists": os.path.isfile(node),
            "cli": cli,
            "cli_exists": os.path.isfile(cli),
        }

        async def _pw() -> None:
            pw = await async_playwright().start()
            try:
                out["playwright_version"] = getattr(pw, "_connection", None) is not None
            finally:
                await pw.stop()

        asyncio.run(_pw())
        out["playwright_start"] = "ok"
    except Exception:
        out["playwright_error"] = traceback.format_exc()

    return out


def _run_gui_selftest(app) -> dict:
    """在真实主窗口上切页 / 点开知识库入口,验证新页面在冻结环境里可实例化、可切换。"""
    out: dict = {}
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:
        return {"error": "QApplication unavailable"}
    win = None
    for w in QApplication.topLevelWidgets():
        try:
            if w.windowTitle() == APP_TITLE and hasattr(w, "nav") and hasattr(w, "stack"):
                win = w
                break
        except Exception:
            continue
    if win is None:
        return {"error": "MainWindow not found"}

    def _pump() -> None:
        for _ in range(4):
            app.processEvents()

    try:
        items = [win.nav.item(i).text() for i in range(win.nav.count())]
        btn = getattr(win, "btn_knowledge", None)
        out["nav_items"] = items
        out["nav_count"] = len(items)
        out["has_catalog_nav"] = any("商品" in t for t in items)
        out["has_qa_nav"] = any("问答" in t for t in items)
        out["has_legacy_navs"] = all(
            any(k in t for t in items) for k in ("首页", "模型", "阶段", "飞书", "应用", "会话", "日志", "设置")
        )
        out["knowledge_button_text"] = btn.text() if btn is not None else None
        out["knowledge_button_object"] = btn.objectName() if btn is not None else None
        out["knowledge_button_visible"] = bool(btn.isVisible()) if btn is not None else False

        page_classes = []
        for i in range(win.nav.count()):
            win.nav.setCurrentRow(i)
            _pump()
            page_classes.append(type(win.stack.currentWidget()).__name__)
        out["switched_pages"] = page_classes

        if btn is not None:
            btn.click()
            _pump()
            out["after_knowledge_click_nav_row"] = win.nav.currentRow()
            out["after_knowledge_click_stack_class"] = type(win.stack.currentWidget()).__name__
            kp = getattr(win, "knowledge_page", None)
            out["knowledge_page_class"] = type(kp).__name__ if kp is not None else None
            out["knowledge_page_visible"] = bool(kp.isVisible()) if kp is not None else False
            # 等知识库页后台线程(工作台只读探测/断言/刷新)结束,再读最终状态文本。
            if kp is not None and hasattr(kp, "wait_for_workers"):
                try:
                    out["workers_finished"] = bool(kp.wait_for_workers(20000))
                except Exception:
                    out["workers_finished"] = None
                _pump()
            qa = getattr(win, "_qa_page", None)
            tabs = getattr(qa, "tabs", None)
            if tabs is not None:
                out["qa_tabs"] = [tabs.tabText(i) for i in range(tabs.count())]
                out["qa_current_tab"] = tabs.tabText(tabs.currentIndex())
            if kp is not None:
                for attr in ("lbl_wb_state", "lbl_gen_status", "lbl_review_status"):
                    try:
                        out[attr] = getattr(kp, attr).text()[:160]
                    except Exception:
                        pass
                try:
                    out["stat_labels"] = {k: w.text()[:40] for k, w in (kp.stat_labels or {}).items()}
                except Exception:
                    pass
    except Exception:
        out["error"] = traceback.format_exc()
    return out


def _probe_finish(app, probe: dict, result: dict) -> None:
    """在真实事件循环里采集观测,然后退出。"""
    result["windows"] = _collect_windows()
    result["visible_titles"] = [w.get("title") for w in result["windows"] if w.get("visible")]
    result["title_match"] = APP_TITLE in result["visible_titles"]
    try:
        result["window_icon_is_null"] = bool(app.windowIcon().isNull())
    except Exception:
        result["window_icon_is_null"] = None
    result["qss_len"] = len(app.styleSheet() or "")
    result["style"] = app.style().objectName()

    try:
        result["config"] = _collect_config()
    except Exception:
        result["config_error"] = traceback.format_exc()

    try:
        from core import settings

        sp: dict = {}
        if probe["set_key"]:
            sp["read_before_set"] = settings.get(probe["set_key"], "")
            settings.set(probe["set_key"], probe["set_value"])
            sp["read_after_set"] = settings.get(probe["set_key"], "")
            sp["set_key"] = probe["set_key"]
        sp["read_marker"] = settings.get("e2e.marker", "")
        sp["read_llm_model"] = settings.get("llm.model", "")
        result["settings_probe"] = sp
    except Exception:
        result["settings_probe_error"] = traceback.format_exc()

    if probe.get("selftest"):
        result["selftest"] = _run_selftest()
        result["gui_selftest"] = _run_gui_selftest(app)

    try:
        # 正常关闭窗口(触发 MainWindow.closeEvent -> knowledge_page.shutdown 等),再退出。
        for w in app.topLevelWidgets():
            if w.windowTitle() == APP_TITLE and hasattr(w, "nav"):
                w.close()
        app.processEvents()
    except Exception:
        result["close_error"] = traceback.format_exc()
    try:
        app.quit()
    except Exception:
        result["quit_error"] = traceback.format_exc()


def _write_probe(path_str: str, data: dict) -> None:
    path = Path(path_str)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        # 探针自身失败不能影响主程序退出码;把错误打到已绑定的 stderr。
        if sys.stderr is not None:
            try:
                sys.stderr.write("probe write failed: " + traceback.format_exc() + "\n")
            except Exception:
                pass


def _run_with_probe(probe: dict, data_dir: Path) -> int:
    import gui.app as gui_app
    from PySide6.QtCore import QTimer

    result: dict = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "argv": list(sys.argv),
        "cwd": os.getcwd(),
        "entry_stdio_before_bind": dict(_ORIG_STDIO),
        "entry_data_dir": str(data_dir),
        "path_env": os.environ.get("PATH", ""),
        "pddbot_data_dir_env": os.environ.get("PDDBOT_DATA_DIR", ""),
        "autoquit_ms": probe["autoquit_ms"],
    }

    base_app_cls = gui_app.QApplication

    class _ProbeApplication(base_app_cls):  # type: ignore[misc, valid-type]
        def exec(self) -> int:  # noqa: A003 - Qt API
            QTimer.singleShot(
                probe["autoquit_ms"], lambda: _probe_finish(self, probe, result)
            )
            return super().exec()

    gui_app.QApplication = _ProbeApplication

    # 捕获 Qt 槽/线程里的未处理异常(PySide6 会调用 sys.excepthook),写进探针结果。
    result["unhandled_exceptions"] = []
    _orig_hook = sys.excepthook

    def _hook(exc_type, exc, tb):  # type: ignore[no-untyped-def]
        try:
            result["unhandled_exceptions"].append(
                "".join(traceback.format_exception(exc_type, exc, tb))[-1500:]
            )
        except Exception:
            pass
        try:
            _orig_hook(exc_type, exc, tb)
        except Exception:
            pass

    sys.excepthook = _hook

    rc = 1
    try:
        rc = int(gui_app.main() or 0)
    except BaseException:
        result["fatal"] = traceback.format_exc()
        rc = 1
    finally:
        sys.excepthook = _orig_hook
    result["exit_code"] = rc
    result["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write_probe(probe["output"], result)
    return rc


def main() -> int:
    data_dir = _resolve_data_dir()
    stdio_info = _bind_std_streams(data_dir)

    probe = _probe_config()
    if probe is not None:
        return _run_with_probe(probe, data_dir)

    from gui.app import main as gui_main

    return int(gui_main() or 0)


if __name__ == "__main__":
    sys.exit(main())
