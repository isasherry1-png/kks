"""ZKTime / ZKTeco Excel (.xls, .xlsx) and CSV attendance transaction parser."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import openpyxl
import xlrd

EMP_ID_ALIASES = {
    "ac-no.", "ac-no", "ac no", "acno", "emp no", "empno", "emp id", "empid",
    "employee id", "employee_id", "employee no", "user id", "userid", "id",
    "pin", "enroll number", "enroll no", "badge number", "badge no", "staff id",
}
EMP_NAME_ALIASES = {
    "name", "employee name", "employee_name", "emp name", "empname",
    "full name", "fullname", "user name", "username", "staff name",
}
DATETIME_ALIASES = {
    "date/time", "datetime", "date time", "timestamp", "punch datetime",
    "check time", "checktime", "clock in/out", "punch time", "time",
}
DATE_ALIASES = {
    "date", "punch date", "work date", "att date", "attendance date", "day",
}
TIME_ALIASES = {
    "time", "punch time", "clock time", "check time", "punch_time", "in/out time",
}
STATE_ALIASES = {
    "state", "status", "c/in & out", "in/out", "verifycode", "verify code",
    "workcode", "work code", "punch state", "type", "record type",
}

FOOTER_PREFIXES = (
    "checked by",
    "approved by",
    "prepared by",
    "verified by",
    "date/time",
    "page ",
)


def _norm_header(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val).strip().lower())


def _find_header_row(rows: list[list[Any]]) -> tuple[int, dict[str, int]]:
    """Scan top rows to locate the header row and map canonical column roles."""
    best_idx = -1
    best_map: dict[str, int] = {}
    best_score = -1

    for idx, row in enumerate(rows[:20]):
        col_map: dict[str, int] = {}
        for c_idx, cell in enumerate(row):
            h = _norm_header(cell)
            if not h:
                continue
            if h in EMP_ID_ALIASES and "emp_id" not in col_map:
                col_map["emp_id"] = c_idx
            elif h in EMP_NAME_ALIASES and "emp_name" not in col_map:
                col_map["emp_name"] = c_idx
            elif h in DATE_ALIASES and "date" not in col_map:
                col_map["date"] = c_idx
            elif h in TIME_ALIASES and "time" not in col_map:
                col_map["time"] = c_idx
            elif h in DATETIME_ALIASES and "datetime" not in col_map:
                col_map["datetime"] = c_idx
            elif h in STATE_ALIASES and "state" not in col_map:
                col_map["state"] = c_idx

        # Note: 'time' alias overlaps with DATETIME_ALIASES; if both 'date' and 'time' exist, keep separate.
        # If 'date' is absent and 'time' was matched as 'time' (e.g. column named 'Time' containing full datetime),
        # allow fallback later.
        score = 0
        if "emp_id" in col_map:
            score += 3
        if "emp_name" in col_map:
            score += 2
        if "datetime" in col_map or ("date" in col_map and "time" in col_map):
            score += 3
        elif "date" in col_map or "time" in col_map:
            score += 2

        if score > best_score:
            best_score = score
            best_idx = idx
            best_map = col_map

    if best_score < 4:
        return -1, {}
    return best_idx, best_map


def _read_csv_rows(content: bytes) -> list[list[Any]]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = content.decode("utf-8", errors="replace")

    sample = "\n".join(text.splitlines()[:10])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [row for row in reader if any(str(c).strip() for c in row)]


def _read_xlsx_rows(content: bytes) -> list[list[Any]]:
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    try:
        ws = wb.active
        rows = []
        for row in ws.iter_rows(values_only=True):
            if any(c is not None and str(c).strip() != "" for c in row):
                rows.append(list(row))
        return rows
    finally:
        wb.close()


def _read_xls_rows(content: bytes) -> list[list[Any]]:
    wb = xlrd.open_workbook(file_contents=content)
    ws = wb.sheet_by_index(0)
    rows: list[list[Any]] = []
    for r in range(ws.nrows):
        row_vals: list[Any] = []
        has_val = False
        for c in range(ws.ncols):
            cell = ws.cell(r, c)
            val = cell.value
            if cell.ctype == xlrd.XL_CELL_DATE:
                dt_tuple = xlrd.xldate_as_tuple(val, wb.datemode)
                if dt_tuple[0] == 0 and dt_tuple[1] == 0 and dt_tuple[2] == 0:
                    val = time(dt_tuple[3], dt_tuple[4], dt_tuple[5])
                else:
                    val = datetime(*dt_tuple)
            elif cell.ctype == xlrd.XL_CELL_NUMBER and val == int(val):
                val = int(val)
            if val is not None and str(val).strip() != "":
                has_val = True
            row_vals.append(val)
        if has_val:
            rows.append(row_vals)
    return rows


def _infer_slash_day_first(date_strings: list[str], preferred_month: str | None = None) -> bool:
    """Detect whether ambiguous DD/MM/YYYY or MM/DD/YYYY is used in this file."""
    day_first_votes = 0
    month_first_votes = 0
    pref_m = int(preferred_month.split("-")[1]) if preferred_month and "-" in preferred_month else None

    for s in date_strings:
        m = re.match(r"^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", s)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12 and b <= 12:
            day_first_votes += 10
        elif b > 12 and a <= 12:
            month_first_votes += 10
        elif pref_m is not None:
            if b == pref_m and a != pref_m:
                day_first_votes += 1
            elif a == pref_m and b != pref_m:
                month_first_votes += 1

    if month_first_votes > day_first_votes:
        return False
    return True


def _parse_date_part(val: Any, day_first: bool = True) -> date | None:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None

    # YYYY-MM-DD or YYYY/MM/DD
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass

    fmts = (
        ["%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%m/%d/%Y", "%m-%d-%Y"]
        if day_first
        else ["%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m-%d-%y", "%d/%m/%Y", "%d-%m-%Y"]
    )
    for fmt in fmts:
        try:
            return datetime.strptime(s.split()[0], fmt).date()
        except ValueError:
            pass
    return None


def _parse_time_part(val: Any) -> time | None:
    if isinstance(val, datetime):
        return val.time().replace(microsecond=0)
    if isinstance(val, time):
        return val.replace(microsecond=0)
    if isinstance(val, (int, float)) and 0 <= float(val) < 1:
        total_sec = round(float(val) * 86400)
        h = (total_sec // 3600) % 24
        m = (total_sec % 3600) // 60
        sec = total_sec % 60
        return time(h, m, sec)
    if val is None:
        return None
    s = str(val).strip().upper()
    if not s:
        return None
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p", "%I:%M:%S%p", "%I:%M%p"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            pass
    return None


def _parse_combined_datetime(val: Any, day_first: bool = True) -> datetime | None:
    if isinstance(val, datetime):
        return val.replace(microsecond=0)
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None

    # ISO-like
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d %I:%M:%S %p",
        "%Y-%m-%d %I:%M %p",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass

    date_fmts = (
        ["%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%m/%d/%Y", "%m-%d-%Y"]
        if day_first
        else ["%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m-%d-%y", "%d/%m/%Y", "%d-%m-%Y"]
    )
    time_fmts = ["%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p", "%I:%M:%S%p", "%I:%M%p"]
    for df in date_fmts:
        for tf in time_fmts:
            try:
                return datetime.strptime(s, f"{df} {tf}")
            except ValueError:
                pass
    return None


def _clean_emp_id(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


@dataclass
class ParsedTransaction:
    row_number: int
    employee_id: str
    employee_name: str
    punch_datetime: datetime
    device_state: str
    raw_row: dict[str, Any]
    is_duplicate: bool = False
    duplicate_reason: str = ""

    @property
    def punch_date(self) -> str:
        return self.punch_datetime.strftime("%Y-%m-%d")

    @property
    def punch_time(self) -> str:
        return self.punch_datetime.strftime("%H:%M:%S")

    @property
    def punch_dt_str(self) -> str:
        return self.punch_datetime.strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class ParseResult:
    filename: str
    file_format: str
    transactions: list[ParsedTransaction] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    detected_columns: dict[str, str] = field(default_factory=dict)
    detected_months: list[str] = field(default_factory=list)
    total_rows_scanned: int = 0

    @property
    def valid_count(self) -> int:
        return sum(1 for t in self.transactions if not t.is_duplicate)

    @property
    def duplicate_count(self) -> int:
        return sum(1 for t in self.transactions if t.is_duplicate)

    @property
    def employee_count(self) -> int:
        return len({t.employee_id for t in self.transactions})


def parse_attendance_file(
    filename: str,
    content: bytes,
    reporting_month: str | None = None,
    duplicate_threshold_minutes: int = 2,
    existing_punch_keys: set[tuple[str, str]] | None = None,
) -> ParseResult:
    """Parse a ZKTime CSV, XLS, or XLSX export into structured punch transactions."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    result = ParseResult(filename=filename, file_format=ext)

    if ext not in {"csv", "xlsx", "xls"}:
        result.errors.append(f"Unsupported file format '.{ext}'. Please upload .csv, .xls, or .xlsx.")
        return result

    try:
        if ext == "csv":
            rows = _read_csv_rows(content)
        elif ext == "xlsx":
            rows = _read_xlsx_rows(content)
        else:
            rows = _read_xls_rows(content)
    except Exception as exc:
        result.errors.append(f"Could not read {ext.upper()} file: {exc}")
        return result

    if not rows:
        result.errors.append("The uploaded file appears to be empty.")
        return result

    header_idx, col_map = _find_header_row(rows)
    if header_idx < 0:
        result.errors.append(
            "Could not detect required ZKTime columns (Employee ID, Employee Name, and Date/Time or Date + Time)."
        )
        return result

    header_row = [str(c).strip() if c is not None else f"Col_{i}" for i, c in enumerate(rows[header_idx])]
    data_rows = rows[header_idx + 1 :]
    result.total_rows_scanned = len(data_rows)

    # Check if 'time' or 'date' column actually holds full combined datetime when the other is absent
    if "datetime" not in col_map and "date" not in col_map and "time" in col_map:
        col_map["datetime"] = col_map.pop("time")
    elif "datetime" not in col_map and "date" in col_map and "time" not in col_map:
        col_map["datetime"] = col_map.pop("date")

    if "emp_id" not in col_map:
        result.errors.append("Missing Employee ID column (e.g., 'AC-No.', 'Emp ID', 'Employee ID').")
    if "datetime" not in col_map and not ("date" in col_map and "time" in col_map):
        result.errors.append("Missing punch date/time columns (e.g., 'Date/Time' or 'Date' + 'Time').")
    if result.errors:
        return result

    for role, c_idx in col_map.items():
        result.detected_columns[role] = header_row[c_idx] if c_idx < len(header_row) else str(c_idx)

    # Collect date sample strings to infer DD/MM vs MM/DD
    date_samples: list[str] = []
    date_col_idx = col_map.get("date", col_map.get("datetime"))
    for row in data_rows[:200]:
        if date_col_idx is not None and date_col_idx < len(row) and isinstance(row[date_col_idx], str):
            date_samples.append(row[date_col_idx])
    day_first = _infer_slash_day_first(date_samples, reporting_month)

    parsed: list[ParsedTransaction] = []
    skipped_rows = 0

    for offset, row in enumerate(data_rows):
        row_num = header_idx + 2 + offset
        emp_id = _clean_emp_id(row[col_map["emp_id"]] if col_map["emp_id"] < len(row) else "")
        if not emp_id:
            skipped_rows += 1
            continue
        if emp_id.lower().startswith(FOOTER_PREFIXES):
            continue

        emp_name = ""
        if "emp_name" in col_map and col_map["emp_name"] < len(row):
            emp_name = str(row[col_map["emp_name"]] or "").strip()
        if not emp_name:
            emp_name = f"Employee {emp_id}"

        dt_val: datetime | None = None
        if "datetime" in col_map and col_map["datetime"] < len(row):
            dt_val = _parse_combined_datetime(row[col_map["datetime"]], day_first=day_first)

        if dt_val is None and "date" in col_map and "time" in col_map:
            d_raw = row[col_map["date"]] if col_map["date"] < len(row) else None
            t_raw = row[col_map["time"]] if col_map["time"] < len(row) else None
            d_part = _parse_date_part(d_raw, day_first=day_first)
            t_part = _parse_time_part(t_raw)
            if d_part and t_part:
                dt_val = datetime.combine(d_part, t_part)

        if dt_val is None:
            skipped_rows += 1
            if skipped_rows <= 5:
                result.warnings.append(f"Row {row_num}: Could not parse valid punch date/time for ID '{emp_id}'.")
            continue

        state_val = ""
        if "state" in col_map and col_map["state"] < len(row):
            state_val = str(row[col_map["state"]] or "").strip()

        raw_dict = {
            header_row[i] if i < len(header_row) else f"col_{i}": (
                v.isoformat() if isinstance(v, (datetime, date, time)) else v
            )
            for i, v in enumerate(row)
        }

        parsed.append(
            ParsedTransaction(
                row_number=row_num,
                employee_id=emp_id,
                employee_name=emp_name,
                punch_datetime=dt_val,
                device_state=state_val,
                raw_row=raw_dict,
            )
        )

    if skipped_rows > 5:
        result.warnings.append(f"Skipped {skipped_rows} rows with empty IDs or unparseable timestamps.")

    if not parsed:
        result.errors.append("No valid punch records were found in the file.")
        return result

    # Sort chronologically per employee to detect exact duplicates and rapid double-taps
    parsed.sort(key=lambda x: (x.employee_id, x.punch_datetime, x.row_number))
    seen_exact: set[tuple[str, str]] = set(existing_punch_keys or set())
    last_valid_dt: dict[str, datetime] = {}
    threshold = timedelta(minutes=max(0, duplicate_threshold_minutes))

    for tx in parsed:
        key = (tx.employee_id, tx.punch_dt_str)
        if key in seen_exact:
            tx.is_duplicate = True
            tx.duplicate_reason = "Exact duplicate punch timestamp"
            continue

        prev_dt = last_valid_dt.get(tx.employee_id)
        if prev_dt is not None and threshold > timedelta(0) and (tx.punch_datetime - prev_dt) <= threshold:
            tx.is_duplicate = True
            diff_sec = int((tx.punch_datetime - prev_dt).total_seconds())
            tx.duplicate_reason = f"Rapid repeat punch ({diff_sec}s after previous punch)"
            continue

        seen_exact.add(key)
        last_valid_dt[tx.employee_id] = tx.punch_datetime

    # Restore original row order for preview readability
    parsed.sort(key=lambda x: x.row_number)
    result.transactions = parsed

    month_counts = Counter(tx.punch_datetime.strftime("%Y-%m") for tx in parsed)
    result.detected_months = [m for m, _ in month_counts.most_common()]
    return result
