"""Youyu local ledger API. CLI, MCP, and local web server share execute() and its schemas."""

import argparse
from calendar import monthrange
from contextlib import closing
from datetime import date
import errno
import html as html_lib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

from youyu_classify import (
    CATEGORY_SOURCES,
    RULE_MATCH_TYPES,
    classify_transaction,
    taxonomy_summary,
)
from youyu_report import (
    build_action_receipt,
    ledger_status,
    monthly_report,
    simulate,
    uninitialized_status,
)
from youyu_stats import (
    PERIOD_PRESETS,
    TREND_GRANULARITIES,
    compute_stats,
    resolve_period,
    uninitialized_stats,
)
from youyu_store import (
    MAX_CENTS,
    PLAN_MODES,
    book_smart_transactions,
    delete_adjustment,
    delete_category_rule,
    delete_transaction,
    export_bundle,
    get_plan,
    get_plan_snapshot_for_month,
    import_bundle,
    list_adjustments,
    list_category_rules,
    list_distinct_categories,
    list_plan_snapshots,
    list_transactions,
    open_db,
    patch_plan,
    put_plan,
    put_transaction_with_meta,
    put_transactions_batch,
    reconcile_balance_with_meta,
    replace_transaction_with_meta,
    resolve_month_snapshot,
    upsert_category_rule,
    validate_adjustment,
    validate_adjustment_record,
    validate_bundle,
    validate_category_rule,
    validate_date,
    validate_month,
    validate_plan,
    validate_transaction,
    _normalize_smart_item,
    _pending_plan_items_for_month,
)
from youyu_text import (
    render_adjustments,
    render_categories,
    render_classify_preview,
    render_entries,
    render_plan,
    render_receipt,
    render_report,
    render_rules_result,
    render_simulate,
    render_stats,
    render_status,
    render_web_ui_status,
)


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / ".youyu" / "ledger.sqlite3"
API_VERSION = 1
INJECT_MARKER = "<!--YOUYU-INJECT-->"


def resolve_default_db():
    env_path = os.environ.get("YOUYU_DB", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_DB


def object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


def operation(description, props, required=(), *, read=True):
    return {"description": description, "inputSchema": object_schema(props, required), "readOnly": read}


TEXT = {"type": "string"}
DAY = {"type": "string", "format": "date"}
MONTH = {"type": "string", "pattern": r"^[0-9]{4}-(0[1-9]|1[0-2])$"}
NULLABLE_MONTH = {"anyOf": [MONTH, {"type": "null"}]}
MONEY = {"type": "integer", "minimum": 0, "maximum": MAX_CENTS}
SIGNED_MONEY = {"type": "integer", "minimum": -MAX_CENTS, "maximum": MAX_CENTS}
NULLABLE_MONEY = {"anyOf": [MONEY, {"type": "null"}]}
NULLABLE_RETURN = {"anyOf": [{"type": "number", "exclusiveMinimum": -100, "maximum": 10000}, {"type": "null"}]}
BILL = {"id": TEXT, "name": TEXT, "amount_cents": MONEY, "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"}}
ONE_OFF = object_schema({
    "id": TEXT,
    "month": MONTH,
    "kind": {"enum": ["income", "expense"]},
    "amount_cents": MONEY,
    "name": TEXT,
}, ("id", "month", "kind", "amount_cents", "name"))
OPENING_REMAINING = {
    "anyOf": [
        object_schema({
            "income_cents": NULLABLE_MONEY,
            "fixed_expense_ids": {"type": "array", "items": TEXT},
            "daily_budget_cents": NULLABLE_MONEY,
        }),
        {"type": "null"},
    ]
}
TX = object_schema({
    "id": {"type": "string", "description": "Stable source ID; reuse for retries."},
    "date": DAY, "kind": {"enum": ["income", "expense"]}, "amount_cents": MONEY,
    "category": TEXT, "note": TEXT,
    "subcategory": {"type": "string", "description": "Optional level-2 subcategory (e.g. 咖啡饮品, 外卖, 打车网约车)."},
    "merchant": {"type": "string", "description": "Optional merchant or counterparty name (e.g. 瑞幸咖啡, 滴滴出行)."},
    "tags": {"type": "array", "items": TEXT, "description": "Optional normalized tags without '#' (max 10)."},
    "payment_method": {"type": "string", "description": "Optional payment channel (e.g. 微信, 支付宝, 信用卡)."},
    "occurred_time": {"type": "string", "description": "Optional local 24h time HH:MM."},
    "raw_input": {"type": "string", "description": "Optional original user utterance for audit & review."},
    "linked_plan_item": {
        "type": "string",
        "description": "Optional plan link such as fixed:<id>, one_off:<id>, or income:salary.",
    },
    "category_source": {"enum": list(CATEGORY_SOURCES)},
    "needs_review": {"type": "boolean", "description": "Whether this entry needs user classification review."},
}, ("id", "date", "kind", "amount_cents", "category"))
SMART_ITEM = object_schema({
    "id": {"type": "string", "description": "Optional stable source ID; recommended for idempotent retries."},
    "date": DAY,
    "kind": {"enum": ["income", "expense"]},
    "amount_cents": MONEY,
    "purpose": {"type": "string", "description": "Concise purpose/description extracted from user speech."},
    "note": TEXT,
    "merchant": {"type": "string", "description": "Optional merchant or payee name."},
    "category": {"type": "string", "description": "Optional AI-suggested or user-specified primary category."},
    "subcategory": {"type": "string", "description": "Optional level-2 subcategory."},
    "category_locked": {"type": "boolean", "description": "Set true only when user explicitly specified the category."},
    "tags": {"type": "array", "items": TEXT},
    "payment_method": TEXT,
    "occurred_time": TEXT,
    "raw_input": TEXT,
    "linked_plan_item": TEXT,
    "needs_review": {"type": "boolean"},
}, ("amount_cents",))
CATEGORY_RULE_INPUT = object_schema({
    "id": TEXT,
    "kind": {"enum": ["income", "expense"]},
    "match_type": {"enum": list(RULE_MATCH_TYPES)},
    "pattern": TEXT,
    "category": TEXT,
    "subcategory": TEXT,
    "tags": {"type": "array", "items": TEXT},
    "linked_plan_item": TEXT,
    "priority": {"type": "integer", "minimum": 1, "maximum": 1000},
    "source": {"enum": ["user", "learned"]},
}, ("kind", "match_type", "pattern", "category"))
LEARN_RULE_INPUT = object_schema({
    "kind": {"enum": ["income", "expense"]},
    "match_type": {"enum": list(RULE_MATCH_TYPES)},
    "pattern": TEXT,
    "category": TEXT,
    "subcategory": TEXT,
    "tags": {"type": "array", "items": TEXT},
    "linked_plan_item": TEXT,
    "priority": {"type": "integer", "minimum": 1, "maximum": 1000},
})
ADJUSTMENT = object_schema({
    "id": {"type": "string", "description": "Stable reconciliation ID; reuse for retries."},
    "date": DAY,
    "actual_balance_cents": {**SIGNED_MONEY, "description": "User-verified actual balance at end of date."},
    "note": TEXT,
}, ("id", "date", "actual_balance_cents"))
ADJUSTMENT_RECORD = object_schema({
    "id": TEXT,
    "date": DAY,
    "delta_cents": SIGNED_MONEY,
    "target_balance_cents": {"anyOf": [SIGNED_MONEY, {"type": "null"}]},
    "note": TEXT,
}, ("id", "date", "delta_cents"))
PLAN = object_schema({
    "opening_date": {**DAY, "description": "Balance at the start of this date, before any recorded entries that day."},
    "opening_balance_cents": SIGNED_MONEY,
    "monthly_income_cents": {**NULLABLE_MONEY, "description": "Default estimated monthly take-home income."},
    "monthly_income_overrides": {"type": "object", "propertyNames": MONTH, "additionalProperties": MONEY,
                                 "description": "Per-month estimated net income; overrides the default."},
    "fixed_expenses": {"type": "array", "items": object_schema(BILL, BILL)},
    "minimum_savings_cents": {"type": "array", "items": MONEY},
    "goal_cents": NULLABLE_MONEY,
    "goal_deadline_month": {**NULLABLE_MONTH, "description": "Optional YYYY-MM target deadline for monthly gap calculation."},
    "daily_budget_cents": {**NULLABLE_MONEY, "description": "Optional shared monthly daily-spending budget excluding fixed bills."},
    "annual_return_percent": {**NULLABLE_RETURN, "description": "Optional effective annual return % (> -100) for comparison curve."},
    "one_off_events": {"type": "array", "items": ONE_OFF, "description": "Optional planned one-off income or expense events."},
    "opening_month_remaining": {**OPENING_REMAINING, "description": "Optional manually confirmed remainder for a mid-month start."},
    "plan_mode": {"enum": list(PLAN_MODES), "description": "Optional mode: full (default) or bookkeeping_only."},
    "category_budgets": {
        "type": "object",
        "additionalProperties": MONEY,
        "description": "Optional per-category monthly expense budgets in integer fen (e.g. {'餐饮': 150000}).",
    },
}, ("opening_date", "opening_balance_cents", "monthly_income_cents", "fixed_expenses",
    "minimum_savings_cents", "goal_cents"))

