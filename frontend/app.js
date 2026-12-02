// ---------- Boot & Event Wiring ----------
async function init() {
  const sidebarEl = document.querySelector(".sidebar");
  const mobileBtn = document.getElementById("mobile-menu-btn");
  if (mobileBtn && sidebarEl) {
    mobileBtn.addEventListener("click", () => sidebarEl.classList.toggle("open"));
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchView(btn.dataset.view);
      if (sidebarEl) sidebarEl.classList.remove("open");
    });
  });
  document.querySelectorAll("[data-goto]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.goto));
  });
  const empPill = document.getElementById("employee-pill");
  empPill.addEventListener("click", () => switchView("settings"));
  empPill.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); switchView("settings"); } });
  document.getElementById("notif-btn").addEventListener("click", () => switchView("emails"));

  const dashOpenHighRiskBtn = document.getElementById("dash-open-highrisk-btn");
  if (dashOpenHighRiskBtn) {
    dashOpenHighRiskBtn.addEventListener("click", () => {
      state.bulkTab = "default";
      state.bulkPage = 1;
      document.querySelectorAll("[data-bulk-tab]").forEach((b) => {
        b.classList.toggle("active", b.dataset.bulkTab === "default");
      });
      renderBulkView();
      switchView("bulk");
    });
  }
  const dashSendNoticesBtn = document.getElementById("dash-send-notices-btn");
  if (dashSendNoticesBtn) {
    dashSendNoticesBtn.addEventListener("click", () => switchView("emails"));
  }

  document.getElementById("logout-btn").addEventListener("click", () => {
    state.employeeKey = "";
    localStorage.removeItem("abhaya_emp_key");
    document.getElementById("settings-emp-key").value = "";
    state.emailLogs = [];
    renderEmailLogs();
    showToast("Logged out of employee session.", "info");
    switchView("settings");
  });

  // Settings key
  const keyInput = document.getElementById("settings-emp-key");
  const empLabel = document.getElementById("employee-label");
  keyInput.value = state.employeeKey;
  if (state.employeeKey) empLabel.textContent = "Employee (Key Set)";

  document.getElementById("save-emp-key-btn").addEventListener("click", async () => {
    state.employeeKey = keyInput.value.trim();
    if (!state.employeeKey) {
      localStorage.removeItem("abhaya_emp_key");
      empLabel.textContent = "Employee";
      document.getElementById("settings-key-msg").textContent = "Employee API key cleared.";
      showToast("Employee key cleared.", "info");
      state.emailLogs = [];
      renderEmailLogs();
      return;
    }
    const ok = await loadEmailLogs();
    if (ok) {
      localStorage.setItem("abhaya_emp_key", state.employeeKey);
      empLabel.textContent = "Employee (Verified)";
      document.getElementById("settings-key-msg").textContent = "Employee API key verified and saved.";
      showToast("Employee key verified.", "success");
      renderEmailLogs();
      await loadLatestOrDemoApplicants();
      renderDashboard();
      renderBulkView();
    } else {
      localStorage.removeItem("abhaya_emp_key");
      state.employeeKey = "";
      empLabel.textContent = "Employee";
      document.getElementById("settings-key-msg").textContent = "Invalid Employee API key (401 Unauthorized).";
      showToast("Invalid Employee API key.", "error");
    }
  });
  document.getElementById("refresh-health-btn").addEventListener("click", refreshHealth);

  // Single Applicant
  document.getElementById("fetch-single-btn").addEventListener("click", () => {
    loadSingleById(document.getElementById("single-id-input").value);
  });
  document.getElementById("single-id-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadSingleById(e.target.value);
  });
  const sendSingleApplicantEmail = async () => {
    const app = state.currentSingleApp;
    if (!app) {
      showToast("Please load and score an applicant first.", "error");
      return;
    }
    const typedEmail = document.getElementById("single-id-input").value.trim();
    const recipient = (typedEmail.includes("@") ? typedEmail : app.email) || "";
    if (!recipient.includes("@")) {
      showToast("Enter a valid email address in Applicant Email first.", "error");
      return;
    }
    if (!state.employeeKey) {
      showToast("Set your Employee API Key in Settings first.", "error");
      return;
    }
    try {
      const isLowScore = app.risk_classification === "HIGH" || app.score < 560;
      const res = await apiPost(
        "/notifications/send",
        {
          event_type: isLowScore ? "credit_limit_adjustment" : "application_submitted",
          recipient_email: recipient,
          application_id: app.application_id,
          customer_name: app.customer_name,
          risk_classification: app.risk_classification,
        },
        { "X-Employee-Key": state.employeeKey }
      );
      showToast(res.success ? `Email sent to ${recipient}` : `Email status: ${res.message}`, res.success ? "success" : "info");
      await loadEmailLogs();
    } catch (err) {
      showToast(`Email failed: ${err.message}`, "error");
    }
  };
  document.getElementById("single-send-email-btn").addEventListener("click", sendSingleApplicantEmail);
  const srNotifyBtn = document.getElementById("sr-notify-btn");
  if (srNotifyBtn) srNotifyBtn.addEventListener("click", sendSingleApplicantEmail);
  document.querySelectorAll("[data-sample-kind]").forEach((b) => {
    b.addEventListener("click", () => {
      document.getElementById("single-id-input").value = b.dataset.sampleKind;
      loadSingleById(b.dataset.sampleKind);
    });
  });

  const scoreCustom23 = async (rawObj) => {
    try {
      const formEmail = (document.getElementById("in-EMAIL")?.value || "").trim();
      const emailToUse = rawObj.email || formEmail;
      const pred = await apiPost("/predict", rawObj);
      const app = normalizeApplicant({
        customer_id: rawObj.customer_id || rawObj.record_id || "CUSTOM-23",
        customer_name: rawObj.customer_name || "Custom Applicant",
        email: emailToUse,
        default_probability: pred.default_probability,
        risk_classification: pred.risk_classification,
        suggested_action: pred.suggested_action,
        flagged: pred.flagged,
        features_summary: {
          limit_bal: rawObj.LIMIT_BAL,
          age: rawObj.AGE,
          sex: rawObj.SEX,
          education: rawObj.EDUCATION,
          marriage: rawObj.MARRIAGE,
          bills: [1, 2, 3, 4, 5, 6].map((i) => rawObj[`BILL_AMT${i}`] || 0),
          payments: [1, 2, 3, 4, 5, 6].map((i) => rawObj[`PAY_AMT${i}`] || 0),
          pay_statuses: PAY_KEYS.map((k) => rawObj[k] || 0),
        },
      });
      document.getElementById("single-id-input").value = app.email || app.customer_id;
      renderSingleApplicant(app, pred.reasons || []);
      showToast(`Scored all 46 features: ${app.risk_classification} Risk (${app.score}/900)`, "success");
    } catch (err) {
      showToast(`Scoring failed: ${err.message}`, "error");
    }
  };

  document.getElementById("score-custom-23-btn").addEventListener("click", () => {
    try {
      const payload = readRaw23FromForm();
      scoreCustom23(payload);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  const toggle23Btn = document.getElementById("toggle-23-btn");
  const adv23Wrap = document.getElementById("advanced-23-wrap");
  if (toggle23Btn && adv23Wrap) {
    toggle23Btn.addEventListener("click", () => {
      const hidden = adv23Wrap.classList.toggle("hidden");
      toggle23Btn.textContent = hidden ? "Show All 23 Inputs" : "Use Final 9 Inputs";
    });
  }

  // Case 2: Existing vs New-to-Credit (NTC) tabs & handlers
  document.querySelectorAll("[data-single-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-single-mode]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const isNtc = btn.dataset.singleMode === "ntc";
      const exWrap = document.getElementById("single-existing-wrap");
      exWrap.style.display = isNtc ? "none" : "flex";
      document.getElementById("single-ntc-wrap").classList.toggle("hidden", !isNtc);
    });
  });

  const ntcDocs = [];
  document.getElementById("ntc-doc-input").addEventListener("change", async (e) => {
    const files = Array.from(e.target.files || []);
    if (!files.length) return;
    ntcDocs.length = 0;
    files.forEach((f) => ntcDocs.push(f.name));
    document.getElementById("ntc-doc-list").textContent = `Attached: ${ntcDocs.join(", ")} (running OCR...)`;
    showToast("Running OCR extraction on uploaded document(s)...", "info");

    try {
      const toBase64 = (file) => new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve({ filename: file.name, content_base64: String(reader.result || "") });
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      const encodedFiles = await Promise.all(files.slice(0, 5).map(toBase64));
      const ocrRes = await apiPost("/ntc/ocr", { files: encodedFiles });
      document.getElementById("ntc-doc-text").value = ocrRes.extracted_text || "";
      if (ocrRes.monthly_income != null) {
        document.getElementById("ntc-income").value = String(ocrRes.monthly_income);
      }
      if (ocrRes.existing_monthly_debt != null) {
        document.getElementById("ntc-debt").value = String(ocrRes.existing_monthly_debt);
      }
      document.getElementById("ntc-doc-list").textContent = `Attached & OCR scanned: ${ntcDocs.join(", ")}`;
      showToast(
        ocrRes.extracted_text
          ? "OCR extraction complete!"
          : "No readable text found in document; please enter Income & EMI manually.",
        ocrRes.extracted_text ? "success" : "info"
      );
    } catch (err) {
      document.getElementById("ntc-doc-list").textContent = `Attached: ${ntcDocs.join(", ")}`;
      showToast(`OCR failed: ${err.message}`, "error");
    }
  });

  document.getElementById("ntc-sample-btn").addEventListener("click", () => {
    ntcDocs.length = 0;
    ntcDocs.push("PAN_Card.pdf", "Salary_Slip_Nov2026.txt");
    document.getElementById("ntc-doc-list").textContent = `Attached: ${ntcDocs.join(", ")}`;
    document.getElementById("ntc-doc-text").value =
      "Employee: Aarav Verma\nMonthly Income: ₹45,000\nExisting Education Loan EMI: ₹8,000\nBank: HDFC Salary Account";
    document.getElementById("ntc-income").value = "45000";
    document.getElementById("ntc-debt").value = "8000";
    showToast("Sample payslip extracted into Income & Debt fields.", "info");
  });

  let latestNtcRes = null;
  document.getElementById("ntc-assess-btn").addEventListener("click", async () => {
    const nameVal = document.getElementById("ntc-name").value.trim();
    const incStr = document.getElementById("ntc-income").value.trim();
    const debtStr = document.getElementById("ntc-debt").value.trim();
    const docText = document.getElementById("ntc-doc-text").value.trim();
    if (!docText && (!nameVal || incStr === "" || debtStr === "")) {
      showToast("Please enter Monthly Income and Existing Monthly Debt (enter 0 if none).", "error");
      return;
    }
    try {
      const res = await apiPost("/ntc/assess", {
        applicant_name: nameVal || "New Applicant",
        email: document.getElementById("ntc-email").value.trim() || null,
        employment_type: document.getElementById("ntc-emp").value,
        monthly_income: incStr === "" ? null : Number(incStr),
        existing_monthly_debt: debtStr === "" ? null : Number(debtStr),
        documents_provided: ntcDocs,
        extracted_text: docText || null,
      });
      latestNtcRes = res;
      const probEl = document.getElementById("ntc-res-prob");
      if (probEl) {
        probEl.textContent = res.default_probability != null
          ? `${(res.default_probability * 100).toFixed(1)}%`
          : "--";
      }
      document.getElementById("ntc-res-dti").textContent = `${res.dti_pct}%`;
      document.getElementById("ntc-res-disp").textContent = fmtINR(res.disposable_income);
      document.getElementById("ntc-res-limit").textContent = fmtINR(res.starter_credit_limit);
      document.getElementById("ntc-res-risk").innerHTML = `<span class="pill ${riskPillClass(res.risk_classification)}">${esc(res.risk_classification)}</span>`;
      const modelTag = res.ntc_model_used ? ` [${res.ntc_model_used}${res.ntc_model_roc_auc ? `, AUC ${res.ntc_model_roc_auc}` : ""}]` : "";
      document.getElementById("ntc-res-action").textContent =
        `${res.recommended_action}${modelTag}${res.missing_documents.length ? ` Missing docs: ${res.missing_documents.join(", ")}.` : ""}`;
      showToast(`NTC Starter Limit: ${fmtINR(res.starter_credit_limit)} (${res.risk_classification})`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  const sendNtcEmail = async (eventType) => {
    const recipient = document.getElementById("ntc-email").value.trim();
    if (!recipient.includes("@")) {
      showToast("Enter a valid Applicant Email in the New-to-Credit form.", "error");
      return;
    }
    if (!state.employeeKey) {
      showToast("Set your Employee API Key in Settings first.", "error");
      return;
    }
    if (eventType === "final_decision" && !latestNtcRes) {
      showToast("Click Assess & Set Starter Limit before sending the decision email.", "error");
      return;
    }
    const appId = `NTC-${recipient.toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 8)}`;
    const decText = latestNtcRes?.risk_classification === "HIGH"
      ? "SECURED CARD ONLY (₹10,000 LIMIT)"
      : `APPROVED (STARTER LIMIT ${fmtINR(latestNtcRes?.starter_credit_limit || 20000)})`;
    try {
      const res = await apiPost(
        "/notifications/send",
        {
          event_type: eventType,
          recipient_email: recipient,
          application_id: appId,
          customer_name: document.getElementById("ntc-name").value.trim() || "Applicant",
          decision: decText,
          risk_classification: latestNtcRes?.risk_classification || "MEDIUM",
          missing_documents: latestNtcRes?.missing_documents?.length ? latestNtcRes.missing_documents : ["Income Proof", "6-Month Bank Statement"],
        },
        { "X-Employee-Key": state.employeeKey }
      );
      showToast(res.success ? `Email sent to ${recipient}` : res.message, res.success ? "success" : "info");
      await loadEmailLogs();
    } catch (err) {
      showToast(`Email failed: ${err.message}`, "error");
    }
  };
  document.getElementById("ntc-send-missing-btn").addEventListener("click", () => sendNtcEmail("missing_documents"));
  document.getElementById("ntc-send-approval-btn").addEventListener("click", () => sendNtcEmail("final_decision"));

  document.getElementById("single-csv-input").addEventListener("change", (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (ev) => {
      const rows = parseCSV(String(ev.target.result || ""));
      if (!rows.length) {
        showToast("CSV file has no data rows.", "error");
        return;
      }
      const row = rows[0];
      if (row.utilization_latest !== undefined && row.PAY_0 === undefined) {
        if (row.email) document.getElementById("in-EMAIL").value = row.email;
        if (row.LIMIT_BAL != null) document.getElementById("in-LIMIT_BAL").value = row.LIMIT_BAL;
        if (row.AGE != null) document.getElementById("in-AGE").value = row.AGE;
        if (row.MARRIAGE != null) document.getElementById("in-MARRIAGE").value = String(row.MARRIAGE);
        if (row.SEX != null) document.getElementById("in-SEX").value = String(row.SEX);
        document.getElementById("in-UTIL_LATEST").value = row.utilization_latest;
        document.getElementById("in-UTIL_MEAN_6M").value = row.utilization_mean_6m ?? row.utilization_latest;
        document.getElementById("in-RECENT_LATE_3M").value = row.recent_late_month_count_3m ?? 0;
        document.getElementById("in-SEVERE_LATE_6M").value = row.severe_late_month_count_6m ?? 0;
        document.getElementById("in-ACTIVE_PAY_6M").value = row.payment_active_months_6m ?? 6;
        document.getElementById("in-CONSEC_LATE").value = row.consecutive_recent_late_months ?? 0;
        try {
          const payload = readRaw23FromForm();
          payload.customer_name = row.customer_name || "Custom Applicant";
          payload.email = row.email || "";
          scoreCustom23(payload);
        } catch (err) {
          showToast(err.message, "error");
        }
      } else {
        scoreCustom23(row);
      }
      e.target.value = "";
    };
    reader.readAsText(file);
  });

  // CSV Upload & Drag/Drop
  const dropzone = document.getElementById("csv-dropzone");
  const fileInput = document.getElementById("csv-file-input");
  const handleFile = (file) => {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (e) => {
      const parsed = parseCSV(String(e.target.result || ""));
      state.rawCsvRecords = parsed;
      document.getElementById("csv-file-name").textContent = file.name;
      document.getElementById("csv-file-meta").textContent = `${parsed.length} rows ready · ${(file.size / 1024).toFixed(1)} KB`;
      document.getElementById("bulk-status-text").textContent = `Uploaded ${file.name} (${parsed.length} rows). Click ▶ Start Prediction to split Default & No Default.`;
      setStepper(1);
      showToast(`Uploaded ${file.name} (${parsed.length} rows). Click ▶ Start Prediction.`, "info");
    };
    reader.readAsText(file);
  };

  fileInput.addEventListener("change", (e) => handleFile(e.target.files[0]));
  dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("dragover"); });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    handleFile(e.dataTransfer.files[0]);
  });

  document.getElementById("load-sample-csv-btn").addEventListener("click", async () => {
    try {
      const res = await apiGet("/demo-applicants?limit=15");
      state.applicants = (res.records || []).map((r, i) => normalizeApplicant(r, i));
      state.activeBulkId = state.applicants[0]?.customer_id || null;
      document.getElementById("csv-file-name").textContent = "sample_applications_with_emails.csv";
      document.getElementById("csv-file-meta").textContent = `${state.applicants.length} rows loaded`;
      setStepper(3);
      renderBulkView();
      renderDashboard();
      showToast(`Loaded ${state.applicants.length} sample CSV rows.`, "success");
    } catch (err) {
      showToast(`Failed to load sample CSV: ${err.message}`, "error");
    }
  });

  document.getElementById("clear-csv-btn").addEventListener("click", () => {
    state.applicants = [];
    state.rawCsvRecords = [];
    state.bulkSelectedIds.clear();
    fileInput.value = "";
    document.getElementById("csv-file-name").textContent = "No file selected";
    document.getElementById("csv-file-meta").textContent = "0 rows";
    document.getElementById("bulk-status-text").textContent = "Upload a CSV file or click Load Sample CSV.";
    setStepper(1);
    renderBulkView();
    renderDashboard();
    if (state.employeeKey) {
      fetch("/api/predict/batch/latest", {
        method: "DELETE",
        headers: { "X-Employee-Key": state.employeeKey },
      }).catch(() => {});
    }
  });

  document.getElementById("run-bulk-btn").addEventListener("click", () => {
    if (state.rawCsvRecords.length) {
      runBulkPrediction(state.rawCsvRecords, document.getElementById("csv-file-name").textContent);
    } else {
      showToast("Upload a CSV file or click Load Sample CSV first.", "info");
    }
  });

  document.getElementById("export-bulk-btn").addEventListener("click", () => {
    if (!state.applicants.length) {
      showToast("No scored applicants to export.", "error");
      return;
    }
    const csvCell = (val) => `"${String(val == null ? "" : val).replace(/"/g, '""')}"`;
    const headers = ["customer_id", "customer_name", "email", "credit_score", "default_probability", "risk_classification", "due_amount", "due_date"];
    const csvRows = [headers.join(",")].concat(
      state.applicants.map((a) => [
        csvCell(a.customer_id),
        csvCell(a.customer_name),
        csvCell(a.email),
        csvCell(a.score),
        csvCell(a.default_probability.toFixed(4)),
        csvCell(a.risk_classification),
        csvCell(a.due_amount),
        csvCell(a.due_date),
      ].join(","))
    );
    const blob = new Blob([csvRows.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "abhaya_scored_applicants.csv";
    link.click();
    URL.revokeObjectURL(url);
    showToast(`Exported ${state.applicants.length} scored rows to CSV.`, "success");
  });

  document.querySelectorAll("[data-bulk-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-bulk-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.bulkTab = btn.dataset.bulkTab;
      state.bulkPage = 1;
      renderBulkView();
    });
  });

  document.getElementById("bulk-search-input").addEventListener("input", () => { state.bulkPage = 1; renderBulkView(); });
  document.getElementById("bulk-page-size").addEventListener("change", (e) => {
    state.bulkPageSize = Number(e.target.value) || 5;
    state.bulkPage = 1;
    renderBulkView();
  });
  document.getElementById("bulk-select-all").addEventListener("change", (e) => {
    const list = getBulkFilteredList();
    list.forEach((a) => e.target.checked ? state.bulkSelectedIds.add(a.customer_id) : state.bulkSelectedIds.delete(a.customer_id));
    renderBulkView();
  });

  document.getElementById("bulk-send-email-btn").addEventListener("click", () => {
    const mode = document.querySelector('input[name="bulk-email-target"]:checked').value;
    let targets = [];
    if (mode === "selected") targets = state.applicants.filter((a) => state.bulkSelectedIds.has(a.customer_id));
    else if (mode === "default") targets = state.applicants.filter((a) => a.flagged || a.risk_classification === "HIGH");
    else targets = state.applicants.filter((a) => !(a.flagged || a.risk_classification === "HIGH"));
    sendBatchEmails(targets, mode === "default" ? "credit_limit_adjustment" : "application_submitted", "bulk-email-feedback");
  });

  // Directory filters
  document.getElementById("dir-search").addEventListener("input", renderDirectory);
  document.getElementById("dir-risk-filter").addEventListener("change", renderDirectory);

  // Email view filters & actions
  document.querySelectorAll("[data-email-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-email-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.emailTab = btn.dataset.emailTab;
      renderEmailView();
    });
  });
  document.getElementById("email-risk-filter").addEventListener("change", renderEmailView);
  document.getElementById("email-search-input").addEventListener("input", renderEmailView);
  document.getElementById("email-template-select").addEventListener("change", renderEmailPreview);
  document.getElementById("email-select-all").addEventListener("change", (e) => {
    getEmailFilteredRows().forEach((a) =>
      e.target.checked ? state.emailSelectedIds.add(a.customer_id) : state.emailSelectedIds.delete(a.customer_id)
    );
    renderEmailView();
  });
  document.getElementById("email-page-send-btn").addEventListener("click", () => {
    const mode = document.querySelector('input[name="email-page-target"]:checked').value;
    const eligible = state.applicants.filter((a) => a.email && a.email.includes("@"));
    let targets = [];
    if (mode === "selected") targets = eligible.filter((a) => state.emailSelectedIds.has(a.customer_id));
    else if (mode === "high") targets = eligible.filter((a) => a.risk_classification === "HIGH" || a.flagged);
    else targets = eligible;
    const tpl = document.getElementById("email-template-select").value;
    sendBatchEmails(targets, tpl, "email-page-feedback");
  });
  document.getElementById("refresh-logs-btn").addEventListener("click", async () => {
    await loadEmailLogs();
    renderEmailLogs();
  });

  // Reports & Chatbot
  document.getElementById("apply-costs-btn").addEventListener("click", loadReports);
  const sendChat = async () => {
    const input = document.getElementById("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    const replyEl = document.getElementById("chat-reply");
    replyEl.classList.remove("hidden");
    replyEl.textContent = "Thinking...";
    try {
      const res = await apiPost("/chatbot", { message: msg });
      replyEl.textContent = res.reply;
    } catch (err) {
      replyEl.textContent = err.message;
    }
  };
  document.getElementById("chat-send-btn").addEventListener("click", sendChat);
  document.getElementById("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendChat();
  });

  const assistPanel = document.getElementById("assistant-panel");
  document.getElementById("assistant-toggle-btn").addEventListener("click", () => {
    assistPanel.classList.toggle("hidden");
    if (!assistPanel.classList.contains("hidden")) {
      document.getElementById("chat-input").focus();
    }
  });
  document.getElementById("assistant-close-btn").addEventListener("click", () => {
    assistPanel.classList.add("hidden");
  });
  document.querySelectorAll("[data-chat-q]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("chat-input").value = btn.dataset.chatQ;
      sendChat();
    });
  });

  // Initial data load (latest persisted batch or 5 real demo rows)
  await Promise.all([
    refreshHealth(),
    loadEmailLogs(),
    loadLatestOrDemoApplicants(),
  ]);

  renderDashboard();
  renderBulkView();
  if (state.applicants[0]) {
    const initialKey = state.applicants[0].email || state.applicants[0].customer_id;
    document.getElementById("single-id-input").value = initialKey;
    loadSingleById(initialKey);
  }
  loadReports();
}

init();
