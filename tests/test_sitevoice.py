"""Comprehensive unit and REST API integration tests for SITEVOICE AI."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta

from advance_service import delete_advance, list_advances, record_advance, update_advance
from app import create_app
from attendance_service import DuplicateAttendanceError, get_attendance_for_date, record_attendance
from command_parser import (
    detect_language,
    execute_command,
    extract_amount,
    extract_date,
    parse_command,
    resolve_clarification,
)
from database import init_db
from wage_calculator import calculate_weekly_wages, generate_payout_speech, set_payout_status
from worker_service import create_worker, delete_worker, list_workers, update_worker


class SiteVoiceTestCase(unittest.TestCase):
    """Test suite using isolated temporary SQLite databases."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_sitevoice.db")
        self.app = create_app(db_path=self.db_path, seed_demo=True)
        self.client = self.app.test_client()
        self.client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _fresh_empty_db(self) -> str:
        path = os.path.join(self.tmpdir.name, "clean_sitevoice.db")
        init_db(seed_demo=False, db_path=path)
        return path

    # 1. Worker creation
    def test_worker_creation_and_management(self) -> None:
        resp = self.client.post(
            "/api/workers",
            json={
                "full_name": "Arun",
                "spoken_name": "Arun",
                "job_role": "Carpenter",
                "daily_wage": 950,
                "phone": "9876543210",
            },
        )
        self.assertEqual(resp.status_code, 201)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        worker = data["worker"]
        self.assertEqual(worker["full_name"], "Arun")
        self.assertEqual(worker["daily_wage"], 950.0)

        # Update wage rate
        upd = self.client.put(f"/api/workers/{worker['id']}", json={"daily_wage": 1050})
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.get_json()["worker"]["daily_wage"], 1050.0)

        # Search
        search = self.client.get("/api/workers?search=Carpenter")
        self.assertEqual(search.status_code, 200)
        names = [w["full_name"] for w in search.get_json()["workers"]]
        self.assertIn("Arun", names)

    # 2. Full-day attendance
    def test_full_day_attendance(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Raju full day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["results"]), 1)
        rec = res["results"][0]["record"]
        self.assertEqual(rec["status"], "full_day")
        self.assertEqual(rec["wage_earned"], 700.0)
        self.assertIn("700 rupees", res["spoken_response"])

    # 3. Half-day attendance
    def test_half_day_attendance(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Lakshmi half day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        rec = res["results"][0]["record"]
        self.assertEqual(rec["status"], "half_day")
        self.assertEqual(rec["wage_earned"], 300.0)
        self.assertIn("300 rupees", res["spoken_response"])

    # 4. Duplicate attendance prevention
    def test_duplicate_attendance_prevention(self) -> None:
        today_str = date.today().isoformat()
        first = execute_command("Kumar full day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(first["ok"])

        # Second attempt on same date should be blocked
        second = execute_command("Kumar half day", target_date=today_str, db_path=self.db_path)
        self.assertFalse(second["ok"])
        self.assertEqual(second["results"][0]["type"], "duplicate")
        self.assertFalse(second["results"][0]["saved"])

        # Explicit correction command updates cleanly
        third = execute_command("Change Kumar attendance to half day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(third["ok"])
        self.assertEqual(third["results"][0]["record"]["status"], "half_day")
        self.assertEqual(third["results"][0]["record"]["wage_earned"], 450.0)

    # 5. Cash advance recording + multilingual number words
    def test_cash_advance_recording_and_number_words(self) -> None:
        self.assertEqual(extract_amount("raju 300 advance"), 300.0)
        self.assertEqual(extract_amount("raju teen sau advance"), 300.0)
        self.assertEqual(extract_amount("raju munnooru advance"), 300.0)
        self.assertEqual(extract_amount("raju mooru nooru advance"), 300.0)
        self.assertEqual(extract_amount("raju dedh sau advance"), 150.0)

        today_str = date.today().isoformat()
        res = execute_command("Raju 300 advance", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        adv = res["results"][0]["record"]
        self.assertEqual(adv["amount"], 300.0)
        self.assertIn("300 rupees advance noted", res["spoken_response"])

        # Edit and verify no double deduction
        updated = update_advance(adv["id"], {"amount": 450, "notes": "Updated amount"}, db_path=self.db_path)
        self.assertEqual(updated["amount"], 450.0)

        # Reject invalid negative advance
        bad = execute_command("Raju -200 advance", target_date=today_str, db_path=self.db_path)
        self.assertFalse(bad["ok"])

        # Delete advance
        self.assertTrue(delete_advance(adv["id"], db_path=self.db_path))

    # 6. Wage calculation (exact prompt scenario)
    def test_weekly_wage_calculation_exact_formula(self) -> None:
        clean_db = self._fresh_empty_db()
        raju = create_worker(
            {"full_name": "Raju", "job_role": "Helper", "daily_wage": 700},
            db_path=clean_db,
        )
        base_day = date.today() - timedelta(days=4)
        statuses = ["full_day", "full_day", "half_day", "full_day", "full_day"]
        for offset, status in enumerate(statuses):
            record_attendance(
                worker_id=raju["id"],
                status=status,
                attendance_date=(base_day + timedelta(days=offset)).isoformat(),
                source="manual",
                db_path=clean_db,
            )

        record_advance(
            worker_id=raju["id"],
            amount=300,
            advance_date=date.today().isoformat(),
            source="manual",
            db_path=clean_db,
        )

        report = calculate_weekly_wages(
            start_date=base_day.isoformat(),
            end_date=date.today().isoformat(),
            db_path=clean_db,
        )
        w = report["workers"][0]
        self.assertEqual(w["full_days"], 4)
        self.assertEqual(w["half_days"], 1)
        self.assertEqual(w["working_days"], 4.5)
        self.assertEqual(w["gross_earnings"], 3150.0)
        self.assertEqual(w["total_advances"], 300.0)
        self.assertEqual(w["net_payable"], 2850.0)

    # 7. Multiple worker matching (English & multilingual)
    def test_multiple_worker_matching_and_multilingual(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command(
            "Raju full day, Lakshmi half day, Ramesh mason full day.",
            target_date=today_str,
            db_path=self.db_path,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["results"]), 3)
        by_name = {r["record"]["worker_name"]: r["record"] for r in res["results"]}
        self.assertEqual(by_name["Raju"]["wage_earned"], 700.0)
        self.assertEqual(by_name["Lakshmi"]["wage_earned"], 300.0)
        self.assertEqual(by_name["Ramesh"]["wage_earned"], 1000.0)

        # Hindi-English on next day
        tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
        hi_res = execute_command(
            "Raju poora din, Lakshmi aadha din",
            target_date=tomorrow_str,
            db_path=self.db_path,
        )
        self.assertTrue(hi_res["ok"])
        self.assertEqual(len(hi_res["results"]), 2)

        # Tamil-English on day+2
        day2_str = (date.today() + timedelta(days=2)).isoformat()
        ta_res = execute_command(
            "Raju muzhu naal, Lakshmi arai naal",
            target_date=day2_str,
            db_path=self.db_path,
        )
        self.assertTrue(ta_res["ok"])
        self.assertEqual(len(ta_res["results"]), 2)

    # 8. Ambiguous worker names
    def test_ambiguous_worker_name_clarification(self) -> None:
        # Add second worker named Raju with role Mason (demo already has Raju Helper)
        raju_mason = create_worker(
            {"full_name": "Raju", "spoken_name": "Raju", "job_role": "Mason", "daily_wage": 1000},
            db_path=self.db_path,
        )
        today_str = date.today().isoformat()

        # Ambiguous call must NOT save anything for Raju
        amb = execute_command("Raju full day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(amb["needs_clarification"])
        self.assertEqual(len(amb["clarifications"]), 1)
        self.assertIn("Two workers named Raju found", amb["clarifications"][0]["prompt"])
        self.assertEqual(len(amb["results"]), 0)

        # Verify DB still has 0 attendance for today
        day_att = get_attendance_for_date(attendance_date=today_str, db_path=self.db_path)
        self.assertEqual(day_att["summary"]["logged_count"], 0)

        # Clarify as Raju Mason
        clarified = resolve_clarification(
            worker_id=raju_mason["id"],
            action_type="attendance",
            status="full_day",
            attendance_date=today_str,
            raw_command="Raju full day",
            db_path=self.db_path,
        )
        self.assertTrue(clarified["ok"])
        self.assertEqual(clarified["record"]["wage_earned"], 1000.0)

        # Also test direct disambiguation via role in speech
        next_day = (date.today() + timedelta(days=1)).isoformat()
        direct = execute_command("Raju Mason full day", target_date=next_day, db_path=self.db_path)
        self.assertTrue(direct["ok"])
        self.assertFalse(direct["needs_clarification"])
        self.assertEqual(direct["results"][0]["record"]["worker_id"], raju_mason["id"])

    # 9. Cancelling the last entry
    def test_cancel_last_entry(self) -> None:
        today_str = date.today().isoformat()
        execute_command("Suresh full day", target_date=today_str, db_path=self.db_path)
        execute_command("Suresh 250 advance", target_date=today_str, db_path=self.db_path)

        # Cancel last entry -> should cancel the ₹250 advance first (LIFO)
        undo1 = execute_command("Cancel last entry", db_path=self.db_path)
        self.assertTrue(undo1["ok"])
        self.assertEqual(undo1["results"][0]["type"], "advance")

        # Cancel last entry again -> should cancel Suresh's attendance
        undo2 = execute_command("Cancel last entry", db_path=self.db_path)
        self.assertTrue(undo2["ok"])
        self.assertEqual(undo2["results"][0]["type"], "attendance")

        day_att = get_attendance_for_date(attendance_date=today_str, db_path=self.db_path)
        self.assertEqual(day_att["summary"]["logged_count"], 0)

    # 10. Weekly payout summary & voice payout assistant
    def test_weekly_payout_summary_and_voice_assistant(self) -> None:
        res = self.client.post("/api/voice/command", json={"text": "Read Saturday total"})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["intent"], "payout_summary")
        self.assertIn("Raju gets", data["spoken_response"])
        self.assertIn("Total site payout is", data["spoken_response"])

        # Mark payout status as paid via API
        raju = [w for w in data["payout"]["report"]["workers"] if w["worker_name"] == "Raju"][0]
        p_resp = self.client.post(
            "/api/wages/payout-status",
            json={
                "worker_id": raju["worker_id"],
                "period_start": data["payout"]["report"]["period_start"],
                "period_end": data["payout"]["report"]["period_end"],
                "status": "paid",
            },
        )
        self.assertEqual(p_resp.status_code, 200)
        self.assertEqual(p_resp.get_json()["status"], "paid")

    # 11. Background noise / incomplete commands / dashboard API
    def test_noise_rejection_and_dashboard_api(self) -> None:
        noise = self.client.post("/api/voice/command", json={"text": "bring cement bags near the gate"})
        self.assertEqual(noise.status_code, 200)
        self.assertFalse(noise.get_json()["ok"])

        incomplete = self.client.post("/api/voice/command", json={"text": "Raju"})
        self.assertFalse(incomplete.get_json()["ok"])

        dash = self.client.get("/api/dashboard")
        self.assertEqual(dash.status_code, 200)
        dash_json = dash.get_json()
        self.assertEqual(dash_json["stats"]["total_workers"], 5)
        self.assertGreater(dash_json["stats"]["estimated_weekly_wages"], 0)

    # 12. Native Unicode scripts (Hindi, Tamil, Kannada) + transliteration + REST CRUD
    def test_indic_unicode_scripts_and_full_rest_crud(self) -> None:
        create_worker({"full_name": "Mohan", "job_role": "Mason", "daily_wage": 900}, db_path=self.db_path)

        d0 = date.today().isoformat()
        hi_uni = execute_command("राजू पूरा दिन, लक्ष्मी आधा दिन", target_date=d0, language="hi-IN", db_path=self.db_path)
        self.assertTrue(hi_uni["ok"])
        self.assertEqual(len(hi_uni["results"]), 2)

        d1 = (date.today() + timedelta(days=1)).isoformat()
        ta_uni = execute_command("ராஜு முழு நாள், லட்சுமி அரை நாள்", target_date=d1, language="ta-IN", db_path=self.db_path)
        self.assertTrue(ta_uni["ok"])
        self.assertEqual(len(ta_uni["results"]), 2)

        d2 = (date.today() + timedelta(days=2)).isoformat()
        kn_uni = execute_command("ರಾಜು ಪೂರ್ತಿ ದಿನ, ಲಕ್ಷ್ಮಿ ಅರ್ಧ ದಿನ", target_date=d2, language="kn-IN", db_path=self.db_path)
        self.assertTrue(kn_uni["ok"])
        self.assertEqual(len(kn_uni["results"]), 2)

        # Transliteration of custom worker name in Devanagari
        d3 = (date.today() + timedelta(days=3)).isoformat()
        mohan_hi = execute_command("मोहन पूरा दिन", target_date=d3, language="hi-IN", db_path=self.db_path)
        self.assertTrue(mohan_hi["ok"])
        self.assertEqual(mohan_hi["results"][0]["record"]["worker_name"], "Mohan")

        # Hindi Unicode number words for advance
        hi_adv = execute_command("राजू तीन सौ एडवांस", target_date=d0, language="hi-IN", db_path=self.db_path)
        self.assertTrue(hi_adv["ok"])
        self.assertEqual(hi_adv["results"][0]["record"]["amount"], 300.0)

        # Manual attendance REST endpoint + 409 duplicate + demo reset
        workers = self.client.get("/api/workers").get_json()["workers"]
        kumar_id = [w["id"] for w in workers if w["full_name"] == "Kumar"][0]
        m1 = self.client.post("/api/attendance", json={"worker_id": kumar_id, "status": "full_day", "attendance_date": d0})
        self.assertEqual(m1.status_code, 201)
        m2 = self.client.post("/api/attendance", json={"worker_id": kumar_id, "status": "half_day", "attendance_date": d0})
        self.assertEqual(m2.status_code, 409)

        reset_resp = self.client.post("/api/demo/reset", json={})
        self.assertEqual(reset_resp.status_code, 200)
        self.assertTrue(reset_resp.get_json()["ok"])

    # 13. Noisy construction environment guards: confidence, unclear names, noise masking, mixed fillers
    def test_noisy_environment_confidence_noise_and_unclear_names(self) -> None:
        today_str = date.today().isoformat()

        # Low confidence must NOT save until explicitly confirmed
        low_conf = self.client.post(
            "/api/voice/command",
            json={"text": "Raju full day", "date": today_str, "confidence": 0.42, "confirmed": False},
        ).get_json()
        self.assertFalse(low_conf["ok"])
        self.assertTrue(low_conf["needs_confirmation"])
        self.assertTrue(low_conf["low_confidence"])
        self.assertEqual(get_attendance_for_date(attendance_date=today_str, db_path=self.db_path)["summary"]["logged_count"], 0)

        # Confirming low-confidence text saves cleanly
        confirmed = self.client.post(
            "/api/voice/command",
            json={"text": "Raju full day", "date": today_str, "confidence": 0.42, "confirmed": True},
        ).get_json()
        self.assertTrue(confirmed["ok"])
        self.assertEqual(get_attendance_for_date(attendance_date=today_str, db_path=self.db_path)["summary"]["logged_count"], 1)

        # Unclear partial worker name ("Raj full day") must ask for clarification instead of guessing
        unclear = execute_command("Raj full day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(unclear["needs_clarification"])
        self.assertIn("Worker name unclear", unclear["clarifications"][0]["prompt"])

        # Irrelevant / offensive background chatter is masked & never saved
        noise = self.client.post(
            "/api/voice/command",
            json={"text": "stupid bucket is full near gate", "date": today_str, "confidence": 0.9},
        ).get_json()
        self.assertFalse(noise["ok"])
        self.assertEqual(noise["intent"], "ignored")
        self.assertTrue(noise["mask_transcript"])
        self.assertEqual(noise["spoken_response"], "Command not recognized. Please try again.")
        act = self.client.get("/api/activity?limit=1").get_json()["activity"][0]
        self.assertEqual(act["raw_voice_text"], "")

        # Mixed-language construction filler verbs
        next_day = (date.today() + timedelta(days=1)).isoformat()
        mixed = execute_command(
            "Raju ko full day lagao, Lakshmi ku half day podu, Raju ge 300 advance haaku",
            target_date=next_day,
            db_path=self.db_path,
        )
        self.assertTrue(mixed["ok"])
        self.assertEqual(len(mixed["results"]), 3)

    # 14. Exact 5 requested commands in sequence with DB verification after every command
    def test_required_five_command_sequence_with_db_verification(self) -> None:
        today_str = date.today().isoformat()

        # Command 1: "Raju full day, Lakshmi half day."
        c1 = self.client.post("/api/voice/command", json={"text": "Raju full day, Lakshmi half day.", "date": today_str}).get_json()
        self.assertTrue(c1["ok"])
        att1 = self.client.get(f"/api/attendance?date={today_str}").get_json()
        by_name1 = {r["worker_name"]: r for r in att1["records"]}
        self.assertEqual(by_name1["Raju"]["status"], "full_day")
        self.assertEqual(by_name1["Raju"]["wage_earned"], 700.0)
        self.assertEqual(by_name1["Lakshmi"]["status"], "half_day")
        self.assertEqual(by_name1["Lakshmi"]["wage_earned"], 300.0)

        # Command 2: "Raju 300 advance."
        c2 = self.client.post("/api/voice/command", json={"text": "Raju 300 advance.", "date": today_str}).get_json()
        self.assertTrue(c2["ok"])
        adv2 = self.client.get("/api/advances").get_json()
        raju_adv_today = [t for t in adv2["transactions"] if t["worker_name"] == "Raju" and t["advance_date"] == today_str]
        self.assertEqual(len(raju_adv_today), 1)
        self.assertEqual(raju_adv_today[0]["amount"], 300.0)

        # Command 3: "Cancel last entry."
        c3 = self.client.post("/api/voice/command", json={"text": "Cancel last entry.", "date": today_str}).get_json()
        self.assertTrue(c3["ok"])
        adv3 = self.client.get("/api/advances").get_json()
        raju_adv_after = [t for t in adv3["transactions"] if t["worker_name"] == "Raju" and t["advance_date"] == today_str]
        self.assertEqual(len(raju_adv_after), 0)
        # Attendance from Command 1 remains intact
        att3 = self.client.get(f"/api/attendance?date={today_str}").get_json()
        self.assertEqual(att3["summary"]["logged_count"], 2)

        # Command 4: "Change Lakshmi to full day."
        c4 = self.client.post("/api/voice/command", json={"text": "Change Lakshmi to full day.", "date": today_str}).get_json()
        self.assertTrue(c4["ok"])
        att4 = self.client.get(f"/api/attendance?date={today_str}").get_json()
        by_name4 = {r["worker_name"]: r for r in att4["records"]}
        self.assertEqual(by_name4["Lakshmi"]["status"], "full_day")
        self.assertEqual(by_name4["Lakshmi"]["wage_earned"], 600.0)

        # Command 5: "Read Saturday total."
        c5 = self.client.post("/api/voice/command", json={"text": "Read Saturday total.", "date": today_str}).get_json()
        self.assertTrue(c5["ok"])
        self.assertEqual(c5["intent"], "payout_summary")
        wages_by_name = {w["worker_name"]: w for w in c5["payout"]["report"]["workers"]}
        # Demo seeded Raju (2100 + 350 = 2450) + today full day (700) = 3150; 0 advances -> 3150
        self.assertEqual(wages_by_name["Raju"]["net_payable"], 3150.0)
        # Demo seeded Lakshmi (3 full*600 + 1 half*300 = 2100) + today full day (600) - 200 advance = 2500
        self.assertEqual(wages_by_name["Lakshmi"]["net_payable"], 2500.0)

    # 15. Multi-site payout status, date validation, combo carry-over & duplicate advance guard
    def test_multisite_validation_combo_and_duplicate_advance_guard(self) -> None:
        today_str = date.today().isoformat()

        # Invalid ISO date must fail cleanly with 400
        bad_att = self.client.post("/api/attendance", json={"worker_id": 1, "status": "full_day", "attendance_date": "not-a-date"})
        self.assertEqual(bad_att.status_code, 400)
        bad_adv = self.client.post("/api/advances", json={"worker_id": 1, "amount": 200, "advance_date": "2026-99-99"})
        self.assertEqual(bad_adv.status_code, 400)

        # Multi-site payout status works for Site 2 worker
        site2 = self.client.post("/api/sites", json={"name": "Site Two"}).get_json()["site"]
        w2 = self.client.post(
            "/api/workers",
            json={"site_id": site2["id"], "full_name": "Vikram", "job_role": "Mason", "daily_wage": 1000},
        ).get_json()["worker"]
        self.client.post("/api/attendance", json={"worker_id": w2["id"], "status": "full_day", "attendance_date": today_str})
        p_res = self.client.post(
            "/api/wages/payout-status",
            json={"worker_id": w2["id"], "period_start": today_str, "period_end": today_str, "status": "paid"},
        )
        self.assertEqual(p_res.status_code, 200)
        self.assertEqual(p_res.get_json()["status"], "paid")

        # Same-worker combo command ("Raju full day and 300 advance") + shared status ("Kumar and Suresh half day")
        combo = self.client.post("/api/voice/command", json={"text": "Raju full day and 300 advance", "date": today_str}).get_json()
        self.assertTrue(combo["ok"])
        self.assertEqual(len(combo["results"]), 2)
        self.assertEqual(len(combo["extracted_entities"]), 2)

        shared = self.client.post("/api/voice/command", json={"text": "Kumar and Suresh half day", "date": today_str}).get_json()
        self.assertTrue(shared["ok"])
        self.assertEqual(len(shared["results"]), 2)

        # Duplicate identical advance by voice triggers confirmation before double-recording
        dup_adv = self.client.post("/api/voice/command", json={"text": "Raju 300 advance", "date": today_str, "confirmed": False}).get_json()
        self.assertFalse(dup_adv["ok"])
        self.assertTrue(dup_adv["needs_confirmation"])
        self.assertTrue(dup_adv["duplicate_advance"])

        # Confirming explicitly records the second ₹300 advance
        dup_adv_ok = self.client.post("/api/voice/command", json={"text": "Raju 300 advance", "date": today_str, "confirmed": True}).get_json()
        self.assertTrue(dup_adv_ok["ok"])

    # 16. Workforce analytics & AI Contractor Assistant (strictly DB-grounded)
    def test_workforce_analytics_and_contractor_assistant(self) -> None:
        today_str = date.today().isoformat()
        # Mark Kumar absent today (in addition to seeded absence) -> frequent absenteeism
        self.client.post("/api/voice/command", json={"text": "Kumar absent, Raju full day", "date": today_str})
        # Record large advance for Lakshmi to trigger high advance ratio
        self.client.post("/api/voice/command", json={"text": "Lakshmi 2000 advance", "date": today_str})

        analytics = self.client.get("/api/analytics").get_json()
        self.assertTrue(analytics["ok"])
        absentee_names = [a["worker_name"] for a in analytics["metrics"]["frequent_absentees"]]
        self.assertIn("Kumar", absentee_names)
        adv_alert_names = [a["worker_name"] for a in analytics["metrics"]["unusual_advances"]]
        self.assertIn("Lakshmi", adv_alert_names)
        self.assertEqual(analytics["metrics"]["duplicate_conflicts"], 0)

        # Contractor Assistant queries via /api/assistant/ask and voice command
        q1 = self.client.post("/api/assistant/ask", json={"question": "Who is absent today?", "date": today_str}).get_json()
        self.assertTrue(q1["ok"])
        self.assertIn("Kumar", q1["answer"])

        q2 = self.client.post("/api/assistant/ask", json={"question": "What is today's total wage?", "date": today_str}).get_json()
        self.assertTrue(q2["ok"])
        self.assertIn("₹700", q2["answer"])

        q3 = self.client.post("/api/assistant/ask", json={"question": "How much advance did Lakshmi receive?"}).get_json()
        self.assertTrue(q3["ok"])
        self.assertIn("₹2,200", q3["answer"])

        q4 = self.client.post("/api/assistant/ask", json={"question": "What is the total weekly contractor payment?"}).get_json()
        self.assertTrue(q4["ok"])
        self.assertIn("net payable", q4["answer"])

        q5 = self.client.post("/api/voice/command", json={"text": "Which workers have frequent absences?"}).get_json()
        self.assertTrue(q5["ok"])
        self.assertEqual(q5["intent"], "assistant_query")
        self.assertIn("Kumar", q5["message"])

    # 17. Database persistence across application restarts
    def test_database_persistence_across_restart(self) -> None:
        today_str = date.today().isoformat()
        self.client.post("/api/workers", json={"full_name": "Deepak", "job_role": "Welder", "daily_wage": 1100})
        self.client.post("/api/voice/command", json={"text": "Deepak full day, Deepak 400 advance", "date": today_str})

        # Simulate app restart against the same SQLite file
        restarted_app = create_app(db_path=self.db_path, seed_demo=True)
        restarted_client = restarted_app.test_client()
        restarted_client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})

        workers = restarted_client.get("/api/workers?search=Deepak").get_json()["workers"]
        self.assertEqual(len(workers), 1)
        self.assertEqual(workers[0]["daily_wage"], 1100.0)

        wages = restarted_client.get("/api/wages/weekly").get_json()
        deepak = [w for w in wages["workers"] if w["worker_name"] == "Deepak"][0]
        self.assertEqual(deepak["gross_earnings"], 1100.0)
        self.assertEqual(deepak["total_advances"], 400.0)
        self.assertEqual(deepak["net_payable"], 700.0)

    # 18. English natural command: "Ramesh absent today."
    def test_english_absent_today_command(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Ramesh absent today.", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        rec = res["results"][0]["record"]
        self.assertEqual(rec["worker_name"], "Ramesh")
        self.assertEqual(rec["status"], "absent")
        self.assertEqual(rec["wage_earned"], 0.0)
        self.assertEqual(rec["attendance_date"], today_str)

    # 19. English natural command: "Read today's attendance."
    def test_english_read_todays_attendance(self) -> None:
        today_str = date.today().isoformat()
        execute_command("Raju full day, Lakshmi half day.", target_date=today_str, db_path=self.db_path)
        res = self.client.post("/api/voice/command", json={"text": "Read today's attendance.", "date": today_str}).get_json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["intent"], "attendance_summary")
        self.assertIn("2 present", res["spoken_response"])

    # 20. English natural command: "How much should I pay Raju this week?"
    def test_english_how_much_pay_raju_this_week(self) -> None:
        res = self.client.post("/api/voice/command", json={"text": "How much should I pay Raju this week?"}).get_json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["intent"], "assistant_query")
        self.assertIn("Raju", res["message"])
        self.assertIn("2,450", res["message"])

    # 21. English conversational phrasing & date extraction ("yesterday")
    def test_english_conversational_and_yesterday_date(self) -> None:
        # Use a clean future/new worker so yesterday isn't blocked by demo seed
        create_worker({"full_name": "Balaji", "job_role": "Helper", "daily_wage": 650}, db_path=self.db_path)
        res = execute_command("Mark Balaji present yesterday", db_path=self.db_path)
        self.assertTrue(res["ok"])
        expected_yest = (date.today() - timedelta(days=1)).isoformat()
        self.assertEqual(res["results"][0]["record"]["attendance_date"], expected_yest)
        self.assertEqual(res["results"][0]["record"]["status"], "full_day")

    # 22. Voice feedback wording for single full-day attendance
    def test_voice_feedback_single_full_day_confirmation(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Raju full day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertIn("Raju's full-day attendance has been recorded successfully", res["spoken_response"])

    # 23. Hindi conversational advance: "Raju ko 500 rupaye advance do."
    def test_hindi_conversational_advance_command(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Raju ko 500 rupaye advance do.", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["results"][0]["record"]["worker_name"], "Raju")
        self.assertEqual(res["results"][0]["record"]["amount"], 500.0)
        self.assertEqual(res["nlp_pipeline"]["detected_language"]["code"], "hi-IN")

    # 24. Hindi conversational attendance & chutti
    def test_hindi_attendance_and_chutti(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Kumar chutti, Suresh hazir", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        by_name = {r["record"]["worker_name"]: r["record"] for r in res["results"]}
        self.assertEqual(by_name["Kumar"]["status"], "absent")
        self.assertEqual(by_name["Suresh"]["status"], "full_day")

    # 25. Tamil conversational command: "Lakshmi ku inniku half day podu."
    def test_tamil_conversational_half_day_command(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Lakshmi ku inniku half day podu.", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        rec = res["results"][0]["record"]
        self.assertEqual(rec["worker_name"], "Lakshmi")
        self.assertEqual(rec["status"], "half_day")
        self.assertEqual(rec["wage_earned"], 300.0)
        self.assertEqual(res["nlp_pipeline"]["detected_language"]["code"], "ta-IN")

    # 26. Tamil absent & regional advance number word
    def test_tamil_absent_and_number_word_advance(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Kumar varala, Raju munnooru advance podu", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["results"][0]["record"]["status"], "absent")
        self.assertEqual(res["results"][1]["record"]["amount"], 300.0)

    # 27. Kannada conversational attendance & advance
    def test_kannada_conversational_attendance_and_advance(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command(
            "Raju poorthi dina, Lakshmi ardha dina, Kumar raje, Suresh 500 advance haaku",
            target_date=today_str,
            db_path=self.db_path,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["results"]), 4)
        self.assertEqual(res["nlp_pipeline"]["detected_language"]["code"], "kn-IN")

    # 28. Kannada regional number words for advance
    def test_kannada_number_word_advance(self) -> None:
        today_str = date.today().isoformat()
        res = execute_command("Ramesh mooru nooru advance kodu", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["results"][0]["record"]["amount"], 300.0)

    # 29. Language detection across all 4 languages
    def test_language_detection_accuracy(self) -> None:
        self.assertEqual(detect_language("Raju full day")["code"], "en-IN")
        self.assertEqual(detect_language("Lakshmi ku inniku half day podu")["code"], "ta-IN")
        self.assertEqual(detect_language("ராஜு முழு நாள்")["code"], "ta-IN")
        self.assertEqual(detect_language("Raju ko 500 rupaye advance do")["code"], "hi-IN")
        self.assertEqual(detect_language("राजू पूरा दिन")["code"], "hi-IN")
        self.assertEqual(detect_language("Raju poorthi dina haaku")["code"], "kn-IN")
        self.assertEqual(detect_language("ರಾಜು ಪೂರ್ತಿ ದಿನ")["code"], "kn-IN")

    # 30. Invalid commands (empty, zero advance, negative advance, unknown worker)
    def test_invalid_commands_and_unknown_worker(self) -> None:
        today_str = date.today().isoformat()
        self.assertFalse(execute_command("", db_path=self.db_path)["ok"])
        self.assertFalse(execute_command("Raju 0 advance", target_date=today_str, db_path=self.db_path)["ok"])
        self.assertFalse(execute_command("Raju -500 advance", target_date=today_str, db_path=self.db_path)["ok"])

        unknown_att = execute_command("Zack full day", target_date=today_str, db_path=self.db_path)
        self.assertFalse(unknown_att["ok"])
        unknown_adv = execute_command("Zack 500 advance", target_date=today_str, db_path=self.db_path)
        self.assertFalse(unknown_adv["ok"])
        self.assertEqual(get_attendance_for_date(attendance_date=today_str, db_path=self.db_path)["summary"]["logged_count"], 0)

    # 31. Human-in-the-Loop approval gate (never save until confirmed=True)
    def test_human_in_the_loop_approval_gate(self) -> None:
        today_str = date.today().isoformat()
        pending = self.client.post(
            "/api/voice/command",
            json={
                "text": "Raju ko 500 rupaye advance do.",
                "date": today_str,
                "require_approval": True,
                "confirmed": False,
            },
        ).get_json()
        self.assertFalse(pending["ok"])
        self.assertTrue(pending["needs_confirmation"])
        self.assertTrue(pending["approval_required"])
        self.assertEqual(pending["nlp_pipeline"]["validation"]["status"], "valid")
        self.assertEqual(pending["extracted_entities"][0]["worker"], "Raju")
        self.assertEqual(pending["extracted_entities"][0]["amount"], 500.0)

        # Verify zero DB advance saved prior to approval
        adv_before = list_advances(db_path=self.db_path)["transactions"]
        self.assertEqual([a for a in adv_before if a["advance_date"] == today_str], [])

        # Confirm approval -> now saves to SQLite
        approved = self.client.post(
            "/api/voice/command",
            json={
                "text": "Raju ko 500 rupaye advance do.",
                "date": today_str,
                "require_approval": True,
                "confirmed": True,
            },
        ).get_json()
        self.assertTrue(approved["ok"])
        adv_after = list_advances(db_path=self.db_path)["transactions"]
        today_adv = [a for a in adv_after if a["advance_date"] == today_str]
        self.assertEqual(len(today_adv), 1)
        self.assertEqual(today_adv[0]["amount"], 500.0)

    # 32. Regional pronunciation variants & dry-run /api/voice/parse pipeline
    def test_pronunciation_variants_and_parse_endpoint(self) -> None:
        today_str = date.today().isoformat()
        # "Laxmi" phonetic variant -> Lakshmi
        res = execute_command("Laxmi half day", target_date=today_str, db_path=self.db_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["results"][0]["record"]["worker_name"], "Lakshmi")

        # Dry-run parse endpoint extracts full NLP pipeline without DB mutation
        parsed = self.client.post("/api/voice/parse", json={"text": "Raju ko 500 rupaye advance do.", "date": today_str}).get_json()
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["nlp_pipeline"]["detected_language"]["code"], "hi-IN")
        self.assertEqual(parsed["nlp_pipeline"]["entities"][0]["worker"], "Raju")
        self.assertEqual(parsed["nlp_pipeline"]["entities"][0]["amount"], 500.0)
        self.assertEqual(parsed["nlp_pipeline"]["validation"]["status"], "valid")


if __name__ == "__main__":
    unittest.main()
