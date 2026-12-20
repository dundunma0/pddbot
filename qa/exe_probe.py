#!/usr/bin/env python
"""task-7 最终 EXE 隔离实机探针（只读 dist；复制到 qa 下运行；只管理自己启动的进程）。

步骤：dist 体检/哈希 → 复制 exe 到 qa/artifacts/exe_run → 最小 PATH + PDDBOT_DATA_DIR 到 qa 数据目录
→ 启动、枚举主窗口标题 → 关闭自己的进程 → 检查 DB/logs/新表/敏感文件
→ 写入自定义标记设置 → 重启验证持久化 → 日志无 Traceback/fatal/ERROR
→ 检查冻结包 TOC 无 Chromium → 记录 Chrome 依赖说明。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "qa" / "artifacts"
EXE_DIR = ART / "exe_run"
DATA_DIR = ART / "data" / "exe_final"
EXPECTED_SIZE = 101232315
EXPECTED_SHA = "8ed7cfa7ba15e7a2eb4e9e78c074164298a1f8565d82fb681af82b73ab6d17cd"
EXPECTED_TITLE = "pddbot - 拼多多客服自动回复"

RESULTS: list[dict] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    ok = bool(cond)
    RESULTS.append({"name": name, "pass": ok, "detail": str(detail)[:1800]})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {str(detail)[:300]}" if detail else ""), flush=True)
    return ok


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def windows_of_pid(pid: int) -> list[tuple[int, str, str]]:
    out = []

    def _cb(hwnd, lparam):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == pid and user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            out.append((int(hwnd), buf.value, cls.value))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return out


def find_window_by_title(title: str) -> list[dict]:
    """枚举所有顶层窗口（onefile 下窗口属于子进程而非 bootloader PID）。"""
    out: list[dict] = []

    def _cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if title in buf.value:
                    p = wt.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                    out.append({"hwnd": int(hwnd), "pid": int(p.value), "title": buf.value})
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return out


def own_windows(proc_pid: int, title: str) -> list[dict]:
    """只返回属于本次启动的 exe 副本（可执行路径在 qa/artifacts/exe_run 且 PID==bootloader 或父 PID==bootloader）的窗口。"""
    out = []
    for h in find_window_by_title(title):
        try:
            ps = (f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={h['pid']}'; "
                  "if($p){ \"$($p.ParentProcessId)|$($p.ExecutablePath)\" }")
            line = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            line = ""
        ppid, _, exe_path = line.partition("|")
        if str(EXE_DIR).lower() in exe_path.lower() and ppid.strip() in (str(proc_pid), ""):
            if exe_path.strip() and (ppid.strip() == str(proc_pid) or h["pid"] == proc_pid):
                out.append(h)
    return out


def launch(exe: Path, data_dir: Path, log_path: Path) -> tuple[subprocess.Popen, list]:
    env = {
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
        "TEMP": str(ART / "tmp"), "TMP": str(ART / "tmp"),
        "USERPROFILE": os.environ.get("USERPROFILE", ""),
        "APPDATA": os.environ.get("APPDATA", ""), "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        "PATHEXT": os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"),
        "PATH": r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem;C:\Windows\System32\WindowsPowerShell\v1.0",
        "PDDBOT_DATA_DIR": str(data_dir),
    }
    (ART / "tmp").mkdir(parents=True, exist_ok=True)
    events = []
    t0 = time.time()
    with log_path.open("wb") as lf:
        proc = subprocess.Popen([str(exe)], cwd=str(exe.parent), env=env, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    events.append({"t": round(time.time() - t0, 2), "event": "spawn", "pid": proc.pid})
    found_title = ""
    for _ in range(180):
        time.sleep(0.5)
        if proc.poll() is not None:
            events.append({"t": round(time.time() - t0, 2), "event": "exited", "rc": proc.returncode})
            break
        hits = own_windows(proc.pid, EXPECTED_TITLE)
        if hits:
            found_title = EXPECTED_TITLE
            events.append({"t": round(time.time() - t0, 2), "event": "window", "windows": hits, "bootloader_pid": proc.pid})
            break
    check(f"启动后出现主窗口标题「{EXPECTED_TITLE}」", found_title == EXPECTED_TITLE, json.dumps(events[-1], ensure_ascii=False))
    return proc, events


def close_own(proc: subprocess.Popen, events: list) -> None:
    # 只操作本探针副本 exe（qa/artifacts/exe_run/pddbot.exe）的窗口
    for h in own_windows(proc.pid, EXPECTED_TITLE):
        user32.PostMessageW(h["hwnd"], 0x0010, 0, 0)  # WM_CLOSE
        events.append({"event": "wm_close", "hwnd": h["hwnd"], "pid": h["pid"]})
    try:
        rc = proc.wait(timeout=15)
        events.append({"event": "exit_after_wm_close", "rc": rc})
    except subprocess.TimeoutExpired:
        events.append({"event": "wm_close_timeout_tree_kill", "pid": proc.pid})
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        try:
            rc = proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = proc.wait(timeout=8)
        events.append({"event": "tree_killed", "rc": rc})
    # 兜底：仅清理可执行路径位于本探针副本目录的 pddbot.exe 残留
    try:
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='pddbot.exe'\" | "
              "Where-Object { $_.ExecutablePath -like '*qa\\artifacts\\exe_run*' } | ForEach-Object { $_.ProcessId }")
        for line in subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15).stdout.split():
            if line.strip().isdigit():
                subprocess.run(["taskkill", "/F", "/T", "/PID", line.strip()], capture_output=True)
                events.append({"event": "cleanup_own_copy_pid", "pid": int(line.strip())})
    except Exception:
        pass


def scan_logs(log_dir: Path) -> dict:
    out = {"files": {}, "bad": []}
    if not log_dir.exists():
        return out
    for p in sorted(log_dir.rglob("*")):
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            out["files"][p.name] = f"<unreadable {e}>"
            continue
        bad = [ln for ln in txt.splitlines() if any(k in ln for k in ("Traceback (most recent call last)", "FATAL", "fatal error", "ERROR", "CRITICAL"))]
        out["files"][p.name] = {"bytes": p.stat().st_size, "lines": len(txt.splitlines()), "bad_lines": bad[:8]}
        if bad:
            out["bad"].append({"file": p.name, "lines": bad[:8]})
    return out


def db_info(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        tables = sorted(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        settings = {}
        try:
            settings = dict(con.execute("SELECT key, value FROM settings").fetchall())
        except Exception:
            pass
        return {"tables": tables, "settings": settings, "size": db.stat().st_size, "sha256": sha256_file(db)}
    finally:
        con.close()


def main() -> int:
    dist = ROOT / "dist"
    entries = sorted(p.name for p in dist.iterdir())
    check("dist 仅含 pddbot.exe + BUILD_INFO.json", entries == ["BUILD_INFO.json", "pddbot.exe"], str(entries))
    exe_src = dist / "pddbot.exe"
    size = exe_src.stat().st_size
    sha = sha256_file(exe_src).lower()
    check("最终 EXE 大小 = 101,232,315 bytes", size == EXPECTED_SIZE, f"size={size}")
    check("最终 EXE SHA-256 = 8ED7…17CD（planner 最新最终版）", sha == EXPECTED_SHA, f"sha256={sha}")
    info = json.loads((dist / "BUILD_INFO.json").read_text(encoding="utf-8-sig"))
    check("BUILD_INFO.json 与 dist 实际大小/哈希/时间一致（02:26:12 最终重建）",
          int(info.get("size_bytes", -1)) == size and str(info.get("sha256", "")).lower() == sha and str(info.get("built_at", "")).startswith("2026-12-20 02:26")
          and info.get("mode") == "onefile + windowed",
          f"built_at={info.get('built_at')} size={info.get('size_bytes')} sha_ok={str(info.get('sha256','')).lower()==sha}")
    # 静态打包检查：无 Chromium 浏览器二进制（TOC/构建目录，只读）
    tocs = list((ROOT / "build").rglob("*.toc")) if (ROOT / "build").exists() else []
    toc_txt = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in tocs)
    has_chrome_bin = any(k in toc_txt.lower() for k in ("chrome.exe", "headless_shell", "ms-playwright", ".local-browsers", "chrome-win", "chromium-1"))
    check("构建 TOC 未打包 Chromium/Chrome 浏览器二进制（依赖系统 Chrome）", bool(tocs) and not has_chrome_bin,
          f"toc_files={len(tocs)} chrome_hits={has_chrome_bin}")
    pw_txt = ""
    for p in tocs:
        t = p.read_text(encoding="utf-8", errors="ignore")
        if "playwright" in t.lower():
            pw_txt = t
            break
    check("构建 TOC 含 playwright 驱动/node 运行时（网页模式依赖随包）", "playwright" in pw_txt.lower(), f"playwright_toc_len={len(pw_txt)}")
    # 复制运行
    if EXE_DIR.exists():
        shutil.rmtree(EXE_DIR)
    EXE_DIR.mkdir(parents=True, exist_ok=True)
    exe = EXE_DIR / "pddbot.exe"
    shutil.copy2(exe_src, exe)
    check("复制 EXE 到 qa/artifacts/exe_run/（复制件哈希与原一致）", sha256_file(exe).lower() == sha, str(exe))
    if DATA_DIR.exists():
        shutil.rmtree(DATA_DIR)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    events1: list = []
    events2: list = []
    log_scan1 = log_scan2 = {}
    dbinfo1 = dbinfo2 = startinfo = {}
    proc = None
    try:
        # ---- 第一次启动 ----
        proc, ev = launch(exe, DATA_DIR, ART / "exe_run_stdout_1.log")
        events1.extend(ev)
        wins1 = own_windows(proc.pid, EXPECTED_TITLE)
        alive1 = proc.poll() is None and bool(wins1)
        check("第一次启动：进程存活且主窗口标题正确（windowed 无控制台）", alive1,
              f"bootloader_pid={proc.pid} poll={proc.poll()} windows={wins1}")
        time.sleep(2.0)
        db_path = DATA_DIR / "db" / "pddbot.db"
        logs_dir = DATA_DIR / "logs"
        check("首次启动在 PDDBOT_DATA_DIR 下生成 db\\pddbot.db", db_path.is_file(), f"db={db_path} size={db_path.stat().st_size if db_path.exists() else 0}")
        check("首次启动在 PDDBOT_DATA_DIR 下生成 logs\\ 且含日志文件", logs_dir.is_dir() and any(logs_dir.iterdir()),
              f"logs={[p.name for p in logs_dir.iterdir()] if logs_dir.exists() else []}")
        # 私有路径不在 _MEIPASS/_MEIxxxx：数据目录在 qa 下，检查临时目录未出现 pddbot.db
        mei_hits = []
        for base in (Path(os.environ.get("TEMP", r"C:\Windows\Temp")), Path(r"C:\Users\myy24\AppData\Local\Temp")):
            try:
                if base.is_dir():
                    for p in base.glob("_MEI*"):
                        if (p / "db" / "pddbot.db").exists() or (p / "pddbot.db").exists():
                            mei_hits.append(str(p))
            except Exception:
                pass
        check("DB 不在 PyInstaller 临时解包目录（_MEI*/db 不存在 pddbot.db）", not mei_hits, f"mei_hits={mei_hits}")
        # 数据目录顶层清单
        top = sorted(p.name for p in DATA_DIR.iterdir())
        print(f"  [info] DATA_DIR top={top}", flush=True)
        if db_path.is_file():
            dbinfo1 = db_info(db_path)
            need = ["policy_rule", "knowledge_raw_document", "knowledge_import", "knowledge_message", "knowledge_pair",
                    "product_category", "product_profile", "corpus_pack", "corpus_intent", "corpus_entry", "knowledge_gap",
                    "catalog_item", "qa_item", "chat_message", "action_log", "settings"]
            missing = [t for t in need if t not in dbinfo1["tables"]]
            check("EXE 首次启动完成新表迁移（policy_rule/knowledge_*/product_*/corpus_* 等全部存在）", not missing,
                  f"tables={len(dbinfo1['tables'])} missing={missing}")
            check("EXE DB 默认设置未偏离：bot.test_mode 缺省=false、app.target_mode 缺省=web（未物化到 DB 时按默认）",
                  dbinfo1["settings"].get("bot.test_mode", "false") == "false" and dbinfo1["settings"].get("app.target_mode", "web") == "web"
                  and "settings" in dbinfo1["tables"],
                  f"materialized_settings={len(dbinfo1['settings'])} test_mode={dbinfo1['settings'].get('bot.test_mode', '(default false)')} target_mode={dbinfo1['settings'].get('app.target_mode', '(default web)')}")
            check("EXE 数据目录不含 .env / storage_state.json 等仓库私有文件", not (DATA_DIR / ".env").exists() and not (DATA_DIR / "storage_state.json").exists(),
                  f"top={top}")
        close_own(proc, events1)
        proc = None
        log_scan1 = scan_logs(logs_dir)
        check("第一次启动日志无 Traceback/FATAL/ERROR", not log_scan1.get("bad"), json.dumps(log_scan1, ensure_ascii=False)[:600])
        # 在隔离 DB 写入自定义标记设置（持久化探针）
        marker = f"qa_marker_{int(time.time())}"
        if db_path.is_file():
            con = sqlite3.connect(str(db_path))
            con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)", ("qa.persist_marker", marker))
            con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)", ("qa.persist_note", "QA EXE 重启持久化探针"))
            con.commit(); con.close()
        else:
            marker = ""

        # ---- 第二次启动 ----
        proc, ev2 = launch(exe, DATA_DIR, ART / "exe_run_stdout_2.log")
        events2.extend(ev2)
        wins2 = own_windows(proc.pid, EXPECTED_TITLE)
        alive2 = proc.poll() is None and bool(wins2)
        check("第二次启动：进程存活且主窗口标题正确", alive2, f"bootloader_pid={proc.pid} poll={proc.poll()} windows={wins2}")
        time.sleep(2.0)
        if db_path.is_file():
            dbinfo2 = db_info(db_path)
            check("重启后自定义设置标记持久化（qa.persist_marker 与写入值一致）",
                  dbinfo2["settings"].get("qa.persist_marker") == marker and dbinfo2["settings"].get("qa.persist_note") == "QA EXE 重启持久化探针",
                  f"marker={marker} read={dbinfo2['settings'].get('qa.persist_marker')}")
            check("重启后表集合不变（未重建/未丢表）", set(dbinfo2["tables"]) >= set((dbinfo1 or {}).get("tables") or []),
                  f"tables1={len((dbinfo1 or {}).get('tables') or [])} tables2={len(dbinfo2['tables'])}")
        close_own(proc, events2)
        proc = None
        log_scan2 = scan_logs(logs_dir)
        # 旧日志也在 logs 目录中（可能轮转），统一扫描两轮并集
        all_bad = []
        for p in logs_dir.glob("*"):
            if p.is_file():
                if p.name not in log_scan1.get("files", {}) and p.name not in log_scan2.get("files", {}):
                    txt = p.read_text(encoding="utf-8", errors="replace")
                    bad = [ln for ln in txt.splitlines() if any(k in ln for k in ("Traceback (most recent call last)", "FATAL", "fatal error", "ERROR", "CRITICAL"))]
                    if bad:
                        all_bad.append({"file": p.name, "lines": bad[:8]})
        check("第二次启动后 logs 目录全部日志无 Traceback/FATAL/ERROR", not all_bad and not log_scan2.get("bad"),
              json.dumps({"bad_other": all_bad, "scan2_bad": log_scan2.get("bad")}, ensure_ascii=False)[:500])
        # stdout 重定向文件同样检查
        so_bad = []
        for p in (ART / "exe_run_stdout_1.log", ART / "exe_run_stdout_2.log"):
            if p.exists():
                t = p.read_text(encoding="utf-8", errors="replace")
                if any(k in t for k in ("Traceback (most recent call last)", "FATAL")):
                    so_bad.append(p.name)
        check("EXE 标准输出/错误重定向文件无 Traceback/FATAL", not so_bad, str(so_bad))
        # raw_chats 位置（如存在应在 DATA_DIR）
        rc_dirs = [str(DATA_DIR / "raw_chats")] if (DATA_DIR / "raw_chats").exists() else []
        print(f"  [info] raw_chats dirs in data dir={rc_dirs}; logs files={list(log_scan2.get('files', {}).keys())}", flush=True)
        check("raw_chats（如创建）位于持久数据目录而非 _MEIPASS", all(str(DATA_DIR) in x for x in rc_dirs), str(rc_dirs))
    finally:
        if proc is not None and proc.poll() is None:
            try:
                close_own(proc, events1)
            except Exception:
                pass

    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "pass": sum(1 for r in RESULTS if r["pass"]), "total": len(RESULTS),
        "results": RESULTS, "events1": events1, "events2": events2,
        "dist": {"entries": entries, "size": size, "sha256": sha, "build_info": info},
        "data_dir": str(DATA_DIR),
        "db_run1": {"tables": (dbinfo1 or {}).get("tables"), "size": (dbinfo1 or {}).get("size"), "sha256": (dbinfo1 or {}).get("sha256")},
        "db_run2": {"tables": (dbinfo2 or {}).get("tables"), "size": (dbinfo2 or {}).get("size"), "sha256": (dbinfo2 or {}).get("sha256")},
        "logs_run1": log_scan1, "logs_run2": log_scan2,
        "limits": [
            "EXE 启动即构造 MainWindow（10 页 + 知识库内嵌页）；未做逐页点击自动化，逐页点击在源码隔离探针 qa/ui_probe.py 中覆盖，EXE 内逐页仅由构造与无异常日志间接确认",
            "真实 LLM 未联网调用（无 Key）；WBChat 加密库未读取/未解密；PddWorkbench API 线索未在线验证",
            "EXE 未内置 Chromium；网页模式依赖系统 Chrome（Playwright 驱动随包，Chrome 路径由构建 TOC + packaging/README.md 与源码 config.browser_channel 佐证）",
        ],
    }
    (ART / "exe_probe.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n==== EXE PROBE: PASS {out['pass']}/{out['total']} ====", flush=True)
    return 0 if out["pass"] == out["total"] else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        tb = traceback.format_exc()
        print(tb, flush=True)
        RESULTS.append({"name": "EXE 探针未抛异常", "pass": False, "detail": tb[-1200:]})
        (ART / "exe_probe_crash.json").write_text(json.dumps({"results": RESULTS, "traceback": tb}, ensure_ascii=False, indent=1), encoding="utf-8")
        rc = 1
    sys.exit(rc)
