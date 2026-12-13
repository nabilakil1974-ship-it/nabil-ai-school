"""Student accounts, daily quotas, the central AI spend cap and the usage ledger of NABIL AI.

Design rules (agreed with Ustaz Nabil):
- Each student has a username/password and a fixed student_id; the quota lives in the server database,
  never on the phone. The cookie only carries a random session token (stored hashed).
- Daily quota = questions per day (Asia/Beirut day), independent for each student, plus admin top-ups.
- One central monthly spend cap (default 25 $, hard ceiling 30 $) stops AI requests automatically.
  Before each question the worst-case cost is reserved atomically; after the answer it is settled from the
  real token counts Gemini returns. Failed answers are refunded.
- Estimated cost (official paid prices, for monitoring) is kept apart from actual cost (what was really paid:
  0 while GEMINI_BILLING=free). The student is never charged a fictitious amount: his quota is counted in
  questions, not dollars.
- Every request has a request_id; the same id is never charged twice.
- SQLAlchemy Core with portable types and conditional UPDATEs: the same code runs on SQLite (trial) and
  PostgreSQL (DATABASE_URL=postgresql://...) without rewriting.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import threading
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import (Boolean, case, Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table, Text,
                        create_engine, event, func, insert, select, update)
from sqlalchemy.exc import IntegrityError

TZ = ZoneInfo(os.getenv("NABIL_TIMEZONE", "Asia/Beirut"))
SESSION_DAYS = int(os.getenv("NABIL_SESSION_DAYS", "30"))
DEFAULT_DAILY_QUOTA = int(os.getenv("NABIL_DAILY_QUESTIONS", "20"))
HARD_CEILING_USD = 30.0
SPEND_CAP_USD = min(float(os.getenv("NABIL_SPEND_CAP_USD", "25")), HARD_CEILING_USD)
BILLING_MODE = os.getenv("GEMINI_BILLING", "free").strip().lower()  # "free" or "paid"
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15

# Official paid prices, USD per 1M tokens (text), Gemini API pricing page, 2026-12-13. Thinking tokens are output.
DEFAULT_PRICES = {
    "gemini-3.5-flash-lite": {"in": 0.30, "out": 2.50},
    "gemini-3.1-flash-lite": {"in": 0.25, "out": 1.50},
    "gemini-2.5-flash-lite": {"in": 0.10, "out": 0.40},
}
PRICES = {**DEFAULT_PRICES, **json.loads(os.getenv("NABIL_PRICES_JSON", "{}") or "{}")}

metadata = MetaData()

students = Table(
    "students", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("student_id", String(24), unique=True, nullable=False),
    Column("username", String(64), unique=True, nullable=False),
    Column("password_hash", String(256), nullable=False),
    Column("display_name", String(120), nullable=False, default=""),
    Column("grade", Integer, nullable=True),
    Column("status", String(16), nullable=False, default="active"),       # active | disabled
    Column("must_change_password", Boolean, nullable=False, default=True),
    Column("daily_quota", Integer, nullable=True),                         # NULL = default quota
    Column("failed_logins", Integer, nullable=False, default=0),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

sessions = Table(
    "sessions", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("student_id", String(24), ForeignKey("students.student_id"), nullable=False, index=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("user_agent", String(200), nullable=False, default=""),
)

daily_usage = Table(
    "daily_usage", metadata,
    Column("student_id", String(24), ForeignKey("students.student_id"), primary_key=True),
    Column("day", String(10), primary_key=True),                           # YYYY-MM-DD, Beirut
    Column("questions", Integer, nullable=False, default=0),
    Column("bonus", Integer, nullable=False, default=0),                   # admin top-up for that day
)

monthly_budget = Table(
    "monthly_budget", metadata,
    Column("month", String(7), primary_key=True),                          # YYYY-MM
    Column("cap_usd", Float, nullable=False),
    Column("reserved_usd", Float, nullable=False, default=0.0),
    Column("actual_usd", Float, nullable=False, default=0.0),
    Column("estimated_usd", Float, nullable=False, default=0.0),
)

usage_ledger = Table(
    "usage_ledger", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("request_id", String(64), unique=True, nullable=False),
    Column("student_id", String(24), ForeignKey("students.student_id"), nullable=False, index=True),
    Column("day", String(10), nullable=False, index=True),
    Column("month", String(7), nullable=False, index=True),
    Column("status", String(12), nullable=False),                          # reserved | settled | failed
    Column("model", String(64), nullable=False),
    Column("billing_mode", String(8), nullable=False),
    Column("reserved_usd", Float, nullable=False, default=0.0),
    Column("input_tokens", Integer, nullable=False, default=0),
    Column("output_tokens", Integer, nullable=False, default=0),
    Column("tool_calls", Integer, nullable=False, default=0),
    Column("estimated_usd", Float, nullable=False, default=0.0),
    Column("actual_usd", Float, nullable=False, default=0.0),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("settled_at", DateTime(timezone=True), nullable=True),
    Column("note", Text, nullable=False, default=""),
)

admin_log = Table(
    "admin_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("action", String(40), nullable=False),
    Column("student_id", String(24), nullable=True),
    Column("detail", Text, nullable=False, default=""),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


class QuotaError(Exception):
    """Raised when a question cannot be accepted (quota, budget, duplicate). code is the HTTP status."""

    def __init__(self, code: int, kind: str, message: str):
        super().__init__(message)
        self.code, self.kind, self.message = code, kind, message


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def today(at: Optional[dt.datetime] = None) -> str:
    return (at or now()).astimezone(TZ).strftime("%Y-%m-%d")


def this_month(at: Optional[dt.datetime] = None) -> str:
    return (at or now()).astimezone(TZ).strftime("%Y-%m")


def _aware(value: Optional[dt.datetime]) -> Optional[dt.datetime]:
    # SQLite returns naive datetimes; they were stored in UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + salt.hex() + "$" + digest.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        got = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got.hex(), digest)
    except Exception:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price = PRICES.get(model) or max(PRICES.values(), key=lambda p: p["out"])  # unknown model: dearest price
    return (input_tokens * price["in"] + output_tokens * price["out"]) / 1_000_000


class Store:
    """All database work. Thread-safe; every limit check is a single conditional UPDATE (atomic on SQLite and PostgreSQL)."""

    def __init__(self, url: Optional[str] = None):
        url = url or os.getenv("DATABASE_URL", "").strip()
        if not url:
            # A service must keep accounts, quotas and the ledger across restarts: no permanent database, no start.
            # NABIL_ALLOW_SQLITE=1 is for a developer's own machine only (a local file that a host may wipe).
            if os.getenv("NABIL_ALLOW_SQLITE") != "1":
                raise RuntimeError("DATABASE_URL (PostgreSQL) is required: accounts and quotas must survive restarts.")
            url = "sqlite:///" + os.path.join(os.path.dirname(__file__), ".private", "nabil_accounts.db")
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]   # psycopg 3 driver
        if url.startswith("sqlite:///") and not url.endswith(":memory:"):
            os.makedirs(os.path.dirname(url[len("sqlite:///"):]) or ".", exist_ok=True)
        kwargs: Dict[str, Any] = {"future": True, "pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        self.engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _pragmas(conn, _record):
                cur = conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        metadata.create_all(self.engine)
        self._lock = threading.Lock()  # only guards row creation races in-process; limits are enforced by SQL

    # ---------------- accounts ----------------
    def create_student(self, username: str, display_name: str = "", grade: Optional[int] = None,
                       password: Optional[str] = None, daily_quota: Optional[int] = None, must_change: bool = True) -> Dict[str, Any]:
        username = username.strip().lower()
        if not (3 <= len(username) <= 64) or not username.replace("_", "").replace(".", "").replace("-", "").isalnum():
            raise ValueError("اسم المستخدم: 3 أحرف على الأقل، أحرف وأرقام فقط.")
        temp = password or secrets.token_urlsafe(6)
        sid = "NB-" + secrets.token_hex(4).upper()
        with self.engine.begin() as c:
            try:
                c.execute(insert(students).values(
                    student_id=sid, username=username, password_hash=hash_password(temp), display_name=display_name.strip(),
                    grade=grade, status="active", must_change_password=must_change, daily_quota=daily_quota,
                    failed_logins=0, created_at=now()))
            except IntegrityError:
                raise ValueError("اسم المستخدم مستعمل.")
            c.execute(insert(admin_log).values(action="create_student" if must_change else "self_register", student_id=sid, detail=username, created_at=now()))
        return {"student_id": sid, "username": username, "temporary_password": temp}

    def login(self, username: str, password: str, user_agent: str = "") -> Dict[str, Any]:
        username = (username or "").strip().lower()
        with self.engine.connect() as c:
            row = c.execute(select(students).where(students.c.username == username)).mappings().first()
        if not row or row["status"] != "active":
            verify_password(password, hash_password("x"))  # same time whether or not the user exists
            raise QuotaError(401, "bad_login", "اسم المستخدم أو كلمة السر غلط.")
        locked = _aware(row["locked_until"])
        if locked and locked > now():
            raise QuotaError(429, "locked", "الحساب موقّف مؤقتاً بعد محاولات غلط. جرّب بعد ربع ساعة.")
        if not verify_password(password, row["password_hash"]):
            # the failure counter is committed before the error is raised (an error inside the transaction would undo it)
            with self.engine.begin() as c:
                c.execute(update(students).where(students.c.id == row["id"]).values(failed_logins=students.c.failed_logins + 1))
                fails = c.execute(select(students.c.failed_logins).where(students.c.id == row["id"])).scalar()
                if fails >= MAX_FAILED_LOGINS:
                    c.execute(update(students).where(students.c.id == row["id"]).values(
                        failed_logins=0, locked_until=now() + dt.timedelta(minutes=LOCK_MINUTES)))
            raise QuotaError(401, "bad_login", "اسم المستخدم أو كلمة السر غلط.")
        token = secrets.token_urlsafe(32)
        with self.engine.begin() as c:
            c.execute(update(students).where(students.c.id == row["id"]).values(failed_logins=0, locked_until=None))
            c.execute(insert(sessions).values(token_hash=_token_hash(token), student_id=row["student_id"], created_at=now(),
                                              expires_at=now() + dt.timedelta(days=SESSION_DAYS), user_agent=user_agent[:200]))
        return {"token": token, "student_id": row["student_id"], "must_change_password": bool(row["must_change_password"])}

    def student_for_token(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        with self.engine.connect() as c:
            row = c.execute(select(students, sessions.c.expires_at).join(sessions, sessions.c.student_id == students.c.student_id)
                            .where(sessions.c.token_hash == _token_hash(token))).mappings().first()
        if not row or row["status"] != "active" or _aware(row["expires_at"]) <= now():
            return None
        return dict(row)

    def logout(self, token: Optional[str]) -> None:
        if token:
            with self.engine.begin() as c:
                c.execute(sessions.delete().where(sessions.c.token_hash == _token_hash(token)))

    def change_password(self, student_id: str, old: str, new: str) -> None:
        if len(new or "") < 6:
            raise ValueError("كلمة السر الجديدة لازم تكون 6 أحرف على الأقل.")
        with self.engine.begin() as c:
            row = c.execute(select(students).where(students.c.student_id == student_id)).mappings().first()
            if not row or not verify_password(old, row["password_hash"]):
                raise QuotaError(401, "bad_login", "كلمة السر الحالية غلط.")
            c.execute(update(students).where(students.c.student_id == student_id)
                      .values(password_hash=hash_password(new), must_change_password=False))

    def reset_password(self, student_id: str) -> str:
        temp = secrets.token_urlsafe(6)
        with self.engine.begin() as c:
            done = c.execute(update(students).where(students.c.student_id == student_id).values(
                password_hash=hash_password(temp), must_change_password=True, failed_logins=0, locked_until=None)).rowcount
            if not done:
                raise KeyError(student_id)
            c.execute(sessions.delete().where(sessions.c.student_id == student_id))  # log out every device
            c.execute(insert(admin_log).values(action="reset_password", student_id=student_id, detail="", created_at=now()))
        return temp

    def set_daily_quota(self, student_id: str, quota: Optional[int]) -> None:
        with self.engine.begin() as c:
            if not c.execute(update(students).where(students.c.student_id == student_id).values(daily_quota=quota)).rowcount:
                raise KeyError(student_id)
            c.execute(insert(admin_log).values(action="set_quota", student_id=student_id, detail=str(quota), created_at=now()))

    def set_status(self, student_id: str, status: str) -> None:
        with self.engine.begin() as c:
            if not c.execute(update(students).where(students.c.student_id == student_id).values(status=status)).rowcount:
                raise KeyError(student_id)
            if status != "active":
                c.execute(sessions.delete().where(sessions.c.student_id == student_id))
            c.execute(insert(admin_log).values(action="set_status", student_id=student_id, detail=status, created_at=now()))

    def top_up(self, student_id: str, extra_questions: int, day: Optional[str] = None) -> None:
        """Refill: extra questions for today (or a given day)."""
        day = day or today()
        self._ensure_day_row(student_id, day)
        with self.engine.begin() as c:
            c.execute(update(daily_usage).where((daily_usage.c.student_id == student_id) & (daily_usage.c.day == day))
                      .values(bonus=daily_usage.c.bonus + int(extra_questions)))
            c.execute(insert(admin_log).values(action="top_up", student_id=student_id, detail=f"{day}:+{extra_questions}", created_at=now()))

    # ---------------- quota and budget ----------------
    def _ensure_day_row(self, student_id: str, day: str) -> None:
        with self.engine.begin() as c:
            if c.execute(select(daily_usage.c.day).where((daily_usage.c.student_id == student_id) & (daily_usage.c.day == day))).first():
                return
            try:
                c.execute(insert(daily_usage).values(student_id=student_id, day=day, questions=0, bonus=0))
            except IntegrityError:
                pass  # created by a concurrent request

    def _ensure_month_row(self, month: str) -> None:
        with self.engine.begin() as c:
            if c.execute(select(monthly_budget.c.month).where(monthly_budget.c.month == month)).first():
                return
            try:
                c.execute(insert(monthly_budget).values(month=month, cap_usd=SPEND_CAP_USD, reserved_usd=0.0, actual_usd=0.0, estimated_usd=0.0))
            except IntegrityError:
                pass

    def quota_status(self, student: Dict[str, Any]) -> Dict[str, Any]:
        day = today()
        quota = student.get("daily_quota") if student.get("daily_quota") is not None else DEFAULT_DAILY_QUOTA
        with self.engine.connect() as c:
            row = c.execute(select(daily_usage).where((daily_usage.c.student_id == student["student_id"]) & (daily_usage.c.day == day))).mappings().first()
        used, bonus = (row["questions"], row["bonus"]) if row else (0, 0)
        total = quota + bonus
        remaining = max(0, total - used)
        percent = round(100 * used / total) if total else 100
        return {"day": day, "daily_quota": quota, "bonus": bonus, "total": total, "used": used, "remaining": remaining,
                "percent": percent, "warning": "empty" if remaining == 0 else ("almost" if percent >= 80 else "")}

    def reserve(self, student: Dict[str, Any], request_id: str, model: str, reserve_usd: float) -> Dict[str, Any]:
        """Atomically take one question from today's quota and reserve the worst-case cost in the monthly budget."""
        if not request_id or len(request_id) > 64:
            raise QuotaError(400, "bad_request", "رقم الطلب ناقص.")
        sid, day, month = student["student_id"], today(), this_month()
        quota = student.get("daily_quota") if student.get("daily_quota") is not None else DEFAULT_DAILY_QUOTA
        self._ensure_day_row(sid, day)
        self._ensure_month_row(month)
        with self.engine.begin() as c:
            # 1) the same request is never charged twice
            try:
                c.execute(insert(usage_ledger).values(
                    request_id=request_id, student_id=sid, day=day, month=month, status="reserved", model=model,
                    billing_mode=BILLING_MODE, reserved_usd=reserve_usd, created_at=now(), note=""))
            except IntegrityError:
                raise QuotaError(409, "duplicate", "هالسؤال انبعت قبل وانحسب مرة وحدة.")
            # 2) the student's own quota (conditional update = no race)
            took = c.execute(update(daily_usage)
                             .where((daily_usage.c.student_id == sid) & (daily_usage.c.day == day)
                                    & (daily_usage.c.questions < quota + daily_usage.c.bonus))
                             .values(questions=daily_usage.c.questions + 1)).rowcount
            if not took:
                raise QuotaError(429, "quota", "خلصت أسئلتك لليوم. بترجع تتجدّد بكرا، أو بتحكي الإدارة.")
            # 3) the central budget, only money actually spent counts (free tier = nothing to reserve)
            if BILLING_MODE == "paid":
                ok = c.execute(update(monthly_budget)
                               .where((monthly_budget.c.month == month)
                                      & (monthly_budget.c.actual_usd + monthly_budget.c.reserved_usd + reserve_usd <= monthly_budget.c.cap_usd))
                               .values(reserved_usd=monthly_budget.c.reserved_usd + reserve_usd)).rowcount
                if not ok:
                    raise QuotaError(503, "budget", "الأستاذ نبيل وصل لحدّ الاستعمال الشهري للمنصة. الإدارة بتجدّد قريباً.")
        # any QuotaError above rolls back the whole transaction (ledger row, quota and budget)
        return self.quota_status(student)

    def settle(self, request_id: str, input_tokens: int, output_tokens: int, tool_calls: int = 0, failed: bool = False, note: str = "") -> Dict[str, Any]:
        """Replace the reservation by the real cost. A failed answer gives the question back to the student."""
        with self.engine.begin() as c:
            row = c.execute(select(usage_ledger).where(usage_ledger.c.request_id == request_id)).mappings().first()
            if not row or row["status"] != "reserved":
                return {"settled": False}
            est = cost_usd(row["model"], input_tokens, output_tokens)
            actual = est if row["billing_mode"] == "paid" else 0.0
            c.execute(update(usage_ledger).where((usage_ledger.c.request_id == request_id) & (usage_ledger.c.status == "reserved")).values(
                status="failed" if failed else "settled", input_tokens=input_tokens, output_tokens=output_tokens, tool_calls=tool_calls,
                estimated_usd=est, actual_usd=actual, settled_at=now(), note=note[:500]))
            release = row["reserved_usd"] if row["billing_mode"] == "paid" else 0.0
            left = monthly_budget.c.reserved_usd - release
            c.execute(update(monthly_budget).where(monthly_budget.c.month == row["month"]).values(
                reserved_usd=case((left > 0, left), else_=0.0),
                actual_usd=monthly_budget.c.actual_usd + actual,
                estimated_usd=monthly_budget.c.estimated_usd + est))
            if failed and not output_tokens:
                c.execute(update(daily_usage).where((daily_usage.c.student_id == row["student_id"]) & (daily_usage.c.day == row["day"])
                                                     & (daily_usage.c.questions > 0))
                          .values(questions=daily_usage.c.questions - 1))
        return {"settled": True, "estimated_usd": est, "actual_usd": actual}

    # ---------------- reports ----------------
    def budget_status(self, month: Optional[str] = None) -> Dict[str, Any]:
        month = month or this_month()
        self._ensure_month_row(month)
        with self.engine.connect() as c:
            b = dict(c.execute(select(monthly_budget).where(monthly_budget.c.month == month)).mappings().first())
        b["billing_mode"] = BILLING_MODE
        b["remaining_usd"] = round(max(0.0, b["cap_usd"] - b["actual_usd"] - b["reserved_usd"]), 6)
        b["percent"] = round(100 * (b["actual_usd"] + b["reserved_usd"]) / b["cap_usd"]) if b["cap_usd"] else 100
        return b

    def count_students(self) -> int:
        """Registered students (guest devices from the platform's board are not counted)."""
        with self.engine.connect() as c:
            return c.execute(select(func.count()).select_from(students).where(~students.c.username.like("guest-%"))).scalar() or 0

    def guest(self, gid: str, daily_quota: int, may_create: bool = True) -> Optional[Dict[str, Any]]:
        """A device using Nabil from inside the platform's board: its own account with a small daily quota."""
        username = "guest-" + gid
        with self.engine.connect() as c:
            row = c.execute(select(students).where(students.c.username == username)).mappings().first()
        if row:
            return dict(row) if row["status"] == "active" else None
        if not may_create:
            return None
        try:
            self.create_student(username, "ضيف", None, secrets.token_urlsafe(18), daily_quota, False)
        except ValueError:
            pass
        with self.engine.connect() as c:
            row = c.execute(select(students).where(students.c.username == username)).mappings().first()
        return dict(row) if row else None

    def list_students(self) -> list:
        with self.engine.connect() as c:
            rows = c.execute(select(students).order_by(students.c.id)).mappings().all()
        out = []
        for r in rows:
            q = self.quota_status(dict(r))
            out.append({"student_id": r["student_id"], "username": r["username"], "display_name": r["display_name"], "grade": r["grade"],
                        "status": r["status"], "must_change_password": bool(r["must_change_password"]), "used": q["used"], "total": q["total"]})
        return out

    def report(self, month: Optional[str] = None) -> Dict[str, Any]:
        month = month or this_month()
        with self.engine.connect() as c:
            per = c.execute(select(
                usage_ledger.c.student_id, students.c.username, students.c.display_name,
                func.count().label("questions"),
                func.sum(usage_ledger.c.input_tokens).label("input_tokens"),
                func.sum(usage_ledger.c.output_tokens).label("output_tokens"),
                func.sum(usage_ledger.c.estimated_usd).label("estimated_usd"),
                func.sum(usage_ledger.c.actual_usd).label("actual_usd"),
            ).join(students, students.c.student_id == usage_ledger.c.student_id)
             .where((usage_ledger.c.month == month) & (usage_ledger.c.status == "settled"))
             .group_by(usage_ledger.c.student_id, students.c.username, students.c.display_name)
             .order_by(func.sum(usage_ledger.c.estimated_usd).desc())).mappings().all()
            counts = dict(c.execute(select(usage_ledger.c.status, func.count()).where(usage_ledger.c.month == month)
                                    .group_by(usage_ledger.c.status)).all())
            n_students = c.execute(select(func.count()).select_from(students)).scalar()
        rows = [dict(r) for r in per]
        settled = counts.get("settled", 0)
        est_total = sum(r["estimated_usd"] or 0 for r in rows)
        return {
            "month": month, "budget": self.budget_status(month), "registered_students": n_students,
            "requests": counts, "active_students": len(rows),
            "estimated_usd_total": round(est_total, 6),
            "actual_usd_total": round(sum(r["actual_usd"] or 0 for r in rows), 6),
            "estimated_usd_per_question": round(est_total / settled, 6) if settled else 0,
            "students": rows,
        }