RECEIPT_MODE = {
    "enum": ["none", "compact", "detailed"],
    "description": "Optional post-write receipt detail: none (legacy raw output), compact, or detailed.",
}
FIXED_EXPENSE_PATCH = object_schema({
    "id": TEXT,
    "name": TEXT,
    "amount_cents": MONEY,
    "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
}, ("id",))
ONE_OFF_PATCH = object_schema({
    "id": TEXT,
    "month": MONTH,
    "kind": {"enum": ["income", "expense"]},
    "amount_cents": MONEY,
    "name": TEXT,
}, ("id",))
PLAN_PATCH = {
    **object_schema({
        "opening_date": DAY,
        "opening_balance_cents": SIGNED_MONEY,
        "monthly_income_cents": NULLABLE_MONEY,
        "minimum_savings_cents": {"type": "array", "items": MONEY},
        "goal_cents": NULLABLE_MONEY,
        "goal_deadline_month": NULLABLE_MONTH,
        "daily_budget_cents": NULLABLE_MONEY,
        "annual_return_percent": NULLABLE_RETURN,
        "opening_month_remaining": OPENING_REMAINING,
        "plan_mode": {"enum": list(PLAN_MODES)},
        "upsert_fixed_expenses": {"type": "array", "items": FIXED_EXPENSE_PATCH},
        "remove_fixed_expense_ids": {"type": "array", "items": TEXT},
        "upsert_one_off_events": {"type": "array", "items": ONE_OFF_PATCH},
        "remove_one_off_event_ids": {"type": "array", "items": TEXT},
        "set_monthly_income_overrides": {
            "type": "object",
            "propertyNames": MONTH,
            "additionalProperties": NULLABLE_MONEY,
            "description": "Set YYYY-MM income overrides in fen; pass null to remove an override.",
        },
        "set_category_budgets": {
            "type": "object",
            "additionalProperties": NULLABLE_MONEY,
            "description": "Set per-category monthly expense budgets in fen; pass null to clear a category budget.",
        },
    }),
    "minProperties": 1,
}

