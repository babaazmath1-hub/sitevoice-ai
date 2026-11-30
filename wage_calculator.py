"""Decimal-safe weekly wage calculation engine and voice payout summary generator."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Optional

from audit_service import write_audit_log
from database import (
    format_inr,
    get_db,
    get_default_site_id,
    log_activity,
    paise_to_decimal,
    paise_to_rupees,
    utc_now_iso,
    validate_iso_date,
)


def default_week_range(ref_date: Optional[date] = None) -> tuple[str, str]:
    """Return rolling 7-day site payout window ending on ref_date (default today)."""
    end_dt = ref_date or date.today()
    start_dt = end_dt - timedelta(days=6)
    return start_dt.isoformat(), end_dt.isoformat()


def _format_spoken_rupees(paise: int) -> str:
    """Format rupees cleanly for Text-to-Speech pronunciation."""
    dec = paise_to_decimal(paise)
    if dec == dec.to_integral_value():
        return f"{int(dec):,} rupees"
    return f"{dec:.2f} rupees"


def calculate_weekly_wages(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    site_id: Optional[int] = None,
    worker_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Calculate dynamic weekly wages from SQLite attendance and advance records.

    Formula (in exact integer paise):
        Full-day earnings = sum of full_day wages (Daily wage * Full days)
        Half-day earnings = sum of half_day wages (Daily wage * Half days * 0.5)
        Gross earnings    = Full-day earnings + Half-day earnings
        Net payable       = Gross earnings - Advances
    """
    default_start, default_end = default_week_range()
    period_start = validate_iso_date(start_date or default_start)
    period_end = validate_iso_date(end_date or default_end)

    if period_start > period_end:
        raise ValueError("Start date cannot be after end date.")

    with get_db(db_path) as conn:
        if site_id is not None:
            sid = int(site_id)
        elif worker_id is not None:
            w_site = conn.execute("SELECT site_id FROM workers WHERE id = ?", (worker_id,)).fetchone()
            sid = int(w_site["site_id"]) if w_site else get_default_site_id(conn)
        else:
            sid = get_default_site_id(conn)

        worker_clauses = ["site_id = ?", "is_active = 1"]
        worker_params: list[Any] = [sid]
        if worker_id:
            worker_clauses = ["site_id = ?", "id = ?"]
            worker_params = [sid, worker_id]

        workers = conn.execute(
            f"SELECT * FROM workers WHERE {' AND '.join(worker_clauses)} ORDER BY full_name ASC, id ASC",
            worker_params,
        ).fetchall()

        att_rows = conn.execute(
            """
            SELECT worker_id, attendance_date, status, wage_earned_paise, source
            FROM attendance
            WHERE site_id = ? AND attendance_date BETWEEN ? AND ?
            ORDER BY attendance_date ASC
            """,
            (sid, period_start, period_end),
        ).fetchall()

        adv_rows = conn.execute(
            """
            SELECT id, worker_id, amount_paise, advance_date, notes
            FROM advances
            WHERE site_id = ? AND advance_date BETWEEN ? AND ?
            ORDER BY advance_date ASC, id ASC
            """,
            (sid, period_start, period_end),
        ).fetchall()

        payout_rows = conn.execute(
            """
            SELECT worker_id, status, paid_amount_paise, paid_at
            FROM payout_statuses
            WHERE site_id = ? AND period_start = ? AND period_end = ?
            """,
            (sid, period_start, period_end),
        ).fetchall()

        payout_map = {int(p["worker_id"]): p for p in payout_rows}

        att_by_worker: dict[int, list[Any]] = {}
        for a in att_rows:
            att_by_worker.setdefault(int(a["worker_id"]), []).append(a)

        adv_by_worker: dict[int, list[Any]] = {}
        for ad in adv_rows:
            adv_by_worker.setdefault(int(ad["worker_id"]), []).append(ad)

        worker_summaries: list[dict[str, Any]] = []
        total_gross_paise = 0
        total_advances_paise = 0
        total_net_paise = 0
        total_full_days = 0
        total_half_days = 0
        total_absent_days = 0

        for w in workers:
            wid = int(w["id"])
            daily_wage_paise = int(w["daily_wage_paise"])
            w_att = att_by_worker.get(wid, [])
            w_adv = adv_by_worker.get(wid, [])

            full_days = sum(1 for r in w_att if r["status"] == "full_day")
            half_days = sum(1 for r in w_att if r["status"] == "half_day")
            absent_days = sum(1 for r in w_att if r["status"] == "absent")
            working_days_dec = Decimal(full_days) + (Decimal(half_days) * Decimal("0.5"))

            full_earnings_paise = sum(int(r["wage_earned_paise"]) for r in w_att if r["status"] == "full_day")
            half_earnings_paise = sum(int(r["wage_earned_paise"]) for r in w_att if r["status"] == "half_day")
            gross_paise = full_earnings_paise + half_earnings_paise
            advances_paise = sum(int(r["amount_paise"]) for r in w_adv)
            net_paise = gross_paise - advances_paise

            payout_rec = payout_map.get(wid)
            payment_status = payout_rec["status"] if payout_rec else "pending"
            paid_at = payout_rec["paid_at"] if payout_rec else ""

            total_gross_paise += gross_paise
            total_advances_paise += advances_paise
            total_net_paise += net_paise
            total_full_days += full_days
            total_half_days += half_days
            total_absent_days += absent_days

            worker_summaries.append(
                {
                    "worker_id": wid,
                    "worker_code": w["worker_code"],
                    "worker_name": w["full_name"],
                    "spoken_name": w["spoken_name"],
                    "job_role": w["job_role"],
                    "daily_wage": paise_to_rupees(daily_wage_paise),
                    "daily_wage_formatted": format_inr(daily_wage_paise),
                    "working_days": float(working_days_dec),
                    "full_days": full_days,
                    "half_days": half_days,
                    "absent_days": absent_days,
                    "full_day_earnings": paise_to_rupees(full_earnings_paise),
                    "full_day_earnings_formatted": format_inr(full_earnings_paise),
                    "half_day_earnings": paise_to_rupees(half_earnings_paise),
                    "half_day_earnings_formatted": format_inr(half_earnings_paise),
                    "gross_earnings": paise_to_rupees(gross_paise),
                    "gross_earnings_paise": gross_paise,
                    "gross_earnings_formatted": format_inr(gross_paise),
                    "total_advances": paise_to_rupees(advances_paise),
                    "total_advances_paise": advances_paise,
                    "total_advances_formatted": format_inr(advances_paise),
                    "net_payable": paise_to_rupees(net_paise),
                    "net_payable_paise": net_paise,
                    "net_payable_formatted": format_inr(net_paise),
                    "payment_status": payment_status,
                    "paid_at": paid_at,
                    "daily_breakdown": [
                        {
                            "date": r["attendance_date"],
                            "day": date.fromisoformat(r["attendance_date"]).strftime("%a"),
                            "status": r["status"],
                            "wage_earned": paise_to_rupees(int(r["wage_earned_paise"])),
                            "wage_earned_formatted": format_inr(int(r["wage_earned_paise"])),
                        }
                        for r in w_att
                    ],
                    "advance_breakdown": [
                        {
                            "id": int(ad["id"]),
                            "date": ad["advance_date"],
                            "amount": paise_to_rupees(int(ad["amount_paise"])),
                            "amount_formatted": format_inr(int(ad["amount_paise"])),
                            "notes": ad["notes"],
                        }
                        for ad in w_adv
                    ],
                }
            )

        site_row = conn.execute("SELECT name, location, supervisor_name FROM sites WHERE id = ?", (sid,)).fetchone()

        return {
            "site": {
                "id": sid,
                "name": site_row["name"] if site_row else "Site",
                "location": site_row["location"] if site_row else "",
                "supervisor_name": site_row["supervisor_name"] if site_row else "",
            },
            "period_start": period_start,
            "period_end": period_end,
            "workers": worker_summaries,
            "totals": {
                "worker_count": len(worker_summaries),
                "full_days": total_full_days,
                "half_days": total_half_days,
                "absent_days": total_absent_days,
                "gross_earnings": paise_to_rupees(total_gross_paise),
                "gross_earnings_paise": total_gross_paise,
                "gross_earnings_formatted": format_inr(total_gross_paise),
                "total_advances": paise_to_rupees(total_advances_paise),
                "total_advances_paise": total_advances_paise,
                "total_advances_formatted": format_inr(total_advances_paise),
                "net_payable": paise_to_rupees(total_net_paise),
                "net_payable_paise": total_net_paise,
                "net_payable_formatted": format_inr(total_net_paise),
            },
        }


