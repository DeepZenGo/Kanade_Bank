"""Local CNY ledger. Public amounts are integers in fen and dates are civil dates."""

import copy
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import sqlite3


# Match the exact monetary range accepted by the browser's savings calculator.
MAX_CENTS = (2**53 - 1) // 1000
APPLICATION_ID = 0x59555955  # YUYU
SCHEMA_VERSION = 2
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


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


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
    """Ensure older v1 plan documents contain normalized v2 optional keys."""
    result = dict(plan)
    result.setdefault("monthly_income_overrides", {})
    result.setdefault("goal_deadline_month", None)
    result.setdefault("daily_budget_cents", None)
    result.setdefault("annual_return_percent", None)
    result.setdefault("one_off_events", [])
    result.setdefault("opening_month_remaining", None)
    return result


def validate_plan(payload):
    """Normalize a complete replacement plan. Unknown income and goal can be null."""
    required = ("opening_date", "opening_balance_cents", "monthly_income_cents",
                "fixed_expenses", "minimum_savings_cents", "goal_cents")
    optional = ("monthly_income_overrides", "goal_deadline_month", "daily_budget_cents",
                "annual_return_percent", "one_off_events", "opening_month_remaining")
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
    return result


def validate_transaction(payload):
    """Normalize a confirmed actual transaction; calling this does not book it."""
    _object(payload, ("id", "date", "kind", "amount_cents", "category"), ("note", "linked_plan_item"))
    if payload["kind"] not in ("income", "expense"):
        raise ValueError("kind must be income or expense")
    note = payload.get("note", "")
    if not isinstance(note, str):
        raise ValueError("note must be a string")
    linked = payload.get("linked_plan_item", "")
    if linked is None:
        linked = ""
    if not isinstance(linked, str):
        raise ValueError("linked_plan_item must be a string")
    return {
        "id": _text(payload["id"], "transaction id"),
        "date": _date(payload["date"]),
        "kind": payload["kind"],
        "amount_cents": _amount(payload["amount_cents"], "amount_cents"),
        "category": _text(payload["category"], "category"),
        "note": note,
        "linked_plan_item": linked.strip(),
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
    if bundle.get("schema_version") not in (1, 2):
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
    revision = bundle.get("plan_revision", 1)
    if type(revision) is not int or revision < 1:
        revision = 1
    return {
        "plan_revision": revision,
        "plan": plan,
        "transactions": transactions,
        "balance_adjustments": adjustments,
        "plan_snapshots": snapshots,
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
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _schema(db, allow_create):
    identity = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if (identity, version) == (APPLICATION_ID, SCHEMA_VERSION):
        return
    if (identity, version) == (APPLICATION_ID, 1):
        if allow_create:
            _migrate_v1_to_v2(db)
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
               "linked_plan_item TEXT NOT NULL DEFAULT '')")
    db.execute("CREATE INDEX transactions_by_date ON transactions(date,id)")
    db.execute("CREATE TABLE balance_adjustments (id TEXT PRIMARY KEY NOT NULL, date TEXT NOT NULL, "
               "delta_cents INTEGER NOT NULL, target_balance_cents INTEGER, note TEXT NOT NULL)")
    db.execute("CREATE INDEX balance_adjustments_by_date ON balance_adjustments(date,id)")
    db.execute("CREATE TABLE plan_snapshots (month TEXT PRIMARY KEY NOT NULL, "
               "revision INTEGER NOT NULL, document TEXT NOT NULL)")
    db.execute(f"PRAGMA application_id={APPLICATION_ID}")
    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def open_db(path, write=False):
    """Open a local ledger, creating an empty schema only for an explicit writer."""
    dest = Path(path).expanduser().resolve()
    if write:
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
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
        raise
    return db


def _row_to_tx(row):
    item = dict(row)
    item.setdefault("linked_plan_item", "")
    return item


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


def _write_plan_in_tx(db, plan, expected_revision, effective_month=None):
    current = get_plan(db)
    revision = current["revision"]
    if expected_revision <= revision and current["plan"] == plan:
        if effective_month is not None and _table_exists(db, "plan_snapshots"):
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
    encoded = json.dumps(plan, ensure_ascii=False, allow_nan=False)
    next_revision = revision + 1
    db.execute("INSERT OR REPLACE INTO plan(singleton,revision,document) VALUES(1,?,?)",
               (next_revision, encoded))
    if _table_exists(db, "plan_snapshots"):
        if effective_month is not None:
            snap_month = effective_month
        elif current["plan"] is None:
            snap_month = plan["opening_date"][:7]
        else:
            snap_month = max(plan["opening_date"][:7], dt.date.today().isoformat()[:7])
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


def put_plan(db, payload, expected_revision, effective_month=None):
    """Replace the full plan atomically; revision zero initializes a new plan."""
    plan = validate_plan(payload)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("expected_revision must be a nonnegative integer")
    if effective_month is not None:
        effective_month = _month(effective_month, "effective_month")
    with db:
        db.execute("BEGIN IMMEDIATE")
        return _write_plan_in_tx(db, plan, expected_revision, effective_month=effective_month)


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
)
_PATCH_COLLECTION_KEYS = (
    "upsert_fixed_expenses",
    "remove_fixed_expense_ids",
    "upsert_one_off_events",
    "remove_one_off_event_ids",
    "set_monthly_income_overrides",
)


