"""Tests for final release gaps: CLI admin setup, site search/filter & worker association, Excel/CSV exports, and EOD daily summary."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from datetime import date

from openpyxl import load_workbook

from app import create_app
from manage_admin import upsert_local_admin


class FinalReleaseFeaturesTestCase(unittest.TestCase):
    """Verify Phase 1 CLI admin helper, Phase 3 site filtering, Phase 5 CSV/Excel 7-report exports, and Phase 6 EOD summary."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_final_release.db")
        self.app = create_app(db_path=self.db_path, seed_demo=True)
        self.today = date.today().isoformat()
        self.admin_pw = os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")
        self.sup_pw = os.environ.get("SITEVOICE_SUPERVISOR_PASSWORD", "Super@1234")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _login(self, client, username: str, password: str):
        res = client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()["user"]

    def test_01_cli_admin_setup_preserves_data_and_resets_safely(self) -> None:
        """manage_admin.upsert_local_admin creates/resets an Admin safely without wiping users or site records."""
        res = upsert_local_admin(
            username="release_admin",
            email="release.admin@sitevoice.local",
            generate_password=True,
            db_path=self.db_path,
        )
        temp_pw = res["temporary_password"]
        self.assertGreaterEqual(len(temp_pw), 10)

        client = self.app.test_client()
        self._login(client, "release.admin@sitevoice.local", temp_pw)
        sites = client.get("/api/sites").get_json()["sites"]
        self.assertGreaterEqual(len(sites), 1)
        # Original admin & supervisor preserved
        users = client.get("/api/users").get_json()["users"]
        usernames = {u["username"] for u in users}
        self.assertTrue({"admin", "supervisor", "release_admin"}.issubset(usernames))

    def test_02_site_search_filter_stats_and_worker_reassignment(self) -> None:
        """Sites support search, active/inactive filtering, stats, and worker site association."""
        client = self.app.test_client()
        self._login(client, "admin", self.admin_pw)

        s2 = client.post("/api/sites", json={"name": "Harborline Bridge Phase 2", "location": "Kochi"}).get_json()["site"]
        s3 = client.post("/api/sites", json={"name": "Old Quarry Yard", "location": "Mysuru"}).get_json()["site"]
        client.put(f"/api/sites/{s3['id']}", json={"is_active": False})

        filtered = client.get("/api/sites?search=Harborline&status=active").get_json()["sites"]
        self.assertEqual([s["id"] for s in filtered], [s2["id"]])
        self.assertIn("active_workers", filtered[0])
        self.assertIn("today_wage_liability_formatted", filtered[0])

        inactive = client.get("/api/sites?status=inactive").get_json()["sites"]
        self.assertEqual([s["id"] for s in inactive], [s3["id"]])

        workers = client.get("/api/workers?site_id=1").get_json()["workers"]
        wid = workers[0]["id"]
        upd = client.put(f"/api/workers/{wid}", json={"site_id": s2["id"]})
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.get_json()["worker"]["site_id"], s2["id"])

    def test_03_all_seven_reports_csv_excel_and_formula_injection_guard(self) -> None:
        """All 7 report types export clean CSV and Excel (.xlsx), neutralize formula injection, and block unauthorized access."""
        admin_client = self.app.test_client()
        self._login(admin_client, "admin", self.admin_pw)

        # Worker with formula-injection payload in name & note
        w_res = admin_client.post(
            "/api/workers",
            json={"full_name": "=CMD|' /C calc'!A0", "job_role": "Helper", "daily_wage": 650, "site_id": 1},
        )
        self.assertEqual(w_res.status_code, 201)
        wid = w_res.get_json()["worker"]["id"]
        admin_client.post(
            "/api/advances",
            json={"worker_id": wid, "amount": 200, "advance_date": self.today, "notes": "+SUM(1,2)"},
        )
        admin_client.post(
            "/api/attendance",
            json={"worker_id": wid, "status": "full_day", "attendance_date": self.today},
        )

        report_types = (
            "daily_attendance",
            "weekly_attendance",
            "monthly_attendance",
            "weekly_wages",
            "advances",
            "site_expenses",
            "worker_history",
        )
        for rtype in report_types:
            csv_resp = admin_client.get(f"/api/reports/export/{rtype}?site_id=1&worker_id={wid}&format=csv")
            self.assertEqual(csv_resp.status_code, 200, f"CSV failed for {rtype}")
            csv_text = csv_resp.data.decode("utf-8")
            self.assertNotIn(",=CMD", csv_text)
            self.assertNotIn(",+SUM", csv_text)

            xlsx_resp = admin_client.get(f"/api/reports/export/{rtype}?site_id=1&worker_id={wid}&format=xlsx")
            self.assertEqual(xlsx_resp.status_code, 200, f"XLSX failed for {rtype}")
            self.assertIn("spreadsheetml.sheet", xlsx_resp.headers["Content-Type"])
            wb = load_workbook(io.BytesIO(xlsx_resp.data))
            ws = wb.active
            self.assertGreaterEqual(ws.max_row, 2, f"Expected rows in XLSX {rtype}")
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str) and val:
                        self.assertFalse(val.startswith("="), f"Unsafe formula cell in {rtype}: {val}")

        # Site authorization check: Supervisor blocked on unassigned Site 2 export
        s2 = admin_client.post("/api/sites", json={"name": "Restricted Site 2", "location": "Pune"}).get_json()["site"]
        sup_client = self.app.test_client()
        self._login(sup_client, "supervisor", self.sup_pw)
        denied = sup_client.get(f"/api/reports/export/weekly_wages?site_id={s2['id']}&format=xlsx")
        self.assertEqual(denied.status_code, 403)

    def test_04_end_of_day_daily_site_summary_api_and_voice(self) -> None:
        """Daily site summary returns actual SQLite counts/wage liability/advances/pending separated from estimates."""
        client = self.app.test_client()
        self._login(client, "admin", self.admin_pw)

        res = client.get(f"/api/summary/daily?site_id=1&date={self.today}")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn("actuals", data)
        self.assertIn("estimates", data)
        self.assertTrue(data["estimates"]["is_estimate"])
        for key in (
            "total_workers",
            "present_workers",
            "absent_workers",
            "half_day_workers",
            "daily_wage_liability",
            "advances_issued",
            "pending_payments",
        ):
            self.assertIn(key, data["actuals"])

        voice = client.post("/api/voice/command", json={"text": "daily site summary", "site_id": 1})
        self.assertEqual(voice.status_code, 200)
        vjson = voice.get_json()
        self.assertEqual(vjson["intent"], "attendance_summary")
        self.assertIn("Daily wage liability", vjson["spoken_response"])
        self.assertIn("daily_summary", vjson)


if __name__ == "__main__":
    unittest.main()
