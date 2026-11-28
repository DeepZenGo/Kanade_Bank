"""Pure-function text and Markdown renderers for zero-UI Youyu workflows.

This module performs no database or filesystem I/O. It formats structured ledger
objects (status, post-write receipts, monthly reports, and purchase simulations)
into consistent, human-readable Chinese summaries suitable for chat apps and CLIs.
"""


def fmt_yuan(cents, *, signed=False):
    """Format integer fen as exact CNY yuan string using integer arithmetic."""
    if cents is None:
        return "未知"
    neg = cents < 0
    yuan, fen = divmod(abs(cents), 100)
    sign = "-" if neg else ("+" if signed and cents > 0 else "")
    return f"{sign}¥{yuan:,}.{fen:02d}"


def progress_bar(percent, width=10):
    """Render a compact unicode progress bar."""
    if percent is None:
        return "—"
    clamped = max(0.0, min(100.0, float(percent)))
    filled = int(round(clamped / 100.0 * width))
    return "█" * filled + "░" * (width - filled) + f" {percent:.1f}%"


def _kind_label(kind):
    return "收入" if kind == "income" else "支出"


def _source_badge(source, needs_review=False):
    if needs_review:
        return " [待复核]"
    labels = {
        "user_explicit": " [指定分类]",
        "learned_rule": " [学习规则]",
        "builtin_rule": " [自动分类]",
        "ai_inferred": " [AI归类]",
        "fallback": " [待复核]",
    }
    return labels.get(source or "", "")


def _tx_one_line(tx, *, show_source=False):
    cat = tx["category"]
    if tx.get("subcategory"):
        cat = f"{cat}/{tx['subcategory']}"
    merchant = f" · {tx['merchant']}" if tx.get("merchant") else ""
    tags = " " + " ".join(f"#{t}" for t in (tx.get("tags") or [])) if tx.get("tags") else ""
    pm = f"（{tx['payment_method']}）" if tx.get("payment_method") else ""
    note = f"（{tx['note']}）" if tx.get("note") else ""
    link = f" [{tx['linked_plan_item']}]" if tx.get("linked_plan_item") else ""
    badge = _source_badge(tx.get("category_source"), tx.get("needs_review", False)) if show_source else (
        " [待复核]" if tx.get("needs_review") else ""
    )
    return f"{_kind_label(tx['kind'])} {fmt_yuan(tx['amount_cents'])} · {cat}{merchant}{tags}{pm}{note}{link}{badge}"


def _render_status_body(status, *, mode="compact"):
    lines = []
    bal = status["balance"]
    today = status["today"]
    ms = status["month_summary"]
    budget = status.get("budget")
    bills = status.get("pending_bills")
    goal = status.get("goal")

    if today["income_cents"] > 0 and today["expense_cents"] == 0:
        today_part = f"今日收入：{fmt_yuan(today['income_cents'])}（{today['entry_count']} 笔）"
    elif today["income_cents"] > 0:
        today_part = (
            f"今日支出：{fmt_yuan(today['expense_cents'])} / "
            f"收入 {fmt_yuan(today['income_cents'])}（共 {today['entry_count']} 笔）"
        )
    else:
        today_part = f"今日支出：{fmt_yuan(today['expense_cents'])}（{today['entry_count']} 笔）"
    month_part = f"本月支出：{fmt_yuan(ms['expense_cents'])}"
    if ms["income_cents"] > 0:
        month_part += f" / 收入 {fmt_yuan(ms['income_cents'])}"
    lines.append(f"· {today_part}｜{month_part}")

    if budget is not None and budget["daily_budget_cents"] is not None:
        if (budget["daily_over_cents"] or 0) > 0:
            lines.append(
                f"· 日常预算：已超支 {fmt_yuan(budget['daily_over_cents'])}"
                f"（已花 {fmt_yuan(budget['daily_spent_cents'])} / {fmt_yuan(budget['daily_budget_cents'])}）"
            )
        else:
            lines.append(
                f"· 日常预算：剩余 {fmt_yuan(budget['daily_remaining_cents'])} / "
                f"{fmt_yuan(budget['daily_budget_cents'])}（剩余 {budget['days_remaining_in_month']} 天，"
                f"日均可用 {fmt_yuan(budget['daily_allowance_cents'])}）"
            )
    elif budget is not None and budget["daily_spent_cents"] > 0:
        lines.append(f"· 本月日常支出：{fmt_yuan(budget['daily_spent_cents'])}（未设日常预算）")

    if bal.get("balance_tracked", True):
        bal_line = f"· 当前余额：{fmt_yuan(bal['current_balance_cents'])}"
        if goal is not None:
            if goal["achieved"]:
                bal_line += f"｜目标已达成（{fmt_yuan(goal['goal_cents'])}）"
            else:
                bal_line += (
                    f"｜目标：{progress_bar(goal['progress_percent'], 8)}"
                    f"（还差 {fmt_yuan(goal['remaining_cents'])}）"
                )
        lines.append(bal_line)
    else:
        lines.append("· 账本模式：智能记账模式（未设期初存款，随时补充存款/月薪开启余额与储蓄目标）")

    if bills is not None and (bills["fixed_count"] > 0 or bills["one_off_count"] > 0):
        parts = []
        if bills["fixed_count"] > 0:
            parts.append(f"待付固定账单 {bills['fixed_count']} 项（共 {fmt_yuan(bills['fixed_total_cents'])}）")
        if bills["one_off_count"] > 0:
            parts.append(f"待核销单次计划 {bills['one_off_count']} 项（净额 {fmt_yuan(bills['one_off_net_cents'], signed=True)}）")
        lines.append("· " + "；".join(parts))

    if mode == "detailed":
        if bal.get("balance_tracked", True) and bal["projected_month_end_fixed_only_cents"] is not None:
            proj = f"· 月末预计（仅扣待付固定）：{fmt_yuan(bal['projected_month_end_fixed_only_cents'])}"
            if bal["projected_month_end_with_daily_budget_cents"] is not None:
                proj += f"｜含剩余日常预算：{fmt_yuan(bal['projected_month_end_with_daily_budget_cents'])}"
            lines.append(proj)

        if ms["top_expense_categories"]:
            cats = "、".join(
                f"{c['category']} {fmt_yuan(c['amount_cents'])}({c['share_percent']:.0f}%)"
                for c in ms["top_expense_categories"]
            )
            lines.append(f"· 本月主要支出：{cats}")

        cat_budgets = status.get("category_budgets") or []
        if cat_budgets:
            cb_parts = []
            for cb in cat_budgets[:5]:
                if cb["status"] == "exceeded":
                    cb_parts.append(f"{cb['category']} 超支 {fmt_yuan(cb['over_cents'])}")
                else:
                    cb_parts.append(f"{cb['category']} {fmt_yuan(cb['spent_cents'])}/{fmt_yuan(cb['budget_cents'])}({cb['usage_percent']:.0f}%)")
            lines.append("· 分类预算：" + "；".join(cb_parts))

        if bills is not None and bills["fixed_items"]:
            items = "、".join(f"{it['name']}({fmt_yuan(it['amount_cents'])}, fixed:{it['id']})" for it in bills["fixed_items"])
            lines.append(f"· 待付固定明细：{items}")

        if bills is not None and bills["one_off_items"]:
            items = "、".join(
                f"{ev['name']}({_kind_label(ev['kind'])}{fmt_yuan(ev['amount_cents'])}, one_off:{ev['id']})"
                for ev in bills["one_off_items"]
            )
            lines.append(f"· 待核销单次明细：{items}")

        if status.get("recent_entries"):
            lines.append("· 最近流水：")
            for tx in status["recent_entries"]:
                lines.append(f"  - [{tx['date']}] {_tx_one_line(tx)}（ID: {tx['id']}）")

    return lines


