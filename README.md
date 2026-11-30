# SITEVOICE AI

**Speak. Record. Calculate. Pay.**  
*Your entire construction workforce. Managed by your voice.*

SITEVOICE AI is a mobile-first, multilingual, voice-first construction attendance, cash advance tracking, and weekly wage management web application built for Indian construction site supervisors, maistries, and small contractors.

---

## 1. Problem Statement
Across small and mid-sized construction sites in India, daily-wage attendance and mid-week cash advances ("kharchi" / advances) are still tracked in paper muster notebooks or WhatsApp messages. On noisy, dusty, sunlit sites, supervisors have little time for tedious form-filling—leading to:
- Missing or disputed half-day vs. full-day attendance logs.
- Forgotten or double-deducted cash advances during Saturday evening wage settlements.
- Time-consuming manual calculations prone to arithmetic errors and worker trust disputes.

## 2. Proposed Solution
SITEVOICE AI turns natural spoken roll-call commands (mixed English with Tamil, Hindi, or Kannada terms) directly into structured SQLite records, enforces duplicate and ambiguity safeguards, tracks cash advances, computes exact paise-safe weekly net wages, and speaks final payouts aloud.

No external LLM or paid speech API keys are required to run the system.

## 3. Target Users
- Construction site supervisors and site maistries.
- Small and mid-sized building contractors.
- Daily-wage construction workers (Helpers, Masons, Painters, Electricians, Plumbers, Carpenters).
- Regional construction firms managing one or multiple active sites.

## 4. Product Workflow (Live Demo Flow)
1. **Launch & Explore**: Open the dashboard—5 sample workers and 4 prior days of attendance/advance history are pre-seeded automatically in SQLite.
2. **Start Site Log**: Tap **START SITE LOG** (or use the text-command fallback bar).
3. **Record Attendance by Voice**: Speak `"Raju full day, Lakshmi half day"` (or `"Raju poora din, Lakshmi aadha din"` / `"Raju muzhu naal, Lakshmi arai naal"`).
4. **Verify & Confirm**: The parser extracts worker names, roles, and attendance types, saves valid records, prevents duplicates, and speaks `"Raju, full day, 700 rupees. Lakshmi, half day, 300 rupees."`
5. **Ambiguity Safety**: If two workers share a first name (e.g., *Raju Mason* and *Raju Helper*), speaking `"Raju full day"` asks: `"Two workers named Raju found. Raju Mason or Raju Helper?"` and waits for clarification before saving.
6. **Record Cash Advance**: Speak `"Raju 300 advance"` (or `"Raju teen sau advance"` / `"Raju munnooru advance"`).
7. **Read Saturday Total**: Speak `"Read Saturday total"` or click **Read Saturday Total** in Weekly Wages to display and speak each worker's net payable amount.

## 5. Technology Stack
- **Frontend**: HTML5, CSS3, Vanilla JavaScript, Chart.js, Lucide Icons (responsive mobile-first dark-navy UI across 9 sections).
- **Backend**: Python 3.12, Flask 3.1, Gunicorn, deterministic multilingual NLU/NLP parser (`command_parser.py`, `assistant_service.py`), `numpy` & `scikit-learn` (`IsolationForest` anomaly engine in `anomaly_detector.py`).
- **Database**: SQLite with foreign keys, unique constraints (`(worker_id, attendance_date, site_id)` and `(worker_id, site_id, period_start, period_end)`), WAL mode persistence, and immutable unified audit trail (`audit_logs` + `attendance_audit_logs` + `activity_logs`).
- **Voice**: Browser Web Speech API (`SpeechRecognition` / `webkitSpeechRecognition`) for `en-IN`, `ta-IN`, `hi-IN`, `kn-IN` and `SpeechSynthesis` API for spoken responses, paired with an always-available text-command fallback.
- **Deployment**: Docker, Docker Compose, Gunicorn, Render-compatible (`PORT=3000`).

