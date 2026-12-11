"""Reports for the local Youyu ledger. All amounts are CNY in integer cents."""

from calendar import monthrange
from datetime import date
import math

from youyu_classify import name_matches_plan_item
from youyu_stats import evaluate_category_budgets
from youyu_store import MAX_CENTS
from youyu_text import fmt_yuan


def _date(value):
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError("Expected a calendar date YYYY-MM-DD")


def _month_start(month):
    if not isinstance(month, str):
        raise ValueError("Expected a calendar month YYYY-MM")
    return _date(month + "-01")


def _shift_month(day, offset):
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    if not 1 <= year <= 9999:
        raise ValueError("Forecast month is outside the supported calendar")
    return date(year, month + 1, 1)


def _key(day):
    return day.isoformat()[:7]


def _round_half_away(value):
    if value >= 0:
        return int(math.floor(value + 0.5))
    return -int(math.floor(-value + 0.5))


def _net(rows):
    return sum(r["amount_cents"] if r["kind"] == "income" else -r["amount_cents"]
               for r in rows)


def _adj_net(adjustments):
    return sum(a["delta_cents"] for a in adjustments)


def _recorded(plan, transactions, last_day):
    return sorted((r for r in transactions
                   if plan["opening_date"] <= r["date"] <= last_day.isoformat()),
                  key=lambda r: (r["date"], r["id"]))


def _recorded_adjustments(plan, adjustments, last_day):
    return sorted((a for a in adjustments
                   if plan["opening_date"] <= a["date"] <= last_day.isoformat()),
                  key=lambda a: (a["date"], a["id"]))


def _balance_basis(plan, rows, through, adjustments=()):
    return {
        "opening_date": plan["opening_date"],
        "opening_balance_cents": plan["opening_balance_cents"],
        "through_date": through.isoformat(),
        "recorded_net_change_cents": _net(rows),
        "adjustment_net_change_cents": _adj_net(adjustments),
        "transaction_ids": [r["id"] for r in rows],
        "adjustment_ids": [a["id"] for a in adjustments],
    }


def _planned_income(plan, period):
    overrides = plan.get("monthly_income_overrides", {})
    if period in overrides:
        return overrides[period], "monthly_override"
    income = plan["monthly_income_cents"]
    return income, "monthly_default" if income is not None else "unknown"


def _flow(rows):
    groups = {"income": {}, "expense": {}}
    for row in rows:
        group = groups[row["kind"]].setdefault(row["category"], {
            "category": row["category"], "amount_cents": 0, "transaction_ids": [], "_subs": {},
        })
        group["amount_cents"] += row["amount_cents"]
        group["transaction_ids"].append(row["id"])
        sub = (row.get("subcategory") or "").strip()
        if sub:
            sg = group["_subs"].setdefault(sub, {"subcategory": sub, "amount_cents": 0, "count": 0})
            sg["amount_cents"] += row["amount_cents"]
            sg["count"] += 1
    categories = {}
    for kind, entries in groups.items():
        cat_list = []
        for g in sorted(entries.values(), key=lambda item: (-item["amount_cents"], item["category"])):
            subs = sorted(g["_subs"].values(), key=lambda x: (-x["amount_cents"], x["subcategory"]))
            cat_list.append({
                "category": g["category"],
                "amount_cents": g["amount_cents"],
                "transaction_ids": g["transaction_ids"],
                "subcategories": subs,
            })
        categories[kind] = cat_list
    income = sum(g["amount_cents"] for g in categories["income"])
    expense = sum(g["amount_cents"] for g in categories["expense"])
    return {
        "income_cents": income if rows else None,
        "expense_cents": expense if rows else None,
        "net_savings_cents": income - expense if rows else None,
        "categories": categories,
        "transaction_ids": [r["id"] for r in rows],
    }


_NON_SALARY_INCOME_KEYWORDS = (
    "退款",
    "退费",
    "报销",
    "返现",
    "aa",
    "兼职",
    "副业",
    "奖金",
    "分红",
    "理财",
    "利息",
    "红包",
    "礼金",
)


def _is_non_salary_income_category(category):
    norm = (category or "").strip().lower()
    return any(kw in norm for kw in _NON_SALARY_INCOME_KEYWORDS)


