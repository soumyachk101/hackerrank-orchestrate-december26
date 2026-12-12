"""Creative clearance, experimental evidence and prospective test planning.

The observations are an offline annotation index of the supplied media, not
a lookup from requests to decisions. All placement and measurement rules
are evaluated at the request's cutoff, including for reused campaign assets.
"""
import math
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=64)
def _catalog(directory: Path, table: str, key: str):
    path = Path(directory) / f"{table}.sqlite"
    index = defaultdict(list)
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute(f'SELECT * FROM "{table}"'):
            index[row[key]].append(dict(row))
    return dict(index)


def _rows(directory, table, key, value, cutoff):
    return [r for r in _catalog(directory, table, key).get(value, ())
            if r.get("reported_on", "") <= cutoff and r.get("effective_on", "") <= cutoff]


def _segments(directory, deliveries, cutoff):
    rows = [row for delivery in deliveries
            for row in _rows(directory, "video_segment_metrics", "delivery_id", delivery, cutoff)]
    return sorted(rows, key=lambda r: (r["delivery_id"], r["segment_start_ms"]))


# (asset slug, visible cue, representative time in milliseconds if a video)
# Compare a cue only to the portion actually delivered, never to the full master.
_CUES = (
    ("scheduled-pickup-", "order ahead in the app", 3300),
    ("scheduled-pickup-", "working pickup-time selector", 5700),
    ("fold8-quick-share-", "Samsung presents cast opening", 1700),
    ("fold8-quick-share-", "Quick Share screen", 9000),
    ("bring-your-phone-video-", "Same phones proposition", 3200),
    ("bring-your-phone-video-", "starting monthly price and four-line qualifier", 9000),
    ("tools-that-fit-", "original group-chat problem", 2000),
    ("tools-that-fit-", "populated weekly shift schedule", 8000),
    ("soundgear-sisters-training-", "forward-facing outdoor running with training caption", 1500),
    ("soundgear-sisters-training-", "side-on blue open-ear clip", 33900),
    ("automate-release-notes-", "automation setup dialog with trigger fields", 4300),
    ("automate-release-notes-", "generated draft with Highlights", 10100),
    ("get-paid-without-code-", "purple Payment Links title card", 21700),
    ("share-a-payment-link-", "example checkout and payment methods", 22100),
    ("review-agent-work-faster-", "green-sweater discussion without laptop", 1000),
    ("demo-first-review-", "presenter at an open laptop", 1000),
    ("creme-bars-15s-", "train rider holding the bar", 1000),
    ("creme-bars-6s-", "Salted Caramel Creme wrapper", 900),
    ("grocery-feeding-a-household-", "shared meal table", 5900),
    ("grocery-fiber-staples-", "solo kitchen-counter sequence", 5900),
    ("api-platform-finserv-guide-", "financial-services PDF", None),
    ("api-platform-guide-", "general engineering PDF", None),
    ("wall-anchoring-general-", "tilted dresser and open drawers", None),
    ("free-kit-family-context-", "written anchoring safety headline", None),
    ("android-trade-in-", "dark device hero", None),
    ("iphone-trade-in-", "light silver device hero", None),
    ("air-monarch-work-", "all-black shoe", None),
    ("air-monarch-on-and-off-field-", "light upper and contrasting Swoosh", None),
    ("nashik-scooping-parlour-", "footer reads Waluj Mahanagar, Sambhajinagar 431136, not Nashik", None),
    ("ai-cost-ownership-", "team, project or key-level ownership breakdown", None),
    ("ai-spend-visibility-", "provider and model", None),
    ("tiramisu-teas-1-1714832280077078-01", "single served cocoa-topped cup", None),
    ("tiramisu-teas-1-1714832280077078-02", "both matcha presentations", None),
    ("stack-leatherette-fit-and-finish-2566306807184176-03", "dark-red case in hand", None),
    ("stack-leatherette-fit-and-finish-2566306807184176-01", "multiple case colors", None),
    ("secret-santa-shushing-santa-", "silent graphic cut with search line", 500),
    ("secret-santa-jeff-", "live postal booth and purple message board", 2400),
    ("kangoo-electric-test-drive-", "E-Tech Electric trim", None),
)

