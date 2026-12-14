"""FastAPI application for KKS Technologies Attandance Calulator."""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    get_auth_state,
    get_session_secret,
    is_https_request,
    set_db_password,
    verify_credentials,
    verify_session_token,
)
from app.calculator import recalculate_month
from app.database import get_connection, get_effective_settings, init_db
from app.exporter import generate_excel_report
from app.parser import parse_attendance_file
from app.salary import calculate_monthly_payroll
from app.sample_data import generate_sample_csv, generate_sample_xlsx

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="KKS Technologies Attandance Calulator",
    version="1.0.0",
    description="Employee Attendance Management System for ZKTeco / ZKTime biometric devices",
    lifespan=lifespan,
)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/status",
    "/api/auth/setup",
    "/api/auth/login",
    "/api/auth/logout",
}


@app.middleware("http")
async def require_auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        with get_connection() as conn:
            secret = get_session_secret(conn)
            user = verify_session_token(token, secret)
        if not user:
            return JSONResponse(status_code=401, content={"detail": "Authentication required."})
        request.state.user = user
    return await call_next(request)


class AuthSetupPayload(BaseModel):
    username: str = "admin"
    password: str = Field(..., min_length=6, max_length=128)


class AuthLoginPayload(BaseModel):
    username: str = "admin"
    password: str = Field(..., min_length=1, max_length=128)


class AuthChangePasswordPayload(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6, max_length=128)


@app.get("/api/auth/status")
def auth_status(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    with get_connection() as conn:
        state = get_auth_state(conn)
        secret = get_session_secret(conn)
        user = verify_session_token(token, secret)
    return {
        "authenticated": bool(user),
        "needs_setup": state["needs_setup"],
        "env_managed": state["env_managed"],
        "username": user or state["username"],
    }


@app.post("/api/auth/setup")
def auth_setup(payload: AuthSetupPayload, request: Request):
    with get_connection() as conn:
        state = get_auth_state(conn)
        if not state["needs_setup"]:
            raise HTTPException(status_code=400, detail="Admin password is already configured.")
        set_db_password(conn, payload.password, payload.username)
        secret = get_session_secret(conn)
        uname = payload.username.strip() or "admin"
        token = create_session_token(uname, secret)

    resp = JSONResponse({"status": "configured", "username": uname})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=SESSION_TTL_SECONDS,
    )
    return resp


@app.post("/api/auth/login")
def auth_login(payload: AuthLoginPayload, request: Request):
    with get_connection() as conn:
        state = get_auth_state(conn)
        if state["needs_setup"]:
            raise HTTPException(status_code=400, detail="Please complete initial admin password setup first.")
        if not verify_credentials(conn, payload.username, payload.password):
            raise HTTPException(status_code=401, detail="Invalid username or password.")
        secret = get_session_secret(conn)
        uname = payload.username.strip() or state["username"]
        token = create_session_token(uname, secret)

    resp = JSONResponse({"status": "authenticated", "username": uname})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        max_age=SESSION_TTL_SECONDS,
    )
    return resp


@app.post("/api/auth/logout")
def auth_logout():
    resp = JSONResponse({"status": "logged_out"})
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp


@app.post("/api/auth/password")
def auth_change_password(payload: AuthChangePasswordPayload, request: Request):
    with get_connection() as conn:
        state = get_auth_state(conn)
        if state["env_managed"]:
            raise HTTPException(
                status_code=400,
                detail="Password is managed by the ADMIN_PASSWORD environment variable on the host.",
            )
        uname = getattr(request.state, "user", state["username"])
        if not verify_credentials(conn, uname, payload.current_password):
            raise HTTPException(status_code=401, detail="Current password is incorrect.")
        set_db_password(conn, payload.new_password, uname)
    return {"status": "password_updated"}


def _validate_month(month: str) -> str:
    if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", month.strip()):
        raise HTTPException(status_code=400, detail="Invalid reporting month format. Expected YYYY-MM.")
    return month.strip()


@app.get("/")
def serve_index():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found.")
    return FileResponse(str(index_path))


@app.get("/api/health")
def health_check():
    return {"status": "ok", "app": "KKS Technologies Attandance Calulator"}


