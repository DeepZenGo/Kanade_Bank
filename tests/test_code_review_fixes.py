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
import youyu_mcp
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


if __name__ == "__main__":
    unittest.main()
