"""Tests for on-demand Web UI lifecycle (zero resource overhead until commanded, idle auto-shutdown, DB persistence)."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError
import urllib.request

from youyu import cli, execute
import youyu_mcp
from youyu_web import (
    OnDemandWebServer,
    _NO_PROXY_OPENER,
    get_web_ui_status,
    resolve_web_ui_mode,
    state_file_path,
    stop_web_ui,
)


def make_plan():
    return {
        "opening_date": "2026-11-01",
        "opening_balance_cents": 1500000,
        "monthly_income_cents": 900000,
        "monthly_income_overrides": {},
        "fixed_expenses": [
            {"id": "rent", "name": "房租", "amount_cents": 320000, "color": "#7965a8"},
        ],
        "minimum_savings_cents": [200000],
        "goal_cents": 5000000,
        "daily_budget_cents": 250000,
    }


def _http_get(url):
    req = urllib.request.Request(url, method="GET")
    with _NO_PROXY_OPENER.open(req, timeout=2.0) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")


def _http_post_json(url, payload, headers=None):
    hdrs = {"Content-Type": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers=hdrs)
    with _NO_PROXY_OPENER.open(req, timeout=2.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class OnDemandWebUITests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.db = self.tmp / "ledger.sqlite3"
        self.addCleanup(lambda: stop_web_ui(self.db))

    def _init_mcp_session(self, **kwargs):
        session = youyu_mcp.Session(self.db, **kwargs)
        self.addCleanup(session.close)
        session.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return session

    def test_mcp_default_on_demand_starts_no_web_ui_while_db_runs(self):
        session = self._init_mcp_session()
        self.assertEqual(session.web_ui_mode, "on-demand")
        self.assertFalse(session.web_server.is_running_in_process())
        self.assertFalse(state_file_path(self.db).exists())

        # Cold-start web_ui status does NOT create the SQLite file or start Web UI
        res = session.handle({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "status"}},
        })
        self.assertFalse(res["result"]["isError"])
        sc = res["result"]["structuredContent"]
        self.assertFalse(sc["running"])
        self.assertFalse(sc["database_ready"])
        self.assertEqual(sc["web_ui_mode"], "on-demand")
        self.assertIn("未启动", sc["summary_text"])
        self.assertFalse(self.db.exists())

        # Database works fully in the background with Web UI still off
        session.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "set_plan", "arguments": {"expected_revision": 0, "plan": make_plan()}},
        })
        session.handle({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {
                "name": "record",
                "arguments": {
                    "transaction": {
                        "id": "bg-1", "date": "2026-11-10", "kind": "expense",
                        "amount_cents": 2500, "category": "餐饮", "note": "拉面",
                    },
                    "receipt_mode": "compact",
                    "as_of": "2026-11-10",
                },
            },
        })
        self.assertFalse(session.web_server.is_running_in_process())
        self.assertTrue(self.db.is_file())

        # Now start Web UI on demand and verify live rendering from SQLite
        start_res = session.handle({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "start", "port": 0, "idle_timeout_seconds": 120}},
        })
        self.assertFalse(start_res["result"]["isError"])
        started = start_res["result"]["structuredContent"]
        self.assertTrue(started["running"])
        self.assertFalse(started["already_running"])
        self.assertTrue(started["database_ready"])
        url = started["url"]
        self.assertTrue(url.startswith("http://127.0.0.1:"))

        # Idempotent second start returns same URL without spinning up another server
        start_again = session.handle({
            "jsonrpc": "2.0", "id": 6, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "start", "port": 0}},
        })
        self.assertTrue(start_again["result"]["structuredContent"]["already_running"])
        self.assertEqual(start_again["result"]["structuredContent"]["url"], url)

        # Fetch "/" (renders HTML + live config) and "/api/state" (reflects DB data)
        code, ctype, html = _http_get(url)
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn('id="youyu-live-config"', html)
        self.assertIn("关闭网页省资源", html)

        code, _, raw_state = _http_get(url + "api/state?month=2026-11&as_of=2026-11-10")
        self.assertEqual(code, 200)
        state = json.loads(raw_state)
        self.assertTrue(state["ok"])
        self.assertEqual(state["result"]["balance_cents"], 1497500)

        # Check health reflects ui_rendered_count == 1
        code, _, raw_health = _http_get(url + "api/health")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw_health)["result"]["ui_rendered_count"], 1)

        # Stop Web UI -> server shuts down, DB remains intact and writable!
        stop_res = session.handle({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "stop"}},
        })
        self.assertFalse(stop_res["result"]["isError"])
        stopped = stop_res["result"]["structuredContent"]
        self.assertFalse(stopped["running"])
        self.assertTrue(stopped["stopped"])
        self.assertTrue(stopped["database_ready"])
        self.assertFalse(session.web_server.is_running_in_process())
        self.assertFalse(state_file_path(self.db).exists())
        with self.assertRaises((URLError, OSError)):
            _http_get(url + "api/health")

        # Book another transaction while Web UI is stopped, then re-open Web UI and verify latest data
        execute("record", {
            "transaction": {
                "id": "bg-2", "date": "2026-11-11", "kind": "expense",
                "amount_cents": 7500, "category": "交通", "note": "地铁卡",
            }
        }, self.db)
        reopen = session.handle({
            "jsonrpc": "2.0", "id": 8, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "start", "port": 0}},
        })
        url2 = reopen["result"]["structuredContent"]["url"]
        _, _, raw_state2 = _http_get(url2 + "api/state?month=2026-11&as_of=2026-11-11")
        self.assertEqual(json.loads(raw_state2)["result"]["balance_cents"], 1490000)

    def test_disabled_mode_blocks_start_and_nonlocal_host_rejected(self):
        session = self._init_mcp_session(web_ui_mode="disabled")
        status_res = session.handle({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "status"}},
        })
        self.assertFalse(status_res["result"]["isError"])
        self.assertEqual(status_res["result"]["structuredContent"]["web_ui_mode"], "disabled")

        start_res = session.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "web_ui", "arguments": {"action": "start"}},
        })
        self.assertTrue(start_res["result"]["isError"])
        self.assertIn("disabled", start_res["result"]["content"][0]["text"])

        with self.assertRaises(ValueError):
            OnDemandWebServer(self.db, default_host="0.0.0.0")
        with self.assertRaises(ValueError):
            resolve_web_ui_mode("invalid-mode")

    def test_idle_auto_shutdown_and_authenticated_shutdown_endpoint(self):
        execute("set_plan", {"expected_revision": 0, "plan": make_plan()}, self.db)
        server = OnDemandWebServer(self.db, default_port=0, default_idle_timeout=0.35)
        self.addCleanup(server.stop)

        info = server.start(port=0, idle_timeout_seconds=0.35)
        url = info["url"]
        self.assertTrue(info["running"])

        # /api/shutdown without valid token is rejected with 403
        with self.assertRaises(HTTPError) as ctx:
            _http_post_json(url + "api/shutdown", {"token": "wrong-token"})
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # Wait past idle timeout (polling only /api/health which must NOT reset idle timer)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and server.is_running_in_process():
            _ = get_web_ui_status(self.db)
            time.sleep(0.05)
        self.assertFalse(server.is_running_in_process())
        self.assertFalse(state_file_path(self.db).exists())

        # Start again and verify valid shutdown token from state file stops server immediately
        info2 = server.start(port=0, idle_timeout_seconds=60)
        url2 = info2["url"]
        sdata = json.loads(state_file_path(self.db).read_text(encoding="utf-8"))
        code, body = _http_post_json(url2 + "api/shutdown", {"token": sdata["shutdown_token"]})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        deadline2 = time.monotonic() + 2.0
        while time.monotonic() < deadline2 and server.is_running_in_process():
            time.sleep(0.05)
        self.assertFalse(server.is_running_in_process())

        # SQLite database remains intact and readable after Web UI shutdown
        st = execute("status", {"as_of": "2026-11-10"}, self.db)
        self.assertTrue(st["initialized"])
        self.assertEqual(st["balance"]["current_balance_cents"], 1500000)

    def test_cli_web_start_status_stop_end_to_end(self):
        execute("set_plan", {"expected_revision": 0, "plan": make_plan()}, self.db)

        # Initially stopped
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli(["--db", str(self.db), "web", "status"])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(buf.getvalue())["result"]["running"])

        # Start detached Web UI on demand on ephemeral port
        buf_start = io.StringIO()
        with contextlib.redirect_stdout(buf_start):
            code = cli(["--db", str(self.db), "web", "start", "--port", "0", "--idle-timeout", "30"])
        self.assertEqual(code, 0)
        started = json.loads(buf_start.getvalue())["result"]
        self.assertTrue(started["running"])
        url = started["url"]

        # Verify HTTP UI and live DB state work
        http_code, _, html = _http_get(url)
        self.assertEqual(http_code, 200)
        self.assertIn('id="youyu-live-config"', html)

        # Verify --format text web status
        buf_txt = io.StringIO()
        with contextlib.redirect_stdout(buf_txt):
            code = cli(["--db", str(self.db), "--format", "text", "web", "status"])
        self.assertEqual(code, 0)
        self.assertIn("运行中", buf_txt.getvalue())
        self.assertIn(url, buf_txt.getvalue())

        # Stop detached Web UI
        buf_stop = io.StringIO()
        with contextlib.redirect_stdout(buf_stop):
            code = cli(["--db", str(self.db), "web", "stop"])
        self.assertEqual(code, 0)
        stopped = json.loads(buf_stop.getvalue())["result"]
        self.assertTrue(stopped["stopped"])
        self.assertFalse(stopped["running"])

        # Database still works cleanly via CLI
        buf_st = io.StringIO()
        with contextlib.redirect_stdout(buf_st):
            code = cli(["--db", str(self.db), "--format", "text", "status", "--as-of", "2026-11-10"])
        self.assertEqual(code, 0)
        self.assertIn("¥15,000.00", buf_st.getvalue())

    def test_installer_emits_on_demand_web_ui_env(self):
        script_path = Path(__file__).resolve().parent.parent / "skills" / "youyu-ledger" / "scripts" / "install_hermes_skill.py"
        spec = importlib.util.spec_from_file_location("install_hermes_skill", script_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        snippet = mod.build_mcp_yaml_snippet(python_bin="/usr/bin/python3", db_path=self.db, web_ui_mode="on-demand")
        self.assertIn('YOUYU_WEB_UI: "on-demand"', snippet)
        self.assertIn("YOUYU_DB:", snippet)


if __name__ == "__main__":
    unittest.main()