@app.get("/api/months")
def list_months():
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT reporting_month FROM employee_monthly_summaries
            UNION
            SELECT reporting_month FROM upload_batches WHERE status = 'processed'
            UNION
            SELECT reporting_month FROM period_settings
            ORDER BY reporting_month DESC
            """
        ).fetchall()
        months = [r["reporting_month"] for r in rows]
        default_month = months[0] if months else datetime.now().strftime("%Y-%m")
        return {"months": months, "default_month": default_month}


@app.get("/api/settings")
def get_settings(month: str | None = Query(default=None)):
    with get_connection() as conn:
        global_row = conn.execute("SELECT * FROM office_settings WHERE id = 1").fetchone()
        global_settings = dict(global_row)
        global_settings["weekly_holidays"] = json.loads(global_settings["weekly_holidays"])

        effective = get_effective_settings(conn, month) if month else global_settings
        return {
            "global_settings": global_settings,
            "effective_settings": effective,
            "reporting_month": month,
        }


class SettingsPayload(BaseModel):
    weekly_holidays: list[int] = Field(default_factory=lambda: [5, 6])
    shift_preset: str = "shift_1"
    shift_start: str = "20:00"
    shift_end: str = "05:00"
    late_grace_minutes: int = Field(default=5, ge=0, le=240)
    early_grace_minutes: int = Field(default=5, ge=0, le=240)
    duplicate_threshold_minutes: int = Field(default=2, ge=0, le=60)
    calculation_mode: str = "in_out"  # "in_out" | "check_in_only"
    scope: str = "period"  # "global" | "period" | "both"
    reporting_month: str | None = None


@app.put("/api/settings")
def update_settings(payload: SettingsPayload):
    calc_mode = payload.calculation_mode.strip()
    if calc_mode not in {"in_out", "check_in_only"}:
        raise HTTPException(status_code=400, detail="Invalid calculation_mode. Use 'in_out' or 'check_in_only'.")
    # Validate time formats HH:MM
    for label, t_str in (("shift_start", payload.shift_start), ("shift_end", payload.shift_end)):
        if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", t_str.strip()):
            raise HTTPException(status_code=400, detail=f"Invalid {label} format. Use HH:MM (24-hour).")

    holidays = sorted({int(d) for d in payload.weekly_holidays if 0 <= int(d) <= 6})
    if len(holidays) == 7:
        raise HTTPException(status_code=400, detail="Cannot mark all 7 days of the week as holidays.")

    now = datetime.now().isoformat(timespec="seconds")
    holidays_json = json.dumps(holidays)
    recalculated_months: list[str] = []

    with get_connection() as conn:
        if payload.scope in ("global", "both") or not payload.reporting_month:
            conn.execute(
                """
                UPDATE office_settings
                SET weekly_holidays = ?, shift_preset = ?, shift_start = ?, shift_end = ?,
                    late_grace_minutes = ?, early_grace_minutes = ?,
                    duplicate_threshold_minutes = ?, calculation_mode = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    holidays_json,
                    payload.shift_preset,
                    payload.shift_start.strip(),
                    payload.shift_end.strip(),
                    payload.late_grace_minutes,
                    payload.early_grace_minutes,
                    payload.duplicate_threshold_minutes,
                    calc_mode,
                    now,
                ),
            )

        if payload.reporting_month and payload.scope in ("period", "both"):
            month = _validate_month(payload.reporting_month)
            conn.execute(
                """
                INSERT INTO period_settings (
                    reporting_month, weekly_holidays, shift_preset, shift_start, shift_end,
                    late_grace_minutes, early_grace_minutes, duplicate_threshold_minutes, calculation_mode, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(reporting_month) DO UPDATE SET
                    weekly_holidays = excluded.weekly_holidays,
                    shift_preset = excluded.shift_preset,
                    shift_start = excluded.shift_start,
                    shift_end = excluded.shift_end,
                    late_grace_minutes = excluded.late_grace_minutes,
                    early_grace_minutes = excluded.early_grace_minutes,
                    duplicate_threshold_minutes = excluded.duplicate_threshold_minutes,
                    calculation_mode = excluded.calculation_mode,
                    updated_at = excluded.updated_at
                """,
                (
                    month,
                    holidays_json,
                    payload.shift_preset,
                    payload.shift_start.strip(),
                    payload.shift_end.strip(),
                    payload.late_grace_minutes,
                    payload.early_grace_minutes,
                    payload.duplicate_threshold_minutes,
                    calc_mode,
                    now,
                ),
            )

        # Recalculate affected months that have existing attendance data
        if payload.scope == "period" and payload.reporting_month:
            target_months = [_validate_month(payload.reporting_month)]
        else:
            rows = conn.execute(
                "SELECT DISTINCT reporting_month FROM raw_transactions"
            ).fetchall()
            target_months = [r["reporting_month"] for r in rows]
            if payload.reporting_month and payload.reporting_month not in target_months:
                target_months.append(_validate_month(payload.reporting_month))

        for m in target_months:
            has_data = conn.execute(
                "SELECT 1 FROM raw_transactions WHERE reporting_month = ? LIMIT 1", (m,)
            ).fetchone()
            has_corr = conn.execute(
                "SELECT 1 FROM manual_corrections WHERE reporting_month = ? LIMIT 1", (m,)
            ).fetchone()
            if has_data or has_corr:
                recalculate_month(conn, m)
                recalculated_months.append(m)

        effective = get_effective_settings(conn, payload.reporting_month)

    return {
        "status": "updated",
        "effective_settings": effective,
        "recalculated_months": recalculated_months,
    }


