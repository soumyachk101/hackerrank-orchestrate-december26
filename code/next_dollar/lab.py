"""Isolated evaluator demonstration using copies of the worked Starbucks plan."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from .evaluator import evaluate

BASELINE = "case_01"
SCENARIOS = (
    {"id": "budget", "label": "Overspend by $1",
     "hint": "Increase the first allocation without touching the held balance."},
    {"id": "scope", "label": "Use a foreign scope",
     "hint": "Move a funded ad to a real scope from another request."},
    {"id": "pending", "label": "Change pending to zero",
     "hint": "Insert a measured-looking zero even though the report has not arrived."},
)


def run_scenario(baseline: dict, foreign_case: dict, scenario: str, dataset_dir: Path) -> dict:
    plan = deepcopy(baseline["plan"])
    trace = baseline["trace"]
    request = baseline["request"]
    if scenario == "budget":
        first = plan["allocations"][0]
        before = first["allocation_usd"]
        after = float(Decimal(str(before)) + 1)
        first["allocation_usd"] = after
        field = "allocations[0].allocation_usd"
        context = first["ad_variant_id"] + " / " + first["scope"]["scope_id"]
    elif scenario == "scope":
        first = plan["allocations"][0]
        before = first["scope"]["scope_id"]
        after = foreign_case["plan"]["allocations"][0]["scope"]["scope_id"]
        first["scope"]["scope_id"] = after
        field = "allocations[0].scope.scope_id"
        context = first["ad_variant_id"] + " / " + foreign_case["request"]["case_id"]
    elif scenario == "pending":
        idx, item = next((i, item) for i, item in enumerate(plan["decision_metrics"])
                         if item["secondary"]["status"] == "pending" and item["secondary"]["value"] is None)
        before, after = item["secondary"]["value"], 0
        item["secondary"]["value"] = after
        field = f"decision_metrics[{idx}].secondary.value"
        context = item["ad_variant_id"] + " / " + item["scope"]["scope_id"]
    else:
        raise ValueError("Unknown evaluator challenge.")
    return {
        "case_id": request["case_id"],
        "scenario": scenario,
        "baseline": baseline["verdict"]["status"],
        "mutation": {"field": field, "context": context, "before": before, "after": after},
        "verdict": evaluate(request, plan, trace, dataset_dir),
    }