class DuplicatePaymentError(ValueError):
    """Raised when attempting to mark an already-paid worker period as paid again."""

    def __init__(self, message: str, existing: dict[str, Any]):
        super().__init__(message)
        self.existing = existing


def set_payout_status(
    worker_id: int,
    period_start: str,
    period_end: str,
    status: str,
    allow_update: bool = False,
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Mark a worker's weekly payout as paid or pending.
    Prevents accidental duplicate payment records when already marked paid unless allow_update=True.
    """
    if status not in ("paid", "pending"):
        raise ValueError("Payment status must be 'paid' or 'pending'.")

    period_start = validate_iso_date(period_start)
    period_end = validate_iso_date(period_end)
    report = calculate_weekly_wages(start_date=period_start, end_date=period_end, worker_id=worker_id, db_path=db_path)
    if not report["workers"]:
        raise ValueError(f"Worker ID {worker_id} not found.")

    w_summary = report["workers"][0]
    net_paise = int(w_summary["net_payable_paise"])
    now_iso = utc_now_iso() if status == "paid" else ""

    with get_db(db_path) as conn:
        site_id = int(report["site"]["id"])
        existing = conn.execute(
            """
            SELECT * FROM payout_statuses
            WHERE worker_id = ? AND site_id = ? AND period_start = ? AND period_end = ?
            """,
            (worker_id, site_id, period_start, period_end),
        ).fetchone()

        if existing and existing["status"] == "paid" and status == "paid" and not allow_update:
            raise DuplicatePaymentError(
                f"{w_summary['worker_name']} is already marked PAID ({format_inr(int(existing['paid_amount_paise']))}) "
                f"for {period_start} to {period_end}. Duplicate payment blocked.",
                existing=dict(existing),
            )

        conn.execute(
            """
            INSERT INTO payout_statuses (worker_id, site_id, period_start, period_end, status, paid_amount_paise, paid_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (worker_id, site_id, period_start, period_end)
            DO UPDATE SET status = excluded.status, paid_amount_paise = excluded.paid_amount_paise, paid_at = excluded.paid_at
            """,
            (worker_id, site_id, period_start, period_end, status, max(net_paise, 0), now_iso),
        )
        payout_id_row = conn.execute(
            "SELECT id FROM payout_statuses WHERE worker_id = ? AND site_id = ? AND period_start = ? AND period_end = ?",
            (worker_id, site_id, period_start, period_end),
        ).fetchone()
        payout_id = int(payout_id_row["id"]) if payout_id_row else worker_id
        prev_vals = (
            {
                "status": existing["status"],
                "paid_amount": paise_to_rupees(int(existing["paid_amount_paise"])),
                "period_start": period_start,
                "period_end": period_end,
            }
            if existing
            else None
        )
        write_audit_log(
            conn,
            actor=actor,
            action="UPDATE" if existing else "CREATE",
            record_type="payout",
            record_id=payout_id,
            site_id=site_id,
            previous_values=prev_vals,
            updated_values={
                "worker_id": worker_id,
                "worker_name": w_summary["worker_name"],
                "status": status,
                "net_payable": w_summary["net_payable"],
                "period_start": period_start,
                "period_end": period_end,
            },
            summary=f"Payout for {w_summary['worker_name']} ({w_summary['net_payable_formatted']}) set to {status.upper()}",
            source="manual",
        )
        log_activity(
            conn,
            site_id,
            "payout",
            f"Marked {w_summary['worker_name']} weekly payout ({w_summary['net_payable_formatted']}) as {status.upper()}.",
            metadata={"worker_id": worker_id, "status": status, "period_start": period_start, "period_end": period_end},
        )

    return {
        "worker_id": worker_id,
        "worker_name": w_summary["worker_name"],
        "period_start": period_start,
        "period_end": period_end,
        "status": status,
        "paid_at": now_iso,
        "net_payable_formatted": w_summary["net_payable_formatted"],
    }


def generate_payout_speech(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    site_id: Optional[int] = None,
    worker_id: Optional[int] = None,
    total_only: bool = False,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Generate structured weekly payout data and concise spoken payout lines."""
    report = calculate_weekly_wages(
        start_date=start_date,
        end_date=end_date,
        site_id=site_id,
        worker_id=worker_id,
        db_path=db_path,
    )

    lines: list[str] = []
    if total_only:
        total_spoken = _format_spoken_rupees(report["totals"]["net_payable_paise"])
        lines.append(f"Total site payout is {total_spoken} for {report['totals']['worker_count']} workers.")
    elif worker_id and report["workers"]:
        w = report["workers"][0]
        spoken_net = _format_spoken_rupees(w["net_payable_paise"])
        lines.append(
            f"{w['worker_name']} gets {spoken_net}. "
            f"{w['full_days']} full days, {w['half_days']} half days, "
            f"minus {_format_spoken_rupees(w['total_advances_paise'])} advance."
        )
    else:
        for w in report["workers"]:
            if w["gross_earnings_paise"] == 0 and w["total_advances_paise"] == 0:
                continue
            lines.append(f"{w['worker_name']} gets {_format_spoken_rupees(w['net_payable_paise'])}.")
        if not lines:
            lines.append("No weekly wages recorded yet for this period.")
        else:
            lines.append(f"Total site payout is {_format_spoken_rupees(report['totals']['net_payable_paise'])}.")

    speech_text = " ".join(lines)
    return {
        "speech": speech_text,
        "lines": lines,
        "report": report,
    }
