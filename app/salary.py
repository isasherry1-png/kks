"""Salary & payroll calculation helpers for KKS Technologies Attandance Calulator."""

from __future__ import annotations

from typing import Any

from app.calculator import is_overnight_shift
from app.database import get_effective_settings


def shift_duration_minutes(shift_start: str, shift_end: str) -> int:
    sh, sm = map(int, shift_start.split(":"))
    eh, em = map(int, shift_end.split(":"))
    s_min = sh * 60 + sm
    e_min = eh * 60 + em
    if is_overnight_shift(shift_start, shift_end):
        return (24 * 60 - s_min) + e_min
    return max(60, e_min - s_min)


def calculate_monthly_payroll(conn, reporting_month: str, employee_id: str = "ALL") -> dict[str, Any]:
    """Compute per-employee salary deductions, paid leave adjustments, and total monthly payroll."""
    settings = get_effective_settings(conn, reporting_month)
    shift_mins = shift_duration_minutes(settings["shift_start"], settings["shift_end"])
    shift_hours = round(shift_mins / 60.0, 2)

    emp_sql = "" if employee_id == "ALL" else " AND employee_id = ?"
    params: list[Any] = [reporting_month] if employee_id == "ALL" else [reporting_month, employee_id]

    summaries = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM employee_monthly_summaries WHERE reporting_month = ? {emp_sql} ORDER BY employee_id",
            params,
        ).fetchall()
    ]

    sal_rows = {
        r["employee_id"]: dict(r)
        for r in conn.execute("SELECT * FROM employee_salary_settings").fetchall()
    }

    records: list[dict[str, Any]] = []
    tot_orig = 0.0
    tot_late_ded = 0.0
    tot_abs_ded = 0.0
    tot_ded = 0.0
    tot_payable = 0.0

    for s in summaries:
        eid = s["employee_id"]
        sal = sal_rows.get(eid, {})
        monthly_salary = float(sal.get("monthly_salary") or 0.0)
        paid_leave_allowance = int(sal.get("paid_leave_allowance") or 0)
        rate_override = sal.get("per_minute_rate_override")

        sched_days = int(s["total_scheduled_days"] or 0)
        auto_per_min = (
            round(monthly_salary / (sched_days * shift_mins), 4)
            if monthly_salary > 0 and sched_days > 0 and shift_mins > 0
            else 0.0
        )
        effective_per_min = float(rate_override) if rate_override is not None else auto_per_min

        late_mins = int(s["total_late_minutes"] or 0)
        late_deduction = round(late_mins * effective_per_min, 2)

        leave_days = int(s["leave_days"] or 0)
        paid_leaves_used = min(leave_days, paid_leave_allowance)
        unpaid_leave_days = max(0, leave_days - paid_leave_allowance)
        absent_days = int(s["absent_days"] or 0)
        unpaid_absent_days = absent_days + unpaid_leave_days

        daily_salary = (monthly_salary / sched_days) if sched_days > 0 else 0.0
        absent_deduction = round(unpaid_absent_days * daily_salary, 2)

        total_deductions = round(late_deduction + absent_deduction, 2)
        final_payable = round(max(0.0, monthly_salary - total_deductions), 2)

        tot_orig += monthly_salary
        tot_late_ded += late_deduction
        tot_abs_ded += absent_deduction
        tot_ded += total_deductions
        tot_payable += final_payable

        records.append(
            {
                "employee_id": eid,
                "employee_name": s["employee_name"],
                "scheduled_days": sched_days,
                "present_days": s["present_days"],
                "absent_days": absent_days,
                "leave_days": leave_days,
                "paid_leave_allowance": paid_leave_allowance,
                "paid_leaves_used": paid_leaves_used,
                "unpaid_leave_days": unpaid_leave_days,
                "total_late_minutes": late_mins,
                "monthly_salary": round(monthly_salary, 2),
                "auto_per_minute_rate": auto_per_min,
                "per_minute_rate_override": float(rate_override) if rate_override is not None else None,
                "effective_per_minute_rate": round(effective_per_min, 4),
                "late_deduction": late_deduction,
                "absent_deduction": absent_deduction,
                "total_deductions": total_deductions,
                "final_payable_salary": final_payable,
            }
        )

    return {
        "reporting_month": reporting_month,
        "shift_hours": shift_hours,
        "scheduled_days": summaries[0]["total_scheduled_days"] if summaries else 0,
        "employees": records,
        "payroll_totals": {
            "employee_count": len(records),
            "total_original_salary": round(tot_orig, 2),
            "total_late_deductions": round(tot_late_ded, 2),
            "total_absent_deductions": round(tot_abs_ded, 2),
            "total_deductions": round(tot_ded, 2),
            "total_payable_salary": round(tot_payable, 2),
        },
    }