def render_status(status, *, mode="compact"):
    """Render ledger status dashboard (including cold-start uninitialized guide)."""
    if not status.get("initialized"):
        lines = [
            f"【有余账本尚未初始化】（日期：{status['as_of']}）",
            "告诉我以下信息即可 1 分钟建账：",
            "1. 当前存款余额与起算日（默认今天）",
            "2. 预计税后月薪（不固定可先留空）",
            "3. 每月固定开支（如房租、保险、通勤等，没有可跳过）",
            "4. 可选：每月日常消费预算、攒钱目标金额与目标月份",
        ]
        return "\n".join(lines)

    header = f"【有余账本总览 · {status['as_of']}】"
    lines = [header]
    lines.extend(_render_status_body(status, mode=mode))

    alerts = status.get("alerts") or []
    for alert in alerts:
        prefix = "⚠️ " if alert["level"] == "warning" else "ℹ️ "
        lines.append(f"{prefix}{alert['message']}")
    return "\n".join(lines)


def render_receipt(envelope, *, mode="compact"):
    """Render a standardized post-write receipt card."""
    action = envelope["action"]
    receipt = envelope["receipt"]
    status = receipt["status"]
    lines = []

    if action == "record":
        tx = envelope["transaction"]
        verb = "已核对（幂等重试）" if receipt["idempotent_replay"] else "已记一笔"
        lines.append(f"{verb}：{_tx_one_line(tx)} [{tx['date']}]（ID: {tx['id']}）")
    elif action == "smart_record":
        items = envelope["items"]
        if len(items) == 1:
            it = items[0]
            tx = it["transaction"]
            verb = "已核对（幂等重试）" if it["idempotent_replay"] else "已智能记账"
            t_suffix = f" {tx['occurred_time']}" if tx.get("occurred_time") else ""
            lines.append(f"{verb}：{_tx_one_line(tx, show_source=True)} [{tx['date']}{t_suffix}]（ID: {tx['id']}）")
        else:
            new_items = [it for it in items if not it["idempotent_replay"]]
            new_count = len(new_items)
            replay_count = len(items) - new_count
            if new_items:
                counted_txs = [it["transaction"] for it in new_items]
            else:
                seen_ids = set()
                counted_txs = []
                for it in items:
                    tx_id = it["transaction"]["id"]
                    if tx_id not in seen_ids:
                        seen_ids.add(tx_id)
                        counted_txs.append(it["transaction"])
            exp_total = sum(tx["amount_cents"] for tx in counted_txs if tx["kind"] == "expense")
            inc_total = sum(tx["amount_cents"] for tx in counted_txs if tx["kind"] == "income")
            summary_parts = []
            if exp_total > 0:
                summary_parts.append(f"支出 {fmt_yuan(exp_total)}")
            if inc_total > 0:
                summary_parts.append(f"收入 {fmt_yuan(inc_total)}")
            suffix = f"，{replay_count} 笔幂等命中" if replay_count else ""
            totals_label = " / ".join(summary_parts) or "¥0.00"
            if new_count == 0 and replay_count > 0:
                totals_label = f"本次新增 ¥0.00（幂等重放 {totals_label}）"
            lines.append(f"已智能批量入账 {len(items)} 笔（新增 {new_count} 笔{suffix}）：{totals_label}")
            for it in items:
                tx = it["transaction"]
                tag = " [已存在]" if it["idempotent_replay"] else ""
                lines.append(f"  - [{tx['date']}] {_tx_one_line(tx, show_source=True)}（ID: {tx['id']}）{tag}")
    elif action == "record_batch":
        items = envelope["items"]
        new_items = [it for it in items if not it["idempotent_replay"]]
        new_count = len(new_items)
        replay_count = len(items) - new_count
        if new_items:
            counted_txs = [it["transaction"] for it in new_items]
        else:
            seen_ids = set()
            counted_txs = []
            for it in items:
                tx_id = it["transaction"]["id"]
                if tx_id not in seen_ids:
                    seen_ids.add(tx_id)
                    counted_txs.append(it["transaction"])
        exp_total = sum(tx["amount_cents"] for tx in counted_txs if tx["kind"] == "expense")
        inc_total = sum(tx["amount_cents"] for tx in counted_txs if tx["kind"] == "income")
        summary_parts = []
        if exp_total > 0:
            summary_parts.append(f"支出 {fmt_yuan(exp_total)}")
        if inc_total > 0:
            summary_parts.append(f"收入 {fmt_yuan(inc_total)}")
        suffix = f"，{replay_count} 笔幂等命中" if replay_count else ""
        totals_label = " / ".join(summary_parts) or "¥0.00"
        if new_count == 0 and replay_count > 0:
            totals_label = f"本次新增 ¥0.00（幂等重放 {totals_label}）"
        lines.append(f"已批量入账 {len(items)} 笔（新增 {new_count} 笔{suffix}）：{totals_label}")
        for it in items:
            tx = it["transaction"]
            tag = " [已存在]" if it["idempotent_replay"] else ""
            lines.append(f"  - [{tx['date']}] {_tx_one_line(tx)}（ID: {tx['id']}）{tag}")
    elif action == "correct":
        tx = envelope["transaction"]
        lines.append(f"已更正流水：{_tx_one_line(tx)} [{tx['date']}]（ID: {tx['id']}）")
        learned = receipt.get("learned_rule")
        if learned:
            sub_s = f"/{learned['subcategory']}" if learned.get("subcategory") else ""
            lines.append(
                f"· 已记住分类规则：「{learned['pattern']}」({learned['match_type']}) → {learned['category']}{sub_s}（ID: {learned['id']}）"
            )
    elif action == "delete":
        tx = envelope["deleted"]
        lines.append(f"已删除流水：{_tx_one_line(tx)} [{tx['date']}]（ID: {tx['id']}）")
    elif action == "reconcile":
        adj = envelope["adjustment"]
        verb = "已核对（幂等重试）" if receipt["idempotent_replay"] else "已完成余额核对"
        lines.append(
            f"{verb}：实际余额 {fmt_yuan(adj['target_balance_cents'])}，"
            f"差额调整 {fmt_yuan(adj['delta_cents'], signed=True)} [{adj['date']}]（ID: {adj['id']}，不计入收支）"
        )
    elif action == "delete_adjustment":
        adj = envelope["deleted"]
        lines.append(
            f"已删除余额核对记录：原调整 {fmt_yuan(adj['delta_cents'], signed=True)} "
            f"[{adj['date']}]（ID: {adj['id']}）"
        )
    elif action in ("set_plan", "patch_plan"):
        rev = envelope["revision"]
        changed = receipt.get("changed_fields")
        changed_str = f"（更新字段：{', '.join(changed)}）" if changed else ""
        label = "已初始化/更新计划" if action == "set_plan" else "已局部更新计划"
        lines.append(f"{label}（版本 v{rev}）{changed_str}")
    else:
        lines.append(f"已完成操作：{action}")

    cat_sums = receipt.get("category_month_summaries") or []
    if action == "smart_record" and cat_sums:
        for cs in cat_sums[:3]:
            b = cs.get("budget")
            if b is not None:
                if b["status"] == "exceeded":
                    lines.append(
                        f"· {cs['month']} {cs['category']}累计：{fmt_yuan(cs['amount_cents'])}（{cs['count']} 笔｜"
                        f"预算 {fmt_yuan(b['budget_cents'])}，已超支 {fmt_yuan(b['over_cents'])}）"
                    )
                else:
                    lines.append(
                        f"· {cs['month']} {cs['category']}累计：{fmt_yuan(cs['amount_cents'])}（{cs['count']} 笔｜"
                        f"预算 {fmt_yuan(b['budget_cents'])}，已用 {b['usage_percent']:.1f}%，剩 {fmt_yuan(b['remaining_cents'])}）"
                    )
            else:
                lines.append(f"· {cs['month']} {cs['category']}累计：{fmt_yuan(cs['amount_cents'])}（{cs['count']} 笔）")

    entry_day = receipt.get("entry_day_summary")
    if entry_day is not None:
        lines.append(
            f"· 记账日 {entry_day['date']} 合计：支出 {fmt_yuan(entry_day['expense_cents'])}"
            + (f" / 收入 {fmt_yuan(entry_day['income_cents'])}" if entry_day["income_cents"] > 0 else "")
            + f"（{entry_day['entry_count']} 笔）"
        )
    entry_month = receipt.get("entry_month_summary")
    if entry_month is not None:
        lines.append(
            f"· 记账月 {entry_month['month']} 合计：支出 {fmt_yuan(entry_month['expense_cents'])}"
            f" / 收入 {fmt_yuan(entry_month['income_cents'])} / 净结余 {fmt_yuan(entry_month['net_savings_cents'], signed=True)}"
        )

    lines.extend(_render_status_body(status, mode=mode))

    for hint in receipt.get("hints") or []:
        prefix = "⚠️ " if hint["level"] == "warning" else "💡 "
        lines.append(f"{prefix}{hint['message']}")
    for alert in status.get("alerts") or []:
        prefix = "⚠️ " if alert["level"] == "warning" else "ℹ️ "
        lines.append(f"{prefix}{alert['message']}")

    return "\n".join(lines)


