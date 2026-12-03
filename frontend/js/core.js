const API = "/api";

const VIEW_META = {
  dashboard: ["Abhaya Risk Dashboard", "Cost-sensitive credit default intelligence & collections portal"],
  single: ["Single Applicant Assessment", "View applicant's credit score, payment history and loan eligibility"],
  bulk: ["Bulk Applicant Processing", "Upload applicant CSV, predict default risk and manage collections"],
  applicants: ["Applicants Directory", "Browse demo and uploaded applicants scored by XGBoost"],
  emails: ["Automated Emails", "Send Abhaya workflow notifications and monitor SMTP delivery"],
  reports: ["Model & Cost Reports", "Compare models, tune FN/FP costs and inspect decision rules"],
  settings: ["Portal Settings", "Manage your account, employee session, onboarding and system health"],
};

const MODEL_COLORS = {
  logreg: "#60a5fa",
  svm: "#f59e0b",
  tree: "#34d399",
  forest: "#c084fc",
  xgboost: "#f4cd68",
};

const EDU_LABELS = { 1: "Graduate School", 2: "University", 3: "High School", 4: "Other" };
const MONTHS_6 = ["Month -1", "Month -2", "Month -3", "Month -4", "Month -5", "Month -6"];

const STORAGE_KEYS = {
  AUTH_TOKEN: "abhaya_auth_token",
  AUTH_USER: "abhaya_auth_user",
  ONBOARDING_DONE: "abhaya_onboarding_done",
  SESSION_ID: "abhaya_session_id",
};

function _loadStoredUser() {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.AUTH_USER);
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

const state = {
  authToken: localStorage.getItem(STORAGE_KEYS.AUTH_TOKEN) || "",
  authUser: _loadStoredUser(),
  applicants: [],
  rawCsvRecords: [],
  bulkTab: "default",
  bulkPage: 1,
  bulkPageSize: 5,
  bulkSelectedIds: new Set(),
  activeBulkId: null,
  emailTab: "pending",
  emailSelectedIds: new Set(),
  emailLogs: [],
  charts: { single: null, singleUtil: null, cost: null, pr: null, dashRisk: null, dashExposure: null, dashScoreDist: null },
};

function isEmployeeSession() {
  return Boolean(state.authToken && state.authUser && state.authUser.role === "employee");
}

function setAuthSession(token, user) {
  state.authToken = token || "";
  state.authUser = user || null;
  try {
    if (state.authToken) {
      localStorage.setItem(STORAGE_KEYS.AUTH_TOKEN, state.authToken);
    } else {
      localStorage.removeItem(STORAGE_KEYS.AUTH_TOKEN);
    }
    if (state.authUser) {
      localStorage.setItem(STORAGE_KEYS.AUTH_USER, JSON.stringify(state.authUser));
    } else {
      localStorage.removeItem(STORAGE_KEYS.AUTH_USER);
    }
  } catch (_) {
    // Ignore storage quota errors
  }
}

function clearAuthSession() {
  setAuthSession("", null);
}

