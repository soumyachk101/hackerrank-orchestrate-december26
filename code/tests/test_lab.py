import unittest
from copy import deepcopy
from pathlib import Path

from main import read_requests, solve
from next_dollar.lab import BASELINE, SCENARIOS, run_scenario


class EvaluatorLabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = Path(__file__).resolve().parents[2] / "dataset"
        requests = {row["case_id"]: row for row in read_requests(cls.dataset / "sample_marketing_requests.csv")}
        cls.baseline = solve(requests[BASELINE], cls.dataset)
        cls.donor = solve(requests["case_636"], cls.dataset)

    def test_real_evaluator_rejects_each_single_mutation(self):
        expected = {"budget": "exactly reconcile", "scope": "scope is not eligible", "pending": "must be null"}
        for scenario in SCENARIOS:
            key = scenario["id"]
            with self.subTest(scenario=key):
                result = run_scenario(self.baseline, self.donor, key, self.dataset)
                self.assertEqual("pass", result["baseline"])
                self.assertEqual("fail", result["verdict"]["status"])
                self.assertIn(expected[key], " ".join(result["verdict"]["issues"]))
        result = run_scenario(self.baseline, self.donor, "pending", self.dataset)
        self.assertIsNone(result["mutation"]["before"])
        self.assertEqual(0, result["mutation"]["after"])

    def test_lab_does_not_modify_cached_cases(self):
        before = deepcopy((self.baseline, self.donor))
        for scenario in SCENARIOS * 2:
            run_scenario(self.baseline, self.donor, scenario["id"], self.dataset)
        self.assertEqual(before, (self.baseline, self.donor))

    def test_unknown_scenarios_fail(self):
        with self.assertRaises(ValueError):
            run_scenario(self.baseline, self.donor, "invalid", self.dataset)