## 6. Architecture
```text
├── app.py                   # Flask REST API, session/RBAC security & SPA server
├── manage_admin.py          # Safe CLI utility to create or reset a local Admin account
├── database.py              # SQLite schema, migrations, transactions, Decimal/paise helpers, demo seeding
├── audit_service.py         # Unified immutable SQLite audit trail, KPIs, sanitization & scoped filtering
├── worker_service.py        # Worker CRUD, search, site association, profile history, role-based disambiguation
├── attendance_service.py    # Full/half/absent logging, EOD daily site summary, duplicate guard, LIFO undo
├── advance_service.py       # Cash advance ledger, edits, deletions, per-worker totals
├── wage_calculator.py       # Paise-safe weekly wage engine, DuplicatePaymentError & payout speech
├── analytics_service.py     # Real-time workforce SQL analytics (absences, half-days, advances)
├── anomaly_detector.py      # Statistical + rule + scikit-learn IsolationForest anomaly detection & review
├── assistant_service.py     # Read-only conversational AI contractor & financial assistant
├── financial_service.py     # Financial dashboard KPIs, cash planning, site comparison & What-If simulator
├── report_service.py        # Formula-safe CSV & Excel (.xlsx) exports across 7 report types
├── command_parser.py        # Deterministic multilingual NLP, script & number-word normalizer
├── render.yaml              # Render Blueprint (Gunicorn, /api/health, persistent disk)
├── templates/               # login.html + responsive SPA index.html + printable payout sheet
├── static/
│   ├── css/style.css        # High-contrast dark-navy theme, mobile breakpoints & print stylesheet
│   └── js/                  # api.js, voice.js, charts.js, app.js
├── tests/                   # 10 test modules covering auth, RBAC, audit, exports, AI, finance & 5-language NLU
├── Dockerfile               # Production Gunicorn container definition
├── docker-compose.yml       # Single-command compose config with persistent volume
├── .dockerignore            # Excludes DBs, caches, and tests from container image
└── .env.example             # Optional environment variables (zero secrets required)
```

## 7. Voice Processing Approach
1. **Browser Capture**: Web Speech API captures speech in `en-IN`, `ta-IN`, `hi-IN`, or `kn-IN`.
2. **Multilingual Normalization**: `command_parser.py` translates Devanagari, Tamil, and Kannada Unicode scripts, digits, regional attendance phrases (`poora din`, `aadha din`, `muzhu naal`, `arai naal`, `poorthi dina`, `ardha dina`), and regional number words (`teen sau`, `munnooru`, `mooru nooru`, `dedh sau`, `dhai sau`).
3. **Deterministic Classification**: Distinguishes control intents (`cancel last entry`, `read saturday total`, `read attendance summary`), contractor questions (`Who is absent today?`, `How much advance did Raju receive?`), corrections (`change raju to half day`), cash advances, and batch/combo attendance clauses—ignoring background chatter without a valid worker and action keyword.
4. **Safety Guards**: Rejects negative/zero amounts and invalid dates, blocks duplicate daily attendance per worker per date per site, requires confirmation on duplicate same-day voice advances or low-confidence (`< 0.65`) speech, and pauses on ambiguous/unclear worker names for explicit supervisor clarification.

## 7B. Workforce Analytics & AI Contractor Assistant
- **Workforce Analytics (`analytics_service.py` / `GET /api/analytics`)**: Computes real-time insights directly from SQLite records: frequent absenteeism (`>= 2` absent days or `>= 30%` absence rate), heavy half-day patterns, unlogged active workers, unusual cash advances (`> 50%` of weekly gross earnings, negative net balance, single advances `> 2×` daily rate, or multiple advances on one day), and duplicate-integrity verification.
- **AI Contractor Assistant (`assistant_service.py` / `POST /api/assistant/ask` & `POST /api/assistant/reset`)**: Deterministic, strictly read-only conversational NLU assistant (zero external LLM API required; never runs arbitrary SQL or modifies records). Supports:
  - **Attendance Queries**: absent today/yesterday, present count, yesterday's breakdown table, half-day workers, and 7-day trend charts.
  - **Worker Queries**: registered/active counts, full roster tables, highest-paid worker, and daily wage lookups.
  - **Financial & Analytics Queries**: today's total advance, worker advance history (including Tamil/Hindi/Kannada queries like `"Raju ku evlo advance kuduthirukkom?"`), weekly payout totals, highest advance deduction, weekly wage comparisons (this week vs. last week), frequent absences, irregular attendance, and unusual advances.
  - **Conversation Memory**: Session-scoped pronoun resolution (`"Who is absent today?"` → `"What is his daily wage?"`) with one-click reset.

