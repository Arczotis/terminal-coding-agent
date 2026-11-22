import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from compaction import Summary
from context_window import build_window, recall
from main import MODEL_TOOLS
from sessions import Session
from test_context_window import transcript


class CompactionTests(unittest.TestCase):
    def test_auto_preserves_latest_tool_batch_and_original_numbers(self):
        history = transcript()
        summary = Summary()
        with patch("compaction.summarize", return_value="多次测试失败，详见 #4。") as model:
            self.assertFalse(summary.compact(None, history[:2], MODEL_TOOLS, 4500))
            self.assertTrue(summary.compact(None, history, MODEL_TOOLS, 4500))
            self.assertEqual(summary.through, len(history)-2)
            self.assertFalse(summary.compact(None, history, MODEL_TOOLS, 4500))
            self.assertGreater(model.call_count, 0)
        window = build_window(history, MODEL_TOOLS, 4500, True, summary)
        self.assertIn(history[1], window.messages)
        self.assertIn(summary.text, str(window.messages))
        self.assertIn(history[-2], window.messages)
        self.assertEqual(window.messages[-1]["tool_call_id"], history[-1]["tool_call_id"])
        self.assertLessEqual(window.sent, 4500)
        self.assertEqual(recall(history, 4)["output"][:40], json.dumps(history[3], ensure_ascii=False, separators=(",", ":"))[:40])

    def test_failed_increment_keeps_previous_summary(self):
        memo = Summary(2, "旧记录")
        with patch("compaction.summarize", side_effect=["第一块", ValueError("接口失败")]):
            self.assertFalse(memo.compact(None, transcript(), MODEL_TOOLS, 2200, manual=True))
        self.assertEqual(memo, Summary(2, "旧记录"))

    def test_manual_focus_persist_resume_and_read_old_session(self):
        history = transcript()[:4]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Session.open(root, "tests", directory=root) as s:
                with patch("compaction.summarize", return_value="重点是 #4 的失败") as model:
                    self.assertTrue(s.summary.compact(None, history, MODEL_TOOLS, 4500,
                                                      manual=True, focus="保留报错"))
                self.assertEqual(model.call_args.args[-1], "保留报错")
                with patch("compaction.summarize", return_value="重点是 #4 的失败") as again:
                    self.assertTrue(s.summary.compact(None, history, MODEL_TOOLS, 4500,
                                                      manual=True, focus="再检查失败证据"))
                    self.assertIn("#4 ", again.call_args.args[2][-1])
                s.save(history, True)
            with Session.open(root, "tests", s.id, root) as reopened:
                self.assertEqual(reopened.restore()[:2], (history, True))
                self.assertEqual(reopened.summary, Summary(4, "重点是 #4 的失败"))
                data = json.loads(reopened.path.read_text())
                del data["summary"]
                reopened.path.write_text(json.dumps(data))
                self.assertEqual(reopened.restore()[:2], (history, True))
                self.assertEqual(reopened.summary, Summary())
