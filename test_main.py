import os
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from main import Base, app, get_db, seed_fictional_data

TEST_DB_FILE = "./test_academic_records.db"
TEST_DATABASE_URL = f"sqlite:///{TEST_DB_FILE}"

test_engine = create_engine(
    TEST_DATABASE_URL, connect_args={"check_same_thread": False}
)
TestingSessionLocal = sessionmaker(
    autocommit=False, autoflush=False, bind=test_engine
)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(autouse=True)
def setup_clean_test_db():
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    with TestingSessionLocal() as db:
        seed_fictional_data(db)
    yield
    Base.metadata.drop_all(bind=test_engine)
    test_engine.dispose()
    if os.path.exists(TEST_DB_FILE):
        try:
            os.remove(TEST_DB_FILE)
        except OSError:
            pass


client = TestClient(app)


def get_auth_headers(username: str, password: str) -> dict:
    res = client.post(
        "/auth/login", json={"username": username, "password": password}
    )
    assert res.status_code == 200
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# TC-01: Successful login with valid credentials
def test_01_valid_login():
    res = client.post(
        "/auth/login", json={"username": "faculty", "password": "faculty123"}
    )
    assert res.status_code == 200
    assert res.json()["role"] == "faculty"
    assert "access_token" in res.json()


# TC-02: Failed login with invalid credentials
def test_02_invalid_login():
    res = client.post(
        "/auth/login", json={"username": "faculty", "password": "wrongpassword"}
    )
    assert res.status_code == 401


# TC-03: Student blocked from faculty-only endpoints
def test_03_student_blocked_from_faculty_routes():
    headers = get_auth_headers("aarav", "student123")
    res = client.post(
        "/courses",
        headers=headers,
        json={
            "code": "BTCSE-999",
            "title": "Unauthorized Course",
            "credits": 3,
            "max_internal": 40,
            "max_external": 60,
        },
    )
    assert res.status_code == 403


# TC-04: Student cannot access another student's scorecard
def test_04_student_isolated_scorecard():
    headers = get_auth_headers("aarav", "student123")
    # Student trying to hit faculty student lookup for Diya (ID 2) gets 403
    res_other = client.get("/students/2", headers=headers)
    assert res_other.status_code == 403

    # /me/scorecard strictly returns Aarav's own record from JWT token
    res_me = client.get("/me/scorecard", headers=headers)
    assert res_me.status_code == 200
    assert res_me.json()["student"]["name"] == "Aarav Sharma"


# TC-05: Successful student creation by faculty
def test_05_create_student_success():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/students",
        headers=headers,
        json={
            "enrollment_no": "ENR-2023-104",
            "name": "kabir khan",
            "email": "kabir@example.edu",
            "semester": 7,
        },
    )
    assert res.status_code == 201
    assert res.json()["name"] == "Kabir Khan"  # Title-cased automatically


# TC-06: Duplicate student enrollment number rejected
def test_06_duplicate_student_rejected():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/students",
        headers=headers,
        json={
            "enrollment_no": "ENR-2023-101",
            "name": "Duplicate User",
            "email": "unique_dup@example.edu",
            "semester": 7,
        },
    )
    assert res.status_code == 400


# TC-07: Marks above configured course maximum rejected (40 internal / 60 external)
def test_07_marks_above_maximum_rejected():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/enrollments",
        headers=headers,
        json={
            "student_id": 2,
            "course_code": "BTCSE-DED51",
            "internal_marks": 45.0,  # Exceeds max_internal=40
            "external_marks": 50.0,
            "classes_held": 20,
            "classes_attended": 18,
        },
    )
    assert res.status_code == 400
    assert "Internal marks" in res.json()["detail"]


# TC-08: Negative marks rejected by Pydantic validation
def test_08_negative_marks_rejected():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/enrollments",
        headers=headers,
        json={
            "student_id": 2,
            "course_code": "BTCSE-DED51",
            "internal_marks": -5.0,
            "external_marks": 40.0,
            "classes_held": 20,
            "classes_attended": 15,
        },
    )
    assert res.status_code == 422


