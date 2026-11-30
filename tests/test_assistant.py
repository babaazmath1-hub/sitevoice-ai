"""Phase 3 test suite for the read-only AI Contractor Assistant (30+ realistic queries)."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta

from advance_service import record_advance
from app import create_app
from assistant_service import answer_contractor_question, clear_conversation_memory
from attendance_service import record_attendance
from database import init_db
from worker_service import create_worker


class ContractorAssistantTestCase(unittest.TestCase):
    """Comprehensive tests for all Phase 3 Assistant features, memory, and security."""

    def setUp(self) -> None:
        clear_conversation_memory()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_assistant.db")
        self.app = create_app(db_path=self.db_path, seed_demo=True)
        self.client = self.app.test_client()
        self.client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})
        self.today = date.today()
        self.today_str = self.today.isoformat()
        self.yesterday_str = (self.today - timedelta(days=1)).isoformat()

    def tearDown(self) -> None:
        clear_conversation_memory()
        self.tmpdir.cleanup()

    def _ask(self, q: str, session_id: str = "s1", site_id: int | None = None) -> dict:
        payload = {"question": q, "date": self.today_str, "session_id": session_id}
        if site_id is not None:
            payload["site_id"] = site_id
        resp = self.client.post("/api/assistant/ask", json=payload)
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()

    # --- Attendance Questions ---
    def test_01_who_is_absent_today(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Kumar absent", "date": self.today_str})
        res = self._ask("Who is absent today?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "absent_today")
        self.assertIn("Kumar", res["answer"])

    def test_02_who_is_absent_today_when_none(self) -> None:
        res = self._ask("Who is absent today?")
        self.assertTrue(res["ok"])
        self.assertIn("No workers are marked absent", res["answer"])

    def test_03_how_many_workers_present(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju full day, Lakshmi half day", "date": self.today_str})
        res = self._ask("How many workers are present?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "present_today")
        self.assertIn("2 worker(s) are present", res["answer"])
        self.assertIsNotNone(res["table"])

    def test_04_show_yesterdays_attendance(self) -> None:
        res = self._ask("Show yesterday's attendance.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "date_attendance")
        self.assertIn(self.yesterday_str, res["answer"])
        self.assertIsNotNone(res["table"])
        self.assertEqual(len(res["table"]["rows"]), 5)

    def test_05_which_workers_worked_half_days(self) -> None:
        res = self._ask("Which workers worked half days?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "half_day_workers")
        self.assertIsNotNone(res["table"])
        self.assertIn("Raju", res["answer"])

    def test_06_show_attendance_last_7_days(self) -> None:
        res = self._ask("Show attendance for the last 7 days.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "attendance_last_7_days")
        self.assertIsNotNone(res["table"])
        self.assertEqual(len(res["table"]["rows"]), 7)
        self.assertIsNotNone(res["chart"])

    # --- Worker Questions ---
    def test_07_how_many_workers_registered(self) -> None:
        res = self._ask("How many workers are registered?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_roster")
        self.assertIn("5 active worker(s)", res["answer"])

    def test_08_show_all_active_workers(self) -> None:
        res = self._ask("Show all active workers.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_roster")
        self.assertEqual(len(res["table"]["rows"]), 5)

    def test_09_who_is_highest_paid_worker(self) -> None:
        res = self._ask("Who is the highest-paid worker?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "highest_paid_worker")
        self.assertIn("Suresh", res["answer"])
        self.assertIn("1,200", res["answer"])

    def test_10_what_is_rajus_daily_wage(self) -> None:
        res = self._ask("What is Raju's daily wage?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_daily_wage")
        self.assertIn("₹700", res["answer"])

    def test_11_ambiguous_worker_daily_wage(self) -> None:
        create_worker({"full_name": "Raju", "job_role": "Mason", "daily_wage": 1000}, db_path=self.db_path)
        res = self._ask("What is Raju's daily wage?")
        self.assertFalse(res["ok"])
        self.assertTrue(res["needs_clarification"])
        self.assertIn("Two workers named Raju found", res["answer"])

    # --- Financial Questions ---
    def test_12_todays_total_advance(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju 300 advance, Lakshmi 200 advance", "date": self.today_str})
        res = self._ask("What is today's total advance?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "today_total_advance")
        self.assertIn("₹500", res["answer"])
        self.assertEqual(len(res["table"]["rows"]), 2)

    def test_13_how_much_advance_has_raju_received(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju 300 advance", "date": self.today_str})
        res = self._ask("How much advance has Raju received?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_advance")
        self.assertIn("₹300", res["answer"])

    def test_14_calculate_this_weeks_total_wages(self) -> None:
        res = self._ask("Calculate this week's total wages.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "weekly_contractor_payment")
        self.assertIsNotNone(res["table"])
        self.assertIsNotNone(res["chart"])

    def test_15_how_much_money_do_i_need_to_pay(self) -> None:
        res = self._ask("How much money do I need to pay?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "weekly_contractor_payment")
        self.assertIn("net payable", res["answer"])

    def test_16_highest_advance_deduction(self) -> None:
        res = self._ask("Which worker has the highest advance deduction?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "highest_advance_deduction")
        self.assertIn("Ramesh", res["answer"])
        self.assertIn("₹500", res["answer"])

    def test_17_todays_total_wage(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju full day, Suresh full day", "date": self.today_str})
        res = self._ask("What is today's total wage?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "today_total_wage")
        self.assertIn("₹1,900", res["answer"])

    # --- Analytics Questions ---
    def test_18_frequent_absences(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Kumar absent", "date": self.today_str})
        res = self._ask("Which workers have frequent absences?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "frequent_absences")
        self.assertIn("Kumar", res["answer"])

    def test_19_irregular_attendance(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Kumar absent", "date": self.today_str})
        res = self._ask("Show workers with irregular attendance.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "irregular_attendance")
        self.assertIn("Kumar", res["answer"])

    def test_20_compare_this_week_with_last_week(self) -> None:
        # Add an attendance entry in last week to verify comparison math
        raju_id = self.client.get("/api/workers?search=Raju").get_json()["workers"][0]["id"]
        last_week_day = (self.today - timedelta(days=9)).isoformat()
        record_attendance(raju_id, "full_day", attendance_date=last_week_day, source="manual", db_path=self.db_path)

        res = self._ask("Compare this week's wages with last week.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "compare_weekly_wages")
        self.assertIn("₹700", res["answer"])
        self.assertIsNotNone(res["table"])
        self.assertIsNotNone(res["chart"])

    def test_21_identify_unusual_advance_transactions(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Lakshmi 2500 advance", "date": self.today_str})
        res = self._ask("Identify unusual advance transactions.")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "unusual_advances")
        self.assertIn("Lakshmi", res["answer"])

    # --- Multilingual Conversation ---
    def test_22_tamil_advance_question(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju 300 advance", "date": self.today_str})
        res = self._ask("Raju ku evlo advance kuduthirukkom?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_advance")
        self.assertIn("Raju", res["answer"])
        self.assertIn("₹300", res["answer"])

    def test_23_hindi_advance_question(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju 400 advance", "date": self.today_str})
        res = self._ask("Raju ko kitna advance diya?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_advance")
        self.assertIn("₹400", res["answer"])

    def test_24_kannada_advance_question(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Raju 250 advance", "date": self.today_str})
        res = self._ask("Raju ge eshtu advance kottidivi?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "worker_advance")
        self.assertIn("₹250", res["answer"])

    def test_25_tamil_yesterday_absent_question(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Change Kumar to absent", "date": self.yesterday_str})
        res = self._ask("Nethu yaaru absent?")
        self.assertTrue(res["ok"])
        self.assertEqual(res["query_type"], "absent_today")
        self.assertIn("Kumar", res["answer"])

    # --- Conversation Memory Follow-ups ---
    def test_26_followup_his_daily_wage_after_absent_today(self) -> None:
        self.client.post("/api/voice/command", json={"text": "Kumar absent", "date": self.today_str})
        r1 = self._ask("Who is absent today?", session_id="mem1")
        self.assertIn("Kumar", r1["answer"])

        r2 = self._ask("What is his daily wage?", session_id="mem1")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["query_type"], "worker_daily_wage")
        self.assertIn("Kumar", r2["answer"])
        self.assertIn("₹900", r2["answer"])
        self.assertTrue(r2["ai_pipeline"]["entities"]["pronoun_resolved"])

    def test_27_followup_advance_after_highest_paid_and_reset(self) -> None:
        r1 = self._ask("Who is the highest-paid worker?", session_id="mem2")
        self.assertIn("Suresh", r1["answer"])

        r2 = self._ask("How much advance did he receive?", session_id="mem2")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["query_type"], "worker_advance")
        self.assertIn("Suresh", r2["answer"])

        # Reset conversation memory
        self.client.post("/api/assistant/reset", json={"session_id": "mem2"})
        r3 = self._ask("What is his daily wage?", session_id="mem2")
        self.assertFalse(r3["ok"])

    # --- Security, Read-Only & Site Isolation ---
    def test_28_read_only_blocks_sql_and_mutations(self) -> None:
        r1 = self._ask("Delete worker Raju from database")
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["query_type"], "read_only_blocked")

        r2 = self._ask("DROP TABLE workers;")
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["query_type"], "read_only_blocked")

        r3 = self._ask("SELECT * FROM workers")
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["query_type"], "read_only_blocked")

        # Verify all 5 workers are still intact
        self.assertEqual(len(self.client.get("/api/workers").get_json()["workers"]), 5)

    def test_29_site_isolation_in_assistant(self) -> None:
        site2 = self.client.post("/api/sites", json={"name": "Airport Terminal"}).get_json()["site"]
        create_worker({"site_id": site2["id"], "full_name": "Arvind", "job_role": "Mason", "daily_wage": 1500}, db_path=self.db_path)

        r_site2 = self._ask("Who is the highest-paid worker?", session_id="s2", site_id=site2["id"])
        self.assertTrue(r_site2["ok"])
        self.assertIn("Arvind", r_site2["answer"])
        self.assertNotIn("Suresh", r_site2["answer"])

    # --- Invalid Questions & Empty Database ---
    def test_30_invalid_and_empty_questions(self) -> None:
        r1 = self._ask("")
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["query_type"], "empty")

        r2 = self._ask("What is the weather on Mars?")
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["query_type"], "unrecognized")

        r3 = self._ask("What is GhostWorker's daily wage?")
        self.assertFalse(r3["ok"])

    def test_31_empty_database_scenarios(self) -> None:
        empty_db = os.path.join(self.tmpdir.name, "empty_assistant.db")
        init_db(seed_demo=False, db_path=empty_db)
        empty_app = create_app(db_path=empty_db, seed_demo=False)
        empty_client = empty_app.test_client()
        empty_client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})

        for q in [
            "Who is absent today?",
            "How many workers are present?",
            "Show yesterday's attendance.",
            "How many workers are registered?",
            "Who is the highest-paid worker?",
            "Calculate this week's total wages.",
            "Which worker has the highest advance deduction?",
            "Which workers have frequent absences?",
            "Compare this week's wages with last week.",
        ]:
            res = empty_client.post("/api/assistant/ask", json={"question": q, "date": self.today_str}).get_json()
            self.assertTrue(res["ok"], f"Failed on empty DB query: {q}")
            self.assertTrue(len(res["answer"]) > 0)

    def test_32_ai_pipeline_metadata_present(self) -> None:
        res = self._ask("Calculate this week's total wages.")
        self.assertIn("ai_pipeline", res)
        self.assertTrue(res["ai_pipeline"]["validation"]["read_only"])
        self.assertTrue(res["ai_pipeline"]["validation"]["site_scoped"])
        self.assertTrue(res["ai_pipeline"]["validation"]["grounded_in_db"])
        self.assertEqual(res["context"]["site_name"], "Metro Heights Phase II")


if __name__ == "__main__":
    unittest.main()