def patch_plan(db, patch, expected_revision, effective_month=None):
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
                draft["opening_month_remaining"]["fixed_expense_ids"] = [
                    fid for fid in draft["opening_month_remaining"].get("fixed_expense_ids", [])
                    if fid not in rem_set
                ]
            changed.append("fixed_expenses")

        if "upsert_fixed_expenses" in patch:
            items = patch["upsert_fixed_expenses"]
            if not isinstance(items, list):
                raise ValueError("upsert_fixed_expenses must be an array")
            by_id = {item["id"]: idx for idx, item in enumerate(draft["fixed_expenses"])}
            for raw in items:
                if not isinstance(raw, dict):
                    raise ValueError("each upsert_fixed_expenses item must be an object")
                extra = set(raw) - {"id", "name", "amount_cents", "color"}
                if extra:
                    raise ValueError("unknown fixed expense patch fields: " + ", ".join(sorted(extra)))
                item_id = _text(raw.get("id"), "fixed expense id")
                if item_id in by_id:
                    merged = dict(draft["fixed_expenses"][by_id[item_id]])
                    merged.update({k: v for k, v in raw.items() if k != "id"})
                    merged["id"] = item_id
                    draft["fixed_expenses"][by_id[item_id]] = merged
                else:
                    if "name" not in raw or "amount_cents" not in raw:
                        raise ValueError(f"new fixed expense {item_id} requires name and amount_cents")
                    color = raw.get("color") or DEFAULT_BILL_COLORS[len(draft["fixed_expenses"]) % len(DEFAULT_BILL_COLORS)]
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
            for raw in events:
                if not isinstance(raw, dict):
                    raise ValueError("each upsert_one_off_events item must be an object")
                extra = set(raw) - {"id", "month", "kind", "amount_cents", "name"}
                if extra:
                    raise ValueError("unknown one_off_event patch fields: " + ", ".join(sorted(extra)))
                ev_id = _text(raw.get("id"), "one_off_event id")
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

        validated = validate_plan(draft)
        actual_changed = [key for key in changed if current["plan"].get(key) != validated.get(key)]
        result = _write_plan_in_tx(db, validated, expected_revision, effective_month=effective_month)
        return {
            "revision": result["revision"],
            "plan": result["plan"],
            "changed_fields": actual_changed,
        }