def _month_budget_and_bills(eff_plan, period_rows, month, closing_balance, *, is_mid_month_start, is_in_progress):
    paid_fixed_ids = set()
    paid_one_off_ids = set()
    salary_linked = False
    daily_spent_cents = 0
    regular_income_recorded_cents = 0

    for row in period_rows:
        linked = row.get("linked_plan_item", "") or ""
        if row["kind"] == "income":
            if linked.startswith("one_off:"):
                paid_one_off_ids.add(linked.split(":", 1)[1])
            elif linked == "income:salary":
                regular_income_recorded_cents += row["amount_cents"]
                salary_linked = True
            elif not _is_non_salary_income_category(row.get("category")):
                regular_income_recorded_cents += row["amount_cents"]
        else:
            if linked.startswith("fixed:"):
                paid_fixed_ids.add(linked.split(":", 1)[1])
            elif linked.startswith("one_off:"):
                paid_one_off_ids.add(linked.split(":", 1)[1])
            else:
                daily_spent_cents += row["amount_cents"]

    opening_rem = eff_plan.get("opening_month_remaining") if is_mid_month_start else None
    remainder_confirmed = (not is_mid_month_start) or (opening_rem is not None)

    if opening_rem is not None:
        candidate_fixed_ids = set(opening_rem.get("fixed_expense_ids", []))
        planned_fixed_items = [item for item in eff_plan["fixed_expenses"] if item["id"] in candidate_fixed_ids]
        daily_budget_total = opening_rem.get("daily_budget_cents")
        rem_income_base = opening_rem.get("income_cents")
        if rem_income_base is None:
            remaining_income_cents = None
        elif salary_linked:
            remaining_income_cents = 0
        else:
            remaining_income_cents = max(0, rem_income_base - regular_income_recorded_cents)
    else:
        planned_fixed_items = list(eff_plan["fixed_expenses"])
        daily_budget_total = eff_plan.get("daily_budget_cents")
        planned_inc, _ = _planned_income(eff_plan, month)
        if planned_inc is None:
            remaining_income_cents = None
        elif salary_linked:
            remaining_income_cents = 0
        else:
            remaining_income_cents = max(0, planned_inc - regular_income_recorded_cents)

    pending_fixed = [
        {"id": item["id"], "name": item["name"], "amount_cents": item["amount_cents"], "color": item["color"]}
        for item in planned_fixed_items
        if item["id"] not in paid_fixed_ids
    ]
    pending_fixed_cents = sum(item["amount_cents"] for item in pending_fixed)

    month_one_offs = [ev for ev in eff_plan.get("one_off_events", []) if ev["month"] == month]
    pending_one_offs = [ev for ev in month_one_offs if ev["id"] not in paid_one_off_ids]
    pending_one_off_net_cents = sum(
        ev["amount_cents"] if ev["kind"] == "income" else -ev["amount_cents"]
        for ev in pending_one_offs
    )

    if daily_budget_total is not None:
        daily_remaining_cents = daily_budget_total - daily_spent_cents
        daily_over_cents = max(0, -daily_remaining_cents)
    else:
        daily_remaining_cents = None
        daily_over_cents = None

    projected_fixed_only = None
    projected_with_daily = None
    if closing_balance is not None:
        if is_in_progress:
            inc_add = remaining_income_cents if remaining_income_cents is not None else 0
            projected_fixed_only = closing_balance + inc_add - pending_fixed_cents + pending_one_off_net_cents
            if daily_remaining_cents is not None:
                projected_with_daily = projected_fixed_only - max(0, daily_remaining_cents)
        else:
            projected_fixed_only = closing_balance
            projected_with_daily = closing_balance if daily_remaining_cents is not None else None

    return {
        "is_mid_month_start": is_mid_month_start,
        "remainder_confirmed": remainder_confirmed,
        "daily_budget_cents": daily_budget_total,
        "daily_spent_cents": daily_spent_cents,
        "daily_remaining_cents": daily_remaining_cents,
        "daily_over_cents": daily_over_cents,
        "paid_fixed_ids": sorted(paid_fixed_ids),
        "pending_fixed_expenses": pending_fixed,
        "pending_fixed_cents": pending_fixed_cents,
        "paid_one_off_ids": sorted(paid_one_off_ids),
        "pending_one_off_events": pending_one_offs,
        "pending_one_off_net_cents": pending_one_off_net_cents,
        "remaining_planned_income_cents": remaining_income_cents,
        "projected_month_end_fixed_only_cents": projected_fixed_only,
        "projected_month_end_with_daily_budget_cents": projected_with_daily,
    }


def monthly_report(plan, transactions, month, as_of, adjustments=(), month_plan_snapshot=None):
    """Review actually booked flows within the observed days of the selected month."""
    start = _month_start(month)
    end = start.replace(day=monthrange(start.year, start.month)[1])
    cutoff = _date(as_of)
    opening = _date(plan["opening_date"])
    first, last = max(start, opening), min(end, cutoff)
    if cutoff < start:
        status = "future"
    elif end < opening or cutoff < opening:
        status = "before_opening"
    elif first == start and last == end:
        status = "full_month"
    else:
        status = "partial_month"
    observable = first <= last
    records = _recorded(plan, transactions, last) if observable else []
    adj_records = _recorded_adjustments(plan, adjustments, last) if observable else []
    earlier = [r for r in records if r["date"] < first.isoformat()]
    earlier_adj = [a for a in adj_records if a["date"] < first.isoformat()]
    period_rows = [r for r in records if r["date"] >= first.isoformat()]
    period_adj = [a for a in adj_records if a["date"] >= first.isoformat()]
    actual = _flow(period_rows)
    opening_bal = plan["opening_balance_cents"] + _net(earlier) + _adj_net(earlier_adj) if observable else None
    closing_bal = plan["opening_balance_cents"] + _net(records) + _adj_net(adj_records) if observable else None
    actual.update({
        "opening_balance_cents": opening_bal,
        "closing_balance_cents": closing_bal,
        "balance_adjustments": period_adj,
        "balance_basis": _balance_basis(plan, records, last, adj_records) if observable else None,
    })

    eff_plan = month_plan_snapshot["plan"] if month_plan_snapshot else plan
    planned_basis = "month_plan_snapshot" if month_plan_snapshot else "current_plan_for_full_month"
    planned = None
    if end >= opening:
        income, source = _planned_income(eff_plan, month)
        fixed = sum(item["amount_cents"] for item in eff_plan["fixed_expenses"])
        month_events = [ev for ev in eff_plan.get("one_off_events", []) if ev["month"] == month]
        one_off_net = sum(ev["amount_cents"] if ev["kind"] == "income" else -ev["amount_cents"] for ev in month_events)
        planned = {
            "basis": planned_basis,
            "income_cents": income,
            "income_source": source,
            "fixed_expenses_cents": fixed,
            "daily_budget_cents": eff_plan.get("daily_budget_cents"),
            "one_off_events": month_events,
            "one_off_net_cents": one_off_net,
            "net_savings_cents": income - fixed + one_off_net if income is not None else None,
        }

    is_mid_month_start = (month == plan["opening_date"][:7] and opening.day > 1)
    budget_status = None
    category_budgets = []
    if observable:
        budget_status = _month_budget_and_bills(
            eff_plan,
            period_rows,
            month,
            closing_bal,
            is_mid_month_start=is_mid_month_start,
            is_in_progress=(last < end),
        )
        category_budgets = evaluate_category_budgets(eff_plan.get("category_budgets") or {}, period_rows)

    change = None
    if status == "full_month" and period_rows and opening < start:
        previous = _shift_month(start, -1)
        if opening <= previous:
            previous_rows = [r for r in earlier if r["date"] >= previous.isoformat()]
            if previous_rows:
                old = _flow(previous_rows)
                change = {
                    "comparison_month": _key(previous),
                    "basis": "recorded_flows_only",
                    "previous_transaction_ids": old["transaction_ids"],
                    "income_delta_cents": actual["income_cents"] - old["income_cents"],
                    "expense_delta_cents": actual["expense_cents"] - old["expense_cents"],
                    "net_savings_delta_cents": actual["net_savings_cents"] - old["net_savings_cents"],
                }

    return {
        "month": month, "as_of": as_of, "currency": "CNY", "amount_unit": "cent",
        "coverage": {
            "status": status, "first_day": first.isoformat() if observable else None,
            "last_day": last.isoformat() if observable else None,
            "is_mid_month_start": is_mid_month_start,
            "entry_count": len(period_rows),
            "adjustment_count": len(period_adj),
            "record_status": "unavailable" if not observable else "recorded" if period_rows else "no_entries",
            "completeness_verified": False,
        },
        "actual": actual,
        "planned": planned,
        "budget_and_bills": budget_status,
        "category_budgets": category_budgets,
        "month_over_month": change,
    }


