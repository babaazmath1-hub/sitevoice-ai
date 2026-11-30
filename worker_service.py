"""Worker management and voice-name disambiguation service."""

from __future__ import annotations

import re
from datetime import date
from difflib import SequenceMatcher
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


def _row_to_worker(row: Any) -> dict[str, Any]:
    """Serialize a worker SQLite row into an API-ready dictionary."""
    wage_paise = int(row["daily_wage_paise"])
    return {
        "id": int(row["id"]),
        "worker_code": row["worker_code"],
        "site_id": int(row["site_id"]),
        "full_name": row["full_name"],
        "spoken_name": row["spoken_name"],
        "job_role": row["job_role"],
        "daily_wage": paise_to_rupees(wage_paise),
        "daily_wage_paise": wage_paise,
        "daily_wage_formatted": format_inr(wage_paise),
        "phone": row["phone"],
        "registration_date": row["registration_date"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _next_worker_code(conn: Any) -> str:
    """Generate the next unique WRK-XXX identifier."""
    rows = conn.execute("SELECT worker_code FROM workers").fetchall()
    max_num = 0
    for row in rows:
        match = re.search(r"(\d+)$", row["worker_code"] or "")
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"WRK-{max_num + 1:03d}"


def list_workers(
    site_id: Optional[int] = None,
    search: str = "",
    active_only: bool = False,
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Return workers filtered by site, search query, and active flag."""
    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        clauses = ["site_id = ?"]
        params: list[Any] = [sid]
        if active_only:
            clauses.append("is_active = 1")
        if search.strip():
            term = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(full_name) LIKE ? OR LOWER(spoken_name) LIKE ? OR LOWER(job_role) LIKE ? OR LOWER(worker_code) LIKE ?)"
            )
            params.extend([term, term, term, term])
        sql = f"SELECT * FROM workers WHERE {' AND '.join(clauses)} ORDER BY is_active DESC, full_name ASC, id ASC"
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_worker(r) for r in rows]


def get_worker_profile(worker_id: int, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Return a worker record along with recent attendance, advances, and totals."""
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if not row:
            return None
        worker = _row_to_worker(row)

        att_rows = conn.execute(
            """
            SELECT id, attendance_date, status, wage_earned_paise, source, raw_command, notes, created_at
            FROM attendance
            WHERE worker_id = ?
            ORDER BY attendance_date DESC, id DESC
            LIMIT 30
            """,
            (worker_id,),
        ).fetchall()

        adv_rows = conn.execute(
            """
            SELECT id, amount_paise, advance_date, recorded_at, notes, source, raw_command
            FROM advances
            WHERE worker_id = ?
            ORDER BY advance_date DESC, id DESC
            LIMIT 30
            """,
            (worker_id,),
        ).fetchall()

        totals = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN status = 'full_day' THEN 1 ELSE 0 END), 0) AS full_days,
                COALESCE(SUM(CASE WHEN status = 'half_day' THEN 1 ELSE 0 END), 0) AS half_days,
                COALESCE(SUM(CASE WHEN status = 'absent' THEN 1 ELSE 0 END), 0) AS absent_days,
                COALESCE(SUM(wage_earned_paise), 0) AS total_earned_paise
            FROM attendance
            WHERE worker_id = ?
            """,
            (worker_id,),
        ).fetchone()

        adv_total_row = conn.execute(
            "SELECT COALESCE(SUM(amount_paise), 0) AS total_adv_paise FROM advances WHERE worker_id = ?",
            (worker_id,),
        ).fetchone()

        total_earned_paise = int(totals["total_earned_paise"])
        total_adv_paise = int(adv_total_row["total_adv_paise"])
        net_paise = total_earned_paise - total_adv_paise

        worker["history"] = {
            "attendance": [
                {
                    "id": int(a["id"]),
                    "attendance_date": a["attendance_date"],
                    "status": a["status"],
                    "wage_earned": paise_to_rupees(int(a["wage_earned_paise"])),
                    "wage_earned_formatted": format_inr(int(a["wage_earned_paise"])),
                    "source": a["source"],
                    "raw_command": a["raw_command"],
                    "notes": a["notes"],
                }
                for a in att_rows
            ],
            "advances": [
                {
                    "id": int(ad["id"]),
                    "amount": paise_to_rupees(int(ad["amount_paise"])),
                    "amount_formatted": format_inr(int(ad["amount_paise"])),
                    "advance_date": ad["advance_date"],
                    "recorded_at": ad["recorded_at"],
                    "notes": ad["notes"],
                    "source": ad["source"],
                }
                for ad in adv_rows
            ],
            "summary": {
                "full_days": int(totals["full_days"]),
                "half_days": int(totals["half_days"]),
                "absent_days": int(totals["absent_days"]),
                "total_earned": paise_to_rupees(total_earned_paise),
                "total_earned_formatted": format_inr(total_earned_paise),
                "total_advances": paise_to_rupees(total_adv_paise),
                "total_advances_formatted": format_inr(total_adv_paise),
                "net_payable": paise_to_rupees(net_paise),
                "net_payable_formatted": format_inr(net_paise),
            },
        }
        return worker


def create_worker(data: dict[str, Any], actor: Optional[dict[str, Any]] = None, db_path: Optional[str] = None) -> dict[str, Any]:
    """Validate and create a new worker."""
    full_name = str(data.get("full_name", "")).strip()
    spoken_name = str(data.get("spoken_name") or full_name).strip()
    job_role = str(data.get("job_role", "")).strip()
    phone = str(data.get("phone", "")).strip()
    reg_date = validate_iso_date(data.get("registration_date"))
    is_active = 1 if data.get("is_active", True) else 0

    if not full_name:
        raise ValueError("Worker full name is required.")
    if not job_role:
        raise ValueError("Job role is required.")

    raw_wage = data.get("daily_wage")
    if raw_wage is None or str(raw_wage).strip() == "":
        raise ValueError("Daily wage is required.")
    try:
        wage_paise = rupees_to_paise(raw_wage)
    except Exception as exc:
        raise ValueError("Daily wage must be a valid number.") from exc
    if wage_paise <= 0:
        raise ValueError("Daily wage must be greater than zero.")
    if wage_paise > rupees_to_paise(50000):
        raise ValueError("Daily wage exceeds maximum allowed rate (₹50,000).")

    if phone and not re.match(r"^[0-9+\-\s]{7,18}$", phone):
        raise ValueError("Phone number format is invalid.")

    with get_db(db_path) as conn:
        site_id = int(data.get("site_id") or get_default_site_id(conn))
        code = _next_worker_code(conn)
        now_iso = utc_now_iso()
        cur = conn.execute(
            """
            INSERT INTO workers (
                worker_code, site_id, full_name, spoken_name, job_role,
                daily_wage_paise, phone, registration_date, is_active, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (code, site_id, full_name, spoken_name, job_role, wage_paise, phone, reg_date, is_active, now_iso, now_iso),
        )
        worker_id = int(cur.lastrowid)
        log_activity(
            conn,
            site_id,
            "worker",
            f"Added worker {full_name} ({job_role}) at {format_inr(wage_paise)}/day.",
            metadata={"worker_id": worker_id, "worker_code": code},
        )
        row = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        worker_obj = _row_to_worker(row)
        write_audit_log(
            conn,
            actor=actor,
            action="CREATE",
            record_type="worker",
            record_id=worker_id,
            site_id=site_id,
            previous_values=None,
            updated_values={
                "worker_code": code,
                "full_name": full_name,
                "job_role": job_role,
                "daily_wage": worker_obj["daily_wage"],
                "is_active": bool(is_active),
            },
            summary=f"Created worker {full_name} ({job_role}) at {format_inr(wage_paise)}/day",
            source="manual",
            created_at=now_iso,
        )
        return worker_obj


def update_worker(worker_id: int, data: dict[str, Any], actor: Optional[dict[str, Any]] = None, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Update an existing worker's details."""
    with get_db(db_path) as conn:
        existing = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if not existing:
            return None

        full_name = str(data.get("full_name", existing["full_name"])).strip()
        spoken_name = str(data.get("spoken_name", existing["spoken_name"])).strip() or full_name
        job_role = str(data.get("job_role", existing["job_role"])).strip()
        phone = str(data.get("phone", existing["phone"])).strip()
        reg_date = validate_iso_date(data.get("registration_date", existing["registration_date"]))
        is_active = 1 if data.get("is_active", bool(existing["is_active"])) else 0
        target_site_id = int(data["site_id"]) if data.get("site_id") is not None else int(existing["site_id"])
        site_exists = conn.execute("SELECT id FROM sites WHERE id = ?", (target_site_id,)).fetchone()
        if not site_exists:
            raise ValueError(f"Site ID {target_site_id} does not exist.")

        if not full_name:
            raise ValueError("Worker full name cannot be empty.")
        if not job_role:
            raise ValueError("Job role cannot be empty.")

        if "daily_wage" in data and data["daily_wage"] is not None and str(data["daily_wage"]).strip() != "":
            try:
                wage_paise = rupees_to_paise(data["daily_wage"])
            except Exception as exc:
                raise ValueError("Daily wage must be a valid number.") from exc
            if wage_paise <= 0:
                raise ValueError("Daily wage must be greater than zero.")
        else:
            wage_paise = int(existing["daily_wage_paise"])

        if phone and not re.match(r"^[0-9+\-\s]{7,18}$", phone):
            raise ValueError("Phone number format is invalid.")

        now_iso = utc_now_iso()
        conn.execute(
            """
            UPDATE workers
            SET site_id = ?, full_name = ?, spoken_name = ?, job_role = ?, daily_wage_paise = ?,
                phone = ?, registration_date = ?, is_active = ?, updated_at = ?
            WHERE id = ?
            """,
            (target_site_id, full_name, spoken_name, job_role, wage_paise, phone, reg_date, is_active, now_iso, worker_id),
        )
        log_activity(
            conn,
            target_site_id,
            "worker",
            f"Updated {full_name} ({job_role}) – {format_inr(wage_paise)}/day.",
            metadata={"worker_id": worker_id},
        )
        row = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        worker_obj = _row_to_worker(row)
        was_active = bool(existing["is_active"])
        now_active = bool(is_active)
        if was_active and not now_active:
            w_action = "DEACTIVATE"
        elif not was_active and now_active:
            w_action = "ACTIVATE"
        else:
            w_action = "UPDATE"
        write_audit_log(
            conn,
            actor=actor,
            action=w_action,
            record_type="worker",
            record_id=worker_id,
            site_id=target_site_id,
            previous_values={
                "site_id": int(existing["site_id"]),
                "full_name": existing["full_name"],
                "job_role": existing["job_role"],
                "daily_wage": paise_to_rupees(int(existing["daily_wage_paise"])),
                "is_active": was_active,
            },
            updated_values={
                "site_id": target_site_id,
                "full_name": full_name,
                "job_role": job_role,
                "daily_wage": worker_obj["daily_wage"],
                "is_active": now_active,
            },
            summary=f"{w_action.title()} worker {full_name} ({job_role})",
            source="manual",
            created_at=now_iso,
        )
        return worker_obj


def delete_worker(worker_id: int, actor: Optional[dict[str, Any]] = None, db_path: Optional[str] = None) -> bool:
    """Delete a worker and cascade associated attendance/advances."""
    with get_db(db_path) as conn:
        existing = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if not existing:
            return False
        write_audit_log(
            conn,
            actor=actor,
            action="DELETE",
            record_type="worker",
            record_id=worker_id,
            site_id=int(existing["site_id"]),
            previous_values={
                "worker_code": existing["worker_code"],
                "full_name": existing["full_name"],
                "job_role": existing["job_role"],
                "daily_wage": paise_to_rupees(int(existing["daily_wage_paise"])),
                "is_active": bool(existing["is_active"]),
            },
            updated_values=None,
            summary=f"Deleted worker {existing['full_name']} ({existing['job_role']})",
            source="manual",
        )
        conn.execute("DELETE FROM workers WHERE id = ?", (worker_id,))
        log_activity(
            conn,
            int(existing["site_id"]),
            "worker",
            f"Removed worker {existing['full_name']} ({existing['job_role']}).",
            metadata={"worker_id": worker_id},
        )
        return True


def _normalize_token(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]", " ", text.lower()).strip()


def _phonetic_key(text: str) -> str:
    """Normalize common Indian-English STT pronunciation/spelling variants."""
    s = _normalize_token(text)
    s = s.replace("ph", "f").replace("sh", "s").replace("bh", "b").replace("dh", "d").replace("th", "t")
    s = s.replace("x", "ks").replace("w", "v").replace("z", "j")
    s = re.sub(r"([a-z])\1+", r"\1", s)
    return s


def resolve_worker_matches(
    name_query: str,
    role_hint: str = "",
    site_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Match a spoken worker name (with optional job role hint) against active workers.

    Returns:
        {
            "status": "matched" | "ambiguous" | "not_found",
            "worker": dict | None,
            "candidates": list[dict],
            "message": str,
        }
    """
    workers = list_workers(site_id=site_id, active_only=True, db_path=db_path)
    query_norm = _normalize_token(name_query)
    role_norm = _normalize_token(role_hint)

    if not query_norm or not workers:
        return {
            "status": "not_found",
            "worker": None,
            "candidates": [],
            "message": f"No active worker matched '{name_query}'.",
        }

    query_tokens = [t for t in query_norm.split() if t]

    exact_matches: list[dict[str, Any]] = []
    first_name_matches: list[dict[str, Any]] = []
    fuzzy_matches: list[tuple[float, dict[str, Any]]] = []

    for w in workers:
        full_norm = _normalize_token(w["full_name"])
        spoken_norm = _normalize_token(w["spoken_name"])
        full_first = full_norm.split()[0] if full_norm else ""
        spoken_first = spoken_norm.split()[0] if spoken_norm else ""

        if query_norm in (full_norm, spoken_norm):
            exact_matches.append(w)
            continue

        if any(tok in (full_first, spoken_first) for tok in query_tokens):
            first_name_matches.append(w)
            continue

        # Phonetic key match (e.g., Laxmi -> Lakshmi, Wijay -> Vijay) for names > 3 chars
        if len(query_norm) > 3 and _phonetic_key(query_norm) in (
            _phonetic_key(full_norm),
            _phonetic_key(spoken_norm),
            _phonetic_key(full_first),
            _phonetic_key(spoken_first),
        ):
            first_name_matches.append(w)
            continue

        # Check multi-word inclusion or phonetic similarity
        best_ratio = max(
            SequenceMatcher(None, query_norm, full_norm).ratio(),
            SequenceMatcher(None, query_norm, spoken_norm).ratio(),
            *(SequenceMatcher(None, tok, spoken_first).ratio() for tok in query_tokens if spoken_first),
            *(SequenceMatcher(None, tok, full_first).ratio() for tok in query_tokens if full_first),
        )
        if best_ratio >= 0.68:
            fuzzy_matches.append((best_ratio, w))

    is_unclear_fuzzy = False
    candidates = exact_matches or first_name_matches
    if not candidates and fuzzy_matches:
        fuzzy_matches.sort(key=lambda item: item[0], reverse=True)
        top_score = fuzzy_matches[0][0]
        candidates = [w for score, w in fuzzy_matches if score >= top_score - 0.08]
        # Treat short fragments (<= 3 chars) or medium-similarity guesses (< 0.86) as unclear
        if len(query_norm) <= 3 or top_score < 0.86 or len(candidates) > 1:
            is_unclear_fuzzy = True

    if not candidates:
        return {
            "status": "not_found",
            "worker": None,
            "candidates": [],
            "message": f"Worker '{name_query}' not found in active roster.",
        }

    # Apply role hint disambiguation when multiple workers share a name
    if len(candidates) > 1 and role_norm:
        role_filtered = [
            c
            for c in candidates
            if role_norm in _normalize_token(c["job_role"])
            or _normalize_token(c["job_role"]) in role_norm
        ]
        if len(role_filtered) == 1 and not is_unclear_fuzzy:
            return {
                "status": "matched",
                "worker": role_filtered[0],
                "candidates": role_filtered,
                "message": "Matched worker with role.",
            }
        if role_filtered:
            candidates = role_filtered

    if is_unclear_fuzzy:
        labels = [f"{c['full_name']} ({c['job_role']})" for c in candidates[:3]]
        prompt = f"Worker name unclear for '{name_query}'. Did you mean {' or '.join(labels)}?"
        return {
            "status": "ambiguous",
            "unclear": True,
            "worker": None,
            "candidates": candidates[:3],
            "message": prompt,
        }

    if len(candidates) == 1:
        return {
            "status": "matched",
            "worker": candidates[0],
            "candidates": candidates,
            "message": "Matched single worker.",
        }

    # Build exact clarification prompt:
    # "Two workers named Raju found. Raju Mason or Raju Helper?"
    labels = [f"{c['full_name']} {c['job_role']}" for c in candidates]
    if len(labels) == 2:
        prompt = f"Two workers named {candidates[0]['spoken_name']} found. {labels[0]} or {labels[1]}?"
    else:
        prompt = (
            f"{len(candidates)} workers named {candidates[0]['spoken_name']} found. "
            f"Please specify: {', '.join(labels[:-1])} or {labels[-1]}?"
        )

    return {
        "status": "ambiguous",
        "worker": None,
        "candidates": candidates,
        "message": prompt,
    }
