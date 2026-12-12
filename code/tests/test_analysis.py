"""Cross-request regressions for creative eligibility, measurement and test quotes."""
import csv
import unittest
from pathlib import Path

from next_dollar.analysis import enrich_plan
from next_dollar.core import plan_case


DATA = Path(__file__).resolve().parents[2] / "dataset"


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = {}
        for name in ("sample_marketing_requests", "marketing_requests"):
            with (DATA / f"{name}.csv").open(encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f):
                    cls.requests[row["case_id"]] = row

    def run_case(self, number):
        req = self.requests[f"case_{number:02d}"]
        plan, trace = plan_case(req, DATA)
        rollout = list(plan["allocations"])
        unused = plan["unallocated_budget_usd"]
        enrich_plan(req, DATA, plan, trace)
        self.assertEqual(rollout, plan["allocations"])
        self.assertEqual(unused, plan["unallocated_budget_usd"])
        self.assertEqual(trace["events"][-1]["tool"], "inspect_creative")
        return plan

    def proposal(self, number):
        tests = [c for c in self.run_case(number)["comparisons"] if c["status"] == "proposed"]
        self.assertEqual(len(tests), 1)
        self.assertEqual(len(tests[0]["arms"]), 2)
        self.assertEqual(len(tests[0]["varied"]), 1)
        return tests[0]

    def test_quarantines_pending_results_and_shows_both_completed_arms(self):
        result, test = self.run_case(1)["comparisons"]
        self.assertEqual(result["arms"], ["arm_01", "arm_02"])
        self.assertIn("3/25", result["finding"])
        self.assertIn("1/25", result["finding"])
        self.assertNotIn("Seattle", result["finding"])
        self.assertIn("Seattle", test["held_fixed"][0])
        self.assertIn("<= 10%", test["decision_rule"])

    def test_both_arms_are_priced_after_rollout(self):
        for case, remaining, fits in [(636, 60, True), (637, 30, False)]:
            test = self.proposal(case)
            self.assertEqual(test["estimated_cost_usd"], 50)
            self.assertEqual(test["available_for_test_usd"], remaining)
            self.assertIs(test["fits_budget"], fits)
            self.assertNotIn("fits_deadline", test)

    def test_setup_fee_is_counted_once(self):
        for case, fits in [(50, True), (88, False)]:
            test = self.proposal(case)
            self.assertEqual(test["estimated_cost_usd"], 50)
            self.assertIn("USD 6 setup", test["decision_rule"])
            self.assertIs(test["fits_budget"], fits)

    def test_reporting_lag_and_roster_are_binding(self):
        for case, cost, fits in [(138, 46, True), (426, 46, False), (433, 22, True), (459, 22, False)]:
            with self.subTest(case=case):
                test = self.proposal(case)
                self.assertEqual(test["estimated_cost_usd"], cost)
                self.assertTrue(test["fits_budget"])
                self.assertIs(test["fits_deadline"], fits)
                self.assertEqual("Do not book" in test["decision_rule"], not fits)

    def test_same_master_different_served_segments(self):
        short = self.run_case(249)
        full = self.run_case(394)
        self.assertEqual(short["allocations"][0]["ad_variant_id"], "ad_192")
        self.assertEqual(full["allocations"][0]["ad_variant_id"], "ad_193")
        self.assertNotIn("working pickup-time selector", short["creative_recommendations"][0]["reference"])
        self.assertIn("working pickup-time selector", full["creative_recommendations"][0]["reference"])

    def test_locked_storefront_cannot_borrow_crop_approval(self):
        allowed = self.run_case(638)
        denied = self.run_case(639)
        self.assertEqual(allowed["allocations"][0]["ad_variant_id"], "ad_188")
        self.assertIn("top 76%", allowed["creative_recommendations"][0]["proposed_change"])
        self.assertFalse(denied["allocations"])
        self.assertIn("Waluj", denied["creative_recommendations"][0]["reference"])

    def test_no_pooling_repeat_shoppers(self):
        plan = self.run_case(52)
        self.assertIn("do not pool", plan["comparisons"][0]["finding"])
        self.assertIn("top 76%", plan["creative_recommendations"][0]["proposed_change"])

    def test_blocked_creative_still_names_the_approved_product(self):
        plan = self.run_case(513)
        self.assertFalse(plan["allocations"])
        self.assertEqual(plan["creative_recommendations"][0]["ad_variant_id"], "ad_101")

    def test_surviving_viewers_are_not_a_control_group(self):
        plan = self.run_case(236)
        edit = plan["creative_recommendations"][-1]
        self.assertIn("CTA clicks per 100 starts", edit["reference"])
        self.assertIn("not randomized", edit["reference"])
        self.assertIn("selector", edit["proposed_change"])


if __name__ == "__main__":
    unittest.main()
