# Next Dollar

Evidence-first budget decisions for HackerRank Orchestrate. Recommend an allocation, leave unsupported dollars unallocated, and show what new evidence could change the plan.

## Run from the repository root

Use Python 3.11 or newer. There are no third-party runtime dependencies and no keys to configure. Keep the supplied `dataset/` next to `code/`. The empty [runtime dependency manifest](requirements.txt) is included for the submission archive.

If you extracted `code.zip`, extract its contents into `code/` beside the supplied `dataset/`, then run the same commands from their parent directory.

```sh
# Check the worked examples without changing the submitted result
python3 code/main.py --samples

# Generate the official CSV and evaluation artifacts
python3 code/main.py

# Run an individual worked replay from the CLI
python3 code/main.py --samples --case case_636 --case case_637

# Open http://127.0.0.1:8784 for the decision room
python3 code/main.py --serve

# Run tests and independently recheck scored traces
PYTHONPATH=code python3 -m unittest discover -s code/tests -v
python3 code/evaluation/main.py
```

`code/main.py` exposes `solve(request, dataset_dir)` as a Python API. The HTTP server listens on localhost by default and provides read-only replay endpoints. The demo reads results from that same solver and never writes a campaign or triggers ad spending.

## How decisions are made

The agent loads the case request and campaign brief, joins scoped deliveries to the ad catalog, and selects eligible evidence at the request's `as_of` cutoff. The outcomes must match the requested event rather than engagement proxies. The allocator accounts for scope, ad and budget limits and keeps pending or unavailable metrics separate from measured zeros. Per-case tool events, evidence IDs and the reason a candidate was excluded go into the trace.

Completed comparisons use the provided arms and only credit an isolated creative element when the design supports it. Proposed tests state what to vary, what to hold fixed and what result would change the plan. Test estimates are separate from rollout spend.

An independent verifier reads the original dataset rather than trusting the planner's totals. It checks budget reconciliation, eligibility, caps, secondary rules, data cutoff, evidence references and test affordability. A review verdict is a question to inspect, not proof that a plan is wrong or that every qualitative claim was verified. The worked examples are test inputs; their expected outputs are never read during the scored run.

The implementation is local and deterministic. No LLM runtime calls are made and runtime token usage and model cost are zero. Free-text requirements and creative judgment are handled with evidence-linked rules; unusual requests can require human review. A reproducible run does not imply a perfect leaderboard score.

## Submission files

The scored run generates `output.csv`, plus the full trace and both reports under `code/evaluation/`. Do not edit individual CSV rows; update the solver and rerun. The sample run writes separate files.

Collect the sanitized, challenge-only development-session exports according to [agent_trace_instructions.md](../agent_trace_instructions.md). Preserve actual development history, and identify unavailable or omitted material in the append-only `log.txt`. No credentials or unrelated sessions belong in the exports.

```sh
python3 code/package_submission.py --trace-dir ./agent-trace
```

The packager writes `code.zip` and `chat_transcript.zip` alongside the generated `output.csv`. It validates the header, scored IDs, trace coverage, and archive integrity, but still review the files yourself before the [submission handoff](../SUBMISSION.md).

## Evaluator challenge

From the decision replay, choose **Open evaluator challenge**. Each of the three
scenarios makes one change to a fresh copy of worked case 01: overspend by $1,
move a funded ad to a different request’s scope, or turn a pending audit into
zero. The browser shows the original and changed values and the existing
evaluator’s actual findings. Nothing is saved and the scored run does not use
this demo.
