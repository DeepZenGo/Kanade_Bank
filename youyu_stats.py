"""Multi-dimensional spending & income statistics engine for Youyu.

Pure computation module using exact integer fen arithmetic (zero floating-point
accumulation drift and zero third-party dependencies).
"""

from calendar import monthrange
from datetime import date, timedelta

from youyu_classify import normalize_category


PERIOD_PRESETS = (
    "today",
    "week",
    "last_week",
    "month",
    "last_month",
    "last_7d",
    "last_30d",
    "year",
    "custom",
)

TREND_GRANULARITIES = ("auto", "daily", "weekly", "monthly")


def _parse_date(value):
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError("Expected a calendar date YYYY-MM-DD")


def _shift_month_start(day, offset):
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def _month_end(year, month):
    return date(year, month, monthrange(year, month)[1])


def _safe_sub_days(day, n):
    try:
        return day - timedelta(days=n)
    except OverflowError:
        return None


def resolve_period(period, as_of, start=None, end=None):
    """Resolve preset or custom period into (start_date, end_date, comp_start, comp_end, label)."""
    if period not in PERIOD_PRESETS:
        raise ValueError(f"period must be one of {', '.join(PERIOD_PRESETS)}")
    cutoff = _parse_date(as_of)

    if period == "custom":
        if not start or not end:
            raise ValueError("custom period requires both start and end dates")
        s_day = _parse_date(start)
        e_day = _parse_date(end)
        if s_day > e_day:
            raise ValueError("start date must be on or before end date")
        span = (e_day - s_day).days + 1
        c_end = _safe_sub_days(s_day, 1)
        c_start = _safe_sub_days(c_end, span - 1) if c_end is not None else None
        if c_start is None:
            c_end = None
        label = f"{s_day.isoformat()} ~ {e_day.isoformat()}"
    elif period == "today":
        s_day = e_day = cutoff
        c_start = c_end = _safe_sub_days(cutoff, 1)
        label = f"今日（{cutoff.isoformat()}）"
    elif period == "week":
        s_day = _safe_sub_days(cutoff, cutoff.weekday()) or date(1, 1, 1)
        e_day = cutoff
        c_start = _safe_sub_days(s_day, 7)
        c_end = _safe_sub_days(e_day, 7) if c_start is not None else None
        label = f"本周（{s_day.isoformat()} ~ {e_day.isoformat()}）"
    elif period == "last_week":
        this_mon = _safe_sub_days(cutoff, cutoff.weekday())
        s_day = _safe_sub_days(this_mon, 7) if this_mon is not None else None
        e_day = _safe_sub_days(this_mon, 1) if this_mon is not None else None
        if s_day is None or e_day is None:
            raise ValueError("as_of date is too early for last_week period")
        c_start = _safe_sub_days(s_day, 7)
        c_end = _safe_sub_days(e_day, 7) if c_start is not None else None
        label = f"上周（{s_day.isoformat()} ~ {e_day.isoformat()}）"
    elif period == "month":
        s_day = date(cutoff.year, cutoff.month, 1)
        e_day = cutoff
        if s_day.year == 1 and s_day.month == 1:
            c_start = c_end = None
        else:
            prev_start = _shift_month_start(s_day, -1)
            prev_max_day = monthrange(prev_start.year, prev_start.month)[1]
            c_start = prev_start
            c_end = date(prev_start.year, prev_start.month, min(cutoff.day, prev_max_day))
        label = f"本月（{cutoff.isoformat()[:7]}，截至 {cutoff.isoformat()}）"
    elif period == "last_month":
        this_start = date(cutoff.year, cutoff.month, 1)
        if this_start.year == 1 and this_start.month == 1:
            raise ValueError("as_of date is too early for last_month period")
        s_day = _shift_month_start(this_start, -1)
        e_day = _month_end(s_day.year, s_day.month)
        if s_day.year == 1 and s_day.month == 1:
            c_start = c_end = None
        else:
            c_start = _shift_month_start(s_day, -1)
            c_end = _month_end(c_start.year, c_start.month)
        label = f"上月（{s_day.isoformat()[:7]}）"
    elif period == "last_7d":
        e_day = cutoff
        s_day = _safe_sub_days(cutoff, 6) or date(1, 1, 1)
        c_end = _safe_sub_days(s_day, 1)
        c_start = _safe_sub_days(c_end, 6) if c_end is not None else None
        if c_start is None:
            c_end = None
        label = f"近 7 天（{s_day.isoformat()} ~ {e_day.isoformat()}）"
    elif period == "last_30d":
        e_day = cutoff
        s_day = _safe_sub_days(cutoff, 29) or date(1, 1, 1)
        c_end = _safe_sub_days(s_day, 1)
        c_start = _safe_sub_days(c_end, 29) if c_end is not None else None
        if c_start is None:
            c_end = None
        label = f"近 30 天（{s_day.isoformat()} ~ {e_day.isoformat()}）"
    else:  # year
        s_day = date(cutoff.year, 1, 1)
        e_day = cutoff
        if cutoff.year <= 1:
            c_start = c_end = None
        else:
            prev_year = cutoff.year - 1
            prev_max = monthrange(prev_year, cutoff.month)[1]
            c_start = date(prev_year, 1, 1)
            c_end = date(prev_year, cutoff.month, min(cutoff.day, prev_max))
        label = f"{cutoff.year} 年（截至 {cutoff.isoformat()}）"

    return {
        "preset": period,
        "label": label,
        "start": s_day.isoformat(),
        "end": e_day.isoformat(),
        "days_count": (e_day - s_day).days + 1,
        "comparison_start": c_start.isoformat() if c_start is not None else None,
        "comparison_end": c_end.isoformat() if c_end is not None else None,
    }


