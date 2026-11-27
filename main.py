import argparse
import json
import sqlite3
from contextlib import ExitStack
from dataclasses import dataclass

from model_config import sensenova_api_key

from openai import APIError, OpenAI

from agent_tools import Workspace, tools
from memory import HELP as MEMORY_HELP, Memory, request_history
from project_skills import discover_skills, skill_prompt
from tool_search import MCPView
from log_view import fold_test_logs
from sessions import Session
from compaction import Summary, MODEL
from context_window import DEFAULT_BUDGET, estimate, RECALL, TEST_REMINDER, build_window, recall, show_window

MODEL_TOOLS = [*tools, RECALL]


SYSTEM = """你是终端编程助手。普通问题直接回答。处理代码任务时用 Glob、Grep 定位源码，按需读取和编辑。
Bash 和 run_tests 需要用户确认。使用 run_tests 验收。
根据实际工具返回值报告结果。修改文件后必须运行测试，通过后才能报告修复成功。"""


def stream_reply(client, messages, schemas=MODEL_TOOLS):
    # 默认值是内置清单，保持 demo_context.py 这类直接调用不用改。
    content = []
    calls = {}
    finish = None
    with client.chat.completions.create(
        model=MODEL, messages=messages, tools=schemas, stream=True,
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
        if name == "run_tests" and not denied and result["returncode"] == 0:
            self.needs_test = False


def execute_batch(calls, workspace, messages, verification, step, checkpoint, mcp=None, view=None):
    """执行同一条回复里的工具调用；有调用被拒绝时返回 False。"""
    advertised = set(view.selected) if view and view.deferred else None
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
        elif view and view.deferred and name == "SearchMCP":
            result = view.search(args)
        elif mcp and name in mcp.names and advertised is not None and name not in advertised:
            result = {"returncode": 1, "output": "请先用 SearchMCP 加载这个工具，再于下一轮调用。"}
        elif mcp and name in mcp.names:
            # MCP 分支必须排在 workspace 之前：未知名字进 workspace.dispatch 会被当成
            # 未知工具返回错误。mcp 可能为 None，所以先判 mcp 再判 names。
            # 这一路不改本地文件，verification.record 不会置 needs_test。
            result = mcp.dispatch(name, args)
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
             budget=DEFAULT_BUDGET, trace=False, responder=None, summary=None, memory_text="", mcp=None, mcp_mode="auto"):
    view = MCPView(mcp.schemas if mcp else [], mcp_mode)
    if summary is None:
        summary = Summary()
    for step in range(1, 9):
        schemas = [*MODEL_TOOLS, *view.schemas()]
        history_with_instructions = request_history(messages, memory_text)
        active = fold_test_logs(history_with_instructions)
        if client is not None and summary.compact(client, active, schemas, budget):
            checkpoint(messages, verification.needs_test)
        window = build_window(active, schemas, budget, verification.needs_test, summary)
        if trace:
            saved = estimate(history_with_instructions) - estimate(active)
            if saved:
                print(f'[测试日志] 本轮少发送约 {saved} tokens，原文可用 Recall 回查。')
            if mcp:
                full = estimate([*MODEL_TOOLS, *mcp.schemas])
                print(f"[MCP 工具说明] 全量 {full} → 本轮 {estimate(schemas)} tokens（含内置工具，本地估算）")
                print("  已公开 MCP 工具：" + (", ".join(view.selected) or "无" if view.deferred else "全部"))
            show_window(window, active, budget, step)
        elif window.compacted:
            print(f"[上下文] 估算 {window.original} → {window.sent} tokens")
        # responder 是测试和 demo 用的替身，签名固定为 (client, messages)，不看工具清单。
        reply = (responder(client, window.messages) if responder
                 else stream_reply(client, window.messages, schemas))
        messages.append(reply)
        checkpoint(messages, verification.needs_test)
        if not reply.get("tool_calls"):
            if not verification.needs_test:
                return
            print("当前修改尚未通过测试，继续验证。")
            messages.append({"role": "user", "content": TEST_REMINDER})
            checkpoint(messages, verification.needs_test)
            continue

        if not execute_batch(reply["tool_calls"], workspace, messages, verification, step, checkpoint, mcp, view):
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
    # 两个 flag 语义冲突：--mcp-time 只是 --mcp-config 指向示例配置、只连 time 的快捷方式。
    mcp_flags = parser.add_mutually_exclusive_group()
    mcp_flags.add_argument("--mcp-config", metavar="FILE", help="读取 JSON 配置并连接 MCP 服务")
    mcp_flags.add_argument("--mcp-time", action="store_true", help="连接时间 MCP 服务")
    parser.add_argument("--mcp-tools", choices=("auto", "search", "full"), default="auto",
                        help="MCP 工具说明加载策略，默认在清单较大时按需搜索")
    args = parser.parse_args()
    if args.context_budget < 2000:
        parser.error("--context-budget 至少为 2000")
    workspace = Workspace(args.workspace, args.test_command)
    key = sensenova_api_key()
    if not key:
        raise SystemExit("请在运行环境里设置 SENSENOVA_API_KEY。")
    client = OpenAI(base_url="https://token.sensenova.cn/v1", api_key=key)
    try:
        # ExitStack 同时管会话锁和 MCP 连接：退出时 MCP 先关（子进程收尸），
        # Session 后关（它的 __exit__ 才放 flock），顺序不能反。
        with ExitStack() as stack:
            session = stack.enter_context(Session.open(workspace.root, workspace.test_command, args.resume))
            mcp = None
            if args.mcp_config or args.mcp_time:
                try:
                    # 延迟导入：没装 mcp 依赖时，不带 MCP flag 的普通用法不受影响。
                    from mcp_tools import EXAMPLE_CONFIG, MCPTools, load_servers

                    servers = load_servers(args.mcp_config or EXAMPLE_CONFIG, only="time" if args.mcp_time else None)
                    mcp = stack.enter_context(MCPTools.connect(servers))
                except ImportError as exc:
                    raise ValueError("MCP 依赖缺失，请先运行 uv sync") from exc
                print("[MCP] 已发现 " + ", ".join(mcp.names))
            chat(client, workspace, session, resume=args.resume is not None,
                 budget=args.context_budget, trace=args.trace_context, mcp=mcp, mcp_mode=args.mcp_tools)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


