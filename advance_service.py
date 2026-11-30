"""Cash advance transaction management service."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from audit_service import write_audit_log
from database import (
    format_inr,
    get_db,
    get_default_site_id,
    log_activity,
    paise_to_rupees,
    rupees_to_paise,
    utc_now_iso,
    validate_iso_date,
)


class DuplicateAdvanceWarning(ValueError):
    """Raised when an identical advance amount is spoken twice for the same worker & date."""

    def __init__(self, message: str, existing: dict[str, Any]):
        super().__init__(message)
        self.existing = existing


def _row_to_advance(row: Any) -> dict[str, Any]:
    amt_paise = int(row["amount_paise"])
    return {
        "id": int(row["id"]),
        "worker_id": int(row["worker_id"]),
        "site_id": int(row["site_id"]),
        "worker_name": row["full_name"] if "full_name" in row.keys() else "",
        "job_role": row["job_role"] if "job_role" in row.keys() else "",
        "amount": paise_to_rupees(amt_paise),
        "amount_paise": amt_paise,
        "amount_formatted": format_inr(amt_paise),
        "advance_date": row["advance_date"],
        "recorded_at": row["recorded_at"],
        "notes": row["notes"],
        "source": row["source"],
        "raw_command": row["raw_command"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def record_advance(
    worker_id: int,
    amount: Any,
    advance_date: Optional[str] = None,
    notes: str = "",
    source: str = "voice",
    raw_command: str = "",
    language: str = "en-IN",
    allow_duplicate: bool = True,
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Record a cash advance transaction for a worker."""
    try:
        amount_paise = rupees_to_paise(amount)
    except Exception as exc:
        raise ValueError("Advance amount must be a valid number.") from exc

    if amount_paise <= 0:
        raise ValueError("Advance amount must be greater than zero.")
    if amount_paise > rupees_to_paise(100000):
        raise ValueError("Advance amount exceeds single-transaction limit (₹1,00,000).")

    target_date = validate_iso_date(advance_date)
    now_iso = utc_now_iso()

    with get_db(db_path) as conn:
        worker = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if not worker:
            raise ValueError(f"Worker ID {worker_id} not found.")

        site_id = int(worker["site_id"])

        if not allow_duplicate:
            dup_row = conn.execute(
                """
                SELECT adv.*, w.full_name, w.job_role
                FROM advances adv
                JOIN workers w ON w.id = adv.worker_id
                WHERE adv.worker_id = ? AND adv.site_id = ? AND adv.advance_date = ? AND adv.amount_paise = ?
                ORDER BY adv.id DESC LIMIT 1
                """,
                (worker_id, site_id, target_date, amount_paise),
            ).fetchone()
            if dup_row:
                existing_dict = _row_to_advance(dup_row)
                raise DuplicateAdvanceWarning(
                    f"{worker['full_name']} already received {format_inr(amount_paise)} advance on {target_date}. "
                    "Confirm to record another advance.",
                    existing=existing_dict,
                )
        cur = conn.execute(
            """
            INSERT INTO advances (
                worker_id, site_id, amount_paise, advance_date, recorded_at,
                notes, source, raw_command, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (worker_id, site_id, amount_paise, target_date, now_iso, notes.strip(), source, raw_command, now_iso, now_iso),
        )
        adv_id = int(cur.lastrowid)

        log_activity(
            conn,
            site_id,
            "advance",
            f"Cash advance: {worker['full_name']} ({worker['job_role']}) – {format_inr(amount_paise)}.",
            raw_voice_text=raw_command,
            language=language,
            metadata={
                "table": "advances",
                "record_id": adv_id,
                "worker_id": worker_id,
                "amount_paise": amount_paise,
                "advance_date": target_date,
            },
        )

        row = conn.execute(
            """
            SELECT adv.*, w.full_name, w.job_role
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE adv.id = ?
            """,
            (adv_id,),
        ).fetchone()
        adv_obj = _row_to_advance(row)
        write_audit_log(
            conn,
            actor=actor,
            action="CREATE",
            record_type="advance",
            record_id=adv_id,
            site_id=site_id,
            previous_values=None,
            updated_values={
                "worker_id": worker_id,
                "worker_name": worker["full_name"],
                "amount": adv_obj["amount"],
                "advance_date": target_date,
                "notes": notes.strip(),
            },
            summary=f"Recorded {adv_obj['amount_formatted']} advance for {worker['full_name']}",
            source=source,
            created_at=now_iso,
        )
        return adv_obj


def update_advance(
    advance_id: int,
    data: dict[str, Any],
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Edit an existing cash advance record."""
    with get_db(db_path) as conn:
        existing = conn.execute(
            """
            SELECT adv.*, w.full_name, w.job_role
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE adv.id = ?
            """,
            (advance_id,),
        ).fetchone()
        if not existing:
            return None

        if "amount" in data and data["amount"] is not None and str(data["amount"]).strip() != "":
            try:
                amount_paise = rupees_to_paise(data["amount"])
            except Exception as exc:
                raise ValueError("Advance amount must be a valid number.") from exc
            if amount_paise <= 0:
                raise ValueError("Advance amount must be greater than zero.")
        else:
            amount_paise = int(existing["amount_paise"])

        advance_date = validate_iso_date(data.get("advance_date") or existing["advance_date"])
        notes = str(data.get("notes", existing["notes"])).strip()
        worker_id = int(data.get("worker_id") or existing["worker_id"])

        worker = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if not worker:
            raise ValueError(f"Worker ID {worker_id} not found.")

        now_iso = utc_now_iso()
        conn.execute(
            """
            UPDATE advances
            SET worker_id = ?, amount_paise = ?, advance_date = ?, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (worker_id, amount_paise, advance_date, notes, now_iso, advance_id),
        )
        log_activity(
            conn,
            int(existing["site_id"]),
            "advance_edit",
            f"Updated advance for {worker['full_name']} to {format_inr(amount_paise)} ({advance_date}).",
            metadata={"advance_id": advance_id, "worker_id": worker_id},
        )
        row = conn.execute(
            """
            SELECT adv.*, w.full_name, w.job_role
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE adv.id = ?
            """,
            (advance_id,),
        ).fetchone()
        adv_obj = _row_to_advance(row)
        write_audit_log(
            conn,
            actor=actor,
            action="UPDATE",
            record_type="advance",
            record_id=advance_id,
            site_id=int(existing["site_id"]),
            previous_values={
                "worker_id": int(existing["worker_id"]),
                "worker_name": existing["full_name"],
                "amount": paise_to_rupees(int(existing["amount_paise"])),
                "advance_date": existing["advance_date"],
                "notes": existing["notes"],
            },
            updated_values={
                "worker_id": worker_id,
                "worker_name": worker["full_name"],
                "amount": adv_obj["amount"],
                "advance_date": advance_date,
                "notes": notes,
            },
            summary=f"Updated advance #{advance_id} for {worker['full_name']} to {adv_obj['amount_formatted']}",
            source="manual",
            created_at=now_iso,
        )
        return adv_obj


def delete_advance(advance_id: int, actor: Optional[dict[str, Any]] = None, db_path: Optional[str] = None) -> bool:
    """Delete a cash advance transaction."""
    with get_db(db_path) as conn:
        existing = conn.execute(
            """
            SELECT adv.*, w.full_name
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE adv.id = ?
            """,
            (advance_id,),
        ).fetchone()
        if not existing:
            return False
        write_audit_log(
            conn,
            actor=actor,
            action="DELETE",
            record_type="advance",
            record_id=advance_id,
            site_id=int(existing["site_id"]),
            previous_values={
                "worker_id": int(existing["worker_id"]),
                "worker_name": existing["full_name"],
                "amount": paise_to_rupees(int(existing["amount_paise"])),
                "advance_date": existing["advance_date"],
                "notes": existing["notes"],
            },
            updated_values=None,
            summary=f"Deleted advance of {format_inr(int(existing['amount_paise']))} for {existing['full_name']}",
            source="manual",
        )
        conn.execute("DELETE FROM advances WHERE id = ?", (advance_id,))
        log_activity(
            conn,
            int(existing["site_id"]),
            "undo",
            f"Deleted advance of {format_inr(int(existing['amount_paise']))} for {existing['full_name']}.",
            metadata={"deleted_table": "advances", "deleted_id": advance_id},
        )
        return True


def list_advances(
    site_id: Optional[int] = None,
    worker_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """List advance transactions and per-worker totals."""
    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        clauses = ["adv.site_id = ?"]
        params: list[Any] = [sid]
        if worker_id:
            clauses.append("adv.worker_id = ?")
            params.append(worker_id)
        if start_date:
            clauses.append("adv.advance_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("adv.advance_date <= ?")
            params.append(end_date)

        rows = conn.execute(
            f"""
            SELECT adv.*, w.full_name, w.job_role
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE {' AND '.join(clauses)}
            ORDER BY adv.advance_date DESC, adv.id DESC
            """,
            params,
        ).fetchall()

        transactions = [_row_to_advance(r) for r in rows]
        total_paise = sum(t["amount_paise"] for t in transactions)

        today_str = date.today().isoformat()
        today_row = conn.execute(
            "SELECT COALESCE(SUM(amount_paise), 0) AS total_today FROM advances WHERE site_id = ? AND advance_date = ?",
            (sid, today_str),
        ).fetchone()
        today_paise = int(today_row["total_today"])

        per_worker_rows = conn.execute(
            f"""
            SELECT w.id AS worker_id, w.full_name, w.job_role,
                   COUNT(adv.id) AS tx_count,
                   COALESCE(SUM(adv.amount_paise), 0) AS total_paise
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE {' AND '.join(clauses)}
            GROUP BY w.id, w.full_name, w.job_role
            ORDER BY total_paise DESC, w.full_name ASC
            """,
            params,
        ).fetchall()

        per_worker = [
            {
                "worker_id": int(r["worker_id"]),
                "worker_name": r["full_name"],
                "job_role": r["job_role"],
                "tx_count": int(r["tx_count"]),
                "total": paise_to_rupees(int(r["total_paise"])),
                "total_paise": int(r["total_paise"]),
                "total_formatted": format_inr(int(r["total_paise"])),
            }
            for r in per_worker_rows
        ]

        return {
            "transactions": transactions,
            "per_worker": per_worker,
            "summary": {
                "count": len(transactions),
                "total": paise_to_rupees(total_paise),
                "total_paise": total_paise,
                "total_formatted": format_inr(total_paise),
                "today_total": paise_to_rupees(today_paise),
                "today_total_paise": today_paise,
                "today_total_formatted": format_inr(today_paise),
            },
        }
