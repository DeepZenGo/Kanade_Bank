"""Tests for zero-UI conversational API, receipts, patch_plan, batching, WAL, CLI text, MCP, and Hermes skill installer."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from youyu import cli, execute
import youyu_mcp
from youyu_store import open_db


def base_plan(**overrides):
    plan = {
        "opening_date": "2026-11-01",
        "opening_balance_cents": 1200000,
        "monthly_income_cents": 800000,
        "monthly_income_overrides": {},
        "fixed_expenses": [
            {"id": "rent", "name": "房租", "amount_cents": 320000, "color": "#7965a8"},
            {"id": "commute", "name": "通勤月票", "amount_cents": 60000, "color": "#368591"},
        ],
        "minimum_savings_cents": [200000],
        "goal_cents": 5000000,
        "goal_deadline_month": "2027-11",
        "daily_budget_cents": 300000,
        "one_off_events": [
            {"id": "bonus11", "month": "2026-11", "kind": "income", "amount_cents": 150000, "name": "项目奖金"},
        ],
    }
    plan.update(overrides)
    return plan


class ConversationalLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.db = self.tmp / "ledger.sqlite3"

    def test_cold_start_status_is_read_only_and_guides_setup(self):
        st = execute("status", {"as_of": "2026-11-28"}, self.db)
        self.assertFalse(st["initialized"])
        self.assertFalse(self.db.exists())
        self.assertIn("尚未初始化", st["summary_text"])
        self.assertTrue(len(st["required_setup_fields"]) >= 4)

    def test_record_backward_compat_and_standardized_receipt_with_hints(self):
        execute("set_plan", {"expected_revision": 0, "plan": base_plan()}, self.db)

        # Legacy call without receipt_mode returns raw tx dict (100% backward compatible)
        raw = execute("record", {
            "transaction": {
                "id": "tx-01", "date": "2026-11-28", "kind": "expense",
                "amount_cents": 2800, "category": "餐饮", "note": "午餐",
            }
        }, self.db)
        self.assertEqual(raw["id"], "tx-01")
        self.assertNotIn("receipt", raw)

        # Compact receipt call on new transaction
        res = execute("record", {
            "transaction": {
                "id": "tx-02", "date": "2026-11-28", "kind": "expense",
                "amount_cents": 1800, "category": "餐饮", "note": "瑞幸",
            },
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertFalse(res["idempotent_replay"])
        st = res["receipt"]["status"]
        self.assertEqual(st["today"]["expense_cents"], 4600)
        self.assertEqual(st["today"]["entry_count"], 2)
        self.assertEqual(st["month_summary"]["expense_cents"], 4600)
        self.assertEqual(st["budget"]["daily_remaining_cents"], 295400)
        # Nov has 30 days -> 28, 29, 30 = 3 days remaining -> 295400 // 3 = 98466
        self.assertEqual(st["budget"]["days_remaining_in_month"], 3)
        self.assertEqual(st["budget"]["daily_allowance_cents"], 98466)
        self.assertEqual(st["balance"]["current_balance_cents"], 1195400)
        self.assertIn("已记一笔：支出 ¥18.00", res["summary_text"])
        self.assertIn("今日支出：¥46.00（2 笔）", res["summary_text"])
        self.assertIn("日均可用 ¥984.66", res["summary_text"])

        # Idempotent retry with same ID reports replay and does not double-count
        replay = execute("record", {
            "transaction": {
                "id": "tx-02", "date": "2026-11-28", "kind": "expense",
                "amount_cents": 1800, "category": "餐饮", "note": "瑞幸",
            },
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["receipt"]["status"]["today"]["expense_cents"], 4600)
        self.assertTrue(any(h["code"] == "idempotent_replay" for h in replay["receipt"]["hints"]))

        # Different ID with same date/kind/amount/category triggers possible_duplicate hint
        dup = execute("record", {
            "transaction": {
                "id": "tx-03", "date": "2026-11-28", "kind": "expense",
                "amount_cents": 1800, "category": "餐饮", "note": "又一杯",
            },
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertTrue(any(h["code"] == "possible_duplicate" for h in dup["receipt"]["hints"]))
        self.assertIn("疑似重复" if "疑似重复" in dup["summary_text"] else "同日同金额同分类已有流水", dup["summary_text"])

        # Unlinked expense matching pending fixed bill emits possible_fixed_bill_match hint
        rent_unlinked = execute("record", {
            "transaction": {
                "id": "tx-rent", "date": "2026-11-28", "kind": "expense",
                "amount_cents": 320000, "category": "居住", "note": "交房租",
            },
            "receipt_mode": "detailed",
            "as_of": "2026-11-28",
        }, self.db)
        hints = rent_unlinked["receipt"]["hints"]
        self.assertTrue(any(h["code"] == "possible_fixed_bill_match" and h["suggested_link"] == "fixed:rent" for h in hints))
        self.assertIn("本月主要支出", rent_unlinked["summary_text"])
        self.assertIn("最近流水", rent_unlinked["summary_text"])

        # Correcting to link fixed:rent clears pending fixed bill and stops daily budget over-deduction
        orig = rent_unlinked["transaction"]
        fixed_linked = dict(orig, linked_plan_item="fixed:rent")
        corrected = execute("correct", {
            "expected_original": orig,
            "replacement": fixed_linked,
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(corrected["receipt"]["status"]["budget"]["daily_spent_cents"], 6400)
        self.assertEqual(corrected["receipt"]["status"]["pending_bills"]["fixed_count"], 1)
        self.assertFalse(any(h["code"] == "possible_fixed_bill_match" for h in corrected["receipt"]["hints"]))

    def test_backdated_entry_receipt_and_cross_month_context(self):
        execute("set_plan", {"expected_revision": 0, "plan": base_plan(opening_date="2026-10-01")}, self.db)
        res = execute("record", {
            "transaction": {
                "id": "oct-1", "date": "2026-10-15", "kind": "expense",
                "amount_cents": 5000, "category": "交通", "note": "补记打车",
            },
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        rc = res["receipt"]
        # Today (11-28) has 0 spend, while backdated day (10-15) and month (2026-10) report 5000
        self.assertEqual(rc["status"]["today"]["expense_cents"], 0)
        self.assertEqual(rc["entry_day_summary"]["date"], "2026-10-15")
        self.assertEqual(rc["entry_day_summary"]["expense_cents"], 5000)
        self.assertEqual(rc["entry_month_summary"]["month"], "2026-10")
        self.assertEqual(rc["entry_month_summary"]["expense_cents"], 5000)
        self.assertIn("记账日 2026-10-15", res["summary_text"])
        self.assertIn("记账月 2026-10", res["summary_text"])

    def test_record_batch_atomic_commit_and_rollback(self):
        execute("set_plan", {"expected_revision": 0, "plan": base_plan()}, self.db)
        # Batch with an invalid date predating opening_date must roll back completely
        with self.assertRaises(ValueError):
            execute("record_batch", {
                "transactions": [
                    {"id": "b-1", "date": "2026-11-10", "kind": "expense", "amount_cents": 1200, "category": "餐饮"},
                    {"id": "b-2", "date": "2026-10-20", "kind": "expense", "amount_cents": 2800, "category": "交通"},
                ],
                "as_of": "2026-11-28",
            }, self.db)
        self.assertEqual(execute("entries", {}, self.db), [])

        # Valid batch commits atomically and returns a single aggregated receipt
        res = execute("record_batch", {
            "transactions": [
                {"id": "b-1", "date": "2026-11-28", "kind": "expense", "amount_cents": 1200, "category": "餐饮", "note": "早饭"},
                {"id": "b-2", "date": "2026-11-28", "kind": "expense", "amount_cents": 2800, "category": "交通", "note": "打车"},
                {"id": "b-3", "date": "2026-11-28", "kind": "expense", "amount_cents": 6500, "category": "学习", "note": "买书"},
            ],
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(res["count"], 3)
        self.assertEqual(res["receipt"]["status"]["today"]["expense_cents"], 10500)
        self.assertIn("已批量入账 3 笔", res["summary_text"])

    def test_patch_plan_partial_updates_locking_and_snapshot(self):
        execute("set_plan", {
            "expected_revision": 0,
            "plan": base_plan(
                opening_date="2026-10-15",
                opening_month_remaining={"income_cents": 0, "fixed_expense_ids": ["rent", "commute"], "daily_budget_cents": 150000},
            ),
            "effective_month": "2026-10",
        }, self.db)

        # Revision conflict must fail
        with self.assertRaises(ValueError):
            execute("patch_plan", {
                "expected_revision": 2,
                "patch": {"daily_budget_cents": 250000},
            }, self.db)

        # Patch scalar + update existing fixed expense (inheriting name/color) + add new fixed + remove commute + clear/set overrides
        patched = execute("patch_plan", {
            "expected_revision": 1,
            "effective_month": "2026-11",
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
            "patch": {
                "daily_budget_cents": 250000,
                "upsert_fixed_expenses": [
                    {"id": "rent", "amount_cents": 350000},
                    {"id": "gym", "name": "健身房", "amount_cents": 20000},
                ],
                "remove_fixed_expense_ids": ["commute"],
                "upsert_one_off_events": [
                    {"id": "yearend", "month": "2026-12", "kind": "income", "amount_cents": 1000000, "name": "年终奖"},
                ],
                "set_monthly_income_overrides": {"2026-12": 900000},
            },
        }, self.db)
        self.assertEqual(patched["revision"], 2)
        plan = patched["plan"]
        self.assertEqual(plan["daily_budget_cents"], 250000)
        fixed_map = {x["id"]: x for x in plan["fixed_expenses"]}
        self.assertEqual(set(fixed_map), {"rent", "gym"})
        self.assertEqual(fixed_map["rent"]["name"], "房租")
        self.assertEqual(fixed_map["rent"]["amount_cents"], 350000)
        self.assertEqual(plan["opening_month_remaining"]["fixed_expense_ids"], ["rent"])
        self.assertEqual(plan["monthly_income_overrides"]["2026-12"], 900000)
        self.assertIn("已局部更新计划（版本 v2）", patched["summary_text"])

        # Historical October snapshot preserved its original 3200+600=3800 fixed expenses
        oct_rep = execute("report", {"month": "2026-10", "as_of": "2026-11-28"}, self.db)
        self.assertEqual(oct_rep["planned"]["basis"], "month_plan_snapshot")
        self.assertEqual(oct_rep["planned"]["fixed_expenses_cents"], 380000)

        # Removing an income override by setting null works
        patched2 = execute("patch_plan", {
            "expected_revision": 2,
            "patch": {"set_monthly_income_overrides": {"2026-12": None}},
        }, self.db)
        self.assertEqual(patched2["plan"]["monthly_income_overrides"], {})

    def test_entries_filtering_and_text_reports_and_edge_cases(self):
        execute("set_plan", {"expected_revision": 0, "plan": base_plan(goal_cents=0, daily_budget_cents=5000)}, self.db)
        execute("record_batch", {
            "transactions": [
                {"id": "e1", "date": "2026-11-05", "kind": "expense", "amount_cents": 3000, "category": "餐饮", "note": "咖啡"},
                {"id": "e2", "date": "2026-11-10", "kind": "expense", "amount_cents": 4000, "category": "餐饮", "note": "聚餐"},
                {"id": "e3", "date": "2026-11-15", "kind": "income", "amount_cents": 800000, "category": "工资", "note": "11月薪资", "linked_plan_item": "income:salary"},
            ],
            "as_of": "2026-11-28",
        }, self.db)

        # Filter by category + keyword + order desc + limit
        found = execute("entries", {"category": "餐饮", "keyword": "咖啡", "order": "desc", "limit": 5}, self.db)
        self.assertEqual([x["id"] for x in found], ["e1"])
        recent2 = execute("entries", {"order": "desc", "limit": 2}, self.db)
        self.assertEqual([x["id"] for x in recent2], ["e3", "e2"])

        # Budget exceeded + goal_cents=0 no ZeroDivisionError
        st = execute("status", {"as_of": "2026-11-28", "detail": "detailed"}, self.db)
        self.assertEqual(st["budget"]["daily_over_cents"], 2000)
        self.assertEqual(st["budget"]["daily_allowance_cents"], 0)
        self.assertTrue(st["goal"]["achieved"])
        self.assertTrue(any(a["code"] == "daily_budget_exceeded" for a in st["alerts"]))

        # Report and simulate with include_text=True
        rep = execute("report", {"month": "2026-11", "as_of": "2026-11-28", "include_text": True}, self.db)
        self.assertIn("【2026-11 月度账本报告】", rep["summary_text"])
        self.assertIn("支出分类", rep["summary_text"])

        sim = execute("simulate", {
            "as_of": "2026-11-28", "price_cents": 599900, "horizon_months": 12,
            "annual_return_percent": 3.5, "include_text": True,
        }, self.db)
        self.assertIn("【买前试算 · 12 个月】", sim["summary_text"])
        self.assertIn("走势关键节点", sim["summary_text"])
        self.assertIn("收益情景对照", sim["summary_text"])

    def test_wal_concurrent_read_write_and_youyu_db_env(self):
        with mock.patch.dict(os.environ, {"YOUYU_DB": str(self.db)}):
            execute("set_plan", {"expected_revision": 0, "plan": base_plan()})
            execute("record", {
                "transaction": {"id": "w1", "date": "2026-11-20", "kind": "expense", "amount_cents": 2500, "category": "餐饮"}
            })

        # Keep a writer connection open while opening a concurrent read-only connection
        writer = open_db(self.db, write=True)
        try:
            mode = writer.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(mode.lower(), "wal")
            reader = open_db(self.db, write=False)
            try:
                rows = reader.execute("SELECT id FROM transactions").fetchall()
                self.assertEqual([r["id"] for r in rows], ["w1"])
            finally:
                reader.close()
        finally:
            writer.close()

    def test_cli_text_format_and_mcp_16_tools_and_overflow_safety(self):
        execute("set_plan", {"expected_revision": 0, "plan": base_plan()}, self.db)

        # CLI --format text status
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli(["--db", str(self.db), "--format", "text", "status", "--as-of", "2026-11-28"])
        self.assertEqual(code, 0)
        self.assertIn("【有余账本总览 · 2026-11-28】", buf.getvalue())

        # CLI --format text record auto-enables compact receipt
        tx_file = self.tmp / "tx.json"
        tx_file.write_text(json.dumps({
            "id": "cli-t1", "date": "2026-11-28", "kind": "expense",
            "amount_cents": 3500, "category": "餐饮", "note": "晚饭",
        }), encoding="utf-8")
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            code2 = cli(["--db", str(self.db), "--format", "text", "record", "--input", str(tx_file), "--as-of", "2026-11-28"])
        self.assertEqual(code2, 0)
        self.assertIn("已记一笔：支出 ¥35.00", buf2.getvalue())

        # MCP exposes all 22 tools (21 ledger tools + on-demand web_ui) and handles status + patch_plan + delete_adjustment cleanly
        session = youyu_mcp.Session(self.db)
        self.addCleanup(session.close)
        session.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools_res = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools_by_name = {t["name"]: t for t in tools_res["result"]["tools"]}
        self.assertEqual(len(tools_by_name), 22)
        self.assertTrue({
            "status", "patch_plan", "record_batch", "delete_adjustment", "web_ui",
            "smart_record", "classify_preview", "stats", "categories", "manage_rules",
        }.issubset(tools_by_name))
        self.assertFalse(tools_by_name["patch_plan"]["annotations"]["idempotentHint"])
        self.assertFalse(tools_by_name["delete_adjustment"]["annotations"]["idempotentHint"])
        self.assertTrue(tools_by_name["delete_adjustment"]["annotations"]["destructiveHint"])
        self.assertTrue(tools_by_name["stats"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools_by_name["categories"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools_by_name["classify_preview"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools_by_name["smart_record"]["annotations"]["idempotentHint"])
        self.assertTrue(tools_by_name["manage_rules"]["annotations"]["destructiveHint"])

        st_call = session.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "status", "arguments": {"as_of": "2026-11-28"}},
        })
        self.assertFalse(st_call["result"]["isError"])
        self.assertIn("summary_text", st_call["result"]["structuredContent"])

    def test_one_off_income_settlement_and_salary_projection(self):
        execute("set_plan", {"expected_revision": 0, "plan": base_plan()}, self.db)
        rep0 = execute("report", {"month": "2026-11", "as_of": "2026-11-10"}, self.db)
        eom0 = rep0["budget_and_bills"]["projected_month_end_fixed_only_cents"]
        self.assertEqual(rep0["budget_and_bills"]["remaining_planned_income_cents"], 800000)

        # Confirm planned one-off income (bonus11 = 1500 yuan): settles one-off without reducing expected salary!
        execute("record", {"transaction": {
            "id": "tx-bonus", "date": "2026-11-10", "kind": "income",
            "amount_cents": 150000, "category": "奖金", "linked_plan_item": "one_off:bonus11",
        }}, self.db)
        rep1 = execute("report", {"month": "2026-11", "as_of": "2026-11-10"}, self.db)
        bb1 = rep1["budget_and_bills"]
        self.assertEqual(bb1["paid_one_off_ids"], ["bonus11"])
        self.assertEqual(bb1["pending_one_off_events"], [])
        self.assertEqual(bb1["remaining_planned_income_cents"], 800000)
        self.assertEqual(bb1["projected_month_end_fixed_only_cents"], eom0)

        # Confirm monthly salary afterwards -> EOM stays exact (no double counting!)
        execute("record", {"transaction": {
            "id": "tx-sal", "date": "2026-11-15", "kind": "income",
            "amount_cents": 800000, "category": "工资", "linked_plan_item": "income:salary",
        }}, self.db)
        rep2 = execute("report", {"month": "2026-11", "as_of": "2026-11-15"}, self.db)
        self.assertEqual(rep2["budget_and_bills"]["remaining_planned_income_cents"], 0)
        self.assertEqual(rep2["budget_and_bills"]["projected_month_end_fixed_only_cents"], eom0)

    def test_snapshot_gap_month_and_backdated_receipt_snapshot_hints(self):
        p_oct = base_plan(
            opening_date="2026-10-01",
            monthly_income_cents=800000,
            fixed_expenses=[{"id": "old_rent", "name": "旧房租", "amount_cents": 300000, "color": "#7965a8"}],
            one_off_events=[],
        )
        execute("set_plan", {"expected_revision": 0, "plan": p_oct, "effective_month": "2026-10"}, self.db)
        execute("patch_plan", {
            "expected_revision": 1,
            "effective_month": "2026-12",
            "patch": {
                "monthly_income_cents": 1200000,
                "remove_fixed_expense_ids": ["old_rent"],
                "upsert_fixed_expenses": [{"id": "new_rent", "name": "新房租", "amount_cents": 450000}],
            },
        }, self.db)

        # Unchanged gap month 2026-11 resolves to 2026-10 snapshot instead of 2026-12 plan
        rep_nov = execute("report", {"month": "2026-11", "as_of": "2026-12-10"}, self.db)
        self.assertEqual(rep_nov["planned"]["basis"], "month_plan_snapshot")
        self.assertEqual(rep_nov["planned"]["income_cents"], 800000)
        self.assertEqual(rep_nov["planned"]["fixed_expenses_cents"], 300000)

        # Backdated entry in 2026-11 matches historical snapshot's old_rent (3000 yuan)
        back = execute("record", {
            "transaction": {
                "id": "nov-rent", "date": "2026-11-12", "kind": "expense",
                "amount_cents": 300000, "category": "居住", "note": "11月房租",
            },
            "receipt_mode": "compact",
            "as_of": "2026-12-10",
        }, self.db)
        self.assertTrue(any(
            h["code"] == "possible_fixed_bill_match" and h["suggested_link"] == "fixed:old_rent"
            for h in back["receipt"]["hints"]
        ))

    def test_invalid_import_no_empty_db_delete_adjustment_and_noop_patch(self):
        # Invalid backup import on fresh path must NOT leave behind an empty SQLite file
        fresh_db = self.tmp / "never_created.sqlite3"
        with self.assertRaises(ValueError):
            execute("import_backup", {"bundle": {"format": "invalid"}}, fresh_db)
        self.assertFalse(fresh_db.exists())

        execute("set_plan", {"expected_revision": 0, "plan": base_plan()}, self.db)
        # No-op patch_plan reports empty changed_fields
        noop = execute("patch_plan", {"expected_revision": 1, "patch": {"daily_budget_cents": 300000}}, self.db)
        self.assertEqual(noop["changed_fields"], [])
        self.assertEqual(noop["revision"], 1)

        # Reconcile then delete_adjustment restores book balance with optimistic locking
        adj = execute("reconcile", {"adjustment": {
            "id": "adj-err", "date": "2026-11-20", "actual_balance_cents": 1500000, "note": "输多一位",
        }}, self.db)
        self.assertEqual(execute("status", {"as_of": "2026-11-28"}, self.db)["balance"]["current_balance_cents"], 1500000)
        with self.assertRaises(ValueError):
            execute("delete_adjustment", {"expected_original": dict(adj, delta_cents=1)}, self.db)
        del_res = execute("delete_adjustment", {
            "expected_original": adj, "receipt_mode": "compact", "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(del_res["deleted"]["id"], "adj-err")
        self.assertIn("已删除余额核对记录", del_res["summary_text"])
        self.assertEqual(del_res["receipt"]["status"]["balance"]["current_balance_cents"], 1200000)
        self.assertEqual(execute("adjustments", {}, self.db), [])

    def test_batch_backdate_text_polish_cli_text_views_and_view_link_fallback(self):
        import errno
        from youyu_web import handle_http_request

        execute("set_plan", {
            "expected_revision": 0,
            "plan": base_plan(opening_date="2026-10-15", opening_balance_cents=-50000),
        }, self.db)

        # Income-only day phrasing & backdated record_batch context
        res = execute("record_batch", {
            "transactions": [
                {"id": "oct-inc", "date": "2026-10-20", "kind": "income", "amount_cents": 800000, "category": "工资"},
            ],
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(res["receipt"]["entry_day_summary"]["date"], "2026-10-20")
        self.assertEqual(res["receipt"]["entry_month_summary"]["month"], "2026-10")

        # Income-only today phrasing avoids "今日支出：¥0.00（1 笔）"
        st_oct = execute("status", {"as_of": "2026-10-20"}, self.db)
        self.assertIn("今日收入：¥8,000.00（1 笔）", st_oct["summary_text"])
        self.assertNotIn("今日支出：¥0.00（1 笔）", st_oct["summary_text"])

        # Mid-month report text includes 自建账日起, income categories, and pending one-offs
        rep_oct = execute("report", {"month": "2026-10", "as_of": "2026-10-20", "include_text": True}, self.db)
        self.assertIn("自建账日起", rep_oct["summary_text"])
        self.assertIn("收入分类", rep_oct["summary_text"])

        # Simulate text translates deadline status cleanly & handles month-0 deficit
        sim_txt = execute("simulate", {
            "as_of": "2026-10-15", "price_cents": 10000, "horizon_months": 12,
            "goal_deadline_month": "2026-10", "annual_return_percent": 3.0, "include_text": True,
        }, self.db)["summary_text"]
        self.assertIn("当前起点", sim_txt)
        self.assertNotIn("第 0 月", sim_txt)
        self.assertNotIn("at_or_past_deadline", sim_txt)
        self.assertIn("每月重复期末", sim_txt)

        # CLI --format text renders entries, adjustments, plan in yuan
        for subcmd, expected_hdr in (("entries", "【流水列表】"), ("adjustments", "【余额核对记录】"), ("plan", "【当前储蓄计划")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli(["--db", str(self.db), "--format", "text", subcmd])
            self.assertEqual(code, 0)
            self.assertIn(expected_hdr, buf.getvalue())

        # write_view falls back cleanly when os.link is unsupported (e.g. FAT32/exFAT USB drive)
        out_html = self.tmp / "usb_snapshot.html"
        with mock.patch("youyu.os.link", side_effect=OSError(errno.EOPNOTSUPP, "not supported")):
            view_res = execute("view", {"month": "2026-10", "as_of": "2026-10-20", "output": str(out_html)}, self.db)
        self.assertEqual(Path(view_res["path"]), out_html.resolve())
        self.assertTrue(out_html.is_file())

        # MCP serve skips blank stdin lines without emitting Parse error
        stdin_bytes = b"\n  \n" + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8") + b"\n"
        fake_in = io.TextIOWrapper(io.BytesIO(stdin_bytes))
        fake_out = io.BytesIO()
        with mock.patch("youyu_mcp.sys.stdin", fake_in), mock.patch("youyu_mcp.sys.stdout", mock.Mock(buffer=fake_out)):
            youyu_mcp.serve(self.db)
        out_lines = [ln for ln in fake_out.getvalue().decode("utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(out_lines), 1)
        self.assertEqual(json.loads(out_lines[0]), {"jsonrpc": "2.0", "id": 1, "result": {}})

        # HTTP delete_adjustment endpoint works
        adj = execute("reconcile", {"adjustment": {
            "id": "web-adj-1", "date": "2026-10-21", "actual_balance_cents": 760000, "note": "web test",
        }}, self.db)
        body = json.dumps({"action": "delete_adjustment", "params": {"expected_original": adj}}).encode("utf-8")
        status, _, raw = handle_http_request(self.db, "POST", "/api/action", body=body)
        self.assertEqual(status.value, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

    def test_portable_hermes_skill_installer_without_touching_home(self):
        script_path = Path(__file__).resolve().parent.parent / "skills" / "youyu-ledger" / "scripts" / "install_hermes_skill.py"
        spec = importlib.util.spec_from_file_location("install_hermes_skill", script_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Dry run creates nothing
        target_link = self.tmp / "hermes_skills" / "youyu-ledger"
        dry = mod.install_skill(target_link, mode="symlink", dry_run=True)
        self.assertEqual(dry["status"], "dry_run")
        self.assertFalse(target_link.exists())

        # Symlink install + idempotent re-run
        res = mod.install_skill(target_link, mode="symlink")
        self.assertEqual(res["status"], "installed")
        self.assertTrue((target_link / "SKILL.md").is_file())
        res2 = mod.install_skill(target_link, mode="symlink")
        self.assertEqual(res2["status"], "already_linked")

        # Copy mode into separate dir
        target_copy = self.tmp / "hermes_skills_copy" / "youyu-ledger"
        res_copy = mod.install_skill(target_copy, mode="copy")
        self.assertEqual(res_copy["status"], "installed")
        self.assertTrue((target_copy / "SKILL.md").is_file())
        self.assertTrue((target_copy / "references" / "hermes-setup.md").is_file())

        # YAML snippet resolves paths cleanly and includes optional YOUYU_DB
        snippet = mod.build_mcp_yaml_snippet(python_bin="/usr/bin/python3", db_path=self.db)
        self.assertIn("youyu_mcp.py", snippet)
        self.assertIn("YOUYU_DB:", snippet)


if __name__ == "__main__":
    unittest.main()
