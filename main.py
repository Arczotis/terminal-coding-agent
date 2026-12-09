import argparse
import json
from collections import Counter
import sqlite3
from contextlib import ExitStack
from functools import partial

from model_config import MAIN_MODEL, SUB_MODEL, sensenova_api_key
from execution import Verification, execute_batch
from draft_worktree import DRAFT, draft_change
from explorer import EXPLORE, explore, parallel_explore, repository_overview

from openai import APIError, APITimeoutError, OpenAI
from httpx import TransportError
import terminal_ui as ui
from model_wait import model_wait

from agent_hooks import Hooks, READ_ONLY_TOOLS, audit_writer, read_only
from write_policy import WritePolicy
from agent_tools import DEFAULT_COMMAND_TIMEOUT, Workspace, tools
from task_changes import TaskChanges
from memory import HELP as MEMORY_HELP, Memory, request_history
from project_skills import discover_skills, skill_prompt
from tool_search import MCPView
from log_view import fold_test_logs
from sessions import Session
from slash_commands import Builtin, Commands, EXIT
from compaction import Summary
from context_window import DEFAULT_BUDGET, estimate, RECALL, TEST_REMINDER, build_window, show_window

DEFAULT_MAX_ROUNDS = 24
LOCAL_TOOLS = [*tools, RECALL]
MODEL_TOOLS = [*LOCAL_TOOLS, EXPLORE, DRAFT]


SYSTEM = """你是终端编程助手。普通问题直接回答。根据用户目标和已掌握的证据，自主选择工具和分工方式。
先判断取证范围。需要精确的行、原文或当前值时，主 Agent 直接读目标文件核实；需要追踪多个文件的独立问题交给 Explore(task)。
用户问到不同模块且可以分别查清时，第一步用一次 Explore(tasks) 分派，每个模块的实现和测试放在同一项。有前后依赖就依次处理。
用户要独立试做代码方案或保留原目录时，用 DraftChange 委派修改；以其实际返回的差异和测试状态交付草稿。
主 Agent 负责综合结论、按需编辑和验收。
Bash 和 run_tests 需要用户确认。使用 run_tests 验收。
根据实际工具返回值报告结果。修改文件后必须运行测试，通过后才能报告修复成功。"""


def available_schemas(schemas, read_only_mode):
    if not read_only_mode:
        return schemas
    # MCP services are unavailable in read-only mode, so skip their discovery tool too.
    allowed = READ_ONLY_TOOLS - {"SearchMCP"}
    return [schema for schema in schemas if schema["function"]["name"] in allowed]


def stream_reply(client, messages, schemas=LOCAL_TOOLS, *, model=MAIN_MODEL, label="Agent"):
    # 默认值是内置清单，保持 demo_context.py 这类直接调用不用改。
    content = []
    calls = {}
    finish = None
    with ui.response_view(label) as (write, on_wait), model_wait(on_wait=on_wait) as progress, client.chat.completions.create(
        model=model, messages=messages, stream=True, **({"tools": schemas} if schemas else {}),
    ) as stream:
        for chunk in stream:
            progress()
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            finish = choice.finish_reason or finish
            if getattr(choice.delta, 'reasoning', None) or getattr(choice.delta, 'reasoning_content', None):
                progress(status='正在接收推理片段')
            if choice.delta.content:
                if choice.delta.content.strip():
                    progress(visible=True)
                write(choice.delta.content)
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
            # All deltas on this choice have been consumed. Some gateways keep SSE open.
            if choice.finish_reason:
                break
    if finish not in ("stop", "tool_calls") or any(not c["id"] for c in calls.values()):
        raise ValueError("模型回复未完整结束，请重试")
    reply = {"role": "assistant", "content": "".join(content) or None}
    if calls:
        reply["tool_calls"] = [calls[i] for i in sorted(calls)]
    return reply


def pause_report(messages, task, needs_test, edited_files=()):
    calls = {}
    finished = Counter()
    tests = "尚未运行"
    latest_error = ""
    for message in messages:
        for call in message.get("tool_calls", []):
            calls[call["id"]] = call["function"]["name"]
        if message["role"] != "tool":
            continue
        name = calls.get(message["tool_call_id"])
        result = json.loads(message["content"])
        if not result["returncode"]:
            finished[name] += 1
        else:
            latest_error = f"{name} · {result['output'][:140]}"
        if name == "run_tests":
            tests = "通过" if not result["returncode"] else "未通过"
    if needs_test:
        tests = "当前修改待验证" if tests != "未通过" else tests
    done = "、".join(f"{name} ×{count}" for name, count in finished.items()) or "没有成功的工具调用"
    if edited_files:
        done += "；本次编辑 " + "、".join(edited_files)
    pending = "验证当前改动，再完成原任务" if needs_test else "继续处理原任务并给出结论"
    if latest_error:
        pending += f"（最近的失败记录：{latest_error}）"
    return f"任务：{task}\n已执行：{done}\n待完成：{pending}\n测试：{tests}\n输入“继续”接着做。"


