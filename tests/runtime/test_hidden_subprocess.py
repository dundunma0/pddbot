"""GUI 只读 tasklist 探测不得弹出控制台窗口。"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from core import subproc


class HiddenSubprocessTests(unittest.TestCase):
    def test_hidden_creationflags_on_windows(self):
        if os.name != "nt":
            self.skipTest("Windows only")
        flags = subproc.hidden_creationflags()
        self.assertTrue(flags & int(getattr(subproc.subprocess, "CREATE_NO_WINDOW", 0x08000000)))

    def test_run_hidden_passes_no_window_and_capture(self):
        fake = mock.Mock(return_value=mock.Mock(stdout=b"ok"))
        with mock.patch.object(subproc.subprocess, "run", fake):
            out = subproc.run_hidden(["tasklist", "/?"], timeout=3)
        self.assertIs(out, fake.return_value)
        args, kwargs = fake.call_args
        self.assertEqual(args[0], ["tasklist", "/?"])
        self.assertTrue(kwargs.get("capture_output"))
        self.assertEqual(kwargs.get("timeout"), 3)
        if os.name == "nt":
            self.assertEqual(
                kwargs.get("creationflags"),
                int(getattr(subproc.subprocess, "CREATE_NO_WINDOW", 0x08000000)),
            )

    def test_runtime_bridge_uses_hidden_tasklist(self):
        from runtime import workbench_bridge as wb

        fake = mock.Mock()
        fake.return_value.stdout = b'"PddWorkbench.exe","123","Console","1","100 K"\r\n'
        with mock.patch.object(wb.subproc_mod, "run_hidden", fake):
            self.assertTrue(wb._detect_running(process_check=True))
        fake.assert_called_once()
        args, kwargs = fake.call_args
        self.assertIn("tasklist", args[0])
        self.assertIn("timeout", kwargs)

    def test_knowledge_workbench_uses_hidden_tasklist(self):
        from knowledge import workbench as kw

        fake = mock.Mock()
        fake.return_value.stdout = b'"PddWorkbench.exe","123","Console","1","100 K"\r\n'
        with mock.patch.object(kw.subproc_mod, "run_hidden", fake):
            self.assertTrue(kw._detect_running())
        fake.assert_called_once()
        args, kwargs = fake.call_args
        self.assertIn("tasklist", args[0])
        self.assertIn("timeout", kwargs)


if __name__ == "__main__":
    unittest.main()
