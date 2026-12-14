"""Comprehensive test suite for KKS Technologies Attandance Calulator."""

from __future__ import annotations

import io
import os
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.calculator import assign_work_date
from app.database import get_connection, init_db
from app.main import app


@pytest.fixture()
def client(tmp_path: Path):
    db_file = tmp_path / "test_attendance.db"
    os.environ["ATTENDANCE_DB_PATH"] = str(db_file)
    os.environ["ADMIN_PASSWORD"] = "test-secret-123"
    init_db(db_file)
    with TestClient(app) as c:
        login_res = c.post(
            "/api/auth/login",
            json={"username": "admin", "password": "test-secret-123"},
        )
        assert login_res.status_code == 200
        yield c
    os.environ.pop("ATTENDANCE_DB_PATH", None)
    os.environ.pop("ADMIN_PASSWORD", None)


@pytest.fixture()
def anon_client(tmp_path: Path):
    db_file = tmp_path / "test_auth.db"
    os.environ["ATTENDANCE_DB_PATH"] = str(db_file)
    os.environ.pop("ADMIN_PASSWORD", None)
    init_db(db_file)
    with TestClient(app) as c:
        yield c
    os.environ.pop("ATTENDANCE_DB_PATH", None)
    os.environ.pop("ADMIN_PASSWORD", None)


def test_authentication_setup_login_and_protection(anon_client: TestClient):
    # Health & auth status are public
    assert anon_client.get("/api/health").status_code == 200
    st = anon_client.get("/api/auth/status").json()
    assert st["authenticated"] is False
    assert st["needs_setup"] is True

    # Protected routes reject unauthenticated calls
    assert anon_client.get("/api/dashboard?month=2026-11").status_code == 401

    # Initial setup sets password and logs in
    setup_res = anon_client.post(
        "/api/auth/setup",
        json={"username": "admin", "password": "MyStrongPassword1"},
    )
    assert setup_res.status_code == 200
    assert anon_client.get("/api/auth/status").json()["authenticated"] is True
    assert anon_client.get("/api/dashboard?month=2026-11").status_code == 200

    # Logout clears session
    assert anon_client.post("/api/auth/logout").status_code == 200
    assert anon_client.get("/api/dashboard?month=2026-11").status_code == 401

    # Wrong password rejected
    bad_login = anon_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    # Valid login succeeds and allows password update
    ok_login = anon_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "MyStrongPassword1"},
    )
    assert ok_login.status_code == 200
    pw_res = anon_client.post(
        "/api/auth/password",
        json={"current_password": "MyStrongPassword1", "new_password": "UpdatedPassword2"},
    )
    assert pw_res.status_code == 200
    anon_client.post("/api/auth/logout")
    assert (
        anon_client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "UpdatedPassword2"},
        ).status_code
        == 200
    )


def test_overnight_work_date_assignment():
    from datetime import datetime

    # Shift 20:00 - 05:00 (cutoff = 12:30)
    assert assign_work_date(datetime(2026, 11, 2, 20, 3), "20:00", "05:00").isoformat() == "2026-11-02"
    assert assign_work_date(datetime(2026, 11, 3, 5, 2), "20:00", "05:00").isoformat() == "2026-11-02"
    assert assign_work_date(datetime(2026, 12, 1, 4, 58), "20:00", "05:00").isoformat() == "2026-11-30"

    # Shift 19:00 - 04:00 (cutoff = 11:30)
    assert assign_work_date(datetime(2026, 11, 5, 19, 1), "19:00", "04:00").isoformat() == "2026-11-05"
    assert assign_work_date(datetime(2026, 11, 6, 4, 5), "19:00", "04:00").isoformat() == "2026-11-05"


