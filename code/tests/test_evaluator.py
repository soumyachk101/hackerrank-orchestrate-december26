from __future__ import annotations
import csv
import json
import unittest
from pathlib import Path

from next_dollar.evaluator import evaluate

DATA = Path(__file__).resolve().parents[2] / "dataset"

def row(path: Path, case_id: str):
    with path.open(encoding="utf-8", newline="") as file:
        return next(r for r in csv.DictReader(file) if r["case_id"] == case_id)

def valid():
    request = row(DATA / "sample_marketing_requests.csv", "case_636")
    raw = row(DATA / "sample_output.csv", "case_636")
    plan = {key[:-5] if key.endswith("_json") else key: json.loads(value) if key.endswith("_json") else value for key, value in raw.items()}
    return request, plan, {"case_id": "case_636", "events": [{"tool": "get_brief"}]}

class IndependentEvaluatorTests(unittest.TestCase):
    def verdict(self, request, plan, trace):
        return evaluate(request, plan, trace, DATA)

    def test_worked_plan_passes_rules(self):
        r, p, t = valid()
        self.assertEqual("pass", self.verdict(r,p,t)["status"], self.verdict(r,p,t)["issues"])

    def test_budget_must_reconcile(self):
        r, p, t = valid()
        p["unallocated_budget_usd"] = "0"
        self.assertIn("reconcile", " ".join(self.verdict(r,p,t)["issues"]))

    def test_over_cap_and_unaffordable_test(self):
        r, p, t = valid()
        p["allocations"][0]["allocation_usd"] = 100
        p["unallocated_budget_usd"] = 50
        why = " ".join(self.verdict(r,p,t)["issues"])
        self.assertIn("cap exceeded", why)
        self.assertIn("affordability", why)

    def test_funded_secondary_unknown_rejected(self):
        r,p,t = valid()
        entry = next(x for x in p["decision_metrics"] if x["ad_variant_id"] == p["allocations"][0]["ad_variant_id"])
        entry["secondary"].update(status="pending", value=0, meets_limit=None)
        why = " ".join(self.verdict(r,p,t)["issues"])
        self.assertIn("funded without evidence", why)
        self.assertIn("must be null", why)

    def test_bad_evidence_is_not_silently_accepted(self):
        r,p,t = valid()
        p["evidence_refs"].append({"source_id": "made_up_record", "detail": "Unsupported."})
        self.assertIn("does not resolve", " ".join(self.verdict(r,p,t)["issues"]))

def planned(case_id):
    """Use the real allocator, without relying on it for the expected answers."""
    from next_dollar.core import plan_case
    request = row(DATA / "marketing_requests.csv", case_id)
    plan, trace = plan_case(request, DATA)
    plan.update(comparisons=[], creative_recommendations=[])
    return request, plan, trace


class EvidenceAuditTests(unittest.TestCase):
    def test_worked_examples_use_real_video_segments(self):
        for key in ("case_01", "case_34"):
            request = row(DATA / "sample_marketing_requests.csv", key)
            raw = row(DATA / "sample_output.csv", key)
            plan = {k.removesuffix("_json"): json.loads(v) if k.endswith("_json") else v
                    for k, v in raw.items()}
            verdict = evaluate(request, plan, {"events": [{"tool": "read_brief"}]}, DATA)
            self.assertNotEqual(verdict["status"], "fail", verdict["issues"])

    def test_wrong_order_cost_cannot_pass_with_valid_receipts(self):
        r, p, t = valid()
        p["decision_metrics"][0]["primary"]["value"] = 1.01
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_account_uses_funded_counts_not_the_claimed_aggregate(self):
        r, p, t = planned("case_293")
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "pass")
        ad = next(m for m in p["decision_metrics"] if m["ad_variant_id"] == "ad_13")
        self.assertEqual(ad["secondary"]["value"], 15)
        ad["secondary"].update(numerator=5, value=25)
        self.assertIn("Pooled account-wide", " ".join(evaluate(r, p, t, DATA)["issues"]))

    def test_market_cap_applies_in_addition_to_account_limit(self):
        r, p, t = planned("case_442")
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "pass")
        # 3/20 + 1/20 gives 10% pooled, but the first market exceeds 12%.
        for m in p["decision_metrics"]:
            if m["secondary"]["status"] == "projected":
                n = 3 if m["ad_variant_id"] == "ad_13" else 1
                m["secondary"].update(numerator=n, denominator=20, value=5*n, meets_limit=n == 1)
        t["constraints"]["account_guardrail"].update(numerator=4, denominator=40, value=10)
        self.assertIn("market cap", " ".join(evaluate(r, p, t, DATA)["issues"]))

    def test_guardrail_may_use_only_the_signed_worst_case(self):
        for key, expected in (("case_642", 2), ("case_643", 3)):
            r, p, t = planned(key)
            m = next(x["secondary"] for x in p["decision_metrics"]
                     if x["secondary"]["status"] == "projected")
            self.assertEqual(m["worst_case_pct"], expected)
            self.assertEqual(evaluate(r, p, t, DATA)["status"], "pass")
            m.update(numerator=0, value=0, worst_case_pct=0, meets_limit=True)
            self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_joint_cap_is_not_a_pair_of_independent_caps(self):
        r, p, t = planned("case_82")
        self.assertEqual(p["unallocated_budget_usd"], 15)
        p["allocations"][1]["allocation_usd"] += 1
        p["unallocated_budget_usd"] -= 1
        self.assertIn("shared cap", " ".join(evaluate(r, p, t, DATA)["issues"]))

    def test_test_cost_cannot_be_changed_to_fit_remaining_budget(self):
        r, p, t = valid()
        p["comparisons"][0]["estimated_cost_usd"] = 2
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_false_account_claim_cannot_waive_a_per_placement_limit(self):
        r, p, t = valid()
        t["constraints"] = {"secondary_scope": "account",
                            "account_guardrail": {"numerator": 0, "denominator": 10}}
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_an_existing_ab_test_cannot_be_borrowed_from_another_campaign(self):
        r, p, t = valid()
        p["comparisons"] = [{"comparison_id": "ab-test_01", "status": "analyzed",
                             "arms": ["arm_01", "arm_02"], "varied": ["media"],
                             "held_fixed": ["copy"], "finding": "Unrelated experiment."}]
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_real_record_from_another_request_is_not_evidence(self):
        r, p, t = valid()
        p["evidence_refs"].append({"source_id": "delivery_01", "detail": "A real but different case."})
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_funded_trace_requires_the_source_reports(self):
        r, p, t = planned("case_82")
        funded = next(x for x in t["candidates"] if x["allocated_usd"])
        funded["outcome_report_ids"] = []
        self.assertEqual(evaluate(r, p, t, DATA)["status"], "fail")

    def test_cutoff_excludes_future_snapshots(self):
        r, p, t = valid()
        r["as_of"] = "2025-01-01"
        self.assertIn("cutoff", " ".join(evaluate(r, p, t, DATA)["issues"]))


if __name__ == "__main__":
    unittest.main()