# TC-09: Duplicate student-course enrollment rejected
def test_09_duplicate_enrollment_rejected():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/enrollments",
        headers=headers,
        json={
            "student_id": 1,
            "course_code": "BTCSE-702",  # Aarav is already enrolled in BTCSE-702
            "internal_marks": 30.0,
            "external_marks": 50.0,
            "classes_held": 30,
            "classes_attended": 25,
        },
    )
    assert res.status_code == 400


# TC-10: Attendance percentage calculated accurately
def test_10_attendance_percentage_calculation():
    headers = get_auth_headers("aarav", "student123")
    scorecard = client.get("/me/scorecard", headers=headers).json()
    java_enr = next(
        e for e in scorecard["enrollments"] if e["course_code"] == "BTCSE-702"
    )
    # 36 / 40 * 100 = 90.0%
    assert java_enr["attendance_percentage"] == 90.0
    assert java_enr["attendance_eligibility"] == "Eligible"


# TC-11: Attendance eligibility (<75% Shortage) is separate from academic grade
def test_11_attendance_shortage_does_not_force_f_grade():
    headers = get_auth_headers("diya", "student123")
    scorecard = client.get("/me/scorecard", headers=headers).json()
    adbms_enr = next(
        e for e in scorecard["enrollments"] if e["course_code"] == "BTCSE-704"
    )
    # 24 / 40 = 60.0% (<75% -> Shortage), but marks 32+42=74 -> Grade 'A' preserved
    assert adbms_enr["attendance_percentage"] == 60.0
    assert adbms_enr["attendance_eligibility"] == "Shortage"
    assert adbms_enr["grade"] == "A"


# TC-12: Classes attended cannot exceed classes held
def test_12_classes_attended_exceeding_held_rejected():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/enrollments",
        headers=headers,
        json={
            "student_id": 2,
            "course_code": "BTCSE-703",
            "internal_marks": 30.0,
            "external_marks": 40.0,
            "classes_held": 20,
            "classes_attended": 25,
        },
    )
    assert res.status_code == 400


# TC-13: Zero classes held does not cause division by zero
def test_13_zero_classes_held_safe():
    headers = get_auth_headers("rohan", "student123")
    scorecard = client.get("/me/scorecard", headers=headers).json()
    dec_enr = scorecard["enrollments"][0]
    assert dec_enr["classes_held"] == 0
    assert dec_enr["attendance_percentage"] is None
    assert dec_enr["attendance_eligibility"] == "Unavailable"


# TC-14: Credit-weighted SGPA verified manually against expected math
def test_14_sgpa_manual_verification():
    headers = get_auth_headers("aarav", "student123")
    scorecard = client.get("/me/scorecard", headers=headers).json()
    # Aarav's seeded marks:
    # BTCSE-702 (4 cr): 36+54 = 90% -> O (10 GP) -> 4 * 10 = 40
    # BTCSE-704 (4 cr): 34+48 = 82% -> A+ (9 GP) -> 4 * 9  = 36
    # BTCSE-DED51 (3 cr): 32+45 = 77% -> A (8 GP) -> 3 * 8 = 24
    # Total = 100 / 11 credits = 9.09
    assert scorecard["total_credits_enrolled"] == 11
    assert scorecard["sgpa"] == 9.09


# TC-15: Missing records return 404 Not Found
def test_15_missing_record_returns_404():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.get("/students/9999", headers=headers)
    assert res.status_code == 404