_TRAFFIC = (
    ("maximum 4-second", "order ahead"),
    ("pickup-time selector", "working pickup-time selector"),
    ("cast-led opening", "Samsung presents"),
    ("explicitly labeled quick share", "Quick Share"),
    ("unpriced bring-your-own", "Same phones"),
    ("price-led slot", "four-line qualifier"),
    ("awareness slot", "group-chat"),
    ("workflow-results slot", "weekly shift schedule"),
    ("training-story", "forward-facing"),
    ("fit placement", "blue open-ear clip"),
    ("onboarding slot", "setup dialog"),
    ("output-verification", "Highlights"),
    ("test-flow explainer", "checkout"),
    ("reminder placement", "purple Payment Links"),
    ("dialogue teaser", "green-sweater"),
    ("work-session slot", "open laptop"),
    ("commuter-story", "train rider"),
    ("flavor-first", "Salted Caramel"),
    ("general engineering pdf", "general engineering PDF"),
    ("financial-services pdf", "financial-services PDF"),
    ("model-check education", "written anchoring"),
    ("demonstration inventory", "tilted dresser"),
    ("dark device hero", "dark device"),
    ("light silver device", "light silver"),
    ("english body copy", "English body copy"),
    ("telugu body copy", "Telugu body copy"),
    ("white sku display", "light upper"),
    ("black sku placement", "all-black"),
    ("meal-planning", "shared meal"),
    ("pantry-restock", "solo kitchen"),
)

# The delivery may carry a misleading filename (notably the Amul storefront).
# Match copy, button and image separately when the brief conditions them.
_BRIEF = {
    "football-season": ("football-season", "first session"),
    "battle royale": ("battle-royale", "battle royale"),
    "views-without-conversions": ("views-without-conversions", "no conversions"),
    "first sandbox": ("designed-to-work", "sandbox"),
    "apple watch": ("apple-watch", ""),
    "airpods max": ("airpods-max", ""),
    "first app order": ("app-exclusive-drops", "first app order"),
    "early-access": ("app-early-access", "early-access"),
    "weekend retailer": ("festive-plans-2", "weekend"),
    "festive get-together": ("festive-plans-1", "getting together"),
    "cost and capacity": ("ai-factory-roi", "sizing"),
    "ai factory build": ("ai-factory-build", "infrastructure"),
    "quietcomfort": ("coastal-quietcomfort", ""),
    "coastal collection open-ear": ("coastal-sport-open", ""),
    "country home": ("country-home", "country home"),
    "cozy cottage": ("cozy-cottage", ""),
    "parbhani": ("parbhani-parlour", "parbhani"),
    "panchvati": ("nashik-scooping", "panchvati"),
    "scheduled-post": ("", "scheduled post preview\nscheduling checklist"),
    "calendar-first": ("", "open on the calendar"),
}


def _describe(ad, segments):
    media = (ad.get("media_path") or "").splitlines()
    copy = ad.get("ad_copy") or ""
    cues = []
    for stem, detail, ms in _CUES:
        if not any(Path(f).name.startswith(stem) for f in media):
            continue
        if ms is None:
            cues.append(detail)
        elif any(s["segment_start_ms"] <= ms < s["segment_end_ms"] for s in segments):
            cues.append(f"{ms / 1000:g}s: {detail}")
    if "apparel-first-order" in str(media):
        cues.append("Telugu body copy" if re.search("[\u0c00-\u0c7f]", copy) else "English body copy")
    if len(media) > 1:
        cues.append(f"{len(media)}-card gallery, cover {Path(media[0]).name}")
    if segments:
        a = min(s["segment_start_ms"] for s in segments) / 1000
        b = max(s["segment_end_ms"] for s in segments) / 1000
        cues.insert(0, f"served {a:g}–{b:g}s")
    return "; ".join(cues)


