import io
import json
import unittest
from unittest.mock import Mock

from agent_hooks import Hooks, audit_writer, read_only
from main import Verification, execute_batch


def call(name, number):
    return {"id": str(number), "function": {"name": name, "arguments": "{}"}}


class HookTests(unittest.TestCase):
    def test_denied_and_cancelled_calls_keep_their_results(self):
        stream = io.StringIO()
        hooks = Hooks(before_tool=(read_only,), observers=(audit_writer(stream),))
        batch = [call(name, i) for i, name in enumerate(["Glob", "EditFile", "Bash"])]
        workspace = Mock()
        workspace.dispatch.return_value = {"returncode": 0, "output": "calc.py"}
        messages = []
        state = Verification()
        with hooks.session("demo"):
            self.assertFalse(execute_batch(batch, workspace, messages, state, 1, Mock(), hooks=hooks))
        workspace.dispatch.assert_called_once_with("Glob", "{}")
        self.assertFalse(state.needs_test)
        self.assertEqual([m["tool_call_id"] for m in messages], ["0", "1", "2"])
        records = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual([r["event"] for r in records], [
            "SessionStart", "PreToolUse", "PostToolUse", "PreToolUse", "PostToolUse", "PostToolUse", "SessionEnd"])
        self.assertEqual([r["status"] for r in records if "status" in r], ["ok", "denied", "cancelled"])

    def test_read_only_covers_other_execution_paths(self):
        for name in ["WriteFile", "Bash", "run_tests", "mcp_example_write", "unknown"]:
            self.assertTrue(read_only(call(name, 1)))
        for name in ["ReadFile", "Recall", "SearchMCP"]:
            self.assertIsNone(read_only(call(name, 1)))

    def test_session_end_on_exception(self):
        observe = Mock()
        hooks = Hooks(observers=[observe])
        with self.assertRaises(ValueError), hooks.session("demo"):
            raise ValueError()
        self.assertEqual(observe.call_args.args, ("SessionEnd", {"session": "demo"}))
