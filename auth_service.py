"""Authentication, RBAC (ADMIN/SUPERVISOR), site assignment, and rate-limiting service."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, get_default_site_id, utc_now_iso

VALID_ROLES = ("ADMIN", "SUPERVISOR")
MAX_FAILED_ATTEMPTS = 5
RATE_LIMIT_WINDOW_MINUTES = 5
RESET_TOKEN_EXPIRY_MINUTES = 15
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


class AuthenticationError(ValueError):
    """Raised on invalid credentials or disabled accounts."""


class RateLimitError(ValueError):
    """Raised when too many failed login attempts occur in the rate-limit window."""


class DuplicateEmailError(ValueError):
    """Raised when attempting to register with an email address that already exists."""


def hash_password(password: str) -> str:
    """Hash a plaintext password using Werkzeug's PBKDF2-HMAC-SHA256."""
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters long.")
    return generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a candidate password against a stored password hash."""
    if not password or not password_hash:
        return False
    return check_password_hash(password_hash, password)


def _format_user(conn: Any, row: Any) -> dict[str, Any]:
    uid = int(row["id"])
    assigned = conn.execute(
        """
        SELECT s.id, s.name, s.location, s.is_active
        FROM user_site_assignments usa
        JOIN sites s ON s.id = usa.site_id
        WHERE usa.user_id = ?
        ORDER BY s.id ASC
        """,
        (uid,),
    ).fetchall()
    assigned_sites = [
        {
            "id": int(s["id"]),
            "name": s["name"],
            "location": s["location"],
            "is_active": bool(s["is_active"]),
        }
        for s in assigned
    ]
    return {
        "id": uid,
        "username": row["username"],
        "full_name": row["full_name"],
        "email": row["email"],
        "role": row["role"],
        "is_active": bool(row["is_active"]),
        "assigned_sites": assigned_sites,
        "assigned_site_ids": [s["id"] for s in assigned_sites],
        "created_at": row["created_at"],
    }


def ensure_default_users(db_path: Optional[str] = None) -> None:
    """
    Create initial ADMIN (and optional local demo SUPERVISOR) accounts when the users table is empty.
    Can be skipped cleanly via SITEVOICE_SKIP_DEFAULT_USERS=true so the first registered user becomes ADMIN.
    Never uses hardcoded production credentials: in production (FLASK_ENV=production), reads
    SITEVOICE_ADMIN_PASSWORD or generates an ephemeral bootstrap password if SITEVOICE_SEED_DEMO != 'true'.
    """
    if os.environ.get("SITEVOICE_SKIP_DEFAULT_USERS", "").lower() == "true":
        return

    with get_db(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count > 0:
            return

        now_iso = utc_now_iso()
        is_prod = os.environ.get("FLASK_ENV") == "production"
        seed_demo_auth = (not is_prod) or (os.environ.get("SITEVOICE_SEED_DEMO", "").lower() == "true")

        admin_username = os.environ.get("SITEVOICE_ADMIN_USERNAME", "admin").strip().lower() or "admin"
        admin_password = os.environ.get("SITEVOICE_ADMIN_PASSWORD", "").strip()
        if not admin_password:
            admin_password = "Admin@1234" if seed_demo_auth else secrets.token_urlsafe(16)

        conn.execute(
            """
            INSERT OR IGNORE INTO users (username, full_name, email, password_hash, role, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'ADMIN', 1, ?, ?)
            """,
            (admin_username, "Site Contractor Admin", f"{admin_username}@sitevoice.local", hash_password(admin_password), now_iso, now_iso),
        )
        admin_row = conn.execute("SELECT id FROM users WHERE username = ? LIMIT 1", (admin_username,)).fetchone()
        if not admin_row:
            return
        admin_id = int(admin_row["id"])

        first_site = conn.execute("SELECT id FROM sites ORDER BY id ASC LIMIT 1").fetchone()
        if first_site:
            conn.execute(
                "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                (admin_id, int(first_site["id"]), admin_id, now_iso),
            )

        if seed_demo_auth:
            sup_username = os.environ.get("SITEVOICE_SUPERVISOR_USERNAME", "supervisor").strip().lower() or "supervisor"
            sup_password = os.environ.get("SITEVOICE_SUPERVISOR_PASSWORD", "").strip() or "Super@1234"
            conn.execute(
                """
                INSERT OR IGNORE INTO users (username, full_name, email, password_hash, role, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'SUPERVISOR', 1, ?, ?)
                """,
                (sup_username, "Maistry Karthik", f"{sup_username}@sitevoice.local", hash_password(sup_password), now_iso, now_iso),
            )
            sup_row = conn.execute("SELECT id FROM users WHERE username = ? LIMIT 1", (sup_username,)).fetchone()
            if sup_row and first_site:
                conn.execute(
                    "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                    (int(sup_row["id"]), int(first_site["id"]), admin_id, now_iso),
                )


def authenticate_user(
    identifier_input: str,
    password: str,
    client_ip: str = "127.0.0.1",
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Verify credentials against SQLite user table with DB-backed rate limiting."""
    ident_clean = (identifier_input or "").strip().lower()
    if not ident_clean or not password:
        raise AuthenticationError("Username/email and password are required.")

    rate_key = f"{ident_clean}|{client_ip or 'unknown'}"
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)).replace(microsecond=0).isoformat()
    now_iso = utc_now_iso()

    with get_db(db_path) as conn:
        failed_recent = conn.execute(
            """
            SELECT COUNT(*) FROM login_attempts
            WHERE identifier = ? AND succeeded = 0 AND attempted_at >= ?
            """,
            (rate_key, cutoff),
        ).fetchone()[0]

        if failed_recent >= MAX_FAILED_ATTEMPTS:
            raise RateLimitError(
                f"Too many failed login attempts. Please try again after {RATE_LIMIT_WINDOW_MINUTES} minutes."
            )

        row = conn.execute(
            """
            SELECT * FROM users
            WHERE LOWER(username) = ? OR (email != '' AND LOWER(email) = ?)
            LIMIT 1
            """,
            (ident_clean, ident_clean),
        ).fetchone()

        if not row or not verify_password(password, row["password_hash"]):
            conn.execute(
                "INSERT INTO login_attempts (identifier, attempted_at, succeeded) VALUES (?, ?, 0)",
                (rate_key, now_iso),
            )
            conn.commit()
            raise AuthenticationError("Invalid username/email or password.")

        if not bool(row["is_active"]):
            raise AuthenticationError("This user account has been deactivated. Contact your admin.")

        conn.execute("DELETE FROM login_attempts WHERE identifier = ? AND succeeded = 0", (rate_key,))
        conn.execute(
            "INSERT INTO login_attempts (identifier, attempted_at, succeeded) VALUES (?, ?, 1)",
            (rate_key, now_iso),
        )
        return _format_user(conn, row)