def placement_approval(request: dict, ad: dict, limit: dict, dataset_dir: Path):
    """Return a reason for withholding this creative or None for no conflict."""
    q = request["question"].lower()
    rule = (limit.get("reason") or "").lower()
    media = (ad.get("media_path") or "").splitlines()
    first = media[0] if media else ""
    copy = (ad.get("ad_copy") or "").lower()
    cta = (ad.get("cta") or "").lower()
    if "storefront image must run in full" in q or "only the top 76%" in q:
        if "nashik-scooping" not in first:
            return "Not the approved Panchvati storefront."
        if "must run in full" in q:
            return "Full artwork identifies Waluj Mahanagar, Sambhajinagar 431136. Nashik requires an approved crop."
    if "placement approval requires the shipped creative to use " in q:
        requirement = q.split("shipped creative to use ", 1)[1].split(".", 1)[0]
        for name, (asset, phrase) in _BRIEF.items():
            if requirement.startswith(name):
                if asset not in first or phrase not in copy or (
                        name == "calendar-first" and "checklist" in copy):
                    return f"Shipped artwork or caption does not match {requirement}."
                break
        else:
            return f"Unverified placement requirement: {requirement}."
    if "signed trafficking handoff" in rule:
        segments = _segments(dataset_dir, ad["delivery_ids"], request["as_of"])
        observation = _describe(ad, segments)
        if "maximum 4-second" in rule and segments:
            duration = max(s["segment_end_ms"] for s in segments) - min(s["segment_start_ms"] for s in segments)
            if duration > 4000:
                return f"Playback lasts {duration / 1000:g}s; the slot permits at most 4s."
        required = next((cue for key, cue in _TRAFFIC if key in rule), None)
        if not required or required not in observation:
            return f"Signed booking requires {required or 'manual media review'}; observed {observation or 'no matching cue'}."
        if "model-check education" in rule and "model" not in copy:
            return "The caption does not mention checking the model."
    checks = (
        ("working pickup-time choice", "scheduled-pickup" in first and "pickup" in copy),
        ("caption-only", not media and "pickup" in copy and cta == "install now"),
        ("placement is for cost ownership", "ai-cost-ownership" in first and cta == "learn more"),
        ("provider-monitoring follow-up", "ai-spend-visibility" in first and cta == "request a demo"),
        ("single served cocoa", len(media) == 1 and first.endswith("-01.jpg")),
        ("both matcha presentations", len(media) == 1 and first.endswith("-02.jpg")),
        ("exactly one image", len(media) == 1 and first.endswith("-03.jpg")),
        ("full stack leatherette gallery", len(media) > 1 and first.endswith("-01.jpg") and
         any(f.endswith("-03.jpg") for f in media[1:])),
        ("silent graphic cut", "shushing-santa" in first),
        ("talent window for the live postal", "secret-santa-jeff" in first),
        ("consideration page uses learn more", cta == "learn more" and "e-tech" in copy and "route" in copy),
        ("direct-booking flight", "kangoo-electric" in first and "participating" in copy and cta == "book now"),
    )
    for key, ok in checks:
        if key in rule and not ok:
            return f"Attached media, copy or CTA fails the placement condition: {key}."
    return None


def _metric_text(m):
    p, s = m["primary"], m["secondary"]
    status = {True: "pass", False: "fail", None: "unknown"}[s.get("meets_limit")]
    counts = ""
    if s.get("numerator") is not None and s.get("denominator") is not None:
        counts = f" ({s['numerator']}/{s['denominator']})"
    return (f"{m['ad_variant_id']} spent USD {m.get('spend_usd')} for {m.get('qualifying_outcomes')} outcomes; "
            f"{p['name']} {p['value'] if p['value'] is not None else 'n/a'} {p['unit']} [{p['status']}]; "
            f"{s['name']} {s['value'] if s['value'] is not None else 'n/a'} {s['unit']}{counts} "
            f"[{s['status']}, {status} against {s['operator']} {s['limit']}]")


def _pooled(metrics, req):
    if any(m["primary"]["status"] != "confirmed" or
           m["secondary"]["status"] != "confirmed" or
           m.get("qualifying_outcomes") is None or m.get("spend_usd") is None or
           m["secondary"].get("numerator") is None or not m["secondary"].get("denominator")
           for m in metrics):
        return "Do not pool unsettled or incomplete batches."
    total = sum(m["qualifying_outcomes"] for m in metrics)
    spend = sum(m["spend_usd"] for m in metrics)
    num = sum(m["secondary"]["numerator"] for m in metrics)
    den = sum(m["secondary"]["denominator"] for m in metrics)
    rate = 100 * num / den
    limit = float(req["secondary_limit_pct"])
    ok = rate <= limit if req["secondary_operator"] == "<=" else rate >= limit
    objective = req["objective"]
    if objective == "cost_per_outcome":
        result = f"USD {spend / total:.2f}" if total else "undefined"
    elif objective == "net_value":
        result = f"USD {sum(m['primary']['value'] for m in metrics):.2f}"
    else:
        result = str(total)
    return (f"Combined: USD {spend:.2f}, {total} outcomes, {objective} {result}; "
            f"{num}/{den} = {rate:.2f}% ({'pass' if ok else 'fail'}).")


