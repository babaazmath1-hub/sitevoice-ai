"""SQLite-backed CSV and Excel (.xlsx) export generator across attendance, wages, advances, sites, and worker history."""

from __future__ import annotations

import csv
import io
import re
from calendar import monthrange
from datetime import date, timedelta
from typing import Any, Optional

from openpyxl import Workbook
from openpyxl.styles import Font

from advance_service import list_advances
from attendance_service import get_attendance_for_date
from database import get_db, get_default_site_id, paise_to_rupees, validate_iso_date
from financial_service import get_site_cost_comparison
from wage_calculator import calculate_weekly_wages, default_week_range
from worker_service import get_worker_profile

VALID_EXPORT_TYPES = (
    "daily_attendance",
    "weekly_attendance",
    "monthly_attendance",
    "weekly_wages",
    "advances",
    "site_expenses",
    "worker_history",
)


def _csv_safe(value: Any) -> Any:
    """Neutralize spreadsheet formula injection while preserving numbers and clean strings."""
    if value is None or isinstance(value, (int, float)):
        return value
    s = str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _to_csv_bytes(headers: list[str], rows: list[list[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_csv_safe(cell) for cell in row])
    return buf.getvalue()


def _to_xlsx_bytes(sheet_title: str, headers: list[str], rows: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    clean_title = re.sub(r"[\[\]:*?/\\]", "_", sheet_title or "Report").strip("'")[:31] or "Report"
    ws.title = clean_title

    safe_headers = [_csv_safe(h) for h in headers]
    ws.append(safe_headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    for row in rows:
        ws.append([_csv_safe(cell) for cell in row])

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val_len = len(str(cell.value or ""))
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 42)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _resolve_month_range(month_str: Optional[str], fallback_today: date) -> tuple[str, str]:
    if month_str:
        clean = month_str.strip()
        if len(clean) == 7 and clean[4] == "-":
            year = int(clean[:4])
            mon = int(clean[5:7])
            last_day = monthrange(year, mon)[1]
            return f"{year:04d}-{mon:02d}-01", f"{year:04d}-{mon:02d}-{last_day:02d}"
    first = fallback_today.replace(day=1)
    last_day = monthrange(fallback_today.year, fallback_today.month)[1]
    end = fallback_today.replace(day=last_day)
    return first.isoformat(), end.isoformat()


def _build_report_table(
    report_type: str,
    *,
    site_id: Optional[int] = None,
    allowed_site_ids: Optional[list[int]] = None,
    target_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    worker_id: Optional[int] = None,
    month: Optional[str] = None,
    db_path: Optional[str] = None,
) -> tuple[str, list[str], list[list[Any]], str]:
    if report_type not in VALID_EXPORT_TYPES:
        raise ValueError(f"Unsupported report type '{report_type}'. Must be one of {VALID_EXPORT_TYPES}.")

    today = date.today()
    def_start, def_end = default_week_range(today)
    w_start = validate_iso_date(start_date or def_start)
    w_end = validate_iso_date(end_date or def_end)
    att_date = validate_iso_date(target_date or today.isoformat())

    with get_db(db_path) as conn:
        sid = site_id or (allowed_site_ids[0] if allowed_site_ids else get_default_site_id(conn))
        site_row = conn.execute("SELECT name FROM sites WHERE id = ?", (sid,)).fetchone()
        site_name = site_row["name"] if site_row else f"Site {sid}"

    if report_type == "daily_attendance":
        att = get_attendance_for_date(attendance_date=att_date, site_id=sid, db_path=db_path)
        headers = [
            "Date", "Site", "Worker ID", "Worker Name", "Job Role",
            "Daily Wage (INR)", "Status", "Wage Earned (INR)", "Source", "Updated At",
        ]
        rows = [
            [
                r["attendance_date"],
                site_name,
                r["worker_id"],
                r["worker_name"],
                r["job_role"],
                r["daily_wage"],
                r["status_label"],
                r["wage_earned"],
                r["source"],
                r["updated_at"],
            ]
            for r in att["records"]
        ]
        return "Daily Attendance", headers, rows, f"sitevoice-daily-attendance-{att_date}"

    if report_type in ("weekly_attendance", "monthly_attendance"):
        if report_type == "monthly_attendance":
            m_start, m_end = _resolve_month_range(month, today)
            r_start = validate_iso_date(start_date) if start_date else m_start
            r_end = validate_iso_date(end_date) if end_date else m_end
            sheet_label = "Monthly Attendance"
            slug = f"sitevoice-monthly-attendance-{r_start[:7]}"
        else:
            r_start, r_end = w_start, w_end
            sheet_label = "Weekly Attendance"
            slug = f"sitevoice-weekly-attendance-{r_start}-to-{r_end}"

        rep = calculate_weekly_wages(start_date=r_start, end_date=r_end, site_id=sid, db_path=db_path)
        wage_by_worker = {int(w["worker_id"]): w for w in rep["workers"]}
        with get_db(db_path) as conn:
            att_rows = conn.execute(
                """
                SELECT a.attendance_date, a.worker_id, w.full_name, w.job_role, w.daily_wage_paise,
                       a.status, a.wage_earned_paise, a.source, a.updated_at
                FROM attendance a
                JOIN workers w ON w.id = a.worker_id
                WHERE a.site_id = ? AND a.attendance_date BETWEEN ? AND ?
                ORDER BY a.attendance_date DESC, w.full_name ASC
                """,
                (sid, r_start, r_end),
            ).fetchall()

        headers = [
            "Date", "Site", "Worker ID", "Worker Name", "Job Role",
            "Attendance Status", "Daily Wage (INR)", "Wage Earned (INR)",
            "Period Advances (INR)", "Period Payment Status", "Source",
        ]
        rows = [
            [
                r["attendance_date"],
                site_name,
                int(r["worker_id"]),
                r["full_name"],
                r["job_role"],
                r["status"].replace("_", " ").title(),
                paise_to_rupees(int(r["daily_wage_paise"])),
                paise_to_rupees(int(r["wage_earned_paise"])),
                wage_by_worker.get(int(r["worker_id"]), {}).get("total_advances", 0.0),
                wage_by_worker.get(int(r["worker_id"]), {}).get("payment_status", "pending").upper(),
                r["source"],
            ]
            for r in att_rows
        ]
        return sheet_label, headers, rows, slug

    if report_type == "weekly_wages":
        rep = calculate_weekly_wages(start_date=w_start, end_date=w_end, site_id=sid, db_path=db_path)
        headers = [
            "Period Start", "Period End", "Site", "Worker Code", "Worker Name",
            "Job Role", "Daily Rate (INR)", "Working Days", "Full Days",
            "Half Days", "Absent Days", "Gross Earnings (INR)",
            "Advances Deducted (INR)", "Net Payable (INR)", "Payment Status",
        ]
        rows = [
            [
                rep["period_start"],
                rep["period_end"],
                rep["site"]["name"],
                w["worker_code"],
                w["worker_name"],
                w["job_role"],
                w["daily_wage"],
                w["working_days"],
                w["full_days"],
                w["half_days"],
                w["absent_days"],
                w["gross_earnings"],
                w["total_advances"],
                w["net_payable"],
                w["payment_status"].upper(),
            ]
            for w in rep["workers"]
        ]
        return "Weekly Wages", headers, rows, f"sitevoice-weekly-wages-{w_start}-to-{w_end}"

    if report_type == "advances":
        adv = list_advances(site_id=sid, start_date=start_date, end_date=end_date, db_path=db_path)
        headers = [
            "Advance Date", "Site", "Worker Name", "Job Role",
            "Amount (INR)", "Source", "Notes", "Recorded At",
        ]
        rows = [
            [
                a["advance_date"],
                site_name,
                a["worker_name"],
                a["job_role"],
                a["amount"],
                a["source"],
                a["notes"],
                a["recorded_at"],
            ]
            for a in adv["transactions"]
        ]
        return "Worker Advances", headers, rows, f"sitevoice-advances-{today.isoformat()}"

    if report_type == "worker_history":
        target_wid = worker_id
        if target_wid is None:
            with get_db(db_path) as conn:
                first_w = conn.execute(
                    "SELECT id FROM workers WHERE site_id = ? ORDER BY is_active DESC, id ASC LIMIT 1",
                    (sid,),
                ).fetchone()
                if not first_w:
                    raise ValueError("No workers registered for this site.")
                target_wid = int(first_w["id"])

        prof = get_worker_profile(int(target_wid), db_path=db_path)
        if not prof:
            raise ValueError(f"Worker ID {target_wid} not found.")
        rep = calculate_weekly_wages(
            start_date=w_start,
            end_date=w_end,
            site_id=int(prof["site_id"]),
            worker_id=int(target_wid),
            db_path=db_path,
        )
        pay_status = rep["workers"][0]["payment_status"].upper() if rep["workers"] else "PENDING"
        w_site = prof.get("site_name") or site_name

        headers = [
            "Date", "Record Type", "Worker", "Site", "Attendance Status",
            "Wage Earned (INR)", "Advance Amount (INR)", "Weekly Payment Status", "Notes / Source",
        ]
        rows: list[list[Any]] = []
        hist = prof.get("history", {})
        for att in hist.get("attendance", []):
            if start_date and att["attendance_date"] < w_start:
                continue
            if end_date and att["attendance_date"] > w_end:
                continue
            rows.append([
                att["attendance_date"],
                "Attendance",
                prof["full_name"],
                w_site,
                att["status"].replace("_", " ").title(),
                att.get("wage_earned", 0.0),
                0.0,
                pay_status,
                att.get("notes") or att.get("source") or "manual",
            ])
        for adv_item in hist.get("advances", []):
            if start_date and adv_item["advance_date"] < w_start:
                continue
            if end_date and adv_item["advance_date"] > w_end:
                continue
            rows.append([
                adv_item["advance_date"],
                "Cash Advance",
                prof["full_name"],
                w_site,
                "—",
                0.0,
                adv_item.get("amount", 0.0),
                pay_status,
                adv_item.get("notes") or adv_item.get("source") or "manual",
            ])
        rows.sort(key=lambda r: str(r[0]), reverse=True)
        safe_worker_slug = "".join(c.lower() if c.isalnum() else "-" for c in prof["full_name"]).strip("-") or "worker"
        return "Worker History", headers, rows, f"sitevoice-worker-history-{safe_worker_slug}"

    # site_expenses
    comp = get_site_cost_comparison(start_date=w_start, end_date=w_end, db_path=db_path)
    sites_list = comp["sites"]
    if allowed_site_ids is not None:
        allowed_set = set(allowed_site_ids)
        sites_list = [s for s in sites_list if s["site_id"] in allowed_set]
    headers = [
        "Site ID", "Site Name", "Location", "Active Workers",
        "Weekly Gross (INR)", "Monthly Gross (INR)", "Total Labour Cost (INR)",
        "Total Advances (INR)", "Paid Wages (INR)", "Unpaid Wages (INR)",
    ]
    rows = [
        [
            s["site_id"],
            s["site_name"],
            s["location"],
            s["active_workers"],
            s["weekly_gross"],
            s["monthly_gross"],
            s["total_labour_cost"],
            s["total_advances"],
            s["paid_wages"],
            s["unpaid_wages"],
        ]
        for s in sites_list
    ]
    return "Site Expenses", headers, rows, f"sitevoice-site-expenses-{today.isoformat()}"


def generate_export(
    report_type: str,
    *,
    export_format: str = "csv",
    site_id: Optional[int] = None,
    allowed_site_ids: Optional[list[int]] = None,
    target_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    worker_id: Optional[int] = None,
    month: Optional[str] = None,
    db_path: Optional[str] = None,
) -> tuple[bytes | str, str, str]:
    """
    Generate real SQLite CSV or Excel (.xlsx) report payload.
    Returns (content, mimetype, filename).
    """
    fmt = (export_format or "csv").strip().lower()
    if fmt not in ("csv", "xlsx"):
        raise ValueError("Unsupported export format. Use 'csv' or 'xlsx'.")

    sheet_title, headers, rows, base_slug = _build_report_table(
        report_type,
        site_id=site_id,
        allowed_site_ids=allowed_site_ids,
        target_date=target_date,
        start_date=start_date,
        end_date=end_date,
        worker_id=worker_id,
        month=month,
        db_path=db_path,
    )
    if fmt == "xlsx":
        content = _to_xlsx_bytes(sheet_title, headers, rows)
        return (
            content,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"{base_slug}.xlsx",
        )
    return _to_csv_bytes(headers, rows), "text/csv; charset=utf-8", f"{base_slug}.csv"


def generate_csv_export(
    report_type: str,
    *,
    site_id: Optional[int] = None,
    allowed_site_ids: Optional[list[int]] = None,
    target_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    worker_id: Optional[int] = None,
    month: Optional[str] = None,
    db_path: Optional[str] = None,
) -> tuple[str, str]:
    """Backward-compatible CSV wrapper returning (csv_text, filename)."""
    payload, _mime, fname = generate_export(
        report_type,
        export_format="csv",
        site_id=site_id,
        allowed_site_ids=allowed_site_ids,
        target_date=target_date,
        start_date=start_date,
        end_date=end_date,
        worker_id=worker_id,
        month=month,
        db_path=db_path,
    )
    return str(payload), fname