def render_report(report):
    """Render a monthly report as a clear Chinese Markdown summary."""
    cov = report["coverage"]
    actual = report["actual"]
    planned = report.get("planned")
    bb = report.get("budget_and_bills")
    mom = report.get("month_over_month")

    lines = [f"【{report['month']} 月度账本报告】（截止 {report['as_of']}）"]

    if cov["record_status"] == "unavailable":
        lines.append(f"· 覆盖状态：{cov['status']}（尚无可统计数据）")
        return "\n".join(lines)

    mid_tag = "，自建账日起" if cov.get("is_mid_month_start") else ""
    if cov["record_status"] == "no_entries":
        lines.append(
            f"· 观察区间：{cov['first_day']} ~ {cov['last_day']}（暂无已记流水{mid_tag}；"
            f"期末余额 {fmt_yuan(actual['closing_balance_cents'])}）"
        )
    else:
        lines.append(
            f"· 观察区间：{cov['first_day']} ~ {cov['last_day']}（共 {cov['entry_count']} 笔流水"
            + (f"，{cov['adjustment_count']} 笔余额核对" if cov["adjustment_count"] else "")
            + f"{mid_tag}）"
        )
        lines.append(
            f"· 实际收支：收入 {fmt_yuan(actual['income_cents'])}｜"
            f"支出 {fmt_yuan(actual['expense_cents'])}｜"
            f"净结余 {fmt_yuan(actual['net_savings_cents'], signed=True)}"
        )
        lines.append(
            f"· 账面余额：期初 {fmt_yuan(actual['opening_balance_cents'])} → "
            f"期末 {fmt_yuan(actual['closing_balance_cents'])}"
        )

    if actual.get("balance_adjustments"):
        adj_sum = sum(a["delta_cents"] for a in actual["balance_adjustments"])
        adj_ids = "、".join(a["id"] for a in actual["balance_adjustments"])
        lines.append(f"· 余额核对调整（不计入收支）：净调整 {fmt_yuan(adj_sum, signed=True)}（ID: {adj_ids}）")

    if actual["categories"]["income"]:
        total_inc = actual["income_cents"] or 0
        lines.append("· 收入分类：")
        for item in actual["categories"]["income"]:
            share = f"（{item['amount_cents'] * 100.0 / total_inc:.1f}%）" if total_inc > 0 else ""
            lines.append(f"  - {item['category']}：{fmt_yuan(item['amount_cents'])}{share}，{len(item['transaction_ids'])} 笔")

    if actual["categories"]["expense"]:
        total_exp = actual["expense_cents"] or 0
        lines.append("· 支出分类：")
        for item in actual["categories"]["expense"]:
            share = f"（{item['amount_cents'] * 100.0 / total_exp:.1f}%）" if total_exp > 0 else ""
            subs = item.get("subcategories") or []
            sub_txt = ""
            if subs:
                sub_parts = "、".join(f"{s['subcategory']} {fmt_yuan(s['amount_cents'])}" for s in subs[:4])
                sub_txt = f" [{sub_parts}]"
            lines.append(f"  - {item['category']}：{fmt_yuan(item['amount_cents'])}{share}，{len(item['transaction_ids'])} 笔{sub_txt}")

    cat_budgets = report.get("category_budgets") or []
    if cat_budgets:
        lines.append("· 分类月度预算：")
        for cb in cat_budgets:
            if cb["status"] == "exceeded":
                lines.append(
                    f"  - {cb['category']}：{fmt_yuan(cb['spent_cents'])} / {fmt_yuan(cb['budget_cents'])} "
                    f"（超支 {fmt_yuan(cb['over_cents'])}）"
                )
            else:
                lines.append(
                    f"  - {cb['category']}：{fmt_yuan(cb['spent_cents'])} / {fmt_yuan(cb['budget_cents'])} "
                    f"（{progress_bar(cb['usage_percent'], 6)}，剩 {fmt_yuan(cb['remaining_cents'])}）"
                )

    if bb is not None:
        if bb["daily_budget_cents"] is not None:
            if (bb["daily_over_cents"] or 0) > 0:
                lines.append(
                    f"· 日常预算：已花 {fmt_yuan(bb['daily_spent_cents'])} / "
                    f"{fmt_yuan(bb['daily_budget_cents'])}（超支 {fmt_yuan(bb['daily_over_cents'])}）"
                )
            else:
                lines.append(
                    f"· 日常预算：已花 {fmt_yuan(bb['daily_spent_cents'])} / "
                    f"{fmt_yuan(bb['daily_budget_cents'])}（剩余 {fmt_yuan(bb['daily_remaining_cents'])}）"
                )
        if bb["pending_fixed_expenses"]:
            names = "、".join(f"{x['name']} {fmt_yuan(x['amount_cents'])}" for x in bb["pending_fixed_expenses"])
            lines.append(f"· 待付固定账单（共 {fmt_yuan(bb['pending_fixed_cents'])}）：{names}")
        else:
            lines.append("· 待付固定账单：本月已全部核销或无固定账单")
        if bb.get("pending_one_off_events"):
            ev_names = "、".join(
                f"{ev['name']}({_kind_label(ev['kind'])}{fmt_yuan(ev['amount_cents'])})"
                for ev in bb["pending_one_off_events"]
            )
            lines.append(
                f"· 待核销单次计划（净额 {fmt_yuan(bb['pending_one_off_net_cents'], signed=True)}）：{ev_names}"
            )
        if bb["projected_month_end_fixed_only_cents"] is not None:
            proj = f"· 月末预计余额（扣待付固定）：{fmt_yuan(bb['projected_month_end_fixed_only_cents'])}"
            if bb["projected_month_end_with_daily_budget_cents"] is not None:
                proj += f"｜含剩余日常预算：{fmt_yuan(bb['projected_month_end_with_daily_budget_cents'])}"
            lines.append(proj)
        if bb.get("is_mid_month_start") and not bb.get("remainder_confirmed"):
            lines.append("ℹ️ 本月为月中建账且尚未确认本月剩余收支余量，月末预计仅供参考。")

    if planned is not None:
        basis_txt = "历史月度快照" if planned["basis"] == "month_plan_snapshot" else "当前计划"
        lines.append(
            f"· 计划参考（{basis_txt}）：预计收入 {fmt_yuan(planned['income_cents'])}｜"
            f"固定开支 {fmt_yuan(planned['fixed_expenses_cents'])}｜"
            f"预计净存 {fmt_yuan(planned['net_savings_cents'], signed=True)}"
        )

    if mom is not None:
        lines.append(
            f"· 环比 {mom['comparison_month']}：收入 {fmt_yuan(mom['income_delta_cents'], signed=True)}｜"
            f"支出 {fmt_yuan(mom['expense_delta_cents'], signed=True)}｜"
            f"净结余 {fmt_yuan(mom['net_savings_delta_cents'], signed=True)}"
        )

    return "\n".join(lines)


