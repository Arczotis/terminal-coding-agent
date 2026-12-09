"""Score saved responses offline with SQLite; reject partial or duplicated arms."""
import argparse
import json
import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUMMARY = """
SELECT mode, count(*) AS tasks, sum(kind = guess_kind) AS kind_correct,
       count(priority) AS graded, sum(priority = guess) AS priority_correct,
       sum(CASE WHEN priority = 1 AND guess = 1 THEN 1 ELSE 0 END) AS high_hits,
       sum(priority = 1) AS actual_high,
       sum(CASE WHEN priority IS NOT NULL AND guess = 1 THEN 1 ELSE 0 END) AS predicted_high,
       sum(CASE WHEN priority IS NOT NULL AND guess BETWEEN 1 AND 3 THEN 1 ELSE 0 END) AS decided,
       sum(calls > 0) AS used_tools, sum(calls) AS tool_calls,
       round(avg(input)) AS avg_input_tokens, round(avg(output)) AS avg_output_tokens
FROM scores GROUP BY mode ORDER BY mode
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "test"], default="test")
    parser.add_argument("--runs", type=Path, default=HERE / "runs.jsonl")
    parser.add_argument("--errors", action="store_true")
    args = parser.parse_args()
    cases = {c["id"]: c for c in json.loads((HERE / "cases.json").read_text()) if c["split"] == args.split}
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE scores(id INTEGER, mode TEXT, kind TEXT, guess_kind TEXT,
                  priority INTEGER, guess INTEGER, calls INTEGER, input INTEGER, output INTEGER,
                  reason TEXT, PRIMARY KEY(id,mode))""")
    for line in args.runs.read_text().splitlines():
        r = json.loads(line)
        if r["split"] != args.split:
            continue
        c = cases[r["id"]]
        pred = r["pred"]
        used_in, used_out = map(sum, zip(*r["usage"]))
        db.execute("INSERT INTO scores VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (r["id"], r["mode"], c["kind"], pred["kind"], c["priority"], pred["priority"],
                    len(r["trace"]), used_in, used_out, pred["reason"]))
    summaries = db.execute(SUMMARY).fetchall()
    modes = {row["mode"] for row in summaries}
    if modes != {"text", "repo", "revised"} or any(row["tasks"] != len(cases) for row in summaries):
        raise SystemExit("Incomplete run for requested split")
    for row in summaries:
        print(json.dumps(dict(row), ensure_ascii=False))
    if args.errors:
        for row in db.execute("""SELECT id, mode, kind, guess_kind, priority, guess, reason
                                 FROM scores WHERE kind <> guess_kind OR priority <> guess
                                 ORDER BY id,mode"""):
            print(json.dumps(dict(row), ensure_ascii=False))


if __name__ == "__main__":
    main()
