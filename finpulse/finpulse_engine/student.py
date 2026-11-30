"""Student money module: diagnosis, early warning and next-month budget.

Every figure is computed here with plain arithmetic. The warning probability comes from the
trained model in warning_model.py. Nothing is estimated when data is missing.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

import numpy as np

from .warning_model import TOTALS_MODEL_PATH, WarningModel, build_features, floor_of, horizon_of, totals_features

ESSENTIAL_WORDS = ("food", "mess", "grocer", "meal", "travel", "transport", "bus", "study", "book",
                   "health", "medic", "rent", "phone", "recharge", "data", "fee")
_MODELS = {}


def _model(kind: str = "daily") -> WarningModel:
    """'daily' needs a day-by-day record. 'totals' needs only one amount per segment."""
    if kind not in _MODELS:
        _MODELS[kind] = WarningModel.load(TOTALS_MODEL_PATH) if kind == "totals" else WarningModel.load()
    return _MODELS[kind]


class InputError(ValueError):
    """Raised when the request cannot be analysed. The message is safe to show to the user."""


def inr(x) -> str:
    """Whole rupees with Indian digit grouping: 1350 -> 1,350 and 2190000 -> 21,90,000."""
    n = int(round(x))
    digits = str(abs(n))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        digits = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head) + "," + tail
    return ("-" if n < 0 else "") + digits


def _total(values) -> float:
    """Plain left-to-right sum. The website's JavaScript engine adds the same way, so results match exactly."""
    total = 0.0
    for value in values:
        total += value
    return float(total)


def _is_essential(category: str) -> bool:
    name = category.lower()
    return any(word in name for word in ESSENTIAL_WORDS)


def _round50(x: float) -> int:
    return int(round(x / 50.0)) * 50


def _ceil50(x: float) -> int:
    return int(math.ceil(x / 50.0 - 1e-9)) * 50


def _months(n: int) -> str:
    return f"{n} month" if n == 1 else f"{n} months"