def _pct_change(cur, prev):
    if prev is None or prev <= 0:
        return None
    return round((cur - prev) * 100.0 / prev, 1)


def _matches_filters(row, *, category=None, subcategory=None, merchant=None, tag=None, payment_method=None):
    if category is not None and row["category"] != category:
        return False
    if subcategory is not None and (row.get("subcategory") or "") != subcategory:
        return False
    if merchant is not None and merchant.lower() not in (row.get("merchant") or "").lower():
        return False
    if tag is not None:
        target = tag.strip().lstrip("#").lower()
        row_tags = {t.lower() for t in (row.get("tags") or [])}
        if target not in row_tags:
            return False
    if payment_method is not None and (row.get("payment_method") or "").lower() != payment_method.strip().lower():
        return False
    return True


def _week_bucket(iso_day):
    d = _parse_date(iso_day)
    iso_year, iso_week, _ = d.isocalendar()
    monday = d - timedelta(days=d.weekday())
    return f"{iso_year}-W{iso_week:02d}", f"{monday.isoformat()[5:]}周"


MAX_DAILY_TREND_DAYS = 3660
MAX_WEEKLY_TREND_DAYS = 36600
MAX_MONTHLY_TREND_MONTHS = 1200


def _build_trend(rows, start_iso, end_iso, granularity):
    s_day = _parse_date(start_iso)
    e_day = _parse_date(end_iso)
    span = (e_day - s_day).days + 1
    if granularity == "auto":
        if span <= 35:
            eff = "daily"
        elif span <= 120:
            eff = "weekly"
        else:
            eff = "monthly"
    else:
        eff = granularity

    if eff == "daily" and span > MAX_DAILY_TREND_DAYS:
        raise ValueError(f"daily trend granularity supports at most {MAX_DAILY_TREND_DAYS} days; use weekly or monthly")
    if eff == "weekly" and span > MAX_WEEKLY_TREND_DAYS:
        raise ValueError(f"weekly trend granularity supports at most {MAX_WEEKLY_TREND_DAYS} days; use monthly")
    if eff == "monthly":
        month_span = (e_day.year - s_day.year) * 12 + (e_day.month - s_day.month) + 1
        if month_span > MAX_MONTHLY_TREND_MONTHS:
            raise ValueError(f"stats date range cannot exceed {MAX_MONTHLY_TREND_MONTHS} months")

    buckets = {}
    order = []

    if eff == "daily":
        cur = s_day
        while cur <= e_day:
            key = cur.isoformat()
            buckets[key] = {"bucket": key, "label": key[5:], "expense_cents": 0, "income_cents": 0, "count": 0}
            order.append(key)
            cur += timedelta(days=1)
        for r in rows:
            b = buckets.get(r["date"])
            if b is not None:
                if r["kind"] == "expense":
                    b["expense_cents"] += r["amount_cents"]
                else:
                    b["income_cents"] += r["amount_cents"]
                b["count"] += 1
    elif eff == "weekly":
        cur = s_day
        while cur <= e_day:
            key, lbl = _week_bucket(cur.isoformat())
            if key not in buckets:
                buckets[key] = {"bucket": key, "label": lbl, "expense_cents": 0, "income_cents": 0, "count": 0}
                order.append(key)
            # Jump week-by-week after the first partial week
            cur += timedelta(days=7 - cur.weekday())
        for r in rows:
            key, _ = _week_bucket(r["date"])
            b = buckets.get(key)
            if b is not None:
                if r["kind"] == "expense":
                    b["expense_cents"] += r["amount_cents"]
                else:
                    b["income_cents"] += r["amount_cents"]
                b["count"] += 1
    else:  # monthly
        cur = date(s_day.year, s_day.month, 1)
        end_m = date(e_day.year, e_day.month, 1)
        while cur <= end_m:
            key = cur.isoformat()[:7]
            buckets[key] = {"bucket": key, "label": key, "expense_cents": 0, "income_cents": 0, "count": 0}
            order.append(key)
            cur = _shift_month_start(cur, 1)
        for r in rows:
            key = r["date"][:7]
            b = buckets.get(key)
            if b is not None:
                if r["kind"] == "expense":
                    b["expense_cents"] += r["amount_cents"]
                else:
                    b["income_cents"] += r["amount_cents"]
                b["count"] += 1

    return eff, [buckets[k] for k in order]


