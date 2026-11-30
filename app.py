"""Flask REST API and web server for SITEVOICE AI."""

from __future__ import annotations

import os
import secrets
from datetime import date, timedelta
from typing import Any, Optional

from flask import Flask, Response, g, jsonify, redirect, render_template, request, session, url_for

from advance_service import delete_advance, list_advances, record_advance, update_advance
from analytics_service import get_workforce_insights
from anomaly_detector import detect_all_anomalies, get_source_record_detail, review_anomaly_alert
from assistant_service import answer_contractor_question, clear_conversation_memory
from audit_service import get_audit_dashboard_and_logs, record_audit_event, write_audit_log
from auth_service import (
    AuthenticationError,
    DuplicateEmailError,
    RateLimitError,
    authenticate_user,
    change_user_password,
    create_password_reset_token,
    create_user,
    ensure_default_users,
    get_permitted_site_ids,
    get_user_by_id,
    list_users,
    register_user,
    reset_password_with_token,
    update_user,
)
from financial_service import get_financial_dashboard, get_site_cost_comparison, simulate_what_if_scenario
from report_service import generate_csv_export, generate_export
from attendance_service import (
    DuplicateAttendanceError,
    cancel_last_entry,
    delete_attendance,
    get_attendance_for_date,
    get_attendance_trend,
    get_daily_site_summary,
    list_attendance_audit_logs,
    record_attendance,
)
from command_parser import execute_command, parse_command, resolve_clarification
from database import (
    format_inr,
    get_db,
    get_default_site_id,
    init_db,
    paise_to_rupees,
    reset_demo_data,
    utc_now_iso,
)
from wage_calculator import DuplicatePaymentError, calculate_weekly_wages, generate_payout_speech, set_payout_status
from worker_service import create_worker, delete_worker, get_worker_profile, list_workers, update_worker


class PermissionDeniedError(PermissionError):
    """Raised when a user lacks role or site-assignment permission."""


