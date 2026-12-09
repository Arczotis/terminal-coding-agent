"""使用商汤 API 的实时上下文演示。"""
import argparse
import tempfile
from pathlib import Path

from model_config import SUB_MODEL, sensenova_api_key

from openai import OpenAI

from agent_tools import Workspace
from context_window import excerpt
from main import SYSTEM, Verification, run_turn, stream_reply


TASK = ("修复 geometry.py 中的周长计算，保留函数接口。先跑测试，再读取 "
        "case_1.txt 到 case_4.txt 的现场记录和源码，修改后重新测试。")


def prepare(root):
    (root / "geometry.py").write_text("def perimeter(w, h):\n    return w + h\n")
    (root / "test_geometry.py").write_text(
        "import unittest\nfrom geometry import perimeter\n\n"
        "class GeometryTest(unittest.TestCase):\n"
        "    def test_rectangle(self):\n        self.assertEqual(perimeter(3, 5), 16)\n")
    for i in range(1, 5):
        lines = [f"trace {n:03}: rendering rectangle, case {i}" for n in range(220)]
        lines[110] = f"case {i}: rectangle 3x5; expected perimeter 16"
        (root / f"case_{i}.txt").write_text("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--step", action="store_true", help="每轮展示后按回车继续")
    parser.add_argument("--budget", type=int, default=4500)
    args = parser.parse_args()
    if args.budget < 2000:
        parser.error("预算至少 2000")
    key = sensenova_api_key()
    if not key:
        parser.error("请设置 SENSENOVA_API_KEY")
    client = OpenAI(base_url="https://token.sensenova.cn/v1", api_key=key, timeout=60, max_retries=1)
    print("实时模型：商汤 sensenova-6.8-flash-lite", flush=True)

    def respond(client, messages):
        summary = next((m for m in messages if (m.get("content") or "").startswith("历史节选（")), None)
        if summary:
            print("  发给模型的历史节选预览：", excerpt(summary["content"], 280), flush=True)
        if args.step:
            input("  回车继续本轮 > ")
        return stream_reply(client, messages, model=SUB_MODEL)

    with tempfile.TemporaryDirectory(prefix="context-demo-") as tmp:
        root = Path(tmp)
        prepare(root)
        history = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": TASK}]
        run_turn(client, history, Verification(), Workspace(root), budget=args.budget, trace=True, responder=respond)
        print("\n实际文件：\n" + (root / "geometry.py").read_text())
        print(f"完整会话共 {len(history)} 条。演示临时目录将在退出时清理。")


if __name__ == "__main__":
    main()