def diagnose_student(payload: dict) -> dict:
    allowance = payload.get("allowance")
    month_days = int(payload.get("month_days", 30))
    today = payload.get("today")
    if not isinstance(allowance, (int, float)) or allowance <= 0:
        raise InputError("allowance must be a number above zero")
    if not 28 <= month_days <= 31:
        raise InputError("month_days must be between 28 and 31")
    if not isinstance(today, int) or not 1 <= today <= month_days:
        raise InputError(f"today must be a whole day between 1 and {month_days}")

    goal = payload.get("savings_goal")
    if goal is not None and (isinstance(goal, bool) or not isinstance(goal, (int, float)) or goal < 0):
        raise InputError("savings_goal must be zero or more")
    plan = payload.get("plan") or None
    if plan is not None:
        p_amount, p_months, p_saved = plan.get("amount"), plan.get("months"), plan.get("saved_so_far") or 0
        if isinstance(p_amount, bool) or not isinstance(p_amount, (int, float)) or p_amount <= 0:
            raise InputError("plan amount must be a number above zero")
        if isinstance(p_months, bool) or not isinstance(p_months, int) or not 1 <= p_months <= 60:
            raise InputError("plan months must be a whole number between 1 and 60")
        if isinstance(p_saved, bool) or not isinstance(p_saved, (int, float)) or p_saved < 0:
            raise InputError("plan saved_so_far must be zero or more")
    segments = payload.get("segments") or []
    if segments and (payload.get("transactions") or []):
        raise InputError("give either transactions or segments, not both")
    totals_mode = bool(segments)

    flexible = np.zeros((1, month_days)); fixed = np.zeros((1, month_days))
    by_cat = defaultdict(lambda: {"amount": 0.0, "fixed_amount": 0.0})
    quality = []
    seg_flex = seg_fixed = 0.0
    for i, seg in enumerate(segments, start=1):
        amount = seg.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise InputError(f"segment {i}: amount must be a number")
        if amount < 0:
            raise InputError(f"segment {i}: amount cannot be negative")
        category = (seg.get("category") or "").strip() or "Miscellaneous"
        by_cat[category]["amount"] += amount
        if bool(seg.get("fixed", False)):
            by_cat[category]["fixed_amount"] += amount
            seg_fixed += amount
        else:
            seg_flex += amount
    for i, t in enumerate(payload.get("transactions") or [], start=1):
        day, amount = t.get("day"), t.get("amount")
        if not isinstance(day, int) or not isinstance(amount, (int, float)):
            raise InputError(f"transaction {i}: day and amount are required numbers")
        if amount < 0:
            raise InputError(f"transaction {i}: amount cannot be negative")
        if not 1 <= day <= today:
            raise InputError(f"transaction {i}: day {day} is outside 1 to {today} (no future spending)")
        category = (t.get("category") or "").strip() or "Uncategorised"
        is_fixed = bool(t.get("fixed", False))
        (fixed if is_fixed else flexible)[0, day - 1] += amount
        by_cat[category]["amount"] += amount
        if is_fixed:
            by_cat[category]["fixed_amount"] += amount

    upcoming = 0.0
    for i, u in enumerate(payload.get("upcoming_fixed") or [], start=1):
        if not isinstance(u.get("amount"), (int, float)) or u["amount"] < 0:
            raise InputError(f"upcoming_fixed {i}: amount must be zero or more")
        upcoming += u["amount"]
        cat = (u.get("category") or "").strip() or "Upcoming bills"
        by_cat[cat]["upcoming"] = by_cat[cat].get("upcoming", 0.0) + u["amount"]

    spent_flex, spent_fixed = (seg_flex, seg_fixed) if totals_mode else (_total(flexible[0]), _total(fixed[0]))
    spent = spent_flex + spent_fixed
    balance = allowance - spent
    days_left = month_days - today
    floor = floor_of(allowance)
    result = {
        "mode": "student", "input_mode": "segments" if totals_mode else "transactions",
        "summary": {"allowance": allowance, "today": today, "month_days": month_days, "spent": round(spent, 2),
                    "balance": round(balance, 2), "days_left": days_left,
                    "spent_share": round(spent / allowance, 4), "time_share": round(today / month_days, 4)},
        "data_quality": quality, "findings": [],
    }

    if spent == 0:
        result["health"] = {"score": None, "status": "Insufficient evidence"}
        result["findings"].append({
            "priority": "Insufficient evidence", "title": "No spending recorded yet",
            "evidence": {"segments" if totals_mode else "transactions": 0},
            "rationale": "A diagnosis needs at least a few days of recorded spending.",
            "next_step": ("Enter what you have spent so far in each segment, then run the diagnosis again." if totals_mode else
                          "Record each spend with a day, an amount and a category, then run the diagnosis again.")})
        return result
    if balance < 0:
        quality.append("Recorded spending is higher than the allowance. Check for a duplicate or a mistyped amount.")

    pace = spent / today
    pace_flex = spent_flex / today
    window = min(7, today)
    pace_recent = None if totals_mode else _total(flexible[0, i] + fixed[0, i] for i in range(today - window, today)) / window
    lasts = pace == 0 or balance / pace >= days_left
    run_out_day = None if lasts or balance <= 0 else today + int(balance // pace) + 1
    if balance <= 0:
        run_out_day = today
    available = balance - upcoming
    safe = available / days_left if days_left > 0 else available
    shortfall = max(0.0, pace * days_left + upcoming - balance)
    result["pace"] = {"per_day": round(pace, 2), "per_day_excluding_fixed": round(pace_flex, 2),
                      "last_7_days_per_day": None if pace_recent is None else round(pace_recent, 2)}
    result["run_out"] = {"day": run_out_day, "safe_to_spend_per_day": round(max(safe, 0.0), 2),
                         "shortfall_at_current_pace": round(shortfall, 2), "upcoming_fixed": round(upcoming, 2)}

    # ---- early warning
    model = _model("totals" if totals_mode else "daily")
    horizon = horizon_of(month_days)
    if balance < floor:
        prob, basis = 1.0, "fact: the balance is already under 5% of the allowance"
    elif today >= horizon:
        prob, basis = 0.0, "fact: the warning window has passed with the balance above the floor"
    else:
        if totals_mode:
            x, _ = totals_features(spent_flex, spent_fixed, today, allowance, month_days)
        else:
            x, _ = build_features(flexible, fixed, today, allowance, month_days)
        prob, basis = float(model.predict_proba(x)[0]), f"model {model.version}"
    rule_c = balance >= floor and today < horizon and pace_flex * (horizon - today) > balance - floor
    flag = prob >= model.threshold
    result["warning"] = {"probability": round(prob, 3), "flag": bool(flag), "threshold": model.threshold,
                         "simple_rule_flag": bool(rule_c), "basis": basis,
                         "meaning": f"Chance that the balance falls under {inr(floor)} on or before day {horizon}."}
    score = int(round(100 * (1 - prob)))
    result["health"] = {"score": score, "status": "On track" if score >= 70 else "Watch" if score >= 40 else "At risk"}

    # ---- categories
    cats = []
    for name, v in by_cat.items():
        if v["amount"] == 0:
            continue
        cats.append({"category": name, "amount": round(v["amount"], 2), "share": round(v["amount"] / spent, 4),
                     "fixed": v["fixed_amount"] == v["amount"], "essential": _is_essential(name)})
    cats.sort(key=lambda c: -c["amount"])
    result["categories"] = cats
    flex_cats = [c for c in cats if not c["fixed"]]

    # ---- findings
    f = result["findings"]
    if flag or run_out_day is not None:
        when = f"on day {run_out_day}" if run_out_day else f"before day {horizon}"
        f.append({"priority": "Urgent action", "title": f"Money is on course to run out {when}",
                  "evidence": {"balance": round(balance, 2), "pace_per_day": round(pace, 2), "days_left": days_left,
                               "warning_probability": round(prob, 3)},
                  "rationale": f"At {inr(pace)} a day the balance of {inr(balance)} does not cover the {days_left} days left.",
                  "next_step": f"Hold spending to {inr(math.floor(max(safe, 0)))} a day for the rest of the month."})
    if len(flex_cats) >= 1:
        top = flex_cats[:2]
        total_top = _total(c["amount"] for c in top)
        names = " and ".join(c["category"] for c in top)
        f.append({"priority": "Investigate and improve" if (flag or run_out_day) else "Monitor",
                  "title": f"{names} take {100 * total_top / spent:.0f}% of spending",
                  "evidence": {c["category"]: c["amount"] for c in top},
                  "rationale": "These are the largest flexible categories, so a cut here moves the result most.",
                  "next_step": "Set a weekly limit for each and check it every Sunday."})
    loose = _total(c["amount"] for c in cats if c["category"].lower() in ("uncategorised", "other", "misc", "miscellaneous"))
    if loose / spent > 0.15:
        f.append({"priority": "Investigate and improve", "title": f"{100 * loose / spent:.0f}% of spending has no clear category",
                  "evidence": {"uncategorised_amount": round(loose, 2)},
                  "rationale": "Money you cannot name is money you cannot plan.",
                  "next_step": "Tag each spend when you make it."})
    if not flag and run_out_day is None:
        projected_end = balance - pace * days_left - upcoming
        f.append({"priority": "Monitor", "title": "Spending is on pace to last the month",
                  "evidence": {"projected_month_end_balance": round(projected_end, 2)},
                  "rationale": f"At {inr(pace)} a day about {inr(max(projected_end, 0))} remains at month end.",
                  "next_step": "Move part of the expected surplus to savings on the day the next allowance arrives."})

    # ---- this month's savings target
    projected_end = balance - pace * days_left - upcoming
    if goal is not None:
        limit = (available - goal) / days_left if days_left > 0 else None
        reachable = available - goal >= 0
        result["savings_target"] = {
            "target": goal, "projected_month_end_balance": round(projected_end, 2),
            "on_track": bool(projected_end >= goal), "shortfall": round(max(0.0, goal - projected_end), 2),
            "reachable": bool(reachable),
            "daily_limit_to_hit_target": None if limit is None else round(max(limit, 0.0), 2)}
        if goal > 0 and projected_end < goal:
            f.append({"priority": "Investigate and improve",
                      "title": f"The savings target of {inr(goal)} is out of reach at this pace",
                      "evidence": {"target": goal, "projected_month_end_balance": round(projected_end, 2)},
                      "rationale": f"At {inr(pace)} a day the month ends {inr(goal - projected_end)} short of the target.",
                      "next_step": (f"Spend at most {inr(math.floor(limit))} a day to end the month with {inr(goal)} saved."
                                    if reachable and limit is not None else
                                    "The money left is already below the target. Aim to end the month above zero and "
                                    "carry the target into next month.")})

    # ---- a plan to save for
    plan_set_aside, plan_name = 0, None
    if plan is not None:
        plan_name = (plan.get("name") or "").strip() or "Your plan"
        remaining = max(0.0, p_amount - p_saved)
        need = remaining / p_months
        flex_month = spent_flex / today * month_days
        surplus = allowance - (spent_fixed + upcoming + flex_month)       # left each month if nothing changes
        gap = need + (goal or 0) - surplus
        capacity = surplus - (goal or 0) + 0.25 * flex_month
        status = ("Already funded" if remaining == 0 else "On track" if gap <= 0 else
                  "Needs cuts" if flex_month > 0 and gap <= 0.5 * flex_month else "Not realistic at this pace")
        plan_set_aside = _ceil50(need)
        result["plan"] = {
            "name": plan_name, "amount": p_amount, "months": p_months, "saved_so_far": p_saved,
            "remaining": round(remaining, 2), "save_per_month": round(need, 2), "save_per_day": round(need / month_days, 2),
            "monthly_surplus_at_current_pace": round(surplus, 2), "monthly_gap": round(max(gap, 0.0), 2),
            "cut_share_of_flexible": round(gap / flex_month, 4) if gap > 0 and flex_month > 0 else 0.0,
            "months_needed_if_flexible_cut_25pct": (int(math.ceil(remaining / capacity - 1e-9)) if remaining > 0 and capacity > 0 else None),
            "status": status}
        if status == "On track":
            f.append({"priority": "Monitor", "title": f"{plan_name} can be funded on time",
                      "evidence": {"save_per_month": round(need, 2), "months": p_months},
                      "rationale": f"Saving {inr(need)} a month for {_months(p_months)} reaches {inr(p_amount)}.",
                      "next_step": f"Move {inr(plan_set_aside)} aside on the day each allowance arrives."})
        elif status == "Needs cuts":
            f.append({"priority": "Investigate and improve",
                      "title": f"{plan_name} needs {inr(need)} saved every month from now",
                      "evidence": {"save_per_month": round(need, 2), "monthly_gap": round(gap, 2)},
                      "rationale": f"At this month's pace you are {inr(gap)} a month short, "
                                   f"which is {100 * gap / flex_month:.0f}% of your flexible spending.",
                      "next_step": "Follow the budget for next month. It sets the plan money aside first."})
        elif status == "Not realistic at this pace":
            months_25 = result["plan"]["months_needed_if_flexible_cut_25pct"]
            f.append({"priority": "Investigate and improve",
                      "title": f"{plan_name} is not realistic in {_months(p_months)} at this pace",
                      "evidence": {"save_per_month": round(need, 2), "monthly_gap": round(gap, 2)},
                      "rationale": f"It needs {inr(need)} a month, and at this month's pace you are {inr(gap)} a month short.",
                      "next_step": (f"Cut flexible spending by a quarter and it takes about {_months(months_25)}, or lower the amount."
                                    if months_25 else
                                    "Bring this month's spending under the allowance first, then lower the amount or allow more time.")})

    result["next_month_budget"] = _budget(payload, allowance, month_days, today, cats, by_cat, f, plan_name, plan_set_aside)
    return result


def _budget(payload, allowance, month_days, today, cats, by_cat, findings, plan_name=None, plan_amt=0) -> dict:
    """Fixed bills first, then buffer, savings and plan money, then flexible categories scaled to fit."""
    fixed_lines = [{"line": c["category"], "amount": c["amount"] + by_cat[c["category"]].get("upcoming", 0.0), "type": "fixed"}
                   for c in cats if c["fixed"]]
    fixed_lines += [{"line": name, "amount": v["upcoming"], "type": "fixed"}
                    for name, v in by_cat.items() if v["amount"] == 0 and v.get("upcoming")]
    fixed_total = _total(l["amount"] for l in fixed_lines)
    savings = float(payload.get("savings_goal", 0.05 * allowance))
    buffer = float(payload.get("buffer_share", 0.10)) * allowance
    plan_amt = float(plan_amt)
    over = fixed_total + savings + buffer + plan_amt - allowance
    if over > 0:                                              # give up savings first, then the buffer, then the plan
        cut = min(savings, over); savings -= cut; over -= cut
        cut = min(buffer, over); buffer -= cut; over -= cut
        cut = min(plan_amt, over); plan_amt -= cut; over -= cut
        findings.append({"priority": "Investigate and improve", "title": "Fixed bills leave little room for savings",
                         "evidence": {"fixed_bills": round(fixed_total, 2), "allowance": allowance},
                         "rationale": "Fixed bills and the money set aside together exceed the allowance.",
                         "next_step": "Review recurring bills and subscriptions first."})
    pool = max(0.0, allowance - fixed_total - savings - buffer - plan_amt)
    flex = [c for c in cats if not c["fixed"]]
    projected = {c["category"]: c["amount"] / today * month_days for c in flex}
    need = _total(projected.values()) - pool
    alloc = dict(projected)
    if need > 0:
        weight = {c["category"]: (0.5 if c["essential"] else 1.0) * projected[c["category"]] for c in flex}
        remaining, active = need, list(alloc)
        while remaining > 1e-6 and active:                   # share the cut, never below zero
            total_w = _total(weight[k] for k in active)
            spill = 0.0
            for k in list(active):
                cut = remaining * weight[k] / total_w
                if cut >= alloc[k]:
                    spill += cut - alloc[k]; alloc[k] = 0.0; active.remove(k)
                else:
                    alloc[k] -= cut
            remaining = spill
    lines = [{"line": l["line"], "amount": _round50(l["amount"]), "type": "fixed"} for l in fixed_lines]
    lines += [{"line": k, "amount": _round50(v), "type": "flexible",
               "change_vs_current_pace": _round50(v - projected[k])} for k, v in alloc.items()]
    lines.append({"line": "Emergency buffer", "amount": _round50(buffer), "type": "buffer"})
    extra = 0.0 if need > 0 else -need                        # unspent room goes to savings
    savings_line = {"line": "Savings", "amount": _round50(savings + extra), "type": "savings"}
    lines.append(savings_line)
    if plan_name is not None:
        lines.append({"line": f"Plan: {plan_name}", "amount": _round50(plan_amt), "type": "plan"})
    drift = allowance - _total(l["amount"] for l in lines)       # absorb rounding in one line
    target = next((l for l in sorted(lines, key=lambda l: -l["amount"]) if l["type"] == "flexible"), savings_line)
    target["amount"] += drift
    flexible_total = _total(l["amount"] for l in lines if l["type"] == "flexible")
    return {"lines": lines, "total": _total(l["amount"] for l in lines),
            "flexible_per_day": round(flexible_total / month_days, 2),
            "flexible_per_week": round(flexible_total / month_days * 7, 2),
            "method": "Fixed bills are kept. A buffer, savings and any plan money are set aside. Flexible categories start from "
                      "this month's pace and are cut to fit, with essential categories cut at half the rate of the rest."}


def savings_scenarios(monthly: float, months: int, annual_rates=(0.0, 0.06, 0.12)) -> dict:
    """Hypothetical future values of a monthly saving. Rates are illustrations, never forecasts."""
    if monthly < 0 or months <= 0:
        raise InputError("monthly saving must be zero or more and months must be above zero")
    out = []
    for annual in annual_rates:
        r = annual / 12
        value = monthly * months if r == 0 else monthly * ((1 + r) ** months - 1) / r
        out.append({"annual_rate": annual, "value": round(value, 2)})
    return {"paid_in": round(monthly * months, 2), "scenarios": out,
            "note": "Hypothetical rates with end-of-month deposits. Not a forecast and not investment advice."}


__all__ = ["diagnose_student", "savings_scenarios", "InputError", "inr"]
