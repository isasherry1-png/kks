"""Overnight-aware attendance calculation and recalculation engine."""

from __future__ import annotations

import calendar
import json
from datetime import date, datetime, time, timedelta
from typing import Any

from app.database import get_effective_settings

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _parse_hhmm(hhmm: str) -> time:
    parts = hhmm.strip().split(":")
    return time(int(parts[0]), int(parts[1]), 0)


def _minutes_of_day(t: time) -> int:
    return t.hour * 60 + t.minute


def is_overnight_shift(shift_start: str, shift_end: str) -> bool:
    return _minutes_of_day(_parse_hhmm(shift_end)) <= _minutes_of_day(_parse_hhmm(shift_start))


def overnight_cutoff_minutes(shift_start: str, shift_end: str) -> int:
    """Return minute-of-day separating previous shift's checkout from current day's check-in."""
    s_min = _minutes_of_day(_parse_hhmm(shift_start))
    e_min = _minutes_of_day(_parse_hhmm(shift_end))
    if e_min <= s_min:
        return (s_min + e_min) // 2
    return 0


def assign_work_date(punch_dt: datetime, shift_start: str, shift_end: str) -> date:
    """Map a punch timestamp to its logical work date, handling overnight shifts."""
    if is_overnight_shift(shift_start, shift_end):
        cutoff = overnight_cutoff_minutes(shift_start, shift_end)
        if _minutes_of_day(punch_dt.time()) < cutoff:
            return punch_dt.date() - timedelta(days=1)
    return punch_dt.date()


def shift_window_for_date(work_date: date, shift_start: str, shift_end: str) -> tuple[datetime, datetime]:
    s_time = _parse_hhmm(shift_start)
    e_time = _parse_hhmm(shift_end)
    start_dt = datetime.combine(work_date, s_time)
    if is_overnight_shift(shift_start, shift_end):
        end_dt = datetime.combine(work_date + timedelta(days=1), e_time)
    else:
        end_dt = datetime.combine(work_date, e_time)
    return start_dt, end_dt


def resolve_manual_datetime(work_date: date, raw_val: str | None, shift_start: str, shift_end: str) -> datetime | None:
    """Parse manual time input ('HH:MM' or 'YYYY-MM-DD HH:MM[:SS]') relative to work_date."""
    if not raw_val or not str(raw_val).strip():
        return None
    s = str(raw_val).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            t = datetime.strptime(s, fmt).time()
            if is_overnight_shift(shift_start, shift_end):
                cutoff = overnight_cutoff_minutes(shift_start, shift_end)
                if _minutes_of_day(t) < cutoff:
                    return datetime.combine(work_date + timedelta(days=1), t)
            return datetime.combine(work_date, t)
        except ValueError:
            pass
    return None


def month_dates(reporting_month: str) -> list[date]:
    year, month = map(int, reporting_month.split("-"))
    _, num_days = calendar.monthrange(year, month)
    return [date(year, month, day) for day in range(1, num_days + 1)]