def _goal_phrase(sc):
    st = sc["goal_status"]
    if st == "no_goal":
        return "未设目标"
    if st == "already_met":
        return "已达成"
    if st == "met":
        delay = sc["delay_months"]
        suffix = f"（延期 {delay} 月）" if delay and delay > 0 else ""
        return f"第 {sc['first_goal_month']} 月（{sc['first_goal_period']}）{suffix}"
    if st == "unknown_income":
        return "待补收入"
    return "120 月内未达"


def _select_milestone_indices(sim):
    months = sim["months"]
    n = len(months)
    if n <= 6:
        return list(range(n))
    picks = {0, n - 1}
    step = 3 if n <= 24 else (6 if n <= 48 else 12)
    for idx in range(step - 1, n, step):
        picks.add(idx)
    for sc in sim["scenarios"].values():
        for key in ("first_goal_month", "first_deficit_month", "fell_below_goal_month"):
            m = sc.get(key)
            if m is not None and 1 <= m <= n:
                picks.add(m - 1)
    for idx, m in enumerate(months):
        if m.get("one_off_events"):
            picks.add(idx)
    return sorted(picks)


def render_simulate(sim):
    """Render purchase-impact simulation with text milestone table (curve substitute)."""
    assump = sim["assumptions"]
    sc = sim["scenarios"]
    horizon = sim["horizon_months"]
    price = assump["price_cents"]
    extra = assump["monthly_extra_cents"]

    lines = [
        f"【买前试算 · {horizon} 个月】（截止 {sim['as_of']}，起始余额 {fmt_yuan(sim['start_balance_cents'])}）",
        f"· 试算假设：单次 {fmt_yuan(price)} / 每月重复 {fmt_yuan(extra)}｜"
        f"基线扣除：{'固定开支+日常预算' if assump['baseline_expenses'] == 'fixed_plus_daily_budget' else '仅固定开支'}",
        "",
        "| 方案 | 期末余额 | 少攒金额 | 目标达成 | 最低余额 |",
        "|---|---:|---:|---|---:|",
    ]
    for key, label in (("baseline", "不买（基线）"), ("once", "买一次"), ("recurring", "每月重复")):
        s = sc[key]
        lines.append(
            f"| {label} | {fmt_yuan(s['end_balance_cents'])} | "
            f"{fmt_yuan(s['less_saved_cents'])} | {_goal_phrase(s)} | "
            f"{fmt_yuan(s['min_balance_cents'])} |"
        )

    for key, label in (("baseline", "不买"), ("once", "买一次"), ("recurring", "每月重复")):
        if sc[key]["first_deficit_month"] is not None:
            dm = sc[key]["first_deficit_month"]
            dp = sc[key]["first_deficit_period"]
            if dm == 0:
                lines.append(f"⚠️ {label}方案在当前起点（{dp}）已处于负余额缺口！")
            else:
                lines.append(f"⚠️ {label}方案将在第 {dm} 月（{dp}）出现负余额缺口！")
        if sc[key]["fell_below_goal_month"] is not None:
            lines.append(
                f"ℹ️ {label}方案达标后将在第 {sc[key]['fell_below_goal_month']} 月"
                f"（{sc[key]['fell_below_goal_period']}）受大额计划款项影响回落至目标下方。"
            )

    idxs = _select_milestone_indices(sim)
    lines.append("")
    lines.append("走势关键节点（替代曲线）：")
    lines.append("| 月份 | 不买 | 买一次 | 每月重复 | 备注 |")
    lines.append("|---|---:|---:|---:|---|")
    for idx in idxs:
        m = sim["months"][idx]
        b = m["balances_cents"]
        note_parts = []
        if m.get("one_off_events"):
            note_parts.append("、".join(ev["name"] for ev in m["one_off_events"]))
        if m["income_source"] == "unknown":
            note_parts.append("收入未知")
        lines.append(
            f"| {m['month']} | {fmt_yuan(b['baseline'])} | {fmt_yuan(b['once'])} | "
            f"{fmt_yuan(b['recurring'])} | {'；'.join(note_parts) or '—'} |"
        )

    dl = sim.get("goal_deadline")
    if dl is not None:
        lines.append("")
        st = dl["status"]
        if st == "on_track":
            lines.append(
                f"· 目标截止倒推（{dl['deadline_month']}，剩 {dl['remaining_months']} 月）："
                f"按当前零收益基线可达成（预计届时 {fmt_yuan(dl['baseline_balance_at_deadline_cents'])}）。"
            )
        elif st == "shortfall":
            lines.append(
                f"· 目标截止倒推（{dl['deadline_month']}，剩 {dl['remaining_months']} 月）："
                f"缺口 {fmt_yuan(dl['gap_cents'])}，每月需额外多存 {fmt_yuan(dl['extra_monthly_needed_cents'])}。"
            )
        elif st == "already_met":
            lines.append(f"· 目标截止倒推（{dl['deadline_month']}）：当前余额已达到目标。")
        elif st == "at_or_past_deadline":
            lines.append(
                f"· 目标截止倒推（{dl['deadline_month']}）：截止月即为当前起点或已过，"
                f"当前还差 {fmt_yuan(dl['gap_cents'])}（不除以 0）。"
            )
        elif st == "beyond_120_months":
            lines.append(
                f"· 目标截止倒推（{dl['deadline_month']}）：距离截止月 {dl['remaining_months']} 个月，超出 120 个月测算上限。"
            )
        elif st == "unknown_income":
            lines.append(f"· 目标截止倒推（{dl['deadline_month']}）：区间内存在未知收入月份，暂无法倒推每月需多存金额。")
        else:
            lines.append(f"· 目标截止倒推（{dl['deadline_month']}）：缺口 {fmt_yuan(dl['gap_cents'])}。")

    ret = sim.get("return_scenario")
    if ret is not None:
        lines.append(
            f"· 收益情景对照（年化 {ret['annual_return_percent']:.2f}%）："
            f"不买期末 {fmt_yuan(ret['end_balances_cents']['baseline'])}"
            f"（较零收益 {fmt_yuan(ret['delta_vs_baseline_end_cents']['baseline'], signed=True)}）｜"
            f"买一次期末 {fmt_yuan(ret['end_balances_cents']['once'])}｜"
            f"每月重复期末 {fmt_yuan(ret['end_balances_cents']['recurring'])}"
        )

    floors = sim.get("minimum_savings") or []
    if floors:
        floor_parts = []
        for f in floors:
            if f["unknown_income_months"]:
                st = f"{len(f['unknown_income_months'])} 月收入未知"
            elif f["shortfall_months"]:
                st = f"{len(f['shortfall_months'])} 月不足"
            else:
                st = "12 个月全达标"
            floor_parts.append(f"{fmt_yuan(f['monthly_cents'])}/月({st})")
        lines.append("· 最少储蓄可行性：" + "；".join(floor_parts))

    return "\n".join(lines)


