/**
 * Chart.js visualizations for 7-day attendance and weekly wage breakdown.
 */
window.SiteVoiceCharts = (() => {
  let attendanceChart = null;
  let wagesChart = null;

  function renderAttendanceChart(trend) {
    const canvas = document.getElementById("attendanceChart");
    if (!canvas || typeof Chart === "undefined") return;

    const labels = trend.map((d) => d.label);
    const fullData = trend.map((d) => d.full_day);
    const halfData = trend.map((d) => d.half_day);
    const absentData = trend.map((d) => d.absent);

    if (attendanceChart) {
      attendanceChart.destroy();
    }

    attendanceChart = new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: "Full Day",
            data: fullData,
            backgroundColor: "#22C55E",
            borderRadius: 6,
          },
          {
            label: "Half Day",
            data: halfData,
            backgroundColor: "#F59E0B",
            borderRadius: 6,
          },
          {
            label: "Absent",
            data: absentData,
            backgroundColor: "#EF4444",
            borderRadius: 6,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            labels: { color: "#CBD5E1", font: { weight: "600" } },
          },
        },
        scales: {
          x: {
            stacked: true,
            ticks: { color: "#94A3B8" },
            grid: { color: "rgba(148, 163, 184, 0.08)" },
          },
          y: {
            stacked: true,
            beginAtZero: true,
            ticks: { color: "#94A3B8", stepSize: 1 },
            grid: { color: "rgba(148, 163, 184, 0.1)" },
          },
        },
      },
    });
  }

  function renderWagesChart(weeklyOverview) {
    const canvas = document.getElementById("wagesChart");
    if (!canvas || typeof Chart === "undefined") return;

    const workers = (weeklyOverview && weeklyOverview.workers) || [];
    const labels = workers.map((w) => w.worker_name);
    const grossData = workers.map((w) => w.gross_earnings);
    const advData = workers.map((w) => w.total_advances);
    const netData = workers.map((w) => w.net_payable);

    if (wagesChart) {
      wagesChart.destroy();
    }

    wagesChart = new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: "Gross Wages (₹)",
            data: grossData,
            backgroundColor: "#2563EB",
            borderRadius: 6,
          },
          {
            label: "Advances (₹)",
            data: advData,
            backgroundColor: "#F59E0B",
            borderRadius: 6,
          },
          {
            label: "Net Payable (₹)",
            data: netData,
            backgroundColor: "#22C55E",
            borderRadius: 6,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            labels: { color: "#CBD5E1", font: { weight: "600" } },
          },
        },
        scales: {
          x: {
            ticks: { color: "#94A3B8" },
            grid: { color: "rgba(148, 163, 184, 0.08)" },
          },
          y: {
            beginAtZero: true,
            ticks: {
              color: "#94A3B8",
              callback: (v) => `₹${v}`,
            },
            grid: { color: "rgba(148, 163, 184, 0.1)" },
          },
        },
      },
    });
  }

  const aiCharts = {};

  function renderSimpleBar(canvasId, labels, datasets, yPrefix = "") {
    const canvas = document.getElementById(canvasId);
    if (!canvas || typeof Chart === "undefined") return;
    if (aiCharts[canvasId]) {
      aiCharts[canvasId].destroy();
    }
    aiCharts[canvasId] = new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: "#CBD5E1" } } },
        scales: {
          x: { ticks: { color: "#94A3B8" }, grid: { color: "rgba(148,163,184,0.08)" } },
          y: {
            beginAtZero: true,
            ticks: { color: "#94A3B8", callback: (v) => `${yPrefix}${v}` },
            grid: { color: "rgba(148,163,184,0.1)" },
          },
        },
      },
    });
  }

  function renderAnomalyCharts(visual) {
    if (!visual || typeof Chart === "undefined") return;

    const att14 = visual.attendance_trends_14d || [];
    renderSimpleBar("aiAttTrendChart", att14.map((d) => d.label), [
      { label: "Full Day", data: att14.map((d) => d.full_day), backgroundColor: "#22C55E", borderRadius: 4 },
      { label: "Half Day", data: att14.map((d) => d.half_day), backgroundColor: "#F59E0B", borderRadius: 4 },
      { label: "Absent", data: att14.map((d) => d.absent), backgroundColor: "#EF4444", borderRadius: 4 },
    ]);

    const comp = visual.worker_attendance_comparison || [];
    renderSimpleBar("aiWorkerCompChart", comp.map((w) => w.worker_name), [
      { label: "Full", data: comp.map((w) => w.full_days), backgroundColor: "#22C55E", borderRadius: 4 },
      { label: "Half", data: comp.map((w) => w.half_days), backgroundColor: "#F59E0B", borderRadius: 4 },
      { label: "Absent", data: comp.map((w) => w.absent_days), backgroundColor: "#EF4444", borderRadius: 4 },
    ]);

    const adv14 = visual.advance_trends_14d || [];
    renderSimpleBar("aiAdvanceTrendChart", adv14.map((d) => d.label), [
      { label: "Advances (₹)", data: adv14.map((d) => d.amount), backgroundColor: "#F59E0B", borderRadius: 4 },
    ], "₹");

    const wDist = visual.wage_distribution || [];
    renderSimpleBar("aiWageDistChart", wDist.map((w) => w.worker_name), [
      { label: "Gross", data: wDist.map((w) => w.gross), backgroundColor: "#2563EB", borderRadius: 4 },
      { label: "Net", data: wDist.map((w) => w.net), backgroundColor: "#22C55E", borderRadius: 4 },
    ], "₹");

    const byCat = (visual.anomaly_breakdown && visual.anomaly_breakdown.by_category) || {};
    renderSimpleBar("aiAnomalyHistChart", ["Attendance", "Advances", "Wages", "ML Outliers"], [
      {
        label: "Detected Alerts",
        data: [byCat.attendance || 0, byCat.advance || 0, byCat.wage || 0, byCat.ml_pattern || 0],
        backgroundColor: ["#60A5FA", "#F59E0B", "#EF4444", "#A855F7"],
        borderRadius: 6,
      },
    ]);
  }

  function renderFinanceCharts(cashPlanning, siteComparison) {
    const history = (cashPlanning && cashPlanning.weekly_history) || [];
    renderSimpleBar(
      "finHistoryChart",
      history.map((h) => h.label),
      [
        {
          label: "Gross Wages (₹)",
          data: history.map((h) => h.gross_wages || 0),
          backgroundColor: "#2563EB",
          borderRadius: 6,
        },
        {
          label: "Advances (₹)",
          data: history.map((h) => h.advances || 0),
          backgroundColor: "#F59E0B",
          borderRadius: 6,
        },
        {
          label: "Net Payable (₹)",
          data: history.map((h) => h.net_payable || 0),
          backgroundColor: "#10B981",
          borderRadius: 6,
        },
      ]
    );

    const sites = (siteComparison && siteComparison.sites) || [];
    renderSimpleBar(
      "finSiteChart",
      sites.map((s) => s.site_name),
      [
        {
          label: "Weekly Gross (₹)",
          data: sites.map((s) => s.weekly_gross || 0),
          backgroundColor: "#3B82F6",
          borderRadius: 6,
        },
        {
          label: "Monthly Gross (₹)",
          data: sites.map((s) => s.monthly_gross || 0),
          backgroundColor: "#8B5CF6",
          borderRadius: 6,
        },
        {
          label: "Total Cost (₹)",
          data: sites.map((s) => s.total_labour_cost || 0),
          backgroundColor: "#0EA5E9",
          borderRadius: 6,
        },
      ]
    );
  }

  return {
    renderAttendanceChart,
    renderWagesChart,
    renderAnomalyCharts,
    renderFinanceCharts,
  };
})();