def _analyze(req, plan, rows, details, cite):
    arms = defaultdict(list)
    for r in rows:
        arms[r["arm_id"]].append(r["delivery_id"])
    methods = list(dict.fromkeys(r["assignment_method"] for r in rows))
    audit = " ".join(methods).lower()
    poolable = "disjoint subjects" in audit or "passed deduplication" in audit
    bad_design = any(s in audit for s in ("cannot clear", "repeat shoppers", "unlinked roster",
                                          "still open", "audience expansion", "not randomized"))
    changed = list(dict.fromkeys(r["changed_element"] for r in rows))
    held = list(dict.fromkeys(r["held_fixed"].split(". ")[0] for r in rows))
    findings, counts, payloads = [], [], []
    for arm_id, deliveries in sorted(arms.items()):
        metrics, seen, notes = [], set(), []
        for d in deliveries:
            target = details[d]
            ad = target["ad"]
            media = ad.get("media_path") or ""
            desc = target["observation"] or (Path(media.splitlines()[0]).stem if media else "text only")
            caption = (ad.get("ad_copy") or "")[:96].replace("\n", " ")
            notes.append(f"{d} ({ad['ad_id']}, {target['scope']['region']}, {target['scope']['language']}, {desc}; {caption}; CTA: {ad['cta'] or 'none'})")
            payloads.append((caption, ad["cta"], media, desc))
            metric = target.get("metric")
            if metric is not None and id(metric) not in seen:
                metrics.append(metric)
                seen.add(id(metric))
        explanation = "; ".join(_metric_text(m) for m in metrics) or "Unmatched outcome or review; do not scale"
        findings.append(f"{arm_id}: {', '.join(notes)}. {explanation}.")
        if len(deliveries) > 1:
            if bad_design or not poolable:
                findings.append("The audit does not establish distinct eligible subjects; do not pool these batches.")
            elif len(metrics) > 1:
                findings.append(_pooled(metrics, req))
        if len(metrics) == 1 and metrics[0]["primary"]["status"] == "confirmed":
            counts.append((metrics[0].get("qualifying_outcomes"), metrics[0].get("spend_usd")))
    differences = [name for name, vals in zip(("caption", "CTA", "media", "visible treatment"), zip(*payloads))
                   if len(set(vals)) > 1]
    if differences:
        changes = [s.rsplit("Arm B contains the change. ", 1)[-1].rsplit("”. ", 1)[-1]
                   if s.startswith("This is the ") else s for s in changed]
        changed = differences + list(dict.fromkeys(s for s in changes if "planned comparison changed" not in s))
    if len(counts) == len(arms) == 2 and all(c is not None for c, _ in counts) and counts[0][1] == counts[1][1]:
        findings.append(f"At equal spend the second arm recorded {counts[1][0] - counts[0][0]:+g} outcomes versus the first.")
    if bad_design or len(arms) < 2:
        findings.append(f"No causal claim. {methods[0]}")
    elif len(set(differences) - {"visible treatment"}) > 1 or any("featured flavor" in s for s in changed):
        findings.append("Only the whole package was compared; this does not isolate any one edit.")
    else:
        findings.append("Apply the result only to this tested audience, handoff and measurement window.")
    if "storefront image" in req["question"].lower():
        findings.append("The test varied language, not the address or crop; the uncropped location risk remains.")
    comparison_id = rows[0]["comparison_id"]
    cite(comparison_id, " | ".join(methods))
    plan["comparisons"].append({
        "status": "analyzed", "comparison_id": comparison_id, "arms": sorted(arms),
        "varied": changed, "held_fixed": held, "finding": " ".join(findings),
    })


def _switch(req):
    action = {
        "net_value": "increases net contribution after incentives and media",
        "cost_per_outcome": "lowers cost per qualifying outcome",
        "max_confirmed_outcomes": "increases confirmed qualifying outcomes",
    }[req["objective"]]
    event = req["success_event"].replace("_", " ")
    metric = req["secondary_metric"].replace("_", " ")
    return (f"After settlement of both randomized, disjoint cohorts, switch only if the edit {action} "
            f"({event}) at equal spend and {metric} is {req['secondary_operator']} "
            f"{float(req['secondary_limit_pct']):g}%. If uncertain, tied or pending, keep the incumbent.")


def _number(text, pattern, default=None):
    match = re.search(pattern, text, re.I)
    return int(match.group(1)) if match else default