# TC-16: Department analytics calculates batch KPIs and course performance
def test_16_department_analytics():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.get("/analytics/department", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["total_students"] == 3
    assert data["total_courses"] >= 4
    assert data["average_sgpa"] > 0
    assert data["eligible_count"] >= 1
    assert data["shortage_count"] >= 1
    assert len(data["course_performance"]) >= 4


# TC-17: Attendance recovery calculator computes exact consecutive classes needed for shortage
def test_17_attendance_recovery_shortage():
    headers = get_auth_headers("diya", "student123")
    res = client.get("/me/recovery-calculator", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["student_name"] == "Diya Patel"
    assert data["overall_attendance_eligibility"] == "Shortage"
    assert data["overall_consecutive_needed"] > 0
    assert data["overall_buffer_can_miss"] == 0
    # In BTCSE-704, Diya attended 24 of 40 (60%). Needed = ceil(3*40 - 4*24) = 24
    adbms = next(c for c in data["courses"] if c["course_code"] == "BTCSE-704")
    assert adbms["consecutive_classes_needed"] == 24
    assert adbms["status"] == "Shortage"


# TC-18: Attendance recovery calculator provides buffer classes for eligible student
def test_18_attendance_recovery_eligible_buffer():
    headers = get_auth_headers("aarav", "student123")
    res = client.get("/me/recovery-calculator", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["overall_attendance_eligibility"] == "Eligible"
    assert data["overall_consecutive_needed"] == 0
    assert data["overall_buffer_can_miss"] >= 0


# TC-19: Digital Admit Card gate unlocks for eligible student (Aarav)
def test_19_admit_card_eligible_unlocked():
    headers = get_auth_headers("aarav", "student123")
    res = client.get("/me/admit-card", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["is_eligible"] is True
    assert "ELIGIBLE" in data["status_text"]
    assert data["debarment_reason"] is None
    assert len(data["enrolled_courses"]) == 3
    assert data["qr_verification_hash"] is not None


# TC-20: Digital Admit Card gate locks and debars student with shortage (Diya)
def test_20_admit_card_shortage_debarred():
    headers = get_auth_headers("diya", "student123")
    res = client.get("/me/admit-card", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["is_eligible"] is False
    assert "DEBARRED" in data["status_text"]
    assert "Ordinance 15" in data["debarment_reason"]
    assert data["hall_ticket_no"] == "WITHHELD-SHORTAGE"


# TC-21: Digital No-Dues clearance status check
def test_21_digital_no_dues_clearance():
    headers = get_auth_headers("aarav", "student123")
    res = client.get("/me/no-dues", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["library"]["cleared"] is True
    assert data["accounts"]["cleared"] is True
    assert data["is_all_cleared"] is True


# TC-22: Batch attendance register increments classes correctly
def test_22_batch_attendance_register():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/attendance/batch-register",
        headers=headers,
        json={
            "course_code": "BTCSE-702",
            "records": [
                {"student_id": 1, "is_present": True},
                {"student_id": 2, "is_present": False},
            ],
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["course_code"] == "BTCSE-702"
    assert data["total_records_updated"] == 2
    assert data["present_count"] == 1
    assert data["absent_count"] == 1


# TC-23: AI Chat assistant answers shortage queries via authenticated faculty access
def test_23_ai_chat_shortage_tool():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/ai/chat",
        headers=headers,
        json={"message": "Who is debarred due to attendance shortage?"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["tool_called"] == "query_attendance_shortages"
    assert "Diya Patel" in data["reply"]
    assert "Ordinance 15" in data["reply"]


# TC-24: AI Chat assistant drafts illustrative exam form notice (faculty access)
def test_24_ai_chat_exam_notice_tool():
    headers = get_auth_headers("faculty", "faculty123")
    res = client.post(
        "/ai/chat",
        headers=headers,
        json={"message": "Draft exam form submission deadline notice"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["tool_called"] == "draft_exam_form_notice"
    assert "JAMIA HAMDARD" in data["reply"].upper()
    assert "LATE" in data["reply"].upper()


# TC-25: WhatsApp Webhook returns valid XML for mobile gateway fallback
def test_25_whatsapp_webhook_twiml():
    res = client.post(
        "/webhook/whatsapp",
        data={"Body": "Who is debarred due to attendance shortage?", "From": "whatsapp:+919876543210"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert "application/xml" in res.headers["content-type"]
    assert "<Response>" in res.text
    assert "<Message>" in res.text
    assert "Diya Patel" in res.text


# TC-26: WhatsApp Webhook returns JSON for web chat simulator
def test_26_whatsapp_webhook_json():
    res = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "What is Aarav's SGPA?", "From": "whatsapp:+919876543210"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "delivered"
    assert "Aarav Sharma" in data["reply"]
    assert "<Response>" in data["twiml_xml"]


# TC-27: Meta WhatsApp Cloud API GET verification challenge & POST message
def test_27_meta_whatsapp_cloud_api():
    # 1. Test GET challenge verification
    res_get = client.get(
        "/webhook/whatsapp?hub.mode=subscribe&hub.challenge=1158201444&hub.verify_token=jamia_secret_2026"
    )
    assert res_get.status_code == 200
    assert res_get.text == "1158201444"

    # 2. Test POST Meta JSON webhook payload
    meta_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "100654321098765",
                "changes": [
                    {
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550253483",
                                "phone_number_id": "106540352242522",
                            },
                            "messages": [
                                {
                                    "from": "919334049043",
                                    "id": "wamid.HBgLM...",
                                    "timestamp": "1732345678",
                                    "text": {
                                        "body": "Who is debarred due to attendance shortage?"
                                    },
                                    "type": "text",
                                }
                            ],
                        },
                        "field": "messages",
                    }
                ],
            }
        ],
    }
    res_post = client.post("/webhook/whatsapp", json=meta_payload)
    assert res_post.status_code == 200
    data = res_post.json()
    assert data["status"] == "delivered"
    assert data["gateway"] == "meta_cloud_api"
    assert "Diya" in data["reply"]


# TC-28: Unauthenticated requests to /ai/chat are rejected
def test_28_ai_chat_requires_authentication():
    res = client.post("/ai/chat", json={"message": "Who has attendance shortage?"})
    assert res.status_code == 401


# TC-29: Student cannot query department-wide analytics/shortages or another student via /ai/chat
def test_29_ai_chat_student_rbac_enforced():
    headers = get_auth_headers("aarav", "student123")

    res_shortage = client.post(
        "/ai/chat", headers=headers, json={"message": "Who is debarred due to attendance shortage?"}
    )
    assert res_shortage.status_code == 403

    res_other = client.post(
        "/ai/chat", headers=headers, json={"message": "Show Diya Patel marks and SGPA"}
    )
    assert res_other.status_code == 403

    res_dept = client.get("/analytics/department", headers=headers)
    assert res_dept.status_code == 403


# TC-30: Student asking for own marks via /ai/chat retrieves personal scorecard only
def test_30_ai_chat_student_self_scorecard():
    headers = get_auth_headers("aarav", "student123")
    res = client.post(
        "/ai/chat", headers=headers, json={"message": "Show my marks and SGPA"}
    )
    assert res.status_code == 200
    data = res.json()
    assert data["tool_called"] == "query_student_scorecard"
    assert data["tool_data"]["student_id"] == 1
    assert data["tool_data"]["sgpa"] == 9.09
    assert "9.09" in data["reply"]
    assert "Diya Patel" not in data["reply"]


# TC-31: Non-admin WhatsApp numbers (8076/8976) are strictly read-only
def test_31_whatsapp_non_admin_read_only_enforced():
    fac_headers = get_auth_headers("faculty", "faculty123")
    initial_count = len(client.get("/students", headers=fac_headers).json())

    for readonly_phone in ["whatsapp:+918076149043", "whatsapp:+918976149043"]:
        # Read query works cleanly
        res_read = client.post(
            "/webhook/whatsapp?format=json",
            json={"Body": "What is Aarav's SGPA?", "From": readonly_phone},
        )
        assert res_read.status_code == 200
        assert res_read.json()["access_role"] == "whatsapp_readonly"
        assert "Aarav Sharma" in res_read.json()["reply"]

        # Write attempts (add, delete, mark attendance) are blocked
        for cmd in [
            "Add student Kabir Khan enrollment ENR-2023-105",
            "Delete student Aarav Sharma",
            "Mark Diya Patel present in BTCSE-704",
            "Update Diya Patel internal 35 in BTCSE-704",
        ]:
            res_write = client.post(
                "/webhook/whatsapp?format=json",
                json={"Body": cmd, "From": readonly_phone},
            )
            assert res_write.status_code == 200
            assert res_write.json()["tool_called"] == "rbac_write_blocked"
            assert "Access Denied" in res_write.json()["reply"]

    # Database must remain untouched
    assert len(client.get("/students", headers=fac_headers).json()) == initial_count


# TC-32: Authorized Admin WhatsApp number (919334049043) can add, enroll, and delete student
def test_32_whatsapp_admin_add_enroll_delete_student():
    fac_headers = get_auth_headers("faculty", "faculty123")

    res_add = client.post(
        "/webhook/whatsapp?format=json",
        json={
            "Body": "Add student Kabir Khan enrollment ENR-2023-105 email kabir@example.edu",
            "From": "919334049043",
        },
    )
    assert res_add.status_code == 200
    d_add = res_add.json()
    assert d_add["access_role"] == "faculty"
    assert d_add["tool_called"] == "ai_add_student"
    assert "Kabir Khan" in d_add["reply"]

    students = client.get("/students", headers=fac_headers).json()
    assert any(s["enrollment_no"] == "ENR-2023-105" for s in students)

    res_enroll = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Enroll Kabir Khan in BTCSE-702", "From": "919334049043"},
    )
    assert res_enroll.status_code == 200
    assert res_enroll.json()["tool_called"] == "ai_enroll_student"

    res_del = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Delete student ENR-2023-105", "From": "919334049043"},
    )
    assert res_del.status_code == 200
    assert res_del.json()["tool_called"] == "ai_delete_student"

    students_after = client.get("/students", headers=fac_headers).json()
    assert not any(s["enrollment_no"] == "ENR-2023-105" for s in students_after)


# TC-33: Authorized Admin WhatsApp number can mark attendance and update marks with validation
def test_33_whatsapp_admin_mark_attendance_and_marks():
    res_att = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Mark Diya Patel present 4 times in BTCSE-704", "From": "919334049043"},
    )
    assert res_att.status_code == 200
    d_att = res_att.json()
    assert d_att["tool_called"] == "ai_mark_attendance"
    assert "28/44" in d_att["reply"]

    res_marks = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Update Diya Patel marks in BTCSE-704 internal 35 external 50", "From": "919334049043"},
    )
    assert res_marks.status_code == 200
    assert res_marks.json()["tool_called"] == "ai_update_marks"
    assert "85.0" in res_marks.json()["reply"]

    # Boundary validation still blocks internal > 40 cleanly without 500 error
    res_bad = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Update Diya Patel marks in BTCSE-704 internal 55", "From": "919334049043"},
    )
    assert res_bad.status_code == 200
    assert "Cannot complete action" in res_bad.json()["reply"]


# TC-34: Web AI assistant (/ai/chat) blocks student writes (403) and allows faculty writes
def test_34_web_ai_chat_mutation_rbac():
    student_headers = get_auth_headers("aarav", "student123")
    res_s = client.post(
        "/ai/chat",
        headers=student_headers,
        json={"message": "Add student Sara Ali enrollment ENR-2023-106"},
    )
    assert res_s.status_code == 403

    faculty_headers = get_auth_headers("faculty", "faculty123")
    res_f = client.post(
        "/ai/chat",
        headers=faculty_headers,
        json={"message": "Add student Sara Ali enrollment ENR-2023-106"},
    )
    assert res_f.status_code == 200
    assert res_f.json()["tool_called"] == "ai_add_student"
    assert "Sara Ali" in res_f.json()["reply"]


# TC-35: Broadcast endpoint enforces faculty role and filters real shortage audience
def test_35_broadcast_endpoint_rbac_and_filtering(monkeypatch):
    import main as main_mod

    async def fake_send(recipient_phone: str, body: str, phone_number_id_override=None):
        return {"recipient": recipient_phone, "ok": True, "status_code": 200, "detail": '{"messages":[{"id":"mock"}]}'}

    monkeypatch.setattr(main_mod, "send_meta_whatsapp_text", fake_send)

    student_headers = get_auth_headers("aarav", "student123")
    res_s = client.post(
        "/broadcast/whatsapp",
        headers=student_headers,
        json={"audience": "All", "recipient_phones": [], "message": "Test alert notice"},
    )
    assert res_s.status_code == 403

    faculty_headers = get_auth_headers("faculty", "faculty123")
    res_f = client.post(
        "/broadcast/whatsapp",
        headers=faculty_headers,
        json={
            "audience": "Attendance Shortage Students Only (<75%)",
            "recipient_phones": ["919334049043"],
            "message": "Attendance warning test alert",
        },
    )
    assert res_f.status_code == 200
    data = res_f.json()
    matched = data["matched_students"]
    assert len(matched) == 1
    assert matched[0]["name"] == "Diya Patel"
    assert data["sent_count"] == 1


# TC-36: WhatsApp Admin can send direct custom messages & pre-drafted notices to another phone (blocked for non-admin/student)
def test_36_whatsapp_admin_direct_send_and_broadcast_rbac(monkeypatch):
    import main as main_mod

    dispatched = []

    def fake_send_sync(recipient_phone: str, body: str, phone_number_id_override=None):
        dispatched.append((recipient_phone, body))
        return {"recipient": recipient_phone, "ok": True, "status_code": 200, "detail": '{"messages":[{"id":"mock"}]}'}

    monkeypatch.setattr(main_mod, "send_meta_whatsapp_text_sync", fake_send_sync)

    # 1. Read-only phone (8076149043) MUST NOT be able to broadcast messages
    res_ro = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Send message to 919334049043: Hack attempt", "From": "918076149043"},
    )
    assert res_ro.status_code == 200
    assert res_ro.json()["tool_called"] == "rbac_write_blocked"
    assert len(dispatched) == 0

    # 2. Logged-in student on web MUST get HTTP 403
    student_headers = get_auth_headers("aarav", "student123")
    res_st = client.post(
        "/ai/chat",
        headers=student_headers,
        json={"message": "Send exam form notice to 8076149043"},
    )
    assert res_st.status_code == 403
    assert len(dispatched) == 0

    # 3. Admin phone (919334049043) sends a direct custom message to 8076149043
    res_custom = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Send message to 8076149043: Lab moved to Room 302", "From": "919334049043"},
    )
    assert res_custom.status_code == 200
    d1 = res_custom.json()
    assert d1["tool_called"] == "ai_send_whatsapp_broadcast"
    assert len(dispatched) == 1
    assert dispatched[0][0] == "918076149043"
    assert "Lab moved to Room 302" in dispatched[0][1]

    # 4. Admin phone sends a pre-drafted Exam Form Notice to 8076149043
    res_notice = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Send exam form notice to 8076149043", "From": "919334049043"},
    )
    assert res_notice.status_code == 200
    assert len(dispatched) == 2
    assert dispatched[1][0] == "918076149043"
    assert "End-Term Examination Form Submission" in dispatched[1][1]

    # 5. Admin phone handles WhatsApp-formatted +91 80761 49043 for live shortage warning
    res_fmt = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Send shortage warning to +91 80761 49043", "From": "919334049043"},
    )
    assert res_fmt.status_code == 200
    assert len(dispatched) == 3
    assert dispatched[2][0] == "918076149043"
    assert "OFFICIAL ATTENDANCE SHORTAGE WARNING" in dispatched[2][1]

    # 6. Admin phone handles hyphenated number + short quoted body with internal colon
    res_short = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": 'Send message to 80761-49043 saying "Note: Hi"', "From": "919334049043"},
    )
    assert res_short.status_code == 200
    assert len(dispatched) == 4
    assert dispatched[3][0] == "918076149043"
    assert dispatched[3][1].endswith("Note: Hi")


