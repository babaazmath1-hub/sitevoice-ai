"""Phase 4 test suite for Explainable AI Anomaly Detection & Human Review."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta

from advance_service import record_advance
from app import create_app
from attendance_service import record_attendance
from database import get_db, init_db
from wage_calculator import set_payout_status
from worker_service import create_worker, update_worker


class AnomalyDetectionTestCase(unittest.TestCase):
    """Verify attendance, advance, wage, ML, XAI, and human review workflows."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_anomalies.db")
        init_db(seed_demo=False, db_path=self.db_path)
        self.app = create_app(db_path=self.db_path, seed_demo=False)
        self.client = self.app.test_client()
        self.client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})
        self.today = date.today()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_01_normal_attendance_and_schedule_fairness(self) -> None:
        """Consistent full-day worker AND consistent half-day worker produce 0 false attendance alerts."""
        w_full = create_worker({"full_name": "Raju", "job_role": "Helper", "daily_wage": 700}, db_path=self.db_path)
        w_part = create_worker({"full_name": "Lakshmi", "job_role": "Helper", "daily_wage": 600}, db_path=self.db_path)

        for d in range(8, 0, -1):
            dt = (self.today - timedelta(days=d)).isoformat()
            record_attendance(w_full["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)
            # Lakshmi consistently works half days -> must NOT be unfairly compared against Raju
            record_attendance(w_part["id"], "half_day", attendance_date=dt, source="manual", db_path=self.db_path)

        res = self.client.get("/api/anomalies").get_json()
        self.assertTrue(res["ok"])
        att_alerts = [a for a in res["alerts"] if a["category"] == "attendance"]
        self.assertEqual(att_alerts, [])

    def test_02_sudden_attendance_decrease_and_explainability(self) -> None:
        """Consistent full-day worker suddenly dropping to absences triggers High/Critical alert with 5-part XAI."""
        w = create_worker({"full_name": "Ramesh", "job_role": "Mason", "daily_wage": 1000}, db_path=self.db_path)
        # 6 prior full days
        for d in range(9, 3, -1):
            record_attendance(
                w["id"], "full_day", attendance_date=(self.today - timedelta(days=d)).isoformat(), source="manual", db_path=self.db_path
            )
        # 3 recent absences
        for d in range(2, -1, -1):
            record_attendance(
                w["id"], "absent", attendance_date=(self.today - timedelta(days=d)).isoformat(), source="manual", db_path=self.db_path
            )

        res = self.client.get("/api/anomalies").get_json()
        drops = [a for a in res["alerts"] if a["alert_key"].startswith("att-drop-")]
        self.assertEqual(len(drops), 1)
        alert = drops[0]
        self.assertEqual(alert["severity"], "critical")
        self.assertEqual(alert["worker_name"], "Ramesh")
        for key in ("what_happened", "affected_worker", "why_flagged", "supporting_data", "recommended_action"):
            self.assertTrue(alert["explanation"][key])
        # Non-accusatory language check
        combined = " ".join(alert["explanation"].values()).lower()
        self.assertNotIn("dishonest", combined)
        self.assertNotIn("fraud", combined)

    def test_03_repeated_half_day_attendance(self) -> None:
        w = create_worker({"full_name": "Kumar", "job_role": "Painter", "daily_wage": 900}, db_path=self.db_path)
        for d in range(10, 4, -1):
            record_attendance(w["id"], "full_day", attendance_date=(self.today - timedelta(days=d)).isoformat(), source="manual", db_path=self.db_path)
        for d in range(2, -1, -1):
            record_attendance(w["id"], "half_day", attendance_date=(self.today - timedelta(days=d)).isoformat(), source="manual", db_path=self.db_path)

        res = self.client.get("/api/anomalies").get_json()
        half_alerts = [a for a in res["alerts"] if a["alert_key"].startswith("att-halfday-")]
        self.assertEqual(len(half_alerts), 1)
        self.assertEqual(half_alerts[0]["severity"], "medium")

    def test_04_unusual_statistical_advance_and_duplicate_advances(self) -> None:
        w = create_worker({"full_name": "Suresh", "job_role": "Electrician", "daily_wage": 1200}, db_path=self.db_path)
        # Normal historical advances: 200, 250, 200, 220 + spike 3000 + duplicate 200 same day
        record_advance(w["id"], 200, advance_date=(self.today - timedelta(days=20)).isoformat(), db_path=self.db_path)
        record_advance(w["id"], 250, advance_date=(self.today - timedelta(days=15)).isoformat(), db_path=self.db_path)
        record_advance(w["id"], 200, advance_date=(self.today - timedelta(days=10)).isoformat(), db_path=self.db_path)
        record_advance(w["id"], 220, advance_date=(self.today - timedelta(days=5)).isoformat(), db_path=self.db_path)
        record_advance(w["id"], 3000, advance_date=(self.today - timedelta(days=1)).isoformat(), db_path=self.db_path)
        record_advance(w["id"], 200, advance_date=self.today.isoformat(), db_path=self.db_path)
        record_advance(w["id"], 200, advance_date=self.today.isoformat(), db_path=self.db_path)

        res = self.client.get("/api/anomalies").get_json()
        outliers = [a for a in res["alerts"] if a["alert_key"].startswith("adv-outlier-")]
        dups = [a for a in res["alerts"] if a["alert_key"].startswith("adv-dup-")]
        multi = [a for a in res["alerts"] if a["alert_key"].startswith("adv-multi-")]
        self.assertTrue(len(outliers) >= 1)
        self.assertTrue(len(dups) >= 1)
        self.assertTrue(len(multi) >= 1)

    def test_05_wage_mismatch_and_inconsistent_payout(self) -> None:
        w = create_worker({"full_name": "Raju", "job_role": "Helper", "daily_wage": 700}, db_path=self.db_path)
        dt = self.today.isoformat()
        att = record_attendance(w["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)

        # Mark weekly payout as PAID (₹700)
        set_payout_status(w["id"], dt, dt, "paid", db_path=self.db_path)
        # Now record an advance after payout was marked PAID -> payout inconsistency!
        record_advance(w["id"], 200, advance_date=dt, db_path=self.db_path)
        # Also update worker's daily wage rate -> stored attendance wage mismatch!
        update_worker(w["id"], {"daily_wage": 800}, db_path=self.db_path)

        res = self.client.get("/api/anomalies").get_json()
        mismatches = [a for a in res["alerts"] if a["alert_key"].startswith("wage-mismatch-")]
        payout_diffs = [a for a in res["alerts"] if a["alert_key"].startswith("wage-payout-diff-")]
        self.assertEqual(len(mismatches), 1)
        self.assertEqual(mismatches[0]["severity"], "critical")
        self.assertEqual(len(payout_diffs), 1)
        self.assertEqual(payout_diffs[0]["severity"], "critical")

        # Verify source record inspection returns original attendance row
        src = self.client.get(f"/api/anomalies/source/attendance/{att['id']}").get_json()
        self.assertTrue(src["ok"])
        self.assertEqual(src["record"]["amount_formatted"], "₹700")

    def test_06_insufficient_historical_data_skips_ml_honestly(self) -> None:
        w = create_worker({"full_name": "Mohan", "job_role": "Helper", "daily_wage": 600}, db_path=self.db_path)
        record_attendance(w["id"], "full_day", attendance_date=self.today.isoformat(), source="manual", db_path=self.db_path)
        record_advance(w["id"], 200, advance_date=self.today.isoformat(), db_path=self.db_path)

        res = self.client.get("/api/anomalies").get_json()
        self.assertFalse(res["ml_model"]["enabled"])
        self.assertEqual(res["ml_model"]["status"], "insufficient_data")
        self.assertIn("Insufficient historical attendance baseline", res["baselines"]["attendance"]["Mohan"])
        self.assertIn("Insufficient historical advance baseline", res["baselines"]["advances"]["Mohan"])

    def test_07_isolation_forest_activates_with_sufficient_data(self) -> None:
        """With >= 20 worker-day records and a multivariate outlier, Isolation Forest activates genuinely."""
        w1 = create_worker({"full_name": "Raju", "job_role": "Helper", "daily_wage": 700}, db_path=self.db_path)
        w2 = create_worker({"full_name": "Ramesh", "job_role": "Mason", "daily_wage": 1000}, db_path=self.db_path)

        for d in range(12, 0, -1):
            dt = (self.today - timedelta(days=d)).isoformat()
            record_attendance(w1["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)
            record_attendance(w2["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)

        # Add an extreme combined anomaly on today (absent + 5x daily wage advance)
        record_attendance(w1["id"], "absent", attendance_date=self.today.isoformat(), source="manual", db_path=self.db_path)
        record_advance(w1["id"], 3500, advance_date=self.today.isoformat(), db_path=self.db_path)

        res = self.client.get("/api/anomalies").get_json()
        self.assertTrue(res["ml_model"]["enabled"])
        self.assertEqual(res["ml_model"]["status"], "active")
        self.assertGreaterEqual(res["ml_model"]["samples_available"], 25)
        ml_alerts = [a for a in res["alerts"] if a["detection_method"] == "ml_isolation_forest"]
        self.assertGreaterEqual(len(ml_alerts), 1)

    def test_08_human_review_dismiss_and_non_mutation(self) -> None:
        w = create_worker({"full_name": "Kumar", "job_role": "Painter", "daily_wage": 900}, db_path=self.db_path)
        dt = self.today.isoformat()
        att = record_attendance(w["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)
        # Trigger blocked duplicate voice attempt
        self.client.post("/api/voice/command", json={"text": "Kumar half day", "date": dt})
        # Also trigger large advance alert
        adv = record_advance(w["id"], 2500, advance_date=dt, db_path=self.db_path)

        before = self.client.get("/api/anomalies").get_json()
        target_alert = [a for a in before["alerts"] if a["alert_key"].startswith("adv-large-")][0]
        self.assertEqual(target_alert["review"]["status"], "open")

        # Mark as dismissed false positive with note
        rev = self.client.post(
            "/api/anomalies/review",
            json={
                "alert_key": target_alert["alert_key"],
                "review_status": "dismissed",
                "review_notes": "Approved festival advance by contractor.",
                "worker_id": w["id"],
                "category": "advance",
                "severity": target_alert["severity"],
            },
        ).get_json()
        self.assertTrue(rev["ok"])
        self.assertEqual(rev["review"]["status"], "dismissed")

        # Verify persisted review and that original attendance & advance records are UNCHANGED
        after = self.client.get("/api/anomalies").get_json()
        updated_alert = [a for a in after["alerts"] if a["alert_key"] == target_alert["alert_key"]][0]
        self.assertEqual(updated_alert["review"]["status"], "dismissed")
        self.assertEqual(updated_alert["review"]["notes"], "Approved festival advance by contractor.")

        with get_db(self.db_path) as conn:
            att_row = conn.execute("SELECT status, wage_earned_paise FROM attendance WHERE id = ?", (att["id"],)).fetchone()
            adv_row = conn.execute("SELECT amount_paise FROM advances WHERE id = ?", (adv["id"],)).fetchone()
        self.assertEqual(att_row["status"], "full_day")
        self.assertEqual(adv_row["amount_paise"], 250000)


if __name__ == "__main__":
    unittest.main()
