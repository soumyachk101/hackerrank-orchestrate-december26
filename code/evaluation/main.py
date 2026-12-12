"""Recompute independent verdicts for a previously generated trace file."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from main import reports  # noqa: E402
from next_dollar.evaluator import evaluate  # noqa: E402

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--traces", type=Path, default=CODE / "evaluation" / "scored_agent_traces.jsonl")
    parser.add_argument("--dataset", type=Path, default=CODE.parent / "dataset")
    parser.add_argument("--reports", type=Path, default=CODE / "evaluation")
    args = parser.parse_args()
    with args.traces.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    for row in rows:
        row["verdict"] = evaluate(row["request"], row["plan"], row["trace"], args.dataset)
    counts = reports(args.reports, rows, "independent verification")
    print(dict(counts))
    return 1 if counts["fail"] else 0

if __name__ == "__main__":
    raise SystemExit(main())
