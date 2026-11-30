"""Deterministic multilingual voice & text command parser for SITEVOICE AI."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Optional

from advance_service import DuplicateAdvanceWarning, record_advance
from attendance_service import (
    STATUS_LABELS,
    DuplicateAttendanceError,
    cancel_last_entry,
    get_today_summary_speech,
    record_attendance,
)
from database import format_inr, get_db, get_default_site_id, log_activity, validate_iso_date
from wage_calculator import generate_payout_speech
from worker_service import list_workers, resolve_worker_matches

# Phrase-level multilingual script replacements (Devanagari, Tamil, Kannada -> normalized Latin)
MULTILINGUAL_PHRASE_MAP: list[tuple[str, str]] = [
    # Hindi (Devanagari — negative/multi-word phrases before positive verbs)
    ("पूरा दिन काम किया", " full day "),
    ("पूरा दिन", " full day "),
    ("पुरा दिन", " full day "),
    ("फुल डे", " full day "),
    ("आधा दिन काम किया", " half day "),
    ("आधा दिन", " half day "),
    ("हाफ डे", " half day "),
    ("गैर हाजिर", " absent "),
    ("गैर हाज़िर", " absent "),
    ("नहीं आया है", " absent "),
    ("नहीं आया", " absent "),
    ("नही आया", " absent "),
    ("नहीं आए", " absent "),
    ("नहीं आई", " absent "),
    ("नही आई", " absent "),
    ("छुट्टी पर है", " absent "),
    ("छुट्टी", " absent "),
    ("अनुपस्थित", " absent "),
    ("एब्सेंट", " absent "),
    ("अब्सेन्ट", " absent "),
    ("लीव", " absent "),
    ("काम पर आया है", " full day "),
    ("काम पर आया", " full day "),
    ("आया है", " full day "),
    ("आए हैं", " full day "),
    ("आई है", " full day "),
    ("आया", " full day "),
    ("आए", " full day "),
    ("आई", " full day "),
    ("हाज़िर", " full day "),
    ("हाजिर", " full day "),
    ("उपस्थित", " full day "),
    ("प्रेजेंट", " full day "),
    ("प्रजेंट", " full day "),
    ("एडवान्स", " advance "),
    ("एडवांस", " advance "),
    ("अडवांस", " advance "),
    ("अग्रिम", " advance "),
    ("उधार", " advance "),
    ("रुपये", " rupees "),
    ("रुपए", " rupees "),
    ("रुपया", " rupees "),
    ("आज", " today "),
    ("कल", " yesterday "),
    ("और", " , "),
    ("रद्द", " cancel "),
    ("कैंसिल", " cancel "),
    ("सारांश", " summary "),
    ("शनिवार", " saturday "),
    ("कुल", " total "),
    ("सौ", " sau "),
    ("हज़ार", " hazaar "),
    ("हजार", " hazaar "),
    ("एक", " ek "),
    ("दो", " do "),
    ("तीन", " teen "),
    ("चार", " char "),
    ("पाँच", " paanch "),
    ("पांच", " paanch "),
    ("दस", " das "),
    ("बीस", " bees "),
    ("तीस", " tees "),
    ("चालीस", " chalis "),
    ("पचास", " pachas "),
    ("राजू", " raju "),
    ("राजु", " raju "),
    ("लक्ष्मी", " lakshmi "),
    ("लक्षमी", " lakshmi "),
    ("रमेश", " ramesh "),
    ("कुमार", " kumar "),
    ("सुरेश", " suresh "),
    ("मिस्त्री", " mason "),
    ("हेल्पर", " helper "),
    ("पेंटर", " painter "),
    ("इलेक्ट्रीशियन", " electrician "),
    # Tamil script (negative/multi-word phrases before positive verbs)
    ("முழு நாள் வேலை", " full day "),
    ("முழு நாள்", " full day "),
    ("முழுநாள்", " full day "),
    ("ஃபுல் டே", " full day "),
    ("புல் டே", " full day "),
    ("அரை நாள் வேலை செய்தார்", " half day "),
    ("அரை நாள் வேலை செய்தான்", " half day "),
    ("அரை நாள் வேலை", " half day "),
    ("அரை நாள்", " half day "),
    ("அரைநாள்", " half day "),
    ("ஹாஃப் டே", " half day "),
    ("ஆஃப் டே", " half day "),
    ("ஹாப் டே", " half day "),
    ("வேலைக்கு வரவில்லை", " absent "),
    ("வேலைக்கு வரல", " absent "),
    ("வரவில்லை", " absent "),
    ("வரலை", " absent "),
    ("வரல", " absent "),
    ("விடுமுறை", " absent "),
    ("லீவு", " absent "),
    ("லீவ்", " absent "),
    ("ஆப்சென்ட்", " absent "),
    ("அப்சென்ட்", " absent "),
    ("வேலைக்கு வந்தார்", " full day "),
    ("வேலைக்கு வந்தான்", " full day "),
    ("வந்தார்கள்", " full day "),
    ("வந்தாரு", " full day "),
    ("வந்தார்", " full day "),
    ("வந்தான்", " full day "),
    ("வந்தாள்", " full day "),
    ("வந்தாச்சு", " full day "),
    ("வந்துட்டார்", " full day "),
    ("வந்துட்டாரு", " full day "),
    ("வந்துட்டான்", " full day "),
    ("வந்துவிட்டார்", " full day "),
    ("வந்துவிட்டான்", " full day "),
    ("வந்துள்ளார்", " full day "),
    ("பிரசென்ட்", " full day "),
    ("பிரசன்ட்", " full day "),
    ("இன்னைக்கு", " today "),
    ("இன்று", " today "),
    ("நேற்று", " yesterday "),
    ("நேத்து", " yesterday "),
    ("அட்வான்ஸ்", " advance "),
    ("அட்வான்சு", " advance "),
    ("முன்பணம்", " advance "),
    ("ரூபாய்", " rupees "),
    ("ரூபா", " rupees "),
    ("மற்றும்", " , "),
    ("முன்னூறு", " munnooru "),
    ("ஐநூறு", " ainooru "),
    ("நூறு", " nooru "),
    ("ஆயிரம்", " aayiram "),
    ("ராஜூ", " raju "),
    ("ராஜு", " raju "),
    ("லக்ஷ்மி", " lakshmi "),
    ("லட்சுமி", " lakshmi "),
    ("ரமேஷ்", " ramesh "),
    ("குமார்", " kumar "),
    ("சுரேஷ்", " suresh "),
    # Kannada script (negative/multi-word phrases before positive verbs)
    ("ಪೂರ್ತಿ ದಿನ ಕೆಲಸ", " full day "),
    ("ಪೂರ್ತಿ ದಿನ", " full day "),
    ("ಪೂರ್ಣ ದಿನ", " full day "),
    ("ಫುಲ್ ಡೇ", " full day "),
    ("ಅರ್ಧ ದಿನ ಕೆಲಸ ಮಾಡಿದ್ದಾನೆ", " half day "),
    ("ಅರ್ಧ ದಿನ ಕೆಲಸ", " half day "),
    ("ಅರ್ಧ ದಿನ", " half day "),
    ("ಹಾಫ್ ಡೇ", " half day "),
    ("ಆಫ್ ಡೇ", " half day "),
    ("ಕೆಲಸಕ್ಕೆ ಬಂದಿಲ್ಲ", " absent "),
    ("ಬಂದಿಲ್ಲ", " absent "),
    ("ಬರಲಿಲ್ಲ", " absent "),
    ("ರಜೆ", " absent "),
    ("ರಜಾ", " absent "),
    ("ಲೀವ್", " absent "),
    ("ಆಬ್ಸೆಂಟ್", " absent "),
    ("ಕೆಲಸಕ್ಕೆ ಬಂದಿದ್ದಾರೆ", " full day "),
    ("ಕೆಲಸಕ್ಕೆ ಬಂದಿದ್ದಾನೆ", " full day "),
    ("ಬಂದಿದ್ದಾರೆ", " full day "),
    ("ಬಂದಿದ್ದಾನೆ", " full day "),
    ("ಬಂದಿದ್ದಾಳೆ", " full day "),
    ("ಬಂದರು", " full day "),
    ("ಬಂದ್ರು", " full day "),
    ("ಪ್ರೆಸೆಂಟ್", " full day "),
    ("ಹಾಜರ್", " full day "),
    ("ಇವತ್ತು", " today "),
    ("ನಿನ್ನೆ", " yesterday "),
    ("ಅಡ್ವಾನ್ಸ್", " advance "),
    ("ಮುಂಗಡ", " advance "),
    ("ರೂಪಾಯಿ", " rupees "),
    ("ಮತ್ತು", " , "),
    ("ಮುನ್ನೂರು", " munnooru "),
    ("ಐನೂರು", " ainooru "),
    ("ನೂರು", " nooru "),
    ("ಸಾವಿರ", " saavira "),
    ("ರಾಜೂ", " raju "),
    ("ರಾಜು", " raju "),
    ("ಲಕ್ಷ್ಮೀ", " lakshmi "),
    ("ಲಕ್ಷ್ಮಿ", " lakshmi "),
    ("ರಮೇಶ್", " ramesh "),
    ("ರಮೇಶ", " ramesh "),
    ("ಕುಮಾರ್", " kumar "),
    ("ಸುರೇಶ್", " suresh "),
    # Telugu script (longest phrases first)
    ("పూర్తి రోజు పని చేశారు", " full day "),
    ("పూర్తి రోజు పని చేశాడు", " full day "),
    ("పూర్తి రోజు పని చేసింది", " full day "),
    ("పూర్తి రోజు", " full day "),
    ("నిండు రోజు", " full day "),
    ("సగం రోజు పని చేశారు", " half day "),
    ("సగం రోజు పని చేశాడు", " half day "),
    ("సగం రోజు పని చేసింది", " half day "),
    ("సగం రోజు", " half day "),
    ("అర రోజు", " half day "),
    ("పనికి రాలేదు", " absent "),
    ("హాజరు కాలేదు", " absent "),
    ("రాలేదు", " absent "),
    ("సెలవు", " absent "),
    ("పనికి వచ్చారు", " full day "),
    ("పనికి వచ్చాడు", " full day "),
    ("పనికి వచ్చింది", " full day "),
    ("వచ్చారు", " full day "),
    ("వచ్చాడు", " full day "),
    ("వచ్చింది", " full day "),
    ("హాజరు", " full day "),
    ("ఈరోజు", " today "),
    ("ఈ రోజు", " today "),
    ("నిన్న", " yesterday "),
    ("మరియు", " , "),
    ("అడ్వాన్స్", " advance "),
    ("అడ్వాన్సు", " advance "),
    ("ముందస్తు", " advance "),
    ("రూపాయలు", " rupees "),
    ("రూపాయి", " rupees "),
    ("ఐదు వందలు", " ainooru "),
    ("మూడు వందలు", " munnooru "),
    ("వందలు", " nooru "),
    ("వంద", " nooru "),
    ("నూరు", " nooru "),
    ("వేయి", " thousand "),
    ("వెయ్యి", " thousand "),
    ("రాజు", " raju "),
    ("లక్ష్మి", " lakshmi "),
    ("లక్ష్మీ", " lakshmi "),
    ("రమేష్", " ramesh "),
    ("కుమార్", " kumar "),
    ("సురేష్", " suresh "),
    ("మేస్త్రి", " mason "),
    ("మేసన్", " mason "),
    ("హెల్పర్", " helper "),
    ("పెయింటర్", " painter "),
    ("ఎలక్ట్రీషియన్", " electrician "),
]

# Multilingual number word dictionaries (English, Hindi, Tamil, Kannada)
NUMBER_UNITS: dict[str, int] = {
    # English
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    # Hindi
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhah": 6, "che": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10,
    "gyarah": 11, "barah": 12, "terah": 13, "chaudah": 14, "pandrah": 15,
    "bees": 20, "pachis": 25, "pachees": 25, "tees": 30, "chalis": 40, "chaalis": 40,
    "pachas": 50, "pachaas": 50, "saath": 60, "sattar": 70, "assi": 80, "nabbe": 90,
    "dedh": 150, "dhai": 250,
    # Hindi Devanagari digits/words
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "छह": 6,
    "सात": 7, "आठ": 8, "नौ": 9, "दस": 10, "बीस": 20, "तीस": 30, "चालीस": 40,
    "पचास": 50, "सौ": 100, "हजार": 1000, "हज़ार": 1000,
    # Tamil
    "onnu": 1, "ondru": 1, "oru": 1, "rendu": 2, "irandu": 2, "moonu": 3, "moondru": 3,
    "naalu": 4, "naangu": 4, "anju": 5, "aindhu": 5, "aaru": 6, "ezhu": 7, "ettu": 8,
    "onbadhu": 9, "ombadhu": 9, "paththu": 10, "irubadhu": 20, "muppadhu": 30,
    "naarpadhu": 40, "aimbadhu": 50, "arubadhu": 60, "ezhubadhu": 70, "enbadhu": 80,
    "thonnooru": 90,
    "irunooru": 200, "munnooru": 300, "naanooru": 400, "ainooru": 500,
    "aranooru": 600, "ezhunooru": 700, "etnooru": 800, "thollayiram": 900,
    "ஒன்று": 1, "ஒன்னு": 1, "இரண்டு": 2, "ரெண்டு": 2, "மூன்று": 3, "மூணு": 3,
    "நான்கு": 4, "நாலு": 4, "ஐந்து": 5, "அஞ்சு": 5, "நூறு": 100, "முன்னூறு": 300,
    "ஐநூறு": 500, "ஆயிரம்": 1000,
    # Kannada
    "ondu": 1, "eradu": 2, "mooru": 3, "naalku": 4, "nalku": 4, "aidu": 5,
    "elu": 7, "entu": 8, "ombattu": 9, "hattu": 10,
    "ippattu": 20, "muvvattu": 30, "nalavattu": 40, "aivattu": 50,
    "aravattu": 60, "eppattu": 70, "embattu": 80, "tombattu": 90,
    "innooru": 200, "naalnooru": 400, "elunooru": 700, "entunooru": 800,
    "ಒಂದು": 1, "ಎರಡು": 2, "ಮೂರು": 3, "ನಾಲ್ಕು": 4, "ಐದು": 5,
    "ನೂರು": 100, "ಮುನ್ನೂರು": 300, "ಐನೂರು": 500, "ಸಾವಿರ": 1000,
    # Telugu
    "okati": 1, "rendu": 2, "moodu": 3, "naalugu": 4, "nalugu": 4, "aidu": 5,
    "aaru": 6, "edu": 7, "enimidi": 8, "tommidi": 9, "padi": 10,
    "iravai": 20, "muppai": 30, "nalabhai": 40, "yaabhai": 50,
    "ఒకటి": 1, "రెండు": 2, "మూడు": 3, "నాలుగు": 4, "ఐదు": 5,
    "వంద": 100, "నూరు": 100, "వేయి": 1000, "వెయ్యి": 1000,
}

NUMBER_SCALES: dict[str, int] = {
    "hundred": 100, "sau": 100, "nooru": 100, "noor": 100, "vanda": 100, "vandalu": 100,
    "thousand": 1000, "hazaar": 1000, "hazar": 1000, "aayiram": 1000, "ayiram": 1000,
    "saavira": 1000, "savira": 1000, "veyyi": 1000,
}

# Unicode digit translation (Devanagari, Tamil, Kannada, Telugu digits -> ASCII digits)
UNICODE_DIGITS_MAP = str.maketrans(
    "०१२३४५६७८९" + "௦௧௨௩௪௫௬௭௮௯" + "೦೧೨೩೪೫೬೭೮೯" + "౦౧౨౩౪౫౬౭౮౯",
    "0123456789" * 4,
)

# Multi-word attendance patterns checked before single-word fallbacks
ATTENDANCE_PHRASES: list[tuple[str, str]] = [
    ("full day", "full_day"),
    ("fullday", "full_day"),
    ("poora din", "full_day"),
    ("pura din", "full_day"),
    ("muzhu naal", "full_day"),
    ("mulu naal", "full_day"),
    ("poorthi dina", "full_day"),
    ("purtidina", "full_day"),
    ("purna dina", "full_day"),
    ("poorthi roju", "full_day"),
    ("nindu roju", "full_day"),
    ("pani ki vachadu", "full_day"),
    ("paniki vachadu", "full_day"),
    ("half day", "half_day"),
    ("halfday", "half_day"),
    ("aadha din", "half_day"),
    ("adha din", "half_day"),
    ("arai naal", "half_day"),
    ("are naal", "half_day"),
    ("ardha dina", "half_day"),
    ("sagam roju pani chesadu", "half_day"),
    ("sagam roju pani chesaru", "half_day"),
    ("sagam roju pani chesindi", "half_day"),
    ("sagam roju", "half_day"),
    ("ara roju", "half_day"),
    ("not present", "absent"),
    ("gair hazir", "absent"),
    ("nahi aaya", "absent"),
    ("nahi aayi", "absent"),
    ("pani ki raledu", "absent"),
    ("paniki raledu", "absent"),
    ("baralilla", "absent"),
    ("full", "full_day"),
    ("present", "full_day"),
    ("poora", "full_day"),
    ("pura", "full_day"),
    ("hazir", "full_day"),
    ("haazir", "full_day"),
    ("aaya", "full_day"),
    ("vandhan", "full_day"),
    ("vandhaar", "full_day"),
    ("vandhutan", "full_day"),
    ("vandhachu", "full_day"),
    ("bandiddane", "full_day"),
    ("bandiddale", "full_day"),
    ("bandiddare", "full_day"),
    ("bandru", "full_day"),
    ("vachadu", "full_day"),
    ("vacharu", "full_day"),
    ("vachindi", "full_day"),
    ("ochadu", "full_day"),
    ("vachhadu", "full_day"),
    ("half", "half_day"),
    ("aadha", "half_day"),
    ("adha", "half_day"),
    ("arai", "half_day"),
    ("ardha", "half_day"),
    ("absent", "absent"),
    ("leave", "absent"),
    ("chutti", "absent"),
    ("chhutti", "absent"),
    ("varala", "absent"),
    ("varalai", "absent"),
    ("varavillai", "absent"),
    ("raje", "absent"),
    ("bandilla", "absent"),
    ("raledu", "absent"),
    ("raaledu", "absent"),
    ("selavu", "absent"),
]

ADVANCE_KEYWORDS = {
    "advance", "adv", "advaans", "udhar", "udhaar", "munpanam", "mungada", "peshgi", "pishgi",
}

CURRENCY_KEYWORDS = {"rupee", "rupees", "rs", "inr", "rupai", "rupaye", "rupe", "roopai", "rooba", "rupaiye"}

ROLE_KEYWORDS = {
    "helper", "mason", "painter", "electrician", "plumber", "carpenter", "welder",
    "maistry", "supervisor", "foreman", "fitter", "barbender", "driver", "cleaner",
}

LOW_CONFIDENCE_THRESHOLD = 0.65

STOPWORDS = {
    "give", "gave", "pay", "paid", "mark", "record", "log", "add", "note", "noted",
    "for", "to", "of", "the", "a", "an", "is", "are", "was", "were", "please",
    "today", "aaj", "inniku", "ivattu", "eroju", "eeroju", "ivaala", "ivala",
    "yesterday", "nethu", "netru", "ninne", "ninna", "kal",
    "this", "week", "should", "i", "now", "ko", "ku", "kku", "ge", "na", "ka", "ki",
    "attendance", "entry", "change", "update", "correct", "set", "make", "as",
    "worker", "workers", "rupee", "rupees", "rs", "inr", "roopayalu", "rupayalu",
    # Mixed-language site verbs and honorific fillers (Hindi, Tamil, Kannada, Telugu)
    "hai", "hain", "ne", "par", "se", "mein", "tha", "the", "kaam", "kiya", "karo", "lagao", "laga", "diya", "de", "bhai", "ji", "garu",
    "podu", "pottu", "kudu", "kodunga", "vandan", "anna", "akka", "innaikku", "indru",
    "haaku", "haku", "kodu", "kodi", "maadu", "madu", "ivvu", "ivvandi",
}


INDIC_CHAR_MAP: dict[str, str] = {
    # Devanagari vowels & consonants (simplified phonetic transliteration)
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "ऑ": "o", "औ": "au",
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ॉ": "o", "ौ": "au", "ं": "n", "ँ": "n", "्": "", "़": "",
    "क": "k", "क़": "k", "ख": "kh", "ख़": "kh", "ग": "g", "ग़": "g", "घ": "gh", "च": "ch", "छ": "chh", "ज": "j", "ज़": "z", "झ": "jh",
    "ट": "t", "ठ": "th", "ड": "d", "ड़": "d", "ढ": "dh", "ढ़": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "फ़": "f", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    # Tamil vowels & consonants
    "அ": "a", "ஆ": "aa", "இ": "i", "ஈ": "ee", "உ": "u", "ஊ": "oo", "எ": "e", "ஏ": "e", "ஐ": "ai", "ஒ": "o", "ஓ": "o", "ஃ": "",
    "ா": "a", "ி": "i", "ீ": "i", "ு": "u", "ூ": "u", "ெ": "e", "ே": "e", "ை": "ai", "ொ": "o", "ோ": "o", "்": "",
    "க": "k", "ங": "ng", "ச": "s", "ஜ": "j", "ஞ": "ny", "ட": "t", "ண": "n", "த": "th", "ந": "n", "ன": "n",
    "ப": "p", "ம": "m", "ய": "y", "ர": "r", "ற": "r", "ல": "l", "ள": "l", "ழ": "zh", "வ": "v", "ஷ": "sh", "ஸ": "s", "ஹ": "h",
    # Kannada vowels & consonants
    "ಅ": "a", "ಆ": "aa", "ಇ": "i", "ಈ": "ee", "ಉ": "u", "ಊ": "oo", "ಎ": "e", "ಏ": "e", "ಐ": "ai", "ಒ": "o", "ಓ": "o",
    "ಾ": "a", "ಿ": "i", "ೀ": "i", "ು": "u", "ೂ": "u", "ೆ": "e", "ೇ": "e", "ೈ": "ai", "ೊ": "o", "ೋ": "o", "ಂ": "n", "್": "",
    "ಕ": "k", "ಖ": "kh", "ಗ": "g", "ಘ": "gh", "ಚ": "ch", "ಜ": "j", "ಟ": "t", "ಡ": "d", "ಣ": "n",
    "ತ": "t", "ಥ": "th", "ದ": "d", "ಧ": "dh", "ನ": "n", "ಪ": "p", "ಬ": "b", "ಭ": "bh", "ಮ": "m",
    "ಯ": "y", "ರ": "r", "ಲ": "l", "ಳ": "l", "ವ": "v", "ಶ": "sh", "ಷ": "sh", "ಸ": "s", "ಹ": "h",
    # Telugu vowels & consonants
    "అ": "a", "ఆ": "aa", "ఇ": "i", "ఈ": "ee", "ఉ": "u", "ఊ": "oo", "ఎ": "e", "ఏ": "e", "ఐ": "ai", "ఒ": "o", "ఓ": "o", "ఔ": "au",
    "ా": "a", "ి": "i", "ీ": "i", "ు": "u", "ూ": "u", "ె": "e", "ే": "e", "ై": "ai", "ొ": "o", "ో": "o", "ౌ": "au", "ం": "n", "్": "",
    "క": "k", "ఖ": "kh", "గ": "g", "ఘ": "gh", "చ": "ch", "ఛ": "chh", "జ": "j", "ఝ": "jh",
    "ట": "t", "ఠ": "th", "డ": "d", "ఢ": "dh", "ణ": "n",
    "త": "t", "థ": "th", "ద": "d", "ధ": "dh", "న": "n",
    "ప": "p", "ఫ": "ph", "బ": "b", "భ": "bh", "మ": "m",
    "య": "y", "ర": "r", "ఱ": "r", "ల": "l", "ళ": "l", "వ": "v", "శ": "sh", "ష": "sh", "స": "s", "హ": "h",
}

INDIC_CONSONANTS = set(
    "कखगघचछजझटठडढणतथदधनपफबभमयरलवशषसह"
    "क़ख़ग़ज़ड़ढ़फ़"
    "கஙசஜஞடணதநனபமயரறலளழவஷஸஹ"
    "ಕಖಗಘಚಜಟಡಣತಥದಧನಪಬಭಮಯರಲಳವಶಷಸಹ"
    "కఖగఘచఛజఝటఠడఢణతథదధనపఫబభమయరఱలళవశషసహ"
)
INDIC_MODIFIERS = set("ािीुूृेैोॉौ्ंँ़ாிீுூெேைொோ்ಾಿೀುೂೆೇೈೊೋ್ాిీుూెేైొోౌ్ం")


def _transliterate_indic(text: str) -> str:
    """Convert any remaining Devanagari/Tamil/Kannada/Telugu characters to approximate phonetic ASCII."""
    out: list[str] = []
    n = len(text)
    for i, ch in enumerate(text):
        if ch in INDIC_CHAR_MAP:
            out.append(INDIC_CHAR_MAP[ch])
            # Add inherent 'a' after a bare consonant if not followed by vowel sign/virama and not at word end
            if ch in INDIC_CONSONANTS:
                nxt = text[i + 1] if i + 1 < n else ""
                if nxt not in INDIC_MODIFIERS and nxt.strip() != "" and nxt in INDIC_CHAR_MAP:
                    out.append("a")
        else:
            out.append(ch)
    return "".join(out)


def detect_language(raw_text: str, hint_language: Optional[str] = None) -> dict[str, str]:
    """
    Detect script and regional language markers (English, Tamil, Hindi, Kannada, Telugu)
    for natural-language construction speech.
    """
    text = raw_text or ""
    if re.search(r"[\u0b80-\u0bff]", text):
        return {"code": "ta-IN", "label": "Tamil", "script": "Tamil"}
    if re.search(r"[\u0900-\u097f]", text):
        return {"code": "hi-IN", "label": "Hindi", "script": "Devanagari"}
    if re.search(r"[\u0c80-\u0cff]", text):
        return {"code": "kn-IN", "label": "Kannada", "script": "Kannada"}
    if re.search(r"[\u0c00-\u0c7f]", text):
        return {"code": "te-IN", "label": "Telugu", "script": "Telugu"}

    lower = text.lower()
    tokens = set(re.findall(r"[a-z]+", lower))
    ta_markers = {
        "inniku", "innaikku", "indru", "muzhu", "mulu", "arai", "naal", "podu", "pottu",
        "ku", "kku", "varala", "varalai", "vandhan", "vandhaar", "vandhutan", "vandhachu",
        "nethu", "munnooru", "ainooru", "aayiram",
    }
    hi_markers = {
        "poora", "pura", "aadha", "adha", "din", "rupaye", "lagao", "karo", "chutti",
        "hazir", "aaj", "aaya", "sau", "hazaar", "ko",
    }
    kn_markers = {
        "ivattu", "poorthi", "purtidina", "ardha", "dina", "haaku", "haku", "raje",
        "bandilla", "baralilla", "bandiddane", "bandiddale", "bandiddare", "bandru",
        "ge", "saavira", "mooru",
    }
    te_markers = {
        "eroju", "eeroju", "ivaala", "ivala", "vachadu", "vacharu", "vachindi",
        "ochadu", "vachhadu", "raledu", "raaledu", "sagam", "roju", "chesadu",
        "chesaru", "chesindi", "selavu", "vanda", "vandalu", "veyyi", "garu",
    }

    if tokens & ta_markers:
        return {"code": "ta-IN", "label": "Tamil-English", "script": "Latin"}
    if tokens & hi_markers:
        return {"code": "hi-IN", "label": "Hindi-English", "script": "Latin"}
    if tokens & kn_markers:
        return {"code": "kn-IN", "label": "Kannada-English", "script": "Latin"}
    if tokens & te_markers:
        return {"code": "te-IN", "label": "Telugu-English", "script": "Latin"}

    if hint_language in ("ta-IN", "hi-IN", "kn-IN", "te-IN"):
        labels = {"ta-IN": "Tamil", "hi-IN": "Hindi", "kn-IN": "Kannada", "te-IN": "Telugu"}
        return {"code": hint_language, "label": labels[hint_language], "script": "Latin"}

    return {"code": "en-IN", "label": "English (India)", "script": "Latin"}


def extract_date(normalized_text: str, default_date: Optional[str] = None) -> tuple[str, bool]:
    """
    Extract date entity from speech ('today', 'yesterday', 'inniku', 'nethu', 'ninne', 'aaj', 'ivattu', or YYYY-MM-DD).
    Returns (iso_date_str, explicitly_specified_in_text).
    """
    base_str = validate_iso_date(default_date)
    base_dt = date.fromisoformat(base_str)

    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", normalized_text)
    if iso_match:
        try:
            return validate_iso_date(iso_match.group(1)), True
        except ValueError:
            pass

    dmy_match = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", normalized_text)
    if dmy_match:
        day_n, mon_n, yr_n = int(dmy_match.group(1)), int(dmy_match.group(2)), int(dmy_match.group(3))
        try:
            return date(yr_n, mon_n, day_n).isoformat(), True
        except ValueError:
            pass

    tokens = set(re.findall(r"[a-z]+", normalized_text))
    if tokens & {"yesterday", "nethu", "netru", "ninne", "ninna", "kal"}:
        return (date.today() - timedelta(days=1)).isoformat(), True
    if tokens & {"today", "aaj", "inniku", "innaikku", "indru", "ivattu", "eroju", "eeroju", "ivaala", "ivala"}:
        return base_dt.isoformat(), True

    return base_dt.isoformat(), False


def normalize_text(raw_text: str) -> str:
    """Normalize multilingual speech text into lowercase clean ASCII tokens."""
    if not raw_text:
        return ""
    text = raw_text.translate(UNICODE_DIGITS_MAP)
    for src, dst in MULTILINGUAL_PHRASE_MAP:
        text = text.replace(src, dst)
    text = _transliterate_indic(text)

    text = text.lower()
    text = re.sub(r"['’]s\b", "", text)
    text = text.replace("₹", " rupees ").replace("/-", " ")
    # Remove commas inside numbers like 1,500 -> 1500
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    # Normalize punctuation to comma separators for multi-clause utterances
    text = re.sub(r"[;|•\n।॥]+", ",", text)
    # Replace periods used as sentence delimiters (not decimal points) with commas
    text = re.sub(r"(?<!\d)\.(?!\d)", ",", text)
    text = re.sub(r"[?!]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_amount(normalized_clause: str) -> Optional[float]:
    """
    Extract monetary amount from digits or English/Hindi/Tamil/Kannada number words.
    Examples:
      'raju 300 advance' -> 300
      'raju teen sau advance' -> 300
      'raju munnooru advance' -> 300
      'raju dedh sau advance' -> 150
      'raju one thousand five hundred advance' -> 1500
    """
    # 1. Explicit numeric digits (ignore pure 0 or negative signs handled carefully)
    neg_match = re.search(r"-\s*\d+(?:\.\d+)?", normalized_clause)
    if neg_match:
        return float(neg_match.group(0).replace(" ", ""))

    digit_match = re.search(r"\b(\d+(?:\.\d{1,2})?)\b", normalized_clause)
    if digit_match:
        return float(digit_match.group(1))

    # 2. Multilingual number word parsing
    tokens = re.findall(r"[a-z]+|[\u0900-\u097f\u0b80-\u0bff\u0c00-\u0c7f\u0c80-\u0cff]+", normalized_clause)
    total = 0
    current = 0
    found_any = False

    for tok in tokens:
        if tok in NUMBER_UNITS:
            val = NUMBER_UNITS[tok]
            # Special combined words like munnooru (300), dedh (150), dhai (250)
            if val in (150, 250) and "sau" in tokens:
                # e.g. 'dedh sau' -> 150, do not multiply by 100 again
                current += val
            else:
                current += val
            found_any = True
        elif tok in NUMBER_SCALES:
            scale = NUMBER_SCALES[tok]
            found_any = True
            if current in (150, 250) and scale == 100:
                continue
            if current == 0:
                current = 1
            if scale == 1000:
                total += current * scale
                current = 0
            else:
                current *= scale
        elif found_any:
            # Stop accumulating once number-word run finishes
            break

    if found_any:
        return float(total + current)
    return None


def _detect_status(clause: str) -> Optional[str]:
    """Detect attendance status keyword in a normalized clause."""
    padded = f" {clause} "
    for phrase, status in ATTENDANCE_PHRASES:
        pattern = rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])"
        if re.search(pattern, padded):
            return status
    return None


def _has_advance_intent(clause: str) -> bool:
    tokens = set(re.findall(r"[a-z]+", clause))
    return bool(tokens & ADVANCE_KEYWORDS)


def _has_currency_intent(clause: str) -> bool:
    tokens = set(re.findall(r"[a-z]+", clause))
    return bool(tokens & CURRENCY_KEYWORDS)


def _split_clauses(normalized_text: str, workers: list[dict[str, Any]]) -> list[str]:
    """
    Split batch utterance into individual worker clauses.
    Handles commas, conjunctions ('and', 'aur', 'matthu'), and unpunctuated runs
    such as 'raju full day lakshmi half day'.
    """
    # Split on explicit separators first
    raw_parts = re.split(r"\s*(?:,|\band\b|\baur\b|\bmatthu\b|\bathava\b)\s*", normalized_text)

    # Merge dangling clauses where a comma/conjunction separated:
    # 1) a worker name from their action ("raju, full day")
    # 2) an action from a preceding worker ("raju full day and 300 advance")
    # 3) shared attendance status across names ("raju and lakshmi full day")
    merged_parts: list[str] = []
    for part in raw_parts:
        part = part.strip()
        if not part:
            continue
        p_name, p_role = _extract_worker_and_role(part, workers)
        p_status = _detect_status(part)
        p_has_action = bool(p_status or _has_advance_intent(part) or extract_amount(part) is not None)
        if merged_parts and not p_name and p_has_action:
            prev = merged_parts[-1]
            prev_name, prev_role = _extract_worker_and_role(prev, workers)
            prev_has_action = bool(_detect_status(prev) or _has_advance_intent(prev) or extract_amount(prev) is not None)
            if not prev_has_action:
                merged_parts[-1] = f"{prev} {part}".strip()
                continue
            if prev_name:
                carry = f"{prev_name} {prev_role}".strip()
                merged_parts.append(f"{carry} {part}".strip())
                continue
        merged_parts.append(part)

    # Propagate trailing attendance status backwards across bare name clauses ("raju and lakshmi full day")
    if len(merged_parts) >= 2:
        for idx in range(len(merged_parts) - 2, -1, -1):
            cur_part = merged_parts[idx]
            nxt_part = merged_parts[idx + 1]
            cur_name, _ = _extract_worker_and_role(cur_part, workers)
            cur_has_action = bool(_detect_status(cur_part) or _has_advance_intent(cur_part) or extract_amount(cur_part) is not None)
            nxt_status = _detect_status(nxt_part)
            if cur_name and not cur_has_action and nxt_status:
                status_phrase = nxt_status.replace("_", " ")
                merged_parts[idx] = f"{cur_part} {status_phrase}".strip()

    worker_first_names = set()
    for w in workers:
        for field in (w["full_name"], w["spoken_name"]):
            parts = re.findall(r"[a-z]+", field.lower())
            if parts:
                worker_first_names.add(parts[0])

    # Build regex for status phrases to detect unpunctuated boundaries:
    # e.g., "raju full day lakshmi half day" -> split right after "full day" before "lakshmi"
    status_alt = "|".join(re.escape(p) for p, _ in ATTENDANCE_PHRASES)
    final_clauses: list[str] = []

    for part in merged_parts:
        if not worker_first_names:
            final_clauses.append(part)
            continue

        name_alt = "|".join(re.escape(n) for n in sorted(worker_first_names, key=len, reverse=True))
        # Insert split marker after status keyword or 'advance' when followed by a known worker name
        split_pattern = rf"(\b(?:{status_alt}|advance|rupees)\b)\s+(?=(?:{name_alt})\b)"
        sub_text = re.sub(split_pattern, r"\1||", part)
        for sub in sub_text.split("||"):
            cleaned = sub.strip()
            if cleaned:
                final_clauses.append(cleaned)

    return final_clauses


def _extract_worker_and_role(clause: str, workers: list[dict[str, Any]]) -> tuple[str, str]:
    """Extract candidate worker name tokens and optional job role hint from a clause."""
    cleaned = clause
    # Strip known phrases/keywords so remaining words highlight the worker name + role
    for phrase, _ in ATTENDANCE_PHRASES:
        cleaned = re.sub(rf"\b{re.escape(phrase)}\b", " ", cleaned)

    tokens = re.findall(r"[a-z]+", cleaned)

    dynamic_roles = set(ROLE_KEYWORDS)
    for w in workers:
        for rt in re.findall(r"[a-z]+", w["job_role"].lower()):
            dynamic_roles.add(rt)

    role_tokens: list[str] = []
    name_tokens: list[str] = []

    for tok in tokens:
        if tok in ADVANCE_KEYWORDS or tok in CURRENCY_KEYWORDS or tok in STOPWORDS:
            continue
        if tok in NUMBER_UNITS or tok in NUMBER_SCALES:
            continue
        if tok in dynamic_roles:
            role_tokens.append(tok)
            continue
        name_tokens.append(tok)

    return " ".join(name_tokens).strip(), " ".join(role_tokens).strip()


def _detect_control_intent(norm: str, workers: list[dict[str, Any]], raw_text: str = "") -> Optional[dict[str, Any]]:
    """Detect system/control/payout commands before parsing worker attendance clauses."""
    stripped = norm.strip(" ,.")

    if any(p in stripped for p in ("start site log", "start log", "begin site log", "begin attendance")):
        return {"intent": "start_site_log"}

    if any(
        p in stripped
        for p in ("cancel last entry", "cancel last", "undo last entry", "undo last", "remove last entry", "undo")
    ):
        # Avoid false trigger if 'undo' is inside another word
        if re.search(r"\b(cancel|undo|remove)\b", stripped):
            return {"intent": "cancel_last"}

    if any(p in stripped for p in ("repeat last confirmation", "repeat confirmation", "say again", "repeat last")) or stripped == "repeat":
        return {"intent": "repeat_last"}

    if any(
        p in stripped
        for p in (
            "attendance summary",
            "read summary",
            "today summary",
            "daily summary",
            "daily site summary",
            "end of day summary",
            "eod summary",
            "site summary",
            "read attendance",
            "read today attendance",
            "today attendance",
            "todays attendance",
        )
    ):
        return {"intent": "attendance_summary"}

    # Contractor Assistant questions (spoken directly into the mic or text bar)
    question_prefixes = ("who ", "what ", "which ", "how much ", "how many ", "show ", "compare ", "calculate ", "identify ")
    question_topics = (
        "absent", "present", "half day", "half days", "yesterday", "last 7", "registered", "active worker",
        "highest", "daily wage", "frequent absence", "irregular", "absenteeism", "today s total wage",
        "todays total wage", "today total wage", "advance", "contractor payment",
        "did ", "receive", "workforce insight", "should i pay", "this week", "last week",
        "need to pay", "pay ", "evlo", "kitna", "eshtu", "sambalam", "pagaar", "sambala",
        "monthly", "expenses", "expense", "unpaid", "site", "costs", "more",
    )
    if (stripped.startswith(question_prefixes) or "?" in raw_text or any(k in stripped for k in ("evlo", "kitna", "eshtu"))) and any(
        t in stripped for t in question_topics
    ):
        return {"intent": "assistant_query", "question": stripped}

    # Payout / Saturday total intents
    payout_triggers = (
        "saturday total",
        "read saturday",
        "weekly total",
        "weekly wage",
        "weekly wages",
        "read total",
        "site payout",
        "total payout",
        "all payouts",
        "read payout",
        "calculate wages",
        "how much for",
        "payout",
        "salary",
        "wages",
    )
    if any(p in stripped for p in payout_triggers):
        total_only = "site payout" in stripped or "total site" in stripped
        # Check if asking for a specific worker's payout
        name_q, role_q = _extract_worker_and_role(
            re.sub(r"\b(read|saturday|total|weekly|wages|wage|payout|salary|calculate|how|much|site|all|get|gets)\b", " ", stripped),
            workers,
        )
        return {
            "intent": "payout_summary",
            "worker_query": name_q,
            "role_hint": role_q,
            "total_only": total_only,
        }

    return None


def parse_command(
    raw_text: str,
    site_id: Optional[int] = None,
    target_date: Optional[str] = None,
    language: Optional[str] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Parse a speech or text command through the full NLP pipeline without mutating the DB:
      Language Detection -> Text Normalization -> Intent Classification ->
      Entity Extraction -> Validation Status.
    """
    detected_lang = detect_language(raw_text, hint_language=language)
    norm = normalize_text(raw_text)
    extracted_date, date_explicit = extract_date(norm, default_date=target_date)

    if not norm:
        return {
            "raw_text": raw_text,
            "normalized_text": "",
            "detected_language": detected_lang,
            "extracted_date": extracted_date,
            "date_explicit": False,
            "intent": "empty",
            "actions": [],
            "extracted_entities": [],
            "nlp_pipeline": {
                "raw_input": raw_text,
                "detected_language": detected_lang,
                "normalized_text": "",
                "intent": "empty",
                "extracted_date": extracted_date,
                "entities": [],
                "validation": {"status": "invalid", "issues": ["No speech detected."]},
            },
            "message": "No speech detected. Please speak or enter a command.",
        }

    workers = list_workers(site_id=site_id, active_only=True, db_path=db_path)

    control = _detect_control_intent(norm, workers, raw_text=raw_text)
    if control:
        return {
            "raw_text": raw_text,
            "normalized_text": norm,
            "detected_language": detected_lang,
            "extracted_date": extracted_date,
            "date_explicit": date_explicit,
            **control,
            "actions": [],
            "extracted_entities": [{"action": control["intent"], "date": extracted_date}],
            "nlp_pipeline": {
                "raw_input": raw_text,
                "detected_language": detected_lang,
                "normalized_text": norm,
                "intent": control["intent"],
                "extracted_date": extracted_date,
                "entities": [{"intent": control["intent"], "date": extracted_date}],
                "validation": {"status": "valid", "issues": []},
            },
        }

    is_correction = bool(re.search(r"\b(change|update|correct|modify)\b", norm))
    clauses = _split_clauses(norm, workers)
    actions: list[dict[str, Any]] = []

    for clause in clauses:
        status = _detect_status(clause)
        has_adv = _has_advance_intent(clause)
        has_curr = _has_currency_intent(clause)
        amount = extract_amount(clause)
        name_query, role_hint = _extract_worker_and_role(clause, workers)

        # Ignore background speech without recognized worker name AND valid action keyword
        if not name_query:
            actions.append(
                {
                    "type": "ignored",
                    "clause": clause,
                    "reason": "Ignored background speech (no worker name detected).",
                }
            )
            continue

        if has_adv or (amount is not None and not status and has_curr) or (amount is not None and not status):
            # Advance command
            if amount is None or amount <= 0:
                actions.append(
                    {
                        "type": "invalid_amount",
                        "clause": clause,
                        "name_query": name_query,
                        "role_hint": role_hint,
                        "reason": f"Invalid or missing advance amount in '{clause}'. Please state a positive amount.",
                    }
                )
                continue

            match = resolve_worker_matches(name_query, role_hint=role_hint, site_id=site_id, db_path=db_path)
            actions.append(
                {
                    "type": "advance",
                    "clause": clause,
                    "amount": amount,
                    "name_query": name_query,
                    "role_hint": role_hint,
                    "match": match,
                }
            )
            continue

        if status:
            match = resolve_worker_matches(name_query, role_hint=role_hint, site_id=site_id, db_path=db_path)
            actions.append(
                {
                    "type": "attendance",
                    "clause": clause,
                    "status": status,
                    "allow_update": is_correction,
                    "name_query": name_query,
                    "role_hint": role_hint,
                    "match": match,
                }
            )
            continue

        # Worker name mentioned without attendance or advance keyword -> incomplete if registered, else noise
        if not status and not has_adv and amount is None:
            probe = resolve_worker_matches(name_query, role_hint=role_hint, site_id=site_id, db_path=db_path)
            if probe["status"] == "not_found":
                actions.append(
                    {
                        "type": "ignored",
                        "clause": clause,
                        "reason": "Ignored background speech without recognized worker and valid command.",
                    }
                )
            else:
                actions.append(
                    {
                        "type": "incomplete",
                        "clause": clause,
                        "name_query": name_query,
                        "reason": f"Incomplete command for '{name_query}'. Specify full day, half day, absent, or advance amount.",
                    }
                )
            continue

        actions.append(
            {
                "type": "incomplete",
                "clause": clause,
                "name_query": name_query,
                "reason": f"Incomplete command '{clause}'. Specify full day, half day, absent, or advance amount.",
            }
        )

    extracted_entities: list[dict[str, Any]] = []
    validation_issues: list[str] = []
    validation_status = "valid"

    for act in actions:
        atype = act["type"]
        if atype in ("attendance", "advance"):
            match = act["match"]
            worker = match.get("worker")
            entity: dict[str, Any] = {
                "action": atype,
                "worker": worker["full_name"] if worker else act.get("name_query", ""),
                "role": worker["job_role"] if worker else act.get("role_hint", ""),
                "date": extracted_date,
                "match_status": match.get("status"),
            }
            if atype == "attendance":
                entity["status"] = STATUS_LABELS.get(act["status"], act["status"])
                entity["status_code"] = act["status"]
            else:
                entity["amount"] = act.get("amount")
            extracted_entities.append(entity)

            if match.get("status") == "ambiguous":
                validation_status = "needs_clarification"
                validation_issues.append(match.get("message", "Ambiguous worker name."))
            elif match.get("status") == "not_found":
                validation_status = "invalid"
                validation_issues.append(match.get("message", "Worker not found."))
        elif atype in ("incomplete", "invalid_amount"):
            validation_status = "invalid"
            validation_issues.append(act.get("reason", "Incomplete command."))

    if not extracted_entities and not validation_issues:
        validation_status = "ignored"
        validation_issues.append("No recognized worker and valid command.")

    return {
        "raw_text": raw_text,
        "normalized_text": norm,
        "detected_language": detected_lang,
        "extracted_date": extracted_date,
        "date_explicit": date_explicit,
        "intent": "transaction_batch",
        "actions": actions,
        "extracted_entities": extracted_entities,
        "nlp_pipeline": {
            "raw_input": raw_text,
            "detected_language": detected_lang,
            "normalized_text": norm,
            "intent": "transaction_batch",
            "extracted_date": extracted_date,
            "entities": extracted_entities,
            "validation": {
                "status": validation_status,
                "issues": validation_issues,
            },
        },
    }


