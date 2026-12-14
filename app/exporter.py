"""7-worksheet Excel report exporter using openpyxl."""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.database import get_effective_settings
from app.salary import calculate_monthly_payroll

HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="0F172A")
META_FONT = Font(name="Calibri", size=10, italic=True, color="475569")
BODY_FONT = Font(name="Calibri", size=10, color="0F172A")

STATUS_FILLS = {
    "Present": PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
    "Late": PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
    "Absent": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
    "Missing Punch": PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid"),
    "On Leave": PatternFill(start_color="E0E7FF", end_color="E0E7FF", fill_type="solid"),
    "Holiday": PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid"),
    "Holiday (Worked)": PatternFill(start_color="CCFBF1", end_color="CCFBF1", fill_type="solid"),
}

THIN_BORDER = Border(
    left=Side(style="thin", color="E2E8F0"),
    right=Side(style="thin", color="E2E8F0"),
    top=Side(style="thin", color="E2E8F0"),
    bottom=Side(style="thin", color="E2E8F0"),
)


def _setup_sheet(ws, title: str, subtitle: str, headers: list[str], rows: list[list[Any]], status_col_idx: int | None = None):
    ws.views.sheetView[0].showGridLines = True
    ws.cell(row=1, column=1, value=title).font = TITLE_FONT
    ws.cell(row=2, column=1, value=subtitle).font = META_FONT

    header_row = 4
    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=h)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
    ws.row_dimensions[header_row].height = 24

    for r_offset, row_vals in enumerate(rows, start=1):
        r_idx = header_row + r_offset
        for c_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            cell.alignment = Alignment(vertical="center")
            if status_col_idx is not None and c_idx == status_col_idx:
                fill = STATUS_FILLS.get(str(val))
                if fill:
                    cell.fill = fill
                cell.alignment = Alignment(horizontal="center", vertical="center")

    ws.freeze_panes = "A5"
    if rows:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(headers))}{header_row + len(rows)}"

    # Auto-fit column widths
    for c_idx in range(1, len(headers) + 1):
        max_len = len(str(headers[c_idx - 1]))
        for r_idx in range(header_row + 1, header_row + len(rows) + 1):
            val = ws.cell(row=r_idx, column=c_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len + 4, 12), 42)


