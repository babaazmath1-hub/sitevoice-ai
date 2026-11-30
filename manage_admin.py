"""Safe CLI tool to create or reset a local SITEVOICE AI Admin account without deleting existing data."""

from __future__ import annotations

import argparse
import os
import secrets
from typing import Optional

from audit_service import write_audit_log
from auth_service import hash_password
from database import get_db, get_db_path, init_db, utc_now_iso


def upsert_local_admin(
    *,
    username: str = "admin",
    email: str = "",
    full_name: str = "Site Contractor Admin",
    password: Optional[str] = None,
    generate_password: bool = False,
    db_path: Optional[str] = None,
) -> dict[str, str]:
    """
    Create or safely reset an ADMIN user in SQLite without deleting existing users or site data.
    Returns user metadata along with temporary password ONLY when newly generated/supplied via CLI.
    """
    resolved_db = db_path or get_db_path()
    init_db(seed_demo=True, db_path=resolved_db)

    clean_user = (username or "admin").strip().lower()
    if len(clean_user) < 3:
        raise ValueError("Username must be at least 3 characters long.")
    clean_email = (email or "").strip().lower()
    clean_name = (full_name or clean_user.title()).strip()

    chosen_pw = (password or "").strip()
    if generate_password or not chosen_pw:
        chosen_pw = f"Sv@{secrets.token_urlsafe(9)}"

    pw_hash = hash_password(chosen_pw)
    now_iso = utc_now_iso()

    with get_db(resolved_db) as conn:
        existing = conn.execute(
            "SELECT * FROM users WHERE LOWER(username) = ? LIMIT 1",
            (clean_user,),
        ).fetchone()

        if existing:
            next_email = clean_email or existing["email"] or f"{clean_user}@sitevoice.local"
            next_name = full_name.strip() if full_name else existing["full_name"]
            conn.execute(
                """
                UPDATE users
                SET full_name = ?, email = ?, password_hash = ?, role = 'ADMIN', is_active = 1, updated_at = ?
                WHERE id = ?
                """,
                (next_name, next_email, pw_hash, now_iso, int(existing["id"])),
            )
            uid = int(existing["id"])
            action = "UPDATE"
            final_email = next_email
        else:
            final_email = clean_email or f"{clean_user}@sitevoice.local"
            cur = conn.execute(
                """
                INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'ADMIN', 1, ?, ?)
                """,
                (clean_user, clean_name, final_email, pw_hash, now_iso, now_iso),
            )
            uid = int(cur.lastrowid)
            action = "CREATE"

        # Clear any prior failed login lockouts for both username and email
        for ident in {clean_user, final_email}:
            if ident:
                conn.execute(
                    "DELETE FROM login_attempts WHERE identifier LIKE ? AND succeeded = 0",
                    (f"{ident}|%",),
                )

        write_audit_log(
            conn,
            actor={"id": uid, "username": clean_user, "role": "ADMIN"},
            action=action,
            record_type="user",
            record_id=uid,
            site_id=None,
            previous_values={"username": clean_user} if action == "UPDATE" else None,
            updated_values={"username": clean_user, "email": final_email, "role": "ADMIN", "is_active": True},
            summary=f"CLI {action.lower()}d ADMIN account '{clean_user}'",
            source="cli",
            created_at=now_iso,
        )

    return {
        "id": str(uid),
        "username": clean_user,
        "email": final_email,
        "temporary_password": chosen_pw,
        "action": action,
        "db_path": os.path.abspath(resolved_db),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or reset a local SITEVOICE AI Admin account safely.")
    parser.add_argument("--username", default="admin", help="Admin username (default: admin)")
    parser.add_argument("--email", default="", help="Admin email address")
    parser.add_argument("--full-name", default="Site Contractor Admin", help="Display name")
    parser.add_argument("--password", default="", help="Specific password (min 6 chars); omit to auto-generate")
    parser.add_argument("--generate-password", action="store_true", help="Generate a random temporary password")
    parser.add_argument("--db-path", default=None, help="Optional SQLite database path override")
    args = parser.parse_args()

    res = upsert_local_admin(
        username=args.username,
        email=args.email,
        full_name=args.full_name,
        password=args.password or None,
        generate_password=args.generate_password or not bool(args.password),
        db_path=args.db_path,
    )
    print(f"Admin {res['action']} succeeded in {res['db_path']}")
    print(f"  Username: {res['username']}")
    print(f"  Email:    {res['email']}")
    print(f"  Temp PW:  {res['temporary_password']}")


if __name__ == "__main__":
    main()
