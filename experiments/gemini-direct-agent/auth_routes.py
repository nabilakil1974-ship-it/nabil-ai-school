"""HTTP routes for student login and the administration of accounts, quotas and the spend cap."""
from __future__ import annotations

import os
import secrets
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import accounts

router = APIRouter()
COOKIE = "nabil_session"
COOKIE_SECURE = os.getenv("NABIL_COOKIE_SECURE", "1") != "0"   # set 0 only for http://localhost tests
ADMIN_TOKEN = os.getenv("NABIL_ADMIN_TOKEN", "")

_store: Optional[accounts.Store] = None


def store() -> accounts.Store:
    global _store
    if _store is None:
        _store = accounts.Store()
        seed_students(_store)
    return _store


def seed_students(s: accounts.Store) -> None:
    """Trial on a host without a permanent database: NABIL_SEED_STUDENTS="user:password:Name;user2:password2:Name2"
    recreates these accounts at start-up when they are missing (their daily usage restarts with the server)."""
    for item in filter(None, os.getenv("NABIL_SEED_STUDENTS", "").split(";")):
        parts = item.strip().split(":")
        if len(parts) < 2:
            continue
        try:
            info = s.create_student(parts[0], parts[2] if len(parts) > 2 else parts[0], None, parts[1])
            with s.engine.begin() as c:
                c.execute(accounts.update(accounts.students).where(accounts.students.c.student_id == info["student_id"])
                          .values(must_change_password=False))
        except ValueError:
            pass  # already there


def use_store(s: accounts.Store) -> None:
    """Tests point the app at their own database."""
    global _store
    _store = s


def current_student(request: Optional[Request]) -> Optional[dict]:
    if request is None:
        return None
    return store().student_for_token(request.cookies.get(COOKIE))


def require_admin(request: Request) -> None:
    supplied = request.headers.get("x-nabil-admin", "")
    if not ADMIN_TOKEN or not secrets.compare_digest(supplied, ADMIN_TOKEN):
        raise HTTPException(status_code=403, detail="غير مخوّل.")


def _quota_error(exc: accounts.QuotaError) -> HTTPException:
    return HTTPException(status_code=exc.code, detail={"kind": exc.kind, "message": exc.message})


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class PasswordChange(BaseModel):
    old_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=6, max_length=200)


class NewStudent(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    display_name: str = Field(default="", max_length=120)
    grade: Optional[int] = Field(default=None, ge=1, le=12)
    daily_quota: Optional[int] = Field(default=None, ge=0, le=1000)


class QuotaChange(BaseModel):
    daily_quota: Optional[int] = Field(default=None, ge=0, le=1000)


class TopUp(BaseModel):
    extra_questions: int = Field(ge=1, le=1000)


class StatusChange(BaseModel):
    status: str = Field(pattern="^(active|disabled)$")


def _profile(student: dict) -> dict:
    return {
        "student_id": student["student_id"], "username": student["username"], "display_name": student["display_name"],
        "grade": student["grade"], "must_change_password": bool(student["must_change_password"]),
        "quota": store().quota_status(student),
    }


@router.post("/api/auth/login")
async def login(payload: LoginRequest, request: Request, response: Response):
    try:
        result = await run_in_threadpool(store().login, payload.username, payload.password, request.headers.get("user-agent", ""))
    except accounts.QuotaError as exc:
        raise _quota_error(exc)
    response.set_cookie(COOKIE, result["token"], max_age=accounts.SESSION_DAYS * 86400, httponly=True,
                        secure=COOKIE_SECURE, samesite="lax", path="/")
    student = await run_in_threadpool(store().student_for_token, result["token"])
    return _profile(student)


@router.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    await run_in_threadpool(store().logout, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/api/me")
async def me(request: Request):
    student = await run_in_threadpool(current_student, request)
    if not student:
        raise HTTPException(status_code=401, detail={"kind": "login", "message": "سجّل دخولك أولاً."})
    return _profile(student)


@router.post("/api/auth/change-password")
async def change_password(payload: PasswordChange, request: Request):
    student = await run_in_threadpool(current_student, request)
    if not student:
        raise HTTPException(status_code=401, detail={"kind": "login", "message": "سجّل دخولك أولاً."})
    try:
        await run_in_threadpool(store().change_password, student["student_id"], payload.old_password, payload.new_password)
    except accounts.QuotaError as exc:
        raise _quota_error(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"kind": "password", "message": str(exc)})
    return {"ok": True}


# ---------------- administration (header X-Nabil-Admin: NABIL_ADMIN_TOKEN) ----------------
@router.post("/api/admin/students")
async def admin_create(payload: NewStudent, request: Request):
    require_admin(request)
    try:
        return await run_in_threadpool(store().create_student, payload.username, payload.display_name, payload.grade, None, payload.daily_quota)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/admin/students/{student_id}/reset-password")
async def admin_reset(student_id: str, request: Request):
    require_admin(request)
    try:
        return {"student_id": student_id, "temporary_password": await run_in_threadpool(store().reset_password, student_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="طالب غير موجود.")


@router.post("/api/admin/students/{student_id}/quota")
async def admin_quota(student_id: str, payload: QuotaChange, request: Request):
    require_admin(request)
    try:
        await run_in_threadpool(store().set_daily_quota, student_id, payload.daily_quota)
    except KeyError:
        raise HTTPException(status_code=404, detail="طالب غير موجود.")
    return {"ok": True}


@router.post("/api/admin/students/{student_id}/top-up")
async def admin_top_up(student_id: str, payload: TopUp, request: Request):
    require_admin(request)
    await run_in_threadpool(store().top_up, student_id, payload.extra_questions)
    return {"ok": True}


@router.post("/api/admin/students/{student_id}/status")
async def admin_status(student_id: str, payload: StatusChange, request: Request):
    require_admin(request)
    try:
        await run_in_threadpool(store().set_status, student_id, payload.status)
    except KeyError:
        raise HTTPException(status_code=404, detail="طالب غير موجود.")
    return {"ok": True}


@router.get("/api/admin/report")
async def admin_report(request: Request, month: Optional[str] = None):
    require_admin(request)
    return await run_in_threadpool(store().report, month)
