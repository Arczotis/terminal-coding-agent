import io
import json
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from rich.console import Console

from slash_commands import Builtin
import terminal_ui as ui


class TerminalUITests(unittest.TestCase):
    def test_redirect_keeps_markdown_and_partial_answer_on_disconnect(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(ui, "console", Console(file=output)):
            with self.assertRaises(TimeoutError):
                with ui.response_view() as (write, _):
                    write("**审查**\n")
                    write("尚在读取")
                    raise TimeoutError()
        self.assertIn("**审查**\n尚在读取\n", output.getvalue())
        self.assertNotIn("\x1b", output.getvalue())

    def test_compact_edit_and_full_approval_are_distinct(self):
        output = io.StringIO()
        with patch.object(ui, "console", Console(file=output, width=48)):
            ui.tool_start(2, "EditFile", '{"path":"a.py","old":"aaa","new":"bbb"}')
            self.assertIn("a.py", output.getvalue())
            self.assertNotIn("aaa", output.getvalue())
            ui.approval("EditFile old=aaa new=bbb", "/tmp/project")
            ui.tool_result("EditFile", {"returncode": 1, "output": "旧文本不唯一"})
        self.assertIn("old=aaa new=bbb", output.getvalue())
        self.assertIn("返回码 1", output.getvalue())
        self.assertIn("旧文本不唯一", output.getvalue())

    def test_welcome_renders_minimal_and_extended_metadata(self):
        output = io.StringIO()
        with patch.object(ui, "console", Console(file=output, width=88)):
            ui.welcome("/tmp/repo", "sess1234", "demo-model")
            ui.welcome(
                "/tmp/repo",
                "sess1234",
                "demo-model",
                budget=16000,
                resumed=True,
                message_count=9,
                interrupted=True,
                read_only=True,
                write_rules="rules.json",
                mcp_names=["mcp_time_now"],
                mcp_mode="auto",
                skills_count=2,
                commands_count=1,
                trace=True,
            )
        rendered = output.getvalue()
        self.assertIn("Coding Agent", rendered)
        self.assertIn("新会话", rendered)
        self.assertIn("已恢复 · 9 条", rendered)
        self.assertIn("只读模式", rendered)
        self.assertIn("检测到上次中断的工具调用", rendered)
        self.assertIn("MCP 1 个工具 (auto)", rendered)
        self.assertIn("写入策略 rules.json", rendered)

    def test_approval_formats_json_edit_and_write_previews(self):
        output = io.StringIO()
        with patch.object(ui, "console", Console(file=output, width=80)):
            ui.approval(
                "EditFile " + json.dumps({"path": "app.py", "old": "a = 1", "new": "a = 2"}),
                "/tmp/repo",
            )
            ui.approval(
                "WriteFile " + json.dumps({"path": "mod.py", "content": "def f():\n    return 1\n"}),
                "/tmp/repo",
            )
        rendered = output.getvalue()
        self.assertIn("app.py", rendered)
        self.assertIn("- a = 1", rendered)
        self.assertIn("+ a = 2", rendered)
        self.assertIn("mod.py", rendered)
        self.assertIn("return 1", rendered)

    def test_tool_formatting_and_secondary_views(self):
        output = io.StringIO()
        with patch.object(ui, "console", Console(file=output, width=84)):
            ui.tool_start(1, "ReadFile", json.dumps({"path": "main.py", "start_line": 10, "end_line": 25}))
            ui.tool_result("ReadFile", {"returncode": 0, "output": "x\n" * 16})
            ui.tool_start(2, "Recall", json.dumps({"number": 4, "offset": 3000}))
            ui.tool_result("Recall", {"returncode": 0, "output": "abc", "next_offset": 6000})
            ui.tool_start(3, "run_tests", "{}")
            ui.tool_result("run_tests", {"returncode": 0, "output": "Ran 12 tests in 0.42s\n\nOK"})
            ui.skills_list("skills/rail/SKILL.md — 查票助手")
            ui.memory_view({"user": {"lang": "zh"}, "project": {}})
            win = SimpleNamespace(
                original=10000,
                sent=4000,
                compacted=True,
                decisions=("固定原文", "原文", "模型摘要"),
            )
            ui.context_usage(5, win, 16000)
            ui.trace_context_window(
                win,
                [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}],
                16000,
                1,
            )
            ui.help_menu({"help": Builtin("/help 查看可用命令", lambda _: None)}, {"review": "commands/review.md"})
        rendered = output.getvalue()
        self.assertIn(":10–25", rendered)
        self.assertIn("已读取 16 行", rendered)
        self.assertIn("#4 @3000", rendered)
        self.assertIn("还有后续", rendered)
        self.assertIn("Ran 12 tests in 0.42s", rendered)
        self.assertIn("查票助手", rendered)
        self.assertIn("lang", rendered)
        self.assertIn("已节省 60%", rendered)
        self.assertIn("/review", rendered)

    def test_interactive_response_view_renders_markdown(self):
        output = io.StringIO()
        console = Console(
            file=output,
            force_terminal=True,
            force_interactive=True,
            color_system="truecolor",
            width=84,
            height=24,
            highlight=False,
            markup=False,
            theme=ui.UI_THEME,
        )
        with patch.object(ui, "console", console), patch.object(ui, "_interactive", return_value=True):
            with ui.response_view() as (write, show_wait):
                show_wait("正在思考")
                write("结论：**完成**\n")
        rendered = output.getvalue()
        self.assertIn("✦ Agent", rendered)
        self.assertIn("完成", rendered)
        self.assertIn("\x1b[", rendered)

    def test_prompt_renders_status_badges(self):
        output = io.StringIO()
        with patch.object(ui, "console", Console(file=output, width=84)), \
             patch("builtins.input", return_value="继续"):
            result = ui.prompt({"context_pct": 0.42, "needs_test": True, "read_only": True}, commands=["/help"])
        self.assertEqual(result, "继续")
        rendered = output.getvalue()
        self.assertIn("上下文 42%", rendered)
        self.assertIn("待验收测试", rendered)
        self.assertIn("只读", rendered)
