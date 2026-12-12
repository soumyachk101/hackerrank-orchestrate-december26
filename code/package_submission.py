"""Build the three local upload artifacts after a successful, unedited scored run."""
from __future__ import annotations
import argparse
import csv
import json
import re
from pathlib import Path
from decimal import Decimal
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent.parent
CODE = ROOT / "code"
IGNORED_DIRS = {"__pycache__", ".venv", "node_modules", ".git", ".pytest_cache", ".mypy_cache", "dataset"}
SECRET_MARKERS = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-(?:proj-|live-)?[A-Za-z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{35,}|AKIA[A-Z0-9]{16})\b")
HEADER_SIZE = 8

def require_safe(path: Path):
    if path.name.startswith(".env") and path.name != ".env.example":
        raise ValueError(f"Refusing to package environment configuration: {path.name}")
    if path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
        raise ValueError(f"Refusing to package a credential file: {path.name}")
    if path.suffix.lower() in {".txt", ".md", ".py", ".json", ".jsonl", ".env", ".example"} and SECRET_MARKERS.search(path.read_text(encoding="utf-8", errors="replace")):
        raise ValueError(f"Possible credential in {path.name}. Review the staged copy manually.")

def write_zip(destination: Path, members):
    if destination.exists():
        raise FileExistsError(f"Move the existing archive aside first: {destination.name}")
    try:
        with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for path, name in members:
                require_safe(path)
                archive.write(path, name)
        with ZipFile(destination) as archive:
            if archive.testzip() is not None:
                raise ValueError(f"ZIP integrity error: {destination.name}")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise

def ids(path: Path):
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        return reader.fieldnames, [row["case_id"] for row in reader]

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trace-dir", type=Path, required=True, help="Directory of sanitized, challenge-only coding-session exports.")
    opts = p.parse_args(argv)
    out = ROOT / "output.csv"
    headers, actual = ids(out)
    _, expected = ids(ROOT / "dataset" / "marketing_requests.csv")
    expected_header = (ROOT / "dataset" / "output.csv").read_text(encoding="utf-8").splitlines()[0].split(",")
    if headers != expected_header or len(headers) != HEADER_SIZE or len(actual) != 500 or set(actual) != set(expected):
        raise ValueError("Generated output does not match the official CSV contract.")
    trace_run = CODE / "evaluation" / "scored_agent_traces.jsonl"
    with trace_run.open(encoding="utf-8") as f:
        trace_records = [json.loads(line) for line in f if line.strip()]
    if len(trace_records) != 500 or [r["request"]["case_id"] for r in trace_records] != actual:
        raise ValueError("Scored agent traces and CSV do not describe the same run.")
    with out.open(encoding="utf-8", newline="") as f:
        for row, result in zip(csv.DictReader(f), trace_records, strict=True):
            plan = result["plan"]
            if result["verdict"]["status"] == "fail":
                raise ValueError(f"Evaluator failure in {row['case_id']}.")
            for key in headers:
                if not key.endswith("_json"):
                    continue
                parsed = json.loads(row[key])
                if (not isinstance(parsed, list) or not all(isinstance(x, dict) for x in parsed)
                        or parsed != plan[key[:-5]] or "\n" in row[key] or "\r" in row[key]):
                    raise ValueError(f"Invalid or mismatched {key} in {row['case_id']}.")
            if (Decimal(row["unallocated_budget_usd"]) != Decimal(str(plan["unallocated_budget_usd"]))
                    or row["rationale"] != plan["rationale"]):
                raise ValueError(f"CSV and trace decision diverge for {row['case_id']}.")
    evaluation = CODE / "evaluation"
    if not (evaluation / "usage_report.md").is_file():
        raise ValueError("Missing evaluation/usage_report.md.")
    verdict_rows = (evaluation / "evaluation.md").read_text(encoding="utf-8").splitlines()
    verdict_by_case = [line.split("|")[1].strip() for line in verdict_rows if line.startswith("| case_")]
    if verdict_by_case != actual:
        raise ValueError("Evaluator report must list each scored case from this run, in order.")

    log = ROOT / "log.txt"
    if not log.is_file() or "SESSION START" not in log.read_text(encoding="utf-8"):
        raise ValueError("Missing development log. Do not fabricate a transcript.")
    trace_dir = opts.trace_dir.resolve()
    if not trace_dir.is_dir():
        raise ValueError("Provide the challenge-only coding trace exports first.")
    traces = [
        (f, f"agent-trace/{f.relative_to(trace_dir).as_posix()}")
        for f in sorted(trace_dir.rglob("*"))
        if f.is_file() and not f.is_symlink()
    ]
    if not traces:
        raise ValueError("No trace exports found. See agent_trace_instructions.md for the documented fallback.")
    ignored_suffixes = {".zip", ".pyc", ".log", ".sqlite", ".db"}
    code_members = [
        (f, f.relative_to(CODE).as_posix())
        for f in sorted(CODE.rglob("*"))
        if f.is_file() and not f.is_symlink() and not set(f.relative_to(CODE).parts) & IGNORED_DIRS
        and f.suffix.lower() not in ignored_suffixes and f.name != "output.csv"
    ]
    all_targets = [ROOT / "code.zip", ROOT / "agent-trace.zip", ROOT / "chat_transcript.zip"]
    if any(f.exists() for f in all_targets):
        raise ValueError("Move any previous submission archives aside before creating fresh ones.")
    published = []
    try:
        for destination, members in (
            (all_targets[0], code_members),
            (all_targets[1], traces),
            (all_targets[2], [(log, "log.txt"), (all_targets[1], "agent-trace.zip")]),
        ):
            write_zip(destination, members)
            published.append(destination)
    except BaseException:
        for destination in published:
            destination.unlink(missing_ok=True)
        raise
    print("Verified archive integrity and output coverage. Review code.zip, output.csv and chat_transcript.zip before uploading.")

if __name__ == "__main__":
    main()