def simulate(
    plan,
    transactions,
    as_of,
    price_cents,
    monthly_extra_cents,
    horizon_months=12,
    adjustments=(),
    annual_return_percent=None,
    include_daily_budget=False,
    goal_deadline_month=None,
):
    """Forecast baseline, once-only, and monthly recurring purchases from booked cash."""
    if type(horizon_months) is not int or not 1 <= horizon_months <= 120:
        raise ValueError("horizon_months must be an integer from 1 to 120")
    for name, value in (("price_cents", price_cents), ("monthly_extra_cents", monthly_extra_cents)):
        if type(value) is not int or not 0 <= value <= MAX_CENTS:
            raise ValueError(name + " must be a nonnegative integer amount in cents")
    if monthly_extra_cents < price_cents:
        raise ValueError("monthly_extra_cents includes the first purchase and must be at least price_cents")
    if not isinstance(include_daily_budget, bool):
        raise ValueError("include_daily_budget must be a boolean")

    eff_return = plan.get("annual_return_percent") if annual_return_percent is None else annual_return_percent
    if eff_return is not None:
        if isinstance(eff_return, bool) or not isinstance(eff_return, (int, float)):
            raise ValueError("annual_return_percent must be a finite number greater than -100")
        if not math.isfinite(eff_return) or eff_return <= -100 or eff_return > 10000:
            raise ValueError("annual_return_percent must be greater than -100 and at most 10000")
        eff_return = float(eff_return)

    cutoff = _date(as_of)
    if cutoff < _date(plan["opening_date"]):
        raise ValueError("as_of precedes the ledger opening date")

    eff_deadline = plan.get("goal_deadline_month") if goal_deadline_month is None else goal_deadline_month
    deadline_offset = None
    if eff_deadline is not None:
        dl_date = _month_start(eff_deadline)
        deadline_offset = (dl_date.year - cutoff.year) * 12 + (dl_date.month - cutoff.month)

    rows = _recorded(plan, transactions, cutoff)
    adj_rows = _recorded_adjustments(plan, adjustments, cutoff)
    balance_basis = _balance_basis(plan, rows, cutoff, adj_rows)
    opening = (
        plan["opening_balance_cents"]
        + balance_basis["recorded_net_change_cents"]
        + balance_basis["adjustment_net_change_cents"]
    )
    goal = plan["goal_cents"]
    fixed = sum(item["amount_cents"] for item in plan["fixed_expenses"])
    daily_budget = (plan.get("daily_budget_cents") or 0) if include_daily_budget else 0

    events_by_month = {}
    for ev in plan.get("one_off_events", []):
        events_by_month.setdefault(ev["month"], []).append(ev)

    names = ("baseline", "once", "recurring")
    hit = {name: 0 if goal is not None and opening >= goal else None for name in names}
    fell_below = {name: None for name in names}
    first_deficit = {name: 0 if opening < 0 else None for name in names}
    min_balance = {name: opening for name in names}

    monthly_rate = ((1.0 + eff_return / 100.0) ** (1.0 / 12.0) - 1.0) if eff_return is not None else None
    ret_bal = {name: opening for name in names} if eff_return is not None else None
    ret_total_gain = {name: 0 for name in names} if eff_return is not None else None
    ret_end = None

    bal = {name: opening for name in names}
    months = []
    floor_data = {
        floor: {
            "monthly_cents": floor,
            "annual_new_savings_cents": floor * 12,
            "year_end_balance_cents": opening + floor * 12,
            "shortfall_months": [],
            "unknown_income_months": [],
        }
        for floor in plan["minimum_savings_cents"]
    }

    first_unknown = None
    deadline_baseline_bal = opening if deadline_offset is not None and deadline_offset <= 0 else None
    required_months = max(
        horizon_months,
        12 if floor_data else 0,
        deadline_offset if (deadline_offset is not None and 1 <= deadline_offset <= 120) else 0,
    )

    for i in range(1, 121):
        period = _key(_shift_month(cutoff, i))
        income, source = _planned_income(plan, period)
        month_events = events_by_month.get(period, [])
        one_off_net = sum(
            ev["amount_cents"] if ev["kind"] == "income" else -ev["amount_cents"]
            for ev in month_events
        )
        base_regular_net = None if income is None else income - fixed - daily_budget
        net = None if base_regular_net is None else base_regular_net + one_off_net
        if income is None and first_unknown is None:
            first_unknown = period

        deltas = {
            "baseline": net,
            "once": None if net is None else net - (price_cents if i == 1 else 0),
            "recurring": None if net is None else net - monthly_extra_cents,
        }
        for name in names:
            if bal[name] is None or deltas[name] is None:
                bal[name] = None
            else:
                bal[name] = bal[name] + deltas[name]

        ret_gains_this_month = None
        ret_balances_this_month = None
        if eff_return is not None:
            ret_gains_this_month = {}
            ret_balances_this_month = {}
            for name in names:
                if ret_bal[name] is None or deltas[name] is None:
                    ret_bal[name] = None
                    ret_gains_this_month[name] = None
                    ret_balances_this_month[name] = None
                    if i <= horizon_months:
                        ret_total_gain[name] = None
                else:
                    gain = _round_half_away(max(ret_bal[name], 0) * monthly_rate)
                    ret_bal[name] = ret_bal[name] + gain + deltas[name]
                    ret_gains_this_month[name] = gain
                    ret_balances_this_month[name] = ret_bal[name]
                    if i <= horizon_months and ret_total_gain[name] is not None:
                        ret_total_gain[name] += gain

        if deadline_offset == i:
            deadline_baseline_bal = bal["baseline"]

        for name in names:
            cur = bal[name]
            if cur is None:
                continue
            if i <= horizon_months:
                if cur < min_balance[name]:
                    min_balance[name] = cur
                if first_deficit[name] is None and cur < 0:
                    first_deficit[name] = i
            if goal is not None:
                if hit[name] is None and cur >= goal:
                    hit[name] = i
                elif i <= horizon_months and hit[name] is not None and fell_below[name] is None and cur < goal:
                    fell_below[name] = i

        if i <= horizon_months:
            entry = {
                "month": period,
                "income_cents": income,
                "income_source": source,
                "fixed_expenses_cents": fixed,
                "daily_budget_cents": daily_budget if include_daily_budget else 0,
                "one_off_events": month_events,
                "one_off_net_cents": one_off_net,
                "baseline_net_savings_cents": net,
                "balances_cents": dict(bal),
            }
            if eff_return is not None:
                entry["return_gain_cents"] = ret_gains_this_month
                entry["return_balances_cents"] = ret_balances_this_month
            months.append(entry)
            if i == horizon_months and eff_return is not None:
                ret_end = dict(ret_balances_this_month)

        if i <= 12:
            # Minimum savings feasibility compares monthly take-home minus fixed costs (per spec §4).
            floor_net = None if income is None else income - fixed
            for floor, detail in floor_data.items():
                if floor_net is None:
                    detail["unknown_income_months"].append(period)
                elif floor_net < floor:
                    detail["shortfall_months"].append({"month": period, "gap_cents": floor - floor_net})

        if i >= required_months and (
            goal is None or all(m is not None for m in hit.values()) or bal["baseline"] is None
        ):
            break

    last = months[-1]["balances_cents"]
    less_saved = {
        "baseline": 0,
        "once": price_cents,
        "recurring": monthly_extra_cents * horizon_months,
    }
    scenarios = {}
    for name in names:
        first = hit[name]
        if goal is None:
            goal_status = "no_goal"
        elif first == 0:
            goal_status = "already_met"
        elif first is not None:
            goal_status = "met"
        elif first_unknown is not None:
            goal_status = "unknown_income"
        else:
            goal_status = "not_within_120_months"
        deficit_m = first_deficit[name]
        fall_m = fell_below[name]
        scenarios[name] = {
            "end_balance_cents": last[name],
            "new_savings_cents": last[name] - opening if last[name] is not None else None,
            "less_saved_cents": less_saved[name],
            "first_goal_month": first,
            "first_goal_period": _key(_shift_month(cutoff, first)) if first is not None else None,
            "delay_months": first - hit["baseline"] if (first is not None and hit["baseline"] is not None) else None,
            "goal_status": goal_status,
            "fell_below_goal_month": fall_m,
            "fell_below_goal_period": _key(_shift_month(cutoff, fall_m)) if fall_m is not None else None,
            "first_deficit_month": deficit_m,
            "first_deficit_period": _key(_shift_month(cutoff, deficit_m)) if deficit_m is not None else None,
            "min_balance_cents": min_balance[name],
        }

    goal_deadline = None
    if goal is not None and eff_deadline is not None:
        if deadline_offset <= 0:
            gap = max(0, goal - opening)
            goal_deadline = {
                "deadline_month": eff_deadline,
                "remaining_months": 0,
                "baseline_balance_at_deadline_cents": opening,
                "gap_cents": gap,
                "extra_monthly_needed_cents": None,
                "status": "already_met" if gap == 0 else "at_or_past_deadline",
            }
        elif deadline_offset > 120:
            goal_deadline = {
                "deadline_month": eff_deadline,
                "remaining_months": deadline_offset,
                "baseline_balance_at_deadline_cents": None,
                "gap_cents": None,
                "extra_monthly_needed_cents": None,
                "status": "beyond_120_months",
            }
        elif deadline_baseline_bal is None:
            goal_deadline = {
                "deadline_month": eff_deadline,
                "remaining_months": deadline_offset,
                "baseline_balance_at_deadline_cents": None,
                "gap_cents": None,
                "extra_monthly_needed_cents": None,
                "status": "unknown_income",
            }
        else:
            gap = max(0, goal - deadline_baseline_bal)
            extra = (gap + deadline_offset - 1) // deadline_offset if gap > 0 else 0
            goal_deadline = {
                "deadline_month": eff_deadline,
                "remaining_months": deadline_offset,
                "baseline_balance_at_deadline_cents": deadline_baseline_bal,
                "gap_cents": gap,
                "extra_monthly_needed_cents": extra,
                "status": "on_track" if gap == 0 else "shortfall",
            }

    return_scenario = None
    if eff_return is not None and ret_end is not None:
        return_scenario = {
            "annual_return_percent": eff_return,
            "monthly_rate": monthly_rate,
            "end_balances_cents": ret_end,
            "delta_vs_baseline_end_cents": {
                name: (ret_end[name] - last[name]) if (ret_end[name] is not None and last[name] is not None) else None
                for name in names
            },
            "total_return_cents": ret_total_gain,
        }

    return {
        "as_of": as_of, "currency": "CNY", "amount_unit": "cent",
        "start_balance_cents": opening, "balance_basis": balance_basis,
        "start_month": months[0]["month"], "horizon_months": horizon_months,
        "months": months, "scenarios": scenarios,
        "goal_deadline": goal_deadline,
        "return_scenario": return_scenario,
        "fixed_expense_impact": [
            {"id": item["id"], "name": item["name"], "monthly_cents": item["amount_cents"],
             "period_deduction_cents": item["amount_cents"] * horizon_months}
            for item in plan["fixed_expenses"]
        ],
        "minimum_savings": [
            {
                **floor_data[floor],
                "shortfall_months": [dict(m) for m in floor_data[floor]["shortfall_months"]],
                "unknown_income_months": list(floor_data[floor]["unknown_income_months"]),
            }
            for floor in plan["minimum_savings_cents"]
        ],
        "assumptions": {
            "first_month": "next_full_calendar_month",
            "unbooked_remainder_of_as_of_month": "excluded",
            "income": "net_after_tax",
            "annual_return_percent": 0 if eff_return is None else eff_return,
            "baseline_expenses": "fixed_plus_daily_budget" if include_daily_budget else "fixed_only",
            "price_cents": price_cents,
            "monthly_extra_cents": monthly_extra_cents,
            "goal_cents": goal,
            "goal_deadline_month": eff_deadline,
            "goal_search_limit_months": 120,
            "first_unknown_income_month_checked": first_unknown,
        },
    }