OPERATIONS = {
    "describe": operation("Discover the API, amount units, and request schemas.", {}),
    "status": operation(
        "Read a one-call dashboard of current balance, today/month spend, daily budget remaining & per-day allowance, "
        "pending fixed/one-off bills, goal progress, recent entries, alerts, and standardized Chinese summary_text. "
        "Safely reports initialized=false when the ledger has not been set up yet.",
        {
            "as_of": DAY,
            "detail": {"enum": ["compact", "detailed"]},
            "recent_limit": {"type": "integer", "minimum": 0, "maximum": 50},
        },
    ),
    "plan": operation("Read the current plan and revision.", {}),
    "set_plan": operation(
        "Initialize or replace a complete plan, checking its revision; 0 means initialization.",
        {
            "plan": PLAN,
            "expected_revision": {"type": "integer", "minimum": 0},
            "effective_month": MONTH,
            "receipt_mode": RECEIPT_MODE,
            "as_of": DAY,
        },
        ("plan", "expected_revision"),
        read=False,
    ),
    "patch_plan": operation(
        "Apply a validated partial update to an existing plan (scalar fields, upsert/remove fixed expenses or one-off "
        "events, set/clear monthly income overrides) with expected_revision optimistic locking.",
        {
            "patch": PLAN_PATCH,
            "expected_revision": {"type": "integer", "minimum": 1},
            "effective_month": MONTH,
            "receipt_mode": RECEIPT_MODE,
            "as_of": DAY,
        },
        ("patch", "expected_revision"),
        read=False,
    ),
    "record": operation(
        "Book one actual income or expense. The same ID and content can be safely retried. "
        "Pass receipt_mode='compact' or 'detailed' to immediately receive updated totals, budget, balance, hints, and summary_text.",
        {"transaction": TX, "receipt_mode": RECEIPT_MODE, "as_of": DAY, "auto_init": {"type": "boolean"}},
        ("transaction",),
        read=False,
    ),
    "record_batch": operation(
        "Atomically book multiple actual transactions (1-100) in one write and return a single aggregated receipt. "
        "Defaults receipt_mode to 'compact'.",
        {
            "transactions": {"type": "array", "items": TX, "minItems": 1, "maxItems": 100},
            "receipt_mode": RECEIPT_MODE,
            "as_of": DAY,
            "auto_init": {"type": "boolean"},
        },
        ("transactions",),
        read=False,
    ),
    "smart_record": operation(
        "Smart bookkeeping entry point (single `item` or batch `items` 1-50): normalizes aliases, runs deterministic "
        "user-learned + built-in merchant/keyword auto-classification, supports zero-friction auto_init (default true), "
        "writes atomically to SQLite, and returns standardized receipt with category monthly totals, sub-budget status, and summary_text.",
        {
            "item": SMART_ITEM,
            "items": {"type": "array", "items": SMART_ITEM, "minItems": 1, "maxItems": 50},
            "receipt_mode": RECEIPT_MODE,
            "as_of": DAY,
            "auto_init": {"type": "boolean"},
        },
        read=False,
    ),
    "classify_preview": operation(
        "Read-only preview of deterministic auto-classification (category, subcategory, matched rule, confidence, "
        "needs_review, and pending fixed/one-off bill suggestion) without writing to the database.",
        {"item": SMART_ITEM, "as_of": DAY},
        ("item",),
    ),
    "correct": operation(
        "Correct one recorded entry if its original content still matches. Optionally pass `learn_rule` to save a "
        "self-learned classification rule atomically in the same transaction.",
        {
            "replacement": TX,
            "expected_original": TX,
            "learn_rule": LEARN_RULE_INPUT,
            "receipt_mode": RECEIPT_MODE,
            "as_of": DAY,
        },
        ("replacement", "expected_original"),
        read=False,
    ),
    "delete": operation(
        "Delete one recorded entry if its current content matches expected_original.",
        {"expected_original": TX, "receipt_mode": RECEIPT_MODE, "as_of": DAY},
        ("expected_original",),
        read=False,
    ),
    "reconcile": operation(
        "Record a traceable balance adjustment to align book cash with actual verified balance.",
        {"adjustment": ADJUSTMENT, "receipt_mode": RECEIPT_MODE, "as_of": DAY},
        ("adjustment",),
        read=False,
    ),
    "delete_adjustment": operation(
        "Delete one recorded balance reconciliation adjustment if its current content matches expected_original.",
        {"expected_original": ADJUSTMENT_RECORD, "receipt_mode": RECEIPT_MODE, "as_of": DAY},
        ("expected_original",),
        read=False,
    ),
    "entries": operation(
        "List booked transactions with optional date, kind, category, subcategory, merchant, tag, payment_method, "
        "needs_review, amount range, keyword, limit, and order filters.",
        {
            "start": DAY,
            "end": DAY,
            "kind": {"enum": ["income", "expense"]},
            "category": TEXT,
            "subcategory": TEXT,
            "merchant": TEXT,
            "tag": TEXT,
            "payment_method": TEXT,
            "needs_review": {"type": "boolean"},
            "min_amount_cents": MONEY,
            "max_amount_cents": MONEY,
            "keyword": TEXT,
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
            "order": {"enum": ["asc", "desc"]},
        },
    ),
    "adjustments": operation("List balance reconciliation adjustments within optional inclusive bounds.",
                             {"start": DAY, "end": DAY}),
    "stats": operation(
        "Multi-dimensional backend database analytics across today/week/last_week/month/last_month/last_7d/last_30d/year/custom: "
        "KPIs, period-over-period comparison, 2-level category breakdown, category sub-budgets, top merchants, tags, payment methods, "
        "daily/weekly/monthly trend, large & frequent-small insights, and optional Chinese summary_text.",
        {
            "period": {"enum": list(PERIOD_PRESETS)},
            "as_of": DAY,
            "start": DAY,
            "end": DAY,
            "kind": {"enum": ["expense", "income", "all"]},
            "category": TEXT,
            "subcategory": TEXT,
            "merchant": TEXT,
            "tag": TEXT,
            "payment_method": TEXT,
            "trend_granularity": {"enum": list(TREND_GRANULARITIES)},
            "top_n": {"type": "integer", "minimum": 1, "maximum": 50},
            "include_text": {"type": "boolean"},
        },
    ),
    "categories": operation(
        "Read canonical 2-level category taxonomy, aliases, payment methods, ledger-used categories, user rules, and category sub-budgets. "
        "Never creates a database file.",
        {"kind": {"enum": ["expense", "income"]}, "include_text": {"type": "boolean"}},
    ),
    "manage_rules": operation(
        "List, upsert, or delete custom/self-learned classification rules. Upsert optionally accepts apply_to_existing=true "
        "to batch-reclassify matching historical transactions.",
        {
            "action": {"enum": ["list", "upsert", "delete"]},
            "kind": {"enum": ["income", "expense"]},
            "rule": CATEGORY_RULE_INPUT,
            "rule_id": TEXT,
            "apply_to_existing": {"type": "boolean"},
            "include_text": {"type": "boolean"},
        },
        ("action",),
        read=False,
    ),
    "report": operation(
        "Review a month's recorded cash flow, categories, budget/pending bills, coverage and supporting transaction IDs. "
        "The cutoff defaults to today; month defaults to the cutoff month. Pass include_text=true for standardized summary_text.",
        {"month": MONTH, "as_of": DAY, "include_text": {"type": "boolean"}},
    ),
    "simulate": operation(
        "Compare not buying, buying once, and recurring spending from the next full month. "
        "Uses booked balance at cutoff, net income overrides, fixed costs, one-off events, optional daily budget, "
        "goal deadline back-calculation, and optional return scenario; never books a purchase. "
        "Pass include_text=true for standardized summary_text with a milestone forecast table.",
        {
            "as_of": DAY,
            "price_cents": MONEY,
            "monthly_extra_cents": {**MONEY, "description": "Total monthly purchases including the first. Defaults to price_cents."},
            "horizon_months": {"type": "integer", "minimum": 1, "maximum": 120},
            "annual_return_percent": NULLABLE_RETURN,
            "include_daily_budget": {"type": "boolean"},
            "goal_deadline_month": NULLABLE_MONTH,
            "include_text": {"type": "boolean"},
        },
        ("price_cents",),
    ),
    "export_backup": operation("Export the complete local ledger (plan, transactions, adjustments, snapshots) as JSON.", {}),
    "import_backup": operation("Validate and restore a full ledger backup bundle. Pass replace=true to overwrite existing data.",
                               {"bundle": {"type": "object"}, "replace": {"type": "boolean"}},
                               ("bundle",), read=False),
    "view": operation("Write a new local HTML snapshot with the actual monthly report and interactive plan.",
                      {"month": MONTH, "as_of": DAY, "output": TEXT}, ("output",)),
}


def render_app_html(*, snapshot=None, live=False, title=None, live_config=None):
    """Build a complete UTF-8 HTML document from the single-source UI template."""
    template = (ROOT / "work" / "purchase-impact.html").read_text(encoding="utf-8")
    injected = ""
    if snapshot is not None:
        data = json.dumps(snapshot, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
        injected = '<script type="application/json" id="youyu-ai-view">' + data + "</script>"
    elif live:
        cfg = {"live": True}
        if isinstance(live_config, dict):
            cfg.update(live_config)
        data = json.dumps(cfg, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
        injected = '<script type="application/json" id="youyu-live-config">' + data + "</script>"

    if INJECT_MARKER in template:
        html = template.replace(INJECT_MARKER, injected, 1)
        if title:
            start_tag, end_tag = "<title>", "</title>"
            i, j = html.find(start_tag), html.find(end_tag)
            if 0 <= i < j:
                html = html[: i + len(start_tag)] + html_lib.escape(title) + html[j:]
        return html

    page_title = html_lib.escape(title or "有余 · 本地账本报告")
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>' + page_title + "</title>"
        "<style>:root{color-scheme:light dark}body{max-width:1120px;margin:0 auto}"
        "body [hidden]{display:none!important}</style><body>"
        + injected + "\n" + template + "</body></html>"
    )


def write_view(output, snapshot):
    dest = Path(output).expanduser().resolve()
    if dest.suffix.lower() != ".html":
        raise ValueError("view output must be a new .html file")
    html = render_app_html(snapshot=snapshot, title="有余 · 本地账本报告")
    # Publish the completed private file atomically without overwriting existing files;
    # fall back to O_CREAT|O_EXCL when hard links are unsupported (e.g. FAT32/exFAT USB drives).
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(html)
            f.flush()
            try:
                os.link(temp, dest)
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.ENOSYS, errno.EACCES):
                    raise
                fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as out_stream:
                        out_stream.write(html)
                        out_stream.flush()
                except BaseException:
                    dest.unlink(missing_ok=True)
                    raise
        finally:
            temp.unlink(missing_ok=True)
    return {"path": str(dest), "as_of": snapshot["as_of"], "month": snapshot["actual_report"]["month"]}


