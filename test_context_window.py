import json
import unittest
from unittest.mock import patch

from context_window import TEST_REMINDER, build_window, recall
from main import MODEL_TOOLS, Verification, run_turn


def transcript():
    messages = [{"role": "system", "content": "助手"}, {"role": "user", "content": "修复周长，保留现有接口。"}]
    for i in range(10):
        messages.extend([
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": str(i), "type": "function", "function": {"name": "run_tests", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": str(i), "content": json.dumps({
                "returncode": 1, "output": "test info\n" * 1500 + "AssertionError: 8 != 16"
            })},
        ])
    return messages


class ContextTests(unittest.TestCase):
    def test_budget_protocol_task_and_evidence(self):
        messages = transcript()
        messages.append({"role": "user", "content": TEST_REMINDER})
        before = json.dumps(messages)
        window = build_window(messages, MODEL_TOOLS, 2400, True)
        self.assertLessEqual(window.sent, 2400)
        self.assertTrue(window.compacted)
        self.assertIn(messages[1], window.messages)
        self.assertIn("8 != 16", str(window.messages))
        expected = []
        for msg in window.messages:
            if msg["role"] == "tool":
                self.assertEqual(expected.pop(0), msg["tool_call_id"])
            else:
                self.assertFalse(expected)
                expected.extend(c["id"] for c in msg.get("tool_calls", []))
        self.assertFalse(expected)
        self.assertEqual(json.dumps(messages), before)
        raw, offset = "", 0
        while offset is not None:
            page = recall(messages, 4, offset)
            raw += page["output"]
            offset = page["next_offset"]
        self.assertEqual(json.loads(raw), messages[3])

    def test_request_is_small_but_checkpoint_keeps_log(self):
        history = transcript()
        with patch("main.stream_reply", return_value={"role": "assistant", "content": "结果"}) as model:
            snapshots = []
            run_turn(None, history, Verification(), None,
                     lambda msgs, state: snapshots.append(list(msgs)), budget=2400)
        self.assertLess(len(str(model.call_args.args[1])), len(str(snapshots[-1])))
        self.assertEqual(snapshots[-1][3], transcript()[3])

    def test_small_conversation_and_oversized_current_task(self):
        short = transcript()[:2]
        self.assertEqual(build_window(short, MODEL_TOOLS, 2400, False).messages, short)
        short[-1]["content"] *= 1000
        with self.assertRaisesRegex(ValueError, "当前任务"):
            build_window(short, MODEL_TOOLS, 2400, False)