def _day_summary(rows, target_date):
    day_rows = [r for r in rows if r["date"] == target_date]
    income_rows = [r for r in day_rows if r["kind"] == "income"]
    expense_rows = [r for r in day_rows if r["kind"] == "expense"]
    income = sum(r["amount_cents"] for r in income_rows)
    expense = sum(r["amount_cents"] for r in expense_rows)
    return {
        "date": target_date,
        "income_cents": income,
        "expense_cents": expense,
        "net_cents": income - expense,
        "entry_count": len(day_rows),
        "income_count": len(income_rows),
        "expense_count": len(expense_rows),
        "transaction_ids": [r["id"] for r in day_rows],
    }


def uninitialized_status(as_of, db_path=None):
    """Return a structured cold-start status when no plan has been initialized yet."""
    _date(as_of)
    return {
        "initialized": False,
        "as_of": as_of,
        "month": as_of[:7],
        "currency": "CNY",
        "amount_unit": "cent",
        "db_path": str(db_path) if db_path is not None else None,
        "required_setup_fields": [
            {"field": "opening_date", "label": "起算日期", "example": as_of},
            {"field": "opening_balance_cents", "label": "当前存款余额（元转分）", "example": 1200000},
            {"field": "monthly_income_cents", "label": "预计税后月收入（可填 null）", "example": 800000},
            {"field": "fixed_expenses", "label": "每月固定开支（房租/保险等，可为空列表）", "example": []},
            {"field": "daily_budget_cents", "label": "可选：每月日常消费预算（不含固定开支）", "example": 200000},
            {"field": "goal_cents", "label": "可选：攒钱目标金额", "example": 5000000},
        ],
    }


