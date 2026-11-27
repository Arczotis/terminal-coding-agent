import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from main import Verification, run_turn
from tool_search import MCPView


def schema(name):
    return {"type": "function", "function": {"name": name, "description": "inspect railway timetable",
            "parameters": {"type": "object", "properties": {"station": {"type": "string"}},
                           "required": ["station"]}}}


class ToolSearchTests(unittest.TestCase):
    def test_directory_pages_and_lookup_preserve_full_schema(self):
        catalog = [schema(f"tool_{i:03}") for i in range(100)]
        view = MCPView(catalog)
        self.assertEqual(len(view.schemas()), 1)
        self.assertNotIn("tool_099", str(view.schemas()))
        self.assertIn("tool_099", view.search('{"query":"","page":9}')["output"])
        self.assertEqual(view.selected, [])
        view.search('{"query":"tool_099"}')
        self.assertIs(view.schemas()[1], catalog[-1])
        self.assertEqual(view.search('{"query":"unmatched"}')["returncode"], 1)
        self.assertEqual(view.selected, ["tool_099"])
        view.search('{"query":"railway","page":2}')
        self.assertEqual(view.selected, ["tool_003", "tool_004", "tool_005"])
        self.assertEqual(MCPView(catalog[:1]).schemas(), catalog[:1])
        self.assertEqual(MCPView(catalog, "full").schemas(), catalog)

    def test_only_execute_tools_advertised_on_that_request(self):
        remote = "mcp_train_lookup"
        server = SimpleNamespace(names={remote}, schemas=[schema(remote)],
                                 dispatch=Mock(return_value={"returncode": 0, "output": "train"}))
        def call(name, args, number):
            return {"id": str(number), "type": "function", "function": {
                "name": name, "arguments": json.dumps(args)}}

        turns = [
            {"role": "assistant", "tool_calls": [call("SearchMCP", {"query": remote}, 1),
                                                  call(remote, {"station": "A"}, 2)]},
            {"role": "assistant", "tool_calls": [call(remote, {"station": "A"}, 3)]},
            {"role": "assistant", "content": "done"},
            {"role": "assistant", "content": "next"},
        ]
        history = [{"role": "user", "content": "tickets"}]
        with patch("main.stream_reply", side_effect=turns) as model:
            run_turn(None, history, Verification(), None, mcp=server, mcp_mode="search")
            history.append({"role": "user", "content": "new task"})
            run_turn(None, history, Verification(), None, mcp=server, mcp_mode="search")
        server.dispatch.assert_called_once()
        self.assertEqual(json.loads(history[3]["content"])["returncode"], 1)
        visibility = [server.schemas[0] in args.args[2] for args in model.call_args_list]
        self.assertEqual(visibility, [False, True, True, False])