def get_user_by_id(user_id: int, db_path: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Return active user profile and assigned sites."""
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        if not row or not bool(row["is_active"]):
            return None
        return _format_user(conn, row)


def get_permitted_site_ids(user: dict[str, Any], db_path: Optional[str] = None) -> list[int]:
    """Return list of site IDs the user is allowed to access."""
    if user.get("role") == "ADMIN":
        with get_db(db_path) as conn:
            rows = conn.execute("SELECT id FROM sites ORDER BY id ASC").fetchall()
            return [int(r["id"]) for r in rows]
    return [int(sid) for sid in user.get("assigned_site_ids", [])]


def list_users(db_path: Optional[str] = None) -> list[dict[str, Any]]:
    """List all registered users (admin view, excluding password hashes)."""
    with get_db(db_path) as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY role ASC, username ASC").fetchall()
        return [_format_user(conn, r) for r in rows]


def create_user(data: dict[str, Any], created_by_user_id: Optional[int] = None, db_path: Optional[str] = None) -> dict[str, Any]:
    """Create a new ADMIN or SUPERVISOR user with optional site assignments."""
    username = str(data.get("username", "")).strip().lower()
    if not username or len(username) < 3:
        raise ValueError("Username must be at least 3 characters.")
    password = str(data.get("password", ""))
    role = str(data.get("role", "SUPERVISOR")).strip().upper()
    if role not in VALID_ROLES:
        raise ValueError(f"Role must be one of {VALID_ROLES}.")
    full_name = str(data.get("full_name", "")).strip() or username.title()
    email = str(data.get("email", "")).strip().lower()
    site_ids = [int(s) for s in (data.get("site_ids") or []) if str(s).strip()]

    pw_hash = hash_password(password)
    now_iso = utc_now_iso()

    with get_db(db_path) as conn:
        dup = conn.execute("SELECT id FROM users WHERE LOWER(username) = ?", (username,)).fetchone()
        if dup:
            raise ValueError(f"Username '{username}' already exists.")
        cur = conn.execute(
            """
            INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (username, full_name, email, pw_hash, role, now_iso, now_iso),
        )
        uid = int(cur.lastrowid)
        for sid in site_ids:
            exists = conn.execute("SELECT id FROM sites WHERE id = ?", (sid,)).fetchone()
            if not exists:
                raise ValueError(f"Site ID {sid} does not exist.")
            conn.execute(
                "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                (uid, sid, created_by_user_id, now_iso),
            )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return _format_user(conn, row)


