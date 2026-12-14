/* KKS Technologies Attandance Calulator - Frontend Application */

const WEEKDAYS = [
  { id: 0, label: "Mon" },
  { id: 1, label: "Tue" },
  { id: 2, label: "Wed" },
  { id: 3, label: "Thu" },
  { id: 4, label: "Fri" },
  { id: 5, label: "Sat" },
  { id: 6, label: "Sun" },
];

const VIEW_META = {
  dashboard: { title: "Dashboard", sub: "Monthly biometric attendance overview" },
  upload: { title: "Upload Attendance", sub: "Import ZKTeco / ZKTime Excel or CSV transaction logs" },
  "employee-reports": { title: "Employee Reports", sub: "Detailed employee-wise daily attendance and hours" },
  corrections: { title: "Manual Attendance Correction", sub: "Fix missing punches, edit times, and review audit history" },
  "monthly-reports": { title: "Monthly Reports", sub: "Comprehensive monthly summaries, exceptions, and Excel export" },
  salary: { title: "Salary Management", sub: "Manage monthly salaries, per-minute late deductions, and paid leave allowances" },
  settings: { title: "Office Settings", sub: "Configure shifts, weekly holidays, and grace periods" },
  history: { title: "Upload History", sub: "Immutable archive of uploaded ZKTime transaction files" },
};

