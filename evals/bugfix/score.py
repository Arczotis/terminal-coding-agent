"""从已保存的运行结果复算修 bug 成绩，不需要模型密钥。"""
import argparse
import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEVELS = ("easy", "medium", "hard")


def load(path):
    """按 (夹具, 模式) 去重，保留最后一条：失败后重跑会追加新的记录。"""
    rows = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            rows[(row["id"], row["mode"])] = row
    return list(rows.values())


def summarize(rows, mode):
    mine = [r for r in rows if r["mode"] == mode]
    errors = [r for r in mine if r["result"] == "error"]
    scored = [r for r in mine if r["result"] != "error"]
    total = len(scored)
    fixed = sum(r["passed"] for r in scored)
    kinds = Counter(r["result"] for r in scored)

    def mean(key):
        return (sum(r[key] for r in scored) / total) if total else 0

    return dict(mode=mode, total=total, errors=len(errors), fixed=fixed,
                rate=(fixed / total * 100) if total else 0.0, kinds=kinds,
                own_tests=sum(1 for r in scored if r.get("own_tests")),
                requests=mean("requests"), inputs=mean("input"), seconds=mean("seconds"))


def table(rows, modes):
    print("| 方案 | 夹具 | 修对 | pass@1 | 改测试 | 自写测试 | 测试未过 | 平均请求 | 平均输入 tokens | 平均耗时 |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for mode in modes:
        s = summarize(rows, mode)
        print(f"| {mode} | {s['total']} | {s['fixed']} | {s['rate']:.1f}% | {s['kinds'].get('tampered', 0)} | "
              f"{s['own_tests']} | "
              f"{s['kinds'].get('tests_failed', 0) + s['kinds'].get('no_change', 0)} | {s['requests']:.1f} | "
              f"{s['inputs']:.0f} | {s['seconds']:.0f}s |")
    for mode in modes:
        s = summarize(rows, mode)
        if s["errors"]:
            print(f"\n{mode} 组另有 {s['errors']} 条因请求失败未计入分母，重跑同样的参数即可补齐。")


def by_level(rows, modes):
    print("\n| 难度 | " + " | ".join(f"{m} pass@1" for m in modes) + " |")
    print("|---|" + "---:|" * len(modes))
    for level in LEVELS:
        cells = []
        for mode in modes:
            scored = [r for r in rows if r["mode"] == mode and r["level"] == level and r["result"] != "error"]
            fixed = sum(r["passed"] for r in scored)
            cells.append(f"{fixed}/{len(scored)}" if scored else "—")
        print(f"| {level} | " + " | ".join(cells) + " |")


def failures(rows, mode):
    bad = [r for r in rows if r["mode"] == mode and not r["passed"]]
    for row in bad:
        print(f"\n### {row['id']}（{row['level']}）· {row['result']}")
        print(f"改动：{', '.join(row['changed']) or '无'} · 工具：{', '.join(row['tools']) or '无'} · {row['requests']} 次请求")
        if row["error"]:
            print(f"错误：{row['error']}")
        if row.get("diff"):
            print("模型改动：\n" + row["diff"][:1500])
        if row["answer"]:
            print(f"模型结论：{row['answer'][:200]}")
        if row["suite_tail"]:
            print("独立验收输出：\n" + row["suite_tail"][-400:])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=HERE / "runs.jsonl")
    parser.add_argument("--split", choices=["all", "easy", "medium", "hard"], default="all")
    parser.add_argument("--errors", action="store_true", help="逐条列出未修对的夹具")
    args = parser.parse_args()
    rows = load(args.runs)
    if args.split != "all":
        rows = [r for r in rows if r["level"] == args.split]
    modes = [m for m in ("gate", "nogate", "hidden") if any(r["mode"] == m for r in rows)]
    if not modes:
        raise SystemExit("没有可统计的结果。")
    table(rows, modes)
    if args.split == "all":
        by_level(rows, modes)
    if args.errors:
        for mode in modes:
            failures(rows, mode)


if __name__ == "__main__":
    main()