## 7C. Anomaly Detection Methodology & Limitations (`anomaly_detector.py`)
SITEVOICE AI combines three clearly separated anomaly detection layers and exposes them in the **AI Insights** section (`GET /api/anomalies`, `POST /api/anomalies/review`):
1. **Attendance Self-Baseline Rules & Statistics**: Evaluates each worker strictly against their *own* historical attendance score (`full_day=1.0`, `half_day=0.5`, `absent=0.0`), requiring at least 5 historical records before checking for sudden decreases (`>= 0.40` drop), repeated half-days, pattern shifts, or unusual absences. Workers with different baseline schedules are never compared unfairly.
2. **Cash Advance Outlier Detection**: Uses leave-one-out z-score (`>= 2.0`) and IQR (`Q3 + 1.5×IQR`) statistical thresholds when a worker has `>= 4` advance transactions, and falls back explicitly to deterministic rules (`> 2× daily wage`, negative weekly net balance, identical amounts within 24 hours) when history is insufficient.
3. **Wage Cross-Checking**: Recomputes expected attendance wages, detects rate-change mismatches, verifies `payout_statuses` against recalculated net payables, and flags week-over-week gross variations (`>= 40%`).
4. **Isolation Forest ML (`scikit-learn`)**: Only trains `IsolationForest` on `[attendance_score, wage_ratio, advance_ratio]` feature vectors when `>= 20` worker-day records exist with non-degenerate variance; otherwise ML training is skipped and reported transparently as `insufficient_data`.
5. **Explainability & Human-in-the-Loop**: Every alert explains *what happened*, *affected worker*, *why flagged*, *supporting data*, and *recommended check* in neutral, non-accusatory language. Contractors can mark alerts `reviewed`, `dismissed`, add notes, and inspect original records—anomalies never auto-modify financial or attendance data.
6. **Limitation**: Unsupervised anomaly detection flags statistical deviations for human verification rather than ground-truth labeled errors; predictive precision/recall cannot be claimed without labeled historical site audit datasets.

## 7D. Unified Audit History & Security (`audit_service.py`)
- **Immutable SQLite Audit Trail (`audit_logs`)**: Automatically logs attendance create/edit/delete, advance create/edit/delete, weekly wage calculations, payout status updates, worker lifecycle events, site updates/assignments, user management, and login/logout actions in the same SQLite transaction whenever mutating records.
- **Dashboard KPIs & Filtering (`GET /api/audit/logs`)**: Displays total actions recorded, attendance created/edited/deleted, advances modified, and wage/payout changes, with filtering by date range, user, action, record type, site, and search keywords, plus a read-only details modal (`Previous Values` vs. `Updated Values`).
- **Privacy & RBAC**: `ADMIN` can inspect global and site-level audit logs; `SUPERVISOR` is strictly scoped to assigned sites (`403` on unauthorized sites). Sensitive fields (`password`, `password_hash`, tokens, secrets) are stripped before storage, and no edit or delete endpoint exists for audit logs.

## 8. Wage Calculation Methodology
All monetary calculations use exact integer paise (`1 INR = 100 paise`) and Python `Decimal` rounding (`ROUND_HALF_UP`) to eliminate floating-point drift:
- `Full-day earnings = Daily wage × Full days`
- `Half-day earnings = Daily wage × Half days × 0.5`
- `Gross earnings = Full-day earnings + Half-day earnings`
- `Net payable = Gross earnings − Total advances in period`

## 9. Market Opportunity
India's construction sector employs tens of millions of daily-wage and informal site workers across residential, commercial, and infrastructure projects. Small and mid-tier contractors remain underserved by heavy desktop ERP software that requires English literacy and dedicated data-entry staff. A voice-first, zero-training mobile tool directly targets this operational gap.

## 10. Business Model (Proposed)
- **Freemium Site Tier**: Free single-site usage for small contractors (up to 15 workers).
- **Contractor Pro Subscription**: Monthly per-site plan for multi-site management, cloud backup, WhatsApp/PDF payslip sharing, and contractor export packs.
- **Enterprise / Builder Tier**: Multi-project consolidation, biometric/UPI payout integration, and supervisor audit trails.

## 11. Launch Strategy
1. Pilot directly with local residential contractors and site maistries in Bengaluru/Chennai/Tier-2 hubs to refine regional dialect vocabulary.
2. Distribute as an installable mobile web app (PWA-friendly) requiring zero app-store friction.
3. Partner with building material suppliers and labour contractor networks for grassroots adoption.

## 12. Risks and Limitations (Honest Assessment)
- **Browser Compatibility**: Browser `SpeechRecognition` is supported primarily in Chromium-based browsers (Chrome, Edge, Android Chrome). Firefox and some iOS browsers lack `SpeechRecognition` support—handled via the built-in **text-command fallback** and **one-tap roll-call buttons**.
- **Microphone & HTTPS Constraints**: Browsers block microphone access on insecure `http://` non-localhost origins. Production deployments must serve over HTTPS.
- **Internet Dependency of Browser STT**: Chrome's Web Speech API sends audio to Google's browser speech service and requires an active internet connection. When offline or on weak site networks, supervisors can use the text-command bar or one-tap buttons seamlessly.
- **High Ambient Noise**: Heavy machinery on construction sites can reduce STT accuracy; the optional *"Preview uncertain text before save"* toggle and *Cancel Last Entry* mitigate misrecognitions.