@app.post("/api/upload/preview")
async def preview_upload(
    file: UploadFile = File(...),
    reporting_month: str | None = Form(default=None),
):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    filename = file.filename or "attendance.csv"
    clean_month = _validate_month(reporting_month) if reporting_month else None

    with get_connection() as conn:
        settings = get_effective_settings(conn, clean_month)
        existing_keys: set[tuple[str, str]] = set()
        if clean_month:
            rows = conn.execute(
                "SELECT employee_id, punch_datetime FROM raw_transactions WHERE reporting_month = ?",
                (clean_month,),
            ).fetchall()
            existing_keys = {(r["employee_id"], r["punch_datetime"]) for r in rows}

        parsed = parse_attendance_file(
            filename=filename,
            content=content,
            reporting_month=clean_month,
            duplicate_threshold_minutes=int(settings.get("duplicate_threshold_minutes", 2)),
            existing_punch_keys=existing_keys,
        )

        selected_month = clean_month or (
            parsed.detected_months[0] if parsed.detected_months else datetime.now().strftime("%Y-%m")
        )

        # Re-check against existing transactions if month was auto-detected
        if not clean_month and parsed.transactions:
            rows = conn.execute(
                "SELECT employee_id, punch_datetime FROM raw_transactions WHERE reporting_month = ?",
                (selected_month,),
            ).fetchall()
            if rows:
                existing_keys = {(r["employee_id"], r["punch_datetime"]) for r in rows}
                parsed = parse_attendance_file(
                    filename=filename,
                    content=content,
                    reporting_month=selected_month,
                    duplicate_threshold_minutes=int(settings.get("duplicate_threshold_minutes", 2)),
                    existing_punch_keys=existing_keys,
                )

        now = datetime.now().isoformat(timespec="seconds")
        notes = parsed.errors + parsed.warnings
        cursor = conn.execute(
            """
            INSERT INTO upload_batches (
                filename, file_format, file_size, reporting_month, total_rows,
                valid_punches, duplicate_punches, employee_count, status,
                validation_notes, file_blob, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                filename,
                parsed.file_format,
                len(content),
                selected_month,
                len(parsed.transactions),
                parsed.valid_count,
                parsed.duplicate_count,
                parsed.employee_count,
                "invalid" if parsed.errors else "preview",
                json.dumps(notes),
                content,
                now,
            ),
        )
        batch_id = cursor.lastrowid

    preview_rows = [
        {
            "row_number": tx.row_number,
            "employee_id": tx.employee_id,
            "employee_name": tx.employee_name,
            "punch_date": tx.punch_date,
            "punch_time": tx.punch_time,
            "punch_datetime": tx.punch_dt_str,
            "device_state": tx.device_state,
            "is_duplicate": tx.is_duplicate,
            "duplicate_reason": tx.duplicate_reason,
        }
        for tx in parsed.transactions[:250]
    ]

    return {
        "batch_id": batch_id,
        "filename": filename,
        "file_format": parsed.file_format,
        "file_size": len(content),
        "selected_month": selected_month,
        "detected_months": parsed.detected_months,
        "detected_columns": parsed.detected_columns,
        "total_rows": len(parsed.transactions),
        "valid_punches": parsed.valid_count,
        "duplicate_punches": parsed.duplicate_count,
        "employee_count": parsed.employee_count,
        "is_valid": len(parsed.errors) == 0,
        "errors": parsed.errors,
        "warnings": parsed.warnings,
        "preview_rows": preview_rows,
        "preview_truncated": len(parsed.transactions) > 250,
    }


class ProcessUploadPayload(BaseModel):
    batch_id: int
    reporting_month: str
    weekly_holidays: list[int] | None = None
    shift_preset: str | None = None
    shift_start: str | None = None
    shift_end: str | None = None
    late_grace_minutes: int | None = None
    early_grace_minutes: int | None = None
    calculation_mode: str | None = None


@app.post("/api/upload/process")
def process_upload(payload: ProcessUploadPayload):
    month = _validate_month(payload.reporting_month)
    now = datetime.now().isoformat(timespec="seconds")

    with get_connection() as conn:
        batch = conn.execute(
            "SELECT * FROM upload_batches WHERE id = ?",
            (payload.batch_id,),
        ).fetchone()
        if not batch:
            raise HTTPException(status_code=404, detail="Upload batch not found.")
        if batch["status"] == "processed":
            raise HTTPException(status_code=400, detail="This upload batch has already been processed.")
        if not batch["file_blob"]:
            raise HTTPException(status_code=400, detail="Original uploaded file content is missing.")

        # Apply optional period settings provided during upload workflow
        if payload.shift_start and payload.shift_end:
            current = get_effective_settings(conn, month)
            holidays = (
                sorted({int(d) for d in payload.weekly_holidays if 0 <= int(d) <= 6})
                if payload.weekly_holidays is not None
                else current["weekly_holidays"]
            )
            conn.execute(
                """
                INSERT INTO period_settings (
                    reporting_month, weekly_holidays, shift_preset, shift_start, shift_end,
                    late_grace_minutes, early_grace_minutes, duplicate_threshold_minutes, calculation_mode, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(reporting_month) DO UPDATE SET
                    weekly_holidays = excluded.weekly_holidays,
                    shift_preset = excluded.shift_preset,
                    shift_start = excluded.shift_start,
                    shift_end = excluded.shift_end,
                    late_grace_minutes = excluded.late_grace_minutes,
                    early_grace_minutes = excluded.early_grace_minutes,
                    calculation_mode = excluded.calculation_mode,
                    updated_at = excluded.updated_at
                """,
                (
                    month,
                    json.dumps(holidays),
                    payload.shift_preset or current["shift_preset"],
                    payload.shift_start.strip(),
                    payload.shift_end.strip(),
                    payload.late_grace_minutes if payload.late_grace_minutes is not None else current["late_grace_minutes"],
                    payload.early_grace_minutes if payload.early_grace_minutes is not None else current["early_grace_minutes"],
                    current.get("duplicate_threshold_minutes", 2),
                    payload.calculation_mode or current.get("calculation_mode", "in_out"),
                    now,
                ),
            )

        settings = get_effective_settings(conn, month)
        existing_rows = conn.execute(
            "SELECT employee_id, punch_datetime FROM raw_transactions WHERE reporting_month = ?",
            (month,),
        ).fetchall()
        existing_keys = {(r["employee_id"], r["punch_datetime"]) for r in existing_rows}

        parsed = parse_attendance_file(
            filename=batch["filename"],
            content=bytes(batch["file_blob"]),
            reporting_month=month,
            duplicate_threshold_minutes=int(settings.get("duplicate_threshold_minutes", 2)),
            existing_punch_keys=existing_keys,
        )

        if parsed.errors:
            raise HTTPException(status_code=400, detail="; ".join(parsed.errors))

        # Upsert employees
        emp_map = {tx.employee_id: tx.employee_name for tx in parsed.transactions}
        for eid, ename in emp_map.items():
            conn.execute(
                """
                INSERT INTO employees (employee_id, employee_name, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(employee_id) DO UPDATE SET
                    employee_name = excluded.employee_name,
                    updated_at = excluded.updated_at
                """,
                (eid, ename, now, now),
            )

        # Insert immutable raw transactions
        raw_inserts = [
            (
                payload.batch_id,
                month,
                tx.employee_id,
                tx.employee_name,
                tx.punch_date,
                tx.punch_time,
                tx.punch_dt_str,
                tx.device_state,
                json.dumps(tx.raw_row, default=str),
                1 if tx.is_duplicate else 0,
                tx.duplicate_reason,
                now,
            )
            for tx in parsed.transactions
        ]
        conn.executemany(
            """
            INSERT INTO raw_transactions (
                batch_id, reporting_month, employee_id, employee_name,
                punch_date, punch_time, punch_datetime, device_state,
                raw_row_json, is_duplicate, duplicate_reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            raw_inserts,
        )

        notes = parsed.warnings
        conn.execute(
            """
            UPDATE upload_batches
            SET reporting_month = ?, total_rows = ?, valid_punches = ?,
                duplicate_punches = ?, employee_count = ?, status = 'processed',
                validation_notes = ?, processed_at = ?
            WHERE id = ?
            """,
            (
                month,
                len(parsed.transactions),
                parsed.valid_count,
                parsed.duplicate_count,
                parsed.employee_count,
                json.dumps(notes),
                now,
                payload.batch_id,
            ),
        )

        calc_summary = recalculate_month(conn, month)

    return {
        "status": "processed",
        "batch_id": payload.batch_id,
        "reporting_month": month,
        "total_rows": len(parsed.transactions),
        "valid_punches": parsed.valid_count,
        "duplicate_punches": parsed.duplicate_count,
        "employee_count": parsed.employee_count,
        "calculation": calc_summary,
    }


@app.get("/api/uploads")
def list_uploads():
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, filename, file_format, file_size, reporting_month,
                   total_rows, valid_punches, duplicate_punches, employee_count,
                   status, validation_notes, created_at, processed_at
            FROM upload_batches
            ORDER BY id DESC
            """
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["validation_notes"] = json.loads(d["validation_notes"] or "[]")
            items.append(d)
        return {"uploads": items}


@app.get("/api/uploads/{batch_id}/raw")
def get_batch_raw_transactions(batch_id: int, limit: int = Query(default=300, le=2000)):
    with get_connection() as conn:
        batch = conn.execute(
            "SELECT id, filename, reporting_month, status, total_rows FROM upload_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        if not batch:
            raise HTTPException(status_code=404, detail="Batch not found.")
        rows = conn.execute(
            """
            SELECT id, employee_id, employee_name, punch_date, punch_time,
                   punch_datetime, device_state, is_duplicate, duplicate_reason
            FROM raw_transactions
            WHERE batch_id = ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (batch_id, limit),
        ).fetchall()
        return {"batch": dict(batch), "transactions": [dict(r) for r in rows]}


@app.get("/api/uploads/{batch_id}/download")
def download_original_upload(batch_id: int):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT filename, file_blob FROM upload_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        if not row or not row["file_blob"]:
            raise HTTPException(status_code=404, detail="Original uploaded file not found.")
        return Response(
            content=bytes(row["file_blob"]),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{row["filename"]}"'},
        )


@app.get("/api/dashboard")
def get_dashboard(month: str | None = Query(default=None)):
    with get_connection() as conn:
        if not month:
            m_row = conn.execute(
                "SELECT reporting_month FROM employee_monthly_summaries ORDER BY reporting_month DESC LIMIT 1"
            ).fetchone()
            month = m_row["reporting_month"] if m_row else datetime.now().strftime("%Y-%m")
        else:
            month = _validate_month(month)

        settings = get_effective_settings(conn, month)
        summaries = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM employee_monthly_summaries WHERE reporting_month = ? ORDER BY employee_id",
                (month,),
            ).fetchall()
        ]
        daily = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM daily_attendance WHERE reporting_month = ? ORDER BY work_date, employee_id",
                (month,),
            ).fetchall()
        ]

        total_employees = len(summaries)
        scheduled_days = summaries[0]["total_scheduled_days"] if summaries else 0

        # Employee-level counts & person-day totals for crystal clarity
        present_employees = sum(1 for s in summaries if s["present_days"] > 0)
        employees_with_absences = sum(1 for s in summaries if s["absent_days"] > 0)
        employees_with_late = sum(1 for s in summaries if s["late_days"] > 0)
        employees_with_missing = sum(1 for s in summaries if s["missing_punch_days"] > 0)

        total_present_days = sum(s["present_days"] for s in summaries)
        total_on_time_days = sum(s["on_time_days"] for s in summaries)
        total_absent_days = sum(s["absent_days"] for s in summaries)
        total_late_days = sum(s["late_days"] for s in summaries)
        total_leave_days = sum(s["leave_days"] for s in summaries)
        total_missing_days = sum(s["missing_punch_days"] for s in summaries)
        total_working_hours = round(sum(s["total_working_hours"] for s in summaries), 1)
        total_late_minutes = sum(s["total_late_minutes"] for s in summaries)
        total_duplicates = sum(s["duplicate_punch_count"] for s in summaries)

        total_possible_person_days = total_employees * scheduled_days
        overall_att_pct = (
            round((total_present_days / total_possible_person_days) * 100.0, 1)
            if total_possible_person_days > 0
            else 0.0
        )

        # Daily trend aggregation
        daily_map: dict[str, dict[str, Any]] = {}
        for r in daily:
            wd = r["work_date"]
            if wd not in daily_map:
                daily_map[wd] = {
                    "date": wd,
                    "label": wd[5:],  # MM-DD
                    "day_name": r["day_name"][:3],
                    "is_holiday": bool(r["is_holiday"]),
                    "present": 0,
                    "on_time": 0,
                    "late": 0,
                    "absent": 0,
                    "missing": 0,
                    "leave": 0,
                    "late_minutes": 0,
                }
            bucket = daily_map[wd]
            st = r["status"]
            if st == "Present":
                bucket["present"] += 1
                bucket["on_time"] += 1
            elif st == "Late":
                bucket["present"] += 1
                bucket["late"] += 1
            elif st == "Absent":
                bucket["absent"] += 1
            elif st == "Missing Punch":
                bucket["missing"] += 1
            elif st == "On Leave":
                bucket["leave"] += 1
            bucket["late_minutes"] += r["late_minutes"]

        daily_trends = list(daily_map.values())

        # Late arrival stats per employee
        late_stats = sorted(
            [
                {
                    "employee_id": s["employee_id"],
                    "employee_name": s["employee_name"],
                    "late_days": s["late_days"],
                    "total_late_minutes": s["total_late_minutes"],
                }
                for s in summaries
                if s["late_days"] > 0
            ],
            key=lambda x: x["total_late_minutes"],
            reverse=True,
        )

        # Recent activity
        recent_uploads = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, filename, file_format, reporting_month, total_rows,
                       valid_punches, duplicate_punches, status, created_at, processed_at
                FROM upload_batches
                ORDER BY id DESC LIMIT 5
                """
            ).fetchall()
        ]
        recent_corrections = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, reporting_month, employee_id, employee_name, work_date,
                       action, reason, corrected_by, created_at
                FROM correction_audit_log
                ORDER BY id DESC LIMIT 5
                """
            ).fetchall()
        ]
        recent_reports = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, reporting_month, employee_id, report_name, generated_by, created_at
                FROM generated_reports
                ORDER BY id DESC LIMIT 5
                """
            ).fetchall()
        ]

        # Attention items (missing punches in current month)
        missing_alerts = [
            {
                "employee_id": r["employee_id"],
                "employee_name": r["employee_name"],
                "work_date": r["work_date"],
                "check_in": r["check_in"],
                "check_out": r["check_out"],
                "missing_punch_type": r["missing_punch_type"],
            }
            for r in daily
            if r["status"] == "Missing Punch"
        ][:12]

        return {
            "reporting_month": month,
            "settings": settings,
            "kpis": {
                "total_employees": total_employees,
                "present_employees": present_employees,
                "absent_employees": employees_with_absences,
                "late_employees": employees_with_late,
                "employees_with_missing_punches": employees_with_missing,
                "scheduled_working_days": scheduled_days,
                "overall_attendance_percentage": overall_att_pct,
                "total_working_hours": total_working_hours,
                "total_present_days": total_present_days,
                "total_on_time_days": total_on_time_days,
                "total_absent_days": total_absent_days,
                "total_late_days": total_late_days,
                "total_leave_days": total_leave_days,
                "total_missing_punch_days": total_missing_days,
                "total_late_minutes": total_late_minutes,
                "total_duplicates": total_duplicates,
            },
            "charts": {
                "daily_trends": daily_trends,
                "present_vs_absent": {
                    "on_time": total_on_time_days,
                    "late": total_late_days,
                    "absent": total_absent_days,
                    "missing": total_missing_days,
                    "leave": total_leave_days,
                },
                "late_statistics": late_stats,
                "employee_performance": [
                    {
                        "employee_id": s["employee_id"],
                        "employee_name": s["employee_name"],
                        "attendance_percentage": s["attendance_percentage"],
                        "total_working_hours": s["total_working_hours"],
                        "present_days": s["present_days"],
                        "late_days": s["late_days"],
                        "absent_days": s["absent_days"],
                        "missing_punch_days": s["missing_punch_days"],
                    }
                    for s in summaries
                ],
            },
            "recent_activity": {
                "uploads": recent_uploads,
                "corrections": recent_corrections,
                "reports": recent_reports,
            },
            "missing_alerts": missing_alerts,
        }


@app.get("/api/employees")
def list_employees(month: str | None = Query(default=None), search: str = Query(default="")):
    with get_connection() as conn:
        if month:
            month = _validate_month(month)
            rows = conn.execute(
                """
                SELECT employee_id, employee_name, attendance_percentage,
                       present_days, absent_days, late_days, missing_punch_days,
                       total_working_hours
                FROM employee_monthly_summaries
                WHERE reporting_month = ?
                ORDER BY employee_id
                """,
                (month,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT employee_id, employee_name FROM employees ORDER BY employee_id"
            ).fetchall()

        items = [dict(r) for r in rows]
        if search.strip():
            q = search.strip().lower()
            items = [
                e
                for e in items
                if q in e["employee_id"].lower() or q in e["employee_name"].lower()
            ]
        return {"employees": items}


@app.get("/api/reports/employee")
def get_employee_report(
    month: str = Query(...),
    employee_id: str = Query(...),
):
    month = _validate_month(month)
    with get_connection() as conn:
        summary = conn.execute(
            """
            SELECT * FROM employee_monthly_summaries
            WHERE reporting_month = ? AND employee_id = ?
            """,
            (month, employee_id),
        ).fetchone()
        if not summary:
            raise HTTPException(status_code=404, detail="No attendance record found for this employee and month.")

        daily = conn.execute(
            """
            SELECT * FROM daily_attendance
            WHERE reporting_month = ? AND employee_id = ?
            ORDER BY work_date ASC
            """,
            (month, employee_id),
        ).fetchall()

        daily_list = []
        for r in daily:
            d = dict(r)
            d["raw_punches"] = json.loads(d.pop("raw_punches_json", "[]") or "[]")
            daily_list.append(d)

        settings = get_effective_settings(conn, month)
        return {
            "reporting_month": month,
            "settings": settings,
            "summary": dict(summary),
            "daily_records": daily_list,
        }


@app.get("/api/reports/monthly")
def get_monthly_report(
    month: str = Query(...),
    employee_id: str = Query(default="ALL"),
):
    month = _validate_month(month)
    with get_connection() as conn:
        settings = get_effective_settings(conn, month)
        emp_filter = "" if employee_id == "ALL" else " AND employee_id = ?"
        params: list[Any] = [month] if employee_id == "ALL" else [month, employee_id]

        summaries = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM employee_monthly_summaries WHERE reporting_month = ? {emp_filter} ORDER BY employee_id",
                params,
            ).fetchall()
        ]
        daily = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM daily_attendance WHERE reporting_month = ? {emp_filter} ORDER BY work_date, employee_id",
                params,
            ).fetchall()
        ]

        missing_punches = [r for r in daily if r["status"] == "Missing Punch"]
        late_records = [r for r in daily if r["late_minutes"] > 0 or r["status"] == "Late"]
        absent_records = [r for r in daily if r["status"] == "Absent"]
        early_records = [r for r in daily if r["early_departure_minutes"] > 0]

        totals = {
            "employee_count": len(summaries),
            "scheduled_days": summaries[0]["total_scheduled_days"] if summaries else 0,
            "present_days": sum(s["present_days"] for s in summaries),
            "absent_days": sum(s["absent_days"] for s in summaries),
            "leave_days": sum(s["leave_days"] for s in summaries),
            "late_days": sum(s["late_days"] for s in summaries),
            "total_late_minutes": sum(s["total_late_minutes"] for s in summaries),
            "early_departure_days": sum(s["early_departure_days"] for s in summaries),
            "total_early_minutes": sum(s["total_early_minutes"] for s in summaries),
            "total_working_hours": round(sum(s["total_working_hours"] for s in summaries), 2),
            "missing_punch_days": sum(s["missing_punch_days"] for s in summaries),
            "duplicate_punch_count": sum(s["duplicate_punch_count"] for s in summaries),
            "avg_attendance_percentage": (
                round(sum(s["attendance_percentage"] for s in summaries) / len(summaries), 1)
                if summaries
                else 0.0
            ),
        }

        payroll = calculate_monthly_payroll(conn, month, employee_id=employee_id)

        return {
            "reporting_month": month,
            "employee_filter": employee_id,
            "settings": settings,
            "totals": totals,
            "summaries": summaries,
            "missing_punches": missing_punches,
            "late_records": late_records,
            "absent_records": absent_records,
            "early_records": early_records,
            "payroll": payroll,
        }


class SalarySettingItem(BaseModel):
    employee_id: str | None = None
    monthly_salary: float = Field(default=0.0, ge=0.0)
    paid_leave_allowance: int = Field(default=0, ge=0, le=31)
    per_minute_rate_override: float | None = Field(default=None, ge=0.0)


class BulkSalaryPayload(BaseModel):
    items: list[SalarySettingItem]


@app.get("/api/salary")
def get_salary_management(month: str = Query(...), employee_id: str = Query(default="ALL")):
    month = _validate_month(month)
    with get_connection() as conn:
        return calculate_monthly_payroll(conn, month, employee_id=employee_id)


@app.put("/api/salary/{employee_id}")
def update_employee_salary(employee_id: str, payload: SalarySettingItem):
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO employee_salary_settings (
                employee_id, monthly_salary, paid_leave_allowance, per_minute_rate_override, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(employee_id) DO UPDATE SET
                monthly_salary = excluded.monthly_salary,
                paid_leave_allowance = excluded.paid_leave_allowance,
                per_minute_rate_override = excluded.per_minute_rate_override,
                updated_at = excluded.updated_at
            """,
            (
                employee_id,
                round(payload.monthly_salary, 2),
                payload.paid_leave_allowance,
                round(payload.per_minute_rate_override, 4) if payload.per_minute_rate_override is not None else None,
                now,
            ),
        )
    return {"status": "saved", "employee_id": employee_id}


