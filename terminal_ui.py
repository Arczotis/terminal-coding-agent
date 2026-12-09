"""Terminal presentation for the conversation. Session data stays with the agent."""
from collections import Counter
from contextlib import contextmanager
import difflib
import json
import os
from pathlib import Path
import re
import sys
import time

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.rule import Rule
from rich.spinner import Spinner
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

# Palette harmonized for dark and light terminals (avoid custom style names in widgets
# so plain Console instances injected by tests never raise MissingStyle).
BRAND = "bold #38bdf8"
ACCENT = "#38bdf8"
AGENT = "bold #a78bfa"
VIOLET = "#a78bfa"
TEAL = "#2dd4bf"
BLUE = "#60a5fa"
MUTED = "dim"
BORDER = "#475569"
SUCCESS = "#34d399"
WARNING = "#fbbf24"
DANGER = "#f87171"

UI_THEME = Theme({
    "rule.line": "dim #475569",
    "markdown.h1": "bold #38bdf8",
    "markdown.h1.border": "#334155",
    "markdown.h2": "bold #7dd3fc",
    "markdown.h3": "bold #a78bfa",
    "markdown.h4": "bold italic #94a3b8",
    "markdown.code": "bold #7dd3fc on #1e293b",
    "markdown.block_quote": "#94a3b8 italic",
    "markdown.list": "#38bdf8",
    "markdown.item.bullet": "bold #38bdf8",
    "markdown.item.number": "bold #a78bfa",
    "markdown.link": "underline #38bdf8",
    "markdown.link_url": "dim underline #38bdf8",
    "markdown.table.border": "#475569",
    "markdown.table.header": "bold #38bdf8",
    "markdown.hr": "dim #475569",
})

console = Console(highlight=False, markup=False, theme=UI_THEME)

_TOOL_STYLES = {
    "Glob": ("⌕", ACCENT),
    "Grep": ("⌕", ACCENT),
    "SearchMCP": ("⌕", TEAL),
    "ReadFile": ("▤", BLUE),
    "Recall": ("▤", BLUE),
    "WriteFile": ("✎", WARNING),
    "EditFile": ("✎", WARNING),
    "Bash": ("⌘", VIOLET),
    "run_tests": ("⚑", VIOLET),
}

_DECISION_STYLES = {
    "固定原文": ACCENT,
    "原文": SUCCESS,
    "首尾节选": WARNING,
    "摘要": BLUE,
    "模型摘要": VIOLET,
    "仅存本地": MUTED,
}

_TONE_STYLES = {
    "info": (ACCENT, "·"),
    "success": (SUCCESS, "✓"),
    "warning": (WARNING, "⚠"),
    "danger": (DANGER, "×"),
    "muted": (MUTED, "·"),
}

_READLINE_CONFIGURED = False
_READLINE_COMMANDS: list[str] = []


def _interactive():
    return console.is_interactive and not os.environ.get("NO_COLOR")


def _code_theme():
    return "one-dark" if console.color_system in ("truecolor", "256") else "ansi_dark"


def _card_width(max_width=84):
    return max(32, min(console.width, max_width))


def _short_path(root):
    path = Path(root)
    home = Path.home()
    return "~/" + str(path.relative_to(home)) if path.is_relative_to(home) else str(path)


def _git_branch(root):
    head = Path(root) / ".git" / "HEAD"
    try:
        content = head.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if content.startswith("ref: "):
        ref = content[5:]
        return ref.removeprefix("refs/heads/")
    return content[:7] if content else None


def _pill(label, fg, bg=None):
    style = f"bold {fg} on {bg}" if bg else f"bold {fg}"
    return Text(f" {label} ", style=style) if bg else Text(f"[{label}]", style=style)


def _bounded_lines(text, head=14, tail=16):
    lines = str(text).rstrip("\n").splitlines()
    if len(lines) <= head + tail + 2:
        return lines, 0
    omitted = len(lines) - head - tail
    return [*lines[:head], *lines[-tail:]], omitted


