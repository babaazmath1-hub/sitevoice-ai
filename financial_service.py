"""Financial intelligence, cash planning, site cost comparison, and what-if simulation service."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional

from database import (
    format_inr,
    get_db,
    get_default_site_id,
    paise_to_rupees,
    rupees_to_paise,
    validate_iso_date,
)
from wage_calculator import calculate_weekly_wages, default_week_range


def _month_bounds(ref_date: date) -> tuple[str, str]:
    """Return calendar month start and end date strings for ref_date."""
    start = ref_date.replace(day=1)
    if start.month == 12:
        next_month = start.replace(year=start.year + 1, month=1, day=1)
    else:
        next_month = start.replace(month=start.month + 1, day=1)
    end = next_month - timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _shift_month(ref_date: date, months_back: int) -> date:
    """Return the first day of the month N months prior to ref_date."""
    y = ref_date.year
    m = ref_date.month - months_back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def get_site_cost_comparison(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Compare labour expenses, worker counts, weekly and monthly costs across all sites.
    Uses calculate_weekly_wages so weekly calculations match the main wage engine 100%.
    """
    today = date.today()
    default_start, default_end = default_week_range(today)
    week_start = validate_iso_date(start_date or default_start)
    week_end = validate_iso_date(end_date or default_end)
    month_start, month_end = _month_bounds(today)

    with get_db(db_path) as conn:
        sites = conn.execute("SELECT * FROM sites ORDER BY id ASC").fetchall()

    site_rows: list[dict[str, Any]] = []
    for s in sites:
        sid = int(s["id"])
        weekly = calculate_weekly_wages(start_date=week_start, end_date=week_end, site_id=sid, db_path=db_path)
        monthly = calculate_weekly_wages(start_date=month_start, end_date=month_end, site_id=sid, db_path=db_path)

        with get_db(db_path) as conn:
            active_workers = conn.execute(
                "SELECT COUNT(*) FROM workers WHERE site_id = ? AND is_active = 1", (sid,)
            ).fetchone()[0]
            all_att_gross = conn.execute(
                "SELECT COALESCE(SUM(wage_earned_paise), 0) FROM attendance WHERE site_id = ?", (sid,)
            ).fetchone()[0]
            all_adv = conn.execute(
                "SELECT COALESCE(SUM(amount_paise), 0) FROM advances WHERE site_id = ?", (sid,)
            ).fetchone()[0]
            paid_paise = conn.execute(
                "SELECT COALESCE(SUM(paid_amount_paise), 0) FROM payout_statuses WHERE site_id = ? AND status = 'paid'",
                (sid,),
            ).fetchone()[0]

        w_tot = weekly["totals"]
        m_tot = monthly["totals"]
        total_gross_p = int(all_att_gross)
        total_adv_p = int(all_adv)
        paid_p = int(paid_paise)
        unpaid_p = max(total_gross_p - total_adv_p - paid_p, 0)

        site_rows.append(
            {
                "site_id": sid,
                "site_name": s["name"],
                "location": s["location"],
                "active_workers": int(active_workers),
                "weekly_gross": w_tot["gross_earnings"],
                "weekly_gross_paise": w_tot["gross_earnings_paise"],
                "weekly_gross_formatted": w_tot["gross_earnings_formatted"],
                "weekly_advances": w_tot["total_advances"],
                "weekly_advances_formatted": w_tot["total_advances_formatted"],
                "weekly_net": w_tot["net_payable"],
                "weekly_net_paise": w_tot["net_payable_paise"],
                "weekly_net_formatted": w_tot["net_payable_formatted"],
                "monthly_gross": m_tot["gross_earnings"],
                "monthly_gross_paise": m_tot["gross_earnings_paise"],
                "monthly_gross_formatted": m_tot["gross_earnings_formatted"],
                "monthly_advances": m_tot["total_advances"],
                "monthly_advances_formatted": m_tot["total_advances_formatted"],
                "monthly_net": m_tot["net_payable"],
                "monthly_net_paise": m_tot["net_payable_paise"],
                "monthly_net_formatted": m_tot["net_payable_formatted"],
                "total_labour_cost": paise_to_rupees(total_gross_p),
                "total_labour_cost_paise": total_gross_p,
                "total_labour_cost_formatted": format_inr(total_gross_p),
                "total_advances": paise_to_rupees(total_adv_p),
                "total_advances_formatted": format_inr(total_adv_p),
                "paid_wages": paise_to_rupees(paid_p),
                "paid_wages_formatted": format_inr(paid_p),
                "unpaid_wages": paise_to_rupees(unpaid_p),
                "unpaid_wages_formatted": format_inr(unpaid_p),
            }
        )

    highest_site = None
    if site_rows:
        non_zero = [r for r in site_rows if r["total_labour_cost_paise"] > 0 or r["weekly_gross_paise"] > 0]
        if non_zero:
            highest_site = max(non_zero, key=lambda r: (r["total_labour_cost_paise"], r["weekly_gross_paise"]))

    return {
        "week_period": {"start": week_start, "end": week_end},
        "month_period": {"start": month_start, "end": month_end},
        "sites": site_rows,
        "highest_cost_site": highest_site,
    }


