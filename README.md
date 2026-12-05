# Departmental Academic Record, Result & Attendance Management System

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.32%2B-FF4B4B.svg)](https://streamlit.io/)
[![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0%2B-D71F00.svg)](https://www.sqlalchemy.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18-336791.svg)](https://www.postgresql.org/)
[![Railway](https://img.shields.io/badge/Deployed%20on-Railway-0B0D0E.svg)](https://railway.com/)
[![Pytest](https://img.shields.io/badge/Pytest-38%2F38%20Passed-brightgreen.svg)](https://pytest.org/)

**B.Tech Computer Science & Engineering — 7th Semester (Capstone Project-II: BTCSE 701, 6 Credits)**  
*Department of Computer Science & Engineering, School of Engineering Sciences & Technology (SEST)*  
**Jamia Hamdard, New Delhi - 110062**

---

## 🌐 Live Cloud Deployment (Railway — 24/7)

The system is deployed in production across three managed services inside the `jamia-sms` Railway project (`jamia-sms-web` + `jamia-sms-api` + `Postgres` 18):

| Service | Live URL | Purpose |
| :--- | :--- | :--- |
| **Web Portal (Streamlit)** | https://jamia-sms-web-production.up.railway.app | Faculty Dashboard (7 tabs) & Student Portal (6 tabs) |
| **REST API & Docs (FastAPI)** | https://jamia-sms-api-production.up.railway.app/docs | Interactive OpenAPI 3.1 / Swagger endpoint explorer |
| **API Health Check** | https://jamia-sms-api-production.up.railway.app/health | Verifies live database connectivity (`postgresql`) |
| **Meta WhatsApp Webhook** | `https://jamia-sms-api-production.up.railway.app/webhook/whatsapp` | Permanent 24/7 WhatsApp Cloud API callback |

---

## 📌 Overview

The **Departmental Academic Record, Result & Attendance Management System** is a full-stack, authenticated institutional web portal engineered to replace manual spreadsheets and fragmented departmental registers. It features:

- **FastAPI REST Backend ([main.py](main.py)):** High-speed asynchronous engine serving 20+ endpoints with auto-generated OpenAPI documentation and `/health` readiness probes.
- **SQLAlchemy 3NF Relational Database:** Four normalized tables (`students`, `users`, `courses`, `enrollments`) supporting both **PostgreSQL 18** (`psycopg` v3 in cloud) and **SQLite** ([academic_records.db](academic_records.db) locally) with foreign keys and cascade deletions.
- **Role-Based Access Control (RBAC):** Salted PBKDF2-HMAC password encryption (100,000 iterations) with signed JSON Web Tokens (JWT) and strict role enforcement across CRUD, analytics, and AI endpoints.
- **Academic Evaluation Engine:** Dynamic Credit-Weighted SGPA calculation adhering to Jamia Hamdard's illustrative 10-point scale.
- **Attendance Debarment Auditor:** Autonomous tracking against the illustrative 75% lecture threshold (Ordinance 15 demo gate), mathematically decoupled from academic marks.
- **Flagship Academic Suite:** Query Assistant with optional Google Gemini 2.5 Flash rewording, Meta WhatsApp Cloud API bot, attendance recovery simulator, digital admit cards with debarment locks, batch roll-call registers, and deadline broadcast hub.

---

## 🌟 Flagship Feature Suite (12 Capabilities)

| Feature | Description | Architecture / Implementation |
|:---|:---|:---|
| **1. AI Academic Assistant** | Natural language queries for shortages, scorecards, analytics, and rules. | RBAC-gated rule-based router + SQLAlchemy queries + optional Gemini 2.5 Flash synthesis. |
| **2. AI Notice Broadcast Hub** | Consolidates 10+ scattered college WhatsApp groups (Exam, Marksheet, Shortage, Timetable, Lab Viva, Placement, Admit Card, Scholarship/Fee, Hackathons, Hostel/Library) into targeted alerts. | Shared `/broadcast/templates` catalog + Gemini custom drafts + multi-channel dispatch with delivery receipts. |
| **3. Attendance Recovery Simulator** | Calculates consecutive lectures required to cross 75% threshold. | Mathematical solver: $x = \max(0, \lceil 3H - 4A \rceil)$ with interactive what-if slider. |
| **4. Digital Exam Admit Card** | Generates verifiable Hall Ticket; **Debars in Red** if attendance < 75%. | Ordinance 15 demo compliance gate with SHA-256 digital verification hash. |
| **5. 1-Click Grade Sheet Download** | Instant export of semester marks, SGPA, and attendance standing. | Formatted CSV / HTML export ready for physical filing. |
| **6. Digital No-Dues Clearance** | Four-way clearance matrix (Library, Accounts, Proctor, Practical Labs). | Live Practical Labs check tied to 75% attendance standing. |
| **7. 1-Click Daily Batch Register** | Faculty roll-call across entire batch in under 5 seconds. | Atomic batch transaction updating `classes_held` and `classes_attended`. |
| **8. Departmental Analytics & Charts** | Real-time KPI summary cards and subject performance bar charts. | Native `st.bar_chart` comparing internal, external, and attendance metrics. |
| **9. 1-Click Viva Demo Auto-Fill** | Pre-populates sample students, courses, and marks for quick demos. | Auto-seeded database state for fast examiner walkthroughs. |
| **10. 1-Click Sidebar Demo Logins** | Instant role switching between Faculty, Eligible Student, Debarred Student, and New Student. | Single-button JWT authentication with zero typing required. |
| **11. Digital Re-Evaluation System** | In-app scrutiny and marks grievance application portal. | Structured token generation (`JH-REV-2026-XXX`) for examination appeals. |
| **12. Jamia Emerald Branding** | Official university emerald green (`#006747`) and gold palette. | Custom CSS injection with responsive status badges and clean typography. |

---

## 🏗️ System Architecture

```mermaid
graph TD
    Client[Browser / Viva Examiner] -->|HTTPS| Streamlit[Streamlit Web Portal - Railway: jamia-sms-web]
    WhatsApp[WhatsApp Smartphone / Meta Cloud API] -->|POST /webhook/whatsapp| FastAPI[FastAPI REST Backend - Railway: jamia-sms-api]
    Streamlit -->|HTTP / JSON + JWT Bearer| FastAPI
    FastAPI -->|Input Validation| Pydantic[Pydantic v2 Schemas]
    FastAPI -->|SQLAlchemy ORM + psycopg v3| DB[(PostgreSQL 18 Cloud / SQLite Local)]
    FastAPI -->|Rule Router + Optional Reply Rewording| Gemini[Google Gemini 2.5 Flash API]
```

---

## 🧪 Automated Testing Suite (38/38 Passed)

The project includes an automated Pytest test suite ([test_main.py](test_main.py)) verifying all functional, mathematical, security, RBAC, and webhook behaviors:

| Test ID | Test Scenario | Verified Behavior | Status |
|:---:|:---|:---|:---:|
| `TC-01` | Valid Login | Issues signed JWT token | ✅ PASS |
| `TC-02` | Invalid Credentials | Rejects with HTTP 401 | ✅ PASS |
| `TC-03` | RBAC Isolation | Students blocked from admin routes (HTTP 403) | ✅ PASS |
| `TC-04` | Student Data Privacy | Students cannot read peer scorecards | ✅ PASS |
| `TC-05` | Student Onboarding | Auto title-cased names on registration | ✅ PASS |
| `TC-06` | Duplicate Enrollment | Rejects duplicate enrollment numbers (HTTP 400) | ✅ PASS |
| `TC-07` | Marks Ceiling Guard | Rejects marks exceeding course maximum | ✅ PASS |
| `TC-08` | Negative Marks Guard | Schema rejection for negative inputs (HTTP 422) | ✅ PASS |
| `TC-09` | Duplicate Course Reg | Prevents duplicate student-subject pairings | ✅ PASS |
| `TC-10` | Attendance Calculation | Accurate percentage calculation | ✅ PASS |
| `TC-11` | Attendance vs Grade | Shortage reported without corrupting grade | ✅ PASS |
| `TC-12` | Attendance Boundary | Attended cannot exceed held lectures | ✅ PASS |
| `TC-13` | Zero Lectures Safe | Zero classes held safely reports 'Unavailable' | ✅ PASS |
| `TC-14` | SGPA Math Verification | Exact credit-weighted math verified (SGPA = 9.09) | ✅ PASS |
| `TC-15` | Missing Records | Returns HTTP 404 Not Found cleanly | ✅ PASS |
| `TC-16` | Department Analytics | Calculates batch KPIs and course averages | ✅ PASS |
| `TC-17` | Attendance Recovery (Shortage) | Computes exact consecutive lectures needed (24 for Diya) | ✅ PASS |
| `TC-18` | Attendance Recovery (Buffer) | Calculates safe lecture buffer for eligible student | ✅ PASS |
| `TC-19` | Admit Card Unlocked | Unlocks verified Hall Ticket for eligible student | ✅ PASS |
| `TC-20` | Admit Card Debarment Gate | Locks and debars shortage student under Ordinance 15 | ✅ PASS |
| `TC-21` | Digital No-Dues Matrix | Four-way departmental clearance verification | ✅ PASS |
| `TC-22` | Batch Attendance Register | Increments held/attended counters atomically | ✅ PASS |
| `TC-23` | AI Chat Shortage Tool | Dispatches tool call and lists debarred candidates | ✅ PASS |
| `TC-24` | AI Chat Exam Notice Tool | Formats official Jamia Hamdard circular | ✅ PASS |
| `TC-25` | WhatsApp Webhook (XML) | Returns valid XML for mobile gateway fallback | ✅ PASS |
| `TC-26` | WhatsApp Webhook (JSON) | Delivers structured reply for phone simulator | ✅ PASS |
| `TC-27` | Meta WhatsApp Cloud API | GET verification challenge & POST payload | ✅ PASS |
| `TC-28` | Query Assistant Auth Guard | Unauthenticated `/ai/chat` rejected (`401`) | ✅ PASS |
| `TC-29` | Query Assistant & Analytics RBAC | Student blocked from dept shortages, analytics & peer records (`403`) | ✅ PASS |
| `TC-30` | Student Self-Service Query | `"Show my marks"` returns own scorecard only (`200`) | ✅ PASS |
| `TC-31` | WhatsApp Non-Admin Guard | Non-admin numbers strictly read-only (`rbac_write_blocked`) | ✅ PASS |
| `TC-32` | WhatsApp Admin Student Ops | Admin `919334049043` adds, enrolls, and deletes student | ✅ PASS |
| `TC-33` | WhatsApp Admin Marks & Att | Admin marks attendance and updates marks with validation | ✅ PASS |
| `TC-34` | Web AI Mutation RBAC | Student blocked (`403`) on write commands; Faculty succeeds | ✅ PASS |
| `TC-35` | Live Broadcast Endpoint | Faculty-only filtering & Meta WhatsApp Cloud dispatch | ✅ PASS |
| `TC-36` | Direct Chat Broadcast | Admin `919334049043` relays messages/notices via chat; non-admin blocked | ✅ PASS |
| `TC-37` | College-Group Notice Templates | Faculty fetches 10 group templates (`GET /broadcast/templates`), student `403`, WhatsApp routes placement/timetable drafts | ✅ PASS |
| `TC-38` | Zero-PII External AI Guard | Scorecards, shortages & recovery never sent to Gemini; non-personal FAQs/drafts still use Gemini | ✅ PASS |

---

## 📱 Live WhatsApp AI Chatbot Architecture

The system exposes a unified gateway at `POST /webhook/whatsapp` (and `GET /webhook/whatsapp` for Meta verification) compatible with both the **Official Meta WhatsApp Cloud API** and the built-in **Streamlit Phone Simulator**:

```text
[Student's Smartphone (WhatsApp)]
              │
              ▼
    [Meta WhatsApp Cloud API Gateway]
              │ (HTTPS POST over Internet — 24/7 Cloud)
              ▼
    [Railway API: https://jamia-sms-api-production.up.railway.app/webhook/whatsapp]
              │
              ▼
    [FastAPI Backend + Google Gemini 2.5 Flash + Railway PostgreSQL 18]
              │
              ▼
    [Meta Graph API v21.0 Response Delivered Back to Smartphone]
```

### Configuration (Meta Developer Portal):
1. In **Meta for Developers** (**WhatsApp ➔ Configuration**), set:
   - **Callback URL:** `https://jamia-sms-api-production.up.railway.app/webhook/whatsapp`
   - **Verify Token:** value configured in `META_VERIFY_TOKEN` (`jamia_secret_2026` default)
2. Under **Webhook fields**, subscribe to **`messages`**.
3. Text the Meta test number on WhatsApp (`+1 555-145-4689`): e.g., *"Who is debarred from exams?"* or *"What is Aarav's SGPA?"*
4. **Offline / Browser Simulator:** Open **Tab 7** in the web portal (or local Streamlit at `http://localhost:8501`) to test the exact webhook endpoint visually.

---

## 🚀 Quickstart Guide (Local Development & Cloud)

### 1. Prerequisites
- Python 3.10 or higher
- Git

### 2. Installation & Environment Setup
```bash
git clone https://github.com/atif-codev7/jamia-sms.git
cd jamia-sms

# Install dependencies
pip install -r requirements.txt

# Configure local secrets (edit values inside .env)
copy .env.example .env
```

### 3. Run Automated Tests
```bash
pytest test_main.py -v
```

### 4. Launch Locally on Windows

#### ⚡ Option A: 1-Click Full Stack + `ngrok` Tunnel
- **[`start_jamia_sms.bat`](start_jamia_sms.bat)**: Starts FastAPI (`8000`), Streamlit (`8501`), and `ngrok` in separate windows and opens the browser.
- **[`stop_jamia_sms.bat`](stop_jamia_sms.bat)**: Stops all running backend, frontend, and `ngrok` processes.

#### ⚡ Option B: Standard Local Launch (No `ngrok`)
- **[`run_jamia_sms.bat`](run_jamia_sms.bat)**, or run manually in two terminals:
```bash
# Terminal 1 (Backend)
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

# Terminal 2 (Frontend)
python -m streamlit run app.py --server.port 8501
```

- **Local Frontend Portal:** [http://localhost:8501](http://localhost:8501)
- **Local Swagger UI:** [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)

### 5. Cloud Deployment (Railway)
Both backend (`jamia-sms-api`) and frontend (`jamia-sms-web`) deploy directly from `main` using Railway Railpack:
- **Backend (`jamia-sms-api`)**: `python -m uvicorn main:app --host 0.0.0.0 --port $PORT` (healthcheck: `/health`, `DATABASE_URL=${{Postgres.DATABASE_URL}}`)
- **Frontend (`jamia-sms-web`)**: `python -m streamlit run app.py --server.port $PORT --server.address 0.0.0.0 --server.headless true --browser.gatherUsageStats false` (`JAMIA_API_URL=https://${{jamia-sms-api.RAILWAY_PUBLIC_DOMAIN}}`)

---

## 🔑 Demo Credentials

| Role | Username | Password | Access Scope |
|:---|:---:|:---:|:---|
| **Faculty** | `faculty` | `faculty123` | Full admin CRUD, analytics charts, batch roll-call, broadcast hub |
| **Student 1** | `aarav` | `student123` | Personal Scorecard (High marks, 85.45% attendance, **Admit Card Cleared**) |
| **Student 2** | `diya` | `student123` | Personal Scorecard (Good marks, 70% attendance, **Admit Card Debarred**) |
| **Student 3** | `rohan` | `student123` | Personal Scorecard (Newly added subject with 0 classes held) |

---

## 📄 Project Report
Academic project documentation formatted to Jamia Hamdard specifications is included:
- **PDF Report:** [`PROJECT_REPORT.pdf`](PROJECT_REPORT.pdf)
- **Word Document:** [`PROJECT_REPORT.docx`](PROJECT_REPORT.docx)
- **Markdown Version:** [`PROJECT_REPORT.md`](PROJECT_REPORT.md)