def _book_in_tx(db, plan, tx, previous=None):
    if tx["date"] < plan["opening_date"]:
        raise ValueError("transaction predates opening_date")
    row = db.execute("SELECT * FROM transactions WHERE id=?", (tx["id"],)).fetchone()
    existing = _row_to_tx(row) if row is not None else None
    if existing is not None and existing == tx:
        return tx, True
    if previous is not None:
        if existing is None or existing != previous:
            raise ValueError("transaction correction conflict; read the current record")
        db.execute(
            "UPDATE transactions SET date=:date,kind=:kind,amount_cents=:amount_cents,"
            "category=:category,note=:note,linked_plan_item=:linked_plan_item WHERE id=:id",
            tx,
        )
    elif existing is None:
        db.execute(
            "INSERT INTO transactions(id,date,kind,amount_cents,category,note,linked_plan_item) "
            "VALUES(:id,:date,:kind,:amount_cents,:category,:note,:linked_plan_item)",
            tx,
        )
    else:
        raise ValueError("transaction id exists with different content; use a correction")
    return tx, False


def _book(db, tx, previous=None):
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            raise ValueError("initialize a plan before recording transactions")
        saved, _ = _book_in_tx(db, plan, tx, previous=previous)
        return saved


def put_transaction(db, payload):
    return _book(db, validate_transaction(payload))


def put_transaction_with_meta(db, payload):
    tx = validate_transaction(payload)
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            raise ValueError("initialize a plan before recording transactions")
        return _book_in_tx(db, plan, tx)


def put_transactions_batch(db, payloads):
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
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = get_plan(db)["plan"]
        if plan is None:
            raise ValueError("initialize a plan before recording transactions")
        results = []
        for tx in normalized:
            saved, replay = _book_in_tx(db, plan, tx)
            results.append({"transaction": saved, "idempotent_replay": replay})
        return results


def replace_transaction(db, payload, expected_original):
    tx = validate_transaction(payload)
    previous = validate_transaction(expected_original)
    if tx["id"] != previous["id"]:
        raise ValueError("a correction must preserve the transaction id")
    return _book(db, tx, previous)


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


def list_transactions(db, start=None, end=None, *, kind=None, category=None, keyword=None, limit=None, order="asc"):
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
    if keyword is not None:
        kw = _text(keyword, "keyword").lower()
        has_link_col = _column_exists(db, "transactions", "linked_plan_item")
        if has_link_col:
            filters.append(
                "(instr(lower(category), ?) > 0 OR instr(lower(note), ?) > 0 "
                "OR instr(lower(id), ?) > 0 OR instr(lower(linked_plan_item), ?) > 0)"
            )
            params.extend([kw, kw, kw, kw])
        else:
            filters.append("(instr(lower(category), ?) > 0 OR instr(lower(note), ?) > 0 OR instr(lower(id), ?) > 0)")
            params.extend([kw, kw, kw])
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
        query += " LIMIT ?"
        params.append(limit)
    return [_row_to_tx(row) for row in db.execute(query, params)]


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
    }


def import_bundle(db, bundle, *, replace=False):
    """Validate and restore a full ledger backup atomically."""
    normalized = validate_bundle(bundle)
    plan = normalized["plan"]
    transactions = normalized["transactions"]
    adjustments = normalized["balance_adjustments"]
    snapshots = normalized["plan_snapshots"]
    revision = normalized["plan_revision"]

    with db:
        db.execute("BEGIN IMMEDIATE")
        current = get_plan(db)
        if current["plan"] is not None and not replace:
            raise ValueError("ledger already contains data; pass replace=true to confirm overwrite")
        db.execute("DELETE FROM transactions")
        db.execute("DELETE FROM balance_adjustments")
        db.execute("DELETE FROM plan_snapshots")
        db.execute(
            "INSERT OR REPLACE INTO plan(singleton,revision,document) VALUES(1,?,?)",
            (revision, json.dumps(plan, ensure_ascii=False, allow_nan=False)),
        )
        for tx in transactions:
            db.execute(
                "INSERT INTO transactions(id,date,kind,amount_cents,category,note,linked_plan_item) "
                "VALUES(:id,:date,:kind,:amount_cents,:category,:note,:linked_plan_item)",
                tx,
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
        return {
            "plan_revision": revision,
            "transaction_count": len(transactions),
            "adjustment_count": len(adjustments),
            "snapshot_count": len(snapshots),
        }
