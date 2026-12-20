"""Run the source-mode regression suites for the final (post-fix) source tree.

    .venv\\Scripts\\python.exe tests\\packaging\\run_source_suites.py

Captures, for each suite, exit code, wall time, summary lines and tail; writes
tests\\packaging\\evidence\\source_suites.json + source_suites.txt and prints a compact summary.
Uses temporary DBs only (tests/knowledge + tests/workflow helpers); never touches real db/.env/raw_chats.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVID = ROOT / "tests" / "packaging" / "evidence"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

SUITES = [
    ("smoke", "llm._smoke_test", [str(PY), "-m", "llm._smoke_test"]),
    ("knowledge", "tests/knowledge", [str(PY), "-m", "unittest", "discover", "-s", "tests/knowledge", "-t", "."]),
    ("workflow", "tests/workflow", [str(PY), "-m", "unittest", "discover", "-s", "tests/workflow", "-t", "."]),
]


def main() -> int:
    EVID.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.pop("PDDBOT_DATA_DIR", None)
    env.pop("KNOWLEDGE_RAW_DIR", None)
    env["PYTHONIOENCODING"] = "utf-8"
    results = {}
    text_parts = []
    all_ok = True
    for key, label, argv in SUITES:
        t0 = time.time()
        p = subprocess.run(argv, cwd=str(ROOT), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900)
        wall = round(time.time() - t0, 1)
        combined = (p.stdout or "") + "\n" + (p.stderr or "")
        ran = re.findall(r"Ran (\d+) tests? in ([\d.]+)s", combined)
        ok_unittest = bool(re.search(r"^OK\s*$", combined, re.M))
        smoke_ok = "所有 smoke test 通过" in combined
        ok_lines = sum(1 for ln in combined.splitlines() if ln.startswith("[OK]"))
        passed = p.returncode == 0 and (smoke_ok if key == "smoke" else ok_unittest)
        all_ok = all_ok and passed
        tail = [ln for ln in combined.strip().splitlines() if ln.strip()][-6:]
        results[key] = {
            "label": label, "argv": argv, "rc": p.returncode, "wall_s": wall,
            "passed": passed, "ran": ran, "ok_marker": ok_unittest or smoke_ok,
            "ok_lines": ok_lines, "tail": tail,
        }
        text_parts.append(f"===== {label} (rc={p.returncode}, wall={wall}s, passed={passed}) =====\n")
        text_parts.append(combined)
        print(f"{key}: rc={p.returncode} wall={wall}s passed={passed} ran={ran} ok_lines={ok_lines} tail={tail[-2:]}", flush=True)
    summary = {"finished_at": time.strftime("%Y-%m-%d %H:%M:%S"), "all_passed": all_ok, "suites": results}
    (EVID / "source_suites.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (EVID / "source_suites.txt").write_text("".join(text_parts), encoding="utf-8")
    print("ALL_PASSED" if all_ok else "FAILED", flush=True)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