def ledger_status(
    plan,
    transactions,
    as_of,
    adjustments=(),
    month_plan_snapshot=None,
    *,
    plan_revision=None,
    recent_limit=5,
    category_limit=5,
):
    """Build a single-call structured ledger dashboard for text-first and agent workflows."""
    cutoff = _date(as_of)
    month = as_of[:7]
    rep = monthly_report(
        plan,
        transactions,
        month,
        as_of,
        adjustments=adjustments,
        month_plan_snapshot=month_plan_snapshot,
    )
    observable_rows = _recorded(plan, transactions, cutoff)
    today_summary = _day_summary(observable_rows, as_of)

    actual = rep["actual"]
    cov = rep["coverage"]
    bb = rep["budget_and_bills"]
    cur_bal = actual["closing_balance_cents"]

    month_expense = actual["expense_cents"] or 0
    month_income = actual["income_cents"] or 0
    month_net = actual["net_savings_cents"] or 0
    top_expense_cats = []
    for item in actual["categories"]["expense"][:category_limit]:
        share = round(item["amount_cents"] * 100.0 / month_expense, 1) if month_expense > 0 else 0.0
        top_expense_cats.append({
            "category": item["category"],
            "amount_cents": item["amount_cents"],
            "count": len(item["transaction_ids"]),
            "share_percent": share,
        })

    month_days = monthrange(cutoff.year, cutoff.month)[1]
    days_remaining = max(1, month_days - cutoff.day + 1)

    budget_info = None
    pending_bills = None
    if bb is not None:
        daily_budget = bb["daily_budget_cents"]
        daily_spent = bb["daily_spent_cents"]
        daily_rem = bb["daily_remaining_cents"]
        daily_over = bb["daily_over_cents"]
        if daily_budget is not None and daily_budget > 0:
            usage_pct = round(daily_spent * 100.0 / daily_budget, 1)
        elif daily_budget == 0:
            usage_pct = 100.0 if daily_spent > 0 else 0.0
        else:
            usage_pct = None
        if daily_rem is None:
            daily_allowance = None
        elif daily_rem <= 0:
            daily_allowance = 0
        else:
            daily_allowance = daily_rem // days_remaining
        budget_info = {
            "daily_budget_cents": daily_budget,
            "daily_spent_cents": daily_spent,
            "daily_remaining_cents": daily_rem,
            "daily_over_cents": daily_over,
            "usage_percent": usage_pct,
            "days_remaining_in_month": days_remaining,
            "daily_allowance_cents": daily_allowance,
            "is_mid_month_start": bb["is_mid_month_start"],
            "remainder_confirmed": bb["remainder_confirmed"],
        }
        pending_bills = {
            "fixed_count": len(bb["pending_fixed_expenses"]),
            "fixed_total_cents": bb["pending_fixed_cents"],
            "fixed_items": bb["pending_fixed_expenses"],
            "one_off_count": len(bb["pending_one_off_events"]),
            "one_off_net_cents": bb["pending_one_off_net_cents"],
            "one_off_items": bb["pending_one_off_events"],
            "remaining_planned_income_cents": bb["remaining_planned_income_cents"],
        }

    goal_cents = plan.get("goal_cents")
    goal_info = None
    if goal_cents is not None:
        if cur_bal is None:
            rem_goal = None
            pct = None
            achieved = False
        else:
            rem_goal = max(0, goal_cents - cur_bal)
            if goal_cents == 0:
                pct = 100.0 if cur_bal >= 0 else 0.0
            else:
                pct = round(max(0.0, cur_bal * 100.0 / goal_cents), 1)
            achieved = cur_bal >= goal_cents
        goal_info = {
            "goal_cents": goal_cents,
            "goal_deadline_month": plan.get("goal_deadline_month"),
            "current_balance_cents": cur_bal,
            "remaining_cents": rem_goal,
            "progress_percent": pct,
            "achieved": achieved,
        }

    known_expense_cats = sorted({r["category"] for r in transactions if r["kind"] == "expense"})
    known_income_cats = sorted({r["category"] for r in transactions if r["kind"] == "income"})

    recent = sorted(observable_rows, key=lambda r: (r["date"], r["id"]), reverse=True)[:recent_limit]
    plan_mode = plan.get("plan_mode", "full")
    balance_tracked = plan_mode != "bookkeeping_only"
    needs_review_count = sum(1 for r in observable_rows if r.get("needs_review"))
    cat_budgets = rep.get("category_budgets") or []

    alerts = []
    if cov["status"] == "before_opening":
        alerts.append({
            "code": "before_opening_date",
            "level": "info",
            "message": f"统计日期 {as_of} 早于账本起算日 {plan['opening_date']}，暂无可统计余额。",
        })
    if balance_tracked and cur_bal is not None and cur_bal < 0:
        alerts.append({
            "code": "negative_balance",
            "level": "warning",
            "message": "当前账面余额为负，请留意现金流缺口或核对银行卡余额。",
        })
    if budget_info is not None:
        if (budget_info["daily_over_cents"] or 0) > 0:
            alerts.append({
                "code": "daily_budget_exceeded",
                "level": "warning",
                "message": "本月日常消费预算已超支。",
            })
        elif budget_info["usage_percent"] is not None and budget_info["usage_percent"] >= 80.0:
            alerts.append({
                "code": "daily_budget_high",
                "level": "info",
                "message": f"本月日常预算已使用 {budget_info['usage_percent']:.1f}%。",
            })
        if balance_tracked and budget_info["is_mid_month_start"] and not budget_info["remainder_confirmed"]:
            alerts.append({
                "code": "mid_month_unconfirmed",
                "level": "info",
                "message": "本月为月中建账且尚未确认本月剩余收支余量，月末预计仅供参考。",
            })
    for cb in cat_budgets:
        if cb["status"] == "exceeded":
            alerts.append({
                "code": "category_budget_exceeded",
                "level": "warning",
                "category": cb["category"],
                "message": f"本月「{cb['category']}」分类预算已超支（已花 {fmt_yuan(cb['spent_cents'])} / {fmt_yuan(cb['budget_cents'])}）。",
            })
        elif cb["status"] == "warning":
            alerts.append({
                "code": "category_budget_high",
                "level": "info",
                "category": cb["category"],
                "message": f"本月「{cb['category']}」分类预算已使用 {cb['usage_percent']:.1f}%。",
            })
    if needs_review_count > 0:
        alerts.append({
            "code": "pending_review_entries",
            "level": "info",
            "count": needs_review_count,
            "message": f"当前有 {needs_review_count} 笔待复核分类的流水，可随时说“查看待复核账单”一键确认。",
        })

    return {
        "initialized": True,
        "as_of": as_of,
        "month": month,
        "currency": "CNY",
        "amount_unit": "cent",
        "plan_revision": plan_revision,
        "plan_mode": plan_mode,
        "needs_review_count": needs_review_count,
        "balance": {
            "balance_tracked": balance_tracked,
            "current_balance_cents": cur_bal,
            "opening_date": plan["opening_date"],
            "opening_balance_cents": plan["opening_balance_cents"],
            "projected_month_end_fixed_only_cents": bb["projected_month_end_fixed_only_cents"] if bb else None,
            "projected_month_end_with_daily_budget_cents": (
                bb["projected_month_end_with_daily_budget_cents"] if bb else None
            ),
        },
        "today": today_summary,
        "month_summary": {
            "month": month,
            "coverage_status": cov["status"],
            "record_status": cov["record_status"],
            "first_day": cov["first_day"],
            "last_day": cov["last_day"],
            "income_cents": month_income,
            "expense_cents": month_expense,
            "net_savings_cents": month_net,
            "entry_count": cov["entry_count"],
            "adjustment_count": cov["adjustment_count"],
            "top_expense_categories": top_expense_cats,
        },
        "budget": budget_info,
        "category_budgets": cat_budgets,
        "pending_bills": pending_bills,
        "goal": goal_info,
        "known_categories": {
            "expense": known_expense_cats,
            "income": known_income_cats,
        },
        "recent_entries": recent,
        "alerts": alerts,
    }


