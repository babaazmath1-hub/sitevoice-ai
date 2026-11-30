"""Comprehensive tests for the SITEVOICE AI Unified Audit History Module."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, timedelta

from app import create_app
from database import get_db, init_db


class AuditHistoryTestCase(unittest.TestCase):
    """Verify full SQLite audit recording, KPIs, filters, immutability, RBAC, and sanitization."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_audit_history.db")
        init_db(seed_demo=False, db_path=self.db_path)
        self.app = create_app(db_path=self.db_path, seed_demo=True)
        self.today = date.today().isoformat()
        self.yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.admin_pw = os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")
        self.sup_pw = os.environ.get("SITEVOICE_SUPERVISOR_PASSWORD", "Super@1234")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _login(self, client, username: str, password: str):
        res = client.post(
            "/api/auth/login",
            json={"username": username, "password": password},
        )
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()["user"]

    def _get_logs(self, client, **params):
        res = client.get("/api/audit/logs", query_string=params)
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()

    def test_01_attendance_advance_wage_payout_audit_lifecycle_and_kpis(self) -> None:
        """Attendance, advance, wage calculation, and payout mutations write transactional audit_logs & KPIs."""
        admin_client = self.app.test_client()
        admin_user = self._login(admin_client, "admin", self.admin_pw)

        workers = admin_client.get("/api/workers?site_id=1").get_json()["workers"]
        worker_id = workers[0]["id"]

        # Delete any seeded attendance on yesterday so we control CREATE -> UPDATE -> DELETE cleanly
        existing = admin_client.get(f"/api/attendance?site_id=1&date={self.yesterday}").get_json()["records"]
        for row in existing:
            if row["worker_id"] == worker_id:
                self.assertEqual(admin_client.delete(f"/api/attendance/{row['id']}").status_code, 200)

        # 1. Attendance CREATE + duplicate rollback + UPDATE + DELETE
        create_att = admin_client.post(
            "/api/attendance",
            json={
                "worker_id": worker_id,
                "status": "full_day",
                "attendance_date": self.yesterday,
                "source": "manual",
                "notes": "Initial test shift",
            },
        )
        self.assertEqual(create_att.status_code, 201)
        att_id = create_att.get_json()["record"]["id"]

        before_dup = self._get_logs(admin_client, record_type="attendance")["stats"]["attendance_created"]
        dup_att = admin_client.post(
            "/api/attendance",
            json={"worker_id": worker_id, "status": "half_day", "attendance_date": self.yesterday},
        )
        self.assertEqual(dup_att.status_code, 409)
        after_dup = self._get_logs(admin_client, record_type="attendance")["stats"]["attendance_created"]
        self.assertEqual(before_dup, after_dup, "Failed duplicate attendance must not add an audit row")

        edit_att = admin_client.post(
            "/api/attendance",
            json={
                "worker_id": worker_id,
                "status": "half_day",
                "attendance_date": self.yesterday,
                "allow_update": True,
                "notes": "Updated to half day",
            },
        )
        self.assertEqual(edit_att.status_code, 201)
        self.assertEqual(admin_client.delete(f"/api/attendance/{att_id}").status_code, 200)

        # 2. Advance CREATE -> UPDATE -> DELETE
        create_adv = admin_client.post(
            "/api/advances",
            json={
                "worker_id": worker_id,
                "amount": 450,
                "advance_date": self.yesterday,
                "notes": "Tea and travel advance",
            },
        )
        self.assertEqual(create_adv.status_code, 201)
        adv_id = create_adv.get_json()["advance"]["id"]

        edit_adv = admin_client.put(
            f"/api/advances/{adv_id}",
            json={"amount": 550, "notes": "Adjusted travel advance"},
        )
        self.assertEqual(edit_adv.status_code, 200)
        self.assertEqual(admin_client.delete(f"/api/advances/{adv_id}").status_code, 200)

        # 3. Wage calculation + Payout CREATE + Duplicate rollback + Payout UPDATE
        wages_res = admin_client.get(
            f"/api/wages/weekly?site_id=1&start_date={self.yesterday}&end_date={self.today}"
        )
        self.assertEqual(wages_res.status_code, 200)

        payout_create = admin_client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": worker_id,
                "period_start": self.yesterday,
                "period_end": self.today,
                "status": "paid",
            },
        )
        self.assertEqual(payout_create.status_code, 200)

        before_payout_dup = len(self._get_logs(admin_client, record_type="payout")["audit_logs"])
        payout_dup = admin_client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": worker_id,
                "period_start": self.yesterday,
                "period_end": self.today,
                "status": "paid",
            },
        )
        self.assertEqual(payout_dup.status_code, 409)
        after_payout_dup = len(self._get_logs(admin_client, record_type="payout")["audit_logs"])
        self.assertEqual(before_payout_dup, after_payout_dup)

        payout_update = admin_client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": worker_id,
                "period_start": self.yesterday,
                "period_end": self.today,
                "status": "pending",
                "allow_update": True,
            },
        )
        self.assertEqual(payout_update.status_code, 200)

        # Verify KPI counts and specific recorded details
        payload = self._get_logs(admin_client, site_id=1, limit=200)
        stats = payload["stats"]
        self.assertGreaterEqual(stats["attendance_created"], 1)
        self.assertGreaterEqual(stats["attendance_edited"], 1)
        self.assertGreaterEqual(stats["attendance_deleted"], 1)
        self.assertGreaterEqual(stats["advance_modified"], 3)
        self.assertGreaterEqual(stats["wage_payout_changes"], 3)
        self.assertGreaterEqual(stats["total_actions"], 10)

        adv_updates = [
            row for row in payload["audit_logs"]
            if row["record_type"] == "advance" and row["action"] == "UPDATE" and row["record_id"] == adv_id
        ]
        self.assertEqual(len(adv_updates), 1)
        self.assertEqual(adv_updates[0]["user_id"], admin_user["id"])
        self.assertEqual(adv_updates[0]["username"], "admin")
        self.assertEqual(adv_updates[0]["user_role"], "ADMIN")
        self.assertEqual(adv_updates[0]["previous_values"]["amount"], 450.0)
        self.assertEqual(adv_updates[0]["updated_values"]["amount"], 550.0)

        # Backward compatibility of legacy attendance audit endpoint
        legacy = admin_client.get("/api/audit/attendance?site_id=1")
        self.assertEqual(legacy.status_code, 200)
        self.assertGreaterEqual(len(legacy.get_json()["audit_logs"]), 3)

    def test_02_worker_site_user_and_auth_audits_sanitize_secrets(self) -> None:
        """Workers, sites, users, login, and logout create audit logs without ever storing passwords."""
        admin_client = self.app.test_client()
        self._login(admin_client, "admin", self.admin_pw)

        # Site CREATE -> UPDATE -> DEACTIVATE -> ACTIVATE -> ASSIGN
        site_res = admin_client.post(
            "/api/sites",
            json={"name": "East Wing Block", "location": "Hyderabad"},
        )
        self.assertEqual(site_res.status_code, 201)
        site_id = site_res.get_json()["site"]["id"]

        self.assertEqual(
            admin_client.put(f"/api/sites/{site_id}", json={"location": "Hyderabad Phase 2"}).status_code,
            200,
        )
        self.assertEqual(
            admin_client.put(f"/api/sites/{site_id}", json={"is_active": False}).status_code,
            200,
        )
        self.assertEqual(
            admin_client.put(f"/api/sites/{site_id}", json={"is_active": True}).status_code,
            200,
        )

        # User CREATE -> UPDATE/DEACTIVATE -> LOGIN -> LOGOUT
        secret_pw = "AuditSecret#2026"
        user_res = admin_client.post(
            "/api/users",
            json={
                "username": "audit_sup",
                "full_name": "Audit Supervisor",
                "email": "audit.sup@example.com",
                "role": "SUPERVISOR",
                "password": secret_pw,
                "assigned_site_ids": [site_id],
            },
        )
        self.assertEqual(user_res.status_code, 201)
        new_user_id = user_res.get_json()["user"]["id"]

        self.assertEqual(
            admin_client.post(f"/api/sites/{site_id}/assign", json={"user_ids": [new_user_id]}).status_code,
            200,
        )

        # Worker CREATE -> UPDATE -> DEACTIVATE -> DELETE
        w_res = admin_client.post(
            "/api/workers",
            json={"full_name": "Suresh Audit", "job_role": "Mason", "daily_wage": 850, "site_id": site_id},
        )
        self.assertEqual(w_res.status_code, 201)
        worker_id = w_res.get_json()["worker"]["id"]
        self.assertEqual(
            admin_client.put(f"/api/workers/{worker_id}", json={"daily_wage": 900}).status_code,
            200,
        )
        self.assertEqual(
            admin_client.put(f"/api/workers/{worker_id}", json={"is_active": False}).status_code,
            200,
        )
        self.assertEqual(admin_client.delete(f"/api/workers/{worker_id}").status_code, 200)

        # New supervisor logs in, changes own password, logs back in with new password & logs out
        sup_client = self.app.test_client()
        self._login(sup_client, "audit_sup", secret_pw)
        new_sup_pw = "SupChanged#88"
        bad_pw_chg = sup_client.post(
            "/api/auth/change-password",
            json={"current_password": "WrongPassword", "new_password": new_sup_pw},
        )
        self.assertEqual(bad_pw_chg.status_code, 400)
        ok_pw_chg = sup_client.post(
            "/api/auth/change-password",
            json={"current_password": secret_pw, "new_password": new_sup_pw},
        )
        self.assertEqual(ok_pw_chg.status_code, 200)
        self.assertEqual(sup_client.post("/api/auth/logout", json={}).status_code, 200)
        self._login(sup_client, "audit_sup", new_sup_pw)
        self.assertEqual(sup_client.post("/api/auth/logout", json={}).status_code, 200)

        # Admin updates/deactivates user with new password
        updated_secret = "ChangedSecret#99"
        self.assertEqual(
            admin_client.put(
                f"/api/users/{new_user_id}",
                json={"full_name": "Audit Sup Updated", "password": updated_secret, "is_active": False},
            ).status_code,
            200,
        )

        # Verify zero secrets exist anywhere in raw SQLite audit_logs
        with get_db(self.db_path) as conn:
            raw_rows = conn.execute(
                "SELECT action, record_type, previous_values_json, updated_values_json, summary FROM audit_logs"
            ).fetchall()
        dumped = json.dumps([dict(r) for r in raw_rows])
        for forbidden in (self.admin_pw, self.sup_pw, secret_pw, new_sup_pw, updated_secret, "pbkdf2:sha256", "password_hash"):
            self.assertNotIn(forbidden, dumped, f"Secret material leaked into audit_logs: {forbidden}")

        logs = self._get_logs(admin_client, limit=200)["audit_logs"]
        actions_seen = {(r["record_type"], r["action"]) for r in logs}
        expected_pairs = {
            ("auth", "LOGIN"),
            ("auth", "LOGOUT"),
            ("site", "CREATE"),
            ("site", "UPDATE"),
            ("site", "DEACTIVATE"),
            ("site", "ACTIVATE"),
            ("site", "ASSIGN"),
            ("user", "CREATE"),
            ("user", "DEACTIVATE"),
            ("worker", "CREATE"),
            ("worker", "UPDATE"),
            ("worker", "DEACTIVATE"),
            ("worker", "DELETE"),
        }
        self.assertTrue(expected_pairs.issubset(actions_seen), f"Missing audit pairs: {expected_pairs - actions_seen}")

    def test_03_rbac_site_isolation_filters_and_immutability(self) -> None:
        """Supervisors are restricted to assigned sites; filters narrow records; audit endpoints are read-only."""
        admin_client = self.app.test_client()
        self._login(admin_client, "admin", self.admin_pw)

        # Create Site B (not assigned to default 'supervisor', who owns Site 1)
        site_b_res = admin_client.post(
            "/api/sites",
            json={"name": "Private Tower B", "location": "Bengaluru"},
        )
        self.assertEqual(site_b_res.status_code, 201)
        site_b_id = site_b_res.get_json()["site"]["id"]

        w_b = admin_client.post(
            "/api/workers",
            json={"full_name": "TowerB Worker", "job_role": "Helper", "daily_wage": 600, "site_id": site_b_id},
        )
        self.assertEqual(w_b.status_code, 201)
        worker_b_id = w_b.get_json()["worker"]["id"]
        self.assertEqual(
            admin_client.post(
                "/api/advances",
                json={"worker_id": worker_b_id, "amount": 300, "advance_date": self.today},
            ).status_code,
            201,
        )

        # Supervisor records attendance on assigned Site 1 for an unlogged date
        clean_date = (date.today() - timedelta(days=20)).isoformat()
        sup_client = self.app.test_client()
        self._login(sup_client, "supervisor", self.sup_pw)
        sup_workers = sup_client.get("/api/workers?site_id=1").get_json()["workers"]
        self.assertGreaterEqual(len(sup_workers), 1)
        self.assertEqual(
            sup_client.post(
                "/api/attendance",
                json={
                    "worker_id": sup_workers[0]["id"],
                    "status": "full_day",
                    "attendance_date": clean_date,
                    "source": "voice",
                },
            ).status_code,
            201,
        )

        # Supervisor CANNOT view unassigned Site B audit logs
        forbidden_site_b = sup_client.get(f"/api/audit/logs?site_id={site_b_id}")
        self.assertEqual(forbidden_site_b.status_code, 403)

        # Supervisor's general /api/audit/logs returns only Site 1 records (no Site B, no global auth/user records)
        sup_logs = self._get_logs(sup_client, limit=200)
        self.assertGreaterEqual(len(sup_logs["audit_logs"]), 1)
        for row in sup_logs["audit_logs"]:
            self.assertEqual(row["site_id"], 1)
            self.assertNotIn(row["record_type"], ("auth", "user"))

        # Admin filter tests: date range, user, action, record_type, search
        sup_filtered = self._get_logs(
            admin_client,
            start_date=self.today,
            end_date=self.today,
            user="supervisor",
            action="CREATE",
            record_type="attendance",
            site_id=1,
            search="full_day",
        )
        self.assertGreaterEqual(len(sup_filtered["audit_logs"]), 1)
        for row in sup_filtered["audit_logs"]:
            self.assertEqual(row["username"], "supervisor")
            self.assertEqual(row["action"], "CREATE")
            self.assertEqual(row["record_type"], "attendance")
            self.assertEqual(row["site_id"], 1)

        # Empty range excludes matching audit rows while preserving site-scope KPIs
        future_empty = self._get_logs(admin_client, start_date="2099-01-01", end_date="2099-01-02")
        self.assertEqual(len(future_empty["audit_logs"]), 0)
        self.assertGreaterEqual(future_empty["stats"]["total_actions"], 1)

        # Immutability: audit records cannot be created/edited/deleted through API routes
        with get_db(self.db_path) as conn:
            count_before = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]

        for method in ("post", "put", "patch", "delete"):
            resp_logs = getattr(admin_client, method)("/api/audit/logs", json={"action": "TAMPER"})
            self.assertIn(resp_logs.status_code, (404, 405))
            resp_item = getattr(admin_client, method)("/api/audit/logs/1", json={"action": "TAMPER"})
            self.assertIn(resp_item.status_code, (404, 405))
            resp_att = getattr(admin_client, method)("/api/audit/attendance", json={"action": "TAMPER"})
            self.assertIn(resp_att.status_code, (404, 405))

        with get_db(self.db_path) as conn:
            count_after = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        self.assertEqual(count_before, count_after)


if __name__ == "__main__":
    unittest.main()
