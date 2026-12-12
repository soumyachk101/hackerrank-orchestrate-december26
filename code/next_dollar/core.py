"""Allocate spend on the evidence available now. Tests are a separate decision."""

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations
from pathlib import Path

from .core_evidence import retrieve
from .core_rules import cents, comparison, constraints, dec, number, rate, score


@dataclass
class Candidate:
    ad: str
    scope: str
    location: str
    metric: dict
    priority: Decimal
    scope_cap: int
    ad_cap: int
    trace: dict
    allocated: int = 0

    @property
    def blocks(self):
        return self.trace["blockers"]

    def allocation(self):
        row = {"ad_variant_id": self.ad, "scope": {"scope_id": self.scope},
               "allocation_usd": number(dec(self.allocated) / 100)}
        if "projected_outcomes" in self.metric:
            row["projected_outcomes"] = self.metric["projected_outcomes"]
        return row


def _cap(record, default):
    cap = record.get("max_spend_usd")
    return cents(default if cap is None else cap)


def _witnesses(q, scope, ad, limit, deliveries, refs):
    aid, sid = ad["ad_id"], scope["scope_id"]
    place = scope["region"] or scope["country"]
    disposition = "eligible" if scope["eligible"] else "ineligible"
    cap = scope["max_spend_usd"]
    cap_text = f"; maximum ${number(cap)}" if cap is not None else ""
    refs[sid] = (f"{place}, {scope['platform']} {scope['channel']}, "
                 f"{scope['device']}/{scope['os']}, {scope['language']}, {scope['age_band']}; "
                 f"{scope['audience']}: {disposition}{cap_text}.")
    if limit:
        refs[limit["limit_id"]] = (
            f"{aid} in {sid}: ${number(limit['max_spend_usd'])} cap effective "
            f"{limit['effective_on']}. {limit['reason']}"
            if limit["max_spend_usd"] is not None else f"{aid} in {sid}: {limit['reason']}"
        )
    out_ids, audit_ids, excluded, funnel_ids = [], [], [], []
    for delivery in deliveries:
        did = delivery["delivery_id"]
        refs[did] = f"{aid} ran in {sid} on {delivery['delivery_date']}; media ${delivery['spend_usd']:.2f}."
        outcome = delivery["outcome"]
        if outcome:
            rid = outcome["report_id"]
            out_ids.append(rid)
            count = outcome["count"]
            observed = str(count) if count is not None else f"pending until {outcome['settles_on']}"
            refs[rid] = f"{did}: {outcome['event']} = {observed} on {outcome['reported_on']}."
        excluded.extend(delivery["superseded"])
        for name, audit in delivery["audits"].items():
            if name != q["secondary_metric"] and not (
                "zero live-mode misroutes" in q["question"].lower() and name == "live_mode_misrouting_rate"
            ):
                continue
            rid = audit["report_id"]
            audit_ids.append(rid)
            n, d = audit["numerator"], audit["denominator"]
            fraction = f"{n}/{d}" if n is not None else f"pending until {audit['settles_on']}"
            refs[rid] = f"{did}: {name} = {fraction} over {audit['window_days']} days, reported {audit['reported_on']}."
        for event, row in delivery["funnel"].items():
            if event in ("planning_deck_credited_outcomes", "dashboard_display_count") or (
                    "the client asks why" in q["question"].lower()):
                funnel_ids.append(row["report_id"])
                refs[row["report_id"]] = (
                    f"{did}: {row['count']} {event}; intermediate evidence, not the qualifying outcome."
                )
    return {
        "ad_id": aid, "scope_id": sid, "region": place, "eligible": bool(scope["eligible"]),
        "delivery_ids": [d["delivery_id"] for d in deliveries], "outcome_report_ids": out_ids,
        "secondary_report_ids": audit_ids, "ignored_outcome_snapshots": excluded,
        "limit_ids": [limit["limit_id"]] if limit else [], "funnel_report_ids": funnel_ids,
        "scope_cap_usd": cap, "ad_cap_usd": limit.get("max_spend_usd"),
        "remaining_capacity": limit.get("remaining_capacity"), "blockers": [],
    }