def _resolve_month_snapshot(db, month):
    return resolve_month_snapshot(db, month)


def _snapshot_from_map(snapshots, month):
    if not snapshots:
        return None
    latest_month = max(snapshots.keys())
    if month >= latest_month:
        return None
    eligible = [m for m in snapshots if m <= month]
    if not eligible:
        return None
    return snapshots[max(eligible)]


def _validate_receipt_mode(value, default="none"):
    mode = default if value is None else value
    if mode not in ("none", "compact", "detailed"):
        raise ValueError("receipt_mode must be none, compact, or detailed")
    return mode


def _build_receipt_envelope(
    db,
    action,
    payload_fields,
    receipt_mode,
    *,
    as_of=None,
    fallback_min_date=None,
    target_tx=None,
    target_tx_items=None,
    target_adjustment=None,
    idempotent_replay=False,
    changed_fields=None,
    learned_rule=None,
    auto_initialized_plan=False,
):
    db.execute("BEGIN")
    try:
        envelope = get_plan(db)
        plan = envelope["plan"]
        if as_of is not None:
            cutoff = as_of
        else:
            today_str = date.today().isoformat()
            cutoff = max(today_str, fallback_min_date) if fallback_min_date else today_str
        rows = list_transactions(db)
        adjs = list_adjustments(db)
        snapshots = list_plan_snapshots(db)
        snap = _snapshot_from_map(snapshots, cutoff[:7])
        receipt = build_action_receipt(
            action,
            plan,
            rows,
            adjs,
            cutoff,
            target_tx=target_tx,
            target_tx_items=target_tx_items,
            target_adjustment=target_adjustment,
            plan_revision=envelope["revision"],
            month_plan_snapshot=snap,
            snapshot_resolver=lambda m: _snapshot_from_map(snapshots, m),
            idempotent_replay=idempotent_replay,
            changed_fields=changed_fields,
            learned_rule=learned_rule,
            auto_initialized_plan=auto_initialized_plan,
        )
    finally:
        if db.in_transaction:
            db.rollback()
    out = {"action": action, **payload_fields, "idempotent_replay": idempotent_replay, "receipt": receipt}
    out["summary_text"] = render_receipt(out, mode=receipt_mode)
    return out


