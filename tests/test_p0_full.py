"""Comprehensive P0 acceptance tests covering store, report, simulate, CLI, MCP, and local web sync."""

from http import HTTPStatus
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from youyu import cli, execute
import youyu_mcp
from youyu_store import APPLICATION_ID
from youyu_web import handle_http_request


def make_plan(**overrides):
    plan = {
        "opening_date": "2026-11-01",
        "opening_balance_cents": 1200000,
        "monthly_income_cents": 800000,
        "monthly_income_overrides": {},
        "fixed_expenses": [
            {"id": "rent", "name": "房租", "amount_cents": 320000, "color": "#7965a8"},
            {"id": "insurance", "name": "保险费", "amount_cents": 120000, "color": "#b07829"},
            {"id": "commute", "name": "通勤月票", "amount_cents": 60000, "color": "#368591"},
        ],
        "minimum_savings_cents": [50000, 100000, 200000],
        "goal_cents": 2900000,
    }
    plan.update(overrides)
    return plan


class SpecAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.db = self.tmp / "ledger.sqlite3"

    def test_baseline_three_scenarios_and_four_purchases_spec_numbers(self):
        execute("set_plan", {"expected_revision": 0, "plan": make_plan()}, self.db)
        # Spec §3 table: 12,000 start, 8,000 income, 5,000 fixed -> 3,000/mo, 200 purchase, goal 29,000
        sim = execute(
            "simulate",
            {"as_of": "2026-11-01", "price_cents": 20000, "monthly_extra_cents": 20000, "horizon_months": 12},
            self.db,
        )
        self.assertEqual(sim["months"][0]["balances_cents"], {
            "baseline": 1500000, "once": 1480000, "recurring": 1480000,
        })
        self.assertEqual(sim["scenarios"]["baseline"]["end_balance_cents"], 4800000)
        self.assertEqual(sim["scenarios"]["once"]["end_balance_cents"], 4780000)
        self.assertEqual(sim["scenarios"]["recurring"]["end_balance_cents"], 4560000)
        self.assertEqual(sim["scenarios"]["baseline"]["first_goal_month"], 6)
        self.assertEqual(sim["scenarios"]["once"]["first_goal_month"], 6)
        self.assertEqual(sim["scenarios"]["recurring"]["first_goal_month"], 7)
        self.assertEqual(sim["scenarios"]["recurring"]["delay_months"], 1)

        # Spec §6: 4 purchases of 200/mo -> 800/mo, 9,600/yr less, goal delayed from month 6 to 8
        sim4 = execute(
            "simulate",
            {"as_of": "2026-11-01", "price_cents": 20000, "monthly_extra_cents": 80000, "horizon_months": 12},
            self.db,
        )
        self.assertEqual(sim4["scenarios"]["recurring"]["less_saved_cents"], 960000)
        self.assertEqual(sim4["scenarios"]["recurring"]["first_goal_month"], 8)

    def test_zero_investment_deadline_back_calculation_and_zero_point_boundary(self):
        # Spec §6 零投资也能用: 50,000 start, 20,000 inc, 12,000 fixed, 12m -> 146,000; goal 150,000 -> 333.34/mo
        plan = make_plan(
            opening_date="2026-11-01",
            opening_balance_cents=5000000,
            monthly_income_cents=2000000,
            fixed_expenses=[{"id": "living", "name": "固定开支", "amount_cents": 1200000, "color": "#428569"}],
            minimum_savings_cents=[],
            goal_cents=15000000,
            goal_deadline_month="2027-11",
        )
        execute("set_plan", {"expected_revision": 0, "plan": plan}, self.db)
        sim = execute("simulate", {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 12}, self.db)
        self.assertEqual(sim["scenarios"]["baseline"]["end_balance_cents"], 14600000)
        dl = sim["goal_deadline"]
        self.assertEqual(dl["remaining_months"], 12)
        self.assertEqual(dl["gap_cents"], 400000)
        self.assertEqual(dl["extra_monthly_needed_cents"], 33334)  # 333.34 yuan rounded up

        # Spec §6 目标边界: deadline at 0th point must not divide by zero
        sim0 = execute(
            "simulate",
            {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 12, "goal_deadline_month": "2026-11"},
            self.db,
        )
        self.assertEqual(sim0["goal_deadline"]["remaining_months"], 0)
        self.assertEqual(sim0["goal_deadline"]["gap_cents"], 10000000)
        self.assertIsNone(sim0["goal_deadline"]["extra_monthly_needed_cents"])
        self.assertEqual(sim0["goal_deadline"]["status"], "at_or_past_deadline")

    def test_one_off_negative_shock_and_goal_fallback(self):
        # Spec §6 负向冲击: month 3 one-off expense 10,000 -> month 3 = 64,000, month 12 = 136,000
        plan = make_plan(
            opening_date="2026-11-01",
            opening_balance_cents=5000000,
            monthly_income_cents=2000000,
            fixed_expenses=[{"id": "living", "name": "固定开支", "amount_cents": 1200000, "color": "#428569"}],
            minimum_savings_cents=[],
            goal_cents=6500000,
            one_off_events=[
                {"id": "move", "month": "2027-02", "kind": "expense", "amount_cents": 1000000, "name": "搬家费"}
            ],
        )
        execute("set_plan", {"expected_revision": 0, "plan": plan}, self.db)
        sim = execute("simulate", {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 12}, self.db)
        self.assertEqual(sim["months"][2]["balances_cents"]["baseline"], 6400000)
        self.assertEqual(sim["scenarios"]["baseline"]["end_balance_cents"], 13600000)
        # Reached 66,000 at month 2 (>= 65,000), fell to 64,000 at month 3: keeps first hit = 2 and reports fallback = 3
        self.assertEqual(sim["scenarios"]["baseline"]["first_goal_month"], 2)
        self.assertEqual(sim["scenarios"]["baseline"]["fell_below_goal_month"], 3)

    def test_return_scenario_zero_positive_negative_and_bounds(self):
        # Spec §6 收益独立: 50,000 start, 8,000 net/mo, 12% annual -> month 1 gain = 474.44, end = 58,474.44
        plan = make_plan(
            opening_date="2026-11-01",
            opening_balance_cents=5000000,
            monthly_income_cents=2000000,
            fixed_expenses=[{"id": "living", "name": "固定开支", "amount_cents": 1200000, "color": "#428569"}],
            minimum_savings_cents=[],
            goal_cents=None,
        )
        execute("set_plan", {"expected_revision": 0, "plan": plan}, self.db)

        # 0% return identical to baseline
        sim0 = execute(
            "simulate", {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 12, "annual_return_percent": 0}, self.db
        )
        for m in sim0["months"]:
            self.assertEqual(m["return_balances_cents"]["baseline"], m["balances_cents"]["baseline"])
        self.assertEqual(sim0["return_scenario"]["delta_vs_baseline_end_cents"]["baseline"], 0)

        # +12% return
        sim12 = execute(
            "simulate", {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 12, "annual_return_percent": 12}, self.db
        )
        self.assertEqual(sim12["months"][0]["return_gain_cents"]["baseline"], 47444)
        self.assertEqual(sim12["months"][0]["return_balances_cents"]["baseline"], 5847444)

        # Negative return (-12%): below baseline, still above opening
        sim_neg = execute(
            "simulate", {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 12, "annual_return_percent": -12}, self.db
        )
        m1_ret = sim_neg["months"][0]["return_balances_cents"]["baseline"]
        m1_base = sim_neg["months"][0]["balances_cents"]["baseline"]
        self.assertLess(m1_ret, m1_base)
        self.assertGreater(m1_ret, 5000000)

        # <= -100% must be rejected
        with self.assertRaises(ValueError):
            execute("simulate", {"as_of": "2026-11-01", "price_cents": 0, "annual_return_percent": -100}, self.db)

    def test_cash_shortfall_preserves_negative_and_no_debt_interest(self):
        # Spec §6 现金缺口: start 1,000, income 0, fixed 2,000 -> month 1 = -1,000
        plan = make_plan(
            opening_balance_cents=100000,
            monthly_income_cents=0,
            fixed_expenses=[{"id": "cost", "name": "支出", "amount_cents": 200000, "color": "#ba532d"}],
            minimum_savings_cents=[],
            goal_cents=None,
            annual_return_percent=12,
        )
        execute("set_plan", {"expected_revision": 0, "plan": plan}, self.db)
        sim = execute("simulate", {"as_of": "2026-11-01", "price_cents": 0, "horizon_months": 3}, self.db)
        self.assertEqual(sim["months"][0]["balances_cents"]["baseline"], -100000)
        self.assertEqual(sim["scenarios"]["baseline"]["first_deficit_month"], 1)
        # Month 2 starts negative (-1000 + gain from month 1 > 0 -> wait month 1 ret_bal = 100000 + 949 - 200000 = -99051 < 0)
        # Month 2 prev ret_bal < 0 so simulated return gain MUST be 0 (no debt interest!)
        self.assertEqual(sim["months"][1]["return_gain_cents"]["baseline"], 0)

    def test_daily_budget_pending_bill_confirmation_and_mid_month_start(self):
        # Spec §6 预算与待付账单 + 月中开始
        plan = make_plan(
            opening_date="2026-11-15",
            opening_balance_cents=800000,
            monthly_income_cents=800000,
            fixed_expenses=[{"id": "rent", "name": "房租", "amount_cents": 100000, "color": "#7965a8"}],
            daily_budget_cents=200000,
            opening_month_remaining={
                "income_cents": 0,
                "fixed_expense_ids": ["rent"],
                "daily_budget_cents": 200000,
            },
        )
        execute("set_plan", {"expected_revision": 0, "plan": plan}, self.db)

        rep0 = execute("report", {"month": "2026-11", "as_of": "2026-11-16"}, self.db)
        bb0 = rep0["budget_and_bills"]
        self.assertTrue(bb0["is_mid_month_start"])
        self.assertEqual(bb0["projected_month_end_fixed_only_cents"], 700000)
        self.assertEqual(bb0["projected_month_end_with_daily_budget_cents"], 500000)

        # Record 200 yuan daily expense -> daily remaining drops from 2,000 to 1,800
        execute("record", {"transaction": {
            "id": "tx-lunch", "date": "2026-11-16", "kind": "expense", "amount_cents": 20000, "category": "餐饮"
        }}, self.db)
        rep1 = execute("report", {"month": "2026-11", "as_of": "2026-11-16"}, self.db)
        self.assertEqual(rep1["budget_and_bills"]["daily_remaining_cents"], 180000)
        # Projected with daily budget stays 5,000 (200 moved from remaining budget into spent!)
        self.assertEqual(rep1["budget_and_bills"]["projected_month_end_with_daily_budget_cents"], 500000)

        # Confirm pending rent 1,000 yuan -> closing balance drops 1,000, projected month-end stays unchanged!
        bal_before = rep1["actual"]["closing_balance_cents"]
        proj_before = rep1["budget_and_bills"]["projected_month_end_fixed_only_cents"]
        execute("record", {"transaction": {
            "id": "tx-rent", "date": "2026-11-18", "kind": "expense", "amount_cents": 100000,
            "category": "房租", "linked_plan_item": "fixed:rent"
        }}, self.db)
        rep2 = execute("report", {"month": "2026-11", "as_of": "2026-11-20"}, self.db)
        self.assertEqual(rep2["actual"]["closing_balance_cents"], bal_before - 100000)
        self.assertEqual(rep2["budget_and_bills"]["pending_fixed_cents"], 0)
        self.assertEqual(rep2["budget_and_bills"]["projected_month_end_fixed_only_cents"], proj_before)

    def test_correct_delete_reconcile_and_historical_plan_snapshot(self):
        execute("set_plan", {"expected_revision": 0, "plan": make_plan(opening_date="2026-10-01"), "effective_month": "2026-10"}, self.db)
        tx = {"id": "tx-1", "date": "2026-10-10", "kind": "expense", "amount_cents": 15000, "category": "餐饮", "note": "晚餐"}
        saved = execute("record", {"transaction": tx}, self.db)

        # Correct entry
        updated = dict(saved, amount_cents=18000, note="聚餐")
        replaced = execute("correct", {"replacement": updated, "expected_original": saved}, self.db)
        self.assertEqual(replaced["amount_cents"], 18000)

        # Balance reconciliation must NOT count as income or expense
        adj = execute("reconcile", {"adjustment": {
            "id": "adj-1", "date": "2026-10-20", "actual_balance_cents": 1250000, "note": "核对银行卡"
        }}, self.db)
        self.assertEqual(adj["delta_cents"], 1250000 - (1200000 - 18000))
        rep_oct = execute("report", {"month": "2026-10", "as_of": "2026-10-31"}, self.db)
        self.assertEqual(rep_oct["actual"]["closing_balance_cents"], 1250000)
        self.assertEqual(rep_oct["actual"]["income_cents"], 0)
        self.assertEqual(rep_oct["actual"]["expense_cents"], 18000)

        # Update plan in November -> October preserves its historical snapshot!
        nov_plan = make_plan(opening_date="2026-10-01", monthly_income_cents=950000)
        execute("set_plan", {"expected_revision": 1, "plan": nov_plan, "effective_month": "2026-11"}, self.db)
        rep_oct_after = execute("report", {"month": "2026-10", "as_of": "2026-11-30"}, self.db)
        rep_nov_after = execute("report", {"month": "2026-11", "as_of": "2026-11-30"}, self.db)
        self.assertEqual(rep_oct_after["planned"]["basis"], "month_plan_snapshot")
        self.assertEqual(rep_oct_after["planned"]["income_cents"], 800000)
        self.assertEqual(rep_nov_after["planned"]["income_cents"], 950000)

        # Delete entry with conflict protection
        with self.assertRaises(ValueError):
            execute("delete", {"expected_original": saved}, self.db)
        deleted = execute("delete", {"expected_original": replaced}, self.db)
        self.assertEqual(deleted["id"], "tx-1")
        self.assertEqual(execute("entries", {}, self.db), [])

    def test_backup_export_import_protection_and_v1_migration(self):
        # Create a legacy v1 SQLite database manually to verify seamless migration
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE plan (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, document TEXT NOT NULL)")
        conn.execute("CREATE TABLE transactions (id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('income','expense')), amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0), category TEXT NOT NULL, note TEXT NOT NULL)")
        v1_plan = {
            "opening_date": "2026-11-01", "opening_balance_cents": 500000, "monthly_income_cents": 600000,
            "fixed_expenses": [], "minimum_savings_cents": [100000], "goal_cents": None, "monthly_income_overrides": {}
        }
        conn.execute("INSERT INTO plan VALUES(1, 1, ?)", (json.dumps(v1_plan),))
        conn.execute("INSERT INTO transactions VALUES('old-1', '2026-11-02', 'expense', 5000, '餐饮', '')")
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.execute("PRAGMA user_version=1")
        conn.commit()
        conn.close()

        # Read-only open works on v1 without migrating
        rep = execute("report", {"month": "2026-11", "as_of": "2026-11-10"}, self.db)
        self.assertEqual(rep["actual"]["closing_balance_cents"], 495000)

        # Write triggers seamless v1 -> v2 migration
        execute("record", {"transaction": {
            "id": "new-1", "date": "2026-11-05", "kind": "income", "amount_cents": 100000, "category": "兼职"
        }}, self.db)
        bundle = execute("export_backup", {}, self.db)
        self.assertEqual(bundle["format"], "youyu-ledger-backup")
        self.assertEqual(len(bundle["transactions"]), 2)

        # Bad backup does not overwrite existing DB
        with self.assertRaises(ValueError):
            execute("import_backup", {"bundle": {"format": "bad"}, "replace": True}, self.db)
        self.assertEqual(len(execute("entries", {}, self.db)), 2)

        # Import without replace=True refuses to overwrite
        with self.assertRaises(ValueError):
            execute("import_backup", {"bundle": bundle}, self.db)

        # Import into fresh DB succeeds cleanly
        db2 = self.tmp / "restored.sqlite3"
        res = execute("import_backup", {"bundle": bundle}, db2)
        self.assertEqual(res["transaction_count"], 2)
        self.assertEqual(execute("entries", {}, db2), execute("entries", {}, self.db))

    def test_view_snapshot_cli_mcp_and_local_http_server(self):
        execute("set_plan", {"expected_revision": 0, "plan": make_plan()}, self.db)
        execute("record", {"transaction": {
            "id": "cli-1", "date": "2026-11-10", "kind": "expense", "amount_cents": 30000, "category": "购物", "note": "耳机"
        }}, self.db)

        # View HTML snapshot generation
        html_out = self.tmp / "snapshot.html"
        view_res = execute("view", {"month": "2026-11", "as_of": "2026-11-20", "output": str(html_out)}, self.db)
        self.assertEqual(view_res["month"], "2026-11")
        content = html_out.read_text(encoding="utf-8")
        self.assertIn('id="youyu-ai-view"', content)
        self.assertIn("cli-1", content)
        self.assertNotIn("<!--YOUYU-INJECT-->", content)

        # MCP stdio session handshake + tool calls
        session = youyu_mcp.Session(self.db)
        init_res = session.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(init_res["result"]["protocolVersion"], "2025-06-18")
        session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools_res = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in tools_res["result"]["tools"]}
        self.assertTrue({"plan", "set_plan", "record", "correct", "delete", "reconcile", "report", "simulate", "export_backup", "import_backup"}.issubset(tool_names))
        sim_call = session.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "simulate", "arguments": {"as_of": "2026-11-20", "price_cents": 20000, "annual_return_percent": 5}},
        })
        self.assertFalse(sim_call["result"]["isError"])
        self.assertIsNotNone(sim_call["result"]["structuredContent"]["return_scenario"])

        # Local HTTP dispatcher live sync & security guard tests
        status, ctype, raw = handle_http_request(self.db, "GET", "/")
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("text/html", ctype)
        self.assertIn('id="youyu-live-config"', raw.decode("utf-8"))

        status, _, raw = handle_http_request(self.db, "GET", "/api/state?month=2026-11&as_of=2026-11-20")
        self.assertEqual(status, HTTPStatus.OK)
        state = json.loads(raw.decode("utf-8"))
        self.assertTrue(state["ok"])
        self.assertTrue(state["result"]["initialized"])
        self.assertEqual(state["result"]["balance_cents"], 1170000)

        # Record via HTTP API and verify SQLite sync
        post_body = json.dumps({
            "action": "record",
            "params": {"transaction": {
                "id": "web-1", "date": "2026-11-20", "kind": "expense", "amount_cents": 10000, "category": "餐饮"
            }},
        }).encode("utf-8")
        status, _, raw = handle_http_request(
            self.db, "POST", "/api/action",
            headers={"Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1:8765"},
            body=post_body,
        )
        self.assertEqual(status, HTTPStatus.OK)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        self.assertEqual(len(execute("entries", {}, self.db)), 2)

        # Disallowed action (view) over HTTP must fail with 400
        bad_body = json.dumps({"action": "view", "params": {"output": "/tmp/x.html"}}).encode("utf-8")
        status, _, _ = handle_http_request(self.db, "POST", "/api/action", body=bad_body)
        self.assertEqual(status, HTTPStatus.BAD_REQUEST)

        # Cross-origin and DNS rebinding Host requests must be blocked with 403
        status, _, _ = handle_http_request(self.db, "GET", "/api/state", headers={"Origin": "https://evil.example"})
        self.assertEqual(status, HTTPStatus.FORBIDDEN)
        status, _, _ = handle_http_request(self.db, "GET", "/api/state", headers={"Host": "evil.example:8765"})
        self.assertEqual(status, HTTPStatus.FORBIDDEN)

    def test_cli_smoke(self):
        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(buf):
            code = cli(["--db", str(self.db), "describe"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["ok"])
        self.assertIn("reconcile", parsed["result"]["operations"])


if __name__ == "__main__":
    unittest.main()
