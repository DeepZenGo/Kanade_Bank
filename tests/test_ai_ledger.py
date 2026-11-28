"""Regression checks for repeated AI writes, observed cash flow, and salary estimates."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from youyu import execute


class LedgerContract(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "ledger.sqlite3"
        self.plan = {
            "opening_date": "2026-11-15", "opening_balance_cents": 1200000,
            "monthly_income_cents": 800000, "monthly_income_overrides": {"2026-12": 700000},
            "fixed_expenses": [{"id": "rent", "name": "房租", "color": "#876543", "amount_cents": 500000}],
            "minimum_savings_cents": [300000], "goal_cents": None,
        }
        self.period = {"month": "2026-11", "as_of": "2026-11-21"}

    def test_empty_review_is_read_only_and_missing_actuals_stay_unknown(self):
        with self.assertRaises(ValueError):
            execute("report", self.period, self.db)
        self.assertFalse(self.db.exists())
        execute("set_plan", {"expected_revision": 0, "plan": self.plan}, self.db)
        report = execute("report", self.period, self.db)
        self.assertEqual(report["coverage"]["first_day"], "2026-11-15")
        self.assertEqual(report["coverage"]["record_status"], "no_entries")
        self.assertIsNone(report["actual"]["net_savings_cents"])

    def test_retry_then_forecast_never_books_the_planned_salary_or_purchase(self):
        execute("set_plan", {"expected_revision": 0, "plan": self.plan}, self.db)
        transaction = {"id": "receipt-1", "date": "2026-11-17", "kind": "expense",
                       "amount_cents": 20000, "category": "日常"}
        for _ in range(2):
            execute("record", {"transaction": transaction}, self.db)
        forecast = execute("simulate", {"as_of": self.period["as_of"], "horizon_months": 1,
                                        "price_cents": 20000, "monthly_extra_cents": 60000}, self.db)
        self.assertEqual(forecast["start_balance_cents"], 1180000)
        self.assertEqual(forecast["months"][0]["balances_cents"],
                         {"baseline": 1380000, "once": 1360000, "recurring": 1320000})
        self.assertEqual(forecast["minimum_savings"][0]["shortfall_months"],
                         [{"month": "2026-12", "gap_cents": 100000}])
        actual = execute("report", self.period, self.db)["actual"]
        self.assertEqual(actual["transaction_ids"], ["receipt-1"])
        self.assertEqual(actual["expense_cents"], 20000)
        self.assertEqual(actual["income_cents"], 0)


if __name__ == "__main__":
    unittest.main()
