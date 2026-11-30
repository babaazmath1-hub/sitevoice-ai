/**
 * Main application controller for SITEVOICE AI.
 */
(() => {
  const API = window.SiteVoiceAPI;
  const Speech = window.SiteVoiceSpeech;
  const Charts = window.SiteVoiceCharts;

  const SUPPORTED_LANGUAGES = ["en-IN", "ta-IN", "hi-IN", "kn-IN", "te-IN"];
  const storedLang = localStorage.getItem("sitevoice_lang");
  const initialLang = SUPPORTED_LANGUAGES.includes(storedLang) ? storedLang : "en-IN";

  const state = {
    activeSection: "dashboard",
    currentUser: null,
    siteId: localStorage.getItem("sitevoice_site_id") ? Number(localStorage.getItem("sitevoice_site_id")) : null,
    language: initialLang,
    ttsEnabled: localStorage.getItem("sitevoice_tts") !== "false",
    lastConfirmation: "",
    lastPayoutSpeech: "",
    selectedDate: new Date().toISOString().slice(0, 10),
    wageStartDate: "",
    wageEndDate: "",
    workersCache: [],
    auditLogsCache: [],
    latestWeeklyReport: null,
    pendingPreviewCommand: null,
    activeClarification: null,
    assistantSessionId: `sess_${Date.now()}`,
  };

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function refreshIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
      return;
    }
    // Offline fallback: ensure icon placeholders never break layout
    const fallbackGlyphs = {
      mic: "🎙", "layout-dashboard": "⊞", users: "👥", "indian-rupee": "₹",
      calculator: "🧮", "file-spreadsheet": "📄", settings: "⚙", "undo-2": "↩",
      "user-check": "✓", "user-plus": "+", "user-x": "✕", sun: "☀",
      "clock-3": "◷", banknote: "💵", wallet: "💼", hourglass: "⏳",
      "volume-2": "🔊", search: "🔍", x: "✕", check: "✓", send: "➤",
      printer: "🖨", download: "⬇", "rotate-ccw": "↺", "hard-hat": "⛑",
      "alert-triangle": "⚠", "clipboard-list": "📋", repeat: "🔁",
    };
    document.querySelectorAll("i[data-lucide]").forEach((el) => {
      if (!el.textContent.trim()) {
        el.textContent = fallbackGlyphs[el.dataset.lucide] || "•";
        el.style.fontStyle = "normal";
      }
    });
  }

  function showToast(message, variant = "info") {
    const container = document.getElementById("toastContainer");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast ${variant}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.remove();
    }, 4200);
  }

  function formatShortTime(isoStr) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return isoStr;
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function setDefaultWageDates() {
    const end = new Date();
    const start = new Date();
    start.setDate(end.getDate() - 6);
    state.wageStartDate = start.toISOString().slice(0, 10);
    state.wageEndDate = end.toISOString().slice(0, 10);
    const startEl = document.getElementById("wageStartDate");
    const endEl = document.getElementById("wageEndDate");
    if (startEl) startEl.value = state.wageStartDate;
    if (endEl) endEl.value = state.wageEndDate;
  }

  // ------------------------------------------------------------------
  // Navigation
  // ------------------------------------------------------------------
  const SECTION_TITLES = {
    dashboard: "Dashboard",
    voice: "Voice Attendance",
    workers: "Workers",
    advances: "Cash Advances",
    wages: "Weekly Wages",
    finance: "Financial Intelligence",
    insights: "AI Insights",
    reports: "Reports",
    audit: "Audit History",
    profile: "User Profile",
    settings: "Settings",
  };

  function navigateTo(section) {
    if (!SECTION_TITLES[section]) return;
    state.activeSection = section;

    document.querySelectorAll(".page-section").forEach((el) => {
      el.classList.toggle("active", el.id === `section-${section}`);
    });
    document.querySelectorAll("#desktopNav .nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.section === section);
    });
    document.querySelectorAll("#mobileNav .mnav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.section === section);
    });

    const heading = document.getElementById("pageHeading");
    if (heading) heading.textContent = SECTION_TITLES[section];

    if (section === "dashboard") loadDashboard();
    if (section === "voice") loadAttendanceSection();
    if (section === "workers") loadWorkersSection();
    if (section === "advances") loadAdvancesSection();
    if (section === "wages") loadWagesSection();
    if (section === "finance") loadFinanceSection();
    if (section === "insights") loadInsightsSection();
    if (section === "reports") loadReportsSection();
    if (section === "audit") loadAuditSection();
    if (section === "profile") loadProfileSection();
    if (section === "settings") loadSettingsSection();
  }

  // ------------------------------------------------------------------
  // Modals & Confirmation Dialog
  // ------------------------------------------------------------------
  function openModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove("hidden");
    refreshIcons();
  }

  function closeModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  }

  let confirmCallback = null;
  function askConfirmation(title, message, onConfirm) {
    document.getElementById("confirmModalTitle").textContent = title;
    document.getElementById("confirmModalMessage").textContent = message;
    confirmCallback = onConfirm;
    openModal("confirmModal");
  }

  // ------------------------------------------------------------------
  // Voice Status & Command Execution
  // ------------------------------------------------------------------
  function updateVoiceUIState(mode, labelText) {
    const dashBtn = document.getElementById("dashMicBtn");
    const dashLabel = document.getElementById("dashMicLabel");
    const dashPill = document.getElementById("dashVoiceState");
    const dashText = document.getElementById("dashVoiceStateText");

    const voiceBtn = document.getElementById("voicePageMicBtn");
    const voiceLabel = document.getElementById("voicePageMicLabel");
    const voicePill = document.getElementById("voicePageState");
    const voiceText = document.getElementById("voicePageStateText");

    [dashBtn, voiceBtn].forEach((btn) => {
      if (!btn) return;
      btn.classList.remove("listening", "processing");
      if (mode === "listening") btn.classList.add("listening");
      if (mode === "processing") btn.classList.add("processing");
    });

    [dashPill, voicePill].forEach((pill) => {
      if (!pill) return;
      pill.classList.remove("listening", "processing", "confirmed", "confirm", "error");
      if (["listening", "processing", "confirmed", "confirm", "error"].includes(mode)) {
        pill.classList.add(mode);
      }
    });

    const btnText =
      mode === "listening" ? "LISTENING... TAP TO STOP" : mode === "processing" ? "PROCESSING..." : "START SITE LOG";
    if (dashLabel) dashLabel.textContent = btnText;
    if (voiceLabel) voiceLabel.textContent = btnText;
    if (dashText && labelText) dashText.textContent = labelText;
    if (voiceText && labelText) voiceText.textContent = labelText;
  }

  function setTranscriptDisplays(recognized, response) {
    if (recognized !== null) {
      const el1 = document.getElementById("dashRecognizedText");
      const el2 = document.getElementById("voicePageRecognized");
      if (el1) el1.textContent = recognized;
      if (el2) el2.textContent = recognized;
    }
    if (response !== null) {
      const r1 = document.getElementById("dashResponseText");
      const r2 = document.getElementById("voicePageResponse");
      if (r1) r1.textContent = response;
      if (r2) r2.textContent = response;
    }
  }

  function hideClarificationBoxes() {
    state.activeClarification = null;
    document.getElementById("dashClarificationBox")?.classList.add("hidden");
    document.getElementById("voiceClarificationBox")?.classList.add("hidden");
  }

  function renderClarificationBoxes(clarifications) {
    if (!clarifications || clarifications.length === 0) {
      hideClarificationBoxes();
      return;
    }
    const item = clarifications[0];
    state.activeClarification = item;

    const targets = [
      { box: "dashClarificationBox", prompt: "dashClarificationPrompt", opts: "dashClarificationOptions" },
      { box: "voiceClarificationBox", prompt: "voiceClarificationPrompt", opts: "voiceClarificationOptions" },
    ];

    targets.forEach((t) => {
      const box = document.getElementById(t.box);
      const prompt = document.getElementById(t.prompt);
      const opts = document.getElementById(t.opts);
      if (!box || !prompt || !opts) return;

      prompt.textContent = item.prompt;
      opts.innerHTML = "";
      item.candidates.forEach((cand) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-warning btn-lg";
        btn.textContent = `${cand.full_name} – ${cand.job_role} (${cand.daily_wage_formatted})`;
        btn.addEventListener("click", () => submitClarification(cand.id, item));
        opts.appendChild(btn);
      });
      box.classList.remove("hidden");
    });
  }

  async function submitClarification(workerId, item) {
    try {
      updateVoiceUIState("processing", "Saving clarified selection...");
      const res = await API.clarifyVoiceCommand({
        worker_id: workerId,
        action_type: item.action_type,
        status: item.status,
        amount: item.amount,
        attendance_date: item.attendance_date || state.selectedDate,
        raw_command: item.raw_command || "",
        allow_update: Boolean(item.allow_update),
        language: state.language,
        site_id: state.siteId,
      });

      hideClarificationBoxes();
      const spoken = res.spoken_response || res.message || "Saved.";
      setTranscriptDisplays(null, spoken);
      if (res.intent === "assistant_query") {
        const ansEl = document.getElementById("assistantAnswerText");
        if (ansEl) ansEl.textContent = res.message || spoken;
      }

      if (res.ok) {
        updateVoiceUIState("confirmed", "Confirmed & saved");
        state.lastConfirmation = spoken;
        Speech.speak(spoken, state.language, state.ttsEnabled);
        showToast(res.message || spoken, "success");
        await refreshCurrentView();
      } else {
        updateVoiceUIState("error", res.message || spoken);
        Speech.speak(spoken, state.language, state.ttsEnabled);
        showToast(res.message || spoken, "warning");
      }
    } catch (err) {
      updateVoiceUIState("error", err.message);
      showToast(err.message, "error");
    }
  }

  function hidePreviewBoxes() {
    state.pendingPreviewCommand = null;
    document.getElementById("dashPreviewBox")?.classList.add("hidden");
    document.getElementById("voicePreviewBox")?.classList.add("hidden");
  }

  function showPreviewBoxes(text, title = "Confirm Recognized Command Before Saving:", res = null) {
    state.pendingPreviewCommand = text;
    const entities = (res && (res.extracted_entities || (res.parsed && res.parsed.extracted_entities))) || [];
    const pipeline = (res && res.nlp_pipeline) || (res && res.parsed && res.parsed.nlp_pipeline) || null;
    const langLabel = pipeline && pipeline.detected_language ? pipeline.detected_language.label : state.language;
    const vStatus = res && res.duplicate_advance
      ? "Duplicate Advance Warning"
      : res && res.low_confidence
        ? `Low Confidence (${Math.round((res.confidence || 0) * 100)}%)`
        : pipeline && pipeline.validation
          ? `Valid (${langLabel})`
          : "Pending Confirmation";

    const pillsHtml = entities
      .map((e) => {
        const detail = e.action === "attendance" ? e.status : `₹${e.amount} Advance`;
        const role = e.role ? ` (${e.role})` : "";
        const dt = e.date ? ` • ${e.date}` : "";
        return `<span class="entity-pill">${escapeHtml(e.worker)}${escapeHtml(role)} → ${escapeHtml(detail)}${escapeHtml(dt)}</span>`;
      })
      .join("");

    const pairs = [
      { box: "dashPreviewBox", titleEl: "dashPreviewTitle", textEl: "dashPreviewText", entEl: "dashPreviewEntities", valEl: "dashPreviewValidation" },
      { box: "voicePreviewBox", titleEl: "voicePreviewTitle", textEl: "voicePreviewText", entEl: "voicePreviewEntities", valEl: "voicePreviewValidation" },
    ];
    pairs.forEach((p) => {
      const box = document.getElementById(p.box);
      const tEl = document.getElementById(p.textEl);
      const titleNode = document.getElementById(p.titleEl);
      const entNode = document.getElementById(p.entEl);
      const valNode = document.getElementById(p.valEl);
      if (titleNode) titleNode.textContent = title;
      if (entNode) entNode.innerHTML = pillsHtml || `<span class="entity-pill">${escapeHtml(langLabel)}</span>`;
      if (valNode) valNode.textContent = `Validation Status: ${vStatus}`;
      if (box && tEl) {
        tEl.textContent = text;
        box.classList.remove("hidden");
      }
    });
  }

  async function processCommandText(inputPayload, fromVoice = false) {
    const isObj = typeof inputPayload === "object" && inputPayload !== null;
    const text = (isObj ? inputPayload.transcript : inputPayload || "").trim();
    const confidence = isObj && typeof inputPayload.confidence === "number" ? inputPayload.confidence : null;
    if (!text) return;

    // Hands-free voice/text disambiguation when an ambiguous name prompt is active
    if (state.activeClarification && state.activeClarification.candidates) {
      const lower = text.toLowerCase();
      const matched = state.activeClarification.candidates.filter((c) => {
        const role = (c.job_role || "").toLowerCase();
        const name = (c.full_name || "").toLowerCase();
        return (role && lower.includes(role)) || (name && lower === name);
      });
      if (matched.length === 1) {
        setTranscriptDisplays(text, `Selected ${matched[0].full_name} (${matched[0].job_role}).`);
        await submitClarification(matched[0].id, state.activeClarification);
        return;
      }
    }

    const requireApproval =
      (fromVoice && Boolean(document.getElementById("confirmBeforeSaveToggle")?.checked)) ||
      state.language === "te-IN";
    const confirmedImmediate = !fromVoice && state.language !== "te-IN";
    await executeConfirmedCommand(text, confidence, confirmedImmediate, requireApproval);
  }

  async function executeConfirmedCommand(text, confidence = null, confirmed = false, requireApproval = false) {
    try {
      hideClarificationBoxes();
      hidePreviewBoxes();
      updateVoiceUIState("processing", "Processing command...");
      setTranscriptDisplays(text, "Processing...");

      const res = await API.runVoiceCommand({
        text,
        site_id: state.siteId,
        date: state.selectedDate,
        language: state.language,
        last_confirmation: state.lastConfirmation,
        confidence,
        confirmed,
        require_approval: requireApproval,
      });

      const spoken = res.spoken_response || res.message || "Done.";
      const displayInput = res.mask_transcript ? "[Background speech ignored]" : text;
      setTranscriptDisplays(displayInput, spoken);
      renderExtractedEntities(res.extracted_entities || (res.parsed && res.parsed.extracted_entities) || [], res.confidence);

      if (res.intent === "payout_summary" && res.payout) {
        state.lastPayoutSpeech = spoken;
        const pEl = document.getElementById("payoutSpeechText");
        if (pEl) pEl.textContent = spoken;
      }

      if (res.intent === "assistant_query" && res.assistant) {
        const ansEl = document.getElementById("assistantAnswerText");
        if (ansEl) ansEl.textContent = res.assistant.answer;
      }

      if (res.needs_confirmation) {
        const pct = typeof res.confidence === "number" ? ` (${Math.round(res.confidence * 100)}% confidence)` : "";
        const title = res.duplicate_advance
          ? `${res.message} — Confirm to record again:`
          : res.low_confidence
            ? `Uncertain Voice Recognition${pct} — Confirm Before Saving:`
            : "Human-in-the-Loop Approval — Review Before Saving:";
        showPreviewBoxes(text, title, res);
        updateVoiceUIState("confirm", "Confirmation required before saving");
        Speech.speak(spoken, state.language, state.ttsEnabled);
        showToast(res.message || spoken, "warning");
        return;
      }

      if (res.needs_clarification && res.clarifications?.length) {
        updateVoiceUIState("confirm", "Clarification needed");
        renderClarificationBoxes(res.clarifications);
        Speech.speak(spoken, state.language, state.ttsEnabled);
        showToast(res.clarifications[0].prompt, "warning");
        await refreshCurrentView();
        return;
      }

      if (res.ok) {
        updateVoiceUIState("confirmed", "Confirmed & saved");
        state.lastConfirmation = spoken;
        Speech.speak(spoken, state.language, state.ttsEnabled);
        showToast(res.message || spoken, "success");
        await refreshCurrentView();
      } else {
        updateVoiceUIState("error", res.message || "Command not recognized. Please try again.");
        Speech.speak(spoken, state.language, state.ttsEnabled);
        showToast(res.message || spoken, "warning");
      }
    } catch (err) {
      updateVoiceUIState("error", err.message);
      setTranscriptDisplays(text, err.message);
      showToast(err.message, "error");
    }
  }

  function startVoiceCapture() {
    if (Speech.isListening()) {
      Speech.stopListening();
      updateVoiceUIState("idle", "Stopped listening");
      return;
    }

    Speech.startListening({
      lang: state.language,
      onInterim: (interim) => {
        setTranscriptDisplays(interim, "Listening...");
      },
      onResult: (result) => {
        processCommandText(result, true);
      },
      onState: (mode, msg) => {
        updateVoiceUIState(mode, msg);
      },
      onError: (err) => {
        updateVoiceUIState("error", err.message);
        setTranscriptDisplays(null, err.message);
        showToast(err.message, "warning");
      },
    });
  }

  // ------------------------------------------------------------------
  // Data Loaders per Section
  // ------------------------------------------------------------------
  async function refreshCurrentView() {
    if (state.activeSection === "dashboard") await loadDashboard();
    else if (state.activeSection === "voice") await loadAttendanceSection();
    else if (state.activeSection === "workers") await loadWorkersSection();
    else if (state.activeSection === "advances") await loadAdvancesSection();
    else if (state.activeSection === "wages") await loadWagesSection();
    else if (state.activeSection === "finance") await loadFinanceSection();
    else if (state.activeSection === "insights") await loadInsightsSection();
    else if (state.activeSection === "reports") await loadReportsSection();
    else if (state.activeSection === "audit") await loadAuditSection();
    else if (state.activeSection === "profile") await loadProfileSection();
    else if (state.activeSection === "settings") await loadSettingsSection();
  }

  async function loadDashboard() {
    try {
      const data = await API.getDashboard(state.siteId, state.selectedDate);
      if (data.active_site) {
        state.siteId = data.active_site.id;
        localStorage.setItem("sitevoice_site_id", String(state.siteId));
      }
      state.latestWeeklyReport = data.weekly_overview;

      const siteLabel = data.active_site ? data.active_site.name : "Default Site";
      document.getElementById("activeSiteName").textContent = siteLabel;
      document.getElementById("mobileSiteName").textContent = siteLabel;

      const s = data.stats;
      document.getElementById("kpiTotalWorkers").textContent = s.total_workers;
      document.getElementById("kpiPresentToday").textContent = s.present_today;
      document.getElementById("kpiFullDay").textContent = s.full_day_today;
      document.getElementById("kpiHalfDay").textContent = s.half_day_today;
      document.getElementById("kpiAbsentToday").textContent = s.absent_today;
      document.getElementById("kpiTodayAdvances").textContent = s.today_advances_formatted;
      document.getElementById("kpiWeeklyWages").textContent = s.estimated_weekly_wages_formatted;
      document.getElementById("kpiPendingToday").textContent = s.unmarked_today;

      // End-of-day site summary (actuals separated from estimates)
      API.getDailySummary(state.siteId, state.selectedDate)
        .then((eod) => {
          const act = eod.actuals || {};
          const est = eod.estimates || {};
          const lblEl = document.getElementById("eodDateLabel");
          if (lblEl) lblEl.textContent = eod.date || state.selectedDate;
          const wageEl = document.getElementById("eodDailyWageLiability");
          if (wageEl) wageEl.textContent = act.daily_wage_liability_formatted || "₹0";
          const advEl = document.getElementById("eodAdvancesIssued");
          if (advEl) advEl.textContent = act.advances_issued_formatted || "₹0";
          const pendEl = document.getElementById("eodPendingPayments");
          if (pendEl) pendEl.textContent = act.pending_payments_formatted || "₹0";
          const noteEl = document.getElementById("eodEstimateNote");
          if (noteEl) noteEl.textContent = est.estimated_note ? `Estimate (unmarked only): ${est.estimated_note}` : "";
        })
        .catch(() => {});

      Charts.renderAttendanceChart(data.attendance_trend || []);
      Charts.renderWagesChart(data.weekly_overview || {});

      renderInsights((data.analytics && data.analytics.insights) || []);
      renderTimeline("recentVoiceList", data.recent_voice_commands || [], "No voice commands logged yet today.");
      renderTimeline("recentActivityList", data.recent_activity || [], "No site activity recorded yet.");
      refreshIcons();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderExtractedEntities(entities, confidence = null) {
    ["dashExtractedEntities", "voiceExtractedEntities"].forEach((id) => {
      const container = document.getElementById(id);
      if (!container) return;
      if ((!entities || !entities.length) && typeof confidence !== "number") {
        container.classList.add("hidden");
        container.innerHTML = "";
        return;
      }
      const pills = (entities || []).map((e) => {
        const detail = e.action === "attendance" ? e.status : `₹${e.amount} Advance`;
        const role = e.role ? ` (${e.role})` : "";
        return `<span class="entity-pill">${escapeHtml(e.worker)}${escapeHtml(role)} → ${escapeHtml(detail)}</span>`;
      });
      if (typeof confidence === "number") {
        pills.push(`<span class="entity-pill">Confidence: ${Math.round(confidence * 100)}%</span>`);
      }
      container.innerHTML = pills.join("");
      container.classList.remove("hidden");
    });
  }

  function renderInsights(insights) {
    const el = document.getElementById("insightsList");
    if (!el) return;
    if (!insights || !insights.length) {
      el.innerHTML = `<div class="muted-text">No workforce insights available yet.</div>`;
      return;
    }
    el.innerHTML = insights
      .map((item) => {
        const badgeClass =
          item.severity === "warning" ? "badge-orange" : item.severity === "success" ? "badge-green" : "badge-blue";
        return `
          <div class="timeline-item insight-item ${escapeHtml(item.severity)}">
            <div class="timeline-main">
              <div class="timeline-summary">${escapeHtml(item.title)}</div>
              <div class="muted-text">${escapeHtml(item.detail)}</div>
            </div>
            <span class="badge ${badgeClass}">${escapeHtml(item.category.toUpperCase())}</span>
          </div>
        `;
      })
      .join("");
  }

  function appendChatBubble(role, htmlContent) {
    const feed = document.getElementById("assistantChatFeed");
    if (!feed) return null;
    const msg = document.createElement("div");
    msg.className = `chat-msg ${role === "user" ? "user-msg" : "ai-msg"}`;
    msg.innerHTML = htmlContent;
    feed.appendChild(msg);
    feed.scrollTop = feed.scrollHeight;
    return msg;
  }

  function renderSmartAssistantReply(res) {
    const kpiHtml =
      res.kpis && res.kpis.length
        ? `<div class="chat-kpis">${res.kpis
            .map((k) => `<div class="chat-kpi-chip">${escapeHtml(k.label)}:<strong>${escapeHtml(k.value)}</strong></div>`)
            .join("")}</div>`
        : "";

    let tableHtml = "";
    if (res.table && res.table.columns && res.table.rows && res.table.rows.length) {
      const ths = res.table.columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
      const trs = res.table.rows
        .map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`)
        .join("");
      tableHtml = `<div class="table-responsive"><table class="data-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
    }

    let chartId = "";
    let chartHtml = "";
    if (res.chart && typeof Chart !== "undefined") {
      chartId = `chatChart_${Date.now()}_${Math.floor(Math.random() * 1000)}`;
      chartHtml = `<div class="chat-chart-wrap"><canvas id="${chartId}"></canvas></div>`;
    }

    const ctx = res.context || {};
    const metaParts = [
      ctx.site_name ? `Site: ${ctx.site_name}` : "",
      ctx.date_range ? `Range: ${ctx.date_range}` : "",
      ctx.source ? `Source: ${ctx.source}` : "",
      ctx.timestamp ? formatShortTime(ctx.timestamp) : "",
    ].filter(Boolean);

    const bubble = appendChatBubble(
      "ai",
      `
        <div class="transcript-tag success-tag">AI CONTRACTOR ASSISTANT</div>
        <div class="transcript-text">${escapeHtml(res.answer || "No answer available.")}</div>
        ${kpiHtml}
        ${tableHtml}
        ${chartHtml}
        <div class="chat-meta-footer">${escapeHtml(metaParts.join(" • "))}</div>
      `
    );

    if (chartId && res.chart && bubble) {
      const canvas = document.getElementById(chartId);
      if (canvas) {
        new Chart(canvas.getContext("2d"), {
          type: res.chart.type || "bar",
          data: {
            labels: res.chart.labels || [],
            datasets: (res.chart.datasets || []).map((ds) => ({
              ...ds,
              borderRadius: 5,
            })),
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
              legend: { labels: { color: "#CBD5E1", font: { size: 11 } } },
              title: {
                display: Boolean(res.chart.title),
                text: res.chart.title || "",
                color: "#E2E8F0",
              },
            },
            scales: {
              x: { ticks: { color: "#94A3B8" }, grid: { color: "rgba(148,163,184,0.08)" } },
              y: { beginAtZero: true, ticks: { color: "#94A3B8" }, grid: { color: "rgba(148,163,184,0.1)" } },
            },
          },
        });
      }
    }
  }

  async function askContractorAssistant(question) {
    const q = (question || "").trim();
    if (!q) return;
    appendChatBubble(
      "user",
      `<div class="transcript-tag">YOU</div><div class="transcript-text">${escapeHtml(q)}</div>`
    );
    const loadingBubble = appendChatBubble(
      "ai",
      `<div class="transcript-tag success-tag">AI CONTRACTOR ASSISTANT</div><div class="muted-text">Querying SQLite site records...</div>`
    );
    try {
      const res = await API.askAssistant({
        question: q,
        site_id: state.siteId,
        date: state.selectedDate,
        session_id: state.assistantSessionId,
        language: state.language,
      });
      loadingBubble?.remove();
      renderSmartAssistantReply(res);
      if (res.needs_clarification && res.clarifications?.length) {
        renderClarificationBoxes(res.clarifications);
      }
      Speech.speak(res.speech || res.answer, state.language, state.ttsEnabled);
    } catch (err) {
      loadingBubble?.remove();
      appendChatBubble(
        "ai",
        `<div class="transcript-tag">ERROR</div><div class="transcript-text">${escapeHtml(err.message)}</div>`
      );
      showToast(err.message, "error");
    }
  }

  function renderTimeline(elementId, items, emptyText) {
    const el = document.getElementById(elementId);
    if (!el) return;
    if (!items.length) {
      el.innerHTML = `<div class="muted-text">${escapeHtml(emptyText)}</div>`;
      return;
    }
    el.innerHTML = items
      .map((item) => {
        const rawHtml = item.raw_voice_text
          ? `<div class="timeline-raw">“${escapeHtml(item.raw_voice_text)}”</div>`
          : "";
        return `
          <div class="timeline-item">
            <div class="timeline-main">
              <div class="timeline-summary">${escapeHtml(item.summary)}</div>
              ${rawHtml}
            </div>
            <div class="timeline-time">${escapeHtml(formatShortTime(item.created_at))}</div>
          </div>
        `;
      })
      .join("");
  }

  // ------------------------------------------------------------------
  // Voice Attendance Section
  // ------------------------------------------------------------------
  async function loadAttendanceSection() {
    try {
      const dateInput = document.getElementById("attendanceDateInput");
      if (dateInput && !dateInput.value) dateInput.value = state.selectedDate;

      const data = await API.getAttendance(state.siteId, state.selectedDate);
      document.getElementById("attLoggedCount").textContent = data.summary.logged_count;
      document.getElementById("attPendingCount").textContent = data.summary.unmarked_count;
      document.getElementById("attDayTotalWages").textContent = data.summary.total_wages_formatted;

      const loggedEl = document.getElementById("attendanceLoggedList");
      if (!data.records.length) {
        loggedEl.innerHTML = `<div class="muted-text">No attendance marked for ${escapeHtml(data.date)} yet. Tap START SITE LOG or mark below.</div>`;
      } else {
        loggedEl.innerHTML = data.records
          .map((r) => {
            const badgeClass =
              r.status === "full_day" ? "badge-green" : r.status === "half_day" ? "badge-orange" : "badge-red";
            return `
              <div class="stack-row">
                <div>
                  <strong>${escapeHtml(r.worker_name)}</strong>
                  <span class="muted-text">• ${escapeHtml(r.job_role)}</span>
                  <div class="mt-1">
                    <span class="badge ${badgeClass}">${escapeHtml(r.status_label)}</span>
                    <span class="muted-text"> ${escapeHtml(r.wage_earned_formatted)}</span>
                  </div>
                </div>
                <div class="table-actions">
                  <button class="btn btn-outline btn-sm" data-quick-att="${r.worker_id}" data-status="full_day" data-update="true" title="Change to Full Day">Full</button>
                  <button class="btn btn-outline btn-sm" data-quick-att="${r.worker_id}" data-status="half_day" data-update="true" title="Change to Half Day">Half</button>
                  <button class="btn btn-outline btn-sm" data-del-att="${r.id}" title="Delete entry">✕</button>
                </div>
              </div>
            `;
          })
          .join("");
      }

      const pendingEl = document.getElementById("attendancePendingList");
      if (!data.unmarked_workers.length) {
        pendingEl.innerHTML = `<div class="badge badge-green">All active workers have been logged for ${escapeHtml(data.date)}!</div>`;
      } else {
        pendingEl.innerHTML = data.unmarked_workers
          .map(
            (w) => `
            <div class="stack-row">
              <div>
                <strong>${escapeHtml(w.full_name)}</strong>
                <div class="muted-text">${escapeHtml(w.job_role)} • ${escapeHtml(w.daily_wage_formatted)}/day</div>
              </div>
              <div class="table-actions">
                <button class="btn btn-success btn-sm" data-quick-att="${w.id}" data-status="full_day">Full</button>
                <button class="btn btn-warning btn-sm" data-quick-att="${w.id}" data-status="half_day">Half</button>
                <button class="btn btn-danger btn-sm" data-quick-att="${w.id}" data-status="absent">Absent</button>
              </div>
            </div>
          `
          )
          .join("");
      }

      // Bind quick attendance buttons
      document.querySelectorAll("[data-quick-att]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const workerId = Number(btn.dataset.quickAtt);
          const status = btn.dataset.status;
          const allowUpdate = btn.dataset.update === "true";
          try {
            const { status: httpStatus, data: res } = await API.recordAttendance({
              worker_id: workerId,
              status,
              attendance_date: state.selectedDate,
              source: "manual",
              allow_update: allowUpdate,
            });
            if (httpStatus === 409 && res.duplicate) {
              showToast(res.error, "warning");
              return;
            }
            showToast(
              `${res.record.worker_name}: ${res.record.status_label} (${res.record.wage_earned_formatted})`,
              "success"
            );
            await loadAttendanceSection();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      });

      document.querySelectorAll("[data-del-att]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const id = Number(btn.dataset.delAtt);
          askConfirmation("Remove Attendance", "Delete this attendance record from the database?", async () => {
            await API.deleteAttendance(id);
            showToast("Attendance record removed.", "success");
            await loadAttendanceSection();
          });
        });
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // Workers Section
  // ------------------------------------------------------------------
  async function loadWorkersSection() {
    try {
      const search = document.getElementById("workerSearchInput")?.value || "";
      const data = await API.listWorkers(state.siteId, search);
      state.workersCache = data.workers || [];

      const tbody = document.getElementById("workersTableBody");
      if (!state.workersCache.length) {
        tbody.innerHTML = `<tr><td colspan="7" class="muted-text">No workers found. Add a worker to get started.</td></tr>`;
        return;
      }

      tbody.innerHTML = state.workersCache
        .map(
          (w) => `
          <tr>
            <td><span class="badge badge-blue">${escapeHtml(w.worker_code)}</span></td>
            <td><strong>${escapeHtml(w.full_name)}</strong>${w.phone ? `<div class="muted-text">${escapeHtml(w.phone)}</div>` : ""}</td>
            <td>${escapeHtml(w.spoken_name)}</td>
            <td>${escapeHtml(w.job_role)}</td>
            <td><strong>${escapeHtml(w.daily_wage_formatted)}</strong></td>
            <td><span class="badge ${w.is_active ? "badge-green" : "badge-slate"}">${w.is_active ? "Active" : "Inactive"}</span></td>
            <td class="text-right">
              <div class="table-actions">
                <button class="btn btn-outline btn-sm" data-view-worker="${w.id}">Profile</button>
                <button class="btn btn-outline btn-sm admin-only" data-edit-worker="${w.id}">Edit</button>
                <button class="btn btn-danger btn-sm admin-only" data-del-worker="${w.id}">Delete</button>
              </div>
            </td>
          </tr>
        `
        )
        .join("");

      tbody.querySelectorAll("[data-view-worker]").forEach((btn) => {
        btn.addEventListener("click", () => openWorkerProfileModal(Number(btn.dataset.viewWorker)));
      });
      tbody.querySelectorAll("[data-edit-worker]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const w = state.workersCache.find((item) => item.id === Number(btn.dataset.editWorker));
          if (w) openWorkerModal(w);
        });
      });
      tbody.querySelectorAll("[data-del-worker]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const w = state.workersCache.find((item) => item.id === Number(btn.dataset.delWorker));
          if (!w) return;
          askConfirmation(
            "Delete Worker",
            `Delete ${w.full_name} (${w.job_role}) and all associated attendance & advance records?`,
            async () => {
              await API.deleteWorker(w.id);
              showToast(`Deleted worker ${w.full_name}.`, "success");
              await loadWorkersSection();
            }
          );
        });
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function openWorkerModal(worker = null) {
    document.getElementById("workerModalTitle").textContent = worker ? "Edit Worker" : "Add Worker";
    document.getElementById("workerEditId").value = worker ? worker.id : "";
    document.getElementById("workerFullName").value = worker ? worker.full_name : "";
    document.getElementById("workerSpokenName").value = worker ? worker.spoken_name : "";
    document.getElementById("workerRole").value = worker ? worker.job_role : "";
    document.getElementById("workerWage").value = worker ? worker.daily_wage : "";
    document.getElementById("workerPhone").value = worker ? worker.phone : "";
    document.getElementById("workerActive").value = worker ? String(worker.is_active) : "true";
    const siteSel = document.getElementById("workerSiteId");
    if (siteSel) {
      try {
        const sitesRes = await API.listSites();
        const sites = (sitesRes.sites || []).filter((s) => s.is_active || (worker && s.id === worker.site_id));
        siteSel.innerHTML = sites.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("");
        siteSel.value = String((worker && worker.site_id) || state.siteId || (sites[0] && sites[0].id) || 1);
      } catch (_err) {
        siteSel.innerHTML = `<option value="${state.siteId || 1}">Current Site</option>`;
      }
    }
    openModal("workerModal");
  }

  async function openWorkerProfileModal(workerId) {
    try {
      const res = await API.getWorkerProfile(workerId);
      const w = res.worker;
      const sum = w.history.summary;

      document.getElementById("profileModalTitle").textContent = `${w.full_name} (${w.job_role}) — ${w.worker_code}`;
      const attHtml = w.history.attendance.length
        ? w.history.attendance
            .slice(0, 10)
            .map(
              (a) => `
              <div class="stack-row">
                <span>${escapeHtml(a.attendance_date)}</span>
                <span class="badge ${a.status === "full_day" ? "badge-green" : a.status === "half_day" ? "badge-orange" : "badge-red"}">${escapeHtml(a.status.replace("_", " "))}</span>
                <strong>${escapeHtml(a.wage_earned_formatted)}</strong>
              </div>
            `
            )
            .join("")
        : `<div class="muted-text">No attendance history yet.</div>`;

      const advHtml = w.history.advances.length
        ? w.history.advances
            .slice(0, 10)
            .map(
              (ad) => `
              <div class="stack-row">
                <span>${escapeHtml(ad.advance_date)} ${ad.notes ? `• ${escapeHtml(ad.notes)}` : ""}</span>
                <strong>${escapeHtml(ad.amount_formatted)}</strong>
              </div>
            `
            )
            .join("")
        : `<div class="muted-text">No advances recorded.</div>`;

      document.getElementById("workerProfileContent").innerHTML = `
        <div class="grid-3col">
          <div class="kpi-card">
            <div class="kpi-meta"><div class="kpi-label">Daily Rate</div><div class="kpi-value">${escapeHtml(w.daily_wage_formatted)}</div></div>
          </div>
          <div class="kpi-card">
            <div class="kpi-meta"><div class="kpi-label">Total Earned</div><div class="kpi-value">${escapeHtml(sum.total_earned_formatted)}</div></div>
          </div>
          <div class="kpi-card">
            <div class="kpi-meta"><div class="kpi-label">Advances / Net</div><div class="kpi-value">${escapeHtml(sum.net_payable_formatted)}</div></div>
          </div>
        </div>
        <h4>Recent Attendance (${sum.full_days} Full, ${sum.half_days} Half, ${sum.absent_days} Absent)</h4>
        <div class="stack-list">${attHtml}</div>
        <h4>Cash Advances (${escapeHtml(sum.total_advances_formatted)})</h4>
        <div class="stack-list">${advHtml}</div>
      `;
      openModal("workerProfileModal");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // Advances Section
  // ------------------------------------------------------------------
  async function loadAdvancesSection() {
    try {
      const [advData, workerData] = await Promise.all([
        API.listAdvances(state.siteId),
        API.listWorkers(state.siteId),
      ]);
      state.workersCache = workerData.workers || [];

      document.getElementById("advTodayTotal").textContent = advData.summary.today_total_formatted;
      document.getElementById("advGrandTotal").textContent = advData.summary.total_formatted;

      const perWorkerEl = document.getElementById("advancesPerWorkerList");
      if (!advData.per_worker.length) {
        perWorkerEl.innerHTML = `<div class="muted-text">No cash advances recorded yet.</div>`;
      } else {
        perWorkerEl.innerHTML = advData.per_worker
          .map(
            (pw) => `
            <div class="stack-row">
              <div>
                <strong>${escapeHtml(pw.worker_name)}</strong>
                <div class="muted-text">${escapeHtml(pw.job_role)} • ${pw.tx_count} transaction(s)</div>
              </div>
              <span class="badge badge-orange">${escapeHtml(pw.total_formatted)}</span>
            </div>
          `
          )
          .join("");
      }

      const tbody = document.getElementById("advancesTableBody");
      if (!advData.transactions.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="muted-text">No advance transactions found.</td></tr>`;
      } else {
        tbody.innerHTML = advData.transactions
          .map(
            (t) => `
            <tr>
              <td>${escapeHtml(t.advance_date)}</td>
              <td><strong>${escapeHtml(t.worker_name)}</strong> <span class="muted-text">(${escapeHtml(t.job_role)})</span></td>
              <td><strong style="color:#FBBF24">${escapeHtml(t.amount_formatted)}</strong></td>
              <td>${escapeHtml(t.notes || t.source)}</td>
              <td class="text-right">
                <div class="table-actions">
                  <button class="btn btn-outline btn-sm admin-only" data-edit-adv="${t.id}">Edit</button>
                  <button class="btn btn-danger btn-sm admin-only" data-del-adv="${t.id}">Delete</button>
                </div>
              </td>
            </tr>
          `
          )
          .join("");

        tbody.querySelectorAll("[data-edit-adv]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const tx = advData.transactions.find((item) => item.id === Number(btn.dataset.editAdv));
            if (tx) openAdvanceModal(tx);
          });
        });

        tbody.querySelectorAll("[data-del-adv]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const tx = advData.transactions.find((item) => item.id === Number(btn.dataset.delAdv));
            if (!tx) return;
            askConfirmation(
              "Delete Advance Transaction",
              `Delete ${tx.amount_formatted} cash advance for ${tx.worker_name} on ${tx.advance_date}?`,
              async () => {
                await API.deleteAdvance(tx.id);
                showToast("Advance transaction deleted.", "success");
                await loadAdvancesSection();
              }
            );
          });
        });
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function openAdvanceModal(tx = null) {
    if (!state.workersCache.length) {
      const wData = await API.listWorkers(state.siteId);
      state.workersCache = wData.workers || [];
    }
    const select = document.getElementById("advanceWorkerId");
    select.innerHTML = state.workersCache
      .filter((w) => w.is_active)
      .map((w) => `<option value="${w.id}">${escapeHtml(w.full_name)} (${escapeHtml(w.job_role)})</option>`)
      .join("");

    document.getElementById("advanceModalTitle").textContent = tx ? "Edit Cash Advance" : "Record Cash Advance";
    document.getElementById("advanceEditId").value = tx ? tx.id : "";
    if (tx) select.value = String(tx.worker_id);
    document.getElementById("advanceAmount").value = tx ? tx.amount : "";
    document.getElementById("advanceDate").value = tx ? tx.advance_date : state.selectedDate;
    document.getElementById("advanceNotes").value = tx ? tx.notes : "";
    openModal("advanceModal");
  }

  // ------------------------------------------------------------------
  // Weekly Wages & Payout Assistant
  // ------------------------------------------------------------------
  async function loadWagesSection() {
    try {
      const report = await API.getWeeklyWages(state.siteId, state.wageStartDate, state.wageEndDate);
      state.latestWeeklyReport = report;

      document.getElementById("wageGrossTotal").textContent = report.totals.gross_earnings_formatted;
      document.getElementById("wageAdvancesTotal").textContent = report.totals.total_advances_formatted;
      document.getElementById("wageNetTotal").textContent = report.totals.net_payable_formatted;

      const tbody = document.getElementById("wagesTableBody");
      if (!report.workers.length) {
        tbody.innerHTML = `<tr><td colspan="9" class="muted-text">No active workers in this site.</td></tr>`;
        return;
      }

      tbody.innerHTML = report.workers
        .map((w) => {
          const isPaid = w.payment_status === "paid";
          return `
            <tr>
              <td><strong>${escapeHtml(w.worker_name)}</strong><div class="muted-text">${escapeHtml(w.job_role)}</div></td>
              <td>${escapeHtml(w.daily_wage_formatted)}</td>
              <td>${w.working_days}</td>
              <td>${w.full_days}F / ${w.half_days}H</td>
              <td>${escapeHtml(w.gross_earnings_formatted)}</td>
              <td style="color:#FBBF24">${escapeHtml(w.total_advances_formatted)}</td>
              <td><strong style="color:#4ADE80;font-size:1.04rem">${escapeHtml(w.net_payable_formatted)}</strong></td>
              <td>
                <button class="badge ${isPaid ? "badge-green" : "badge-orange"}" style="border:none;cursor:pointer" data-toggle-payout="${w.worker_id}" data-next-status="${isPaid ? "pending" : "paid"}">
                  ${isPaid ? "PAID" : "PENDING"}
                </button>
              </td>
              <td class="text-right">
                <div class="table-actions">
                  <button class="btn btn-outline btn-sm" data-speak-worker="${w.worker_id}" title="Speak worker payout">Speak</button>
                  <button class="btn btn-outline btn-sm" data-breakdown-worker="${w.worker_id}">Details</button>
                </div>
              </td>
            </tr>
          `;
        })
        .join("");

      tbody.querySelectorAll("[data-toggle-payout]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (state.currentUser && state.currentUser.role !== "ADMIN") {
            showToast("Only admins can change wage payment status.", "warning");
            return;
          }
          const workerId = Number(btn.dataset.togglePayout);
          const nextStatus = btn.dataset.nextStatus;
          const worker = report.workers.find((item) => item.worker_id === workerId);
          const workerLabel = worker ? `${worker.worker_name} (${worker.net_payable_formatted})` : `Worker #${workerId}`;
          askConfirmation(
            "Confirm Wage Payment Status",
            `Mark ${workerLabel} as ${nextStatus.toUpperCase()} for ${report.period_start} to ${report.period_end}?`,
            async () => {
              const res = await API.setPayoutStatus({
                worker_id: workerId,
                period_start: report.period_start,
                period_end: report.period_end,
                status: nextStatus,
              });
              if (res && (res.ok === false || res.duplicate)) {
                showToast(res.error || "Payment status update blocked.", "warning");
                return;
              }
              showToast(`${res.worker_name} marked as ${res.status.toUpperCase()}.`, "success");
              await loadWagesSection();
            }
          );
        });
      });

      tbody.querySelectorAll("[data-speak-worker]").forEach((btn) => {
        btn.addEventListener("click", () => speakPayout({ workerId: Number(btn.dataset.speakWorker) }));
      });

      tbody.querySelectorAll("[data-breakdown-worker]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const w = report.workers.find((item) => item.worker_id === Number(btn.dataset.breakdownWorker));
          if (w) openWageBreakdownModal(w, report);
        });
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function speakPayout({ workerId = null, totalOnly = false } = {}) {
    try {
      const res = await API.getPayoutSpeech(state.siteId, {
        startDate: state.wageStartDate,
        endDate: state.wageEndDate,
        workerId,
        totalOnly,
      });
      state.lastPayoutSpeech = res.speech;
      state.lastConfirmation = res.speech;
      const el = document.getElementById("payoutSpeechText");
      if (el) el.textContent = res.speech;
      setTranscriptDisplays("Read Saturday total", res.speech);
      Speech.speak(res.speech, state.language, state.ttsEnabled);
      showToast("Reading weekly payout summary.", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function openWageBreakdownModal(w, report) {
    document.getElementById("wageBreakdownTitle").textContent = `${w.worker_name} (${w.job_role}) • ${report.period_start} to ${report.period_end}`;
    const dailyHtml = w.daily_breakdown.length
      ? w.daily_breakdown
          .map(
            (d) => `
            <div class="stack-row">
              <span>${escapeHtml(d.day)} (${escapeHtml(d.date)})</span>
              <span class="badge ${d.status === "full_day" ? "badge-green" : d.status === "half_day" ? "badge-orange" : "badge-red"}">${escapeHtml(d.status.replace("_", " "))}</span>
              <strong>${escapeHtml(d.wage_earned_formatted)}</strong>
            </div>
          `
          )
          .join("")
      : `<div class="muted-text">No attendance days in selected range.</div>`;

    const advHtml = w.advance_breakdown.length
      ? w.advance_breakdown
          .map(
            (a) => `
            <div class="stack-row">
              <span>${escapeHtml(a.date)} ${a.notes ? `• ${escapeHtml(a.notes)}` : ""}</span>
              <strong style="color:#FBBF24">-${escapeHtml(a.amount_formatted)}</strong>
            </div>
          `
          )
          .join("")
      : `<div class="muted-text">No advances in selected range.</div>`;

    document.getElementById("wageBreakdownContent").innerHTML = `
      <div class="grid-3col">
        <div class="kpi-card"><div class="kpi-meta"><div class="kpi-label">Gross Earnings</div><div class="kpi-value">${escapeHtml(w.gross_earnings_formatted)}</div></div></div>
        <div class="kpi-card"><div class="kpi-meta"><div class="kpi-label">Advances</div><div class="kpi-value" style="color:#FBBF24">${escapeHtml(w.total_advances_formatted)}</div></div></div>
        <div class="kpi-card"><div class="kpi-meta"><div class="kpi-label">Net Payable</div><div class="kpi-value" style="color:#4ADE80">${escapeHtml(w.net_payable_formatted)}</div></div></div>
      </div>
      <h4>Day-by-Day Attendance</h4>
      <div class="stack-list">${dailyHtml}</div>
      <h4>Deducted Cash Advances</h4>
      <div class="stack-list">${advHtml}</div>
    `;
    openModal("wageBreakdownModal");
  }

  // ------------------------------------------------------------------
  // Phase 5: Financial Intelligence, Cash Planning, What-If & Voice Q&A
  // ------------------------------------------------------------------
  async function loadFinanceSection() {
    try {
      const startInput = document.getElementById("finStartDate");
      const endInput = document.getElementById("finEndDate");
      const startDate = startInput && startInput.value ? startInput.value : state.wageStartDate;
      const endDate = endInput && endInput.value ? endInput.value : state.wageEndDate;

      const data = await API.getFinancialDashboard(state.siteId, startDate, endDate);
      if (startInput && !startInput.value) startInput.value = data.period.start;
      if (endInput && !endInput.value) endInput.value = data.period.end;

      const s = data.summary || {};
      const wl = data.weekly_liability || {};
      const cp = data.cash_planning || {};
      const sc = data.site_comparison || {};

      document.getElementById("finTotalLabourCost").textContent = s.total_labour_cost_formatted || "₹0";
      document.getElementById("finTotalAdvances").textContent = s.total_advances_given_formatted || "₹0";
      document.getElementById("finOutstandingAdvances").textContent = s.outstanding_advances_formatted || "₹0";
      document.getElementById("finTotalPayable").textContent = s.total_wages_payable_formatted || "₹0";
      document.getElementById("finPaidWages").textContent = s.paid_wages_formatted || "₹0";
      document.getElementById("finUnpaidWages").textContent = s.unpaid_wages_formatted || "₹0";
      document.getElementById("finMonthlyCost").textContent = s.monthly_labour_cost_formatted || "₹0";
      document.getElementById("finWeeklyNet").textContent = wl.net_payable_formatted || "₹0";

      document.getElementById("finLiabilityPeriod").textContent = `Period: ${wl.period_start} to ${wl.period_end} (via main wage engine)`;
      document.getElementById("finWeekGross").textContent = wl.expected_gross_formatted || "₹0";
      document.getElementById("finWeekAdv").textContent = `-${wl.advances_deducted_formatted || "₹0"}`;
      document.getElementById("finWeekNet").textContent = wl.net_payable_formatted || "₹0";
      document.getElementById("finWeekPaid").textContent = wl.paid_amount_formatted || "₹0";
      document.getElementById("finWeekUnpaid").textContent = wl.unpaid_amount_formatted || "₹0";

      document.getElementById("finCashUpcoming").textContent = cp.actual_upcoming_obligation_formatted || "₹0";
      document.getElementById("finCashTotalUnpaid").textContent = cp.actual_total_unpaid_formatted || "₹0";
      document.getElementById("finCashOutAdv").textContent = cp.actual_outstanding_advances_formatted || "₹0";
      document.getElementById("finCashEstNext").textContent = cp.estimated_next_payout_formatted || "₹0";
      document.getElementById("finEstimateBasis").textContent = cp.estimate_basis || "";

      const tbody = document.getElementById("finSitesTableBody");
      const sites = sc.sites || [];
      if (!sites.length) {
        tbody.innerHTML = `<tr><td colspan="7" class="muted-text">No construction sites registered.</td></tr>`;
      } else {
        const highestId = sc.highest_cost_site ? sc.highest_cost_site.site_id : null;
        tbody.innerHTML = sites
          .map(
            (site) => `
              <tr>
                <td>
                  <strong>${escapeHtml(site.site_name)}</strong>
                  ${site.site_id === highestId ? `<span class="badge badge-orange">Highest Cost</span>` : ""}
                  <div class="muted-text">${escapeHtml(site.location || "")}</div>
                </td>
                <td>${site.active_workers}</td>
                <td>${escapeHtml(site.weekly_gross_formatted)}</td>
                <td>${escapeHtml(site.monthly_gross_formatted)}</td>
                <td><strong>${escapeHtml(site.total_labour_cost_formatted)}</strong></td>
                <td style="color:#4ADE80">${escapeHtml(site.paid_wages_formatted)}</td>
                <td style="color:#F87171">${escapeHtml(site.unpaid_wages_formatted)}</td>
              </tr>
            `
          )
          .join("");
      }

      Charts.renderFinanceCharts(cp, sc);
      await runWhatIfSimulation();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function runWhatIfSimulation() {
    try {
      const newRateRaw = document.getElementById("simNewRate")?.value;
      const payload = {
        site_id: state.siteId,
        additional_workers: Number(document.getElementById("simAddWorkers")?.value || 0),
        additional_worker_daily_wage: newRateRaw ? Number(newRateRaw) : null,
        wage_increase_pct: Number(document.getElementById("simWagePct")?.value || 0),
        daily_wage_delta: Number(document.getElementById("simWageDelta")?.value || 0),
        working_days: Number(document.getElementById("simDays")?.value || 6),
        attendance_rate_pct: Number(document.getElementById("simAttPct")?.value || 100),
      };
      const res = await API.simulateWhatIf(payload);
      document.getElementById("simBaseWorkers").textContent = res.baseline.worker_count;
      document.getElementById("simBaseCost").textContent = res.baseline.baseline_period_cost_formatted;
      document.getElementById("simNewWorkers").textContent = res.simulated.worker_count;
      document.getElementById("simNewCost").textContent = res.simulated.period_cost_formatted;
      const deltaPrefix = res.simulated.delta_vs_baseline > 0 ? "+" : "";
      document.getElementById("simDeltaCost").textContent = `${deltaPrefix}${res.simulated.delta_vs_baseline_formatted}`;
      document.getElementById("simMonthProj").textContent = res.simulated.four_week_projection_formatted;
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function askFinanceAssistant(question) {
    const answerEl = document.getElementById("finAnswerText");
    if (answerEl) answerEl.textContent = "Checking SQLite financial records...";
    try {
      const res = await API.askAssistant({
        question,
        site_id: state.siteId,
        language: state.language,
        session_id: state.assistantSessionId,
      });
      const text = res.answer || res.speech || "No financial answer available.";
      if (answerEl) answerEl.textContent = text;
      Speech.speak(res.speech || text, state.language, state.ttsEnabled);
    } catch (err) {
      if (answerEl) answerEl.textContent = err.message;
      showToast(err.message, "error");
    }
  }

  // ------------------------------------------------------------------
  // Phase 4: AI Insights & Explainable Anomaly Review
  // ------------------------------------------------------------------
  async function loadInsightsSection() {
    try {
      const data = await API.getAnomalies(state.siteId, 30);
      state.latestAnomalies = data;

      const sev = (data.summary && data.summary.severity_counts) || {};
      document.getElementById("anomCriticalCount").textContent = sev.critical || 0;
      document.getElementById("anomHighCount").textContent = sev.high || 0;
      document.getElementById("anomMediumCount").textContent = sev.medium || 0;
      document.getElementById("anomInfoCount").textContent = sev.informational || 0;

      const ml = data.ml_model || {};
      const mlBadge = document.getElementById("mlStatusBadge");
      const mlNote = document.getElementById("mlStatusNote");
      if (mlBadge) {
        mlBadge.textContent = ml.enabled ? "Isolation Forest Active" : "Rule & Statistical Mode";
        mlBadge.className = `badge ${ml.enabled ? "badge-green" : "badge-blue"}`;
      }
      if (mlNote) mlNote.textContent = ml.note || "";

      const baseBox = document.getElementById("baselineNotesBox");
      if (baseBox) {
        const notes = [];
        const attB = (data.baselines && data.baselines.attendance) || {};
        const advB = (data.baselines && data.baselines.advances) || {};
        Object.entries(attB).forEach(([name, note]) => {
          notes.push(`<span class="entity-pill">${escapeHtml(name)} (Att): ${escapeHtml(note)}</span>`);
        });
        Object.entries(advB).forEach(([name, note]) => {
          notes.push(`<span class="entity-pill">${escapeHtml(name)} (Adv): ${escapeHtml(note)}</span>`);
        });
        baseBox.innerHTML = notes.join("");
      }

      renderAnomalyAlerts();
      Charts.renderAnomalyCharts(data.visual_analytics || {});
      refreshIcons();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderAnomalyAlerts() {
    const container = document.getElementById("aiAlertsContainer");
    if (!container) return;
    const data = state.latestAnomalies;
    const statusFilter = document.getElementById("anomalyStatusFilter")?.value || "all";
    const catFilter = document.getElementById("anomalyCategoryFilter")?.value || "all";

    const alerts = ((data && data.alerts) || []).filter((a) => {
      const okStatus = statusFilter === "all" || a.review.status === statusFilter;
      const okCat = catFilter === "all" || a.category === catFilter;
      return okStatus && okCat;
    });

    if (!alerts.length) {
      container.innerHTML = `<div class="badge badge-green">No matching anomalies detected for the selected filter.</div>`;
      return;
    }

    container.innerHTML = alerts
      .map((a) => {
        const sevClass = a.severity === "critical" ? "badge-red" : a.severity === "high" ? "badge-orange" : a.severity === "medium" ? "badge-blue" : "badge-slate";
        const revStatus = a.review.status || "open";
        const revBadge = revStatus === "reviewed" ? "badge-green" : revStatus === "dismissed" ? "badge-slate" : "badge-orange";
        const xai = a.explanation || {};
        const srcBtns = (a.source_records || [])
          .slice(0, 2)
          .map(
            (sr) => `<button type="button" class="btn btn-outline btn-sm" data-view-source-table="${escapeHtml(sr.table)}" data-view-source-id="${sr.id}">View Record #${sr.id}</button>`
          )
          .join("");

        return `
          <div class="anomaly-card ${escapeHtml(a.severity)} ${revStatus === "dismissed" ? "dismissed" : ""}">
            <div class="anomaly-top">
              <div>
                <strong style="font-size:1.05rem">${escapeHtml(a.title)}</strong>
                <div class="muted-text">Detected: ${escapeHtml(a.detection_date)} • Method: ${escapeHtml(a.detection_method.replace(/_/g, " "))}</div>
              </div>
              <div class="anomaly-badges">
                <span class="badge ${sevClass}">${escapeHtml(a.severity.toUpperCase())}</span>
                <span class="badge badge-blue">${escapeHtml(a.category.toUpperCase())}</span>
                <span class="badge ${revBadge}">${escapeHtml(revStatus.toUpperCase())}</span>
              </div>
            </div>

            <div class="xai-grid">
              <div class="xai-row"><strong>1. What happened:</strong>${escapeHtml(xai.what_happened)}</div>
              <div class="xai-row"><strong>2. Affected worker:</strong>${escapeHtml(xai.affected_worker)}</div>
              <div class="xai-row"><strong>3. Why flagged:</strong>${escapeHtml(xai.why_flagged)}</div>
              <div class="xai-row"><strong>4. Supporting data:</strong>${escapeHtml(xai.supporting_data)}</div>
              <div class="xai-row"><strong>5. Recommended check:</strong>${escapeHtml(xai.recommended_action)}</div>
            </div>

            <div class="anomaly-review-bar">
              <input type="text" class="input-md" data-note-for="${escapeHtml(a.alert_key)}" value="${escapeHtml(a.review.notes || "")}" placeholder="Add contractor review note (optional)..." aria-label="Review note" />
              <button type="button" class="btn btn-success btn-sm" data-review-key="${escapeHtml(a.alert_key)}" data-review-status="reviewed" data-worker-id="${a.worker_id || ""}" data-cat="${escapeHtml(a.category)}" data-sev="${escapeHtml(a.severity)}">Mark Reviewed</button>
              <button type="button" class="btn btn-outline btn-sm" data-review-key="${escapeHtml(a.alert_key)}" data-review-status="dismissed" data-worker-id="${a.worker_id || ""}" data-cat="${escapeHtml(a.category)}" data-sev="${escapeHtml(a.severity)}">Dismiss False Positive</button>
              ${revStatus !== "open" ? `<button type="button" class="btn btn-outline btn-sm" data-review-key="${escapeHtml(a.alert_key)}" data-review-status="open" data-worker-id="${a.worker_id || ""}" data-cat="${escapeHtml(a.category)}" data-sev="${escapeHtml(a.severity)}">Re-open</button>` : ""}
              ${srcBtns}
            </div>
          </div>
        `;
      })
      .join("");

    container.querySelectorAll("[data-review-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.dataset.reviewKey;
        const status = btn.dataset.reviewStatus;
        const noteInput = container.querySelector(`[data-note-for="${CSS.escape(key)}"]`);
        const notes = noteInput ? noteInput.value.trim() : "";
        try {
          await API.reviewAnomaly({
            alert_key: key,
            review_status: status,
            review_notes: notes,
            site_id: state.siteId,
            worker_id: btn.dataset.workerId ? Number(btn.dataset.workerId) : null,
            category: btn.dataset.cat,
            severity: btn.dataset.sev,
          });
          showToast(`Alert marked as ${status.toUpperCase()}.`, "success");
          await loadInsightsSection();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    container.querySelectorAll("[data-view-source-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await API.getAnomalySource(
            btn.dataset.viewSourceTable,
            Number(btn.dataset.viewSourceId),
            state.siteId
          );
          const rec = res.record;
          document.getElementById("sourceRecordTitle").textContent = `Original ${rec.table} Record #${rec.id}`;
          document.getElementById("sourceRecordBody").innerHTML = `
            <div class="stack-list">
              <div class="stack-row"><span>Worker</span><strong>${escapeHtml(rec.worker_name)} (${escapeHtml(rec.job_role)})</strong></div>
              <div class="stack-row"><span>Date</span><strong>${escapeHtml(rec.date)}</strong></div>
              <div class="stack-row"><span>Type / Status</span><strong>${escapeHtml(rec.status)}</strong></div>
              <div class="stack-row"><span>Amount / Wage</span><strong>${escapeHtml(rec.amount_formatted)}</strong></div>
              <div class="stack-row"><span>Source</span><strong>${escapeHtml(rec.source)}</strong></div>
              ${rec.raw_command ? `<div class="stack-row"><span>Raw Command</span><strong>${escapeHtml(rec.raw_command)}</strong></div>` : ""}
              ${rec.notes ? `<div class="stack-row"><span>Notes</span><strong>${escapeHtml(rec.notes)}</strong></div>` : ""}
            </div>
          `;
          openModal("sourceRecordModal");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  // ------------------------------------------------------------------
  // Reports Section
  // ------------------------------------------------------------------
  async function loadReportsSection() {
    try {
      const report = await API.getWeeklyWages(state.siteId, state.wageStartDate, state.wageEndDate);
      state.latestWeeklyReport = report;
      const workerSel = document.getElementById("reportWorkerSelect");
      if (workerSel) {
        const prev = workerSel.value;
        const wRows = report.workers || [];
        workerSel.innerHTML =
          `<option value="">Select Worker (History)</option>` +
          wRows.map((w) => `<option value="${w.worker_id}">${escapeHtml(w.worker_name)} (${escapeHtml(w.job_role)})</option>`).join("");
        if (prev) workerSel.value = prev;
      }
      const monthEl = document.getElementById("reportMonthFilter");
      if (monthEl && !monthEl.value) {
        monthEl.value = new Date().toISOString().slice(0, 7);
      }
      document.getElementById("reportMetaInfo").textContent =
        `Site: ${report.site.name} (${report.site.location || "India"}) • Period: ${report.period_start} to ${report.period_end}`;
      document.getElementById("reportNetTotal").textContent = report.totals.net_payable_formatted;

      const tbody = document.getElementById("reportTableBody");
      tbody.innerHTML = report.workers
        .map(
          (w) => `
          <tr>
            <td>${escapeHtml(w.worker_code)}</td>
            <td><strong>${escapeHtml(w.worker_name)}</strong></td>
            <td>${escapeHtml(w.job_role)}</td>
            <td>${escapeHtml(w.daily_wage_formatted)}</td>
            <td>${w.full_days}</td>
            <td>${w.half_days}</td>
            <td>${escapeHtml(w.gross_earnings_formatted)}</td>
            <td>${escapeHtml(w.total_advances_formatted)}</td>
            <td><strong>${escapeHtml(w.net_payable_formatted)}</strong></td>
            <td>${escapeHtml(w.payment_status.toUpperCase())}</td>
          </tr>
        `
        )
        .join("");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function loadCurrentUser() {
    try {
      const res = await API.getAuthMe();
      const user = res.user;
      state.currentUser = user;
      document.body.classList.toggle("role-supervisor", user.role !== "ADMIN");

      const uEl = document.getElementById("topbarUsername");
      const rEl = document.getElementById("topbarRoleBadge");
      if (uEl) uEl.textContent = user.full_name || user.username;
      if (rEl) {
        rEl.textContent = user.role;
        rEl.className = `badge ${user.role === "ADMIN" ? "badge-blue" : "badge-orange"}`;
      }

      if (user.role !== "ADMIN" && Array.isArray(user.assigned_site_ids) && user.assigned_site_ids.length) {
        if (!user.assigned_site_ids.includes(state.siteId)) {
          state.siteId = user.assigned_site_ids[0];
          localStorage.setItem("sitevoice_site_id", String(state.siteId));
        }
      }
    } catch (_err) {
      window.location.href = "/login";
    }
  }

  // ------------------------------------------------------------------
  // Audit History & User Profile Sections
  // ------------------------------------------------------------------
  function auditActionBadgeClass(action) {
    const a = String(action || "").toUpperCase();
    if (["CREATE", "ACTIVATE", "LOGIN"].includes(a)) return "badge-green";
    if (["UPDATE", "CALCULATE", "ASSIGN"].includes(a)) return "badge-orange";
    if (["DELETE", "DEACTIVATE", "LOGOUT"].includes(a)) return "badge-red";
    return "badge-blue";
  }

  function openAuditDetailsModal(logId) {
    const entry = (state.auditLogsCache || []).find((item) => Number(item.id) === Number(logId));
    const body = document.getElementById("auditDetailsBody");
    if (!entry || !body) return;
    const prevJson = entry.previous_values ? JSON.stringify(entry.previous_values, null, 2) : "None (new event)";
    const nextJson = entry.updated_values ? JSON.stringify(entry.updated_values, null, 2) : "None";
    body.innerHTML = `
      <div class="stack-list" style="margin-bottom: 14px;">
        <div class="stack-row"><span>Audit ID</span><strong>#${escapeHtml(entry.id)}</strong></div>
        <div class="stack-row"><span>Timestamp (UTC)</span><strong>${escapeHtml(entry.created_at)}</strong></div>
        <div class="stack-row"><span>User</span><strong>${escapeHtml(entry.username || "system")}</strong></div>
        <div class="stack-row"><span>Role</span><span class="badge ${entry.user_role === "ADMIN" ? "badge-blue" : "badge-orange"}">${escapeHtml(entry.user_role || "SYSTEM")}</span></div>
        <div class="stack-row"><span>Action</span><span class="badge ${auditActionBadgeClass(entry.action)}">${escapeHtml(entry.action)}</span></div>
        <div class="stack-row"><span>Record Type</span><strong>${escapeHtml(entry.record_type)}</strong></div>
        <div class="stack-row"><span>Record ID</span><strong>${entry.record_id != null ? escapeHtml(entry.record_id) : "—"}</strong></div>
        <div class="stack-row"><span>Site</span><strong>${escapeHtml(entry.site_name || (entry.site_id != null ? `Site #${entry.site_id}` : "Global / Account"))}</strong></div>
        <div class="stack-row"><span>Source</span><span class="badge badge-blue">${escapeHtml(entry.source || "manual")}</span></div>
      </div>
      ${entry.summary ? `<div style="margin-bottom: 12px;"><strong>Summary:</strong> <span class="muted-text">${escapeHtml(entry.summary)}</span></div>` : ""}
      <div class="grid-2col" style="gap: 12px;">
        <div>
          <div style="font-weight: 600; margin-bottom: 6px;">Previous Values</div>
          <pre style="background: rgba(15, 23, 42, 0.75); border: 1px solid var(--border); border-radius: 8px; padding: 10px; overflow-x: auto; font-size: 0.82rem; white-space: pre-wrap;">${escapeHtml(prevJson)}</pre>
        </div>
        <div>
          <div style="font-weight: 600; margin-bottom: 6px;">Updated Values</div>
          <pre style="background: rgba(15, 23, 42, 0.75); border: 1px solid var(--border); border-radius: 8px; padding: 10px; overflow-x: auto; font-size: 0.82rem; white-space: pre-wrap;">${escapeHtml(nextJson)}</pre>
        </div>
      </div>
    `;
    openModal("auditDetailsModal");
  }

  async function populateAuditDropdowns() {
    const siteSel = document.getElementById("auditSiteFilter");
    if (siteSel && siteSel.options.length <= 1) {
      try {
        const sitesRes = await API.listSites();
        const sites = sitesRes.sites || [];
        const current = siteSel.value;
        siteSel.innerHTML =
          `<option value="">All Accessible Sites</option>` +
          sites
            .map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
            .join("");
        if (current) siteSel.value = current;
      } catch (_err) {
        // Ignore site list fetch errors cleanly
      }
    }
  }

  async function loadAuditSection() {
    try {
      await populateAuditDropdowns();
      const search = document.getElementById("auditSearchInput")?.value.trim() || "";
      const startDate = document.getElementById("auditStartDateFilter")?.value || "";
      const endDate = document.getElementById("auditEndDateFilter")?.value || "";
      const user = document.getElementById("auditUserFilter")?.value || "";
      const action = document.getElementById("auditActionFilter")?.value || "";
      const recordType = document.getElementById("auditRecordTypeFilter")?.value || "";
      const siteIdVal = document.getElementById("auditSiteFilter")?.value || "";
      const scopedSiteId =
        siteIdVal || (state.currentUser && state.currentUser.role !== "ADMIN" ? state.siteId : "");

      const res = await API.getAuditLogs({
        siteId: scopedSiteId,
        startDate,
        endDate,
        user,
        action,
        recordType,
        search,
        limit: 200,
      });

      const stats = res.stats || {};
      const setText = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = String(val ?? 0);
      };
      setText("auditTotalActions", stats.total_actions);
      setText("auditAttCreated", stats.attendance_created);
      setText("auditAttEdited", stats.attendance_edited);
      setText("auditAttDeleted", stats.attendance_deleted);
      setText("auditAdvModified", stats.advance_modified);
      setText("auditWageChanges", stats.wage_payout_changes);

      const userSel = document.getElementById("auditUserFilter");
      if (userSel && res.filters && Array.isArray(res.filters.users)) {
        const selectedUser = userSel.value;
        userSel.innerHTML =
          `<option value="">All Users</option>` +
          res.filters.users
            .map((u) => `<option value="${escapeHtml(u)}">${escapeHtml(u)}</option>`)
            .join("");
        if (selectedUser) userSel.value = selectedUser;
      }

      const rows = res.audit_logs || [];
      state.auditLogsCache = rows;
      const tbody = document.getElementById("auditTableBody");
      if (!tbody) return;
      if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="7" class="muted-text">No audit entries match these filters.</td></tr>`;
        return;
      }
      tbody.innerHTML = rows
        .map((r) => {
          const siteLabel = r.site_name || (r.site_id != null ? `Site #${r.site_id}` : "Global / Account");
          return `
            <tr>
              <td><span class="muted-text">${escapeHtml(r.created_at)}</span></td>
              <td><strong>${escapeHtml(r.username || "system")}</strong></td>
              <td><span class="badge ${r.user_role === "ADMIN" ? "badge-blue" : "badge-orange"}">${escapeHtml(r.user_role || "SYSTEM")}</span></td>
              <td><span class="badge ${auditActionBadgeClass(r.action)}">${escapeHtml(r.action)}</span></td>
              <td>${escapeHtml(r.record_type)}</td>
              <td>${escapeHtml(siteLabel)}</td>
              <td>
                <button type="button" class="btn btn-outline btn-sm" data-view-audit-id="${r.id}">View Details</button>
              </td>
            </tr>
          `;
        })
        .join("");
      tbody.querySelectorAll("[data-view-audit-id]").forEach((btn) => {
        btn.addEventListener("click", () => openAuditDetailsModal(btn.dataset.viewAuditId));
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function loadProfileSection() {
    const res = await API.getAuthMe().catch(() => null);
    const user = (res && res.user) || state.currentUser;
    if (!user) return;
    state.currentUser = user;
    document.getElementById("profileUsername").textContent = user.username || "—";
    document.getElementById("profileFullName").textContent = user.full_name || "—";
    document.getElementById("profileEmail").textContent = user.email || "—";
    document.getElementById("profileRoleText").textContent = user.role;
    const roleBadge = document.getElementById("profileRoleBadge");
    if (roleBadge) {
      roleBadge.textContent = user.role;
      roleBadge.className = `badge ${user.role === "ADMIN" ? "badge-blue" : "badge-orange"}`;
    }
    const listEl = document.getElementById("profileSitesList");
    if (listEl) {
      if (user.role === "ADMIN") {
        const sitesRes = await API.listSites().catch(() => ({ sites: [] }));
        const sites = sitesRes.sites || [];
        listEl.innerHTML = sites.length
          ? sites
              .map(
                (s) =>
                  `<div class="stack-row"><span><strong>${escapeHtml(s.name)}</strong> (${escapeHtml(s.location || "India")})</span><span class="badge ${s.is_active ? "badge-green" : "badge-red"}">${s.is_active ? "Active" : "Inactive"}</span></div>`
              )
              .join("")
          : `<div class="muted-text">All sites accessible (Admin).</div>`;
      } else {
        const assigned = user.assigned_sites || [];
        listEl.innerHTML = assigned.length
          ? assigned
              .map(
                (s) =>
                  `<div class="stack-row"><span><strong>${escapeHtml(s.name)}</strong> (${escapeHtml(s.location || "India")})</span><span class="badge ${s.is_active ? "badge-green" : "badge-red"}">${s.is_active ? "Assigned" : "Inactive"}</span></div>`
              )
              .join("")
          : `<div class="muted-text">No construction sites assigned yet. Contact your admin.</div>`;
      }
    }
  }

  function exportReportCsv(reportType = "weekly_wages") {
    const format = document.getElementById("reportExportFormat")?.value || "csv";
    const workerId = document.getElementById("reportWorkerSelect")?.value || "";
    const month = document.getElementById("reportMonthFilter")?.value || "";
    if (reportType === "worker_history" && !workerId) {
      showToast("Please select a worker first to export their individual history.", "error");
      return;
    }
    const url = API.getExportUrl(reportType, {
      siteId: state.siteId,
      dateStr: state.selectedDate,
      startDate: state.wageStartDate,
      endDate: state.wageEndDate,
      format,
      workerId,
      month,
    });
    window.location.href = url;
    showToast(`Exporting ${reportType.replace(/_/g, " ")} (${format.toUpperCase()}) from SQLite...`, "success");
  }

  // ------------------------------------------------------------------
  // Settings Section (Sites, Users, Voice)
  // ------------------------------------------------------------------
  async function loadSettingsSection() {
    try {
      const siteSearch = document.getElementById("siteSearchInput")?.value.trim() || "";
      const siteStatus = document.getElementById("siteStatusFilter")?.value || "";
      const [allSitesRes, filteredSitesRes] = await Promise.all([
        API.listSites(),
        siteSearch || siteStatus ? API.listSites({ search: siteSearch, status: siteStatus }) : Promise.resolve(null),
      ]);
      const sites = allSitesRes.sites || [];
      const tableSites = (filteredSitesRes && filteredSitesRes.sites) || sites;
      const select = document.getElementById("siteSelect");
      if (select) {
        select.innerHTML = sites
          .filter((s) => s.is_active || s.id === state.siteId)
          .map((s) => `<option value="${s.id}">${escapeHtml(s.name)} ${s.location ? `(${escapeHtml(s.location)})` : ""}</option>`)
          .join("");
        if (state.siteId) select.value = String(state.siteId);
      }

      if (state.currentUser && state.currentUser.role === "ADMIN") {
        const usersRes = await API.listUsers().catch(() => ({ users: [] }));
        const users = usersRes.users || [];
        const supervisors = users.filter((u) => u.role === "SUPERVISOR" && u.is_active);

        const newUserSiteSel = document.getElementById("newUserSiteSelect");
        if (newUserSiteSel) {
          newUserSiteSel.innerHTML =
            `<option value="">Assign Site (optional)</option>` +
            sites.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("");
        }

        const sitesTbody = document.getElementById("sitesMgmtTableBody");
        if (sitesTbody) {
          sitesTbody.innerHTML = tableSites.length
            ? tableSites
                .map((s) => {
                  const assignedIds = (s.assigned_users || []).filter((u) => u.role === "SUPERVISOR").map((u) => u.id);
                  const supOpts =
                    `<option value="">No supervisor assigned</option>` +
                    supervisors
                      .map(
                        (sup) =>
                          `<option value="${sup.id}" ${assignedIds.includes(sup.id) ? "selected" : ""}>${escapeHtml(sup.full_name)} (${escapeHtml(sup.username)})</option>`
                      )
                      .join("");
                  const statsLabel = `${s.active_workers ?? 0} workers • ${s.today_present ?? 0} present • ${s.today_wage_liability_formatted || "₹0"}`;
                  return `
                    <tr>
                      <td><strong>${escapeHtml(s.name)}</strong></td>
                      <td>${escapeHtml(s.location || "—")}</td>
                      <td><span class="muted-text">${escapeHtml(statsLabel)}</span></td>
                      <td><span class="badge ${s.is_active ? "badge-green" : "badge-red"}">${s.is_active ? "ACTIVE" : "INACTIVE"}</span></td>
                      <td>
                        <div class="table-actions">
                          <select class="input-sm" data-site-sup-select="${s.id}">${supOpts}</select>
                          <button type="button" class="btn btn-outline btn-sm" data-assign-site="${s.id}">Assign</button>
                        </div>
                      </td>
                      <td class="text-right">
                        <div class="table-actions">
                          <button type="button" class="btn btn-outline btn-sm" data-edit-site="${s.id}" data-site-name="${escapeHtml(s.name)}" data-site-loc="${escapeHtml(s.location || "")}">Edit</button>
                          <button type="button" class="btn btn-outline btn-sm" data-toggle-site="${s.id}" data-next-active="${s.is_active ? "false" : "true"}">${s.is_active ? "Deactivate" : "Activate"}</button>
                        </div>
                      </td>
                    </tr>
                  `;
                })
                .join("")
            : `<tr><td colspan="6" class="muted-text">No construction sites match this filter.</td></tr>`;

          sitesTbody.querySelectorAll("[data-assign-site]").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const sid = Number(btn.dataset.assignSite);
              const sel = sitesTbody.querySelector(`[data-site-sup-select="${sid}"]`);
              const uid = sel && sel.value ? Number(sel.value) : null;
              try {
                await API.assignSiteUsers(sid, { user_ids: uid ? [uid] : [] });
                showToast("Updated supervisor assignment.", "success");
                await loadSettingsSection();
              } catch (err) {
                showToast(err.message, "error");
              }
            });
          });

          sitesTbody.querySelectorAll("[data-toggle-site]").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const sid = Number(btn.dataset.toggleSite);
              const isActive = btn.dataset.nextActive === "true";
              try {
                await API.updateSite(sid, { is_active: isActive });
                showToast(`Site ${isActive ? "activated" : "deactivated"}.`, "success");
                await loadSettingsSection();
              } catch (err) {
                showToast(err.message, "error");
              }
            });
          });

          sitesTbody.querySelectorAll("[data-edit-site]").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const sid = Number(btn.dataset.editSite);
              const newName = window.prompt("Site Name:", btn.dataset.siteName || "");
              if (newName === null || !newName.trim()) return;
              const newLoc = window.prompt("Site Location:", btn.dataset.siteLoc || "");
              if (newLoc === null) return;
              try {
                await API.updateSite(sid, { name: newName.trim(), location: newLoc.trim() });
                showToast("Site details updated.", "success");
                await loadSettingsSection();
              } catch (err) {
                showToast(err.message, "error");
              }
            });
          });
        }

        const usersTbody = document.getElementById("usersMgmtTableBody");
        if (usersTbody) {
          usersTbody.innerHTML = users
            .map((u) => {
              const siteNames = u.role === "ADMIN" ? "All Sites" : (u.assigned_sites || []).map((s) => s.name).join(", ") || "None";
              const isSelf = state.currentUser && u.id === state.currentUser.id;
              return `
                <tr>
                  <td><strong>${escapeHtml(u.username)}</strong></td>
                  <td>${escapeHtml(u.full_name)}</td>
                  <td><span class="badge ${u.role === "ADMIN" ? "badge-blue" : "badge-orange"}">${escapeHtml(u.role)}</span></td>
                  <td>${escapeHtml(siteNames)}</td>
                  <td><span class="badge ${u.is_active ? "badge-green" : "badge-red"}">${u.is_active ? "ACTIVE" : "INACTIVE"}</span></td>
                  <td class="text-right">
                    ${isSelf ? `<span class="muted-text">Current User</span>` : `<button type="button" class="btn btn-outline btn-sm" data-toggle-user="${u.id}" data-next-active="${u.is_active ? "false" : "true"}">${u.is_active ? "Deactivate" : "Activate"}</button>`}
                  </td>
                </tr>
              `;
            })
            .join("");

          usersTbody.querySelectorAll("[data-toggle-user]").forEach((btn) => {
            btn.addEventListener("click", async () => {
              const uid = Number(btn.dataset.toggleUser);
              const isActive = btn.dataset.nextActive === "true";
              try {
                await API.updateUser(uid, { is_active: isActive });
                showToast(`User ${isActive ? "activated" : "deactivated"}.`, "success");
                await loadSettingsSection();
              } catch (err) {
                showToast(err.message, "error");
              }
            });
          });
        }
      }
    } catch (err) {
      showToast(err.message, "error");
    }

    const caps = Speech.getCapabilities();
    document.getElementById("voiceDiagnosticsBox").innerHTML = `
      <div><strong>Speech Recognition (Web Speech API):</strong> ${caps.recognitionSupported ? "✅ Supported" : "⚠️ Unavailable — Text fallback active"}</div>
      <div><strong>Spoken Feedback (SpeechSynthesis):</strong> ${caps.synthesisSupported ? "✅ Supported" : "⚠️ Unavailable in this browser"}</div>
      <div><strong>Origin Context:</strong> ${caps.secureOrigin ? "✅ Secure context (mic allowed)" : "⚠️ Non-HTTPS origin may block microphone"}</div>
    `;
  }

  function updateVoiceCapabilityBadge() {
    const caps = Speech.getCapabilities();
    const mini = document.getElementById("sidebarVoiceStatus");
    if (mini) {
      mini.textContent = caps.recognitionSupported
        ? `Voice Ready (${state.language})`
        : "Text Fallback Mode (Speech API N/A)";
    }
  }

  // ------------------------------------------------------------------
  // Event Wiring
  // ------------------------------------------------------------------
  function initEventListeners() {
    // Navigation buttons
    document.querySelectorAll("[data-section]").forEach((btn) => {
      btn.addEventListener("click", () => navigateTo(btn.dataset.section));
    });
    document.querySelectorAll("[data-goto]").forEach((btn) => {
      btn.addEventListener("click", () => navigateTo(btn.dataset.goto));
    });

    // Mic buttons
    document.getElementById("dashMicBtn")?.addEventListener("click", startVoiceCapture);
    document.getElementById("voicePageMicBtn")?.addEventListener("click", startVoiceCapture);
    document.getElementById("sidebarStartLogBtn")?.addEventListener("click", () => {
      navigateTo("voice");
      startVoiceCapture();
    });

    // Quick demo chips
    document.querySelectorAll(".chip-btn[data-command]").forEach((chip) => {
      chip.addEventListener("click", () => processCommandText(chip.dataset.command, false));
    });

    // Text fallback command forms
    document.getElementById("dashCommandForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = document.getElementById("dashCommandInput");
      const val = input.value.trim();
      if (!val) return;
      input.value = "";
      processCommandText(val, false);
    });

    document.getElementById("voicePageCommandForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = document.getElementById("voicePageCommandInput");
      const val = input.value.trim();
      if (!val) return;
      input.value = "";
      processCommandText(val, false);
    });

    // Preview confirm/discard (both Dashboard and Voice Attendance)
    const confirmPendingPreview = () => {
      const cmd = state.pendingPreviewCommand;
      hidePreviewBoxes();
      if (cmd) {
        executeConfirmedCommand(cmd, null, true);
      }
    };
    const discardPendingPreview = () => {
      hidePreviewBoxes();
      updateVoiceUIState("idle", "Command discarded");
      setTranscriptDisplays(null, "Command discarded.");
    };
    document.getElementById("dashPreviewConfirmBtn")?.addEventListener("click", confirmPendingPreview);
    document.getElementById("dashPreviewCancelBtn")?.addEventListener("click", discardPendingPreview);
    document.getElementById("voicePreviewConfirmBtn")?.addEventListener("click", confirmPendingPreview);
    document.getElementById("voicePreviewCancelBtn")?.addEventListener("click", discardPendingPreview);

    // Undo / Repeat / Summary buttons
    const handleUndo = () => processCommandText("Cancel last entry", false);
    const handleRepeat = () => {
      if (state.lastConfirmation) {
        Speech.speak(state.lastConfirmation, state.language, state.ttsEnabled);
        setTranscriptDisplays(null, state.lastConfirmation);
      } else {
        showToast("No confirmation to repeat yet.", "info");
      }
    };
    const handleSummary = () => processCommandText("Read attendance summary", false);

    document.getElementById("topbarUndoBtn")?.addEventListener("click", handleUndo);
    document.getElementById("dashUndoBtn")?.addEventListener("click", handleUndo);
    document.getElementById("voiceUndoBtn")?.addEventListener("click", handleUndo);
    document.getElementById("dashRepeatBtn")?.addEventListener("click", handleRepeat);
    document.getElementById("voiceRepeatBtn")?.addEventListener("click", handleRepeat);
    document.getElementById("dashSummaryBtn")?.addEventListener("click", handleSummary);
    document.getElementById("voiceReadSummaryBtn")?.addEventListener("click", handleSummary);

    // Quick Dashboard action buttons
    document.getElementById("quickAddWorkerBtn")?.addEventListener("click", () => openWorkerModal(null));
    document.getElementById("quickAddAdvanceBtn")?.addEventListener("click", () => openAdvanceModal(null));
    document.getElementById("quickReadPayoutBtn")?.addEventListener("click", () => speakPayout({}));

    // Language selectors synced — update actual speech recognition language immediately
    const syncLanguage = (lang) => {
      if (Speech.isListening()) {
        Speech.stopListening();
      }
      state.language = lang;
      localStorage.setItem("sitevoice_lang", lang);
      document.getElementById("globalLangSelect").value = lang;
      document.getElementById("settingsLangSelect").value = lang;
      updateVoiceCapabilityBadge();
      updateVoiceUIState("idle", `Language set to ${lang}`);
    };
    document.getElementById("globalLangSelect").value = state.language;
    document.getElementById("settingsLangSelect").value = state.language;
    document.getElementById("globalLangSelect")?.addEventListener("change", (e) => syncLanguage(e.target.value));
    document.getElementById("settingsLangSelect")?.addEventListener("change", (e) => syncLanguage(e.target.value));

    const ttsToggle = document.getElementById("ttsEnabledToggle");
    if (ttsToggle) {
      ttsToggle.checked = state.ttsEnabled;
      ttsToggle.addEventListener("change", (e) => {
        state.ttsEnabled = e.target.checked;
        localStorage.setItem("sitevoice_tts", String(state.ttsEnabled));
      });
    }

    // Attendance date picker
    const attDateInput = document.getElementById("attendanceDateInput");
    if (attDateInput) {
      attDateInput.value = state.selectedDate;
      attDateInput.addEventListener("change", (e) => {
        state.selectedDate = e.target.value || new Date().toISOString().slice(0, 10);
        loadAttendanceSection();
      });
    }

    // Workers search & modal
    document.getElementById("workerSearchInput")?.addEventListener("input", () => loadWorkersSection());
    document.getElementById("addWorkerBtn")?.addEventListener("click", () => openWorkerModal(null));
    document.getElementById("workerForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = document.getElementById("workerEditId").value;
      const payload = {
        site_id: Number(document.getElementById("workerSiteId")?.value || state.siteId || 1),
        full_name: document.getElementById("workerFullName").value.trim(),
        spoken_name: document.getElementById("workerSpokenName").value.trim(),
        job_role: document.getElementById("workerRole").value.trim(),
        daily_wage: Number(document.getElementById("workerWage").value),
        phone: document.getElementById("workerPhone").value.trim(),
        is_active: document.getElementById("workerActive").value === "true",
      };
      try {
        if (editId) {
          await API.updateWorker(Number(editId), payload);
          showToast(`Updated ${payload.full_name}.`, "success");
        } else {
          await API.createWorker(payload);
          showToast(`Added ${payload.full_name}.`, "success");
        }
        closeModal("workerModal");
        await refreshCurrentView();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Advances modal
    document.getElementById("addAdvanceModalBtn")?.addEventListener("click", () => openAdvanceModal(null));
    document.getElementById("advVoiceTriggerBtn")?.addEventListener("click", () => {
      navigateTo("dashboard");
      startVoiceCapture();
    });
    document.getElementById("advanceForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const editId = document.getElementById("advanceEditId").value;
      const payload = {
        worker_id: Number(document.getElementById("advanceWorkerId").value),
        amount: Number(document.getElementById("advanceAmount").value),
        advance_date: document.getElementById("advanceDate").value,
        notes: document.getElementById("advanceNotes").value.trim(),
        source: "manual",
      };
      try {
        if (editId) {
          await API.updateAdvance(Number(editId), payload);
          showToast("Updated cash advance.", "success");
        } else {
          await API.createAdvance(payload);
          showToast("Cash advance recorded.", "success");
        }
        closeModal("advanceModal");
        await refreshCurrentView();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Weekly Wages controls
    document.getElementById("wagePreset7Btn")?.addEventListener("click", () => {
      setDefaultWageDates();
      loadWagesSection();
    });
    document.getElementById("wageRefreshBtn")?.addEventListener("click", () => {
      state.wageStartDate = document.getElementById("wageStartDate").value;
      state.wageEndDate = document.getElementById("wageEndDate").value;
      loadWagesSection();
    });
    document.getElementById("readAllPayoutBtn")?.addEventListener("click", () => speakPayout({}));
    document.getElementById("readSiteTotalBtn")?.addEventListener("click", () => speakPayout({ totalOnly: true }));
    document.getElementById("repeatPayoutBtn")?.addEventListener("click", () => {
      if (state.lastPayoutSpeech) {
        Speech.speak(state.lastPayoutSpeech, state.language, state.ttsEnabled);
      } else {
        speakPayout({});
      }
    });
    document.getElementById("gotoPrintableReportBtn")?.addEventListener("click", () => navigateTo("reports"));

    // Reports, CSV/Excel Exports, EOD Summary, Audit & Logout
    document.getElementById("eodReadSummaryBtn")?.addEventListener("click", () => runTextCommand("daily site summary"));
    document.getElementById("printReportBtn")?.addEventListener("click", () => window.print());
    document.getElementById("exportCsvBtn")?.addEventListener("click", () => exportReportCsv("weekly_wages"));
    document.getElementById("exportDailyAttCsvBtn")?.addEventListener("click", () => exportReportCsv("daily_attendance"));
    document.getElementById("exportWeeklyAttBtn")?.addEventListener("click", () => exportReportCsv("weekly_attendance"));
    document.getElementById("exportMonthlyAttBtn")?.addEventListener("click", () => exportReportCsv("monthly_attendance"));
    document.getElementById("exportAdvancesCsvBtn")?.addEventListener("click", () => exportReportCsv("advances"));
    document.getElementById("exportSitesCsvBtn")?.addEventListener("click", () => exportReportCsv("site_expenses"));
    document.getElementById("exportWorkerHistoryBtn")?.addEventListener("click", () => exportReportCsv("worker_history"));
    let siteSearchTimer = null;
    document.getElementById("siteSearchInput")?.addEventListener("input", () => {
      clearTimeout(siteSearchTimer);
      siteSearchTimer = setTimeout(() => loadSettingsSection(), 220);
    });
    document.getElementById("siteStatusFilter")?.addEventListener("change", () => loadSettingsSection());
    document.getElementById("refreshAuditBtn")?.addEventListener("click", () => loadAuditSection());
    let auditSearchTimer = null;
    document.getElementById("auditSearchInput")?.addEventListener("input", () => {
      clearTimeout(auditSearchTimer);
      auditSearchTimer = setTimeout(() => loadAuditSection(), 220);
    });
    [
      "auditStartDateFilter",
      "auditEndDateFilter",
      "auditUserFilter",
      "auditActionFilter",
      "auditRecordTypeFilter",
      "auditSiteFilter",
    ].forEach((id) => {
      document.getElementById(id)?.addEventListener("change", () => loadAuditSection());
    });

    const handleLogout = async () => {
      try {
        await API.logout();
      } catch (_err) {
        // Redirect even if session already expired
      }
      window.location.href = "/login";
    };
    document.getElementById("topbarLogoutBtn")?.addEventListener("click", handleLogout);
    document.getElementById("profileLogoutBtn")?.addEventListener("click", handleLogout);

    document.getElementById("changePasswordForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const current_password = document.getElementById("currentPasswordInput").value;
      const new_password = document.getElementById("newPasswordInput").value;
      if (!current_password || !new_password) return;
      try {
        await API.changePassword({ current_password, new_password });
        document.getElementById("currentPasswordInput").value = "";
        document.getElementById("newPasswordInput").value = "";
        showToast("Password updated successfully.", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("createUserForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const username = document.getElementById("newUserUsername").value.trim();
      const full_name = document.getElementById("newUserFullName").value.trim();
      const email = document.getElementById("newUserEmail").value.trim();
      const password = document.getElementById("newUserPassword").value;
      const role = document.getElementById("newUserRole").value;
      const siteVal = document.getElementById("newUserSiteSelect").value;
      try {
        await API.createUser({
          username,
          full_name,
          email,
          password,
          role,
          site_ids: siteVal ? [Number(siteVal)] : [],
        });
        document.getElementById("createUserForm").reset();
        showToast(`Created user "${username}" (${role}).`, "success");
        await loadSettingsSection();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    document.getElementById("refreshAnomaliesBtn")?.addEventListener("click", () => loadInsightsSection());
    document.getElementById("anomalyStatusFilter")?.addEventListener("change", () => renderAnomalyAlerts());
    document.getElementById("anomalyCategoryFilter")?.addEventListener("change", () => renderAnomalyAlerts());

    // Financial Intelligence & Decision Support
    document.getElementById("finRefreshBtn")?.addEventListener("click", () => loadFinanceSection());
    document.getElementById("whatIfForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      runWhatIfSimulation();
    });
    document.querySelectorAll(".fin-q-chip[data-question]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const input = document.getElementById("finQuestionInput");
        if (input) input.value = chip.dataset.question;
        askFinanceAssistant(chip.dataset.question);
      });
    });
    document.getElementById("finAssistantForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = document.getElementById("finQuestionInput");
      const q = input.value.trim();
      if (!q) return;
      input.value = "";
      askFinanceAssistant(q);
    });
    document.getElementById("finMicBtn")?.addEventListener("click", () => {
      if (Speech.isListening()) {
        Speech.stopListening();
        return;
      }
      Speech.startListening({
        lang: state.language,
        onInterim: (interim) => {
          const input = document.getElementById("finQuestionInput");
          if (input) input.value = interim;
        },
        onResult: (result) => {
          const text = typeof result === "object" ? result.transcript : result;
          const input = document.getElementById("finQuestionInput");
          if (input) input.value = "";
          if (text) askFinanceAssistant(text);
        },
        onError: (err) => showToast(err.message, "warning"),
      });
    });

    // Insights & AI Contractor Assistant
    document.getElementById("refreshInsightsBtn")?.addEventListener("click", async () => {
      try {
        const res = await API.getAnalytics(state.siteId);
        renderInsights(res.insights || []);
        showToast("Workforce insights refreshed from database.", "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    document.querySelectorAll(".assistant-chip[data-question]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const input = document.getElementById("assistantQuestionInput");
        if (input) input.value = chip.dataset.question;
        askContractorAssistant(chip.dataset.question);
      });
    });
    document.getElementById("assistantForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = document.getElementById("assistantQuestionInput");
      const q = input.value.trim();
      if (!q) return;
      input.value = "";
      askContractorAssistant(q);
    });
    document.getElementById("assistantResetBtn")?.addEventListener("click", async () => {
      await API.resetAssistant(state.assistantSessionId).catch(() => {});
      state.assistantSessionId = `sess_${Date.now()}`;
      const feed = document.getElementById("assistantChatFeed");
      if (feed) {
        feed.innerHTML = `
          <div class="chat-msg ai-msg">
            <div class="transcript-tag success-tag">AI CONTRACTOR ASSISTANT</div>
            <div class="transcript-text">Started a fresh conversation. Ask any question about attendance, workers, advances, or wages.</div>
          </div>
        `;
      }
      showToast("Conversation memory cleared.", "info");
    });
    document.getElementById("assistantMicBtn")?.addEventListener("click", () => {
      if (Speech.isListening()) {
        Speech.stopListening();
        return;
      }
      Speech.startListening({
        lang: state.language,
        onInterim: (interim) => {
          const input = document.getElementById("assistantQuestionInput");
          if (input) input.value = interim;
        },
        onResult: (result) => {
          const text = typeof result === "object" ? result.transcript : result;
          const input = document.getElementById("assistantQuestionInput");
          if (input) input.value = "";
          if (text) askContractorAssistant(text);
        },
        onError: (err) => showToast(err.message, "warning"),
      });
    });

    // Settings: site switching & creation & demo reset
    document.getElementById("siteSelect")?.addEventListener("change", (e) => {
      state.siteId = Number(e.target.value);
      state.workersCache = [];
      API.resetAssistant(state.assistantSessionId).catch(() => {});
      localStorage.setItem("sitevoice_site_id", String(state.siteId));
      showToast("Switched active construction site.", "success");
      loadDashboard();
    });
    document.getElementById("createSiteForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = document.getElementById("newSiteName").value.trim();
      const location = document.getElementById("newSiteLocation").value.trim();
      if (!name) return;
      try {
        const res = await API.createSite({ name, location });
        state.siteId = res.site.id;
        state.workersCache = [];
        localStorage.setItem("sitevoice_site_id", String(state.siteId));
        document.getElementById("newSiteName").value = "";
        document.getElementById("newSiteLocation").value = "";
        showToast(`Created site "${res.site.name}".`, "success");
        await loadSettingsSection();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    document.getElementById("resetDemoBtn")?.addEventListener("click", () => {
      askConfirmation(
        "Reset Demo Data",
        "This will erase current entries and restore the 5 initial workers and sample weekly site logs. Continue?",
        async () => {
          const res = await API.resetDemo();
          state.siteId = res.site_id;
          state.workersCache = [];
          localStorage.setItem("sitevoice_site_id", String(state.siteId));
          showToast("Demo data restored.", "success");
          navigateTo("dashboard");
        }
      );
    });

    // Modal close handlers + Escape key accessibility
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-backdrop:not(.hidden)").forEach((m) => m.classList.add("hidden"));
      }
    });
    document.getElementById("confirmModalProceedBtn")?.addEventListener("click", async () => {
      const cb = confirmCallback;
      confirmCallback = null;
      closeModal("confirmModal");
      if (cb) {
        try {
          await cb();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });
  }

  // Bootstrap
  document.addEventListener("DOMContentLoaded", async () => {
    setDefaultWageDates();
    initEventListeners();
    updateVoiceCapabilityBadge();
    refreshIcons();
    await loadCurrentUser();
    loadDashboard();
  });
})();