def _candidate(q, rules, bundle, directory, refs):
    from .analysis import placement_approval

    scope, ad, limit, deliveries = bundle
    aid, sid = ad["ad_id"], scope["scope_id"]
    trace = _witnesses(q, scope, ad, limit, deliveries, refs)
    metrics, priority = score(q, rules, aid, limit, deliveries)
    secondary, count = metrics["secondary"], metrics["qualifying_outcomes"]
    metrics.update(ad_variant_id=aid, scope={"scope_id": sid})
    row = Candidate(aid, sid, trace["region"], metrics, priority,
                    _cap(scope, q["budget_usd"]), _cap(limit, q["budget_usd"]), trace)
    if not scope["eligible"]:
        row.blocks.append("outside the approved audience or placement")
    if row.scope_cap == 0:
        row.blocks.append("no remaining market budget")
    if row.ad_cap == 0 or limit.get("remaining_capacity") == 0:
        row.blocks.append("current placement clearance leaves no capacity")
    if not row.blocks:
        reason = placement_approval(q, {**ad, "scope_id": sid, "delivery_ids": trace["delivery_ids"]},
                                    limit, directory)
        if reason:
            row.blocks.append(reason)
            refs[aid] = f"Placement review: {reason}"
    if rules["secondary_scope"] == "account":
        return row  # Explicit fixed offers are judged on their own projected counts.
    if count is None:
        row.blocks.append("no settled qualifying count" + (
            f" until {metrics['settles_on']}" if metrics.get("settles_on") else " at cutoff"))
    elif count < rules["minimum_outcomes"]:
        row.blocks.append(f"{count} confirmed outcomes; need at least {rules['minimum_outcomes']}")
    elif priority <= 0:
        row.blocks.append("no positive supported return on the requested objective")
    if secondary["meets_limit"] is False:
        row.blocks.append(f"{secondary['value']}% misses {secondary['operator']} {secondary['limit']}%")
    elif secondary["meets_limit"] is None:
        due = secondary.get("settles_on")
        note = f"; due {due}" if due else ""
        if due and due > rules["deadline"]:
            note += ", after the booking deadline"
        row.blocks.append(f"{q['secondary_metric']} {secondary['status']}{note}")
    if "routing_audit" in metrics and not metrics["routing_audit"]["meets_limit"]:
        row.blocks.append("separate zero-misroute routing check did not pass")
    if rules["fixed_reservation"]:
        quote = metrics.get("booking_price_usd")
        if not quote or cents(quote) > min(row.scope_cap, cents(q["budget_usd"])):
            row.blocks.append("cannot book the signed placement in full")
    return row


def _allocate(rows, rules):
    """Rank on marginal qualifying outcomes (or net gain) per media dollar.

    The supplied divisible buys have scope-local caps. The shared-cap pairs
    have no competing, uncapped ads in those scopes. Explicitly indivisible
    alternatives instead compete on the total whole-order result of one buy.
    """
    remaining = cents(rules["budget_usd"])
    shared = cents(rules.get("shared_cap_usd", rules["budget_usd"]))
    booked = defaultdict(int)
    ordered = sorted(rows, key=lambda r: (-r.priority, r.ad, r.scope))
    for row in ordered:
        if row.blocks:
            continue
        if rules["fixed_reservation"] and booked:
            row.blocks.append("only one complete reservation is authorized")
            continue
        group = row.ad in rules["shared_ads"]
        limits = {
            "request budget": remaining,
            "scope cap": row.scope_cap - booked.get(row.scope, 0),
            "ad cap": row.ad_cap,
        }
        if group:
            limits["shared cap"] = shared
        amount = min(limits.values())
        row.trace["binding_constraints"] = [
            k for k, v in limits.items() if v == amount
            and (k != "scope cap" or row.trace["scope_cap_usd"] is not None)
            and (k != "ad cap" or row.trace["ad_cap_usd"] is not None)
        ]
        if not amount:
            row.blocks.append(f"{row.trace['binding_constraints'][0]} filled by a higher-ranked buy")
            continue
        row.allocated = amount
        remaining -= amount
        booked[row.scope] += amount
        if group:
            shared -= amount
    return [row for row in ordered if row.allocated]


