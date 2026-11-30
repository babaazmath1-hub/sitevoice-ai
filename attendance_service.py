"""Attendance management, duplicate prevention, corrections, and LIFO undo service."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional

from audit_service import write_audit_log
from database import (
    format_inr,
    get_db,
    get_default_site_id,
    log_activity,
    paise_to_rupees,
    utc_now_iso,
    validate_iso_date,
)

VALID_STATUSES = ("full_day", "half_day", "absent")

STATUS_LABELS = {
    "full_day": "Full Day",
    "half_day": "Half Day",
    "absent": "Absent",
}


class DuplicateAttendanceError(ValueError):
    """Raised when attempting to record duplicate attendance for the same worker & date."""

    def __init__(self, message: str, existing: dict[str, Any]):
        super().__init__(message)
        self.existing = existing


def compute_wage_paise(daily_wage_paise: int, status: str) -> int:
    """Compute exact integer paise earned for an attendance status using Decimal."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid attendance status '{status}'. Must be one of {VALID_STATUSES}.")
    if status == "full_day":
        return int(daily_wage_paise)
    if status == "half_day":
        half = (Decimal(daily_wage_paise) * Decimal("0.5")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return int(half)
    return 0


def _row_to_attendance(row: Any) -> dict[str, Any]:
    wage_paise = int(row["wage_earned_paise"])
    status = row["status"]
    return {
        "id": int(row["id"]),
        "worker_id": int(row["worker_id"]),
        "site_id": int(row["site_id"]),
        "worker_name": row["full_name"] if "full_name" in row.keys() else "",
        "job_role": row["job_role"] if "job_role" in row.keys() else "",
        "daily_wage": paise_to_rupees(int(row["daily_wage_paise"])) if "daily_wage_paise" in row.keys() else 0.0,
        "attendance_date": row["attendance_date"],
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "wage_earned": paise_to_rupees(wage_paise),
        "wage_earned_paise": wage_paise,
        "wage_earned_formatted": format_inr(wage_paise),
        "source": row["source"],
        "raw_command": row["raw_command"],
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _actor_fields(actor: Optional[dict[str, Any]]) -> tuple[Optional[int], str, str]:
    if not actor:
        return None, "system", "SYSTEM"
    uid = int(actor["id"]) if actor.get("id") else None
    uname = str(actor.get("username") or "system")
    urole = str(actor.get("role") or "SYSTEM")
    return uid, uname, urole


def _log_attendance_audit(
    conn: Any,
    *,
    attendance_id: Optional[int],
    worker_id: int,
    worker_name: str,
    site_id: int,
    attendance_date: str,
    action: str,
    previous_status: Optional[str],
    new_status: Optional[str],
    previous_wage_paise: Optional[int],
    new_wage_paise: Optional[int],
    actor: Optional[dict[str, Any]],
    source: str,
    notes: str,
    created_at: str,
) -> None:
    uid, uname, urole = _actor_fields(actor)
    conn.execute(
        """
        INSERT INTO attendance_audit_logs (
            attendance_id, worker_id, worker_name, site_id, attendance_date, action,
            previous_status, new_status, previous_wage_paise, new_wage_paise,
            changed_by_user_id, changed_by_username, changed_by_role, source, notes, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            attendance_id, worker_id, worker_name, site_id, attendance_date, action,
            previous_status, new_status, previous_wage_paise, new_wage_paise,
            uid, uname, urole, source, notes, created_at,
        ),
    )
    prev_vals = (
        {
            "worker_id": worker_id,
            "worker_name": worker_name,
            "attendance_date": attendance_date,
            "status": previous_status,
            "wage_earned": paise_to_rupees(int(previous_wage_paise)) if previous_wage_paise is not None else None,
        }
        if previous_status is not None
        else None
    )
    upd_vals = (
        {
            "worker_id": worker_id,
            "worker_name": worker_name,
            "attendance_date": attendance_date,
            "status": new_status,
            "wage_earned": paise_to_rupees(int(new_wage_paise)) if new_wage_paise is not None else None,
        }
        if new_status is not None
        else None
    )
    write_audit_log(
        conn,
        actor=actor,
        action=action,
        record_type="attendance",
        record_id=attendance_id,
        site_id=site_id,
        previous_values=prev_vals,
        updated_values=upd_vals,
        summary=f"Attendance {action.lower()} for {worker_name} on {attendance_date}",
        source=source,
        created_at=created_at,
    )


def record_attendance(
    worker_id: int,
    status: str,
    attendance_date: Optional[str] = None,
    source: str = "voice",
    raw_command: str = "",
    notes: str = "",
    allow_update: bool = False,
    language: str = "en-IN",
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Record or explicitly update attendance for a worker on a given date.
    Raises DuplicateAttendanceError if an entry already exists and allow_update is False.
    """
    if status not in VALID_STATUSES:
        raise ValueError(f"Unsupported attendance status: {status}")

    target_date = validate_iso_date(attendance_date)
    now_iso = utc_now_iso()
    actor_uid, _, _ = _actor_fields(actor)

    with get_db(db_path) as conn:
        worker = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if not worker:
            raise ValueError(f"Worker ID {worker_id} not found.")

        site_id = int(worker["site_id"])
        wage_paise = compute_wage_paise(int(worker["daily_wage_paise"]), status)

        existing = conn.execute(
            """
            SELECT a.*, w.full_name, w.job_role, w.daily_wage_paise
            FROM attendance a
            JOIN workers w ON w.id = a.worker_id
            WHERE a.worker_id = ? AND a.attendance_date = ? AND a.site_id = ?
            """,
            (worker_id, target_date, site_id),
        ).fetchone()

        if existing and not allow_update:
            existing_dict = _row_to_attendance(existing)
            raise DuplicateAttendanceError(
                f"{worker['full_name']} is already marked {STATUS_LABELS[existing['status']]} for {target_date}. "
                f"Use Change Attendance to update.",
                existing=existing_dict,
            )

        if existing and allow_update:
            old_status = existing["status"]
            old_wage_paise = int(existing["wage_earned_paise"])
            conn.execute(
                """
                UPDATE attendance
                SET status = ?, wage_earned_paise = ?, source = ?, raw_command = ?, notes = ?,
                    updated_by_user_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, wage_paise, source, raw_command, notes, actor_uid, now_iso, int(existing["id"])),
            )
            att_id = int(existing["id"])
            action_verb = "Updated"
            _log_attendance_audit(
                conn,
                attendance_id=att_id,
                worker_id=worker_id,
                worker_name=worker["full_name"],
                site_id=site_id,
                attendance_date=target_date,
                action="UPDATE",
                previous_status=old_status,
                new_status=status,
                previous_wage_paise=old_wage_paise,
                new_wage_paise=wage_paise,
                actor=actor,
                source=source,
                notes=notes or raw_command,
                created_at=now_iso,
            )
            summary = (
                f"Updated {worker['full_name']} ({worker['job_role']}) on {target_date}: "
                f"{STATUS_LABELS[old_status]} → {STATUS_LABELS[status]} ({format_inr(wage_paise)})."
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO attendance (
                    worker_id, site_id, attendance_date, status, wage_earned_paise,
                    source, raw_command, notes, created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    worker_id, site_id, target_date, status, wage_paise,
                    source, raw_command, notes, actor_uid, actor_uid, now_iso, now_iso,
                ),
            )
            att_id = int(cur.lastrowid)
            action_verb = "Recorded"
            _log_attendance_audit(
                conn,
                attendance_id=att_id,
                worker_id=worker_id,
                worker_name=worker["full_name"],
                site_id=site_id,
                attendance_date=target_date,
                action="CREATE",
                previous_status=None,
                new_status=status,
                previous_wage_paise=None,
                new_wage_paise=wage_paise,
                actor=actor,
                source=source,
                notes=notes or raw_command,
                created_at=now_iso,
            )
            summary = (
                f"{worker['full_name']} ({worker['job_role']}) – {STATUS_LABELS[status]} – "
                f"{format_inr(wage_paise)} ({target_date})."
            )

        log_activity(
            conn,
            site_id,
            "attendance",
            summary,
            raw_voice_text=raw_command,
            language=language,
            metadata={
                "table": "attendance",
                "record_id": att_id,
                "worker_id": worker_id,
                "status": status,
                "attendance_date": target_date,
                "action": action_verb.lower(),
            },
        )

        row = conn.execute(
            """
            SELECT a.*, w.full_name, w.job_role, w.daily_wage_paise
            FROM attendance a
            JOIN workers w ON w.id = a.worker_id
            WHERE a.id = ?
            """,
            (att_id,),
        ).fetchone()
        return _row_to_attendance(row)


def delete_attendance(
    attendance_id: int,
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> bool:
    """Delete a specific attendance entry by ID and record audit history."""
    with get_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT a.*, w.full_name, w.job_role
            FROM attendance a
            JOIN workers w ON w.id = a.worker_id
            WHERE a.id = ?
            """,
            (attendance_id,),
        ).fetchone()
        if not row:
            return False
        _log_attendance_audit(
            conn,
            attendance_id=int(row["id"]),
            worker_id=int(row["worker_id"]),
            worker_name=row["full_name"],
            site_id=int(row["site_id"]),
            attendance_date=row["attendance_date"],
            action="DELETE",
            previous_status=row["status"],
            new_status=None,
            previous_wage_paise=int(row["wage_earned_paise"]),
            new_wage_paise=0,
            actor=actor,
            source="manual",
            notes="Attendance entry deleted",
            created_at=utc_now_iso(),
        )
        conn.execute("DELETE FROM attendance WHERE id = ?", (attendance_id,))
        log_activity(
            conn,
            int(row["site_id"]),
            "undo",
            f"Removed attendance for {row['full_name']} on {row['attendance_date']} ({STATUS_LABELS[row['status']]}).",
            metadata={"deleted_table": "attendance", "deleted_id": attendance_id},
        )
        return True


def get_attendance_for_date(
    attendance_date: Optional[str] = None,
    site_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Return attendance rows and summary counts for a specific date."""
    target_date = validate_iso_date(attendance_date)
    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        rows = conn.execute(
            """
            SELECT a.*, w.full_name, w.job_role, w.daily_wage_paise
            FROM attendance a
            JOIN workers w ON w.id = a.worker_id
            WHERE a.site_id = ? AND a.attendance_date = ?
            ORDER BY a.updated_at DESC, w.full_name ASC
            """,
            (sid, target_date),
        ).fetchall()

        active_workers = conn.execute(
            "SELECT id, full_name, spoken_name, job_role, daily_wage_paise FROM workers WHERE site_id = ? AND is_active = 1 ORDER BY full_name ASC",
            (sid,),
        ).fetchall()

        records = [_row_to_attendance(r) for r in rows]
        marked_ids = {r["worker_id"] for r in records}

        full_day_count = sum(1 for r in records if r["status"] == "full_day")
        half_day_count = sum(1 for r in records if r["status"] == "half_day")
        absent_count = sum(1 for r in records if r["status"] == "absent")
        present_count = full_day_count + half_day_count
        total_wages_paise = sum(r["wage_earned_paise"] for r in records)

        unmarked_workers = [
            {
                "id": int(w["id"]),
                "full_name": w["full_name"],
                "spoken_name": w["spoken_name"],
                "job_role": w["job_role"],
                "daily_wage": paise_to_rupees(int(w["daily_wage_paise"])),
                "daily_wage_formatted": format_inr(int(w["daily_wage_paise"])),
            }
            for w in active_workers
            if int(w["id"]) not in marked_ids
        ]

        return {
            "date": target_date,
            "records": records,
            "summary": {
                "total_workers": len(active_workers),
                "logged_count": len(records),
                "present_count": present_count,
                "full_day_count": full_day_count,
                "half_day_count": half_day_count,
                "absent_count": absent_count,
                "unmarked_count": len(unmarked_workers),
                "total_wages": paise_to_rupees(total_wages_paise),
                "total_wages_paise": total_wages_paise,
                "total_wages_formatted": format_inr(total_wages_paise),
            },
            "unmarked_workers": unmarked_workers,
        }


def get_attendance_trend(
    days: int = 7,
    end_date: Optional[str] = None,
    site_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Return daily attendance counts for the last N days for charts."""
    end_dt = date.fromisoformat(validate_iso_date(end_date))
    start_dt = end_dt - timedelta(days=max(days - 1, 0))

    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        rows = conn.execute(
            """
            SELECT
                attendance_date,
                SUM(CASE WHEN status = 'full_day' THEN 1 ELSE 0 END) AS full_day,
                SUM(CASE WHEN status = 'half_day' THEN 1 ELSE 0 END) AS half_day,
                SUM(CASE WHEN status = 'absent' THEN 1 ELSE 0 END) AS absent,
                COALESCE(SUM(wage_earned_paise), 0) AS wages_paise
            FROM attendance
            WHERE site_id = ? AND attendance_date BETWEEN ? AND ?
            GROUP BY attendance_date
            """,
            (sid, start_dt.isoformat(), end_dt.isoformat()),
        ).fetchall()

        by_date = {r["attendance_date"]: r for r in rows}
        series = []
        cursor_dt = start_dt
        while cursor_dt <= end_dt:
            iso = cursor_dt.isoformat()
            r = by_date.get(iso)
            series.append(
                {
                    "date": iso,
                    "label": cursor_dt.strftime("%a %d"),
                    "full_day": int(r["full_day"]) if r else 0,
                    "half_day": int(r["half_day"]) if r else 0,
                    "absent": int(r["absent"]) if r else 0,
                    "wages": paise_to_rupees(int(r["wages_paise"])) if r else 0.0,
                }
            )
            cursor_dt += timedelta(days=1)
        return series


def cancel_last_entry(
    site_id: Optional[int] = None,
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Cancel (undo) the most recent attendance or cash advance entry recorded in the site.
    Uses activity_logs metadata for exact LIFO ordering, falling back to latest row timestamps.
    """
    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)

        logs = conn.execute(
            """
            SELECT id, action_type, summary, metadata_json
            FROM activity_logs
            WHERE site_id = ? AND action_type IN ('attendance', 'advance')
            ORDER BY id DESC
            LIMIT 25
            """,
            (sid,),
        ).fetchall()

        for log_row in logs:
            try:
                meta = json.loads(log_row["metadata_json"] or "{}")
            except json.JSONDecodeError:
                meta = {}
            table = meta.get("table")
            record_id = meta.get("record_id")
            if not table or not record_id:
                continue

            if table == "attendance":
                target = conn.execute(
                    """
                    SELECT a.id, a.worker_id, a.attendance_date, a.status, a.wage_earned_paise, w.full_name
                    FROM attendance a
                    JOIN workers w ON w.id = a.worker_id
                    WHERE a.id = ? AND a.site_id = ?
                    """,
                    (record_id, sid),
                ).fetchone()
                if target:
                    _log_attendance_audit(
                        conn,
                        attendance_id=int(target["id"]),
                        worker_id=int(target["worker_id"]),
                        worker_name=target["full_name"],
                        site_id=sid,
                        attendance_date=target["attendance_date"],
                        action="DELETE",
                        previous_status=target["status"],
                        new_status=None,
                        previous_wage_paise=int(target["wage_earned_paise"]),
                        new_wage_paise=0,
                        actor=actor,
                        source="undo",
                        notes="Cancelled last entry",
                        created_at=utc_now_iso(),
                    )
                    conn.execute("DELETE FROM attendance WHERE id = ?", (record_id,))
                    msg = f"Cancelled last entry: {target['full_name']} {STATUS_LABELS[target['status']]} ({target['attendance_date']})."
                    log_activity(
                        conn,
                        sid,
                        "undo",
                        msg,
                        metadata={"cancelled_table": "attendance", "cancelled_id": record_id},
                    )
                    return {"cancelled": True, "type": "attendance", "record_id": record_id, "message": msg}

            elif table == "advances":
                target = conn.execute(
                    """
                    SELECT adv.id, adv.worker_id, adv.amount_paise, adv.advance_date, adv.notes, w.full_name
                    FROM advances adv
                    JOIN workers w ON w.id = adv.worker_id
                    WHERE adv.id = ? AND adv.site_id = ?
                    """,
                    (record_id, sid),
                ).fetchone()
                if target:
                    write_audit_log(
                        conn,
                        actor=actor,
                        action="DELETE",
                        record_type="advance",
                        record_id=int(record_id),
                        site_id=sid,
                        previous_values={
                            "worker_id": int(target["worker_id"]),
                            "worker_name": target["full_name"],
                            "amount": paise_to_rupees(int(target["amount_paise"])),
                            "advance_date": target["advance_date"],
                            "notes": target["notes"],
                        },
                        updated_values=None,
                        summary=f"Cancelled last advance for {target['full_name']} ({format_inr(int(target['amount_paise']))})",
                        source="undo",
                    )
                    conn.execute("DELETE FROM advances WHERE id = ?", (record_id,))
                    msg = f"Cancelled last advance: {target['full_name']} {format_inr(int(target['amount_paise']))}."
                    log_activity(
                        conn,
                        sid,
                        "undo",
                        msg,
                        metadata={"cancelled_table": "advances", "cancelled_id": record_id},
                    )
                    return {"cancelled": True, "type": "advance", "record_id": record_id, "message": msg}

        return {
            "cancelled": False,
            "type": None,
            "record_id": None,
            "message": "No recent attendance or advance entry found to cancel.",
        }


def get_daily_site_summary(
    attendance_date: Optional[str] = None,
    site_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Compute actual end-of-day site metrics strictly from SQLite records and the existing wage engine.
    Keeps recorded actuals clearly separated from estimates for unmarked workers.
    """
    from wage_calculator import calculate_weekly_wages

    target_date = validate_iso_date(attendance_date or date.today().isoformat())
    with get_db(db_path) as conn:
        sid = int(site_id) if site_id is not None else get_default_site_id(conn)
        adv_row = conn.execute(
            "SELECT COALESCE(SUM(amount_paise), 0) AS total_adv FROM advances WHERE site_id = ? AND advance_date = ?",
            (sid, target_date),
        ).fetchone()
        advances_paise = int(adv_row["total_adv"]) if adv_row else 0

        unmarked_wage_row = conn.execute(
            """
            SELECT COALESCE(SUM(w.daily_wage_paise), 0) AS est_unmarked
            FROM workers w
            WHERE w.site_id = ? AND w.is_active = 1
              AND NOT EXISTS (
                  SELECT 1 FROM attendance a
                  WHERE a.worker_id = w.id AND a.site_id = w.site_id AND a.attendance_date = ?
              )
            """,
            (sid, target_date),
        ).fetchone()
        est_unmarked_paise = int(unmarked_wage_row["est_unmarked"]) if unmarked_wage_row else 0

    att_data = get_attendance_for_date(attendance_date=target_date, site_id=sid, db_path=db_path)
    weekly = calculate_weekly_wages(site_id=sid, db_path=db_path)
    pending_paise = sum(
        max(int(w["net_payable_paise"]), 0)
        for w in weekly["workers"]
        if w["payment_status"] != "paid"
    )
    att_sum = att_data["summary"]
    daily_liability_paise = int(att_sum["total_wages_paise"])

    actuals = {
        "total_workers": int(att_sum["total_workers"]),
        "present_workers": int(att_sum["present_count"]),
        "full_day_workers": int(att_sum["full_day_count"]),
        "half_day_workers": int(att_sum["half_day_count"]),
        "absent_workers": int(att_sum["absent_count"]),
        "unmarked_workers": int(att_sum["unmarked_count"]),
        "daily_wage_liability": paise_to_rupees(daily_liability_paise),
        "daily_wage_liability_formatted": format_inr(daily_liability_paise),
        "advances_issued": paise_to_rupees(advances_paise),
        "advances_issued_formatted": format_inr(advances_paise),
        "pending_payments": paise_to_rupees(pending_paise),
        "pending_payments_formatted": format_inr(pending_paise),
    }
    estimates = {
        "is_estimate": True,
        "estimated_unmarked_daily_liability": paise_to_rupees(est_unmarked_paise),
        "estimated_unmarked_daily_liability_formatted": format_inr(est_unmarked_paise),
        "estimated_note": (
            f"If remaining {att_sum['unmarked_count']} unmarked worker(s) complete full shifts, "
            f"potential additional daily wage is {format_inr(est_unmarked_paise)}."
            if att_sum["unmarked_count"] > 0
            else "All active workers have logged attendance for this date."
        ),
    }
    return {
        "date": target_date,
        "site": weekly["site"],
        "week_period": {"start": weekly["period_start"], "end": weekly["period_end"]},
        "actuals": actuals,
        "estimates": estimates,
    }


def get_today_summary_speech(
    attendance_date: Optional[str] = None,
    site_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Return structured summary and concise spoken sentence for today's attendance and site financials."""
    data = get_attendance_for_date(attendance_date=attendance_date, site_id=site_id, db_path=db_path)
    daily = get_daily_site_summary(attendance_date=attendance_date, site_id=site_id, db_path=db_path)
    s = data["summary"]
    act = daily["actuals"]
    speech = (
        f"Today: {s['present_count']} present, {s['full_day_count']} full day, "
        f"{s['half_day_count']} half day, {s['absent_count']} absent. "
        f"{s['unmarked_count']} pending. "
        f"Daily wage liability {int(act['daily_wage_liability']):,} rupees, "
        f"advances issued {int(act['advances_issued']):,} rupees, "
        f"pending weekly payments {int(act['pending_payments']):,} rupees."
    )
    return {"summary": s, "daily_summary": daily, "speech": speech, "date": data["date"]}


def list_attendance_audit_logs(
    *,
    site_id: Optional[int] = None,
    allowed_site_ids: Optional[list[int]] = None,
    attendance_date: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Return structured attendance audit logs scoped by site(s), optional date, and action."""
    with get_db(db_path) as conn:
        clauses: list[str] = []
        params: list[Any] = []
        if site_id is not None:
            clauses.append("l.site_id = ?")
            params.append(int(site_id))
        elif allowed_site_ids is not None:
            if not allowed_site_ids:
                return []
            placeholders = ",".join("?" for _ in allowed_site_ids)
            clauses.append(f"l.site_id IN ({placeholders})")
            params.extend(int(sid) for sid in allowed_site_ids)
        if attendance_date:
            clauses.append("l.attendance_date = ?")
            params.append(validate_iso_date(attendance_date))
        if action and action.upper() in ("CREATE", "UPDATE", "DELETE"):
            clauses.append("l.action = ?")
            params.append(action.upper())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT l.*, s.name AS site_name
            FROM attendance_audit_logs l
            LEFT JOIN sites s ON s.id = l.site_id
            {where_sql}
            ORDER BY l.id DESC
            LIMIT ?
        """
        params.append(min(max(int(limit), 1), 500))
        rows = conn.execute(sql, params).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            prev_st = r["previous_status"]
            new_st = r["new_status"]
            prev_wage = r["previous_wage_paise"]
            new_wage = r["new_wage_paise"]
            results.append(
                {
                    "id": int(r["id"]),
                    "attendance_id": int(r["attendance_id"]) if r["attendance_id"] is not None else None,
                    "worker_id": int(r["worker_id"]),
                    "worker_name": r["worker_name"],
                    "site_id": int(r["site_id"]),
                    "site_name": r["site_name"] or f"Site #{r['site_id']}",
                    "attendance_date": r["attendance_date"],
                    "action": r["action"],
                    "previous_status": prev_st,
                    "previous_status_label": STATUS_LABELS.get(prev_st, prev_st) if prev_st else "—",
                    "new_status": new_st,
                    "new_status_label": STATUS_LABELS.get(new_st, new_st) if new_st else "Deleted",
                    "previous_wage": paise_to_rupees(int(prev_wage)) if prev_wage is not None else None,
                    "previous_wage_formatted": format_inr(int(prev_wage)) if prev_wage is not None else "—",
                    "new_wage": paise_to_rupees(int(new_wage)) if new_wage is not None else None,
                    "new_wage_formatted": format_inr(int(new_wage)) if new_wage is not None else "—",
                    "changed_by_user_id": int(r["changed_by_user_id"]) if r["changed_by_user_id"] is not None else None,
                    "changed_by_username": r["changed_by_username"],
                    "changed_by_role": r["changed_by_role"],
                    "source": r["source"],
                    "notes": r["notes"],
                    "created_at": r["created_at"],
                }
            )
        return results