function showToast(msg, kind = "info") {
  const wrap = document.getElementById("toast-container");
  if (!wrap) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

function showErrorBanner(msg) {
  const banner = document.getElementById("global-error-banner");
  const textEl = document.getElementById("global-error-text");
  if (!banner || !textEl) return;
  textEl.textContent = String(msg || "An unexpected error occurred.");
  banner.classList.remove("hidden");
}

function hideErrorBanner() {
  const banner = document.getElementById("global-error-banner");
  const textEl = document.getElementById("global-error-text");
  if (!banner) return;
  banner.classList.add("hidden");
  if (textEl) textEl.textContent = "";
}

// ---------- Helpers ----------
function esc(v) {
  const d = document.createElement("div");
  d.textContent = v == null ? "" : String(v);
  return d.innerHTML;
}

function fmtINR(n) {
  const val = Number(n || 0);
  return "₹ " + val.toLocaleString("en-IN", { maximumFractionDigits: 0 });
}

function probToScore(prob) {
  const p = Math.min(1, Math.max(0, Number(prob || 0)));
  return Math.round(300 + (1 - p) * 600);
}

function riskPillClass(risk) {
  const r = String(risk || "").toUpperCase();
  if (r === "HIGH") return "red";
  if (r === "MEDIUM") return "amber";
  return "green";
}

function setGauge(arcId, scoreId, score, dotId = null) {
  const arc = document.getElementById(arcId);
  const label = document.getElementById(scoreId);
  if (!arc || !label) return;
  const clamped = Math.min(900, Math.max(300, Number(score || 300)));
  const ratio = (clamped - 300) / 600;
  const totalLen = 276;
  arc.style.strokeDashoffset = String(totalLen * (1 - ratio));
  label.textContent = String(clamped);
  if (dotId) {
    const dot = document.getElementById(dotId);
    if (dot) {
      const angle = Math.PI * (1 - ratio);
      dot.setAttribute("cx", (110 + 88 * Math.cos(angle)).toFixed(1));
      dot.setAttribute("cy", (110 - 88 * Math.sin(angle)).toFixed(1));
    }
  }
}

function _formatDetail(detail, fallback) {
  if (Array.isArray(detail)) {
    return detail.map((d) => d.msg || JSON.stringify(d)).join("; ") || fallback;
  }
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }
  return fallback;
}

async function apiRequest(method, path, body = undefined, headers = {}) {
  const reqHeaders = { ...headers };
  if (state.authToken && !reqHeaders.Authorization && !reqHeaders.authorization) {
    reqHeaders.Authorization = `Bearer ${state.authToken}`;
  }
  const fetchOpts = {
    method: String(method || "GET").toUpperCase(),
    headers: reqHeaders,
  };
  if (body !== undefined) {
    if (!reqHeaders["Content-Type"] && !reqHeaders["content-type"]) {
      reqHeaders["Content-Type"] = "application/json";
    }
    fetchOpts.body = typeof body === "string" ? body : JSON.stringify(body);
  }

  const res = await fetch(`${API}${path}`, fetchOpts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = _formatDetail(data.detail, `${path} failed (${res.status})`);
    const err = new Error(msg);
    err.status = res.status;
    err.detail = data.detail;
    err.errorId = data.error_id || null;
    err.retryAfter = res.headers ? res.headers.get("Retry-After") : null;
    throw err;
  }
  return data;
}

function apiGet(path, headers = {}) {
  return apiRequest("GET", path, undefined, headers);
}

function apiPost(path, body, headers = {}) {
  return apiRequest("POST", path, body, headers);
}

function apiDelete(path, body = undefined, headers = {}) {
  return apiRequest("DELETE", path, body, headers);
}

function friendlyError(err) {
  if (!err) return "An unexpected error occurred.";
  if (err.name === "TypeError" && /fetch|network/i.test(err.message || "")) {
    return "Unable to reach the server. Please check your internet connection and try again.";
  }
  const status = err.status;
  if (status === 401) {
    return err.detail && typeof err.detail === "string"
      ? err.detail
      : "Your session has expired or your credentials are invalid. Please sign in again.";
  }
  if (status === 403) {
    return err.detail && typeof err.detail === "string"
      ? err.detail
      : "You do not have permission to perform this action.";
  }
  if (status === 404) {
    return err.detail && typeof err.detail === "string"
      ? err.detail
      : "The requested resource was not found.";
  }
  if (status === 422) {
    return _formatDetail(err.detail, "Please review the highlighted fields and try again.");
  }
  if (status === 429) {
    const wait = err.retryAfter ? ` ${err.retryAfter}s` : " a moment";
    return `Too many requests. Please wait${wait} before trying again.`;
  }
  if (status === 503) {
    return "The service is temporarily unavailable. Please try again shortly.";
  }
  if (status >= 500) {
    const ref = err.errorId ? ` (Ref: ${err.errorId})` : "";
    return `A server error occurred${ref}. Please try again shortly.`;
  }
  return err.message || "An unexpected error occurred.";
}