def create_app(db_path: Optional[str] = None, seed_demo: bool = True) -> Flask:
    """Create and configure the Flask application."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    app.config["SITEVOICE_DB_PATH"] = db_path
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)

    init_db(seed_demo=seed_demo, db_path=db_path)
    ensure_default_users(db_path=db_path)

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    def _db() -> Optional[str]:
        return app.config.get("SITEVOICE_DB_PATH")

    def _site_id_param() -> Optional[int]:
        raw = request.args.get("site_id")
        if raw is None or raw == "":
            return None
        return int(raw)

    def _current_user() -> dict[str, Any]:
        return getattr(g, "current_user", None) or {}

    def _require_admin() -> dict[str, Any]:
        user = _current_user()
        if user.get("role") != "ADMIN":
            raise PermissionDeniedError("Administrator permission is required for this action.")
        return user

    def _resolve_authorized_site_id(explicit_site_id: Optional[int]) -> Optional[int]:
        user = _current_user()
        if user.get("role") == "ADMIN":
            return int(explicit_site_id) if explicit_site_id is not None else None
        permitted = get_permitted_site_ids(user, db_path=_db())
        if not permitted:
            raise PermissionDeniedError("No construction sites are assigned to your account.")
        if explicit_site_id is not None:
            sid = int(explicit_site_id)
            if sid not in permitted:
                raise PermissionDeniedError("Access denied: you are not assigned to this construction site.")
            return sid
        return permitted[0]

    def _assert_worker_access(worker_id: int) -> int:
        with get_db(_db()) as conn:
            row = conn.execute("SELECT site_id FROM workers WHERE id = ?", (int(worker_id),)).fetchone()
        if not row:
            return int(worker_id)
        _resolve_authorized_site_id(int(row["site_id"]))
        return int(row["site_id"])

    def _assert_record_access(table_name: str, record_id: int) -> None:
        if table_name not in ("attendance", "advances"):
            return
        with get_db(_db()) as conn:
            row = conn.execute(f"SELECT site_id FROM {table_name} WHERE id = ?", (int(record_id),)).fetchone()
        if row:
            _resolve_authorized_site_id(int(row["site_id"]))

    @app.before_request
    def enforce_authentication():
        public_paths = {
            "/login",
            "/register",
            "/api/auth/login",
            "/api/auth/register",
            "/api/auth/forgot-password",
            "/api/auth/reset-password",
            "/api/auth/logout",
            "/api/health",
        }
        if request.path in public_paths or request.path.startswith("/static/"):
            return None
        uid = session.get("user_id")
        user = get_user_by_id(int(uid), db_path=_db()) if uid else None
        if not user:
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Authentication required.", "auth_required": True}), 401
            return redirect(url_for("login_page"))
        g.current_user = user
        return None

    @app.errorhandler(PermissionDeniedError)
    def handle_permission_denied(err: PermissionDeniedError):
        return jsonify({"ok": False, "error": str(err)}), 403

    @app.errorhandler(ValueError)
    def handle_value_error(err: ValueError):
        return jsonify({"ok": False, "error": str(err)}), 400

    @app.errorhandler(404)
    def handle_not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "Endpoint not found."}), 404
        if not getattr(g, "current_user", None):
            return redirect(url_for("login_page"))
        return render_template("index.html"), 404

    @app.errorhandler(500)
    def handle_server_error(_err):
        return jsonify({"ok": False, "error": "An unexpected internal server error occurred."}), 500

    @app.get("/login")
    def login_page():
        uid = session.get("user_id")
        if uid and get_user_by_id(int(uid), db_path=_db()):
            return redirect(url_for("index"))
        tab = request.args.get("tab", "login")
        return render_template("login.html", initial_tab="register" if tab == "register" else "login")

    @app.get("/register")
    def register_page():
        uid = session.get("user_id")
        if uid and get_user_by_id(int(uid), db_path=_db()):
            return redirect(url_for("index"))
        return render_template("login.html", initial_tab="register")

    @app.post("/api/auth/register")
    def api_auth_register():
        payload = request.get_json(silent=True) or {}
        try:
            user = register_user(
                full_name=str(payload.get("full_name", "")),
                email=str(payload.get("email", "")),
                password=str(payload.get("password", "")),
                confirm_password=str(payload.get("confirm_password", "")),
                db_path=_db(),
            )
        except DuplicateEmailError as dup:
            return jsonify({"ok": False, "error": str(dup)}), 409
        except ValueError as ve:
            return jsonify({"ok": False, "error": str(ve)}), 400

        record_audit_event(
            actor=user,
            action="CREATE",
            record_type="user",
            record_id=int(user["id"]),
            site_id=None,
            previous_values=None,
            updated_values={"username": user["username"], "email": user["email"], "role": user["role"]},
            summary=f"Registered user '{user['email']}' ({user['role']})",
            source="register",
            db_path=_db(),
        )
        return (
            jsonify(
                {
                    "ok": True,
                    "user": user,
                    "redirect": "/login",
                    "message": "Registration successful. Please sign in with your email and password.",
                }
            ),
            201,
        )

    @app.post("/api/auth/forgot-password")
    def api_auth_forgot_password():
        payload = request.get_json(silent=True) or {}
        ident = str(payload.get("email", "") or payload.get("username", "")).strip()
        client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "127.0.0.1").split(",")[0].strip()
        is_local = (os.environ.get("FLASK_ENV") != "production") and client_ip in ("127.0.0.1", "::1", "localhost", "")
        try:
            res = create_password_reset_token(ident, allow_local_demo=is_local, db_path=_db())
        except PermissionError as pe:
            return jsonify({"ok": False, "error": str(pe), "smtp_configured": False}), 403
        except AuthenticationError as ae:
            return jsonify({"ok": False, "error": str(ae)}), 404
        except ValueError as ve:
            return jsonify({"ok": False, "error": str(ve)}), 400

        record_audit_event(
            actor={"id": res["user_id"], "username": res["username"], "role": "SYSTEM"},
            action="UPDATE",
            record_type="user",
            record_id=int(res["user_id"]),
            site_id=None,
            previous_values=None,
            updated_values={"reset_token_requested": True},
            summary=f"Local demo password reset token generated for '{res['email']}'",
            source="forgot_password",
            db_path=_db(),
        )
        return jsonify({"ok": True, **res})

    @app.post("/api/auth/reset-password")
    def api_auth_reset_password():
        payload = request.get_json(silent=True) or {}
        ident = str(payload.get("email", "") or payload.get("username", "")).strip()
        try:
            user = reset_password_with_token(
                identifier_input=ident,
                token=str(payload.get("token", "")),
                new_password=str(payload.get("new_password", "")),
                confirm_password=str(payload.get("confirm_password", "")),
                db_path=_db(),
            )
        except AuthenticationError as ae:
            return jsonify({"ok": False, "error": str(ae)}), 400
        except ValueError as ve:
            return jsonify({"ok": False, "error": str(ve)}), 400

        record_audit_event(
            actor=user,
            action="UPDATE",
            record_type="user",
            record_id=int(user["id"]),
            site_id=None,
            previous_values={"password_reset": False},
            updated_values={"email": user["email"], "password_reset": True},
            summary=f"Password reset completed for '{user['email']}'",
            source="reset_password",
            db_path=_db(),
        )
        return jsonify(
            {
                "ok": True,
                "redirect": "/login",
                "message": "Password reset successful. Please sign in with your new password.",
            }
        )

    @app.post("/api/auth/login")
    def api_auth_login():
        payload = request.get_json(silent=True) or {}
        ident = str(payload.get("email") or payload.get("username") or "").strip()
        password = str(payload.get("password", ""))
        remember_me = bool(payload.get("remember_me", False))
        client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "127.0.0.1").split(",")[0].strip()
        try:
            user = authenticate_user(ident, password, client_ip=client_ip, db_path=_db())
        except RateLimitError as rle:
            return jsonify({"ok": False, "error": str(rle), "rate_limited": True}), 429
        except AuthenticationError as ae:
            return jsonify({"ok": False, "error": str(ae)}), 401

        session.clear()
        session["user_id"] = user["id"]
        session["role"] = user["role"]
        session["username"] = user["username"]
        session.permanent = remember_me
        record_audit_event(
            actor=user,
            action="LOGIN",
            record_type="auth",
            record_id=int(user["id"]),
            site_id=None,
            previous_values=None,
            updated_values={
                "username": user["username"],
                "role": user["role"],
                "remember_me": remember_me,
                "ip": client_ip,
            },
            summary=f"User {user['username']} ({user['role']}) logged in",
            source="auth",
            db_path=_db(),
        )
        return jsonify({"ok": True, "user": user})

    @app.post("/api/auth/logout")
    def api_auth_logout():
        uid = session.get("user_id")
        actor = get_user_by_id(int(uid), db_path=_db()) if uid else None
        session.clear()
        if actor:
            record_audit_event(
                actor=actor,
                action="LOGOUT",
                record_type="auth",
                record_id=int(actor["id"]),
                site_id=None,
                previous_values={"username": actor["username"], "role": actor["role"]},
                updated_values=None,
                summary=f"User {actor['username']} ({actor['role']}) logged out",
                source="auth",
                db_path=_db(),
            )
        return jsonify({"ok": True, "message": "Logged out successfully."})

    @app.get("/api/auth/me")
    def api_auth_me():
        return jsonify({"ok": True, "user": _current_user()})

    @app.post("/api/auth/change-password")
    def api_change_password():
        user = _current_user()
        payload = request.get_json(silent=True) or {}
        current_pw = str(payload.get("current_password", ""))
        new_pw = str(payload.get("new_password", ""))
        try:
            updated = change_user_password(int(user["id"]), current_pw, new_pw, db_path=_db())
        except AuthenticationError as ae:
            return jsonify({"ok": False, "error": str(ae)}), 400
        record_audit_event(
            actor=updated,
            action="UPDATE",
            record_type="user",
            record_id=int(updated["id"]),
            site_id=updated["assigned_site_ids"][0] if updated.get("role") != "ADMIN" and updated.get("assigned_site_ids") else None,
            previous_values={"password_updated": False},
            updated_values={"username": updated["username"], "password_updated": True},
            summary=f"Password updated for user '{updated['username']}'",
            source="profile",
            db_path=_db(),
        )
        return jsonify({"ok": True, "message": "Password updated successfully."})

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "service": "sitevoice-ai", "timestamp": utc_now_iso()})

    # ------------------------------------------------------------------
    # Sites & User Management (RBAC)
    # ------------------------------------------------------------------
    @app.get("/api/sites")
    def api_list_sites():
        user = _current_user()
        permitted = set(get_permitted_site_ids(user, db_path=_db()))
        search_q = str(request.args.get("search", "")).strip().lower()
        status_filter = str(request.args.get("status", "")).strip().lower()
        today_iso = date.today().isoformat()
        with get_db(_db()) as conn:
            rows = conn.execute("SELECT * FROM sites ORDER BY id ASC").fetchall()
            sup_rows = conn.execute(
                """
                SELECT usa.site_id, u.id AS user_id, u.username, u.full_name, u.role
                FROM user_site_assignments usa
                JOIN users u ON u.id = usa.user_id
                WHERE u.is_active = 1
                ORDER BY u.username ASC
                """
            ).fetchall()
            worker_counts = {
                int(r["site_id"]): int(r["cnt"])
                for r in conn.execute(
                    "SELECT site_id, COUNT(*) AS cnt FROM workers WHERE is_active = 1 GROUP BY site_id"
                ).fetchall()
            }
            att_stats = {
                int(r["site_id"]): (int(r["present_cnt"] or 0), int(r["wage_paise"] or 0))
                for r in conn.execute(
                    """
                    SELECT site_id,
                           SUM(CASE WHEN status IN ('full_day', 'half_day') THEN 1 ELSE 0 END) AS present_cnt,
                           COALESCE(SUM(wage_earned_paise), 0) AS wage_paise
                    FROM attendance
                    WHERE attendance_date = ?
                    GROUP BY site_id
                    """,
                    (today_iso,),
                ).fetchall()
            }
            sups_by_site: dict[int, list[dict[str, Any]]] = {}
            for sr in sup_rows:
                sups_by_site.setdefault(int(sr["site_id"]), []).append(
                    {"id": int(sr["user_id"]), "username": sr["username"], "full_name": sr["full_name"], "role": sr["role"]}
                )
            sites = []
            for r in rows:
                sid = int(r["id"])
                if user.get("role") != "ADMIN" and sid not in permitted:
                    continue
                is_act = bool(r["is_active"])
                if status_filter == "active" and not is_act:
                    continue
                if status_filter == "inactive" and is_act:
                    continue
                if search_q and search_q not in (r["name"] or "").lower() and search_q not in (r["location"] or "").lower():
                    continue
                present_today, wage_paise = att_stats.get(sid, (0, 0))
                sites.append(
                    {
                        "id": sid,
                        "name": r["name"],
                        "location": r["location"],
                        "supervisor_name": r["supervisor_name"],
                        "is_active": is_act,
                        "assigned_users": sups_by_site.get(sid, []),
                        "active_workers": worker_counts.get(sid, 0),
                        "today_present": present_today,
                        "today_wage_liability": paise_to_rupees(wage_paise),
                        "today_wage_liability_formatted": format_inr(wage_paise),
                        "created_at": r["created_at"],
                    }
                )
        return jsonify({"ok": True, "sites": sites})

    @app.post("/api/sites")
    def api_create_site():
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        name = str(payload.get("name", "")).strip()
        if not name:
            return jsonify({"ok": False, "error": "Site name is required."}), 400
        location = str(payload.get("location", "")).strip()
        supervisor = str(payload.get("supervisor_name", "")).strip()
        sup_uid = payload.get("supervisor_user_id")
        now_iso = utc_now_iso()
        with get_db(_db()) as conn:
            cur = conn.execute(
                "INSERT INTO sites (name, location, supervisor_name, is_active, created_at) VALUES (?, ?, ?, 1, ?)",
                (name, location, supervisor, now_iso),
            )
            site_id = int(cur.lastrowid)
            if sup_uid:
                u_row = conn.execute("SELECT id, full_name FROM users WHERE id = ?", (int(sup_uid),)).fetchone()
                if not u_row:
                    raise ValueError(f"Supervisor user ID {sup_uid} not found.")
                conn.execute(
                    "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                    (int(sup_uid), site_id, admin["id"], now_iso),
                )
                if not supervisor:
                    conn.execute("UPDATE sites SET supervisor_name = ? WHERE id = ?", (u_row["full_name"], site_id))
            row = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
            site_dict = {
                "id": int(row["id"]),
                "name": row["name"],
                "location": row["location"],
                "supervisor_name": row["supervisor_name"],
                "is_active": bool(row["is_active"]),
            }
            write_audit_log(
                conn,
                actor=admin,
                action="CREATE",
                record_type="site",
                record_id=site_id,
                site_id=site_id,
                previous_values=None,
                updated_values=site_dict,
                summary=f"Created construction site '{row['name']}'",
                source="admin",
                created_at=now_iso,
            )
        return (
            jsonify(
                {
                    "ok": True,
                    "site": site_dict,
                }
            ),
            201,
        )

    @app.put("/api/sites/<int:site_id>")
    def api_update_site(site_id: int):
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        with get_db(_db()) as conn:
            existing = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
            if not existing:
                return jsonify({"ok": False, "error": "Site not found."}), 404
            name = str(payload.get("name", existing["name"])).strip()
            if not name:
                raise ValueError("Site name cannot be empty.")
            location = str(payload.get("location", existing["location"])).strip()
            supervisor_name = str(payload.get("supervisor_name", existing["supervisor_name"])).strip()
            is_active = 1 if payload.get("is_active", bool(existing["is_active"])) else 0
            if is_active == 0 and bool(existing["is_active"]):
                other_active = conn.execute(
                    "SELECT COUNT(*) FROM sites WHERE is_active = 1 AND id != ?", (site_id,)
                ).fetchone()[0]
                if other_active == 0:
                    raise ValueError("Cannot deactivate the last remaining active construction site.")
            conn.execute(
                "UPDATE sites SET name = ?, location = ?, supervisor_name = ?, is_active = ? WHERE id = ?",
                (name, location, supervisor_name, is_active, site_id),
            )
            row = conn.execute("SELECT * FROM sites WHERE id = ?", (site_id,)).fetchone()
            was_active = bool(existing["is_active"])
            now_active = bool(is_active)
            s_action = "DEACTIVATE" if (was_active and not now_active) else ("ACTIVATE" if (not was_active and now_active) else "UPDATE")
            prev_site = {
                "name": existing["name"],
                "location": existing["location"],
                "supervisor_name": existing["supervisor_name"],
                "is_active": was_active,
            }
            new_site = {
                "id": int(row["id"]),
                "name": row["name"],
                "location": row["location"],
                "supervisor_name": row["supervisor_name"],
                "is_active": now_active,
            }
            write_audit_log(
                conn,
                actor=admin,
                action=s_action,
                record_type="site",
                record_id=site_id,
                site_id=site_id,
                previous_values=prev_site,
                updated_values=new_site,
                summary=f"{s_action.title()} site '{row['name']}'",
                source="admin",
            )
        return jsonify({"ok": True, "site": new_site})

    @app.post("/api/sites/<int:site_id>/assign")
    def api_assign_site_users(site_id: int):
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        raw_ids = payload.get("user_ids")
        if raw_ids is None and payload.get("user_id") is not None:
            raw_ids = [payload.get("user_id")]
        user_ids = [int(uid) for uid in (raw_ids or []) if str(uid).strip()]
        now_iso = utc_now_iso()
        with get_db(_db()) as conn:
            site_row = conn.execute("SELECT id, name FROM sites WHERE id = ?", (site_id,)).fetchone()
            if not site_row:
                return jsonify({"ok": False, "error": "Site not found."}), 404
            prev_rows = conn.execute(
                "SELECT user_id FROM user_site_assignments WHERE site_id = ?", (site_id,)
            ).fetchall()
            prev_uids = [int(r["user_id"]) for r in prev_rows]
            conn.execute(
                """
                DELETE FROM user_site_assignments
                WHERE site_id = ? AND user_id IN (SELECT id FROM users WHERE role = 'SUPERVISOR')
                """,
                (site_id,),
            )
            assigned_names: list[str] = []
            for uid in user_ids:
                u = conn.execute("SELECT id, full_name FROM users WHERE id = ?", (uid,)).fetchone()
                if not u:
                    raise ValueError(f"User ID {uid} not found.")
                conn.execute(
                    "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                    (uid, site_id, admin["id"], now_iso),
                )
                assigned_names.append(u["full_name"])
            if assigned_names:
                conn.execute("UPDATE sites SET supervisor_name = ? WHERE id = ?", (", ".join(assigned_names), site_id))
            write_audit_log(
                conn,
                actor=admin,
                action="ASSIGN",
                record_type="site",
                record_id=site_id,
                site_id=site_id,
                previous_values={"assigned_user_ids": prev_uids},
                updated_values={"assigned_user_ids": user_ids, "supervisors": assigned_names},
                summary=f"Assigned supervisor(s) to site '{site_row['name']}'",
                source="admin",
                created_at=now_iso,
            )
        return jsonify({"ok": True, "site_id": site_id, "assigned_user_ids": user_ids})

    @app.get("/api/users")
    def api_list_users():
        _require_admin()
        return jsonify({"ok": True, "users": list_users(db_path=_db())})

    @app.post("/api/users")
    def api_create_user():
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        user = create_user(payload, created_by_user_id=admin["id"], db_path=_db())
        record_audit_event(
            actor=admin,
            action="CREATE",
            record_type="user",
            record_id=int(user["id"]),
            site_id=user["assigned_site_ids"][0] if user.get("assigned_site_ids") else None,
            previous_values=None,
            updated_values={
                "username": user["username"],
                "full_name": user["full_name"],
                "role": user["role"],
                "assigned_site_ids": user["assigned_site_ids"],
                "is_active": user["is_active"],
            },
            summary=f"Created {user['role']} account '{user['username']}'",
            source="admin",
            db_path=_db(),
        )
        return jsonify({"ok": True, "user": user}), 201

    @app.put("/api/users/<int:user_id>")
    def api_update_user(user_id: int):
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        if int(user_id) == int(admin["id"]) and payload.get("is_active") is False:
            raise ValueError("Cannot deactivate your own active admin account.")
        prev_user = get_user_by_id(user_id, db_path=_db())
        user = update_user(user_id, payload, updated_by_user_id=admin["id"], db_path=_db())
        if not user:
            return jsonify({"ok": False, "error": "User not found."}), 404
        u_action = "UPDATE"
        if prev_user and prev_user.get("is_active") and not user.get("is_active"):
            u_action = "DEACTIVATE"
        elif payload.get("is_active") is False:
            u_action = "DEACTIVATE"
        record_audit_event(
            actor=admin,
            action=u_action,
            record_type="user",
            record_id=int(user["id"]),
            site_id=user["assigned_site_ids"][0] if user.get("assigned_site_ids") else None,
            previous_values={
                "role": prev_user["role"],
                "is_active": prev_user["is_active"],
                "assigned_site_ids": prev_user["assigned_site_ids"],
            } if prev_user else None,
            updated_values={
                "username": user["username"],
                "role": user["role"],
                "is_active": user["is_active"],
                "assigned_site_ids": user["assigned_site_ids"],
            },
            summary=f"{u_action.title()} user '{user['username']}' ({user['role']})",
            source="admin",
            db_path=_db(),
        )
        return jsonify({"ok": True, "user": user})

    # ------------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------------
    @app.get("/api/dashboard")
    def api_dashboard():
        site_id = _resolve_authorized_site_id(_site_id_param())
        target_date = request.args.get("date") or date.today().isoformat()

        att_data = get_attendance_for_date(attendance_date=target_date, site_id=site_id, db_path=_db())
        adv_data = list_advances(site_id=site_id, db_path=_db())
        weekly = calculate_weekly_wages(site_id=site_id, db_path=_db())
        trend = get_attendance_trend(days=7, end_date=target_date, site_id=site_id, db_path=_db())
        analytics = get_workforce_insights(site_id=site_id, db_path=_db())

        with get_db(_db()) as conn:
            sid = site_id or get_default_site_id(conn)
            total_workers = conn.execute(
                "SELECT COUNT(*) FROM workers WHERE site_id = ? AND is_active = 1", (sid,)
            ).fetchone()[0]
            all_workers_count = conn.execute("SELECT COUNT(*) FROM workers WHERE site_id = ?", (sid,)).fetchone()[0]

            act_rows = conn.execute(
                """
                SELECT id, action_type, summary, raw_voice_text, language, created_at
                FROM activity_logs
                WHERE site_id = ?
                ORDER BY id DESC
                LIMIT 15
                """,
                (sid,),
            ).fetchall()

            voice_rows = conn.execute(
                """
                SELECT id, action_type, summary, raw_voice_text, language, created_at
                FROM activity_logs
                WHERE site_id = ? AND raw_voice_text != ''
                ORDER BY id DESC
                LIMIT 8
                """,
                (sid,),
            ).fetchall()

            site_rows = conn.execute("SELECT * FROM sites ORDER BY id ASC").fetchall()
            permitted_sites = set(get_permitted_site_ids(_current_user(), db_path=_db()))
            is_admin = _current_user().get("role") == "ADMIN"

        today_summary = att_data["summary"]
        today_adv_paise = adv_data["summary"]["today_total_paise"]
        weekly_gross_paise = weekly["totals"]["gross_earnings_paise"]
        weekly_net_paise = weekly["totals"]["net_payable_paise"]

        return jsonify(
            {
                "ok": True,
                "date": target_date,
                "active_site": weekly["site"],
                "sites": [
                    {
                        "id": int(s["id"]),
                        "name": s["name"],
                        "location": s["location"],
                        "supervisor_name": s["supervisor_name"],
                        "is_active": bool(s["is_active"]),
                    }
                    for s in site_rows
                    if is_admin or int(s["id"]) in permitted_sites
                ],
                "stats": {
                    "total_workers": int(total_workers),
                    "all_workers_count": int(all_workers_count),
                    "present_today": today_summary["present_count"],
                    "full_day_today": today_summary["full_day_count"],
                    "half_day_today": today_summary["half_day_count"],
                    "absent_today": today_summary["absent_count"],
                    "unmarked_today": today_summary["unmarked_count"],
                    "today_wages": today_summary["total_wages"],
                    "today_wages_formatted": today_summary["total_wages_formatted"],
                    "today_advances": paise_to_rupees(today_adv_paise),
                    "today_advances_formatted": format_inr(today_adv_paise),
                    "estimated_weekly_gross": paise_to_rupees(weekly_gross_paise),
                    "estimated_weekly_gross_formatted": format_inr(weekly_gross_paise),
                    "estimated_weekly_wages": paise_to_rupees(weekly_net_paise),
                    "estimated_weekly_wages_formatted": format_inr(weekly_net_paise),
                },
                "today_attendance": att_data,
                "attendance_trend": trend,
                "weekly_overview": weekly,
                "analytics": analytics,
                "recent_activity": [dict(r) for r in act_rows],
                "recent_voice_commands": [dict(r) for r in voice_rows],
            }
        )

    # ------------------------------------------------------------------
    # Workers
    # ------------------------------------------------------------------
    @app.get("/api/workers")
    def api_list_workers():
        site_id = _resolve_authorized_site_id(_site_id_param())
        search = request.args.get("search", "")
        active_only = request.args.get("active_only", "false").lower() == "true"
        workers = list_workers(site_id=site_id, search=search, active_only=active_only, db_path=_db())
        return jsonify({"ok": True, "workers": workers})

    @app.post("/api/workers")
    def api_create_worker():
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        if payload.get("site_id"):
            payload = dict(payload)
            payload["site_id"] = _resolve_authorized_site_id(int(payload["site_id"]))
        worker = create_worker(payload, actor=admin, db_path=_db())
        return jsonify({"ok": True, "worker": worker}), 201

    @app.get("/api/workers/<int:worker_id>")
    def api_get_worker(worker_id: int):
        profile = get_worker_profile(worker_id, db_path=_db())
        if not profile:
            return jsonify({"ok": False, "error": "Worker not found."}), 404
        _resolve_authorized_site_id(int(profile["site_id"]))
        return jsonify({"ok": True, "worker": profile})

    @app.put("/api/workers/<int:worker_id>")
    def api_update_worker(worker_id: int):
        admin = _require_admin()
        _assert_worker_access(worker_id)
        payload = request.get_json(silent=True) or {}
        if payload.get("site_id"):
            payload = dict(payload)
            payload["site_id"] = _resolve_authorized_site_id(int(payload["site_id"]))
        worker = update_worker(worker_id, payload, actor=admin, db_path=_db())
        if not worker:
            return jsonify({"ok": False, "error": "Worker not found."}), 404
        return jsonify({"ok": True, "worker": worker})

    @app.delete("/api/workers/<int:worker_id>")
    def api_delete_worker(worker_id: int):
        admin = _require_admin()
        _assert_worker_access(worker_id)
        deleted = delete_worker(worker_id, actor=admin, db_path=_db())
        if not deleted:
            return jsonify({"ok": False, "error": "Worker not found."}), 404
        return jsonify({"ok": True, "message": "Worker deleted."})

    # ------------------------------------------------------------------
    # Attendance
    # ------------------------------------------------------------------
    @app.get("/api/attendance")
    def api_get_attendance():
        target_date = request.args.get("date") or date.today().isoformat()
        site_id = _resolve_authorized_site_id(_site_id_param())
        data = get_attendance_for_date(attendance_date=target_date, site_id=site_id, db_path=_db())
        return jsonify({"ok": True, **data})

    @app.post("/api/attendance")
    def api_record_attendance():
        payload = request.get_json(silent=True) or {}
        worker_id = payload.get("worker_id")
        status = payload.get("status")
        if not worker_id or not status:
            return jsonify({"ok": False, "error": "worker_id and status are required."}), 400
        _assert_worker_access(int(worker_id))
        allow_update = bool(payload.get("allow_update", False))
        if allow_update and _current_user().get("role") != "ADMIN":
            raise PermissionDeniedError("Only admins can edit existing attendance records.")

        try:
            rec = record_attendance(
                worker_id=int(worker_id),
                status=str(status),
                attendance_date=payload.get("attendance_date"),
                source=str(payload.get("source", "manual")),
                raw_command=str(payload.get("raw_command", "")),
                notes=str(payload.get("notes", "")),
                allow_update=allow_update,
                language=str(payload.get("language", "en-IN")),
                actor=_current_user(),
                db_path=_db(),
            )
            return jsonify({"ok": True, "record": rec}), 201
        except DuplicateAttendanceError as dup:
            return jsonify({"ok": False, "duplicate": True, "error": str(dup), "existing": dup.existing}), 409

    @app.delete("/api/attendance/<int:attendance_id>")
    def api_delete_attendance(attendance_id: int):
        _require_admin()
        _assert_record_access("attendance", attendance_id)
        deleted = delete_attendance(attendance_id, actor=_current_user(), db_path=_db())
        if not deleted:
            return jsonify({"ok": False, "error": "Attendance record not found."}), 404
        return jsonify({"ok": True, "message": "Attendance entry deleted."})

    @app.post("/api/attendance/cancel-last")
    def api_cancel_last():
        payload = request.get_json(silent=True) or {}
        raw_site = payload.get("site_id") or _site_id_param()
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        res = cancel_last_entry(site_id=site_id, actor=_current_user(), db_path=_db())
        return jsonify({"ok": res["cancelled"], **res})

    # ------------------------------------------------------------------
    # Cash Advances
    # ------------------------------------------------------------------
    @app.get("/api/advances")
    def api_list_advances():
        site_id = _resolve_authorized_site_id(_site_id_param())
        worker_id = request.args.get("worker_id")
        if worker_id:
            _assert_worker_access(int(worker_id))
        data = list_advances(
            site_id=site_id,
            worker_id=int(worker_id) if worker_id else None,
            start_date=request.args.get("start_date"),
            end_date=request.args.get("end_date"),
            db_path=_db(),
        )
        return jsonify({"ok": True, **data})

    @app.post("/api/advances")
    def api_create_advance():
        payload = request.get_json(silent=True) or {}
        worker_id = payload.get("worker_id")
        amount = payload.get("amount")
        if not worker_id or amount is None:
            return jsonify({"ok": False, "error": "worker_id and amount are required."}), 400
        _assert_worker_access(int(worker_id))
        adv = record_advance(
            worker_id=int(worker_id),
            amount=amount,
            advance_date=payload.get("advance_date"),
            notes=str(payload.get("notes", "")),
            source=str(payload.get("source", "manual")),
            raw_command=str(payload.get("raw_command", "")),
            language=str(payload.get("language", "en-IN")),
            actor=_current_user(),
            db_path=_db(),
        )
        return jsonify({"ok": True, "advance": adv}), 201

    @app.put("/api/advances/<int:advance_id>")
    def api_update_advance(advance_id: int):
        admin = _require_admin()
        _assert_record_access("advances", advance_id)
        payload = request.get_json(silent=True) or {}
        adv = update_advance(advance_id, payload, actor=admin, db_path=_db())
        if not adv:
            return jsonify({"ok": False, "error": "Advance record not found."}), 404
        return jsonify({"ok": True, "advance": adv})

    @app.delete("/api/advances/<int:advance_id>")
    def api_delete_advance(advance_id: int):
        admin = _require_admin()
        _assert_record_access("advances", advance_id)
        deleted = delete_advance(advance_id, actor=admin, db_path=_db())
        if not deleted:
            return jsonify({"ok": False, "error": "Advance record not found."}), 404
        return jsonify({"ok": True, "message": "Advance deleted."})

    # ------------------------------------------------------------------
    # Weekly Wages & Payout Assistant
    # ------------------------------------------------------------------
    @app.get("/api/wages/weekly")
    def api_weekly_wages():
        site_id = _resolve_authorized_site_id(_site_id_param())
        worker_id = request.args.get("worker_id")
        if worker_id:
            _assert_worker_access(int(worker_id))
        report = calculate_weekly_wages(
            start_date=request.args.get("start_date"),
            end_date=request.args.get("end_date"),
            site_id=site_id,
            worker_id=int(worker_id) if worker_id else None,
            db_path=_db(),
        )
        record_audit_event(
            actor=_current_user(),
            action="CALCULATE",
            record_type="wage",
            record_id=int(worker_id) if worker_id else int(report["site"]["id"]),
            site_id=int(report["site"]["id"]),
            previous_values=None,
            updated_values={
                "period_start": report["period_start"],
                "period_end": report["period_end"],
                "worker_count": report["totals"]["worker_count"],
                "gross_earnings": report["totals"]["gross_earnings"],
                "total_advances": report["totals"]["total_advances"],
                "net_payable": report["totals"]["net_payable"],
            },
            summary=f"Calculated weekly wages ({report['period_start']} to {report['period_end']}): Net {report['totals']['net_payable_formatted']}",
            source="wages",
            db_path=_db(),
        )
        return jsonify({"ok": True, **report})

    @app.post("/api/wages/payout-status")
    def api_set_payout_status():
        admin = _require_admin()
        payload = request.get_json(silent=True) or {}
        worker_id = payload.get("worker_id")
        period_start = payload.get("period_start")
        period_end = payload.get("period_end")
        status = payload.get("status", "paid")
        if not worker_id or not period_start or not period_end:
            return jsonify({"ok": False, "error": "worker_id, period_start, and period_end are required."}), 400
        _assert_worker_access(int(worker_id))
        try:
            res = set_payout_status(
                worker_id=int(worker_id),
                period_start=str(period_start),
                period_end=str(period_end),
                status=str(status),
                allow_update=bool(payload.get("allow_update", False)),
                actor=admin,
                db_path=_db(),
            )
            return jsonify({"ok": True, **res})
        except DuplicatePaymentError as dup:
            return jsonify({"ok": False, "duplicate": True, "error": str(dup)}), 409

    @app.get("/api/wages/payout-speech")
    def api_payout_speech():
        site_id = _resolve_authorized_site_id(_site_id_param())
        worker_id = request.args.get("worker_id")
        if worker_id:
            _assert_worker_access(int(worker_id))
        total_only = request.args.get("total_only", "false").lower() == "true"
        data = generate_payout_speech(
            start_date=request.args.get("start_date"),
            end_date=request.args.get("end_date"),
            site_id=site_id,
            worker_id=int(worker_id) if worker_id else None,
            total_only=total_only,
            db_path=_db(),
        )
        return jsonify({"ok": True, **data})

    # ------------------------------------------------------------------
    # Voice Command Processing
    # ------------------------------------------------------------------
    @app.post("/api/voice/parse")
    def api_voice_parse():
        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text", "")).strip()
        raw_site = payload.get("site_id")
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        parsed = parse_command(
            text,
            site_id=site_id,
            target_date=payload.get("date"),
            language=payload.get("language"),
            db_path=_db(),
        )
        return jsonify({"ok": True, **parsed})

    @app.post("/api/voice/command")
    def api_voice_command():
        payload = request.get_json(silent=True) or {}
        text = str(payload.get("text", "")).strip()
        raw_site = payload.get("site_id")
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        raw_conf = payload.get("confidence")
        confidence = float(raw_conf) if raw_conf is not None and raw_conf != "" else None
        allow_update = bool(payload.get("allow_update", False))
        if allow_update and _current_user().get("role") != "ADMIN":
            raise PermissionDeniedError("Only admins can edit existing attendance records.")
        if _current_user().get("role") != "ADMIN":
            probe = parse_command(text, site_id=site_id, target_date=payload.get("date"), language=payload.get("language"), db_path=_db())
            if any(a.get("allow_update") for a in probe.get("actions", [])):
                raise PermissionDeniedError("Only admins can edit existing attendance records.")
        result = execute_command(
            raw_text=text,
            site_id=site_id,
            target_date=payload.get("date"),
            language=str(payload.get("language", "en-IN")),
            last_confirmation=str(payload.get("last_confirmation", "")),
            allow_update=allow_update,
            confidence=confidence,
            confirmed=bool(payload.get("confirmed", False)),
            require_approval=bool(payload.get("require_approval", False)),
            actor=_current_user(),
            db_path=_db(),
        )
        return jsonify(result)

    @app.post("/api/voice/clarify")
    def api_voice_clarify():
        payload = request.get_json(silent=True) or {}
        worker_id = payload.get("worker_id")
        action_type = payload.get("action_type")
        if not worker_id or not action_type:
            return jsonify({"ok": False, "error": "worker_id and action_type are required."}), 400
        _assert_worker_access(int(worker_id))
        allow_update = bool(payload.get("allow_update", False))
        if allow_update and _current_user().get("role") != "ADMIN":
            raise PermissionDeniedError("Only admins can edit existing attendance records.")
        raw_site = payload.get("site_id")
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        result = resolve_clarification(
            worker_id=int(worker_id),
            action_type=str(action_type),
            status=payload.get("status"),
            amount=payload.get("amount"),
            attendance_date=payload.get("attendance_date"),
            raw_command=str(payload.get("raw_command", "")),
            allow_update=allow_update,
            language=str(payload.get("language", "en-IN")),
            site_id=site_id,
            actor=_current_user(),
            db_path=_db(),
        )
        return jsonify(result)

    # ------------------------------------------------------------------
    # Workforce Analytics & AI Contractor Assistant
    # ------------------------------------------------------------------
    @app.get("/api/analytics")
    def api_analytics():
        site_id = _resolve_authorized_site_id(_site_id_param())
        days = int(request.args.get("days", 14))
        insights = get_workforce_insights(site_id=site_id, days=days, db_path=_db())
        return jsonify({"ok": True, **insights})

    @app.post("/api/assistant/ask")
    def api_assistant_ask():
        payload = request.get_json(silent=True) or {}
        question = str(payload.get("question", "")).strip()
        raw_site = payload.get("site_id")
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        session_id = str(payload.get("session_id") or "default").strip()
        res = answer_contractor_question(
            question=question,
            site_id=site_id,
            target_date=payload.get("date"),
            session_id=session_id,
            language=payload.get("language"),
            db_path=_db(),
        )
        return jsonify(res)

    @app.post("/api/assistant/reset")
    def api_assistant_reset():
        payload = request.get_json(silent=True) or {}
        session_id = payload.get("session_id")
        clear_conversation_memory(str(session_id) if session_id else None)
        return jsonify({"ok": True, "message": "Assistant conversation memory cleared."})

    # ------------------------------------------------------------------
    # Phase 4: AI Anomaly Detection & Human Review
    # ------------------------------------------------------------------
    @app.get("/api/anomalies")
    def api_anomalies():
        site_id = _resolve_authorized_site_id(_site_id_param())
        days = int(request.args.get("days", 30))
        report = detect_all_anomalies(site_id=site_id, days=days, db_path=_db())
        return jsonify({"ok": True, **report})

    @app.post("/api/anomalies/review")
    def api_review_anomaly():
        _require_admin()
        payload = request.get_json(silent=True) or {}
        alert_key = payload.get("alert_key")
        review_status = payload.get("review_status", "reviewed")
        if not alert_key:
            return jsonify({"ok": False, "error": "alert_key is required."}), 400
        raw_site = payload.get("site_id")
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        res = review_anomaly_alert(
            alert_key=str(alert_key),
            review_status=str(review_status),
            review_notes=str(payload.get("review_notes", "")),
            site_id=site_id,
            worker_id=int(payload["worker_id"]) if payload.get("worker_id") else None,
            category=str(payload.get("category", "general")),
            severity=str(payload.get("severity", "medium")),
            db_path=_db(),
        )
        return jsonify({"ok": True, "review": res})

    @app.get("/api/anomalies/source/<table_name>/<int:record_id>")
    def api_anomaly_source(table_name: str, record_id: int):
        _assert_record_access(table_name, record_id)
        site_id = _resolve_authorized_site_id(_site_id_param())
        detail = get_source_record_detail(table_name, record_id, site_id=site_id, db_path=_db())
        if not detail:
            return jsonify({"ok": False, "error": "Original transaction not found."}), 404
        return jsonify({"ok": True, "record": detail})

    # ------------------------------------------------------------------
    # Phase 5: Financial Intelligence, Cash Planning & What-If Simulator
    # ------------------------------------------------------------------
    @app.get("/api/finance/dashboard")
    def api_finance_dashboard():
        site_id = _resolve_authorized_site_id(_site_id_param())
        data = get_financial_dashboard(
            site_id=site_id,
            start_date=request.args.get("start_date"),
            end_date=request.args.get("end_date"),
            db_path=_db(),
        )
        return jsonify({"ok": True, **data})

    @app.get("/api/finance/sites")
    def api_finance_sites():
        user = _current_user()
        data = get_site_cost_comparison(
            start_date=request.args.get("start_date"),
            end_date=request.args.get("end_date"),
            db_path=_db(),
        )
        if user.get("role") != "ADMIN":
            permitted = set(get_permitted_site_ids(user, db_path=_db()))
            filtered = [s for s in data["sites"] if s["site_id"] in permitted]
            data["sites"] = filtered
            non_zero = [r for r in filtered if r["total_labour_cost_paise"] > 0 or r["weekly_gross_paise"] > 0]
            data["highest_cost_site"] = max(non_zero, key=lambda r: (r["total_labour_cost_paise"], r["weekly_gross_paise"])) if non_zero else None
        return jsonify({"ok": True, **data})

    @app.post("/api/finance/simulate")
    def api_finance_simulate():
        payload = request.get_json(silent=True) or {}
        raw_site = payload.get("site_id")
        site_id = _resolve_authorized_site_id(int(raw_site) if raw_site else None)
        res = simulate_what_if_scenario(
            site_id=site_id,
            additional_workers=int(payload.get("additional_workers", 0)),
            additional_worker_daily_wage=payload.get("additional_worker_daily_wage"),
            wage_increase_pct=float(payload.get("wage_increase_pct", 0.0)),
            daily_wage_delta=float(payload.get("daily_wage_delta", 0.0)),
            working_days=float(payload.get("working_days", 6.0)),
            attendance_rate_pct=float(payload.get("attendance_rate_pct", 100.0)),
            db_path=_db(),
        )
        return jsonify({"ok": True, **res})

    # ------------------------------------------------------------------
    # Audit History & CSV Exports
    # ------------------------------------------------------------------
    @app.get("/api/audit/logs")
    def api_audit_logs():
        user = _current_user()
        raw_site = _site_id_param()
        site_id = _resolve_authorized_site_id(raw_site) if raw_site is not None else None
        allowed = None if user.get("role") == "ADMIN" else get_permitted_site_ids(user, db_path=_db())
        data = get_audit_dashboard_and_logs(
            site_id=site_id,
            allowed_site_ids=allowed,
            start_date=request.args.get("start_date") or None,
            end_date=request.args.get("end_date") or None,
            user_filter=request.args.get("user") or None,
            action=request.args.get("action") or None,
            record_type=request.args.get("record_type") or None,
            search=request.args.get("search") or None,
            limit=int(request.args.get("limit", 200)),
            db_path=_db(),
        )
        return jsonify({"ok": True, **data})

    @app.get("/api/audit/attendance")
    def api_attendance_audit():
        user = _current_user()
        raw_site = _site_id_param()
        site_id = _resolve_authorized_site_id(raw_site) if raw_site is not None else None
        allowed = None if user.get("role") == "ADMIN" else get_permitted_site_ids(user, db_path=_db())
        logs = list_attendance_audit_logs(
            site_id=site_id,
            allowed_site_ids=allowed,
            attendance_date=request.args.get("date") or None,
            action=request.args.get("action") or None,
            limit=int(request.args.get("limit", 100)),
            db_path=_db(),
        )
        return jsonify({"ok": True, "audit_logs": logs})

    @app.get("/api/summary/daily")
    def api_daily_summary():
        site_id = _resolve_authorized_site_id(_site_id_param())
        summary = get_daily_site_summary(
            attendance_date=request.args.get("date") or None,
            site_id=site_id,
            db_path=_db(),
        )
        return jsonify({"ok": True, **summary})

    @app.get("/api/reports/export/<report_type>")
    def api_export_csv(report_type: str):
        user = _current_user()
        raw_site = _site_id_param()
        site_id = _resolve_authorized_site_id(raw_site)
        allowed = None if user.get("role") == "ADMIN" else get_permitted_site_ids(user, db_path=_db())
        raw_wid = request.args.get("worker_id")
        worker_id = int(raw_wid) if raw_wid else None
        if worker_id is not None:
            _assert_worker_access(worker_id)
        export_format = (request.args.get("format") or "csv").strip().lower()
        payload, mimetype, filename = generate_export(
            report_type,
            export_format=export_format,
            site_id=site_id,
            allowed_site_ids=allowed,
            target_date=request.args.get("date") or None,
            start_date=request.args.get("start_date") or None,
            end_date=request.args.get("end_date") or None,
            worker_id=worker_id,
            month=request.args.get("month") or None,
            db_path=_db(),
        )
        return Response(
            payload,
            mimetype=mimetype,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # Activity Logs & Demo Reset
    # ------------------------------------------------------------------
    @app.get("/api/activity")
    def api_activity():
        site_id = _resolve_authorized_site_id(_site_id_param())
        limit = min(max(int(request.args.get("limit", 30)), 1), 100)
        with get_db(_db()) as conn:
            sid = site_id or get_default_site_id(conn)
            rows = conn.execute(
                """
                SELECT id, action_type, summary, raw_voice_text, language, created_at
                FROM activity_logs
                WHERE site_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (sid, limit),
            ).fetchall()
        return jsonify({"ok": True, "activity": [dict(r) for r in rows]})

    @app.post("/api/demo/reset")
    def api_demo_reset():
        _require_admin()
        site_id = reset_demo_data(db_path=_db())
        clear_conversation_memory()
        return jsonify(
            {
                "ok": True,
                "site_id": site_id,
                "message": "Demo site data reset successfully.",
            }
        )

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3000"))
    debug = os.environ.get("FLASK_ENV") == "development"
    app.run(host="0.0.0.0", port=port, debug=debug)