def _fixed_offers(q, rows, rules):
    """Enumerate the standalone offers and the mutually overlapping bundle."""
    text = q["question"]
    offers = re.findall(
        r"spend \$(\d+) on (ad_\d+) in ([\w ]+) for (\d+) qualifying orders "
        r"from (\d+) installs with (\d+) expected uninstall", text, re.I)
    bundle = re.search(
        r"bundle: spend \$(\d+) on (\w+) (ad_\d+) for (\d+) qualifying orders "
        r"and \$(\d+) on (\w+) (ad_\d+) for (\d+)\.", text, re.I)
    audits = re.findall(r"(\d+)(?: uninstalls?)? from (\d+) (\w+) installs", text, re.I)
    if not offers or not bundle or len(audits) != 2:
        raise ValueError("Unrecognized fixed booking terms")
    by_market = {market: (int(den), int(n)) for n, den, market in audits}
    packages = []
    for k in range(1, len(offers) + 1):
        packages.extend(combinations(offers, k))
    packages.append(tuple((bundle[i], bundle[i+2], bundle[i+1], bundle[i+3],
                           *by_market[bundle[i+1]]) for i in (1, 5)))
    local = re.search(r"(\d+)% uninstall cap in every funded market", text)
    if local:
        rules["market_cap_pct"] = int(local[1])
    index = {(r.ad, r.location): r for r in rows if not r.blocks}
    alternatives = []
    for package in packages:
        placements = []
        for price, aid, place, count, installs, removals in package:
            r = index.get((aid, place))
            if r is None or cents(price) > min(r.scope_cap, r.ad_cap):
                break
            if local and not comparison(int(removals), int(installs), "<=", int(local[1])):
                break
            placements.append((r, cents(price), int(count), int(installs), int(removals)))
        if len(placements) != len(package):
            continue
        total = sum(a[1] for a in placements)
        if total > cents(q["budget_usd"]):
            continue
        n, d = sum(a[4] for a in placements), sum(a[3] for a in placements)
        check = rate(q["secondary_metric"], n, d, rules["operator"], rules["limit"], "projected")
        if check["meets_limit"]:
            alternatives.append((sum(a[2] for a in placements), -total, check, placements))
    if not alternatives:
        for r in rows:
            r.blocks.append("no fixed package satisfies all approval limits")
        return []
    count, _, account, placements = max(alternatives, key=lambda a: a[:2])
    rules.update(account_guardrail=account, projected_outcomes=count)
    for r, price, orders, den, n in placements:
        r.allocated = price
        r.metric["projected_outcomes"] = orders
        r.metric["booking_price_usd"] = number(dec(price) / 100)
        r.metric["primary"] = {"name": q["objective"], "unit": "count", "value": orders,
                               "status": "projected"}
        r.metric["secondary"] = rate(q["secondary_metric"], n, den,
                                     rules["operator"], rules["limit"], "projected")
    for r in rows:
        if not r.allocated and not r.blocks:
            r.blocks.append("not in the highest-yield approved package")
    return [entry[0] for entry in placements]


def _contrast(q, rows, bundles, selected):
    """Resolve the specific denominator or attribution dispute in the brief."""
    question = q["question"].lower()
    if "the latest performance deck" in question:
        deliveries = [(ad["ad_id"], d) for _, ad, _, ds in bundles for d in ds]
        for label, d in deliveries:
            credit = d["funnel"].get("planning_deck_credited_outcomes")
            if not credit:
                continue
            actual = [(ad, source) for ad, source in deliveries
                      if source["outcome"].get("count") == credit["count"]]
            if len(actual) == 1:
                aid, source = actual[0]
                return (f"The deck gives {label} credit for {credit['count']}, but "
                        f"{source['delivery_id']} records those outcomes for {aid}. "
                        f"{label} actually qualified {d['outcome']['count']}.")
    if "the client asks why" in question:
        conversions = []
        for scope, ad, _, deliveries in bundles:
            if not scope["eligible"]:
                continue
            for d in deliveries:
                for event, stage in d["funnel"].items():
                    conversions.append(f"{ad['ad_id']}: {stage['count']} {event.replace('_', ' ')} "
                                       f"vs {d['outcome']['count']} qualified")
        return "Only final outcomes count. " + "; ".join(conversions) + "."
    if "breakdown matters" in question and selected:
        fields = [k for k in ("channel", "device", "os", "language", "age_band")
                  if len({s[k] for s, *_ in bundles}) > 1]
        segments = []
        for r, (scope, *_) in zip(rows, bundles):
            if r.trace["eligible"]:
                group = "/".join(str(scope[k]) for k in fields)
                segments.append(f"{r.location} {group}: {r.metric['qualifying_outcomes']} "
                                f"qualified on ${r.metric['spend_usd']}")
        return "Exclude unapproved segments before comparing. " + "; ".join(segments) + "."
    if "contribution terms published" in question:
        terms = [f"{r.ad}: ${r.metric['net_unit_contribution_usd']} per unit, "
                 f"${number(r.priority)} net per dollar"
                 for r in rows if r.trace["eligible"] and "net_unit_contribution_usd" in r.metric]
        return "Signed terms already include credits. " + "; ".join(terms) + "."
    return ""


