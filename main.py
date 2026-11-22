import argparse
import json
import sqlite3
from dataclasses import dataclass

from model_config import sensenova_api_key

from openai import APIError, OpenAI

from agent_tools import Workspace, tools
from memory import HELP as MEMORY_HELP, Memory, request_history
from sessions import Session
from compaction import Summary, MODEL
from context_window import DEFAULT_BUDGET, RECALL, TEST_REMINDER, build_window, recall, show_window

MODEL_TOOLS = [*tools, RECALL]


SYSTEM = """你是终端编程助手。普通问题直接回答。处理代码任务时用 Glob、Grep 定位源码，按需读取和编辑。
Bash 和 run_tests 需要用户确认。使用 run_tests 验收。
根据实际工具返回值报告结果。修改文件后必须运行测试，通过后才能报告修复成功。"""


def stream_reply(client, messages):
    content = []
    calls = {}
    finish = None
    with client.chat.completions.create(
        model=MODEL, messages=messages, tools=MODEL_TOOLS, stream=True,
    ) as stream:
        for chunk in stream:
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            finish = choice.finish_reason or finish
            if choice.delta.content:
                print(choice.delta.content, end="", flush=True)
                content.append(choice.delta.content)
            for part in choice.delta.tool_calls or []:
                call = calls.setdefault(part.index, {
                    "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                })
                if part.id:
                    call["id"] = part.id
                if part.function:
                    call["function"]["name"] += part.function.name or ""
                    call["function"]["arguments"] += part.function.arguments or ""
    if content:
        print()
    if finish not in ("stop", "tool_calls") or any(not c["id"] for c in calls.values()):
        raise ValueError("模型回复未完整结束，请重试")
    reply = {"role": "assistant", "content": "".join(content) or None}
    if calls:
        reply["tool_calls"] = [calls[i] for i in sorted(calls)]
    return reply


@dataclass
class Verification:
    needs_test: bool = False


    def record(self, name, result):
        denied = result.get("denied", False)
        if ((name in ("WriteFile", "EditFile") and result["returncode"] == 0)
                or (name == "Bash" and not denied)):
            self.needs_test = True
        if name == "run_tests" and not denied:
            self.needs_test = result["returncode"] != 0


def execute_batch(calls, workspace, messages, verification, step, checkpoint):
    """执行同一条回复里的工具调用；有调用被拒绝时返回 False。"""
    denied = False
    for call in calls:
        name = call["function"]["name"]
        args = call["function"]["arguments"]
        print(f"[{step}] {name} {args}", flush=True)
        if denied:
            result = {"returncode": 1, "output": "本批调用已取消", "denied": True}
        elif name == "Recall":
            try:
                result = recall(messages, **json.loads(args))
            except (TypeError, ValueError) as exc:
                result = {"returncode": 1, "output": str(exc)}
        else:
            result = workspace.dispatch(name, args)
        denied = bool(result.get("denied"))
        print(f"  返回码 {result['returncode']}", flush=True)
        if name in ("run_tests", "Bash") or result["returncode"]:
            print(result["output"])
        verification.record(name, result)
        messages.append({
            "role": "tool", "tool_call_id": call["id"],
            "content": json.dumps(result, ensure_ascii=False),
        })
        checkpoint(messages, verification.needs_test)
    return not denied


def run_turn(client, messages, verification, workspace, checkpoint=lambda messages, needs_test: None,
             budget=DEFAULT_BUDGET, trace=False, responder=None, summary=None, memory_text=""):
    if summary is None:
        summary = Summary()
    for step in range(1, 9):
        active = request_history(messages, memory_text)
        if client is not None and summary.compact(client, active, MODEL_TOOLS, budget):
            checkpoint(messages, verification.needs_test)
        window = build_window(active, MODEL_TOOLS, budget, verification.needs_test, summary)
        if trace:
            show_window(window, active, budget, step)
        elif window.compacted:
            print(f"[上下文] 估算 {window.original} → {window.sent} tokens")
        reply = (responder or stream_reply)(client, window.messages)
        messages.append(reply)
        checkpoint(messages, verification.needs_test)
        if not reply.get("tool_calls"):
            if not verification.needs_test:
                return
            print("当前修改尚未通过测试，继续验证。")
            messages.append({"role": "user", "content": TEST_REMINDER})
            checkpoint(messages, verification.needs_test)
            continue

        if not execute_batch(reply["tool_calls"], workspace, messages, verification, step, checkpoint):
            print("此次请求已停止。")
            return
    print("达到本轮步数上限，可以输入下一条指令。")


def main():
    parser = argparse.ArgumentParser(description="仓库编程助手")
    parser.add_argument("--workspace", default=".", help="目标仓库，默认当前目录")
    parser.add_argument("--test-command", help="验收命令，默认 unittest discover")
    parser.add_argument("--resume", metavar="ID", help="继续指定的本地会话")
    parser.add_argument("--context-budget", type=int, default=DEFAULT_BUDGET, help="输入上下文估算 token 预算")
    parser.add_argument("--trace-context", action="store_true", help="每轮展示上下文取舍")
    args = parser.parse_args()
    if args.context_budget < 2000:
        parser.error("--context-budget 至少为 2000")
    workspace = Workspace(args.workspace, args.test_command)
    key = sensenova_api_key()
    if not key:
        raise SystemExit("请在运行环境里设置 SENSENOVA_API_KEY。")
    client = OpenAI(base_url="https://token.sensenova.cn/v1", api_key=key)
    try:
        with Session.open(workspace.root, workspace.test_command, args.resume) as session:
            chat(client, workspace, session, resume=args.resume is not None, budget=args.context_budget, trace=args.trace_context)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


def chat(client, workspace, session, resume, budget=DEFAULT_BUDGET, trace=False):
    memory = Memory(workspace.root)
    if resume:
        messages, needs_test, interrupted = session.restore()
        verification = Verification(needs_test)
        print(f"已恢复 {len(messages)} 条消息。输入下一条指令继续。")
        if interrupted:
            print("检测到中断的工具调用。请先核对工作区，未自动重跑。")
    else:
        messages = [{"role": "system", "content": SYSTEM}]
        verification = Verification()
        session.save(messages, False)
    print(f"会话 {session.id}。下次启动可加 --resume {session.id}")
    print(f"工作区 {workspace.root}。/help 查看命令，/exit 退出。")
    while True:
        try:
            task = input("你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if task.split(maxsplit=1)[:1] == ["/memory"]:
            try:
                memory.command(task)
            except (ValueError, sqlite3.Error) as exc:
                print(exc)
            continue
        if task == "/exit":
            break
        if task.split(maxsplit=1)[:1] == ["/compact"]:
            focus = task[len("/compact"):].strip()
            if session.summary.compact(client, messages, MODEL_TOOLS, budget, manual=True, focus=focus):
                session.save(messages, verification.needs_test)
            continue
        if task == "/context":
            try:
                active = request_history(messages, memory.prompt())
                window = build_window(active, MODEL_TOOLS, budget, verification.needs_test, session.summary)
                print(f"历史 {len(messages)} 条；完整估算 {window.original}，发送估算 {window.sent}，预算 {budget} tokens")
            except ValueError as exc:
                print(exc)
            continue
        if task == "/help":
            print(MEMORY_HELP)
            print("/compact [保留重点] 总结会话，/context 查看上下文预算，/help 显示帮助，/exit 结束会话。可查找、读写仓库文件，运行命令和验收测试。")
            continue
        if not task:
            continue
        messages.append({"role": "user", "content": task})
        session.save(messages, verification.needs_test)
        try:
            run_turn(client, messages, verification, workspace, session.save, budget, trace=trace,
                     summary=session.summary, memory_text=memory.prompt())
        except KeyboardInterrupt:
            print("\n已中断，使用会话 ID 可恢复。")
            return
        except (APIError, ValueError) as exc:
            print(f"请求中断：{exc}。已执行的工具结果保留在会话里。")


if __name__ == "__main__":
    main()
