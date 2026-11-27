"""Keep complete tool records on disk and fold verbose unittest successes in requests."""
import json
import re

from context_window import encode


PASS_LINE = re.compile(r"^test\S* \([^\n]+\) \.\.\. ok$", re.MULTILINE)


def fold_test_logs(messages):
    tests = set()
    result = list(messages)
    for number, message in enumerate(messages, 1):
        for call in message.get("tool_calls", []):
            if call["function"]["name"] == "run_tests":
                tests.add(call["id"])
        if message["role"] != "tool" or message.get("tool_call_id") not in tests:
            continue
        record = json.loads(message["content"])
        log = record.get("output", "")
        if len(log) < 800:
            continue
        passed = len(PASS_LINE.findall(log))
        if passed < 8:
            continue
        # Preserve failures, warnings and the runner's original totals.
        kept = [line for line in log.splitlines() if not PASS_LINE.fullmatch(line)]
        note = (f"[省略 {passed} 条 ... ok 明细。以下保留其余日志、跳过原因和测试总数。"
                f"仅需逐个通过项的名称时用 Recall #{number}。]")
        result[number - 1] = {**message, "content": encode({**record, "output": "\n".join([note, *kept])})}
    return result
