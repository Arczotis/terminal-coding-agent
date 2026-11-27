import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from main import Verification, run_turn
from mcp_tools import EXAMPLE_CONFIG, MCPTools, load_servers


class TimeMCPTests(unittest.TestCase):
    def test_live_server_discovery_and_round_trip(self):
        """起真服务，验证发现、参数透传、跨日换算和缺参数回传。"""
        name = "mcp_time_convert_time"
        args = {"source_timezone": "Asia/Shanghai", "time": "23:30", "target_timezone": "Asia/Tokyo"}
        call = {"id": "meeting", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        history = [{"role": "user", "content": "换算会议时间"}]
        with MCPTools.connect(load_servers(EXAMPLE_CONFIG, only="time")) as server:
            with patch("main.stream_reply", side_effect=[
                {"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "assistant", "content": "次日 00:30"},
            ]) as model:
                run_turn(None, history, Verification(), None, mcp=server)
            advertised = {s["function"]["name"]: s["function"] for s in model.call_args.args[2]}
            # 模型看到的 schema 必须带真实必填项，否则它会像漏 path 那样漏参数。
            self.assertEqual(set(advertised[name]["parameters"]["required"]), set(args))
            self.assertIn("mcp_time_get_current_time", advertised)
            self.assertIn("ReadFile", advertised)
            self.assertEqual(history[2]["tool_call_id"], "meeting")
            result = json.loads(history[2]["content"])
            self.assertEqual(result["returncode"], 0)
            times = json.loads(result["output"])
            source = datetime.fromisoformat(times["source"]["datetime"])
            target = datetime.fromisoformat(times["target"]["datetime"])
            self.assertEqual(target.strftime("%H:%M"), "00:30")
            self.assertEqual(target.date(), source.date() + timedelta(days=1))
            # 缺参数由服务端判 isError，必须落到非零返回码上，模型才知道要补参数。
            self.assertEqual(server.dispatch(name, "{}")["returncode"], 1)

    def test_two_configured_servers_with_identical_tool_names(self):
        """两个服务都暴露 identify，靠别名区分；坏命令在启动期就报错。"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "server.py").write_text(
                "import os\nfrom mcp.server.fastmcp import FastMCP\n"
                "mcp = FastMCP('test')\n@mcp.tool()\ndef identify() -> str:\n"
                "    return os.environ['LABEL']\nmcp.run()\n"
            )
            servers = {name: {"command": "${PYTHON}", "args": ["server.py"], "env": {"LABEL": name}}
                       for name in ("one", "two")}
            config = root / "mcp.json"
            config.write_text(json.dumps({"mcpServers": servers}))
            with MCPTools.connect(load_servers(config)) as registry:
                for name in servers:
                    reply = registry.dispatch(f"mcp_{name}_identify", "{}")
                    self.assertEqual(reply, {"returncode": 0, "output": name})

            servers["two"]["command"] = str(root / "nonexistent")
            config.write_text(json.dumps({"mcpServers": servers}))
            with self.assertRaisesRegex(ValueError, "MCP 服务 two"):
                with MCPTools.connect(load_servers(config)):
                    self.fail("missing command must fail during startup")
