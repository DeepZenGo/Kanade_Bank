"""Local CNY ledger. Public amounts are integers in fen and dates are civil dates."""

from calendar import monthrange
import copy
import datetime as dt
import errno
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile

from youyu_classify import (
    CATEGORY_SOURCES,
    RULE_MATCH_TYPES,
    build_rule_regex_cache,
    classify_transaction,
    normalize_category,
    normalize_payment_method,
    normalize_tags,
    sort_user_rules,
    validate_regex_pattern,
)


# Match the exact monetary range accepted by the browser's savings calculator.
MAX_CENTS = (2**53 - 1) // 1000
APPLICATION_ID = 0x59555955  # YUYU
SCHEMA_VERSION = 3
PLAN_MODES = ("full", "bookkeeping_only")
DEFAULT_BILL_COLORS = (
    "#7965a8", "#b07829", "#368591", "#428569", "#ba532d",
    "#4b6cb7", "#9a5b76", "#5c7a3b",
)


def _object(value, required, optional=()):
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    missing = set(required).difference(value)
    unexpected = set(value).difference(required, optional)
    if missing:
        raise ValueError("missing fields: " + ", ".join(sorted(missing)))
    if unexpected:
        raise ValueError("unknown fields: " + ", ".join(sorted(unexpected)))


def _text(value, field, *, max_len=None):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    cleaned = value.strip()
    if max_len is not None and len(cleaned) > max_len:
        raise ValueError(f"{field} cannot exceed {max_len} characters")
    return cleaned


def _optional_text(value, field, *, max_len=4096, strip=True):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    result = value.strip() if strip else value
    if max_len is not None and len(result) > max_len:
        raise ValueError(f"{field} cannot exceed {max_len} characters")
    return result


def _amount(value, field, *, signed=False):
    lower = -MAX_CENTS if signed else 0
    if type(value) is not int or not lower <= value <= MAX_CENTS:
        raise ValueError(f"{field} must be integer fen between {lower} and {MAX_CENTS}")
    return value


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("date must be YYYY-MM-DD")
    try:
        dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"invalid calendar date: {value}") from exc
    return value


def _month(value, field="month"):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        raise ValueError(f"{field} must be YYYY-MM")
    _date(value + "-01")
    return value


def _time_hhmm(value):
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError("occurred_time must be a string HH:MM")
    cleaned = value.strip()
    if not cleaned:
        return ""
    m = re.fullmatch(r"([0-9]{2}):([0-9]{2})", cleaned)
    if not m:
        raise ValueError("occurred_time must be HH:MM (24-hour)")
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("occurred_time must be a valid 24-hour time HH:MM")
    return cleaned


