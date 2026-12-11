"""Comprehensive tests for Smart Bookkeeping: classification, self-learning rules,
zero-friction bookkeeping_only mode, multi-dimensional stats, category sub-budgets,
Schema v2->v3 migration, SQL views, CLI, MCP, and Web HTTP integration."""

import contextlib
from http import HTTPStatus
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from youyu import cli, execute
import youyu_mcp
from youyu_store import APPLICATION_ID, SCHEMA_VERSION
from youyu_web import handle_http_request


class SmartBookkeepingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.db = self.tmp / "ledger.sqlite3"

    def test_zero_friction_smart_record_and_bookkeeping_only_upgrade(self):
        # Read-only categories/stats/classify_preview on fresh path never create DB file
        cats = execute("categories", {"include_text": True}, self.db)
        self.assertFalse(self.db.exists())
        self.assertEqual(len(cats["taxonomy"]["expense"]), 12)
        self.assertEqual(len(cats["taxonomy"]["income"]), 6)
        self.assertIn("【有余标准分类体系与规则】", cats["summary_text"])

        empty_stats = execute("stats", {"period": "month", "as_of": "2026-11-28", "include_text": True}, self.db)
        self.assertFalse(empty_stats["initialized"])
        self.assertFalse(self.db.exists())
        self.assertIn("尚未记录任何流水", empty_stats["summary_text"])

        prev = execute("classify_preview", {
            "item": {"amount_cents": 1500, "merchant": "瑞幸咖啡", "purpose": "生椰拿铁", "payment_method": "wx"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertFalse(self.db.exists())
        self.assertEqual(prev["category"], "餐饮")
        self.assertEqual(prev["subcategory"], "咖啡饮品")
        self.assertEqual(prev["payment_method"], "微信")
        self.assertEqual(prev["category_source"], "builtin_rule")

        # Invalid smart_record payload on fresh path must NOT create an empty DB file
        with self.assertRaises(ValueError):
            execute("smart_record", {"item": {"amount_cents": -100}}, self.db)
        self.assertFalse(self.db.exists())

        # First real smart_record auto-initializes bookkeeping_only plan cleanly
        res = execute("smart_record", {
            "item": {
                "id": "chat-20261128-01",
                "date": "2026-11-28",
                "amount_cents": 1500,
                "merchant": "瑞幸咖啡",
                "purpose": "生椰拿铁（满18减3）",
                "payment_method": "微信支付",
                "tags": ["#拼单", "咖啡"],
                "occurred_time": "09:15",
                "raw_input": "刚和同事拼单买了杯瑞幸生椰拿铁 18 减 3 实付 15，微信付的",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertTrue(res["auto_initialized_plan"])
        tx = res["transaction"]
        self.assertEqual(tx["category"], "餐饮")
        self.assertEqual(tx["subcategory"], "咖啡饮品")
        self.assertEqual(tx["merchant"], "瑞幸咖啡")
        self.assertEqual(tx["payment_method"], "微信")
        self.assertEqual(tx["tags"], ["拼单", "咖啡"])
        self.assertEqual(tx["occurred_time"], "09:15")
        self.assertEqual(tx["category_source"], "builtin_rule")
        self.assertFalse(tx["needs_review"])

        # Bookkeeping-only mode must NOT emit false negative_balance alert!
        st = res["receipt"]["status"]
        self.assertEqual(st["plan_mode"], "bookkeeping_only")
        self.assertFalse(st["balance"]["balance_tracked"])
        self.assertFalse(any(a["code"] == "negative_balance" for a in st["alerts"]))
        self.assertIn("智能记账模式", res["summary_text"])
        self.assertIn("餐饮/咖啡饮品", res["summary_text"])
        self.assertIn("2026-11 餐饮累计：¥15.00", res["summary_text"])

        # Backdated entry in bookkeeping_only mode automatically shifts opening_date earlier
        back = execute("smart_record", {
            "item": {
                "id": "chat-20261110-01",
                "date": "2026-11-10",
                "amount_cents": 6500,
                "merchant": "淘宝",
                "purpose": "买 Python 书",
                "category": "学习",
                "subcategory": "书籍资料",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(back["transaction"]["category"], "学习")
        self.assertEqual(back["transaction"]["subcategory"], "书籍资料")
        plan_env = execute("plan", {}, self.db)
        self.assertEqual(plan_env["plan"]["opening_date"], "2026-11-10")

        # Upgrading bookkeeping_only -> full via patch_plan preserves all entries and turns on balance tracking
        upgraded = execute("patch_plan", {
            "expected_revision": plan_env["revision"],
            "patch": {
                "opening_balance_cents": 2000000,
                "monthly_income_cents": 1000000,
                "daily_budget_cents": 300000,
                "goal_cents": 5000000,
                "set_category_budgets": {"餐饮": 150000, "交通": 50000},
            },
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(upgraded["plan"]["plan_mode"], "full")
        self.assertEqual(upgraded["plan"]["category_budgets"], {"餐饮": 150000, "交通": 50000})
        self.assertEqual(upgraded["receipt"]["status"]["balance"]["current_balance_cents"], 2000000 - 1500 - 6500)
        self.assertTrue(upgraded["receipt"]["status"]["balance"]["balance_tracked"])

    def test_classification_priority_specificity_and_self_learning_rules(self):
        # 1. Longest keyword wins: 宠物医院 -> 宠物/宠物医疗 (not 医疗/门诊挂号)
        p_pet = execute("classify_preview", {
            "item": {"amount_cents": 32000, "merchant": "瑞派宠物医院", "purpose": "猫咪疫苗"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual((p_pet["category"], p_pet["subcategory"]), ("宠物", "宠物医疗"))

        # 2. Generic marketplace (淘宝/京东) yields to AI semantic inference when purpose has no builtin keyword
        p_ai = execute("classify_preview", {
            "item": {
                "amount_cents": 12800,
                "merchant": "淘宝",
                "purpose": "深度学习花书",
                "category": "学习",
                "subcategory": "书籍资料",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual((p_ai["category"], p_ai["subcategory"], p_ai["category_source"]), ("学习", "书籍资料", "ai_inferred"))

        # 3. Generic marketplace without AI category falls back to platform default (购物/网购综合)
        p_plat = execute("classify_preview", {
            "item": {"amount_cents": 4900, "merchant": "淘宝", "purpose": "杂物小件"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual((p_plat["category"], p_plat["subcategory"]), ("购物", "网购综合"))

        # 4. Alias normalization (吃饭 -> 餐饮/正餐堂食, 日常 -> 日用)
        p_alias = execute("classify_preview", {
            "item": {"amount_cents": 3800, "purpose": "随机消费", "category": "吃饭"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual((p_alias["category"], p_alias["subcategory"]), ("餐饮", "正餐堂食"))

        # 5. Unknown vague expense falls back to 其他/待分类 + needs_review=True
        vague = execute("smart_record", {
            "item": {"id": "vague-1", "date": "2026-11-28", "amount_cents": 5000, "purpose": "杂项"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(vague["transaction"]["category"], "其他")
        self.assertEqual(vague["transaction"]["subcategory"], "待分类")
        self.assertTrue(vague["transaction"]["needs_review"])
        self.assertTrue(any(h["code"] == "needs_review" for h in vague["receipt"]["hints"]))
        review_rows = execute("entries", {"needs_review": True}, self.db)
        self.assertEqual([r["id"] for r in review_rows], ["vague-1"])

        # 6. Book a Luckin coffee (builtin -> 餐饮/咖啡饮品), then correct + learn_rule atomically
        coffee1 = execute("smart_record", {
            "item": {"id": "lk-1", "date": "2026-11-28", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "美式"},
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(coffee1["transaction"]["category"], "餐饮")

        orig = coffee1["transaction"]
        replacement = dict(orig, category="娱乐", subcategory="下午茶", needs_review=False, category_source="user_explicit")
        corrected = execute("correct", {
            "expected_original": orig,
            "replacement": replacement,
            "learn_rule": {
                "match_type": "merchant_contains",
                "pattern": "瑞幸",
                "category": "娱乐",
                "subcategory": "下午茶",
                "tags": ["快乐水"],
            },
            "receipt_mode": "compact",
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(corrected["learned_rule"]["category"], "娱乐")
        self.assertIn("已记住分类规则", corrected["summary_text"])

        # 7. Next Luckin coffee automatically uses learned_rule (overrides both builtin & AI suggestion!)
        coffee2 = execute("smart_record", {
            "item": {
                "id": "lk-2", "date": "2026-11-28", "amount_cents": 1600,
                "merchant": "瑞幸咖啡", "purpose": "拿铁", "category": "餐饮",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(coffee2["transaction"]["category"], "娱乐")
        self.assertEqual(coffee2["transaction"]["subcategory"], "下午茶")
        self.assertEqual(coffee2["transaction"]["category_source"], "learned_rule")
        self.assertIn("快乐水", coffee2["transaction"]["tags"])

        # 8. Idempotent retry of lk-2 must NOT increment rule hit_count again
        coffee2_replay = execute("smart_record", {
            "item": {
                "id": "lk-2", "date": "2026-11-28", "amount_cents": 1600,
                "merchant": "瑞幸咖啡", "purpose": "拿铁", "category": "餐饮",
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertTrue(coffee2_replay["idempotent_replay"])
        rules_list = execute("manage_rules", {"action": "list"}, self.db)["rules"]
        self.assertEqual(len(rules_list), 1)
        self.assertEqual(rules_list[0]["hit_count"], 1)

        # 9. Explicit user category_locked overrides learned_rule
        coffee3 = execute("smart_record", {
            "item": {
                "id": "lk-3", "date": "2026-11-28", "amount_cents": 1900,
                "merchant": "瑞幸咖啡", "purpose": "请客户", "category": "人情", "category_locked": True,
            },
            "as_of": "2026-11-28",
        }, self.db)
        self.assertEqual(coffee3["transaction"]["category"], "人情")
        self.assertEqual(coffee3["transaction"]["category_source"], "user_explicit")

        # 10. manage_rules upsert with apply_to_existing reclassifies matching historical entries + invalid regex fails
        with self.assertRaises(ValueError):
            execute("manage_rules", {
                "action": "upsert",
                "rule": {"kind": "expense", "match_type": "regex", "pattern": "[unclosed", "category": "餐饮"},
            }, self.db)

        up = execute("manage_rules", {
            "action": "upsert",
            "rule": {
                "kind": "expense", "match_type": "merchant_contains", "pattern": "瑞幸",
                "category": "餐饮", "subcategory": "咖啡饮品", "priority": 150,
            },
            "apply_to_existing": True,
            "include_text": True,
        }, self.db)
        self.assertFalse(up["created"])
        self.assertEqual(up["reclassified_count"], 1)
        self.assertEqual(up["reclassified_ids"], ["lk-2"])
        self.assertIn("已同步重分类历史匹配流水", up["summary_text"])

        # Manually locked (user_explicit) entries must remain untouched by batch reclassification
        lk1_after = execute("entries", {"keyword": "lk-1"}, self.db)[0]
        lk2_after = execute("entries", {"keyword": "lk-2"}, self.db)[0]
        lk3_after = execute("entries", {"keyword": "lk-3"}, self.db)[0]
        self.assertEqual((lk1_after["category"], lk1_after["category_source"]), ("娱乐", "user_explicit"))
        self.assertEqual((lk2_after["category"], lk2_after["subcategory"], lk2_after["category_source"]), ("餐饮", "咖啡饮品", "learned_rule"))
        self.assertEqual((lk3_after["category"], lk3_after["category_source"]), ("人情", "user_explicit"))

        deleted = execute("manage_rules", {"action": "delete", "rule_id": up["rule"]["id"], "include_text": True}, self.db)
        self.assertEqual(deleted["deleted"]["id"], up["rule"]["id"])
        self.assertEqual(execute("manage_rules", {"action": "list"}, self.db)["count"], 0)

    def test_multi_dimensional_stats_category_budgets_and_insights(self):
        # Seed two months of transactions + category budgets
        execute("set_plan", {
            "expected_revision": 0,
            "plan": {
                "opening_date": "2026-10-01",
                "opening_balance_cents": 1000000,
                "monthly_income_cents": 800000,
                "fixed_expenses": [],
                "minimum_savings_cents": [],
                "goal_cents": 3000000,
                "category_budgets": {"餐饮": 20000, "交通": 10000},
            },
        }, self.db)

        batch_items = [
            # October comparison data (Oct 1 - Oct 28)
            {"id": "o1", "date": "2026-10-05", "amount_cents": 5000, "merchant": "瑞幸咖啡", "purpose": "咖啡", "payment_method": "微信"},
            {"id": "o2", "date": "2026-10-12", "amount_cents": 6000, "merchant": "滴滴出行", "purpose": "打车", "payment_method": "支付宝"},
            # November data (Nov 1 - Nov 28)
            {"id": "n1", "date": "2026-11-02", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "拿铁", "payment_method": "微信", "tags": ["工作日"]},
            {"id": "n2", "date": "2026-11-05", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "美式", "payment_method": "微信", "tags": ["工作日"]},
            {"id": "n3", "date": "2026-11-09", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "生椰", "payment_method": "微信", "tags": ["工作日"]},
            {"id": "n4", "date": "2026-11-14", "amount_cents": 16000, "merchant": "海底捞", "purpose": "朋友聚餐", "payment_method": "支付宝", "tags": ["聚餐"]},
            {"id": "n5", "date": "2026-11-20", "amount_cents": 8500, "merchant": "滴滴出行", "purpose": "机场打车", "payment_method": "支付宝", "tags": ["出差", "可报销"]},
            {"id": "n6", "date": "2026-11-25", "amount_cents": 39900, "merchant": "京东", "purpose": "机械键盘", "payment_method": "信用卡"},
            {"id": "n7", "date": "2026-11-28", "kind": "income", "amount_cents": 800000, "purpose": "11月工资", "linked_plan_item": "income:salary"},
        ]
        res = execute("smart_record", {"items": batch_items, "as_of": "2026-11-28"}, self.db)
        self.assertEqual(res["count"], 9)
        # 餐饮 spent = 1800*3 + 16000 = 21400 > 20000 budget -> exceeded hint!
        self.assertTrue(any(h["code"] == "category_budget_exceeded" and h["category"] == "餐饮" for h in res["receipt"]["hints"]))
        # 交通 spent = 8500 / 10000 = 85% -> warning hint!
        self.assertTrue(any(h["code"] == "category_budget_high" and h["category"] == "交通" for h in res["receipt"]["hints"]))

        st = execute("stats", {"period": "month", "as_of": "2026-11-28", "include_text": True}, self.db)
        self.assertTrue(st["initialized"])
        self.assertEqual(st["summary"]["expense_cents"], 69800)
        self.assertEqual(st["summary"]["income_cents"], 800000)
        self.assertEqual(st["summary"]["expense_count"], 6)
        self.assertEqual(st["summary"]["active_spend_days"], 6)
        self.assertEqual(st["summary"]["comparison"]["prev_expense_cents"], 11000)
        self.assertEqual(st["summary"]["comparison"]["expense_delta_cents"], 58800)

        # Category breakdown & subcategories
        by_cat = {c["category"]: c for c in st["by_category"]}
        self.assertEqual(by_cat["购物"]["amount_cents"], 39900)
        self.assertEqual(by_cat["餐饮"]["amount_cents"], 21400)
        self.assertEqual(by_cat["餐饮"]["budget"]["status"], "exceeded")
        self.assertEqual(by_cat["餐饮"]["budget"]["over_cents"], 1400)
        self.assertEqual(by_cat["交通"]["budget"]["status"], "warning")
        food_subs = {s["subcategory"]: s["amount_cents"] for s in by_cat["餐饮"]["subcategories"]}
        self.assertEqual(food_subs["咖啡饮品"], 5400)
        self.assertEqual(food_subs["聚餐酒水"], 16000)

        # Insights: largest expense, frequent small (Luckin 3x ¥18), weekday vs weekend, spikes
        self.assertEqual(st["insights"]["largest_expenses"][0]["id"], "n6")
        self.assertTrue(any(f["label"] == "瑞幸咖啡" and f["count"] == 3 for f in st["insights"]["frequent_small_expenses"]))
        self.assertIsNotNone(st["insights"]["weekday_vs_weekend"])
        self.assertTrue(any(sp["category"] == "餐饮" for sp in st["insights"]["category_spikes"]))
        self.assertEqual(len(st["insights"]["category_budget_alerts"]), 2)

        # Text output checks
        txt = st["summary_text"]
        self.assertIn("【消费统计 · 本月（2026-11，截至 2026-11-28）】", txt)
        self.assertIn("Top 商户：", txt)
        self.assertIn("高频小额统计：", txt)
        self.assertIn("分类月度子预算：", txt)

        # Filtered stats by tag & merchant & period presets
        tag_st = execute("stats", {"period": "month", "as_of": "2026-11-28", "tag": "可报销"}, self.db)
        self.assertEqual(tag_st["summary"]["expense_cents"], 8500)
        last_m = execute("stats", {"period": "last_month", "as_of": "2026-11-28"}, self.db)
        self.assertEqual(last_m["summary"]["expense_cents"], 11000)
        week_st = execute("stats", {"period": "week", "as_of": "2026-11-28"}, self.db)
        self.assertEqual(week_st["summary"]["expense_cents"], 39900)

        # Extended entries filters
        self.assertEqual(
            [r["id"] for r in execute("entries", {"merchant": "瑞幸", "tag": "工作日", "payment_method": "微信"}, self.db)],
            ["n1", "n2", "n3"],
        )
        self.assertEqual(
            [r["id"] for r in execute("entries", {"min_amount_cents": 15000, "max_amount_cents": 40000}, self.db)],
            ["n4", "n6"],
        )

    def test_v2_to_v3_migration_sql_views_and_v3_backup_roundtrip(self):
        # Construct a legacy Schema v2 database manually
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE plan (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, document TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE transactions (id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, "
            "kind TEXT NOT NULL CHECK(kind IN ('income','expense')), "
            "amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0), "
            "category TEXT NOT NULL, note TEXT NOT NULL, linked_plan_item TEXT NOT NULL DEFAULT '')"
        )
        conn.execute(
            "CREATE TABLE balance_adjustments (id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, "
            "delta_cents INTEGER NOT NULL, target_balance_cents INTEGER, note TEXT NOT NULL)"
        )
        conn.execute("CREATE TABLE plan_snapshots (month TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL)")
        v2_plan = {
            "opening_date": "2026-11-01", "opening_balance_cents": 500000, "monthly_income_cents": 600000,
            "fixed_expenses": [], "minimum_savings_cents": [], "goal_cents": None,
        }
        conn.execute("INSERT INTO plan VALUES(1, 1, ?)", (json.dumps(v2_plan),))
        conn.execute("INSERT INTO transactions VALUES('v2-tx', '2026-11-02', 'expense', 3200, '餐饮', '旧版午饭', '')")
        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
        conn.execute("PRAGMA user_version=2")
        conn.commit()
        conn.close()

        # Read-only open works on v2 without modifying schema
        st_ro = execute("stats", {"period": "month", "as_of": "2026-11-28"}, self.db)
        self.assertEqual(st_ro["summary"]["expense_cents"], 3200)
        with contextlib.closing(sqlite3.connect(self.db)) as check_ro:
            self.assertEqual(check_ro.execute("PRAGMA user_version").fetchone()[0], 2)

        # Write triggers seamless v2 -> v3 migration with SQL views
        execute("smart_record", {
            "item": {"id": "v3-tx", "date": "2026-11-15", "amount_cents": 1800, "merchant": "瑞幸咖啡", "purpose": "拿铁"},
            "as_of": "2026-11-28",
        }, self.db)
        execute("manage_rules", {
            "action": "upsert",
            "rule": {"kind": "expense", "match_type": "merchant_exact", "pattern": "自定义咖啡店", "category": "餐饮", "subcategory": "咖啡饮品"},
        }, self.db)

        with contextlib.closing(sqlite3.connect(self.db)) as check_v3:
            self.assertEqual(check_v3.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            view_rows = check_v3.execute("SELECT month, category, total_cents FROM v_monthly_category_stats WHERE month='2026-11'").fetchall()
            self.assertEqual(sum(r[2] for r in view_rows), 5000)
            merch_rows = check_v3.execute("SELECT merchant, total_cents FROM v_merchant_stats").fetchall()
            self.assertEqual(merch_rows, [("瑞幸咖啡", 1800)])

        # Backup export/import preserves v3 fields + category_rules
        bundle = execute("export_backup", {}, self.db)
        self.assertEqual(bundle["schema_version"], SCHEMA_VERSION)
        self.assertEqual(len(bundle["category_rules"]), 1)
        db2 = self.tmp / "restored_v3.sqlite3"
        imp = execute("import_backup", {"bundle": bundle}, db2)
        self.assertEqual(imp["transaction_count"], 2)
        self.assertEqual(imp["category_rule_count"], 1)
        self.assertEqual(execute("entries", {}, db2), execute("entries", {}, self.db))
        self.assertEqual(execute("manage_rules", {"action": "list"}, db2)["rules"], execute("manage_rules", {"action": "list"}, self.db)["rules"])

    def test_cli_mcp_and_web_http_smart_bookkeeping_end_to_end(self):
        # CLI quick smart-record + stats + categories in text format
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli([
                "--db", str(self.db), "--format", "text", "smart-record",
                "--amount-cents", "2200", "--merchant", "星巴克", "--purpose", "美式咖啡",
                "--payment-method", "支付宝", "--tags", "加班,提神", "--as-of", "2026-11-28",
            ])
        self.assertEqual(code, 0)
        self.assertIn("已智能记账：支出 ¥22.00 · 餐饮/咖啡饮品 · 星巴克", buf.getvalue())

        buf_stats = io.StringIO()
        with contextlib.redirect_stdout(buf_stats):
            code2 = cli(["--db", str(self.db), "--format", "text", "stats", "--period", "month", "--as-of", "2026-11-28"])
        self.assertEqual(code2, 0)
        self.assertIn("【消费统计 · 本月（2026-11，截至 2026-11-28）】", buf_stats.getvalue())
        self.assertIn("星巴克", buf_stats.getvalue())

        # MCP session calls smart_record + stats + categories
        session = youyu_mcp.Session(self.db)
        self.addCleanup(session.close)
        session.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})

        mcp_book = session.handle({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {
                "name": "smart_record",
                "arguments": {
                    "item": {"id": "mcp-tx-1", "date": "2026-11-28", "amount_cents": 3500, "merchant": "滴滴出行", "purpose": "打车回家"},
                    "as_of": "2026-11-28",
                },
            },
        })
        self.assertFalse(mcp_book["result"]["isError"])
        self.assertEqual(mcp_book["result"]["structuredContent"]["transaction"]["category"], "交通")

        mcp_stats = session.handle({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "stats", "arguments": {"period": "month", "as_of": "2026-11-28", "include_text": True}},
        })
        self.assertFalse(mcp_stats["result"]["isError"])
        self.assertEqual(mcp_stats["result"]["structuredContent"]["summary"]["expense_cents"], 5700)

        # Web HTTP /api/state exposes month_stats & taxonomy, /api/action supports classify_preview
        status, _, raw = handle_http_request(self.db, "GET", "/api/state?month=2026-11&as_of=2026-11-28")
        self.assertEqual(status, HTTPStatus.OK)
        state = json.loads(raw.decode("utf-8"))["result"]
        self.assertEqual(state["month_stats"]["summary"]["expense_cents"], 5700)
        self.assertEqual(len(state["taxonomy"]["expense"]), 12)

        body = json.dumps({
            "action": "classify_preview",
            "params": {"item": {"amount_cents": 4500, "merchant": "盒马鲜生", "purpose": "买蔬菜水果"}},
        }).encode("utf-8")
        status2, _, raw2 = handle_http_request(self.db, "POST", "/api/action", body=body)
        self.assertEqual(status2, HTTPStatus.OK)
        cls_res = json.loads(raw2.decode("utf-8"))["result"]
        self.assertEqual((cls_res["category"], cls_res["subcategory"]), ("餐饮", "买菜食材"))


if __name__ == "__main__":
    unittest.main()