def run_turn(client, messages, verification, workspace, checkpoint=lambda messages, needs_test: None,
             budget=DEFAULT_BUDGET, trace=False, responder=None, summary=None, memory_text="", mcp=None, mcp_mode="auto", hooks=None,
             model=MAIN_MODEL, sub_model=SUB_MODEL, read_only_mode=False, max_rounds=DEFAULT_MAX_ROUNDS, task_changes=None):
    investigation = partial(explore, workspace=workspace, budget=budget, hooks=hooks,
                       respond=partial(stream_reply, client, model=sub_model, label="探查助手"),
                       parallel=partial(parallel_explore, client=client, model=sub_model))
    delegates = {"Explore": investigation}
    if not read_only_mode:
        delegates["DraftChange"] = partial(draft_change, workspace=workspace, budget=budget, hooks=hooks,
                                           respond=partial(stream_reply, client, model=sub_model, label="草稿助手"))
    view = MCPView(mcp.schemas if mcp else [], mcp_mode)
    if summary is None:
        summary = Summary()
    base_tools = MODEL_TOOLS if responder is None else [t for t in MODEL_TOOLS if t not in (EXPLORE, DRAFT)]
    start = task_changes.start_index if task_changes else len(messages)
    for step in range(1, max_rounds + 1):
        schemas = available_schemas([*base_tools, *view.schemas()], read_only_mode)
        history_with_instructions = request_history(messages, memory_text)
        active = fold_test_logs(history_with_instructions)
        if client is not None and summary.compact(client, active, schemas, budget):
            checkpoint(messages, verification.needs_test)
        window = build_window(active, schemas, budget, verification.needs_test, summary)
        if trace:
            saved = estimate(history_with_instructions) - estimate(active)
            if saved:
                ui.status("测试日志", f"本轮少发送约 {saved} tokens，原文可用 Recall 回查。", tone="muted")
            if mcp:
                full = estimate(available_schemas([*base_tools, *mcp.schemas], read_only_mode))
                exposed = ", ".join(view.selected) or "无" if view.deferred else "全部"
                if read_only_mode:
                    exposed = "无（只读模式）"
                ui.status("MCP 工具说明", f"全量 {full} → 本轮 {estimate(schemas)} tokens（含内置工具） · 已公开：{exposed}", tone="muted")
            show_window(window, active, budget, step)
        elif window.compacted:
            ui.status("上下文", f"估算 {window.original:,} → {window.sent:,} tokens", tone="info")
        # responder 是测试和 demo 用的替身，签名固定为 (client, messages)，不看工具清单。
        reply = (responder(client, window.messages) if responder
                 else stream_reply(client, window.messages, schemas, model=model))
        messages.append(reply)
        checkpoint(messages, verification.needs_test)
        if not reply.get("tool_calls"):
            if not verification.needs_test:
                return
            ui.status("验收", "当前修改尚未通过测试，继续验证。", tone="warning")
            messages.append({"role": "user", "content": TEST_REMINDER})
            checkpoint(messages, verification.needs_test)
            continue

        if not execute_batch(reply["tool_calls"], workspace, messages, verification, step, checkpoint, mcp, view, hooks,
                             delegates=delegates if responder is None else None):
            ui.status("停止", "此次请求已停止。", tone="warning")
            return "paused"
    task = task_changes.task if task_changes else next(
        (m["content"] for m in reversed(messages[:start]) if m["role"] == "user"), "当前任务")
    report = pause_report(messages[start:], task, verification.needs_test, task_changes.files if task_changes else ())
    ui.status(f"达到 {max_rounds} 轮", report, tone="warning")
    return "paused"


