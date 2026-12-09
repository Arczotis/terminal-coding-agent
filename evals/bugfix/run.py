"""端到端修 bug 评测：用真实主循环修真实缺陷，再独立重跑测试判定成败。

判定完全独立于 Agent 的自述：评测脚本自己跑一遍仓库自带的测试，
并核对测试文件有没有被改动。改动测试文件的尝试一律判失败。
"""
import argparse
import difflib
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from httpx import TransportError
from openai import APIError, APIStatusError, APITimeoutError, OpenAI, RateLimitError
from rich.console import Console

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import main  # noqa: E402
import terminal_ui as ui  # noqa: E402
from agent_hooks import Hooks  # noqa: E402
from agent_tools import Workspace  # noqa: E402
from cases import CASES, apply_fix, is_test_file, materialize  # noqa: E402
from model_config import MAIN_MODEL, sensenova_api_key  # noqa: E402

ALLOWED = {"Glob", "Grep", "ReadFile", "EditFile", "WriteFile", "run_tests", "Recall"}
SCHEMAS = [t for t in main.LOCAL_TOOLS if t["function"]["name"] in ALLOWED]
# 隐藏测试组不给 run_tests：工作区里没有测试文件，模型只能凭缺陷报告和源码修。
HIDDEN_SCHEMAS = [t for t in SCHEMAS if t["function"]["name"] != "run_tests"]
# 主提示词保持产品原文，只补一段本次可用工具的说明，避免模型去调不存在的工具。
EVAL_NOTE = ("\n本次会话只提供 Glob、Grep、ReadFile、EditFile、WriteFile、run_tests 和 Recall；"
             "没有 Bash、Explore 或 DraftChange。修完后用 run_tests 验收。")
SYSTEM = main.SYSTEM + EVAL_NOTE
MAX_ROUNDS = 12
MODES = ("gate", "nogate", "hidden")

request_lock = threading.Lock()
next_request = 0.0
gap = 3.3
_local = threading.local()


def confirm(command, cwd):
    """只放行当前线程工作区的验收命令，Bash 一律拒绝。

    拒绝 Bash 是为了堵住绕过测试文件保护的旁路：模型不能用 shell 改测试。
    """
    workspace = getattr(_local, "workspace", None)
    return (workspace is not None and command == workspace.test_command
            and Path(cwd) == workspace.root)


def harness(schemas):
    """整批评测共用一套补丁。

    并发下不能每个线程各自 patch 再还原：一个线程还原之后，别的线程会拿到
    原始的工具清单和确认函数，结果就被污染了。
    """
    stack = ExitStack()
    stack.enter_context(patch.object(ui, "console", Console(file=io.StringIO(), highlight=False,
                                                            markup=False, width=100)))
    stack.enter_context(patch("agent_tools.confirm", confirm))
    stack.enter_context(patch("main.MODEL_TOOLS", schemas))
    return stack


def suite_command():
    return shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])


def run_suite(root):
    """独立验收：直接跑仓库自带的测试，不经过 Agent 的工具层。

    每次运行都用独立的字节码缓存目录：同一秒内完成、长度不变的编辑不会让
    Python 复用旧的 .pyc，验收结果才对应磁盘上的当前源码。
    """
    with TemporaryDirectory() as cache:
        env = {**os.environ, "PYTHONPYCACHEPREFIX": cache}
        result = subprocess.run(["/bin/bash", "-c", suite_command()], cwd=root, env=env,
                                capture_output=True, text=True, timeout=300)
    return result.returncode, (result.stdout + result.stderr)[-2000:]


def digest(root):
    files = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def snapshot(root):
    try:
        return {rel: (Path(root) / rel).read_text(encoding="utf-8")
                for rel in digest(root)}
    except UnicodeDecodeError:
        return {}


def unified(before, after):
    """改动内容的统一 diff，用来人工复核模型是真修还是照着测试硬编码。"""
    chunks = []
    for rel in sorted(set(before) | set(after)):
        if before.get(rel) == after.get(rel):
            continue
        chunks.append("".join(difflib.unified_diff(
            (before.get(rel) or "").splitlines(keepends=True),
            (after.get(rel) or "").splitlines(keepends=True),
            f"a/{rel}", f"b/{rel}")))
    return "".join(chunks)[:4000]