def render_entries(entries):
    """Render a transaction list into human-readable Chinese lines."""
    if not entries:
        return "【流水列表】暂无匹配的已记流水。"
    inc = sum(tx["amount_cents"] for tx in entries if tx["kind"] == "income")
    exp = sum(tx["amount_cents"] for tx in entries if tx["kind"] == "expense")
    lines = [
        f"【流水列表】（共 {len(entries)} 笔｜收入 {fmt_yuan(inc)}｜支出 {fmt_yuan(exp)}｜净额 {fmt_yuan(inc - exp, signed=True)}）"
    ]
    for tx in entries:
        lines.append(f"  - [{tx['date']}] {_tx_one_line(tx)}（ID: {tx['id']}）")
    return "\n".join(lines)


def render_adjustments(adjustments):
    """Render balance reconciliation adjustment records."""
    if not adjustments:
        return "【余额核对记录】暂无余额调整记录。"
    total_delta = sum(a["delta_cents"] for a in adjustments)
    lines = [f"【余额核对记录】（共 {len(adjustments)} 笔｜累计调整 {fmt_yuan(total_delta, signed=True)}，不计入收支）"]
    for a in adjustments:
        note = f"（{a['note']}）" if a.get("note") else ""
        target = f"，核对后余额 {fmt_yuan(a['target_balance_cents'])}" if a.get("target_balance_cents") is not None else ""
        lines.append(f"  - [{a['date']}] 调整 {fmt_yuan(a['delta_cents'], signed=True)}{target}{note}（ID: {a['id']}）")
    return "\n".join(lines)


