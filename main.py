import hashlib
import html
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import httpx
import jwt
import requests
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.orm import Session, declarative_base, sessionmaker

# =====================================================================
# PART 1: CONFIGURATION & ILLUSTRATIVE ACADEMIC RULES
# =====================================================================
load_dotenv()


def normalize_database_url(raw_url: str) -> str:
    """Ensure Railway/cloud postgres:// URLs use the psycopg v3 SQLAlchemy dialect."""
    cleaned = raw_url.strip()
    if cleaned.startswith("postgres://"):
        return cleaned.replace("postgres://", "postgresql+psycopg://", 1)
    if cleaned.startswith("postgresql://"):
        return cleaned.replace("postgresql://", "postgresql+psycopg://", 1)
    return cleaned


DATABASE_URL = normalize_database_url(
    os.getenv("DATABASE_URL", "sqlite:///./academic_records.db")
)
JWT_SECRET_KEY = os.getenv(
    "JWT_SECRET_KEY", "jamia_hamdard_btcse_701_secret_key_2026"
)
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "120"))

# Google Gemini API Configuration (Official Generative AI Engine)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

# Authorized WhatsApp Faculty Admin allowlist (all other numbers are strictly read-only)
DEFAULT_WHATSAPP_ADMIN_NUMBERS = "919334049043"

# Configurable attendance eligibility threshold (%)
ATTENDANCE_ELIGIBILITY_THRESHOLD = 75.0

# Illustrative Grade-to-Grade-Point Mapping (Configurable)
GRADE_SCALE = [
    (90.0, "O", 10),
    (80.0, "A+", 9),
    (70.0, "A", 8),
    (60.0, "B+", 7),
    (50.0, "B", 6),
    (40.0, "P", 5),
    (0.0, "F", 0),
]

# =====================================================================
# PART 2: DATABASE ENGINE & 4 RELATIONAL TABLES (SQLAlchemy ORM)
# =====================================================================
_engine_kwargs = (
    {"connect_args": {"check_same_thread": False}}
    if DATABASE_URL.startswith("sqlite")
    else {"pool_pre_ping": True, "pool_recycle": 300}
)
engine = create_engine(DATABASE_URL, **_engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class StudentDB(Base):
    __tablename__ = "students"

    id = Column(Integer, primary_key=True, index=True)
    enrollment_no = Column(String(30), unique=True, nullable=False, index=True)
    name = Column(String(60), nullable=False)
    email = Column(String(100), unique=True, nullable=False)
    semester = Column(Integer, nullable=False, default=7)


class UserDB(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    password_hash = Column(String(128), nullable=False)
    salt = Column(String(64), nullable=False)
    role = Column(String(20), nullable=False)  # "faculty" or "student"
    student_id = Column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), unique=True, nullable=True
    )


class CourseDB(Base):
    __tablename__ = "courses"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(20), unique=True, nullable=False, index=True)
    title = Column(String(100), nullable=False)
    credits = Column(Integer, nullable=False)
    max_internal = Column(Float, nullable=False, default=40.0)
    max_external = Column(Float, nullable=False, default=60.0)


class EnrollmentDB(Base):
    __tablename__ = "enrollments"
    __table_args__ = (
        UniqueConstraint("student_id", "course_code", name="uq_student_course"),
    )

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(
        Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False
    )
    course_code = Column(
        String(20), ForeignKey("courses.code", ondelete="CASCADE"), nullable=False
    )
    internal_marks = Column(Float, nullable=False, default=0.0)
    external_marks = Column(Float, nullable=False, default=0.0)
    classes_held = Column(Integer, nullable=False, default=0)
    classes_attended = Column(Integer, nullable=False, default=0)


# =====================================================================
# PART 3: PASSWORD HASHING (PBKDF2_HMAC) & JWT UTILITIES
# =====================================================================
def hash_password(password: str, salt: Optional[str] = None) -> tuple[str, str]:
    if salt is None:
        salt = os.urandom(16).hex()
    derived = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000
    )
    return derived.hex(), salt


def verify_password(password: str, stored_hash: str, salt: str) -> bool:
    computed_hash, _ = hash_password(password, salt)
    return computed_hash == stored_hash


def create_jwt_token(user: UserDB) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRE_MINUTES)
    payload = {
        "sub": user.username,
        "user_id": user.id,
        "role": user.role,
        "student_id": user.student_id,
        "exp": expire,
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


# =====================================================================
# PART 4: ACADEMIC CALCULATION HELPERS
# =====================================================================
def calculate_grade_and_points(
    total_marks: float, max_total: float
) -> tuple[float, str, int]:
    if max_total <= 0:
        return 0.0, "N/A", 0
    percentage = round((total_marks / max_total) * 100.0, 2)
    for threshold, letter_grade, grade_points in GRADE_SCALE:
        if percentage >= threshold:
            return percentage, letter_grade, grade_points
    return percentage, "F", 0


def calculate_attendance_metrics(
    classes_attended: int, classes_held: int
) -> tuple[Optional[float], str]:
    if classes_held == 0:
        return None, "Unavailable"
    pct = round((classes_attended / classes_held) * 100.0, 2)
    status_str = (
        "Eligible" if pct >= ATTENDANCE_ELIGIBILITY_THRESHOLD else "Shortage"
    )
    return pct, status_str


# =====================================================================
# PART 5: PYDANTIC SCHEMAS (INPUT VALIDATION & OUTPUT RESPONSES)
# =====================================================================
class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: str
    student_id: Optional[int] = None


class UserResponse(BaseModel):
    id: int
    username: str
    role: str
    student_id: Optional[int] = None

    model_config = ConfigDict(from_attributes=True)


class StudentCreate(BaseModel):
    enrollment_no: str = Field(..., min_length=3, max_length=30, examples=["ENR-2023-001"])
    name: str = Field(..., min_length=2, max_length=60, examples=["Aarav Sharma"])
    email: EmailStr = Field(..., examples=["aarav@example.edu"])
    semester: int = Field(default=7, ge=1, le=8)
    login_username: Optional[str] = Field(default=None, min_length=3, max_length=50)
    login_password: Optional[str] = Field(default="student123", min_length=6)

    @field_validator("name")
    @classmethod
    def validate_name_letters(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.replace(" ", "").isalpha():
            raise ValueError("Name must contain only letters and spaces")
        return cleaned.title()


class StudentUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=60)
    email: Optional[EmailStr] = None
    semester: Optional[int] = Field(default=None, ge=1, le=8)

    @field_validator("name")
    @classmethod
    def validate_name_letters(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned.replace(" ", "").isalpha():
            raise ValueError("Name must contain only letters and spaces")
        return cleaned.title()


class StudentResponse(BaseModel):
    id: int
    enrollment_no: str
    name: str
    email: EmailStr
    semester: int

    model_config = ConfigDict(from_attributes=True)


class CourseCreate(BaseModel):
    code: str = Field(..., min_length=3, max_length=20, examples=["BTCSE-704"])
    title: str = Field(..., min_length=3, max_length=100, examples=["Advanced DBMS"])
    credits: int = Field(..., ge=1, le=10, examples=[4])
    max_internal: float = Field(default=40.0, gt=0, le=100)
    max_external: float = Field(default=60.0, gt=0, le=100)


class CourseUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=3, max_length=100)
    credits: Optional[int] = Field(default=None, ge=1, le=10)
    max_internal: Optional[float] = Field(default=None, gt=0, le=100)
    max_external: Optional[float] = Field(default=None, gt=0, le=100)


class CourseResponse(BaseModel):
    id: int
    code: str
    title: str
    credits: int
    max_internal: float
    max_external: float

    model_config = ConfigDict(from_attributes=True)


class EnrollmentCreate(BaseModel):
    student_id: int = Field(..., gt=0)
    course_code: str = Field(..., min_length=3, max_length=20)
    internal_marks: float = Field(default=0.0, ge=0.0)
    external_marks: float = Field(default=0.0, ge=0.0)
    classes_held: int = Field(default=0, ge=0)
    classes_attended: int = Field(default=0, ge=0)


class EnrollmentUpdate(BaseModel):
    internal_marks: Optional[float] = Field(default=None, ge=0.0)
    external_marks: Optional[float] = Field(default=None, ge=0.0)
    classes_held: Optional[int] = Field(default=None, ge=0)
    classes_attended: Optional[int] = Field(default=None, ge=0)


class EnrollmentDetailResponse(BaseModel):
    id: int
    student_id: int
    student_name: str
    enrollment_no: str
    course_code: str
    course_title: str
    credits: int
    internal_marks: float
    max_internal: float
    external_marks: float
    max_external: float
    total_marks: float
    max_total: float
    percentage: float
    grade: str
    grade_points: int
    classes_held: int
    classes_attended: int
    attendance_percentage: Optional[float]
    attendance_eligibility: str


class ScorecardResponse(BaseModel):
    student: StudentResponse
    enrollments: List[EnrollmentDetailResponse]
    total_credits_enrolled: int
    sgpa: float
    overall_classes_held: int
    overall_classes_attended: int
    overall_attendance_percentage: Optional[float]
    overall_attendance_eligibility: str
    grading_note: str = (
        "Illustrative Grade Scale (O=10, A+=9, A=8, B+=7, B=6, P=5, F=0). "
        "Attendance eligibility is reported separately from academic grades."
    )


# --- Schemas for Flagship Capabilities ---
class AttendanceRecoveryCourse(BaseModel):
    course_code: str
    course_title: str
    classes_attended: int
    classes_held: int
    current_percentage: Optional[float]
    status: str
    consecutive_classes_needed: int
    buffer_classes_can_miss: int
    actionable_message: str


class StudentRecoveryResponse(BaseModel):
    student_id: int
    student_name: str
    enrollment_no: str
    overall_attendance_percentage: Optional[float]
    overall_attendance_eligibility: str
    overall_consecutive_needed: int
    overall_buffer_can_miss: int
    courses: List[AttendanceRecoveryCourse]


class AdmitCardCourse(BaseModel):
    code: str
    title: str
    credits: int
    exam_date: str
    exam_time: str
    venue: str


class AdmitCardResponse(BaseModel):
    student_id: int
    student_name: str
    enrollment_no: str
    semester: int
    overall_attendance_percentage: Optional[float]
    is_eligible: bool
    status_text: str
    hall_ticket_no: str
    exam_center: str
    debarment_reason: Optional[str] = None
    issued_at: str
    qr_verification_hash: str
    enrolled_courses: List[AdmitCardCourse]


class CoursePerformanceStat(BaseModel):
    code: str
    title: str
    credits: int
    enrolled_students: int
    average_internal: float
    average_external: float
    average_total: float
    average_attendance: float


class DepartmentAnalyticsResponse(BaseModel):
    total_students: int
    total_courses: int
    average_sgpa: float
    average_attendance_percentage: float
    eligible_count: int
    shortage_count: int
    course_performance: List[CoursePerformanceStat]
    shortage_students: List[dict]


class BatchAttendanceItem(BaseModel):
    student_id: int
    is_present: bool


class BatchAttendanceRequest(BaseModel):
    course_code: str
    records: List[BatchAttendanceItem]


class AIChatRequest(BaseModel):
    message: str
    student_id: Optional[int] = None


class AIChatResponse(BaseModel):
    reply: str
    tool_called: Optional[str] = None
    tool_data: Optional[dict] = None
    suggestions: List[str] = []
    model_used: Optional[str] = "gemini-2.5-flash"


class WhatsAppBroadcastRequest(BaseModel):
    audience: str = "All 7th Semester B.Tech CSE"
    recipient_phones: List[str] = Field(default_factory=list)
    message: str = Field(..., min_length=3, max_length=2000)


class NoDuesItem(BaseModel):
    cleared: bool
    details: str


class NoDuesResponse(BaseModel):
    student_id: int
    student_name: str
    enrollment_no: str
    library: NoDuesItem
    labs: NoDuesItem
    accounts: NoDuesItem
    proctor: NoDuesItem
    is_all_cleared: bool


# =====================================================================
# PART 6: DATABASE SESSION & FICTIONAL SEED DATA
# =====================================================================
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def seed_fictional_data(db: Session):
    if db.query(UserDB).count() > 0:
        return

    # 1. Seed Courses (40 Internal + 60 External confirmed for Java & ADBMS)
    courses = [
        CourseDB(
            code="BTCSE-702",
            title="Advance Java",
            credits=4,
            max_internal=40.0,
            max_external=60.0,
        ),
        CourseDB(
            code="BTCSE-704",
            title="Advanced DBMS",
            credits=4,
            max_internal=40.0,
            max_external=60.0,
        ),
        CourseDB(
            code="BTCSE-703",
            title="Data Encryption and Compression",
            credits=4,
            max_internal=40.0,
            max_external=60.0,
        ),
        CourseDB(
            code="BTCSE-DED51",
            title="Data Science",
            credits=3,
            max_internal=40.0,
            max_external=60.0,
        ),
    ]
    db.add_all(courses)
    db.flush()

    # 2. Seed Fictional Students
    students = [
        StudentDB(
            enrollment_no="ENR-2023-101",
            name="Aarav Sharma",
            email="aarav.sharma@example.edu",
            semester=7,
        ),
        StudentDB(
            enrollment_no="ENR-2023-102",
            name="Diya Patel",
            email="diya.patel@example.edu",
            semester=7,
        ),
        StudentDB(
            enrollment_no="ENR-2023-103",
            name="Rohan Verma",
            email="rohan.verma@example.edu",
            semester=7,
        ),
    ]
    db.add_all(students)
    db.flush()

    # 3. Seed Users (1 Faculty + 3 Students)
    fac_hash, fac_salt = hash_password("faculty123")
    users = [
        UserDB(
            username="faculty",
            password_hash=fac_hash,
            salt=fac_salt,
            role="faculty",
            student_id=None,
        )
    ]
    student_usernames = ["aarav", "diya", "rohan"]
    for st_obj, uname in zip(students, student_usernames):
        pw_hash, pw_salt = hash_password("student123")
        users.append(
            UserDB(
                username=uname,
                password_hash=pw_hash,
                salt=pw_salt,
                role="student",
                student_id=st_obj.id,
            )
        )
    db.add_all(users)
    db.flush()

    # 4. Seed Enrollments (Covers Eligible, Shortage <75%, and 0 Classes Held)
    enrollments = [
        # Aarav: High marks & eligible attendance
        EnrollmentDB(
            student_id=students[0].id,
            course_code="BTCSE-702",
            internal_marks=36.0,
            external_marks=54.0,
            classes_held=40,
            classes_attended=36,
        ),
        EnrollmentDB(
            student_id=students[0].id,
            course_code="BTCSE-704",
            internal_marks=34.0,
            external_marks=48.0,
            classes_held=40,
            classes_attended=34,
        ),
        EnrollmentDB(
            student_id=students[0].id,
            course_code="BTCSE-DED51",
            internal_marks=32.0,
            external_marks=45.0,
            classes_held=30,
            classes_attended=24,
        ),
        # Diya: Good marks in Java, but <75% attendance in ADBMS (Shortage, grade still A)
        EnrollmentDB(
            student_id=students[1].id,
            course_code="BTCSE-702",
            internal_marks=30.0,
            external_marks=44.0,
            classes_held=40,
            classes_attended=32,
        ),
        EnrollmentDB(
            student_id=students[1].id,
            course_code="BTCSE-704",
            internal_marks=32.0,
            external_marks=42.0,
            classes_held=40,
            classes_attended=24,
        ),
        # Rohan: Includes a newly added course with 0 classes held
        EnrollmentDB(
            student_id=students[2].id,
            course_code="BTCSE-703",
            internal_marks=25.0,
            external_marks=35.0,
            classes_held=0,
            classes_attended=0,
        ),
    ]
    db.add_all(enrollments)
    db.commit()


# Initialize schema & seed data on startup
Base.metadata.create_all(bind=engine)
with SessionLocal() as startup_db:
    seed_fictional_data(startup_db)

# =====================================================================
# PART 7: FASTAPI APP & AUTHENTICATION DEPENDENCIES
# =====================================================================
app = FastAPI(
    title="Departmental Academic Record, Result & Attendance Management System",
    description="B.Tech CSE 7th Semester Project-II (BTCSE 701) — Jamia Hamdard",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", tags=["Health"])
def root_status():
    return {
        "status": "online",
        "service": "Jamia Hamdard CSE Academic Management System API",
        "docs": "/docs",
        "health": "/health",
        "whatsapp_webhook": "/webhook/whatsapp",
    }


@app.get("/health", tags=["Health"])
def healthcheck(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {
        "status": "healthy",
        "database": "sqlite" if DATABASE_URL.startswith("sqlite") else "postgresql",
    }

security_scheme = HTTPBearer()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
    db: Session = Depends(get_db),
) -> UserDB:
    token = credentials.credentials
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        username: Optional[str] = payload.get("sub")
        if not username:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload"
            )
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has expired"
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication token"
        )

    user = db.query(UserDB).filter(UserDB.username == username).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User no longer exists"
        )
    return user


