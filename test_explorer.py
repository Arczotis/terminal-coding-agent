import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_hooks import Hooks, read_only
from agent_tools import Workspace
from explorer import explore
from main import Verification, run_turn


def call(name, **args):
    return {"role": "assistant", "tool_calls": [{"id": name, "type": "function", "function": {
        "name": name, "arguments": json.dumps(args)}}]}


class ExploreTests(unittest.TestCase):
    def test_private_reads_and_model_routing(self):
        history = [{"role": "user", "content": "主会话独有的背景"}]
        turns = [call("Explore", task="查入口"), call("ReadFile", path="entry.py"),
                 {"role": "assistant", "content": "入口是 entry.py 的 start"},
                 {"role": "assistant", "content": "找到入口了"}]
        with tempfile.TemporaryDirectory() as tmp, patch("main.stream_reply", side_effect=turns) as send:
            Path(tmp, "entry.py").write_text("def start(): return '只在子会话出现的文件原文'")
            run_turn(None, history, Verification(), Workspace(tmp), hooks=Hooks(before_tool=[read_only]),
                     model="planner", sub_model="reader")
        self.assertEqual([req.kwargs["model"] for req in send.call_args_list],
                         ["planner", "reader", "reader", "planner"])
        child_request = send.call_args_list[2].args
        self.assertNotIn("主会话独有的背景", str(child_request[1]))
        self.assertNotIn("Explore", [t["function"]["name"] for t in child_request[2]])
        self.assertIn("只在子会话出现的文件原文", str(child_request[1]))
        self.assertNotIn("只在子会话出现的文件原文", str(history))
        self.assertIn("入口是 entry.py 的 start", history[-2]["content"])

    def test_cannot_write_recurse_or_bypass_parent_hook(self):
        for fn in ("WriteFile", "Explore", "ReadFile"):
            with self.subTest(fn=fn):
                workspace = Mock()
                result = explore('{"task":"查入口"}', workspace=workspace, budget=4000,
                                 respond=Mock(return_value=call(fn)),
                                 hooks=Hooks(before_tool=[lambda c: "私有目录禁读"]) if fn == "ReadFile" else None)
                self.assertTrue(result.get("denied"))
                workspace.dispatch.assert_not_called()

    def test_bounds_unfinished_investigation(self):
        workspace = Mock()
        workspace.dispatch.return_value = {"returncode": 0, "output": "a.py"}
        respond = Mock(return_value=call("Glob", pattern="*.py"))
        result = explore('{"task":"查入口"}', workspace=workspace, budget=4000, respond=respond, hooks=None)
        self.assertEqual(respond.call_count, 5)
        self.assertEqual(respond.call_args.args[1], [])
        self.assertEqual(result["returncode"], 1)
        self.assertIn("上限", result["output"])
