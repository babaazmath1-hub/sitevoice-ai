"""Immutable SQLite audit trail service for SITEVOICE AI operations."""

from __future__ import annotations

import json
from typing import Any, Optional

from database import get_db, utc_now_iso, validate_iso_date

SENSITIVE_KEYS = {
    "password",
    "password_hash",
    "secret",
    "secret_key",
    "token",
    "session",
    "session_id",
    "cookie",
    "authorization",
}


def sanitize_audit_data(data: Any) -> Any:
    """Recursively remove passwords, hashes, session tokens, or secrets from audit payloads."""
    if data is None:
        return None
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            key_lower = str(k).lower()
            if any(s in key_lower for s in SENSITIVE_KEYS):
                continue
            cleaned[k] = sanitize_audit_data(v)
        return cleaned
    if isinstance(data, list):
        return [sanitize_audit_data(item) for item in data]
    return data


def _extract_actor(actor: Optional[dict[str, Any]]) -> tuple[Optional[int], str, str]:
    if not actor:
        return None, "system", "SYSTEM"
    uid = int(actor["id"]) if actor.get("id") else None
    uname = str(actor.get("username") or "system")
    urole = str(actor.get("role") or "SYSTEM")
    return uid, uname, urole


def write_audit_log(
    conn: Any,
    *,
    actor: Optional[dict[str, Any]] = None,
    action: str,
    record_type: str,
    record_id: Optional[int] = None,
    site_id: Optional[int] = None,
    previous_values: Optional[dict[str, Any]] = None,
    updated_values: Optional[dict[str, Any]] = None,
    summary: str = "",
    source: str = "api",
    created_at: Optional[str] = None,
) -> int:
    """
    Insert an immutable audit record inside an open SQLite transaction (`conn`).
    Rolled back automatically if the enclosing transaction fails.
    """
    uid, uname, urole = _extract_actor(actor)
    prev_sanitized = sanitize_audit_data(previous_values) if previous_values is not None else None
    upd_sanitized = sanitize_audit_data(updated_values) if updated_values is not None else None
    ts = created_at or utc_now_iso()

    cur = conn.execute(
        """
        INSERT INTO audit_logs (
            user_id, username, user_role, action, record_type, record_id, site_id,
            previous_values_json, updated_values_json, summary, source, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            uid,
            uname,
            urole,
            str(action).upper(),
            str(record_type).lower(),
            int(record_id) if record_id is not None else None,
            int(site_id) if site_id is not None else None,
            json.dumps(prev_sanitized) if prev_sanitized is not None else None,
            json.dumps(upd_sanitized) if upd_sanitized is not None else None,
            str(summary),
            str(source or "api"),
            ts,
        ),
    )
    return int(cur.lastrowid)


def record_audit_event(
    *,
    actor: Optional[dict[str, Any]] = None,
    action: str,
    record_type: str,
    record_id: Optional[int] = None,
    site_id: Optional[int] = None,
    previous_values: Optional[dict[str, Any]] = None,
    updated_values: Optional[dict[str, Any]] = None,
    summary: str = "",
    source: str = "api",
    db_path: Optional[str] = None,
) -> int:
    """Convenience transactional writer when the caller does not hold an open connection."""
    with get_db(db_path) as conn:
        return write_audit_log(
            conn,
            actor=actor,
            action=action,
            record_type=record_type,
            record_id=record_id,
            site_id=site_id,
            previous_values=previous_values,
            updated_values=updated_values,
            summary=summary,
            source=source,
        )


def _parse_json_col(raw: Optional[str]) -> Optional[Any]:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return raw


def get_audit_dashboard_and_logs(
    *,
    site_id: Optional[int] = None,
    allowed_site_ids: Optional[list[int]] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    user_filter: Optional[str] = None,
    action: Optional[str] = None,
    record_type: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 200,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Query audit_logs and compute SQLite-backed summary KPIs respecting site isolation.
    If allowed_site_ids is provided (SUPERVISOR), global/null-site records and other sites are excluded.
    """
    with get_db(db_path) as conn:
        scope_clauses: list[str] = []
        scope_params: list[Any] = []

        if allowed_site_ids is not None:
            if not allowed_site_ids:
                return {
                    "stats": {
                        "total_actions": 0,
                        "attendance_created": 0,
                        "attendance_edited": 0,
                        "attendance_deleted": 0,
                        "advance_modified": 0,
                        "wage_payout_changes": 0,
                    },
                    "audit_logs": [],
                    "filters": {"users": [], "actions": [], "record_types": []},
                }
            placeholders = ",".join("?" for _ in allowed_site_ids)
            scope_clauses.append(f"al.site_id IN ({placeholders})")
            scope_clauses.append("al.record_type NOT IN ('auth', 'user')")
            scope_params.extend(int(sid) for sid in allowed_site_ids)

        if site_id is not None:
            scope_clauses.append("al.site_id = ?")
            scope_params.append(int(site_id))

        # KPI counts over authorized scope
        kpi_where = f"WHERE {' AND '.join(scope_clauses)}" if scope_clauses else ""
        kpi_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_actions,
                SUM(CASE WHEN al.record_type = 'attendance' AND al.action = 'CREATE' THEN 1 ELSE 0 END) AS att_created,
                SUM(CASE WHEN al.record_type = 'attendance' AND al.action = 'UPDATE' THEN 1 ELSE 0 END) AS att_edited,
                SUM(CASE WHEN al.record_type = 'attendance' AND al.action = 'DELETE' THEN 1 ELSE 0 END) AS att_deleted,
                SUM(CASE WHEN al.record_type = 'advance' THEN 1 ELSE 0 END) AS adv_modified,
                SUM(CASE WHEN al.record_type IN ('wage', 'payout') THEN 1 ELSE 0 END) AS wage_payout_changes
            FROM audit_logs al
            {kpi_where}
            """,
            scope_params,
        ).fetchone()

        # Filter facets available inside authorized scope
        user_facets = [
            r["username"]
            for r in conn.execute(f"SELECT DISTINCT al.username FROM audit_logs al {kpi_where} ORDER BY al.username ASC", scope_params).fetchall()
        ]
        action_facets = [
            r["action"]
            for r in conn.execute(f"SELECT DISTINCT al.action FROM audit_logs al {kpi_where} ORDER BY al.action ASC", scope_params).fetchall()
        ]
        type_facets = [
            r["record_type"]
            for r in conn.execute(f"SELECT DISTINCT al.record_type FROM audit_logs al {kpi_where} ORDER BY al.record_type ASC", scope_params).fetchall()
        ]

        # Apply query filters on top of scope
        clauses = list(scope_clauses)
        params = list(scope_params)
        if start_date:
            s_iso = validate_iso_date(start_date)
            clauses.append("substr(al.created_at, 1, 10) >= ?")
            params.append(s_iso)
        if end_date:
            e_iso = validate_iso_date(end_date)
            clauses.append("substr(al.created_at, 1, 10) <= ?")
            params.append(e_iso)
        if user_filter:
            clauses.append("LOWER(al.username) = ?")
            params.append(str(user_filter).strip().lower())
        if action:
            clauses.append("UPPER(al.action) = ?")
            params.append(str(action).strip().upper())
        if record_type:
            clauses.append("LOWER(al.record_type) = ?")
            params.append(str(record_type).strip().lower())
        if search and search.strip():
            term = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(al.username) LIKE ? OR LOWER(al.action) LIKE ? OR LOWER(al.record_type) LIKE ? OR LOWER(al.summary) LIKE ? OR LOWER(COALESCE(al.previous_values_json, '')) LIKE ? OR LOWER(COALESCE(al.updated_values_json, '')) LIKE ?)"
            )
            params.extend([term, term, term, term, term, term])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT al.*, s.name AS site_name
            FROM audit_logs al
            LEFT JOIN sites s ON s.id = al.site_id
            {where_sql}
            ORDER BY al.id DESC
            LIMIT ?
        """
        params.append(min(max(int(limit), 1), 500))
        rows = conn.execute(sql, params).fetchall()

        logs = [
            {
                "id": int(r["id"]),
                "user_id": int(r["user_id"]) if r["user_id"] is not None else None,
                "username": r["username"],
                "user_role": r["user_role"],
                "action": r["action"],
                "record_type": r["record_type"],
                "record_id": int(r["record_id"]) if r["record_id"] is not None else None,
                "site_id": int(r["site_id"]) if r["site_id"] is not None else None,
                "site_name": r["site_name"] or ("Global / System" if r["site_id"] is None else f"Site #{r['site_id']}"),
                "previous_values": _parse_json_col(r["previous_values_json"]),
                "updated_values": _parse_json_col(r["updated_values_json"]),
                "summary": r["summary"],
                "source": r["source"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

        return {
            "stats": {
                "total_actions": int(kpi_row["total_actions"] or 0),
                "attendance_created": int(kpi_row["att_created"] or 0),
                "attendance_edited": int(kpi_row["att_edited"] or 0),
                "attendance_deleted": int(kpi_row["att_deleted"] or 0),
                "advance_modified": int(kpi_row["adv_modified"] or 0),
                "wage_payout_changes": int(kpi_row["wage_payout_changes"] or 0),
            },
            "audit_logs": logs,
            "filters": {
                "users": user_facets,
                "actions": action_facets,
                "record_types": type_facets,
            },
        }
