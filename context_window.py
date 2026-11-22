"""Build a bounded request from an intact session transcript."""
import json
from collections import Counter
from dataclasses import dataclass

DEFAULT_BUDGET = 16000
TEST_REMINDER = "请运行测试，失败则继续修复。"
RECALL = {"type": "function", "function": {
    "name": "Recall", "description": "按上下文摘要的消息编号读取会话原文。offset 是从 0 开始的字符位置。",
    "parameters": {"type": "object", "properties": {
        "number": {"type": "integer"}, "offset": {"type": "integer"}},
        "required": ["number"], "additionalProperties": False},
}}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def estimate(value):
    # Local heuristic for request shaping, not a provider tokenizer.
    return (len(encode(value).encode("utf-8")) + 2) // 3


def recall(messages, number, offset=0):
    if type(number) is not int or not 1 <= number <= len(messages):
        raise ValueError("消息编号超出当前会话范围")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 必须是非负整数")
    raw = encode(messages[number - 1])
    return {"returncode": 0, "output": raw[offset:offset + 3000],
            "next_offset": offset + 3000 if offset + 3000 < len(raw) else None}


def excerpt(text, limit):
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + " … " + text[-half:]


def describe(number, msg):
    if msg.get("tool_calls"):
        calls = []
        for call in msg["tool_calls"]:
            fn = call["function"]
            calls.append(fn["name"] + " " + excerpt(fn["arguments"], 100))
        content = "；".join(calls)
    else:
        content = msg.get("content") or ""
    return f"#{number} {msg['role']} {excerpt(content, 180)}"


@dataclass
class Window:
    messages: list
    original: int
    sent: int
    compacted: bool
    decisions: tuple[str, ...]


def build_window(messages, schemas, budget, needs_test, summary=None):
    overhead = estimate(schemas) + 32
    original = overhead + estimate(messages)
    through = summary.through if summary else 0
    if original <= budget and not through:
        return Window(messages, original, original, False, ("原文",) * len(messages))

    # Pin the real current request even when the loop appends a test reminder.
    user = next((i for i in range(len(messages)-1, -1, -1)
                 if messages[i]["role"] == "user" and messages[i]["content"] != TEST_REMINDER), None)
    pinned = {i for i, m in enumerate(messages) if m["role"] == "system"}
    if user is not None:
        pinned.add(user)

    # The assistant call and every following tool result form one indivisible group.
    groups = []
    for i, msg in enumerate(messages):
        if i in pinned or i < through:
            continue
        if msg["role"] == "tool" and groups:
            groups[-1].append(i)
        else:
            groups.append([i])

    note = ("历史节选（序号可用 Recall 查询原文）。当前修改需重测。" if needs_test else
            "历史节选（序号可用 Recall 查询原文）。")
    if through:
        note += f"\n模型交接摘要（截至 #{through}）：\n" + summary.text
    header = {"role": "assistant", "content": note}
    system = [m for m in messages if m["role"] == "system"]
    task_indices = set() if user is None else {user}

    shortened = {}

    def assemble(selected):
        body = [shortened.get(i, messages[i]) for i in sorted(selected | task_indices)]
        return [*system, header, *body]

    all_recent = {i for group in groups for i in group}
    full_view = assemble(all_recent)
    full_cost = overhead + estimate(full_view)
    if through and full_cost <= budget:
        labels = tuple("固定原文" if i in pinned else "模型摘要" if i < through else "原文" for i in range(len(messages)))
        return Window(full_view, original, full_cost, True, labels)

    selected = set()
    available = budget - overhead - estimate(assemble(selected))
    if available < 0 and through:
        # Make room for the verbatim user task if it alone nearly fills the window.
        header["content"] = note = f"旧记录 #1–#{through} 可通过 Recall 回查。"
        available = budget - overhead - estimate(assemble(selected))
    if available < 0:
        raise ValueError("工具说明和当前任务已超过预算。请缩短任务或调大 --context-budget。")
    # Keep recent groups verbatim, reserving space for older evidence.
    left = available * 3 // 4
    for group in reversed(groups):
        cost = estimate([messages[i] for i in group]) + 1
        if cost > left:
            replacements = {}
            for i in group:
                msg = messages[i]
                if msg["role"] == "tool" and len(msg["content"]) > 900:
                    raw = json.loads(msg["content"])
                    replacements[i] = {**msg, "content": encode({
                        "returncode": raw.get("returncode"),
                        "excerpt": excerpt(raw.get("output", ""), 700),
                        "recall_message": i + 1,
                    })}
            cost = estimate([replacements.get(i, messages[i]) for i in group]) + 1
            if cost > left:
                break
            shortened.update(replacements)
        selected.update(group)
        left -= cost

    # Most recent omitted evidence gets priority; retained lines stay chronological.
    left = budget - overhead - estimate(assemble(selected))
    lines = []
    summarized = set()
    for i in reversed(range(through, len(messages))):
        if i in selected or i in pinned:
            continue
        line = describe(i + 1, messages[i])
        cost = estimate(line) + 2
        if cost > left:
            break
        summarized.add(i)
        lines.append(line)
        left -= cost
    header["content"] = note + "".join("\n" + line for line in reversed(lines))
    output = assemble(selected)
    decisions = ["模型摘要" if i < through and summary.text in note else "仅存本地" for i in range(len(messages))]
    for indices, label in ((selected, "原文"), (pinned, "固定原文"),
                           (shortened, "首尾节选"), (summarized, "摘要")):
        for i in indices:
            decisions[i] = label
    return Window(output, original, overhead + estimate(output), True, tuple(decisions))


def show_window(window, history, budget, step):
    print(f"\n[第 {step} 次模型请求前] 完整输入 ≈{window.original:,} → 本轮输入 ≈{window.sent:,}"
          f" / {budget:,} tokens（含工具说明，本地估算）")
    calls = {}
    rows = []
    for number, (msg, decision) in enumerate(zip(history, window.decisions), 1):
        label = msg["role"]
        if msg.get("tool_calls"):
            for call in msg["tool_calls"]:
                calls[call["id"]] = call["function"]["name"]
            label = "请求 " + ", ".join(c["function"]["name"] for c in msg["tool_calls"])
        elif label == "tool":
            label = calls.get(msg["tool_call_id"], "工具") + " 结果"
        rows.append(f"  #{number:<3} {decision:<5} | {label} | 原消息 ≈{estimate(msg):,} tokens")
    if len(rows) > 24:
        print(f"  较早的 {len(rows)-24} 条：", end="")
        print(dict(Counter(window.decisions[:-24])))
    print("\n".join(rows[-24:]), flush=True)