@app.post("/api/salary/bulk")
def bulk_update_salaries(payload: BulkSalaryPayload):
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        for item in payload.items:
            if not item.employee_id:
                continue
            conn.execute(
                """
                INSERT INTO employee_salary_settings (
                    employee_id, monthly_salary, paid_leave_allowance, per_minute_rate_override, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(employee_id) DO UPDATE SET
                    monthly_salary = excluded.monthly_salary,
                    paid_leave_allowance = excluded.paid_leave_allowance,
                    per_minute_rate_override = excluded.per_minute_rate_override,
                    updated_at = excluded.updated_at
                """,
                (
                    item.employee_id,
                    round(item.monthly_salary, 2),
                    item.paid_leave_allowance,
                    round(item.per_minute_rate_override, 4) if item.per_minute_rate_override is not None else None,
                    now,
                ),
            )
    return {"status": "saved", "updated_count": len(payload.items)}


@app.get("/api/corrections")
def list_corrections(month: str = Query(...), employee_id: str | None = Query(default=None)):
    month = _validate_month(month)
    with get_connection() as conn:
        emp_sql = " AND employee_id = ?" if employee_id and employee_id != "ALL" else ""
        params: list[Any] = [month]
        if employee_id and employee_id != "ALL":
            params.append(employee_id)

        active = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM manual_corrections WHERE reporting_month = ? {emp_sql} ORDER BY work_date DESC, id DESC",
                params,
            ).fetchall()
        ]
        audit_log = [
            dict(r)
            for r in conn.execute(
                f"SELECT * FROM correction_audit_log WHERE reporting_month = ? {emp_sql} ORDER BY id DESC LIMIT 200",
                params,
            ).fetchall()
        ]
        flagged = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT work_date, day_name, employee_id, employee_name, check_in, check_out,
                       status, missing_punch_type, late_minutes, early_departure_minutes, is_manual_correction
                FROM daily_attendance
                WHERE reporting_month = ? {emp_sql}
                  AND status IN ('Missing Punch', 'Absent')
                ORDER BY work_date ASC, employee_id ASC
                """,
                params,
            ).fetchall()
        ]
        return {
            "reporting_month": month,
            "active_corrections": active,
            "audit_log": audit_log,
            "flagged_records": flagged,
        }


@app.get("/api/corrections/lookup")
def lookup_day_for_correction(
    month: str = Query(...),
    employee_id: str = Query(...),
    work_date: str = Query(...),
):
    month = _validate_month(month)
    with get_connection() as conn:
        daily = conn.execute(
            """
            SELECT * FROM daily_attendance
            WHERE reporting_month = ? AND employee_id = ? AND work_date = ?
            """,
            (month, employee_id, work_date),
        ).fetchone()
        corr = conn.execute(
            """
            SELECT * FROM manual_corrections
            WHERE reporting_month = ? AND employee_id = ? AND work_date = ?
            """,
            (month, employee_id, work_date),
        ).fetchone()
        settings = get_effective_settings(conn, month)
        daily_dict = dict(daily) if daily else None
        if daily_dict:
            daily_dict["raw_punches"] = json.loads(daily_dict.pop("raw_punches_json", "[]") or "[]")
        return {
            "daily": daily_dict,
            "existing_correction": dict(corr) if corr else None,
            "settings": settings,
        }


class ManualCorrectionPayload(BaseModel):
    reporting_month: str
    employee_id: str
    work_date: str
    corrected_status: str = "Auto"  # Auto | Present | Absent | On Leave | Late
    corrected_check_in: str | None = None
    corrected_check_out: str | None = None
    reason: str = Field(..., min_length=2)
    corrected_by: str = "Admin"


@app.post("/api/corrections")
def save_manual_correction(payload: ManualCorrectionPayload):
    month = _validate_month(payload.reporting_month)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", payload.work_date):
        raise HTTPException(status_code=400, detail="Invalid work_date format. Expected YYYY-MM-DD.")
    if payload.corrected_status not in {"Auto", "Present", "Absent", "On Leave", "Late", ""}:
        raise HTTPException(status_code=400, detail="Invalid corrected_status.")

    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        emp = conn.execute(
            "SELECT employee_name FROM employees WHERE employee_id = ?",
            (payload.employee_id,),
        ).fetchone()
        daily_before = conn.execute(
            """
            SELECT status, check_in, check_out, working_hours, late_minutes,
                   early_departure_minutes, missing_punch_type
            FROM daily_attendance
            WHERE reporting_month = ? AND employee_id = ? AND work_date = ?
            """,
            (month, payload.employee_id, payload.work_date),
        ).fetchone()

        emp_name = emp["employee_name"] if emp else payload.employee_id
        original_snapshot = dict(daily_before) if daily_before else {"status": "No existing record"}

        existing_corr = conn.execute(
            "SELECT id FROM manual_corrections WHERE reporting_month = ? AND employee_id = ? AND work_date = ?",
            (month, payload.employee_id, payload.work_date),
        ).fetchone()
        action = "UPDATED" if existing_corr else "CREATED"

        corr_status = "" if payload.corrected_status == "Auto" else payload.corrected_status
        c_in = payload.corrected_check_in.strip() if payload.corrected_check_in is not None else None
        c_out = payload.corrected_check_out.strip() if payload.corrected_check_out is not None else None

        corrected_input_snapshot = {
            "corrected_status": payload.corrected_status or "Auto",
            "corrected_check_in": c_in,
            "corrected_check_out": c_out,
        }

        conn.execute(
            """
            INSERT INTO manual_corrections (
                reporting_month, employee_id, employee_name, work_date,
                corrected_status, corrected_check_in, corrected_check_out,
                reason, original_snapshot, corrected_snapshot, created_by,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(reporting_month, employee_id, work_date) DO UPDATE SET
                corrected_status = excluded.corrected_status,
                corrected_check_in = excluded.corrected_check_in,
                corrected_check_out = excluded.corrected_check_out,
                reason = excluded.reason,
                corrected_snapshot = excluded.corrected_snapshot,
                created_by = excluded.created_by,
                updated_at = excluded.updated_at
            """,
            (
                month,
                payload.employee_id,
                emp_name,
                payload.work_date,
                corr_status,
                c_in,
                c_out,
                payload.reason.strip(),
                json.dumps(original_snapshot),
                json.dumps(corrected_input_snapshot),
                payload.corrected_by.strip() or "Admin",
                now,
                now,
            ),
        )

        # Recalculate month first so audit log captures exact recalculated result
        recalc = recalculate_month(conn, month)

        daily_after = conn.execute(
            """
            SELECT status, check_in, check_out, working_hours, late_minutes,
                   early_departure_minutes, missing_punch_type
            FROM daily_attendance
            WHERE reporting_month = ? AND employee_id = ? AND work_date = ?
            """,
            (month, payload.employee_id, payload.work_date),
        ).fetchone()
        after_snapshot = dict(daily_after) if daily_after else corrected_input_snapshot

        orig_str = (
            f"Status: {original_snapshot.get('status', '-')}, "
            f"In: {original_snapshot.get('check_in') or '-'}, "
            f"Out: {original_snapshot.get('check_out') or '-'}"
        )
        new_str = (
            f"Status: {after_snapshot.get('status', '-')}, "
            f"In: {after_snapshot.get('check_in') or '-'}, "
            f"Out: {after_snapshot.get('check_out') or '-'}"
        )

        conn.execute(
            """
            INSERT INTO correction_audit_log (
                reporting_month, employee_id, employee_name, work_date,
                action, original_record, corrected_record, reason, corrected_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                month,
                payload.employee_id,
                emp_name,
                payload.work_date,
                action,
                orig_str,
                new_str,
                payload.reason.strip(),
                payload.corrected_by.strip() or "Admin",
                now,
            ),
        )

    return {
        "status": "saved",
        "action": action,
        "updated_day": after_snapshot,
        "recalculation": recalc,
    }