async function withLoading(el, loadingLabel, asyncFn) {
  const target = typeof el === "string" ? document.getElementById(el) : el;
  if (!target) return asyncFn();

  const origDisabled = Boolean(target.disabled);
  const origHtml = target.innerHTML;
  target.disabled = true;
  target.classList.add("is-loading");
  if (loadingLabel) {
    target.textContent = loadingLabel;
  }
  try {
    return await asyncFn();
  } finally {
    target.disabled = origDisabled;
    target.classList.remove("is-loading");
    if (loadingLabel) {
      target.innerHTML = origHtml;
    }
  }
}

function renderEmptyState({ title = "Nothing to show yet", message = "", actionLabel = "", actionAttr = "" } = {}) {
  const btnHtml = actionLabel
    ? `<button type="button" class="btn outline small" ${actionAttr}>${esc(actionLabel)}</button>`
    : "";
  return `
    <div class="empty-state">
      <div class="empty-state-title">${esc(title)}</div>
      ${message ? `<div class="empty-state-msg">${esc(message)}</div>` : ""}
      ${btnHtml}
    </div>
  `;
}

function _resolveInput(inputEl) {
  return typeof inputEl === "string" ? document.getElementById(inputEl) : inputEl;
}

function setFieldError(inputEl, message) {
  const el = _resolveInput(inputEl);
  if (!el) return;
  el.classList.add("input-error");
  el.setAttribute("aria-invalid", "true");
  const container = el.parentElement;
  if (!container) return;
  let errEl = container.querySelector(".field-error-msg");
  if (!errEl) {
    errEl = document.createElement("span");
    errEl.className = "field-error-msg";
    errEl.setAttribute("role", "alert");
    el.insertAdjacentElement("afterend", errEl);
  }
  errEl.textContent = String(message || "Invalid value.");
}

function clearFieldError(inputEl) {
  const el = _resolveInput(inputEl);
  if (!el) return;
  el.classList.remove("input-error");
  el.removeAttribute("aria-invalid");
  const container = el.parentElement;
  if (!container) return;
  const errEl = container.querySelector(".field-error-msg");
  if (errEl) errEl.remove();
}

function clearFormErrors(containerEl) {
  const root = typeof containerEl === "string"
    ? document.getElementById(containerEl) || document.querySelector(containerEl)
    : (containerEl || document);
  if (!root) return;
  root.querySelectorAll(".input-error").forEach((el) => el.classList.remove("input-error"));
  root.querySelectorAll("[aria-invalid='true']").forEach((el) => el.removeAttribute("aria-invalid"));
  root.querySelectorAll(".field-error-msg").forEach((el) => el.remove());
}

// ---------- Telemetry & Client Error Reporting (Items 14 & 15) ----------
const _SENSITIVE_KEY_RE = /(password|token|authorization|secret|api_key|employee_key|passcode|email|income|limit_bal|bill_amt|pay_amt)/i;

function _sanitizeProps(obj, depth = 0) {
  if (depth > 3 || obj == null) return undefined;
  if (typeof obj !== "object") return obj;
  if (Array.isArray(obj)) {
    return obj.slice(0, 10).map((item) => _sanitizeProps(item, depth + 1));
  }
  const out = {};
  for (const [k, v] of Object.entries(obj)) {
    if (_SENSITIVE_KEY_RE.test(k)) continue;
    if (typeof v === "string") {
      out[k] = v.slice(0, 120);
    } else if (typeof v === "number" || typeof v === "boolean") {
      out[k] = v;
    } else if (v && typeof v === "object") {
      out[k] = _sanitizeProps(v, depth + 1);
    }
  }
  return out;
}

