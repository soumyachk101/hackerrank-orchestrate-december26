"""Financial terms, secondary audits and the explicit fixed-option exception."""

import re
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_EVEN


def dec(value):
    return Decimal(str(value))


def number(value):
    """Round for the public report only. Eligibility and sorting use exact numbers."""
    if value is None:
        return None
    value = dec(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return int(value) if value == int(value) else float(value)


def cents(value):
    scaled = dec(value) * 100
    if scaled < 0 or scaled != scaled.to_integral_value():
        raise ValueError(f"Invalid dollar amount {value}")
    return int(scaled)


def constraints(q):
    text = q["question"]
    minimum = re.search(r"Require at least (\d+) confirmed outcomes", text, re.I)
    shared = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", text, re.I)
    revisions = re.findall(
        r"shared cap published and effective on ([\d-]+) (?:is|was) \$([\d.]+[0-9])", text, re.I
    )
    latest = max(((day, amount) for day, amount in revisions if day <= q["as_of"]), default=None)
    fixed = bool(re.search(r"no partial blocks|full-budget alternatives", text, re.I))
    rules = {
        "budget_usd": number(q["budget_usd"]), "objective": q["objective"],
        "as_of": q["as_of"], "deadline": q["decision_deadline"],
        "minimum_outcomes": int(minimum[1]) if minimum else 1,
        "shared_ads": list(shared.groups()) if shared else [],
        "fixed_reservation": fixed,
        "secondary_scope": "account" if "combined projected" in text.lower() else "placement",
        "secondary_metric": q["secondary_metric"], "operator": q["secondary_operator"],
        "limit": number(q["secondary_limit_pct"]),
    }
    if shared:
        rules["shared_cap_usd"] = number(latest[1]) if latest else 0
        rules["shared_cap_date"] = latest[0] if latest else None
    return rules


def unit_value(q, aid, limit):
    """Signed product-specific terms supersede the default campaign economics."""
    date = re.search(r"contribution terms published and effective on ([\d-]+)",
                     q["question"], re.I)
    if date and date[1] <= q["as_of"]:
        terms = dict((ad, dec(v)) for v, ad in re.findall(
            r"\$([\d.]+)(?: per qualifying unit)? for (ad_\d+)", q["question"], re.I
        ))
        if aid in terms:
            return terms[aid]  # Already net of offer credits.
    term = re.search(r"Contribution is \$([\d.]+) per qualifying", limit.get("reason", ""), re.I)
    gross = term[1] if term else q.get("outcome_value_usd")
    if gross not in (None, ""):
        return dec(gross) - dec(q.get("incentive_cost_usd") or 0)
    return None


def comparison(numerator, denominator, op, bound):
    """Do not let a rounded, displayed percentage decide a narrow pass."""
    if numerator is None or not denominator:
        return None
    left, right = 100 * numerator, dec(bound) * denominator
    return {"<=": left <= right, ">=": left >= right}[op]


def rate(metric, numerator, denominator, operator, limit, status):
    active = status in ("confirmed", "projected") and numerator is not None and denominator
    return {
        "name": metric, "unit": "percent", "status": status,
        "numerator": numerator, "denominator": denominator,
        "operator": operator, "limit": number(limit),
        "value": number(dec(numerator) * 100 / denominator) if active else None,
        "meets_limit": comparison(numerator, denominator, operator, limit) if active else None,
    }


def report_status(records, field):
    if not all(records):
        return "unavailable"
    if any(r[field] is None and not r["settles_on"] for r in records):
        return "unavailable"
    if any(r[field] is None for r in records):
        return "pending"
    return "confirmed"


def audit(q, deliveries, metric, op, threshold):
    records = [d["audits"].get(metric, {}) for d in deliveries]
    status = report_status(records, "numerator")
    den = None
    if all(r.get("denominator") is not None for r in records):
        den = sum(r["denominator"] for r in records)
    if den == 0:
        status = "unavailable"
    n = sum(r["numerator"] for r in records) if status == "confirmed" else None
    result = rate(metric, n, den, op, threshold, status)
    if len({r.get("window_days") for r in records}) == 1 and records[0]:
        result["window_days"] = records[0]["window_days"]
    if status != "pending":
        return result
    result["settles_on"] = max(r.get("settles_on") or "" for r in records)
    # Only a client-specified fixed cohort and one-misroute-per-item bound
    # permit a decision on a pending routing audit. No future reports are read.
    text = q["question"].lower()
    size = re.search(r"fixed (\d+)-checkout cohort: (\d+) have been adjudicated", text)
    known = re.search(r"handoff records (\d+) misroutes? among the (\d+) adjudicated", text)
    if (size and known and "worst-case" in text and "at most one misroute" in text and
            int(size[1]) == den and size[2] == known[2] and op == "<=" and
            metric == "live_mode_misrouting_rate" and 0 <= int(known[1]) <= int(size[2]) <= den):
        observed, pending = int(known[1]), den - int(size[2])
        worst = observed + pending
        limit_count = int(dec(threshold) * den // 100)
        result.update(rate(metric, worst, den, op, threshold, "projected"))
        result.update(observed_numerator=observed, unresolved=pending,
                      best_case_pct=number(100 * dec(observed) / den),
                      worst_case_pct=result["value"], source_status="pending",
                      max_additional_misroutes=max(0, min(pending, limit_count - observed)))
    return result


def score(q, rules, ad_id, limit, deliveries):
    """Historical primary and audit are pooled by delivery, never by averaging rates."""
    spend = sum(dec(d["spend_usd"]) for d in deliveries)
    observed = [d["outcome"] for d in deliveries]
    status = report_status(observed, "count")
    count = sum(r["count"] for r in observed) if status == "confirmed" else None
    objective = rules["objective"]
    extra = {"spend_usd": number(spend), "qualifying_outcomes": count}
    if status == "pending":
        extra["settles_on"] = max(r.get("settles_on") or "" for r in observed)
    unit = "count" if objective == "max_confirmed_outcomes" else "USD"
    price = limit.get("max_spend_usd")
    if rules["fixed_reservation"] and count is not None:
        if spend > 0 and price is not None:
            extra["booking_price_usd"] = number(price)
            count = int((dec(price) * count / spend).to_integral_value(rounding=ROUND_FLOOR))
            extra["projected_outcomes"] = count
            status, spend = "projected", dec(price)
        else:
            status, count = "unavailable", None
    value, priority = None, Decimal(0)
    if count is not None:
        if objective == "net_value":
            contribution = unit_value(q, ad_id, limit)
            if contribution is None:
                status = "unavailable"
            else:
                extra["net_unit_contribution_usd"] = number(contribution)
                value = contribution * count - spend
        elif objective == "max_confirmed_outcomes":
            value = count
        elif objective == "cost_per_outcome":
            if count:
                value = spend / count
            else:
                # A confirmed count of zero is different from a pending count.
                status = "unavailable"
        else:
            raise ValueError(f"Unsupported objective: {objective}")
        if value is not None and spend > 0:
            benefit = value if objective == "net_value" else count
            priority = dec(benefit) if rules["fixed_reservation"] else dec(benefit) / spend
    primary = {"name": objective, "value": number(value), "unit": unit, "status": status}
    secondary = audit(q, deliveries, q["secondary_metric"], q["secondary_operator"],
                      q["secondary_limit_pct"])
    if "zero live-mode misroutes" in q["question"].lower():
        extra["routing_audit"] = audit(q, deliveries, "live_mode_misrouting_rate", "<=", 0)
    return {"primary": primary, "secondary": secondary, **extra}, priority
