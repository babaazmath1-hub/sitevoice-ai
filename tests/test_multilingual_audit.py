"""Comprehensive multilingual parser & language configuration tests across EN, TE, HI, TA, and KN."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date

from app import create_app
from command_parser import parse_command
from database import BASE_DIR, get_db, get_default_site_id, init_db
from worker_service import create_worker


class MultilingualAuditTestCase(unittest.TestCase):
    """Test real colloquial transcripts and configuration across all 5 configured Indian languages."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_multilingual.db")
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
        self.lakshmi = create_worker(
            {"full_name": "Lakshmi", "job_role": "Helper", "daily_wage": 600, "site_id": self.site_id},
            db_path=self.db_path,
        )
        self.ramesh = create_worker(
            {"full_name": "Ramesh", "job_role": "Painter", "daily_wage": 650, "site_id": self.site_id},
            db_path=self.db_path,
        )
        self.kumar = create_worker(
            {"full_name": "Kumar", "job_role": "Helper", "daily_wage": 600, "site_id": self.site_id},
            db_path=self.db_path,
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_01_speech_recognition_language_selectors_and_wiring(self) -> None:
        """All 5 BCP-47 tags are wired from UI selectors directly to SpeechRecognition.lang."""
        html = self.client.get("/").data.decode("utf-8")
        for code in ("en-IN", "ta-IN", "hi-IN", "kn-IN", "te-IN"):
            self.assertEqual(html.count(f'value="{code}"'), 2, f"Missing selector option for {code}")

        with open(os.path.join(BASE_DIR, "static", "js", "voice.js"), encoding="utf-8") as fh:
            voice_js = fh.read()
        self.assertIn("recognition.lang = lang;", voice_js)
        self.assertIn("if (activeRecognition !== recognition) return;", voice_js)

        with open(os.path.join(BASE_DIR, "static", "js", "app.js"), encoding="utf-8") as fh:
            app_js = fh.read()
        self.assertIn("lang: state.language", app_js)
        self.assertIn('const SUPPORTED_LANGUAGES = ["en-IN", "ta-IN", "hi-IN", "kn-IN", "te-IN"];', app_js)

    def test_02_hindi_colloquial_loanwords_and_execution(self) -> None:
        """Hindi spoken variants, Devanagari English loanwords, and currency spellings parse & save accurately."""
        cases = [
            ("राजू आज आया है", "Raju", "full_day"),
            ("कुमार नही आया", "Kumar", "absent"),
            ("रमेश ने आधा दिन काम किया", "Ramesh", "half_day"),
            ("लक्ष्मी हाफ डे", "Lakshmi", "half_day"),
        ]
        for text, expected_worker, expected_status in cases:
            parsed = parse_command(text, site_id=self.site_id, language="hi-IN", db_path=self.db_path)
            self.assertEqual(parsed["detected_language"]["code"], "hi-IN")
            self.assertEqual(parsed["extracted_entities"][0]["worker"], expected_worker, f"Failed for: {text}")
            self.assertEqual(parsed["extracted_entities"][0]["status_code"], expected_status, f"Failed for: {text}")

        # Advance with Chrome STT spelling ('रुपए' & 'अडवांस')
        adv_res = self.client.post(
            "/api/voice/command",
            json={"text": "राजू को 500 रुपए अडवांस", "site_id": self.site_id, "language": "hi-IN", "date": self.today},
        ).get_json()
        self.assertTrue(adv_res["ok"], f"Hindi advance failed: {adv_res}")
        self.assertAlmostEqual(adv_res["results"][0]["record"]["amount"], 500.0)

        # Unclear Hindi phrase without attendance/advance meaning must fail without saving
        bad = self.client.post(
            "/api/voice/command",
            json={"text": "राजू आज बाजार गया है", "site_id": self.site_id, "language": "hi-IN", "date": self.today},
        ).get_json()
        self.assertFalse(bad["ok"])

    def test_03_tamil_colloquial_loanwords_and_execution(self) -> None:
        """Tamil colloquial verbs, time markers, and Tamil-script loanwords parse & save accurately."""
        cases = [
            ("ராஜூ இன்று வந்தார்", "Raju", "full_day"),
            ("குமார் வேலைக்கு வரல", "Kumar", "absent"),
            ("ரமேஷ் அரை நாள் வேலை செய்தான்", "Ramesh", "half_day"),
            ("லக்ஷ்மி ஹாஃப் டே", "Lakshmi", "half_day"),
        ]
        for text, expected_worker, expected_status in cases:
            parsed = parse_command(text, site_id=self.site_id, language="ta-IN", db_path=self.db_path)
            self.assertEqual(parsed["detected_language"]["code"], "ta-IN")
            self.assertEqual(parsed["extracted_entities"][0]["worker"], expected_worker, f"Failed for: {text}")
            self.assertEqual(parsed["extracted_entities"][0]["status_code"], expected_status, f"Failed for: {text}")

        # Execute colloquial Tamil attendance via API
        exec_res = self.client.post(
            "/api/voice/command",
            json={"text": "ராஜு இன்னைக்கு வந்துட்டார்", "site_id": self.site_id, "language": "ta-IN", "date": self.today},
        ).get_json()
        self.assertTrue(exec_res["ok"], f"Tamil command failed: {exec_res}")
        self.assertEqual(exec_res["results"][0]["record"]["status"], "full_day")

        # Unclear Tamil phrase without attendance meaning must fail
        bad = self.client.post(
            "/api/voice/command",
            json={"text": "ராஜு வீட்டுக்கு போனான்", "site_id": self.site_id, "language": "ta-IN", "date": self.today},
        ).get_json()
        self.assertFalse(bad["ok"])

    def test_04_kannada_colloquial_and_romanized_and_execution(self) -> None:
        """Kannada script, romanized forms ('bandiddane', 'baralilla'), and loanwords parse accurately."""
        cases = [
            ("ರಾಜು ಇವತ್ತು ಬಂದಿದ್ದಾನೆ", "Raju", "full_day"),
            ("ಕುಮಾರ್ ಬರಲಿಲ್ಲ", "Kumar", "absent"),
            ("ರಮೇಶ ಅರ್ಧ ದಿನ ಕೆಲಸ", "Ramesh", "half_day"),
            ("ಲಕ್ಷ್ಮೀ ಹಾಫ್ ಡೇ", "Lakshmi", "half_day"),
            ("Raju ivattu bandiddane", "Raju", "full_day"),
            ("Kumar baralilla", "Kumar", "absent"),
        ]
        for text, expected_worker, expected_status in cases:
            parsed = parse_command(text, site_id=self.site_id, language="kn-IN", db_path=self.db_path)
            self.assertEqual(parsed["detected_language"]["code"], "kn-IN")
            self.assertEqual(parsed["extracted_entities"][0]["worker"], expected_worker, f"Failed for: {text}")
            self.assertEqual(parsed["extracted_entities"][0]["status_code"], expected_status, f"Failed for: {text}")

        # Execute Kannada command via API
        exec_res = self.client.post(
            "/api/voice/command",
            json={"text": "ರಾಜು ಇವತ್ತು ಬಂದಿದ್ದಾನೆ", "site_id": self.site_id, "language": "kn-IN", "date": self.today},
        ).get_json()
        self.assertTrue(exec_res["ok"], f"Kannada command failed: {exec_res}")
        self.assertEqual(exec_res["results"][0]["record"]["status"], "full_day")

        # Unclear Kannada sentence rejected
        bad = self.client.post(
            "/api/voice/command",
            json={"text": "ರಾಜು ಮನೆಗೆ ಹೋದ", "site_id": self.site_id, "language": "kn-IN", "date": self.today},
        ).get_json()
        self.assertFalse(bad["ok"])

    def test_05_english_and_telugu_preserved(self) -> None:
        """Working English (immediate) and Telugu (confirmation-gated) behavior remain intact."""
        en_res = self.client.post(
            "/api/voice/command",
            json={"text": "Raju full day", "site_id": self.site_id, "language": "en-IN", "date": self.today},
        ).get_json()
        self.assertTrue(en_res["ok"])
        self.assertEqual(en_res["results"][0]["record"]["status"], "full_day")

        te_preview = self.client.post(
            "/api/voice/command",
            json={"text": "రమేష్ ఈరోజు సగం రోజు పని చేశాడు", "site_id": self.site_id, "language": "te-IN", "date": self.today},
        ).get_json()
        self.assertTrue(te_preview["needs_confirmation"])
        self.assertEqual(te_preview["extracted_entities"][0]["status_code"], "half_day")


if __name__ == "__main__":
    unittest.main()