# TC-37: College-group notice templates endpoint RBAC, catalog completeness & WhatsApp routing
def test_37_college_group_notice_templates_and_drafting(monkeypatch):
    import main as main_mod

    dispatched = []

    def fake_send_sync(recipient_phone: str, body: str, phone_number_id_override=None):
        dispatched.append((recipient_phone, body))
        return {"recipient": recipient_phone, "ok": True, "status_code": 200, "detail": '{"messages":[{"id":"mock"}]}'}

    monkeypatch.setattr(main_mod, "send_meta_whatsapp_text_sync", fake_send_sync)

    # 1. Student blocked from fetching broadcast templates
    student_headers = get_auth_headers("aarav", "student123")
    res_st = client.get("/broadcast/templates", headers=student_headers)
    assert res_st.status_code == 403

    # 2. Faculty receives all 10 college-group templates with live shortage injection
    fac_headers = get_auth_headers("faculty", "faculty123")
    res_fac = client.get("/broadcast/templates", headers=fac_headers)
    assert res_fac.status_code == 200
    templates = res_fac.json()["templates"]
    assert len(templates) == 10
    tool_names = {t["tool_name"] for t in templates}
    assert {
        "draft_exam_form_notice",
        "draft_marksheet_collection_notice",
        "draft_attendance_warning_notice",
        "draft_timetable_update_notice",
        "draft_lab_viva_notice",
        "draft_placement_drive_notice",
        "draft_admit_card_notice",
        "draft_scholarship_fee_notice",
        "draft_hackathon_club_notice",
        "draft_campus_ops_notice",
    }.issubset(tool_names)
    shortage_tpl = next(t for t in templates if t["tool_name"] == "draft_attendance_warning_notice")
    assert "Diya Patel" in shortage_tpl["body"]

    # 3. Faculty AI draft picks up timetable / room swap template
    res_tt = client.post(
        "/ai/chat",
        headers=fac_headers,
        json={"message": "Draft timetable room swap circular"},
    )
    assert res_tt.status_code == 200
    assert res_tt.json()["tool_called"] == "draft_timetable_update_notice"

    # 4. Admin WhatsApp dispatches placement drive notice to 8076149043
    res_pl = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Send placement drive notice to 8076149043", "From": "919334049043"},
    )
    assert res_pl.status_code == 200
    assert len(dispatched) == 1
    assert dispatched[0][0] == "918076149043"
    assert "CAMPUS PLACEMENT" in dispatched[0][1]

    # 5. Admin custom 'about ...' prompt still drafts custom topic instead of pre-drafted template
    res_about = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "Send notice to 8076149043 about internal viva postponed to Friday", "From": "919334049043"},
    )
    assert res_about.status_code == 200
    assert len(dispatched) == 2
    assert "draft_lab_viva_notice" not in res_about.json()["reply"]
    assert "LAB SUBMISSION ALERT" not in dispatched[1][1]


