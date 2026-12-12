"""Audit recommendation rows independently using the original, read-only tables."""
from __future__ import annotations

import re
from contextlib import closing
import sqlite3
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
LIST_FIELDS = ("allocations", "decision_metrics", "creative_recommendations", "comparisons", "evidence_refs")
TABLES = {
    "ads": "ad_id", "case_scopes": "scope_id", "delivery_report": "delivery_id",
    "outcome_reports": "report_id", "secondary_reports": "report_id", "ad_limits": "limit_id",
    "ab_tests": None, "video_segment_metrics": "segment_report_id",
}

def decimal(value: Any) -> Decimal | None:
    try:
        if isinstance(value, bool) or value is None or value == "":
            return None
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None

def iso_day(value: Any) -> str | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date().isoformat()
    except (ValueError, TypeError):
        return None

def late(value: Any, cutoff: str) -> bool:
    day = iso_day(value)
    return day is not None and day > cutoff

def scope_id(item: dict) -> str:
    scope = item.get("scope")
    return str(scope.get("scope_id") or "") if isinstance(scope, dict) else ""

@lru_cache(maxsize=4)
def inventory(dataset_dir: Path):
    """Cache only dataset records; never consult sample answers for scoring."""
    by_table: dict[str, list[dict]] = {}
    refs: dict[str, tuple[str, dict]] = {}
    for table, key in TABLES.items():
        file = dataset_dir / f"{table}.sqlite"
        with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            names = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall()
            for item in names:
                name = item["name"]
                if not name.replace("_", "").isalnum():
                    continue
                rows = [dict(row) for row in db.execute(f'SELECT * FROM "{name}"')]
                by_table[name] = rows
                for row in rows:
                    for col, value in row.items():
                        if value is not None and (col == key or col in {"comparison_id", "test_id", "arm_id", "segment_id", "report_id"}):
                            refs.setdefault(str(value), (name, row))
    scopes = {x["scope_id"]: x for x in by_table.get("case_scopes", [])}
    ads = {x["ad_id"]: x for x in by_table.get("ads", [])}
    limits: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in by_table.get("ad_limits", []):
        limits[row["scope_id"], row["ad_id"]].append(row)
    deliveries, outcomes, audits, comparisons = (defaultdict(list) for _ in range(4))
    for row in by_table["delivery_report"]:
        deliveries[row["scope_id"], row["ad_id"]].append(row)
    for row in by_table["outcome_reports"]:
        if row["stage"] == "outcome":
            outcomes[row["delivery_id"], row["event"]].append(row)
    for row in by_table["secondary_reports"]:
        audits[row["delivery_id"], row["metric"]].append(row)
    for row in by_table["ab_tests"]:
        comparisons[row["comparison_id"]].append(row)
    return scopes, ads, limits, refs, deliveries, outcomes, audits, comparisons


def latest_snapshot(rows, cutoff):
    return max((r for r in rows if r["reported_on"] <= cutoff),
               key=lambda r: (r["reported_on"], r["report_id"]), default={})


