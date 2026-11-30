"""SQLite-backed intelligent workforce analytics and anomaly detection service."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from database import format_inr, get_db, get_default_site_id, paise_to_rupees
from wage_calculator import calculate_weekly_wages


def get_workforce_insights(
    site_id: Optional[int] = None,
    days: int = 14,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Analyze SQLite attendance, advance, and activity records to generate
    deterministic, factual workforce insights.
    """
    lookback_days = max(7, min(int(days), 60))
    end_dt = date.today()
    start_dt = end_dt - timedelta(days=lookback_days - 1)
    start_str = start_dt.isoformat()
    end_str = end_dt.isoformat()

    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)

        workers = conn.execute(
            "SELECT * FROM workers WHERE site_id = ? AND is_active = 1 ORDER BY full_name ASC",
            (sid,),
        ).fetchall()

        att_rows = conn.execute(
            """
            SELECT worker_id, attendance_date, status, wage_earned_paise
            FROM attendance
            WHERE site_id = ? AND attendance_date BETWEEN ? AND ?
            ORDER BY attendance_date ASC
            """,
            (sid, start_str, end_str),
        ).fetchall()

        adv_rows = conn.execute(
            """
            SELECT id, worker_id, amount_paise, advance_date, notes
            FROM advances
            WHERE site_id = ? AND advance_date BETWEEN ? AND ?
            ORDER BY advance_date ASC, id ASC
            """,
            (sid, start_str, end_str),
        ).fetchall()

        dup_check_rows = conn.execute(
            """
            SELECT worker_id, attendance_date, COUNT(*) AS cnt
            FROM attendance
            WHERE site_id = ?
            GROUP BY worker_id, attendance_date
            HAVING cnt > 1
            """,
            (sid,),
        ).fetchall()

        correction_count = conn.execute(
            """
            SELECT COUNT(*) FROM activity_logs
            WHERE site_id = ? AND (summary LIKE 'Updated %' OR action_type = 'undo')
            """,
            (sid,),
        ).fetchone()[0]

    weekly_report = calculate_weekly_wages(site_id=sid, db_path=db_path)
    weekly_by_worker = {w["worker_id"]: w for w in weekly_report["workers"]}

    att_by_worker: dict[int, list[Any]] = {}
    for row in att_rows:
        att_by_worker.setdefault(int(row["worker_id"]), []).append(row)

    adv_by_worker: dict[int, list[Any]] = {}
    for row in adv_rows:
        adv_by_worker.setdefault(int(row["worker_id"]), []).append(row)

    insights: list[dict[str, Any]] = []
    frequent_absentees: list[dict[str, Any]] = []
    unusual_advances: list[dict[str, Any]] = []
    half_day_heavy: list[dict[str, Any]] = []
    inactive_roster: list[dict[str, Any]] = []

    total_logged = len(att_rows)
    total_present_equiv = sum(
        1.0 if r["status"] == "full_day" else (0.5 if r["status"] == "half_day" else 0.0) for r in att_rows
    )
    attendance_rate = round((total_present_equiv / total_logged) * 100, 1) if total_logged > 0 else 0.0

    for w in workers:
        wid = int(w["id"])
        name = w["full_name"]
        role = w["job_role"]
        daily_wage_paise = int(w["daily_wage_paise"])
        w_att = att_by_worker.get(wid, [])
        w_adv = adv_by_worker.get(wid, [])

        full_days = sum(1 for r in w_att if r["status"] == "full_day")
        half_days = sum(1 for r in w_att if r["status"] == "half_day")
        absent_days = sum(1 for r in w_att if r["status"] == "absent")
        logged_days = len(w_att)

        # 1. Frequent absenteeism or consecutive absences
        consecutive_absent = 0
        max_consecutive_absent = 0
        for r in w_att:
            if r["status"] == "absent":
                consecutive_absent += 1
                max_consecutive_absent = max(max_consecutive_absent, consecutive_absent)
            else:
                consecutive_absent = 0

        abs_pct = round((absent_days / logged_days) * 100, 1) if logged_days > 0 else 0.0
        if absent_days >= 2 or (logged_days >= 3 and abs_pct >= 30.0):
            item = {
                "worker_id": wid,
                "worker_name": name,
                "job_role": role,
                "absent_days": absent_days,
                "logged_days": logged_days,
                "absence_rate_pct": abs_pct,
                "consecutive_absent": max_consecutive_absent,
            }
            frequent_absentees.append(item)
            insights.append(
                {
                    "id": f"absent-{wid}",
                    "category": "absenteeism",
                    "severity": "warning",
                    "title": f"Frequent absenteeism: {name} ({role})",
                    "detail": f"{absent_days} absent day(s) out of {logged_days} logged days ({abs_pct}%) in the past {lookback_days} days.",
                    "worker_id": wid,
                }
            )

        # 2. Unusual attendance patterns: heavy half-day pattern or zero logs
        if half_days >= 2 and half_days >= full_days:
            half_day_heavy.append(
                {"worker_id": wid, "worker_name": name, "job_role": role, "half_days": half_days, "full_days": full_days}
            )
            insights.append(
                {
                    "id": f"halfday-{wid}",
                    "category": "pattern",
                    "severity": "info",
                    "title": f"High half-day pattern: {name}",
                    "detail": f"{half_days} half day(s) vs {full_days} full day(s) logged in the last {lookback_days} days.",
                    "worker_id": wid,
                }
            )

        if logged_days == 0:
            inactive_roster.append({"worker_id": wid, "worker_name": name, "job_role": role})
            insights.append(
                {
                    "id": f"unlogged-{wid}",
                    "category": "pattern",
                    "severity": "info",
                    "title": f"No recent logs: {name} ({role})",
                    "detail": f"Active worker has 0 attendance entries over the past {lookback_days} days.",
                    "worker_id": wid,
                }
            )

        # 3. Unusual cash advance transactions
        w_week = weekly_by_worker.get(wid)
        if w_week:
            gross_paise = int(w_week["gross_earnings_paise"])
            adv_paise = int(w_week["total_advances_paise"])
            net_paise = int(w_week["net_payable_paise"])
            if net_paise < 0:
                unusual_advances.append(
                    {
                        "worker_id": wid,
                        "worker_name": name,
                        "job_role": role,
                        "advances": paise_to_rupees(adv_paise),
                        "gross": paise_to_rupees(gross_paise),
                        "net": paise_to_rupees(net_paise),
                        "reason": "Overdrawn balance (advances exceed gross earnings)",
                    }
                )
                insights.append(
                    {
                        "id": f"adv-neg-{wid}",
                        "category": "advance",
                        "severity": "warning",
                        "title": f"Overdrawn advance balance: {name}",
                        "detail": f"Weekly advances ({format_inr(adv_paise)}) exceed gross wages ({format_inr(gross_paise)}); net balance is {format_inr(net_paise)}.",
                        "worker_id": wid,
                    }
                )
            elif gross_paise > 0 and adv_paise > (gross_paise * 0.5):
                unusual_advances.append(
                    {
                        "worker_id": wid,
                        "worker_name": name,
                        "job_role": role,
                        "advances": paise_to_rupees(adv_paise),
                        "gross": paise_to_rupees(gross_paise),
                        "net": paise_to_rupees(net_paise),
                        "reason": "Advances exceed 50% of weekly gross wages",
                    }
                )
                insights.append(
                    {
                        "id": f"adv-high-{wid}",
                        "category": "advance",
                        "severity": "warning",
                        "title": f"High advance ratio: {name}",
                        "detail": f"Weekly advances ({format_inr(adv_paise)}) are over 50% of gross earnings ({format_inr(gross_paise)}).",
                        "worker_id": wid,
                    }
                )

        # Single advance exceeding 2x daily wage or multiple advances same date
        by_adv_date: dict[str, int] = {}
        for ad in w_adv:
            amt_p = int(ad["amount_paise"])
            d_str = ad["advance_date"]
            by_adv_date[d_str] = by_adv_date.get(d_str, 0) + 1
            if amt_p > daily_wage_paise * 2:
                insights.append(
                    {
                        "id": f"adv-large-{ad['id']}",
                        "category": "advance",
                        "severity": "warning",
                        "title": f"Large single advance: {name}",
                        "detail": f"{format_inr(amt_p)} issued on {d_str} exceeds 2× daily rate ({format_inr(daily_wage_paise)}).",
                        "worker_id": wid,
                    }
                )
        for d_str, cnt in by_adv_date.items():
            if cnt >= 2:
                insights.append(
                    {
                        "id": f"adv-multi-{wid}-{d_str}",
                        "category": "advance",
                        "severity": "info",
                        "title": f"Multiple advances on {d_str}: {name}",
                        "detail": f"{cnt} separate cash advance transactions were logged for {name} on {d_str}.",
                        "worker_id": wid,
                    }
                )

    # 4. Duplicate attendance check
    if len(dup_check_rows) == 0:
        insights.append(
            {
                "id": "dup-clean",
                "category": "integrity",
                "severity": "success",
                "title": "Zero duplicate attendance records",
                "detail": f"Database integrity verified across all active workers ({int(correction_count)} correction/undo log(s) audited).",
                "worker_id": None,
            }
        )
    else:
        insights.append(
            {
                "id": "dup-found",
                "category": "integrity",
                "severity": "warning",
                "title": f"{len(dup_check_rows)} duplicate attendance conflict(s) detected",
                "detail": "Please review worker attendance logs.",
                "worker_id": None,
            }
        )

    return {
        "site_id": sid,
        "period_start": start_str,
        "period_end": end_str,
        "insights": insights,
        "metrics": {
            "active_workers": len(workers),
            "attendance_rate_pct": attendance_rate,
            "frequent_absentees": frequent_absentees,
            "unusual_advances": unusual_advances,
            "half_day_heavy": half_day_heavy,
            "inactive_roster": inactive_roster,
            "duplicate_conflicts": len(dup_check_rows),
            "correction_events": int(correction_count),
        },
    }