def render_plan(envelope):
    """Render the current plan document and revision."""
    plan = envelope.get("plan")
    if plan is None:
        return "【当前计划】尚未初始化计划。"
    fixed_total = sum(x["amount_cents"] for x in plan["fixed_expenses"])
    lines = [
        f"【当前储蓄计划 · 版本 v{envelope['revision']}】",
        f"· 起算日期：{plan['opening_date']}｜起算余额：{fmt_yuan(plan['opening_balance_cents'])}",
        f"· 预计税后月收入：{fmt_yuan(plan['monthly_income_cents']) if plan['monthly_income_cents'] is not None else '待定（未填）'}"
        f"｜月固定开支合计：{fmt_yuan(fixed_total)}",
    ]
    if plan["fixed_expenses"]:
        items = "、".join(f"{x['name']} {fmt_yuan(x['amount_cents'])}({x['id']})" for x in plan["fixed_expenses"])
        lines.append(f"· 固定开支明细：{items}")
    if plan.get("daily_budget_cents") is not None:
        lines.append(f"· 每月日常预算：{fmt_yuan(plan['daily_budget_cents'])}")
    if plan.get("category_budgets"):
        cbs = "、".join(f"{k}: {fmt_yuan(v)}" for k, v in sorted(plan["category_budgets"].items()))
        lines.append(f"· 分类月度子预算：{cbs}")
    if plan.get("plan_mode") == "bookkeeping_only":
        lines.append("· 运行模式：智能记账模式（随时补充存款/月薪/固定开支升级为完整储蓄计划）")
    if plan.get("goal_cents") is not None:
        dl = f"（截止 {plan['goal_deadline_month']}）" if plan.get("goal_deadline_month") else ""
        lines.append(f"· 储蓄目标：{fmt_yuan(plan['goal_cents'])}{dl}")
    if plan.get("annual_return_percent") is not None:
        lines.append(f"· 假设年化收益：{plan['annual_return_percent']:.2f}%")
    if plan.get("minimum_savings_cents"):
        floors = "、".join(fmt_yuan(c) for c in plan["minimum_savings_cents"])
        lines.append(f"· 最少储蓄档位：{floors}")
    if plan.get("monthly_income_overrides"):
        ovs = "、".join(f"{m}: {fmt_yuan(c)}" for m, c in sorted(plan["monthly_income_overrides"].items()))
        lines.append(f"· 逐月收入覆盖：{ovs}")
    if plan.get("one_off_events"):
        evs = "、".join(
            f"[{ev['month']}] {ev['name']}({_kind_label(ev['kind'])}{fmt_yuan(ev['amount_cents'])}, {ev['id']})"
            for ev in plan["one_off_events"]
        )
        lines.append(f"· 单次计划款项：{evs}")
    if plan.get("opening_month_remaining") is not None:
        rem = plan["opening_month_remaining"]
        inc_s = fmt_yuan(rem["income_cents"]) if rem["income_cents"] is not None else "未填"
        db_s = fmt_yuan(rem["daily_budget_cents"]) if rem["daily_budget_cents"] is not None else "未填"
        fids = "、".join(rem["fixed_expense_ids"]) or "无"
        lines.append(f"· 首月剩余余量：待到账收入 {inc_s}｜待付固定 [{fids}]｜剩余日常预算 {db_s}")
    return "\n".join(lines)


def _format_duration_cn(seconds):
    if seconds is None:
        return "常驻（手动关闭）"
    secs = max(0, int(round(seconds)))
    if secs == 0:
        return "常驻（手动关闭）"
    mins, rem = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0 and mins == 0 and rem == 0:
        return f"{hours} 小时"
    if hours > 0:
        return f"{hours} 小时 {mins} 分"
    if mins > 0 and rem == 0:
        return f"{mins} 分钟"
    if mins > 0:
        return f"{mins} 分 {rem} 秒"
    return f"{rem} 秒"


def render_web_ui_status(info):
    """Render on-demand Web UI lifecycle status in concise Chinese."""
    mode_labels = {
        "on-demand": "按需启动（平时关闭省资源）",
        "disabled": "已禁用（纯数据库/文字模式）",
        "eager": "随服务常驻",
    }
    mode = info.get("web_ui_mode") or info.get("mode") or "on-demand"
    mode_label = mode_labels.get(mode, mode)
    db_state = "SQLite 账本已在后台就绪" if info.get("database_ready") else "SQLite 账本待初始化（未建库）"

    if info.get("running"):
        header = "【有余 Web UI · 已在运行】" if info.get("already_running") else "【有余 Web UI · 运行中】"
        timeout = info.get("idle_timeout_seconds") or 0
        if timeout > 0:
            rem = info.get("idle_remaining_seconds")
            rem_part = f"（当前剩余约 {_format_duration_cn(rem)}）" if rem is not None else ""
            idle_line = f"· 省资源策略：闲置 {_format_duration_cn(timeout)} 自动关闭{rem_part}"
        else:
            idle_line = "· 省资源策略：常驻运行，可随时命令关闭（web stop / web_ui stop）"
        lines = [
            header,
            f"· 访问地址：{info['url']}",
            f"· 运行模式：{mode_label}｜PID：{info.get('pid')}",
            idle_line,
            f"· 后台数据库：{db_state}（{info.get('db_path', '')}）",
        ]
        if info.get("opened_browser"):
            lines.append("· 已尝试在系统默认浏览器中打开页面。")
        return "\n".join(lines)

    if info.get("stopped"):
        return "\n".join([
            "【有余 Web UI · 已关闭】",
            "· 已释放本地网页服务与端口以节省资源。",
            f"· 后台数据库：{db_state}（{info.get('db_path', '')}），记账与查询不受影响。",
        ])

    return "\n".join([
        "【有余 Web UI · 未启动（省资源状态）】",
        f"· 当前策略：{mode_label}",
        f"· 后台数据库：{db_state}（{info.get('db_path', '')}）",
        "· 如需查看图表，可发指令“打开网页”或运行 `python3 youyu.py web start` 按需启动。",
    ])