def _validate_category_budgets(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("category_budgets must map category names to integer fen")
    result = {}
    for raw_cat, amount in value.items():
        cat = _text(raw_cat, "category_budgets key")
        norm_cat, _, _ = normalize_category("expense", cat)
        cents = _amount(amount, f"category_budgets[{cat}]")
        if norm_cat in result and result[norm_cat] != cents:
            raise ValueError(f"conflicting category_budgets entries for canonical category: {norm_cat}")
        result[norm_cat] = cents
    return result


def _annual_return_percent(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("annual_return_percent must be a finite number greater than -100, or null")
    if not math.isfinite(value) or value <= -100 or value > 10000:
        raise ValueError("annual_return_percent must be greater than -100 and at most 10000")
    return float(value)


def _validate_one_off_events(events):
    if not isinstance(events, list):
        raise ValueError("one_off_events must be an array")
    ids = set()
    normalized = []
    for item in events:
        _object(item, ("id", "month", "kind", "amount_cents", "name"))
        item_id = _text(item["id"], "one_off_event id")
        if item_id in ids:
            raise ValueError("one_off_event IDs must be unique")
        ids.add(item_id)
        if item["kind"] not in ("income", "expense"):
            raise ValueError("one_off_event kind must be income or expense")
        normalized.append({
            "id": item_id,
            "month": _month(item["month"], "one_off_event month"),
            "kind": item["kind"],
            "amount_cents": _amount(item["amount_cents"], "one_off_event amount_cents"),
            "name": _text(item["name"], "one_off_event name"),
        })
    return normalized


def _validate_opening_month_remaining(value, fixed_ids):
    if value is None:
        return None
    _object(value, (), ("income_cents", "fixed_expense_ids", "daily_budget_cents"))
    income = value.get("income_cents")
    income_val = None if income is None else _amount(income, "opening_month_remaining.income_cents")
    daily = value.get("daily_budget_cents")
    daily_val = None if daily is None else _amount(daily, "opening_month_remaining.daily_budget_cents")
    raw_ids = value.get("fixed_expense_ids", [])
    if not isinstance(raw_ids, list):
        raise ValueError("opening_month_remaining.fixed_expense_ids must be an array")
    seen = set()
    cleaned_ids = []
    for fid in raw_ids:
        cleaned = _text(fid, "fixed_expense_id")
        if cleaned not in fixed_ids:
            raise ValueError(f"unknown fixed_expense_id in opening_month_remaining: {cleaned}")
        if cleaned not in seen:
            seen.add(cleaned)
            cleaned_ids.append(cleaned)
    return {
        "income_cents": income_val,
        "fixed_expense_ids": cleaned_ids,
        "daily_budget_cents": daily_val,
    }


def _fill_plan_defaults(plan):
    """Ensure older v1/v2 plan documents contain normalized v3 optional keys."""
    result = dict(plan)
    result.setdefault("monthly_income_overrides", {})
    result.setdefault("goal_deadline_month", None)
    result.setdefault("daily_budget_cents", None)
    result.setdefault("annual_return_percent", None)
    result.setdefault("one_off_events", [])
    result.setdefault("opening_month_remaining", None)
    result.setdefault("plan_mode", "full")
    result.setdefault("category_budgets", {})
    return result


def validate_plan(payload):
    """Normalize a complete replacement plan. Unknown income and goal can be null."""
    required = ("opening_date", "opening_balance_cents", "monthly_income_cents",
                "fixed_expenses", "minimum_savings_cents", "goal_cents")
    optional = ("monthly_income_overrides", "goal_deadline_month", "daily_budget_cents",
                "annual_return_percent", "one_off_events", "opening_month_remaining",
                "plan_mode", "category_budgets")
    _object(payload, required, optional)
    result = {
        "opening_date": _date(payload["opening_date"]),
        "opening_balance_cents": _amount(payload["opening_balance_cents"],
                                         "opening_balance_cents", signed=True),
    }
    for key in ("monthly_income_cents", "goal_cents"):
        result[key] = None if payload[key] is None else _amount(payload[key], key)
    expenses = payload["fixed_expenses"]
    if not isinstance(expenses, list):
        raise ValueError("fixed_expenses must be an array")
    ids = set()
    result["fixed_expenses"] = []
    for item in expenses:
        _object(item, ("id", "name", "amount_cents", "color"))
        item_id = _text(item["id"], "fixed expense id")
        if item_id in ids:
            raise ValueError("fixed expense IDs must be unique")
        ids.add(item_id)
        color = item["color"]
        if not isinstance(color, str) or not re.fullmatch(r"#[a-fA-F0-9]{6}", color):
            raise ValueError("fixed expense color must be #RRGGBB")
        result["fixed_expenses"].append({
            "id": item_id, "name": _text(item["name"], "fixed expense name"),
            "amount_cents": _amount(item["amount_cents"], "fixed expense amount_cents"),
            "color": color.lower(),
        })
    _amount(sum(x["amount_cents"] for x in result["fixed_expenses"]), "fixed expenses total")
    floors = payload["minimum_savings_cents"]
    if not isinstance(floors, list):
        raise ValueError("minimum_savings_cents must be an array")
    result["minimum_savings_cents"] = [_amount(x, "minimum savings") for x in floors]
    overrides = payload.get("monthly_income_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("monthly_income_overrides must map YYYY-MM to integer fen")
    result["monthly_income_overrides"] = {}
    for month, amount in overrides.items():
        _month(month, "monthly_income_overrides key")
        result["monthly_income_overrides"][month] = _amount(amount, "monthly income override")
    deadline = payload.get("goal_deadline_month")
    result["goal_deadline_month"] = None if deadline is None else _month(deadline, "goal_deadline_month")
    daily = payload.get("daily_budget_cents")
    result["daily_budget_cents"] = None if daily is None else _amount(daily, "daily_budget_cents")
    result["annual_return_percent"] = _annual_return_percent(payload.get("annual_return_percent"))
    result["one_off_events"] = _validate_one_off_events(payload.get("one_off_events", []))
    result["opening_month_remaining"] = _validate_opening_month_remaining(
        payload.get("opening_month_remaining"), ids
    )
    plan_mode = payload.get("plan_mode", "full")
    if plan_mode not in PLAN_MODES:
        raise ValueError(f"plan_mode must be one of {', '.join(PLAN_MODES)}")
    result["plan_mode"] = plan_mode
    result["category_budgets"] = _validate_category_budgets(payload.get("category_budgets", {}))
    return result


def validate_transaction(payload):
    """Normalize a confirmed actual transaction; calling this does not book it."""
    _object(
        payload,
        ("id", "date", "kind", "amount_cents", "category"),
        (
            "note",
            "linked_plan_item",
            "subcategory",
            "merchant",
            "tags",
            "payment_method",
            "occurred_time",
            "raw_input",
            "category_source",
            "needs_review",
        ),
    )
    if payload["kind"] not in ("income", "expense"):
        raise ValueError("kind must be income or expense")
    note = _optional_text(payload.get("note", ""), "note", max_len=4096, strip=False)
    linked = _optional_text(payload.get("linked_plan_item", ""), "linked_plan_item", max_len=256)
    subcategory = _optional_text(payload.get("subcategory", ""), "subcategory", max_len=256)
    merchant = _optional_text(payload.get("merchant", ""), "merchant", max_len=256)
    raw_input = _optional_text(payload.get("raw_input", ""), "raw_input", max_len=4096)
    category_source = payload.get("category_source", "manual")
    if category_source is None or category_source == "":
        category_source = "manual"
    if category_source not in CATEGORY_SOURCES:
        raise ValueError(f"category_source must be one of {', '.join(CATEGORY_SOURCES)}")
    needs_review = payload.get("needs_review", False)
    if not isinstance(needs_review, bool):
        raise ValueError("needs_review must be a boolean")
    return {
        "id": _text(payload["id"], "transaction id", max_len=256),
        "date": _date(payload["date"]),
        "kind": payload["kind"],
        "amount_cents": _amount(payload["amount_cents"], "amount_cents"),
        "category": _text(payload["category"], "category", max_len=256),
        "subcategory": subcategory,
        "merchant": merchant,
        "tags": normalize_tags(payload.get("tags", [])),
        "payment_method": normalize_payment_method(payload.get("payment_method", "")),
        "occurred_time": _time_hhmm(payload.get("occurred_time", "")),
        "note": note,
        "raw_input": raw_input,
        "linked_plan_item": linked,
        "category_source": category_source,
        "needs_review": needs_review,
    }


def _utc_now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def validate_category_rule(payload):
    """Normalize a user-defined or self-learned classification rule."""
    _object(
        payload,
        ("kind", "match_type", "pattern", "category"),
        ("id", "subcategory", "tags", "linked_plan_item", "priority", "source", "hit_count", "created_at", "updated_at"),
    )
    kind = payload["kind"]
    if kind not in ("income", "expense"):
        raise ValueError("rule kind must be income or expense")
    match_type = payload["match_type"]
    if match_type not in RULE_MATCH_TYPES:
        raise ValueError(f"match_type must be one of {', '.join(RULE_MATCH_TYPES)}")
    pattern = payload["pattern"]
    if match_type == "regex":
        pattern = validate_regex_pattern(pattern)
    else:
        pattern = _text(pattern, "rule pattern")
        if len(pattern) > 120:
            raise ValueError("rule pattern cannot exceed 120 characters")
    raw_cat = _text(payload["category"], "rule category")
    raw_sub = payload.get("subcategory", "")
    if raw_sub is None:
        raw_sub = ""
    if not isinstance(raw_sub, str):
        raise ValueError("rule subcategory must be a string")
    norm_cat, norm_sub, _ = normalize_category(kind, raw_cat, raw_sub)
    tags = normalize_tags(payload.get("tags", []))
    linked = payload.get("linked_plan_item", "")
    if linked is None:
        linked = ""
    if not isinstance(linked, str):
        raise ValueError("rule linked_plan_item must be a string")
    priority = payload.get("priority", 100)
    if type(priority) is not int or not 1 <= priority <= 1000:
        raise ValueError("rule priority must be an integer between 1 and 1000")
    source = payload.get("source", "user")
    if source not in ("user", "learned"):
        raise ValueError("rule source must be user or learned")
    hit_count = payload.get("hit_count", 0)
    if type(hit_count) is not int or hit_count < 0:
        raise ValueError("rule hit_count must be a nonnegative integer")
    rule_id = payload.get("id")
    if rule_id is not None:
        rule_id = _text(rule_id, "rule id")
    else:
        rule_id = "rule-" + secrets.token_hex(6)
    now = _utc_now_iso()
    created_at = payload.get("created_at") or now
    updated_at = payload.get("updated_at") or now
    if not isinstance(created_at, str) or not isinstance(updated_at, str):
        raise ValueError("rule timestamps must be strings")
    return {
        "id": rule_id,
        "kind": kind,
        "match_type": match_type,
        "pattern": pattern,
        "category": norm_cat,
        "subcategory": norm_sub,
        "tags": tags,
        "linked_plan_item": linked.strip(),
        "priority": priority,
        "source": source,
        "hit_count": hit_count,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def validate_adjustment(payload):
    """Normalize a balance reconciliation request."""
    _object(payload, ("id", "date", "actual_balance_cents"), ("note",))
    note = payload.get("note", "")
    if not isinstance(note, str):
        raise ValueError("note must be a string")
    return {
        "id": _text(payload["id"], "adjustment id"),
        "date": _date(payload["date"]),
        "actual_balance_cents": _amount(payload["actual_balance_cents"], "actual_balance_cents", signed=True),
        "note": note,
    }


def validate_date(value):
    return _date(value)


def validate_month(value, field="month"):
    return _month(value, field)


def validate_adjustment_record(payload):
    """Normalize a stored balance adjustment record (used for optimistic delete and backup import)."""
    _object(payload, ("id", "date", "delta_cents"), ("target_balance_cents", "note"))
    adj_id = _text(payload["id"], "adjustment id")
    adj_date = _date(payload["date"])
    delta = _amount(payload["delta_cents"], "delta_cents", signed=True)
    target = payload.get("target_balance_cents")
    target_val = None if target is None else _amount(target, "target_balance_cents", signed=True)
    note = payload.get("note", "")
    if not isinstance(note, str):
        raise ValueError("adjustment note must be a string")
    return {
        "id": adj_id,
        "date": adj_date,
        "delta_cents": delta,
        "target_balance_cents": target_val,
        "note": note,
    }


def validate_bundle(bundle):
    """Validate and normalize a full ledger backup bundle without touching any database."""
    if not isinstance(bundle, dict):
        raise ValueError("backup bundle must be a JSON object")
    if bundle.get("format") != "youyu-ledger-backup":
        raise ValueError("unrecognized backup format; expected youyu-ledger-backup")
    if bundle.get("schema_version") not in (1, 2, 3):
        raise ValueError("unsupported backup schema_version")
    plan_raw = bundle.get("plan")
    if plan_raw is None:
        raise ValueError("backup bundle is missing a plan")
    plan = validate_plan(plan_raw)
    tx_list = bundle.get("transactions", [])
    if not isinstance(tx_list, list):
        raise ValueError("backup transactions must be an array")
    seen_tx = set()
    transactions = []
    for raw_tx in tx_list:
        tx = validate_transaction(raw_tx)
        if tx["id"] in seen_tx:
            raise ValueError(f"duplicate transaction id in backup: {tx['id']}")
        if tx["date"] < plan["opening_date"]:
            raise ValueError(f"transaction {tx['id']} predates plan opening_date")
        seen_tx.add(tx["id"])
        transactions.append(tx)
    adj_list = bundle.get("balance_adjustments", [])
    if not isinstance(adj_list, list):
        raise ValueError("backup balance_adjustments must be an array")
    seen_adj = set()
    adjustments = []
    for raw_adj in adj_list:
        adj = validate_adjustment_record(raw_adj)
        if adj["id"] in seen_adj:
            raise ValueError(f"duplicate adjustment id in backup: {adj['id']}")
        if adj["date"] < plan["opening_date"]:
            raise ValueError(f"adjustment {adj['id']} predates plan opening_date")
        seen_adj.add(adj["id"])
        adjustments.append(adj)
    snapshots_raw = bundle.get("plan_snapshots", {})
    if not isinstance(snapshots_raw, dict):
        raise ValueError("backup plan_snapshots must be an object")
    snapshots = {}
    for month, snap in snapshots_raw.items():
        _month(month, "plan_snapshot month")
        if not isinstance(snap, dict) or "plan" not in snap:
            raise ValueError(f"invalid plan snapshot for {month}")
        rev = snap.get("revision", 1)
        if type(rev) is not int or rev < 1:
            raise ValueError(f"invalid snapshot revision for {month}")
        snapshots[month] = {"revision": rev, "plan": validate_plan(snap["plan"])}
    rules_raw = bundle.get("category_rules", [])
    if not isinstance(rules_raw, list):
        raise ValueError("backup category_rules must be an array")
    seen_rules = set()
    category_rules = []
    for raw_rule in rules_raw:
        rule = validate_category_rule(raw_rule)
        if rule["id"] in seen_rules:
            raise ValueError(f"duplicate category_rule id in backup: {rule['id']}")
        seen_rules.add(rule["id"])
        category_rules.append(rule)
    revision = bundle.get("plan_revision", 1)
    if type(revision) is not int or revision < 1:
        revision = 1
    return {
        "plan_revision": revision,
        "plan": plan,
        "transactions": transactions,
        "balance_adjustments": adjustments,
        "plan_snapshots": snapshots,
        "category_rules": category_rules,
    }


def _table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _column_exists(db, table, column):
    return any(row["name"] == column for row in db.execute(f"PRAGMA table_info({table})"))


def _migrate_v1_to_v2(db):
    if not _column_exists(db, "transactions", "linked_plan_item"):
        db.execute("ALTER TABLE transactions ADD COLUMN linked_plan_item TEXT NOT NULL DEFAULT ''")
    db.execute(
        "CREATE TABLE IF NOT EXISTS balance_adjustments ("
        "id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, "
        "delta_cents INTEGER NOT NULL, target_balance_cents INTEGER, note TEXT NOT NULL)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS balance_adjustments_by_date ON balance_adjustments(date,id)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS plan_snapshots ("
        "month TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL)"
    )
    db.execute("PRAGMA user_version=2")


def _create_v3_objects(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS category_rules ("
        "id TEXT PRIMARY KEY NOT NULL, "
        "kind TEXT NOT NULL CHECK(kind IN ('income','expense')), "
        "match_type TEXT NOT NULL CHECK(match_type IN ('merchant_exact','merchant_contains','keyword','regex')), "
        "pattern TEXT NOT NULL, "
        "category TEXT NOT NULL, "
        "subcategory TEXT NOT NULL DEFAULT '', "
        "tags_json TEXT NOT NULL DEFAULT '[]', "
        "linked_plan_item TEXT NOT NULL DEFAULT '', "
        "priority INTEGER NOT NULL DEFAULT 100, "
        "source TEXT NOT NULL DEFAULT 'user' CHECK(source IN ('user','learned')), "
        "hit_count INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS category_rules_lookup ON category_rules(kind, priority DESC, id)")
    db.execute("CREATE INDEX IF NOT EXISTS transactions_by_kind_cat_date ON transactions(kind, category, date)")
    db.execute("CREATE INDEX IF NOT EXISTS transactions_by_merchant ON transactions(merchant) WHERE merchant != ''")
    db.execute("CREATE INDEX IF NOT EXISTS transactions_by_review ON transactions(needs_review, date) WHERE needs_review = 1")
    db.execute(
        "CREATE VIEW IF NOT EXISTS v_daily_expense_summary AS "
        "SELECT date, kind, COUNT(*) AS entry_count, SUM(amount_cents) AS total_cents "
        "FROM transactions GROUP BY date, kind"
    )
    db.execute(
        "CREATE VIEW IF NOT EXISTS v_monthly_category_stats AS "
        "SELECT substr(date, 1, 7) AS month, kind, category, subcategory, "
        "COUNT(*) AS entry_count, SUM(amount_cents) AS total_cents, "
        "CAST(AVG(amount_cents) AS INTEGER) AS avg_cents, MAX(amount_cents) AS max_cents "
        "FROM transactions GROUP BY substr(date, 1, 7), kind, category, subcategory"
    )
    db.execute(
        "CREATE VIEW IF NOT EXISTS v_merchant_stats AS "
        "SELECT substr(date, 1, 7) AS month, kind, merchant, category, "
        "COUNT(*) AS entry_count, SUM(amount_cents) AS total_cents "
        "FROM transactions WHERE merchant != '' "
        "GROUP BY substr(date, 1, 7), kind, merchant, category"
    )


def _migrate_v2_to_v3(db):
    v3_cols = (
        ("subcategory", "TEXT NOT NULL DEFAULT ''"),
        ("merchant", "TEXT NOT NULL DEFAULT ''"),
        ("tags_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("payment_method", "TEXT NOT NULL DEFAULT ''"),
        ("occurred_time", "TEXT NOT NULL DEFAULT ''"),
        ("raw_input", "TEXT NOT NULL DEFAULT ''"),
        ("category_source", "TEXT NOT NULL DEFAULT 'manual'"),
        ("needs_review", "INTEGER NOT NULL DEFAULT 0 CHECK(needs_review IN (0, 1))"),
    )
    for col_name, col_def in v3_cols:
        if not _column_exists(db, "transactions", col_name):
            db.execute(f"ALTER TABLE transactions ADD COLUMN {col_name} {col_def}")
    _create_v3_objects(db)
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _schema(db, allow_create):
    identity = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if (identity, version) == (APPLICATION_ID, SCHEMA_VERSION):
        return
    if (identity, version) == (APPLICATION_ID, 1):
        if allow_create:
            _migrate_v1_to_v2(db)
            _migrate_v2_to_v3(db)
        return
    if (identity, version) == (APPLICATION_ID, 2):
        if allow_create:
            _migrate_v2_to_v3(db)
        return
    if identity or version or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
        raise ValueError("unrecognized ledger or unsupported schema version")
    if not allow_create:
        raise ValueError("ledger is uninitialized")
    db.execute("CREATE TABLE plan (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
               "revision INTEGER NOT NULL, document TEXT NOT NULL)")
    db.execute("CREATE TABLE transactions (id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, "
               "kind TEXT NOT NULL CHECK(kind IN ('income','expense')), "
               "amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0), "
               "category TEXT NOT NULL, note TEXT NOT NULL, "
               "linked_plan_item TEXT NOT NULL DEFAULT '', "
               "subcategory TEXT NOT NULL DEFAULT '', "
               "merchant TEXT NOT NULL DEFAULT '', "
               "tags_json TEXT NOT NULL DEFAULT '[]', "
               "payment_method TEXT NOT NULL DEFAULT '', "
               "occurred_time TEXT NOT NULL DEFAULT '', "
               "raw_input TEXT NOT NULL DEFAULT '', "
               "category_source TEXT NOT NULL DEFAULT 'manual', "
               "needs_review INTEGER NOT NULL DEFAULT 0 CHECK(needs_review IN (0, 1)))")
    db.execute("CREATE INDEX transactions_by_date ON transactions(date,id)")
    db.execute("CREATE TABLE balance_adjustments (id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, "
               "delta_cents INTEGER NOT NULL, target_balance_cents INTEGER, note TEXT NOT NULL)")
    db.execute("CREATE INDEX balance_adjustments_by_date ON balance_adjustments(date,id)")
    db.execute("CREATE TABLE plan_snapshots (month TEXT PRIMARY KEY NOT NULL, "
               "revision INTEGER NOT NULL, document TEXT NOT NULL)")
    _create_v3_objects(db)
    db.execute(f"PRAGMA application_id={APPLICATION_ID}")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def open_db(path, write=False):
    """Open a local ledger, creating an empty schema only for an explicit writer."""
    dest = Path(path).expanduser().resolve()
    created_fresh = False
    if write:
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not dest.exists():
            # Initialize schema in a private temp file before linking so concurrent readers
            # never observe a 0-byte uninitialized file.
            tmp_fd, tmp_name = tempfile.mkstemp(prefix=".youyu-init-", suffix=".sqlite3", dir=dest.parent)
            os.close(tmp_fd)
            tmp_path = Path(tmp_name)
            try:
                if os.name == "posix":
                    os.chmod(tmp_path, 0o600)
                init_db = sqlite3.connect(str(tmp_path), timeout=10)
                try:
                    with init_db:
                        _schema(init_db, True)
                finally:
                    init_db.close()
                try:
                    os.link(tmp_path, dest)
                    created_fresh = True
                except FileExistsError:
                    pass
                except OSError as exc:
                    if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EACCES):
                        raise
                    try:
                        fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        pass
                    else:
                        os.close(fd)
                        created_fresh = True
            finally:
                tmp_path.unlink(missing_ok=True)
    if not dest.is_file():
        raise ValueError("ledger not found; initialize a plan first")
    mode = "rw" if write else "ro"
    db = sqlite3.connect(f"{dest.as_uri()}?mode={mode}", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA busy_timeout=10000")
        if write:
            try:
                db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            _schema(db, write)
    except BaseException:
        db.close()
        if created_fresh:
            dest.unlink(missing_ok=True)
        raise
    return db


def _row_to_tx(row):
    raw = dict(row)
    tags_json = raw.pop("tags_json", "[]")
    try:
        parsed_tags = json.loads(tags_json) if isinstance(tags_json, str) else []
        if not isinstance(parsed_tags, list):
            parsed_tags = []
    except ValueError:
        parsed_tags = []
    return {
        "id": raw["id"],
        "date": raw["date"],
        "kind": raw["kind"],
        "amount_cents": raw["amount_cents"],
        "category": raw["category"],
        "subcategory": raw.get("subcategory") or "",
        "merchant": raw.get("merchant") or "",
        "tags": parsed_tags,
        "payment_method": raw.get("payment_method") or "",
        "occurred_time": raw.get("occurred_time") or "",
        "note": raw.get("note") or "",
        "raw_input": raw.get("raw_input") or "",
        "linked_plan_item": raw.get("linked_plan_item") or "",
        "category_source": raw.get("category_source") or "manual",
        "needs_review": bool(raw.get("needs_review", 0)),
    }


def _tx_db_params(tx):
    return {
        "id": tx["id"],
        "date": tx["date"],
        "kind": tx["kind"],
        "amount_cents": tx["amount_cents"],
        "category": tx["category"],
        "subcategory": tx["subcategory"],
        "merchant": tx["merchant"],
        "tags_json": json.dumps(tx["tags"], ensure_ascii=False, allow_nan=False),
        "payment_method": tx["payment_method"],
        "occurred_time": tx["occurred_time"],
        "note": tx["note"],
        "raw_input": tx["raw_input"],
        "linked_plan_item": tx["linked_plan_item"],
        "category_source": tx["category_source"],
        "needs_review": 1 if tx["needs_review"] else 0,
    }


def _row_to_rule(row):
    raw = dict(row)
    tags_json = raw.pop("tags_json", "[]")
    try:
        parsed_tags = json.loads(tags_json) if isinstance(tags_json, str) else []
        if not isinstance(parsed_tags, list):
            parsed_tags = []
    except ValueError:
        parsed_tags = []
    return {
        "id": raw["id"],
        "kind": raw["kind"],
        "match_type": raw["match_type"],
        "pattern": raw["pattern"],
        "category": raw["category"],
        "subcategory": raw.get("subcategory") or "",
        "tags": parsed_tags,
        "linked_plan_item": raw.get("linked_plan_item") or "",
        "priority": int(raw.get("priority", 100)),
        "source": raw.get("source") or "user",
        "hit_count": int(raw.get("hit_count", 0)),
        "created_at": raw.get("created_at") or "",
        "updated_at": raw.get("updated_at") or "",
    }


def get_plan(db):
    row = db.execute("SELECT revision,document FROM plan WHERE singleton=1").fetchone()
    if row is None:
        return {"revision": 0, "plan": None}
    return {"revision": row["revision"], "plan": _fill_plan_defaults(json.loads(row["document"]))}


def get_plan_snapshot_for_month(db, month):
    """Return a preserved monthly plan snapshot if one exists for month, else None."""
    if not _table_exists(db, "plan_snapshots"):
        return None
    _month(month)
    row = db.execute("SELECT revision,document FROM plan_snapshots WHERE month=?", (month,)).fetchone()
    if row is None:
        return None
    return {"revision": row["revision"], "plan": _fill_plan_defaults(json.loads(row["document"]))}


def list_plan_snapshots(db):
    if not _table_exists(db, "plan_snapshots"):
        return {}
    rows = db.execute("SELECT month,revision,document FROM plan_snapshots ORDER BY month").fetchall()
    return {
        row["month"]: {"revision": row["revision"], "plan": _fill_plan_defaults(json.loads(row["document"]))}
        for row in rows
    }


def resolve_month_snapshot(db, month):
    """Resolve the effective historical plan snapshot for month using indexed SQL lookups."""
    if not _table_exists(db, "plan_snapshots"):
        return None
    _month(month)
    latest_row = db.execute("SELECT MAX(month) AS latest FROM plan_snapshots").fetchone()
    latest_month = latest_row["latest"] if latest_row is not None else None
    if not latest_month or month >= latest_month:
        return None
    row = db.execute(
        "SELECT revision,document FROM plan_snapshots WHERE month <= ? ORDER BY month DESC LIMIT 1",
        (month,),
    ).fetchone()
    if row is None:
        return None
    return {"revision": row["revision"], "plan": _fill_plan_defaults(json.loads(row["document"]))}


def _check_ledger_balance_bounds_in_tx(db, plan):
    tx_net = db.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount_cents ELSE -amount_cents END), 0) FROM transactions"
    ).fetchone()[0]
    adj_net = 0
    if _table_exists(db, "balance_adjustments"):
        adj_net = db.execute("SELECT COALESCE(SUM(delta_cents), 0) FROM balance_adjustments").fetchone()[0]
    total = plan["opening_balance_cents"] + tx_net + adj_net
    if not -MAX_CENTS <= total <= MAX_CENTS:
        raise ValueError(f"resulting ledger balance exceeds integer fen range [-{MAX_CENTS}, {MAX_CENTS}]")


def _write_plan_in_tx(db, plan, expected_revision, effective_month=None, reference_month=None):
    current = get_plan(db)
    revision = current["revision"]
    if expected_revision in (revision, revision - 1) and current["plan"] == plan:
        if effective_month is not None and expected_revision == revision and _table_exists(db, "plan_snapshots"):
            latest_row = db.execute("SELECT MAX(month) AS latest FROM plan_snapshots").fetchone()
            latest_snap = latest_row["latest"] if latest_row is not None else None
            if latest_snap is not None and effective_month < latest_snap:
                raise ValueError(
                    f"effective_month {effective_month} precedes existing newer plan snapshot {latest_snap}"
                )
            db.execute(
                "INSERT OR REPLACE INTO plan_snapshots(month,revision,document) VALUES(?,?,?)",
                (effective_month, revision, json.dumps(plan, ensure_ascii=False, allow_nan=False)),
            )
        return current
    if expected_revision != revision:
        raise ValueError(f"plan revision conflict; current revision is {revision}")
    if db.execute("SELECT 1 FROM transactions WHERE date < ? LIMIT 1",
                  (plan["opening_date"],)).fetchone():
        raise ValueError("opening_date would exclude a recorded transaction")
    if _table_exists(db, "balance_adjustments") and db.execute(
        "SELECT 1 FROM balance_adjustments WHERE date < ? LIMIT 1",
        (plan["opening_date"],),
    ).fetchone():
        raise ValueError("opening_date would exclude a recorded balance adjustment")
    _check_ledger_balance_bounds_in_tx(db, plan)
    has_snapshots = _table_exists(db, "plan_snapshots")
    latest_snap_month = None
    if has_snapshots:
        latest_row = db.execute("SELECT MAX(month) AS latest FROM plan_snapshots").fetchone()
        latest_snap_month = latest_row["latest"] if latest_row is not None else None
    if effective_month is not None and latest_snap_month is not None and effective_month < latest_snap_month:
        raise ValueError(
            f"effective_month {effective_month} precedes existing newer plan snapshot {latest_snap_month}"
        )
    encoded = json.dumps(plan, ensure_ascii=False, allow_nan=False)
    next_revision = revision + 1
    db.execute("INSERT OR REPLACE INTO plan(singleton,revision,document) VALUES(1,?,?)",
               (next_revision, encoded))
    if has_snapshots:
        if effective_month is not None:
            snap_month = effective_month
        elif current["plan"] is None:
            snap_month = plan["opening_date"][:7]
        else:
            candidates = [plan["opening_date"][:7]]
            if latest_snap_month is not None:
                candidates.append(latest_snap_month)
            if reference_month is not None:
                candidates.append(reference_month)
            snap_month = max(candidates)
        # Preserve the prior plan snapshot for its opening month when moving into a newer effective month.
        if current["plan"] is not None:
            prior_opening_month = current["plan"]["opening_date"][:7]
            if prior_opening_month < snap_month:
                db.execute(
                    "INSERT OR IGNORE INTO plan_snapshots(month,revision,document) VALUES(?,?,?)",
                    (prior_opening_month, revision,
                     json.dumps(current["plan"], ensure_ascii=False, allow_nan=False)),
                )
        db.execute(
            "INSERT OR REPLACE INTO plan_snapshots(month,revision,document) VALUES(?,?,?)",
            (snap_month, next_revision, encoded),
        )
    return {"revision": next_revision, "plan": plan}


def put_plan(db, payload, expected_revision, effective_month=None, reference_month=None):
    """Replace the full plan atomically; revision zero initializes a new plan."""
    plan = validate_plan(payload)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("expected_revision must be a nonnegative integer")
    if effective_month is not None:
        effective_month = _month(effective_month, "effective_month")
    if reference_month is not None:
        reference_month = _month(reference_month, "reference_month")
    with db:
        db.execute("BEGIN IMMEDIATE")
        return _write_plan_in_tx(
            db, plan, expected_revision, effective_month=effective_month, reference_month=reference_month
        )


_PATCH_SCALAR_KEYS = (
    "opening_date",
    "opening_balance_cents",
    "monthly_income_cents",
    "minimum_savings_cents",
    "goal_cents",
    "goal_deadline_month",
    "daily_budget_cents",
    "annual_return_percent",
    "opening_month_remaining",
    "plan_mode",
)
_PATCH_COLLECTION_KEYS = (
    "upsert_fixed_expenses",
    "remove_fixed_expense_ids",
    "upsert_one_off_events",
    "remove_one_off_event_ids",
    "set_monthly_income_overrides",
    "set_category_budgets",
)
_FULL_PLAN_PROMOTION_KEYS = frozenset({
    "opening_balance_cents",
    "monthly_income_cents",
    "goal_cents",
    "minimum_savings_cents",
    "upsert_fixed_expenses",
})


def patch_plan(db, patch, expected_revision, effective_month=None, reference_month=None):
    """Apply a validated partial update to an existing plan atomically."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("patch must be a non-empty JSON object")
    allowed = set(_PATCH_SCALAR_KEYS) | set(_PATCH_COLLECTION_KEYS)
    unexpected = set(patch) - allowed
    if unexpected:
        raise ValueError("unknown patch fields: " + ", ".join(sorted(unexpected)))
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError("expected_revision must be a positive integer when patching an existing plan")
    if effective_month is not None:
        effective_month = _month(effective_month, "effective_month")
    if reference_month is not None:
        reference_month = _month(reference_month, "reference_month")

    with db:
        db.execute("BEGIN IMMEDIATE")
        current = get_plan(db)
        if current["plan"] is None:
            raise ValueError("no plan has been initialized; use set_plan with expected_revision 0 first")
        if expected_revision != current["revision"]:
            raise ValueError(f"plan revision conflict; current revision is {current['revision']}")

        draft = copy.deepcopy(current["plan"])
        changed = []

        for key in _PATCH_SCALAR_KEYS:
            if key in patch:
                draft[key] = patch[key]
                changed.append(key)

        if "remove_fixed_expense_ids" in patch:
            rem_ids = patch["remove_fixed_expense_ids"]
            if not isinstance(rem_ids, list):
                raise ValueError("remove_fixed_expense_ids must be an array")
            rem_set = {_text(fid, "remove_fixed_expense_id") for fid in rem_ids}
            draft["fixed_expenses"] = [item for item in draft["fixed_expenses"] if item["id"] not in rem_set]
            if isinstance(draft.get("opening_month_remaining"), dict):
                rem_fids = draft["opening_month_remaining"].get("fixed_expense_ids", [])
                if not isinstance(rem_fids, list):
                    raise ValueError("opening_month_remaining.fixed_expense_ids must be an array")
                draft["opening_month_remaining"]["fixed_expense_ids"] = [
                    fid for fid in rem_fids if fid not in rem_set
                ]
            changed.append("fixed_expenses")

        if "upsert_fixed_expenses" in patch:
            items = patch["upsert_fixed_expenses"]
            if not isinstance(items, list):
                raise ValueError("upsert_fixed_expenses must be an array")
            by_id = {item["id"]: idx for idx, item in enumerate(draft["fixed_expenses"])}
            seen_patch_ids = set()
            for raw in items:
                if not isinstance(raw, dict):
                    raise ValueError("each upsert_fixed_expenses item must be an object")
                extra = set(raw) - {"id", "name", "amount_cents", "color"}
                if extra:
                    raise ValueError("unknown fixed expense patch fields: " + ", ".join(sorted(extra)))
                item_id = _text(raw.get("id"), "fixed expense id")
                if item_id in seen_patch_ids:
                    raise ValueError(f"duplicate fixed expense id in patch: {item_id}")
                seen_patch_ids.add(item_id)
                if item_id in by_id:
                    merged = dict(draft["fixed_expenses"][by_id[item_id]])
                    merged.update({k: v for k, v in raw.items() if k != "id"})
                    merged["id"] = item_id
                    draft["fixed_expenses"][by_id[item_id]] = merged
                else:
                    if "name" not in raw or "amount_cents" not in raw:
                        raise ValueError(f"new fixed expense {item_id} requires name and amount_cents")
                    color = (
                        raw["color"]
                        if "color" in raw
                        else DEFAULT_BILL_COLORS[len(draft["fixed_expenses"]) % len(DEFAULT_BILL_COLORS)]
                    )
                    by_id[item_id] = len(draft["fixed_expenses"])
                    draft["fixed_expenses"].append({
                        "id": item_id,
                        "name": raw["name"],
                        "amount_cents": raw["amount_cents"],
                        "color": color,
                    })
            if "fixed_expenses" not in changed:
                changed.append("fixed_expenses")

        if "remove_one_off_event_ids" in patch:
            rem_ids = patch["remove_one_off_event_ids"]
            if not isinstance(rem_ids, list):
                raise ValueError("remove_one_off_event_ids must be an array")
            rem_set = {_text(eid, "remove_one_off_event_id") for eid in rem_ids}
            draft["one_off_events"] = [ev for ev in draft.get("one_off_events", []) if ev["id"] not in rem_set]
            changed.append("one_off_events")

        if "upsert_one_off_events" in patch:
            events = patch["upsert_one_off_events"]
            if not isinstance(events, list):
                raise ValueError("upsert_one_off_events must be an array")
            draft.setdefault("one_off_events", [])
            by_id = {ev["id"]: idx for idx, ev in enumerate(draft["one_off_events"])}
            seen_event_ids = set()
            for raw in events:
                if not isinstance(raw, dict):
                    raise ValueError("each upsert_one_off_events item must be an object")
                extra = set(raw) - {"id", "month", "kind", "amount_cents", "name"}
                if extra:
                    raise ValueError("unknown one_off_event patch fields: " + ", ".join(sorted(extra)))
                ev_id = _text(raw.get("id"), "one_off_event id")
                if ev_id in seen_event_ids:
                    raise ValueError(f"duplicate one_off_event id in patch: {ev_id}")
                seen_event_ids.add(ev_id)
                if ev_id in by_id:
                    merged = dict(draft["one_off_events"][by_id[ev_id]])
                    merged.update({k: v for k, v in raw.items() if k != "id"})
                    merged["id"] = ev_id
                    draft["one_off_events"][by_id[ev_id]] = merged
                else:
                    missing = {"month", "kind", "amount_cents", "name"} - set(raw)
                    if missing:
                        raise ValueError(f"new one_off_event {ev_id} missing fields: " + ", ".join(sorted(missing)))
                    by_id[ev_id] = len(draft["one_off_events"])
                    draft["one_off_events"].append({
                        "id": ev_id,
                        "month": raw["month"],
                        "kind": raw["kind"],
                        "amount_cents": raw["amount_cents"],
                        "name": raw["name"],
                    })
            if "one_off_events" not in changed:
                changed.append("one_off_events")

        if "set_monthly_income_overrides" in patch:
            overrides = patch["set_monthly_income_overrides"]
            if not isinstance(overrides, dict):
                raise ValueError("set_monthly_income_overrides must map YYYY-MM to integer fen or null")
            draft.setdefault("monthly_income_overrides", {})
            for month_key, amount in overrides.items():
                _month(month_key, "monthly_income_overrides key")
                if amount is None:
                    draft["monthly_income_overrides"].pop(month_key, None)
                else:
                    draft["monthly_income_overrides"][month_key] = amount
            changed.append("monthly_income_overrides")

        if "set_category_budgets" in patch:
            budgets = patch["set_category_budgets"]
            if not isinstance(budgets, dict):
                raise ValueError("set_category_budgets must map category names to integer fen or null")
            draft.setdefault("category_budgets", {})
            seen_canon = {}
            for raw_cat, amount in budgets.items():
                cat_text = _text(raw_cat, "set_category_budgets key")
                norm_cat, _, _ = normalize_category("expense", cat_text)
                if norm_cat in seen_canon and seen_canon[norm_cat] != amount:
                    raise ValueError(f"conflicting category_budgets entries for canonical category: {norm_cat}")
                seen_canon[norm_cat] = amount
                if amount is None:
                    draft["category_budgets"].pop(cat_text, None)
                    draft["category_budgets"].pop(norm_cat, None)
                else:
                    draft["category_budgets"][norm_cat] = amount
            changed.append("category_budgets")

        if (
            current["plan"].get("plan_mode") == "bookkeeping_only"
            and "plan_mode" not in patch
            and any(k in patch for k in _FULL_PLAN_PROMOTION_KEYS)
        ):
            draft["plan_mode"] = "full"
            if "plan_mode" not in changed:
                changed.append("plan_mode")

        validated = validate_plan(draft)
        actual_changed = [key for key in changed if current["plan"].get(key) != validated.get(key)]
        result = _write_plan_in_tx(
            db,
            validated,
            expected_revision,
            effective_month=effective_month,
            reference_month=reference_month,
        )
        return {
            "revision": result["revision"],
            "plan": result["plan"],
            "changed_fields": actual_changed,
        }


def _ensure_bookkeeping_plan_in_tx(db, earliest_date):
    """Initialize or adjust a zero-friction bookkeeping_only plan inside an active write tx."""
    current = get_plan(db)
    plan = current["plan"]
    if plan is None:
        fresh_plan = validate_plan({
            "opening_date": earliest_date,
            "opening_balance_cents": 0,
            "monthly_income_cents": None,
            "fixed_expenses": [],
            "minimum_savings_cents": [],
            "goal_cents": None,
            "plan_mode": "bookkeeping_only",
            "category_budgets": {},
        })
        saved = _write_plan_in_tx(db, fresh_plan, 0, effective_month=earliest_date[:7])
        return saved["plan"], True
    if (
        plan.get("plan_mode") == "bookkeeping_only"
        and plan["opening_balance_cents"] == 0
        and earliest_date < plan["opening_date"]
    ):
        updated = copy.deepcopy(plan)
        updated["opening_date"] = earliest_date
        encoded = json.dumps(updated, ensure_ascii=False, allow_nan=False)
        next_revision = current["revision"] + 1
        db.execute("UPDATE plan SET revision=?, document=? WHERE singleton=1", (next_revision, encoded))
        if _table_exists(db, "plan_snapshots"):
            existing_snaps = list_plan_snapshots(db)
            for snap_month, snap in existing_snaps.items():
                if snap["plan"]["opening_date"] > earliest_date:
                    snap_plan = copy.deepcopy(snap["plan"])
                    snap_plan["opening_date"] = earliest_date
                    db.execute(
                        "UPDATE plan_snapshots SET document=? WHERE month=?",
                        (json.dumps(snap_plan, ensure_ascii=False, allow_nan=False), snap_month),
                    )
            db.execute(
                "INSERT OR IGNORE INTO plan_snapshots(month,revision,document) VALUES(?,?,?)",
                (earliest_date[:7], next_revision, encoded),
            )
        return updated, False
    return plan, False


def _upsert_category_rule_in_tx(db, payload):
    explicit_id = isinstance(payload, dict) and payload.get("id") is not None
    rule = validate_category_rule(payload)
    now = _utc_now_iso()
    by_id = (
        db.execute("SELECT * FROM category_rules WHERE id=?", (rule["id"],)).fetchone()
        if explicit_id
        else None
    )
    by_key = db.execute(
        "SELECT * FROM category_rules WHERE kind=? AND match_type=? AND lower(pattern)=lower(?)",
        (rule["kind"], rule["match_type"], rule["pattern"]),
    ).fetchone()
    if by_id is not None and by_key is not None and by_id["id"] != by_key["id"]:
        raise ValueError(
            f"category rule conflicts with existing rule {by_key['id']} for the same kind, match_type, and pattern"
        )
    existing_row = by_id if by_id is not None else by_key
    if existing_row is not None:
        existing = _row_to_rule(existing_row)
        merged = {
            "id": existing["id"],
            "kind": rule["kind"],
            "match_type": rule["match_type"],
            "pattern": rule["pattern"],
            "category": rule["category"],
            "subcategory": rule["subcategory"],
            "tags_json": json.dumps(rule["tags"], ensure_ascii=False, allow_nan=False),
            "linked_plan_item": rule["linked_plan_item"],
            "priority": rule["priority"],
            "source": rule["source"],
            "hit_count": existing["hit_count"],
            "created_at": existing["created_at"],
            "updated_at": now,
        }
        db.execute(
            "UPDATE category_rules SET kind=:kind,match_type=:match_type,pattern=:pattern,"
            "category=:category,subcategory=:subcategory,tags_json=:tags_json,"
            "linked_plan_item=:linked_plan_item,priority=:priority,source=:source,"
            "updated_at=:updated_at WHERE id=:id",
            merged,
        )
        return _row_to_rule(merged), False
    row_params = {
        "id": rule["id"],
        "kind": rule["kind"],
        "match_type": rule["match_type"],
        "pattern": rule["pattern"],
        "category": rule["category"],
        "subcategory": rule["subcategory"],
        "tags_json": json.dumps(rule["tags"], ensure_ascii=False, allow_nan=False),
        "linked_plan_item": rule["linked_plan_item"],
        "priority": rule["priority"],
        "source": rule["source"],
        "hit_count": rule["hit_count"],
        "created_at": rule["created_at"],
        "updated_at": now,
    }
    db.execute(
        "INSERT INTO category_rules(id,kind,match_type,pattern,category,subcategory,tags_json,"
        "linked_plan_item,priority,source,hit_count,created_at,updated_at) "
        "VALUES(:id,:kind,:match_type,:pattern,:category,:subcategory,:tags_json,"
        ":linked_plan_item,:priority,:source,:hit_count,:created_at,:updated_at)",
        row_params,
    )
    return _row_to_rule(row_params), True


def list_category_rules(db, *, kind=None):
    if not _table_exists(db, "category_rules"):
        return []
    if kind is not None:
        if kind not in ("income", "expense"):
            raise ValueError("kind must be income or expense")
        rows = db.execute(
            "SELECT * FROM category_rules WHERE kind=? ORDER BY priority DESC, id ASC",
            (kind,),
        ).fetchall()
    else:
        rows = db.execute("SELECT * FROM category_rules ORDER BY kind ASC, priority DESC, id ASC").fetchall()
    return [_row_to_rule(r) for r in rows]


def upsert_category_rule(db, payload, *, apply_to_existing=False):
    """Create or update a classification rule atomically, optionally reclassifying matching entries."""
    from youyu_classify import match_user_rule

    with db:
        db.execute("BEGIN IMMEDIATE")
        saved, created = _upsert_category_rule_in_tx(db, payload)
        reclassified_ids = []
        if apply_to_existing:
            kind_rules = sort_user_rules(list_category_rules(db, kind=saved["kind"]))
            regex_cache = build_rule_regex_cache(kind_rules)
            rows = db.execute("SELECT * FROM transactions WHERE kind=? ORDER BY date,id", (saved["kind"],)).fetchall()
            for row in rows:
                tx = _row_to_tx(row)
                if tx["category_source"] == "user_explicit":
                    continue
                combined = " ".join(p for p in (tx["note"], tx["raw_input"]) if p).strip()
                top_rule = None
                for rule in kind_rules:
                    if match_user_rule(
                        rule,
                        merchant=tx["merchant"],
                        text=combined,
                        compiled_rx=regex_cache.get(rule["id"]),
                    ):
                        top_rule = rule
                        break
                if top_rule is not None and top_rule["id"] == saved["id"]:
                    merged_tags = normalize_tags(tx["tags"] + saved["tags"])
                    new_link = tx["linked_plan_item"] or saved["linked_plan_item"]
                    if saved["subcategory"]:
                        new_sub = saved["subcategory"]
                    elif tx["category"] == saved["category"]:
                        new_sub = tx["subcategory"]
                    else:
                        new_sub = ""
                    changed = (
                        tx["category"] != saved["category"]
                        or new_sub != tx["subcategory"]
                        or merged_tags != tx["tags"]
                        or new_link != tx["linked_plan_item"]
                        or tx["needs_review"]
                    )
                    if changed:
                        db.execute(
                            "UPDATE transactions SET category=?,subcategory=?,tags_json=?,linked_plan_item=?,"
                            "category_source='learned_rule',needs_review=0 WHERE id=?",
                            (
                                saved["category"],
                                new_sub,
                                json.dumps(merged_tags, ensure_ascii=False, allow_nan=False),
                                new_link,
                                tx["id"],
                            ),
                        )
                        reclassified_ids.append(tx["id"])
        return {
            "rule": saved,
            "created": created,
            "reclassified_count": len(reclassified_ids),
            "reclassified_ids": reclassified_ids,
        }


def delete_category_rule(db, rule_id):
    cleaned_id = _text(rule_id, "rule_id")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not _table_exists(db, "category_rules"):
            raise ValueError(f"category rule not found: {cleaned_id}")
        row = db.execute("SELECT * FROM category_rules WHERE id=?", (cleaned_id,)).fetchone()
        if row is None:
            raise ValueError(f"category rule not found: {cleaned_id}")
        db.execute("DELETE FROM category_rules WHERE id=?", (cleaned_id,))
        return _row_to_rule(row)


def _book_in_tx(db, plan, tx, previous=None):
    if tx["date"] < plan["opening_date"]:
        raise ValueError("transaction predates opening_date")
    row = db.execute("SELECT * FROM transactions WHERE id=?", (tx["id"],)).fetchone()
    existing = _row_to_tx(row) if row is not None else None
    if existing is not None and existing == tx:
        return tx, True
    params = _tx_db_params(tx)
    if previous is not None:
        if existing is None or existing != previous:
            raise ValueError("transaction correction conflict; read the current record")
        db.execute(
            "UPDATE transactions SET date=:date,kind=:kind,amount_cents=:amount_cents,"
            "category=:category,subcategory=:subcategory,merchant=:merchant,tags_json=:tags_json,"
            "payment_method=:payment_method,occurred_time=:occurred_time,note=:note,raw_input=:raw_input,"
            "linked_plan_item=:linked_plan_item,category_source=:category_source,needs_review=:needs_review "
            "WHERE id=:id",
            params,
        )
    elif existing is None:
        db.execute(
            "INSERT INTO transactions(id,date,kind,amount_cents,category,subcategory,merchant,tags_json,"
            "payment_method,occurred_time,note,raw_input,linked_plan_item,category_source,needs_review) "
            "VALUES(:id,:date,:kind,:amount_cents,:category,:subcategory,:merchant,:tags_json,"
            ":payment_method,:occurred_time,:note,:raw_input,:linked_plan_item,:category_source,:needs_review)",
            params,
        )
    else:
        raise ValueError("transaction id exists with different content; use a correction")
    return tx, False


def _book(db, tx, previous=None, *, auto_init=False):
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            if not auto_init:
                raise ValueError("initialize a plan before recording transactions")
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, tx["date"])
        elif auto_init:
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, tx["date"])
        saved, replay = _book_in_tx(db, plan, tx, previous=previous)
        if not replay:
            _check_ledger_balance_bounds_in_tx(db, plan)
        return saved


def put_transaction(db, payload, *, auto_init=False):
    return _book(db, validate_transaction(payload), auto_init=auto_init)


def put_transaction_with_meta(db, payload, *, auto_init=False):
    tx = validate_transaction(payload)
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            if not auto_init:
                raise ValueError("initialize a plan before recording transactions")
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, tx["date"])
        elif auto_init:
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, tx["date"])
        saved, replay = _book_in_tx(db, plan, tx)
        if not replay:
            _check_ledger_balance_bounds_in_tx(db, plan)
        return saved, replay


def put_transactions_batch(db, payloads, *, auto_init=False):
    """Validate and book a batch of transactions atomically."""
    if not isinstance(payloads, list) or not payloads:
        raise ValueError("transactions must be a non-empty array")
    if len(payloads) > 100:
        raise ValueError("batch size cannot exceed 100 transactions")
    normalized = [validate_transaction(item) for item in payloads]
    seen = {}
    for tx in normalized:
        prev = seen.get(tx["id"])
        if prev is not None and prev != tx:
            raise ValueError(f"conflicting duplicate transaction id in batch: {tx['id']}")
        seen[tx["id"]] = tx
    earliest_date = min(tx["date"] for tx in normalized)
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            if not auto_init:
                raise ValueError("initialize a plan before recording transactions")
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, earliest_date)
        elif auto_init:
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, earliest_date)
        results = []
        any_new = False
        for tx in normalized:
            saved, replay = _book_in_tx(db, plan, tx)
            any_new = any_new or not replay
            results.append({"transaction": saved, "idempotent_replay": replay})
        if any_new:
            _check_ledger_balance_bounds_in_tx(db, plan)
        return results


def _normalize_smart_item(raw, default_date):
    if not isinstance(raw, dict):
        raise ValueError("each smart_record item must be a JSON object")
    allowed = {
        "id", "date", "kind", "amount_cents", "purpose", "note", "merchant",
        "category", "subcategory", "category_locked", "tags", "payment_method",
        "occurred_time", "raw_input", "linked_plan_item", "needs_review",
    }
    extra = set(raw) - allowed
    if extra:
        raise ValueError("unknown smart_record fields: " + ", ".join(sorted(extra)))
    if "amount_cents" not in raw:
        raise ValueError("smart_record item requires amount_cents")
    amount_cents = _amount(raw["amount_cents"], "amount_cents")
    kind = raw.get("kind", "expense")
    if kind not in ("income", "expense"):
        raise ValueError("kind must be income or expense")
    tx_date = _date(raw["date"]) if raw.get("date") else _date(default_date)
    explicit_id = bool(raw.get("id"))
    tx_id = _text(raw["id"], "transaction id", max_len=256) if explicit_id else f"smart-{tx_date.replace('-', '')}-{secrets.token_hex(8)}"
    purpose = _optional_text(raw.get("purpose", ""), "purpose", max_len=2048)
    note = _optional_text(raw.get("note", ""), "note", max_len=4096)
    if purpose and note and purpose not in note:
        merged_note = f"{purpose}；{note}"
    else:
        merged_note = note or purpose
    if len(merged_note) > 4096:
        raise ValueError("note cannot exceed 4096 characters")
    merchant = _optional_text(raw.get("merchant", ""), "merchant", max_len=256)
    raw_input = _optional_text(raw.get("raw_input", ""), "raw_input", max_len=4096)
    cat = _optional_text(raw.get("category", ""), "category", max_len=256)
    sub = _optional_text(raw.get("subcategory", ""), "subcategory", max_len=256)
    cat_locked = raw.get("category_locked", False)
    if not isinstance(cat_locked, bool):
        raise ValueError("category_locked must be a boolean")
    needs_review = raw.get("needs_review")
    if needs_review is not None and not isinstance(needs_review, bool):
        raise ValueError("needs_review must be a boolean")
    linked = _optional_text(raw.get("linked_plan_item", ""), "linked_plan_item", max_len=256)
    return {
        "id": tx_id,
        "explicit_id": explicit_id,
        "date": tx_date,
        "kind": kind,
        "amount_cents": amount_cents,
        "note": merged_note,
        "merchant": merchant,
        "category": cat,
        "subcategory": sub,
        "category_locked": cat_locked,
        "tags": normalize_tags(raw.get("tags", [])),
        "payment_method": normalize_payment_method(raw.get("payment_method", "")),
        "occurred_time": _time_hhmm(raw.get("occurred_time", "")),
        "raw_input": raw_input,
        "linked_plan_item": linked,
        "needs_review": needs_review,
    }


def _pending_plan_items_for_month(plan, month_rows, month):
    paid_fixed = {
        r["linked_plan_item"].split(":", 1)[1]
        for r in month_rows
        if r["kind"] == "expense" and r["linked_plan_item"].startswith("fixed:")
    }
    paid_one_offs = {
        r["linked_plan_item"].split(":", 1)[1]
        for r in month_rows
        if r["linked_plan_item"].startswith("one_off:")
    }
    pending_fixed = [item for item in plan.get("fixed_expenses", []) if item["id"] not in paid_fixed]
    pending_one_offs = [
        ev for ev in plan.get("one_off_events", [])
        if ev["month"] == month and ev["id"] not in paid_one_offs
    ]
    return pending_fixed, pending_one_offs


def _smart_input_matches_existing(item, existing):
    """Return True when a retried explicit-ID smart item matches the stored record's raw user inputs."""
    if not (
        existing["date"] == item["date"]
        and existing["kind"] == item["kind"]
        and existing["amount_cents"] == item["amount_cents"]
        and existing["note"] == item["note"]
        and existing["merchant"] == item["merchant"]
        and existing["occurred_time"] == item["occurred_time"]
        and existing["raw_input"] == item["raw_input"]
        and existing["payment_method"] == item["payment_method"]
        and existing["linked_plan_item"] == item["linked_plan_item"]
        and set(item["tags"]).issubset(set(existing["tags"]))
    ):
        return False
    if item["category_locked"] and item["category"]:
        locked_cat, _, _ = normalize_category(item["kind"], item["category"], item["subcategory"])
        return existing["category"] == locked_cat
    return True


def book_smart_transactions(db, raw_items, *, default_date, auto_init=True):
    """Classify and atomically book 1-50 standardized smart-bookkeeping items."""
    if not isinstance(raw_items, list) or not raw_items:
        raise ValueError("items must be a non-empty array")
    if len(raw_items) > 50:
        raise ValueError("smart_record batch size cannot exceed 50 items")
    prepared = [_normalize_smart_item(item, default_date) for item in raw_items]
    earliest_date = min(item["date"] for item in prepared)

    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        auto_initialized = False
        if plan is None:
            if not auto_init:
                raise ValueError("initialize a plan before recording transactions")
            plan, auto_initialized = _ensure_bookkeeping_plan_in_tx(db, earliest_date)
        elif auto_init:
            plan, _ = _ensure_bookkeeping_plan_in_tx(db, earliest_date)

        user_rules = sort_user_rules(list_category_rules(db))
        regex_cache = build_rule_regex_cache(user_rules)
        snapshots = list_plan_snapshots(db)
        latest_snap_month = max(snapshots.keys()) if snapshots else None

        target_months = sorted({item["date"][:7] for item in prepared})
        month_rows_map = {}
        for m in target_months:
            y_num, m_num = int(m[:4]), int(m[5:7])
            m_end = f"{m}-{monthrange(y_num, m_num)[1]:02d}"
            month_rows_map[m] = list_transactions(db, start=f"{m}-01", end=m_end)

        results = []
        seen_in_batch = {}
        any_new = False
        for item in prepared:
            tx_month = item["date"][:7]
            eff_plan = plan
            if snapshots and latest_snap_month is not None and tx_month < latest_snap_month:
                eligible = [m for m in snapshots if m <= tx_month]
                if eligible:
                    eff_plan = snapshots[max(eligible)]["plan"]
            pending_fixed, pending_one_offs = _pending_plan_items_for_month(
                eff_plan, month_rows_map.get(tx_month, []), tx_month
            )
            cls = classify_transaction(
                item,
                user_rules=user_rules,
                pending_fixed=pending_fixed,
                pending_one_offs=pending_one_offs,
                user_rules_sorted=True,
                rule_regex_cache=regex_cache,
            )
            tx_payload = validate_transaction({
                "id": item["id"],
                "date": item["date"],
                "kind": item["kind"],
                "amount_cents": item["amount_cents"],
                "category": cls["category"],
                "subcategory": cls["subcategory"],
                "merchant": cls["merchant"],
                "tags": cls["tags"],
                "payment_method": cls["payment_method"],
                "occurred_time": item["occurred_time"],
                "note": item["note"],
                "raw_input": item["raw_input"],
                "linked_plan_item": cls["linked_plan_item"],
                "category_source": cls["category_source"],
                "needs_review": cls["needs_review"],
            })
            prev_in_batch = seen_in_batch.get(tx_payload["id"])
            if prev_in_batch is not None and prev_in_batch != tx_payload:
                raise ValueError(f"conflicting duplicate transaction id in batch: {tx_payload['id']}")
            seen_in_batch[tx_payload["id"]] = tx_payload

            existing_row = db.execute("SELECT * FROM transactions WHERE id=?", (tx_payload["id"],)).fetchone()
            existing_tx = _row_to_tx(existing_row) if existing_row is not None else None
            if (
                existing_tx is not None
                and existing_tx != tx_payload
                and item.get("explicit_id")
                and (
                    existing_tx["category_source"] in ("learned_rule", "builtin_rule")
                    or cls["category_source"] == "learned_rule"
                )
                and _smart_input_matches_existing(item, existing_tx)
            ):
                saved, replay = existing_tx, True
            else:
                saved, replay = _book_in_tx(db, plan, tx_payload)
            if not replay:
                any_new = True
                month_rows_map.setdefault(tx_month, []).append(saved)
                if cls["matched_rule_id"] is not None:
                    db.execute(
                        "UPDATE category_rules SET hit_count = hit_count + 1, updated_at = ? WHERE id = ?",
                        (_utc_now_iso(), cls["matched_rule_id"]),
                    )
            results.append({
                "transaction": saved,
                "idempotent_replay": replay,
                "classification": cls,
            })
        if any_new:
            _check_ledger_balance_bounds_in_tx(db, plan)
        return {"items": results, "auto_initialized_plan": auto_initialized}


def replace_transaction_with_meta(db, payload, expected_original, *, learn_rule=None):
    """Replace one recorded entry and optionally learn a classification rule atomically."""
    tx = validate_transaction(payload)
    previous = validate_transaction(expected_original)
    if tx["id"] != previous["id"]:
        raise ValueError("a correction must preserve the transaction id")
    rule_spec = None
    if learn_rule is not None:
        _object(
            learn_rule,
            (),
            ("kind", "match_type", "pattern", "category", "subcategory", "tags", "linked_plan_item", "priority"),
        )
        mtype = learn_rule.get("match_type", "merchant_contains" if tx["merchant"] else "keyword")
        explicit_pattern = learn_rule.get("pattern")
        if mtype in ("merchant_exact", "merchant_contains") and not explicit_pattern and not tx["merchant"]:
            raise ValueError(f"{mtype} rule requires pattern or transaction merchant")
        rule_draft = {
            "kind": learn_rule.get("kind", tx["kind"]),
            "match_type": mtype,
            "pattern": explicit_pattern or tx["merchant"] or tx["note"],
            "category": learn_rule.get("category", tx["category"]),
            "subcategory": learn_rule.get("subcategory", tx["subcategory"]),
            "tags": learn_rule.get("tags", []),
            "linked_plan_item": learn_rule.get("linked_plan_item", ""),
            "priority": learn_rule.get("priority", 120),
            "source": "learned",
        }
        rule_spec = validate_category_rule(rule_draft)

    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            raise ValueError("initialize a plan before recording transactions")
        saved, replay = _book_in_tx(db, plan, tx, previous=previous)
        if not replay:
            _check_ledger_balance_bounds_in_tx(db, plan)
        saved_rule = None
        if rule_spec is not None:
            if replay:
                existing_rule_row = db.execute(
                    "SELECT * FROM category_rules WHERE kind=? AND match_type=? AND lower(pattern)=lower(?)",
                    (rule_spec["kind"], rule_spec["match_type"], rule_spec["pattern"]),
                ).fetchone()
                if existing_rule_row is not None:
                    existing_rule = _row_to_rule(existing_rule_row)
                    if (
                        existing_rule["category"] == rule_spec["category"]
                        and existing_rule["subcategory"] == rule_spec["subcategory"]
                        and existing_rule["tags"] == rule_spec["tags"]
                        and existing_rule["linked_plan_item"] == rule_spec["linked_plan_item"]
                        and existing_rule["priority"] == rule_spec["priority"]
                    ):
                        saved_rule = existing_rule
            if saved_rule is None:
                saved_rule, _ = _upsert_category_rule_in_tx(db, rule_spec)
        return saved, saved_rule


def replace_transaction(db, payload, expected_original):
    saved, _ = replace_transaction_with_meta(db, payload, expected_original)
    return saved


def delete_transaction(db, expected_original):
    """Delete one confirmed transaction only when its current record matches expected_original."""
    previous = validate_transaction(expected_original)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM transactions WHERE id=?", (previous["id"],)).fetchone()
        existing = _row_to_tx(row) if row is not None else None
        if existing is None or existing != previous:
            raise ValueError("transaction delete conflict; read the current record")
        db.execute("DELETE FROM transactions WHERE id=?", (previous["id"],))
        return existing


def list_transactions(
    db,
    start=None,
    end=None,
    *,
    kind=None,
    category=None,
    subcategory=None,
    merchant=None,
    tag=None,
    payment_method=None,
    needs_review=None,
    min_amount_cents=None,
    max_amount_cents=None,
    keyword=None,
    limit=None,
    order="asc",
):
    """List actual transactions in an inclusive civil-date range with optional filters."""
    filters, params = [], []
    for operand, date_val in ((">=", start), ("<=", end)):
        if date_val is not None:
            filters.append("date " + operand + " ?")
            params.append(_date(date_val))
    if start is not None and end is not None and start > end:
        raise ValueError("start date must be on or before end date")
    if kind is not None:
        if kind not in ("income", "expense"):
            raise ValueError("kind must be income or expense")
        filters.append("kind = ?")
        params.append(kind)
    if category is not None:
        filters.append("category = ?")
        params.append(_text(category, "category"))

    schema_ver = db.execute("PRAGMA user_version").fetchone()[0]
    has_v3 = schema_ver >= 3 if schema_ver else _column_exists(db, "transactions", "subcategory")
    if subcategory is not None:
        sub_txt = _text(subcategory, "subcategory")
        if has_v3:
            filters.append("subcategory = ?")
            params.append(sub_txt)
        else:
            return []
    if merchant is not None:
        merch_txt = _text(merchant, "merchant").lower()
        if has_v3:
            filters.append("instr(lower(merchant), ?) > 0")
            params.append(merch_txt)
        else:
            return []
    if payment_method is not None:
        pm_txt = normalize_payment_method(payment_method).lower()
        if has_v3:
            filters.append("lower(payment_method) = ?")
            params.append(pm_txt)
        else:
            return []
    if needs_review is not None:
        if not isinstance(needs_review, bool):
            raise ValueError("needs_review must be a boolean")
        if has_v3:
            filters.append("needs_review = ?")
            params.append(1 if needs_review else 0)
        else:
            if needs_review:
                return []
    if min_amount_cents is not None:
        filters.append("amount_cents >= ?")
        params.append(_amount(min_amount_cents, "min_amount_cents"))
    if max_amount_cents is not None:
        filters.append("amount_cents <= ?")
        params.append(_amount(max_amount_cents, "max_amount_cents"))
    if min_amount_cents is not None and max_amount_cents is not None and min_amount_cents > max_amount_cents:
        raise ValueError("min_amount_cents must be <= max_amount_cents")

    if keyword is not None:
        kw = _text(keyword, "keyword").lower()
        has_link_col = True if has_v3 else (schema_ver >= 2 or _column_exists(db, "transactions", "linked_plan_item"))
        if has_v3:
            filters.append(
                "(instr(lower(category), ?) > 0 OR instr(lower(subcategory), ?) > 0 "
                "OR instr(lower(merchant), ?) > 0 OR instr(lower(note), ?) > 0 "
                "OR instr(lower(tags_json), ?) > 0 OR instr(lower(raw_input), ?) > 0 "
                "OR instr(lower(id), ?) > 0 OR instr(lower(linked_plan_item), ?) > 0)"
            )
            params.extend([kw] * 8)
        elif has_link_col:
            filters.append(
                "(instr(lower(category), ?) > 0 OR instr(lower(note), ?) > 0 "
                "OR instr(lower(id), ?) > 0 OR instr(lower(linked_plan_item), ?) > 0)"
            )
            params.extend([kw, kw, kw, kw])
        else:
            filters.append("(instr(lower(category), ?) > 0 OR instr(lower(note), ?) > 0 OR instr(lower(id), ?) > 0)")
            params.extend([kw, kw, kw])

    tag_filter = None
    if tag is not None:
        tag_filter = _text(tag, "tag").lstrip("#").strip().lower()
        if not has_v3:
            return []
        if tag_filter.isascii():
            filters.append("instr(lower(tags_json), ?) > 0")
            params.append(tag_filter)

    if order not in ("asc", "desc"):
        raise ValueError("order must be asc or desc")
    direction = "ASC" if order == "asc" else "DESC"
    query = "SELECT * FROM transactions"
    if filters:
        query += " WHERE " + " AND ".join(filters)
    query += f" ORDER BY date {direction}, id {direction}"

    if limit is not None:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if tag_filter is None:
            query += " LIMIT ?"
            params.append(limit)

    rows = [_row_to_tx(row) for row in db.execute(query, params)]
    if tag_filter is not None:
        rows = [r for r in rows if any(t.lower() == tag_filter for t in r["tags"])]
        if limit is not None:
            rows = rows[:limit]
    return rows


def list_distinct_categories(db):
    """Return sorted distinct booked category names grouped by kind without loading full rows."""
    rows = db.execute("SELECT DISTINCT kind, category FROM transactions ORDER BY category").fetchall()
    result = {"expense": [], "income": []}
    for row in rows:
        if row["kind"] in result:
            result[row["kind"]].append(row["category"])
    return result


def list_adjustments(db, start=None, end=None):
    """List balance reconciliation adjustments in an inclusive civil-date range."""
    if not _table_exists(db, "balance_adjustments"):
        return []
    filters, params = [], []
    for operand, date_val in ((">=", start), ("<=", end)):
        if date_val is not None:
            filters.append("date " + operand + " ?")
            params.append(_date(date_val))
    if start is not None and end is not None and start > end:
        raise ValueError("start date must be on or before end date")
    query = "SELECT * FROM balance_adjustments"
    if filters:
        query += " WHERE " + " AND ".join(filters)
    return [dict(row) for row in db.execute(query + " ORDER BY date,id", params)]


def reconcile_balance_with_meta(db, payload):
    """Record a traceable balance adjustment and return (record, idempotent_replay)."""
    req = validate_adjustment(payload)
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            raise ValueError("initialize a plan before reconciling balance")
        if req["date"] < plan["opening_date"]:
            raise ValueError("adjustment predates opening_date")
        existing_row = db.execute(
            "SELECT * FROM balance_adjustments WHERE id=?", (req["id"],)
        ).fetchone()
        if existing_row is not None:
            existing = dict(existing_row)
            if (
                existing["date"] == req["date"]
                and existing["target_balance_cents"] == req["actual_balance_cents"]
                and existing["note"] == req["note"]
            ):
                return existing, True
            raise ValueError("adjustment id exists with different content")
        tx_rows = list_transactions(db, start=plan["opening_date"], end=req["date"])
        tx_net = sum(r["amount_cents"] if r["kind"] == "income" else -r["amount_cents"] for r in tx_rows)
        adj_rows = list_adjustments(db, start=plan["opening_date"], end=req["date"])
        adj_net = sum(r["delta_cents"] for r in adj_rows)
        book_balance = plan["opening_balance_cents"] + tx_net + adj_net
        delta = req["actual_balance_cents"] - book_balance
        _amount(delta, "delta_cents", signed=True)
        record = {
            "id": req["id"],
            "date": req["date"],
            "delta_cents": delta,
            "target_balance_cents": req["actual_balance_cents"],
            "note": req["note"],
        }
        db.execute(
            "INSERT INTO balance_adjustments(id,date,delta_cents,target_balance_cents,note) "
            "VALUES(:id,:date,:delta_cents,:target_balance_cents,:note)",
            record,
        )
        return record, False


def reconcile_balance(db, payload):
    """Record a traceable balance adjustment to match the user's verified balance."""
    record, _ = reconcile_balance_with_meta(db, payload)
    return record


def delete_adjustment(db, expected_original):
    """Delete one balance reconciliation adjustment only when its current record matches expected_original."""
    previous = validate_adjustment_record(expected_original)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not _table_exists(db, "balance_adjustments"):
            raise ValueError("adjustment delete conflict; read the current record")
        row = db.execute("SELECT * FROM balance_adjustments WHERE id=?", (previous["id"],)).fetchone()
        existing = dict(row) if row is not None else None
        if existing is None or existing != previous:
            raise ValueError("adjustment delete conflict; read the current record")
        db.execute("DELETE FROM balance_adjustments WHERE id=?", (previous["id"],))
        return existing


def export_bundle(db):
    """Export the full ledger state for local backup."""
    envelope = get_plan(db)
    return {
        "format": "youyu-ledger-backup",
        "schema_version": SCHEMA_VERSION,
        "plan_revision": envelope["revision"],
        "plan": envelope["plan"],
        "transactions": list_transactions(db),
        "balance_adjustments": list_adjustments(db),
        "plan_snapshots": list_plan_snapshots(db),
        "category_rules": list_category_rules(db),
    }


def import_bundle(db, bundle, *, replace=False):
    """Validate and restore a full ledger backup atomically."""
    normalized = validate_bundle(bundle)
    plan = normalized["plan"]
    transactions = normalized["transactions"]
    adjustments = normalized["balance_adjustments"]
    snapshots = normalized["plan_snapshots"]
    category_rules = normalized["category_rules"]
    revision = normalized["plan_revision"]

    with db:
        db.execute("BEGIN IMMEDIATE")
        current = get_plan(db)
        has_data = (
            current["plan"] is not None
            or db.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
            or (_table_exists(db, "balance_adjustments") and db.execute("SELECT 1 FROM balance_adjustments LIMIT 1").fetchone() is not None)
            or (_table_exists(db, "category_rules") and db.execute("SELECT 1 FROM category_rules LIMIT 1").fetchone() is not None)
        )
        if has_data and not replace:
            raise ValueError("ledger already contains data; pass replace=true to confirm overwrite")
        db.execute("DELETE FROM transactions")
        db.execute("DELETE FROM balance_adjustments")
        db.execute("DELETE FROM plan_snapshots")
        if _table_exists(db, "category_rules"):
            db.execute("DELETE FROM category_rules")
        db.execute(
            "INSERT OR REPLACE INTO plan(singleton,revision,document) VALUES(1,?,?)",
            (revision, json.dumps(plan, ensure_ascii=False, allow_nan=False)),
        )
        for tx in transactions:
            db.execute(
                "INSERT INTO transactions(id,date,kind,amount_cents,category,subcategory,merchant,tags_json,"
                "payment_method,occurred_time,note,raw_input,linked_plan_item,category_source,needs_review) "
                "VALUES(:id,:date,:kind,:amount_cents,:category,:subcategory,:merchant,:tags_json,"
                ":payment_method,:occurred_time,:note,:raw_input,:linked_plan_item,:category_source,:needs_review)",
                _tx_db_params(tx),
            )
        for adj in adjustments:
            db.execute(
                "INSERT INTO balance_adjustments(id,date,delta_cents,target_balance_cents,note) "
                "VALUES(:id,:date,:delta_cents,:target_balance_cents,:note)",
                adj,
            )
        for month, snap in snapshots.items():
            db.execute(
                "INSERT INTO plan_snapshots(month,revision,document) VALUES(?,?,?)",
                (month, snap["revision"], json.dumps(snap["plan"], ensure_ascii=False, allow_nan=False)),
            )
        for rule in category_rules:
            db.execute(
                "INSERT INTO category_rules(id,kind,match_type,pattern,category,subcategory,tags_json,"
                "linked_plan_item,priority,source,hit_count,created_at,updated_at) "
                "VALUES(:id,:kind,:match_type,:pattern,:category,:subcategory,:tags_json,"
                ":linked_plan_item,:priority,:source,:hit_count,:created_at,:updated_at)",
                {
                    "id": rule["id"],
                    "kind": rule["kind"],
                    "match_type": rule["match_type"],
                    "pattern": rule["pattern"],
                    "category": rule["category"],
                    "subcategory": rule["subcategory"],
                    "tags_json": json.dumps(rule["tags"], ensure_ascii=False, allow_nan=False),
                    "linked_plan_item": rule["linked_plan_item"],
                    "priority": rule["priority"],
                    "source": rule["source"],
                    "hit_count": rule["hit_count"],
                    "created_at": rule["created_at"],
                    "updated_at": rule["updated_at"],
                },
            )
        _check_ledger_balance_bounds_in_tx(db, plan)
        return {
            "plan_revision": revision,
            "transaction_count": len(transactions),
            "adjustment_count": len(adjustments),
            "snapshot_count": len(snapshots),
            "category_rule_count": len(category_rules),
        }
