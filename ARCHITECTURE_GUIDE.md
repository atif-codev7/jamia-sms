# Jamia Hamdard SMS — Architectural Guide & Workflow Overview
**Department of Computer Science & Engineering | School of Engineering Sciences & Technology (SEST)**  
*Capstone Project-II (BTCSE 701, 6 Credits) | Candidate: Atif Farooqui (2023-310-060)*  
*Supervisor: Ms. Gautami Tripathi*

---

## 1. System Overview

The **Departmental Academic Record, Result, Attendance & Self-Service Management System** replaces manual spreadsheets with a decoupled client-server web portal deployed on **Railway** (and runnable locally offline):
- **Streamlit Frontend (`app.py`, port 8501 / Railway `jamia-sms-web`):** Login screen, Faculty Dashboard (7 tabs), and Student Portal (6 tabs). Reads `JAMIA_API_URL` and `PUBLIC_API_URL` environment variables to connect cleanly to either local FastAPI or Railway's cloud backend.
- **FastAPI REST Backend (`main.py`, port 8000 / Railway `jamia-sms-api`):** JWT authentication, PBKDF2 password hashing, role-based access control (RBAC), Pydantic boundary validation, SGPA/attendance calculations, self-service views, `/health` & `/` readiness endpoints, and Meta WhatsApp / AI query assistant endpoints.
- **SQLAlchemy ORM (`PostgreSQL 18` in Cloud / `SQLite` Locally):** `normalize_database_url()` automatically adapts `postgres://` and `postgresql://` URLs to `postgresql+psycopg://` (`psycopg` v3 with `pool_pre_ping`), while defaulting locally to `sqlite:///./academic_records.db`. Four normalized tables (`students`, `users`, `courses`, `enrollments`) are auto-created and seeded on first startup (`Aarav Sharma`, `Diya Patel`, `Rohan Verma`).

```mermaid
flowchart LR
    Browser["Web Browser (Streamlit app.py / Railway jamia-sms-web)"] -->|"HTTPS / JSON + JWT Bearer"| API["FastAPI Backend (main.py / Railway jamia-sms-api)"]
    WhatsApp["WhatsApp Simulator / Meta Cloud API"] -->|"POST /webhook/whatsapp"| API
    API <-->|"SQLAlchemy ORM + psycopg v3"| DB[("PostgreSQL 18 (Railway Volume) / SQLite (Local)")]
    API -->|"Optional Reply Rewording"| Gemini["Google Gemini 2.5 Flash API"]
    API -->|"Outbound Reply + Bearer Token"| Meta["Meta Graph API v21.0"]
```

---

## 2. Security & Role-Based Access Control (RBAC)

- **Password Storage:** Salted PBKDF2-HMAC-SHA256 hashes (100,000 iterations) computed with Python's `hashlib`.
- **Session Tokens:** Signed `HS256` JWT bearer tokens (`PyJWT`) with expiration (`JWT_SECRET_KEY` read from environment, with a development fallback default).
- **Secrets Management:** `.env` is excluded via `.gitignore`; `.env.example` documents required keys (`DATABASE_URL`, `GEMINI_API_KEY`, `META_WHATSAPP_TOKEN`, `META_PHONE_NUMBER_ID`, `META_VERIFY_TOKEN`, `JWT_SECRET_KEY`), and Railway injects production credentials securely at runtime.
- **Endpoint Enforcement:**
  - Faculty-only CRUD, `/analytics/department`, and `/attendance/batch-register` require `require_faculty` (`HTTP 403` for students).
  - Student self-service routes (`/me/scorecard`, `/me/recovery-calculator`, `/me/admit-card`, `/me/no-dues`) derive identity strictly from the verified JWT payload.
  - Web Query Assistant (`POST /ai/chat`) requires `get_current_user` (`HTTP 401` when unauthenticated) and restricts student callers to their own scorecard, own attendance recovery calculation, and general illustrative FAQ responses (`HTTP 403` for department-wide shortages, department analytics, circular drafting, or peer records).
  - **WhatsApp Phone-Number RBAC (`WHATSAPP_ADMIN_NUMBERS`):** `POST /webhook/whatsapp` inspects the normalized sender phone number. Strictly allowlisted Faculty Admin numbers (`919334049043` default) hold full read+write execution privileges (add/delete student, enroll, mark attendance, update marks, and directly dispatch custom texts or pre-drafted notices to recipient numbers via chat). All other verified/unknown numbers (e.g., `918076149043`) receive `whatsapp_readonly` role enforcement—permitted to retrieve academic queries but deterministically blocked (`rbac_write_blocked`) from modifying any records or triggering broadcasts.
  - **Live Faculty Broadcast (`POST /broadcast/whatsapp`):** Protected by `require_faculty`; filters real PostgreSQL/SQLite student cohorts and sends notices directly through Meta Cloud API `v21.0`.

---

## 3. Query Assistant Design (Rule-Based Router + Optional Gemini Rewording)

The query assistant (`run_ai_tool_calling_agent` in `main.py`) uses deterministic routing backed by optional LLM phrasing:
1. Incoming text is lowercased and matched against fixed Python keyword lists across six branches (`query_attendance_shortages`, `calculate_attendance_recovery`, notice drafting `draft_*_notice`, `query_student_scorecard`, `compute_department_analytics`, and `academic_rulebook_faq` fallback).
2. The matched Python branch queries PostgreSQL or SQLite via SQLAlchemy and constructs a grounded deterministic reply.
3. If `GEMINI_API_KEY` is configured, that grounded reply is sent to `gemini-2.5-flash` (`timeout=12s`) for natural-language formatting; if unavailable or timed out, the locally built reply is returned unchanged as a zero-downtime fallback.

---

## 4. Attendance Recovery Derivation

For attended classes $A$ and held classes $H$, meeting the configured $75\%$ illustrative threshold requires $x$ consecutive attended lectures:

$$\frac{A + x}{H + x} \ge 0.75 \implies A + x \ge \frac{3}{4}H + \frac{3}{4}x \implies x = \max(0, \lceil 3H - 4A \rceil)$$

---

## 5. Illustrative Content Notice

The 75% attendance threshold, 10-point grade scale (`O=10` down to `F=0`), demonstration admit-card view, sample circular templates, and the Library/Accounts/Proctor items in the No-Dues view (only Practical Labs reads real stored attendance) are illustrative demonstration defaults, not verified official university regulations.

---

## 6. Verification Status

- **Automated Test Suite (`test_main.py`):** **37 out of 37 pytest cases** (`TC-01` through `TC-37`) passing against an isolated temporary SQLite database.
- **Live Cloud Deployment (`Railway production`):**
  - Web Portal: `https://jamia-sms-web-production.up.railway.app`
  - Backend API: `https://jamia-sms-api-production.up.railway.app` (`GET /health` verified `200 OK` with `"database": "postgresql"`)
  - Live WhatsApp Webhook verified end-to-end with Meta WhatsApp Cloud API (`GET` challenge + `POST` delivery `200 OK` via Graph API `v21.0`).