def _setup_readline(commands):
    global _READLINE_CONFIGURED
    _READLINE_COMMANDS[:] = sorted(set(commands))
    try:
        import readline
    except ImportError:
        return False
    if _READLINE_CONFIGURED:
        return True
    _READLINE_CONFIGURED = True

    def complete(text, state):
        if not text.startswith("/"):
            return None
        matches = [cmd + " " for cmd in _READLINE_COMMANDS if cmd.startswith(text)]
        return matches[state] if state < len(matches) else None

    readline.set_completer(complete)
    readline.set_completer_delims(" \t\n")
    backend = getattr(readline, "backend", "") or (readline.__doc__ or "")
    binding = "bind ^I rl_complete" if ("editline" in backend or "libedit" in backend) else "tab: complete"
    try:
        readline.parse_and_bind(binding)
    except Exception:
        pass
    return True


def welcome(
    root,
    session_id,
    model,
    *,
    budget=None,
    sub_model=None,
    resumed=False,
    message_count=0,
    interrupted=False,
    read_only=False,
    write_rules=None,
    hook_log=None,
    mcp_names=(),
    mcp_mode=None,
    skills_count=0,
    commands_count=0,
    trace=False,
):
    """Render the startup dashboard card."""
    width = _card_width(84)
    short_root = _short_path(root)
    branch = _git_branch(root)

    header = Table.grid(expand=True)
    header.add_column(ratio=1)
    header.add_column(justify="right")
    title = Text.assemble(("◈ ", BRAND), ("Coding Agent", BRAND), ("  终端编程助手", MUTED))
    badges = Text()
    if read_only:
        badges.append_text(_pill("只读模式", WARNING))
        badges.append(" ")
    if resumed:
        badges.append_text(_pill(f"已恢复 · {message_count} 条", VIOLET))
    else:
        badges.append_text(_pill("新会话", SUCCESS))
    header.add_row(title, badges)

    meta = Table.grid(padding=(0, 2))
    meta.add_column(style=MUTED, no_wrap=True)
    meta.add_column(overflow="fold")

    ws_value = Text(short_root)
    if branch:
        ws_value.append("  ")
        ws_value.append(f"⎇ {branch}", style=VIOLET)
    meta.add_row("工作区", ws_value)

    model_value = Text(model)
    if budget is not None:
        model_value.append(f"  ·  预算 {budget:,} tokens", style=MUTED)
    meta.add_row("主模型", model_value)
    if sub_model:
        meta.add_row("探查助手", Text(sub_model))

    meta.add_row("会话", Text.assemble(("--resume ", MUTED), session_id))

    ext_parts = []
    if skills_count:
        ext_parts.append(f"技能 {skills_count}")
    if commands_count:
        ext_parts.append(f"项目命令 {commands_count}")
    if mcp_names:
        mode_hint = f" ({mcp_mode})" if mcp_mode else ""
        ext_parts.append(f"MCP {len(mcp_names)} 个工具{mode_hint}")
    if ext_parts:
        meta.add_row("扩展", Text("  ·  ".join(ext_parts), style=TEAL))

    policy_parts = []
    if read_only:
        policy_parts.append("只读拦截")
    if write_rules:
        policy_parts.append(f"写入策略 {write_rules}")
    if hook_log:
        policy_parts.append(f"事件日志 {_short_path(hook_log)}")
    if trace:
        policy_parts.append("上下文追踪")
    if policy_parts:
        meta.add_row("策略", Text("  ·  ".join(policy_parts), style=WARNING if read_only else MUTED))

    sections = [header, Rule(style=BORDER), meta]
    if interrupted:
        sections.append(Rule(style=WARNING))
        sections.append(Text(
            "⚠ 检测到上次中断的工具调用 — 现场已保存且未自动重放，请先核对工作区后再继续。",
            style=WARNING,
        ))

    console.print(Panel(
        Group(*sections),
        box=box.ROUNDED,
        border_style=ACCENT,
        padding=(0, 2),
        width=width,
    ))

    hints = Text()
    for idx, (cmd, desc) in enumerate((
        ("/help", "命令"),
        ("/skills", "技能"),
        ("/context", "上下文"),
        ("/memory", "记忆"),
        ("/compact", "摘要"),
        ("/exit", "退出"),
    )):
        if idx:
            hints.append("  ", style=MUTED)
        hints.append(cmd, style=ACCENT)
        hints.append(f" {desc}", style=MUTED)
    console.print(Padding(hints, (0, 1, 0, 2)))