def execute_command(
    raw_text: str,
    site_id: Optional[int] = None,
    target_date: Optional[str] = None,
    language: str = "en-IN",
    last_confirmation: str = "",
    allow_update: bool = False,
    confidence: Optional[float] = None,
    confirmed: bool = False,
    require_approval: bool = False,
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Parse and execute a voice or text command against SQLite.
    Returns structured status, database results, clarifications needed, and short spoken feedback.
    """
    parsed = parse_command(raw_text, site_id=site_id, target_date=target_date, language=language, db_path=db_path)
    intent = parsed["intent"]
    work_date = parsed["extracted_date"] if parsed.get("date_explicit") else validate_iso_date(target_date)

    if intent == "empty":
        return {
            "ok": False,
            "intent": "empty",
            "spoken_response": "Please speak a command.",
            "message": parsed["message"],
            "results": [],
            "clarifications": [],
            "parsed": parsed,
        }

    # Check if transaction_batch has any recognized worker action at all (vs pure background noise)
    if intent == "transaction_batch":
        has_actionable_worker = any(
            a.get("type") in ("attendance", "advance", "incomplete", "invalid_amount")
            and (
                a.get("type") in ("incomplete", "invalid_amount")
                or (a.get("match") and a["match"].get("status") != "not_found")
            )
            for a in parsed.get("actions", [])
        )
        if not has_actionable_worker:
            with get_db(db_path) as conn:
                sid = site_id or get_default_site_id(conn)
                log_activity(
                    conn,
                    sid,
                    "ignored",
                    "Background speech ignored (no recognized worker and valid command).",
                    raw_voice_text="",
                    language=language,
                )
            return {
                "ok": False,
                "intent": "ignored",
                "mask_transcript": True,
                "needs_clarification": False,
                "spoken_response": "Command not recognized. Please try again.",
                "message": "Command not recognized. Please try again.",
                "results": [],
                "clarifications": [],
                "errors": [],
                "parsed": parsed,
            }

    # Low speech-recognition confidence guard: treat uncertain speech as confirmation-required, never auto-save
    if confidence is not None and confidence < LOW_CONFIDENCE_THRESHOLD and not confirmed:
        pct = int(round(max(0.0, min(1.0, float(confidence))) * 100))
        return {
            "ok": False,
            "intent": intent,
            "needs_confirmation": True,
            "low_confidence": True,
            "confidence": float(confidence),
            "needs_clarification": False,
            "spoken_response": "Low audio confidence. Please confirm before saving.",
            "message": f"Uncertain voice input ({pct}% confidence). Confirm recognized command before saving.",
            "results": [],
            "clarifications": [],
            "extracted_entities": parsed.get("extracted_entities", []),
            "nlp_pipeline": parsed.get("nlp_pipeline"),
            "parsed": parsed,
        }

    # Explicit Human-in-the-Loop approval gate before committing important transactions
    # Telugu (te-IN) commands always require explicit confirmation before saving unless already confirmed.
    is_telugu_tx = (language == "te-IN") or (parsed.get("detected_language", {}).get("code") == "te-IN")
    if (require_approval or is_telugu_tx) and not confirmed and intent == "transaction_batch":
        v_status = parsed.get("nlp_pipeline", {}).get("validation", {}).get("status", "valid")
        if v_status == "valid":
            return {
                "ok": False,
                "intent": intent,
                "needs_confirmation": True,
                "approval_required": True,
                "confidence": float(confidence) if confidence is not None else None,
                "needs_clarification": False,
                "spoken_response": "Please review and confirm before saving.",
                "message": "Human-in-the-loop approval required before committing transaction.",
                "results": [],
                "clarifications": [],
                "extracted_entities": parsed.get("extracted_entities", []),
                "nlp_pipeline": parsed.get("nlp_pipeline"),
                "parsed": parsed,
            }

    if intent == "start_site_log":
        return {
            "ok": True,
            "intent": "start_site_log",
            "spoken_response": "Site log ready. Speak worker attendance.",
            "message": "Site log started. Ready to record attendance.",
            "results": [],
            "clarifications": [],
            "parsed": parsed,
        }

    if intent == "assistant_query":
        from assistant_service import answer_contractor_question

        ans = answer_contractor_question(raw_text, site_id=site_id, target_date=work_date, db_path=db_path)
        return {
            "ok": ans["ok"],
            "intent": "assistant_query",
            "needs_clarification": bool(ans.get("needs_clarification")),
            "spoken_response": ans["speech"],
            "message": ans["answer"],
            "assistant": ans,
            "results": [],
            "clarifications": ans.get("clarifications", []),
            "parsed": parsed,
        }

    if intent == "cancel_last":
        res = cancel_last_entry(site_id=site_id, actor=actor, db_path=db_path)
        return {
            "ok": res["cancelled"],
            "intent": "cancel_last",
            "spoken_response": res["message"] if res["cancelled"] else "Nothing to cancel.",
            "message": res["message"],
            "results": [res],
            "clarifications": [],
            "parsed": parsed,
        }

    if intent == "repeat_last":
        msg = last_confirmation or "No previous confirmation to repeat."
        return {
            "ok": bool(last_confirmation),
            "intent": "repeat_last",
            "spoken_response": msg,
            "message": msg,
            "results": [],
            "clarifications": [],
            "parsed": parsed,
        }

    if intent == "attendance_summary":
        summary_data = get_today_summary_speech(attendance_date=work_date, site_id=site_id, db_path=db_path)
        return {
            "ok": True,
            "intent": "attendance_summary",
            "spoken_response": summary_data["speech"],
            "message": summary_data["speech"],
            "summary": summary_data["summary"],
            "daily_summary": summary_data.get("daily_summary"),
            "results": [],
            "clarifications": [],
            "parsed": parsed,
        }

    if intent == "payout_summary":
        worker_q = parsed.get("worker_query", "")
        role_q = parsed.get("role_hint", "")
        total_only = bool(parsed.get("total_only", False))
        worker_id = None

        if worker_q and not total_only:
            match = resolve_worker_matches(worker_q, role_hint=role_q, site_id=site_id, db_path=db_path)
            if match["status"] == "ambiguous":
                return {
                    "ok": False,
                    "intent": "payout_summary",
                    "needs_clarification": True,
                    "spoken_response": match["message"],
                    "message": match["message"],
                    "results": [],
                    "clarifications": [
                        {
                            "action_type": "payout_summary",
                            "clause": raw_text,
                            "candidates": match["candidates"],
                            "prompt": match["message"],
                        }
                    ],
                    "parsed": parsed,
                }
            if match["status"] == "matched" and match["worker"]:
                worker_id = int(match["worker"]["id"])

        payout = generate_payout_speech(
            site_id=site_id,
            worker_id=worker_id,
            total_only=total_only,
            db_path=db_path,
        )
        return {
            "ok": True,
            "intent": "payout_summary",
            "spoken_response": payout["speech"],
            "message": payout["speech"],
            "payout": payout,
            "results": [],
            "clarifications": [],
            "parsed": parsed,
        }

    # Transaction batch (attendance / advance clauses)
    results: list[dict[str, Any]] = []
    clarifications: list[dict[str, Any]] = []
    errors: list[str] = []
    speech_parts: list[str] = []

    for action in parsed["actions"]:
        atype = action["type"]

        if atype == "ignored":
            continue

        if atype in ("incomplete", "invalid_amount"):
            errors.append(action["reason"])
            continue

        match = action["match"]
        if match["status"] == "not_found":
            errors.append(match["message"])
            continue

        if match["status"] == "ambiguous":
            clarifications.append(
                {
                    "action_type": atype,
                    "clause": action["clause"],
                    "status": action.get("status"),
                    "amount": action.get("amount"),
                    "allow_update": action.get("allow_update", False) or allow_update,
                    "attendance_date": work_date,
                    "raw_command": raw_text,
                    "candidates": match["candidates"],
                    "prompt": match["message"],
                }
            )
            speech_parts.append(match["message"])
            continue

        worker = match["worker"]
        wid = int(worker["id"])

        if atype == "attendance":
            status = action["status"]
            should_update = bool(action.get("allow_update") or allow_update)
            try:
                rec = record_attendance(
                    worker_id=wid,
                    status=status,
                    attendance_date=work_date,
                    source="voice",
                    raw_command=raw_text,
                    allow_update=should_update,
                    language=language,
                    actor=actor,
                    db_path=db_path,
                )
                results.append({"type": "attendance", "saved": True, "record": rec})
                wage_int = int(rec["wage_earned"])
                wage_spoken = f"{wage_int:,} rupees" if rec["wage_earned"] == wage_int else f"{rec['wage_earned']:.2f} rupees"
                if status == "absent":
                    speech_parts.append(f"{worker['full_name']}, absent.")
                else:
                    speech_parts.append(f"{worker['full_name']}, {STATUS_LABELS[status].lower()}, {wage_spoken}.")
            except DuplicateAttendanceError as dup:
                errors.append(str(dup))
                results.append(
                    {
                        "type": "duplicate",
                        "saved": False,
                        "worker": worker,
                        "existing": dup.existing,
                        "requested_status": status,
                        "message": str(dup),
                    }
                )
                speech_parts.append(f"{worker['full_name']} already marked {STATUS_LABELS[dup.existing['status']].lower()}.")

        elif atype == "advance":
            amount = action["amount"]
            try:
                adv = record_advance(
                    worker_id=wid,
                    amount=amount,
                    advance_date=work_date,
                    notes="Voice cash advance",
                    source="voice",
                    raw_command=raw_text,
                    language=language,
                    allow_duplicate=confirmed,
                    actor=actor,
                    db_path=db_path,
                )
                results.append({"type": "advance", "saved": True, "record": adv})
                amt_int = int(adv["amount"])
                amt_spoken = f"{amt_int:,} rupees" if adv["amount"] == amt_int else f"{adv['amount']:.2f} rupees"
                speech_parts.append(f"{worker['full_name']}, {amt_spoken} advance noted.")
            except DuplicateAdvanceWarning as dup_adv:
                return {
                    "ok": False,
                    "intent": "transaction_batch",
                    "needs_confirmation": True,
                    "duplicate_advance": True,
                    "needs_clarification": False,
                    "spoken_response": f"{worker['full_name']} already got {int(amount):,} rupees advance today. Please confirm.",
                    "message": str(dup_adv),
                    "results": results,
                    "clarifications": [],
                    "parsed": parsed,
                }
            except ValueError as err:
                errors.append(str(err))

    saved_count = sum(1 for r in results if r.get("saved"))

    # Log unrecognized/ignored voice commands safely without mutating attendance/advances
    if saved_count == 0 and not clarifications:
        has_duplicate = any(r.get("type") == "duplicate" for r in results)
        with get_db(db_path) as conn:
            sid = site_id or get_default_site_id(conn)
            msg = errors[0] if errors else "Command not recognized. Please try again."
            safe_raw = raw_text if (errors or has_duplicate) else ""
            log_activity(conn, sid, "ignored", msg, raw_voice_text=safe_raw, language=language)
        return {
            "ok": False,
            "intent": "error" if (errors or has_duplicate) else "ignored",
            "mask_transcript": not (errors or has_duplicate),
            "needs_clarification": False,
            "spoken_response": speech_parts[0] if speech_parts else (errors[0] if errors else "Command not recognized. Please try again."),
            "message": msg,
            "results": results,
            "clarifications": [],
            "errors": errors,
            "parsed": parsed,
        }

    saved_items = [r for r in results if r.get("saved")]
    if (
        len(saved_items) == 1
        and len(results) == 1
        and not clarifications
        and not errors
        and saved_items[0]["type"] == "attendance"
    ):
        rec = saved_items[0]["record"]
        w_name = rec["worker_name"]
        st = rec["status"]
        wage_int = int(rec["wage_earned"])
        wage_spoken = f"{wage_int:,} rupees" if rec["wage_earned"] == wage_int else f"{rec['wage_earned']:.2f} rupees"
        if st == "full_day":
            spoken = f"{w_name}'s full-day attendance has been recorded successfully, {wage_spoken}."
        elif st == "half_day":
            spoken = f"{w_name}'s half-day attendance has been recorded successfully, {wage_spoken}."
        else:
            spoken = f"{w_name}'s absent status has been recorded successfully."
    else:
        spoken = " ".join(speech_parts).strip() or "Attendance saved successfully."

    summary_msg = f"Saved {saved_count} record(s)."
    if clarifications:
        summary_msg += f" {len(clarifications)} clarification(s) required."
    if errors:
        summary_msg += " " + " ".join(errors)

    return {
        "ok": saved_count > 0 or bool(clarifications),
        "intent": "transaction_batch",
        "needs_clarification": bool(clarifications),
        "spoken_response": spoken,
        "message": summary_msg.strip(),
        "results": results,
        "clarifications": clarifications,
        "errors": errors,
        "extracted_entities": parsed.get("extracted_entities", []),
        "nlp_pipeline": parsed.get("nlp_pipeline"),
        "parsed": parsed,
    }


def resolve_clarification(
    worker_id: int,
    action_type: str,
    status: Optional[str] = None,
    amount: Optional[float] = None,
    attendance_date: Optional[str] = None,
    raw_command: str = "",
    allow_update: bool = False,
    language: str = "en-IN",
    site_id: Optional[int] = None,
    actor: Optional[dict[str, Any]] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """Complete a previously ambiguous voice command once the supervisor selects the worker."""
    work_date = validate_iso_date(attendance_date)

    if action_type == "payout_summary":
        payout = generate_payout_speech(site_id=site_id, worker_id=worker_id, db_path=db_path)
        return {
            "ok": True,
            "intent": "payout_summary",
            "spoken_response": payout["speech"],
            "message": payout["speech"],
            "payout": payout,
        }

    if action_type == "assistant_advance":
        from advance_service import list_advances
        from worker_service import get_worker_profile

        prof = get_worker_profile(worker_id, db_path=db_path)
        if not prof:
            raise ValueError(f"Worker ID {worker_id} not found.")
        adv_data = list_advances(site_id=prof["site_id"], worker_id=worker_id, db_path=db_path)
        cnt = adv_data["summary"]["count"]
        total_fmt = adv_data["summary"]["total_formatted"]
        total_num = adv_data["summary"]["total"]
        ans = f"{prof['full_name']} ({prof['job_role']}) received {total_fmt} across {cnt} transaction(s)."
        speech = f"{prof['full_name']} received {int(total_num):,} rupees advance."
        return {
            "ok": True,
            "intent": "assistant_query",
            "spoken_response": speech,
            "message": ans,
        }

    if action_type == "assistant_daily_wage":
        from worker_service import get_worker_profile

        prof = get_worker_profile(worker_id, db_path=db_path)
        if not prof:
            raise ValueError(f"Worker ID {worker_id} not found.")
        ans = f"{prof['full_name']} ({prof['job_role']})'s daily wage is {prof['daily_wage_formatted']}."
        speech = f"{prof['full_name']}'s daily wage is {int(prof['daily_wage']):,} rupees."
        return {
            "ok": True,
            "intent": "assistant_query",
            "spoken_response": speech,
            "message": ans,
        }

    if action_type == "attendance":
        if not status:
            raise ValueError("Attendance status is required for clarification.")
        try:
            rec = record_attendance(
                worker_id=worker_id,
                status=status,
                attendance_date=work_date,
                source="voice",
                raw_command=raw_command,
                allow_update=allow_update,
                language=language,
                actor=actor,
                db_path=db_path,
            )
        except DuplicateAttendanceError as dup:
            return {
                "ok": False,
                "duplicate": True,
                "existing": dup.existing,
                "spoken_response": f"{dup.existing['worker_name']} already marked {STATUS_LABELS[dup.existing['status']].lower()}.",
                "message": str(dup),
            }
        wage_int = int(rec["wage_earned"])
        wage_spoken = f"{wage_int:,} rupees" if rec["wage_earned"] == wage_int else f"{rec['wage_earned']:.2f} rupees"
        spoken = (
            f"{rec['worker_name']}, absent."
            if status == "absent"
            else f"{rec['worker_name']}, {STATUS_LABELS[status].lower()}, {wage_spoken}."
        )
        return {
            "ok": True,
            "intent": "attendance",
            "record": rec,
            "spoken_response": spoken,
            "message": f"Recorded {rec['worker_name']} ({rec['job_role']}) as {STATUS_LABELS[status]}.",
        }

    if action_type == "advance":
        if amount is None or float(amount) <= 0:
            raise ValueError("Valid positive advance amount is required.")
        adv = record_advance(
            worker_id=worker_id,
            amount=amount,
            advance_date=work_date,
            notes="Voice cash advance (clarified)",
            source="voice",
            raw_command=raw_text_or_default(raw_command, f"{amount} advance"),
            language=language,
            actor=actor,
            db_path=db_path,
        )
        amt_int = int(adv["amount"])
        amt_spoken = f"{amt_int:,} rupees" if adv["amount"] == amt_int else f"{adv['amount']:.2f} rupees"
        return {
            "ok": True,
            "intent": "advance",
            "record": adv,
            "spoken_response": f"{adv['worker_name']}, {amt_spoken} advance noted.",
            "message": f"Recorded {adv['amount_formatted']} advance for {adv['worker_name']} ({adv['job_role']}).",
        }

    raise ValueError(f"Unsupported clarification action_type: {action_type}")


def raw_text_or_default(raw_command: str, fallback: str) -> str:
    return raw_command.strip() or fallback