def main():
    parser = argparse.ArgumentParser(description="仓库编程助手")
    parser.add_argument("--model", default=MAIN_MODEL, help="主 Agent 模型")
    parser.add_argument("--sub-model", default=SUB_MODEL, help="只读探查助手模型")
    parser.add_argument("--workspace", default=".", help="目标仓库，默认当前目录")
    parser.add_argument("--test-command", help="验收命令，默认 unittest discover")
    parser.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS, help="主助手每次最多运行几轮（默认 24）")
    parser.add_argument("--command-timeout", type=int, default=DEFAULT_COMMAND_TIMEOUT, help="单条命令时限，单位秒（默认 600）")
    parser.add_argument("--resume", metavar="ID", help="继续指定的本地会话")
    parser.add_argument("--context-budget", type=int, default=DEFAULT_BUDGET, help="输入上下文估算 token 预算")
    parser.add_argument("--trace-context", action="store_true", help="每轮展示上下文取舍")
    # 两个 flag 语义冲突：--mcp-time 只是 --mcp-config 指向示例配置、只连 time 的快捷方式。
    mcp_flags = parser.add_mutually_exclusive_group()
    mcp_flags.add_argument("--mcp-config", metavar="FILE", help="读取 JSON 配置并连接 MCP 服务")
    mcp_flags.add_argument("--mcp-time", action="store_true", help="连接时间 MCP 服务")
    parser.add_argument("--mcp-tools", choices=("auto", "search", "full"), default="auto",
                        help="MCP 工具说明加载策略，默认在清单较大时按需搜索")
    parser.add_argument("--read-only", action="store_true", help="本次会话仅允许模型读取和搜索")
    parser.add_argument("--trace-hooks", action="store_true", help="显示并记录会话和工具事件")
    parser.add_argument("--write-rules", metavar="FILE", help="加载 EditFile 和 WriteFile 的路径规则")
    args = parser.parse_args()
    if args.context_budget < 2000:
        parser.error("--context-budget 至少为 2000")
    if min(args.max_rounds, args.command_timeout) < 1:
        parser.error("--max-rounds 和 --command-timeout 必须大于零")
    workspace = Workspace(args.workspace, args.test_command, args.command_timeout)
    key = sensenova_api_key()
    if not key:
        raise SystemExit("请在运行环境里设置 SENSENOVA_API_KEY。")
    client = OpenAI(base_url="https://token.sensenova.cn/v1", api_key=key, timeout=60.0, max_retries=0)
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
            observers = []
            hook_log = None
            if args.trace_hooks:
                hook_log = session.path.with_suffix(".events.jsonl")
                observers.append(audit_writer(stack.enter_context(hook_log.open("a", encoding="utf-8"))))
            checks = [read_only] if args.read_only else []
            if args.write_rules:
                policy = WritePolicy.load(args.write_rules, workspace)
                checks.append(policy.check)
            hooks = Hooks(before_tool=checks, observers=observers)
            stack.enter_context(hooks.session(session.id))
            chat(client, workspace, session, resume=args.resume is not None,
                 budget=args.context_budget, trace=args.trace_context, mcp=mcp, mcp_mode=args.mcp_tools,
                 hooks=hooks, model=args.model, sub_model=args.sub_model, read_only=args.read_only, write_rules=args.write_rules, hook_log=hook_log,
                 max_rounds=args.max_rounds)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