@app.delete("/api/corrections/{correction_id}")
def revert_manual_correction(correction_id: int):
    now = datetime.now().isoformat(timespec="seconds")
    with get_connection() as conn:
        corr = conn.execute(
            "SELECT * FROM manual_corrections WHERE id = ?",
            (correction_id,),
        ).fetchone()
        if not corr:
            raise HTTPException(status_code=404, detail="Manual correction not found.")

        month = corr["reporting_month"]
        eid = corr["employee_id"]
        w_date = corr["work_date"]

        before = conn.execute(
            "SELECT status, check_in, check_out FROM daily_attendance WHERE reporting_month = ? AND employee_id = ? AND work_date = ?",
            (month, eid, w_date),
        ).fetchone()

        conn.execute("DELETE FROM manual_corrections WHERE id = ?", (correction_id,))
        recalc = recalculate_month(conn, month)

        after = conn.execute(
            "SELECT status, check_in, check_out FROM daily_attendance WHERE reporting_month = ? AND employee_id = ? AND work_date = ?",
            (month, eid, w_date),
        ).fetchone()

        orig_str = f"Status: {before['status']}, In: {before['check_in'] or '-'}, Out: {before['check_out'] or '-'}" if before else "Manual Correction"
        new_str = f"Status: {after['status']}, In: {after['check_in'] or '-'}, Out: {after['check_out'] or '-'}" if after else "Reverted to Raw"

        conn.execute(
            """
            INSERT INTO correction_audit_log (
                reporting_month, employee_id, employee_name, work_date,
                action, original_record, corrected_record, reason, corrected_by, created_at
            ) VALUES (?, ?, ?, ?, 'REVERTED', ?, ?, 'Reverted manual correction to original biometric punches', 'Admin', ?)
            """,
            (month, eid, corr["employee_name"], w_date, orig_str, new_str, now),
        )

    return {"status": "reverted", "recalculation": recalc}


