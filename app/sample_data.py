"""Sample ZKTime Excel & CSV generator for testing and onboarding."""

from __future__ import annotations

import calendar
import csv
import io
from datetime import date, datetime, timedelta

import openpyxl


def build_sample_zktime_rows(reporting_month: str = "2026-11") -> list[list[str]]:
    """Build realistic overnight (20:00 - 05:00) ZKTime transaction rows."""
    year, month = map(int, reporting_month.split("-"))
    _, num_days = calendar.monthrange(year, month)

    employees = [
        ("101", "Ahmed Raza"),
        ("102", "Sara Khan"),
        ("103", "Bilal Tariq"),
        ("104", "Ayesha Siddiqui"),
        ("105", "Usman Farooq"),
        ("106", "Hina Malik"),
    ]

    rows: list[list[str]] = [["AC-No.", "Name", "Date/Time", "State"]]

    for day in range(1, num_days + 1):
        d = date(year, month, day)
        if d.weekday() in (5, 6):  # Saturday, Sunday
            continue

        for emp_idx, (eid, ename) in enumerate(employees):
            # Realistic patterns:
            # 101: Very punctual, 1 rapid double-tap on day 4, 1 late on day 12
            # 102: Frequently 8-18 min late, 1 missing checkout on day 10
            # 103: Absent on day 5 & 18, early departure on day 14
            # 104: Punctual, missing check-in on day 9
            # 105: Mostly on time, 1 exact duplicate on day 6, absent on day 20
            # 106: Occasional late & early departure
            if eid == "103" and day in (5, 18):
                continue
            if eid == "105" and day == 20:
                continue

            # Check-in around 20:00
            in_offset_min = (emp_idx + day) % 4  # 0..3 min (within 5m grace)
            if eid == "101" and day == 12:
                in_offset_min = 14
            elif eid == "102" and day % 3 == 0:
                in_offset_min = 12 + (day % 9)
            elif eid == "106" and day % 5 == 0:
                in_offset_min = 9

            out_offset_min = (emp_idx * 2 + day) % 8  # 0..7 min after 05:00
            if eid == "103" and day == 14:
                out_offset_min = -25  # Early departure at 04:35
            elif eid == "106" and day % 7 == 0:
                out_offset_min = -18  # Early departure at 04:42

            in_dt = datetime(year, month, day, 20, 0, 0) + timedelta(minutes=in_offset_min)
            out_dt = datetime(year, month, day, 5, 0, 0) + timedelta(days=1, minutes=out_offset_min)

            if not (eid == "104" and day == 9):
                rows.append([eid, ename, in_dt.strftime("%Y-%m-%d %H:%M:%S"), "C/In"])
                if eid == "101" and day == 4:
                    # Rapid double tap 45s later
                    rows.append([eid, ename, (in_dt + timedelta(seconds=45)).strftime("%Y-%m-%d %H:%M:%S"), "C/In"])
                if eid == "105" and day == 6:
                    # Exact duplicate
                    rows.append([eid, ename, in_dt.strftime("%Y-%m-%d %H:%M:%S"), "C/In"])

            if not (eid == "102" and day == 10):
                rows.append([eid, ename, out_dt.strftime("%Y-%m-%d %H:%M:%S"), "C/Out"])

    return rows


def generate_sample_xlsx(reporting_month: str = "2026-11") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ZKTime Transactions"
    for row in build_sample_zktime_rows(reporting_month):
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def generate_sample_csv(reporting_month: str = "2026-11") -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(build_sample_zktime_rows(reporting_month))
    return buf.getvalue().encode("utf-8")
