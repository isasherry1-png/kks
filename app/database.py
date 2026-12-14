"""Database initialization and schema management for KKS Technologies Attandance Calulator."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "attendance.db"


def get_db_path() -> Path:
    env_path = os.environ.get("ATTENDANCE_DB_PATH")
    path = Path(env_path) if env_path else DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def get_connection(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


DEFAULT_OFFICE_SETTINGS = {
    "weekly_holidays": [5, 6],  # 0=Monday ... 5=Saturday, 6=Sunday
    "shift_preset": "shift_1",
    "shift_start": "20:00",
    "shift_end": "05:00",
    "late_grace_minutes": 5,
    "early_grace_minutes": 5,
    "duplicate_threshold_minutes": 2,
    "calculation_mode": "in_out",
}


def init_db(db_path: Path | None = None) -> None:
    """Create all required tables and default global office settings if missing."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS office_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                weekly_holidays TEXT NOT NULL,
                shift_preset TEXT NOT NULL,
                shift_start TEXT NOT NULL,
                shift_end TEXT NOT NULL,
                late_grace_minutes INTEGER NOT NULL DEFAULT 5,
                early_grace_minutes INTEGER NOT NULL DEFAULT 5,
                duplicate_threshold_minutes INTEGER NOT NULL DEFAULT 2,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS period_settings (
                reporting_month TEXT PRIMARY KEY,
                weekly_holidays TEXT NOT NULL,
                shift_preset TEXT NOT NULL,
                shift_start TEXT NOT NULL,
                shift_end TEXT NOT NULL,
                late_grace_minutes INTEGER NOT NULL,
                early_grace_minutes INTEGER NOT NULL,
                duplicate_threshold_minutes INTEGER NOT NULL DEFAULT 2,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS upload_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                file_format TEXT NOT NULL,
                file_size INTEGER NOT NULL DEFAULT 0,
                reporting_month TEXT NOT NULL,
                total_rows INTEGER NOT NULL DEFAULT 0,
                valid_punches INTEGER NOT NULL DEFAULT 0,
                duplicate_punches INTEGER NOT NULL DEFAULT 0,
                employee_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'preview',
                validation_notes TEXT NOT NULL DEFAULT '[]',
                file_blob BLOB,
                created_at TEXT NOT NULL,
                processed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS employees (
                employee_id TEXT PRIMARY KEY,
                employee_name TEXT NOT NULL,
                department TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            -- Immutable raw punch transactions preserved from uploaded ZKTime files
            CREATE TABLE IF NOT EXISTS raw_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                reporting_month TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                employee_name TEXT NOT NULL,
                punch_date TEXT NOT NULL,
                punch_time TEXT NOT NULL,
                punch_datetime TEXT NOT NULL,
                device_state TEXT NOT NULL DEFAULT '',
                raw_row_json TEXT NOT NULL DEFAULT '{}',
                is_duplicate INTEGER NOT NULL DEFAULT 0,
                duplicate_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (batch_id) REFERENCES upload_batches(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_raw_month_emp
                ON raw_transactions(reporting_month, employee_id, punch_datetime);

            -- Manual corrections never overwrite raw_transactions
            CREATE TABLE IF NOT EXISTS manual_corrections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporting_month TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                employee_name TEXT NOT NULL,
                work_date TEXT NOT NULL,
                corrected_status TEXT NOT NULL DEFAULT '',
                corrected_check_in TEXT,
                corrected_check_out TEXT,
                reason TEXT NOT NULL,
                original_snapshot TEXT NOT NULL DEFAULT '{}',
                corrected_snapshot TEXT NOT NULL DEFAULT '{}',
                created_by TEXT NOT NULL DEFAULT 'Admin',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(reporting_month, employee_id, work_date)
            );

            CREATE TABLE IF NOT EXISTS correction_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporting_month TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                employee_name TEXT NOT NULL,
                work_date TEXT NOT NULL,
                action TEXT NOT NULL,
                original_record TEXT NOT NULL,
                corrected_record TEXT NOT NULL,
                reason TEXT NOT NULL,
                corrected_by TEXT NOT NULL DEFAULT 'Admin',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporting_month TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                employee_name TEXT NOT NULL,
                work_date TEXT NOT NULL,
                day_name TEXT NOT NULL,
                is_holiday INTEGER NOT NULL DEFAULT 0,
                check_in TEXT,
                check_out TEXT,
                working_minutes INTEGER NOT NULL DEFAULT 0,
                working_hours REAL NOT NULL DEFAULT 0.0,
                late_minutes INTEGER NOT NULL DEFAULT 0,
                early_departure_minutes INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                missing_punch_type TEXT NOT NULL DEFAULT '',
                duplicate_count INTEGER NOT NULL DEFAULT 0,
                is_manual_correction INTEGER NOT NULL DEFAULT 0,
                correction_reason TEXT NOT NULL DEFAULT '',
                raw_punches_json TEXT NOT NULL DEFAULT '[]',
                calculated_at TEXT NOT NULL,
                UNIQUE(reporting_month, employee_id, work_date)
            );

            CREATE INDEX IF NOT EXISTS idx_daily_month_emp
                ON daily_attendance(reporting_month, employee_id, work_date);

            CREATE TABLE IF NOT EXISTS employee_monthly_summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporting_month TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                employee_name TEXT NOT NULL,
                total_scheduled_days INTEGER NOT NULL DEFAULT 0,
                present_days INTEGER NOT NULL DEFAULT 0,
                on_time_days INTEGER NOT NULL DEFAULT 0,
                absent_days INTEGER NOT NULL DEFAULT 0,
                leave_days INTEGER NOT NULL DEFAULT 0,
                late_days INTEGER NOT NULL DEFAULT 0,
                total_late_minutes INTEGER NOT NULL DEFAULT 0,
                early_departure_days INTEGER NOT NULL DEFAULT 0,
                total_early_minutes INTEGER NOT NULL DEFAULT 0,
                total_working_minutes INTEGER NOT NULL DEFAULT 0,
                total_working_hours REAL NOT NULL DEFAULT 0.0,
                average_daily_hours REAL NOT NULL DEFAULT 0.0,
                attendance_percentage REAL NOT NULL DEFAULT 0.0,
                missing_punch_days INTEGER NOT NULL DEFAULT 0,
                duplicate_punch_count INTEGER NOT NULL DEFAULT 0,
                manual_correction_count INTEGER NOT NULL DEFAULT 0,
                calculated_at TEXT NOT NULL,
                UNIQUE(reporting_month, employee_id)
            );

            CREATE TABLE IF NOT EXISTS generated_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reporting_month TEXT NOT NULL,
                employee_id TEXT NOT NULL DEFAULT 'ALL',
                report_name TEXT NOT NULL,
                generated_by TEXT NOT NULL DEFAULT 'Admin',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                username TEXT NOT NULL DEFAULT 'admin',
                password_hash TEXT NOT NULL DEFAULT '',
                password_salt TEXT NOT NULL DEFAULT '',
                session_secret TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS employee_salary_settings (
                employee_id TEXT PRIMARY KEY,
                monthly_salary REAL NOT NULL DEFAULT 0.0,
                paid_leave_allowance INTEGER NOT NULL DEFAULT 0,
                per_minute_rate_override REAL,
                updated_at TEXT NOT NULL
            );
            """
        )

        now = datetime.now().isoformat(timespec="seconds")
        for tbl in ("office_settings", "period_settings"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            if "calculation_mode" not in cols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN calculation_mode TEXT NOT NULL DEFAULT 'in_out'")

        existing = conn.execute("SELECT id FROM office_settings WHERE id = 1").fetchone()
        if not existing:
            conn.execute(
                """
                INSERT INTO office_settings (
                    id, weekly_holidays, shift_preset, shift_start, shift_end,
                    late_grace_minutes, early_grace_minutes, duplicate_threshold_minutes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    1,
                    json.dumps(DEFAULT_OFFICE_SETTINGS["weekly_holidays"]),
                    DEFAULT_OFFICE_SETTINGS["shift_preset"],
                    DEFAULT_OFFICE_SETTINGS["shift_start"],
                    DEFAULT_OFFICE_SETTINGS["shift_end"],
                    DEFAULT_OFFICE_SETTINGS["late_grace_minutes"],
                    DEFAULT_OFFICE_SETTINGS["early_grace_minutes"],
                    DEFAULT_OFFICE_SETTINGS["duplicate_threshold_minutes"],
                    now,
                ),
            )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def get_effective_settings(conn: sqlite3.Connection, reporting_month: str | None = None) -> dict[str, Any]:
    """Return period-specific settings if present, otherwise global office_settings."""
    row = None
    is_period_override = False
    if reporting_month:
        row = conn.execute(
            "SELECT * FROM period_settings WHERE reporting_month = ?",
            (reporting_month,),
        ).fetchone()
        if row:
            is_period_override = True

    if not row:
        row = conn.execute("SELECT * FROM office_settings WHERE id = 1").fetchone()

    data = dict(row)
    data["weekly_holidays"] = json.loads(data["weekly_holidays"])
    data["is_period_override"] = is_period_override
    return data
