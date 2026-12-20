"""End-to-end verification for dist\\pddbot.exe (packaging task-2).

Run with the project venv (stdlib only)::

    .venv\\Scripts\\python.exe tests\\packaging\\e2e_exe.py

What it does (all real processes, no mocks):
  A. Artifact check: dist\\pddbot.exe exists, size/SHA256, dist contains no local data/secrets.
  B. Isolated run with PDDBOT_DATA_DIR on dist\\pddbot.exe + probe env (PDDBOT_E2E_*):
     real windowed exe starts, real event loop, MainWindow title checked, DB/logs created
     in the data dir (NOT under _MEIPASS), marker written through core.settings.set,
     selftest (LLM stack imports + build_agent + Playwright driver start + Qt image plugins).
  C. Second launch (restart) on the same data dir: marker read back from SQLite (persistence).
  D. Default data-dir run: copy exe to an isolated install dir, launch WITHOUT
     PDDBOT_DATA_DIR and with a Python-free minimal PATH; detect the window via
     EnumWindows, close it with WM_CLOSE, verify db\\pddbot.db + logs created next to the exe.
  E. Restart in default data dir: window appears again, DB file still there, logs clean.
  F. Source-mode regressions: llm._smoke_test; source config paths unchanged; source GUI
     via pddbot_entry.py with isolated data dir (short probe run).

Evidence (JSON + logs + probe outputs) is written under tests\\packaging\\evidence\\.
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests" / "packaging"
EVID = TESTS / "evidence"
EXE = ROOT / "dist" / "pddbot.exe"
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
APP_TITLE = "pddbot - 拼多多客服自动回复"
MARKER_KEY = "e2e.marker"
MARKER_VALUE = "e2e-marker-20261219-ok"
FAKE_KEY = "sk-e2e-fake-not-a-real-key"

MIN_PATH = r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem;C:\Windows\System32\WindowsPowerShell\v1.0"

RESULTS: list[dict] = []

# task-4/5 新增表(冻结后首次启动必须全部迁移出来)
KNOWLEDGE_TABLES = {
    "product_category", "product_profile", "corpus_pack", "corpus_intent", "corpus_entry",
    "knowledge_raw_document", "knowledge_import", "knowledge_message", "knowledge_pair",
    "policy_rule", "knowledge_gap",
}
EXPECTED_TABLES = KNOWLEDGE_TABLES | {
    "action_log", "card_code", "catalog_item", "chat_message", "conv_state", "order_state",
    "qa_item", "settings", "stage_config",
}


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f" | {detail}" if detail else ""), flush=True)
    return bool(ok)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def min_env(**overrides: str) -> dict:
    keep = [
        "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        "PROGRAMDATA", "COMSPEC", "PATHEXT", "OS", "NUMBER_OF_PROCESSORS", "USERNAME",
        "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE",
    ]
    env = {k: os.environ[k] for k in keep if k in os.environ}
    for k in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "UV", "UV_RUN_RECURSION_DEPTH",
              "PDDBOT_DATA_DIR", "PDDBOT_E2E_PROBE", "PDDBOT_E2E_SET", "PDDBOT_E2E_SELFTEST"):
        env.pop(k, None)
    env["PATH"] = MIN_PATH
    env.update(overrides)
    return env


# ---------------------------------------------------------------------------
# Win32 window helpers (ctypes)
# ---------------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def descendant_pids(root_pid: int) -> set[int]:
    """Onefile bootloader 会再起一个子进程跑真正的 Python 应用;
    窗口属于子进程,所以按父进程链收集 root_pid 的所有后代 PID。"""
    snap = _kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, 0, -1):
        return set()
    children: dict[int, list[int]] = {}
    try:
        pe = _PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            children.setdefault(int(pe.th32ParentProcessID), []).append(int(pe.th32ProcessID))
            ok = _kernel32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        _kernel32.CloseHandle(snap)
    out: set[int] = set()
    stack = [root_pid]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


def visible_windows_for_pid(pid: int) -> list[dict]:
    found: list[dict] = []

    def _cb(hwnd, _lparam):
        wpid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and _user32.IsWindowVisible(hwnd):
            n = _user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            _user32.GetWindowTextW(hwnd, buf, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(hwnd, cls, 256)
            rect = wintypes.RECT()
            _user32.GetWindowRect(hwnd, ctypes.byref(rect))
            found.append({
                "hwnd": int(hwnd),
                "title": buf.value,
                "class": cls.value,
                "width": rect.right - rect.left,
                "height": rect.bottom - rect.top,
            })
        return True

    _user32.EnumWindows(_EnumWindowsProc(_cb), 0)
    return found


def wait_for_window(root_pid: int, timeout_s: float) -> dict | None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        pids = {root_pid} | descendant_pids(root_pid)
        for pid in pids:
            wins = visible_windows_for_pid(pid)
            for w in wins:
                if w["title"] == APP_TITLE:
                    return {"window": w, "all": wins, "window_pid": pid, "pids": sorted(pids)}
        time.sleep(0.25)
    return None


def kill_tree(pid: int) -> None:
    """Kill the onefile bootloader and its child app process (ours only)."""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, timeout=20)
    except Exception:
        pass


def close_window(hwnd: int) -> bool:
    WM_CLOSE = 0x0010
    return bool(_user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def wait_exit(proc: subprocess.Popen, timeout_s: float) -> int | None:
    try:
        return proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return None


def meipass_db_hits() -> list[str]:
    """While the exe runs, look for pddbot.db inside any _MEIxxxx extraction dir."""
    hits = []
    tmp = Path(tempfile.gettempdir())
    for d in tmp.glob("_MEI*"):
        try:
            for p in d.rglob("pddbot.db"):
                hits.append(str(p))
        except Exception:
            pass
    return hits


def read_settings_row(db_path: Path, key: str) -> dict | None:
    if not db_path.is_file():
        return None
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute("SELECT key, value, updated_at FROM settings WHERE key=?", (key,)).fetchone()
        return {"key": row[0], "value": row[1], "updated_at": row[2]} if row else None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def list_tables(db_path: Path) -> list[str]:
    if not db_path.is_file():
        return []
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    except sqlite3.Error:
        return []
    finally:
        con.close()


def scan_logs_for_errors(log_dir: Path) -> list[str]:
    bad = []
    if not log_dir.is_dir():
        return bad
    for p in log_dir.glob("*.log"):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if "Traceback (most recent call last)" in line or "| ERROR" in line or "CRITICAL" in line:
                bad.append(f"{p.name}:{i}: {line[:200]}")
    return bad


def read_dotenv_values(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip().strip('"').strip("'")
        if v:
            out[k.strip()] = v
    return out


# ---------------------------------------------------------------------------
# A. Artifact check
# ---------------------------------------------------------------------------
def step_artifact() -> dict:
    info: dict = {}
    ok = check("A1 exe exists", EXE.is_file(), str(EXE))
    if not ok:
        return info
    info["exe_path"] = str(EXE)
    info["size_bytes"] = EXE.stat().st_size
    info["size_mb"] = round(EXE.stat().st_size / 1024 / 1024, 2)
    info["sha256"] = sha256_file(EXE)
    info["mtime"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(EXE.stat().st_mtime))
    check("A2 exe size sanity (>30MB, onefile with Qt+Playwright+LangChain)", info["size_bytes"] > 30 * 1024 * 1024,
          f"{info['size_mb']} MB, sha256={info['sha256']}")

    # dist contents: only expected build artifacts; no local data
    dist_files = sorted(str(p.relative_to(ROOT / "dist")) for p in (ROOT / "dist").rglob("*"))
    info["dist_entries"] = dist_files
    forbidden_names = {".env", "storage_state.json", "pddbot.db", ".venv", "logs", "captures", "db"}
    bad_entries = [f for f in dist_files if Path(f).name in forbidden_names or Path(f).suffix in (".db", ".sqlite")]
    check("A3 dist has no .env/db/storage_state/logs/captures/.venv entries", not bad_entries, f"entries={dist_files}")
    check("A4 dist contains pddbot.exe", "pddbot.exe" in dist_files, f"entries={dist_files}")

    # secret scan: real .env values (read-only) must not be embedded in the exe
    dotenv = read_dotenv_values(ROOT / ".env")
    secrets = []
    for k, v in dotenv.items():
        if any(t in k.upper() for t in ("KEY", "WEBHOOK", "TOKEN", "SECRET", "PASSWORD")) and len(v) >= 8:
            secrets.append(v)
    blob = EXE.read_bytes()
    leaked = [s[:6] + "***" for s in secrets if s.encode("utf-8") in blob]
    info["dotenv_secret_values_checked"] = len(secrets)
    check("A5 no real .env secret value embedded in exe", not leaked,
          f"checked {len(secrets)} value(s); leaked={leaked}")
    # also make sure the real DB path is not baked into the exe
    real_db = os.path.normcase(str(ROOT / "db" / "pddbot.db"))
    check("A6 real repo DB path not embedded in exe", os.path.normcase(real_db).encode() not in blob.lower(),
          real_db)
    return info


# ---------------------------------------------------------------------------
# B/C. Isolated PDDBOT_DATA_DIR runs (probe env)
# ---------------------------------------------------------------------------
def step_isolated_probe() -> dict:
    out: dict = {}
    data_dir = EVID / "data_isolated"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    probe1 = EVID / "probe_run1.json"
    probe2 = EVID / "probe_run2.json"
    for p in (probe1, probe2):
        if p.exists():
            p.unlink()

    env1 = min_env(
        PDDBOT_DATA_DIR=str(data_dir),
        PDDBOT_E2E_PROBE=str(probe1),
        PDDBOT_E2E_AUTOQUIT_MS="5000",
        PDDBOT_E2E_SET=f"{MARKER_KEY}={MARKER_VALUE}",
        PDDBOT_E2E_SELFTEST="1",
        DEEPSEEK_API_KEY=FAKE_KEY,
    )
    t0 = time.time()
    p1 = subprocess.Popen([str(EXE)], cwd=str(data_dir), env=env1)
    rc1 = wait_exit(p1, 240)
    wall1 = round(time.time() - t0, 1)
    check("B1 run1 exit code 0", rc1 == 0, f"pid={p1.pid} rc={rc1} wall={wall1}s")
    d1 = json.loads(probe1.read_text(encoding="utf-8")) if probe1.is_file() else {}
    out["run1"] = {"pid": p1.pid, "rc": rc1, "wall_s": wall1, "probe": d1}

    check("B2 run1 no fatal exception in exe", "fatal" not in d1, (d1.get("fatal") or "")[:300])
    check("B3 run1 MainWindow visible with expected title",
          d1.get("title_match") is True and APP_TITLE in (d1.get("visible_titles") or []),
          f"titles={d1.get('visible_titles')}")
    cfg = d1.get("config", {})
    check("B4 frozen=True", cfg.get("frozen") is True, str(cfg.get("frozen")))
    check("B5 DATA_DIR == PDDBOT_DATA_DIR", os.path.normcase(cfg.get("DATA_DIR", "")) == os.path.normcase(str(data_dir)),
          f"DATA_DIR={cfg.get('DATA_DIR')}")
    check("B6 ROOT == DATA_DIR", cfg.get("ROOT") == cfg.get("DATA_DIR"), f"ROOT={cfg.get('ROOT')}")
    check("B7 DB path is under data dir", os.path.normcase(cfg.get("DB_PATH", "")).startswith(os.path.normcase(str(data_dir)) + os.sep),
          f"DB_PATH={cfg.get('DB_PATH')}")
    check("B8 DB not under _MEIPASS", cfg.get("DB_under_meipass") is False, f"meipass={cfg.get('meipass')}")
    check("B9 db\\pddbot.db created in data dir", cfg.get("DB_exists") is True, f"size={cfg.get('DB_SIZE')}")
    check("B10 logs\\ created in data dir with pddbot log", cfg.get("LOGS_DIR_exists") is True and any(
        n.startswith("pddbot_") for n in (cfg.get("LOGS_entries") or [])), f"logs={cfg.get('LOGS_entries')}")
    check("B11 assets read from bundle _MEIPASS", cfg.get("ASSETS_DIR_under_meipass") is True and cfg.get("ASSETS_APP_ICON_exists") is True,
          f"ASSETS_DIR={cfg.get('ASSETS_DIR')}")
    check("B12 guide JPG asset resolvable in bundle", cfg.get("CARD_CODE_GUIDE_IMAGE_exists") is True,
          str(cfg.get("CARD_CODE_GUIDE_IMAGE")))
    check("B13 stdout/stderr were None at process entry (really windowed, no console) and got bound",
          d1.get("entry_stdio_before_bind", {}).get("stdout_is_none") is True
          and d1.get("entry_stdio_before_bind", {}).get("stderr_is_none") is True,
          str(d1.get("entry_stdio_before_bind")))
    sp = d1.get("settings_probe", {})
    check("B14 settings.set() wrote marker and read it back in-process",
          sp.get("read_before_set") == "" and sp.get("read_after_set") == MARKER_VALUE, str(sp))
    st = d1.get("selftest", {})
    check("B15 selftest imports ok (bot/llm/runtime/tools)", st.get("imports") == "ok", str(st.get("imports_error", ""))[:300])
    check("B16 selftest build_agent compiled", bool(st.get("build_agent")), str(st.get("build_agent_error", ""))[:400])
    pw = st.get("playwright_driver", {})
    check("B17 playwright driver node.exe + cli.js present in bundle and started",
          st.get("playwright_start") == "ok" and pw.get("node_exists") and pw.get("cli_exists"),
          f"node={pw.get('node')} err={str(st.get('playwright_error', ''))[:300]}")
    qi = st.get("qt_images", {})
    check("B18 Qt image plugins load bundled PNG icon + JPG guide",
          qi.get("icon_loaded") is True and qi.get("guide_png_loaded") is True, str(qi))
    check("B19 window icon not null", d1.get("window_icon_is_null") is False, str(d1.get("window_icon_is_null")))

    db = data_dir / "db" / "pddbot.db"
    row = read_settings_row(db, MARKER_KEY)
    out["run1"]["sqlite_marker_row"] = row
    check("B20 SQLite row for marker exists in data-dir DB", bool(row and row["value"] == MARKER_VALUE), str(row))
    out["run1"]["db_stat"] = {"path": str(db), "size": db.stat().st_size if db.is_file() else None,
                              "mtime": db.stat().st_mtime if db.is_file() else None}
    errs = scan_logs_for_errors(data_dir / "logs")
    check("B21 run1 logs have no Traceback/ERROR", not errs, str(errs[:3]))
    console_log = data_dir / "logs" / "exe_console.log"
    check("B22 windowed console sink file exists", console_log.is_file(),
          f"size={console_log.stat().st_size if console_log.is_file() else 0}")

    # ---- task-6: knowledge backend + upgraded pages inside the frozen exe ----
    tables = list_tables(db)
    out["run1"]["db_tables"] = tables
    missing_tables = sorted(EXPECTED_TABLES - set(tables))
    check("B23 knowledge/product/corpus tables migrated in data-dir DB", not missing_tables,
          f"tables={len(tables)} missing={missing_tables}")

    kn = st.get("knowledge", {})
    check("B24 frozen selftest: knowledge backend ran without error",
          not st.get("knowledge_error") and bool(kn), str(st.get("knowledge_error", ""))[-500:])
    imp = kn.get("import", {})
    check("B25 import_text archived raw chat under DATA_DIR (not _MEIPASS)",
          imp.get("stored_under_data_dir") is True and imp.get("stored_under_meipass") is False
          and imp.get("stored_exists") is True and imp.get("pairs_inserted") == 3, str(imp))
    ret = kn.get("retrieval", {})
    check("B26 offline drafts + approve + category-isolated retrieval work in frozen exe",
          ret.get("huajiao_has_seal") is True and ret.get("huajiao_has_bread") is False
          and ret.get("bread_has_7days") is True and ret.get("bread_has_pepper") is False
          and ret.get("huajiao_items", 0) >= 1 and ret.get("bread_items", 0) >= 1
          and kn.get("product_drafts_1", {}).get("profiles_created", 0) >= 3
          and kn.get("corpus_drafts", {}).get("entries_created", 0) >= 3,
          f"retrieval={ret} products={kn.get('product_drafts_1')} corpus={kn.get('corpus_drafts')}")
    pol = kn.get("policy", {})
    check("B27 boundary engine in frozen exe: refund -> handoff/block, hello -> allow",
          pol.get("refund_category") in ("review", "escalate", "block")
          and pol.get("refund_requires_handoff") is True
          and pol.get("refund_block_auto_send") is True
          and pol.get("hello_category") == "allow", str(pol))
    check("B28 classify recognized 花椒 from imported/approved knowledge",
          kn.get("classify", {}).get("category_key") == "花椒", str(kn.get("classify")))
    raw = data_dir / "raw_chats"
    raw_files = sorted(str(p) for p in raw.rglob("*.txt")) if raw.is_dir() else []
    out["run1"]["raw_chats_files"] = raw_files
    check("B29 raw_chats archive file exists under DATA_DIR",
          bool(raw_files) and all(
              os.path.normcase(f).startswith(os.path.normcase(str(data_dir)) + os.sep) for f in raw_files
          ), str(raw_files[:3]))

    gui = d1.get("gui_selftest", {})
    out["run1"]["gui_selftest"] = gui
    check("B30 GUI selftest: 10 legacy nav items (incl. 商品/问答) all switch without error",
          gui.get("nav_count") == 10 and gui.get("has_catalog_nav") is True and gui.get("has_qa_nav") is True
          and gui.get("has_legacy_navs") is True and len(gui.get("switched_pages") or []) == 10
          and (gui.get("switched_pages") or [])[:3] == ["HomePage", "CatalogPage", "QaPage"],
          f"nav={gui.get('nav_items')} switched={gui.get('switched_pages')} err={str(gui.get('error', ''))[-300:]}")
    check("B31 GUI selftest: 知识库 entry button visible; click opens QaPage + embedded KnowledgePage tab",
          "知识库" in (gui.get("knowledge_button_text") or "") and gui.get("knowledge_button_visible") is True
          and gui.get("after_knowledge_click_nav_row") == 2
          and gui.get("after_knowledge_click_stack_class") == "QaPage"
          and gui.get("knowledge_page_class") == "KnowledgePage"
          and gui.get("knowledge_page_visible") is True
          and "知识库" in (gui.get("qa_current_tab") or ""),
          f"btn={gui.get('knowledge_button_text')!r} tab={gui.get('qa_current_tab')!r} "
          f"knowledge_class={gui.get('knowledge_page_class')} workers={gui.get('workers_finished')}")
    check("B32 no unhandled exceptions in Qt slots/threads during run1",
          d1.get("unhandled_exceptions") == [], str(d1.get("unhandled_exceptions"))[:500])

    # ---- Run 2: restart, no SET, no SELFTEST -> read persisted marker ----
    env2 = min_env(
        PDDBOT_DATA_DIR=str(data_dir),
        PDDBOT_E2E_PROBE=str(probe2),
        PDDBOT_E2E_AUTOQUIT_MS="4000",
    )
    t0 = time.time()
    p2 = subprocess.Popen([str(EXE)], cwd=str(data_dir), env=env2)
    rc2 = wait_exit(p2, 180)
    wall2 = round(time.time() - t0, 1)
    check("C1 run2 (restart) exit code 0", rc2 == 0, f"pid={p2.pid} rc={rc2} wall={wall2}s")
    d2 = json.loads(probe2.read_text(encoding="utf-8")) if probe2.is_file() else {}
    out["run2"] = {"pid": p2.pid, "rc": rc2, "wall_s": wall2, "probe": d2}
    sp2 = d2.get("settings_probe", {})
    check("C2 run2 window visible with expected title", d2.get("title_match") is True, str(d2.get("visible_titles")))
    check("C3 marker persisted across restart (settings.get inside new process)",
          sp2.get("read_marker") == MARKER_VALUE, str(sp2))
    row2 = read_settings_row(db, MARKER_KEY)
    out["run2"]["sqlite_marker_row"] = row2
    check("C4 marker row still in SQLite after restart", bool(row2 and row2["value"] == MARKER_VALUE), str(row2))
    check("C5 run2 DB still in data dir (not _MEIPASS)", d2.get("config", {}).get("DB_under_meipass") is False,
          str(d2.get("config", {}).get("DB_PATH")))
    errs2 = scan_logs_for_errors(data_dir / "logs")
    check("C6 run2 logs have no Traceback/ERROR", not errs2, str(errs2[:3]))
    tables2 = list_tables(db)
    check("C7 knowledge tables + archived raw_chats persisted across restart",
          not (EXPECTED_TABLES - set(tables2)) and bool(raw_files) and all(os.path.isfile(f) for f in raw_files),
          f"tables={len(tables2)} raw={len(raw_files)}")
    check("C8 run2 no unhandled exceptions", d2.get("unhandled_exceptions") == [],
          str(d2.get("unhandled_exceptions"))[:300])
    return out


# ---------------------------------------------------------------------------
# D/E. Default data dir (= exe dir) normal windowed launches, minimal PATH
# ---------------------------------------------------------------------------
def normal_launch(exe: Path, workdir: Path, tag: str) -> dict:
    env = min_env()
    t0 = time.time()
    # NOTE: no stdout/stderr redirection -- mimics a double-click launch (windowed exe,
    # no console handles), which is exactly the case where sys.stdout/stderr are None.
    proc = subprocess.Popen([str(exe)], cwd=str(workdir), env=env)
    found = wait_for_window(proc.pid, 120)
    launched = round(time.time() - t0, 1)
    res: dict = {
        "pid": proc.pid, "launch_to_window_s": launched, "window_found": bool(found),
        "path_has_python": any(s in env["PATH"].lower() for s in ("python", ".venv")),
        "path_used": env["PATH"],
    }
    if found:
        res.update(found)
        res["meipass_db_hits_while_running"] = meipass_db_hits()
        db = workdir / "db" / "pddbot.db"
        logs_dir = workdir / "logs"
        deadline = time.time() + 30
        while time.time() < deadline and not (db.is_file() and logs_dir.is_dir()):
            time.sleep(0.25)
        res["db_exists_while_running"] = db.is_file()
        res["logs_exists_while_running"] = logs_dir.is_dir()
        res["db_size_while_running"] = db.stat().st_size if db.is_file() else None
        close_window(found["window"]["hwnd"])
    rc = wait_exit(proc, 30)
    if rc is None:
        kill_tree(proc.pid)
        res["killed"] = True
        try:
            rc = proc.wait(timeout=10)
        except Exception:
            rc = None
    res["exit_code"] = rc
    res["wall_s"] = round(time.time() - t0, 1)
    return res


def step_default_dir() -> dict:
    out: dict = {}
    install = EVID / "default_install"
    if install.exists():
        shutil.rmtree(install)
    install.mkdir(parents=True, exist_ok=True)
    exe_copy = install / "pddbot.exe"
    shutil.copy2(EXE, exe_copy)
    check("D1 copied exe to isolated install dir (default data dir test)",
          exe_copy.is_file() and exe_copy.stat().st_size == EXE.stat().st_size, str(exe_copy))

    r1 = normal_launch(exe_copy, install, "normal_run1")
    out["run1"] = r1
    check("D2 normal launch: window visible with expected title (minimal PATH, no Python)",
          r1.get("window_found") is True and r1.get("window", {}).get("title") == APP_TITLE,
          f"pid={r1['pid']} window={r1.get('window')} t={r1.get('launch_to_window_s')}s path={MIN_PATH}")
    check("D3 normal launch: db\\pddbot.db created next to exe", r1.get("db_exists_while_running") is True,
          f"{install / 'db' / 'pddbot.db'} size={r1.get('db_size_while_running')}")
    check("D4 normal launch: logs\\ created next to exe", r1.get("logs_exists_while_running") is True, str(install / "logs"))
    check("D5 no pddbot.db inside any _MEIxxxx temp dir while running", r1.get("meipass_db_hits_while_running") == [],
          str(r1.get("meipass_db_hits_while_running")))
    check("D6 graceful close (WM_CLOSE) -> exit code 0", r1.get("exit_code") == 0, f"rc={r1.get('exit_code')}")

    db = install / "db" / "pddbot.db"
    log_dir = install / "logs"
    errors = scan_logs_for_errors(log_dir)
    check("D7 logs next to exe have no Traceback/ERROR", not errors, str(errors[:3]))
    logs = sorted(p.name for p in log_dir.glob("*")) if log_dir.is_dir() else []
    out["install_logs"] = logs
    check("D8 logs dir contains pddbot_*.log and exe_console.log",
          any(n.startswith("pddbot_") for n in logs) and "exe_console.log" in logs, str(logs))

    # DB rows for default run (no env keys should be present except what .env had; must be clean)
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        keys = [r[0] for r in con.execute("SELECT key FROM settings ORDER BY key").fetchall()]
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
    finally:
        con.close()
    out["db_tables"] = tables
    out["db_settings_keys"] = keys
    check("D9 default-dir DB is a fresh initialized DB (settings table exists, no e2e.marker)",
          "settings" in tables and MARKER_KEY not in keys, f"keys={keys}")
    missing_d = sorted(EXPECTED_TABLES - set(tables))
    check("D10 default-dir DB has all migrated knowledge tables", not missing_d,
          f"tables={len(tables)} missing={missing_d}")

    mtime_before = db.stat().st_mtime
    hash_before = sha256_file(db)

    # ---- restart in same default dir ----
    r2 = normal_launch(exe_copy, install, "normal_run2")
    out["run2"] = r2
    check("E1 restart: window visible with expected title again",
          r2.get("window_found") is True and r2.get("window", {}).get("title") == APP_TITLE,
          f"pid={r2['pid']} t={r2.get('launch_to_window_s')}s")
    check("E2 restart: exit code 0", r2.get("exit_code") == 0, f"rc={r2.get('exit_code')}")
    check("E3 restart: DB file still at same path, same content", db.is_file() and sha256_file(db) == hash_before,
          f"mtime {mtime_before:.3f} -> {db.stat().st_mtime:.3f}, size={db.stat().st_size}")
    check("E4 restart: logs clean", not scan_logs_for_errors(log_dir), str(scan_logs_for_errors(log_dir)[:3]))
    out["db_after"] = {"path": str(db), "sha256": hash_before, "size": db.stat().st_size}

    # default-dir data must NOT have leaked into dist\
    dist_db = list((ROOT / "dist").rglob("*.db")) + list((ROOT / "dist").rglob("storage_state.json")) + list((ROOT / "dist").rglob(".env"))
    check("E5 dist\\ still has no db/.env/storage_state after runs", not dist_db, str([str(p) for p in dist_db]))
    return out


# ---------------------------------------------------------------------------
# F. Source-mode regressions
# ---------------------------------------------------------------------------
def step_source_regression() -> dict:
    out: dict = {}
    # F1: llm._smoke_test
    env = dict(os.environ)
    env.pop("PDDBOT_DATA_DIR", None)
    env["PYTHONIOENCODING"] = "utf-8"
    t0 = time.time()
    p = subprocess.run([str(VENV_PY), "-m", "llm._smoke_test"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    out["smoke_test"] = {
        "rc": p.returncode, "wall_s": round(time.time() - t0, 1),
        "ok_lines": sum(1 for line in p.stdout.splitlines() if line.startswith("[OK]")),
        "tail": "\n".join(p.stdout.splitlines()[-6:]),
        "stderr_tail": "\n".join(p.stderr.splitlines()[-5:]),
    }
    check("F1 source llm._smoke_test passes", p.returncode == 0 and "所有 smoke test 通过" in p.stdout,
          f"rc={p.returncode}, [OK] lines={out['smoke_test']['ok_lines']}, wall={out['smoke_test']['wall_s']}s")
    (EVID / "source_smoke_test.txt").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr, encoding="utf-8")

    # F2: source-mode default config values unchanged (ROOT == RESOURCE_DIR == DATA_DIR == repo root)
    code = (
        "import json,sys; from core import config as c; "
        "print(json.dumps({'ROOT':str(c.ROOT),'RESOURCE_DIR':str(c.RESOURCE_DIR),'DATA_DIR':str(c.DATA_DIR),"
        "'ASSETS_DIR':str(c.ASSETS_DIR),'ASSETS_APP_ICON':str(c.ASSETS_APP_ICON),'DB_PATH':str(c.DB_PATH),"
        "'LOGS_DIR':str(c.LOGS_DIR),'CAPTURES_DIR':str(c.CAPTURES_DIR),'STORAGE_STATE_PATH':str(c.STORAGE_STATE_PATH),"
        "'CARD_CODE_GUIDE_IMAGE':str(c.CARD_CODE_GUIDE_IMAGE),'frozen':bool(getattr(sys,'frozen',False))}))"
    )
    p2 = subprocess.run([str(VENV_PY), "-c", code], cwd=str(ROOT), env=env,
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    cfg = json.loads(p2.stdout.strip().splitlines()[-1]) if p2.returncode == 0 else {}
    out["source_config"] = cfg
    root_s = str(ROOT)
    check("F2 source config: ROOT/RESOURCE_DIR/DATA_DIR all == repo root",
          cfg.get("ROOT") == root_s and cfg.get("RESOURCE_DIR") == root_s and cfg.get("DATA_DIR") == root_s, str(cfg))
    check("F3 source config: DB/logs/assets paths unchanged",
          cfg.get("DB_PATH") == str(ROOT / "db" / "pddbot.db")
          and cfg.get("LOGS_DIR") == str(ROOT / "logs")
          and cfg.get("ASSETS_DIR") == str(ROOT / "assets")
          and cfg.get("ASSETS_APP_ICON") == str(ROOT / "assets" / "@assets" / "icon.png"), str(cfg))

    # F4: source GUI short start via pddbot_entry.py with isolated data dir (probe auto-quit)
    src_data = EVID / "data_source_gui"
    if src_data.exists():
        shutil.rmtree(src_data)
    probe = EVID / "probe_source_gui.json"
    if probe.exists():
        probe.unlink()
    env4 = min_env(
        PDDBOT_DATA_DIR=str(src_data),
        PDDBOT_E2E_PROBE=str(probe),
        PDDBOT_E2E_AUTOQUIT_MS="3500",
        PDDBOT_E2E_SET=f"{MARKER_KEY}=source-marker-ok",
        PDDBOT_E2E_SELFTEST="1",
        DEEPSEEK_API_KEY=FAKE_KEY,
    )
    t0 = time.time()
    p4 = subprocess.run([str(VENV_PY), str(ROOT / "pddbot_entry.py")], cwd=str(ROOT), env=env4,
                        capture_output=True, timeout=180)
    d4 = json.loads(probe.read_text(encoding="utf-8")) if probe.is_file() else {}
    out["source_gui_probe"] = {"rc": p4.returncode, "wall_s": round(time.time() - t0, 1),
                               "probe": {k: d4.get(k) for k in ("title_match", "visible_titles", "fatal", "exit_code")},
                               "config": d4.get("config", {}), "settings_probe": d4.get("settings_probe", {}),
                               "gui_selftest": d4.get("gui_selftest", {})}
    check("F4 source GUI (pddbot_entry.py) starts with isolated data dir, window visible, rc=0",
          p4.returncode == 0 and d4.get("title_match") is True and "fatal" not in d4,
          f"rc={p4.returncode} titles={d4.get('visible_titles')} fatal={str(d4.get('fatal'))[:200]}")
    c4 = d4.get("config", {})
    check("F5 source GUI: DATA_DIR=isolated override, RESOURCE_DIR/ASSETS_DIR=repo root, frozen=False",
          c4.get("frozen") is False and os.path.normcase(c4.get("DATA_DIR", "")) == os.path.normcase(str(src_data))
          and c4.get("RESOURCE_DIR") == root_s and c4.get("ASSETS_DIR") == str(ROOT / "assets"), str(c4))
    check("F6 source GUI: DB in isolated data dir, marker persisted",
          c4.get("DB_exists") is True and d4.get("settings_probe", {}).get("read_after_set") == "source-marker-ok",
          str(d4.get("settings_probe")))
    g4 = d4.get("gui_selftest", {})
    check("F6b source GUI selftest: 10 navs + 知识库 entry opens KnowledgePage tab, no unhandled exceptions",
          g4.get("nav_count") == 10 and g4.get("knowledge_page_class") == "KnowledgePage"
          and g4.get("knowledge_page_visible") is True and "知识库" in (g4.get("qa_current_tab") or "")
          and g4.get("after_knowledge_click_nav_row") == 2 and d4.get("unhandled_exceptions") == [],
          f"navs={g4.get('nav_count')} tab={g4.get('qa_current_tab')!r} exc={d4.get('unhandled_exceptions')}")

    # F7: knowledge backend unit suite (source mode, temp DBs only)
    t0 = time.time()
    pk = subprocess.run(
        [str(VENV_PY), "-m", "unittest", "discover", "-s", "tests/knowledge", "-t", "."],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    tail = "\n".join(pk.stderr.strip().splitlines()[-4:])
    out["knowledge_tests"] = {"rc": pk.returncode, "wall_s": round(time.time() - t0, 1), "tail": tail}
    check("F7 tests/knowledge unit suite passes (source mode)",
          pk.returncode == 0 and "OK" in pk.stderr, f"rc={pk.returncode} wall={out['knowledge_tests']['wall_s']}s tail={tail[-200:]}")
    (EVID / "source_knowledge_tests.txt").write_text(pk.stdout + "\n--- stderr ---\n" + pk.stderr, encoding="utf-8")
    return out


def main() -> int:
    EVID.mkdir(parents=True, exist_ok=True)
    summary: dict = {"started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "root": str(ROOT), "exe": str(EXE)}
    steps = [
        ("artifact", step_artifact),
        ("isolated_probe", step_isolated_probe),
        ("default_dir", step_default_dir),
        ("source_regression", step_source_regression),
    ]
    for name, fn in steps:
        print(f"\n=== {name} ===", flush=True)
        try:
            summary[name] = fn()
        except Exception:
            summary[name] = {"exception": traceback.format_exc()}
            check(f"{name} completed without exception", False, traceback.format_exc()[-500:])
    summary["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    summary["checks"] = RESULTS
    summary["passed"] = sum(1 for r in RESULTS if r["ok"])
    summary["total"] = len(RESULTS)
    (EVID / "e2e_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY: {summary['passed']}/{summary['total']} checks passed -> {EVID / 'e2e_summary.json'}", flush=True)
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