def generate_excel_report(conn, reporting_month: str, employee_id: str | None = None) -> bytes:
    """Build the 7-worksheet Excel workbook for the given reporting_month (and optional employee)."""
    settings = get_effective_settings(conn, reporting_month)
    shift_label = f"{settings['shift_start']} - {settings['shift_end']}"
    subtitle = (
        f"KKS Technologies Attandance Calulator | Month: {reporting_month} | "
        f"Shift: {shift_label} | Late Grace: {settings['late_grace_minutes']}m | "
        f"Early Grace: {settings['early_grace_minutes']}m | Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    )
    if employee_id and employee_id != "ALL":
        subtitle += f" | Employee Filter: {employee_id}"

    emp_filter_sql = " AND employee_id = ?" if employee_id and employee_id != "ALL" else ""
    params: list[Any] = [reporting_month]
    if employee_id and employee_id != "ALL":
        params.append(employee_id)

    summaries = conn.execute(
        f"""
        SELECT * FROM employee_monthly_summaries
        WHERE reporting_month = ? {emp_filter_sql}
        ORDER BY employee_id
        """,
        params,
    ).fetchall()

    daily_rows = conn.execute(
        f"""
        SELECT * FROM daily_attendance
        WHERE reporting_month = ? {emp_filter_sql}
        ORDER BY employee_id, work_date
        """,
        params,
    ).fetchall()

    late_rows = [r for r in daily_rows if r["late_minutes"] > 0 or r["status"] == "Late"]
    absent_rows = [r for r in daily_rows if r["status"] == "Absent"]
    missing_rows = [r for r in daily_rows if r["status"] == "Missing Punch"]

    correction_rows = conn.execute(
        f"""
        SELECT * FROM correction_audit_log
        WHERE reporting_month = ? {emp_filter_sql}
        ORDER BY created_at DESC, id DESC
        """,
        params,
    ).fetchall()

    raw_rows = conn.execute(
        f"""
        SELECT * FROM raw_transactions
        WHERE reporting_month = ? {emp_filter_sql}
        ORDER BY employee_id, punch_datetime, id
        """,
        params,
    ).fetchall()

    wb = openpyxl.Workbook()

    # 1. Monthly Summary
    ws1 = wb.active
    ws1.title = "Monthly Summary"
    _setup_sheet(
        ws1,
        f"Monthly Attendance Summary ({reporting_month})",
        subtitle,
        [
            "Employee ID",
            "Employee Name",
            "Scheduled Days",
            "Present Days",
            "On-Time Days",
            "Absent Days",
            "Leave Days",
            "Late Days",
            "Total Late (Min)",
            "Early Depart Days",
            "Total Early (Min)",
            "Total Hours",
            "Avg Daily Hours",
            "Attendance %",
            "Missing Punches",
            "Duplicate Punches",
            "Manual Corrections",
        ],
        [
            [
                r["employee_id"],
                r["employee_name"],
                r["total_scheduled_days"],
                r["present_days"],
                r["on_time_days"],
                r["absent_days"],
                r["leave_days"],
                r["late_days"],
                r["total_late_minutes"],
                r["early_departure_days"],
                r["total_early_minutes"],
                r["total_working_hours"],
                r["average_daily_hours"],
                r["attendance_percentage"],
                r["missing_punch_days"],
                r["duplicate_punch_count"],
                r["manual_correction_count"],
            ]
            for r in summaries
        ],
    )

    # 2. Daily Attendance Details
    ws2 = wb.create_sheet("Daily Attendance Details")
    _setup_sheet(
        ws2,
        f"Daily Attendance Details ({reporting_month})",
        subtitle,
        [
            "Work Date",
            "Day",
            "Employee ID",
            "Employee Name",
            "Check-In",
            "Check-Out",
            "Working Hours",
            "Late (Min)",
            "Early Depart (Min)",
            "Status",
            "Missing Punch Type",
            "Duplicate Punches",
            "Manual Correction",
            "Correction Reason",
        ],
        [
            [
                r["work_date"],
                r["day_name"],
                r["employee_id"],
                r["employee_name"],
                r["check_in"] or "-",
                r["check_out"] or "-",
                r["working_hours"],
                r["late_minutes"],
                r["early_departure_minutes"],
                r["status"],
                r["missing_punch_type"] or "-",
                r["duplicate_count"],
                "Yes" if r["is_manual_correction"] else "No",
                r["correction_reason"] or "",
            ]
            for r in daily_rows
        ],
        status_col_idx=10,
    )

    # 3. Late Arrival Report
    ws3 = wb.create_sheet("Late Arrival Report")
    _setup_sheet(
        ws3,
        f"Late Arrival Report ({reporting_month})",
        subtitle,
        [
            "Work Date",
            "Day",
            "Employee ID",
            "Employee Name",
            "Check-In",
            "Check-Out",
            "Late (Min)",
            "Working Hours",
            "Status",
            "Manual Correction",
        ],
        [
            [
                r["work_date"],
                r["day_name"],
                r["employee_id"],
                r["employee_name"],
                r["check_in"] or "-",
                r["check_out"] or "-",
                r["late_minutes"],
                r["working_hours"],
                r["status"],
                "Yes" if r["is_manual_correction"] else "No",
            ]
            for r in late_rows
        ],
        status_col_idx=9,
    )

    # 4. Absent Report
    ws4 = wb.create_sheet("Absent Report")
    _setup_sheet(
        ws4,
        f"Absent Report ({reporting_month})",
        subtitle,
        [
            "Work Date",
            "Day",
            "Employee ID",
            "Employee Name",
            "Status",
            "Manual Correction",
            "Reason / Notes",
        ],
        [
            [
                r["work_date"],
                r["day_name"],
                r["employee_id"],
                r["employee_name"],
                r["status"],
                "Yes" if r["is_manual_correction"] else "No",
                r["correction_reason"] or "No punch recorded",
            ]
            for r in absent_rows
        ],
        status_col_idx=5,
    )

    # 5. Missing Punch Report
    ws5 = wb.create_sheet("Missing Punch Report")
    _setup_sheet(
        ws5,
        f"Missing Punch Report ({reporting_month})",
        subtitle,
        [
            "Work Date",
            "Day",
            "Employee ID",
            "Employee Name",
            "Recorded Check-In",
            "Recorded Check-Out",
            "Missing Type",
            "Status",
        ],
        [
            [
                r["work_date"],
                r["day_name"],
                r["employee_id"],
                r["employee_name"],
                r["check_in"] or "MISSING",
                r["check_out"] or "MISSING",
                r["missing_punch_type"],
                r["status"],
            ]
            for r in missing_rows
        ],
        status_col_idx=8,
    )

    # 6. Manual Corrections
    ws6 = wb.create_sheet("Manual Corrections")
    _setup_sheet(
        ws6,
        f"Manual Corrections Audit Log ({reporting_month})",
        subtitle,
        [
            "Audit ID",
            "Work Date",
            "Employee ID",
            "Employee Name",
            "Action",
            "Original Record",
            "Corrected Record",
            "Reason",
            "Corrected By",
            "Correction Timestamp",
        ],
        [
            [
                r["id"],
                r["work_date"],
                r["employee_id"],
                r["employee_name"],
                r["action"],
                r["original_record"],
                r["corrected_record"],
                r["reason"],
                r["corrected_by"],
                r["created_at"],
            ]
            for r in correction_rows
        ],
    )

    # 7. Raw Transactions
    ws7 = wb.create_sheet("Raw Transactions")
    _setup_sheet(
        ws7,
        f"Immutable Raw ZKTime Transactions ({reporting_month})",
        subtitle,
        [
            "Raw ID",
            "Batch ID",
            "Employee ID",
            "Employee Name",
            "Punch Date",
            "Punch Time",
            "Punch DateTime",
            "Device State",
            "Duplicate Flag",
            "Duplicate Note",
        ],
        [
            [
                r["id"],
                r["batch_id"],
                r["employee_id"],
                r["employee_name"],
                r["punch_date"],
                r["punch_time"],
                r["punch_datetime"],
                r["device_state"] or "-",
                "Duplicate" if r["is_duplicate"] else "Valid",
                r["duplicate_reason"] or "",
            ]
            for r in raw_rows
        ],
    )

    # 8. Salary & Payroll
    payroll = calculate_monthly_payroll(conn, reporting_month, employee_id=employee_id or "ALL")
    pt = payroll["payroll_totals"]
    sal_rows_xl = [
        [
            r["employee_id"],
            r["employee_name"],
            r["monthly_salary"],
            r["total_late_minutes"],
            r["effective_per_minute_rate"],
            r["late_deduction"],
            r["paid_leave_allowance"],
            r["paid_leaves_used"],
            r["unpaid_leave_days"],
            r["absent_days"],
            r["absent_deduction"],
            r["total_deductions"],
            r["final_payable_salary"],
        ]
        for r in payroll["employees"]
    ]
    if sal_rows_xl:
        sal_rows_xl.append(
            [
                "TOTAL",
                f"{pt['employee_count']} Employees",
                pt["total_original_salary"],
                "",
                "",
                pt["total_late_deductions"],
                "",
                "",
                "",
                "",
                pt["total_absent_deductions"],
                pt["total_deductions"],
                pt["total_payable_salary"],
            ]
        )
    ws8 = wb.create_sheet("Salary & Payroll")
    _setup_sheet(
        ws8,
        f"Salary & Payroll Summary ({reporting_month})",
        subtitle,
        [
            "Employee ID",
            "Employee Name",
            "Monthly Salary",
            "Total Late (Min)",
            "Per-Min Rate",
            "Late Deduction",
            "Paid Leave Allowance",
            "Paid Leaves Used",
            "Unpaid Leave Days",
            "Absent Days",
            "Absent/Leave Deduction",
            "Total Deductions",
            "Final Payable Salary",
        ],
        sal_rows_xl,
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