def require_faculty(current_user: UserDB = Depends(get_current_user)) -> UserDB:
    if current_user.role != "faculty":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Faculty privileges required for this operation",
        )
    return current_user


optional_security_scheme = HTTPBearer(auto_error=False)


def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security_scheme),
    db: Session = Depends(get_db),
) -> Optional[UserDB]:
    if not credentials:
        return None
    token = credentials.credentials
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        username: Optional[str] = payload.get("sub")
        if not username:
            return None
        return db.query(UserDB).filter(UserDB.username == username).first()
    except Exception:
        return None


def check_student_or_faculty_access(
    student_id: int, current_user: UserDB, db: Session
) -> StudentDB:
    if current_user.role == "student" and current_user.student_id != student_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Students may only access their own academic records",
        )
    student = db.query(StudentDB).filter(StudentDB.id == student_id).first()
    if not student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Student ID {student_id} not found",
        )
    return student


# Helper to construct a rich EnrollmentDetailResponse
def build_enrollment_detail(
    enr: EnrollmentDB, student: StudentDB, course: CourseDB
) -> EnrollmentDetailResponse:
    total_marks = round(enr.internal_marks + enr.external_marks, 2)
    max_total = round(course.max_internal + course.max_external, 2)
    pct, grade, gp = calculate_grade_and_points(total_marks, max_total)
    att_pct, att_status = calculate_attendance_metrics(
        enr.classes_attended, enr.classes_held
    )
    return EnrollmentDetailResponse(
        id=enr.id,
        student_id=student.id,
        student_name=student.name,
        enrollment_no=student.enrollment_no,
        course_code=course.code,
        course_title=course.title,
        credits=course.credits,
        internal_marks=enr.internal_marks,
        max_internal=course.max_internal,
        external_marks=enr.external_marks,
        max_external=course.max_external,
        total_marks=total_marks,
        max_total=max_total,
        percentage=pct,
        grade=grade,
        grade_points=gp,
        classes_held=enr.classes_held,
        classes_attended=enr.classes_attended,
        attendance_percentage=att_pct,
        attendance_eligibility=att_status,
    )


def build_student_scorecard(db: Session, student: StudentDB) -> ScorecardResponse:
    enr_rows = (
        db.query(EnrollmentDB)
        .filter(EnrollmentDB.student_id == student.id)
        .all()
    )
    detailed_list: List[EnrollmentDetailResponse] = []
    total_credits = 0
    weighted_gp_sum = 0
    overall_held = 0
    overall_attended = 0

    for enr in enr_rows:
        course = (
            db.query(CourseDB).filter(CourseDB.code == enr.course_code).first()
        )
        if not course:
            continue
        detail = build_enrollment_detail(enr, student, course)
        detailed_list.append(detail)
        total_credits += course.credits
        weighted_gp_sum += course.credits * detail.grade_points
        overall_held += enr.classes_held
        overall_attended += enr.classes_attended

    sgpa = (
        round(weighted_gp_sum / total_credits, 2) if total_credits > 0 else 0.0
    )
    overall_att_pct, overall_att_status = calculate_attendance_metrics(
        overall_attended, overall_held
    )

    return ScorecardResponse(
        student=StudentResponse.model_validate(student),
        enrollments=detailed_list,
        total_credits_enrolled=total_credits,
        sgpa=sgpa,
        overall_classes_held=overall_held,
        overall_classes_attended=overall_attended,
        overall_attendance_percentage=overall_att_pct,
        overall_attendance_eligibility=overall_att_status,
    )


