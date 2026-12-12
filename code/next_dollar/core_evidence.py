"""Case-scoped retrieval. Read only records published by the decision date."""

import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path


def brief_for(directory: Path, campaign_id: str) -> dict:
    # A brand's filename isn't a stable key; join on the ID inside the brief.
    for source in sorted((directory / "campaign_briefs").glob("*.md")):
        text = source.read_text(encoding="utf-8")
        key = re.search(r"Campaign ID\*\*\s*\x60([^\x60]+)\x60", text)
        if key and key[1] == campaign_id:
            return {
                "source": source.relative_to(directory).as_posix(),
                "campaign_id": key[1],
                "title": text.splitlines()[0].lstrip("# "),
                "success_criteria": text.partition("## Success criteria")[2].split("##")[0].strip(),
            }
    raise ValueError(f"No campaign brief for {campaign_id}")


def _records(db, query, *args):
    return [dict(row) for row in db.execute(query, args)]


def _by_id(db, table, key, ids, cutoff, extra=""):
    if not ids:
        return []
    # The identifiers here are private constants. Request values are always bound.
    marks = ",".join("?" for _ in ids)
    return _records(
        db,
        f"SELECT * FROM {table} WHERE {key} IN ({marks}) AND reported_on <= ? "
        f"{extra} ORDER BY reported_on DESC, report_id DESC",
        *ids, cutoff,
    )


def retrieve(request: dict, directory: Path):
    """Return one evidence bundle per (scope, served ad), never per dashboard label."""
    brief = brief_for(directory, request["campaign_id"])
    as_of = request["as_of"]
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for table in ("case_scopes", "ads", "delivery_report", "ad_limits",
                      "outcome_reports", "secondary_reports"):
            file = (directory / f"{table}.sqlite").resolve().as_uri()
            db.execute(f"ATTACH DATABASE ? AS db_{table}", (file + "?mode=ro",))

        scopes = _records(db, "SELECT * FROM case_scopes WHERE case_id=? ORDER BY scope_id",
                          request["case_id"])
        ads = _records(db, "SELECT * FROM ads WHERE campaign_id=? AND ad_source='campaign'",
                       request["campaign_id"])
        deliveries = _records(db, """
            SELECT d.* FROM delivery_report d JOIN case_scopes s USING(scope_id)
            JOIN ads a USING(ad_id)
            WHERE s.case_id=? AND d.delivery_date<=? AND a.campaign_id=?
                  AND a.ad_source='campaign'
            ORDER BY d.scope_id, d.ad_id, d.delivery_date, d.delivery_id
        """, request["case_id"], as_of, request["campaign_id"])
        ids = [d["delivery_id"] for d in deliveries]
        outcomes = _by_id(db, "outcome_reports", "delivery_id", ids, as_of)
        audits = _by_id(db, "secondary_reports", "delivery_id", ids, as_of)
        limits = _records(db, """
            SELECT l.* FROM ad_limits l JOIN case_scopes s USING(scope_id)
            WHERE s.case_id=? AND l.reported_on<=? AND l.effective_on<=?
            ORDER BY l.effective_on DESC, l.reported_on DESC, l.limit_id DESC
        """, request["case_id"], as_of, as_of)

    latest_limits = {}
    for row in limits:
        latest_limits.setdefault((row["scope_id"], row["ad_id"]), row)

    # Qualifying outcomes and secondary metrics are cumulative snapshots, not deltas.
    history = defaultdict(list)
    funnel = defaultdict(dict)
    for row in outcomes:
        if row["stage"] == "funnel":
            funnel[row["delivery_id"]].setdefault(row["event"], row)
        elif row["event"] == request["success_event"]:
            history[row["delivery_id"]].append(row)

    by_metric = defaultdict(dict)
    for row in audits:
        by_metric[row["delivery_id"]].setdefault(row["metric"], row)

    signed = "signed seven-day reconciliation" in request["question"].lower()
    groups = defaultdict(list)
    for row in deliveries:
        key = row["delivery_id"]
        snapshots = history[key]
        if signed:
            snapshots = [s for s in snapshots
                         if "signed seven-day reconciliation" in
                         (s["measurement_definition"] or "").lower()]
        row.update(outcome=snapshots[0] if snapshots else {}, audits=by_metric[key],
                   funnel=funnel[key], superseded=[s["report_id"] for s in history[key]
                           if not snapshots or s != snapshots[0]])
        groups[row["scope_id"], row["ad_id"]].append(row)
    scope_index = {s["scope_id"]: s for s in scopes}
    catalog = {a["ad_id"]: a for a in ads}
    bundles = [(scope_index[sid], catalog[aid], latest_limits.get((sid, aid), {}), history)
               for (sid, aid), history in groups.items()]
    events = [
        {"tool": "read_brief", **brief},
        {"tool": "select_deliveries", "case_id": request["case_id"], "as_of": as_of,
         "scope_ids": list(scope_index), "delivery_ids": ids},
        {"tool": "resolve_snapshots", "as_of": as_of, "success_event": request["success_event"],
         "secondary_metric": request["secondary_metric"], "signed_only": signed,
         "outcome_records": len(outcomes), "secondary_records": len(audits),
         "active_limits": [v["limit_id"] for v in latest_limits.values()]},
    ]
    return bundles, events
