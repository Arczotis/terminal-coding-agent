import json
import tempfile
import unittest
from pathlib import Path

from agent_tools import Workspace
from context_window import recall
from log_view import fold_test_logs
from main import Verification


class EfficiencyTests(unittest.TestCase):
    def test_read_lines_and_scoped_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "prod").mkdir()
            raw = b"first\r\nsecond\r\nthird"
            (root / "prod/a.txt").write_bytes(raw)
            (root / "example.txt").write_text("second")
            ws = Workspace(root)
            self.assertEqual(ws.read_file("prod/a.txt"), raw.decode())
            self.assertEqual(ws.read_file("prod/a.txt", 2, 2), "second\r\n")
            self.assertEqual(ws.grep("second", "prod/*.txt"), "prod/a.txt:2: second")
            for extra in ({"start_line": True}, {"start_line": 4}, {"end_line": 0},
                          {"start_line": 3, "end_line": 2}):
                result = ws.dispatch("ReadFile", json.dumps({"path": "prod/a.txt", **extra}))
                self.assertNotEqual(result["returncode"], 0)

    def test_log_view_preserves_failure_skip_and_recall(self):
        log = ("test_a (example.Tests.test_a) ... ok\n" * 30 +
               "test_b (example.Tests.test_b) ... skipped 'requires DB'\nAssertionError: 3 != 4")
        record = json.dumps({"returncode": 1, "output": log})
        history = [{"role": "assistant", "tool_calls": [{"id": "r", "function": {"name": "run_tests"}}]},
                   {"role": "tool", "tool_call_id": "r", "content": record}]
        view = fold_test_logs(history)
        projected = json.loads(view[1]["content"])
        self.assertEqual(projected["returncode"], 1)
        self.assertIn("requires DB", projected["output"])
        self.assertIn("AssertionError: 3 != 4", projected["output"])
        self.assertIn("Recall #2", projected["output"])
        self.assertNotIn("test_a", projected["output"])
        self.assertEqual(json.loads(recall(history, 2)["output"])["content"], record)

    def test_failure_only_blocks_completion_after_an_edit(self):
        state = Verification()
        state.record("run_tests", {"returncode": 1})
        self.assertFalse(state.needs_test)
        state.record("EditFile", {"returncode": 0})
        state.record("run_tests", {"returncode": 1})
        self.assertTrue(state.needs_test)
        state.record("run_tests", {"returncode": 0, "denied": True})
        self.assertTrue(state.needs_test)
        state.record("run_tests", {"returncode": 0})
        self.assertFalse(state.needs_test)