def update_user(
    user_id: int,
    data: dict[str, Any],
    updated_by_user_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Update user role, active flag, full_name, email, optional password, or site assignments."""
    with get_db(db_path) as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        if not existing:
            return None

        role = str(data.get("role", existing["role"])).strip().upper()
        if role not in VALID_ROLES:
            raise ValueError(f"Role must be one of {VALID_ROLES}.")
        full_name = str(data.get("full_name", existing["full_name"])).strip() or existing["username"].title()
        email = str(data.get("email", existing["email"])).strip().lower()
        is_active = 1 if data.get("is_active", bool(existing["is_active"])) else 0
        pw_hash = existing["password_hash"]
        if data.get("password"):
            pw_hash = hash_password(str(data["password"]))

        now_iso = utc_now_iso()
        conn.execute(
            """
            UPDATE users
            SET full_name = ?, email = ?, role = ?, is_active = ?, password_hash = ?, updated_at = ?
            WHERE id = ?
            """,
            (full_name, email, role, is_active, pw_hash, now_iso, int(user_id)),
        )

        if "site_ids" in data and data["site_ids"] is not None:
            conn.execute("DELETE FROM user_site_assignments WHERE user_id = ?", (int(user_id),))
            for sid in [int(s) for s in data["site_ids"] if str(s).strip()]:
                exists = conn.execute("SELECT id FROM sites WHERE id = ?", (sid,)).fetchone()
                if not exists:
                    raise ValueError(f"Site ID {sid} does not exist.")
                conn.execute(
                    "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                    (int(user_id), sid, updated_by_user_id, now_iso),
                )

        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        return _format_user(conn, row)


def change_user_password(
    user_id: int,
    current_password: str,
    new_password: str,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Safely update a user's password after verifying the current password."""
    if not current_password or not new_password:
        raise ValueError("Current password and new password are required.")
    if current_password == new_password:
        raise ValueError("New password must differ from current password.")

    with get_db(db_path) as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        if not existing or not bool(existing["is_active"]):
            raise AuthenticationError("User account not found or deactivated.")
        if not verify_password(current_password, existing["password_hash"]):
            raise AuthenticationError("Current password is incorrect.")

        pw_hash = hash_password(new_password)
        now_iso = utc_now_iso()
        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (pw_hash, now_iso, int(user_id)),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        return _format_user(conn, row)


def register_user(
    *,
    full_name: str,
    email: str,
    password: str,
    confirm_password: str,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Register a user with Full Name, Email, Password, and Confirm Password.
    The FIRST user created in an empty users table automatically receives ADMIN role;
    all subsequent public registrations receive SUPERVISOR role only (never ADMIN).
    """
    clean_name = (full_name or "").strip()
    clean_email = (email or "").strip().lower()
    if len(clean_name) < 2:
        raise ValueError("Full name must be at least 2 characters long.")
    if not clean_email or not _EMAIL_RE.match(clean_email):
        raise ValueError("Please enter a valid email address.")
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters long.")
    if password != confirm_password:
        raise ValueError("Password and Confirm Password do not match.")

    pw_hash = hash_password(password)
    now_iso = utc_now_iso()

    local_part = re.sub(r"[^a-z0-9._-]", "", clean_email.split("@", 1)[0].lower())
    if len(local_part) < 3:
        local_part = f"user{local_part}"

    with get_db(db_path) as conn:
        dup_email = conn.execute(
            "SELECT id FROM users WHERE LOWER(email) = ? LIMIT 1",
            (clean_email,),
        ).fetchone()
        if dup_email:
            raise DuplicateEmailError("An account with this email address already exists.")

        candidate_username = local_part
        suffix = 1
        while conn.execute("SELECT id FROM users WHERE LOWER(username) = ? LIMIT 1", (candidate_username,)).fetchone():
            suffix += 1
            candidate_username = f"{local_part}{suffix}"

        existing_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        role = "ADMIN" if existing_count == 0 else "SUPERVISOR"

        cur = conn.execute(
            """
            INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (candidate_username, clean_name, clean_email, pw_hash, role, now_iso, now_iso),
        )
        uid = int(cur.lastrowid)

        # Assign the default active construction site for newly registered users when sites exist
        site_row = conn.execute(
            "SELECT id FROM sites WHERE is_active = 1 ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if site_row:
            conn.execute(
                "INSERT OR IGNORE INTO user_site_assignments (user_id, site_id, assigned_by_user_id, created_at) VALUES (?, ?, ?, ?)",
                (uid, int(site_row["id"]), uid, now_iso),
            )

        # Clear any stale failed attempts on this email/username
        for ident in (clean_email, candidate_username):
            conn.execute("DELETE FROM login_attempts WHERE identifier LIKE ? AND succeeded = 0", (f"{ident}|%",))

        row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return _format_user(conn, row)


def _hash_reset_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def create_password_reset_token(
    identifier_input: str,
    *,
    allow_local_demo: bool = True,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Generate a single-use, 15-minute password reset token when SMTP email is not configured.
    Never pretends email delivery works: explicitly reports local demo reset mode vs SMTP absence.
    """
    if os.environ.get("SMTP_HOST", "").strip():
        raise ValueError("Use the configured SMTP email recovery link flow.")
    if not allow_local_demo:
        raise PermissionError(
            "Automated email delivery is not configured in this environment. Ask your Admin or run "
            "'python manage_admin.py' on the server to reset credentials."
        )

    ident_clean = (identifier_input or "").strip().lower()
    if not ident_clean:
        raise ValueError("Please enter your registered email address or username.")

    with get_db(db_path) as conn:
        user_row = conn.execute(
            """
            SELECT * FROM users
            WHERE LOWER(email) = ? OR LOWER(username) = ?
            LIMIT 1
            """,
            (ident_clean, ident_clean),
        ).fetchone()
        if not user_row or not bool(user_row["is_active"]):
            raise AuthenticationError(
                "No active account found for that email/username. Use the Register tab to create a new account."
            )

        raw_token = f"RST-{secrets.token_urlsafe(9)}"
        token_hash = _hash_reset_token(raw_token)
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        expires_iso = (now_dt + timedelta(minutes=RESET_TOKEN_EXPIRY_MINUTES)).isoformat()
        now_iso = now_dt.isoformat()

        # Invalidate older unused tokens for this user
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at = ''",
            (now_iso, int(user_row["id"])),
        )
        conn.execute(
            """
            INSERT INTO password_reset_tokens (user_id, token_hash, expires_at, used_at, created_at)
            VALUES (?, ?, ?, '', ?)
            """,
            (int(user_row["id"]), token_hash, expires_iso, now_iso),
        )
        return {
            "user_id": int(user_row["id"]),
            "username": user_row["username"],
            "email": user_row["email"],
            "smtp_configured": False,
            "local_demo_mode": True,
            "demo_reset_token": raw_token,
            "expires_in_minutes": RESET_TOKEN_EXPIRY_MINUTES,
            "message": (
                "Email delivery (SMTP) is not configured locally. Use this one-time local demo reset token "
                f"(valid {RESET_TOKEN_EXPIRY_MINUTES} minutes) below to set a new password."
            ),
        }


def reset_password_with_token(
    *,
    identifier_input: str,
    token: str,
    new_password: str,
    confirm_password: str,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Verify a one-time reset token, hash the new password, invalidate the token, and clear lockouts."""
    ident_clean = (identifier_input or "").strip().lower()
    clean_token = (token or "").strip()
    if not ident_clean or not clean_token:
        raise ValueError("Email/username and reset token are required.")
    if not new_password or len(new_password) < 6:
        raise ValueError("New password must be at least 6 characters long.")
    if new_password != confirm_password:
        raise ValueError("New password and confirmation do not match.")

    token_hash = _hash_reset_token(clean_token)
    now_iso = utc_now_iso()

    with get_db(db_path) as conn:
        user_row = conn.execute(
            """
            SELECT * FROM users
            WHERE LOWER(email) = ? OR LOWER(username) = ?
            LIMIT 1
            """,
            (ident_clean, ident_clean),
        ).fetchone()
        if not user_row or not bool(user_row["is_active"]):
            raise AuthenticationError("Account not found or deactivated.")

        tok_row = conn.execute(
            """
            SELECT * FROM password_reset_tokens
            WHERE user_id = ? AND token_hash = ? AND used_at = ''
            ORDER BY id DESC
            LIMIT 1
            """,
            (int(user_row["id"]), token_hash),
        ).fetchone()
        if not tok_row:
            raise AuthenticationError("Invalid or already used password reset token.")
        if str(tok_row["expires_at"]) < now_iso:
            raise AuthenticationError("Password reset token has expired. Please generate a new token.")

        pw_hash = hash_password(new_password)
        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (pw_hash, now_iso, int(user_row["id"])),
        )
        conn.execute(
            "UPDATE password_reset_tokens SET used_at = ? WHERE id = ?",
            (now_iso, int(tok_row["id"])),
        )
        for ident in {ident_clean, user_row["username"].lower(), (user_row["email"] or "").lower()}:
            if ident:
                conn.execute("DELETE FROM login_attempts WHERE identifier LIKE ? AND succeeded = 0", (f"{ident}|%",))

        updated = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_row["id"]),)).fetchone()
        return _format_user(conn, updated)
