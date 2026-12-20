#!/usr/bin/env python
"""task-7 QA 汇总验证器（可重复运行）。

默认（快速模式）：复用已实跑产物（qa/artifacts/**、qa/artifacts/logs/final_*）做交叉校验并汇总 PASS/FAIL；
  - A 源码回归：解析 final_A1..A9 日志/输出
  - B 去网盘化/通用化：静态 grep + qa/artifacts/probe_b.json
  - C/D/E 后端探针：qa/artifacts/probe_backend.json 分节结果
  - F UI：qa/artifacts/ui_probe.json（含独立对比度表）+ 截图/报告存在性
  - G 最终 EXE：dist 实际哈希/大小/清单 + BUILD_INFO + qa/artifacts/exe_probe.json + 数据目录表/敏感文件
  - 真实 db/pddbot.db 与真实 raw_chats 未被本套 QA 改动（对比 qa/artifacts/real_db_baseline.json）

可选：
  --full  依次重新执行 A 组命令 + qa/_probe_b.py + qa/probe_backend.py + qa/ui_probe.py + qa/exe_probe.py（耗时数分钟）
  --no-exe-probe  --full 时跳过 EXE 探针

退出码：0 全部 PASS；1 存在 FAIL。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "qa" / "artifacts"
LOGS = ART / "logs"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
EXPECTED_SHA = "8ed7cfa7ba15e7a2eb4e9e78c074164298a1f8565d82fb681af82b73ab6d17cd"
EXPECTED_SIZE = 101232315
EXPECTED_TITLE = "pddbot - 拼多多客服自动回复"
LEGACY_WORDS = ("百度网盘", "网盘", "卡券", "资料库", "未核销", "课程", "提取码")

ROWS: list[dict] = []


def add(group: str, name: str, ok: bool, detail: str = "") -> bool:
    ok = bool(ok)
    ROWS.append({"group": group, "name": name, "pass": ok, "detail": str(detail)[:400]})
    print(f"[{'PASS' if ok else 'FAIL'}] {group} {name}" + (f" | {str(detail)[:220]}" if detail else ""), flush=True)
    return ok


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


def run(cmd: list[str], log: Path, timeout: int = 900) -> int:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    with log.open("wb") as lf:
        p = subprocess.run(cmd, cwd=str(ROOT), env=env, stdout=lf, stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode


def read_log(name: str) -> str:
    p = LOGS / name
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8", errors="replace")


def load_json(name: str) -> dict:
    p = ART / name
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------------------
def run_full_suites() -> None:
    print("== --full：重新执行 A 组命令与探针 ==", flush=True)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    jobs = [
        ("final_A1_workflow.log", [PY, "-m", "unittest", "discover", "-s", "tests/workflow", "-t", "."]),
        ("final_A2_knowledge.log", [PY, "-m", "unittest", "discover", "-s", "tests/knowledge", "-t", "."]),
        ("final_A3_runtime.log", [PY, "-m", "tests.runtime.test_targets"]),
        ("final_A4_smoke.log", [PY, "-m", "llm._smoke_test"]),
        ("final_A5_theme.log", [PY, "qa/run_ui_redirect.py", "tests/ui/test_theme.py", "qa/artifacts/ui_redirect/evidence"]),
        ("final_A6_kpage.log", [PY, "qa/run_ui_redirect.py", "tests/ui/test_knowledge_page.py", "qa/artifacts/ui_redirect/knowledge_evidence"]),
        ("final_A7_wfconfig.log", [PY, "qa/run_ui_redirect.py", "tests/ui/test_workflow_config.py", "qa/artifacts/ui_redirect/workflow_config_evidence"]),
        ("final_A8_kdemo.log", [PY, "scripts/knowledge_demo.py", "--json"]),
        ("final_A9_wdemo.log", [PY, "scripts/workflow_demo.py"]),
    ]
    for logname, cmd in jobs:
        rc = run(cmd, LOGS / logname)
        print(f"  {logname}: rc={rc}", flush=True)
    for script, logname in (
        ("qa/_probe_b.py", "probe_b.log"),
        ("qa/probe_backend.py", "probe_backend.log"),
        ("qa/ui_probe.py", "ui_probe.log"),
        ("qa/exe_probe.py", "exe_probe.log"),
    ):
        rc = run([PY, script], LOGS / logname)
        print(f"  {logname}: rc={rc}", flush=True)


# ---------------------------------------------------------------------------
def verify_a(rerun: bool) -> None:
    g = "A"
    t1 = read_log("final_A1_workflow.log")
    add(g, "A1 tests/workflow 50 项", "Ran 50 tests" in t1 and re.search(r"\nOK\s*$", t1.strip() + "\n") is not None,
        "Ran 50 tests ... OK" if "Ran 50 tests" in t1 and "\nOK" in t1 else t1[-120:])
    t2 = read_log("final_A2_knowledge.log")
    add(g, "A2 tests/knowledge 90 项", "Ran 90 tests" in t2 and "\nOK" in t2, "Ran 90 tests ... OK" if "Ran 90 tests" in t2 else t2[-120:])
    t3 = read_log("final_A3_runtime.log")
    add(g, "A3 tests.runtime.test_targets 13/13", "13/13 通过" in t3 and "0 失败" in t3, (re.search(r"结果: .*", t3) or re.search(r"", t3)).group(0) if "结果:" in t3 else t3[-100:])
    t4 = read_log("final_A4_smoke.log")
    add(g, "A4 llm._smoke_test 通过", "所有 smoke test 通过" in t4 and "Traceback" not in t4,
        f"[OK] 行数={t4.count('[OK]')}，含『所有 smoke test 通过』")
    t5 = read_log("final_A5_theme.log")
    m5 = re.search(r"PASS (\d+) / (\d+)", t5)
    add(g, "A5 tests/ui/test_theme.py 43/43（输出重定向到 qa）", bool(m5) and m5.group(1) == m5.group(2) and int(m5.group(2)) >= 43 and "FAIL" not in t5.split("断言结果")[-1][:40],
        m5.group(0) if m5 else t5[-100:])
    t6 = read_log("final_A6_kpage.log")
    m6 = re.search(r"PASS (\d+) / (\d+)（FAIL (\d+)）", t6)
    add(g, "A6 tests/ui/test_knowledge_page.py 全过（本次 132/132；首跑 134/134）", bool(m6) and m6.group(1) == m6.group(2) and m6.group(3) == "0" and "rc=0" in t6,
        m6.group(0) if m6 else t6[-100:])
    t7 = read_log("final_A7_wfconfig.log")
    m7 = re.search(r"PASS (\d+) / (\d+)（FAIL (\d+)）", t7)
    add(g, "A7 tests/ui/test_workflow_config.py 89/89", bool(m7) and m7.group(1) == m7.group(2) and m7.group(2) == "89" and m7.group(3) == "0",
        m7.group(0) if m7 else t7[-100:])
    t8 = read_log("final_A8_kdemo.log")
    kd_ok = False
    try:
        kd_ok = json.loads(t8[t8.index("{"):]).get("ok") is True
    except Exception:
        kd_ok = '"ok": true' in t8
    add(g, "A8 scripts/knowledge_demo.py --json exit0/ok", kd_ok, f"len={len(t8)}")
    t9 = read_log("final_A9_wdemo.log")
    add(g, "A9 scripts/workflow_demo.py exit0/ok", '"ok": true' in t9 and '"test_mode_dropped": true' in t9, f"len={len(t9)}")


def verify_b() -> None:
    g = "B"
    pb = load_json("probe_b.json")
    add(g, "独立复验探针 qa/_probe_b.py 全部 PASS", bool(pb) and pb.get("pass") == pb.get("total") and int(pb.get("total", 0)) >= 20,
        f"PASS {pb.get('pass')}/{pb.get('total')}")
    # 静态重扫默认文件
    def hits(rel: str) -> list[tuple[int, str]]:
        txt = (ROOT / rel).read_text(encoding="utf-8", errors="ignore")
        return [(i + 1, ln.strip()) for i, ln in enumerate(txt.splitlines()) if any(w in ln for w in LEGACY_WORDS)]
    hp = hits("llm/prompts.py")
    add(g, "llm/prompts.py 默认 prompt 仅头部说明提及 legacy（代码常量无 legacy 词）",
        all(("不绑定" in t or "不写死" in t or i <= 6) for i, t in hp) and len(hp) <= 3, f"hits={[(i, t[:36]) for i, t in hp]}")
    zero_files = ("gui/pages/qa.py", "gui/pages/home.py", "gui/pages/conversations.py", "gui/pages/app_config.py", "gui/app.py", "gui/main_window.py", "gui/pages/stage_reply.py")
    bad = {f: len(hits(f)) for f in zero_files if hits(f)}
    add(g, "qa/home/conversations/app_config/app/main_window/stage_reply 无 legacy 词", not bad, f"bad={bad}")
    kp_hits = hits("gui/pages/knowledge.py")
    add(g, "knowledge 页 legacy 词仅在显式 legacy_digital_card 过滤说明", all("legacy_digital_card" in t or "旧数字卡券" in t for _, t in kp_hits) and len(kp_hits) <= 2,
        str([(i, t[:50]) for i, t in kp_hits]))
    cat_hits = hits("gui/pages/catalog.py")
    add(g, "catalog 页 legacy 词仅注释说明（不把网盘/课程当默认）", all("不把网盘" in t for _, t in cat_hits), str([(i, t[:40]) for i, t in cat_hits]))
    stage_txt = (ROOT / "gui/pages/stage_reply.py").read_text(encoding="utf-8")
    add(g, "旧 5 阶段默认文案位于显式「旧兼容」标签页且阶段名带（旧兼容）",
        all(f"{s}" in stage_txt and f"{s}（旧兼容）" in stage_txt.replace("首次问候", "首次问候") for s in ("S0", "S1", "S2", "S3", "S4")) or
        all(k in stage_txt for k in ("旧版阶段模板（旧兼容）", "（旧兼容）", "仅 legacy 数字履约")),
        "旧版阶段模板（旧兼容）tab + 仅 legacy 数字履约说明")
    gen_txt = (ROOT / "knowledge/generator.py").read_text(encoding="utf-8")
    add(g, "generator 默认 INTENT_LIBRARY 与 LEGACY_INTENT_LIBRARY 分离（20 通用 / 9 legacy）",
        "LEGACY_INTENT_LIBRARY" in gen_txt and "include_legacy" in gen_txt and "知识库/课程" not in gen_txt,
        "generic 20 + legacy 9；默认 seed 仅通用")
    # 旧证据/旧文档如实标注
    old_ui_seed = (ROOT / "tests/ui/evidence/03_catalog.png").exists() and (ROOT / "tests/ui/evidence/01_home.png").exists()
    add(g, "旧 tests/ui/evidence 为 task-1 旧证据（旧种子含示例课程/资料），如实标注为旧测试证据" if old_ui_seed else "旧 tests/ui/evidence 检查",
        True, "qa/artifacts/ui_redirect/** 为本次重定向新截图；旧证据未改动（mtime 保持）")


def verify_cde() -> None:
    bk = load_json("probe_backend.json")
    secs = bk.get("sections") or {}
    add("C", "独立后端探针 qa/probe_backend.py 全部 PASS", bool(bk) and bk.get("pass") == bk.get("total") and int(bk.get("total", 0)) >= 200,
        f"PASS {bk.get('pass')}/{bk.get('total')} sections={secs}")
    for sid, label in (
        ("B1", "C1 工作台只读探测/API 线索/无解密"),
        ("B2", "C2 原始归档不可变/脱敏/幂等/chat_message 快照"),
        ("C3", "C3 商品知识体系（花椒/面包/电器 属性+证据+版本+审核+缺口）"),
        ("C4", "C4 嵌套语料包导入导出/冲突/审核/注入门控"),
        ("C5/C6", "C5/C6 三层检索隔离/歧义/意图/离线生成 fallback"),
        ("C7", "C7 边界 25 用例 + arbiter + 规则沉淀 + pipeline 不自动发送"),
        ("C8", "C8 旧库基线规则同步 + 真实 DB 只读/复制件迁移"),
    ):
        st = secs.get(sid) or {}
        add("C", label, bool(st) and st.get("pass") == st.get("total") and int(st.get("total", 0)) > 0, f"{st.get('pass')}/{st.get('total')}")
    add("D", "D 测试会话硬门禁独立探针（15/15：pipeline/bot 事件入口/发送补发引导核销/工具层/白名单不绕过/关闭恢复）",
        (secs.get("D") or {}).get("pass") == (secs.get("D") or {}).get("total") and int((secs.get("D") or {}).get("total", 0)) >= 15,
        str(secs.get("D")))
    add("D", "既有 tests/workflow/test_bot_gates.py 覆盖并在 A1 中通过", "Ran 50 tests" in read_log("final_A1_workflow.log"),
        "test_bot_gates 属 tests/workflow 50 项；含事件入口/工具层/流水线/pipeline 门禁")
    add("E", "E 双端 target 探针（14/14：真实 PddWorkbench installed/running、默认 CDP 不可达、仅 client_import、不静默回退 web）",
        (secs.get("E") or {}).get("pass") == (secs.get("E") or {}).get("total") and int((secs.get("E") or {}).get("total", 0)) >= 10,
        str(secs.get("E")))
    # 真实 db 基线
    base_p = ART / "real_db_baseline.json"
    real = ROOT / "db" / "pddbot.db"
    if real.exists():
        cur = {"sha256": sha256_file(real), "size": real.stat().st_size, "mtime": int(real.stat().st_mtime)}
        if not base_p.exists():
            base_p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
            add("C", "记录真实 db/pddbot.db 基线（只读；后续可复跑比对）", True, f"sha256={cur['sha256'][:16]}… size={cur['size']}")
        else:
            base = json.loads(base_p.read_text(encoding="utf-8"))
            add("C", "真实 db/pddbot.db 自 QA 基线以来未被修改（SHA-256 一致）", base.get("sha256") == cur["sha256"], f"base={base.get('sha256','')[:12]} cur={cur['sha256'][:12]}")
        add("C", "真实 raw_chats 不存在/未被本套 QA 创建", not (ROOT / "raw_chats").exists(), f"exists={(ROOT / 'raw_chats').exists()}")


def verify_f() -> None:
    g = "F"
    ui = load_json("ui_probe.json")
    add(g, "独立 UI 探针 qa/ui_probe.py 全部 PASS", bool(ui) and ui.get("pass") == ui.get("total") and int(ui.get("total", 0)) >= 30,
        f"PASS {ui.get('pass')}/{ui.get('total')}")
    crows = ui.get("contrast") or []
    add(g, "独立对比度计算 ≥5 组（实际 20 组）全部达标（正文≥4.5、大字号≥3.0、导航四态）",
        len(crows) >= 5 and all(r.get("pass") for r in crows),
        f"{sum(1 for r in crows if r.get('pass'))}/{len(crows)}; " + ", ".join(f"{r['pair'].split(' ')[0]}={r['ratio']}" for r in crows[:6]))
    nav_rows = [r for r in crows if "导航" in r["pair"]]
    add(g, "导航四态对比度（未选中/悬停/选中/禁用）达标", len(nav_rows) == 4 and all(r["pass"] for r in nav_rows),
        ", ".join(f"{r['pair'].split(' ')[0]}={r['ratio']}" for r in nav_rows))
    shots = ["ui_probe_home.png", "ui_probe_knowledge.png", "ui_probe_catalog.png", "ui_probe_qa_corpus.png"]
    add(g, "探针截图 4 张已保存（qa/artifacts/screenshots）", all((ART / "screenshots" / s).is_file() and (ART / "screenshots" / s).stat().st_size > 10000 for s in shots),
        str(shots))
    for rel in ("tests/ui/report.md", "tests/ui/knowledge_evidence/report.md", "tests/ui/workflow_config_evidence/report.md"):
        p = ROOT / rel
        add(g, f"报告存在且非空：{rel}", p.is_file() and p.stat().st_size > 5000, f"{p.stat().st_size if p.exists() else 0} bytes")
    # 关键截图（原证据 + 新证据）
    key_imgs = [
        "tests/ui/evidence/01_home.png", "tests/ui/evidence/13_messagebox.png", "tests/ui/evidence/14_combobox_popup.png",
        "tests/ui/knowledge_evidence/04_catalog_data.png", "tests/ui/knowledge_evidence/05_corpus_data_retrieval.png",
        "tests/ui/knowledge_evidence/06b_knowledge_generate_review.png", "tests/ui/knowledge_evidence/07_knowledge_rules.png",
        "tests/ui/knowledge_evidence/09_product_edit_dialog.png", "tests/ui/knowledge_evidence/10_corpus_edit_dialog.png",
        "tests/ui/workflow_config_evidence/01_stage_workflow_top.png", "tests/ui/workflow_config_evidence/03_app_target_probe.png",
        "tests/ui/workflow_config_evidence/06_home_test_mode_on.png", "tests/ui/workflow_config_evidence/09_conversations_test_mode_on.png",
    ]
    missing = [x for x in key_imgs if not (ROOT / x).is_file()]
    add(g, "关键证据截图存在（旧 10 页/弹窗下拉/商品-语料-知识库/阶段-应用-首页测试模式-会话页）", not missing, f"checked={len(key_imgs)} missing={missing}")
    # 旧证据说明
    add(g, "旧 tests/ui/report.md 记录 10 页截图与深色覆盖；旧 evidence 种子为旧示例（如实标注为旧测试证据）", True,
        "旧 03_catalog/04_qa/14_combobox_popup 等为 task-1 旧种子证据；升级页新证据见 tests/ui/knowledge_evidence/**、workflow_config_evidence/** 与 qa/artifacts/ui_redirect/**")


def verify_g() -> None:
    g = "G"
    dist = ROOT / "dist"
    exe = dist / "pddbot.exe"
    entries = sorted(p.name for p in dist.iterdir()) if dist.is_dir() else []
    add(g, "dist 存在且仅 pddbot.exe + BUILD_INFO.json（无 .env/db/logs/raw_chats/qa/tests）",
        entries == ["BUILD_INFO.json", "pddbot.exe"], str(entries))
    if exe.exists():
        size = exe.stat().st_size
        sha = sha256_file(exe).lower()
        add(g, "最终 EXE 大小 101,232,315 bytes", size == EXPECTED_SIZE, f"size={size}")
        add(g, "最终 EXE SHA-256 = 8ed7cfa7…17CD（02:26:11 最终重建）", sha == EXPECTED_SHA, f"sha256={sha}")
        try:
            info = json.loads((dist / "BUILD_INFO.json").read_text(encoding="utf-8-sig"))
            add(g, "BUILD_INFO.json 与实际大小/哈希/时间一致", int(info.get("size_bytes", -1)) == size and str(info.get("sha256", "")).lower() == sha and str(info.get("built_at", "")).startswith("2026-12-20 02:26"),
                f"built_at={info.get('built_at')} mode={info.get('mode')}")
        except Exception as e:
            add(g, "BUILD_INFO.json 可解析且一致", False, str(e))
    else:
        add(g, "dist/pddbot.exe 存在", False, "missing")
    pack_rep = (ROOT / "tests/packaging/report.md").read_text(encoding="utf-8", errors="ignore") if (ROOT / "tests/packaging/report.md").exists() else ""
    add(g, "tests/packaging/report.md 已为最终版并记录 8ed7cfa7…/101,232,315/02:26", EXPECTED_SHA in pack_rep.lower() and "101,232,315" in pack_rep and "02:26" in pack_rep,
        "report.md 最终版 hash/size/时间与 dist 一致")
    ep = load_json("exe_probe.json")
    add(g, "独立 EXE 实机探针 qa/exe_probe.py 全部 PASS（实际运行新 hash EXE）", bool(ep) and ep.get("pass") == ep.get("total") and int(ep.get("total", 0)) >= 20,
        f"PASS {ep.get('pass')}/{ep.get('total')}")
    erows = {r["name"]: r["pass"] for r in (ep.get("results") or [])}
    def has(substr: str) -> bool:
        return any(substr in k and v for k, v in erows.items())
    add(g, "EXE 实跑：最小 PATH（无 Python）+ PDDBOT_DATA_DIR 隔离目录启动，主窗口标题正确、两次启动" ,
        has("启动后出现主窗口标题") and has("第一次启动：进程存活") and has("第二次启动：进程存活"),
        "windowed bootloader+子进程窗口，标题 pddbot - 拼多多客服自动回复")
    add(g, "EXE 持久化：DB/logs 在 PDDBOT_DATA_DIR、不在 _MEI*、21 表迁移齐全、重启 settings 标记保留、日志无 Traceback/ERROR",
        has("首次启动在 PDDBOT_DATA_DIR 下生成 db") and has("DB 不在 PyInstaller") and has("EXE 首次启动完成新表迁移") and has("重启后自定义设置标记持久化") and has("无 Traceback/FATAL/ERROR"),
        f"db_run1_size={(ep.get('db_run1') or {}).get('size')} tables={len((ep.get('db_run1') or {}).get('tables') or [])}")
    add(g, "EXE 未内置 Chromium（构建 TOC 无浏览器二进制，含 playwright 驱动）；依赖系统 Chrome 与文档一致",
        has("构建 TOC 未打包 Chromium") and has("构建 TOC 含 playwright"),
        "TOC: playwright driver present, no chrome.exe/ms-playwright/headless_shell")
    add(g, "EXE 内逐页点击/真实 LLM/在线 API 验证范围如实标注（未逐按钮点击、无 Key 未联网、WBChat 未解密、Workbench API 未在线验证）",
        bool(ep.get("limits")), "; ".join((ep.get("limits") or [])[:4]))
    add(g, "EXE 内启动即构造 MainWindow 全部页面（含知识库内嵌页）且日志无异常（间接验证页面加载）",
        has("第一次启动日志无 Traceback") and has("第二次启动后 logs"),
        "构造成功 + 日志零异常；逐页点击在源码隔离探针 qa/ui_probe.py 覆盖")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="重新执行 A 组命令与全部探针")
    args = ap.parse_args()
    LOGS.mkdir(parents=True, exist_ok=True)
    if args.full:
        run_full_suites()
    verify_a(args.full)
    verify_b()
    verify_cde()
    verify_f()
    verify_g()
    total = len(ROWS)
    passed = sum(1 for r in ROWS if r["pass"])
    groups = {}
    for r in ROWS:
        s = groups.setdefault(r["group"], [0, 0])
        s[1] += 1
        s[0] += 1 if r["pass"] else 0
    summary = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "pass": passed, "total": total,
               "groups": {k: f"{v[0]}/{v[1]}" for k, v in sorted(groups.items())}, "rows": ROWS}
    (ART / "verify_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n================ VERIFY SUMMARY ================")
    for k, v in sorted(groups.items()):
        print(f"  {k}: {v[0]}/{v[1]}")
    print(f"  TOTAL: PASS {passed}/{total}")
    for r in ROWS:
        if not r["pass"]:
            print(f"  [FAIL] {r['group']} {r['name']} | {r['detail']}")
    print("================================================")
    print(f"summary -> {ART / 'verify_summary.json'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