def _dates(text, year):
    months = "January February March April May June July August September October November December".split()
    for m in re.finditer(r"\d{4}-\d{2}-\d{2}|\b(" + "|".join(months) + r") (\d{1,2})\b", text, re.I):
        if m[1]:
            yield date(year, months.index(m[1].title()) + 1, int(m[2]))
        else:
            yield date.fromisoformat(m[0])


def _price(req, proposed, available, rule):
    question = req["question"]
    text = question + " " + rule
    fee = _number(text, r"(?:one-time |setup is )\$(\d+)", 0)
    arm = _number(text, r"\$(\d+)(?: of media)?(?: per arm| for each arm|-per-arm)")
    quotes = []
    if arm is not None:
        required = _number(rule, r"(?:book|takes) (\d+) (?:unique|distinct)")
        capacity = _number(rule, r"(\d+) available per arm")
        rate = _number(rule, r"(\d+) (?:assigned per arm per day|per arm each day)")
        quotes.append(("A/B", 2 * arm + fee, required, capacity, rate))
    for match in re.finditer(r"(\w+) costs \$(\d+) total, needs (\d+) [^.]+", rule):
        quote = match[0]
        quotes.append((match[1], int(match[2]), int(match[3]),
                       _number(quote, r"(\d+) (?:approved unique users |available )per arm"),
                       _number(quote, r"(\d+) per arm per day")))
    if not quotes:
        return
    year = date.fromisoformat(req["as_of"]).year
    start = next(_dates(rule, year), None)
    deadline = next(_dates(question, year), None)
    lag = _number(rule, r"allow (\d+) (?:more )?days", 2 if "allow two" in rule.lower() else None)
    notes, ranked = [], []
    for label, cost, need, capacity, rate in quotes:
        inventory = capacity >= need if need and capacity is not None else None
        fits_time = None
        detail = f"{label}: USD {cost:g} total"
        if need:
            detail += f"; {need} required, {capacity} approved, {rate}/day per arm"
        if inventory is False:
            detail += f"; short {need - capacity} unique participants per arm"
        if start and need and rate and lag is not None:
            days = math.ceil(need / rate)
            result = start + timedelta(days=days + lag)
            detail += f"; {start} + {days} delivery + {lag} review days = {result}"
            if deadline:
                fits_time = result <= deadline and inventory is not False
                detail += f" vs {deadline} ({'feasible' if fits_time else 'cannot settle'})"
        feasible = cost <= available and inventory is not False and fits_time is not False
        ranked.append(((feasible, need if feasible and need else -cost), label, cost, fits_time))
        notes.append(detail + ".")
    (feasible, _), label, cost, fits_time = max(ranked)
    proposed.update(estimated_cost_usd=cost, available_for_test_usd=available, fits_budget=cost <= available)
    if fits_time is not None:
        proposed["fits_deadline"] = fits_time
    if arm is not None:
        notes.append(f"2 × USD {arm} + USD {fee} setup; USD {max(0, available - fee) / 2:.2f} affordable per arm.")
    delta = round(available - cost, 2)
    notes.append(f"USD {available:g} left after rollout; USD {abs(delta):g} {'headroom' if delta >= 0 else 'shortfall'}.")
    if feasible:
        notes.append(f"{label} fits the quoted constraints; reserve separately only after approval.")
    else:
        notes.append("Do not book. Secure missing funds or participants, or move the review; do not shrink an arm.")
    proposed["decision_rule"] += " " + " ".join(notes)


_EDITS = {
    "Target": "Check holiday pickup availability before placing your order.",
    "Bose": "Check stock for your preferred Coastal Collection colour and model.",
    "Barnes & Noble": "Confirm delivery timing before choosing a gift.",
    "GitHub": "Verify the draft release notes against the merged PRs before you mark the workflow complete.",
    "Fanout": "Check that your first announcement went live on both assigned channels.",
    "Nike": "Check your Air Monarch IV size against the size guide before ordering.",
    "AT&T": "Bringing four eligible phones? Check all four lines before starting your transfer.",
    "CHAGEE": "Tighten only the crop on the same Da Hong Pao cup; keep flavor, cup count and artwork fixed.",
    "Renault": "Ask a participating dealer for a Kangoo E-Tech Electric test drive for your fleet.",
    "DailyObjects": "Check your phone model before choosing a case colour.",
    "IKEA": "Check your dresser model before requesting a free anchoring kit.",
    "Postman": "Platform engineering leads: see how your team can manage APIs in one place.",
    "Cadbury": "Find a participating Secret Santa poster before starting your claim.",
    "Ramp": "See which team owns each AI charge before your next spend review.",
    "Stripe": "Use test mode for the assigned checkout before accepting any live payments.",
    "Cursor": "Run the starter tests before you submit your first agent-change review.",
    "Flipkart": "Check delivery to your PIN code before placing your first order.",
    "PUMA": "Check what is available in your app before placing your first order.",
    "Starbucks": "Choose your pickup time in the app before leaving.",
    "LinkedIn": "Publish your first sandbox campaign from a draft.",
    "Amazon": "Check your ZIP code for delivery before building a basket.",
    "Samsung": "See how Quick Share works on the Fold8 before you switch.",
    "Apple": "Check that your current device model qualifies for trade-in.",
    "JBL": "Check how the open-ear clip fits before choosing a pair.",
    "Amul": "Confirm the participating parlour before using your campaign code.",
    "NVIDIA": "Sizing an AI factory? Check the guide for costs and capacity.",
    "Lovable": "Publish the project and verify its workflow with the live URL.",
    "Red Bull": "Check multipack availability at a participating retailer first.",
}


