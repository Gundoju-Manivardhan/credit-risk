const API = "/api";

const VIEW_META = {
  dashboard: ["Abhaya Risk Dashboard", "Cost-sensitive credit default intelligence & collections portal"],
  single: ["Single Applicant Assessment", "View applicant's credit score, payment history and loan eligibility"],
  bulk: ["Bulk Applicant Processing", "Upload applicant CSV, predict default risk and manage collections"],
  applicants: ["Applicants Directory", "Browse demo and uploaded applicants scored by XGBoost"],
  emails: ["Automated Emails", "Send Abhaya workflow notifications and monitor SMTP delivery"],
  reports: ["Model & Cost Reports", "Compare models, tune FN/FP costs and inspect decision rules"],
  settings: ["Portal Settings", "Configure Employee API Key and inspect MySQL, ML & SMTP health"],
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

const state = {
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
  employeeKey: localStorage.getItem("abhaya_emp_key") || "",
  charts: { single: null, singleUtil: null, cost: null, pr: null, dashRisk: null, dashExposure: null, dashScoreDist: null },
};

function showToast(msg, kind = "info") {
  const wrap = document.getElementById("toast-container");
  if (!wrap) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  wrap.appendChild(el);
  setTimeout(() => el.remove(), 3600);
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

async function apiGet(path, headers = {}) {
  const auth = state.employeeKey ? { "X-Employee-Key": state.employeeKey } : {};
  const res = await fetch(`${API}${path}`, { headers: { ...auth, ...headers } });
  if (!res.ok) throw new Error(`${path} failed (${res.status})`);
  return res.json();
}

async function apiPost(path, body, headers = {}) {
  const auth = state.employeeKey ? { "X-Employee-Key": state.employeeKey } : {};
  const res = await fetch(`${API}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...auth, ...headers },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = Array.isArray(data.detail)
      ? data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ")
      : (data.detail || `${path} failed (${res.status})`);
    throw new Error(msg);
  }
  return data;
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
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = sub;

  if (viewName === "reports") {
    if (!state.charts.cost) loadReports();
    else {
      state.charts.cost.resize();
      if (state.charts.pr) state.charts.pr.resize();
    }
  }
  if (viewName === "emails") {
    renderEmailView();
  }
  if (viewName === "applicants") {
    renderDirectory();
  }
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

