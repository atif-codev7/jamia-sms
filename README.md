# Departmental Academic Record, Result & Attendance Management System

Backend API (`FastAPI`), web portal (`Streamlit`), and WhatsApp notification/query gateway built for Jamia Hamdard B.Tech CSE (7th Semester, Project-II: BTCSE 701).

The project combines centralized academic tracking (marks, credit-weighted SGPA, 75% attendance checks, batch roll-call) with an official 1-to-1 WhatsApp channel so college, exam, lab, placement, and club notices reach students directly without getting buried across multiple student WhatsApp groups.

---

## Live Deployment (Railway)

| Service | URL | Notes |
| :--- | :--- | :--- |
| Web Portal (Streamlit) | https://jamia-sms-web-production.up.railway.app | Faculty dashboard (7 tabs) and student portal (6 tabs) |
| REST API & OpenAPI Docs | https://jamia-sms-api-production.up.railway.app/docs | FastAPI interactive API docs |
| Health Check | https://jamia-sms-api-production.up.railway.app/health | Checks PostgreSQL connectivity |
| WhatsApp Webhook | `https://jamia-sms-api-production.up.railway.app/webhook/whatsapp` | Meta WhatsApp Cloud API (`v21.0`) callback |

---

## Repository Files

- `main.py` — FastAPI app, SQLAlchemy models (`PostgreSQL 18` / `SQLite`), PBKDF2 + JWT auth, RBAC checks, SGPA/attendance calculations, notice template catalog, WhatsApp Cloud API integration, and Gemini helper routes.
- `app.py` — Streamlit frontend with login screen, faculty dashboard, student portal, Broadcast Hub, and interactive WhatsApp webhook simulator.
- `test_main.py` — 38 automated Pytest cases (`TC-01` to `TC-38`).
- `requirements.txt` — Python dependencies.
- `.env.example` — Environment variables template for local development and Railway.

---

## Core Features

### Database & Validation
- Four normalized tables in `SQLAlchemy`: `students`, `users`, `courses`, and `enrollments` (with a unique `(student_id, course_code)` constraint).
- Pydantic validation rejects out-of-range marks (`internal > 40`, `external > 60`, negative values), duplicate enrollments, and invalid attendance (`classes_attended > classes_held`).
- Uses `PostgreSQL 18` via `psycopg` in production (`DATABASE_URL`) and defaults to local `SQLite` when `DATABASE_URL` is unset.

### Academic Evaluation & Portals
- **Credit-Weighted SGPA:** Uses a 10-point grading scale (`O=10` down to `F=0`) while keeping attendance shortage separate from subject grades.
- **75% Attendance Recovery Calculator:** Computes consecutive classes needed to cross 75% (`x = max(0, ceil(3H - 4A))`) or remaining safe lecture buffer, with an interactive what-if slider in the student portal.
- **Faculty Dashboard (7 Tabs):** Department analytics charts and shortage watchlist, student CRUD, course CRUD, 1-click daily batch roll-call (`/attendance/batch-register`), Broadcast Hub (`/broadcast/templates` and `/broadcast/whatsapp`), query/admin assistant, and WhatsApp gateway simulator.
- **Student Portal (6 Sub-Tabs):** Personal scorecard with CSV export, recovery simulator, demonstration admit-card eligibility view, 4-part No-Dues clearance view (`Practical Labs` checked against live attendance), demonstration re-evaluation form, and student-scoped query assistant.

### Notice Broadcast Hub & WhatsApp Bot
- **10 Consolidated Notice Templates:** Covers Exam Form & Late Fee, Marksheet Collection, Live 75% Attendance Shortage Warning, Class Timetable & Room Swap, Lab Viva & Assignment Deadlines, Training & Placement Drives, Admit Card & Exam Seating, Scholarship/Fee/No-Dues, Hackathons & Club Events, and Hostel/Library/Transport alerts, plus custom Gemini drafts.
- **Cohort Filtering:** Filters live database students by *All 7th Semester*, *Attendance Shortage (`<75%`)*, or *Dean's Honors (`SGPA >= 8.5`)*, and dispatches WhatsApp messages via Meta Cloud API `v21.0`.
- **Two-Way WhatsApp Channel (`POST /webhook/whatsapp`):** Students/read-only users can ask about marks, SGPA, attendance recovery, or general rules in a dedicated chat; whitelisted Faculty Admin numbers (`WHATSAPP_ADMIN_NUMBERS`) can also add/delete students or courses, enroll students, mark attendance, update marks, and send custom texts or circulars straight from WhatsApp chat.

---

## Privacy & Access Control Model

- **Authentication & Portal RBAC:** Passwords are stored using salted PBKDF2-HMAC-SHA256 (100,000 iterations) and signed with HS256 JWT tokens (`PyJWT`). Logged-in students receive `HTTP 403` on peer scorecards, department analytics, notice drafting, or write operations.
- **WhatsApp Phone RBAC:** Only numbers in `WHATSAPP_ADMIN_NUMBERS` (e.g., `919334049043`) can trigger DB edits or outbound WhatsApp sends. All other numbers are enforced as `whatsapp_readonly`.
- **Zero Student PII Sent to External AI:** Google Gemini never receives database credentials or SQL access. Personal student records (names, enrollment numbers, individual marks, SGPA, attendance shortage lists, and recovery counts) are retrieved from PostgreSQL and formatted strictly server-side without calling Gemini. Gemini is only invoked for non-personal requests (custom circular drafting, general rule explanations, and aggregate department statistics without student names).

---

## Scope & Demo Notes

- Configured academic rules (75% attendance cutoff, 10-point grading scale, demonstration admit-card view, Library/Accounts/Proctor clearance placeholders, and sample circular dates) are illustrative prototype values rather than official university circulars.
- `students` currently stores `enrollment_no`, `name`, `email`, and `semester` without per-student `phone` or `section` columns, so WhatsApp deliveries target explicit/configured recipient numbers (`WHATSAPP_DEMO_RECIPIENTS` or phone numbers typed in the broadcast UI/command).

---

## Running Locally & Testing

### Setup
```bash
git clone https://github.com/atif-codev7/jamia-sms.git
cd jamia-sms
pip install -r requirements.txt
copy .env.example .env   # or cp .env.example .env on Linux/macOS
```

### Run Backend & Frontend
```bash
# Terminal 1: FastAPI API
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

# Terminal 2: Streamlit UI
python -m streamlit run app.py --server.port 8501
```
- Local UI: `http://localhost:8501`
- Local Swagger Docs: `http://127.0.0.1:8000/docs`

### Run Automated Tests
```bash
pytest test_main.py -v
```
Runs **38 tests (`TC-01` to `TC-38`)** against an isolated temporary SQLite file (`test_academic_records.db`), covering auth, RBAC isolation, validation rules, SGPA/recovery formulas, batch roll-call, broadcast filtering, 10 notice templates, mocked Meta Cloud API calls, and the zero-PII Gemini isolation check (`TC-38`).

---

## Demo Login Accounts

| Role | Username | Password | Scope |
| :--- | :--- | :--- | :--- |
| Faculty | `faculty` | `faculty123` | Full admin CRUD, analytics, batch roll-call, broadcasts, assistant |
| Student 1 | `aarav` | `student123` | Eligible student (SGPA `9.09`, `85.45%` attendance) |
| Student 2 | `diya` | `student123` | Attendance shortage student (`70.0%` attendance, admits withheld) |
| Student 3 | `rohan` | `student123` | Student with `0` classes held edge case |