def chat(client, workspace, session, resume, budget=DEFAULT_BUDGET, trace=False, mcp=None, mcp_mode="auto", hooks=None,
         *, read_only=False, write_rules=None, hook_log=None, model=MAIN_MODEL, sub_model=SUB_MODEL, max_rounds=DEFAULT_MAX_ROUNDS):
    # /compact 和 /context 都按 budget 算账，工具清单大小必须与实际请求一致。
    schemas = available_schemas([*MODEL_TOOLS, *MCPView(mcp.schemas if mcp else [], mcp_mode).schemas()], read_only)
    memory = Memory(workspace.root)
    catalog = discover_skills(workspace)

    def instructions():
        return "\n\n".join(filter(None, [memory.prompt(), skill_prompt(catalog)]))

    interrupted = False
    if resume:
        messages, needs_test, interrupted = session.restore()
        verification = Verification(needs_test)
    else:
        messages = [{"role": "system", "content": SYSTEM}]
        verification = Verification()
        session.save(messages, False)

    def save_changes():
        session.save(messages, verification.needs_test or session.changes.undoing)

    def track_edit(path, before, after):
        session.changes.recover_edit(workspace)
        name = path.relative_to(workspace.root).as_posix()
        return session.changes.edit(name, before, after, save_changes)

    workspace.track_edit = track_edit

    def undo(_):
        if read_only:
            raise ValueError("当前会话为只读模式。")
        def begin_undo():
            verification.needs_test = True
            save_changes()

        names = session.changes.undo(workspace, begin_undo)
        note = "用户已撤回本次编辑：" + "、".join(names) + "。当前工作区需要重新验证。命令、测试及外部工具的改动请另行核对。"
        messages.append({"role": "assistant", "content": note})
        save_changes()
        ui.status("撤回", note)

    def compact(focus):
        if session.summary.compact(client, messages, schemas, budget, manual=True, focus=focus):
            session.save(messages, verification.needs_test)

    def show_context(_):
        active = fold_test_logs(request_history(messages, instructions()))
        window = build_window(active, schemas, budget, verification.needs_test, session.summary)
        ui.context_usage(len(messages), window, budget)

    def show_diff(_):
        ui.console.print(session.changes.diff(), markup=False, highlight=False, soft_wrap=True)

    commands = Commands(workspace, {
        "diff": Builtin("/diff 查看本次任务的编辑", show_diff),
        "undo": Builtin("/undo 撤回本次任务的编辑", undo),
        "memory": Builtin(MEMORY_HELP, lambda args: memory.command("/memory " + args), takes_args=True),
        "skills": Builtin("/skills 查看工作区技能", lambda _: ui.skills_list(catalog)),
        "compact": Builtin("/compact [保留重点] 总结会话", compact, takes_args=True),
        "context": Builtin("/context 查看上下文预算", show_context),
    })
    ui.welcome(
        workspace.root, session.id, model, sub_model=sub_model,
        budget=budget,
        resumed=resume,
        message_count=len(messages),
        interrupted=interrupted,
        read_only=read_only,
        write_rules=write_rules,
        hook_log=hook_log,
        mcp_names=mcp.names if mcp else (),
        mcp_mode=mcp_mode if mcp else None,
        skills_count=len(catalog.splitlines()) if catalog else 0,
        commands_count=len(commands.templates),
        trace=trace,
    )
    command_names = ["/" + name for name in (*commands.builtins, *commands.templates)]
    while True:
        try:
            active = fold_test_logs(request_history(messages, instructions()))
            try:
                pct = build_window(active, schemas, budget, verification.needs_test, session.summary).sent / budget
            except ValueError:
                pct = (estimate(schemas) + 32 + estimate(active)) / budget
            task = ui.prompt(
                {"context_pct": pct, "needs_test": verification.needs_test, "read_only": read_only},
                commands=command_names,
            ).strip()
        except (EOFError, KeyboardInterrupt):
            ui.console.line()
            break
        try:
            if session.changes.pending:
                session.changes.recover_edit(workspace)
                save_changes()
            task = commands.resolve(task)
        except KeyboardInterrupt:
            ui.status("命令", "操作已中断。", tone="warning")
            continue
        except (OSError, ValueError, sqlite3.Error) as exc:
            ui.status("命令", exc, tone="danger")
            continue
        if task is EXIT:
            break
        if not task:
            continue
        first_task = len(messages) == 1 and messages[0]["role"] == "system"
        if session.changes.active and not session.changes.undoing and task in {"继续", "继续审查"}:
            task = "继续完成原任务：" + session.changes.task
        else:
            session.changes = TaskChanges(task=task, active=True, start_index=len(messages))
        messages.append({"role": "user", "content": task})
        session.save(messages, verification.needs_test)
        try:
            if first_task and client is not None:
                ui.status("仓库导览", f"{sub_model} 正在熟悉工作区 · Ctrl+C 可跳过")
                reader = partial(stream_reply, client, model=sub_model, label="仓库导览")
                overview = repository_overview(workspace, reader, budget, hooks)
                if overview:
                    # The report is background for the pending user request.
                    messages.insert(-1, {"role": "assistant", "content": overview})
                    session.save(messages, verification.needs_test)
            outcome = run_turn(client, messages, verification, workspace, session.save, budget, trace=trace,
                     summary=session.summary, memory_text=instructions(), mcp=mcp, mcp_mode=mcp_mode, hooks=hooks,
                     model=model, sub_model=sub_model, read_only_mode=read_only, max_rounds=max_rounds, task_changes=session.changes)
            session.changes.active = outcome == "paused"
            save_changes()
        except KeyboardInterrupt:
            ui.console.line()
            ui.status("中断", f"已中断生成。使用 --resume {session.id} 可恢复会话。", tone="warning")
            return
        except (APITimeoutError, TransportError) as exc:
            ui.status("连接中断", f"{type(exc).__name__} · 工具结果已保存，可输入“继续审查”接着做。", tone="warning")
        except (APIError, ValueError) as exc:
            ui.status("请求中断", f"{exc}。已执行的工具结果保留在会话里。", tone="danger")


if __name__ == "__main__":
    main()