def prompt(status_info=None, commands=()):
    """Draw a compact turn separator with telemetry, then read user input."""
    console.line()
    header = Text()
    header.append("── ", style=BORDER)
    header.append("◆ 你", style=BRAND)

    parts = []
    if isinstance(status_info, dict):
        pct = status_info.get("context_pct")
        if pct is not None:
            pct_style = DANGER if pct >= 0.8 else WARNING if pct >= 0.55 else SUCCESS
            parts.append((f"上下文 {pct:.0%}", pct_style))
        if status_info.get("needs_test"):
            parts.append(("○ 待验收测试", WARNING))
        if status_info.get("read_only"):
            parts.append(("只读", WARNING))

    if parts:
        header.append("  ", style=BORDER)
        for idx, (label, style) in enumerate(parts):
            if idx:
                header.append(" · ", style=MUTED)
            header.append(label, style=style)

    width = _card_width(84)
    fill = max(2, width - header.cell_len - 1)
    header.append(" " + "─" * fill, style=BORDER)
    console.print(header)

    if _interactive() and sys.stdin.isatty():
        _setup_readline(commands)
        return input("❯ ")
    console.print(Text("❯ ", style=BRAND), end="")
    return input()


def _render_edit_diff(args):
    old = str(args.get("old", ""))
    new = str(args.get("new", ""))
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    diff_view = Text()
    if len(old_lines) <= 3 and len(new_lines) <= 3:
        for line in old_lines:
            diff_view.append(f"- {line}\n", style=DANGER)
        for line in new_lines:
            diff_view.append(f"+ {line}\n", style=SUCCESS)
    else:
        raw = list(difflib.unified_diff(old_lines, new_lines, lineterm="", n=2))[2:]
        shown = raw[:24]
        for line in shown:
            style = WARNING if line.startswith("@@") else DANGER if line.startswith("-") else SUCCESS if line.startswith("+") else MUTED
            diff_view.append(line + "\n", style=style)
        if len(raw) > len(shown):
            diff_view.append(f"… 其余 {len(raw) - len(shown)} 行已省略\n", style=MUTED)
    if not diff_view.plain:
        return Text("（无文本变化）", style=MUTED)
    return _strip_trailing_newline(diff_view)


def _strip_trailing_newline(text):
    if text.plain.endswith("\n"):
        text.right_crop(1)
    return text


def _approval_body(command, root):
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style=MUTED, no_wrap=True)
    grid.add_column(overflow="fold")
    grid.add_row("工作区", _short_path(root))

    for tool_name in ("EditFile", "WriteFile"):
        prefix = tool_name + " "
        if isinstance(command, str) and command.startswith(prefix):
            try:
                args = json.loads(command[len(prefix):])
            except ValueError:
                args = None
            if isinstance(args, dict) and "path" in args:
                grid.add_row("操作", Text(tool_name, style=f"bold {WARNING}"))
                grid.add_row("文件", Text(str(args["path"]), style=BRAND))
                if tool_name == "EditFile":
                    return f"需要确认 · {tool_name}", Group(grid, Rule(style=BORDER), _render_edit_diff(args))
                content = str(args.get("content", ""))
                lines = content.splitlines()
                preview = "\n".join(lines[:16])
                if len(lines) > 16:
                    preview += f"\n# … 共 {len(lines)} 行"
                lexer = Syntax.guess_lexer(str(args["path"]), preview)
                code = Syntax(preview, lexer, theme=_code_theme(), background_color="default",
                              line_numbers=True, word_wrap=True)
                return f"需要确认 · {tool_name} ({len(lines)} 行)", Group(grid, Rule(style=BORDER), code)

    cmd_text = str(command)
    if _interactive() and not cmd_text.startswith("EditFile "):
        rendered = Syntax(cmd_text, "bash", theme=_code_theme(), background_color="default", word_wrap=True)
    else:
        rendered = Text(cmd_text, style="bold")
    grid.add_row("操作", rendered)
    return "需要确认执行", grid