def render_stats(stats_data):
    """Render multi-dimensional backend statistics into clean Chinese Markdown."""
    p = stats_data["period"]
    if not stats_data.get("initialized"):
        return "\n".join([
            f"【消费统计 · {p['label']}】",
            "· 当前账本尚未记录任何流水，直接告诉 AI 一笔消费（如“瑞幸咖啡 18”）即可零门槛开始记账与统计。",
        ])

    s = stats_data["summary"]
    lines = [f"【消费统计 · {p['label']}】"]

    active_filters = [
        f"{label}={val}"
        for label, key in (("分类", "category"), ("二级", "subcategory"), ("商户", "merchant"), ("标签", "tag"), ("支付", "payment_method"))
        for val in [(stats_data.get("filters") or {}).get(key)]
        if val
    ]
    if active_filters:
        lines.append("· 筛选条件：" + "｜".join(active_filters))

    comp = s.get("comparison")
    comp_exp = ""
    if comp is not None and comp.get("expense_delta_cents") is not None:
        pct = comp.get("expense_change_percent")
        pct_s = f"（{pct:+.1f}%）" if pct is not None else ""
        comp_exp = f"｜较上期 {fmt_yuan(comp['expense_delta_cents'], signed=True)}{pct_s}"

    lines.append(
        f"· 期间总览：支出 {fmt_yuan(s['expense_cents'])}（{s['expense_count']} 笔）"
        + (f"｜收入 {fmt_yuan(s['income_cents'])}（{s['income_count']} 笔）" if s["income_cents"] > 0 else "")
        + comp_exp
    )
    if s["expense_count"] > 0:
        lines.append(
            f"· 消费节奏：日均 {fmt_yuan(s['avg_daily_expense_cents'])}｜笔均 {fmt_yuan(s['avg_per_expense_cents'])}"
            f"｜有消费 {s['active_spend_days']} 天 / 零消费 {s['zero_spend_days']} 天"
        )
    if s.get("needs_review_count", 0) > 0:
        lines.append(f"· ℹ️ 本期有 {s['needs_review_count']} 笔待复核分类的流水。")

    by_cat = stats_data.get("by_category") or []
    if by_cat:
        focus_title = "收入分类" if stats_data.get("kind") == "income" else "支出分类"
        lines.append(f"· {focus_title}占比：")
        for c in by_cat:
            delta_s = ""
            if c.get("delta_cents") is not None and c.get("prev_amount_cents", 0) > 0:
                pct = c.get("change_percent")
                pct_part = f"/{pct:+.0f}%" if pct is not None else ""
                delta_s = f" [较上期 {fmt_yuan(c['delta_cents'], signed=True)}{pct_part}]"
            budget_s = ""
            if c.get("budget"):
                b = c["budget"]
                if b["status"] == "exceeded":
                    budget_s = f" ⚠️超预算 {fmt_yuan(b['over_cents'])}"
                else:
                    budget_s = f"（预算已用 {b['usage_percent']:.0f}%）"
            lines.append(
                f"  - {c['category']}：{progress_bar(c['share_percent'], 8)} "
                f"{fmt_yuan(c['amount_cents'])}（{c['count']} 笔）{delta_s}{budget_s}"
            )
            meaningful_subs = [sub for sub in (c.get("subcategories") or []) if sub["subcategory"] != "未细分"]
            if meaningful_subs:
                sub_line = "、".join(f"{sub['subcategory']} {fmt_yuan(sub['amount_cents'])}" for sub in meaningful_subs[:4])
                lines.append(f"    细分：{sub_line}")

    cat_budgets = stats_data.get("category_budgets") or []
    if cat_budgets:
        lines.append("· 分类月度子预算：")
        for cb in cat_budgets:
            if cb["status"] == "exceeded":
                lines.append(
                    f"  - ⚠️ {cb['category']}：{fmt_yuan(cb['spent_cents'])} / {fmt_yuan(cb['budget_cents'])}（超支 {fmt_yuan(cb['over_cents'])}）"
                )
            else:
                lines.append(
                    f"  - {cb['category']}：{progress_bar(cb['usage_percent'], 8)} "
                    f"{fmt_yuan(cb['spent_cents'])} / {fmt_yuan(cb['budget_cents'])}（剩 {fmt_yuan(cb['remaining_cents'])}）"
                )

    merchants = stats_data.get("top_merchants") or []
    if merchants:
        m_parts = "、".join(
            f"{m['merchant']} {fmt_yuan(m['amount_cents'])}({m['count']}笔)"
            for m in merchants[:6]
        )
        lines.append(f"· Top 商户：{m_parts}")

    tags = stats_data.get("by_tag") or []
    if tags:
        t_parts = "、".join(f"#{t['tag']} {fmt_yuan(t['amount_cents'])}({t['count']}笔)" for t in tags[:6])
        lines.append(f"· 标签分布：{t_parts}")

    pms = stats_data.get("by_payment_method") or []
    if pms:
        pm_parts = "、".join(f"{pm['payment_method']} {fmt_yuan(pm['amount_cents'])}({pm['share_percent']:.0f}%)" for pm in pms)
        lines.append(f"· 支付方式：{pm_parts}")

    trend = stats_data.get("trend") or []
    non_empty_trend = [b for b in trend if b["expense_cents"] > 0 or b["income_cents"] > 0]
    if non_empty_trend:
        gran_labels = {"daily": "按日", "weekly": "按周", "monthly": "按月"}
        gran = gran_labels.get(stats_data.get("trend_granularity", "daily"), "")
        shown = non_empty_trend[-10:]
        lines.append(f"· {gran}消费走势（近 {len(shown)} 个有记录节点）：")
        for b in shown:
            inc_s = f" / 收入 {fmt_yuan(b['income_cents'])}" if b["income_cents"] > 0 else ""
            lines.append(f"  - {b['label']}：支出 {fmt_yuan(b['expense_cents'])}{inc_s}（{b['count']} 笔）")

    insights = stats_data.get("insights") or {}
    large = insights.get("largest_expenses") or []
    if large:
        lines.append("· 大额消费 Top 3：")
        for item in large[:3]:
            cat_s = f"{item['category']}/{item['subcategory']}" if item.get("subcategory") else item["category"]
            desc = item.get("merchant") or item.get("note") or ""
            desc_s = f"（{desc}）" if desc else ""
            lines.append(f"  - [{item['date']}] {fmt_yuan(item['amount_cents'])} · {cat_s}{desc_s}（ID: {item['id']}）")

    freq_small = insights.get("frequent_small_expenses") or []
    if freq_small:
        fs_parts = "；".join(
            f"{f['label']} {f['count']} 笔共 {fmt_yuan(f['amount_cents'])}（均价 {fmt_yuan(f['avg_cents'])}）"
            for f in freq_small[:3]
        )
        lines.append(f"· 高频小额统计：{fs_parts}")

    wvw = insights.get("weekday_vs_weekend")
    if wvw is not None:
        lines.append(
            f"· 工作日 vs 周末：工作日日均 {fmt_yuan(wvw['weekday_avg_cents'])}（共 {fmt_yuan(wvw['weekday_total_cents'])}）｜"
            f"周末日均 {fmt_yuan(wvw['weekend_avg_cents'])}（共 {fmt_yuan(wvw['weekend_total_cents'])}）"
        )

    spikes = insights.get("category_spikes") or []
    if spikes:
        sp_parts = "；".join(
            f"{sp['category']} {fmt_yuan(sp['delta_cents'], signed=True)}（+{sp['change_percent']:.0f}%）"
            for sp in spikes[:3]
        )
        lines.append(f"· 显著增长分类：{sp_parts}")

    return "\n".join(lines)