def recalculate_month(conn, reporting_month: str) -> dict[str, Any]:
    """Recalculate all daily_attendance and employee_monthly_summaries for reporting_month."""
    settings = get_effective_settings(conn, reporting_month)
    shift_start: str = settings["shift_start"]
    shift_end: str = settings["shift_end"]
    late_grace = int(settings["late_grace_minutes"])
    early_grace = int(settings["early_grace_minutes"])
    dup_threshold = int(settings.get("duplicate_threshold_minutes", 2))
    weekly_holidays = set(int(x) for x in settings["weekly_holidays"])
    calculation_mode = (settings.get("calculation_mode") or "in_out").strip()

    dates = month_dates(reporting_month)
    month_start = dates[0]
    next_month_day1 = dates[-1] + timedelta(days=1)

    # Fetch all raw transactions for this reporting month OR within the calendar range (including day 1 of next month for overnight checkouts)
    raw_rows = conn.execute(
        """
        SELECT * FROM raw_transactions
        WHERE reporting_month = ?
           OR (punch_date >= ? AND punch_date <= ?)
        ORDER BY employee_id, punch_datetime, id
        """,
        (reporting_month, month_start.isoformat(), next_month_day1.isoformat()),
    ).fetchall()

    # Fetch manual corrections for this month
    corr_rows = conn.execute(
        "SELECT * FROM manual_corrections WHERE reporting_month = ?",
        (reporting_month,),
    ).fetchall()
    corrections: dict[tuple[str, str], dict[str, Any]] = {
        (r["employee_id"], r["work_date"]): dict(r) for r in corr_rows
    }

    # Build employee map from transactions, corrections, and registered employees
    emp_names: dict[str, str] = {}
    for er in conn.execute("SELECT employee_id, employee_name FROM employees").fetchall():
        emp_names[er["employee_id"]] = er["employee_name"]

    month_emp_ids: set[str] = set()
    # Group raw punches by (employee_id, work_date)
    # Also dynamically evaluate exact & rapid duplicate punches against current dup_threshold
    raw_by_emp: dict[str, list[dict[str, Any]]] = {}
    for r in raw_rows:
        rd = dict(r)
        raw_by_emp.setdefault(rd["employee_id"], []).append(rd)
        emp_names.setdefault(rd["employee_id"], rd["employee_name"])

    for (eid, _), c in corrections.items():
        month_emp_ids.add(eid)
        emp_names.setdefault(eid, c["employee_name"])

    punches_by_emp_date: dict[tuple[str, str], list[datetime]] = {}
    dup_count_by_emp_date: dict[tuple[str, str], int] = {}
    raw_list_by_emp_date: dict[tuple[str, str], list[dict[str, Any]]] = {}

    threshold_td = timedelta(minutes=max(0, dup_threshold))

    for eid, plist in raw_by_emp.items():
        seen_exact: set[str] = set()
        last_valid_dt: datetime | None = None
        for r in plist:
            dt = datetime.strptime(r["punch_datetime"], "%Y-%m-%d %H:%M:%S")
            w_date = assign_work_date(dt, shift_start, shift_end)
            w_date_str = w_date.isoformat()
            if not w_date_str.startswith(reporting_month):
                continue

            month_emp_ids.add(eid)
            key = (eid, w_date_str)

            is_dup = False
            dup_reason = ""
            if r["punch_datetime"] in seen_exact:
                is_dup = True
                dup_reason = "Exact duplicate punch"
            elif last_valid_dt is not None and threshold_td > timedelta(0) and (dt - last_valid_dt) <= threshold_td:
                is_dup = True
                diff_sec = int((dt - last_valid_dt).total_seconds())
                dup_reason = f"Rapid repeat punch ({diff_sec}s)"
            else:
                seen_exact.add(r["punch_datetime"])
                last_valid_dt = dt

            raw_list_by_emp_date.setdefault(key, []).append(
                {
                    "id": r["id"],
                    "punch_datetime": r["punch_datetime"],
                    "device_state": r["device_state"],
                    "is_duplicate": is_dup,
                    "duplicate_reason": dup_reason,
                }
            )
            if is_dup:
                dup_count_by_emp_date[key] = dup_count_by_emp_date.get(key, 0) + 1
            else:
                punches_by_emp_date.setdefault(key, []).append(dt)

    # Clear existing calculated records for reporting_month before rewriting
    conn.execute("DELETE FROM daily_attendance WHERE reporting_month = ?", (reporting_month,))
    conn.execute("DELETE FROM employee_monthly_summaries WHERE reporting_month = ?", (reporting_month,))

    if not month_emp_ids:
        return {
            "reporting_month": reporting_month,
            "employees_processed": 0,
            "scheduled_days": sum(1 for d in dates if d.weekday() not in weekly_holidays),
        }

    now = datetime.now().isoformat(timespec="seconds")
    total_scheduled_days = sum(1 for d in dates if d.weekday() not in weekly_holidays)

    daily_inserts: list[tuple[Any, ...]] = []
    summary_inserts: list[tuple[Any, ...]] = []

    for eid in sorted(month_emp_ids):
        ename = emp_names.get(eid, f"Employee {eid}")

        present_days = 0
        on_time_days = 0
        absent_days = 0
        leave_days = 0
        late_days = 0
        total_late_minutes = 0
        early_days = 0
        total_early_minutes = 0
        total_working_minutes = 0
        days_with_hours = 0
        missing_punch_days = 0
        total_dup_count = 0
        manual_corr_count = 0

        for d in dates:
            d_str = d.isoformat()
            day_name = DAY_NAMES[d.weekday()]
            is_holiday = 1 if d.weekday() in weekly_holidays else 0
            key = (eid, d_str)

            valid_punches = sorted(punches_by_emp_date.get(key, []))
            dup_count = dup_count_by_emp_date.get(key, 0)
            total_dup_count += dup_count
            raw_punches_json = json.dumps(raw_list_by_emp_date.get(key, []))

            corr = corrections.get(key)
            is_manual = 1 if corr else 0
            corr_reason = corr["reason"] if corr else ""
            if is_manual:
                manual_corr_count += 1

            shift_start_dt, shift_end_dt = shift_window_for_date(d, shift_start, shift_end)
            shift_mid_dt = shift_start_dt + (shift_end_dt - shift_start_dt) / 2

            check_in_dt: datetime | None = None
            check_out_dt: datetime | None = None
            status = ""
            missing_type = ""
            late_min = 0
            early_min = 0
            work_min = 0

            # Extract raw check-in / check-out first
            if len(valid_punches) == 1:
                p = valid_punches[0]
                if p <= shift_mid_dt:
                    check_in_dt = p
                else:
                    check_out_dt = p
            elif len(valid_punches) >= 2:
                if valid_punches[0] > shift_mid_dt:
                    # All punches occurred on the check-out side (e.g., missed check-in, tapped out twice)
                    check_out_dt = valid_punches[-1]
                elif valid_punches[-1] <= shift_mid_dt and (valid_punches[-1] - valid_punches[0]) <= timedelta(minutes=15):
                    # All punches occurred on the check-in side within 15 minutes (missed check-out)
                    check_in_dt = valid_punches[0]
                else:
                    check_in_dt = valid_punches[0]
                    check_out_dt = valid_punches[-1]

            if corr:
                c_status = (corr["corrected_status"] or "").strip()
                c_in = resolve_manual_datetime(d, corr["corrected_check_in"], shift_start, shift_end)
                c_out = resolve_manual_datetime(d, corr["corrected_check_out"], shift_start, shift_end)

                if c_status in ("Absent", "On Leave"):
                    check_in_dt = None
                    check_out_dt = None
                    status = c_status
                else:
                    if c_in is not None:
                        check_in_dt = c_in
                    if c_out is not None:
                        check_out_dt = c_out
                    # Handle case where admin cleared a time explicitly via empty string vs didn't provide
                    if corr["corrected_check_in"] == "" and c_in is None:
                        check_in_dt = None
                    if corr["corrected_check_out"] == "" and c_out is None:
                        check_out_dt = None

                    if check_in_dt and check_out_dt:
                        if check_out_dt < check_in_dt:
                            check_out_dt = check_out_dt + timedelta(days=1)
                        work_min = max(0, int((check_out_dt - check_in_dt).total_seconds() // 60))
                        if check_in_dt > shift_start_dt + timedelta(minutes=late_grace):
                            late_min = int((check_in_dt - shift_start_dt).total_seconds() // 60)
                        if check_out_dt < shift_end_dt - timedelta(minutes=early_grace):
                            early_min = int((shift_end_dt - check_out_dt).total_seconds() // 60)
                        if c_status == "Present":
                            status = "Present"
                        elif c_status == "Late":
                            status = "Late"
                        else:
                            status = "Late" if late_min > 0 else "Present"
                    elif check_in_dt or check_out_dt:
                        if c_status == "Present":
                            status = "Present"
                        else:
                            status = "Missing Punch"
                            missing_type = "Missing Check-Out" if check_in_dt else "Missing Check-In"
                        if check_in_dt and check_in_dt > shift_start_dt + timedelta(minutes=late_grace):
                            late_min = int((check_in_dt - shift_start_dt).total_seconds() // 60)
                        if check_out_dt and check_out_dt < shift_end_dt - timedelta(minutes=early_grace):
                            early_min = int((shift_end_dt - check_out_dt).total_seconds() // 60)
                    else:
                        if c_status == "Present":
                            status = "Present"
                        else:
                            status = "Holiday" if is_holiday else "Absent"
            else:
                if is_holiday and not valid_punches:
                    status = "Holiday"
                elif not valid_punches:
                    status = "Absent"
                elif calculation_mode == "check_in_only":
                    # Check-In Only mode: any punch counts as Present/Late based on check-in time
                    if not check_in_dt and check_out_dt:
                        check_in_dt = check_out_dt
                        check_out_dt = None
                    if check_in_dt and check_out_dt:
                        work_min = max(0, int((check_out_dt - check_in_dt).total_seconds() // 60))
                    if check_in_dt and check_in_dt > shift_start_dt + timedelta(minutes=late_grace):
                        late_min = int((check_in_dt - shift_start_dt).total_seconds() // 60)
                    if is_holiday:
                        status = "Holiday (Worked)"
                    else:
                        status = "Late" if late_min > 0 else "Present"
                elif not (check_in_dt and check_out_dt):
                    status = "Missing Punch"
                    missing_type = "Missing Check-Out" if check_in_dt else "Missing Check-In"
                    if check_in_dt and check_in_dt > shift_start_dt + timedelta(minutes=late_grace):
                        late_min = int((check_in_dt - shift_start_dt).total_seconds() // 60)
                    if check_out_dt and check_out_dt < shift_end_dt - timedelta(minutes=early_grace):
                        early_min = int((shift_end_dt - check_out_dt).total_seconds() // 60)
                else:
                    work_min = max(0, int((check_out_dt - check_in_dt).total_seconds() // 60))
                    if check_in_dt > shift_start_dt + timedelta(minutes=late_grace):
                        late_min = int((check_in_dt - shift_start_dt).total_seconds() // 60)
                    if check_out_dt < shift_end_dt - timedelta(minutes=early_grace):
                        early_min = int((shift_end_dt - check_out_dt).total_seconds() // 60)
                    if is_holiday:
                        status = "Holiday (Worked)"
                    else:
                        status = "Late" if late_min > 0 else "Present"

            # Accumulate monthly metrics
            if status in ("Present", "Late"):
                present_days += 1
                if status == "Late" or late_min > 0:
                    late_days += 1
                    total_late_minutes += late_min
                else:
                    on_time_days += 1
            elif status == "Absent" and not is_holiday:
                absent_days += 1
            elif status == "On Leave":
                leave_days += 1
            elif status == "Missing Punch":
                missing_punch_days += 1
                if late_min > 0:
                    late_days += 1
                    total_late_minutes += late_min

            if early_min > 0 and status in ("Present", "Late", "Missing Punch", "Holiday (Worked)"):
                early_days += 1
                total_early_minutes += early_min

            if work_min > 0:
                total_working_minutes += work_min
                days_with_hours += 1

            work_hours = round(work_min / 60.0, 2)
            daily_inserts.append(
                (
                    reporting_month,
                    eid,
                    ename,
                    d_str,
                    day_name,
                    is_holiday,
                    check_in_dt.strftime("%Y-%m-%d %H:%M:%S") if check_in_dt else None,
                    check_out_dt.strftime("%Y-%m-%d %H:%M:%S") if check_out_dt else None,
                    work_min,
                    work_hours,
                    late_min,
                    early_min,
                    status,
                    missing_type,
                    dup_count,
                    is_manual,
                    corr_reason,
                    raw_punches_json,
                    now,
                )
            )

        total_working_hours = round(total_working_minutes / 60.0, 2)
        avg_daily_hours = round(total_working_hours / days_with_hours, 2) if days_with_hours > 0 else 0.0
        att_pct = (
            round((present_days / total_scheduled_days) * 100.0, 1)
            if total_scheduled_days > 0
            else 0.0
        )

        summary_inserts.append(
            (
                reporting_month,
                eid,
                ename,
                total_scheduled_days,
                present_days,
                on_time_days,
                absent_days,
                leave_days,
                late_days,
                total_late_minutes,
                early_days,
                total_early_minutes,
                total_working_minutes,
                total_working_hours,
                avg_daily_hours,
                att_pct,
                missing_punch_days,
                total_dup_count,
                manual_corr_count,
                now,
            )
        )

    conn.executemany(
        """
        INSERT INTO daily_attendance (
            reporting_month, employee_id, employee_name, work_date, day_name, is_holiday,
            check_in, check_out, working_minutes, working_hours, late_minutes,
            early_departure_minutes, status, missing_punch_type, duplicate_count,
            is_manual_correction, correction_reason, raw_punches_json, calculated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        daily_inserts,
    )

    conn.executemany(
        """
        INSERT INTO employee_monthly_summaries (
            reporting_month, employee_id, employee_name, total_scheduled_days,
            present_days, on_time_days, absent_days, leave_days, late_days,
            total_late_minutes, early_departure_days, total_early_minutes,
            total_working_minutes, total_working_hours, average_daily_hours,
            attendance_percentage, missing_punch_days, duplicate_punch_count,
            manual_correction_count, calculated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        summary_inserts,
    )

    return {
        "reporting_month": reporting_month,
        "employees_processed": len(summary_inserts),
        "scheduled_days": total_scheduled_days,
    }