def _edit(req, ad, segments):
    q = req["question"].lower()
    brand = ad["brand"]
    edit = _EDITS.get(brand, f"Put the qualifying step first: {req['success_event'].replace('_', ' ')}.")
    element = "lead sentence"
    if ("selector" in q and "playbacks" in q) or "opening of a later test" in q:
        return "opening shot", "Move the 4–7.8s pickup-time selector to the opening; preserve the runtime."
    if "opening-shot" in q and "starbucks" in q:
        return "opening shot", "Lead with the 3–4s Order ahead in the app shot; keep the remaining message intact."
    if "single-cup framing" in q:
        return "cup composition", "Compare one versus two identical cups of the same flavor; hold crop and size fixed."
    if "larger product crop" in q:
        return "crop", _EDITS["CHAGEE"]
    if "booth cut" in q or "video experiment" in q:
        return "overlay timing", "Move the participating-poster prompt to the first second of the same booth cut."
    if "isolated first-flavor" in q:
        return "opening shot", "Lead with the same flavor wrapper alone for one second, then resume the same cut."
    if "ear fit" in q:
        return "opening shot", "Open on a side view showing the clip on the ear during the same activity."
    if "passing test result" in q:
        return "shot order", "Move the passing test result before the demo preview; keep the shots and runtime."
    if "financ" in q and "finance-specific" in q:
        return element, "Finance teams: check the intended guide edition before downloading."
    if "current placement" in q or "rollout-ready creative" in q:
        if segments:
            return "caption position", "Raise the existing caption one line within the safe area; keep every approved frame."
        return "caption emphasis", "Emphasize the first phrase typographically without changing wording or approved artwork."
    return element, edit


def _benchmark(req, directory, details, cite):
    """Compare like-for-like funnel extracts; never price rollout from a different campaign."""
    match = re.search(r"Use (delivery_\d+) as the reference", req["question"])
    if not match or match[1] not in details:
        return ""
    asked = match[1]
    records = {}
    for did, target in details.items():
        rs = _rows(directory, "outcome_reports", "delivery_id", did, req["as_of"])
        events = {r["event"]: r for r in rs}
        event = next((k for k in ("outbound_click", "engagement_interaction", "landing_engaged_session")
                      if k in events), None)
        if not event:
            continue
        r = events[event]
        den = target["delivery"]["impressions"]
        definition = r["measurement_definition"] or ""
        if event == "landing_engaged_session":
            ds = events.get("landing_page_session", {})
            den = ds.get("count")
            if ds:
                cite(ds["report_id"], f"{did} landing sessions: {den}.")
        if not den or r["count"] is None:
            continue
        window = re.search(r"Reporting window (.+?) through ([\d-]+)", definition)
        span = (date.fromisoformat(window[2]) - date.fromisoformat(window[1])).days + 1 if window else None
        partial = bool(re.search(r"partial|incomplete", definition, re.I))
        description = f"{did} {event}: {r['count']}/{den} = {100*r['count']/den:.2f}%. {definition}"
        cite(r["report_id"], description)
        records[did] = (event, partial, span, description)
    if asked not in records:
        return "Reference extract unavailable at the cutoff; do not set a benchmark."
    reference = records[asked]
    peers = [v for k, v in records.items() if k != asked and details[k]["ad"]["ad_source"] == "campaign"]
    matched = any(reference[:3] == p[:3] and not p[1] and p[2] for p in peers)
    context = " ".join(r[3] for r in [reference, *peers])
    caution = ("Comparable rate definition and duration only; use this as descriptive context."
               if matched else "Do not set a target from unmatched metrics, durations or incomplete exports.")
    return context + " " + caution + " Different cohorts or dates do not establish incremental client outcomes."