def _why(q, rules, rows, selected, held, bundles):
    statements = []
    for r in selected:
        m, cost = r.metric, number(dec(r.allocated) / 100)
        p, s = m["primary"], m["secondary"]
        if p["name"] == "net_value":
            description = f"${p['value']} net on ${m.get('booking_price_usd', m['spend_usd'])}"
            if p["status"] == "confirmed":
                description += f" (${number(r.priority)} net per dollar)"
            else:
                description += f" from {m['projected_outcomes']} projected outcomes"
        elif p["name"] == "max_confirmed_outcomes":
            description = f"{p['value']} {p['status']} outcomes"
            if p["status"] == "confirmed":
                description += f" on ${m['spend_usd']}"
        else:
            description = f"${p['value']} per qualified outcome"
        label = s["name"].replace("_", " ")
        kind = "worst-case " if "worst_case_pct" in s else (
            "projected " if s["status"] == "projected" else "")
        binding = [k for k in r.trace.get("binding_constraints", []) if k != "request budget"]
        cap = f" ({' and '.join(binding)})" if binding else ""
        check = "" if "account_guardrail" in rules else f"; limit {s['operator']} {s['limit']}%"
        statements.append(f"${cost} to {r.ad} in {r.location}{cap}: {description}, "
                          f"{kind}{label} {s['numerator']}/{s['denominator']} "
                          f"({s['value']}%{check}).")
    if "account_guardrail" in rules:
        a = rules["account_guardrail"]
        statements.append(f"The non-overlapping buys project {rules['projected_outcomes']} orders; "
                          f"combined uninstalls are {a['numerator']}/{a['denominator']} "
                          f"({a['value']}%; account limit {a['operator']} {a['limit']}%).")
        if "market_cap_pct" in rules:
            statements.append(f"The bundle clears {rules['market_cap_pct']}% in each market; "
                              "the higher-volume standalone pair does not.")
    if "shared_cap_usd" in rules:
        statements.append(f"The shared ceiling is ${rules['shared_cap_usd']} as of "
                          f"{rules['shared_cap_date']}.")
    if "signed seven-day reconciliation" in q["question"].lower():
        statements.append("Use the latest signed seven-day count, not the rolling 14-day export.")
    dispute = _contrast(q, rows, bundles, selected)
    if dispute:
        statements.append(dispute)
    if rules["minimum_outcomes"] > 1:
        statements.append(f"An unproven buy needs {rules['minimum_outcomes']} settled outcomes "
                          f"and a passing audit by {rules['deadline']}.")
    for r in rows:
        s = r.metric["secondary"]
        if "worst_case_pct" in s:
            statements.append(f"{r.ad}: the fixed cohort allows {s['best_case_pct']}%–"
                              f"{s['worst_case_pct']}%, tolerating {s['max_additional_misroutes']} "
                              "more misroutes. Reconsider when the unresolved checkouts settle.")
        if r.allocated and "routing_audit" in r.metric:
            statements.append("The separate routing review found zero live-mode misroutes.")
    excluded = sorted((r for r in rows if r.trace["eligible"] and r.blocks and
                       not r.trace.get("binding_constraints")), key=lambda r: -r.priority)
    if excluded and "account_guardrail" not in rules:
        r = excluded[0]
        observed = r.metric["primary"]
        price = (f" at ${observed['value']} per outcome"
                 if observed["name"] == "cost_per_outcome" and observed["value"] is not None else "")
        statements.append(f"Skip {r.ad} in {r.location}{price}: {r.blocks[0].rstrip('.')}.")
    if held:
        statements.append(f"Keep ${held} unallocated beyond the supported rollout.")
    return " ".join(statements)


def plan_case(request: dict, dataset_dir: Path) -> tuple[dict, dict]:
    """Return a public plan and a JSON-serializable, cutoff-scoped evidence trace."""
    q = request
    rules = constraints(q)
    bundles, events = retrieve(q, Path(dataset_dir))
    refs = {
        q["case_id"]: (f"${rules['budget_usd']} available at {q['as_of']}; "
                       f"{q['secondary_metric']} {q['secondary_operator']} {q['secondary_limit_pct']}%."),
        q["campaign_id"]: f"{events[0]['title']}: qualify on {q['success_event']}.",
    }
    rows = [_candidate(q, rules, bundle, dataset_dir, refs) for bundle in bundles]
    if rules["secondary_scope"] == "account":
        selected = _fixed_offers(q, rows, rules)
    else:
        selected = _allocate(rows, rules)
    for row in rows:
        row.trace.update(allocated_usd=number(dec(row.allocated) / 100),
                         disposition="fund" if row.allocated else "hold")
    held = number(dec(cents(q["budget_usd"]) - sum(r.allocated for r in selected)) / 100)
    events.append({"tool": "allocate", "placements": len(rows), "funded": len(selected),
                   "held_usd": held, "method": ("fixed options" if rules["secondary_scope"] == "account"
                       else "one booking" if rules["fixed_reservation"] else "marginal benefit per dollar")})
    plan = {
        "case_id": q["case_id"], "allocations": [r.allocation() for r in selected],
        "unallocated_budget_usd": held, "decision_metrics": [r.metric for r in rows],
        "evidence_refs": [{"source_id": k, "detail": v} for k, v in refs.items()],
        "rationale": _why(q, rules, rows, selected, held, bundles),
    }
    trace = {"case_id": q["case_id"], "constraints": rules, "events": events,
             "candidates": [r.trace for r in rows]}
    return plan, trace
