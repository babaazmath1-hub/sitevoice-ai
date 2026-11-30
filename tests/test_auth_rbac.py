"""Tests for Authentication, Session Security, Rate Limiting, RBAC, Site Isolation, Audit History, and CSV Exports."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date

from app import create_app
from database import get_db, init_db


class AuthRbacAuditExportTestCase(unittest.TestCase):
    """Verify auth security, role permissions, multi-site isolation, attendance audit trail, and SQLite CSV exports."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_auth_rbac.db")
        init_db(seed_demo=False, db_path=self.db_path)
        self.app = create_app(db_path=self.db_path, seed_demo=True)
        self.today = date.today().isoformat()
        self.admin_pw = os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _login(self, client, username: str, password: str, remember_me: bool = False):
        return client.post(
            "/api/auth/login",
            json={"username": username, "password": password, "remember_me": remember_me},
        )

    def test_01_unauthenticated_protection_and_public_routes(self) -> None:
        """Private pages redirect to /login and private APIs return 401; /login and /api/health are public."""
        anon = self.app.test_client()
        root_res = anon.get("/")
        self.assertEqual(root_res.status_code, 302)
        self.assertIn("/login", root_res.headers.get("Location", ""))

        login_page = anon.get("/login")
        self.assertEqual(login_page.status_code, 200)
        self.assertIn(b"Speak. Record. Calculate. Pay.", login_page.data)

        self.assertEqual(anon.get("/api/health").status_code, 200)

        private_gets = [
            "/api/dashboard",
            "/api/workers",
            "/api/attendance",
            "/api/advances",
            "/api/wages/weekly",
            "/api/finance/dashboard",
            "/api/audit/attendance",
            "/api/reports/export/daily_attendance",
            "/api/users",
        ]
        for url in private_gets:
            res = anon.get(url)
            self.assertEqual(res.status_code, 401, f"Expected 401 for unauthenticated GET {url}")
            self.assertTrue(res.get_json()["auth_required"])

        self.assertEqual(anon.post("/api/voice/command", json={"text": "Raju full day"}).status_code, 401)

    def test_02_login_password_hashing_rate_limit_and_logout(self) -> None:
        """Passwords are hashed in SQLite, wrong logins trigger rate limit after 5 failures, and logout clears session."""
        with get_db(self.db_path) as conn:
            admin_row = conn.execute("SELECT password_hash FROM users WHERE username = 'admin'").fetchone()
            self.assertIsNotNone(admin_row)
            self.assertNotIn(self.admin_pw, admin_row["password_hash"])
            self.assertTrue(admin_row["password_hash"].startswith("pbkdf2:sha256:"))

        client = self.app.test_client()
        # 5 wrong attempts -> 401, 6th -> 429 rate limited
        for attempt in range(5):
            bad = self._login(client, "admin", "WrongPassword!")
            self.assertEqual(bad.status_code, 401, f"Attempt {attempt + 1} should return 401")
        blocked = self._login(client, "admin", "WrongPassword!")
        self.assertEqual(blocked.status_code, 429)
        self.assertTrue(blocked.get_json()["rate_limited"])

        # Login from another username works cleanly with valid credentials + remember_me
        sup_client = self.app.test_client()
        ok_sup = self._login(sup_client, "supervisor", os.environ.get("SITEVOICE_SUPERVISOR_PASSWORD", "Super@1234"), remember_me=True)
        self.assertEqual(ok_sup.status_code, 200)
        self.assertEqual(ok_sup.get_json()["user"]["role"], "SUPERVISOR")

        me = sup_client.get("/api/auth/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.get_json()["user"]["username"], "supervisor")

        # Logout revokes session immediately
        out = sup_client.post("/api/auth/logout")
        self.assertEqual(out.status_code, 200)
        self.assertEqual(sup_client.get("/api/dashboard").status_code, 401)

    def test_03_admin_site_management_and_supervisor_site_isolation(self) -> None:
        """Admin creates/edits/assigns sites; Supervisor accesses ONLY assigned site and gets 403 on admin routes & other sites."""
        admin = self.app.test_client()
        self.assertEqual(self._login(admin, "admin", self.admin_pw).status_code, 200)

        # Create Site B and Worker on Site B
        s2_res = admin.post("/api/sites", json={"name": "Tech Park Phase 2", "location": "Hyderabad"})
        self.assertEqual(s2_res.status_code, 201)
        site_b = s2_res.get_json()["site"]["id"]

        edit_s2 = admin.put(f"/api/sites/{site_b}", json={"location": "HITEC City, Hyderabad"})
        self.assertEqual(edit_s2.status_code, 200)
        self.assertEqual(edit_s2.get_json()["site"]["location"], "HITEC City, Hyderabad")

        w_b = admin.post(
            "/api/workers",
            json={"full_name": "Kiran", "job_role": "Mason", "daily_wage": 900, "site_id": site_b},
        ).get_json()["worker"]

        # Create a supervisor assigned ONLY to Site B
        sup_b_res = admin.post(
            "/api/users",
            json={
                "username": "kiran_sup",
                "full_name": "Sup Site B",
                "email": "supb@sitevoice.local",
                "password": "SupB@1234",
                "role": "SUPERVISOR",
                "site_ids": [site_b],
            },
        )
        self.assertEqual(sup_b_res.status_code, 201)

        # Supervisor B logs in
        sup = self.app.test_client()
        self.assertEqual(self._login(sup, "kiran_sup", "SupB@1234").status_code, 200)

        # Supervisor B defaults to Site B automatically and CANNOT see Site 1
        dash = sup.get("/api/dashboard").get_json()
        self.assertEqual(dash["active_site"]["id"], site_b)
        sites_visible = sup.get("/api/sites").get_json()["sites"]
        self.assertEqual([s["id"] for s in sites_visible], [site_b])
        fin_sites = sup.get("/api/finance/sites").get_json()["sites"]
        self.assertEqual([s["site_id"] for s in fin_sites], [site_b])

        # Supervisor B CAN record voice attendance and advance on assigned Site B
        v_ok = sup.post("/api/voice/command", json={"text": "Kiran full day", "date": self.today})
        self.assertEqual(v_ok.status_code, 200)
        self.assertTrue(v_ok.get_json()["ok"])

        adv_ok = sup.post("/api/advances", json={"worker_id": w_b["id"], "amount": 250, "advance_date": self.today})
        self.assertEqual(adv_ok.status_code, 201)

        # Supervisor B CANNOT access Site 1 (unassigned) -> 403
        self.assertEqual(sup.get("/api/dashboard?site_id=1").status_code, 403)
        self.assertEqual(sup.get("/api/workers?site_id=1").status_code, 403)
        self.assertEqual(sup.post("/api/voice/command", json={"text": "Raju full day", "site_id": 1}).status_code, 403)
        self.assertEqual(sup.get("/api/audit/attendance?site_id=1").status_code, 403)
        self.assertEqual(sup.get("/api/reports/export/daily_attendance?site_id=1").status_code, 403)

        # Supervisor B CANNOT execute Admin-only endpoints -> 403
        self.assertEqual(sup.post("/api/sites", json={"name": "Unauthorized Site"}).status_code, 403)
        self.assertEqual(sup.put(f"/api/sites/{site_b}", json={"is_active": False}).status_code, 403)
        self.assertEqual(sup.get("/api/users").status_code, 403)
        self.assertEqual(sup.post("/api/workers", json={"full_name": "X", "job_role": "Helper", "daily_wage": 500}).status_code, 403)
        self.assertEqual(sup.post("/api/demo/reset").status_code, 403)

        # Admin can deactivate Site B cleanly (leaving Site 1 active)
        deact = admin.put(f"/api/sites/{site_b}", json={"is_active": False})
        self.assertEqual(deact.status_code, 200)
        self.assertFalse(deact.get_json()["site"]["is_active"])

    def test_04_attendance_audit_history_and_csv_exports(self) -> None:
        """Audit logs capture CREATE/UPDATE/DELETE with actor & old/new values; all 4 CSV exports match SQLite."""
        admin = self.app.test_client()
        self.assertEqual(self._login(admin, "admin", self.admin_pw).status_code, 200)
        sup = self.app.test_client()
        self.assertEqual(self._login(sup, "supervisor", os.environ.get("SITEVOICE_SUPERVISOR_PASSWORD", "Super@1234")).status_code, 200)

        # 1. Supervisor records Raju full day via voice
        create_res = sup.post("/api/voice/command", json={"text": "Raju full day", "date": self.today}).get_json()
        self.assertTrue(create_res["ok"])
        att_id = create_res["results"][0]["record"]["id"]
        raju_id = create_res["results"][0]["record"]["worker_id"]

        # Record an advance for Raju
        admin.post("/api/advances", json={"worker_id": raju_id, "amount": 300, "advance_date": self.today, "notes": "Lunch"})

        # 2. Supervisor tries editing existing attendance via voice correction -> 403 Forbidden
        sup_edit = sup.post("/api/voice/command", json={"text": "Change Raju attendance to half day", "date": self.today})
        self.assertEqual(sup_edit.status_code, 403)

        # 3. Admin edits Raju attendance to half_day -> UPDATE audit entry
        edit_res = admin.post(
            "/api/attendance",
            json={"worker_id": raju_id, "status": "half_day", "attendance_date": self.today, "allow_update": True},
        )
        self.assertEqual(edit_res.status_code, 201)

        # 4. Inspect audit history API before and after Admin deletes entry
        audit_before = admin.get(f"/api/audit/attendance?site_id=1&date={self.today}").get_json()["audit_logs"]
        actions_before = [a["action"] for a in audit_before]
        self.assertIn("CREATE", actions_before)
        self.assertIn("UPDATE", actions_before)
        update_entry = next(a for a in audit_before if a["action"] == "UPDATE")
        self.assertEqual(update_entry["changed_by_username"], "admin")
        self.assertEqual(update_entry["previous_status"], "full_day")
        self.assertEqual(update_entry["new_status"], "half_day")

        create_entry = next(a for a in audit_before if a["action"] == "CREATE")
        self.assertEqual(create_entry["changed_by_username"], "supervisor")
        self.assertEqual(create_entry["changed_by_role"], "SUPERVISOR")

        # 5. CSV exports BEFORE delete verify daily attendance, weekly wages, advances, and site expenses
        for rtype, expected_text in (
            ("daily_attendance", "Half Day"),
            ("weekly_wages", "Raju"),
            ("advances", "Lunch"),
            ("site_expenses", "Metro Heights Phase II"),
        ):
            csv_res = admin.get(f"/api/reports/export/{rtype}?site_id=1&date={self.today}")
            self.assertEqual(csv_res.status_code, 200, f"Export failed for {rtype}")
            self.assertIn("text/csv", csv_res.headers.get("Content-Type", ""))
            self.assertIn("attachment; filename=", csv_res.headers.get("Content-Disposition", ""))
            self.assertIn(expected_text, csv_res.data.decode("utf-8"))

        # 6. Admin deletes attendance -> DELETE audit entry recorded
        del_res = admin.delete(f"/api/attendance/{att_id}")
        self.assertEqual(del_res.status_code, 200)
        audit_after = admin.get(f"/api/audit/attendance?site_id=1&date={self.today}").get_json()["audit_logs"]
        del_entry = next((a for a in audit_after if a["action"] == "DELETE"), None)
        self.assertIsNotNone(del_entry)
        self.assertEqual(del_entry["changed_by_username"], "admin")
        self.assertEqual(del_entry["previous_status"], "half_day")
        self.assertIsNone(del_entry["new_status"])


if __name__ == "__main__":
    unittest.main()