def approval(command, root):
    """Display an informative confirmation card before executing risky actions."""
    title, body = _approval_body(command, root)
    console.print(Panel(
        body,
        title=Text(title, style=f"bold {WARNING}"),
        title_align="left",
        box=box.ROUNDED,
        border_style=WARNING,
        padding=(0, 1),
        width=min(console.width, 84) if isinstance(body, Group) else None,
        expand=False,
    ))
    console.print(Text.assemble(("  允许此次执行？ ", f"bold {WARNING}"), ("[y", SUCCESS), ("/", MUTED), ("N] ", MUTED)), end="")


def help_menu(builtins, templates):
    """Display built-in and project slash commands in a formatted card."""
    table = Table(box=None, show_header=True, header_style=MUTED, padding=(0, 2), collapse_padding=True)
    table.add_column("命令", style=BRAND, no_wrap=True)
    table.add_column("参数", style=VIOLET, no_wrap=True)
    table.add_column("说明", overflow="fold")

    for entry in builtins.values():
        tokens = entry.usage.split("；")
        first = tokens[0].split(maxsplit=1)
        command = first[0]
        rest = first[1] if len(first) > 1 else ""
        # Split placeholder tokens like [保留重点] or user|project 名称 内容 from Chinese descriptions.
        arg_hint = ""
        desc = rest
        if command == "/compact":
            arg_hint, desc = "[保留重点]", "手动生成交接摘要"
        elif command == "/memory":
            arg_hint = "set|forget ..."
            desc = "\n".join([
                "查看偏好列表",
                "set user|project 名称 内容 · 保存偏好",
                "forget user|project 名称 · 删除偏好",
            ])
        table.add_row(command, arg_hint, desc)

    sections = [table]
    if templates:
        sections.append(Rule(title="项目命令", style=BORDER, align="left"))
        tpl_table = Table.grid(padding=(0, 2))
        tpl_table.add_column(style=f"bold {SUCCESS}", no_wrap=True)
        tpl_table.add_column(style=MUTED, overflow="fold")
        for name, path in templates.items():
            tpl_table.add_row("/" + name, str(path))
        sections.append(Padding(tpl_table, (0, 0, 0, 2)))

    sections.append(Rule(style=BORDER))
    sections.append(Text("提示：输入 / 后按 Tab 自动补全 · ↑/↓ 翻阅历史 · Ctrl+C 中断当前生成", style=MUTED))

    console.print(Panel(
        Group(*sections),
        title=Text("◈ 可用命令", style=BRAND),
        title_align="left",
        box=box.ROUNDED,
        border_style=BORDER,
        padding=(0, 1),
        width=_card_width(84),
    ))