def _tx_hints(tx, all_rows, plan, month_report, *, idempotent_replay=False, dup_index=None):
    hints = []
    if idempotent_replay:
        hints.append({
            "code": "idempotent_replay",
            "level": "info",
            "transaction_id": tx["id"],
            "message": f"流水 {tx['id']} 已存在且内容一致，本次为幂等重试，未重复入账。",
        })
        return hints

    tx_merchant_low = (tx.get("merchant") or "").strip().lower()
    candidates = dup_index.get((tx["date"], tx["kind"], tx["amount_cents"]), ()) if dup_index is not None else all_rows
    dups = [
        r["id"]
        for r in candidates
        if r["id"] != tx["id"]
        and r["date"] == tx["date"]
        and r["kind"] == tx["kind"]
        and r["amount_cents"] == tx["amount_cents"]
        and (
            r["category"] == tx["category"]
            or (tx_merchant_low and (r.get("merchant") or "").strip().lower() == tx_merchant_low)
        )
    ]
    if dups:
        hints.append({
            "code": "possible_duplicate",
            "level": "warning",
            "transaction_id": tx["id"],
            "existing_ids": dups,
            "message": f"同日同金额同分类已有流水（{', '.join(dups)}），如属重复记账可撤回 {tx['id']}。",
        })

    if tx.get("needs_review"):
        hints.append({
            "code": "needs_review",
            "level": "info",
            "transaction_id": tx["id"],
            "message": f"该笔流水暂归类为「{tx['category']}」并标记待复核，直接告诉用途或目标分类即可更正并记住规则。",
        })

    if tx["kind"] == "expense" and month_report:
        for cb in month_report.get("category_budgets") or []:
            if cb["category"] == tx["category"]:
                if cb["status"] == "exceeded":
                    hints.append({
                        "code": "category_budget_exceeded",
                        "level": "warning",
                        "transaction_id": tx["id"],
                        "category": cb["category"],
                        "message": (
                            f"本月「{cb['category']}」已花 {fmt_yuan(cb['spent_cents'])}，"
                            f"超出分类预算 {fmt_yuan(cb['budget_cents'])}（超支 {fmt_yuan(cb['over_cents'])}）。"
                        ),
                    })
                elif cb["status"] == "warning":
                    hints.append({
                        "code": "category_budget_high",
                        "level": "info",
                        "transaction_id": tx["id"],
                        "category": cb["category"],
                        "message": (
                            f"本月「{cb['category']}」分类预算已使用 {cb['usage_percent']:.1f}%"
                            f"（剩余 {fmt_yuan(cb['remaining_cents'])}）。"
                        ),
                    })
                break

    if not tx.get("linked_plan_item"):
        bb = month_report.get("budget_and_bills") if month_report else None
        if bb is not None:
            if tx["kind"] == "expense":
                for item in bb["pending_fixed_expenses"]:
                    if item["amount_cents"] == tx["amount_cents"] or name_matches_plan_item(
                        item["name"], tx["category"], tx.get("merchant", ""), tx.get("note", "")
                    ):
                        hints.append({
                            "code": "possible_fixed_bill_match",
                            "level": "info",
                            "transaction_id": tx["id"],
                            "suggested_link": f"fixed:{item['id']}",
                            "plan_item_name": item["name"],
                            "message": (
                                f"该笔支出疑似对应本月待付固定账单「{item['name']}」，"
                                f"如需核销以避免重复扣减预算，可更正并关联 linked_plan_item=\"fixed:{item['id']}\"。"
                            ),
                        })
                        break
            for ev in bb["pending_one_off_events"]:
                if ev["kind"] == tx["kind"] and (
                    ev["amount_cents"] == tx["amount_cents"]
                    or name_matches_plan_item(ev["name"], tx["category"], tx.get("merchant", ""), tx.get("note", ""))
                ):
                    hints.append({
                        "code": "possible_one_off_match",
                        "level": "info",
                        "transaction_id": tx["id"],
                        "suggested_link": f"one_off:{ev['id']}",
                        "plan_item_name": ev["name"],
                        "message": (
                            f"该笔流水疑似对应本月计划单次款项「{ev['name']}」，"
                            f"如需核销可关联 linked_plan_item=\"one_off:{ev['id']}\"。"
                        ),
                    })
                    break
    return hints


