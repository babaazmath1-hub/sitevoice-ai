/**
 * REST API client for SITEVOICE AI backend.
 */
window.SiteVoiceAPI = (() => {
  async function request(url, options = {}) {
    const config = {
      headers: { "Content-Type": "application/json" },
      ...options,
    };
    const response = await fetch(url, config);
    const data = await response.json().catch(() => ({}));
    if (response.status === 401 && data.auth_required && window.location.pathname !== "/login") {
      window.location.href = "/login";
      throw new Error(data.error || "Authentication required.");
    }
    if (!response.ok && data.ok === undefined) {
      throw new Error(data.error || `Request failed (${response.status})`);
    }
    if (!response.ok && data.duplicate !== true && data.needs_clarification !== true) {
      throw new Error(data.error || data.message || `Request failed (${response.status})`);
    }
    return { status: response.status, data };
  }

  return {
    getDashboard(siteId, dateStr) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (dateStr) params.set("date", dateStr);
      return request(`/api/dashboard?${params.toString()}`).then((r) => r.data);
    },

    listSites({ search = "", status = "" } = {}) {
      const params = new URLSearchParams();
      if (search) params.set("search", search);
      if (status) params.set("status", status);
      const q = params.toString();
      return request(`/api/sites${q ? `?${q}` : ""}`).then((r) => r.data);
    },

    getDailySummary(siteId, dateStr) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (dateStr) params.set("date", dateStr);
      return request(`/api/summary/daily?${params.toString()}`).then((r) => r.data);
    },

    createSite(payload) {
      return request("/api/sites", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    listWorkers(siteId, search = "") {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (search) params.set("search", search);
      return request(`/api/workers?${params.toString()}`).then((r) => r.data);
    },

    getWorkerProfile(workerId) {
      return request(`/api/workers/${workerId}`).then((r) => r.data);
    },

    createWorker(payload) {
      return request("/api/workers", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    updateWorker(workerId, payload) {
      return request(`/api/workers/${workerId}`, { method: "PUT", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    deleteWorker(workerId) {
      return request(`/api/workers/${workerId}`, { method: "DELETE" }).then((r) => r.data);
    },

    getAttendance(siteId, dateStr) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (dateStr) params.set("date", dateStr);
      return request(`/api/attendance?${params.toString()}`).then((r) => r.data);
    },

    recordAttendance(payload) {
      return request("/api/attendance", { method: "POST", body: JSON.stringify(payload) });
    },

    deleteAttendance(attendanceId) {
      return request(`/api/attendance/${attendanceId}`, { method: "DELETE" }).then((r) => r.data);
    },

    cancelLastEntry(siteId) {
      return request("/api/attendance/cancel-last", {
        method: "POST",
        body: JSON.stringify({ site_id: siteId }),
      }).then((r) => r.data);
    },

    listAdvances(siteId) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      return request(`/api/advances?${params.toString()}`).then((r) => r.data);
    },

    createAdvance(payload) {
      return request("/api/advances", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    updateAdvance(advanceId, payload) {
      return request(`/api/advances/${advanceId}`, { method: "PUT", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    deleteAdvance(advanceId) {
      return request(`/api/advances/${advanceId}`, { method: "DELETE" }).then((r) => r.data);
    },

    getWeeklyWages(siteId, startDate, endDate) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      return request(`/api/wages/weekly?${params.toString()}`).then((r) => r.data);
    },

    setPayoutStatus(payload) {
      return request("/api/wages/payout-status", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    getPayoutSpeech(siteId, { startDate, endDate, workerId, totalOnly } = {}) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      if (workerId) params.set("worker_id", workerId);
      if (totalOnly) params.set("total_only", "true");
      return request(`/api/wages/payout-speech?${params.toString()}`).then((r) => r.data);
    },

    runVoiceCommand(payload) {
      return request("/api/voice/command", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    clarifyVoiceCommand(payload) {
      return request("/api/voice/clarify", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    getAnalytics(siteId, days = 14) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      params.set("days", days);
      return request(`/api/analytics?${params.toString()}`).then((r) => r.data);
    },

    askAssistant(payload) {
      return request("/api/assistant/ask", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    resetAssistant(sessionId) {
      return request("/api/assistant/reset", {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId }),
      }).then((r) => r.data);
    },

    getAnomalies(siteId, days = 30) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      params.set("days", days);
      return request(`/api/anomalies?${params.toString()}`).then((r) => r.data);
    },

    reviewAnomaly(payload) {
      return request("/api/anomalies/review", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    getAnomalySource(tableName, recordId, siteId) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      return request(`/api/anomalies/source/${tableName}/${recordId}?${params.toString()}`).then((r) => r.data);
    },

    resetDemo() {
      return request("/api/demo/reset", { method: "POST", body: JSON.stringify({}) }).then((r) => r.data);
    },

    getFinancialDashboard(siteId, startDate, endDate) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      return request(`/api/finance/dashboard?${params.toString()}`).then((r) => r.data);
    },

    getSiteComparison(startDate, endDate) {
      const params = new URLSearchParams();
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      return request(`/api/finance/sites?${params.toString()}`).then((r) => r.data);
    },

    simulateWhatIf(payload) {
      return request("/api/finance/simulate", {
        method: "POST",
        body: JSON.stringify(payload),
      }).then((r) => r.data);
    },

    getAuthMe() {
      return request("/api/auth/me").then((r) => r.data);
    },

    logout() {
      return request("/api/auth/logout", { method: "POST", body: JSON.stringify({}) }).then((r) => r.data);
    },

    changePassword(payload) {
      return request("/api/auth/change-password", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    updateSite(siteId, payload) {
      return request(`/api/sites/${siteId}`, { method: "PUT", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    assignSiteUsers(siteId, payload) {
      return request(`/api/sites/${siteId}/assign`, { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    listUsers() {
      return request("/api/users").then((r) => r.data);
    },

    createUser(payload) {
      return request("/api/users", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    updateUser(userId, payload) {
      return request(`/api/users/${userId}`, { method: "PUT", body: JSON.stringify(payload) }).then((r) => r.data);
    },

    getAttendanceAudit(siteId, dateStr, action) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (dateStr) params.set("date", dateStr);
      if (action) params.set("action", action);
      return request(`/api/audit/attendance?${params.toString()}`).then((r) => r.data);
    },

    getAuditLogs({ siteId, startDate, endDate, user, action, recordType, search, limit } = {}) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      if (user) params.set("user", user);
      if (action) params.set("action", action);
      if (recordType) params.set("record_type", recordType);
      if (search) params.set("search", search);
      if (limit) params.set("limit", limit);
      return request(`/api/audit/logs?${params.toString()}`).then((r) => r.data);
    },

    getExportUrl(reportType, { siteId, dateStr, startDate, endDate, format = "csv", workerId, month } = {}) {
      const params = new URLSearchParams();
      if (siteId) params.set("site_id", siteId);
      if (dateStr) params.set("date", dateStr);
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      if (format) params.set("format", format);
      if (workerId) params.set("worker_id", workerId);
      if (month) params.set("month", month);
      return `/api/reports/export/${reportType}?${params.toString()}`;
    },
  };
})();