@app.get("/api/reports/export")
def export_report(
    month: str = Query(...),
    employee_id: str = Query(default="ALL"),
    format: str = Query(default="xlsx"),
):
    month = _validate_month(month)
    fmt = format.strip().lower()
    if fmt not in {"xlsx", "csv", "json"}:
        raise HTTPException(status_code=400, detail="Unsupported export format. Use xlsx, csv, or json.")

    now = datetime.now().isoformat(timespec="seconds")
    suffix = f"_{employee_id}" if employee_id and employee_id != "ALL" else "_All_Employees"
    filename = f"KKS_Attendance_Report_{month}{suffix}.{fmt}"

    with get_connection() as conn:
        has_data = conn.execute(
            "SELECT 1 FROM employee_monthly_summaries WHERE reporting_month = ? LIMIT 1",
            (month,),
        ).fetchone()
        if not has_data:
            raise HTTPException(status_code=404, detail=f"No processed attendance data found for {month}.")

        if fmt == "xlsx":
            out_bytes = generate_excel_report(conn, month, employee_id=employee_id)
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            emp_sql = "" if employee_id == "ALL" else " AND employee_id = ?"
            params: list[Any] = [month] if employee_id == "ALL" else [month, employee_id]
            summaries = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM employee_monthly_summaries WHERE reporting_month = ? {emp_sql} ORDER BY employee_id",
                    params,
                ).fetchall()
            ]
            daily_rows = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM daily_attendance WHERE reporting_month = ? {emp_sql} ORDER BY employee_id, work_date",
                    params,
                ).fetchall()
            ]
            if fmt == "json":
                payload = {
                    "reporting_month": month,
                    "employee_filter": employee_id,
                    "settings": get_effective_settings(conn, month),
                    "summaries": summaries,
                    "daily_records": daily_rows,
                }
                out_bytes = json.dumps(payload, indent=2, default=str).encode("utf-8")
                media_type = "application/json"
            else:
                import csv as _csv
                import io as _io

                buf = _io.StringIO()
                writer = _csv.writer(buf)
                writer.writerow(
                    [
                        "Work Date", "Day", "Employee ID", "Employee Name",
                        "Check-In", "Check-Out", "Working Hours", "Late (Min)",
                        "Early Depart (Min)", "Status", "Missing Punch Type",
                        "Duplicate Punches", "Manual Correction", "Correction Reason",
                    ]
                )
                for r in daily_rows:
                    writer.writerow(
                        [
                            r["work_date"], r["day_name"], r["employee_id"], r["employee_name"],
                            r["check_in"] or "", r["check_out"] or "", r["working_hours"],
                            r["late_minutes"], r["early_departure_minutes"], r["status"],
                            r["missing_punch_type"] or "", r["duplicate_count"],
                            "Yes" if r["is_manual_correction"] else "No", r["correction_reason"] or "",
                        ]
                    )
                out_bytes = buf.getvalue().encode("utf-8-sig")
                media_type = "text/csv"

        conn.execute(
            """
            INSERT INTO generated_reports (reporting_month, employee_id, report_name, generated_by, created_at)
            VALUES (?, ?, ?, 'Admin', ?)
            """,
            (month, employee_id, filename, now),
        )

    return Response(
        content=out_bytes,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/sample/download")
def download_sample_file(
    format: str = Query(default="xlsx"),
    month: str = Query(default="2026-11"),
):
    month = _validate_month(month)
    if format.lower() == "csv":
        data = generate_sample_csv(month)
        return Response(
            content=data,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="ZKTime_Sample_{month}.csv"'},
        )
    data = generate_sample_xlsx(month)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="ZKTime_Sample_{month}.xlsx"'},
    )