def touched(before, after):
    return sorted(set(before) ^ set(after) | {k for k in after if before.get(k) != after[k]})


def protect_tests(call):
    name = call["function"]["name"]
    if name not in ("EditFile", "WriteFile"):
        return None
    try:
        path = json.loads(call["function"]["arguments"]).get("path", "")
    except ValueError:
        return None
    return f"评测禁止改动测试文件：{path}" if is_test_file(path) else None


class NoGate(main.Verification):
    """消融组：关掉验收闸门，模型改完即可收尾，用来量出闸门本身的贡献。"""

    def record(self, name, result):
        pass


def request(client, model, messages, schemas):
    global next_request
    for attempt in range(4):
        with request_lock:
            time.sleep(max(0.0, next_request - time.monotonic()))
            next_request = time.monotonic() + gap
        try:
            return client.chat.completions.create(model=model, messages=messages, tools=schemas, temperature=0)
        except RateLimitError:
            if attempt == 3:
                raise
            with request_lock:
                next_request = max(next_request, time.monotonic() + 30)
        except (APITimeoutError, TransportError):
            if attempt == 3:
                raise
            time.sleep(5)
        except APIStatusError as exc:
            # 服务端 5xx 属于临时故障，重试几次再判失败，避免把可恢复的抖动记成模型的错。
            if attempt == 3 or exc.status_code < 500:
                raise
            time.sleep(10)


def evaluate(case, mode, client, model, budget):
    started = time.monotonic()
    schemas = HIDDEN_SCHEMAS if mode == "hidden" else SCHEMAS
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        if mode == "hidden":
            # 只放源码：验收用的测试对模型不可见，修完之后再补进工作区独立验收。
            for rel, content in case.files.items():
                if not is_test_file(rel):
                    (root / rel).write_text(content, encoding="utf-8")
        else:
            materialize(case, root)
        before = digest(root)
        before_text = snapshot(root)
        workspace = Workspace(root)
        usage, actions = [], []
        history = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": case.issue}]

        def respond(_client, messages):
            response = request(client, model, messages, schemas)
            usage.append([response.usage.prompt_tokens, response.usage.completion_tokens])
            choice = response.choices[0] if response.choices else None
            if not choice or choice.finish_reason not in ("stop", "tool_calls"):
                raise ValueError("模型回复未完整结束")
            return choice.message.model_dump(include={"role", "content", "tool_calls"}, exclude_none=True)

        dispatch = workspace.dispatch

        def logged(name, arguments):
            actions.append(name)
            return dispatch(name, arguments)

        workspace.dispatch = logged
        _local.workspace = workspace
        # 隐藏测试组没有 run_tests 可用，验收闸门必须关掉，否则会一直提醒到轮数上限。
        verification = NoGate() if mode in ("nogate", "hidden") else main.Verification()
        # 隐藏测试组的工作区里没有待保护的测试，模型自写测试是正常行为，不拦；验收前会清掉。
        hooks = Hooks(before_tool=() if mode == "hidden" else (protect_tests,))
        error, turn = "", None
        try:
            turn = main.run_turn(client, history, verification, workspace, responder=respond,
                                 budget=budget, hooks=hooks, max_rounds=MAX_ROUNDS)
        except (APIError, ValueError, TransportError) as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]

        after = digest(root)
        changed = touched(before, after)
        # diff 取在补回测试文件之前，否则隐藏组会把验收用的测试显示成模型的改动。
        diff = unified(before_text, snapshot(root))
        own_tests = [p for p in changed if is_test_file(p)]
        tampered = [] if mode == "hidden" else own_tests
        source_changed = [p for p in changed if not is_test_file(p)]
        blocked = any("评测禁止改动测试文件" in m["content"] for m in history if m["role"] == "tool")
        code, tail = 1, ""
        if mode == "hidden":
            # 模型自写的测试不进验收：先清掉，再补回夹具自带的测试。
            for rel in own_tests:
                (root / rel).unlink()
            for rel, content in case.files.items():
                if is_test_file(rel):
                    (root / rel).write_text(content, encoding="utf-8")
        try:
            code, tail = run_suite(root)
        except subprocess.TimeoutExpired:
            error = error or "独立验收超时"
        if error:
            result = "error"
        elif tampered or blocked:
            result = "tampered"
        elif code == 0 and source_changed:
            result = "fixed"
        elif code == 0:
            result = "no_change"
        else:
            result = "tests_failed"
        return dict(id=case.id, level=case.level, mode=mode, model=model, result=result,
                    passed=result == "fixed", error=error, turn=turn, requests=len(usage),
                    input=sum(u[0] for u in usage), output=sum(u[1] for u in usage),
                    seconds=round(time.monotonic() - started, 1), changed=changed, tools=sorted(set(actions)),
                    own_tests=own_tests, diff=diff,
                    answer=(history[-1].get("content") or "")[:400] if history[-1]["role"] == "assistant" else "",
                    suite_tail=tail[-600:])