def evaluate_category_budgets(category_budgets, month_rows):
    """Evaluate monthly per-category budget utilization for expense rows of a month."""
    if not category_budgets:
        return []
    spent_by_cat = {}
    for row in month_rows:
        if row["kind"] != "expense":
            continue
        norm_cat, _, _ = normalize_category("expense", row["category"])
        spent_by_cat[norm_cat] = spent_by_cat.get(norm_cat, 0) + row["amount_cents"]

    items = []
    for cat, budget_cents in sorted(category_budgets.items()):
        spent = spent_by_cat.get(cat, 0)
        rem = budget_cents - spent
        over = max(0, -rem)
        if budget_cents > 0:
            usage = round(spent * 100.0 / budget_cents, 1)
        else:
            usage = 100.0 if spent > 0 else 0.0
        if over > 0:
            status = "exceeded"
        elif usage >= 80.0:
            status = "warning"
        else:
            status = "ok"
        items.append({
            "category": cat,
            "budget_cents": budget_cents,
            "spent_cents": spent,
            "remaining_cents": rem,
            "over_cents": over,
            "usage_percent": usage,
            "status": status,
        })
    items.sort(key=lambda x: (-x["usage_percent"], -x["spent_cents"], x["category"]))
    return items


def uninitialized_stats(as_of, period="month", *, start=None, end=None):
    info = resolve_period(period, as_of, start=start, end=end)
    return {
        "initialized": False,
        "currency": "CNY",
        "amount_unit": "cent",
        "as_of": as_of,
        "period": info,
        "summary": {
            "income_cents": 0,
            "expense_cents": 0,
            "net_cents": 0,
            "entry_count": 0,
            "expense_count": 0,
            "income_count": 0,
            "active_spend_days": 0,
            "zero_spend_days": info["days_count"],
            "avg_daily_expense_cents": 0,
            "avg_active_day_expense_cents": 0,
            "avg_per_expense_cents": 0,
            "needs_review_count": 0,
            "comparison": None,
        },
        "by_category": [],
        "top_merchants": [],
        "by_tag": [],
        "by_payment_method": [],
        "trend_granularity": "daily",
        "trend": [],
        "category_budgets": [],
        "insights": {
            "largest_expenses": [],
            "frequent_small_expenses": [],
            "weekday_vs_weekend": None,
            "category_spikes": [],
            "category_budget_alerts": [],
        },
    }