@app.post("/api/sample/load")
def load_sample_month(month: str = Query(default="2026-11")):
    month = _validate_month(month)
    content = generate_sample_xlsx(month)
    filename = f"ZKTime_Sample_{month}.xlsx"
    now = datetime.now().isoformat(timespec="seconds")

    with get_connection() as conn:
        settings = get_effective_settings(conn, month)
        existing_rows = conn.execute(
            "SELECT employee_id, punch_datetime FROM raw_transactions WHERE reporting_month = ?",
            (month,),
        ).fetchall()
        existing_keys = {(r["employee_id"], r["punch_datetime"]) for r in existing_rows}

        parsed = parse_attendance_file(
            filename=filename,
            content=content,
            reporting_month=month,
            duplicate_threshold_minutes=int(settings.get("duplicate_threshold_minutes", 2)),
            existing_punch_keys=existing_keys,
        )
        cursor = conn.execute(
            """
            INSERT INTO upload_batches (
                filename, file_format, file_size, reporting_month, total_rows,
                valid_punches, duplicate_punches, employee_count, status,
                validation_notes, file_blob, created_at, processed_at
            ) VALUES (?, 'xlsx', ?, ?, ?, ?, ?, ?, 'processed', '["Loaded sample ZKTime dataset"]', ?, ?, ?)
            """,
            (
                filename,
                len(content),
                month,
                len(parsed.transactions),
                parsed.valid_count,
                parsed.duplicate_count,
                parsed.employee_count,
                content,
                now,
                now,
            ),
        )
        batch_id = cursor.lastrowid

        for eid, ename in {tx.employee_id: tx.employee_name for tx in parsed.transactions}.items():
            conn.execute(
                """
                INSERT INTO employees (employee_id, employee_name, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(employee_id) DO UPDATE SET
                    employee_name = excluded.employee_name,
                    updated_at = excluded.updated_at
                """,
                (eid, ename, now, now),
            )

        conn.executemany(
            """
            INSERT INTO raw_transactions (
                batch_id, reporting_month, employee_id, employee_name,
                punch_date, punch_time, punch_datetime, device_state,
                raw_row_json, is_duplicate, duplicate_reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    batch_id,
                    month,
                    tx.employee_id,
                    tx.employee_name,
                    tx.punch_date,
                    tx.punch_time,
                    tx.punch_dt_str,
                    tx.device_state,
                    json.dumps(tx.raw_row, default=str),
                    1 if tx.is_duplicate else 0,
                    tx.duplicate_reason,
                    now,
                )
                for tx in parsed.transactions
            ],
        )

        calc_summary = recalculate_month(conn, month)

    return {"status": "loaded", "reporting_month": month, "batch_id": batch_id, "calculation": calc_summary}
