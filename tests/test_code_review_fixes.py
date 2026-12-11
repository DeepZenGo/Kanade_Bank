"""Regression tests for code-review fixes across store, report, API, text, MCP, web server, and frontend."""

from http import HTTPStatus
import io
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
import urllib.request

from youyu import ROOT, execute, render_app_html
import youyu_classify
import youyu_mcp
from youyu_store import MAX_CENTS, list_plan_snapshots, open_db
from youyu_text import _source_badge
from youyu_web import (
    OnDemandWebServer,
    WebRuntime,
    _NO_PROXY_OPENER,
    _read_state_file,
    create_server,
    handle_http_request,
    state_file_path,
    stop_web_ui,
)


def make_plan(**overrides):
    plan = {
        "opening_date": "2026-11-01",
        "opening_balance_cents": 100000,
        "monthly_income_cents": 50000,
        "monthly_income_overrides": {},
        "fixed_expenses": [
            {"id": "rent", "name": "房租", "amount_cents": 30000, "color": "#7965a8"},
        ],
        "minimum_savings_cents": [10000, 10000],
        "goal_cents": 150000,
        "daily_budget_cents": 10000,
    }
    plan.update(overrides)
    return plan


class CodeReviewRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.db = self.tmp / "ledger.sqlite3"
        self.addCleanup(lambda: stop_web_ui(self.db))

    def test_invalid_as_of_fails_before_any_db_create_or_write(self):
        # Fresh DB must NOT be created when as_of is invalid
        fresh_db = self.tmp / "fresh_bad_asof.sqlite3"
        with self.assertRaises(ValueError):
            execute(
                "set_plan",
                {"plan": make_plan(), "expected_revision": 0, "receipt_mode": "compact", "as_of": "2026-02-30"},
                fresh_db,
            )
        self.assertFalse(fresh_db.exists())

        # Record with invalid as_of must NOT commit the transaction
        execute("set_plan", {"plan": make_plan(), "expected_revision": 0}, self.db)
        with self.assertRaises(ValueError):
            execute(
                "record",
                {
                    "transaction": {
                        "id": "tx-bad-asof", "date": "2026-11-05", "kind": "expense",
                        "amount_cents": 1000, "category": "餐饮",
                    },
                    "receipt_mode": "compact",
                    "as_of": "not-a-date",
                },
                self.db,
            )
        self.assertEqual(execute("entries", {}, self.db), [])

    def test_patch_plan_validation_rejects_null_fixed_ids_and_empty_color(self):
        execute("set_plan", {"plan": make_plan(), "expected_revision": 0}, self.db)

        # Must raise ValueError (not unhandled TypeError)
        with self.assertRaises(ValueError):
            execute(
                "patch_plan",
                {
                    "expected_revision": 1,
                    "patch": {
                        "opening_month_remaining": {"fixed_expense_ids": None},
                        "remove_fixed_expense_ids": ["rent"],
                    },
                },
                self.db,
            )

        # Explicitly passing empty color on a new fixed expense must be rejected consistently
        with self.assertRaises(ValueError):
            execute(
                "patch_plan",
                {
                    "expected_revision": 1,
                    "patch": {
                        "upsert_fixed_expenses": [
                            {"id": "net", "name": "宽带", "amount_cents": 5000, "color": ""},
                        ],
                    },
                },
                self.db,
            )

    def test_snapshot_ordering_and_stale_revision_protection(self):
        p1 = make_plan(opening_date="2026-10-01", monthly_income_cents=800000)
        execute("set_plan", {"plan": p1, "expected_revision": 0, "effective_month": "2026-10"}, self.db)
        p2 = make_plan(opening_date="2026-10-01", monthly_income_cents=900000)
        execute("set_plan", {"plan": p2, "expected_revision": 1, "effective_month": "2026-12"}, self.db)

        # Cannot back-write effective_month earlier than an existing newer snapshot
        with self.assertRaises(ValueError):
            execute(
                "patch_plan",
                {"expected_revision": 2, "effective_month": "2026-11", "patch": {"monthly_income_cents": 850000}},
                self.db,
            )

        # Patching without effective_month updates the latest active snapshot (2026-12) instead of leaving it stale
        execute("patch_plan", {"expected_revision": 2, "patch": {"monthly_income_cents": 950000}}, self.db)
        rep_oct = execute("report", {"month": "2026-10", "as_of": "2026-12-10"}, self.db)
        rep_dec = execute("report", {"month": "2026-12", "as_of": "2026-12-10"}, self.db)
        self.assertEqual(rep_oct["planned"]["income_cents"], 800000)
        self.assertEqual(rep_dec["planned"]["income_cents"], 950000)

        # Stale expected_revision (0 when current is 3) must fail even if plan matches current
        current_plan = execute("plan", {}, self.db)["plan"]
        with self.assertRaises(ValueError):
            execute("set_plan", {"plan": current_plan, "expected_revision": 0}, self.db)

    def test_simulate_fell_below_bounded_return_unknown_and_duplicate_floors(self):
        plan = make_plan(
            opening_date="2026-11-01",
            opening_balance_cents=100000,
            monthly_income_cents=50000,
            fixed_expenses=[{"id": "rent", "name": "房租", "amount_cents": 30000, "color": "#7965a8"}],
            minimum_savings_cents=[10000, 10000],
            goal_cents=150000,
            one_off_events=[
                {"id": "big", "month": "2028-02", "kind": "expense", "amount_cents": 300000, "name": "大额支出"}
            ],
        )
        execute("set_plan", {"plan": plan, "expected_revision": 0}, self.db)

        sim_fast = execute(
            "simulate",
            {"as_of": "2026-11-05", "price_cents": 100, "monthly_extra_cents": 100, "horizon_months": 12},
            self.db,
        )
        sim_slow = execute(
            "simulate",
            {"as_of": "2026-11-05", "price_cents": 100, "monthly_extra_cents": 18000, "horizon_months": 12},
            self.db,
        )
        # Baseline fell_below_goal_month must stay within horizon_months and not depend on recurring speed
        self.assertIsNone(sim_fast["scenarios"]["baseline"]["fell_below_goal_month"])
        self.assertIsNone(sim_slow["scenarios"]["baseline"]["fell_below_goal_month"])

        # Duplicate minimum_savings_cents entries must not share the same dict object
        self.assertEqual(len(sim_fast["minimum_savings"]), 2)
        self.assertIsNot(sim_fast["minimum_savings"][0], sim_fast["minimum_savings"][1])

        # Unknown income inside horizon sets total_return_cents to None rather than a partial integer sum
        plan_unknown = make_plan(
            monthly_income_cents=None,
            monthly_income_overrides={"2026-12": 50000},
            annual_return_percent=6.0,
        )
        execute("set_plan", {"plan": plan_unknown, "expected_revision": 1}, self.db)
        sim_unk = execute(
            "simulate",
            {"as_of": "2026-11-05", "price_cents": 0, "horizon_months": 3},
            self.db,
        )
        self.assertIsNone(sim_unk["return_scenario"]["end_balances_cents"]["baseline"])
        self.assertIsNone(sim_unk["return_scenario"]["total_return_cents"]["baseline"])

    def test_non_salary_unlinked_income_does_not_reduce_remaining_salary(self):
        execute("set_plan", {"plan": make_plan(monthly_income_cents=800000), "expected_revision": 0}, self.db)
        execute(
            "record",
            {
                "transaction": {
                    "id": "refund-1", "date": "2026-11-05", "kind": "income",
                    "amount_cents": 20000, "category": "退款/AA", "note": "聚餐AA",
                }
            },
            self.db,
        )
        rep = execute("report", {"month": "2026-11", "as_of": "2026-11-10"}, self.db)
        self.assertEqual(rep["budget_and_bills"]["remaining_planned_income_cents"], 800000)

        # Unlinked salary still offsets expected monthly income
        execute(
            "record",
            {
                "transaction": {
                    "id": "sal-1", "date": "2026-11-15", "kind": "income",
                    "amount_cents": 800000, "category": "工资",
                }
            },
            self.db,
        )
        rep2 = execute("report", {"month": "2026-11", "as_of": "2026-11-15"}, self.db)
        self.assertEqual(rep2["budget_and_bills"]["remaining_planned_income_cents"], 0)

    def test_record_batch_receipt_does_not_double_count_duplicates_or_replays(self):
        execute("set_plan", {"plan": make_plan(), "expected_revision": 0}, self.db)
        tx = {"id": "dup-1", "date": "2026-11-10", "kind": "expense", "amount_cents": 5000, "category": "餐饮"}
        res = execute("record_batch", {"transactions": [tx, tx], "as_of": "2026-11-10"}, self.db)
        first_line = res["summary_text"].splitlines()[0]
        self.assertIn("新增 1 笔，1 笔幂等命中", first_line)
        self.assertIn("支出 ¥50.00", first_line)
        self.assertNotIn("¥100.00", first_line)

        # Pure replay of the same batch reports ¥0.00 newly booked
        res2 = execute("record_batch", {"transactions": [tx], "as_of": "2026-11-10"}, self.db)
        self.assertIn("本次新增 ¥0.00", res2["summary_text"].splitlines()[0])

    def test_render_app_html_escapes_title(self):
        html = render_app_html(title='<script>alert("xss")</script>')
        self.assertNotIn('<title><script>alert("xss")</script></title>', html)
        self.assertIn("&lt;script&gt;", html)

    def test_web_security_token_content_type_origin_and_as_of_validation(self):
        execute("set_plan", {"plan": make_plan(), "expected_revision": 0}, self.db)
        server = OnDemandWebServer(self.db, default_port=0, default_idle_timeout=60)
        self.addCleanup(server.stop)
        info = server.start(port=0, idle_timeout_seconds=60)
        url = info["url"]
        sfile = state_file_path(self.db)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(sfile.parent.stat().st_mode), 0o700)
        token = json.loads(sfile.read_text(encoding="utf-8"))["shutdown_token"]

        # 1. Invalid as_of in /api/state must return 400 (not 200 clamped)
        with self.assertRaises(HTTPError) as ctx:
            _NO_PROXY_OPENER.open(url + "api/state?as_of=0000", timeout=2.0)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # 2. POST /api/action without X-Youyu-Token -> 403
        action_body = json.dumps({"action": "plan", "params": {}}).encode("utf-8")
        req_no_tok = urllib.request.Request(
            url + "api/action",
            data=action_body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(HTTPError) as ctx:
            _NO_PROXY_OPENER.open(req_no_tok, timeout=2.0)
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # 3. POST /api/action with wrong Content-Type -> 415
        req_bad_ct = urllib.request.Request(
            url + "api/action",
            data=action_body,
            method="POST",
            headers={"Content-Type": "text/plain", "X-Youyu-Token": token},
        )
        with self.assertRaises(HTTPError) as ctx:
            _NO_PROXY_OPENER.open(req_bad_ct, timeout=2.0)
        self.assertEqual(ctx.exception.code, 415)
        ctx.exception.close()

        # 4. POST /api/action with cross-port localhost Origin -> 403
        other_port = info["port"] + 1 if info["port"] < 65535 else info["port"] - 1
        req_bad_origin = urllib.request.Request(
            url + "api/action",
            data=action_body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Youyu-Token": token,
                "Origin": f"http://127.0.0.1:{other_port}",
            },
        )
        with self.assertRaises(HTTPError) as ctx:
            _NO_PROXY_OPENER.open(req_bad_origin, timeout=2.0)
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # 5. Valid X-Youyu-Token + application/json + matching Origin -> 200
        req_ok = urllib.request.Request(
            url + "api/action",
            data=action_body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Youyu-Token": token,
                "Origin": url.rstrip("/"),
            },
        )
        with _NO_PROXY_OPENER.open(req_ok, timeout=2.0) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

        # 6. Calling start() when already running refreshes idle activity timestamp
        time.sleep(0.05)
        snap_before = server.status()
        again = server.start(port=0)
        self.assertTrue(again["already_running"])
        self.assertLessEqual(again["idle_seconds"], snap_before["idle_seconds"] + 0.05)

        # 7. _read_state_file rejects symlinks on POSIX
        if os.name == "posix":
            sym = self.tmp / "fake-state.json"
            sym.symlink_to(sfile)
            self.assertIsNone(_read_state_file(sym))

        # 8. Unexpected exception in dispatcher returns HTTP 500 JSON instead of dropping connection
        with mock.patch("youyu_web.handle_http_request", side_effect=RuntimeError("boom")):
            with self.assertRaises(HTTPError) as ctx:
                _NO_PROXY_OPENER.open(url + "api/health", timeout=2.0)
            self.assertEqual(ctx.exception.code, 500)
            err_payload = json.loads(ctx.exception.read().decode("utf-8"))
            self.assertFalse(err_payload["ok"])
            ctx.exception.close()

    def test_ipv6_loopback_server_bind(self):
        if not socket.has_ipv6:
            self.skipTest("IPv6 not supported in this Python build")
        try:
            probe = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            try:
                probe.bind(("::1", 0))
            finally:
                probe.close()
        except OSError:
            self.skipTest("IPv6 loopback ::1 unavailable in this environment")

        runtime = WebRuntime(self.db, "::1", 0)
        srv = create_server(self.db, host="::1", port=0, runtime=runtime)
        try:
            self.assertEqual(srv.address_family, socket.AF_INET6)
            self.assertTrue(runtime.url.startswith("http://[::1]:"))
        finally:
            srv.server_close()

    def test_serve_http_cleans_up_state_file_on_sigterm(self):
        if not hasattr(signal, "SIGTERM"):
            self.skipTest("SIGTERM unavailable")
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "youyu.py"), "--db", str(self.db), "serve", "--port", "0", "--quiet"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            cwd=str(ROOT),
        )
        sfile = state_file_path(self.db)
        try:
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not sfile.is_file():
                time.sleep(0.05)
            self.assertTrue(sfile.is_file())
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=4.0)
            self.assertFalse(sfile.exists())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            if proc.stderr:
                proc.stderr.close()

    def test_mcp_eager_mode_survives_web_start_failure(self):
        stdin_bytes = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8") + b"\n"
        fake_in = io.TextIOWrapper(io.BytesIO(stdin_bytes))
        fake_out = io.BytesIO()
        fake_err = io.StringIO()
        with mock.patch.object(OnDemandWebServer, "start", side_effect=OSError("address already in use")), \
             mock.patch("youyu_mcp.sys.stdin", fake_in), \
             mock.patch("youyu_mcp.sys.stdout", mock.Mock(buffer=fake_out)), \
             mock.patch("youyu_mcp.sys.stderr", fake_err):
            youyu_mcp.serve(self.db, web_ui_mode="eager")
        self.assertIn("eager Web UI failed to start", fake_err.getvalue())
        self.assertEqual(json.loads(fake_out.getvalue().decode("utf-8").strip()), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_classifier_vertical_subbrands_ascii_boundaries_and_redos_safety(self):
        # Vertical sub-brands must NOT be shadowed by low-specificity parent platforms (美团 / 京东)
        cases = [
            ({"merchant": "美团单车", "note": ""}, ("交通", "共享单车", "builtin_rule")),
            ({"merchant": "美团会员", "note": "月卡"}, ("通讯订阅", "会员订阅", "builtin_rule")),
            ({"merchant": "京东外卖", "note": "黄焖鸡"}, ("餐饮", "外卖", "builtin_rule")),
            ({"merchant": "京东PLUS", "note": "续费"}, ("通讯订阅", "会员订阅", "builtin_rule")),
            # ASCII word boundary checks: 'ur'/'etc'/'aa' must not match inside unrelated words
            ({"merchant": "Burger King", "note": "lunch", "category": "餐饮"}, ("餐饮", "", "ai_inferred")),
            ({"merchant": "UR服装店", "note": "卫衣"}, ("购物", "服饰鞋包", "builtin_rule")),
            ({"merchant": "", "note": "pens, notebooks, etc.", "category": "学习"}, ("学习", "", "ai_inferred")),
            ({"merchant": "", "note": "高速ETC扣费"}, ("交通", "加油停车", "builtin_rule")),
            ({"kind": "income", "merchant": "", "note": "SaaS 外包收入", "category": "兼职"}, ("兼职", "副业外包", "builtin_rule")),
            ({"kind": "income", "merchant": "", "note": "朋友AA聚餐"}, ("退款/AA", "朋友AA", "builtin_rule")),
            # '月卡' narrowed to '游戏月卡' so '洗车月卡' is not misclassified as game recharge
            ({"merchant": "", "note": "洗车月卡"}, ("交通", "汽车养护", "builtin_rule")),
        ]
        for item, expected in cases:
            res = youyu_classify.classify_transaction(item)
            self.assertEqual((res["category"], res["subcategory"], res["category_source"]), expected, msg=str(item))

        # ReDoS patterns & backreferences rejected; safe useful regexes accepted
        for bad_rx in ("(a+)+b", "([a-z]+)*$", r"(\w+)\1", "(?P=foo)", "(a{1,5})+"):
            with self.assertRaises(ValueError, msg=bad_rx):
                youyu_classify.validate_regex_pattern(bad_rx)
        self.assertEqual(youyu_classify.validate_regex_pattern(r"^(瑞幸|星巴克).*咖啡$"), r"^(瑞幸|星巴克).*咖啡$")

    def test_rule_upsert_by_id_subcategory_reset_and_learn_rule_validation(self):
        # Create rule with explicit ID, then update its pattern & match_type by ID (must not IntegrityError)
        r1 = execute("manage_rules", {
            "action": "upsert",
            "rule": {
                "id": "custom-rule-1",
                "kind": "expense",
                "match_type": "keyword",
                "pattern": "旧词",
                "category": "餐饮",
            },
        }, self.db)
        self.assertTrue(r1["created"])

        r2 = execute("manage_rules", {
            "action": "upsert",
            "rule": {
                "id": "custom-rule-1",
                "kind": "expense",
                "match_type": "merchant_contains",
                "pattern": "瑞幸",
                "category": "娱乐",
                "subcategory": "",
            },
        }, self.db)
        self.assertFalse(r2["created"])
        self.assertEqual(r2["rule"]["id"], "custom-rule-1")
        self.assertEqual(r2["rule"]["match_type"], "merchant_contains")
        self.assertEqual(r2["rule"]["pattern"], "瑞幸")

        # Conflicting update of another rule's ID onto the same (kind, match_type, pattern) fails cleanly
        execute("manage_rules", {
            "action": "upsert",
            "rule": {
                "id": "custom-rule-2",
                "kind": "expense",
                "match_type": "merchant_contains",
                "pattern": "星巴克",
                "category": "餐饮",
            },
        }, self.db)
        with self.assertRaises(ValueError):
            execute("manage_rules", {
                "action": "upsert",
                "rule": {
                    "id": "custom-rule-2",
                    "kind": "expense",
                    "match_type": "merchant_contains",
                    "pattern": "瑞幸",
                    "category": "娱乐",
                },
            }, self.db)

        # Rule without subcategory must NOT keep mismatched subcategory from AI or historical entry
        preview = execute("classify_preview", {
            "item": {
                "amount_cents": 1800,
                "merchant": "瑞幸咖啡",
                "category": "餐饮",
                "subcategory": "咖啡饮品",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual((preview["category"], preview["subcategory"]), ("娱乐", ""))

        # Reclassify historical 购物/服饰鞋包 entry with cross-category rule having empty subcategory
        booked = execute("smart_record", {
            "item": {
                "id": "uniqlo-1",
                "date": "2026-11-20",
                "amount_cents": 19900,
                "merchant": "优衣库",
                "purpose": "卫衣",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual((booked["transaction"]["category"], booked["transaction"]["subcategory"]), ("购物", "服饰鞋包"))
        execute("manage_rules", {
            "action": "upsert",
            "rule": {
                "kind": "expense",
                "match_type": "merchant_contains",
                "pattern": "优衣库",
                "category": "人情",
                "subcategory": "",
            },
            "apply_to_existing": True,
        }, self.db)
        re_entry = execute("entries", {"keyword": "uniqlo-1"}, self.db)[0]
        self.assertEqual((re_entry["category"], re_entry["subcategory"]), ("人情", ""))

        # Unknown key inside learn_rule must raise ValueError instead of silently falling back
        with self.assertRaises(ValueError):
            execute("correct", {
                "expected_original": re_entry,
                "replacement": dict(re_entry, category="购物", subcategory="服饰鞋包"),
                "learn_rule": {"patern": "优衣库"},
            }, self.db)

    def test_stats_historical_snapshot_income_mode_fair_comparison_and_span_guards(self):
        # set_plan normalizes category_budgets aliases ('吃饭' -> '餐饮')
        p_oct = make_plan(opening_date="2026-10-01", category_budgets={"吃饭": 10000})
        saved = execute("set_plan", {"plan": p_oct, "expected_revision": 0, "effective_month": "2026-10"}, self.db)
        self.assertEqual(saved["plan"]["category_budgets"], {"餐饮": 10000})

        execute("patch_plan", {
            "expected_revision": 1,
            "effective_month": "2026-11",
            "patch": {"set_category_budgets": {"餐饮": 50000}},
        }, self.db)

        execute("smart_record", {
            "items": [
                {"id": "oct-food", "date": "2026-10-10", "amount_cents": 12000, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
                {"id": "oct-sal", "date": "2026-10-15", "kind": "income", "amount_cents": 500000, "purpose": "工资"},
                {"id": "nov-food", "date": "2026-11-10", "amount_cents": 15000, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
                {"id": "nov-sal", "date": "2026-11-15", "kind": "income", "amount_cents": 600000, "purpose": "工资"},
            ],
            "as_of": "2026-11-28",
        }, self.db)

        # last_month stats must use 2026-10 plan snapshot (budget 10000 -> exceeded), not 2026-11 (50000)
        oct_stats = execute("stats", {"period": "last_month", "as_of": "2026-11-28"}, self.db)
        self.assertEqual(oct_stats["category_budgets"][0]["budget_cents"], 10000)
        self.assertEqual(oct_stats["category_budgets"][0]["status"], "exceeded")

        # Income-only stats must not include expense budgets/insights and must compare income delta in text
        inc_stats = execute("stats", {"period": "month", "kind": "income", "as_of": "2026-11-28", "include_text": True}, self.db)
        self.assertEqual(inc_stats["category_budgets"], [])
        self.assertEqual(inc_stats["insights"]["largest_expenses"], [])
        self.assertEqual(inc_stats["insights"]["frequent_small_expenses"], [])
        self.assertIsNone(inc_stats["insights"]["weekday_vs_weekend"])
        self.assertIn("收入 ¥6,000.00", inc_stats["summary_text"])
        self.assertIn("较上期 +¥1,000.00（+20.0%）", inc_stats["summary_text"])
        self.assertNotIn("消费节奏", inc_stats["summary_text"])

        # Daily granularity span guard rejects huge multi-decade daily ranges; year-1 custom does not OverflowError
        with self.assertRaises(ValueError):
            execute("stats", {
                "period": "custom", "start": "2000-01-01", "end": "2026-11-28",
                "trend_granularity": "daily", "as_of": "2026-11-28",
            }, self.db)
        y1 = execute("stats", {"period": "custom", "start": "0001-01-01", "end": "0001-01-10", "as_of": "2026-11-28"}, self.db)
        self.assertIsNone(y1["period"]["comparison_start"])
        self.assertIsNone(y1["summary"]["comparison"])

        # Mid-month opening does not generate unfair comparison for the partial opening month
        db_partial = self.tmp / "partial.sqlite3"
        execute("set_plan", {"plan": make_plan(opening_date="2026-10-15"), "expected_revision": 0}, db_partial)
        execute("smart_record", {
            "items": [
                {"id": "p1", "date": "2026-10-20", "amount_cents": 2000, "purpose": "午饭"},
                {"id": "p2", "date": "2026-11-20", "amount_cents": 5000, "purpose": "午饭"},
            ],
            "as_of": "2026-11-28",
        }, db_partial)
        st_partial = execute("stats", {"period": "month", "as_of": "2026-11-28"}, db_partial)
        self.assertIsNone(st_partial["summary"]["comparison"])

    def test_bookkeeping_backdate_revision_receipt_dedup_badge_and_mcp_hint(self):
        # MCP smart_record idempotentHint must be False (id is optional)
        tools_by_name = {t["name"]: t for t in youyu_mcp.list_tools()["tools"]}
        self.assertFalse(tools_by_name["smart_record"]["annotations"]["idempotentHint"])

        # _source_badge for reviewed fallback entry must not show [待复核]
        self.assertEqual(_source_badge("fallback", needs_review=False), "")
        self.assertEqual(_source_badge("fallback", needs_review=True), " [待复核]")

        # Backdating in bookkeeping_only mode bumps revision and updates existing snapshots
        execute("smart_record", {
            "item": {"id": "bk-1", "date": "2026-11-28", "amount_cents": 1500, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
            "as_of": "2026-11-28",
        }, self.db)
        rev1 = execute("plan", {}, self.db)["revision"]
        execute("smart_record", {
            "item": {"id": "bk-0", "date": "2026-10-15", "amount_cents": 2000, "merchant": "星巴克", "purpose": "美式"},
            "as_of": "2026-11-28",
        }, self.db)
        env2 = execute("plan", {}, self.db)
        self.assertEqual(env2["revision"], rev1 + 1)
        self.assertEqual(env2["plan"]["opening_date"], "2026-10-15")
        db_conn = open_db(self.db, write=False)
        try:
            snaps = list_plan_snapshots(db_conn)
            self.assertEqual(snaps["2026-11"]["plan"]["opening_date"], "2026-10-15")
            self.assertEqual(snaps["2026-10"]["plan"]["opening_date"], "2026-10-15")
        finally:
            db_conn.close()

        # Batch smart_record exceeding category budget emits only one hint & no duplicate alert in text
        execute("patch_plan", {
            "expected_revision": env2["revision"],
            "patch": {"set_category_budgets": {"餐饮": 3000}},
        }, self.db)
        batch_res = execute("smart_record", {
            "items": [
                {"id": "ov-1", "date": "2026-11-28", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
                {"id": "ov-2", "date": "2026-11-28", "amount_cents": 1900, "merchant": "星巴克", "purpose": "美式"},
            ],
            "as_of": "2026-11-28",
        }, self.db)
        exceeded_hints = [h for h in batch_res["receipt"]["hints"] if h["code"] == "category_budget_exceeded"]
        self.assertEqual(len(exceeded_hints), 1)
        self.assertEqual(batch_res["summary_text"].count("超出分类预算"), 1)
        self.assertNotIn("分类预算已超支", batch_res["summary_text"])

    def test_web_malformed_headers_clickjacking_future_month_and_startup_cleanup(self):
        execute("set_plan", {"plan": make_plan(), "expected_revision": 0}, self.db)
        execute("smart_record", {
            "items": [
                {"id": "nov-1", "date": "2026-11-10", "amount_cents": 2500, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
                {"id": "dec-1", "date": "2026-12-05", "amount_cents": 9900, "merchant": "滴滴出行", "purpose": "预约车"},
            ],
            "as_of": "2026-11-28",
        }, self.db)

        # Malformed Host & Origin fail closed with 403 (never uncaught ValueError / 500)
        st_host, _, _ = handle_http_request(self.db, "GET", "/api/health", headers={"Host": "[invalid"})
        self.assertEqual(st_host, HTTPStatus.FORBIDDEN)
        st_orig, _, _ = handle_http_request(
            self.db, "GET", "/api/health",
            headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:99999"},
            runtime=WebRuntime(self.db, "127.0.0.1", 8765),
        )
        self.assertEqual(st_orig, HTTPStatus.FORBIDDEN)

        # Future month /api/state scopes month_stats to 2026-12 (0 expense) rather than leaking November stats
        st_fut, _, raw_fut = handle_http_request(self.db, "GET", "/api/state?month=2026-12&as_of=2026-11-28")
        self.assertEqual(st_fut, HTTPStatus.OK)
        fut_state = json.loads(raw_fut.decode("utf-8"))["result"]
        self.assertEqual(fut_state["month_stats"]["period"]["start"], "2026-12-01")
        self.assertEqual(fut_state["month_stats"]["summary"]["expense_cents"], 0)

        # Without explicit as_of, requesting future month 2026-12 returns future-dated entries while balance respects cutoff
        with mock.patch("youyu_web.date") as mock_date:
            mock_date.today.return_value = __import__("datetime").date(2026, 11, 28)
            st_fut2, _, raw_fut2 = handle_http_request(self.db, "GET", "/api/state?month=2026-12")
        self.assertEqual(st_fut2, HTTPStatus.OK)
        fut_state2 = json.loads(raw_fut2.decode("utf-8"))["result"]
        self.assertIn("dec-1", [e["id"] for e in fut_state2["entries"]])
        self.assertEqual(fut_state2["balance_cents"], 100000 - 2500)

        # Clickjacking defense headers present on HTTP server responses
        server = OnDemandWebServer(self.db, default_port=0, default_idle_timeout=60)
        self.addCleanup(server.stop)
        info = server.start(port=0, idle_timeout_seconds=60)
        with _NO_PROXY_OPENER.open(info["url"] + "api/health", timeout=2.0) as resp:
            self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(resp.headers.get("Content-Security-Policy"), "frame-ancestors 'none'")
        server.stop()

        # Startup failure in _write_state_file closes bound socket cleanly (no leak)
        srv2 = OnDemandWebServer(self.db, default_port=0, default_idle_timeout=60)
        created_servers = []
        orig_create = create_server

        def _capture_create(*a, **kw):
            s = orig_create(*a, **kw)
            created_servers.append(s)
            return s

        with mock.patch("youyu_web.create_server", side_effect=_capture_create), \
             mock.patch("youyu_web._write_state_file", side_effect=PermissionError("disk error")):
            with self.assertRaises(PermissionError):
                srv2.start(port=0, idle_timeout_seconds=60)
        self.assertEqual(len(created_servers), 1)
        self.assertEqual(created_servers[0].fileno(), -1)
        self.assertFalse(srv2.is_running_in_process())

    def test_carbon_review_security_idempotency_validation_and_bounds(self):
        # 1. ReDoS bypass patterns (alternation + repeat, many unbounded quantifiers) must be rejected
        for bad_rx in ("(a|aa)+$", "(?:a|ab)+", "([a-z]|[a-z0-9])+$", "a.*a.*a.*a.*a.*a.*b"):
            with self.assertRaises(ValueError, msg=bad_rx):
                youyu_classify.validate_regex_pattern(bad_rx)

        # 2. smart_record retry with explicit id remains idempotent even after category_rules change
        execute("smart_record", {
            "item": {"id": "retry-1", "date": "2026-11-28", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "美式"},
            "as_of": "2026-11-28",
        }, self.db)
        execute("manage_rules", {
            "action": "upsert",
            "rule": {"kind": "expense", "match_type": "merchant_contains", "pattern": "瑞幸", "category": "娱乐", "priority": 200},
        }, self.db)
        replay = execute("smart_record", {
            "item": {"id": "retry-1", "date": "2026-11-28", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "美式"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertTrue(replay["items"][0]["idempotent_replay"])
        self.assertEqual(replay["transaction"]["category"], "餐饮")
        # Conflicting amount on same id still fails
        with self.assertRaises(ValueError):
            execute("smart_record", {
                "item": {"id": "retry-1", "date": "2026-11-28", "amount_cents": 1900, "merchant": "瑞幸咖啡", "purpose": "美式"},
                "as_of": "2026-11-28",
            }, self.db)

        # 3. manage_rules(apply_to_existing=True) respects higher-priority rules
        execute("smart_record", {
            "item": {"id": "prio-1", "date": "2026-11-28", "amount_cents": 2000, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
            "as_of": "2026-11-28",
        }, self.db)
        low_res = execute("manage_rules", {
            "action": "upsert",
            "rule": {"kind": "expense", "match_type": "keyword", "pattern": "拿铁", "category": "学习", "priority": 50},
            "apply_to_existing": True,
        }, self.db)
        self.assertNotIn("prio-1", low_res["reclassified_ids"])
        self.assertEqual(execute("entries", {"keyword": "prio-1"}, self.db)[0]["category"], "娱乐")

        # 4. patch_plan rejects duplicate fixed/one-off IDs and conflicting category_budgets aliases
        rev = execute("plan", {}, self.db)["revision"]
        with self.assertRaises(ValueError):
            execute("patch_plan", {
                "expected_revision": rev,
                "patch": {"upsert_fixed_expenses": [
                    {"id": "f1", "name": "A", "amount_cents": 100},
                    {"id": "f1", "name": "B", "amount_cents": 200},
                ]},
            }, self.db)
        with self.assertRaises(ValueError):
            execute("patch_plan", {
                "expected_revision": rev,
                "patch": {"set_category_budgets": {"吃饭": 10000, "餐饮": 20000}},
            }, self.db)

        # 5. Category budgets include entries booked via record() using category aliases
        execute("patch_plan", {
            "expected_revision": rev,
            "patch": {"set_category_budgets": {"餐饮": 5000}},
        }, self.db)
        rec_alias = execute("record", {
            "transaction": {"id": "alias-rec-1", "date": "2026-11-28", "kind": "expense", "amount_cents": 3000, "category": "吃饭"},
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        food_cb = next(cb for cb in rec_alias["receipt"]["status"]["category_budgets"] if cb["category"] == "餐饮")
        self.assertEqual(food_cb["spent_cents"], 1800 + 3000)

        # 6. learn_rule with merchant_contains requires merchant or explicit pattern; tag filter avoids substring false positives
        with self.assertRaises(ValueError):
            no_merch = execute("record", {
                "transaction": {"id": "nm-1", "date": "2026-11-28", "kind": "expense", "amount_cents": 1000, "category": "其他", "note": "杂费", "tags": ["workout"]},
            }, self.db)
            execute("correct", {
                "expected_original": no_merch,
                "replacement": dict(no_merch, category="日用"),
                "learn_rule": {"match_type": "merchant_contains"},
            }, self.db)
        execute("record", {
            "transaction": {"id": "tag-exact", "date": "2026-11-28", "kind": "expense", "amount_cents": 500, "category": "餐饮", "tags": ["work"]},
        }, self.db)
        self.assertEqual([r["id"] for r in execute("entries", {"tag": "work"}, self.db)], ["tag-exact"])

        # 7. import_bundle(replace=False) rejects DB with existing category_rules even without plan
        db_rules_only = self.tmp / "rules_only.sqlite3"
        execute("manage_rules", {
            "action": "upsert",
            "rule": {"kind": "expense", "match_type": "keyword", "pattern": "测试", "category": "餐饮"},
        }, db_rules_only)
        bundle = execute("export_backup", {}, self.db)
        with self.assertRaises(ValueError):
            execute("import_backup", {"bundle": bundle, "replace": False}, db_rules_only)

        # 8. Cumulative balance exceeding MAX_CENTS is rejected atomically
        db_ov = self.tmp / "overflow.sqlite3"
        execute("set_plan", {"plan": make_plan(opening_balance_cents=MAX_CENTS), "expected_revision": 0}, db_ov)
        with self.assertRaises(ValueError):
            execute("record", {
                "transaction": {"id": "ov-inc", "date": "2026-11-10", "kind": "income", "amount_cents": 1, "category": "工资"},
            }, db_ov)
        self.assertEqual(execute("entries", {}, db_ov), [])

        # 9. Web HTTP rejects NaN / duplicate JSON keys and overlong notes fail cleanly
        st_nan, _, _ = handle_http_request(self.db, "POST", "/api/action", body=b'{"action":"plan","params":{"x":NaN}}')
        self.assertEqual(st_nan, HTTPStatus.BAD_REQUEST)
        st_dup, _, _ = handle_http_request(self.db, "POST", "/api/action", body=b'{"action":"plan","action":"status"}')
        self.assertEqual(st_dup, HTTPStatus.BAD_REQUEST)
        with self.assertRaises(ValueError):
            execute("record", {
                "transaction": {"id": "long-note", "date": "2026-11-28", "kind": "expense", "amount_cents": 100, "category": "餐饮", "note": "x" * 5000},
            }, self.db)

        # 10. Failed smart_record batch on fresh DB path leaves no empty sqlite3 file behind
        fresh_fail = self.tmp / "fresh_fail.sqlite3"
        with self.assertRaises(ValueError):
            execute("smart_record", {
                "items": [
                    {"id": "same", "date": "2026-11-28", "amount_cents": 100, "purpose": "A"},
                    {"id": "same", "date": "2026-11-28", "amount_cents": 200, "purpose": "B"},
                ],
                "as_of": "2026-11-28",
            }, fresh_fail)
        self.assertFalse(fresh_fail.exists())


if __name__ == "__main__":
    unittest.main()