def compute_stats(
    plan,
    transactions,
    *,
    period="month",
    as_of,
    start=None,
    end=None,
    kind="expense",
    category=None,
    subcategory=None,
    merchant=None,
    tag=None,
    payment_method=None,
    trend_granularity="auto",
    top_n=10,
    month_plan_snapshot=None,
):
    """Compute multi-dimensional ledger statistics for the selected period and filters."""
    if kind not in ("expense", "income", "all"):
        raise ValueError("kind must be expense, income, or all")
    if trend_granularity not in TREND_GRANULARITIES:
        raise ValueError(f"trend_granularity must be one of {', '.join(TREND_GRANULARITIES)}")
    if type(top_n) is not int or not 1 <= top_n <= 50:
        raise ValueError("top_n must be an integer between 1 and 50")

    pinfo = resolve_period(period, as_of, start=start, end=end)
    s_iso, e_iso = pinfo["start"], pinfo["end"]
    cs_iso, ce_iso = pinfo["comparison_start"], pinfo["comparison_end"]

    opening_date = plan["opening_date"]
    scoped = [
        r for r in transactions
        if r["date"] >= opening_date
        and _matches_filters(
            r,
            category=category,
            subcategory=subcategory,
            merchant=merchant,
            tag=tag,
            payment_method=payment_method,
        )
    ]

    cur_all = [r for r in scoped if s_iso <= r["date"] <= e_iso]
    prev_all = (
        [r for r in scoped if cs_iso <= r["date"] <= ce_iso]
        if (cs_iso is not None and ce_iso is not None)
        else []
    )

    focus_kind = "income" if kind == "income" else "expense"
    cur_focus = cur_all if kind == "all" else [r for r in cur_all if r["kind"] == kind]
    prev_focus = prev_all if kind == "all" else [r for r in prev_all if r["kind"] == kind]

    cur_exp_rows = [r for r in cur_all if r["kind"] == "expense"]
    cur_inc_rows = [r for r in cur_all if r["kind"] == "income"]
    prev_exp_rows = [r for r in prev_all if r["kind"] == "expense"]
    prev_inc_rows = [r for r in prev_all if r["kind"] == "income"]

    exp_total = sum(r["amount_cents"] for r in cur_exp_rows)
    inc_total = sum(r["amount_cents"] for r in cur_inc_rows)
    prev_exp_total = sum(r["amount_cents"] for r in prev_exp_rows)
    prev_inc_total = sum(r["amount_cents"] for r in prev_inc_rows)

    active_days = len({r["date"] for r in cur_exp_rows})
    days_count = pinfo["days_count"]
    zero_days = max(0, days_count - active_days)
    avg_daily_exp = exp_total // days_count if days_count > 0 else 0
    avg_active_exp = exp_total // active_days if active_days > 0 else 0
    avg_per_exp = exp_total // len(cur_exp_rows) if cur_exp_rows else 0
    needs_review_count = sum(1 for r in cur_all if r.get("needs_review"))

    # Only report period-over-period comparison when the comparison window is fully observable
    has_comparison = (cs_iso is not None and ce_iso is not None) and (opening_date <= cs_iso)
    comparison = None
    if has_comparison:
        comparison = {
            "start": cs_iso,
            "end": ce_iso,
            "prev_expense_cents": prev_exp_total,
            "expense_delta_cents": exp_total - prev_exp_total,
            "expense_change_percent": _pct_change(exp_total, prev_exp_total),
            "prev_income_cents": prev_inc_total,
            "income_delta_cents": inc_total - prev_inc_total,
            "income_change_percent": _pct_change(inc_total, prev_inc_total),
        }

    # Resolve category budgets if single calendar month and expense-oriented query
    eff_plan = month_plan_snapshot["plan"] if month_plan_snapshot else plan
    cat_budget_map = eff_plan.get("category_budgets") or {}
    same_month = s_iso[:7] == e_iso[:7]
    budget_by_cat = {}
    category_budgets_list = []
    if focus_kind == "expense" and same_month and cat_budget_map:
        target_m = s_iso[:7]
        month_exp_rows = [
            r for r in transactions
            if r["date"] >= opening_date and r["date"].startswith(target_m) and r["date"] <= max(as_of, e_iso)
        ]
        category_budgets_list = evaluate_category_budgets(cat_budget_map, month_exp_rows)
        budget_by_cat = {b["category"]: b for b in category_budgets_list}

    # Category & subcategory aggregation (on focus_rows, or expense rows when kind == "all")
    breakdown_rows = cur_exp_rows if kind == "all" else cur_focus
    prev_breakdown_rows = prev_exp_rows if kind == "all" else prev_focus
    focus_total = sum(r["amount_cents"] for r in breakdown_rows)

    prev_cat_totals = {}
    for r in prev_breakdown_rows:
        prev_cat_totals[r["category"]] = prev_cat_totals.get(r["category"], 0) + r["amount_cents"]

    cat_groups = {}
    for r in breakdown_rows:
        g = cat_groups.setdefault(r["category"], {"amount_cents": 0, "count": 0, "subs": {}})
        g["amount_cents"] += r["amount_cents"]
        g["count"] += 1
        sub_name = (r.get("subcategory") or "").strip() or "未细分"
        sg = g["subs"].setdefault(sub_name, {"subcategory": sub_name, "amount_cents": 0, "count": 0})
        sg["amount_cents"] += r["amount_cents"]
        sg["count"] += 1

    by_category = []
    for cat_name, g in sorted(cat_groups.items(), key=lambda kv: (-kv[1]["amount_cents"], kv[0])):
        amt = g["amount_cents"]
        cnt = g["count"]
        share = round(amt * 100.0 / focus_total, 1) if focus_total > 0 else 0.0
        prev_amt = prev_cat_totals.get(cat_name, 0) if has_comparison else None
        delta = (amt - prev_amt) if prev_amt is not None else None
        subs = []
        for sg in sorted(g["subs"].values(), key=lambda x: (-x["amount_cents"], x["subcategory"])):
            subs.append({
                "subcategory": sg["subcategory"],
                "amount_cents": sg["amount_cents"],
                "count": sg["count"],
                "share_of_category_percent": round(sg["amount_cents"] * 100.0 / amt, 1) if amt > 0 else 0.0,
            })
        by_category.append({
            "category": cat_name,
            "amount_cents": amt,
            "count": cnt,
            "avg_cents": amt // cnt if cnt > 0 else 0,
            "share_percent": share,
            "prev_amount_cents": prev_amt,
            "delta_cents": delta,
            "change_percent": _pct_change(amt, prev_amt) if prev_amt is not None else None,
            "subcategories": subs,
            "budget": budget_by_cat.get(cat_name) if focus_kind == "expense" else None,
        })

    # Top merchants
    merch_groups = {}
    for r in breakdown_rows:
        m = (r.get("merchant") or "").strip()
        if not m:
            continue
        mg = merch_groups.setdefault(m, {"merchant": m, "amount_cents": 0, "count": 0, "cats": {}})
        mg["amount_cents"] += r["amount_cents"]
        mg["count"] += 1
        mg["cats"][r["category"]] = mg["cats"].get(r["category"], 0) + r["amount_cents"]
    top_merchants = []
    for mg in sorted(merch_groups.values(), key=lambda x: (-x["amount_cents"], -x["count"], x["merchant"]))[:top_n]:
        primary_cat = sorted(mg["cats"].items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        top_merchants.append({
            "merchant": mg["merchant"],
            "amount_cents": mg["amount_cents"],
            "count": mg["count"],
            "avg_cents": mg["amount_cents"] // mg["count"],
            "primary_category": primary_cat,
        })

    # Tag breakdown
    tag_groups = {}
    for r in breakdown_rows:
        for t in (r.get("tags") or []):
            tg = tag_groups.setdefault(t, {"tag": t, "amount_cents": 0, "count": 0})
            tg["amount_cents"] += r["amount_cents"]
            tg["count"] += 1
    by_tag = [
        {
            "tag": tg["tag"],
            "amount_cents": tg["amount_cents"],
            "count": tg["count"],
            "share_percent": round(tg["amount_cents"] * 100.0 / focus_total, 1) if focus_total > 0 else 0.0,
        }
        for tg in sorted(tag_groups.values(), key=lambda x: (-x["amount_cents"], -x["count"], x["tag"]))[:top_n]
    ]

    # Payment method breakdown
    pm_groups = {}
    for r in breakdown_rows:
        pm = (r.get("payment_method") or "").strip() or "未记录"
        pg = pm_groups.setdefault(pm, {"payment_method": pm, "amount_cents": 0, "count": 0})
        pg["amount_cents"] += r["amount_cents"]
        pg["count"] += 1
    by_payment_method = [
        {
            "payment_method": pg["payment_method"],
            "amount_cents": pg["amount_cents"],
            "count": pg["count"],
            "share_percent": round(pg["amount_cents"] * 100.0 / focus_total, 1) if focus_total > 0 else 0.0,
        }
        for pg in sorted(pm_groups.values(), key=lambda x: (-x["amount_cents"], x["payment_method"]))
        if not (len(pm_groups) == 1 and pg["payment_method"] == "未记录")
    ]

    # Trend series
    eff_granularity, trend = _build_trend(cur_all, s_iso, e_iso, trend_granularity)

    # Objective spending insights (expense-focused; omitted for income-only stats)
    if focus_kind == "expense":
        largest_expenses = [
            {
                "id": r["id"],
                "date": r["date"],
                "amount_cents": r["amount_cents"],
                "category": r["category"],
                "subcategory": r.get("subcategory", ""),
                "merchant": r.get("merchant", ""),
                "note": r.get("note", ""),
            }
            for r in sorted(cur_exp_rows, key=lambda x: (-x["amount_cents"], x["date"], x["id"]))[:5]
        ]

        # Frequent small expenses ("latte factor": >= 3 purchases, avg <= 50 yuan)
        small_groups = {}
        for r in cur_exp_rows:
            label = (r.get("merchant") or "").strip() or (
                f"{r['category']}/{r['subcategory']}" if r.get("subcategory") else r["category"]
            )
            sg = small_groups.setdefault(label, {"label": label, "amount_cents": 0, "count": 0})
            sg["amount_cents"] += r["amount_cents"]
            sg["count"] += 1
        frequent_small = []
        for sg in sorted(small_groups.values(), key=lambda x: (-x["amount_cents"], -x["count"], x["label"])):
            avg_c = sg["amount_cents"] // sg["count"]
            if sg["count"] >= 3 and avg_c <= 5000:
                frequent_small.append({
                    "label": sg["label"],
                    "count": sg["count"],
                    "amount_cents": sg["amount_cents"],
                    "avg_cents": avg_c,
                })
        frequent_small = frequent_small[:5]

        # Weekday vs Weekend comparison in O(1) calendar math (meaningful when period spans >= 5 days)
        weekday_vs_weekend = None
        if days_count >= 5 and cur_exp_rows:
            s_d = _parse_date(s_iso)
            full_weeks, rem_days = divmod(days_count, 7)
            wd_days = full_weeks * 5
            we_days = full_weeks * 2
            start_wd = s_d.weekday()
            for offset in range(rem_days):
                if (start_wd + offset) % 7 < 5:
                    wd_days += 1
                else:
                    we_days += 1
            wd_total = 0
            we_total = 0
            for r in cur_exp_rows:
                if _parse_date(r["date"]).weekday() < 5:
                    wd_total += r["amount_cents"]
                else:
                    we_total += r["amount_cents"]
            weekday_vs_weekend = {
                "weekday_days": wd_days,
                "weekday_total_cents": wd_total,
                "weekday_avg_cents": wd_total // wd_days if wd_days > 0 else 0,
                "weekend_days": we_days,
                "weekend_total_cents": we_total,
                "weekend_avg_cents": we_total // we_days if we_days > 0 else 0,
            }
    else:
        largest_expenses = []
        frequent_small = []
        weekday_vs_weekend = None

    # Category spikes (>= 30% increase AND >= 100 yuan delta vs comparison period)
    category_spikes = [
        {
            "category": c["category"],
            "amount_cents": c["amount_cents"],
            "prev_amount_cents": c["prev_amount_cents"],
            "delta_cents": c["delta_cents"],
            "change_percent": c["change_percent"],
        }
        for c in by_category
        if c["change_percent"] is not None
        and c["change_percent"] >= 30.0
        and (c["delta_cents"] or 0) >= 10000
    ][:5]

    category_budget_alerts = [
        b for b in category_budgets_list if b["status"] in ("warning", "exceeded")
    ]

    return {
        "initialized": True,
        "currency": "CNY",
        "amount_unit": "cent",
        "as_of": as_of,
        "kind": kind,
        "filters": {
            "category": category,
            "subcategory": subcategory,
            "merchant": merchant,
            "tag": tag,
            "payment_method": payment_method,
        },
        "period": pinfo,
        "summary": {
            "income_cents": inc_total,
            "expense_cents": exp_total,
            "net_cents": inc_total - exp_total,
            "entry_count": len(cur_all),
            "expense_count": len(cur_exp_rows),
            "income_count": len(cur_inc_rows),
            "active_spend_days": active_days,
            "zero_spend_days": zero_days,
            "avg_daily_expense_cents": avg_daily_exp,
            "avg_active_day_expense_cents": avg_active_exp,
            "avg_per_expense_cents": avg_per_exp,
            "needs_review_count": needs_review_count,
            "comparison": comparison,
        },
        "by_category": by_category,
        "top_merchants": top_merchants,
        "by_tag": by_tag,
        "by_payment_method": by_payment_method,
        "trend_granularity": eff_granularity,
        "trend": trend,
        "category_budgets": category_budgets_list,
        "insights": {
            "largest_expenses": largest_expenses,
            "frequent_small_expenses": frequent_small,
            "weekday_vs_weekend": weekday_vs_weekend,
            "category_spikes": category_spikes,
            "category_budget_alerts": category_budget_alerts,
        },
    }
