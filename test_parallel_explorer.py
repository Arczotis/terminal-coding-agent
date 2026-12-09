import asyncio
import json
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from agent_tools import Workspace
from explorer import explore, parallel_explore


class ParallelExploreTests(unittest.TestCase):
    def run_batch(self, reply, workspace):
        client = SimpleNamespace(api_key="local-test", base_url="https://example.invalid",
                                 timeout=60, max_retries=0)
        with patch("explorer.AsyncOpenAI", return_value=AsyncMock()), patch("explorer.request_reply", reply):
            return explore('{"tasks":["a","b"]}', parallel=partial(parallel_explore, client=client, model="reader"),
                           workspace=workspace, budget=4000, hooks=None, respond=None)

    def test_overlapping_requests_keep_histories_private_and_results_ordered(self):
        started = set()
        both_started = asyncio.Event()
        b_finished = asyncio.Event()

        async def reply(client, model, messages, schemas):
            self.assertEqual(model, "reader")
            name = messages[1]["content"]
            if len(messages) == 2:
                started.add(name)
                if started == {"a", "b"}:
                    both_started.set()
                await asyncio.wait_for(both_started.wait(), 2)
                return {"role": "assistant", "tool_calls": [{"id": name, "function": {
                    "name": "ReadFile", "arguments": json.dumps({"path": name})}}]}
            self.assertEqual(json.loads(messages[-1]["content"])["output"], name + "-private")
            if name == "a":
                await asyncio.wait_for(b_finished.wait(), 2)
            else:
                b_finished.set()
            return {"role": "assistant", "content": name + "-report"}

        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a", "b"):
                Path(tmp, name).write_text(name + "-private")
            result = self.run_batch(reply, Workspace(tmp))
        self.assertEqual(result["returncode"], 0)
        text = result["output"]
        self.assertLess(text.index("a-report"), text.index("b-report"))
        self.assertNotIn("-private", text)

    def test_timeout_preserves_other_report(self):
        async def reply(client, model, messages, schemas):
            if messages[1]["content"] == "a":
                raise TimeoutError()
            if len(messages) == 2:
                return {"role": "assistant", "tool_calls": [{"id": "g", "function": {
                    "name": "Glob", "arguments": '{"pattern":"*.py"}'}}]}
            return {"role": "assistant", "content": "已找到 calc.py"}
        ws = Mock()
        ws.dispatch.return_value = {"returncode": 0, "output": "calc.py"}
        result = self.run_batch(reply, ws)
        self.assertEqual(result["returncode"], 1)
        self.assertIn("TimeoutError", result["output"])
        self.assertIn("已找到 calc.py", result["output"])
        self.assertNotIn("denied", result)

    def test_invalid_batch_never_starts_workers(self):
        parallel = Mock()
        for args in ({"tasks": []}, {"tasks": ["a"]}, {"tasks": ["a"] * 4},
                     {"tasks": ["a", " "]}, {"task": "a", "tasks": ["b", "c"]}):
            result = explore(json.dumps(args), workspace=None, budget=4000, hooks=None, respond=None, parallel=parallel)
            self.assertEqual(result["returncode"], 1)
        parallel.assert_not_called()