def execute(action, params, db_path=None):
    """Run one version-1 operation. Success returns JSON data; errors raise exceptions."""
    if db_path is None:
        db_path = resolve_default_db()
    if action not in OPERATIONS or not isinstance(params, dict):
        raise ValueError("unknown operation or invalid arguments")
    schema = OPERATIONS[action]["inputSchema"]
    missing = set(schema["required"]) - params.keys()
    extra = params.keys() - schema["properties"].keys()
    if missing or extra:
        raise ValueError(f"invalid fields; missing={sorted(missing)}, unknown={sorted(extra)}")
    if action == "describe":
        return {"api_version": API_VERSION, "currency": "CNY", "amount_unit": "fen (1 yuan = 100 fen)",
                "dates": "Local civil dates. Actuals are included through as_of, inclusive.",
                "operations": OPERATIONS}
    for name in (
        "as_of", "start", "end", "month", "output", "effective_month", "category", "subcategory",
        "merchant", "tag", "payment_method", "keyword", "kind", "order", "period",
        "trend_granularity", "action", "rule_id",
    ):
        if name in params and not isinstance(params[name], str):
            raise ValueError(f"{name} must be a string")
    if "as_of" in params:
        validate_date(params["as_of"])
    for bname in ("include_text", "auto_init", "needs_review", "apply_to_existing"):
        if bname in params and not isinstance(params[bname], bool):
            raise ValueError(f"{bname} must be a boolean")

    if action == "categories":
        tax = taxonomy_summary()
        req_kind = params.get("kind")
        if req_kind is not None:
            if req_kind not in ("expense", "income"):
                raise ValueError("kind must be expense or income")
            tax = {req_kind: tax[req_kind], "payment_methods": tax["payment_methods"]}
        known = {"expense": [], "income": []}
        rules = []
        cat_budgets = {}
        dest = Path(db_path).expanduser().resolve()
        if dest.is_file():
            with closing(open_db(dest, write=False)) as db:
                db.execute("BEGIN")
                known = list_distinct_categories(db)
                rules = list_category_rules(db, kind=req_kind)
                env = get_plan(db)
                if env["plan"] is not None:
                    cat_budgets = dict(env["plan"].get("category_budgets") or {})
        out = {
            "taxonomy": tax,
            "known_categories": known,
            "category_rules": rules,
            "category_budgets": cat_budgets,
        }
        if params.get("include_text"):
            out["summary_text"] = render_categories(out)
        return out

    if action == "classify_preview":
        cutoff = params.get("as_of", date.today().isoformat())
        prepared = _normalize_smart_item(params["item"], cutoff)
        user_rules = []
        pending_fixed = []
        pending_one_offs = []
        dest = Path(db_path).expanduser().resolve()
        if dest.is_file():
            with closing(open_db(dest, write=False)) as db:
                db.execute("BEGIN")
                user_rules = list_category_rules(db)
                env = get_plan(db)
                if env["plan"] is not None:
                    tx_month = prepared["date"][:7]
                    snap = _resolve_month_snapshot(db, tx_month)
                    eff_plan = snap["plan"] if snap else env["plan"]
                    y_num, m_num = int(tx_month[:4]), int(tx_month[5:7])
                    m_end = f"{tx_month}-{monthrange(y_num, m_num)[1]:02d}"
                    month_rows = list_transactions(db, start=f"{tx_month}-01", end=m_end)
                    pending_fixed, pending_one_offs = _pending_plan_items_for_month(eff_plan, month_rows, tx_month)
        preview = classify_transaction(
            prepared,
            user_rules=user_rules,
            pending_fixed=pending_fixed,
            pending_one_offs=pending_one_offs,
        )
        preview["summary_text"] = render_classify_preview(preview)
        return preview

    if action == "stats":
        period = params.get("period", "month")
        cutoff = params.get("as_of", date.today().isoformat())
        start_arg = params.get("start")
        end_arg = params.get("end")
        if start_arg and end_arg and "period" not in params:
            period = "custom"
        dest = Path(db_path).expanduser().resolve()
        if not dest.is_file():
            st_out = uninitialized_stats(cutoff, period, start=start_arg, end=end_arg)
            if params.get("include_text"):
                st_out["summary_text"] = render_stats(st_out)
            return st_out
        with closing(open_db(dest, write=False)) as db:
            db.execute("BEGIN")
            env = get_plan(db)
            if env["plan"] is None:
                st_out = uninitialized_stats(cutoff, period, start=start_arg, end=end_arg)
                if params.get("include_text"):
                    st_out["summary_text"] = render_stats(st_out)
                return st_out
            pinfo = resolve_period(period, cutoff, start=start_arg, end=end_arg)
            month_floor = f"{pinfo['start'][:7]}-01"
            needed_start = min(d for d in (pinfo["start"], pinfo["comparison_start"], month_floor) if d is not None)
            needed_end = max(d for d in (pinfo["end"], pinfo["comparison_end"], cutoff) if d is not None)
            rows = list_transactions(db, start=needed_start, end=needed_end)
            snap = _resolve_month_snapshot(db, pinfo["start"][:7])
            st_out = compute_stats(
                env["plan"],
                rows,
                period=period,
                as_of=cutoff,
                start=start_arg,
                end=end_arg,
                kind=params.get("kind", "expense"),
                category=params.get("category"),
                subcategory=params.get("subcategory"),
                merchant=params.get("merchant"),
                tag=params.get("tag"),
                payment_method=params.get("payment_method"),
                trend_granularity=params.get("trend_granularity", "auto"),
                top_n=params.get("top_n", 10),
                month_plan_snapshot=snap,
            )
            if params.get("include_text"):
                st_out["summary_text"] = render_stats(st_out)
            return st_out

    if action == "manage_rules":
        rule_action = params["action"]
        if rule_action not in ("list", "upsert", "delete"):
            raise ValueError("manage_rules action must be list, upsert, or delete")
        dest = Path(db_path).expanduser().resolve()
        if rule_action == "list":
            if any(k in params for k in ("rule", "rule_id", "apply_to_existing")):
                raise ValueError("rule, rule_id, and apply_to_existing are not valid for list")
            rules = []
            if dest.is_file():
                with closing(open_db(dest, write=False)) as db:
                    db.execute("BEGIN")
                    rules = list_category_rules(db, kind=params.get("kind"))
            out = {"action": "list", "rules": rules, "count": len(rules)}
            if params.get("include_text"):
                out["summary_text"] = render_rules_result(out)
            return out
        if rule_action == "upsert":
            if "rule" not in params:
                raise ValueError("manage_rules upsert requires rule")
            validate_category_rule(params["rule"])
            with closing(open_db(dest, write=True)) as db:
                res = upsert_category_rule(db, params["rule"], apply_to_existing=params.get("apply_to_existing", False))
            out = {"action": "upsert", **res}
            if params.get("include_text"):
                out["summary_text"] = render_rules_result(out)
            return out
        if "rule_id" not in params:
            raise ValueError("manage_rules delete requires rule_id")
        if not dest.is_file():
            raise ValueError(f"category rule not found: {params['rule_id']}")
        with closing(open_db(dest, write=True)) as db:
            deleted = delete_category_rule(db, params["rule_id"])
        out = {"action": "delete", "deleted": deleted}
        if params.get("include_text"):
            out["summary_text"] = render_rules_result(out)
        return out

    if action == "status":
        detail = params.get("detail", "compact")
        if detail not in ("compact", "detailed"):
            raise ValueError("detail must be compact or detailed")
        recent_limit = params.get("recent_limit", 5)
        if type(recent_limit) is not int or not 0 <= recent_limit <= 50:
            raise ValueError("recent_limit must be an integer between 0 and 50")
        cutoff = params.get("as_of", date.today().isoformat())
        dest = Path(db_path).expanduser().resolve()
        if not dest.is_file():
            st = uninitialized_status(cutoff, db_path=dest)
            st["summary_text"] = render_status(st, mode=detail)
            return st
        with closing(open_db(dest, write=False)) as db:
            db.execute("BEGIN")
            envelope = get_plan(db)
            plan = envelope["plan"]
            if plan is None:
                st = uninitialized_status(cutoff, db_path=dest)
                st["summary_text"] = render_status(st, mode=detail)
                return st
            rows = list_transactions(db)
            adjs = list_adjustments(db)
            snap = _resolve_month_snapshot(db, cutoff[:7])
            st = ledger_status(
                plan,
                rows,
                cutoff,
                adjustments=adjs,
                month_plan_snapshot=snap,
                plan_revision=envelope["revision"],
                recent_limit=recent_limit,
            )
            st["summary_text"] = render_status(st, mode=detail)
            return st

    if action == "set_plan":
        validate_plan(params["plan"])
        revision = params["expected_revision"]
        if type(revision) is not int or revision < 0:
            raise ValueError("expected_revision must be a nonnegative integer")
        if "effective_month" in params:
            validate_month(params["effective_month"], "effective_month")
    if action == "patch_plan":
        revision = params["expected_revision"]
        if type(revision) is not int or revision < 1:
            raise ValueError("expected_revision must be a positive integer")
        if "effective_month" in params:
            validate_month(params["effective_month"], "effective_month")
    if action == "record":
        validate_transaction(params["transaction"])
    if action == "record_batch":
        txs = params["transactions"]
        if not isinstance(txs, list) or not txs:
            raise ValueError("transactions must be a non-empty array")
        if len(txs) > 100:
            raise ValueError("batch size cannot exceed 100 transactions")
        for item in txs:
            validate_transaction(item)
    if action == "smart_record":
        has_single = "item" in params
        has_many = "items" in params
        if has_single == has_many:
            raise ValueError("smart_record requires exactly one of item or items")
        raw_smart_items = [params["item"]] if has_single else params["items"]
        if not isinstance(raw_smart_items, list) or not raw_smart_items or len(raw_smart_items) > 50:
            raise ValueError("items must be a non-empty array of at most 50 items")
        default_smart_date = params.get("as_of") or date.today().isoformat()
        for raw_it in raw_smart_items:
            _normalize_smart_item(raw_it, default_smart_date)
    if action == "correct":
        validate_transaction(params["replacement"])
        validate_transaction(params["expected_original"])
    if action == "delete":
        validate_transaction(params["expected_original"])
    if action == "reconcile":
        validate_adjustment(params["adjustment"])
    if action == "delete_adjustment":
        validate_adjustment_record(params["expected_original"])
    if action == "import_backup":
        if "replace" in params and not isinstance(params["replace"], bool):
            raise ValueError("replace must be a boolean")
        validate_bundle(params["bundle"])

    default_rmode = "compact" if action in ("record_batch", "smart_record") else "none"
    receipt_mode = _validate_receipt_mode(params.get("receipt_mode"), default=default_rmode)
    as_of_arg = params.get("as_of")

    write = not OPERATIONS[action]["readOnly"]
    auto_init_flag = params.get("auto_init", True if action == "smart_record" else False)
    can_create = (
        (action == "set_plan" and params["expected_revision"] == 0)
        or action == "import_backup"
        or (action in ("smart_record", "record", "record_batch") and auto_init_flag)
    )
    dest = Path(db_path).expanduser().resolve()
    existed_before = dest.is_file()
    if write and not existed_before and not can_create:
        raise ValueError("ledger not found; initialize a plan with expected_revision 0 first")
    ref_month = as_of_arg[:7] if as_of_arg else None
    try:
        with closing(open_db(db_path, write=write)) as db:
            if action == "set_plan":
                saved = put_plan(
                    db,
                    params["plan"],
                    params["expected_revision"],
                    effective_month=params.get("effective_month"),
                    reference_month=ref_month,
                )
                if receipt_mode == "none":
                    return saved
                return _build_receipt_envelope(
                    db,
                    "set_plan",
                    {"revision": saved["revision"], "plan": saved["plan"]},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=saved["plan"]["opening_date"],
                )
            if action == "patch_plan":
                saved = patch_plan(
                    db,
                    params["patch"],
                    params["expected_revision"],
                    effective_month=params.get("effective_month"),
                    reference_month=ref_month,
                )
                if receipt_mode == "none":
                    return saved
                return _build_receipt_envelope(
                    db,
                    "patch_plan",
                    {"revision": saved["revision"], "plan": saved["plan"], "changed_fields": saved["changed_fields"]},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=saved["plan"]["opening_date"],
                    changed_fields=saved["changed_fields"],
                )
            if action == "record":
                tx, replay = put_transaction_with_meta(db, params["transaction"], auto_init=auto_init_flag)
                if receipt_mode == "none":
                    return tx
                return _build_receipt_envelope(
                    db,
                    "record",
                    {"transaction": tx},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=tx["date"],
                    target_tx=tx,
                    idempotent_replay=replay,
                )
            if action == "record_batch":
                items = put_transactions_batch(db, params["transactions"], auto_init=auto_init_flag)
                if receipt_mode == "none":
                    return {"items": items, "count": len(items)}
                latest_date = max(it["transaction"]["date"] for it in items)
                all_replayed = all(it["idempotent_replay"] for it in items)
                return _build_receipt_envelope(
                    db,
                    "record_batch",
                    {"items": items, "count": len(items)},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=latest_date,
                    target_tx_items=items,
                    idempotent_replay=all_replayed,
                )
            if action == "smart_record":
                default_smart_date = as_of_arg or date.today().isoformat()
                raw_items = [params["item"]] if "item" in params else params["items"]
                booked = book_smart_transactions(
                    db,
                    raw_items,
                    default_date=default_smart_date,
                    auto_init=auto_init_flag,
                )
                items = booked["items"]
                auto_inited = booked["auto_initialized_plan"]
                payload = {
                    "items": items,
                    "count": len(items),
                    "auto_initialized_plan": auto_inited,
                }
                if len(items) == 1:
                    payload["transaction"] = items[0]["transaction"]
                    payload["classification"] = items[0]["classification"]
                if receipt_mode == "none":
                    return payload
                latest_date = max(it["transaction"]["date"] for it in items)
                all_replayed = all(it["idempotent_replay"] for it in items)
                return _build_receipt_envelope(
                    db,
                    "smart_record",
                    payload,
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=latest_date,
                    target_tx=items[0]["transaction"] if len(items) == 1 else None,
                    target_tx_items=items if len(items) > 1 else None,
                    idempotent_replay=all_replayed,
                    auto_initialized_plan=auto_inited,
                )
            if action == "correct":
                tx, learned_rule = replace_transaction_with_meta(
                    db,
                    params["replacement"],
                    params["expected_original"],
                    learn_rule=params.get("learn_rule"),
                )
                if receipt_mode == "none":
                    if learned_rule is not None:
                        return {"transaction": tx, "learned_rule": learned_rule}
                    return tx
                extra_fields = {"transaction": tx}
                if learned_rule is not None:
                    extra_fields["learned_rule"] = learned_rule
                return _build_receipt_envelope(
                    db,
                    "correct",
                    extra_fields,
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=tx["date"],
                    target_tx=tx,
                    learned_rule=learned_rule,
                )
            if action == "delete":
                deleted = delete_transaction(db, params["expected_original"])
                if receipt_mode == "none":
                    return deleted
                return _build_receipt_envelope(
                    db,
                    "delete",
                    {"deleted": deleted},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=deleted["date"],
                    target_tx=deleted,
                )
            if action == "reconcile":
                adj, replay = reconcile_balance_with_meta(db, params["adjustment"])
                if receipt_mode == "none":
                    return adj
                return _build_receipt_envelope(
                    db,
                    "reconcile",
                    {"adjustment": adj},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=adj["date"],
                    target_adjustment=adj,
                    idempotent_replay=replay,
                )
            if action == "delete_adjustment":
                deleted = delete_adjustment(db, params["expected_original"])
                if receipt_mode == "none":
                    return deleted
                return _build_receipt_envelope(
                    db,
                    "delete_adjustment",
                    {"deleted": deleted},
                    receipt_mode,
                    as_of=as_of_arg,
                    fallback_min_date=deleted["date"],
                    target_adjustment=deleted,
                )
            if action == "import_backup":
                return import_bundle(db, params["bundle"], replace=params.get("replace", False))

            db.execute("BEGIN")
            envelope = get_plan(db)
            if action == "plan":
                return envelope
            if action == "export_backup":
                return export_bundle(db)
            plan = envelope["plan"]
            if plan is None:
                raise ValueError("no plan has been initialized")
            if action == "entries":
                return list_transactions(
                    db,
                    params.get("start"),
                    params.get("end"),
                    kind=params.get("kind"),
                    category=params.get("category"),
                    subcategory=params.get("subcategory"),
                    merchant=params.get("merchant"),
                    tag=params.get("tag"),
                    payment_method=params.get("payment_method"),
                    needs_review=params.get("needs_review"),
                    min_amount_cents=params.get("min_amount_cents"),
                    max_amount_cents=params.get("max_amount_cents"),
                    keyword=params.get("keyword"),
                    limit=params.get("limit"),
                    order=params.get("order", "asc"),
                )
            if action == "adjustments":
                return list_adjustments(db, params.get("start"), params.get("end"))

            cutoff = params.get("as_of", date.today().isoformat())
            rows = list_transactions(db, end=cutoff)
            adjs = list_adjustments(db, end=cutoff)
            if action == "simulate":
                sim = simulate(
                    plan,
                    rows,
                    cutoff,
                    params["price_cents"],
                    params.get("monthly_extra_cents", params["price_cents"]),
                    params.get("horizon_months", 12),
                    adjustments=adjs,
                    annual_return_percent=params.get("annual_return_percent"),
                    include_daily_budget=params.get("include_daily_budget", False),
                    goal_deadline_month=params.get("goal_deadline_month"),
                )
                if params.get("include_text"):
                    sim["summary_text"] = render_simulate(sim)
                return sim
            target_month = params.get("month", cutoff[:7])
            snap = _resolve_month_snapshot(db, target_month)
            report = monthly_report(plan, rows, target_month, cutoff, adjustments=adjs, month_plan_snapshot=snap)
            report["plan_revision"] = envelope["revision"]
            if action == "report":
                if params.get("include_text"):
                    report["summary_text"] = render_report(report)
                return report
            # The report can concern an older month; the simulator starts from today's chosen cutoff.
            basis = monthly_report(plan, rows, cutoff[:7], cutoff, adjustments=adjs)["actual"]
            if basis["closing_balance_cents"] is None:
                raise ValueError("cannot render a balance before the ledger opening date")
            month_entries = [r for r in rows if r["date"].startswith(target_month)]
            month_adjustments = [a for a in adjs if a["date"].startswith(target_month)]
            snapshot = {
                "plan": plan,
                "as_of": cutoff,
                "balance_cents": basis["closing_balance_cents"],
                "actual_report": report,
                "entries": month_entries,
                "adjustments": month_adjustments,
            }
        return write_view(params["output"], snapshot)
    except BaseException:
        if write and not existed_before and dest.is_file():
            try:
                is_empty = False
                with closing(sqlite3.connect(str(dest), timeout=2)) as chk:
                    has_plan = chk.execute("SELECT 1 FROM plan LIMIT 1").fetchone() is not None
                    has_tx = chk.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None
                    has_rules = chk.execute("SELECT 1 FROM category_rules LIMIT 1").fetchone() is not None
                    is_empty = not (has_plan or has_tx or has_rules)
                if is_empty:
                    dest.unlink(missing_ok=True)
                    Path(str(dest) + "-wal").unlink(missing_ok=True)
                    Path(str(dest) + "-shm").unlink(missing_ok=True)
            except (OSError, sqlite3.Error):
                pass
        raise