def check_receipts(request, row, pair, cutoff, history, outcomes, audits, errors):
    """Reconstruct the historical counts without calling the allocator or reading its totals."""
    sid, aid = pair
    label = f"{aid}/{sid}"
    dates = [r for r in history.get(pair, ()) if r["delivery_date"] <= cutoff]
    if not dates:
        errors.append(f"{label}: no delivery evidence at cutoff.")
        return
    text = request["question"].lower()
    signed = "signed seven-day reconciliation" in text
    results, checks = [], []
    for delivery in dates:
        did = delivery["delivery_id"]
        reports = outcomes.get((did, request["success_event"]), ())
        if signed:
            reports = [r for r in reports if "signed seven-day reconciliation" in
                       (r["measurement_definition"] or "").lower()]
        results.append(latest_snapshot(reports, cutoff))
        checks.append(latest_snapshot(audits.get((did, request["secondary_metric"]), ()), cutoff))
    primary, secondary = row.get("primary"), row.get("secondary")
    if not isinstance(primary, dict) or not isinstance(secondary, dict):
        return
    if primary.get("status") == "confirmed":
        if any(r.get("count") is None for r in results):
            errors.append(f"{label}: primary marked confirmed without settled outcomes.")
        else:
            count = sum(r["count"] for r in results)
            cost = sum(Decimal(str(r["spend_usd"])) for r in dates)
            if "qualifying_outcomes" in row and decimal(row["qualifying_outcomes"]) != count:
                errors.append(f"{label}: qualifying count differs from eligible reports.")
            if "spend_usd" in row and decimal(row["spend_usd"]) != cost:
                errors.append(f"{label}: historical spend differs from delivered spend.")
            if request["objective"] == "cost_per_outcome":
                if not count or decimal(primary.get("value")) != (cost / count).quantize(Decimal(".01")):
                    errors.append(f"{label}: cost per outcome does not match as-of spend and outcomes.")
            if request["objective"] == "max_confirmed_outcomes" and decimal(primary.get("value")) != count:
                errors.append(f"{label}: primary count disagrees with confirmed outcomes.")
    if secondary.get("status") == "confirmed":
        if any(r.get("numerator") is None or r.get("denominator") is None for r in checks):
            errors.append(f"{label}: secondary marked confirmed without complete audit counts.")
            return
        n, d = sum(r["numerator"] for r in checks), sum(r["denominator"] for r in checks)
        if not d or decimal(secondary.get("value")) != (Decimal(100*n) / d).quantize(Decimal(".01")):
            errors.append(f"{label}: secondary percentage differs from the as-of reports.")
        if any(k in secondary and decimal(secondary[k]) != val for k, val in
               (("numerator", n), ("denominator", d))):
            errors.append(f"{label}: secondary counts differ from the as-of reports.")
        bound = decimal(request.get("secondary_limit_pct"))
        if d and bound is not None:
            passes = 100*n <= bound*d if request["secondary_operator"] == "<=" else 100*n >= bound*d
            if secondary.get("meets_limit") is not passes:
                errors.append(f"{label}: comparator must use unrounded audit counts.")
    if secondary.get("status") != "projected" or "combined projected" in text:
        return
    cohort = re.search(r"fixed (\d+)-checkout cohort: (\d+) have been adjudicated", text)
    handoff = re.search(r"handoff records (\d+) misroutes? among the (\d+) adjudicated", text)
    if not (cohort and handoff and "worst-case" in text and "at most one misroute" in text
            and request["secondary_metric"] == "live_mode_misrouting_rate"
            and cohort[2] == handoff[2] and all(r.get("denominator") is not None for r in checks)
            and any(r.get("numerator") is None and r.get("settles_on") for r in checks)):
        errors.append(f"{label}: unsupported secondary projection.")
        return
    size, settled, observed = int(cohort[1]), int(cohort[2]), int(handoff[1])
    remaining = size - settled
    bound = decimal(request["secondary_limit_pct"])
    if not size or sum(r["denominator"] for r in checks) != size or bound is None:
        errors.append(f"{label}: the routing cohort does not match the pending audit.")
        return
    worst = observed + remaining
    expected = {"numerator": worst, "denominator": size, "unresolved": remaining,
                "best_case_pct": Decimal(100 * observed) / size, "worst_case_pct": Decimal(100 * worst) / size,
                "max_additional_misroutes": max(0, min(remaining, int(bound * size // 100) - observed))}
    if any(decimal(secondary.get(k)) != v for k, v in expected.items()):
        errors.append(f"{label}: projected routing result is not the signed worst-case bound.")


def evaluate(request: dict, plan: dict, trace: dict, dataset_dir: Path) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    checks: list[dict] = []
    key = request.get("case_id", "")
    cutoff = iso_day(request.get("as_of"))
    budget = decimal(request.get("budget_usd"))
    scopes, ads, limits, refs, history, outcomes, audits, comparisons = inventory(dataset_dir.resolve())
    if not cutoff or budget is None or budget < 0:
        return {"case_id": key, "status": "fail", "issues": ["Invalid request cutoff or budget."], "checks": []}
    if plan.get("case_id") != key:
        errors.append("Output case ID differs from the request.")
    for field in LIST_FIELDS:
        if not isinstance(plan.get(field), list) or any(not isinstance(row, dict) for row in plan.get(field, [])):
            errors.append(f"{field} must be an array of objects.")
    if not isinstance(plan.get("rationale"), str) or not plan["rationale"].strip():
        errors.append("Missing decision rationale.")
    if errors:
        return {"case_id": key, "status": "fail", "issues": errors, "checks": []}
    checks.append({"name": "output contract", "status": "pass"})

    start = len(errors)
    spend_by_scope: dict[str, Decimal] = defaultdict(Decimal)
    spend_by_ad: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    metrics = {(str(row.get("ad_variant_id")), scope_id(row)): row for row in plan["decision_metrics"]}
    constraints = trace.get("constraints") if isinstance(trace.get("constraints"), dict) else {}
    account_guardrail = constraints.get("account_guardrail") if isinstance(constraints.get("account_guardrail"), dict) else {}
    wording = request.get("question", "").lower()
    account_scope = "combined projected" in wording
    market_cap = re.search(r"(\d+)% uninstall cap in every funded market", wording)
    if constraints.get("secondary_scope", "account" if account_scope else "placement") != (
            "account" if account_scope else "placement"):
        errors.append("Secondary scope differs from the client request.")
    pooled: list[tuple[Decimal, Decimal]] = []
    for row in plan["allocations"]:
        ad_id, sid = str(row.get("ad_variant_id")), scope_id(row)
        spend = decimal(row.get("allocation_usd"))
        if spend is None or spend <= 0 or spend != spend.quantize(Decimal("0.01")):
            errors.append(f"{ad_id}/{sid}: allocation must be positive USD cents.")
            continue
        if (sid, ad_id) in spend_by_ad:
            errors.append(f"{ad_id}/{sid}: duplicate allocation.")
        spend_by_scope[sid] += spend
        spend_by_ad[sid, ad_id] += spend
        scope, ad = scopes.get(sid), ads.get(ad_id)
        if not scope or scope.get("case_id") != key or scope.get("eligible") != 1:
            errors.append(f"{ad_id}/{sid}: scope is not eligible for this request.")
        if not ad or ad.get("ad_source") != "campaign" or ad.get("campaign_id") != request.get("campaign_id"):
            errors.append(f"{ad_id}/{sid}: ad is not from this client campaign.")
        metric = metrics.get((ad_id, sid), {})
        primary, secondary = metric.get("primary", {}), metric.get("secondary", {})
        if not isinstance(primary, dict) or primary.get("status") not in {"confirmed", "projected"} or decimal(primary.get("value")) is None:
            errors.append(f"{ad_id}/{sid}: no usable primary value for funded spend.")
        if account_scope and isinstance(secondary, dict):
            numerator = decimal(secondary.get("numerator"))
            denominator = decimal(secondary.get("denominator"))
            if (secondary.get("status") == "projected" and numerator is not None and
                    denominator is not None and denominator > 0 and 0 <= numerator <= denominator):
                pooled.append((numerator, denominator))
                if market_cap and 100 * numerator > int(market_cap[1]) * denominator:
                    errors.append(f"{ad_id}/{sid}: projected rate exceeds the additional market cap.")
            else:
                errors.append(f"{ad_id}/{sid}: account booking requires projected audit counts.")
            if decimal(metric.get("booking_price_usd")) != spend:
                errors.append(f"{ad_id}/{sid}: fixed booking cannot be prorated.")
        elif not isinstance(secondary, dict) or secondary.get("meets_limit") is not True:
            errors.append(f"{ad_id}/{sid}: funded without evidence that the secondary limit passes.")
        elif secondary.get("status") not in {"confirmed", "projected"}:
            errors.append(f"{ad_id}/{sid}: funded on a non-final secondary metric.")
    if account_scope and spend_by_ad:
        target = decimal(request.get("secondary_limit_pct"))
        op = request.get("secondary_operator")
        n = sum((x[0] for x in pooled), Decimal(0))
        d = sum((x[1] for x in pooled), Decimal(0))
        if len(pooled) != len(spend_by_ad) or target is None or d <= 0 or op not in {"<=", ">="}:
            errors.append("Account-wide spend lacks auditable secondary metric counts.")
        elif (100*n > target*d if op == "<=" else 100*n < target*d):
            errors.append("Pooled account-wide secondary metric exceeds its limit.")
        if account_guardrail and (decimal(account_guardrail.get("numerator")),
                                  decimal(account_guardrail.get("denominator"))) != (n, d):
            errors.append("Trace account counts do not match the funded placements.")
    pair_match = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", wording)
    if pair_match:
        applicable = [(day, Decimal(amount)) for day, amount in re.findall(
            r"shared cap published and effective on ([\d-]+) (?:was|is) \$(\d+(?:\.\d+)?)", wording)
            if day <= cutoff]
        shared_limit = max(applicable)[1] if applicable else Decimal(0)
        if sum(v for (_, ad), v in spend_by_ad.items() if ad in pair_match.groups()) > shared_limit:
            errors.append("Combined spending exceeds the applicable shared cap.")
    total = sum(spend_by_ad.values(), Decimal(0))
    held = decimal(plan.get("unallocated_budget_usd"))
    if held is None or held < 0 or total + held != budget:
        errors.append("Allocated and unallocated dollars do not exactly reconcile to the request budget.")
    for sid, spend in spend_by_scope.items():
        cap = decimal(scopes.get(sid, {}).get("max_spend_usd"))
        if cap is not None and spend > cap:
            errors.append(f"{sid}: scope cap exceeded.")
    for pair, spend in spend_by_ad.items():
        rows = [row for row in limits.get(pair, []) if not late(row.get("reported_on"), cutoff) and not late(row.get("effective_on"), cutoff)]
        if rows:
            latest = max(rows, key=lambda x: (x.get("effective_on") or "", x.get("reported_on") or "", x.get("limit_id") or ""))
            cap = decimal(latest.get("max_spend_usd"))
            if cap is not None and spend > cap:
                errors.append(f"{pair[1]}/{pair[0]}: signed ad cap exceeded.")
            capacity = decimal(latest.get("remaining_capacity"))
            if capacity is not None:
                allocation = next((x for x in plan["allocations"] if scope_id(x) == pair[0] and x.get("ad_variant_id") == pair[1]), {})
                projected = decimal(allocation.get("expected_outcomes") or allocation.get("projected_outcomes"))
                if capacity == 0 or (projected is not None and projected > capacity):
                    errors.append(f"{pair[1]}/{pair[0]}: forecast exceeds remaining ad capacity.")
    checks.append({"name": "budget, eligibility, and caps", "status": "pass" if len(errors) == start else "fail"})

    start = len(errors)
    rule_limit = decimal(request.get("secondary_limit_pct"))
    rule_op = request.get("secondary_operator")
    for (ad_id, sid), row in metrics.items():
        check_receipts(request, row, (sid, ad_id), cutoff, history, outcomes, audits, errors)
        for name in ("primary", "secondary"):
            m = row.get(name)
            if not isinstance(m, dict) or m.get("status") not in STATUSES:
                errors.append(f"{ad_id}/{sid}: invalid {name} metric status.")
                continue
            v = decimal(m.get("value"))
            if m.get("name") != request["objective" if name == "primary" else "secondary_metric"]:
                errors.append(f"{ad_id}/{sid}: {name} metric differs from the requested metric.")
            if m["status"] in {"confirmed", "projected"} and v is None:
                errors.append(f"{ad_id}/{sid}: missing numeric {name} value.")
            if m["status"] in {"pending", "unavailable"} and m.get("value") is not None:
                errors.append(f"{ad_id}/{sid}: unknown {name} must be null, not numeric zero.")
            if name == "secondary" and rule_limit is not None:
                if m.get("operator") != rule_op or decimal(m.get("limit")) != rule_limit:
                    errors.append(f"{ad_id}/{sid}: secondary rule differs from the client request.")
                if v is not None and rule_op in {"<=", ">="} and m.get("meets_limit") is not None:
                    complies = v <= rule_limit if rule_op == "<=" else v >= rule_limit
                    # A displayed metric can be rounded. Don't reverse a pass/fail at the displayed boundary.
                    if m["meets_limit"] != complies and v != rule_limit:
                        errors.append(f"{ad_id}/{sid}: secondary limit verdict disagrees with its reported value.")
    for (ad_id, sid), row in metrics.items():
        m = row.get("secondary")
        if not isinstance(m, dict) or m.get("unit") != "percent" or m.get("status") not in {"confirmed", "projected"}:
            continue
        n, d, observed = (decimal(m.get(f)) for f in ("numerator", "denominator", "value"))
        if n is not None and d is not None and observed is not None and d > 0:
            if abs(observed - 100 * n / d) > Decimal("0.005"):
                errors.append(f"{ad_id}/{sid}: secondary percentage does not match its underlying counts.")
    checks.append({"name": "metric states and secondary comparator", "status": "pass" if len(errors) == start else "fail"})

    start = len(errors)
    if plan["allocations"] and not plan["evidence_refs"]:
        errors.append("Funded placements have no evidence references.")
    for item in plan["evidence_refs"]:
        sid = str(item.get("source_id") or "")
        if sid in {key, request.get("campaign_id")}:
            continue
        match = refs.get(sid)
        if match is None:
            if sid.startswith(("dataset/", "media/", "campaign_", "brief_", "creative_", "campaign-brief_")):
                continue
            errors.append(f"Evidence ID {sid or '(missing)'} does not resolve in the provided records.")
            continue
        table, row = match
        delivery = refs.get(row.get("delivery_id"), (None, {}))[1]
        owner = scopes.get(row.get("scope_id") or delivery.get("scope_id"), {}).get("case_id")
        # Peer records have no request-specific case. Never treat another client's
        # scoped historical row as a result for this request.
        if owner and owner != key:
            errors.append(f"Evidence ID {sid} belongs to a different case.")
        if table == "ads" and row.get("ad_source") == "campaign" and row.get("campaign_id") != request.get("campaign_id"):
            errors.append(f"Evidence ID {sid} is from a different client campaign.")
        if any(late(row.get(field), cutoff) for field in ("reported_on", "published_on", "effective_on", "delivery_date", "completed_on")):
            errors.append(f"Evidence ID {sid} was not available at the request cutoff.")
    funding_receipts = set()
    for candidate in trace.get("candidates", []):
        if not isinstance(candidate, dict):
            continue
        sid, ad_id = str(candidate.get("scope_id") or ""), str(candidate.get("ad_id") or "")
        deliveries = set(candidate.get("delivery_ids") or [])
        if (sid, ad_id) in spend_by_ad:
            funding_receipts.add((sid, ad_id))
            if not deliveries or not candidate.get("outcome_report_ids") or not candidate.get("secondary_report_ids"):
                errors.append(f"{ad_id}/{sid}: funded placement is missing its supporting reports.")
        for did in deliveries:
            source = refs.get(str(did))
            record = source[1] if source else {}
            if record.get("scope_id") != sid or record.get("ad_id") != ad_id:
                errors.append(f"{ad_id}/{sid}: trace delivery {did} belongs to a different placement.")
            elif late(record.get("delivery_date"), cutoff):
                errors.append(f"{ad_id}/{sid}: trace used a post-cutoff delivery {did}.")
        for field in ("outcome_report_ids", "secondary_report_ids"):
            for rid in candidate.get(field) or []:
                source = refs.get(str(rid))
                record = source[1] if source else {}
                if not source or record.get("delivery_id") not in deliveries:
                    errors.append(f"{ad_id}/{sid}: trace report {rid} is outside its deliveries.")
                elif (field == "outcome_report_ids" and
                      (record.get("stage") != "outcome" or record.get("event") != request["success_event"])):
                    errors.append(f"{ad_id}/{sid}: trace report {rid} is not the qualifying outcome.")
                elif field == "secondary_report_ids" and source[0] != "secondary_reports":
                    errors.append(f"{ad_id}/{sid}: trace report {rid} is not a secondary audit.")
                elif late(record.get("reported_on"), cutoff):
                    errors.append(f"{ad_id}/{sid}: trace used a post-cutoff snapshot {rid}.")
    if "candidates" in trace and set(spend_by_ad) - funding_receipts:
        errors.append("One or more funded placements are absent from the candidate trace.")
    if not trace.get("events"):
        warnings.append("No explicit tool events were recorded for this case.")
    checks.append({"name": "evidence IDs and as-of cutoff", "status": "pass" if len(errors) == start else "fail"})

    start = len(errors)
    questions = str(request.get("question", "")).lower()
    for comparison in plan["comparisons"]:
        status = comparison.get("status")
        arms = comparison.get("arms")
        if status not in {"analyzed", "proposed"} or not isinstance(arms, list) or len(arms) < 2:
            errors.append("A comparison needs a valid status and at least two named arms.")
            continue
        if any(not isinstance(comparison.get(k), list) for k in ("varied", "held_fixed")):
            errors.append("Comparison varied/held_fixed fields must be lists.")
        if status == "proposed":
            if comparison.get("comparison_id") is not None or not comparison.get("decision_rule"):
                errors.append("Proposed tests need a null comparison ID and a switch rule.")
            est = decimal(comparison.get("estimated_cost_usd"))
            available = decimal(comparison.get("available_for_test_usd"))
            per_arm = re.search(r"\$(\d+(?:\.\d+)?)(?: of media)?(?: per arm| for each arm|-per-arm)", questions)
            setup = re.search(r"\$(\d+(?:\.\d+)?) setup fee", questions)
            if per_arm:
                minimum = Decimal(per_arm[1]) * len(arms) + (Decimal(setup[1]) if setup else 0)
                if est is None or est < minimum:
                    errors.append("Proposed test cost omits required arm spend or setup fees.")
            if est is not None and (available is None or available != held or comparison.get("fits_budget") != (est <= available)):
                errors.append("Proposed test affordability must use the unallocated rollout budget.")
        elif not comparison.get("comparison_id") or not comparison.get("finding"):
            errors.append("Analyzed comparison needs its supplied comparison ID and a finding.")
        else:
            trial = comparisons.get(str(comparison["comparison_id"]), [])
            available_arms = {r["arm_id"] for r in trial if r["reported_on"] <= cutoff}
            for record in trial:
                delivery = refs.get(record["delivery_id"], (None, {}))[1]
                if scopes.get(delivery.get("scope_id"), {}).get("case_id") != key:
                    errors.append("Analyzed comparison belongs to a different request.")
                    break
                if record["reported_on"] > cutoff or late(delivery.get("delivery_date"), cutoff):
                    errors.append("Analyzed comparison was incomplete at cutoff.")
                    break
            if not trial or any(not isinstance(arm, str) for arm in arms) or set(arms) != available_arms:
                errors.append("Analyzed comparison arms do not match a published test at cutoff.")
    if any(term in questions for term in ("a/b", "hold fixed", "follow-up test", "test both")) and not plan["comparisons"]:
        warnings.append("Request appears to ask for a comparison; none was recorded.")
    if not plan["allocations"] and budget > 0:
        if not trace.get("candidates"):
            warnings.append("All money was held without a candidate-level trace to explain why.")
        elif any(isinstance(c, dict) and not c.get("blockers") for c in trace["candidates"]):
            warnings.append("A candidate had no recorded blocker, but all money was held; verify the optimization decision.")
    checks.append({"name": "comparison design and test funding", "status": "pass" if len(errors) == start else "fail"})
    return {"case_id": key, "status": "fail" if errors else "review" if warnings else "pass", "issues": errors + warnings, "checks": checks}