def get_financial_dashboard(
    site_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Build complete SQLite-backed financial intelligence report:
    - Financial summary KPIs (all-time, monthly, and weekly)
    - Weekly wage liability using calculate_weekly_wages()
    - Cash planning (actual unpaid obligations vs transparent estimates)
    - Site-wise cost comparison
    """
    today = date.today()
    default_start, default_end = default_week_range(today)
    week_start = validate_iso_date(start_date or default_start)
    week_end = validate_iso_date(end_date or default_end)
    if week_start > week_end:
        raise ValueError("Start date cannot be after end date.")

    weekly_report = calculate_weekly_wages(start_date=week_start, end_date=week_end, site_id=site_id, db_path=db_path)
    sid = int(weekly_report["site"]["id"])

    # Weekly paid vs unpaid directly from weekly_report + payout_statuses
    weekly_paid_paise = sum(
        max(int(w["net_payable_paise"]), 0) for w in weekly_report["workers"] if w["payment_status"] == "paid"
    )
    weekly_unpaid_paise = sum(
        max(int(w["net_payable_paise"]), 0) for w in weekly_report["workers"] if w["payment_status"] != "paid"
    )
    weekly_settled_advances_paise = sum(
        int(w["total_advances_paise"]) for w in weekly_report["workers"] if w["payment_status"] == "paid"
    )

    with get_db(db_path) as conn:
        all_gross_paise = int(
            conn.execute("SELECT COALESCE(SUM(wage_earned_paise), 0) FROM attendance WHERE site_id = ?", (sid,)).fetchone()[0]
        )
        all_advances_paise = int(
            conn.execute("SELECT COALESCE(SUM(amount_paise), 0) FROM advances WHERE site_id = ?", (sid,)).fetchone()[0]
        )
        all_paid_paise = int(
            conn.execute(
                "SELECT COALESCE(SUM(paid_amount_paise), 0) FROM payout_statuses WHERE site_id = ? AND status = 'paid'",
                (sid,),
            ).fetchone()[0]
        )
        paid_periods = conn.execute(
            "SELECT DISTINCT worker_id, period_start, period_end FROM payout_statuses WHERE site_id = ? AND status = 'paid'",
            (sid,),
        ).fetchall()

        settled_adv_paise = 0
        for pp in paid_periods:
            row_adv = conn.execute(
                """
                SELECT COALESCE(SUM(amount_paise), 0) FROM advances
                WHERE site_id = ? AND worker_id = ? AND advance_date BETWEEN ? AND ?
                """,
                (sid, int(pp["worker_id"]), pp["period_start"], pp["period_end"]),
            ).fetchone()[0]
            settled_adv_paise += int(row_adv)

        active_workers = conn.execute(
            "SELECT id, full_name, job_role, daily_wage_paise FROM workers WHERE site_id = ? AND is_active = 1",
            (sid,),
        ).fetchall()

    # Exact integer paise accounting:
    # Net wages payable overall = total gross labour earned - total advances given
    total_wages_payable_paise = all_gross_paise - all_advances_paise
    total_unpaid_paise = max(total_wages_payable_paise - all_paid_paise, 0)
    outstanding_advances_paise = max(all_advances_paise - settled_adv_paise, 0)

    # Monthly summary (current month + prior 2 months)
    monthly_series: list[dict[str, Any]] = []
    for m_back in (2, 1, 0):
        m_ref = _shift_month(today, m_back)
        m_start, m_end = _month_bounds(m_ref)
        m_rep = calculate_weekly_wages(start_date=m_start, end_date=m_end, site_id=sid, db_path=db_path)
        mt = m_rep["totals"]
        monthly_series.append(
            {
                "month": m_ref.strftime("%b %Y"),
                "period_start": m_start,
                "period_end": m_end,
                "gross_wages": mt["gross_earnings"],
                "gross_wages_paise": mt["gross_earnings_paise"],
                "gross_wages_formatted": mt["gross_earnings_formatted"],
                "advances": mt["total_advances"],
                "advances_paise": mt["total_advances_paise"],
                "advances_formatted": mt["total_advances_formatted"],
                "net_payable": mt["net_payable"],
                "net_payable_paise": mt["net_payable_paise"],
                "net_payable_formatted": mt["net_payable_formatted"],
            }
        )
    current_month = monthly_series[-1]

    # Historical weekly expenses (4 consecutive 7-day periods ending on week_end)
    weekly_history: list[dict[str, Any]] = []
    end_dt = date.fromisoformat(week_end)
    for w_back in (3, 2, 1, 0):
        w_e = end_dt - timedelta(days=w_back * 7)
        w_s = w_e - timedelta(days=6)
        w_rep = calculate_weekly_wages(start_date=w_s.isoformat(), end_date=w_e.isoformat(), site_id=sid, db_path=db_path)
        wt = w_rep["totals"]
        weekly_history.append(
            {
                "label": f"{w_s.strftime('%d %b')}–{w_e.strftime('%d %b')}",
                "period_start": w_s.isoformat(),
                "period_end": w_e.isoformat(),
                "gross_wages": wt["gross_earnings"],
                "gross_wages_paise": wt["gross_earnings_paise"],
                "gross_wages_formatted": wt["gross_earnings_formatted"],
                "advances": wt["total_advances"],
                "advances_formatted": wt["total_advances_formatted"],
                "net_payable": wt["net_payable"],
                "net_payable_formatted": wt["net_payable_formatted"],
            }
        )

    # Cash planning: separate actual obligations from next-period estimate
    # Estimate next week from active workers * 6 days * observed 7-day attendance rate (default 100% if no logs yet)
    daily_roster_paise = sum(int(w["daily_wage_paise"]) for w in active_workers)
    w_tot = weekly_report["totals"]
    logged_slots = w_tot["full_days"] + w_tot["half_days"] + w_tot["absent_days"]
    if logged_slots > 0:
        present_equiv = Decimal(w_tot["full_days"]) + (Decimal(w_tot["half_days"]) * Decimal("0.5"))
        observed_rate = (present_equiv / Decimal(logged_slots)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        estimate_basis = f"Estimated from {len(active_workers)} active workers × 6 days × {int(observed_rate * 100)}% observed attendance rate."
    elif len(active_workers) > 0:
        observed_rate = Decimal("1.00")
        estimate_basis = f"Estimated assuming full attendance across {len(active_workers)} active workers × 6 days (no recent logs)."
    else:
        observed_rate = Decimal("0.00")
        estimate_basis = "No active workers registered to estimate next period wages."

    next_period_est_paise = int(
        (Decimal(daily_roster_paise) * Decimal("6") * observed_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )

    site_comparison = get_site_cost_comparison(start_date=week_start, end_date=week_end, db_path=db_path)

    return {
        "site": weekly_report["site"],
        "period": {"start": week_start, "end": week_end},
        "summary": {
            "total_labour_cost": paise_to_rupees(all_gross_paise),
            "total_labour_cost_paise": all_gross_paise,
            "total_labour_cost_formatted": format_inr(all_gross_paise),
            "total_advances_given": paise_to_rupees(all_advances_paise),
            "total_advances_given_paise": all_advances_paise,
            "total_advances_given_formatted": format_inr(all_advances_paise),
            "outstanding_advances": paise_to_rupees(outstanding_advances_paise),
            "outstanding_advances_paise": outstanding_advances_paise,
            "outstanding_advances_formatted": format_inr(outstanding_advances_paise),
            "total_wages_payable": paise_to_rupees(total_wages_payable_paise),
            "total_wages_payable_paise": total_wages_payable_paise,
            "total_wages_payable_formatted": format_inr(total_wages_payable_paise),
            "paid_wages": paise_to_rupees(all_paid_paise),
            "paid_wages_paise": all_paid_paise,
            "paid_wages_formatted": format_inr(all_paid_paise),
            "unpaid_wages": paise_to_rupees(total_unpaid_paise),
            "unpaid_wages_paise": total_unpaid_paise,
            "unpaid_wages_formatted": format_inr(total_unpaid_paise),
            "monthly_labour_cost": current_month["gross_wages"],
            "monthly_labour_cost_formatted": current_month["gross_wages_formatted"],
            "monthly_net_payable": current_month["net_payable"],
            "monthly_net_payable_formatted": current_month["net_payable_formatted"],
        },
        "weekly_liability": {
            "period_start": week_start,
            "period_end": week_end,
            "expected_gross": w_tot["gross_earnings"],
            "expected_gross_paise": w_tot["gross_earnings_paise"],
            "expected_gross_formatted": w_tot["gross_earnings_formatted"],
            "advances_deducted": w_tot["total_advances"],
            "advances_deducted_paise": w_tot["total_advances_paise"],
            "advances_deducted_formatted": w_tot["total_advances_formatted"],
            "net_payable": w_tot["net_payable"],
            "net_payable_paise": w_tot["net_payable_paise"],
            "net_payable_formatted": w_tot["net_payable_formatted"],
            "paid_amount": paise_to_rupees(weekly_paid_paise),
            "paid_amount_paise": weekly_paid_paise,
            "paid_amount_formatted": format_inr(weekly_paid_paise),
            "unpaid_amount": paise_to_rupees(weekly_unpaid_paise),
            "unpaid_amount_paise": weekly_unpaid_paise,
            "unpaid_amount_formatted": format_inr(weekly_unpaid_paise),
            "settled_advances_formatted": format_inr(weekly_settled_advances_paise),
            "workers": weekly_report["workers"],
        },
        "cash_planning": {
            "actual_upcoming_obligation": paise_to_rupees(weekly_unpaid_paise),
            "actual_upcoming_obligation_formatted": format_inr(weekly_unpaid_paise),
            "actual_total_unpaid": paise_to_rupees(total_unpaid_paise),
            "actual_total_unpaid_formatted": format_inr(total_unpaid_paise),
            "actual_outstanding_advances": paise_to_rupees(outstanding_advances_paise),
            "actual_outstanding_advances_formatted": format_inr(outstanding_advances_paise),
            "estimated_next_payout": paise_to_rupees(next_period_est_paise),
            "estimated_next_payout_paise": next_period_est_paise,
            "estimated_next_payout_formatted": format_inr(next_period_est_paise),
            "estimate_basis": estimate_basis,
            "weekly_history": weekly_history,
            "monthly_history": monthly_series,
        },
        "site_comparison": site_comparison,
    }


def simulate_what_if_scenario(
    *,
    site_id: Optional[int] = None,
    additional_workers: int = 0,
    additional_worker_daily_wage: Optional[float] = None,
    wage_increase_pct: float = 0.0,
    daily_wage_delta: float = 0.0,
    working_days: float = 6.0,
    attendance_rate_pct: float = 100.0,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Read-only What-If Cost Simulator.
    Computes exact Decimal/paise financial projections without writing to SQLite.
    """
    add_workers = int(additional_workers or 0)
    if add_workers < -500 or add_workers > 500:
        raise ValueError("additional_workers must be between -500 and 500.")
    w_days = Decimal(str(working_days))
    if w_days < 0 or w_days > Decimal("31"):
        raise ValueError("working_days must be between 0 and 31.")
    att_pct = Decimal(str(attendance_rate_pct))
    if att_pct < 0 or att_pct > Decimal("100"):
        raise ValueError("attendance_rate_pct must be between 0 and 100.")
    pct_inc = Decimal(str(wage_increase_pct))
    if pct_inc < Decimal("-90") or pct_inc > Decimal("500"):
        raise ValueError("wage_increase_pct must be between -90% and 500%.")
    delta_paise = rupees_to_paise(daily_wage_delta or 0)

    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        workers = conn.execute(
            "SELECT id, full_name, job_role, daily_wage_paise FROM workers WHERE site_id = ? AND is_active = 1",
            (sid,),
        ).fetchall()

    current_count = len(workers)
    current_daily_sum_paise = sum(int(w["daily_wage_paise"]) for w in workers)
    avg_daily_paise = int(
        (Decimal(current_daily_sum_paise) / Decimal(current_count)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    ) if current_count > 0 else rupees_to_paise(700)

    if additional_worker_daily_wage is not None and str(additional_worker_daily_wage).strip() != "":
        add_rate_paise = rupees_to_paise(additional_worker_daily_wage)
        if add_rate_paise <= 0:
            raise ValueError("additional_worker_daily_wage must be greater than zero.")
    else:
        add_rate_paise = avg_daily_paise

    # Baseline for the selected working_days at 100% attendance of current roster
    baseline_period_paise = int(
        (Decimal(current_daily_sum_paise) * w_days).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )

    # Simulated adjusted daily wage for existing workers
    factor = Decimal("1") + (pct_inc / Decimal("100"))
    adjusted_existing_daily_paise = 0
    for w in workers:
        new_rate = (Decimal(int(w["daily_wage_paise"])) * factor) + Decimal(delta_paise)
        adjusted_existing_daily_paise += max(int(new_rate.quantize(Decimal("1"), rounding=ROUND_HALF_UP)), 0)

    # Simulated additional workers (support negative add_workers down to 0 total)
    effective_add_workers = max(add_workers, -current_count)
    if effective_add_workers >= 0:
        added_daily_paise = effective_add_workers * add_rate_paise
        simulated_daily_total_paise = adjusted_existing_daily_paise + added_daily_paise
    else:
        # Removing workers scales proportionally using average rate
        remaining_ratio = Decimal(current_count + effective_add_workers) / Decimal(max(current_count, 1))
        simulated_daily_total_paise = int(
            (Decimal(adjusted_existing_daily_paise) * remaining_ratio).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )

    att_factor = att_pct / Decimal("100")
    simulated_period_paise = int(
        (Decimal(simulated_daily_total_paise) * w_days * att_factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    delta_cost_paise = simulated_period_paise - baseline_period_paise
    monthly_projection_paise = simulated_period_paise * 4

    # Also include actual current 7-day cost for transparent comparison
    actual_week = calculate_weekly_wages(site_id=sid, db_path=db_path)

    return {
        "saved_to_db": False,
        "simulation_only": True,
        "site_id": sid,
        "inputs": {
            "additional_workers": add_workers,
            "additional_worker_daily_wage": paise_to_rupees(add_rate_paise),
            "wage_increase_pct": float(pct_inc),
            "daily_wage_delta": paise_to_rupees(delta_paise),
            "working_days": float(w_days),
            "attendance_rate_pct": float(att_pct),
        },
        "baseline": {
            "worker_count": current_count,
            "avg_daily_wage": paise_to_rupees(avg_daily_paise),
            "avg_daily_wage_formatted": format_inr(avg_daily_paise),
            "baseline_period_cost": paise_to_rupees(baseline_period_paise),
            "baseline_period_cost_formatted": format_inr(baseline_period_paise),
            "actual_last_7d_gross": actual_week["totals"]["gross_earnings"],
            "actual_last_7d_gross_formatted": actual_week["totals"]["gross_earnings_formatted"],
        },
        "simulated": {
            "worker_count": max(current_count + effective_add_workers, 0),
            "daily_payroll": paise_to_rupees(simulated_daily_total_paise),
            "daily_payroll_formatted": format_inr(simulated_daily_total_paise),
            "period_cost": paise_to_rupees(simulated_period_paise),
            "period_cost_paise": simulated_period_paise,
            "period_cost_formatted": format_inr(simulated_period_paise),
            "delta_vs_baseline": paise_to_rupees(delta_cost_paise),
            "delta_vs_baseline_paise": delta_cost_paise,
            "delta_vs_baseline_formatted": format_inr(delta_cost_paise),
            "four_week_projection": paise_to_rupees(monthly_projection_paise),
            "four_week_projection_formatted": format_inr(monthly_projection_paise),
        },
    }
