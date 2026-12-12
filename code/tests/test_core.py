"""End-to-end allocator regressions using the published evidence and worked plans."""

import csv
import json
import unittest
from pathlib import Path

from next_dollar.core import plan_case
from next_dollar.core_rules import audit, cents, comparison

DATA = Path(__file__).resolve().parents[2] / "dataset"


def read(name):
    with (DATA / name).open(encoding="utf-8", newline="") as source:
        return {row["case_id"]: row for row in csv.DictReader(source)}


def placement(row):
    return row["ad_variant_id"], row["scope"]["scope_id"]


def amounts(rows):
    return {placement(row): cents(row["allocation_usd"]) for row in rows}


class AllocatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = read("sample_marketing_requests.csv")
        cls.questions = read("marketing_requests.csv")

    def plan(self, name, **overrides):
        q = self.samples[name] if name in self.samples else self.questions[name]
        return plan_case({**q, **overrides}, DATA)[0]

    def test_worked_examples_exact_spend_hold_and_metric_contract(self):
        # Never load expected answers in the production planner.
        worked = read("sample_output.csv")
        self.assertEqual(len(worked), 37)
        self.assertEqual(worked.keys(), self.samples.keys())
        checked = 0
        for case, reference in worked.items():
            with self.subTest(case=case):
                plan = self.plan(case)
                self.assertEqual(amounts(plan["allocations"]),
                                 amounts(json.loads(reference["allocations_json"])))
                self.assertEqual(cents(plan["unallocated_budget_usd"]),
                                 cents(reference["unallocated_budget_usd"]))
                actual = {placement(r): r for r in plan["decision_metrics"]}
                for expected in json.loads(reference["decision_metrics_json"]):
                    observed = actual[placement(expected)]
                    for name in ("primary", "secondary"):
                        for field in ("name", "status", "unit", "value",
                                      "operator", "limit", "meets_limit"):
                            self.assertEqual(observed[name].get(field), expected[name].get(field),
                                             (case, placement(expected), field))
                    checked += 1
        self.assertEqual(checked, 270)

    def test_signed_cap_changes_test_balance_without_reserving_test_funds(self):
        balances = []
        for key in ("case_636", "case_637"):
            result = self.plan(key)
            self.assertEqual(len(result["allocations"]), 1)
            self.assertEqual(result["allocations"][0]["ad_variant_id"], "ad_139")
            balances.append(result["unallocated_budget_usd"])
        self.assertEqual(balances, [60, 30])

    def test_receipts_resolve_funnel_deck_and_device_disputes(self):
        deck = self.plan("case_37")["rationale"]
        self.assertIn("delivery_1314", deck)
        self.assertIn("ad_97 actually qualified 88", deck)
        self.assertIn("488 coastal order placed vs 80 qualified", self.plan("case_67")["rationale"])
        device = self.plan("case_49")["rationale"]
        self.assertIn("mobile/iOS", device)
        self.assertIn("mobile/Android", device)
        self.assertNotIn("desktop", device)

    def test_as_of_switches_from_pending_to_a_measured_zero(self):
        def review(plan):
            return next(r["secondary"] for r in plan["decision_metrics"]
                        if placement(r) == ("ad_12", "scope_29"))
        before = review(self.plan("case_01"))
        after = review(self.plan("case_01", as_of="2026-06-08"))
        self.assertEqual((before["status"], before["value"], before["meets_limit"]),
                         ("pending", None, None))
        self.assertEqual((after["status"], after["value"], after["meets_limit"]),
                         ("confirmed", 0, True))

    def test_aggregates_counts_instead_of_averaging_rates(self):
        records = [{"audits": {"m": dict(numerator=n, denominator=d,
                                         window_days=7, settles_on=None)}}
                   for n, d in [(1, 10), (4, 90)]]
        result = audit({"question": ""}, records, "m", "<=", 5)
        self.assertEqual(result["value"], 5)
        self.assertTrue(result["meets_limit"])
        self.assertFalse(comparison(5001, 100000, "<=", 5))
        self.assertTrue(comparison(5, 100, ">=", 5))
        self.assertIsNone(comparison(0, 0, "<=", 5))

    def test_signed_reconciliation_overrides_newer_operational_dashboard(self):
        def outcome(key):
            return next(m["qualifying_outcomes"] for m in self.plan(key)["decision_metrics"]
                        if m["ad_variant_id"] == "ad_01" and m["qualifying_outcomes"] is not None)
        self.assertEqual(outcome("case_164"), 23)
        self.assertEqual(outcome("case_323"), 13)

    def test_shared_terms_dont_double_the_group_limit(self):
        result = self.plan("case_82")
        self.assertEqual(sorted(a["allocation_usd"] for a in result["allocations"]), [38, 72])
        self.assertEqual(result["unallocated_budget_usd"], 15)

    def test_floor_whole_outcomes_before_comparing_full_reservations(self):
        plan = self.plan("case_54")
        self.assertEqual(len(plan["allocations"]), 1)
        row = plan["allocations"][0]
        self.assertEqual((row["allocation_usd"], row["projected_outcomes"]), (150, 11))
        self.assertEqual(plan["unallocated_budget_usd"], 10)
        self.assertEqual(self.plan("case_470")["allocations"], [])

    def test_net_contribution_changes_the_winner(self):
        high = self.plan("case_36")
        low = self.plan("case_532")
        self.assertNotEqual(high["allocations"][0]["ad_variant_id"],
                            low["allocations"][0]["ad_variant_id"])
        self.assertEqual(self.plan("case_59")["decision_metrics"][0]["primary"]["value"], 46.65)

    def test_projection_requires_express_permission_for_pooled_limits(self):
        for name, orders, balance in [("case_293", 20, 0), ("case_442", 17, 20)]:
            plan, trace = plan_case(self.questions[name], DATA)
            self.assertTrue(trace["constraints"]["account_guardrail"]["meets_limit"])
            self.assertEqual(sum(a["projected_outcomes"] for a in plan["allocations"]), orders)
            self.assertEqual(plan["unallocated_budget_usd"], balance)

    def test_worst_case_is_not_presented_as_a_settled_audit(self):
        for name, worst_case, allowed in [("case_642", 2, True), ("case_643", 3, False)]:
            result = self.plan(name)
            review = next(m["secondary"] for m in result["decision_metrics"]
                          if "worst_case_pct" in m["secondary"])
            self.assertEqual(review["source_status"], "pending")
            self.assertEqual(review["status"], "projected")
            self.assertEqual(review["worst_case_pct"], worst_case)
            self.assertEqual(review["meets_limit"], allowed)
            self.assertEqual(result["allocations"][0]["ad_variant_id"] == "ad_191", allowed)

    def test_latest_pending_report_invalidates_earlier_pass(self):
        result = self.plan("case_189")
        metric = next(m for m in result["decision_metrics"] if m["ad_variant_id"] == "ad_140")
        self.assertEqual(metric["secondary"]["status"], "pending")
        self.assertFalse(any(a["ad_variant_id"] == "ad_140" for a in result["allocations"]))