const state = {
  currentView: "dashboard",
  month: "2026-11",
  settings: null,
  employees: [],
  currentBatchId: null,
  monthlyReportData: null,
  monthlyTab: "summary",
  charts: {},
  auth: { authenticated: false, needs_setup: false, env_managed: false, username: "admin" },
  uiInitialized: false,
};

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg, type = "info") {
  const box = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (res.status === 401 && !url.startsWith("/api/auth/")) {
    await checkAuthAndBoot();
    throw new Error("Session expired. Please sign in again.");
  }
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const err = await res.json();
      if (err.detail) detail = err.detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function formatTimeShort(dtStr) {
  if (!dtStr) return "—";
  return dtStr.length >= 16 ? dtStr.slice(5, 16) : dtStr;
}

function statusBadge(status) {
  const s = String(status || "");
  let cls = "badge-holiday";
  if (s === "Present" || s === "Holiday (Worked)") cls = "badge-present";
  else if (s === "Late") cls = "badge-late";
  else if (s === "Absent") cls = "badge-absent";
  else if (s === "Missing Punch") cls = "badge-missing";
  else if (s === "On Leave") cls = "badge-leave";
  return `<span class="badge ${cls}">${escapeHtml(s)}</span>`;
}

function toggleSidebar(open) {
  document.getElementById("sidebar").classList.toggle("open", open);
  document.getElementById("sidebar-backdrop").classList.toggle("open", open);
}

function navigate(view) {
  state.currentView = view;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === view);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${view}`);
  });
  const meta = VIEW_META[view] || VIEW_META.dashboard;
  document.getElementById("page-title").textContent = meta.title;
  document.getElementById("page-subtitle").textContent = meta.sub;
  toggleSidebar(false);
  loadActiveView();
}

async function checkAuthAndBoot() {
  try {
    const auth = await fetch("/api/auth/status").then((r) => r.json());
    state.auth = auth;
    if (!auth.authenticated) {
      showAuthGate(auth);
      return;
    }
    document.getElementById("auth-gate").classList.add("hidden");
    document.getElementById("app-shell").classList.remove("hidden");
    await bootDashboardApp();
  } catch (err) {
    showToast("Could not connect to server.", "error");
  }
}

function showAuthGate(auth) {
  document.getElementById("app-shell").classList.add("hidden");
  document.getElementById("auth-gate").classList.remove("hidden");
  document.getElementById("auth-error").classList.add("hidden");
  document.getElementById("auth-password").value = "";
  document.getElementById("auth-password-confirm").value = "";
  document.getElementById("auth-username").value = auth.username || "admin";

  const confirmWrap = document.getElementById("auth-confirm-wrap");
  if (auth.needs_setup) {
    document.getElementById("auth-heading").textContent = "Create Admin Password";
    document.getElementById("auth-desc").textContent =
      "First-time setup: create an administrator password to protect attendance records online.";
    document.getElementById("auth-submit-btn").textContent = "Save Password & Continue";
    confirmWrap.classList.remove("hidden");
  } else {
    document.getElementById("auth-heading").textContent = "Admin Sign In";
    document.getElementById("auth-desc").textContent =
      "Enter your administrator credentials to access employee attendance records.";
    document.getElementById("auth-submit-btn").textContent = "Sign In";
    confirmWrap.classList.add("hidden");
  }
}

async function submitAuthForm(event) {
  event.preventDefault();
  const errBox = document.getElementById("auth-error");
  errBox.classList.add("hidden");

  const username = document.getElementById("auth-username").value.trim() || "admin";
  const password = document.getElementById("auth-password").value;

  if (state.auth.needs_setup) {
    const confirmPw = document.getElementById("auth-password-confirm").value;
    if (password.length < 6) {
      errBox.textContent = "Password must be at least 6 characters.";
      errBox.classList.remove("hidden");
      return;
    }
    if (password !== confirmPw) {
      errBox.textContent = "Passwords do not match.";
      errBox.classList.remove("hidden");
      return;
    }
    try {
      await api("/api/auth/setup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      await checkAuthAndBoot();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
    return;
  }

  try {
    await api("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    await checkAuthAndBoot();
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove("hidden");
  }
}

async function logoutUser() {
  try {
    await fetch("/api/auth/logout", { method: "POST" });
  } catch (_) {}
  await checkAuthAndBoot();
}

async function bootDashboardApp() {
  if (!state.uiInitialized) {
    renderWeekdayCheckboxes("upload-holidays-wrap", "upload_hol");
    renderWeekdayCheckboxes("set-holidays-wrap", "set_hol");
    setupDropZone();
    state.uiInitialized = true;
  }

  try {
    const monthsInfo = await api("/api/months");
    state.month = monthsInfo.default_month || new Date().toISOString().slice(0, 7);
  } catch (_) {
    state.month = new Date().toISOString().slice(0, 7);
  }

  document.getElementById("global-month-input").value = state.month;
  await refreshTopbarSettings();
  await loadActiveView();
}

async function initApp() {
  await checkAuthAndBoot();
}

async function onGlobalMonthChange(newMonth) {
  if (!newMonth) return;
  state.month = newMonth;
  await refreshTopbarSettings();
  await loadActiveView();
}

async function refreshTopbarSettings() {
  try {
    const res = await api(`/api/settings?month=${encodeURIComponent(state.month)}`);
    state.settings = res.effective_settings;
    const s = state.settings;
    document.getElementById("active-shift-badge").textContent =
      `Shift: ${s.shift_start} – ${s.shift_end} · Late Grace: ${s.late_grace_minutes}m · Early: ${s.early_grace_minutes}m`;
  } catch (_) {}
}

async function loadActiveView() {
  const v = state.currentView;
  if (v === "dashboard") await loadDashboard();
  else if (v === "upload") await initUploadViewSettings();
  else if (v === "employee-reports") await initEmployeeReportsView();
  else if (v === "corrections") await initCorrectionsView();
  else if (v === "monthly-reports") await initMonthlyReportsView();
  else if (v === "salary") await loadSalaryView();
  else if (v === "settings") await loadSettingsView();
  else if (v === "history") await loadUploadHistory();
}

/* ==================== DASHBOARD ==================== */
async function loadDashboard() {
  try {
    const data = await api(`/api/dashboard?month=${encodeURIComponent(state.month)}`);
    const k = data.kpis;
    const emptyEl = document.getElementById("dashboard-empty");
    const contentEl = document.getElementById("dashboard-content");

    document.getElementById("empty-month-label").textContent = state.month;
    document.getElementById("empty-sample-link").href = `/api/sample/download?format=xlsx&month=${encodeURIComponent(state.month)}`;

    if (!k.total_employees) {
      emptyEl.classList.remove("hidden");
      contentEl.classList.add("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    contentEl.classList.remove("hidden");

    document.getElementById("kpi-total-emp").textContent = k.total_employees;
    document.getElementById("kpi-present-emp").textContent = k.present_employees;
    document.getElementById("kpi-present-sub").textContent = `${k.total_present_days} present person-days`;
    document.getElementById("kpi-absent-emp").textContent = k.absent_employees;
    document.getElementById("kpi-absent-sub").textContent = `${k.total_absent_days} absent person-days`;
    document.getElementById("kpi-late-emp").textContent = k.late_employees;
    document.getElementById("kpi-late-sub").textContent = `${k.total_late_days} late arrivals (${k.total_late_minutes}m)`;
    document.getElementById("kpi-sched-days").textContent = k.scheduled_working_days;
    const holNames = (data.settings.weekly_holidays || []).map((d) => WEEKDAYS[d]?.label || d).join(", ");
    document.getElementById("kpi-holiday-sub").textContent = `Off: ${holNames || "None"}`;
    document.getElementById("kpi-att-pct").textContent = `${k.overall_attendance_percentage}%`;
    document.getElementById("kpi-total-hours").textContent = `${k.total_working_hours}h`;
    document.getElementById("kpi-missing-emp").textContent = k.employees_with_missing_punches;
    document.getElementById("kpi-missing-sub").textContent = `${k.total_missing_punch_days} missing records`;

    // Missing punch alert chips
    const alertBox = document.getElementById("missing-alert-box");
    const chipList = document.getElementById("missing-alert-chips");
    if (data.missing_alerts && data.missing_alerts.length > 0) {
      alertBox.classList.remove("hidden");
      document.getElementById("missing-alert-summary").textContent =
        ` (${k.total_missing_punch_days} records need manual check-in/check-out)`;
      chipList.innerHTML = data.missing_alerts
        .map(
          (m) => `<button class="alert-chip" onclick="jumpToCorrection('${escapeHtml(m.employee_id)}','${escapeHtml(m.work_date)}')">
            ${escapeHtml(m.employee_name)} (${escapeHtml(m.work_date)}) · ${escapeHtml(m.missing_punch_type)}
          </button>`
        )
        .join("");
    } else {
      alertBox.classList.add("hidden");
    }

    renderDashboardCharts(data.charts);
    renderRecentActivity(data.recent_activity);
  } catch (err) {
    showToast(err.message, "error");
  }
}

function destroyChart(key) {
  if (state.charts[key]) {
    state.charts[key].destroy();
    delete state.charts[key];
  }
}

function renderDashboardCharts(charts) {
  if (typeof Chart === "undefined") return;

  // 1. Daily Attendance Trends
  destroyChart("daily");
  const workDays = charts.daily_trends.filter((d) => !d.is_holiday || d.present > 0 || d.missing > 0);
  state.charts.daily = new Chart(document.getElementById("chart-daily-trends"), {
    type: "bar",
    data: {
      labels: workDays.map((d) => `${d.label} (${d.day_name})`),
      datasets: [
        { label: "On Time", data: workDays.map((d) => d.on_time), backgroundColor: "#22c55e" },
        { label: "Late", data: workDays.map((d) => d.late), backgroundColor: "#f59e0b" },
        { label: "Missing Punch", data: workDays.map((d) => d.missing), backgroundColor: "#f97316" },
        { label: "Absent", data: workDays.map((d) => d.absent), backgroundColor: "#ef4444" },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        x: { stacked: true, ticks: { maxRotation: 45, font: { size: 10 } } },
        y: { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
      },
      plugins: { legend: { position: "top" } },
    },
  });

  // 2. Present vs Absent Breakdown
  destroyChart("pva");
  const pva = charts.present_vs_absent;
  state.charts.pva = new Chart(document.getElementById("chart-present-absent"), {
    type: "doughnut",
    data: {
      labels: ["On Time", "Late", "Absent", "Missing Punch", "On Leave"],
      datasets: [
        {
          data: [pva.on_time, pva.late, pva.absent, pva.missing, pva.leave],
          backgroundColor: ["#22c55e", "#f59e0b", "#ef4444", "#f97316", "#6366f1"],
          borderWidth: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { position: "right" } },
    },
  });

  // 3. Late Arrival Statistics
  destroyChart("late");
  const lateList = charts.late_statistics.slice(0, 8);
  state.charts.late = new Chart(document.getElementById("chart-late-stats"), {
    type: "bar",
    data: {
      labels: lateList.length ? lateList.map((l) => l.employee_name) : ["No Late Arrivals"],
      datasets: [
        {
          label: "Total Late Minutes",
          data: lateList.length ? lateList.map((l) => l.total_late_minutes) : [0],
          backgroundColor: "#f59e0b",
          borderRadius: 6,
        },
      ],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      scales: { x: { beginAtZero: true } },
      plugins: { legend: { display: false } },
    },
  });

  // 4. Employee Attendance Performance
  destroyChart("perf");
  const perf = charts.employee_performance;
  state.charts.perf = new Chart(document.getElementById("chart-emp-perf"), {
    type: "bar",
    data: {
      labels: perf.map((e) => e.employee_name),
      datasets: [
        {
          label: "Attendance %",
          data: perf.map((e) => e.attendance_percentage),
          backgroundColor: "#4f46e5",
          borderRadius: 6,
          yAxisID: "y",
        },
        {
          label: "Total Working Hours",
          data: perf.map((e) => e.total_working_hours),
          type: "line",
          borderColor: "#10b981",
          backgroundColor: "#10b981",
          tension: 0.25,
          yAxisID: "y1",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        y: { beginAtZero: true, max: 105, title: { display: true, text: "Attendance %" } },
        y1: { position: "right", beginAtZero: true, grid: { drawOnChartArea: false }, title: { display: true, text: "Hours" } },
      },
    },
  });
}

function renderRecentActivity(act) {
  const upEl = document.getElementById("recent-uploads-list");
  upEl.innerHTML = act.uploads.length
    ? act.uploads
        .map(
          (u) => `<div class="activity-item">
            <strong>${escapeHtml(u.filename)}</strong>
            <div class="muted">${escapeHtml(u.reporting_month)} · ${u.valid_punches} valid / ${u.duplicate_punches} dup · ${escapeHtml(u.status)}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No files uploaded yet.</div>`;

  const corrEl = document.getElementById("recent-corrections-list");
  corrEl.innerHTML = act.corrections.length
    ? act.corrections
        .map(
          (c) => `<div class="activity-item">
            <strong>${escapeHtml(c.employee_name)} (${escapeHtml(c.work_date)})</strong>
            <div class="muted">${escapeHtml(c.action)} · ${escapeHtml(c.reason)}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No manual corrections recorded yet.</div>`;

  const repEl = document.getElementById("recent-reports-list");
  repEl.innerHTML = act.reports.length
    ? act.reports
        .map(
          (r) => `<div class="activity-item">
            <strong>${escapeHtml(r.report_name)}</strong>
            <div class="muted">${escapeHtml(r.reporting_month)} · ${escapeHtml(r.created_at)}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No Excel reports exported yet.</div>`;
}

async function loadSampleDataset() {
  try {
    showToast("Loading sample ZKTime dataset...", "info");
    await api(`/api/sample/load?month=${encodeURIComponent(state.month)}`, { method: "POST" });
    showToast(`Sample attendance data loaded for ${state.month}`, "success");
    await refreshTopbarSettings();
    await loadDashboard();
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== UPLOAD ATTENDANCE ==================== */
function renderWeekdayCheckboxes(containerId, namePrefix) {
  const wrap = document.getElementById(containerId);
  wrap.innerHTML = WEEKDAYS.map(
    (d) => `<label class="day-check">
      <input type="checkbox" name="${namePrefix}" value="${d.id}" ${d.id >= 5 ? "checked" : ""} />
      <span>${d.label}</span>
    </label>`
  ).join("");
}

function getCheckedWeekdays(namePrefix) {
  return Array.from(document.querySelectorAll(`input[name="${namePrefix}"]:checked`)).map((el) =>
    Number(el.value)
  );
}

function setCheckedWeekdays(namePrefix, days) {
  const set = new Set((days || []).map(Number));
  document.querySelectorAll(`input[name="${namePrefix}"]`).forEach((el) => {
    el.checked = set.has(Number(el.value));
  });
}

async function initUploadViewSettings() {
  await refreshTopbarSettings();
  if (state.settings) {
    document.getElementById("upload-month-select").value = state.month;
    document.getElementById("upload-shift-preset").value = state.settings.shift_preset || "shift_1";
    document.getElementById("upload-shift-start").value = state.settings.shift_start;
    document.getElementById("upload-shift-end").value = state.settings.shift_end;
    document.getElementById("upload-late-grace").value = state.settings.late_grace_minutes;
    document.getElementById("upload-early-grace").value = state.settings.early_grace_minutes;
    document.getElementById("upload-calc-mode").value = state.settings.calculation_mode || "in_out";
    setCheckedWeekdays("upload_hol", state.settings.weekly_holidays);
  }
}

function syncUploadShiftPreset(preset) {
  if (preset === "shift_1") {
    document.getElementById("upload-shift-start").value = "20:00";
    document.getElementById("upload-shift-end").value = "05:00";
  } else if (preset === "shift_2") {
    document.getElementById("upload-shift-start").value = "19:00";
    document.getElementById("upload-shift-end").value = "04:00";
  }
}

function markUploadShiftCustom() {
  document.getElementById("upload-shift-preset").value = "custom";
}

function setupDropZone() {
  const dz = document.getElementById("drop-zone");
  const input = document.getElementById("upload-file-input");

  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      handleFileSelected(e.dataTransfer.files[0]);
    }
  });
  dz.addEventListener("click", (e) => {
    if (e.target.tagName !== "BUTTON") input.click();
  });
  input.addEventListener("change", () => {
    if (input.files && input.files[0]) handleFileSelected(input.files[0]);
  });
}

function setUploadStatus(text, kind = "info") {
  const bar = document.getElementById("upload-status-bar");
  bar.textContent = text;
  bar.className = `status-banner status-${kind}`;
  bar.classList.remove("hidden");
}

async function handleFileSelected(file) {
  setUploadStatus(`Reading and validating "${file.name}"...`, "info");
  document.getElementById("btn-download-after-process").classList.add("hidden");
  document.getElementById("btn-goto-dashboard").classList.add("hidden");

  const formData = new FormData();
  formData.append("file", file);

  try {
    const res = await api("/api/upload/preview", { method: "POST", body: formData });
    state.currentBatchId = res.batch_id;

    document.getElementById("upload-preview-section").classList.remove("hidden");
    document.getElementById("prev-filename").textContent = res.filename;
    document.getElementById("prev-columns").textContent =
      "Cols: " + Object.values(res.detected_columns || {}).join(", ");
    document.getElementById("prev-emp-count").textContent = res.employee_count;
    document.getElementById("prev-valid-count").textContent = res.valid_punches;
    document.getElementById("prev-total-rows").textContent = `${res.total_rows} total punch rows`;
    document.getElementById("prev-dup-count").textContent = res.duplicate_punches;

    if (res.selected_month) {
      document.getElementById("upload-month-select").value = res.selected_month;
    }

    const notesBox = document.getElementById("upload-validation-notes");
    const allNotes = [...(res.errors || []), ...(res.warnings || [])];
    if (allNotes.length) {
      notesBox.classList.remove("hidden");
      notesBox.innerHTML = allNotes.map((n) => `<div>• ${escapeHtml(n)}</div>`).join("");
    } else {
      notesBox.classList.add("hidden");
    }

    const tbody = document.getElementById("upload-preview-tbody");
    tbody.innerHTML = (res.preview_rows || [])
      .map(
        (r) => `<tr class="${r.is_duplicate ? "row-duplicate" : ""}">
          <td>${r.row_number}</td>
          <td><strong>${escapeHtml(r.employee_id)}</strong></td>
          <td>${escapeHtml(r.employee_name)}</td>
          <td>${escapeHtml(r.punch_date)}</td>
          <td>${escapeHtml(r.punch_time)}</td>
          <td>${escapeHtml(r.device_state || "—")}</td>
          <td>${
            r.is_duplicate
              ? `<span class="badge badge-late">${escapeHtml(r.duplicate_reason || "Duplicate")}</span>`
              : `<span class="badge badge-present">Valid</span>`
          }</td>
        </tr>`
      )
      .join("");

    document.getElementById("prev-table-note").textContent = res.preview_truncated
      ? `Showing first 250 of ${res.total_rows} rows`
      : `Showing all ${res.total_rows} parsed rows`;

    const procBtn = document.getElementById("btn-process-upload");
    procBtn.disabled = !res.is_valid;

    if (res.is_valid) {
      setUploadStatus(
        `File validated: ${res.employee_count} employees, ${res.valid_punches} valid punches, ${res.duplicate_punches} duplicates flagged. Review settings below and click Process.`,
        "success"
      );
    } else {
      setUploadStatus(`Validation failed: ${(res.errors || []).join(" ")}`, "error");
    }
  } catch (err) {
    setUploadStatus(err.message, "error");
    showToast(err.message, "error");
  }
}

async function processUploadedBatch() {
  if (!state.currentBatchId) {
    showToast("Please upload a file first.", "error");
    return;
  }
  const month = document.getElementById("upload-month-select").value;
  if (!month) {
    showToast("Please select the reporting month.", "error");
    return;
  }

  const payload = {
    batch_id: state.currentBatchId,
    reporting_month: month,
    weekly_holidays: getCheckedWeekdays("upload_hol"),
    shift_preset: document.getElementById("upload-shift-preset").value,
    shift_start: document.getElementById("upload-shift-start").value,
    shift_end: document.getElementById("upload-shift-end").value,
    late_grace_minutes: Number(document.getElementById("upload-late-grace").value || 0),
    early_grace_minutes: Number(document.getElementById("upload-early-grace").value || 0),
    calculation_mode: document.getElementById("upload-calc-mode").value,
  };

  try {
    setUploadStatus("Processing raw punches and calculating overnight attendance...", "info");
    const res = await api("/api/upload/process", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    state.month = res.reporting_month;
    document.getElementById("global-month-input").value = state.month;
    await refreshTopbarSettings();

    setUploadStatus(
      `Processed successfully for ${res.reporting_month}! ${res.calculation.employees_processed} employees calculated across ${res.calculation.scheduled_days} scheduled days.`,
      "success"
    );
    document.getElementById("btn-process-upload").disabled = true;
    document.getElementById("btn-download-after-process").classList.remove("hidden");
    document.getElementById("btn-goto-dashboard").classList.remove("hidden");
    showToast("Attendance processed & reports generated!", "success");
  } catch (err) {
    setUploadStatus(err.message, "error");
    showToast(err.message, "error");
  }
}

/* ==================== EMPLOYEE REPORTS ==================== */
async function initEmployeeReportsView() {
  try {
    const res = await api(`/api/employees?month=${encodeURIComponent(state.month)}`);
    state.employees = res.employees || [];
    filterEmployeeSelect();
    if (state.employees.length > 0) {
      await loadEmployeeReport();
    } else {
      document.getElementById("emp-report-body").classList.add("hidden");
      document.getElementById("emp-report-empty").classList.remove("hidden");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

function filterEmployeeSelect() {
  const q = (document.getElementById("emp-report-search").value || "").trim().toLowerCase();
  const sel = document.getElementById("emp-report-select");
  const prev = sel.value;
  const filtered = state.employees.filter(
    (e) => !q || e.employee_id.toLowerCase().includes(q) || e.employee_name.toLowerCase().includes(q)
  );
  sel.innerHTML = filtered.length
    ? filtered.map((e) => `<option value="${escapeHtml(e.employee_id)}">${escapeHtml(e.employee_id)} — ${escapeHtml(e.employee_name)}</option>`).join("")
    : `<option value="">No employees match</option>`;
  if (filtered.some((e) => e.employee_id === prev)) sel.value = prev;
  if (filtered.length && sel.value !== prev) loadEmployeeReport();
}

async function loadEmployeeReport() {
  const empId = document.getElementById("emp-report-select").value;
  if (!empId) {
    document.getElementById("emp-report-body").classList.add("hidden");
    document.getElementById("emp-report-empty").classList.remove("hidden");
    return;
  }

  try {
    const res = await api(
      `/api/reports/employee?month=${encodeURIComponent(state.month)}&employee_id=${encodeURIComponent(empId)}`
    );
    const s = res.summary;
    document.getElementById("emp-report-empty").classList.add("hidden");
    document.getElementById("emp-report-body").classList.remove("hidden");

    document.getElementById("emp-rep-name").textContent = `${s.employee_name} (ID: ${s.employee_id})`;
    document.getElementById("emp-rep-meta").textContent =
      `Month: ${res.reporting_month} · Scheduled Days: ${s.total_scheduled_days} · Shift: ${res.settings.shift_start}–${res.settings.shift_end}`;
    document.getElementById("emp-rep-pct").textContent = `${s.attendance_percentage}%`;

    document.getElementById("emp-rep-present").textContent = s.present_days;
    document.getElementById("emp-rep-ontime").textContent = `${s.on_time_days} on-time`;
    document.getElementById("emp-rep-absent").textContent = s.absent_days;
    document.getElementById("emp-rep-leave").textContent = `${s.leave_days} on leave`;
    document.getElementById("emp-rep-late").textContent = s.late_days;
    document.getElementById("emp-rep-late-min").textContent = `${s.total_late_minutes} min total`;
    document.getElementById("emp-rep-early").textContent = s.early_departure_days;
    document.getElementById("emp-rep-early-min").textContent = `${s.total_early_minutes} min total`;
    document.getElementById("emp-rep-hours").textContent = `${s.total_working_hours}h`;
    document.getElementById("emp-rep-avg-hours").textContent = `${s.average_daily_hours}h / day avg`;

    document.getElementById("emp-rep-missing-note").textContent =
      `Missing Punches: ${s.missing_punch_days} · Duplicate Punches: ${s.duplicate_punch_count} · Corrections: ${s.manual_correction_count}`;

    const tbody = document.getElementById("emp-rep-tbody");
    tbody.innerHTML = res.daily_records
      .map((r) => {
        const corrBadge = r.is_manual_correction
          ? `<span class="badge badge-manual" title="${escapeHtml(r.correction_reason)}">Manual</span> ${escapeHtml(r.correction_reason)}`
          : r.missing_punch_type
          ? `<span class="muted">${escapeHtml(r.missing_punch_type)}</span>`
          : r.duplicate_count > 0
          ? `<span class="muted">${r.duplicate_count} dup ignored</span>`
          : "—";

        return `<tr>
          <td><strong>${escapeHtml(r.work_date)}</strong></td>
          <td>${escapeHtml(r.day_name.slice(0, 3))}</td>
          <td>${escapeHtml(formatTimeShort(r.check_in))}</td>
          <td>${escapeHtml(formatTimeShort(r.check_out))}</td>
          <td>${r.working_hours > 0 ? `${r.working_hours}h` : "—"}</td>
          <td>${r.late_minutes > 0 ? `${r.late_minutes}m` : "—"}</td>
          <td>${r.early_departure_minutes > 0 ? `${r.early_departure_minutes}m` : "—"}</td>
          <td>${statusBadge(r.status)}</td>
          <td>${corrBadge}</td>
          <td>
            <button class="btn btn-xs btn-secondary" onclick="jumpToCorrection('${escapeHtml(r.employee_id)}','${escapeHtml(r.work_date)}')">
              Edit
            </button>
          </td>
        </tr>`;
      })
      .join("");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function downloadEmployeeExcel() {
  downloadEmployeeExport("xlsx");
}

function downloadEmployeeExport(format = "xlsx") {
  const empId = document.getElementById("emp-report-select").value;
  if (!empId) return;
  downloadExcelReport(empId, format);
}

/* ==================== MANUAL CORRECTIONS ==================== */
async function initCorrectionsView(preselectEmp = null, preselectDate = null) {
  try {
    const [empRes, corrRes] = await Promise.all([
      api(`/api/employees?month=${encodeURIComponent(state.month)}`),
      api(`/api/corrections?month=${encodeURIComponent(state.month)}`),
    ]);

    state.employees = empRes.employees || [];
    filterCorrectionEmployeeSelect(preselectEmp);

    const dateInput = document.getElementById("corr-date");
    if (preselectDate) dateInput.value = preselectDate;
    else if (!dateInput.value || !dateInput.value.startsWith(state.month)) {
      dateInput.value = `${state.month}-01`;
    }

    renderCorrectionsTables(corrRes);
    if (document.getElementById("corr-emp-select").value && dateInput.value) {
      await lookupCorrectionDay();
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

function filterCorrectionEmployeeSelect(preselectEmp = null) {
  const q = (document.getElementById("corr-emp-search").value || "").trim().toLowerCase();
  const sel = document.getElementById("corr-emp-select");
  const current = preselectEmp || sel.value;
  const filtered = state.employees.filter(
    (e) => !q || e.employee_id.toLowerCase().includes(q) || e.employee_name.toLowerCase().includes(q)
  );
  sel.innerHTML = filtered.length
    ? filtered.map((e) => `<option value="${escapeHtml(e.employee_id)}">${escapeHtml(e.employee_id)} — ${escapeHtml(e.employee_name)}</option>`).join("")
    : `<option value="">No employees found</option>`;
  if (current && filtered.some((e) => e.employee_id === current)) {
    sel.value = current;
  }
}

async function jumpToCorrection(empId, workDate) {
  state.currentView = "corrections";
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === "corrections"));
  document.querySelectorAll(".view").forEach((s) => s.classList.toggle("active", s.id === "view-corrections"));
  document.getElementById("page-title").textContent = VIEW_META.corrections.title;
  document.getElementById("page-subtitle").textContent = VIEW_META.corrections.sub;
  await initCorrectionsView(empId, workDate);
}

async function lookupCorrectionDay() {
  const empId = document.getElementById("corr-emp-select").value;
  const workDate = document.getElementById("corr-date").value;
  const snapBox = document.getElementById("corr-current-snapshot");
  if (!empId || !workDate) {
    snapBox.classList.add("hidden");
    return;
  }

  try {
    const res = await api(
      `/api/corrections/lookup?month=${encodeURIComponent(state.month)}&employee_id=${encodeURIComponent(empId)}&work_date=${encodeURIComponent(workDate)}`
    );
    const d = res.daily;
    const c = res.existing_correction;

    if (d) {
      snapBox.classList.remove("hidden");
      const rawText = (d.raw_punches || []).length
        ? d.raw_punches.map((p) => `${p.punch_datetime}${p.is_duplicate ? " [DUP]" : ""}`).join(" | ")
        : "No raw biometric punches";
      snapBox.innerHTML = `
        <div><strong>Current Record:</strong> ${statusBadge(d.status)} · In: <code>${escapeHtml(d.check_in || "MISSING")}</code> · Out: <code>${escapeHtml(d.check_out || "MISSING")}</code> · Hours: ${d.working_hours}h</div>
        <div class="muted" style="margin-top:4px;"><strong>Immutable Raw Punches:</strong> ${escapeHtml(rawText)}</div>
      `;

      document.getElementById("corr-checkin").value = c?.corrected_check_in ?? (d.check_in || "");
      document.getElementById("corr-checkout").value = c?.corrected_check_out ?? (d.check_out || "");
      document.getElementById("corr-status").value = c?.corrected_status || "Auto";
      document.getElementById("corr-reason").value = c?.reason || "";
    } else {
      snapBox.classList.add("hidden");
      document.getElementById("corr-checkin").value = "";
      document.getElementById("corr-checkout").value = "";
      document.getElementById("corr-status").value = "Auto";
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

function onCorrectionStatusChange() {
  const st = document.getElementById("corr-status").value;
  if (st === "Absent" || st === "On Leave") {
    document.getElementById("corr-checkin").value = "";
    document.getElementById("corr-checkout").value = "";
  }
}

function prefillShiftTimes() {
  if (!state.settings) return;
  document.getElementById("corr-checkin").value = state.settings.shift_start;
  document.getElementById("corr-checkout").value = state.settings.shift_end;
  document.getElementById("corr-status").value = "Auto";
}

async function saveManualCorrection() {
  const empId = document.getElementById("corr-emp-select").value;
  const workDate = document.getElementById("corr-date").value;
  const reason = (document.getElementById("corr-reason").value || "").trim();
  if (!empId || !workDate) {
    showToast("Select an employee and work date.", "error");
    return;
  }
  if (reason.length < 2) {
    showToast("Please enter a correction reason.", "error");
    return;
  }

  const payload = {
    reporting_month: state.month,
    employee_id: empId,
    work_date: workDate,
    corrected_status: document.getElementById("corr-status").value,
    corrected_check_in: document.getElementById("corr-checkin").value.trim(),
    corrected_check_out: document.getElementById("corr-checkout").value.trim(),
    reason,
    corrected_by: document.getElementById("corr-by").value.trim() || "Admin",
  };

  try {
    await api("/api/corrections", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast("Correction saved and monthly reports recalculated!", "success");
    await initCorrectionsView(empId, workDate);
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderCorrectionsTables(data) {
  const flaggedBody = document.getElementById("corr-flagged-tbody");
  flaggedBody.innerHTML = data.flagged_records.length
    ? data.flagged_records
        .map(
          (r) => `<tr class="row-clickable" onclick="loadFlaggedIntoForm('${escapeHtml(r.employee_id)}','${escapeHtml(r.work_date)}')">
            <td>${escapeHtml(r.work_date)}</td>
            <td><strong>${escapeHtml(r.employee_name)}</strong><div class="muted">ID: ${escapeHtml(r.employee_id)}</div></td>
            <td>${escapeHtml(formatTimeShort(r.check_in))}</td>
            <td>${escapeHtml(formatTimeShort(r.check_out))}</td>
            <td>${statusBadge(r.status)}</td>
            <td><button class="btn btn-xs btn-secondary">Fix</button></td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="muted">No missing punches or absences flagged for ${escapeHtml(state.month)}.</td></tr>`;

  const activeByKey = new Map(
    (data.active_corrections || []).map((c) => [`${c.employee_id}|${c.work_date}`, c.id])
  );

  const auditBody = document.getElementById("corr-audit-tbody");
  auditBody.innerHTML = data.audit_log.length
    ? data.audit_log
        .map((a) => {
          const activeId = activeByKey.get(`${a.employee_id}|${a.work_date}`);
          const revertBtn =
            activeId && a.action !== "REVERTED"
              ? `<button class="btn btn-xs btn-danger" onclick="revertCorrection(${activeId})">Revert</button>`
              : "—";
          return `<tr>
            <td class="muted">${escapeHtml(a.created_at)}</td>
            <td><strong>${escapeHtml(a.employee_name)}</strong> (${escapeHtml(a.employee_id)})</td>
            <td>${escapeHtml(a.work_date)}</td>
            <td><span class="badge badge-manual">${escapeHtml(a.action)}</span></td>
            <td class="muted">${escapeHtml(a.original_record)}</td>
            <td>${escapeHtml(a.corrected_record)}</td>
            <td>${escapeHtml(a.reason)}</td>
            <td>${escapeHtml(a.corrected_by)}</td>
            <td>${revertBtn}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="9" class="muted">No manual corrections logged for ${escapeHtml(state.month)}.</td></tr>`;
}

async function loadFlaggedIntoForm(empId, workDate) {
  document.getElementById("corr-emp-search").value = "";
  filterCorrectionEmployeeSelect(empId);
  document.getElementById("corr-date").value = workDate;
  await lookupCorrectionDay();
}

async function revertCorrection(corrId) {
  try {
    await api(`/api/corrections/${corrId}`, { method: "DELETE" });
    showToast("Manual correction reverted to original biometric punches.", "success");
    await initCorrectionsView();
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== MONTHLY REPORTS ==================== */
async function initMonthlyReportsView() {
  try {
    const empRes = await api(`/api/employees?month=${encodeURIComponent(state.month)}`);
    const sel = document.getElementById("monthly-emp-filter");
    const prev = sel.value;
    sel.innerHTML =
      `<option value="ALL">All Employees</option>` +
      (empRes.employees || [])
        .map((e) => `<option value="${escapeHtml(e.employee_id)}">${escapeHtml(e.employee_id)} — ${escapeHtml(e.employee_name)}</option>`)
        .join("");
    if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
    await loadMonthlyReport();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function loadMonthlyReport() {
  const empFilter = document.getElementById("monthly-emp-filter").value || "ALL";
  try {
    const data = await api(
      `/api/reports/monthly?month=${encodeURIComponent(state.month)}&employee_id=${encodeURIComponent(empFilter)}`
    );
    state.monthlyReportData = data;
    const t = data.totals;

    document.getElementById("m-tot-emps").textContent = t.employee_count;
    document.getElementById("m-tot-sched").textContent = `${t.scheduled_days} scheduled days`;
    document.getElementById("m-tot-present").textContent = t.present_days;
    document.getElementById("m-tot-pct").textContent = `${t.avg_attendance_percentage}% avg attendance`;
    document.getElementById("m-tot-absent").textContent = t.absent_days;
    document.getElementById("m-tot-leave").textContent = `${t.leave_days} leave days`;
    document.getElementById("m-tot-late").textContent = t.late_days;
    document.getElementById("m-tot-early").textContent = `${t.early_departure_days} early (${t.total_early_minutes}m)`;
    document.getElementById("m-tot-hours").textContent = `${t.total_working_hours}h`;
    document.getElementById("m-tot-missing").textContent = `${t.missing_punch_days} missing · ${t.duplicate_punch_count} dup`;

    renderMonthlyTabTable();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function switchMonthlyTab(tab) {
  state.monthlyTab = tab;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  renderMonthlyTabTable();
}

function filterMonthlyTable() {
  renderMonthlyTabTable();
}

function renderMonthlyTabTable() {
  const data = state.monthlyReportData;
  const container = document.getElementById("monthly-table-container");
  if (!data) {
    container.innerHTML = `<div class="empty-inline">No report data available.</div>`;
    return;
  }

  const q = (document.getElementById("monthly-search").value || "").trim().toLowerCase();
  const matchQ = (row) =>
    !q ||
    String(row.employee_id).toLowerCase().includes(q) ||
    String(row.employee_name).toLowerCase().includes(q) ||
    String(row.work_date || "").toLowerCase().includes(q);

  if (state.monthlyTab === "summary") {
    const rows = data.summaries.filter(matchQ);
    container.innerHTML = `
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th><th>Employee Name</th><th>Sched.</th><th>Present</th><th>On-Time</th>
            <th>Absent</th><th>Leave</th><th>Late (Min)</th><th>Early (Min)</th>
            <th>Hours</th><th>Avg/Day</th><th>Att %</th><th>Missing</th><th>Dup</th>
          </tr>
        </thead>
        <tbody>
          ${
            rows.length
              ? rows
                  .map(
                    (s) => `<tr>
                      <td><strong>${escapeHtml(s.employee_id)}</strong></td>
                      <td>${escapeHtml(s.employee_name)}</td>
                      <td>${s.total_scheduled_days}</td>
                      <td>${s.present_days}</td>
                      <td>${s.on_time_days}</td>
                      <td>${s.absent_days}</td>
                      <td>${s.leave_days}</td>
                      <td>${s.late_days} (${s.total_late_minutes}m)</td>
                      <td>${s.early_departure_days} (${s.total_early_minutes}m)</td>
                      <td><strong>${s.total_working_hours}h</strong></td>
                      <td>${s.average_daily_hours}h</td>
                      <td><span class="badge ${s.attendance_percentage >= 90 ? "badge-present" : s.attendance_percentage >= 75 ? "badge-late" : "badge-absent"}">${s.attendance_percentage}%</span></td>
                      <td>${s.missing_punch_days}</td>
                      <td>${s.duplicate_punch_count}</td>
                    </tr>`
                  )
                  .join("")
              : `<tr><td colspan="14" class="muted">No records found.</td></tr>`
          }
        </tbody>
      </table>`;
    return;
  }

  if (state.monthlyTab === "payroll") {
    const p = data.payroll || { employees: [], payroll_totals: {} };
    const pt = p.payroll_totals || {};
    const rows = (p.employees || []).filter(matchQ);
    container.innerHTML = `
      <div class="snapshot-box" style="margin-bottom:12px; display:flex; justify-content:space-between; flex-wrap:wrap; gap:12px;">
        <div><strong>Total Original Salaries:</strong> ${Number(pt.total_original_salary || 0).toLocaleString()}</div>
        <div><strong>Total Late Deductions:</strong> ${Number(pt.total_late_deductions || 0).toLocaleString()}</div>
        <div><strong>Total Absent / Leave Deductions:</strong> ${Number(pt.total_absent_deductions || 0).toLocaleString()}</div>
        <div><strong>Total Monthly Payroll (Payable):</strong> <span style="color:var(--green); font-size:15px; font-weight:800;">${Number(pt.total_payable_salary || 0).toLocaleString()}</span></div>
      </div>
      <table class="data-table">
        <thead>
          <tr>
            <th>ID</th><th>Employee Name</th><th>Monthly Salary</th><th>Late (Min)</th>
            <th>Per-Min Rate</th><th>Late Ded.</th><th>Paid Leaves (Used/Allow)</th>
            <th>Absent/Unpaid Ded.</th><th>Total Deductions</th><th>Final Payable Salary</th>
          </tr>
        </thead>
        <tbody>
          ${
            rows.length
              ? rows
                  .map(
                    (r) => `<tr>
                      <td><strong>${escapeHtml(r.employee_id)}</strong></td>
                      <td>${escapeHtml(r.employee_name)}</td>
                      <td>${Number(r.monthly_salary).toLocaleString()}</td>
                      <td>${r.total_late_minutes}m</td>
                      <td>${r.effective_per_minute_rate}</td>
                      <td>${Number(r.late_deduction).toLocaleString()}</td>
                      <td>${r.paid_leaves_used} / ${r.paid_leave_allowance}</td>
                      <td>${Number(r.absent_deduction).toLocaleString()}</td>
                      <td><strong>${Number(r.total_deductions).toLocaleString()}</strong></td>
                      <td><strong style="color:var(--green);">${Number(r.final_payable_salary).toLocaleString()}</strong></td>
                    </tr>`
                  )
                  .join("")
              : `<tr><td colspan="10" class="muted">No salary records found.</td></tr>`
          }
        </tbody>
      </table>`;
    return;
  }

  const mapRows = {
    missing: data.missing_punches,
    late: data.late_records,
    early: data.early_records,
    absent: data.absent_records,
  };
  const rows = (mapRows[state.monthlyTab] || []).filter(matchQ);
  container.innerHTML = `
    <table class="data-table">
      <thead>
        <tr>
          <th>Work Date</th><th>Day</th><th>ID</th><th>Employee Name</th>
          <th>Check-In</th><th>Check-Out</th><th>Hours</th><th>Late</th><th>Early</th><th>Status</th><th>Action</th>
        </tr>
      </thead>
      <tbody>
        ${
          rows.length
            ? rows
                .map(
                  (r) => `<tr>
                    <td><strong>${escapeHtml(r.work_date)}</strong></td>
                    <td>${escapeHtml(r.day_name.slice(0, 3))}</td>
                    <td>${escapeHtml(r.employee_id)}</td>
                    <td>${escapeHtml(r.employee_name)}</td>
                    <td>${escapeHtml(formatTimeShort(r.check_in))}</td>
                    <td>${escapeHtml(formatTimeShort(r.check_out))}</td>
                    <td>${r.working_hours}h</td>
                    <td>${r.late_minutes}m</td>
                    <td>${r.early_departure_minutes}m</td>
                    <td>${statusBadge(r.status)}</td>
                    <td><button class="btn btn-xs btn-secondary" onclick="jumpToCorrection('${escapeHtml(r.employee_id)}','${escapeHtml(r.work_date)}')">Correct</button></td>
                  </tr>`
                )
                .join("")
            : `<tr><td colspan="11" class="muted">No records in this category.</td></tr>`
        }
      </tbody>
    </table>`;
}

function downloadMonthlyExcel() {
  downloadMonthlyExport("xlsx");
}

function downloadMonthlyExport(format = "xlsx") {
  const empFilter = document.getElementById("monthly-emp-filter").value || "ALL";
  downloadExcelReport(empFilter, format);
}

function downloadExcelReport(employeeId = "ALL", format = "xlsx") {
  const url = `/api/reports/export?month=${encodeURIComponent(state.month)}&employee_id=${encodeURIComponent(employeeId)}&format=${encodeURIComponent(format)}`;
  window.location.href = url;
  showToast(`Generating ${format.toUpperCase()} report for ${state.month}...`, "info");
}

/* ==================== SALARY MANAGEMENT ==================== */
let salaryDataCache = null;

async function loadSalaryView() {
  try {
    const data = await api(`/api/salary?month=${encodeURIComponent(state.month)}`);
    salaryDataCache = data;
    const pt = data.payroll_totals || {};
    document.getElementById("sal-tot-orig").textContent = Number(pt.total_original_salary || 0).toLocaleString();
    document.getElementById("sal-tot-emps").textContent = `${pt.employee_count || 0} employees · ${data.scheduled_days || 0} sched. days`;
    document.getElementById("sal-tot-late").textContent = Number(pt.total_late_deductions || 0).toLocaleString();
    document.getElementById("sal-tot-absent").textContent = Number(pt.total_absent_deductions || 0).toLocaleString();
    document.getElementById("sal-tot-payable").textContent = Number(pt.total_payable_salary || 0).toLocaleString();
    renderSalaryTable();
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderSalaryTable() {
  const tbody = document.getElementById("salary-tbody");
  if (!salaryDataCache || !(salaryDataCache.employees || []).length) {
    tbody.innerHTML = `<tr><td colspan="10" class="muted">No employees found for ${escapeHtml(state.month)}. Upload and process attendance first.</td></tr>`;
    return;
  }
  const q = (document.getElementById("sal-search").value || "").trim().toLowerCase();
  const rows = salaryDataCache.employees.filter(
    (r) => !q || r.employee_id.toLowerCase().includes(q) || r.employee_name.toLowerCase().includes(q)
  );
  tbody.innerHTML = rows
    .map(
      (r) => `<tr data-emp-id="${escapeHtml(r.employee_id)}">
        <td><strong>${escapeHtml(r.employee_id)}</strong></td>
        <td>${escapeHtml(r.employee_name)}</td>
        <td><input type="number" class="input sal-in-monthly" min="0" step="any" style="width:115px;" value="${r.monthly_salary}" /></td>
        <td>
          <input type="number" class="input sal-in-leave" min="0" max="31" style="width:72px;" value="${r.paid_leave_allowance}" />
          <div class="muted">Used: ${r.paid_leaves_used} / ${r.leave_days}</div>
        </td>
        <td>
          <input type="number" class="input sal-in-rate" min="0" step="0.01" style="width:95px;" placeholder="Auto (${r.auto_per_minute_rate})" value="${r.per_minute_rate_override !== null ? r.per_minute_rate_override : ""}" />
        </td>
        <td>${r.total_late_minutes}m<div class="muted">-${Number(r.late_deduction).toLocaleString()}</div></td>
        <td>${r.absent_days}d + ${r.unpaid_leave_days}u<div class="muted">-${Number(r.absent_deduction).toLocaleString()}</div></td>
        <td><strong>${Number(r.total_deductions).toLocaleString()}</strong></td>
        <td><strong style="color:var(--green);">${Number(r.final_payable_salary).toLocaleString()}</strong></td>
        <td><button class="btn btn-xs btn-primary" onclick="saveSingleSalary('${escapeHtml(r.employee_id)}')">Save</button></td>
      </tr>`
    )
    .join("");
}

async function saveSingleSalary(empId) {
  const row = document.querySelector(`#salary-tbody tr[data-emp-id="${CSS.escape(empId)}"]`);
  if (!row) return;
  const monthly_salary = Number(row.querySelector(".sal-in-monthly").value || 0);
  const paid_leave_allowance = Number(row.querySelector(".sal-in-leave").value || 0);
  const rateRaw = row.querySelector(".sal-in-rate").value.trim();
  const per_minute_rate_override = rateRaw === "" ? null : Number(rateRaw);

  try {
    await api(`/api/salary/${encodeURIComponent(empId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ monthly_salary, paid_leave_allowance, per_minute_rate_override }),
    });
    showToast(`Saved salary settings for ${empId}`, "success");
    await loadSalaryView();
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function saveAllSalaries() {
  const rows = Array.from(document.querySelectorAll("#salary-tbody tr[data-emp-id]"));
  if (!rows.length) return;
  const items = rows.map((row) => {
    const rateRaw = row.querySelector(".sal-in-rate").value.trim();
    return {
      employee_id: row.dataset.empId,
      monthly_salary: Number(row.querySelector(".sal-in-monthly").value || 0),
      paid_leave_allowance: Number(row.querySelector(".sal-in-leave").value || 0),
      per_minute_rate_override: rateRaw === "" ? null : Number(rateRaw),
    };
  });
  try {
    await api("/api/salary/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items }),
    });
    showToast(`Saved salary settings for ${items.length} employees!`, "success");
    await loadSalaryView();
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== OFFICE SETTINGS ==================== */
async function loadSettingsView() {
  try {
    const res = await api(`/api/settings?month=${encodeURIComponent(state.month)}`);
    const s = res.effective_settings;
    state.settings = s;

    document.getElementById("set-shift-start").value = s.shift_start;
    document.getElementById("set-shift-end").value = s.shift_end;
    document.getElementById("set-late-grace").value = s.late_grace_minutes;
    document.getElementById("set-early-grace").value = s.early_grace_minutes;
    document.getElementById("set-dup-threshold").value = s.duplicate_threshold_minutes ?? 2;
    document.getElementById("set-calc-mode").value = s.calculation_mode || "in_out";

    selectSettingsShiftPreset(s.shift_preset || "shift_1", false);
    setCheckedWeekdays("set_hol", s.weekly_holidays);
    updateOvernightIndicator();
    renderSettingsSummary(s);

    const authStatus = await fetch("/api/auth/status").then((r) => r.json());
    document.getElementById("security-env-note").classList.toggle("hidden", !authStatus.env_managed);
    document.getElementById("security-pw-form").classList.toggle("hidden", Boolean(authStatus.env_managed));
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function changeAdminPassword() {
  const current_password = document.getElementById("sec-current-pw").value;
  const new_password = document.getElementById("sec-new-pw").value;
  if (!current_password || new_password.length < 6) {
    showToast("Enter current password and a new password (min 6 chars).", "error");
    return;
  }
  try {
    await api("/api/auth/password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password, new_password }),
    });
    document.getElementById("sec-current-pw").value = "";
    document.getElementById("sec-new-pw").value = "";
    showToast("Admin password updated successfully!", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function selectSettingsShiftPreset(preset, updateTimes = true) {
  document.querySelectorAll('input[name="shift_preset"]').forEach((r) => {
    r.checked = r.value === preset;
  });
  document.getElementById("card-shift-1").classList.toggle("selected", preset === "shift_1");
  document.getElementById("card-shift-2").classList.toggle("selected", preset === "shift_2");
  document.getElementById("card-shift-custom").classList.toggle("selected", preset === "custom");

  if (updateTimes) {
    if (preset === "shift_1") {
      document.getElementById("set-shift-start").value = "20:00";
      document.getElementById("set-shift-end").value = "05:00";
    } else if (preset === "shift_2") {
      document.getElementById("set-shift-start").value = "19:00";
      document.getElementById("set-shift-end").value = "04:00";
    }
  }
  updateOvernightIndicator();
}

function onCustomTimeChanged() {
  selectSettingsShiftPreset("custom", false);
}

function updateOvernightIndicator() {
  const s = document.getElementById("set-shift-start").value || "20:00";
  const e = document.getElementById("set-shift-end").value || "05:00";
  const overnight = e <= s;
  const el = document.getElementById("set-overnight-indicator");
  el.textContent = overnight
    ? `🌙 Overnight Shift (${s} → next day ${e}): After-midnight punches automatically pair with the previous work date.`
    : `☀️ Daytime Shift (${s} → ${e}): Check-in and check-out pair on the same calendar date.`;
}

function setGraceInput(id, val) {
  document.getElementById(id).value = val;
}

function renderSettingsSummary(s) {
  const hols = (s.weekly_holidays || []).map((i) => WEEKDAYS[i]?.label).join(", ");
  document.getElementById("settings-summary-box").innerHTML = `
    <div><strong>Active Month:</strong> ${escapeHtml(state.month)} ${s.is_period_override ? "(Period Custom)" : "(Global Default)"}</div>
    <div><strong>Office Shift:</strong> ${escapeHtml(s.shift_start)} – ${escapeHtml(s.shift_end)}</div>
    <div><strong>Weekly Holidays:</strong> ${escapeHtml(hols || "None")}</div>
    <div><strong>Late Grace Period:</strong> ${s.late_grace_minutes} minutes</div>
    <div><strong>Early Departure Grace:</strong> ${s.early_grace_minutes} minutes</div>
    <div><strong>Duplicate Punch Threshold:</strong> ${s.duplicate_threshold_minutes ?? 2} minutes</div>
  `;
}

async function saveOfficeSettings() {
  const preset = document.querySelector('input[name="shift_preset"]:checked')?.value || "custom";
  const holidays = getCheckedWeekdays("set_hol");
  if (holidays.length >= 7) {
    showToast("At least one working day per week is required.", "error");
    return;
  }

  const payload = {
    scope: document.getElementById("set-scope").value,
    reporting_month: state.month,
    weekly_holidays: holidays,
    shift_preset: preset,
    shift_start: document.getElementById("set-shift-start").value,
    shift_end: document.getElementById("set-shift-end").value,
    late_grace_minutes: Number(document.getElementById("set-late-grace").value || 0),
    early_grace_minutes: Number(document.getElementById("set-early-grace").value || 0),
    duplicate_threshold_minutes: Number(document.getElementById("set-dup-threshold").value || 0),
    calculation_mode: document.getElementById("set-calc-mode").value,
  };

  try {
    const res = await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.settings = res.effective_settings;
    await refreshTopbarSettings();
    renderSettingsSummary(res.effective_settings);
    const recalcMsg = (res.recalculated_months || []).length
      ? ` Recalculated: ${res.recalculated_months.join(", ")}.`
      : "";
    showToast(`Office settings saved.${recalcMsg}`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== UPLOAD HISTORY ==================== */
async function loadUploadHistory() {
  try {
    const res = await api("/api/uploads");
    const tbody = document.getElementById("history-tbody");
    tbody.innerHTML = res.uploads.length
      ? res.uploads
          .map(
            (u) => `<tr>
              <td>#${u.id}</td>
              <td><strong>${escapeHtml(u.filename)}</strong></td>
              <td>${escapeHtml(u.file_format.toUpperCase())}</td>
              <td>${escapeHtml(u.reporting_month)}</td>
              <td>${u.employee_count}</td>
              <td>${u.total_rows}</td>
              <td>${u.valid_punches}</td>
              <td>${u.duplicate_punches}</td>
              <td>${statusBadge(u.status === "processed" ? "Present" : u.status === "invalid" ? "Absent" : "Late").replace(/>[^<]+</, `>${escapeHtml(u.status)}<`)}</td>
              <td class="muted">${escapeHtml(u.created_at)}</td>
              <td>
                <div class="btn-group">
                  <button class="btn btn-xs btn-secondary" onclick="viewBatchRaw(${u.id})">Raw Log</button>
                  <a class="btn btn-xs btn-ghost" href="/api/uploads/${u.id}/download">Original</a>
                  ${
                    u.status === "processed"
                      ? `<a class="btn btn-xs btn-primary" href="/api/reports/export?month=${encodeURIComponent(u.reporting_month)}">Report</a>`
                      : ""
                  }
                </div>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="11" class="muted">No files have been uploaded yet.</td></tr>`;
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function viewBatchRaw(batchId) {
  try {
    const res = await api(`/api/uploads/${batchId}/raw`);
    document.getElementById("raw-modal-title").textContent = `Immutable Raw Transactions — ${res.batch.filename}`;
    document.getElementById("raw-modal-sub").textContent =
      `Batch #${res.batch.id} · Month: ${res.batch.reporting_month} · Total Rows: ${res.batch.total_rows}`;
    document.getElementById("raw-modal-tbody").innerHTML = res.transactions
      .map(
        (t) => `<tr class="${t.is_duplicate ? "row-duplicate" : ""}">
          <td>${t.id}</td>
          <td><strong>${escapeHtml(t.employee_id)}</strong></td>
          <td>${escapeHtml(t.employee_name)}</td>
          <td>${escapeHtml(t.punch_date)}</td>
          <td>${escapeHtml(t.punch_time)}</td>
          <td>${escapeHtml(t.device_state || "—")}</td>
          <td>${t.is_duplicate ? `<span class="badge badge-late">${escapeHtml(t.duplicate_reason || "Duplicate")}</span>` : `<span class="badge badge-present">Valid</span>`}</td>
        </tr>`
      )
      .join("");
    document.getElementById("raw-modal").classList.remove("hidden");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function closeRawModal() {
  document.getElementById("raw-modal").classList.add("hidden");
}

window.addEventListener("DOMContentLoaded", initApp);