def render_categories(cat_data):
    """Render canonical taxonomy, user custom rules, and configured category budgets."""
    lines = ["【有余标准分类体系与规则】"]
    tax = cat_data["taxonomy"]
    for kind, label in (("expense", "支出标准分类"), ("income", "收入标准分类")):
        if kind not in tax:
            continue
        lines.append(f"· {label}（{len(tax[kind])} 大类）：")
        for item in tax[kind]:
            subs = "、".join(item["subcategories"])
            lines.append(f"  - {item['category']}：{subs}")

    budgets = cat_data.get("category_budgets") or {}
    if budgets:
        b_parts = "、".join(f"{k} {fmt_yuan(v)}/月" for k, v in sorted(budgets.items()))
        lines.append(f"· 已设分类子预算：{b_parts}")

    rules = cat_data.get("category_rules") or []
    if rules:
        lines.append(f"· 自定义/自学习规则（{len(rules)} 条）：")
        for r in rules:
            sub_s = f"/{r['subcategory']}" if r.get("subcategory") else ""
            lines.append(
                f"  - [{r['id']}] {_kind_label(r['kind'])} {r['match_type']}={r['pattern']} → "
                f"{r['category']}{sub_s}（命中 {r['hit_count']} 次）"
            )
    else:
        lines.append("· 自定义/自学习规则：暂无（纠错分类时可随时记住规则）")
    return "\n".join(lines)


def render_rules_result(result):
    """Render manage_rules response into clear Chinese text."""
    act = result["action"]
    if act == "list":
        rules = result.get("rules") or []
        if not rules:
            return "【分类规则列表】暂无自定义或自学习规则。"
        lines = [f"【分类规则列表】（共 {len(rules)} 条）"]
        for r in rules:
            sub_s = f"/{r['subcategory']}" if r.get("subcategory") else ""
            tags_s = " " + " ".join(f"#{t}" for t in (r.get("tags") or [])) if r.get("tags") else ""
            lines.append(
                f"  - [{r['id']}] {_kind_label(r['kind'])} {r['match_type']}「{r['pattern']}」→ "
                f"{r['category']}{sub_s}{tags_s}（优先级 {r['priority']}，命中 {r['hit_count']} 次）"
            )
        return "\n".join(lines)
    if act == "upsert":
        r = result["rule"]
        sub_s = f"/{r['subcategory']}" if r.get("subcategory") else ""
        verb = "已新增分类规则" if result.get("created") else "已更新分类规则"
        lines = [f"{verb}：「{r['pattern']}」({r['match_type']}) → {r['category']}{sub_s}（ID: {r['id']}）"]
        if result.get("reclassified_count", 0) > 0:
            lines.append(f"· 已同步重分类历史匹配流水 {result['reclassified_count']} 笔。")
        return "\n".join(lines)
    if act == "delete":
        r = result["deleted"]
        return f"已删除分类规则：「{r['pattern']}」({r['match_type']}) → {r['category']}（ID: {r['id']}）"
    return f"已完成规则操作：{act}"


def render_classify_preview(preview):
    """Render read-only classify_preview result."""
    sub_s = f"/{preview['subcategory']}" if preview.get("subcategory") else ""
    tags_s = " " + " ".join(f"#{t}" for t in (preview.get("tags") or [])) if preview.get("tags") else ""
    pm_s = f"（{preview['payment_method']}）" if preview.get("payment_method") else ""
    lines = [
        f"【预分类结果】{preview['category']}{sub_s}{tags_s}{pm_s}",
        f"· 判定来源：{preview['category_source']}（{preview['matched_rule_label']}，置信度 {preview['confidence']:.2f}）",
    ]
    if preview.get("needs_review"):
        lines.append("· ℹ️ 置信度偏低，入账后将标记为「待复核」。")
    if preview.get("suggested_link"):
        lines.append(f"· 💡 疑似匹配待付计划项「{preview['suggested_link_name']}」（{preview['suggested_link']}）。")
    return "\n".join(lines)
