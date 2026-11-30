"""Phase 5 test suite for Financial Intelligence, Cash Planning, What-If Simulator, and Payment Safety."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta

from advance_service import record_advance
from app import create_app
from attendance_service import record_attendance
from database import get_db, get_default_site_id, init_db
from wage_calculator import DuplicatePaymentError, calculate_weekly_wages, default_week_range, set_payout_status
from worker_service import create_worker


class FinancialIntelligenceTestCase(unittest.TestCase):
    """Verify SQLite financial calculations, payment safety, simulator read-only integrity, and voice finance Q&A."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_finance.db")
        init_db(seed_demo=False, db_path=self.db_path)
        self.app = create_app(db_path=self.db_path, seed_demo=False)
        self.client = self.app.test_client()
        self.client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})
        self.today = date.today()
        self.week_start, self.week_end = default_week_range(self.today)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _seed_two_sites(self) -> tuple[int, int, int, int, int]:
        """Create two sites with realistic attendance, advances, and one paid worker."""
        with get_db(self.db_path) as conn:
            site_a = get_default_site_id(conn)
        site_b_res = self.client.post(
            "/api/sites",
            json={"name": "Metro Depot Site", "location": "Whitefield, Bengaluru"},
        ).get_json()
        site_b = site_b_res["site"]["id"]

        raju = create_worker(
            {"full_name": "Raju", "job_role": "Mason", "daily_wage": 800, "site_id": site_a},
            db_path=self.db_path,
        )
        lakshmi = create_worker(
            {"full_name": "Lakshmi", "job_role": "Helper", "daily_wage": 600, "site_id": site_a},
            db_path=self.db_path,
        )
        mohan = create_worker(
            {"full_name": "Mohan", "job_role": "Welder", "daily_wage": 1000, "site_id": site_b},
            db_path=self.db_path,
        )

        # Raju: 3 full days = 2400 gross, 500 advance -> 1900 net (unpaid)
        for offset in (0, 1, 2):
            dt = (self.today - timedelta(days=offset)).isoformat()
            record_attendance(raju["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)
        record_advance(raju["id"], 500, advance_date=self.today.isoformat(), notes="Food", db_path=self.db_path)

        # Lakshmi: 2 full days + 1 half day = 1500 gross, 200 advance -> 1300 net (paid)
        record_attendance(lakshmi["id"], "full_day", attendance_date=self.today.isoformat(), source="manual", db_path=self.db_path)
        record_attendance(
            lakshmi["id"],
            "full_day",
            attendance_date=(self.today - timedelta(days=1)).isoformat(),
            source="manual",
            db_path=self.db_path,
        )
        record_attendance(
            lakshmi["id"],
            "half_day",
            attendance_date=(self.today - timedelta(days=2)).isoformat(),
            source="manual",
            db_path=self.db_path,
        )
        record_advance(lakshmi["id"], 200, advance_date=self.today.isoformat(), notes="Bus", db_path=self.db_path)
        set_payout_status(lakshmi["id"], self.week_start, self.week_end, "paid", db_path=self.db_path)

        # Mohan on Site B: 5 full days = 5000 gross, 0 advances -> 5000 unpaid (highest-cost site)
        for offset in range(5):
            dt = (self.today - timedelta(days=offset)).isoformat()
            record_attendance(mohan["id"], "full_day", attendance_date=dt, source="manual", db_path=self.db_path)

        return site_a, site_b, raju["id"], lakshmi["id"], mohan["id"]

    def test_01_weekly_liability_matches_wage_engine_without_double_counting(self) -> None:
        """Financial dashboard weekly liability matches calculate_weekly_wages() and never double-counts advances."""
        site_a, _, _, _, _ = self._seed_two_sites()
        engine_report = calculate_weekly_wages(
            start_date=self.week_start,
            end_date=self.week_end,
            site_id=site_a,
            db_path=self.db_path,
        )

        res = self.client.get(
            f"/api/finance/dashboard?site_id={site_a}&start_date={self.week_start}&end_date={self.week_end}"
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["ok"])

        wl = data["weekly_liability"]
        self.assertEqual(wl["expected_gross"], engine_report["totals"]["gross_earnings"])
        self.assertEqual(wl["advances_deducted"], engine_report["totals"]["total_advances"])
        self.assertEqual(wl["net_payable"], engine_report["totals"]["net_payable"])

        # Gross: 2400 + 1500 = 3900, Advances: 500 + 200 = 700, Net: 3200
        self.assertAlmostEqual(wl["expected_gross"], 3900.0)
        self.assertAlmostEqual(wl["advances_deducted"], 700.0)
        self.assertAlmostEqual(wl["net_payable"], 3200.0)
        # Lakshmi (1300) paid, Raju (1900) unpaid
        self.assertAlmostEqual(wl["paid_amount"], 1300.0)
        self.assertAlmostEqual(wl["unpaid_amount"], 1900.0)

        summary = data["summary"]
        self.assertAlmostEqual(summary["total_labour_cost"], 3900.0)
        self.assertAlmostEqual(summary["total_advances_given"], 700.0)
        # Only Raju's 500 advance is still unsettled (Lakshmi's 200 period is paid)
        self.assertAlmostEqual(summary["outstanding_advances"], 500.0)
        self.assertAlmostEqual(summary["paid_wages"], 1300.0)
        self.assertAlmostEqual(summary["unpaid_wages"], 1900.0)

    def test_02_duplicate_payment_prevention_and_explicit_allow_update(self) -> None:
        """Duplicate 'paid' status update is rejected with HTTP 409 / DuplicatePaymentError."""
        site_a, _, raju_id, lakshmi_id, _ = self._seed_two_sites()

        # Re-marking already-paid Lakshmi without allow_update raises DuplicatePaymentError
        with self.assertRaises(DuplicatePaymentError):
            set_payout_status(lakshmi_id, self.week_start, self.week_end, "paid", db_path=self.db_path)

        dup_res = self.client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": lakshmi_id,
                "period_start": self.week_start,
                "period_end": self.week_end,
                "status": "paid",
            },
        )
        self.assertEqual(dup_res.status_code, 409)
        self.assertTrue(dup_res.get_json()["duplicate"])

        # Paying Raju once succeeds; paying Raju a second time returns 409
        ok_res = self.client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": raju_id,
                "period_start": self.week_start,
                "period_end": self.week_end,
                "status": "paid",
            },
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertTrue(ok_res.get_json()["ok"])

        second_res = self.client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": raju_id,
                "period_start": self.week_start,
                "period_end": self.week_end,
                "status": "paid",
            },
        )
        self.assertEqual(second_res.status_code, 409)

        # Switching back to pending is allowed
        revert_res = self.client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": raju_id,
                "period_start": self.week_start,
                "period_end": self.week_end,
                "status": "pending",
            },
        )
        self.assertEqual(revert_res.status_code, 200)
        self.assertEqual(revert_res.get_json()["status"], "pending")

    def test_03_site_cost_comparison_and_monthly_cash_planning(self) -> None:
        """Site comparison compares weekly/monthly costs accurately and cash planning separates actual vs estimate."""
        site_a, site_b, _, _, _ = self._seed_two_sites()
        res = self.client.get(f"/api/finance/sites?start_date={self.week_start}&end_date={self.week_end}")
        self.assertEqual(res.status_code, 200)
        sites_data = res.get_json()
        self.assertTrue(sites_data["ok"])
        self.assertEqual(len(sites_data["sites"]), 2)
        self.assertEqual(sites_data["highest_cost_site"]["site_id"], site_b)
        self.assertAlmostEqual(sites_data["highest_cost_site"]["total_labour_cost"], 5000.0)

        dash = self.client.get(f"/api/finance/dashboard?site_id={site_a}").get_json()
        cp = dash["cash_planning"]
        self.assertAlmostEqual(cp["actual_upcoming_obligation"], 1900.0)
        self.assertAlmostEqual(cp["actual_outstanding_advances"], 500.0)
        self.assertGreater(cp["estimated_next_payout"], 0.0)
        self.assertIn("Estimated", cp["estimate_basis"])
        self.assertEqual(len(cp["weekly_history"]), 4)
        self.assertEqual(len(cp["monthly_history"]), 3)

    def test_04_what_if_simulator_exact_math_and_never_writes_db(self) -> None:
        """What-if cost simulator returns accurate projections and makes zero mutations to SQLite."""
        site_a, _, _, _, _ = self._seed_two_sites()
        with get_db(self.db_path) as conn:
            before_workers = conn.execute("SELECT COUNT(*) FROM workers").fetchone()[0]
            before_att = conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]
            before_adv = conn.execute("SELECT COUNT(*) FROM advances").fetchone()[0]
            before_payout = conn.execute("SELECT COUNT(*) FROM payout_statuses").fetchone()[0]

        # Site A has Raju (800) + Lakshmi (600) => baseline daily 1400, 6 days = 8400
        # Scenario: +5 workers at 700/day, +10% wage increase on existing (1400 * 1.1 = 1540), 6 days, 100% att
        # Simulated daily = 1540 + (5 * 700 = 3500) = 5040 -> 6 days = 30240
        res = self.client.post(
            "/api/finance/simulate",
            json={
                "site_id": site_a,
                "additional_workers": 5,
                "additional_worker_daily_wage": 700,
                "wage_increase_pct": 10,
                "daily_wage_delta": 0,
                "working_days": 6,
                "attendance_rate_pct": 100,
            },
        )
        self.assertEqual(res.status_code, 200)
        sim = res.get_json()
        self.assertTrue(sim["ok"])
        self.assertFalse(sim["saved_to_db"])
        self.assertTrue(sim["simulation_only"])
        self.assertEqual(sim["baseline"]["worker_count"], 2)
        self.assertAlmostEqual(sim["baseline"]["baseline_period_cost"], 8400.0)
        self.assertEqual(sim["simulated"]["worker_count"], 7)
        self.assertAlmostEqual(sim["simulated"]["daily_payroll"], 5040.0)
        self.assertAlmostEqual(sim["simulated"]["period_cost"], 30240.0)
        self.assertAlmostEqual(sim["simulated"]["delta_vs_baseline"], 21840.0)
        self.assertAlmostEqual(sim["simulated"]["four_week_projection"], 120960.0)

        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM workers").fetchone()[0], before_workers)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], before_att)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM advances").fetchone()[0], before_adv)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM payout_statuses").fetchone()[0], before_payout)

    def test_05_voice_financial_assistant_all_queries(self) -> None:
        """All 5 contractor financial voice questions answer accurately from SQLite."""
        site_a, _, _, _, _ = self._seed_two_sites()
        prompts = [
            ("How much money do I need for this week's wages?", "3,200"),
            ("How much advance did I give Raju?", "500"),
            ("Show my monthly labour expenses.", "3,900"),
            ("Which site costs me more?", "Metro Depot Site"),
            ("How much money is still unpaid?", "1,900"),
        ]
        for question, expected_fragment in prompts:
            # Verify via AI Assistant endpoint
            res = self.client.post(
                "/api/assistant/ask",
                json={"question": question, "site_id": site_a, "session_id": f"fin_test_{hash(question)}"},
            )
            self.assertEqual(res.status_code, 200)
            payload = res.get_json()
            self.assertTrue(payload["ok"], f"Assistant failed for: {question}")
            self.assertIn(expected_fragment, payload["answer"], f"Missing '{expected_fragment}' in: {payload['answer']}")

            # Verify Voice Command pipeline also routes financial questions cleanly without failing
            voice_res = self.client.post(
                "/api/voice/command",
                json={"text": question, "site_id": site_a, "language": "en-IN"},
            )
            self.assertEqual(voice_res.status_code, 200)
            voice_data = voice_res.get_json()
            self.assertTrue(voice_data["ok"], f"Voice command failed for: {question} -> {voice_data}")

    def test_06_empty_db_and_invalid_inputs(self) -> None:
        """Empty DB renders zeroed financial summary safely and invalid inputs return 400."""
        res = self.client.get("/api/finance/dashboard")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["summary"]["total_labour_cost"], 0.0)
        self.assertEqual(data["summary"]["unpaid_wages"], 0.0)

        bad_dates = self.client.get("/api/finance/dashboard?start_date=2026-12-31&end_date=2026-12-01")
        self.assertEqual(bad_dates.status_code, 400)

        bad_sim = self.client.post("/api/finance/simulate", json={"attendance_rate_pct": 150})
        self.assertEqual(bad_sim.status_code, 400)


if __name__ == "__main__":
    unittest.main()