def context_usage(count, window, budget):
    """Display a visual context occupancy card with decision breakdown."""
    ratio = (window.sent / budget) if budget else 0.0
    bar_color = DANGER if ratio >= 0.8 else WARNING if ratio >= 0.55 else SUCCESS
    card_w = _card_width(76)
    bar_width = max(12, min(44, card_w - 16))
    used = min(bar_width, round(bar_width * ratio))

    summary = Text.assemble(
        ("预计发送 ", MUTED),
        (f"{window.sent:,}", f"bold {bar_color}"),
        (f" / {budget:,} tokens", MUTED),
        (f"  ({ratio:.0%})", f"bold {bar_color}"),
    )
    bar = Text.assemble(("█" * used, bar_color), ("░" * (bar_width - used), BORDER))

    meta = Text.assemble(
        (f"历史消息 {count} 条", MUTED),
        ("  ·  ", MUTED),
        (f"压缩前估算 {window.original:,} tokens", MUTED),
    )
    if window.compacted and window.original > window.sent:
        saved = (window.original - window.sent) / window.original
        meta.append("  ·  ", style=MUTED)
        meta.append(f"已节省 {saved:.0%}", style=SUCCESS)

    parts = [summary, bar, meta]
    decisions = getattr(window, "decisions", ())
    if decisions:
        counts = Counter(decisions)
        dist = Text()
        for idx, (label, qty) in enumerate(counts.items()):
            if idx:
                dist.append("  ·  ", style=MUTED)
            dist.append(f"{label} {qty}", style=_DECISION_STYLES.get(label, MUTED))
        parts.append(dist)

    console.print(Panel(
        Group(*parts),
        title=Text("◈ 上下文占用", style=BRAND),
        title_align="left",
        box=box.ROUNDED,
        border_style=BORDER,
        padding=(0, 1),
        width=card_w,
    ))


def skills_list(catalog):
    """Display discovered workspace skills cleanly."""
    if not catalog:
        status("技能", "当前工作区没有发现技能（可在 skills/<名称>/SKILL.md 添加）。", tone="muted")
        return
    table = Table(box=None, show_header=True, header_style=MUTED, padding=(0, 2), collapse_padding=True)
    table.add_column("路径", style=TEAL, no_wrap=True)
    table.add_column("适用场景", overflow="fold")
    for line in catalog.splitlines():
        path, _, desc = line.partition(" — ")
        table.add_row(path, desc or "")
    console.print(Panel(
        table,
        title=Text("◈ 工作区技能", style=BRAND),
        title_align="left",
        box=box.ROUNDED,
        border_style=BORDER,
        padding=(0, 1),
        width=_card_width(84),
    ))


def memory_view(entries, limit_bytes=900):
    """Display user and project preferences with quota usage."""
    sections = []
    titles = (("user", "全局偏好 · user"), ("project", "项目偏好 · project"))
    for idx, (scope, title) in enumerate(titles):
        if idx:
            sections.append(Rule(style=BORDER))
        values = entries.get(scope, {})
        used_bytes = len(json.dumps(values, ensure_ascii=False).encode("utf-8")) if values else 0
        head = Text.assemble((title, BRAND if scope == "user" else VIOLET),
                             (f"   ({used_bytes} / {limit_bytes} B)", MUTED))
        sections.append(head)
        if not values:
            sections.append(Text("  （空）", style=MUTED))
            continue
        table = Table.grid(padding=(0, 2))
        table.add_column(style=ACCENT, no_wrap=True)
        table.add_column(overflow="fold")
        for name, value in values.items():
            table.add_row("  " + name, str(value))
        sections.append(table)

    console.print(Panel(
        Group(*sections),
        title=Text("◈ 长期记忆", style=BRAND),
        title_align="left",
        box=box.ROUNDED,
        border_style=BORDER,
        padding=(0, 1),
        width=_card_width(84),
    ))


