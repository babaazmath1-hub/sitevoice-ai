"""Comprehensive tests for Login, Register (First-User Admin vs Supervisor), Logout, and Local Demo Password Reset."""

from __future__ import annotations

import os
import tempfile
import unittest

from app import create_app
from database import get_db


class AuthRegistrationAndResetTestCase(unittest.TestCase):
    """Verify full Login, Register, Forgot Password, role assignment, and protected route behavior."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_auth_flows.db")
        self.prev_skip = os.environ.get("SITEVOICE_SKIP_DEFAULT_USERS")
        os.environ["SITEVOICE_SKIP_DEFAULT_USERS"] = "true"
        self.app = create_app(db_path=self.db_path, seed_demo=True)

    def tearDown(self) -> None:
        if self.prev_skip is None:
            os.environ.pop("SITEVOICE_SKIP_DEFAULT_USERS", None)
        else:
            os.environ["SITEVOICE_SKIP_DEFAULT_USERS"] = self.prev_skip
        self.tmpdir.cleanup()

    def test_01_login_register_and_forgot_password_pages_render(self) -> None:
        """Verify /login and /register render dark theme UI with LOGIN, REGISTER tabs and Forgot Password."""
        anon = self.app.test_client()
        r_login = anon.get("/login")
        self.assertEqual(r_login.status_code, 200)
        html = r_login.data.decode("utf-8")
        for needle in ("LOGIN", "REGISTER", "Full Name", "Confirm Password", "Forgot password?"):
            self.assertIn(needle, html)

        r_reg = anon.get("/register")
        self.assertEqual(r_reg.status_code, 200)
        self.assertIn('data-initial-tab="register"', r_reg.data.decode("utf-8"))

        # Unauthenticated private route redirect & 401
        self.assertEqual(anon.get("/").status_code, 302)
        self.assertEqual(anon.get("/api/dashboard").status_code, 401)

    def test_02_first_user_becomes_admin_subsequent_becomes_supervisor_login_logout_duplicate(self) -> None:
        """Verify first registered user is ADMIN, second is SUPERVISOR, duplicate email fails, and login/logout work."""
        client = self.app.test_client()

        # Password mismatch check
        bad_pw = client.post(
            "/api/auth/register",
            json={
                "full_name": "First Contractor",
                "email": "boss@construction.in",
                "password": "Password123",
                "confirm_password": "DifferentPassword",
            },
        )
        self.assertEqual(bad_pw.status_code, 400)

        # Register FIRST user -> automatically ADMIN
        reg1 = client.post(
            "/api/auth/register",
            json={
                "full_name": "First Contractor",
                "email": "boss@construction.in",
                "password": "Password123",
                "confirm_password": "Password123",
            },
        )
        self.assertEqual(reg1.status_code, 201)
        u1 = reg1.get_json()["user"]
        self.assertEqual(u1["role"], "ADMIN")
        self.assertEqual(u1["email"], "boss@construction.in")
        self.assertEqual(reg1.get_json()["redirect"], "/login")

        # Duplicate email registration (different casing) -> blocked 409
        dup = client.post(
            "/api/auth/register",
            json={
                "full_name": "Duplicate Attempt",
                "email": "BOSS@construction.in",
                "password": "Password123",
                "confirm_password": "Password123",
            },
        )
        self.assertEqual(dup.status_code, 409)

        # Register SECOND user (even attempting role=ADMIN) -> automatically SUPERVISOR
        reg2 = client.post(
            "/api/auth/register",
            json={
                "full_name": "Second Maistry",
                "email": "maistry@construction.in",
                "password": "SuperPass123",
                "confirm_password": "SuperPass123",
                "role": "ADMIN",
            },
        )
        self.assertEqual(reg2.status_code, 201)
        u2 = reg2.get_json()["user"]
        self.assertEqual(u2["role"], "SUPERVISOR")

        # Incorrect password fails with 401
        wrong_login = client.post(
            "/api/auth/login",
            json={"email": "boss@construction.in", "password": "WrongPassword!"},
        )
        self.assertEqual(wrong_login.status_code, 401)
        self.assertIn("Invalid username/email or password", wrong_login.get_json()["error"])

        # Login first user (ADMIN) with registered email -> protected dashboard works
        ok_login = client.post(
            "/api/auth/login",
            json={"email": "boss@construction.in", "password": "Password123"},
        )
        self.assertEqual(ok_login.status_code, 200)
        self.assertEqual(ok_login.get_json()["user"]["role"], "ADMIN")
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/api/dashboard").status_code, 200)
        self.assertEqual(client.get("/api/users").status_code, 200)

        # Logout clears session & re-protects routes
        self.assertEqual(client.post("/api/auth/logout", json={}).status_code, 200)
        self.assertEqual(client.get("/").status_code, 302)
        self.assertEqual(client.get("/api/dashboard").status_code, 401)

        # Login again as first user
        re_login = client.post(
            "/api/auth/login",
            json={"email": "boss@construction.in", "password": "Password123"},
        )
        self.assertEqual(re_login.status_code, 200)
        self.assertEqual(client.post("/api/auth/logout", json={}).status_code, 200)

        # Login second user (SUPERVISOR) -> Dashboard works, /api/users forbidden (403)
        sup_client = self.app.test_client()
        sup_login = sup_client.post(
            "/api/auth/login",
            json={"email": "maistry@construction.in", "password": "SuperPass123"},
        )
        self.assertEqual(sup_login.status_code, 200)
        self.assertEqual(sup_client.get("/").status_code, 200)
        self.assertEqual(sup_client.get("/api/dashboard").status_code, 200)
        self.assertEqual(sup_client.get("/api/users").status_code, 403)

    def test_03_forgot_password_local_demo_reset_and_production_guard(self) -> None:
        """Verify Forgot Password issues one-time local token honestly, resets password, blocks reuse & blocks prod leak."""
        client = self.app.test_client()
        reg = client.post(
            "/api/auth/register",
            json={
                "full_name": "Reset Tester",
                "email": "reset.user@construction.in",
                "password": "OldPassword1",
                "confirm_password": "OldPassword1",
            },
        )
        self.assertEqual(reg.status_code, 201)

        # Production mode refuses returning local demo reset token over HTTP
        prev_env = os.environ.get("FLASK_ENV")
        os.environ["FLASK_ENV"] = "production"
        try:
            prod_req = client.post("/api/auth/forgot-password", json={"email": "reset.user@construction.in"})
            self.assertEqual(prod_req.status_code, 403)
        finally:
            if prev_env is None:
                os.environ.pop("FLASK_ENV", None)
            else:
                os.environ["FLASK_ENV"] = prev_env

        # Non-production local demo mode generates token & honestly notes SMTP is not configured
        req_tok = client.post("/api/auth/forgot-password", json={"email": "reset.user@construction.in"})
        self.assertEqual(req_tok.status_code, 200)
        tdata = req_tok.get_json()
        self.assertFalse(tdata["smtp_configured"])
        self.assertIn("not configured", tdata["message"])
        token = tdata["demo_reset_token"]
        self.assertTrue(token.startswith("RST-"))

        # Wrong token fails
        bad_reset = client.post(
            "/api/auth/reset-password",
            json={
                "email": "reset.user@construction.in",
                "token": "RST-WRONG-TOKEN",
                "new_password": "NewPassword2",
                "confirm_password": "NewPassword2",
            },
        )
        self.assertEqual(bad_reset.status_code, 400)

        # Valid token succeeds
        ok_reset = client.post(
            "/api/auth/reset-password",
            json={
                "email": "reset.user@construction.in",
                "token": token,
                "new_password": "NewPassword2",
                "confirm_password": "NewPassword2",
            },
        )
        self.assertEqual(ok_reset.status_code, 200)

        # Token cannot be reused
        reuse = client.post(
            "/api/auth/reset-password",
            json={
                "email": "reset.user@construction.in",
                "token": token,
                "new_password": "AnotherPassword3",
                "confirm_password": "AnotherPassword3",
            },
        )
        self.assertEqual(reuse.status_code, 400)

        # Old password rejected, new password works
        self.assertEqual(
            client.post("/api/auth/login", json={"email": "reset.user@construction.in", "password": "OldPassword1"}).status_code,
            401,
        )
        self.assertEqual(
            client.post("/api/auth/login", json={"email": "reset.user@construction.in", "password": "NewPassword2"}).status_code,
            200,
        )

        # Verify password hash stored safely in SQLite (no plaintext)
        with get_db(self.db_path) as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE email = 'reset.user@construction.in'").fetchone()
            self.assertTrue(row["password_hash"].startswith("pbkdf2:sha256:"))
            self.assertNotIn("NewPassword2", row["password_hash"])


if __name__ == "__main__":
    unittest.main()