function _getSessionId() {
  try {
    let sid = localStorage.getItem(STORAGE_KEYS.SESSION_ID);
    if (!sid) {
      sid = `sess_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
      localStorage.setItem(STORAGE_KEYS.SESSION_ID, sid);
    }
    return sid.slice(0, 64);
  } catch (_) {
    return "sess_anon";
  }
}

function _getCurrentViewName() {
  const active = document.querySelector(".view.active");
  if (!active || !active.id) return "dashboard";
  return active.id.replace(/^view-/, "").slice(0, 64);
}

function trackEvent(eventName, properties = {}) {
  if (!eventName || typeof fetch !== "function") return;
  try {
    const payload = {
      event_name: String(eventName).slice(0, 64),
      view: _getCurrentViewName(),
      session_id: _getSessionId(),
      properties: _sanitizeProps(properties) || {},
    };
    const headers = { "Content-Type": "application/json" };
    if (state.authToken) {
      headers.Authorization = `Bearer ${state.authToken}`;
    }
    fetch(`${API}/analytics/events`, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      keepalive: true,
    }).catch(() => {});
  } catch (_) {
    // Telemetry must never break app flow
  }
}

let _reportingClientError = false;
const _errorTimestamps = [];
const _recentErrors = new Map();

function reportClientError(source, message, stack = "") {
  if (_reportingClientError || typeof fetch !== "function") return;
  const msgStr = String(message || "Unknown client error").slice(0, 500);
  if (/\/api\/errors\/report|\/api\/analytics\/events/i.test(msgStr)) return;

  const now = Date.now();
  while (_errorTimestamps.length && now - _errorTimestamps[0] > 60000) {
    _errorTimestamps.shift();
  }
  if (_errorTimestamps.length >= 5) return;

  const dedupKey = `${String(source || "window")}:${msgStr.slice(0, 120)}`;
  const lastSeen = _recentErrors.get(dedupKey);
  if (lastSeen && now - lastSeen < 15000) return;

  _reportingClientError = true;
  _errorTimestamps.push(now);
  _recentErrors.set(dedupKey, now);
  if (_recentErrors.size > 50) {
    const oldestKey = _recentErrors.keys().next().value;
    _recentErrors.delete(oldestKey);
  }

  try {
    const payload = {
      source: String(source || "window").slice(0, 32),
      message: msgStr,
      stack: String(stack || "").slice(0, 2000),
      path: (typeof window !== "undefined" && window.location ? window.location.pathname : "/").slice(0, 255),
    };
    fetch(`${API}/errors/report`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      keepalive: true,
    }).catch(() => {});
  } catch (_) {
    // Never propagate error-reporting failures
  } finally {
    _reportingClientError = false;
  }
}

if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("error", (event) => {
    const msg = event?.message || "Uncaught script error";
    const stk = event?.error?.stack || `${event?.filename || ""}:${event?.lineno || 0}`;
    reportClientError("window.error", msg, stk);
  });
  window.addEventListener("unhandledrejection", (event) => {
    const reason = event?.reason;
    const msg = reason instanceof Error ? reason.message : String(reason || "Unhandled promise rejection");
    const stk = reason instanceof Error ? (reason.stack || "") : "";
    reportClientError("unhandledrejection", msg, stk);
  });
  window.addEventListener("DOMContentLoaded", () => {
    const dismissBtn = document.getElementById("global-error-dismiss");
    if (dismissBtn) {
      dismissBtn.addEventListener("click", hideErrorBanner);
    }
  });
}

// ---------- Navigation ----------
function switchView(viewName) {
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
  const target = document.getElementById(`view-${viewName}`);
  if (target) target.classList.add("active");
  const navBtn = document.querySelector(`.nav-item[data-view="${viewName}"]`);
  if (navBtn) navBtn.classList.add("active");

  const [title, sub] = VIEW_META[viewName] || VIEW_META.dashboard;
  const titleEl = document.getElementById("page-title");
  const subEl = document.getElementById("page-subtitle");
  if (titleEl) titleEl.textContent = title;
  if (subEl) subEl.textContent = sub;

  if (viewName === "reports") {
    if (!state.charts.cost && typeof loadReports === "function") loadReports();
    else if (state.charts.cost) {
      state.charts.cost.resize();
      if (state.charts.pr) state.charts.pr.resize();
    }
  }
  if (viewName === "emails" && typeof renderEmailView === "function") {
    renderEmailView();
  }
  if (viewName === "applicants" && typeof renderDirectory === "function") {
    renderDirectory();
  }
  trackEvent("view_change", { view: viewName });
}

// ---------- CSV Parser ----------
function parseCSV(text) {
  const cleanText = String(text || "").replace(/^\uFEFF/, "");
  const lines = cleanText.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n").filter((l) => l.trim());
  if (lines.length < 2) return [];

  const splitRow = (line) => {
    const out = [];
    let cur = "";
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"') {
        if (inQuotes && line[i + 1] === '"') { cur += '"'; i++; }
        else inQuotes = !inQuotes;
      } else if (ch === "," && !inQuotes) {
        out.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    out.push(cur.trim());
    return out;
  };

  const headers = splitRow(lines[0]);
  const textCols = new Set(["record_id", "customer_id", "id", "customer_name", "name", "email", "email_address", "application_id", "app_id", "due_date"]);
  const rows = [];

  for (let i = 1; i < lines.length && i <= 10000; i++) {
    const vals = splitRow(lines[i]);
    if (vals.length === 1 && !vals[0]) continue;
    const obj = {};
    headers.forEach((h, idx) => {
      const raw = vals[idx] ?? "";
      if (textCols.has(h)) {
        obj[h] = raw;
      } else if (raw !== "" && !Number.isNaN(Number(raw))) {
        obj[h] = Number(raw);
      } else {
        obj[h] = raw;
      }
    });
    rows.push(obj);
  }
  if (lines.length - 1 > 10000) {
    showToast(`CSV truncated to first 10,000 rows (${lines.length - 1} total in file).`, "info");
  }
  return rows;
}

function normalizeApplicant(item, idx = 0) {
  const fs = item.features_summary || {};
  const bills = Array.isArray(fs.bills) ? fs.bills : [0, 0, 0, 0, 0, 0];
  const payments = Array.isArray(fs.payments) ? fs.payments : [0, 0, 0, 0, 0, 0];
  const payStatuses = Array.isArray(fs.pay_statuses) ? fs.pay_statuses : [fs.pay_0 ?? 0, 0, 0, 0, 0, 0];
  const prob = Number(item.default_probability || 0);
  const dueAmt = fs.due_amount != null && fs.due_amount !== ""
    ? Number(fs.due_amount)
    : Math.max(0, Number(bills[0] || 0));

  return {
    customer_id: String(item.customer_id || `CUST-${idx + 1}`),
    customer_name: String(item.customer_name || `Applicant #${idx + 1}`),
    email: String(item.email || ""),
    application_id: String(item.application_id || `APP-${idx + 1001}`),
    default_probability: prob,
    score: probToScore(prob),
    risk_classification: String(item.risk_classification || "LOW").toUpperCase(),
    flagged: Boolean(item.flagged),
    suggested_action: item.suggested_action || "",
    due_amount: dueAmt,
    due_date: fs.due_date || "05 Dec 2026",
    limit_bal: fs.limit_bal != null && fs.limit_bal !== "" ? Number(fs.limit_bal) : null,
    age: fs.age != null && fs.age !== "" ? Number(fs.age) : null,
    sex: fs.sex != null && fs.sex !== "" ? Number(fs.sex) : null,
    education: fs.education != null && fs.education !== "" ? Number(fs.education) : null,
    marriage: fs.marriage != null && fs.marriage !== "" ? Number(fs.marriage) : null,
    bills,
    payments,
    pay_statuses: payStatuses,
  };
}