# =====================================================================
# PART 8: AUTHENTICATION & SELF-SERVICE SCORECARD ENDPOINTS
# =====================================================================
@app.post("/auth/login", response_model=TokenResponse, tags=["Authentication"])
def login(req: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(UserDB).filter(UserDB.username == req.username.strip()).first()
    if not user or not verify_password(req.password, user.password_hash, user.salt):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    token = create_jwt_token(user)
    return TokenResponse(
        access_token=token,
        username=user.username,
        role=user.role,
        student_id=user.student_id,
    )


@app.get("/me", response_model=UserResponse, tags=["Authentication"])
def get_me(current_user: UserDB = Depends(get_current_user)):
    return current_user


@app.get("/me/scorecard", response_model=ScorecardResponse, tags=["Student Portal"])
def get_my_scorecard(
    current_user: UserDB = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if current_user.role != "student" or current_user.student_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only student accounts have a personal scorecard",
        )
    student = (
        db.query(StudentDB)
        .filter(StudentDB.id == current_user.student_id)
        .first()
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return build_student_scorecard(db, student)


# =====================================================================
# PART 9: STUDENT CRUD ENDPOINTS (FACULTY ONLY)
# =====================================================================
def create_student_record(db: Session, payload: StudentCreate) -> tuple[StudentDB, str]:
    """Validate and persist a new student along with their portal login account."""
    enr_clean = payload.enrollment_no.strip().upper()
    if db.query(StudentDB).filter(StudentDB.enrollment_no == enr_clean).first():
        raise HTTPException(
            status_code=400,
            detail=f"Student with enrollment_no '{enr_clean}' already exists",
        )
    if db.query(StudentDB).filter(StudentDB.email == payload.email).first():
        raise HTTPException(
            status_code=400,
            detail=f"Student with email '{payload.email}' already exists",
        )

    new_student = StudentDB(
        enrollment_no=enr_clean,
        name=payload.name,
        email=payload.email,
        semester=payload.semester,
    )
    db.add(new_student)
    db.flush()

    uname = (
        payload.login_username.strip().lower()
        if payload.login_username
        else enr_clean.lower()
    )
    if db.query(UserDB).filter(UserDB.username == uname).first():
        uname = f"{uname}_{new_student.id}"
    pw_hash, pw_salt = hash_password(payload.login_password or "student123")
    db.add(
        UserDB(
            username=uname,
            password_hash=pw_hash,
            salt=pw_salt,
            role="student",
            student_id=new_student.id,
        )
    )
    db.commit()
    db.refresh(new_student)
    return new_student, uname


def delete_student_record(db: Session, student: StudentDB) -> None:
    """Delete a student along with dependent enrollments and portal credentials."""
    db.query(EnrollmentDB).filter(EnrollmentDB.student_id == student.id).delete()
    db.query(UserDB).filter(UserDB.student_id == student.id).delete()
    db.delete(student)
    db.commit()


@app.post(
    "/students",
    response_model=StudentResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Students"],
)
def create_student(
    payload: StudentCreate,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    new_student, _ = create_student_record(db, payload)
    return new_student


@app.get("/students", response_model=List[StudentResponse], tags=["Students"])
def list_students(
    search: Optional[str] = Query(default=None, description="Search by name or enrollment no"),
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    query = db.query(StudentDB)
    if search:
        pattern = f"%{search.strip()}%"
        query = query.filter(
            (StudentDB.name.ilike(pattern))
            | (StudentDB.enrollment_no.ilike(pattern))
        )
    return query.order_by(StudentDB.id.asc()).all()


@app.get("/students/{student_id}", response_model=ScorecardResponse, tags=["Students"])
def get_student_by_id(
    student_id: int,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    student = db.query(StudentDB).filter(StudentDB.id == student_id).first()
    if not student:
        raise HTTPException(
            status_code=404, detail=f"Student ID {student_id} not found"
        )
    return build_student_scorecard(db, student)


@app.put("/students/{student_id}", response_model=StudentResponse, tags=["Students"])
def update_student(
    student_id: int,
    updates: StudentUpdate,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    student = db.query(StudentDB).filter(StudentDB.id == student_id).first()
    if not student:
        raise HTTPException(
            status_code=404, detail=f"Student ID {student_id} not found"
        )

    changes = updates.model_dump(exclude_unset=True)
    if "email" in changes and changes["email"] != student.email:
        if db.query(StudentDB).filter(StudentDB.email == changes["email"]).first():
            raise HTTPException(
                status_code=400, detail="Email is already used by another student"
            )

    for key, val in changes.items():
        setattr(student, key, val)
    db.commit()
    db.refresh(student)
    return student


@app.delete("/students/{student_id}", tags=["Students"])
def delete_student(
    student_id: int,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    student = db.query(StudentDB).filter(StudentDB.id == student_id).first()
    if not student:
        raise HTTPException(
            status_code=404, detail=f"Student ID {student_id} not found"
        )
    delete_student_record(db, student)
    return {"message": f"Student ID {student_id} deleted successfully"}


# =====================================================================
# PART 10: COURSE CRUD ENDPOINTS
# =====================================================================
def create_course_record(db: Session, payload: CourseCreate) -> CourseDB:
    """Validate and persist a new course offering."""
    code_clean = payload.code.strip().upper()
    if db.query(CourseDB).filter(CourseDB.code == code_clean).first():
        raise HTTPException(
            status_code=400, detail=f"Course '{code_clean}' already exists"
        )
    course = CourseDB(
        code=code_clean,
        title=payload.title.strip(),
        credits=payload.credits,
        max_internal=payload.max_internal,
        max_external=payload.max_external,
    )
    db.add(course)
    db.commit()
    db.refresh(course)
    return course


def delete_course_record(db: Session, course: CourseDB) -> None:
    """Delete a course and cascade-remove matching enrollments."""
    db.query(EnrollmentDB).filter(EnrollmentDB.course_code == course.code).delete()
    db.delete(course)
    db.commit()


@app.post(
    "/courses",
    response_model=CourseResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Courses"],
)
def create_course(
    payload: CourseCreate,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    return create_course_record(db, payload)


@app.get("/courses", response_model=List[CourseResponse], tags=["Courses"])
def list_courses(
    db: Session = Depends(get_db),
    _: UserDB = Depends(get_current_user),
):
    return db.query(CourseDB).order_by(CourseDB.id.asc()).all()


@app.put("/courses/{course_id}", response_model=CourseResponse, tags=["Courses"])
def update_course(
    course_id: int,
    updates: CourseUpdate,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    course = db.query(CourseDB).filter(CourseDB.id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=404, detail=f"Course ID {course_id} not found"
        )
    for key, val in updates.model_dump(exclude_unset=True).items():
        setattr(course, key, val)
    db.commit()
    db.refresh(course)
    return course


@app.delete("/courses/{course_id}", tags=["Courses"])
def delete_course(
    course_id: int,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    course = db.query(CourseDB).filter(CourseDB.id == course_id).first()
    if not course:
        raise HTTPException(
            status_code=404, detail=f"Course ID {course_id} not found"
        )
    delete_course_record(db, course)
    return {"message": f"Course ID {course_id} deleted successfully"}


# =====================================================================
# PART 11: ENROLLMENTS, MARKS & ATTENDANCE ENDPOINTS (FACULTY ONLY)
# =====================================================================
def validate_marks_and_attendance(
    course: CourseDB,
    internal_marks: float,
    external_marks: float,
    classes_held: int,
    classes_attended: int,
):
    if internal_marks < 0 or internal_marks > course.max_internal:
        raise HTTPException(
            status_code=400,
            detail=f"Internal marks must be between 0 and {course.max_internal}",
        )
    if external_marks < 0 or external_marks > course.max_external:
        raise HTTPException(
            status_code=400,
            detail=f"External marks must be between 0 and {course.max_external}",
        )
    if classes_attended > classes_held:
        raise HTTPException(
            status_code=400,
            detail="Classes attended cannot exceed classes held",
        )


def create_enrollment_record(
    db: Session,
    student: StudentDB,
    course: CourseDB,
    internal_marks: float = 0.0,
    external_marks: float = 0.0,
    classes_held: int = 0,
    classes_attended: int = 0,
) -> EnrollmentDB:
    """Validate bounds/uniqueness and persist an enrollment row."""
    existing = (
        db.query(EnrollmentDB)
        .filter(
            EnrollmentDB.student_id == student.id,
            EnrollmentDB.course_code == course.code,
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=400,
            detail=f"Student ID {student.id} is already enrolled in '{course.code}'",
        )

    validate_marks_and_attendance(
        course,
        internal_marks,
        external_marks,
        classes_held,
        classes_attended,
    )

    enr = EnrollmentDB(
        student_id=student.id,
        course_code=course.code,
        internal_marks=internal_marks,
        external_marks=external_marks,
        classes_held=classes_held,
        classes_attended=classes_attended,
    )
    db.add(enr)
    db.commit()
    db.refresh(enr)
    return enr


@app.post(
    "/enrollments",
    response_model=EnrollmentDetailResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Enrollments"],
)
def create_enrollment(
    payload: EnrollmentCreate,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    student = (
        db.query(StudentDB).filter(StudentDB.id == payload.student_id).first()
    )
    if not student:
        raise HTTPException(
            status_code=404, detail=f"Student ID {payload.student_id} not found"
        )

    code_clean = payload.course_code.strip().upper()
    course = db.query(CourseDB).filter(CourseDB.code == code_clean).first()
    if not course:
        raise HTTPException(
            status_code=404, detail=f"Course '{code_clean}' not found"
        )

    enr = create_enrollment_record(
        db,
        student,
        course,
        internal_marks=payload.internal_marks,
        external_marks=payload.external_marks,
        classes_held=payload.classes_held,
        classes_attended=payload.classes_attended,
    )
    return build_enrollment_detail(enr, student, course)


@app.get(
    "/enrollments",
    response_model=List[EnrollmentDetailResponse],
    tags=["Enrollments"],
)
def list_enrollments(
    student_id: Optional[int] = Query(default=None),
    course_code: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    query = db.query(EnrollmentDB)
    if student_id is not None:
        query = query.filter(EnrollmentDB.student_id == student_id)
    if course_code:
        query = query.filter(
            EnrollmentDB.course_code == course_code.strip().upper()
        )

    results: List[EnrollmentDetailResponse] = []
    for enr in query.all():
        student = (
            db.query(StudentDB).filter(StudentDB.id == enr.student_id).first()
        )
        course = (
            db.query(CourseDB).filter(CourseDB.code == enr.course_code).first()
        )
        if student and course:
            results.append(build_enrollment_detail(enr, student, course))
    return results


@app.put(
    "/enrollments/{enrollment_id}",
    response_model=EnrollmentDetailResponse,
    tags=["Enrollments"],
)
def update_enrollment(
    enrollment_id: int,
    updates: EnrollmentUpdate,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    enr = (
        db.query(EnrollmentDB).filter(EnrollmentDB.id == enrollment_id).first()
    )
    if not enr:
        raise HTTPException(
            status_code=404, detail=f"Enrollment ID {enrollment_id} not found"
        )

    student = db.query(StudentDB).filter(StudentDB.id == enr.student_id).first()
    course = db.query(CourseDB).filter(CourseDB.code == enr.course_code).first()

    changes = updates.model_dump(exclude_unset=True)
    new_internal = changes.get("internal_marks", enr.internal_marks)
    new_external = changes.get("external_marks", enr.external_marks)
    new_held = changes.get("classes_held", enr.classes_held)
    new_attended = changes.get("classes_attended", enr.classes_attended)

    validate_marks_and_attendance(
        course, new_internal, new_external, new_held, new_attended
    )

    for key, val in changes.items():
        setattr(enr, key, val)

    db.commit()
    db.refresh(enr)
    return build_enrollment_detail(enr, student, course)


@app.delete("/enrollments/{enrollment_id}", tags=["Enrollments"])
def delete_enrollment(
    enrollment_id: int,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    enr = (
        db.query(EnrollmentDB).filter(EnrollmentDB.id == enrollment_id).first()
    )
    if not enr:
        raise HTTPException(
            status_code=404, detail=f"Enrollment ID {enrollment_id} not found"
        )
    db.delete(enr)
    db.commit()
    return {"message": f"Enrollment ID {enrollment_id} deleted successfully"}


# =====================================================================
# PART 11: FLAGSHIP CAPABILITIES & EXTENSION ENDPOINTS
# =====================================================================

COURSE_EXAM_SCHEDULE = {
    "BTCSE-702": ("04-Dec-2026", "10:00 AM – 01:00 PM", "SEST Exam Hall A (2nd Floor)"),
    "BTCSE-704": ("07-Dec-2026", "10:00 AM – 01:00 PM", "SEST Exam Hall B (2nd Floor)"),
    "BTCSE-703": ("10-Dec-2026", "10:00 AM – 01:00 PM", "SEST Exam Hall A (2nd Floor)"),
    "BTCSE-DED51": ("14-Dec-2026", "10:00 AM – 01:00 PM", "SEST Exam Hall C (3rd Floor)"),
}


def calculate_recovery_for_student(db: Session, student: StudentDB) -> StudentRecoveryResponse:
    scorecard = build_student_scorecard(db, student)
    recovery_courses = []

    for detail in scorecard.enrollments:
        att = detail.classes_attended
        held = detail.classes_held
        pct = detail.attendance_percentage

        if held == 0 or pct is None:
            needed = 0
            can_miss = 0
            status_text = "Unavailable"
            msg = "No lectures conducted yet for this course."
        elif pct >= ATTENDANCE_ELIGIBILITY_THRESHOLD:
            needed = 0
            can_miss = max(0, int((att - 0.75 * held) / 0.75))
            status_text = "Eligible"
            msg = (
                f"Attendance is safe at {pct:.1f}%. You have a buffer of "
                f"{can_miss} lecture(s) you can miss without falling below 75%."
            )
        else:
            needed = max(0, math.ceil(3 * held - 4 * att))
            can_miss = 0
            status_text = "Shortage"
            msg = (
                f"Critical Shortage ({pct:.1f}%). Must attend next {needed} consecutive "
                f"lecture(s) to reach the 75% eligibility threshold."
            )

        recovery_courses.append(
            AttendanceRecoveryCourse(
                course_code=detail.course_code,
                course_title=detail.course_title,
                classes_attended=att,
                classes_held=held,
                current_percentage=pct,
                status=status_text,
                consecutive_classes_needed=needed,
                buffer_classes_can_miss=can_miss,
                actionable_message=msg,
            )
        )

    overall_held = scorecard.overall_classes_held
    overall_att = scorecard.overall_classes_attended
    overall_pct = scorecard.overall_attendance_percentage

    if overall_held == 0 or overall_pct is None:
        overall_needed = 0
        overall_buffer = 0
    elif overall_pct >= ATTENDANCE_ELIGIBILITY_THRESHOLD:
        overall_needed = 0
        overall_buffer = max(0, int((overall_att - 0.75 * overall_held) / 0.75))
    else:
        overall_needed = max(0, math.ceil(3 * overall_held - 4 * overall_att))
        overall_buffer = 0

    return StudentRecoveryResponse(
        student_id=student.id,
        student_name=student.name,
        enrollment_no=student.enrollment_no,
        overall_attendance_percentage=overall_pct,
        overall_attendance_eligibility=scorecard.overall_attendance_eligibility,
        overall_consecutive_needed=overall_needed,
        overall_buffer_can_miss=overall_buffer,
        courses=recovery_courses,
    )


def generate_student_admit_card(db: Session, student: StudentDB) -> AdmitCardResponse:
    scorecard = build_student_scorecard(db, student)
    is_eligible = (scorecard.overall_attendance_eligibility == "Eligible")

    exam_courses = []
    for enr in scorecard.enrollments:
        sched = COURSE_EXAM_SCHEDULE.get(
            enr.course_code,
            ("18-Dec-2026", "10:00 AM – 01:00 PM", "SEST Main Block Hall 1"),
        )
        exam_courses.append(
            AdmitCardCourse(
                code=enr.course_code,
                title=enr.course_title,
                credits=enr.credits,
                exam_date=sched[0],
                exam_time=sched[1],
                venue=sched[2],
            )
        )

    hash_str = f"JH:JAMIA:{student.enrollment_no}:{student.semester}:{scorecard.overall_attendance_eligibility}"
    qr_hash = hashlib.sha256(hash_str.encode("utf-8")).hexdigest()[:20].upper()

    if is_eligible:
        status_text = "ELIGIBLE (Demonstration View — Cleared)"
        hall_ticket = f"DEMO-7SEM-2026-{student.enrollment_no[-3:]}"
        center = "School of Engineering Sciences & Technology (SEST), Jamia Hamdard, New Delhi (Demo)"
        debarment = None
    else:
        status_text = "DEBARRED / WITHHELD (Illustrative 75% Attendance Gate)"
        hall_ticket = "WITHHELD-SHORTAGE"
        center = "N/A (Withheld under Illustrative Demo Policy — Ordinance 15)"
        debarment = (
            f"Demonstration admit card withheld under configured illustrative threshold "
            f"(Ordinance 15 demo rule: 75.0% minimum). Overall attendance is "
            f"{scorecard.overall_attendance_percentage}%. Contact course coordinator in live demo."
        )

    return AdmitCardResponse(
        student_id=student.id,
        student_name=student.name,
        enrollment_no=student.enrollment_no,
        semester=student.semester,
        overall_attendance_percentage=scorecard.overall_attendance_percentage,
        is_eligible=is_eligible,
        status_text=status_text,
        hall_ticket_no=hall_ticket,
        exam_center=center,
        debarment_reason=debarment,
        issued_at=datetime.now().strftime("%d-%b-%Y %I:%M %p"),
        qr_verification_hash=qr_hash,
        enrolled_courses=exam_courses,
    )


def compute_department_analytics(db: Session) -> DepartmentAnalyticsResponse:
    students = db.query(StudentDB).all()
    courses = db.query(CourseDB).all()

    total_students = len(students)
    total_courses = len(courses)

    sgpa_sum = 0.0
    att_sum = 0.0
    att_count = 0
    eligible_count = 0
    shortage_count = 0
    shortage_students = []

    for st_obj in students:
        sc = build_student_scorecard(db, st_obj)
        sgpa_sum += sc.sgpa
        if sc.overall_attendance_percentage is not None:
            att_sum += sc.overall_attendance_percentage
            att_count += 1
            if sc.overall_attendance_percentage >= ATTENDANCE_ELIGIBILITY_THRESHOLD:
                eligible_count += 1
            else:
                shortage_count += 1
                shortage_students.append({
                    "id": st_obj.id,
                    "name": st_obj.name,
                    "enrollment_no": st_obj.enrollment_no,
                    "overall_attendance": sc.overall_attendance_percentage,
                    "sgpa": sc.sgpa,
                    "shortage_courses": [
                        {
                            "code": c.course_code,
                            "title": c.course_title,
                            "pct": c.attendance_percentage,
                            "attended": c.classes_attended,
                            "held": c.classes_held,
                        }
                        for c in sc.enrollments
                        if c.attendance_percentage is not None
                        and c.attendance_percentage < ATTENDANCE_ELIGIBILITY_THRESHOLD
                    ],
                })
        else:
            shortage_count += 1

    avg_sgpa = round(sgpa_sum / total_students, 2) if total_students > 0 else 0.0
    avg_att = round(att_sum / att_count, 2) if att_count > 0 else 0.0

    course_perf = []
    for c_obj in courses:
        enrs = db.query(EnrollmentDB).filter(EnrollmentDB.course_code == c_obj.code).all()
        enr_count = len(enrs)
        if enr_count > 0:
            avg_int = round(sum(e.internal_marks for e in enrs) / enr_count, 2)
            avg_ext = round(sum(e.external_marks for e in enrs) / enr_count, 2)
            avg_tot = round(sum(e.internal_marks + e.external_marks for e in enrs) / enr_count, 2)
            c_att_list = [
                (e.classes_attended / e.classes_held * 100.0)
                for e in enrs
                if e.classes_held > 0
            ]
            avg_c_att = round(sum(c_att_list) / len(c_att_list), 2) if c_att_list else 0.0
        else:
            avg_int = avg_ext = avg_tot = avg_c_att = 0.0

        course_perf.append(
            CoursePerformanceStat(
                code=c_obj.code,
                title=c_obj.title,
                credits=c_obj.credits,
                enrolled_students=enr_count,
                average_internal=avg_int,
                average_external=avg_ext,
                average_total=avg_tot,
                average_attendance=avg_c_att,
            )
        )

    return DepartmentAnalyticsResponse(
        total_students=total_students,
        total_courses=total_courses,
        average_sgpa=avg_sgpa,
        average_attendance_percentage=avg_att,
        eligible_count=eligible_count,
        shortage_count=shortage_count,
        course_performance=course_perf,
        shortage_students=shortage_students,
    )


JAMIA_SYSTEM_PROMPT = (
    "You are the Departmental Academic Query Assistant for a B.Tech CSE 7th Semester prototype "
    "(School of Engineering Sciences & Technology, Jamia Hamdard, New Delhi).\n\n"
    "Configured Illustrative Rules & Ground Truth Data (Demonstration Policy):\n"
    "1. Illustrative Attendance Gate (demo Ordinance 15 placeholder): Minimum 75.0% attendance. Students below 75% are flagged as shortage/debarred in the demo.\n"
    "2. Attendance Recovery Mathematical Formulation: x = ceil(3H - 4A), where A is classes attended and H is classes held.\n"
    "3. Illustrative Grading Scale: O=10, A+=9, A=8, B+=7, B=6, P=5, F=0.\n"
    "4. Demo Circular Parameters: Marksheet pickup placeholder (Room 204), Exam Form deadline placeholder (30 Nov 2026).\n\n"
    "Format responses clearly and concisely using only the verified database figures provided in the prompt."
)


def generate_gemini_response(prompt: str, system_instruction: str = JAMIA_SYSTEM_PROMPT) -> Optional[str]:
    api_key = os.getenv("GEMINI_API_KEY", GEMINI_API_KEY)
    if not api_key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "system_instruction": {"parts": [{"text": system_instruction}]},
    }
    try:
        res = requests.post(url, json=payload, timeout=12)
        if res.status_code == 200:
            data = res.json()
            candidates = data.get("candidates", [])
            if candidates:
                finish_reason = candidates[0].get("finishReason")
                if finish_reason and finish_reason not in ("STOP",):
                    return None
                parts = candidates[0].get("content", {}).get("parts", [])
                text_chunks = [
                    p["text"]
                    for p in parts
                    if isinstance(p, dict) and p.get("text") and not p.get("thought")
                ]
                joined = "".join(text_chunks).strip()
                return joined or None
        return None
    except Exception:
        return None


def _finalize_ai_reply(
    gemini_prompt: str,
    local_reply: str,
    required_any: Optional[List[str]] = None,
    required_all: Optional[List[str]] = None,
) -> tuple[str, str]:
    """Return Gemini response only when complete and grounded in expected facts."""
    gemini_text = generate_gemini_response(gemini_prompt)
    if gemini_text:
        has_all = not required_all or all(tok in gemini_text for tok in required_all)
        has_any = not required_any or any(tok in gemini_text for tok in required_any)
        if has_all and has_any:
            return gemini_text, "gemini-2.5-flash"
    return local_reply, "local-rules-engine"


def _extract_mutation_with_gemini(
    message: str, all_students: List[StudentDB], all_courses: List[CourseDB]
) -> Optional[dict]:
    """Use Gemini structured JSON extraction as fallback for natural-language write commands."""
    api_key = os.getenv("GEMINI_API_KEY", GEMINI_API_KEY)
    if not api_key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={api_key}"
    student_hints = [f"{s.name} ({s.enrollment_no})" for s in all_students]
    course_hints = [f"{c.code}: {c.title}" for c in all_courses]
    prompt = (
        "Extract a single database command from this message as strict JSON. "
        "Allowed actions: add_student, delete_student, add_course, delete_course, "
        "enroll_student, mark_attendance, update_marks.\n"
        f"Existing students: {student_hints}\n"
        f"Existing courses: {course_hints}\n"
        f"User message: {message}\n"
        "Return JSON keys only (null if absent): "
        "action, student_name, enrollment_no, email, semester, course_code, "
        "course_title, credits, is_present, count, internal_marks, external_marks."
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        res = requests.post(url, json=payload, timeout=8)
        if res.status_code == 200:
            parts = (
                res.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [])
            )
            text_chunks = [
                p["text"]
                for p in parts
                if isinstance(p, dict) and p.get("text") and not p.get("thought")
            ]
            if text_chunks:
                parsed = json.loads("".join(text_chunks).strip())
                if isinstance(parsed, dict):
                    return parsed
    except Exception:
        return None
    return None


def _resolve_student_target(
    text_query: str, all_students: List[StudentDB]
) -> tuple[Optional[StudentDB], List[StudentDB]]:
    """Resolve student by enrollment number, exact full name, or unique first name."""
    q = text_query.lower().strip()
    if not q:
        return None, []
    for s in all_students:
        if s.enrollment_no.lower() in q:
            return s, [s]
    full_matches = [s for s in all_students if s.name.lower() in q]
    if len(full_matches) == 1:
        return full_matches[0], full_matches
    if len(full_matches) > 1:
        return None, full_matches
    first_matches = [
        s for s in all_students if re.search(rf"\b{re.escape(s.name.split()[0].lower())}\b", q)
    ]
    if len(first_matches) == 1:
        return first_matches[0], first_matches
    return None, first_matches


COURSE_ALIAS_MAP = {
    "java": "BTCSE-702",
    "advance java": "BTCSE-702",
    "advanced java": "BTCSE-702",
    "adbms": "BTCSE-704",
    "dbms": "BTCSE-704",
    "advanced dbms": "BTCSE-704",
    "encryption": "BTCSE-703",
    "compression": "BTCSE-703",
    "dec": "BTCSE-703",
    "crypto": "BTCSE-703",
    "data science": "BTCSE-DED51",
    "ded51": "BTCSE-DED51",
}


def _resolve_course_target(text_query: str, all_courses: List[CourseDB]) -> Optional[CourseDB]:
    """Resolve course by code (hyphen-insensitive), title match, or departmental alias."""
    q = text_query.lower().strip()
    if not q:
        return None
    q_compact = q.replace("-", "")
    for c in all_courses:
        if c.code.lower() in q or c.code.lower().replace("-", "") in q_compact:
            return c
    for c in all_courses:
        if c.title.lower() in q:
            return c
    for alias, code in COURSE_ALIAS_MAP.items():
        if re.search(rf"\b{re.escape(alias)}\b", q):
            matched = next((c for c in all_courses if c.code == code), None)
            if matched:
                return matched
    return None


def _detect_mutation_kind(
    q: str, all_students: List[StudentDB], all_courses: List[CourseDB]
) -> Optional[str]:
    """Classify write intents cleanly without catching read-only informational questions."""
    if q.startswith(("what ", "why ", "how ", "when ", "who ", "which ")):
        return None
    has_student_match, _ = _resolve_student_target(q, all_students)
    has_course_match = _resolve_course_target(q, all_courses)

    if (
        re.search(
            r"\b(send|dispatch|broadcast|forward|notify|deliver)\b.*\b(notice|circular|warning|alert|message|msg|text|whatsapp)\b",
            q,
        )
        or re.search(
            r"\b(send|broadcast|message|msg|notify|text|forward)\b.*(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)",
            q,
        )
        or re.search(r"\bbroadcast\b", q)
    ):
        return "send_whatsapp_broadcast"

    if re.search(r"\b(delete|remove)\b.*\b(student)\b", q) or (
        re.search(r"\b(delete|remove)\b", q) and has_student_match is not None and not re.search(r"\b(course|subject)\b", q)
    ):
        return "delete_student"
    if re.search(r"\b(delete|remove|drop)\b.*\b(course|subject)\b", q) or (
        re.search(r"\b(delete|remove|drop)\b", q) and has_course_match is not None
    ):
        return "delete_course"
    if re.search(r"\b(add|create|register|onboard)\b.*\b(course|subject)\b", q):
        return "add_course"
    if (
        re.search(r"\b(add|create|register|onboard)\b.*\bstudent\b", q)
        or (
            re.search(r"\b(add|create|register|onboard)\b", q)
            and ("enr-" in q or re.search(r"\benrollment\b", q) or "@" in q)
        )
    ):
        return "add_student"
    if re.search(r"\b(mark|record|log|add)\b.*\b(present|absent)\b", q) or (
        re.search(r"\b(mark|record|log)\b", q)
        and re.search(r"\b(attendance|class|classes|lecture|lectures)\b", q)
    ):
        return "mark_attendance"
    if re.search(r"\b(update|set|change|edit|modify|give)\b", q) and re.search(
        r"\b(internal|external|marks?|score)\b", q
    ):
        return "update_marks"
    if re.search(r"\benroll\b", q) and (has_course_match is not None or re.search(r"\b(in|into)\b", q)):
        return "enroll_student"
    return None


def _ai_add_student(db: Session, message: str, all_students: List[StudentDB]) -> AIChatResponse:
    email_m = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", message)
    enr_m = re.search(
        r"(?:\b(?:enr(?:oll(?:ment)?)?(?:\s*no\.?)?)\s*[:=#-]?\s*([A-Za-z0-9-]+)|\b(ENR-[A-Za-z0-9-]+)\b)",
        message,
        re.IGNORECASE,
    )
    sem_m = re.search(r"\bsem(?:ester)?\s*[:=#-]?\s*([1-8])\b", message, re.IGNORECASE)

    email_val = email_m.group(0).strip() if email_m else None
    enr_val = (enr_m.group(1) or enr_m.group(2)).strip().upper() if enr_m else None
    if enr_val in {"NO", "IS", "NUMBER", "ID"}:
        enr_val = None
    sem_val = int(sem_m.group(1)) if sem_m else 7

    cleaned = message
    if email_m:
        cleaned = cleaned.replace(email_m.group(0), " ")
    if enr_m:
        cleaned = cleaned.replace(enr_m.group(0), " ")
    if sem_m:
        cleaned = cleaned.replace(sem_m.group(0), " ")

    cleaned = re.sub(
        r"\b(please|kindly|add|create|register|onboard|new|a|the|student|named?|with|and|email|mail|id|enrollment|enroll|enr|no|number|semester|sem|for|to|database|db)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    candidate_name = re.sub(r"[^A-Za-z\s]", " ", cleaned)
    candidate_name = re.sub(r"\s+", " ", candidate_name).strip()

    if len(candidate_name) < 2:
        gem = _extract_mutation_with_gemini(message, all_students, db.query(CourseDB).all())
        if gem:
            candidate_name = (gem.get("student_name") or "").strip()
            enr_val = enr_val or ((gem.get("enrollment_no") or "").strip().upper() or None)
            email_val = email_val or ((gem.get("email") or "").strip() or None)
            if gem.get("semester"):
                sem_val = int(gem["semester"])

    if len(candidate_name) < 2:
        return AIChatResponse(
            reply="⚠️ Please provide the student's name (e.g., `Add student Kabir Khan enrollment ENR-2023-105 email kabir@example.edu`).",
            tool_called="ai_add_student",
            model_used="local-rules-engine",
        )

    if not enr_val:
        next_num = 101 + db.query(StudentDB).count()
        while db.query(StudentDB).filter(StudentDB.enrollment_no == f"ENR-2026-{next_num}").first():
            next_num += 1
        enr_val = f"ENR-2026-{next_num}"

    if not email_val:
        slug = re.sub(r"\s+", ".", candidate_name.lower())
        candidate_email = f"{slug}@example.edu"
        if db.query(StudentDB).filter(StudentDB.email == candidate_email).first():
            candidate_email = f"{slug}.{enr_val.lower()}@example.edu"
        email_val = candidate_email

    payload = StudentCreate(
        enrollment_no=enr_val,
        name=candidate_name,
        email=email_val,
        semester=sem_val,
    )
    created, login_uname = create_student_record(db, payload)
    return AIChatResponse(
        reply=(
            f"✅ **Student Added to Departmental Database**\n\n"
            f"- **Name:** {created.name}\n"
            f"- **Enrollment No:** `{created.enrollment_no}`\n"
            f"- **Email:** `{created.email}` | **Semester:** {created.semester}\n"
            f"- **Portal Login:** `{login_uname}` (default password: `student123`)"
        ),
        tool_called="ai_add_student",
        tool_data={"student_id": created.id, "enrollment_no": created.enrollment_no, "username": login_uname},
        model_used="local-rules-engine",
    )


def _ai_delete_student(db: Session, message: str, all_students: List[StudentDB]) -> AIChatResponse:
    target, matches = _resolve_student_target(message, all_students)
    if not target and len(matches) > 1:
        opts = ", ".join([f"{m.name} (`{m.enrollment_no}`)" for m in matches])
        return AIChatResponse(
            reply=f"⚠️ Multiple students matched: {opts}. Please specify the exact enrollment number to delete.",
            tool_called="ai_delete_student",
            model_used="local-rules-engine",
        )
    if not target:
        return AIChatResponse(
            reply="⚠️ Student not found in the database. Specify the student's full name or enrollment number (e.g., `Delete student ENR-2023-105`).",
            tool_called="ai_delete_student",
            model_used="local-rules-engine",
        )
    deleted_name, deleted_enr, deleted_id = target.name, target.enrollment_no, target.id
    delete_student_record(db, target)
    return AIChatResponse(
        reply=(
            f"🗑️ **Student Record Deleted**\n\n"
            f"Removed **{deleted_name}** (`{deleted_enr}`) along with linked enrollments and login credentials."
        ),
        tool_called="ai_delete_student",
        tool_data={"deleted_student_id": deleted_id, "enrollment_no": deleted_enr},
        model_used="local-rules-engine",
    )


def _ai_mark_attendance(db: Session, message: str, all_students: List[StudentDB]) -> AIChatResponse:
    q = message.lower()
    all_courses = db.query(CourseDB).all()
    student, matches = _resolve_student_target(q, all_students)
    if not student and len(matches) > 1:
        opts = ", ".join([f"{m.name} (`{m.enrollment_no}`)" for m in matches])
        return AIChatResponse(
            reply=f"⚠️ Multiple students matched ({opts}). Please include the enrollment number.",
            tool_called="ai_mark_attendance",
            model_used="local-rules-engine",
        )

    course = _resolve_course_target(q, all_courses)
    count_m = re.search(r"\b(\d{1,2})\s*(?:times?|lectures?|classes?|sessions?)\b", q)
    count = int(count_m.group(1)) if count_m else 1
    if count < 1 or count > 50:
        return AIChatResponse(
            reply="⚠️ Attendance count per command must be between 1 and 50.",
            tool_called="ai_mark_attendance",
            model_used="local-rules-engine",
        )

    if re.search(r"\babsent\b", q):
        is_present = False
    elif re.search(r"\bpresent\b", q):
        is_present = True
    else:
        return AIChatResponse(
            reply="⚠️ Please specify `present` or `absent` (e.g., `Mark Diya Patel present in BTCSE-704`).",
            tool_called="ai_mark_attendance",
            model_used="local-rules-engine",
        )

    if not student or not course:
        gem = _extract_mutation_with_gemini(message, all_students, all_courses)
        if gem:
            if not student:
                student, _ = _resolve_student_target(
                    f"{gem.get('student_name', '')} {gem.get('enrollment_no', '')}",
                    all_students,
                )
            if not course and gem.get("course_code"):
                course = _resolve_course_target(str(gem["course_code"]), all_courses)

    if not student:
        return AIChatResponse(
            reply="⚠️ Could not identify which student to mark attendance for.",
            tool_called="ai_mark_attendance",
            model_used="local-rules-engine",
        )

    student_enrs = db.query(EnrollmentDB).filter(EnrollmentDB.student_id == student.id).all()
    if not course and len(student_enrs) == 1:
        course = db.query(CourseDB).filter(CourseDB.code == student_enrs[0].course_code).first()
    if not course:
        enrolled_codes = ", ".join([e.course_code for e in student_enrs]) or "None"
        return AIChatResponse(
            reply=f"⚠️ Please specify the course code for **{student.name}** (Enrolled in: `{enrolled_codes}`).",
            tool_called="ai_mark_attendance",
            model_used="local-rules-engine",
        )

    enr = (
        db.query(EnrollmentDB)
        .filter(EnrollmentDB.student_id == student.id, EnrollmentDB.course_code == course.code)
        .first()
    )
    if not enr:
        return AIChatResponse(
            reply=f"⚠️ **{student.name}** is not enrolled in `{course.code}`. Say `Enroll {student.name} in {course.code}` first.",
            tool_called="ai_mark_attendance",
            model_used="local-rules-engine",
        )

    enr.classes_held += count
    if is_present:
        enr.classes_attended += count
    db.commit()

    pct, status_str = calculate_attendance_metrics(enr.classes_attended, enr.classes_held)
    sc = build_student_scorecard(db, student)
    status_word = "PRESENT" if is_present else "ABSENT"
    return AIChatResponse(
        reply=(
            f"✅ **Attendance Updated ({status_word} × {count})**\n\n"
            f"- **Student:** {student.name} (`{student.enrollment_no}`)\n"
            f"- **Course:** `{course.code}` ({course.title})\n"
            f"- **Updated Subject Attendance:** {enr.classes_attended}/{enr.classes_held} (**{pct}%** — {status_str})\n"
            f"- **New Overall Attendance:** `{sc.overall_attendance_percentage}%` (**{sc.overall_attendance_eligibility}**)"
        ),
        tool_called="ai_mark_attendance",
        tool_data={
            "student_id": student.id,
            "course_code": course.code,
            "classes_attended": enr.classes_attended,
            "classes_held": enr.classes_held,
            "overall_attendance": sc.overall_attendance_percentage,
        },
        model_used="local-rules-engine",
    )


def _ai_update_marks(db: Session, message: str, all_students: List[StudentDB]) -> AIChatResponse:
    q = message.lower()
    all_courses = db.query(CourseDB).all()
    student, _ = _resolve_student_target(q, all_students)
    course = _resolve_course_target(q, all_courses)

    int_m = re.search(r"\binternal(?:\s*marks?)?\s*(?:to|=|:|\s)\s*(-?\d+(?:\.\d+)?)", q)
    ext_m = re.search(r"\bexternal(?:\s*marks?)?\s*(?:to|=|:|\s)\s*(-?\d+(?:\.\d+)?)", q)

    if not student or not course or (not int_m and not ext_m):
        gem = _extract_mutation_with_gemini(message, all_students, all_courses)
        if gem:
            if not student:
                student, _ = _resolve_student_target(
                    f"{gem.get('student_name', '')} {gem.get('enrollment_no', '')}", all_students
                )
            if not course and gem.get("course_code"):
                course = _resolve_course_target(str(gem["course_code"]), all_courses)
            if not int_m and gem.get("internal_marks") is not None:
                int_val = float(gem["internal_marks"])
            else:
                int_val = float(int_m.group(1)) if int_m else None
            if not ext_m and gem.get("external_marks") is not None:
                ext_val = float(gem["external_marks"])
            else:
                ext_val = float(ext_m.group(1)) if ext_m else None
        else:
            int_val = float(int_m.group(1)) if int_m else None
            ext_val = float(ext_m.group(1)) if ext_m else None
    else:
        int_val = float(int_m.group(1)) if int_m else None
        ext_val = float(ext_m.group(1)) if ext_m else None

    if not student or not course or (int_val is None and ext_val is None):
        return AIChatResponse(
            reply="⚠️ Specify student, course, and internal/external marks (e.g., `Update Diya Patel marks in BTCSE-704 internal 35 external 50`).",
            tool_called="ai_update_marks",
            model_used="local-rules-engine",
        )

    enr = (
        db.query(EnrollmentDB)
        .filter(EnrollmentDB.student_id == student.id, EnrollmentDB.course_code == course.code)
        .first()
    )
    if not enr:
        return AIChatResponse(
            reply=f"⚠️ **{student.name}** is not enrolled in `{course.code}`.",
            tool_called="ai_update_marks",
            model_used="local-rules-engine",
        )

    new_int = int_val if int_val is not None else enr.internal_marks
    new_ext = ext_val if ext_val is not None else enr.external_marks
    validate_marks_and_attendance(course, new_int, new_ext, enr.classes_held, enr.classes_attended)

    enr.internal_marks = new_int
    enr.external_marks = new_ext
    db.commit()

    sc = build_student_scorecard(db, student)
    pct, grade, _ = calculate_grade_and_points(new_int + new_ext, course.max_internal + course.max_external)
    return AIChatResponse(
        reply=(
            f"✅ **Marks Updated**\n\n"
            f"- **Student:** {student.name} (`{student.enrollment_no}`)\n"
            f"- **Course:** `{course.code}` ({course.title})\n"
            f"- **Scores:** Internal `{new_int}/{course.max_internal}` + External `{new_ext}/{course.max_external}` = **{new_int + new_ext}** ({pct}%, Grade **{grade}**)\n"
            f"- **New Calculated SGPA:** `{sc.sgpa:.2f}`"
        ),
        tool_called="ai_update_marks",
        tool_data={"student_id": student.id, "course_code": course.code, "sgpa": sc.sgpa},
        model_used="local-rules-engine",
    )


def _ai_enroll_student(db: Session, message: str, all_students: List[StudentDB]) -> AIChatResponse:
    all_courses = db.query(CourseDB).all()
    student, _ = _resolve_student_target(message, all_students)
    course = _resolve_course_target(message, all_courses)
    if not student or not course:
        return AIChatResponse(
            reply="⚠️ Specify both an existing student and course code (e.g., `Enroll Rohan Verma in BTCSE-702`).",
            tool_called="ai_enroll_student",
            model_used="local-rules-engine",
        )
    enr = create_enrollment_record(db, student, course)
    return AIChatResponse(
        reply=f"✅ Enrolled **{student.name}** (`{student.enrollment_no}`) in `{course.code}` ({course.title}).",
        tool_called="ai_enroll_student",
        tool_data={"enrollment_id": enr.id, "student_id": student.id, "course_code": course.code},
        model_used="local-rules-engine",
    )


def _ai_course_mutation(db: Session, kind: str, message: str) -> AIChatResponse:
    all_courses = db.query(CourseDB).all()
    if kind == "delete_course":
        course = _resolve_course_target(message, all_courses)
        if not course:
            return AIChatResponse(
                reply="⚠️ Course not found. Specify a valid course code (e.g., `Delete course BTCSE-708`).",
                tool_called="ai_delete_course",
                model_used="local-rules-engine",
            )
        code, title, cid = course.code, course.title, course.id
        delete_course_record(db, course)
        return AIChatResponse(
            reply=f"🗑️ Deleted course `{code}` ({title}) and its enrollments.",
            tool_called="ai_delete_course",
            tool_data={"deleted_course_id": cid, "code": code},
            model_used="local-rules-engine",
        )

    code_m = re.search(r"\b([A-Za-z]{2,8}-[A-Za-z0-9]{2,6})\b", message)
    cred_m = re.search(r"\b(\d{1,2})\s*credits?\b", message, re.IGNORECASE)
    if not code_m:
        return AIChatResponse(
            reply="⚠️ Specify a course code like `BTCSE-708` (e.g., `Add course BTCSE-708 Cloud Computing 4 credits`).",
            tool_called="ai_add_course",
            model_used="local-rules-engine",
        )
    code_val = code_m.group(1).upper()
    credits_val = int(cred_m.group(1)) if cred_m else 4
    title_clean = message.replace(code_m.group(0), " ")
    if cred_m:
        title_clean = title_clean.replace(cred_m.group(0), " ")
    title_clean = re.sub(
        r"\b(please|add|create|new|course|subject|with|credits?|titled?)\b",
        " ",
        title_clean,
        flags=re.IGNORECASE,
    )
    title_clean = re.sub(r"\s+", " ", title_clean).strip(" :-,.") or f"Course {code_val}"
    created = create_course_record(
        db, CourseCreate(code=code_val, title=title_clean, credits=credits_val)
    )
    return AIChatResponse(
        reply=f"✅ Added course `{created.code}` — **{created.title}** ({created.credits} credits).",
        tool_called="ai_add_course",
        tool_data={"course_id": created.id, "code": created.code},
        model_used="local-rules-engine",
    )


_STATIC_NOTICE_TEMPLATES: List[dict] = [
    {
        "label": "📝 Exam Form & Late Fee Alert",
        "group": "Replaces: Examination Cell & Main Class Group",
        "tool_name": "draft_exam_form_notice",
        "keywords": ("exam form", "late fee", "examination"),
        "body": (
            "📢 *JAMIA HAMDARD — SEST DEPT OF CSE*\n"
            "*Ref:* DEMO/CSE/2026/NOT-884\n\n"
            "All registered students of B.Tech CSE 7th Semester are informed regarding *End-Term Examination Form Submission*:\n"
            "1. *Deadline (without late fee):* 30 Nov 2026 (5:00 PM)\n"
            "2. *Late Window:* 01 Dec – 03 Dec 2026 (₹1,000 fine)\n"
            "3. *Mandatory Prerequisite:* Minimum 75.0% attendance (Ordinance 15)."
        ),
    },
    {
        "label": "📄 Marksheet Collection Window",
        "group": "Replaces: Academic Office & Result Group",
        "tool_name": "draft_marksheet_collection_notice",
        "keywords": ("marksheet", "grade card", "pickup", "room 204"),
        "body": (
            "📄 *NOTICE: MARKSHEET COLLECTION WINDOW*\n"
            "*JAMIA HAMDARD — SEST DEPT OF CSE*\n\n"
            "Verified semester grade sheets are available for collection:\n"
            "📍 *Location:* Room 204, SEST 2nd Floor\n"
            "⏰ *Timings:* Mon–Fri, 10:00 AM – 03:00 PM\n"
            "🪪 *Bring:* Original Student ID Card & No-Dues Clearance Slip."
        ),
    },
    {
        "label": "🗓️ Class Cancelled / Timetable & Room Swap",
        "group": "Replaces: Class CR & Lecture Updates Group",
        "tool_name": "draft_timetable_update_notice",
        "keywords": (
            "timetable",
            "class cancelled",
            "cancel class",
            "rescheduled",
            "room change",
            "room swap",
            "lecture schedule",
            "extra class",
            "schedule change",
        ),
        "body": (
            "🗓️ *CLASS TIMETABLE & ROOM UPDATE*\n"
            "*JAMIA HAMDARD — SEST DEPT OF CSE (Ref: JH/SEST/CSE/2026/TT-214)*\n\n"
            "Students of B.Tech CSE 7th Semester please note the updated class schedule:\n"
            "• *Course:* BTCSE-701 / Theory & Lab Session\n"
            "• *Revised Venue / Time:* Smart Lab 2 (3rd Floor SEST), 11:00 AM – 01:00 PM\n"
            "• *Attendance Note:* Biometric / ERP attendance will be marked in the revised slot only."
        ),
    },
    {
        "label": "🧪 Lab Viva, Practical & Assignment Deadline",
        "group": "Replaces: Lab Batch & Subject Submission Groups",
        "tool_name": "draft_lab_viva_notice",
        "keywords": (
            "lab viva",
            "practical",
            "viva",
            "assignment",
            "lab file",
            "project submission",
            "submission deadline",
        ),
        "body": (
            "🧪 *PRACTICAL VIVA & LAB SUBMISSION ALERT*\n"
            "*JAMIA HAMDARD — SEST DEPT OF CSE (Ref: JH/SEST/CSE/2026/LAB-309)*\n\n"
            "All 7th Semester students must complete internal practical & viva requirements:\n"
            "1. *Hardcopy Lab Record:* Checked & signed by respective lab faculty.\n"
            "2. *Capstone / Project Upload:* Final report PDF + repository link before 5:00 PM.\n"
            "3. *External Viva Dress Code:* Formal attire with University ID Card."
        ),
    },
    {
        "label": "💼 Training & Placement Drive / Internship Alert",
        "group": "Replaces: Training & Placement Cell Group",
        "tool_name": "draft_placement_drive_notice",
        "keywords": (
            "placement",
            "internship",
            "t&p",
            "recruitment",
            "campus drive",
            "pre-placement",
            "shortlist",
        ),
        "body": (
            "💼 *CAMPUS PLACEMENT & INTERNSHIP DRIVE*\n"
            "*JAMIA HAMDARD — TRAINING & PLACEMENT CELL (Ref: JH/TPC/2026/418)*\n\n"
            "Registrations are open for upcoming CSE campus hiring:\n"
            "• *Role:* Software Engineer / Winter Intern (2027 Passing Batch)\n"
            "• *Eligibility:* SGPA >= 7.0 & zero active backlogs\n"
            "• *Pre-Placement Talk:* SEST Auditorium at 10:30 AM (Carry 2 printed resumes)."
        ),
    },
    {
        "label": "🪪 Admit Card & Exam Seating Schedule",
        "group": "Replaces: Examination Hall & Datesheet Group",
        "tool_name": "draft_admit_card_notice",
        "keywords": (
            "admit card",
            "hall ticket",
            "datesheet",
            "date sheet",
            "seating plan",
            "seating arrangement",
            "exam hall",
        ),
        "body": (
            "🪪 *ADMIT CARD RELEASE & EXAM SEATING PLAN*\n"
            "*JAMIA HAMDARD — EXAMINATION WING (Ref: JH/EXM/2026/502)*\n\n"
            "End-Term Hall Tickets are now enabled for eligible students:\n"
            "1. *Eligibility Lock:* Only students with >= 75.0% attendance & cleared No-Dues can download.\n"
            "2. *Reporting Time:* Enter exam hall 30 minutes prior; seating plan is posted outside Block A.\n"
            "3. *Mandatory:* Printed Admit Card + Original University ID."
        ),
    },
    {
        "label": "🎓 Scholarship, Fee Deadline & No-Dues Clearance",
        "group": "Replaces: Fee, Scholarship & Admin Notices Group",
        "tool_name": "draft_scholarship_fee_notice",
        "keywords": (
            "scholarship",
            "nsp",
            "tuition fee",
            "fee deadline",
            "semester fee",
            "no-dues",
            "no dues",
            "anti-ragging",
        ),
        "body": (
            "🎓 *SCHOLARSHIP, FEE & NO-DUES COMPLIANCE*\n"
            "*JAMIA HAMDARD — SEST ADMIN OFFICE (Ref: JH/ADM/2026/611)*\n\n"
            "Students are advised to finish pending administrative formalities:\n"
            "• *Semester Tuition Fee:* Clear dues on ERP before portal lock.\n"
            "• *NSP / Merit Scholarship:* Complete biometric verification with Aadhaar & bonafide slip.\n"
            "• *No-Dues Clearance:* Required for admit card and final marksheet release."
        ),
    },
    {
        "label": "🏆 Hackathon, Workshop & CSE Club Event",
        "group": "Replaces: Tech Clubs, IEEE, GDSC & Fests Group",
        "tool_name": "draft_hackathon_club_notice",
        "keywords": (
            "hackathon",
            "workshop",
            "seminar",
            "tech fest",
            "club",
            "ieee",
            "gdsc",
            "coding contest",
            "od leave",
            "duty leave",
        ),
        "body": (
            "🏆 *TECHNICAL WORKSHOP & HACKATHON INVITE*\n"
            "*JAMIA HAMDARD — CSE SOCIETY & IEEE CHAPTER (Ref: JH/CLB/2026/705)*\n\n"
            "Join the hands-on Cloud & AI Systems Bootcamp:\n"
            "• *Venue:* SEST Seminar Hall, 2:00 PM – 4:30 PM\n"
            "• *Team Size:* 2–4 members (Bring laptops & college ID)\n"
            "• *Attendance Credit:* Approved On-Duty (OD) leave will be issued to registered participants."
        ),
    },
    {
        "label": "🚌 Hostel, Library Dues & Campus Transport Alert",
        "group": "Replaces: Hostel, Library & Bus Route Groups",
        "tool_name": "draft_campus_ops_notice",
        "keywords": (
            "hostel",
            "library",
            "bus",
            "shuttle",
            "transport",
            "mess",
            "campus holiday",
            "campus timing",
            "gate",
        ),
        "body": (
            "🚌 *CAMPUS OPERATIONS, LIBRARY & HOSTEL ALERT*\n"
            "*JAMIA HAMDARD — STUDENT WELFARE & OPERATIONS (Ref: JH/OPS/2026/820)*\n\n"
            "Important campus updates consolidated for students:\n"
            "1. *Central Library:* Return overdue semester textbooks this week for fine waiver.\n"
            "2. *Shuttle & Gate Timing:* Evening campus shuttle departs Gate 2 at 5:30 PM.\n"
            "3. *Hostel Notice:* Biometric attendance closes at 10:00 PM sharp."
        ),
    },
]

_PREDRAFTED_NOTICE_KEYWORDS: tuple[str, ...] = tuple(
    kw for tpl in _STATIC_NOTICE_TEMPLATES for kw in tpl["keywords"]
) + ("shortage", "debarred", "attendance", "75")


def _match_static_notice_template(message_lower: str) -> Optional[dict]:
    for tpl in _STATIC_NOTICE_TEMPLATES:
        if any(k in message_lower for k in tpl["keywords"]):
            return tpl
    return None


def _build_shortage_warning_text(db: Session) -> str:
    analytics = compute_department_analytics(db)
    short_names = ", ".join(
        f"{s['name']} ({s['overall_attendance']}%)" for s in analytics.shortage_students
    ) or "None"
    return (
        f"🚨 *OFFICIAL ATTENDANCE SHORTAGE WARNING (Ordinance 15)*\n"
        f"*JAMIA HAMDARD — SEST DEPT OF CSE*\n\n"
        f"Minimum *75.0% attendance* is mandatory for B.Tech End-Term Examinations.\n"
        f"Current Shortage Student(s): *{short_names}*.\n"
        f"Please meet the Course Coordinator (Ms. Gautami Tripathi) immediately."
    )


def _get_all_notice_templates(db: Session) -> List[dict]:
    """Return all static and live-DB notice templates used in Tab 5 Broadcast Hub."""
    items = [
        {
            "label": tpl["label"],
            "group": tpl["group"],
            "tool_name": tpl["tool_name"],
            "body": tpl["body"],
        }
        for tpl in _STATIC_NOTICE_TEMPLATES
    ]
    items.insert(
        2,
        {
            "label": "🚨 75% Attendance Shortage Warning",
            "group": "Replaces: Coordinator & Debarment Alerts",
            "tool_name": "draft_attendance_warning_notice",
            "body": _build_shortage_warning_text(db),
        },
    )
    return items


def _build_notice_template_text(db: Session, message_lower: str) -> tuple[str, str]:
    """Build deterministic departmental notice templates from live database context."""
    matched = _match_static_notice_template(message_lower)
    if matched:
        return matched["body"], matched["tool_name"]
    return _build_shortage_warning_text(db), "draft_attendance_warning_notice"


def _extract_target_phones_and_custom_body(message: str) -> tuple[List[str], Optional[str]]:
    """Extract target Indian WhatsApp numbers and explicit custom text after ':' or quotes."""
    phone_matches = re.findall(r"(?<!\d)(?:\+?91[\s-]?|0)?([6-9]\d{4}[\s-]?\d{5})(?!\d)", message)
    phones: List[str] = []
    for raw_p in phone_matches:
        norm = normalize_phone_digits(raw_p)
        if len(norm) == 10:
            norm = f"91{norm}"
        if norm and norm not in phones:
            phones.append(norm)

    if not phones:
        demo_raw = os.getenv("WHATSAPP_BROADCAST_RECIPIENTS") or os.getenv("WHATSAPP_DEMO_RECIPIENTS", "918076149043")
        for entry in demo_raw.split(","):
            norm = normalize_phone_digits(entry)
            if len(norm) == 10:
                norm = f"91{norm}"
            if norm and not is_whatsapp_admin(norm) and norm not in phones:
                phones.append(norm)
        if not phones:
            for entry in demo_raw.split(","):
                norm = normalize_phone_digits(entry)
                if len(norm) == 10:
                    norm = f"91{norm}"
                if norm and norm not in phones:
                    phones.append(norm)

    quote_m = re.search(r'"([^"]{2,})"|\'([^\']{2,})\'', message)
    colon_m = re.search(r":\s*(.+)$", message, re.DOTALL)
    saying_m = re.search(r"\b(?:saying|that)\s+(.+)$", message, re.IGNORECASE | re.DOTALL)

    candidates: List[Tuple[int, str]] = []
    if colon_m and len(colon_m.group(1).strip()) >= 2:
        candidates.append((colon_m.start(), colon_m.group(1).strip()))
    if quote_m:
        candidates.append((quote_m.start(), (quote_m.group(1) or quote_m.group(2)).strip()))
    if saying_m and len(saying_m.group(1).strip()) >= 2:
        candidates.append((saying_m.start(), saying_m.group(1).strip()))

    custom_text: Optional[str] = None
    if candidates:
        candidates.sort(key=lambda item: item[0])
        custom_text = candidates[0][1]
        if (
            len(custom_text) >= 4
            and custom_text[0] == custom_text[-1]
            and custom_text[0] in ('"', "'")
        ):
            custom_text = custom_text[1:-1].strip()
    return phones, custom_text


def _ai_send_whatsapp_broadcast(db: Session, message: str) -> AIChatResponse:
    """Allow authorized Faculty Admin to send custom texts or pre-drafted circulars via WhatsApp."""
    q = message.lower()
    phones, custom_text = _extract_target_phones_and_custom_body(message)
    if not phones:
        return AIChatResponse(
            reply="⚠️ Specify a target phone number (e.g., `Send exam form notice to 8076149043`).",
            tool_called="ai_send_whatsapp_broadcast",
            model_used="local-rules-engine",
        )

    has_custom_about = bool(re.search(r"\b(?:about|regarding)\s+\S+", q))
    is_predrafted = (not has_custom_about) and any(k in q for k in _PREDRAFTED_NOTICE_KEYWORDS)

    if custom_text:
        body_to_send = f"📢 *Message from Jamia Hamdard CSE Faculty Admin:*\n\n{custom_text}"
        kind_label = "custom_direct_message"
    elif is_predrafted:
        body_to_send, kind_label = _build_notice_template_text(db, q)
    else:
        topic = re.sub(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)", " ", message)
        topic = re.sub(
            r"\b(please|send|dispatch|broadcast|forward|notify|deliver|message|msg|text|whatsapp|notice|circular|to|on|number|all|students|verified|about|regarding)\b",
            " ",
            topic,
            flags=re.IGNORECASE,
        )
        topic = re.sub(r"\s+", " ", topic).strip(" :-,.")
        if len(topic) < 2:
            body_to_send, kind_label = _build_notice_template_text(db, q)
        else:
            gem_draft = generate_gemini_response(
                f"Write a concise, polite WhatsApp departmental notice for Jamia Hamdard B.Tech CSE about: {topic}. Keep under 8 lines."
            )
            body_to_send = gem_draft or f"📢 *JAMIA HAMDARD — SEST DEPT OF CSE*\n\n*Notice:* {topic}"
            kind_label = "ai_custom_broadcast"

    results = [send_meta_whatsapp_text_sync(p, body_to_send) for p in phones]
    sent_count = sum(1 for r in results if r["ok"])
    failed_count = len(results) - sent_count

    status_lines = []
    for r in results:
        if r["ok"]:
            status_lines.append(f"- `{r['recipient']}`: ✅ **DELIVERED** (`HTTP {r['status_code']}`)")
        else:
            status_lines.append(
                f"- `{r['recipient']}`: ❌ **FAILED** (`{r['status_code']}` — recipient may need to send 'hi' first to open 24h Meta window)"
            )

    preview = body_to_send if len(body_to_send) <= 280 else f"{body_to_send[:277]}..."
    return AIChatResponse(
        reply=(
            f"📤 **WhatsApp Broadcast Executed ({sent_count} sent, {failed_count} failed)**\n\n"
            + "\n".join(status_lines)
            + f"\n\n**Dispatched Content ({kind_label}):**\n{preview}"
        ),
        tool_called="ai_send_whatsapp_broadcast",
        tool_data={
            "kind": kind_label,
            "recipients": phones,
            "sent_count": sent_count,
            "failed_count": failed_count,
            "delivery_results": results,
        },
        model_used="local-rules-engine",
    )


def _execute_ai_mutation(
    db: Session, kind: str, message: str, all_students: List[StudentDB]
) -> AIChatResponse:
    """Execute an authorized faculty database or broadcast write command with full validation."""
    try:
        if kind == "send_whatsapp_broadcast":
            return _ai_send_whatsapp_broadcast(db, message)
        if kind == "add_student":
            return _ai_add_student(db, message, all_students)
        if kind == "delete_student":
            return _ai_delete_student(db, message, all_students)
        if kind == "mark_attendance":
            return _ai_mark_attendance(db, message, all_students)
        if kind == "update_marks":
            return _ai_update_marks(db, message, all_students)
        if kind == "enroll_student":
            return _ai_enroll_student(db, message, all_students)
        return _ai_course_mutation(db, kind, message)
    except HTTPException as exc:
        return AIChatResponse(
            reply=f"⚠️ Cannot complete action: {exc.detail}",
            tool_called=f"ai_{kind}",
            model_used="local-rules-engine",
        )
    except ValueError as exc:
        return AIChatResponse(
            reply=f"⚠️ Validation error: {exc}",
            tool_called=f"ai_{kind}",
            model_used="local-rules-engine",
        )


def run_ai_tool_calling_agent(
    db: Session,
    message: str,
    context_student_id: Optional[int] = None,
    caller_role: str = "faculty",
) -> AIChatResponse:
    q = message.lower().strip()
    all_students = db.query(StudentDB).all()
    all_courses = db.query(CourseDB).all()

    # Check Database Mutation / Write Intent FIRST (Strict RBAC Enforced!)
    mutation_kind = _detect_mutation_kind(q, all_students, all_courses)
    if mutation_kind:
        if caller_role == "student":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Students are not authorized to add, update, or delete departmental records",
            )
        if caller_role != "faculty":
            return AIChatResponse(
                reply=(
                    "🚫 *Access Denied (Read-Only Phone)*\n\n"
                    "Your phone number only has permission to query and retrieve academic data.\n"
                    "Adding students, marking attendance, editing marks, or deleting records is restricted to authorized Faculty Admin numbers."
                ),
                tool_called="rbac_write_blocked",
                tool_data={"allowed": False, "requested_action": mutation_kind},
                model_used="rbac-guard",
            )
        return _execute_ai_mutation(db, mutation_kind, message, all_students)

    named_student = next(
        (
            s
            for s in all_students
            if s.name.lower() in q
            or s.name.split()[0].lower() in q
            or s.enrollment_no.lower() in q
        ),
        None,
    )

    # Tool 1: Attendance Shortage Query (Faculty / Demo Webhook only)
    if any(k in q for k in ["shortage", "debarred", "below 75", "< 75", "detained", "ineligible", "low attendance"]):
        if caller_role == "student":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Department-wide attendance shortage lists are restricted to faculty accounts",
            )
        analytics = compute_department_analytics(db)
        shortage_list = analytics.shortage_students
        if not shortage_list:
            reply = "✅ **Excellent News:** No students currently have attendance below the 75% threshold in the Department of Computer Science & Engineering."
            return AIChatResponse(
                reply=reply, tool_called="query_attendance_shortages", tool_data={"count": 0}, model_used="gemini-2.5-flash"
            )

        local_reply = (
            f"🚨 **Departmental Attendance Shortage Warning**\n\n"
            f"Under the configured illustrative threshold (**75.0% minimum**; demo Ordinance 15 rule), "
            f"the following student(s) are flagged for attendance shortage:\n\n"
        )
        for s in shortage_list:
            local_reply += f"- **{s['name']}** (`{s['enrollment_no']}`) — Overall: **{s['overall_attendance']}%** ❌\n"
            for c in s["shortage_courses"]:
                needed = max(0, math.ceil(3 * c["held"] - 4 * c["attended"]))
                local_reply += f"  • *{c['code']} ({c['title']})*: {c['attended']}/{c['held']} classes (**{c['pct']}%**) ➔ *Needs {needed} consecutive lectures to recover.*\n"
        local_reply += "\n> ⚠️ *Illustrative Demo Policy: Flagged students would report to the course coordinator.*"

        gemini_prompt = (
            f"Live Database Query Result:\n"
            f"Students below 75% under illustrative Ordinance 15 demo rule: {shortage_list}\n\n"
            f"User Question: {message}\n"
            f"Provide a clear summary citing the exact students and the configured 75% (Ordinance 15 demo) threshold."
        )
        short_req = [shortage_list[0]["name"].split()[0]] if shortage_list else []
        final_reply, model_name = _finalize_ai_reply(gemini_prompt, local_reply, short_req)

        return AIChatResponse(
            reply=final_reply,
            tool_called="query_attendance_shortages",
            tool_data={"shortage_count": len(shortage_list), "students": shortage_list},
            model_used=model_name,
            suggestions=[
                "Calculate attendance recovery for Diya Patel",
                "Draft official shortage warning notice",
                "View department analytics",
            ],
        )

    # Tool 2: Attendance Recovery Calculator
    if any(k in q for k in ["recovery", "what if", "how many classes", "consecutive", "can miss", "miss classes", "buffer", "reach 75"]):
        if caller_role == "student":
            if named_student and named_student.id != context_student_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Students may only calculate attendance recovery for their own record",
                )
            target_student = (
                db.query(StudentDB).filter(StudentDB.id == context_student_id).first()
                if context_student_id
                else None
            )
        else:
            target_student = named_student
            if not target_student and context_student_id:
                target_student = db.query(StudentDB).filter(StudentDB.id == context_student_id).first()
            if not target_student:
                target_student = db.query(StudentDB).filter(StudentDB.name.like("%Diya%")).first()

        if target_student:
            rec = calculate_recovery_for_student(db, target_student)
            local_reply = (
                f"🧮 **Attendance Recovery Calculator Report**\n\n"
                f"**Student:** {rec.student_name} (`{rec.enrollment_no}`)\n"
                f"**Overall Attendance:** `{rec.overall_attendance_percentage}%` — **{rec.overall_attendance_eligibility.upper()}**\n\n"
                f"**Mathematical Formulation (Jamia 75% Rule):**\n"
                f"$$\\frac{{A + x}}{{H + x}} \\ge 0.75 \\implies x = \\lceil 3H - 4A \\rceil$$\n\n"
                f"| Course Code | Subject | Attended / Held | Percentage | Status | Action Plan |\n"
                f"| :--- | :--- | :---: | :---: | :---: | :--- |\n"
            )
            for c in rec.courses:
                status_icon = "🟢 OK" if c.status == "Eligible" else "🔴 ALERT"
                if c.status == "Shortage":
                    action = f"**Must attend next {c.consecutive_classes_needed} lectures**"
                else:
                    action = f"Safe (Buffer: {c.buffer_classes_can_miss} cuts allowed)"
                local_reply += f"| `{c.course_code}` | {c.course_title} | {c.classes_attended}/{c.classes_held} | {c.current_percentage}% | {status_icon} | {action} |\n"

            if rec.overall_consecutive_needed > 0:
                local_reply += f"\n👉 **Overall Verdict:** Student must attend **{rec.overall_consecutive_needed} consecutive departmental lectures** to clear the debarment gate."
            else:
                local_reply += f"\n👉 **Overall Verdict:** Student is fully eligible. Total attendance buffer: **{rec.overall_buffer_can_miss} classes**."

            gemini_prompt = (
                f"Student Attendance Recovery Query:\n"
                f"Student: {rec.student_name} ({rec.enrollment_no}), Overall: {rec.overall_attendance_percentage}% ({rec.overall_attendance_eligibility})\n"
                f"Consecutive Lectures Needed: {rec.overall_consecutive_needed}\n"
                f"Course Breakdown: {[c.model_dump() for c in rec.courses]}\n"
                f"Formula: x = ceil(3H - 4A)\n\n"
                f"User Question: {message}\n"
                f"Explain the attendance recovery plan clearly with mathematical details."
            )
            final_reply, model_name = _finalize_ai_reply(
                gemini_prompt,
                local_reply,
                [str(rec.overall_attendance_percentage)],
            )

            return AIChatResponse(
                reply=final_reply,
                tool_called="calculate_attendance_recovery",
                tool_data={"student_id": target_student.id, "needed": rec.overall_consecutive_needed},
                model_used=model_name,
                suggestions=[
                    "Check Admit Card clearance status",
                    "Draft notice for this student",
                    "Show student scorecard",
                ],
            )

    # Tool 3: Draft Academic Notice (Faculty / Demo Webhook only)
    if any(k in q for k in ["notice", "circular", "exam form", "marksheet", "announcement", "deadline", "draft"]):
        if caller_role == "student":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Drafting departmental circulars is restricted to faculty accounts",
            )
        matched_static = _match_static_notice_template(q)
        is_shortage_draft = any(k in q for k in ("shortage", "debarred", "attendance", "75"))
        is_explicit_custom = q.startswith("draft circular notice:")

        if not is_explicit_custom and (matched_static or is_shortage_draft):
            final_reply, tool_name = _build_notice_template_text(db, q)
            model_name = "local-rules-engine"
        else:
            local_reply, tool_name = _build_notice_template_text(db, q)
            if is_explicit_custom:
                tool_name = "draft_custom_notice"
            gemini_prompt = (
                f"Draft a concise, structured departmental WhatsApp notice for Jamia Hamdard (SEST Dept of CSE).\n"
                f"User request: {message}\n"
                f"Include 'Jamia Hamdard' in the header and keep it clean and actionable."
            )
            final_reply, model_name = _finalize_ai_reply(
                gemini_prompt, local_reply, required_any=["Jamia Hamdard", "JAMIA HAMDARD"]
            )

        return AIChatResponse(
            reply=final_reply,
            tool_called=tool_name,
            model_used=model_name,
            suggestions=[
                "Send this notice via broadcast hub",
                "Check attendance shortages",
                "View admit card status",
            ],
        )

    # Tool 4: Specific Student Inquiry (Name/enrollment match or authenticated student self-query)
    personal_scorecard_query = any(
        k in q for k in ["my marks", "my scorecard", "my grades", "my sgpa", "my result", "my attendance"]
    )
    if caller_role == "student" and named_student and named_student.id != context_student_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Students may only access their own academic scorecard",
        )

    target_scorecard_student = named_student
    if not target_scorecard_student and personal_scorecard_query and context_student_id:
        target_scorecard_student = (
            db.query(StudentDB).filter(StudentDB.id == context_student_id).first()
        )

    if target_scorecard_student:
        s = target_scorecard_student
        sc = build_student_scorecard(db, s)
        local_reply = (
            f"🎓 **Academic Profile & Scorecard: {s.name}**\n\n"
            f"- **Enrollment No:** `{s.enrollment_no}` | **Semester:** {s.semester}\n"
            f"- **Calculated SGPA:** `{sc.sgpa:.2f}`\n"
            f"- **Total Credits:** `{sc.total_credits_enrolled}`\n"
            f"- **Overall Attendance:** `{sc.overall_attendance_percentage}%` (**{sc.overall_attendance_eligibility}**)\n\n"
            f"**Enrolled Courses:**\n"
        )
        for enr in sc.enrollments:
            local_reply += (
                f"- `{enr.course_code}` ({enr.course_title}): Total **{enr.total_marks}/{enr.max_total}** "
                f"(Grade: **{enr.grade}**, GP: {enr.grade_points}) | "
                f"Attendance: **{enr.classes_attended}/{enr.classes_held}** ({enr.attendance_percentage}%)\n"
            )

        gemini_prompt = (
            f"Student Scorecard Query:\n"
            f"Name: {s.name}, Enrollment: {s.enrollment_no}, SGPA: {sc.sgpa}, Attendance: {sc.overall_attendance_percentage}%\n"
            f"Status: {sc.overall_attendance_eligibility}\n"
            f"Courses: {[e.model_dump() for e in sc.enrollments]}\n"
            f"User Question: {message}"
        )
        final_reply, model_name = _finalize_ai_reply(
            gemini_prompt,
            local_reply,
            required_any=[str(sc.sgpa), f"{sc.sgpa:.2f}"],
            required_all=[s.name],
        )

        suggestions = (
            ["Calculate my attendance recovery", "Show my marks and SGPA", "View illustrative academic rules"]
            if caller_role == "student"
            else [
                f"Calculate attendance recovery for {s.name}",
                f"Check admit card for {s.name}",
                "List all shortage students",
            ]
        )

        return AIChatResponse(
            reply=final_reply,
            tool_called="query_student_scorecard",
            tool_data={"student_id": s.id, "sgpa": sc.sgpa, "attendance": sc.overall_attendance_percentage},
            model_used=model_name,
            suggestions=suggestions,
        )

    # Tool 5: Department Analytics / Performance (Faculty / Demo Webhook only)
    if any(k in q for k in ["analytics", "performance", "average", "stats", "department", "highest", "lowest", "gpa", "sgpa"]):
        if caller_role == "student":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Department-wide analytics are restricted to faculty accounts",
            )
        analytics = compute_department_analytics(db)
        local_reply = (
            f"📊 **Department of CSE — Real-Time Academic Analytics**\n\n"
            f"- 👥 **Total Students Enrolled:** `{analytics.total_students}`\n"
            f"- 📚 **Active Departmental Courses:** `{analytics.total_courses}`\n"
            f"- 🎯 **Batch Average SGPA:** `{analytics.average_sgpa} / 10.0`\n"
            f"- 📈 **Department Attendance Average:** `{analytics.average_attendance_percentage}%`\n"
            f"- 🟢 **Exam Eligible Students:** `{analytics.eligible_count}`\n"
            f"- 🔴 **Debarred / Shortage Students:** `{analytics.shortage_count}`\n\n"
            f"**Subject-Wise Breakdown:**\n"
        )
        for cp in analytics.course_performance:
            local_reply += f"- **{cp.code}** ({cp.title}): Avg Score `{cp.average_total} / 100` | Attendance `{cp.average_attendance}%`\n"

        gemini_prompt = (
            f"Live Department Analytics:\n"
            f"Total Students: {analytics.total_students}, Total Courses: {analytics.total_courses}\n"
            f"Batch Avg SGPA: {analytics.average_sgpa}, Avg Attendance: {analytics.average_attendance_percentage}%\n"
            f"Eligible: {analytics.eligible_count}, Shortage: {analytics.shortage_count}\n"
            f"User Question: {message}"
        )
        final_reply, model_name = _finalize_ai_reply(
            gemini_prompt, local_reply, [str(analytics.average_sgpa)]
        )

        return AIChatResponse(
            reply=final_reply,
            tool_called="compute_department_analytics",
            tool_data={"avg_sgpa": analytics.average_sgpa, "avg_att": analytics.average_attendance_percentage},
            model_used=model_name,
            suggestions=[
                "Who has attendance shortage?",
                "Calculate Diya's attendance recovery",
                "Generate exam admit card",
            ],
        )

    # Tool 6: Academic Rulebook / FAQ Auto-Responder
    local_reply = (
        f"🤖 **Departmental Academic Query Assistant**\n\n"
        f"I can help answer configured academic policy questions and query permitted records:\n\n"
        f"1. **Personal Scorecard & SGPA:** Ask `'Show my marks'` or `'Show my scorecard'` (students) or query by student name (faculty).\n"
        f"2. **Attendance Recovery Calculator:** Calculate consecutive lectures needed to meet the illustrative 75% threshold: $x = \\lceil 3H - 4A \\rceil$.\n"
        f"3. **Illustrative Grading & Demo Rules:** View configured 10-point grade scale and demonstration eligibility criteria."
    )
    if caller_role == "student":
        gemini_prompt = (
            f"Illustrative Rules Context (Demo Prototype — Do NOT cite any other students' records):\n"
            f"- Configured Attendance Threshold: 75.0% (illustrative demo rule)\n"
            f"- Recovery Formula: x = ceil(3H - 4A)\n"
            f"- Grade Scale: O=10 (>=90), A+=9 (>=80), A=8 (>=70), B+=7 (>=60), B=6 (>=50), P=5 (>=40), F=0 (<40)\n\n"
            f"User Question: {message}"
        )
    else:
        gemini_prompt = (
            f"Illustrative Rules Context (Demo Prototype):\n"
            f"- Configured Attendance Threshold: 75.0% (illustrative demo rule)\n"
            f"- Recovery Formula: x = ceil(3H - 4A)\n"
            f"- Grade Scale: O=10 (>=90), A+=9 (>=80), A=8 (>=70), B+=7 (>=60), B=6 (>=50), P=5 (>=40), F=0 (<40)\n\n"
            f"User Question: {message}"
        )
    final_reply, model_name = _finalize_ai_reply(gemini_prompt, local_reply)

    faq_suggestions = (
        ["Show my marks and SGPA", "Calculate my attendance recovery", "What is the illustrative grading scale?"]
        if caller_role == "student"
        else [
            "Who has attendance shortage?",
            "Calculate Diya's recovery",
            "Draft exam form notice",
            "Department analytics",
        ]
    )

    return AIChatResponse(
        reply=final_reply,
        tool_called="academic_rulebook_faq",
        model_used=model_name,
        suggestions=faq_suggestions,
    )


# --- REST Routes for Flagship Capabilities ---

@app.get(
    "/analytics/department",
    response_model=DepartmentAnalyticsResponse,
    tags=["Analytics"],
)
def get_department_analytics(
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    return compute_department_analytics(db)


@app.get(
    "/students/{student_id}/recovery-calculator",
    response_model=StudentRecoveryResponse,
    tags=["Student Portal"],
)
def get_student_recovery(
    student_id: int,
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    student = check_student_or_faculty_access(student_id, current_user, db)
    return calculate_recovery_for_student(db, student)


@app.get(
    "/me/recovery-calculator",
    response_model=StudentRecoveryResponse,
    tags=["Student Portal"],
)
def get_my_recovery(
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    if current_user.role != "student" or current_user.student_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only student accounts have a personal recovery calculator",
        )
    student = db.query(StudentDB).filter(StudentDB.id == current_user.student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return calculate_recovery_for_student(db, student)


@app.get(
    "/students/{student_id}/admit-card",
    response_model=AdmitCardResponse,
    tags=["Student Portal"],
)
def get_student_admit_card(
    student_id: int,
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    student = check_student_or_faculty_access(student_id, current_user, db)
    return generate_student_admit_card(db, student)


@app.get(
    "/me/admit-card",
    response_model=AdmitCardResponse,
    tags=["Student Portal"],
)
def get_my_admit_card(
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    if current_user.role != "student" or current_user.student_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only student accounts have a personal admit card",
        )
    student = db.query(StudentDB).filter(StudentDB.id == current_user.student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return generate_student_admit_card(db, student)


@app.get(
    "/students/{student_id}/no-dues",
    response_model=NoDuesResponse,
    tags=["Student Portal"],
)
def get_student_no_dues(
    student_id: int,
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    student = check_student_or_faculty_access(student_id, current_user, db)
    sc = build_student_scorecard(db, student)
    is_att_ok = (sc.overall_attendance_eligibility == "Eligible")

    lib = NoDuesItem(
        cleared=True,
        details="Central & Departmental Library: All books returned, zero overdue fines.",
    )
    labs = NoDuesItem(
        cleared=is_att_ok,
        details=(
            "CSE Advanced Lab & Practical Records Verified."
            if is_att_ok
            else "Withheld: Mandatory practical attendance shortage (<75%)."
        ),
    )
    acc = NoDuesItem(
        cleared=True,
        details="Jamia Finance & Accounts Office: 7th Semester Tuition and Exam fees cleared.",
    )
    proc = NoDuesItem(
        cleared=True,
        details="Office of Proctor: No pending disciplinary notices or hostel dues.",
    )

    all_cleared = lib.cleared and labs.cleared and acc.cleared and proc.cleared
    return NoDuesResponse(
        student_id=student.id,
        student_name=student.name,
        enrollment_no=student.enrollment_no,
        library=lib,
        labs=labs,
        accounts=acc,
        proctor=proc,
        is_all_cleared=all_cleared,
    )


@app.get(
    "/me/no-dues",
    response_model=NoDuesResponse,
    tags=["Student Portal"],
)
def get_my_no_dues(
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    if current_user.role != "student" or current_user.student_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only student accounts have personal no-dues clearance",
        )
    student = db.query(StudentDB).filter(StudentDB.id == current_user.student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    sc = build_student_scorecard(db, student)
    is_att_ok = (sc.overall_attendance_eligibility == "Eligible")

    lib = NoDuesItem(
        cleared=True,
        details="Central & Departmental Library: All books returned, zero overdue fines.",
    )
    labs = NoDuesItem(
        cleared=is_att_ok,
        details=(
            "CSE Advanced Lab & Practical Records Verified."
            if is_att_ok
            else "Withheld: Mandatory practical attendance shortage (<75%)."
        ),
    )
    acc = NoDuesItem(
        cleared=True,
        details="Jamia Finance & Accounts Office: 7th Semester Tuition and Exam fees cleared.",
    )
    proc = NoDuesItem(
        cleared=True,
        details="Office of Proctor: No pending disciplinary notices or hostel dues.",
    )

    all_cleared = lib.cleared and labs.cleared and acc.cleared and proc.cleared
    return NoDuesResponse(
        student_id=student.id,
        student_name=student.name,
        enrollment_no=student.enrollment_no,
        library=lib,
        labs=labs,
        accounts=acc,
        proctor=proc,
        is_all_cleared=all_cleared,
    )


@app.post("/attendance/batch-register", tags=["Enrollments"])
def batch_register_attendance(
    payload: BatchAttendanceRequest,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    code_clean = payload.course_code.strip().upper()
    course = db.query(CourseDB).filter(CourseDB.code == code_clean).first()
    if not course:
        raise HTTPException(status_code=404, detail=f"Course '{code_clean}' not found")

    updated_count = 0
    present_count = 0
    absent_count = 0

    for item in payload.records:
        enr = (
            db.query(EnrollmentDB)
            .filter(
                EnrollmentDB.course_code == code_clean,
                EnrollmentDB.student_id == item.student_id,
            )
            .first()
        )
        if enr:
            enr.classes_held += 1
            if item.is_present:
                enr.classes_attended += 1
                present_count += 1
            else:
                absent_count += 1
            updated_count += 1

    db.commit()
    return {
        "course_code": code_clean,
        "total_records_updated": updated_count,
        "present_count": present_count,
        "absent_count": absent_count,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.post(
    "/ai/chat",
    response_model=AIChatResponse,
    tags=["AI Assistant"],
)
def ai_chat_endpoint(
    req: AIChatRequest,
    db: Session = Depends(get_db),
    current_user: UserDB = Depends(get_current_user),
):
    ctx_student_id = (
        current_user.student_id if current_user.role == "student" else req.student_id
    )
    return run_ai_tool_calling_agent(
        db, req.message, ctx_student_id, caller_role=current_user.role
    )


# =====================================================================
# PART 12: WHATSAPP WEBHOOK GATEWAY (META CLOUD API & MOBILE SIMULATOR)
# =====================================================================

def normalize_phone_digits(raw: str) -> str:
    return re.sub(r"\D", "", str(raw or ""))


def is_whatsapp_admin(sender_number: str) -> bool:
    """Return True strictly when sender matches WHATSAPP_ADMIN_NUMBERS allowlist."""
    admin_raw = os.getenv("WHATSAPP_ADMIN_NUMBERS", DEFAULT_WHATSAPP_ADMIN_NUMBERS)
    sender_digits = normalize_phone_digits(sender_number)
    if not sender_digits:
        return False
    for entry in admin_raw.split(","):
        admin_digits = normalize_phone_digits(entry)
        if not admin_digits:
            continue
        if sender_digits == admin_digits:
            return True
        if len(admin_digits) == 10 and sender_digits == f"91{admin_digits}":
            return True
        if len(sender_digits) == 10 and admin_digits == f"91{sender_digits}":
            return True
    return False


def _prepare_meta_send_request(
    recipient_phone: str, body: str, phone_number_id_override: Optional[str] = None
) -> tuple[str, dict, dict, Optional[dict]]:
    """Build Meta Graph API URL/headers/payload or return an immediate error result."""
    load_dotenv(override=True)
    meta_token = os.getenv("META_WHATSAPP_TOKEN") or os.getenv("WHATSAPP_TOKEN")
    phone_id = phone_number_id_override or os.getenv("META_PHONE_NUMBER_ID")
    recipient = normalize_phone_digits(recipient_phone)
    if not (meta_token and phone_id and recipient):
        err = {
            "recipient": recipient or recipient_phone,
            "ok": False,
            "status_code": 0,
            "detail": "Missing META_WHATSAPP_TOKEN, META_PHONE_NUMBER_ID, or valid recipient phone.",
        }
        return "", {}, {}, err
    graph_url = f"https://graph.facebook.com/v21.0/{phone_id}/messages"
    headers = {
        "Authorization": f"Bearer {meta_token}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": recipient,
        "type": "text",
        "text": {"body": body},
    }
    return graph_url, headers, payload, None


def send_meta_whatsapp_text_sync(
    recipient_phone: str, body: str, phone_number_id_override: Optional[str] = None
) -> dict:
    """Synchronous Meta Graph API sender safe for sync handlers inside an active event loop."""
    graph_url, headers, payload, err = _prepare_meta_send_request(
        recipient_phone, body, phone_number_id_override
    )
    if err:
        return err
    recipient = payload["to"]
    try:
        resp = requests.post(graph_url, headers=headers, json=payload, timeout=15)
        print(f"[Meta Cloud API] Sent message to {recipient}, status: {resp.status_code}, response: {resp.text}")
        return {
            "recipient": recipient,
            "ok": 200 <= resp.status_code < 300,
            "status_code": resp.status_code,
            "detail": resp.text,
        }
    except Exception as e:
        print(f"[Meta Cloud API Error] Failed to send message: {e}")
        return {"recipient": recipient, "ok": False, "status_code": 0, "detail": str(e)}


async def send_meta_whatsapp_text(
    recipient_phone: str, body: str, phone_number_id_override: Optional[str] = None
) -> dict:
    """Send a text message asynchronously via Meta WhatsApp Cloud API Graph v21.0."""
    graph_url, headers, payload, err = _prepare_meta_send_request(
        recipient_phone, body, phone_number_id_override
    )
    if err:
        return err
    recipient = payload["to"]
    try:
        async with httpx.AsyncClient(timeout=15.0) as http_client:
            resp = await http_client.post(graph_url, headers=headers, json=payload)
            print(f"[Meta Cloud API] Sent message to {recipient}, status: {resp.status_code}, response: {resp.text}")
            return {
                "recipient": recipient,
                "ok": 200 <= resp.status_code < 300,
                "status_code": resp.status_code,
                "detail": resp.text,
            }
    except Exception as e:
        print(f"[Meta Cloud API Error] Failed to send message: {e}")
        return {"recipient": recipient, "ok": False, "status_code": 0, "detail": str(e)}


@app.get("/broadcast/templates", tags=["WhatsApp Integration"])
def list_broadcast_templates(
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    """Return structured college-group notice templates for Tab 5 Broadcast Hub."""
    return {"templates": _get_all_notice_templates(db)}


@app.post("/broadcast/whatsapp", tags=["WhatsApp Integration"])
async def broadcast_whatsapp_notice(
    payload: WhatsAppBroadcastRequest,
    db: Session = Depends(get_db),
    _: UserDB = Depends(require_faculty),
):
    """Faculty-only live broadcast endpoint: filters DB students and sends via Meta Cloud API."""
    all_students = db.query(StudentDB).all()
    matched_students = []
    aud = payload.audience.lower()
    for s in all_students:
        sc = build_student_scorecard(db, s)
        if "shortage" in aud and sc.overall_attendance_eligibility != "Shortage":
            continue
        if "honor" in aud and sc.sgpa < 8.5:
            continue
        matched_students.append(
            {
                "id": s.id,
                "name": s.name,
                "enrollment_no": s.enrollment_no,
                "sgpa": sc.sgpa,
                "attendance_percentage": sc.overall_attendance_percentage,
                "eligibility": sc.overall_attendance_eligibility,
            }
        )

    raw_phones = payload.recipient_phones or [DEFAULT_WHATSAPP_ADMIN_NUMBERS]
    unique_phones = []
    for p in raw_phones:
        norm = normalize_phone_digits(p)
        if len(norm) == 10:
            norm = f"91{norm}"
        if norm and norm not in unique_phones:
            unique_phones.append(norm)

    delivery_results = []
    for phone in unique_phones:
        res = await send_meta_whatsapp_text(phone, payload.message)
        delivery_results.append(res)

    return {
        "audience": payload.audience,
        "matched_students": matched_students,
        "sent_count": sum(1 for r in delivery_results if r["ok"]),
        "failed_count": sum(1 for r in delivery_results if not r["ok"]),
        "delivery_results": delivery_results,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.post("/webhook/whatsapp", tags=["WhatsApp Integration"])
async def whatsapp_webhook_post(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Unified WhatsApp Webhook Gateway:
    - Supports Meta WhatsApp Cloud API (inbound JSON -> RBAC -> AI -> Meta Graph API reply).
    - Supports Streamlit In-App Simulator (format=json).
    - Supports standard XML markup for mobile gateways.
    """
    content_type = request.headers.get("content-type", "").lower()
    incoming_text = ""
    sender_number = "whatsapp:+919876543210"
    is_meta_cloud = False
    phone_number_id = None

    if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
        form_data = await request.form()
        incoming_text = str(form_data.get("Body", "")).strip()
        sender_number = str(form_data.get("From", sender_number)).strip()
    elif "application/json" in content_type:
        try:
            body_json = await request.json()
            # 1. Check for Meta WhatsApp Cloud API structure
            if body_json.get("object") == "whatsapp_business_account" or "entry" in body_json:
                is_meta_cloud = True
                entries = body_json.get("entry", [])
                for entry in entries:
                    for change in entry.get("changes", []):
                        val = change.get("value", {})
                        phone_number_id = val.get("metadata", {}).get("phone_number_id")
                        messages = val.get("messages", [])
                        if messages:
                            msg_obj = messages[0]
                            sender_number = msg_obj.get("from", sender_number)
                            if msg_obj.get("type") == "text":
                                incoming_text = msg_obj.get("text", {}).get("body", "")
            else:
                # 2. Simulator or direct JSON payload
                incoming_text = (
                    body_json.get("Body")
                    or body_json.get("message")
                    or body_json.get("text")
                    or ""
                ).strip()
                sender_number = str(
                    body_json.get("From") or body_json.get("phone") or sender_number
                ).strip()
        except Exception:
            incoming_text = ""
    else:
        raw = (await request.body()).decode("utf-8", errors="ignore")
        incoming_text = raw.strip()

    if not incoming_text:
        if is_meta_cloud:
            # Meta sends delivery receipts / read receipts with no text; return 200 immediately
            return {"status": "ok", "detail": "receipt acknowledged"}
        incoming_text = "help"

    # Enforce Phone-Number RBAC: strictly allowlisted admin numbers get write privileges; others are read-only
    wa_role = "faculty" if is_whatsapp_admin(sender_number) else "whatsapp_readonly"
    ai_res = run_ai_tool_calling_agent(db, incoming_text, caller_role=wa_role)
    reply_body = ai_res.reply

    # Handle Meta WhatsApp Cloud API outbound reply
    if is_meta_cloud:
        if sender_number:
            await send_meta_whatsapp_text(sender_number, reply_body, phone_number_id)

        return {
            "status": "delivered",
            "gateway": "meta_cloud_api",
            "sender": sender_number,
            "access_role": wa_role,
            "reply": reply_body,
            "model_used": ai_res.model_used,
            "tool_called": ai_res.tool_called,
        }

    # Format XML markup for mobile webhook response
    escaped_msg = html.escape(reply_body)
    twiml_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        f"    <Message>{escaped_msg}</Message>\n"
        "</Response>"
    )

    # If client / simulator requested JSON
    is_json = (
        request.query_params.get("format") == "json"
        or "application/json" in request.headers.get("accept", "")
    )
    if is_json:
        return {
            "status": "delivered",
            "sender": sender_number,
            "access_role": wa_role,
            "incoming_message": incoming_text,
            "reply": reply_body,
            "model_used": ai_res.model_used,
            "tool_called": ai_res.tool_called,
            "twiml_xml": twiml_xml,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    return Response(content=twiml_xml, media_type="application/xml")


@app.get("/webhook/whatsapp", tags=["WhatsApp Integration"])
def whatsapp_webhook_get(
    request: Request,
    hub_challenge: Optional[str] = Query(None, alias="hub.challenge"),
    hub_mode: Optional[str] = Query(None, alias="hub.mode"),
    hub_verify_token: Optional[str] = Query(None, alias="hub.verify_token"),
):
    """
    Verification endpoint for Meta WhatsApp Cloud API and webhook health check.
    Meta sends GET request with hub.challenge, hub.mode=subscribe, hub.verify_token.
    """
    if hub_challenge:
        expected_token = os.getenv("META_VERIFY_TOKEN", "jamia_secret_2026")
        if hub_verify_token and hub_verify_token != expected_token:
            return Response(content="Verification token mismatch", status_code=403)
        return Response(content=str(hub_challenge), media_type="text/plain")

    return {
        "status": "online",
        "service": "Jamia Hamdard Departmental WhatsApp AI Webhook",
        "ai_engine": f"Google {GEMINI_MODEL} + Database Tool Calling",
        "supported_gateways": ["Meta WhatsApp Cloud API", "Streamlit Mobile Simulator"],
        "verify_token_configured": bool(os.getenv("META_VERIFY_TOKEN", "jamia_secret_2026")),
        "webhook_url": "/webhook/whatsapp",
    }