## 13. Future Development
- Offline on-device Whisper / Vosk speech recognition for zero-connectivity basements and rural sites.
- Direct UPI payout links & WhatsApp wage slip PDFs for workers.
- Photo/geolocation check-in verification and multi-supervisor role permissions.

## 14. Phase 5: Financial Intelligence & Smart Contractor Decision Support
- **Financial Dashboard (`GET /api/finance/dashboard`)**: Real-time SQLite KPIs covering total labour cost, advances given, outstanding advances, net wages payable, paid vs unpaid wages, monthly summaries, and 4-week historical expense trends using integer-paise / `Decimal` math in `financial_service.py`.
- **Single Wage Calculation Source**: Weekly wage liability reuses `calculate_weekly_wages()` from `wage_calculator.py` so advances are never double-counted or mismatched.
- **Cash Planning Separation**: Clearly separates actual unpaid wage obligations and unsettled advances (`ACTUAL`) from transparent next-period projections (`ESTIMATE` with documented worker count × 6 days × observed attendance rate basis).
- **Site-Wise Cost Comparison (`GET /api/finance/sites`)**: Compares weekly gross, monthly gross, active headcount, paid/unpaid totals, and highlights the highest-cost construction site.
- **Read-Only What-If Cost Simulator (`POST /api/finance/simulate`)**: Simulates adding/removing workers, changing daily wage rates (% or fixed ₹), working days, and attendance rate without writing any records to SQLite (`saved_to_db: false`).
- **Voice Financial Assistant**: Supports natural-language financial queries including *"How much money do I need for this week's wages?"*, *"How much advance did I give Raju?"*, *"Show my monthly labour expenses."*, *"Which site costs me more?"*, and *"How much money is still unpaid?"*.
- **Payment Safety Guardrails**: Rejects duplicate `paid` payout records with `DuplicatePaymentError` (`HTTP 409`) unless explicitly overridden, and requires confirmation before toggling wage payment status in the UI.

## 15. Database Structure
All tables reside in SQLite (`SITEVOICE_DB_PATH`, defaulting to `data/sitevoice.db`) with `PRAGMA foreign_keys = ON` and integer-paise monetary columns:
- `sites`: Construction site metadata (`id`, `name`, `location`, `supervisor_name`, `is_active`, `created_at`).
- `workers`: Registered workforce (`worker_code`, `site_id`, `full_name`, `spoken_name`, `job_role`, `daily_wage_paise`, `is_active`).
- `attendance`: Daily attendance logs (`worker_id`, `site_id`, `attendance_date`, `status` in `full_day`/`half_day`/`absent`, `wage_earned_paise`, `source`, `raw_command`) with `UNIQUE (worker_id, attendance_date, site_id)`.
- `advances`: Cash advance ledger (`worker_id`, `site_id`, `amount_paise`, `advance_date`, `notes`, `source`, `raw_command`).
- `payout_statuses`: Weekly settlement tracking (`worker_id`, `site_id`, `period_start`, `period_end`, `status` in `pending`/`paid`, `paid_amount_paise`, `paid_at`) with `UNIQUE (worker_id, site_id, period_start, period_end)`.
- `activity_logs`: Chronological audit trail (`site_id`, `action_type`, `summary`, `raw_voice_text`, `language`, `metadata_json`, `created_at`).
- `anomaly_reviews`: Supervisor alert triage state (`alert_key`, `site_id`, `worker_id`, `category`, `severity`, `review_status`, `review_notes`).
- `users`: Authenticated accounts (`username`, `full_name`, `email`, `password_hash`, `role` in `ADMIN`/`SUPERVISOR`, `is_active`).
- `user_site_assignments`: Multi-site permissions mapping (`user_id`, `site_id`, `assigned_by_user_id`).
- `attendance_audit_logs`: Attendance change history (`worker_id`, `action` in `CREATE`/`UPDATE`/`DELETE`, `previous_status`, `new_status`, `previous_wage_paise`, `new_wage_paise`, `changed_by_user_id`, `changed_by_username`, `changed_by_role`, `created_at`).
- `audit_logs`: Unified immutable audit trail across attendance, advances, wages, payouts, workers, sites, users, and authentication (`user_id`, `username`, `user_role`, `action`, `record_type`, `record_id`, `site_id`, `previous_values_json`, `updated_values_json`, `summary`, `source`, `created_at`).
- `login_attempts`: Failed login tracking for rate limiting (`identifier`, `attempted_at`, `succeeded`).

