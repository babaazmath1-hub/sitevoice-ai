"""Tests for Telugu (te-IN) language UI config, SpeechRecognition wiring, parsing, and confirmation flow."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date

from app import create_app
from command_parser import detect_language, execute_command, parse_command
from database import BASE_DIR, get_db, get_default_site_id, init_db
from worker_service import create_worker


class TeluguVoiceTestCase(unittest.TestCase):
    """Verify Telugu script/romanized command parsing, UI language config, and human confirmation gates."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_telugu.db")
        init_db(seed_demo=False, db_path=self.db_path)
        self.app = create_app(db_path=self.db_path, seed_demo=False)
        self.client = self.app.test_client()
        self.client.post("/api/auth/login", json={"username": "admin", "password": os.environ.get("SITEVOICE_ADMIN_PASSWORD", "Admin@1234")})
        self.today = date.today().isoformat()

        with get_db(self.db_path) as conn:
            self.site_id = get_default_site_id(conn)

        self.raju = create_worker(
            {"full_name": "Raju", "job_role": "Mason", "daily_wage": 700, "site_id": self.site_id},
            db_path=self.db_path,
        )
        self.ramesh = create_worker(
            {"full_name": "Ramesh", "job_role": "Painter", "daily_wage": 650, "site_id": self.site_id},
            db_path=self.db_path,
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_01_ui_language_selector_and_speech_config(self) -> None:
        """All 5 Indian languages including Telugu (te-IN) exist in UI and SpeechRecognition sets exact lang."""
        html = self.client.get("/").data.decode("utf-8")
        for code in ("en-IN", "ta-IN", "hi-IN", "kn-IN", "te-IN"):
            self.assertIn(f'value="{code}"', html)
        self.assertIn("తెలుగు / Telugu (te-IN)", html)

        with open(os.path.join(BASE_DIR, "static", "js", "voice.js"), encoding="utf-8") as fh:
            voice_js = fh.read()
        self.assertIn("recognition.lang = lang;", voice_js)
        self.assertNotIn('if (lang === "te-IN") lang = "en-IN"', voice_js)

        with open(os.path.join(BASE_DIR, "static", "js", "app.js"), encoding="utf-8") as fh:
            app_js = fh.read()
        self.assertIn('state.language === "te-IN"', app_js)

    def test_02_telugu_script_present_absent_and_half_day_parsing(self) -> None:
        """All 3 Telugu-script attendance phrases parse to exact worker, status, date, and te-IN."""
        cases = [
            ("రాజు ఈరోజు వచ్చాడు", "Raju", "full_day", "Full Day"),
            ("రాజు ఈరోజు రాలేదు", "Raju", "absent", "Absent"),
            ("రమేష్ ఈరోజు సగం రోజు పని చేశాడు", "Ramesh", "half_day", "Half Day"),
        ]
        for phrase, expected_worker, expected_code, expected_label in cases:
            parsed = parse_command(phrase, site_id=self.site_id, language="te-IN", db_path=self.db_path)
            self.assertEqual(parsed["detected_language"]["code"], "te-IN")
            self.assertEqual(parsed["detected_language"]["script"], "Telugu")
            self.assertEqual(parsed["intent"], "transaction_batch")
            self.assertEqual(len(parsed["extracted_entities"]), 1)
            ent = parsed["extracted_entities"][0]
            self.assertEqual(ent["worker"], expected_worker)
            self.assertEqual(ent["status_code"], expected_code)
            self.assertEqual(ent["status"], expected_label)
            self.assertEqual(ent["date"], self.today)

    def test_03_romanized_telugu_supported_and_uncertain_rejected(self) -> None:
        """Clear romanized Telugu phrases parse; vague/uncertain romanized phrases are rejected."""
        valid_cases = [
            ("Raju eroju vachadu", "Raju", "full_day"),
            ("Raju eroju raledu", "Raju", "absent"),
            ("Ramesh eroju sagam roju pani chesadu", "Ramesh", "half_day"),
        ]
        for phrase, worker_name, expected_code in valid_cases:
            parsed = parse_command(phrase, site_id=self.site_id, language="te-IN", db_path=self.db_path)
            self.assertEqual(parsed["detected_language"]["code"], "te-IN")
            self.assertEqual(parsed["extracted_entities"][0]["worker"], worker_name)
            self.assertEqual(parsed["extracted_entities"][0]["status_code"], expected_code)

        # Vague/uncertain romanized Telugu phrases MUST NOT be guessed as present/absent/half-day
        uncertain_phrases = [
            "Raju eroju pani chesadu",
            "Raju eroju intiki velladu",
            "Ramesh pani madhyalo aapesadu",
            "Raju naku teliyadu",
        ]
        for phrase in uncertain_phrases:
            res = self.client.post(
                "/api/voice/command",
                json={"text": phrase, "site_id": self.site_id, "language": "te-IN", "confirmed": True},
            ).get_json()
            self.assertFalse(res["ok"], f"Uncertain phrase should not succeed: {phrase}")

        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

    def test_04_unknown_telugu_commands_and_unknown_worker_rejected(self) -> None:
        """Unknown Telugu chatter and unregistered Telugu worker names write 0 DB rows."""
        noise = self.client.post(
            "/api/voice/command",
            json={"text": "ఈరోజు వాతావరణం చాలా బాగుంది", "site_id": self.site_id, "language": "te-IN"},
        ).get_json()
        self.assertFalse(noise["ok"])
        self.assertEqual(noise["intent"], "ignored")

        unknown_worker = self.client.post(
            "/api/voice/command",
            json={"text": "రామయ్య ఈరోజు వచ్చాడు", "site_id": self.site_id, "language": "te-IN", "confirmed": True},
        ).get_json()
        self.assertFalse(unknown_worker["ok"])

        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

    def test_05_ambiguous_worker_name_in_telugu_asks_clarification(self) -> None:
        """Two workers named Raju with 'రాజు ఈరోజు వచ్చాడు' triggers role clarification instead of saving."""
        create_worker(
            {"full_name": "Raju", "job_role": "Helper", "daily_wage": 550, "site_id": self.site_id},
            db_path=self.db_path,
        )
        res = self.client.post(
            "/api/voice/command",
            json={"text": "రాజు ఈరోజు వచ్చాడు", "site_id": self.site_id, "language": "te-IN"},
        ).get_json()
        self.assertTrue(res["needs_clarification"])
        self.assertEqual(len(res["clarifications"][0]["candidates"]), 2)
        roles = {c["job_role"] for c in res["clarifications"][0]["candidates"]}
        self.assertEqual(roles, {"Mason", "Helper"})

        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

    def test_06_human_confirmation_required_before_saving_telugu(self) -> None:
        """Telugu command displays parsed worker+status and awaits confirmation before writing SQLite."""
        # Step 1: Unconfirmed command MUST pause for confirmation and save 0 rows
        preview = self.client.post(
            "/api/voice/command",
            json={"text": "రమేష్ ఈరోజు సగం రోజు పని చేశాడు", "site_id": self.site_id, "language": "te-IN", "date": self.today},
        ).get_json()
        self.assertFalse(preview["ok"])
        self.assertTrue(preview["needs_confirmation"])
        self.assertTrue(preview["approval_required"])
        self.assertEqual(preview["extracted_entities"][0]["worker"], "Ramesh")
        self.assertEqual(preview["extracted_entities"][0]["status_code"], "half_day")

        with get_db(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 0)

        # Step 2: Confirm & save -> commits exact half-day record to SQLite
        saved = self.client.post(
            "/api/voice/command",
            json={
                "text": "రమేష్ ఈరోజు సగం రోజు పని చేశాడు",
                "site_id": self.site_id,
                "language": "te-IN",
                "date": self.today,
                "confirmed": True,
            },
        ).get_json()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["results"][0]["record"]["status"], "half_day")
        self.assertAlmostEqual(saved["results"][0]["record"]["wage_earned"], 325.0)

        with get_db(self.db_path) as conn:
            row = conn.execute("SELECT status, wage_earned_paise FROM attendance WHERE worker_id = ?", (self.ramesh["id"],)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "half_day")
            self.assertEqual(row["wage_earned_paise"], 32500)


if __name__ == "__main__":
    unittest.main()
