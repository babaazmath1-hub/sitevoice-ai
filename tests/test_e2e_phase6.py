"""Phase 6 QA & Integration tests: Complete 10-step E2E workflow, voice reliability, and DB/security checks."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date

from app import create_app
from database import get_db, get_default_site_id, init_db
from wage_calculator import default_week_range
from worker_service import create_worker, list_workers


class Phase6IntegrationTestCase(unittest.TestCase):
    """End-to-end QA suite for Phases 1-6 without touching production or user records."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase6_qa.db")
        init_db(seed_demo=False, db_path=self.db_path)
        self.app = create_app(db_path=self.db_path, seed_demo=False)
        self.client = self.app.test_client()
        self.client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})
        self.today = date.today().isoformat()
        self.week_start, self.week_end = default_week_range(date.today())

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_step2_complete_10_step_e2e_workflow(self) -> None:
        """Execute Steps 1-10 end-to-end and verify exact SQLite consistency."""
        # 1. Add a worker named Raju with a daily wage of ₹700
        w_res = self.client.post(
            "/api/workers",
            json={"full_name": "Raju", "job_role": "Mason", "daily_wage": 700},
        )
        self.assertEqual(w_res.status_code, 201)
        raju = w_res.get_json()["worker"]
        self.assertEqual(raju["full_name"], "Raju")
        self.assertAlmostEqual(raju["daily_wage"], 700.0)
        site_id = raju["site_id"]

        # 2. Record his attendance using a voice command
        att_cmd = self.client.post(
            "/api/voice/command",
            json={"text": "Raju full day", "site_id": site_id, "date": self.today, "confidence": 0.96},
        )
        self.assertEqual(att_cmd.status_code, 200)
        self.assertTrue(att_cmd.get_json()["ok"])

        # 3. Verify the attendance record in SQLite
        with get_db(self.db_path) as conn:
            att_row = conn.execute(
                "SELECT * FROM attendance WHERE worker_id = ? AND attendance_date = ?",
                (raju["id"], self.today),
            ).fetchone()
            self.assertIsNotNone(att_row)
            self.assertEqual(att_row["status"], "full_day")
            self.assertEqual(att_row["wage_earned_paise"], 70000)

        # 4. Record an advance of ₹500 (via voice command) and verify SQLite + audit log
        adv_cmd = self.client.post(
            "/api/voice/command",
            json={"text": "Raju 500 advance", "site_id": site_id, "date": self.today, "confidence": 0.95},
        )
        self.assertEqual(adv_cmd.status_code, 200)
        self.assertTrue(adv_cmd.get_json()["ok"])
        with get_db(self.db_path) as conn:
            adv_row = conn.execute("SELECT * FROM advances WHERE worker_id = ?", (raju["id"],)).fetchone()
            self.assertIsNotNone(adv_row)
            self.assertEqual(adv_row["amount_paise"], 50000)
            audit_rows = conn.execute(
                "SELECT action_type FROM activity_logs WHERE site_id = ? ORDER BY id ASC",
                (site_id,),
            ).fetchall()
            audit_types = [r["action_type"] for r in audit_rows]
            self.assertIn("attendance", audit_types)
            self.assertIn("advance", audit_types)

        # 5 & 6. Calculate his weekly wages and verify advance deduction (700 - 500 = 200)
        wage_res = self.client.get(
            f"/api/wages/weekly?site_id={site_id}&start_date={self.week_start}&end_date={self.week_end}"
        )
        self.assertEqual(wage_res.status_code, 200)
        report = wage_res.get_json()
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["workers"]), 1)
        rw = report["workers"][0]
        self.assertAlmostEqual(rw["gross_earnings"], 700.0)
        self.assertAlmostEqual(rw["total_advances"], 500.0)
        self.assertAlmostEqual(rw["net_payable"], 200.0)

        # 7. Generate weekly wage report / payout speech
        speech_res = self.client.get(
            f"/api/wages/payout-speech?site_id={site_id}&start_date={self.week_start}&end_date={self.week_end}&worker_id={raju['id']}"
        )
        self.assertEqual(speech_res.status_code, 200)
        speech_data = speech_res.get_json()
        self.assertTrue(speech_data["ok"])
        self.assertIn("Raju", speech_data["speech"])

        # 8. Ask voice assistant about Raju's attendance and outstanding wages
        q_att = self.client.post(
            "/api/assistant/ask",
            json={"question": "Show Raju's attendance", "site_id": site_id, "session_id": "p6_e2e_1"},
        ).get_json()
        self.assertTrue(q_att["ok"])
        self.assertIn("Raju", q_att["answer"])

        q_wages = self.client.post(
            "/api/assistant/ask",
            json={"question": "How much should I pay Raju this week?", "site_id": site_id, "session_id": "p6_e2e_2"},
        ).get_json()
        self.assertTrue(q_wages["ok"])
        self.assertIn("200", q_wages["answer"])

        q_unpaid = self.client.post(
            "/api/assistant/ask",
            json={"question": "How much money is still unpaid?", "site_id": site_id, "session_id": "p6_e2e_3"},
        ).get_json()
        self.assertTrue(q_unpaid["ok"])
        self.assertIn("200", q_unpaid["answer"])

        # 9 & 10. Check financial dashboard and match all figures against SQLite
        fin_res = self.client.get(
            f"/api/finance/dashboard?site_id={site_id}&start_date={self.week_start}&end_date={self.week_end}"
        )
        self.assertEqual(fin_res.status_code, 200)
        fin = fin_res.get_json()
        with get_db(self.db_path) as conn:
            db_gross = conn.execute("SELECT COALESCE(SUM(wage_earned_paise), 0) FROM attendance").fetchone()[0] / 100.0
            db_adv = conn.execute("SELECT COALESCE(SUM(amount_paise), 0) FROM advances").fetchone()[0] / 100.0
        self.assertAlmostEqual(fin["summary"]["total_labour_cost"], db_gross)
        self.assertAlmostEqual(fin["summary"]["total_advances_given"], db_adv)
        self.assertAlmostEqual(fin["summary"]["total_wages_payable"], db_gross - db_adv)
        self.assertAlmostEqual(fin["summary"]["unpaid_wages"], 200.0)
        self.assertAlmostEqual(fin["weekly_liability"]["net_payable"], 200.0)

    def test_step3_voice_reliability_multilingual_and_safety_gates(self) -> None:
        """Verify uncertain commands require confirmation, noise is rejected, and EN/HI/TA commands work."""
        with get_db(self.db_path) as conn:
            site_id = get_default_site_id(conn)
        r1 = create_worker({"full_name": "Raju", "job_role": "Mason", "daily_wage": 700, "site_id": site_id}, db_path=self.db_path)
        create_worker({"full_name": "Raju", "job_role": "Helper", "daily_wage": 550, "site_id": site_id}, db_path=self.db_path)
        k1 = create_worker({"full_name": "Kumar", "job_role": "Painter", "daily_wage": 650, "site_id": site_id}, db_path=self.db_path)

        # Low-confidence uncertain input MUST NOT save without confirmation
        low_conf = self.client.post(
            "/api/voice/command",
            json={"text": "Kumar full day", "site_id": site_id, "date": self.today, "confidence": 0.42},
        ).get_json()
        self.assertTrue(low_conf.get("requires_confirmation") or not low_conf["ok"])
        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance WHERE worker_id = ?", (k1["id"],)).fetchone()[0], 0)

        # Unrecognized background noise rejected cleanly
        noise = self.client.post(
            "/api/voice/command",
            json={"text": "cement mixer truck noise outside", "site_id": site_id, "date": self.today},
        ).get_json()
        self.assertFalse(noise["ok"])
        self.assertEqual(len(noise.get("results", [])), 0)
        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM advances").fetchone()[0], 0)

        # Ambiguous worker name requests role clarification without writing
        ambig = self.client.post(
            "/api/voice/command",
            json={"text": "Raju full day", "site_id": site_id, "date": self.today, "confidence": 0.95},
        ).get_json()
        self.assertTrue(ambig["needs_clarification"])
        self.assertEqual(len(ambig["clarifications"][0]["candidates"]), 2)
        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

        # Multilingual Hindi & Tamil commands parse & execute cleanly with confirmation
        tamil_res = self.client.post(
            "/api/voice/command",
            json={"text": "Kumar arai naal", "site_id": site_id, "date": self.today, "language": "ta-IN", "confidence": 0.95},
        ).get_json()
        self.assertTrue(tamil_res["ok"])
        self.assertEqual(tamil_res["results"][0]["record"]["status"], "half_day")

        # Duplicate attendance attempt blocked cleanly
        dup_res = self.client.post(
            "/api/voice/command",
            json={"text": "Kumar full day", "site_id": site_id, "date": self.today, "language": "en-IN", "confidence": 0.95},
        ).get_json()
        self.assertFalse(dup_res["ok"])
        self.assertEqual(dup_res["results"][0]["type"], "duplicate")

        # Hindi advance command for specific role
        hindi_res = self.client.post(
            "/api/voice/command",
            json={"text": "Raju mason ko 400 rupaye advance do", "site_id": site_id, "date": self.today, "language": "hi-IN", "confidence": 0.95},
        ).get_json()
        self.assertTrue(hindi_res["ok"])
        self.assertEqual(hindi_res["results"][0]["record"]["worker_id"], r1["id"])
        self.assertAlmostEqual(hindi_res["results"][0]["record"]["amount"], 400.0)

    def test_step4_persistence_security_headers_and_sql_injection_safety(self) -> None:
        """Verify restart persistence, security headers, dynamic secret key, debug=False, and safe SQL."""
        # Create worker on first app instance
        res = self.client.post("/api/workers", json={"full_name": "Suresh", "job_role": "Plumber", "daily_wage": 850})
        self.assertEqual(res.status_code, 201)

        # Security checks on app config & HTTP headers
        self.assertFalse(self.app.debug)
        self.assertNotEqual(self.app.config["SECRET_KEY"], "sitevoice-local-dev-key")
        self.assertGreaterEqual(len(self.app.config["SECRET_KEY"]), 32)
        home = self.client.get("/api/health")
        self.assertEqual(home.status_code, 200)
        self.assertEqual(home.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(home.headers.get("X-Frame-Options"), "SAMEORIGIN")

        # SQL injection test against worker search must not raise or drop tables
        sqli_results = list_workers(search="'; DROP TABLE workers; --", db_path=self.db_path)
        self.assertEqual(sqli_results, [])

        # Simulate full application restart with a fresh Flask instance reading the same SQLite file
        restarted_app = create_app(db_path=self.db_path, seed_demo=False)
        restarted_client = restarted_app.test_client()
        login_r = restarted_client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})
        self.assertEqual(login_r.status_code, 200)
        workers_after_restart = restarted_client.get("/api/workers").get_json()["workers"]
        self.assertEqual(len(workers_after_restart), 1)
        self.assertEqual(workers_after_restart[0]["full_name"], "Suresh")


if __name__ == "__main__":
    unittest.main()