def test_full_csv_upload_calculation_correction_and_excel_export(client: TestClient):
    # November 2026 has 21 weekdays (Mon-Fri) and 9 Sat/Sun holidays.
    # Let's craft a CSV with title rows + separate Date & Time columns to test ZKTime flexibility!
    csv_content = "\n".join(
        [
            "ZKTime Transaction Export",
            "Period: 2026-11",
            "Emp ID,Employee Name,Date,Time,State",
            # Emp 101: On time on Nov 2 (20:02 -> Nov 3 05:05) + rapid double-tap at 20:02:40 + exact duplicate
            "101,Ahmed Raza,2026-11-02,20:02:00,C/In",
            "101,Ahmed Raza,2026-11-02,20:02:40,C/In",
            "101,Ahmed Raza,2026-11-02,20:02:00,C/In",
            "101,Ahmed Raza,2026-11-03,05:05:00,C/Out",
            # Emp 101: Late & early departure on Nov 3 (20:15 -> Nov 4 04:40)
            "101,Ahmed Raza,2026-11-03,20:15:00,C/In",
            "101,Ahmed Raza,2026-11-04,04:40:00,C/Out",
            # Emp 101: Month-end overnight shift (Nov 30 20:00 -> Dec 1 05:00)
            "101,Ahmed Raza,2026-11-30,20:00:00,C/In",
            "101,Ahmed Raza,2026-12-01,05:00:00,C/Out",
            # Emp 102: Missing checkout on Nov 2 (only 20:01)
            "102,Sara Khan,2026-11-02,20:01:00,C/In",
            # Emp 102: Missing check-in on Nov 3 (only Nov 4 05:01)
            "102,Sara Khan,2026-11-04,05:01:00,C/Out",
        ]
    ).encode("utf-8")

    # 1. Preview upload
    prev_res = client.post(
        "/api/upload/preview",
        files={"file": ("nov_zktime.csv", csv_content, "text/csv")},
        data={"reporting_month": "2026-11"},
    )
    assert prev_res.status_code == 200
    prev = prev_res.json()
    assert prev["is_valid"] is True
    assert prev["employee_count"] == 2
    assert prev["total_rows"] == 10
    assert prev["duplicate_punches"] == 2  # 1 rapid + 1 exact
    assert prev["valid_punches"] == 8

    # 2. Process upload with Shift 1 (20:00 - 05:00) and 5m grace
    proc_res = client.post(
        "/api/upload/process",
        json={
            "batch_id": prev["batch_id"],
            "reporting_month": "2026-11",
            "weekly_holidays": [5, 6],
            "shift_preset": "shift_1",
            "shift_start": "20:00",
            "shift_end": "05:00",
            "late_grace_minutes": 5,
            "early_grace_minutes": 5,
        },
    )
    assert proc_res.status_code == 200
    assert proc_res.json()["calculation"]["scheduled_days"] == 21

    # 3. Verify Emp 101 report
    emp101 = client.get("/api/reports/employee?month=2026-11&employee_id=101").json()
    s101 = emp101["summary"]
    assert s101["total_scheduled_days"] == 21
    assert s101["present_days"] == 3  # Nov 2, Nov 3, Nov 30
    assert s101["on_time_days"] == 2  # Nov 2, Nov 30
    assert s101["late_days"] == 1  # Nov 3 (20:15 -> 15 min late)
    assert s101["total_late_minutes"] == 15
    assert s101["early_departure_days"] == 1  # Nov 3 (04:40 -> 20 min early)
    assert s101["total_early_minutes"] == 20
    assert s101["absent_days"] == 18  # 21 - 3 (holidays never count as absent!)
    assert s101["duplicate_punch_count"] == 2

    # Verify Saturday Nov 7 is Holiday, not Absent
    sat_rec = next(r for r in emp101["daily_records"] if r["work_date"] == "2026-11-07")
    assert sat_rec["status"] == "Holiday"
    assert sat_rec["is_holiday"] == 1

    # Verify Emp 102 missing punches (never invented!)
    emp102 = client.get("/api/reports/employee?month=2026-11&employee_id=102").json()
    assert emp102["summary"]["missing_punch_days"] == 2
    nov2 = next(r for r in emp102["daily_records"] if r["work_date"] == "2026-11-02")
    assert nov2["status"] == "Missing Punch"
    assert nov2["missing_punch_type"] == "Missing Check-Out"
    assert nov2["check_out"] is None
    assert nov2["working_hours"] == 0.0

    nov3 = next(r for r in emp102["daily_records"] if r["work_date"] == "2026-11-03")
    assert nov3["status"] == "Missing Punch"
    assert nov3["missing_punch_type"] == "Missing Check-In"
    assert nov3["check_in"] is None

    # 4. Manual correction on Emp 102 Nov 2 (add missing checkout 05:02)
    corr_res = client.post(
        "/api/corrections",
        json={
            "reporting_month": "2026-11",
            "employee_id": "102",
            "work_date": "2026-11-02",
            "corrected_status": "Auto",
            "corrected_check_in": "2026-11-02 20:01:00",
            "corrected_check_out": "05:02",
            "reason": "Employee forgot to punch out on biometric device",
            "corrected_by": "HR Admin",
        },
    )
    assert corr_res.status_code == 200
    updated_day = corr_res.json()["updated_day"]
    assert updated_day["status"] == "Present"
    assert updated_day["check_out"] == "2026-11-03 05:02:00"
    assert updated_day["working_hours"] == 9.02

    # Verify raw_transactions remained immutable (still 10 rows)
    with get_connection() as conn:
        raw_count = conn.execute("SELECT COUNT(*) FROM raw_transactions").fetchone()[0]
        assert raw_count == 10

    # 5. Change settings to Shift 2 (19:00 - 04:00) and 15m late grace -> auto recalculates
    set_res = client.put(
        "/api/settings",
        json={
            "scope": "period",
            "reporting_month": "2026-11",
            "weekly_holidays": [5, 6],
            "shift_preset": "shift_2",
            "shift_start": "19:00",
            "shift_end": "04:00",
            "late_grace_minutes": 15,
            "early_grace_minutes": 10,
            "duplicate_threshold_minutes": 2,
        },
    )
    assert set_res.status_code == 200
    assert "2026-11" in set_res.json()["recalculated_months"]

    # 6. Export 7-worksheet Excel report and inspect sheets
    exp_res = client.get("/api/reports/export?month=2026-11&employee_id=ALL")
    assert exp_res.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp_res.content))
    assert wb.sheetnames == [
        "Monthly Summary",
        "Daily Attendance Details",
        "Late Arrival Report",
        "Absent Report",
        "Missing Punch Report",
        "Manual Corrections",
        "Raw Transactions",
        "Salary & Payroll",
    ]
    # Verify Manual Corrections sheet has our audit entry
    corr_ws = wb["Manual Corrections"]
    assert corr_ws.max_row >= 5
    wb.close()