def _reject_nonfinite(token):
    raise ValueError(f"Invalid JSON number: {token}")


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON field: {key}")
            result[key] = value
        return result
    if path == "-":
        return json.load(sys.stdin, object_pairs_hook=unique, parse_constant=_reject_nonfinite)
    with open(path, encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique, parse_constant=_reject_nonfinite)


def cli(argv=None):
    parser = argparse.ArgumentParser(description="有余本地 AI 账本 · 金额以分表示")
    parser.add_argument("--db", type=Path, default=None, help="SQLite ledger path (defaults to $YOUYU_DB or .youyu/ledger.sqlite3)")
    parser.add_argument("--format", dest="output_format", choices=("json", "text"), default="json",
                        help="Output format: json (default) or human-readable text")
    commands = parser.add_subparsers(dest="command", required=True)
    receipt_ops = ("set_plan", "patch_plan", "record", "record_batch", "smart_record", "correct", "delete", "reconcile", "delete_adjustment")
    for name, info in OPERATIONS.items():
        cmd = commands.add_parser(name.replace("_", "-"), help=info["description"])
        if name in ("set_plan", "patch_plan", "record", "record_batch", "correct", "delete", "reconcile", "delete_adjustment", "import_backup"):
            cmd.add_argument("--input", default="-", help="JSON file, or - for stdin")
        if name in ("smart_record", "classify_preview", "manage_rules"):
            cmd.add_argument("--input", default=None, help="JSON file, or - for stdin")
        if name == "smart_record":
            cmd.add_argument("--id", dest="tx_id")
            cmd.add_argument("--date", dest="tx_date")
            cmd.add_argument("--kind", choices=("income", "expense"))
            cmd.add_argument("--amount-cents", type=int)
            cmd.add_argument("--purpose")
            cmd.add_argument("--note")
            cmd.add_argument("--merchant")
            cmd.add_argument("--category")
            cmd.add_argument("--subcategory")
            cmd.add_argument("--category-locked", action="store_true")
            cmd.add_argument("--tags", help="Comma or space separated tags")
            cmd.add_argument("--payment-method")
            cmd.add_argument("--occurred-time")
            cmd.add_argument("--raw-input")
            cmd.add_argument("--linked-plan-item")
            cmd.add_argument("--no-auto-init", action="store_true")
        if name == "classify_preview":
            cmd.add_argument("--kind", choices=("income", "expense"))
            cmd.add_argument("--amount-cents", type=int, default=0)
            cmd.add_argument("--purpose")
            cmd.add_argument("--merchant")
            cmd.add_argument("--category")
            cmd.add_argument("--subcategory")
            cmd.add_argument("--as-of")
        if name in ("set_plan", "patch_plan"):
            cmd.add_argument("--expected-revision", type=int, required=True)
            cmd.add_argument("--effective-month")
        if name in receipt_ops:
            cmd.add_argument("--receipt-mode", choices=("none", "compact", "detailed"))
            cmd.add_argument("--as-of")
        if name in ("record", "record_batch"):
            cmd.add_argument("--auto-init", action="store_true")
        if name == "status":
            cmd.add_argument("--as-of")
            cmd.add_argument("--detail", choices=("compact", "detailed"))
            cmd.add_argument("--recent-limit", type=int)
        if name == "import_backup":
            cmd.add_argument("--replace", action="store_true", help="Confirm overwriting an existing ledger")
        if name in ("entries", "adjustments", "stats"):
            cmd.add_argument("--start")
            cmd.add_argument("--end")
        if name == "entries":
            cmd.add_argument("--kind", choices=("income", "expense"))
            cmd.add_argument("--category")
            cmd.add_argument("--subcategory")
            cmd.add_argument("--merchant")
            cmd.add_argument("--tag")
            cmd.add_argument("--payment-method")
            cmd.add_argument("--needs-review", action="store_true")
            cmd.add_argument("--min-amount-cents", type=int)
            cmd.add_argument("--max-amount-cents", type=int)
            cmd.add_argument("--keyword")
            cmd.add_argument("--limit", type=int)
            cmd.add_argument("--order", choices=("asc", "desc"))
        if name == "stats":
            cmd.add_argument("--period", choices=PERIOD_PRESETS)
            cmd.add_argument("--as-of")
            cmd.add_argument("--kind", choices=("expense", "income", "all"))
            cmd.add_argument("--category")
            cmd.add_argument("--subcategory")
            cmd.add_argument("--merchant")
            cmd.add_argument("--tag")
            cmd.add_argument("--payment-method")
            cmd.add_argument("--trend-granularity", choices=TREND_GRANULARITIES)
            cmd.add_argument("--top-n", type=int)
            cmd.add_argument("--include-text", action="store_true")
        if name == "categories":
            cmd.add_argument("--kind", choices=("expense", "income"))
            cmd.add_argument("--include-text", action="store_true")
        if name == "manage_rules":
            cmd.add_argument("--rule-action", dest="rule_action", choices=("list", "upsert", "delete"), default="list")
            cmd.add_argument("--kind", choices=("income", "expense"))
            cmd.add_argument("--rule-id")
            cmd.add_argument("--apply-to-existing", action="store_true")
            cmd.add_argument("--include-text", action="store_true")
        if name in ("simulate", "report", "view"):
            cmd.add_argument("--as-of")
        if name in ("report", "view"):
            cmd.add_argument("--month")
        if name in ("report", "simulate"):
            cmd.add_argument("--include-text", action="store_true")
        if name == "view":
            cmd.add_argument("--output", required=True)
        if name == "simulate":
            cmd.add_argument("--price-cents", required=True, type=int)
            cmd.add_argument("--monthly-extra-cents", type=int)
            cmd.add_argument("--horizon-months", type=int)
            cmd.add_argument("--annual-return-percent", type=float)
            cmd.add_argument("--include-daily-budget", action="store_true")
            cmd.add_argument("--goal-deadline-month")

    serve_cmd = commands.add_parser("serve", help="Start local-only web UI synced with the SQLite ledger.")
    serve_cmd.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    serve_cmd.add_argument("--port", type=int, default=8765, help="Bind port (default 8765)")
    serve_cmd.add_argument("--idle-timeout", type=float, default=0,
                           help="Auto-stop Web UI after N idle seconds (0 = stay running until Ctrl+C)")
    serve_cmd.add_argument("--open", dest="open_browser", action="store_true",
                           help="Open Web UI in the default browser after starting")
    serve_cmd.add_argument("--mode", choices=("foreground", "on-demand", "eager"), default="foreground",
                           help=argparse.SUPPRESS)
    serve_cmd.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)

    web_cmd = commands.add_parser("web", help="On-demand Web UI control (start/status/stop) without touching the background SQLite DB.")
    web_sub = web_cmd.add_subparsers(dest="web_action", required=True)
    web_start = web_sub.add_parser("start", help="Launch local Web UI on demand in the background (auto-stops when idle).")
    web_start.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    web_start.add_argument("--port", type=int, default=8765, help="Bind port (default 8765; 0 = random free local port)")
    web_start.add_argument("--idle-timeout", type=float, default=900,
                           help="Auto-stop Web UI after N idle seconds to save resources (default 900; 0 = manual stop)")
    web_start.add_argument("--open", dest="open_browser", action="store_true",
                           help="Open Web UI in the default browser after starting")
    web_sub.add_parser("status", help="Check whether the on-demand Web UI is running.")
    web_sub.add_parser("stop", help="Stop the running Web UI to free resources (SQLite DB stays available).")

    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    output_format = args.pop("output_format")
    db = args.pop("db") or resolve_default_db()
    if command == "serve":
        from youyu_web import serve_http
        try:
            serve_http(
                db,
                host=args["host"],
                port=args["port"],
                idle_timeout_seconds=args["idle_timeout"],
                open_browser=args["open_browser"],
                mode=args["mode"],
                quiet=args["quiet"],
            )
            return 0
        except (ValueError, OSError) as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1

    if command == "web":
        from youyu_web import get_web_ui_status, resolve_web_ui_mode, start_background_web_ui, stop_web_ui
        web_action = args.pop("web_action")
        try:
            web_mode = resolve_web_ui_mode()
            if web_action == "start":
                res = start_background_web_ui(
                    db,
                    host=args["host"],
                    port=args["port"],
                    idle_timeout_seconds=args["idle_timeout"],
                    open_browser=args["open_browser"],
                    web_ui_mode=web_mode,
                )
            elif web_action == "stop":
                res = stop_web_ui(db, web_ui_mode=web_mode)
            else:
                res = get_web_ui_status(db, web_ui_mode=web_mode)
            res["summary_text"] = render_web_ui_status(res)
            message = {"api_version": API_VERSION, "ok": True, "result": res}
        except (ValueError, OSError, RuntimeError) as exc:
            message = {"api_version": API_VERSION, "ok": False, "error": str(exc)}
        if output_format == "text":
            if message["ok"]:
                print(message["result"]["summary_text"])
                return 0
            print(f"错误：{message['error']}", file=sys.stderr)
            return 1
        print(json.dumps(message, ensure_ascii=False, allow_nan=False))
        return 0 if message["ok"] else 1

    action = command.replace("-", "_")
    params = {key: value for key, value in args.items() if value is not None}
    if action == "simulate" and not params.get("include_daily_budget"):
        params.pop("include_daily_budget", None)
    if action in ("report", "simulate", "stats", "categories", "manage_rules") and not params.get("include_text"):
        params.pop("include_text", None)
    if action == "import_backup" and not params.get("replace"):
        params.pop("replace", None)
    if action in ("record", "record_batch") and not params.get("auto_init"):
        params.pop("auto_init", None)
    if action == "entries" and not params.get("needs_review"):
        params.pop("needs_review", None)
    if action == "manage_rules" and not params.get("apply_to_existing"):
        params.pop("apply_to_existing", None)

    if output_format == "text":
        if action in ("report", "simulate", "stats", "categories", "manage_rules"):
            params["include_text"] = True
        elif action in receipt_ops and "receipt_mode" not in params:
            params["receipt_mode"] = "compact"

    try:
        if action == "smart_record":
            no_auto = params.pop("no_auto_init", False)
            if no_auto:
                params["auto_init"] = False
            if "input" in params:
                payload = read_json(params.pop("input"))
                for k in ("tx_id", "tx_date", "kind", "amount_cents", "purpose", "note", "merchant",
                          "category", "subcategory", "category_locked", "tags", "payment_method",
                          "occurred_time", "raw_input", "linked_plan_item"):
                    params.pop(k, None)
                if isinstance(payload, list):
                    params["items"] = payload
                elif isinstance(payload, dict) and ("item" in payload or "items" in payload):
                    params.update(payload)
                else:
                    params["item"] = payload
            else:
                item = {}
                mapping = (
                    ("tx_id", "id"), ("tx_date", "date"), ("kind", "kind"), ("amount_cents", "amount_cents"),
                    ("purpose", "purpose"), ("note", "note"), ("merchant", "merchant"), ("category", "category"),
                    ("subcategory", "subcategory"), ("payment_method", "payment_method"),
                    ("occurred_time", "occurred_time"), ("raw_input", "raw_input"),
                    ("linked_plan_item", "linked_plan_item"),
                )
                for src_k, dst_k in mapping:
                    if src_k in params:
                        item[dst_k] = params.pop(src_k)
                if params.pop("category_locked", False):
                    item["category_locked"] = True
                raw_tags = params.pop("tags", None)
                if raw_tags is not None:
                    item["tags"] = [t for t in raw_tags.replace("，", ",").replace(" ", ",").split(",") if t.strip()]
                if not item:
                    payload = read_json("-")
                    if isinstance(payload, list):
                        params["items"] = payload
                    elif isinstance(payload, dict) and ("item" in payload or "items" in payload):
                        params.update(payload)
                    else:
                        params["item"] = payload
                else:
                    params["item"] = item
        elif action == "classify_preview":
            if "input" in params:
                payload = read_json(params.pop("input"))
                for k in ("kind", "amount_cents", "purpose", "merchant", "category", "subcategory"):
                    params.pop(k, None)
                params["item"] = payload["item"] if isinstance(payload, dict) and "item" in payload else payload
            else:
                item = {}
                for k in ("kind", "amount_cents", "purpose", "merchant", "category", "subcategory"):
                    if k in params:
                        item[k] = params.pop(k)
                params["item"] = item
        elif action == "manage_rules":
            rule_act = params.pop("rule_action", "list")
            params["action"] = rule_act
            if "input" in params:
                payload = read_json(params.pop("input"))
                if isinstance(payload, dict) and "action" in payload:
                    params.update(payload)
                elif rule_act == "upsert":
                    params["rule"] = payload["rule"] if isinstance(payload, dict) and "rule" in payload else payload
                elif isinstance(payload, dict):
                    params.update(payload)
        elif "input" in params:
            payload = read_json(params.pop("input"))
            if action == "correct":
                if not isinstance(payload, dict):
                    raise ValueError("correct input must be a JSON object")
                params.update(payload)
            elif action in ("delete", "delete_adjustment"):
                if isinstance(payload, dict) and "expected_original" in payload:
                    params.update(payload)
                else:
                    params["expected_original"] = payload
            elif action == "reconcile":
                params["adjustment"] = payload
            elif action == "import_backup":
                params["bundle"] = payload
            elif action == "patch_plan":
                params["patch"] = payload
            elif action == "record_batch":
                params["transactions"] = payload["transactions"] if isinstance(payload, dict) and "transactions" in payload else payload
            else:
                params["plan" if action == "set_plan" else "transaction"] = payload
        result = execute(action, params, db)
        message = {"api_version": API_VERSION, "ok": True, "result": result}
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        message = {"api_version": API_VERSION, "ok": False, "error": str(exc)}

    if output_format == "text":
        if message["ok"]:
            res = message["result"]
            if isinstance(res, dict) and isinstance(res.get("summary_text"), str):
                print(res["summary_text"])
            elif action == "entries":
                print(render_entries(res))
            elif action == "adjustments":
                print(render_adjustments(res))
            elif action == "plan":
                print(render_plan(res))
            else:
                print(json.dumps(res, ensure_ascii=False, allow_nan=False, indent=2))
            return 0
        print(f"错误：{message['error']}", file=sys.stderr)
        return 1

    print(json.dumps(message, ensure_ascii=False, allow_nan=False))
    return 0 if message["ok"] else 1


if __name__ == "__main__":
    sys.exit(cli())
