
"""Read-only conversational AI Contractor Assistant grounded in SQLite records."""

from __future__ import annotations

import re
import threading
from datetime import date, timedelta
from typing import Any, Optional

from advance_service import list_advances
from analytics_service import get_workforce_insights
from attendance_service import get_attendance_for_date, get_attendance_trend
from command_parser import detect_language, extract_date, normalize_text
from database import format_inr, get_db, get_default_site_id, paise_to_rupees, utc_now_iso, validate_iso_date
from financial_service import get_financial_dashboard, get_site_cost_comparison
from wage_calculator import calculate_weekly_wages, default_week_range
from worker_service import list_workers, resolve_worker_matches

# Thread-safe in-memory conversation state keyed by session_id
_MEMORY_LOCK = threading.Lock()
_CONVERSATION_MEMORY: dict[str, dict[str, Any]] = {}

PRONOUN_TOKENS = {
    "he", "him", "his", "she", "her", "hers", "they", "them", "their",
    "avar", "avarukku", "avan", "aval", "uska", "usko", "uski", "unke",
    "avana", "avanige", "avara", "avarige",
}

MUTATION_BLOCK_WORDS = {
    "drop", "delete", "remove", "truncate", "alter", "insert", "update", "modify",
    "erase", "wipe", "reset", "add", "create", "set", "change",
}

MULTILINGUAL_QUERY_REPLACEMENTS: list[tuple[str, str]] = [
    # Tamil conversational query words
    ("evlo", " how much "),
    ("evvalavu", " how much "),
    ("ethanai", " how many "),
    ("kuduthirukkom", " received advance "),
    ("koduthirukkom", " received advance "),
    ("kudutha", " received "),
    ("kodutha", " received "),
    ("sambalam", " wage "),
    ("yaaru", " who "),
    ("yar", " who "),
    ("vanthirukanga", " present "),
    ("varala", " absent "),
    ("nethu", " yesterday "),
    ("netru", " yesterday "),
    ("inniku", " today "),
    # Hindi conversational query words
    ("kitna", " how much "),
    ("kitne", " how many "),
    ("kitni", " how many "),
    ("pagaar", " wage "),
    ("vetan", " wage "),
    ("kaun", " who "),
    ("diya", " received "),
    ("mila", " received "),
    ("kal", " yesterday "),
    ("aaj", " today "),
    # Kannada conversational query words
    ("eshtu", " how much "),
    ("kottidivi", " received advance "),
    ("kottiddare", " received advance "),
    ("sambala", " wage "),
    ("ninne", " yesterday "),
    ("ivattu", " today "),
    ("bandilla", " absent "),
]


def clear_conversation_memory(session_id: Optional[str] = None) -> None:
    """Clear stored conversation follow-up state for one or all sessions."""
    with _MEMORY_LOCK:
        if session_id:
            _CONVERSATION_MEMORY.pop(session_id, None)
        else:
            _CONVERSATION_MEMORY.clear()


def _get_memory(session_id: str) -> dict[str, Any]:
    with _MEMORY_LOCK:
        return dict(_CONVERSATION_MEMORY.get(session_id, {}))


def _set_memory(session_id: str, **updates: Any) -> None:
    with _MEMORY_LOCK:
        cur = _CONVERSATION_MEMORY.get(session_id, {})
        cur.update(updates)
        _CONVERSATION_MEMORY[session_id] = cur


