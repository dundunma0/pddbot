"""合成演示脚本端到端回归：不触真实 DB/raw/logs，stdout 为 JSON。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class WorkflowDemoTest(unittest.TestCase):
    def test_demo_runs_offline_and_all_scenarios_ok(self):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "workflow_demo.py")],
            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["counts"]["scenarios"], 7)
        for k in (
            "fastlane_hit", "llm_allow", "llm_review_handoff", "guard_blocked_bad",
            "test_mode_dropped", "test_mode_allowed", "no_network", "temp_db_only",
        ):
            self.assertTrue(data["counts"][k], k)
        names = [s["name"] for s in data["scenarios"]]
        self.assertEqual(names, [
            "fastlane_faq_hit", "rag_llm_allow_reply", "llm_review_handoff",
            "guard_blocks_price_hallucination", "controlled_tool_authorization",
            "test_mode_gate", "off_hours_reply",
        ])
        guard = data["scenarios"][3]
        self.assertFalse(guard["bad_text_sent"])
        self.assertTrue(any("9.9" not in s for s in guard["sent"]))
        tm = data["scenarios"][5]
        self.assertEqual(tm["non_test_uid"]["status"], "skipped_test_mode")
        self.assertEqual(tm["allowed_uid"]["status"], "fastlane_reply")
        self.assertEqual(tm["gen_calls"], 0)


if __name__ == "__main__":
    unittest.main()