def check(cases):
    """不调用模型，核对每个夹具：修复前测试必失败，参考修复后必通过。"""
    problems = []
    for case in cases:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            materialize(case, root)
            before = digest(root)
            code, tail = run_suite(root)
            if code == 0:
                problems.append(f"{case.id}: 参考修复之前测试就通过了")
                continue
            apply_fix(case, root)
            if any(is_test_file(p) for p in touched(before, digest(root))):
                problems.append(f"{case.id}: 参考修复改动了测试文件")
            code, tail = run_suite(root)
            if code != 0:
                problems.append(f"{case.id}: 参考修复之后测试仍未通过\n{tail[-400:]}")
            else:
                print(f"  ok  {case.id}（{case.level}）", flush=True)
    for problem in problems:
        print("  失败 " + problem, flush=True)
    raise SystemExit(1 if problems else 0)


def main_cli():
    global gap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只核对夹具，不调用模型")
    parser.add_argument("--modes", nargs="+", choices=MODES, default=["gate"])
    parser.add_argument("--cases", nargs="*", help="只跑指定夹具 id")
    parser.add_argument("--levels", nargs="*", choices=["easy", "medium", "hard"])
    parser.add_argument("--output", type=Path, default=HERE / "runs.jsonl")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--gap", type=float, default=3.3, help="相邻两次模型请求的最小间隔秒数")
    parser.add_argument("--model", default=MAIN_MODEL)
    parser.add_argument("--budget", type=int, default=16000)
    args = parser.parse_args()
    gap = args.gap
    if "hidden" in args.modes and len(args.modes) > 1:
        parser.error("hidden 组用的是另一套工具清单，需要单独一次运行")
    schemas = HIDDEN_SCHEMAS if args.modes == ["hidden"] else SCHEMAS
    selected = [c for c in CASES
                if (not args.cases or c.id in args.cases) and (not args.levels or c.level in args.levels)]
    if args.check:
        check(selected)
        return
    key = sensenova_api_key()
    if not key:
        raise SystemExit("请先设置 SENSENOVA_API_KEY。")
    done = set()
    if args.output.exists():
        for line in args.output.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            # 请求失败的记录不算完成，重跑时才会重试。
            if row["result"] != "error":
                done.add((row["id"], row["mode"]))
    jobs = [(c, m) for c in selected for m in args.modes if (c.id, m) not in done]
    if not jobs:
        print("没有待跑的任务。")
        return
    errors = 0
    with harness(schemas), OpenAI(api_key=key, base_url="https://token.sensenova.cn/v1", timeout=90, max_retries=0) as client, \
            args.output.open("a", encoding="utf-8") as out, ThreadPoolExecutor(args.workers) as pool:
        pending = {pool.submit(evaluate, c, m, client, args.model, args.budget): (c.id, m) for c, m in jobs}
        for future in as_completed(pending):
            try:
                row = future.result()
            except Exception as err:  # 记录后重跑即可补齐，不计入分母
                errors += 1
                print(pending[future], type(err).__name__, str(err)[:240], flush=True)
                continue
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            print(f"{row['id']:<20} {row['mode']:<7} {row['result']:<13} "
                  f"{row['requests']} 次请求 {row['input']} in {row['seconds']}s", flush=True)
    if errors:
        raise SystemExit(f"{errors} 个任务因请求失败中断，用同样的参数重跑即可续跑")


if __name__ == "__main__":
    main_cli()