# TC-38: Personal student records (marks, SGPA, shortages, recovery) NEVER leave server to Gemini
def test_38_personal_student_queries_never_send_pii_to_gemini(monkeypatch):
    import main as main_mod

    gemini_prompts = []

    def fake_gemini(prompt: str, system_instruction: str = main_mod.JAMIA_SYSTEM_PROMPT):
        gemini_prompts.append(prompt)
        return "Mock Jamia Hamdard general rule/notice reply."

    monkeypatch.setattr(main_mod, "generate_gemini_response", fake_gemini)

    fac_headers = get_auth_headers("faculty", "faculty123")
    stu_headers = get_auth_headers("aarav", "student123")

    # 1. WhatsApp scorecard lookup stays strictly local to backend server
    r1 = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "What is Aarav's SGPA?", "From": "918076149043"},
    )
    assert r1.status_code == 200
    assert "Aarav Sharma" in r1.json()["reply"]
    assert "9.09" in r1.json()["reply"]

    # 2. Web student self scorecard stays strictly local
    r2 = client.post(
        "/ai/chat",
        headers=stu_headers,
        json={"message": "Show my marks and SGPA"},
    )
    assert r2.status_code == 200
    assert r2.json()["model_used"] == "local-rules-engine"
    assert "9.09" in r2.json()["reply"]

    # 3. Faculty shortage watchlist stays strictly local (no student names sent to Gemini)
    r3 = client.post(
        "/ai/chat",
        headers=fac_headers,
        json={"message": "Who is debarred due to attendance shortage?"},
    )
    assert r3.status_code == 200
    assert r3.json()["model_used"] == "local-rules-engine"
    assert "Diya Patel" in r3.json()["reply"]

    # 4. Attendance recovery calculation stays strictly local
    r4 = client.post(
        "/webhook/whatsapp?format=json",
        json={"Body": "How many classes does Diya need to reach 75%?", "From": "919334049043"},
    )
    assert r4.status_code == 200
    assert "Diya Patel" in r4.json()["reply"]
    assert "24" in r4.json()["reply"]

    # Prove zero personal queries called Gemini
    assert len(gemini_prompts) == 0

    # 5. Non-personal general FAQ & custom notice drafting still use Gemini without student PII
    r5 = client.post(
        "/ai/chat",
        headers=stu_headers,
        json={"message": "What is the illustrative grading scale?"},
    )
    assert r5.status_code == 200
    assert len(gemini_prompts) == 1

    r6 = client.post(
        "/ai/chat",
        headers=fac_headers,
        json={"message": "Draft circular notice: Annual Tech Fest tomorrow"},
    )
    assert r6.status_code == 200
    assert len(gemini_prompts) == 2

    for prompt_text in gemini_prompts:
        assert "Aarav Sharma" not in prompt_text
        assert "Diya Patel" not in prompt_text
        assert "ENR-2023" not in prompt_text






