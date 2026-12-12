"""Run Next Dollar on HackerRank Orchestrate requests or serve its local reviewer."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from decimal import Decimal
from functools import lru_cache
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from next_dollar.analysis import enrich_plan
from next_dollar.core import plan_case
from next_dollar.evaluator import evaluate
from next_dollar.lab import BASELINE, SCENARIOS, run_scenario

CODE = Path(__file__).resolve().parent
ROOT = CODE.parent
HEADER = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)

def json_default(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, Path):
        return value.name
    raise TypeError(f"Cannot serialize {type(value).__name__}")

def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=json_default, allow_nan=False)

def read_requests(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def solve(request: dict, dataset_dir: Path) -> dict:
    """Public Python API: return one plan, evidence trace, and independent verdict."""
    plan, trace = plan_case(request, dataset_dir)
    for name in ("creative_recommendations", "comparisons", "evidence_refs"):
        plan.setdefault(name, [])
    enrich_plan(request, dataset_dir, plan, trace)
    verdict = evaluate(request, plan, trace, dataset_dir)
    return {"request": request, "plan": plan, "trace": trace, "verdict": verdict}

def write_output(path: Path, results: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="") as file:
            out = csv.DictWriter(file, fieldnames=HEADER, lineterminator="\n")
            out.writeheader()
            for result in results:
                plan = result["plan"]
                row = {}
                for field in HEADER:
                    if field.endswith("_json"):
                        row[field] = json_text(plan[field[:-5]])
                    elif field == "unallocated_budget_usd":
                        row[field] = format(Decimal(str(plan[field])), ".2f")
                    else:
                        row[field] = plan[field]
                out.writerow(row)
        temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise

def clean_md(value) -> str:
    return str(value).replace("|", r"\|").replace("\r", "").replace("\n", " ")

def reports(report_dir: Path, results: list[dict], name: str):
    report_dir.mkdir(parents=True, exist_ok=True)
    verdicts = Counter(r["verdict"]["status"] for r in results)
    with (report_dir / "scored_agent_traces.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for r in results:
            f.write(json_text(r) + "\n")
    lines = [
        "# Next Dollar evaluation", "",
        f"Run: {name}. Cases: {len(results)}. Pass: {verdicts['pass']}; review: {verdicts['review']}; fail: {verdicts['fail']}.", "",
        "The verifier checks the original tables independently of the allocator. A review verdict means an evidence or coverage question remains; it is not a passing human review.", "",
        "| Case | Verdict | Findings and checks |", "| --- | --- | --- |",
    ]
    for r in results:
        v, trace = r["verdict"], r["trace"]
        checked = ", ".join(x["name"] for x in v["checks"] if x["status"] == "pass")
        reason = "; ".join(v["issues"]) or "All implemented checks passed."
        events = trace.get("events") or []
        lines.append(f"| {clean_md(v['case_id'])} | {v['status']} | {clean_md(reason)} Checks: {clean_md(checked)}. Tool events: {len(events)}. |")
    (report_dir / "evaluation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    usage = [
        "# Token usage and cost", "",
        f"Run: {name}. Requests: {len(results)}.", "",
        "The submitted runtime uses local deterministic Python and SQLite tools, with no LLM inference calls. Model assistance during development is separate from runtime usage.", "",
        "| Provider / model | Calls | Input tokens | Output tokens | Estimated cost (USD) |",
        "| --- | ---: | ---: | ---: | ---: |",
        "| None (local deterministic runtime) | 0 | 0 | 0 | $0.00 |",
        "| Total | 0 | 0 | 0 | $0.00 |", "",
        "Average per request: 0 input, 0 output, 0 total tokens; $0.00.",
    ]
    (report_dir / "usage_report.md").write_text("\n".join(usage) + "\n", encoding="utf-8")
    return verdicts

def sample_agreement(dataset_dir: Path, results: list[dict]) -> tuple[int, int]:
    expected = {r["case_id"]: r for r in read_requests(dataset_dir / "sample_output.csv")}
    def fingerprint(rows):
        return sorted((p["ad_variant_id"], p["scope"]["scope_id"], Decimal(str(p["allocation_usd"]))) for p in rows)
    same, total = 0, 0
    for r in results:
        p = r["plan"]
        if p["case_id"] not in expected:
            continue
        e = expected[p["case_id"]]
        total += 1
        if fingerprint(p["allocations"]) == fingerprint(json.loads(e["allocations_json"])) and Decimal(str(p["unallocated_budget_usd"])) == Decimal(e["unallocated_budget_usd"]):
            same += 1
        else:
            print(f"  sample differs: {p['case_id']} candidate={fingerprint(p['allocations'])} worked={fingerprint(json.loads(e['allocations_json']))}", file=sys.stderr)
    return same, total

def serve(dataset: Path, host: str, port: int):
    samples = read_requests(dataset / "sample_marketing_requests.csv")
    scored = read_requests(dataset / "marketing_requests.csv")
    by_id = {r["case_id"]: r for r in samples + scored}
    sample_ids = {r["case_id"] for r in samples}
    summaries = [
        {**{k: req.get(k) for k in ("case_id", "campaign_id", "question", "as_of", "budget_usd", "objective")},
         "sample": req["case_id"] in sample_ids}
        for req in samples + scored
    ]

    @lru_cache(maxsize=64)
    def case(case_id: str) -> dict:
        return solve(by_id[case_id], dataset)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(CODE / "ui"), **kwargs)

        def send_json(self, result, status=200):
            body = json_text(result).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/api/cases":
                self.send_json({"cases": summaries, "default_case": "case_636"})
                return
            if url.path == "/api/evaluator-lab":
                donor = "case_636"
                if not {BASELINE, donor}.issubset(sample_ids):
                    self.send_json({"error": "Worked demo cases unavailable."}, 404)
                    return
                args = parse_qs(url.query, keep_blank_values=True)
                selected = args.get("scenario")
                if selected is None:
                    self.send_json({"case_id": BASELINE, "scenarios": SCENARIOS})
                    return
                if len(selected) != 1 or selected[0] not in {item["id"] for item in SCENARIOS}:
                    self.send_json({"error": "Unknown evaluator challenge."}, 400)
                    return
                try:
                    result = run_scenario(case(BASELINE), case(donor), selected[0], dataset)
                except (IndexError, KeyError, StopIteration, ValueError):
                    self.send_json({"error": "Worked examples no longer meet the demo assumptions."}, 409)
                    return
                self.send_json(result)
                return
            if url.path == "/api/case":
                key = parse_qs(url.query).get("case_id", [""])[0]
                if key not in by_id:
                    self.send_json({"error": "Unknown campaign request."}, 404)
                else:
                    try:
                        self.send_json(case(key))
                    except Exception as exc:
                        print(f"[replay] {key}: {exc}", file=sys.stderr)
                        self.send_json({"error": "The local solver could not run this request."}, 500)
                return
            if url.path in {"/", "/index.html", "/styles.css", "/style.css", "/app.js", "/favicon.svg"}:
                super().do_GET()
            else:
                self.send_error(404)

    with ThreadingHTTPServer((host, port), Handler) as server:
        print(f"Next Dollar · http://{host}:{port}", flush=True)
        server.serve_forever()

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "dataset")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--reports", type=Path, default=None)
    parser.add_argument("--samples", action="store_true")
    parser.add_argument("--case", action="append", metavar="CASE_ID")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8784)
    args = parser.parse_args(argv)
    if args.serve:
        serve(args.dataset.resolve(), args.host, args.port)
        return 0
    kind = "samples" if args.samples else "scored"
    cases = read_requests(args.dataset / ("sample_marketing_requests.csv" if args.samples else "marketing_requests.csv"))
    if args.case:
        ids = set(args.case)
        cases = [r for r in cases if r["case_id"] in ids]
        if len(cases) != len(ids):
            parser.error("One or more case IDs weren't found in the selected input.")
        kind += " subset"
    elif len(cases) != (37 if args.samples else 500):
        parser.error(f"Unexpected number of cases in {kind}: {len(cases)}.")
    if len(set(r["case_id"] for r in cases)) != len(cases):
        parser.error("Request file contains duplicate case IDs.")
    results = [solve(r, args.dataset.resolve()) for r in cases]
    output = args.output or ROOT / ("sample_output.generated.csv" if args.samples else "subset_output.generated.csv" if args.case else "output.csv")
    report_dir = args.reports or (ROOT / ".next-dollar" / kind.replace(" ", "-") if args.samples or args.case else CODE / "evaluation")
    write_output(output, results)
    verdicts = reports(report_dir, results, kind)
    print(f"{kind}: {len(results)} rows → {output}. Verifier: {dict(verdicts)}.")
    if args.samples:
        exact, total = sample_agreement(args.dataset, results)
        print(f"Exact allocation/hold agreement with worked samples: {exact}/{total}.")
    return 1 if verdicts["fail"] else 0

if __name__ == "__main__":
    raise SystemExit(main())