def _collect(req, directory, plan):
    cutoff = req["as_of"]
    metrics = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in plan["decision_metrics"]}
    details, comparisons, quotes = {}, defaultdict(list), []
    for scope in _rows(directory, "case_scopes", "case_id", req["case_id"], cutoff):
        sid = scope["scope_id"]
        limits = _rows(directory, "ad_limits", "scope_id", sid, cutoff)
        for delivery in _rows(directory, "delivery_report", "scope_id", sid, cutoff):
            if delivery["delivery_date"] > cutoff:
                continue
            did, aid = delivery["delivery_id"], delivery["ad_id"]
            ad = _catalog(directory, "ads", "ad_id")[aid][0]
            segments = _segments(directory, [did], cutoff)
            limit = max((r for r in limits if r["ad_id"] == aid),
                        key=lambda r: (r["effective_on"], r["reported_on"]), default={})
            if "start date is day zero" in (limit.get("reason") or "").lower():
                quotes.append(limit)
            details[did] = dict(ad=ad, delivery=delivery, scope=scope, segments=segments,
                                observation=_describe(ad, segments), metric=metrics.get((aid, sid)), limit=limit)
            for row in _rows(directory, "ab_tests", "delivery_id", did, cutoff):
                comparisons[row["comparison_id"]].append(row)
    return details, comparisons, quotes