def trace_context_window(window, history, budget, step):
    """Render --trace-context inspection table."""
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
        tokens = (len(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 2) // 3
        rows.append((number, decision, label, tokens))

    table = Table(box=None, show_header=True, header_style=MUTED, padding=(0, 1), collapse_padding=True)
    table.add_column("#", style=MUTED, justify="right", no_wrap=True)
    table.add_column("策略", no_wrap=True)
    table.add_column("消息", overflow="fold")
    table.add_column("估算", style=MUTED, justify="right", no_wrap=True)

    for number, decision, label, tokens in rows[-24:]:
        table.add_row(
            str(number),
            Text(decision, style=_DECISION_STYLES.get(decision, MUTED)),
            label,
            f"≈{tokens:,}",
        )

    parts = [table]
    if len(rows) > 24:
        older = Counter(window.decisions[:-24])
        older_summary = "  ".join(f"{k}:{v}" for k, v in older.items())
        parts.insert(0, Text(f"较早 {len(rows) - 24} 条：{older_summary}", style=MUTED))

    title = (f"第 {step} 次请求前 · 完整 ≈{window.original:,} → 本轮 ≈{window.sent:,}"
             f" / {budget:,} tokens")
    console.print(Panel(
        Group(*parts),
        title=Text(title, style=ACCENT),
        title_align="left",
        box=box.ROUNDED,
        border_style=BORDER,
        padding=(0, 1),
        width=_card_width(88),
    ))


def status(tag, message, tone="info"):
    """Render a compact pill-tagged status message."""
    color, glyph = _TONE_STYLES.get(tone, (ACCENT, "·"))
    console.print(Text.assemble(
        ("  ", ""),
        (f"{glyph} ", color),
        (f"[{tag}] ", f"bold {color}"),
        (str(message), MUTED if tone == "muted" else ""),
    ))


def _format_tool_detail(name, arguments):
    try:
        args = json.loads(arguments)
    except ValueError:
        return " ".join(str(arguments).split())
    if not isinstance(args, dict) or not args:
        return " ".join(str(arguments).split()) if arguments and arguments != "{}" else ""
    if name == "ReadFile":
        path = str(args.get("path", ""))
        start = args.get("start_line")
        end = args.get("end_line")
        if start is not None or end is not None:
            return f"{path} :{start or 1}–{end or 'EOF'}"
        return path
    if name == "Grep":
        text = str(args.get("text", ""))
        pattern = args.get("pattern")
        return f'"{text}" in {pattern}' if pattern else f'"{text}"'
    if name == "Recall":
        num = args.get("number")
        offset = args.get("offset", 0)
        return f"#{num}" + (f" @{offset}" if offset else "")
    if name == "Explore" and isinstance(args.get("tasks"), list):
        return f"并行调查 · {len(args['tasks'])} 路"
    if name == "SearchMCP":
        query = args.get("query", "")
        page = args.get("page")
        base = f'"{query}"' if query else "浏览目录"
        return f"{base} (p.{page})" if page else base
    detail = next((args[k] for k in ("path", "text", "pattern", "command", "query", "task") if k in args), arguments)
    return " ".join(str(detail).split())


def tool_start(step, name, arguments):
    """Display a structured tool invocation line."""
    glyph, color = _TOOL_STYLES.get(name, ("⚡", TEAL) if name.startswith("mcp_") else ("▸", ACCENT))
    detail = _format_tool_detail(name, arguments)
    line = Text.assemble(
        (f"  {step:02} ", MUTED),
        ("▸ ", BORDER),
        (f"{glyph} ", color),
        (name, f"bold {color}"),
    )
    if detail:
        line.append("  ")
        line.append(detail, style=MUTED if name in ("ReadFile", "Glob") else "")
    console.print(line, overflow="ellipsis", no_wrap=True)


def _success_label(name, result):
    output = result.get("output")
    if name == "ReadFile" and isinstance(output, str):
        return f"✓ 已读取 {len(output.splitlines())} 行"
    if name in ("Glob", "Grep") and isinstance(output, str):
        if output == "没有匹配项":
            return "✓ 无匹配项"
        lines = [line for line in output.splitlines() if not line.startswith("已达 100 条上限")]
        return f"✓ 匹配 {len(lines)} 条"
    if name == "Recall" and isinstance(output, str):
        more = " · 还有后续" if result.get("next_offset") is not None else ""
        return f"✓ 已回查 {len(output)} 字符{more}"
    if name == "run_tests" and isinstance(output, str):
        match = re.search(r"Ran (\d+ tests? in [\d.]+s)", output)
        if match:
            return f"✓ 测试通过 · Ran {match.group(1)}"
        return "✓ 测试通过"
    if name in ("WriteFile", "EditFile") and isinstance(output, str) and "\n" not in output:
        return f"✓ {output}"
    return "✓ 完成"


def tool_result(name, result, cancelled=False):
    """Display tree-connected tool completion status and framed output when relevant."""
    code = result["returncode"]
    output = result.get("output", "")
    if cancelled:
        label, style = "⊘ 已跳过", WARNING
    elif result.get("cancelled"):
        label, style = "⊘ 已取消", WARNING
    elif result.get("denied"):
        label, style = "⊘ 未获允许", WARNING
    elif code:
        label, style = f"× 失败 · 返回码 {code}", DANGER
    else:
        label, style = _success_label(name, result), SUCCESS

    console.print(Text.assemble(("      └─ ", BORDER), (label, style)))
    if output and (code or name in ("run_tests", "Bash", "DraftChange")):
        lines, omitted = _bounded_lines(output)
        body = "\n".join(lines)
        if omitted:
            body += f"\n… 已省略中间 {omitted} 行"
        panel = Panel(
            Text(body, style="" if code else MUTED),
            box=box.ROUNDED,
            border_style=DANGER if code else BORDER,
            padding=(0, 1),
            expand=False,
        )
        console.print(Padding(panel, (0, 0, 0, 6)))


class _WaitIndicator:
    """Renderable spinner + live elapsed timer refreshed by Rich Live."""

    def __init__(self, started):
        self.started = started
        self.message = "等待模型回复…"
        self.spinner = Spinner("dots", text=self.message, style=ACCENT)

    def __rich__(self):
        elapsed = time.monotonic() - self.started
        self.spinner.update(text=Text.assemble(
            (self.message, ""),
            (f"  ({elapsed:.1f}s)", MUTED),
        ))
        return Padding(self.spinner, (0, 0, 0, 2))


@contextmanager
def response_view(label="Agent"):
    """Show a bounded streaming preview, then leave the formatted answer in scrollback."""
    chunks = []
    if not _interactive():
        title = Text(label, style=AGENT)
        console.print(Text("· 等待模型回复…", style=MUTED))

        def write(chunk):
            if not chunks:
                console.print(title)
            chunks.append(chunk)
            print(chunk, end="", flush=True)

        try:
            yield write, None
        finally:
            if chunks:
                print()
        return

    started = time.monotonic()
    wait_view = _WaitIndicator(started)
    preview = ""
    wait_note = ""
    last_draw = -1.0
    try:
        with Live(wait_view, console=console, transient=True, refresh_per_second=8) as live:
            def render_preview():
                elapsed = time.monotonic() - started
                inner_w = max(20, min(console.width - 6, 84))
                rows = Text(preview).wrap(console, inner_w)
                height = max(2, min(10, console.height - 5))
                tail = Group(*rows[-height:]) if rows else Text("")
                title = Text.assemble((f"✦ {label}", AGENT), (" · 生成中 ", ACCENT), (f"{elapsed:.1f}s", MUTED))
                if wait_note:
                    title.append(f" · {wait_note}", style=WARNING)
                return Panel(
                    tail,
                    title=title,
                    title_align="left",
                    box=box.ROUNDED,
                    border_style=BORDER,
                    padding=(0, 1),
                    width=min(console.width, 88),
                )

            def write(chunk):
                nonlocal preview, wait_note, last_draw
                chunks.append(chunk)
                wait_note = ""
                preview = (preview + chunk)[-4096:]
                now = time.monotonic()
                if now - last_draw < 0.08:
                    return
                last_draw = now
                live.update(render_preview(), refresh=True)

            def show_wait(message):
                nonlocal wait_note
                wait_note = message
                if chunks:
                    live.update(render_preview(), refresh=True)
                else:
                    wait_view.message = message
                    live.update(wait_view, refresh=True)

            yield write, show_wait
    finally:
        if chunks:
            elapsed = time.monotonic() - started
            head = Text()
            head.append("── ", style=BORDER)
            head.append(f"✦ {label}", style=AGENT)
            head.append(f"  {elapsed:.1f}s ", style=MUTED)
            fill = max(2, _card_width(84) - head.cell_len)
            head.append("─" * fill, style=BORDER)
            console.print(head)
            console.print(Padding(Markdown("".join(chunks), code_theme=_code_theme()), (0, 1, 0, 2)))