def chat(client, workspace, session, resume, budget=DEFAULT_BUDGET, trace=False, mcp=None, mcp_mode="auto"):
    # /compact 和 /context 都按 budget 算账，工具清单大小必须与实际请求一致。
    schemas = [*MODEL_TOOLS, *MCPView(mcp.schemas if mcp else [], mcp_mode).schemas()]
    memory = Memory(workspace.root)
    catalog = discover_skills(workspace)

    def instructions():
        return "\n\n".join(filter(None, [memory.prompt(), skill_prompt(catalog)]))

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
        if task == "/skills":
            print(catalog or "当前工作区没有技能。")
            continue
        if task == "/exit":
            break
        if task.split(maxsplit=1)[:1] == ["/compact"]:
            focus = task[len("/compact"):].strip()
            if session.summary.compact(client, messages, schemas, budget, manual=True, focus=focus):
                session.save(messages, verification.needs_test)
            continue
        if task == "/context":
            try:
                active = fold_test_logs(request_history(messages, instructions()))
                window = build_window(active, schemas, budget, verification.needs_test, session.summary)
                print(f"历史 {len(messages)} 条；完整估算 {window.original}，发送估算 {window.sent}，预算 {budget} tokens")
            except ValueError as exc:
                print(exc)
            continue
        if task == "/help":
            print("/skills 查看工作区技能")
            print(MEMORY_HELP)
            print("/compact [保留重点] 总结会话，/context 查看上下文预算，/help 显示帮助，/exit 结束会话。可查找、读写仓库文件，运行命令和验收测试。")
            continue
        if not task:
            continue
        messages.append({"role": "user", "content": task})
        session.save(messages, verification.needs_test)
        try:
            run_turn(client, messages, verification, workspace, session.save, budget, trace=trace,
                     summary=session.summary, memory_text=instructions(), mcp=mcp, mcp_mode=mcp_mode)
        except KeyboardInterrupt:
            print("\n已中断，使用会话 ID 可恢复。")
            return
        except (APIError, ValueError) as exc:
            print(f"请求中断：{exc}。已执行的工具结果保留在会话里。")


if __name__ == "__main__":
    main()
