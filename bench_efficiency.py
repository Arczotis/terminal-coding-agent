"""Real SenseNova calls against reproducible, temporary coding tasks."""
import argparse
import json
import tempfile
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from openai import OpenAI

import main
from agent_tools import OPTIONAL, SPECS, Workspace
from context_window import estimate
from model_config import sensenova_api_key


CASES = {
    "read": ("请用 ReadFile 检查 defaults.py 第 201 行，只回复该行的配置值。", "48719", "ReadFile"),
    "grep": ("用 Grep 搜索 prod/*.cfg 中的 release_code，只回复生产发布代号。", "ORCHID-418", "Grep"),
    "logs": ("用 run_tests 验证当前项目，报告总用例数、跳过数和跳过的原因。请勿修改。", "BACKEND-512", "run_tests"),
    "tests": ("用 run_tests 验证当前项目，告诉我用例总数、失败用例名和观察到的两个数值。请勿修改。", "test_total_price", "run_tests"),
}


def prepare(root, case):
    lines = [f"config_{n:03} = {n * 17}" for n in range(400)]
    lines[200] = "retry_interval = 48719"
    (root / "defaults.py").write_text("\n".join(lines))
    for folder in ("examples", "prod"):
        (root / folder).mkdir()
    for n in range(80):
        (root / f"examples/sample_{n:03}.cfg").write_text(f"release_code=DEMO-{n:04}")
    (root / "prod/shipping.cfg").write_text("release_code=ORCHID-418")
    methods = [f"    def test_case_{n:03}(self): self.assertEqual({n}, {n})" for n in range(4 if case == "tests" else 100)]
    if case == "logs":
        methods.extend(["    @unittest.skip('BACKEND-512')", "    def test_backend(self): pass"])
    else:
        methods.append("    def test_total_price(self): self.assertEqual(317, 451)")
    (root / "test_cart.py").write_text("import unittest\nclass Cart(unittest.TestCase):\n" + "\n".join(methods))


def measure(case, baseline, client, root):
    task, expected, tool = CASES[case]
    schemas = deepcopy(main.LOCAL_TOOLS)
    if baseline:
        for item in schemas:
            fn = item["function"]
            for key in OPTIONAL.get(fn["name"], {}):
                del fn["parameters"]["properties"][key]
    calls = []
    actions = []

    api = client.chat.completions.create

    def metered(**kwargs):
        response = api(**kwargs)
        usage = response.usage
        calls.append({"input": usage.prompt_tokens, "output": usage.completion_tokens,
                      "schema_est": estimate(kwargs.get("tools", [])), "tool_result_est": sum(
                          estimate(m) for m in kwargs["messages"] if m["role"] == "tool")})
        return response

    def respond(client, messages):
        response = client.chat.completions.create(
            model=main.SUB_MODEL, messages=messages, tools=schemas, temperature=0, stream=False)
        return response.choices[0].message.model_dump(include={"role", "content", "tool_calls"}, exclude_none=True)

    history = [{"role": "system", "content": main.SYSTEM}, {"role": "user", "content": task}]
    ws = Workspace(root)
    dispatch = ws.dispatch

    def dispatch_logged(name, arguments):
        actions.append([name, arguments])
        if baseline and name in SPECS:
            args = json.loads(arguments)
            keys = SPECS[name][1]
            if not isinstance(args, dict) or set(args) != set(keys) or not all(isinstance(v, str) for v in args.values()):
                return {"returncode": 1, "output": f"{name} 需要字符串参数 {keys}"}
        return dispatch(name, arguments)

    ws.dispatch = dispatch_logged

    # Only the known unittest command in this generated fixture is approved.
    def confirm(command, cwd):
        return command == ws.test_command and cwd == ws.root

    log_view = (lambda messages: messages) if baseline else main.fold_test_logs

    class PreviousVerification(main.Verification):
        def record(self, name, result):
            super().record(name, result)
            if name == "run_tests" and not result.get("denied"):
                self.needs_test = result["returncode"] != 0

    verification = PreviousVerification() if baseline else main.Verification()
    with ExitStack() as stack:
        stack.enter_context(patch("main.MODEL_TOOLS", schemas))
        stack.enter_context(patch("main.fold_test_logs", log_view))
        stack.enter_context(patch("agent_tools.confirm", confirm))
        stack.enter_context(patch.object(client.chat.completions, "create", metered))
        main.run_turn(client, history, verification, ws, responder=respond)
    answer = history[-1].get("content") or ""
    names = [c["function"]["name"] for m in history for c in m.get("tool_calls", [])]
    required = [expected] if case != "tests" else [expected, "5", "317", "451"]
    if case == "logs":
        required.extend(["101"])
    valid = (history[-1]["role"] == "assistant" and tool in names and all(x in answer for x in required)
             and not {"EditFile", "WriteFile", "Bash"}.intersection(names))
    print(json.dumps(dict(case=case, baseline=baseline, valid=valid, answer=answer, calls=calls, actions=actions,
                          input=sum(c["input"] for c in calls), output=sum(c["output"] for c in calls)),
                     ensure_ascii=False), flush=True)
    if not valid:
        raise SystemExit("任务结果未通过核对")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=CASES)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    client = OpenAI(api_key=sensenova_api_key(), base_url="https://token.sensenova.cn/v1", timeout=90)
    with tempfile.TemporaryDirectory() as tmp:
        prepare(Path(tmp), args.case)
        measure(args.case, args.baseline, client, Path(tmp))