## 16. API Overview
- **Auth & Users**: `GET /login`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/change-password`, `GET /api/auth/me`, `GET/POST /api/users`, `PUT /api/users/<id>`
- **Health, Sites & Summary**: `GET /api/health`, `GET/POST /api/sites` (`?search=`, `?status=`), `PUT /api/sites/<id>`, `POST /api/sites/<id>/assign`, `GET /api/dashboard`, `GET /api/summary/daily`, `GET /api/activity`, `POST /api/demo/reset`
- **Voice & NLU**: `POST /api/voice/parse`, `POST /api/voice/command`, `POST /api/voice/clarify`
- **Workers & Attendance**: `GET/POST /api/workers`, `GET/PUT/DELETE /api/workers/<id>`, `GET/POST /api/attendance`, `DELETE /api/attendance/<id>`, `POST /api/attendance/cancel-last`
- **Audit History (Read-Only)**: `GET /api/audit/logs`, `GET /api/audit/attendance`
- **Advances & Wages**: `GET/POST /api/advances`, `PUT/DELETE /api/advances/<id>`, `GET /api/wages/weekly`, `POST /api/wages/payout-status`, `GET /api/wages/payout-speech`
- **AI, Finance & Exports**: `POST /api/assistant/ask`, `POST /api/assistant/reset`, `GET /api/analytics`, `GET /api/anomalies`, `POST /api/anomalies/review`, `GET /api/anomalies/source/<table>/<id>`, `GET /api/finance/dashboard`, `GET /api/finance/sites`, `POST /api/finance/simulate`, `GET /api/reports/export/<daily_attendance|weekly_attendance|monthly_attendance|weekly_wages|advances|site_expenses|worker_history>?format=csv|xlsx`

---

## Installation & Quick Start (Local Python)
```bash
pip install -r requirements.txt
python app.py
```
Open `http://localhost:3000`. No `.env` file or paid API keys are required (`FLASK_ENV=production` disables debug mode; `.env.example` documents `PORT`, `SITEVOICE_DB_PATH`, `SECRET_KEY`, and `SESSION_COOKIE_SECURE`).

## Safe Local Demo Admin Setup / Reset
To create or reset an Admin account without deleting existing users or site data:
```bash
python manage_admin.py --username demo_admin --email demo.admin@sitevoice.local --generate-password
```
Or update the existing `admin` user email and generate a temporary password:
```bash
python manage_admin.py --username admin --email your-email@example.com --generate-password
```
Sign in with the generated temporary password and immediately update it inside **Profile → Change Password**.

## Docker Instructions (Fresh Clone)
```bash
docker compose up --build
```
Open `http://localhost:3000`. SQLite data persists across container restarts via the `sitevoice_data` Docker volume (`/app/data/sitevoice.db`).

## Render Production Deployment (`render.yaml`)
1. Push the repository to GitHub (confirm `.gitignore` excludes `.env`, `data/`, `*.db`, `__pycache__/`, and virtual environments).
2. In Render Dashboard, choose **New + → Blueprint** and select the repository (`render.yaml` is auto-detected).
3. `render.yaml` configures:
   - **Start command**: `gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 60 app:app`
   - **Health check**: `/api/health`
   - **Production security**: `FLASK_ENV=production` (debug off), generated `SECRET_KEY`, `SESSION_COOKIE_SECURE=true` (HTTPS)
   - **Persistent SQLite Disk**: 1 GB disk mounted at `/var/data` (`SITEVOICE_DB_PATH=/var/data/sitevoice.db`) on a paid Starter plan so records survive redeployments. Note: Render's free web tier has an ephemeral filesystem where SQLite resets on restart unless paired with a persistent disk or migrated to Render PostgreSQL.
4. Retrieve the initial generated `SITEVOICE_ADMIN_PASSWORD` from Render Environment settings after deploy and change it immediately from **Profile → Change Password**.

## Running Automated Tests
```bash
python -m unittest discover -s tests -v
```
Runs the full automated suite (`test_sitevoice.py`, `test_assistant.py`, `test_anomalies.py`, `test_finance.py`, `test_e2e_phase6.py`).