def _normalize_assistant_text(raw_q: str) -> str:
    text = normalize_text(raw_q)
    for src, dst in MULTILINGUAL_QUERY_REPLACEMENTS:
        text = re.sub(rf"\b{re.escape(src)}\b", dst, text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_question_for_worker(norm: str, workers: list[dict[str, Any]]) -> tuple[str, str]:
    """Extract worker name and optional role hint from an assistant question."""
    cleaned = re.sub(
        r"\b(how|much|many|should|i|this|that|last|week|weeks|days|day|advance|advances|deduction|did|does|do|"
        r"has|have|had|get|gets|got|receive|received|take|took|need|needed|give|given|pay|paid|payment|"
        r"what|is|are|was|were|the|total|today|todays|yesterday|yesterdays|weekly|daily|rate|wage|wages|salary|payout|"
        r"contractor|for|of|to|in|on|with|from|by|at|and|or|rupees|rs|inr|who|attendance|attendances|absent|present|half|full|"
        r"frequent|absences|absence|irregular|unusual|compare|show|list|all|active|registered|highest|most|"
        r"worked|working|worker|workers|which|about|tell|me|check|money|calculate|identify|transactions|"
        r"monthly|month|expense|expenses|labour|labor|site|sites|cost|costs|more|still|unpaid|my|"
        r"he|him|his|she|her|hers|they|them|their|ko|ku|ge|ka|ki|ke|s)\b",
        " ",
        norm,
    )
    tokens = re.findall(r"[a-z]+", cleaned)
    roles = {
        "helper", "mason", "painter", "electrician", "plumber", "carpenter",
        "welder", "maistry", "supervisor", "foreman", "fitter", "driver",
    }
    for w in workers:
        for rt in re.findall(r"[a-z]+", w["job_role"].lower()):
            roles.add(rt)

    role_tokens = [t for t in tokens if t in roles]
    name_tokens = [t for t in tokens if t not in roles]
    return " ".join(name_tokens).strip(), " ".join(role_tokens).strip()


def _site_info(site_id: Optional[int], db_path: Optional[str]) -> dict[str, Any]:
    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        row = conn.execute("SELECT id, name, location FROM sites WHERE id = ?", (sid,)).fetchone()
        if row:
            return {"id": int(row["id"]), "name": row["name"], "location": row["location"]}
        return {"id": sid, "name": "Site", "location": ""}


def _build_response(
    *,
    ok: bool,
    query_type: str,
    answer: str,
    speech: str,
    site: dict[str, Any],
    detected_lang: dict[str, str],
    norm_q: str,
    query_plan: str,
    entities: Optional[dict[str, Any]] = None,
    kpis: Optional[list[dict[str, str]]] = None,
    table: Optional[dict[str, Any]] = None,
    chart: Optional[dict[str, Any]] = None,
    date_range: str = "",
    source: str = "SQLite Site Database",
    data: Optional[dict[str, Any]] = None,
    needs_clarification: bool = False,
    clarifications: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    return {
        "ok": ok,
        "query_type": query_type,
        "answer": answer,
        "speech": speech,
        "needs_clarification": needs_clarification,
        "clarifications": clarifications or [],
        "kpis": kpis or [],
        "table": table,
        "chart": chart,
        "context": {
            "timestamp": utc_now_iso(),
            "site_id": site["id"],
            "site_name": site["name"],
            "date_range": date_range,
            "source": source,
        },
        "ai_pipeline": {
            "detected_language": detected_lang,
            "normalized_question": norm_q,
            "intent": query_type,
            "entities": entities or {},
            "query_plan": query_plan,
            "validation": {
                "read_only": True,
                "site_scoped": True,
                "grounded_in_db": True,
            },
        },
        "data": data or {},
    }


def _is_read_only_violation(norm: str) -> bool:
    """Detect explicit attempts to mutate DB or run arbitrary SQL via assistant chat."""
    tokens = set(re.findall(r"[a-z]+", norm))
    sql_keywords = {"drop", "truncate", "alter", "insert", "sql", "select", "pragma"}
    if tokens & {"drop", "truncate", "alter", "insert", "pragma"}:
        return True
    if "select " in norm and " from " in norm:
        return True
    if (tokens & {"delete", "remove", "erase", "wipe", "reset", "update", "change", "modify"}) and (
        tokens & {"worker", "workers", "attendance", "advance", "advances", "wage", "wages", "table", "database", "record", "records"}
    ):
        return True
    return False


def answer_contractor_question(
    question: str,
    site_id: Optional[int] = None,
    target_date: Optional[str] = None,
    session_id: str = "default",
    language: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Read-only conversational AI Contractor Assistant grounded strictly in SQLite.
    Pipeline: NLU -> Intent Classification -> Entity Extraction + Memory ->
              Parameterized DB Query -> Validation -> Smart Response Generation.
    """
    raw_q = (question or "").strip()
    site = _site_info(site_id, db_path)
    sid = site["id"]
    detected_lang = detect_language(raw_q, hint_language=language)

    if not raw_q:
        return _build_response(
            ok=False,
            query_type="empty",
            answer="Please ask a question, such as 'Who is absent today?' or 'Calculate this week's total wages.'",
            speech="Please ask a question.",
            site=site,
            detected_lang=detected_lang,
            norm_q="",
            query_plan="none",
        )

    norm = _normalize_assistant_text(raw_q)
    work_date, date_explicit = extract_date(norm, default_date=target_date)
    tokens = set(re.findall(r"[a-z]+", norm))

    # Feature 7: Read-only guard against SQL injection or chat mutation attempts
    if _is_read_only_violation(norm):
        msg = (
            "The AI Contractor Assistant is strictly read-only for accuracy and security. "
            "Please use the Workers, Voice Attendance, or Advances modules to add, edit, or delete records."
        )
        return _build_response(
            ok=False,
            query_type="read_only_blocked",
            answer=msg,
            speech="This assistant is read-only. Use the site modules to modify records.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="blocked_mutation",
        )

    workers = list_workers(site_id=sid, active_only=False, db_path=db_path)
    active_workers = [w for w in workers if w["is_active"]]
    memory = _get_memory(session_id)

    # Extract worker entity or resolve pronoun from conversation memory
    name_q, role_q = _clean_question_for_worker(norm, active_workers)
    has_pronoun = bool(tokens & PRONOUN_TOKENS)
    pronoun_resolved = False
    resolved_worker: Optional[dict[str, Any]] = None

    if not name_q and has_pronoun and memory.get("last_worker_id"):
        mem_wid = int(memory["last_worker_id"])
        match_mem = [w for w in workers if w["id"] == mem_wid and w["site_id"] == sid]
        if match_mem:
            resolved_worker = match_mem[0]
            pronoun_resolved = True

    # ------------------------------------------------------------------
    # ANALYTICS QUESTIONS
    # ------------------------------------------------------------------
    # 1. Compare this week's wages with last week
    if "compare" in norm or ("last week" in norm and any(k in norm for k in ("wage", "wages", "pay", "payout", "week"))):
        end_dt = date.fromisoformat(validate_iso_date(target_date))
        cur_start, cur_end = default_week_range(end_dt)
        prev_end_dt = date.fromisoformat(cur_start) - timedelta(days=1)
        prev_start, prev_end = default_week_range(prev_end_dt)

        this_week = calculate_weekly_wages(start_date=cur_start, end_date=cur_end, site_id=sid, db_path=db_path)
        last_week = calculate_weekly_wages(start_date=prev_start, end_date=prev_end, site_id=sid, db_path=db_path)

        this_net = this_week["totals"]["net_payable"]
        last_net = last_week["totals"]["net_payable"]
        this_gross = this_week["totals"]["gross_earnings"]
        last_gross = last_week["totals"]["gross_earnings"]
        diff = this_net - last_net
        diff_sign = "+" if diff >= 0 else "-"
        pct_text = f" ({diff_sign}{abs(round((diff / last_net) * 100, 1))}%)" if last_net > 0 else ""

        ans = (
            f"This week ({cur_start} to {cur_end}) net wages: {this_week['totals']['net_payable_formatted']} "
            f"(Gross {this_week['totals']['gross_earnings_formatted']}) vs. "
            f"last week ({prev_start} to {prev_end}): {last_week['totals']['net_payable_formatted']} "
            f"(Gross {last_week['totals']['gross_earnings_formatted']}). "
            f"Difference: {diff_sign}₹{abs(int(diff)):,}{pct_text}."
        )
        return _build_response(
            ok=True,
            query_type="compare_weekly_wages",
            answer=ans,
            speech=f"This week net wages are {int(this_net):,} rupees compared to {int(last_net):,} rupees last week.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="calculate_weekly_wages(this_week) + calculate_weekly_wages(last_week)",
            entities={"this_week": f"{cur_start}..{cur_end}", "last_week": f"{prev_start}..{prev_end}"},
            kpis=[
                {"label": "This Week Net", "value": this_week["totals"]["net_payable_formatted"]},
                {"label": "Last Week Net", "value": last_week["totals"]["net_payable_formatted"]},
                {"label": "Change", "value": f"{diff_sign}₹{abs(int(diff)):,}"},
            ],
            table={
                "columns": ["Period", "Full Days", "Half Days", "Gross Wages", "Advances", "Net Payable"],
                "rows": [
                    [
                        f"Last Week ({prev_start} to {prev_end})",
                        last_week["totals"]["full_days"],
                        last_week["totals"]["half_days"],
                        last_week["totals"]["gross_earnings_formatted"],
                        last_week["totals"]["total_advances_formatted"],
                        last_week["totals"]["net_payable_formatted"],
                    ],
                    [
                        f"This Week ({cur_start} to {cur_end})",
                        this_week["totals"]["full_days"],
                        this_week["totals"]["half_days"],
                        this_week["totals"]["gross_earnings_formatted"],
                        this_week["totals"]["total_advances_formatted"],
                        this_week["totals"]["net_payable_formatted"],
                    ],
                ],
            },
            chart={
                "type": "bar",
                "title": "This Week vs Last Week Wages (₹)",
                "labels": ["Gross Wages", "Advances", "Net Payable"],
                "datasets": [
                    {"label": "Last Week", "data": [last_gross, last_week["totals"]["total_advances"], last_net], "backgroundColor": "#64748B"},
                    {"label": "This Week", "data": [this_gross, this_week["totals"]["total_advances"], this_net], "backgroundColor": "#2563EB"},
                ],
            },
            date_range=f"{prev_start} to {cur_end}",
            source="SQLite (attendance, advances, workers)",
            data={"this_week": this_week, "last_week": last_week},
        )

    # 2. Frequent absences / irregular attendance / unusual advances
    if any(p in norm for p in ("frequent absence", "frequent absences", "absenteeism", "often absent", "most absent")):
        insights = get_workforce_insights(site_id=sid, db_path=db_path)
        absentees = insights["metrics"]["frequent_absentees"]
        if not absentees:
            ans = f"No active workers show frequent absenteeism between {insights['period_start']} and {insights['period_end']}."
            table = None
        else:
            parts = [f"{a['worker_name']} ({a['job_role']}): {a['absent_days']} absent in {a['logged_days']} days ({a['absence_rate_pct']}%)" for a in absentees]
            ans = "Workers with frequent absences: " + "; ".join(parts) + "."
            table = {
                "columns": ["Worker", "Role", "Absent Days", "Logged Days", "Absence Rate"],
                "rows": [[a["worker_name"], a["job_role"], a["absent_days"], a["logged_days"], f"{a['absence_rate_pct']}%"] for a in absentees],
            }
            if len(absentees) == 1:
                _set_memory(session_id, last_worker_id=absentees[0]["worker_id"], last_worker_name=absentees[0]["worker_name"])
        return _build_response(
            ok=True,
            query_type="frequent_absences",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_workforce_insights(absenteeism)",
            table=table,
            date_range=f"{insights['period_start']} to {insights['period_end']}",
            source="SQLite (attendance, workers)",
            data={"frequent_absentees": absentees},
        )

    if any(p in norm for p in ("irregular attendance", "irregular", "attendance pattern", "unusual pattern")):
        insights = get_workforce_insights(site_id=sid, db_path=db_path)
        irregular_items = [i for i in insights["insights"] if i["category"] in ("absenteeism", "pattern")]
        if not irregular_items:
            ans = f"Attendance is consistent across all {insights['metrics']['active_workers']} active workers ({insights['metrics']['attendance_rate_pct']}% rate)."
        else:
            ans = "Irregular attendance findings: " + " | ".join(f"{i['title']} — {i['detail']}" for i in irregular_items)
        return _build_response(
            ok=True,
            query_type="irregular_attendance",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_workforce_insights(pattern + absenteeism)",
            kpis=[{"label": "Attendance Rate", "value": f"{insights['metrics']['attendance_rate_pct']}%"}],
            table={
                "columns": ["Finding", "Detail", "Severity"],
                "rows": [[i["title"], i["detail"], i["severity"].upper()] for i in irregular_items],
            } if irregular_items else None,
            date_range=f"{insights['period_start']} to {insights['period_end']}",
            source="SQLite (attendance, workers)",
            data=insights,
        )

    if any(p in norm for p in ("unusual advance", "unusual advances", "insight", "insights", "anomal")):
        insights = get_workforce_insights(site_id=sid, db_path=db_path)
        adv_items = [i for i in insights["insights"] if i["category"] == "advance"]
        if not adv_items:
            ans = f"No unusual cash advance transactions detected in {insights['period_start']} to {insights['period_end']}."
        else:
            ans = "Unusual advance transactions: " + " | ".join(f"{i['title']} — {i['detail']}" for i in adv_items)
        return _build_response(
            ok=True,
            query_type="unusual_advances",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_workforce_insights(advance)",
            table={
                "columns": ["Alert", "Details", "Severity"],
                "rows": [[i["title"], i["detail"], i["severity"].upper()] for i in adv_items],
            } if adv_items else None,
            date_range=f"{insights['period_start']} to {insights['period_end']}",
            source="SQLite (advances, attendance, workers)",
            data=insights,
        )

    # ------------------------------------------------------------------
    # ATTENDANCE QUESTIONS
    # ------------------------------------------------------------------
    # 3. Last 7 days attendance
    if ("last 7 day" in norm or "last seven day" in norm or "7 day" in norm or "past 7" in norm) and "attendance" in norm:
        trend = get_attendance_trend(days=7, end_date=validate_iso_date(target_date), site_id=sid, db_path=db_path)
        total_f = sum(d["full_day"] for d in trend)
        total_h = sum(d["half_day"] for d in trend)
        total_a = sum(d["absent"] for d in trend)
        ans = f"Last 7 days attendance ({trend[0]['date']} to {trend[-1]['date']}): {total_f} full-day, {total_h} half-day, and {total_a} absent entries."
        return _build_response(
            ok=True,
            query_type="attendance_last_7_days",
            answer=ans,
            speech=f"Last 7 days: {total_f} full days, {total_h} half days, {total_a} absences.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_attendance_trend(days=7)",
            kpis=[
                {"label": "Full Days", "value": str(total_f)},
                {"label": "Half Days", "value": str(total_h)},
                {"label": "Absent", "value": str(total_a)},
            ],
            table={
                "columns": ["Date", "Day", "Full Day", "Half Day", "Absent", "Wages (₹)"],
                "rows": [[d["date"], d["label"], d["full_day"], d["half_day"], d["absent"], f"₹{int(d['wages']):,}"] for d in trend],
            },
            chart={
                "type": "bar",
                "title": "Last 7 Days Attendance",
                "labels": [d["label"] for d in trend],
                "datasets": [
                    {"label": "Full Day", "data": [d["full_day"] for d in trend], "backgroundColor": "#22C55E"},
                    {"label": "Half Day", "data": [d["half_day"] for d in trend], "backgroundColor": "#F59E0B"},
                    {"label": "Absent", "data": [d["absent"] for d in trend], "backgroundColor": "#EF4444"},
                ],
            },
            date_range=f"{trend[0]['date']} to {trend[-1]['date']}",
            source="SQLite (attendance)",
            data={"trend": trend},
        )

    # 4. Which workers worked half days?
    if "half day" in norm or "half days" in norm or "arai naal" in norm or "aadha din" in norm:
        if date_explicit:
            att = get_attendance_for_date(attendance_date=work_date, site_id=sid, db_path=db_path)
            half_rows = [r for r in att["records"] if r["status"] == "half_day"]
            if half_rows:
                names = ", ".join(f"{r['worker_name']} ({r['job_role']})" for r in half_rows)
                ans = f"Workers with half-day attendance on {work_date}: {names}."
            else:
                ans = f"No workers had half-day attendance on {work_date}."
            table = {
                "columns": ["Date", "Worker", "Role", "Half-Day Wage"],
                "rows": [[r["attendance_date"], r["worker_name"], r["job_role"], r["wage_earned_formatted"]] for r in half_rows],
            } if half_rows else None
            return _build_response(
                ok=True,
                query_type="half_day_workers",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan=f"get_attendance_for_date(date={work_date}, status='half_day')",
                entities={"date": work_date, "status": "half_day"},
                table=table,
                date_range=work_date,
                source="SQLite (attendance, workers)",
                data={"records": half_rows},
            )

        # Default: inspect the active 7-day window
        weekly = calculate_weekly_wages(site_id=sid, db_path=db_path)
        half_workers = [w for w in weekly["workers"] if w["half_days"] > 0]
        if not half_workers:
            ans = f"No workers logged half days between {weekly['period_start']} and {weekly['period_end']}."
            table = None
        else:
            parts = [f"{w['worker_name']} ({w['half_days']} half day)" for w in half_workers]
            ans = f"Workers with half days ({weekly['period_start']} to {weekly['period_end']}): " + ", ".join(parts) + "."
            table = {
                "columns": ["Worker", "Role", "Half Days", "Half-Day Earnings"],
                "rows": [[w["worker_name"], w["job_role"], w["half_days"], w["half_day_earnings_formatted"]] for w in half_workers],
            }
        return _build_response(
            ok=True,
            query_type="half_day_workers",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="calculate_weekly_wages(half_days > 0)",
            table=table,
            date_range=f"{weekly['period_start']} to {weekly['period_end']}",
            source="SQLite (attendance, workers)",
            data={"workers": half_workers},
        )

    # 5. Show yesterday's attendance (or specific date's / worker's attendance)
    if "attendance" in norm and ("show" in norm or "yesterday" in norm or date_explicit or resolved_worker or name_q):
        target_worker = resolved_worker
        if not target_worker and name_q:
            match = resolve_worker_matches(name_q, role_hint=role_q, site_id=sid, db_path=db_path)
            if match["status"] == "matched":
                target_worker = match["worker"]
        if target_worker:
            weekly_w = calculate_weekly_wages(site_id=sid, worker_id=int(target_worker["id"]), db_path=db_path)
            ws = weekly_w["workers"][0]
            day_att = get_attendance_for_date(attendance_date=work_date, site_id=sid, db_path=db_path)
            day_rec = next((r for r in day_att["records"] if int(r["worker_id"]) == int(target_worker["id"])), None)
            day_text = (
                f"{day_rec['status_label']} on {work_date} ({day_rec['wage_earned_formatted']})"
                if day_rec
                else f"Not marked on {work_date}"
            )
            ans = (
                f"{target_worker['full_name']} ({target_worker['job_role']}) attendance: {day_text}. "
                f"This week ({weekly_w['period_start']} to {weekly_w['period_end']}): "
                f"{ws['full_days']} full day(s), {ws['half_days']} half day(s), {ws['absent_days']} absent."
            )
            _set_memory(session_id, last_worker_id=target_worker["id"], last_worker_name=target_worker["full_name"])
            return _build_response(
                ok=True,
                query_type="worker_attendance",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan=f"calculate_weekly_wages(worker_id={target_worker['id']})",
                entities={"worker": target_worker["full_name"], "date": work_date},
                table={
                    "columns": ["Date", "Status", "Day", "Wage Earned"],
                    "rows": [[d["date"], d["status"].replace("_", " ").title(), d["day"], d["wage_earned_formatted"]] for d in ws["daily_breakdown"]],
                } if ws["daily_breakdown"] else None,
                date_range=f"{weekly_w['period_start']} to {weekly_w['period_end']}",
                source="SQLite (attendance, workers)",
                data={"worker": ws, "day_record": day_rec},
            )

        att = get_attendance_for_date(attendance_date=work_date, site_id=sid, db_path=db_path)
        s = att["summary"]
        if not att["records"]:
            ans = f"No attendance records found for {work_date}."
            table = None
        else:
            ans = (
                f"Attendance for {work_date}: {s['present_count']} present "
                f"({s['full_day_count']} full day, {s['half_day_count']} half day), "
                f"{s['absent_count']} absent. Total wages: {s['total_wages_formatted']}."
            )
            table = {
                "columns": ["Worker", "Role", "Status", "Earned"],
                "rows": [[r["worker_name"], r["job_role"], r["status_label"], r["wage_earned_formatted"]] for r in att["records"]],
            }
        return _build_response(
            ok=True,
            query_type="date_attendance",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan=f"get_attendance_for_date(date={work_date})",
            entities={"date": work_date},
            kpis=[
                {"label": "Present", "value": str(s["present_count"])},
                {"label": "Absent", "value": str(s["absent_count"])},
                {"label": "Day Wages", "value": s["total_wages_formatted"]},
            ],
            table=table,
            date_range=work_date,
            source="SQLite (attendance, workers)",
            data=att,
        )

    # 6. Who is absent today / on date?
    if "absent" in norm:
        att = get_attendance_for_date(attendance_date=work_date, site_id=sid, db_path=db_path)
        absent_rows = [r for r in att["records"] if r["status"] == "absent"]
        unmarked = att["unmarked_workers"]
        if absent_rows:
            names = ", ".join(f"{r['worker_name']} ({r['job_role']})" for r in absent_rows)
            ans = f"Absent on {work_date}: {names}."
            if len(absent_rows) == 1:
                _set_memory(
                    session_id,
                    last_worker_id=absent_rows[0]["worker_id"],
                    last_worker_name=absent_rows[0]["worker_name"],
                    last_date=work_date,
                )
        else:
            ans = f"No workers are marked absent on {work_date}."
        if unmarked:
            ans += f" ({len(unmarked)} worker(s) pending roll call: {', '.join(u['full_name'] for u in unmarked)}.)"
        return _build_response(
            ok=True,
            query_type="absent_today",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan=f"get_attendance_for_date(date={work_date}, status='absent')",
            entities={"date": work_date},
            kpis=[
                {"label": "Absent", "value": str(len(absent_rows))},
                {"label": "Pending", "value": str(len(unmarked))},
            ],
            table={
                "columns": ["Worker", "Role", "Status"],
                "rows": [[r["worker_name"], r["job_role"], r["status_label"]] for r in absent_rows],
            } if absent_rows else None,
            date_range=work_date,
            source="SQLite (attendance, workers)",
            data={"date": work_date, "absent": absent_rows, "unmarked": unmarked},
        )

    # 7. How many workers are present / who is present?
    if "present" in norm:
        att = get_attendance_for_date(attendance_date=work_date, site_id=sid, db_path=db_path)
        s = att["summary"]
        present_rows = [r for r in att["records"] if r["status"] in ("full_day", "half_day")]
        if present_rows:
            names = ", ".join(f"{r['worker_name']} ({r['status_label']})" for r in present_rows)
            ans = f"{s['present_count']} worker(s) are present on {work_date} ({s['full_day_count']} full day, {s['half_day_count']} half day): {names}."
            if len(present_rows) == 1:
                _set_memory(session_id, last_worker_id=present_rows[0]["worker_id"], last_worker_name=present_rows[0]["worker_name"])
        else:
            ans = f"0 workers are marked present on {work_date} yet (out of {s['total_workers']} active workers)."
        return _build_response(
            ok=True,
            query_type="present_today",
            answer=ans,
            speech=f"{s['present_count']} workers are present on {work_date}.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan=f"get_attendance_for_date(date={work_date})",
            entities={"date": work_date},
            kpis=[
                {"label": "Present", "value": str(s["present_count"])},
                {"label": "Full Day", "value": str(s["full_day_count"])},
                {"label": "Half Day", "value": str(s["half_day_count"])},
            ],
            table={
                "columns": ["Worker", "Role", "Status", "Wage Earned"],
                "rows": [[r["worker_name"], r["job_role"], r["status_label"], r["wage_earned_formatted"]] for r in present_rows],
            } if present_rows else None,
            date_range=work_date,
            source="SQLite (attendance, workers)",
            data={"date": work_date, "present": present_rows, "summary": s},
        )

    # ------------------------------------------------------------------
    # WORKER QUESTIONS
    # ------------------------------------------------------------------
    # 8. Highest-paid worker
    if "highest" in norm and any(k in norm for k in ("paid", "wage", "rate", "salary", "earning")):
        if not active_workers:
            ans = "No active workers are registered in this site yet."
            return _build_response(
                ok=True,
                query_type="highest_paid_worker",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan="SELECT MAX(daily_wage_paise) FROM workers",
                source="SQLite (workers)",
            )
        max_paise = max(w["daily_wage_paise"] for w in active_workers)
        top_workers = [w for w in active_workers if w["daily_wage_paise"] == max_paise]
        if len(top_workers) == 1:
            tw = top_workers[0]
            _set_memory(session_id, last_worker_id=tw["id"], last_worker_name=tw["full_name"])
            ans = f"{tw['full_name']} ({tw['job_role']}) is the highest-paid worker at {tw['daily_wage_formatted']}/day."
        else:
            names = ", ".join(f"{w['full_name']} ({w['job_role']})" for w in top_workers)
            ans = f"Highest-paid workers at {format_inr(max_paise)}/day: {names}."
        return _build_response(
            ok=True,
            query_type="highest_paid_worker",
            answer=ans,
            speech=ans,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="SELECT * FROM workers WHERE site_id=? AND is_active=1 ORDER BY daily_wage_paise DESC",
            kpis=[{"label": "Top Daily Rate", "value": format_inr(max_paise)}],
            table={
                "columns": ["Code", "Worker", "Role", "Daily Wage"],
                "rows": [[w["worker_code"], w["full_name"], w["job_role"], w["daily_wage_formatted"]] for w in top_workers],
            },
            source="SQLite (workers)",
            data={"workers": top_workers},
        )

    # 9. How many workers registered / show all active workers
    if ("registered" in norm or "active worker" in norm or "all worker" in norm or "list worker" in norm or "show worker" in norm) or (
        "how many" in norm and "worker" in norm and not any(k in norm for k in ("present", "absent", "half"))
    ):
        if not workers:
            ans = "No workers are registered in this site yet."
            return _build_response(
                ok=True,
                query_type="worker_roster",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan="list_workers(site_id)",
                source="SQLite (workers)",
            )
        ans = (
            f"There are {len(active_workers)} active worker(s) registered "
            f"({len(workers)} total) in {site['name']}."
        )
        return _build_response(
            ok=True,
            query_type="worker_roster",
            answer=ans,
            speech=f"There are {len(active_workers)} active registered workers.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="list_workers(site_id)",
            kpis=[
                {"label": "Active Workers", "value": str(len(active_workers))},
                {"label": "Total Registered", "value": str(len(workers))},
            ],
            table={
                "columns": ["Code", "Name", "Role", "Daily Wage", "Status"],
                "rows": [
                    [w["worker_code"], w["full_name"], w["job_role"], w["daily_wage_formatted"], "Active" if w["is_active"] else "Inactive"]
                    for w in active_workers
                ],
            },
            source="SQLite (workers)",
            data={"workers": active_workers, "total_registered": len(workers)},
        )

    # 10. Specific worker's daily wage ("What is Raju's daily wage?" / follow-up "What is his daily wage?")
    if ("daily wage" in norm or "daily rate" in norm or "per day" in norm or ("wage" in norm and (name_q or resolved_worker))) and not any(
        k in norm for k in ("weekly", "this week", "saturday", "today", "advance")
    ):
        target_worker = resolved_worker
        if not target_worker and name_q:
            match = resolve_worker_matches(name_q, role_hint=role_q, site_id=sid, db_path=db_path)
            if match["status"] == "ambiguous":
                return _build_response(
                    ok=False,
                    query_type="worker_daily_wage",
                    answer=match["message"],
                    speech=match["message"],
                    site=site,
                    detected_lang=detected_lang,
                    norm_q=norm,
                    query_plan="resolve_worker_matches(ambiguous)",
                    needs_clarification=True,
                    clarifications=[{"action_type": "assistant_daily_wage", "candidates": match["candidates"], "prompt": match["message"]}],
                )
            if match["status"] == "matched":
                target_worker = match["worker"]
        if not target_worker:
            ans = (
                f"No active worker named '{name_q}' found in the database."
                if name_q
                else "Please specify which worker's daily wage you want to check."
            )
            return _build_response(
                ok=False,
                query_type="worker_daily_wage",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan="resolve_worker_matches(not_found)",
            )

        _set_memory(session_id, last_worker_id=target_worker["id"], last_worker_name=target_worker["full_name"])
        ans = f"{target_worker['full_name']} ({target_worker['job_role']})'s daily wage is {target_worker['daily_wage_formatted']}."
        return _build_response(
            ok=True,
            query_type="worker_daily_wage",
            answer=ans,
            speech=f"{target_worker['full_name']}'s daily wage is {int(target_worker['daily_wage']):,} rupees.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="SELECT daily_wage_paise FROM workers WHERE id=?",
            entities={"worker": target_worker["full_name"], "role": target_worker["job_role"], "pronoun_resolved": pronoun_resolved},
            kpis=[{"label": "Daily Rate", "value": target_worker["daily_wage_formatted"]}],
            source="SQLite (workers)",
            data={"worker": target_worker},
        )

    # ------------------------------------------------------------------
    # FINANCIAL QUESTIONS
    # ------------------------------------------------------------------
    # 10B. Which site costs me more? / Site-wise cost comparison
    if ("site" in norm or "sites" in norm) and any(k in norm for k in ("cost", "costs", "more", "expense", "expenses", "compare", "highest")):
        comp = get_site_cost_comparison(db_path=db_path)
        sites_list = comp["sites"]
        top = comp["highest_cost_site"]
        if not sites_list or not top:
            ans = "No site labour expenses have been recorded yet."
            return _build_response(
                ok=True,
                query_type="site_cost_comparison",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan="get_site_cost_comparison()",
                source="SQLite (sites, attendance, advances)",
            )
        ans = (
            f"{top['site_name']} costs the most with {top['total_labour_cost_formatted']} total labour cost "
            f"(This week: {top['weekly_gross_formatted']}, This month: {top['monthly_gross_formatted']}) "
            f"across {top['active_workers']} active worker(s)."
        )
        return _build_response(
            ok=True,
            query_type="site_cost_comparison",
            answer=ans,
            speech=f"{top['site_name']} costs the most at {int(top['total_labour_cost']):,} rupees total labour cost.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_site_cost_comparison()",
            kpis=[
                {"label": "Highest Cost Site", "value": top["site_name"]},
                {"label": "Total Cost", "value": top["total_labour_cost_formatted"]},
            ],
            table={
                "columns": ["Site", "Workers", "Weekly Gross", "Monthly Gross", "Total Cost", "Unpaid"],
                "rows": [
                    [s["site_name"], s["active_workers"], s["weekly_gross_formatted"], s["monthly_gross_formatted"], s["total_labour_cost_formatted"], s["unpaid_wages_formatted"]]
                    for s in sites_list
                ],
            },
            chart={
                "type": "bar",
                "title": "Site-Wise Labour Cost Comparison (₹)",
                "labels": [s["site_name"] for s in sites_list],
                "datasets": [
                    {"label": "Weekly Gross", "data": [s["weekly_gross"] for s in sites_list], "backgroundColor": "#2563EB"},
                    {"label": "Monthly Gross", "data": [s["monthly_gross"] for s in sites_list], "backgroundColor": "#22C55E"},
                ],
            },
            source="SQLite (sites, attendance, advances, payout_statuses)",
            data=comp,
        )

    # 10C. Monthly labour expenses
    if "monthly" in norm or ("month" in norm and any(k in norm for k in ("expense", "expenses", "labour", "labor", "cost", "wage", "wages"))):
        fin = get_financial_dashboard(site_id=sid, db_path=db_path)
        m_hist = fin["cash_planning"]["monthly_history"]
        cur_m = m_hist[-1]
        ans = (
            f"Monthly labour expenses for {cur_m['month']} ({site['name']}): "
            f"{cur_m['gross_wages_formatted']} gross wages, {cur_m['advances_formatted']} advances, "
            f"{cur_m['net_payable_formatted']} net payable."
        )
        return _build_response(
            ok=True,
            query_type="monthly_labour_expenses",
            answer=ans,
            speech=f"This month's labour expenses are {int(cur_m['gross_wages']):,} rupees gross wages.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_financial_dashboard(monthly_history)",
            kpis=[
                {"label": f"{cur_m['month']} Gross", "value": cur_m["gross_wages_formatted"]},
                {"label": "Advances", "value": cur_m["advances_formatted"]},
                {"label": "Net Payable", "value": cur_m["net_payable_formatted"]},
            ],
            table={
                "columns": ["Month", "Gross Labour Cost", "Advances", "Net Payable"],
                "rows": [[m["month"], m["gross_wages_formatted"], m["advances_formatted"], m["net_payable_formatted"]] for m in m_hist],
            },
            chart={
                "type": "bar",
                "title": "3-Month Labour Expense Trend (₹)",
                "labels": [m["month"] for m in m_hist],
                "datasets": [
                    {"label": "Gross Wages", "data": [m["gross_wages"] for m in m_hist], "backgroundColor": "#2563EB"},
                    {"label": "Advances", "data": [m["advances"] for m in m_hist], "backgroundColor": "#F59E0B"},
                ],
            },
            date_range=f"{cur_m['period_start']} to {cur_m['period_end']}",
            source="SQLite (attendance, advances, workers)",
            data={"monthly_history": m_hist},
        )

    # 10D. How much money is still unpaid?
    if "unpaid" in norm or ("still" in norm and any(k in norm for k in ("pay", "owe", "pending", "due"))):
        fin = get_financial_dashboard(site_id=sid, db_path=db_path)
        s_fin = fin["summary"]
        wl = fin["weekly_liability"]
        ans = (
            f"Unpaid wages in {site['name']}: {s_fin['unpaid_wages_formatted']} total unpaid "
            f"(Current week unpaid: {wl['unpaid_amount_formatted']}, Already paid: {s_fin['paid_wages_formatted']})."
        )
        return _build_response(
            ok=True,
            query_type="unpaid_wages",
            answer=ans,
            speech=f"Total unpaid wages are {int(s_fin['unpaid_wages']):,} rupees.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="get_financial_dashboard(unpaid_wages)",
            kpis=[
                {"label": "Total Unpaid", "value": s_fin["unpaid_wages_formatted"]},
                {"label": "This Week Unpaid", "value": wl["unpaid_amount_formatted"]},
                {"label": "Paid Wages", "value": s_fin["paid_wages_formatted"]},
            ],
            date_range=f"{wl['period_start']} to {wl['period_end']}",
            source="SQLite (attendance, advances, payout_statuses)",
            data=fin,
        )

    # 11. Which worker has the highest advance deduction?
    if "highest" in norm and "advance" in norm:
        weekly = calculate_weekly_wages(site_id=sid, db_path=db_path)
        with_adv = sorted(
            [w for w in weekly["workers"] if w["total_advances_paise"] > 0],
            key=lambda x: x["total_advances_paise"],
            reverse=True,
        )
        if not with_adv:
            ans = f"No cash advances were deducted between {weekly['period_start']} and {weekly['period_end']}."
            return _build_response(
                ok=True,
                query_type="highest_advance_deduction",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan="calculate_weekly_wages(ORDER BY total_advances_paise DESC)",
                date_range=f"{weekly['period_start']} to {weekly['period_end']}",
                source="SQLite (advances, workers)",
            )
        top_adv = with_adv[0]
        _set_memory(session_id, last_worker_id=top_adv["worker_id"], last_worker_name=top_adv["worker_name"])
        ans = (
            f"{top_adv['worker_name']} ({top_adv['job_role']}) has the highest advance deduction "
            f"for {weekly['period_start']} to {weekly['period_end']}: {top_adv['total_advances_formatted']} "
            f"(Net payable: {top_adv['net_payable_formatted']})."
        )
        return _build_response(
            ok=True,
            query_type="highest_advance_deduction",
            answer=ans,
            speech=f"{top_adv['worker_name']} has the highest advance deduction at {int(top_adv['total_advances']):,} rupees.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="calculate_weekly_wages(ORDER BY total_advances_paise DESC)",
            kpis=[{"label": "Highest Advance", "value": top_adv["total_advances_formatted"]}],
            table={
                "columns": ["Worker", "Role", "Advances", "Gross Wages", "Net Payable"],
                "rows": [[w["worker_name"], w["job_role"], w["total_advances_formatted"], w["gross_earnings_formatted"], w["net_payable_formatted"]] for w in with_adv],
            },
            date_range=f"{weekly['period_start']} to {weekly['period_end']}",
            source="SQLite (advances, workers)",
            data={"workers": with_adv},
        )

    # 12. Today's total advance
    if ("today" in norm or "todays" in norm or date_explicit) and any(k in norm for k in ("advance", "advances")) and not (name_q or resolved_worker):
        adv_data = list_advances(site_id=sid, start_date=work_date, end_date=work_date, db_path=db_path)
        txs = adv_data["transactions"]
        total_fmt = adv_data["summary"]["total_formatted"]
        total_num = adv_data["summary"]["total"]
        ans = f"Total cash advances on {work_date}: {total_fmt} across {len(txs)} transaction(s)."
        return _build_response(
            ok=True,
            query_type="today_total_advance",
            answer=ans,
            speech=f"Total advance on {work_date} is {int(total_num):,} rupees.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan=f"list_advances(date={work_date})",
            entities={"date": work_date},
            kpis=[
                {"label": f"Advances ({work_date})", "value": total_fmt},
                {"label": "Transactions", "value": str(len(txs))},
            ],
            table={
                "columns": ["Worker", "Role", "Amount", "Notes"],
                "rows": [[t["worker_name"], t["job_role"], t["amount_formatted"], t["notes"] or t["source"]] for t in txs],
            } if txs else None,
            date_range=work_date,
            source="SQLite (advances, workers)",
            data=adv_data,
        )

    # 13. Today's total wage
    if ("today" in norm or "todays" in norm) and any(k in norm for k in ("wage", "wages", "cost", "total", "pay", "earned")):
        att = get_attendance_for_date(attendance_date=work_date, site_id=sid, db_path=db_path)
        s = att["summary"]
        ans = (
            f"Today's total wage ({work_date}) is {s['total_wages_formatted']} "
            f"across {s['present_count']} present worker(s) "
            f"({s['full_day_count']} full day, {s['half_day_count']} half day)."
        )
        return _build_response(
            ok=True,
            query_type="today_total_wage",
            answer=ans,
            speech=f"Today's total wage is {int(s['total_wages']):,} rupees for {s['present_count']} workers.",
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan=f"get_attendance_for_date(date={work_date})",
            entities={"date": work_date},
            kpis=[
                {"label": "Today's Wages", "value": s["total_wages_formatted"]},
                {"label": "Present", "value": str(s["present_count"])},
            ],
            table={
                "columns": ["Worker", "Role", "Status", "Earned"],
                "rows": [[r["worker_name"], r["job_role"], r["status_label"], r["wage_earned_formatted"]] for r in att["records"]],
            } if att["records"] else None,
            date_range=work_date,
            source="SQLite (attendance, workers)",
            data={"date": work_date, "summary": s},
        )

    # 14. Worker-specific advance ("How much advance has Raju received?" / "Raju ku evlo advance kuduthirukkom?")
    if (name_q or resolved_worker) and any(k in norm for k in ("advance", "advances", "udhar", "munpanam", "mungada")):
        target_worker = resolved_worker
        if not target_worker:
            match = resolve_worker_matches(name_q, role_hint=role_q, site_id=sid, db_path=db_path)
            if match["status"] == "ambiguous":
                return _build_response(
                    ok=False,
                    query_type="worker_advance",
                    answer=match["message"],
                    speech=match["message"],
                    site=site,
                    detected_lang=detected_lang,
                    norm_q=norm,
                    query_plan="resolve_worker_matches(ambiguous)",
                    needs_clarification=True,
                    clarifications=[{"action_type": "assistant_advance", "candidates": match["candidates"], "prompt": match["message"]}],
                )
            if match["status"] == "not_found":
                ans = f"No active worker named '{name_q}' found in the database."
                return _build_response(
                    ok=False,
                    query_type="worker_advance",
                    answer=ans,
                    speech=ans,
                    site=site,
                    detected_lang=detected_lang,
                    norm_q=norm,
                    query_plan="resolve_worker_matches(not_found)",
                )
            target_worker = match["worker"]

        _set_memory(session_id, last_worker_id=target_worker["id"], last_worker_name=target_worker["full_name"])
        adv_data = list_advances(site_id=target_worker["site_id"], worker_id=target_worker["id"], db_path=db_path)
        weekly = calculate_weekly_wages(site_id=target_worker["site_id"], worker_id=target_worker["id"], db_path=db_path)
        w_week = weekly["workers"][0] if weekly["workers"] else None
        tx_count = adv_data["summary"]["count"]
        total_fmt = adv_data["summary"]["total_formatted"]
        total_num = adv_data["summary"]["total"]

        if tx_count == 0:
            ans = f"{target_worker['full_name']} ({target_worker['job_role']}) has received ₹0 in cash advances."
            speech = f"{target_worker['full_name']} has received zero rupees advance."
            table = None
        else:
            latest = adv_data["transactions"][0]["advance_date"]
            week_adv_fmt = w_week["total_advances_formatted"] if w_week else total_fmt
            ans = (
                f"{target_worker['full_name']} ({target_worker['job_role']}) received {total_fmt} total across {tx_count} transaction(s) "
                f"(latest on {latest}; current 7-day advances: {week_adv_fmt})."
            )
            speech = f"{target_worker['full_name']} received {int(total_num):,} rupees advance across {tx_count} transactions."
            table = {
                "columns": ["Date", "Amount", "Notes"],
                "rows": [[t["advance_date"], t["amount_formatted"], t["notes"] or t["source"]] for t in adv_data["transactions"][:10]],
            }
        return _build_response(
            ok=True,
            query_type="worker_advance",
            answer=ans,
            speech=speech,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="list_advances(worker_id) + calculate_weekly_wages(worker_id)",
            entities={"worker": target_worker["full_name"], "role": target_worker["job_role"], "pronoun_resolved": pronoun_resolved},
            kpis=[
                {"label": "Total Advances", "value": total_fmt},
                {"label": "Transactions", "value": str(tx_count)},
            ],
            table=table,
            date_range=f"{weekly['period_start']} to {weekly['period_end']}",
            source="SQLite (advances, workers)",
            data={"worker": target_worker, "advances": adv_data, "weekly": w_week},
        )

    # 15. Weekly contractor payment / worker weekly payout ("Calculate this week's total wages.", "How much money do I need to pay?")
    if any(k in norm for k in ("weekly", "contractor", "payout", "total payment", "saturday", "wage", "wages", "pay", "sambalam", "pagaar", "sambala", "money")):
        if name_q or resolved_worker:
            target_worker = resolved_worker
            if not target_worker:
                match = resolve_worker_matches(name_q, role_hint=role_q, site_id=sid, db_path=db_path)
                if match["status"] == "ambiguous":
                    return _build_response(
                        ok=False,
                        query_type="worker_weekly_wage",
                        answer=match["message"],
                        speech=match["message"],
                        site=site,
                        detected_lang=detected_lang,
                        norm_q=norm,
                        query_plan="resolve_worker_matches(ambiguous)",
                        needs_clarification=True,
                        clarifications=[{"action_type": "payout_summary", "candidates": match["candidates"], "prompt": match["message"]}],
                    )
                if match["status"] == "matched":
                    target_worker = match["worker"]
            if target_worker:
                _set_memory(session_id, last_worker_id=target_worker["id"], last_worker_name=target_worker["full_name"])
                weekly = calculate_weekly_wages(site_id=target_worker["site_id"], worker_id=target_worker["id"], db_path=db_path)
                ws = weekly["workers"][0]
                ans = (
                    f"{ws['worker_name']} ({ws['job_role']}) weekly net payable ({weekly['period_start']} to {weekly['period_end']}): "
                    f"{ws['net_payable_formatted']} (Gross {ws['gross_earnings_formatted']} − Advances {ws['total_advances_formatted']})."
                )
                return _build_response(
                    ok=True,
                    query_type="worker_weekly_wage",
                    answer=ans,
                    speech=f"{ws['worker_name']} gets {int(ws['net_payable']):,} rupees.",
                    site=site,
                    detected_lang=detected_lang,
                    norm_q=norm,
                    query_plan="calculate_weekly_wages(worker_id)",
                    entities={"worker": ws["worker_name"], "pronoun_resolved": pronoun_resolved},
                    kpis=[
                        {"label": "Gross", "value": ws["gross_earnings_formatted"]},
                        {"label": "Advances", "value": ws["total_advances_formatted"]},
                        {"label": "Net Payable", "value": ws["net_payable_formatted"]},
                    ],
                    table={
                        "columns": ["Date", "Day", "Status", "Earned"],
                        "rows": [[d["date"], d["day"], d["status"].replace("_", " ").title(), d["wage_earned_formatted"]] for d in ws["daily_breakdown"]],
                    } if ws["daily_breakdown"] else None,
                    date_range=f"{weekly['period_start']} to {weekly['period_end']}",
                    source="SQLite (attendance, advances, workers)",
                    data={"worker_summary": ws, "period_start": weekly["period_start"], "period_end": weekly["period_end"]},
                )

        weekly = calculate_weekly_wages(site_id=sid, db_path=db_path)
        t = weekly["totals"]
        if t["worker_count"] == 0:
            ans = "No active workers or wage records exist in this site yet."
            return _build_response(
                ok=True,
                query_type="weekly_contractor_payment",
                answer=ans,
                speech=ans,
                site=site,
                detected_lang=detected_lang,
                norm_q=norm,
                query_plan="calculate_weekly_wages(site_id)",
                date_range=f"{weekly['period_start']} to {weekly['period_end']}",
                source="SQLite (attendance, advances, workers)",
                data=weekly,
            )

        ans = (
            f"Total weekly contractor payment ({weekly['period_start']} to {weekly['period_end']}) is "
            f"{t['net_payable_formatted']} net payable across {t['worker_count']} active workers "
            f"(Gross: {t['gross_earnings_formatted']}, Advances deducted: {t['total_advances_formatted']})."
        )
        speech = f"Total weekly contractor payment is {int(t['net_payable']):,} rupees net payable."
        return _build_response(
            ok=True,
            query_type="weekly_contractor_payment",
            answer=ans,
            speech=speech,
            site=site,
            detected_lang=detected_lang,
            norm_q=norm,
            query_plan="calculate_weekly_wages(site_id)",
            kpis=[
                {"label": "Gross Wages", "value": t["gross_earnings_formatted"]},
                {"label": "Advances", "value": t["total_advances_formatted"]},
                {"label": "Net Payable", "value": t["net_payable_formatted"]},
            ],
            table={
                "columns": ["Worker", "Role", "Full/Half", "Gross", "Advances", "Net Payable"],
                "rows": [
                    [w["worker_name"], w["job_role"], f"{w['full_days']}F/{w['half_days']}H", w["gross_earnings_formatted"], w["total_advances_formatted"], w["net_payable_formatted"]]
                    for w in weekly["workers"]
                ],
            },
            chart={
                "type": "bar",
                "title": "Weekly Payout Breakdown by Worker (₹)",
                "labels": [w["worker_name"] for w in weekly["workers"]],
                "datasets": [
                    {"label": "Gross", "data": [w["gross_earnings"] for w in weekly["workers"]], "backgroundColor": "#2563EB"},
                    {"label": "Advances", "data": [w["total_advances"] for w in weekly["workers"]], "backgroundColor": "#F59E0B"},
                    {"label": "Net Payable", "data": [w["net_payable"] for w in weekly["workers"]], "backgroundColor": "#22C55E"},
                ],
            },
            date_range=f"{weekly['period_start']} to {weekly['period_end']}",
            source="SQLite (attendance, advances, workers)",
            data=weekly,
        )

    return _build_response(
        ok=False,
        query_type="unrecognized",
        answer=(
            "I could not match that to a site query. Try asking: "
            "'Who is absent today?', 'Show yesterday's attendance', 'Who is the highest-paid worker?', "
            "'How much advance has Raju received?', 'Compare this week's wages with last week', "
            "or 'Which workers have frequent absences?'."
        ),
        speech="Command not recognized. Please ask about attendance, workers, advances, or wages.",
        site=site,
        detected_lang=detected_lang,
        norm_q=norm,
        query_plan="unrecognized",
    )