def test_sample_xlsx_load_and_dashboard(client: TestClient):
    res = client.post("/api/sample/load?month=2026-11")
    assert res.status_code == 200
    dash = client.get("/api/dashboard?month=2026-11").json()
    assert dash["kpis"]["total_employees"] == 6
    assert dash["kpis"]["scheduled_working_days"] == 21
    assert dash["kpis"]["employees_with_missing_punches"] >= 2
    assert len(dash["recent_activity"]["uploads"]) == 1


def test_leave_correction_revert_and_custom_holidays(client: TestClient):
    client.post("/api/sample/load?month=2026-11")

    # Mark Employee 103 Nov 5 (absent day) as On Leave
    save_res = client.post(
        "/api/corrections",
        json={
            "reporting_month": "2026-11",
            "employee_id": "103",
            "work_date": "2026-11-05",
            "corrected_status": "On Leave",
            "reason": "Approved medical leave",
        },
    )
    assert save_res.status_code == 200
    assert save_res.json()["updated_day"]["status"] == "On Leave"

    emp103 = client.get("/api/reports/employee?month=2026-11&employee_id=103").json()
    assert emp103["summary"]["leave_days"] == 1
    assert emp103["summary"]["absent_days"] == 1  # down from 2

    # Revert the correction and verify absent_days returns to 2 and audit log shows REVERTED
    corr_list = client.get("/api/corrections?month=2026-11&employee_id=103").json()
    corr_id = corr_list["active_corrections"][0]["id"]
    rev_res = client.delete(f"/api/corrections/{corr_id}")
    assert rev_res.status_code == 200

    emp103_after = client.get("/api/reports/employee?month=2026-11&employee_id=103").json()
    assert emp103_after["summary"]["leave_days"] == 0
    assert emp103_after["summary"]["absent_days"] == 2

    corr_list_after = client.get("/api/corrections?month=2026-11&employee_id=103").json()
    assert corr_list_after["audit_log"][0]["action"] == "REVERTED"

    # Change weekly holidays to Sunday only (6) -> Nov 2026 has 5 Sundays, so 25 scheduled days
    set_res = client.put(
        "/api/settings",
        json={
            "scope": "period",
            "reporting_month": "2026-11",
            "weekly_holidays": [6],
            "shift_preset": "shift_1",
            "shift_start": "20:00",
            "shift_end": "05:00",
            "late_grace_minutes": 5,
            "early_grace_minutes": 5,
        },
    )
    assert set_res.status_code == 200
    dash = client.get("/api/dashboard?month=2026-11").json()
    assert dash["kpis"]["scheduled_working_days"] == 25