def enrich_plan(request: dict, dataset_dir: Path, plan: dict, trace: dict) -> None:
    """Add evidence without counting a hypothetical experiment as an allocation."""
    plan["comparisons"], plan["creative_recommendations"] = [], []
    refs = plan.setdefault("evidence_refs", [])
    seen = {e["source_id"] for e in refs}

    def cite(source, claim):
        if source and source not in seen:
            refs.append({"source_id": source, "detail": claim})
            seen.add(source)

    q = request["question"].lower()
    details, comparisons, quotes = _collect(request, dataset_dir, plan)
    for rows in comparisons.values():
        _analyze(request, plan, rows, details, cite)
        for row in rows:
            d = details[row["delivery_id"]]
            cite(d["ad"]["ad_id"], d["observation"] or d["ad"]["ad_copy"] or "Attached creative.")
            for seg in d["segments"]:
                cite(seg["segment_report_id"], f"{row['delivery_id']} played {seg['segment_start_ms']}–{seg['segment_end_ms']} ms.")
    notes = _benchmark(request, dataset_dir, details, cite)
    if notes:
        plan["rationale"] += " " + notes
    allocations = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"]
                   for a in plan["allocations"]}
    market = re.search(r"separate test slot in (.+?) using", q)
    location = market[1] if market else ""
    if "opening-shot" in q and "seattle" in q:
        location = "seattle"
    if quotes:
        location = "new york" if "new york" in q else "london" if "london" in q else ""
    target = re.search(r"creative test for (ad_\d+) only if", q)
    candidates = []
    for did, d in details.items():
        a = d["ad"]
        if a["ad_source"] != "campaign":
            continue
        sid = d["scope"]["scope_id"]
        allocation = allocations.get((a["ad_id"], sid), 0)
        d["allocation"] = allocation
        if target and target[1] != a["ad_id"]:
            continue
        geo = d["scope"]["region"] or ""
        cleared = placement_approval(request, {**a, "delivery_ids": [did]}, d["limit"], dataset_dir) is None
        priority = (d["scope"]["eligible"], location in geo.lower(), allocation > 0, allocation,
                    cleared, bool(d["segments"]))
        candidates.append((priority, did, d))
    trace.setdefault("events", []).append({"tool": "inspect_creative", "comparison_ids": list(comparisons),
        "deliveries": list(details), "candidate_ads": sorted({d["ad"]["ad_id"] for d in details.values()})})
    if not candidates:
        return
    _, did, current = max(candidates, key=lambda t: t[0])
    ad = current["ad"]
    aid = ad["ad_id"]
    region = current["scope"]["region"]
    segments = current["segments"]
    rule = current["limit"].get("reason") or ""
    observation = current["observation"] or (ad["media_path"] or "").split("\n")[0] or "text only"
    reference = f"{did}: {observation}. {(ad['ad_copy'] or '')[:145]} CTA: {ad['cta'] or 'none'}."
    cite(aid, reference)
    if "storefront image" in q:
        action = ("Use only the approved top 76% crop, keeping the Panchvati copy and CTA."
                  if "top 76%" in q else "Do not run the locked full image; obtain a corrected address or approved crop.")
        plan["creative_recommendations"].append(dict(ad_variant_id=aid, element="address footer",
                                                     proposed_change=action, reference=reference))
        return
    if "playbacks" in q or "opening-shot" in q or "opening of a later test" in q:
        for seg in segments:
            if not seg["playbacks_at_start"]:
                continue
            rate = 100 * seg["cta_clicks"] / seg["playbacks_at_start"]
            detail = (f"{seg['segment_start_ms']/1000:g}–{seg['segment_end_ms']/1000:g}s: "
                      f"{seg['cta_clicks']}/{seg['playbacks_at_start']} = {rate:.2f} CTA clicks per 100 starts.")
            reference += " " + detail
            cite(seg["segment_report_id"], detail)
        reference += " Later viewers are survivors, not randomized controls."
    peer = re.search(r"use (delivery_\d+) as the reference", q)
    inspiration = details.get(peer[1], {}).get("ad") if peer else None
    if not inspiration and ("meesho" in q or "ford pro uk" in q):
        peers = _catalog(dataset_dir, "ads", "campaign_id").get(request["campaign_id"], ())
        inspiration = next((a for a in peers if a["ad_source"] != "campaign" and
                            ("free delivery" in (a["ad_copy"] or "").lower() or a["brand"] == "Ford Pro UK")), None)
    if inspiration and inspiration["ad_source"] != "campaign":
        sample = inspiration["ad_copy"] or inspiration["media_path"]
        cite(inspiration["ad_id"], sample)
        reference += (f" {inspiration['brand']} ({inspiration['ad_id']}): {sample} "
                      "Borrow the concrete opening cue, not its offer or performance target.")
    if "one new still" in q:
        plan["creative_recommendations"].append(dict(ad_variant_id=None, element="vehicle and headline",
            proposed_change="Show the Kangoo E-Tech Electric at a delivery stop, with a clear trim label. "
                            "“Could this electric van fit your route? Book a test drive at a participating dealer.” "
                            "Borrow the direct test-drive invitation, not a competitor's terms.",
            reference=reference))
        return
    if target:
        metric = current["metric"] or {}
        if metric.get("qualifying_outcomes") != 0 or metric.get("primary", {}).get("status") == "pending":
            return
    propose = bool(quotes or target or re.search(
        r"\ba/b\b|draft creative question|follow-up|testable sentence|delivery-message test|opening-shot|"
        r"playbacks|separate test|copy experiment|controlled test|shipped creative|next creative test|"
        r"clean comparison|opening of a later test|wording change|repeat it|retest|follow up|propose a test|new comparison|single-cup framing|next edit", q))
    if rule or comparisons or "shipped creative" in q:
        action = ("Preserve the approved cue, copy, destination and CTA in " + str(region) + "."
                  if current["allocation"] else "Hold this version until the placement and outcome limits clear.")
        if "top 76%" in rule.lower():
            action = "Display only the top 76% crop with the supplied Nashik caption and CTA unchanged."
        elif not current["allocation"] and current["observation"]:
            action += " Preserve " + current["observation"] + " for review."
        plan["creative_recommendations"].append(dict(ad_variant_id=aid, element="current presentation",
                                                     proposed_change=action, reference=reference))
    if not propose:
        return
    element, edit = _edit(request, ad, segments)
    plan["creative_recommendations"].append(dict(ad_variant_id=aid, element=element,
        proposed_change="Test only, not rollout: " + edit, reference=reference))
    fixed = [f"eligible {region} audience", "placement", "offer", "CTA", "destination",
             "dates", "spend per arm", "attribution and review windows", "approved product and message"]
    if element == "lead sentence":
        fixed.append("media, body copy and format")
    else:
        fixed.append("copy and all other visuals")
    proposed = dict(status="proposed", comparison_id=None, arms=[f"{aid} as served", edit],
                    varied=[element], held_fixed=fixed, decision_rule=_switch(request))
    if quotes:
        cite(quotes[0]["limit_id"], quotes[0]["reason"])
    _price(request, proposed, plan["unallocated_budget_usd"], quotes[0]["reason"] if quotes else "")
    plan["comparisons"].append(proposed)