def build_action_receipt(
    action,
    plan,
    transactions,
    adjustments,
    as_of,
    *,
    target_tx=None,
    target_tx_items=None,
    target_adjustment=None,
    plan_revision=None,
    month_plan_snapshot=None,
    snapshot_resolver=None,
    idempotent_replay=False,
    changed_fields=None,
    learned_rule=None,
    auto_initialized_plan=False,
):
    """Build a post-write receipt combining current ledger status, backdate context, and safety hints."""
    status = ledger_status(
        plan,
        transactions,
        as_of,
        adjustments=adjustments,
        month_plan_snapshot=month_plan_snapshot,
        plan_revision=plan_revision,
        recent_limit=5,
        category_limit=5,
    )

    hints = []
    entry_day_summary = None
    entry_month_summary = None
    category_month_summaries = []

    tx_list = []
    if target_tx is not None:
        tx_list = [{"transaction": target_tx, "idempotent_replay": idempotent_replay}]
    elif target_tx_items is not None:
        tx_list = list(target_tx_items)

    def _get_month_report(tx_month, cutoff_date):
        if tx_month not in month_reports_cache:
            snap = snapshot_resolver(tx_month) if snapshot_resolver is not None else (
                month_plan_snapshot if tx_month == as_of[:7] else None
            )
            month_reports_cache[tx_month] = monthly_report(
                plan,
                transactions,
                tx_month,
                cutoff_date,
                adjustments=adjustments,
                month_plan_snapshot=snap,
            )
        return month_reports_cache[tx_month]

    month_reports_cache = {}
    dup_index = {}
    if action in ("record", "record_batch", "smart_record", "correct") and tx_list:
        for r in transactions:
            dup_index.setdefault((r["date"], r["kind"], r["amount_cents"]), []).append(r)
    seen_cat_months = set()
    seen_budget_hints = set()
    for item in tx_list:
        tx = item["transaction"]
        tx_month = tx["date"][:7]
        mrep = _get_month_report(tx_month, max(as_of, tx["date"]))
        if action in ("record", "record_batch", "smart_record", "correct"):
            for h in _tx_hints(
                tx,
                transactions,
                plan,
                mrep,
                idempotent_replay=item["idempotent_replay"],
                dup_index=dup_index,
            ):
                if h["code"] in ("category_budget_exceeded", "category_budget_high"):
                    bkey = (h["code"], h.get("category"), tx_month)
                    if bkey in seen_budget_hints:
                        continue
                    seen_budget_hints.add(bkey)
                hints.append(h)
            cat_key = (tx_month, tx["kind"], tx["category"])
            if cat_key not in seen_cat_months:
                seen_cat_months.add(cat_key)
                cat_match = next(
                    (c for c in mrep["actual"]["categories"][tx["kind"]] if c["category"] == tx["category"]),
                    None,
                )
                cb_match = (
                    next((cb for cb in (mrep.get("category_budgets") or []) if cb["category"] == tx["category"]), None)
                    if tx["kind"] == "expense"
                    else None
                )
                if cat_match is not None:
                    category_month_summaries.append({
                        "month": tx_month,
                        "kind": tx["kind"],
                        "category": tx["category"],
                        "amount_cents": cat_match["amount_cents"],
                        "count": len(cat_match["transaction_ids"]),
                        "budget": cb_match,
                    })

    if action == "reconcile" and idempotent_replay and target_adjustment is not None:
        hints.append({
            "code": "idempotent_replay",
            "level": "info",
            "adjustment_id": target_adjustment["id"],
            "message": f"余额核对记录 {target_adjustment['id']} 已存在且内容一致，未重复调整。",
        })

    if auto_initialized_plan:
        hints.append({
            "code": "auto_initialized_bookkeeping_ledger",
            "level": "info",
            "message": "已自动开启「智能记账模式」本地账本，随时补充存款/月薪即可联动余额与买前试算。",
        })

    if target_tx is not None and target_tx["date"] != as_of:
        obs_for_entry = _recorded(plan, transactions, _date(max(as_of, target_tx["date"])))
        entry_day_summary = _day_summary(obs_for_entry, target_tx["date"])
        tx_month = target_tx["date"][:7]
        if tx_month != as_of[:7]:
            mrep = _get_month_report(tx_month, max(as_of, target_tx["date"]))
            entry_month_summary = {
                "month": tx_month,
                "income_cents": mrep["actual"]["income_cents"] or 0,
                "expense_cents": mrep["actual"]["expense_cents"] or 0,
                "net_savings_cents": mrep["actual"]["net_savings_cents"] or 0,
                "entry_count": mrep["coverage"]["entry_count"],
            }
    elif target_tx_items:
        unique_dates = sorted({it["transaction"]["date"] for it in target_tx_items})
        unique_months = sorted({d[:7] for d in unique_dates})
        max_date = max(as_of, unique_dates[-1])
        if len(unique_dates) == 1 and unique_dates[0] != as_of:
            obs_for_entry = _recorded(plan, transactions, _date(max_date))
            entry_day_summary = _day_summary(obs_for_entry, unique_dates[0])
        if len(unique_months) == 1 and unique_months[0] != as_of[:7]:
            mrep = _get_month_report(unique_months[0], max_date)
            entry_month_summary = {
                "month": unique_months[0],
                "income_cents": mrep["actual"]["income_cents"] or 0,
                "expense_cents": mrep["actual"]["expense_cents"] or 0,
                "net_savings_cents": mrep["actual"]["net_savings_cents"] or 0,
                "entry_count": mrep["coverage"]["entry_count"],
            }

    return {
        "action": action,
        "as_of": as_of,
        "idempotent_replay": idempotent_replay,
        "changed_fields": changed_fields,
        "learned_rule": learned_rule,
        "auto_initialized_plan": auto_initialized_plan,
        "status": status,
        "entry_day_summary": entry_day_summary,
        "entry_month_summary": entry_month_summary,
        "category_month_summaries": category_month_summaries,
        "hints": hints,
    }