def test_zktime_merged_transaction_report_and_all_export_formats(client: TestClient):
    # Replicate exact Transaction Report layout:
    # Rows 1-8: banner/title; Row 9: Employee ID | Full Name | Date | Work Code | Record Type
    # Merged cells, MM/DD/YYYY HH:MM in 'Date', morning-only double-checkout, and Checked By footer
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.cell(row=2, column=5, value="Company")
    ws.cell(row=3, column=5, value="Transaction Report")
    ws.cell(row=4, column=5, value="11/01/2026")
    ws.cell(row=4, column=10, value="11/30/2026")

    ws.cell(row=9, column=2, value="Employee ID")
    ws.cell(row=9, column=3, value="Full Name")
    ws.cell(row=9, column=6, value="Date")
    ws.cell(row=9, column=11, value="Work Code")
    ws.cell(row=9, column=12, value="Record Type")

    rows = [
        ("0011", "Moazan.Wassem", "11/03/2026 20:04", "", "Normal"),
        ("0011", "Moazan.Wassem", "11/04/2026 05:02", "", "Normal"),
        ("0011", "Moazan.Wassem", "11/06/2026 19:58", "", "Normal"),
        ("0011", "Moazan.Wassem", "11/06/2026 19:58", "", "Normal"),  # exact dup
        ("0011", "Moazan.Wassem", "11/07/2026 05:51", "", "Normal"),
        # 0016: morning-only punches on 11/11 (missed check-in on 11/10)
        ("0016", "Emaan.Manzoor", "11/11/2026 03:41", "", "Normal"),
        ("0016", "Emaan.Manzoor", "11/11/2026 05:26", "", "Normal"),
        ("0016", "Emaan.Manzoor", "11/13/2026 20:28", "", "Normal"),
    ]
    for idx, (eid, ename, dt_str, wc, rt) in enumerate(rows, start=10):
        ws.cell(row=idx, column=2, value=eid)
        ws.cell(row=idx, column=3, value=ename)
        ws.cell(row=idx, column=6, value=dt_str)
        ws.cell(row=idx, column=11, value=wc)
        ws.cell(row=idx, column=12, value=rt)

    footer_r = 10 + len(rows)
    ws.cell(row=footer_r, column=2, value="Checked By")
    ws.cell(row=footer_r, column=8, value="Approved By")
    ws.cell(row=footer_r + 2, column=1, value="Date/Time:")
    ws.cell(row=footer_r + 2, column=4, value="12/01/2026 16:27")

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    prev = client.post(
        "/api/upload/preview",
        files={"file": ("Transaction_Report.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"reporting_month": "2026-11"},
    )
    assert prev.status_code == 200
    pj = prev.json()
    assert pj["is_valid"] is True
    assert pj["employee_count"] == 2
    assert pj["total_rows"] == 8
    assert pj["duplicate_punches"] == 1
    assert pj["warnings"] == []  # Footer rows skipped cleanly without warnings

    proc = client.post(
        "/api/upload/process",
        json={"batch_id": pj["batch_id"], "reporting_month": "2026-11"},
    )
    assert proc.status_code == 200

    # Verify 0016 Nov 10 is flagged as Missing Check-In (not paired 03:41 -> 05:26!)
    emp16 = client.get("/api/reports/employee?month=2026-11&employee_id=0016").json()
    nov10 = next(r for r in emp16["daily_records"] if r["work_date"] == "2026-11-10")
    assert nov10["status"] == "Missing Punch"
    assert nov10["missing_punch_type"] == "Missing Check-In"

    # Verify all export formats: xlsx, csv, json
    assert client.get("/api/reports/export?month=2026-11&format=xlsx").status_code == 200
    csv_res = client.get("/api/reports/export?month=2026-11&format=csv")
    assert csv_res.status_code == 200
    assert "Moazan.Wassem" in csv_res.text
    json_res = client.get("/api/reports/export?month=2026-11&format=json")
    assert json_res.status_code == 200
    assert len(json_res.json()["summaries"]) == 2

    # Switch to Check-In Only mode -> 0016's single punches become Present/Late (0 missing punches!)
    mode_res = client.put(
        "/api/settings",
        json={
            "scope": "period",
            "reporting_month": "2026-11",
            "weekly_holidays": [5, 6],
            "shift_preset": "shift_1",
            "shift_start": "20:00",
            "shift_end": "05:00",
            "late_grace_minutes": 5,
            "early_grace_minutes": 5,
            "calculation_mode": "check_in_only",
        },
    )
    assert mode_res.status_code == 200
    emp16_ci = client.get("/api/reports/employee?month=2026-11&employee_id=0016").json()
    assert emp16_ci["summary"]["missing_punch_days"] == 0
    assert emp16_ci["summary"]["present_days"] == 2  # Nov 10 & Nov 13


def test_salary_management_deductions_paid_leaves_and_payroll(client: TestClient):
    client.post("/api/sample/load?month=2026-11")

    # Mark Employee 103 Nov 5 as On Leave (1 approved leave, 1 absent day remaining)
    client.post(
        "/api/corrections",
        json={
            "reporting_month": "2026-11",
            "employee_id": "103",
            "work_date": "2026-11-05",
            "corrected_status": "On Leave",
            "reason": "Approved paid leave",
        },
    )

    # Set salary for 103: 42,000/mo, 1 paid leave allowance, custom 5.0/min late rate
    res = client.put(
        "/api/salary/103",
        json={
            "monthly_salary": 42000,
            "paid_leave_allowance": 1,
            "per_minute_rate_override": 5.0,
        },
    )
    assert res.status_code == 200

    # Set salary for 101: 60,000/mo, auto per-minute rate
    res2 = client.put(
        "/api/salary/101",
        json={
            "monthly_salary": 60000,
            "paid_leave_allowance": 2,
            "per_minute_rate_override": None,
        },
    )
    assert res2.status_code == 200

    sal = client.get("/api/salary?month=2026-11").json()
    emp103 = next(e for e in sal["employees"] if e["employee_id"] == "103")
    assert emp103["paid_leaves_used"] == 1
    assert emp103["unpaid_leave_days"] == 0
    assert emp103["absent_days"] == 1
    # 1 absent day out of 21 scheduled days = 42000 / 21 = 2000.00
    assert emp103["absent_deduction"] == 2000.0
    assert emp103["final_payable_salary"] < 42000.0
    assert sal["payroll_totals"]["total_original_salary"] == 102000.0
    assert sal["payroll_totals"]["total_payable_salary"] > 0

    # Verify Salary & Payroll sheet in Excel export
    exp = client.get("/api/reports/export?month=2026-11&format=xlsx")
    assert exp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp.content))
    assert "Salary & Payroll" in wb.sheetnames
    wb.close()




