// =================================================================
// dashboard/app.js -- NYC 311 Smart Complaint Explorer, static frontend.
//
// No direct Postgres access here -- everything is a plain fetch() against
// nyc311_mcp_bridge.py's REST endpoints, which call the tools defined in
// nyc311_mcp_server.py. See schema.sql for the DB schema/extensions and
// data sources. This file is just presentation (Chart.js, a Leaflet map,
// the Ask bar) -- not part of the graded backend, included so the whole
// pipeline can be seen working end to end. No build step, just open
// dashboard/index.html or serve the folder statically.
// =================================================================
const API_BASE = "http://127.0.0.1:8000";

// which dataset the page is showing: "2025" or "all" ("Till Now"). read
// once from the URL -- switching does a full page reload instead of
// hot-swapping every chart/map in place, some of those (Leaflet, the
// filter dropdowns) don't tear down cleanly otherwise
const DATASET = new URLSearchParams(window.location.search).get("dataset") === "2025" ? "2025" : "all";

// fixed categorical palette, 8 slots, used for Day/Night etc. Order never
// changes so colors stay consistent across charts. Muted enough to look
// calm but still readable against a white background.
const FULL_CATEGORICAL = ["#5B87AD", "#5B9A80", "#C2893D", "#3E8C83", "#7B71AE", "#BC6459", "#C77FA0", "#C67A48"];
const CATEGORICAL = FULL_CATEGORICAL.slice(0, 5);
const INK_PRIMARY = "#1B2733";
const INK_SECONDARY = "#52616D";
const INK_MUTED = "#94A0A8";
const GRIDLINE = "#E4E7E1";
const SURFACE = "#ffffff";
const ACCENT = "#3E7C63";
const CRITICAL = "#A65A42";

const BOROUGHS = ["BRONX", "BROOKLYN", "MANHATTAN", "QUEENS", "STATEN ISLAND"];
// Explicit per-borough brand colors (not part of the general categorical
// ramp above -- borough is a named, recurring dimension across many cards,
// so it gets its own fixed mapping).
const BOROUGH_COLORS = {
  MANHATTAN: "#A98A4E",
  BROOKLYN: "#4A9184",
  BRONX: "#6690B0",
  QUEENS: "#7A9963",
  "STATEN ISLAND": "#9384B0",
  // A handful of rows in the 2026 gap load (3 out of 5.28M) came back from
  // Socrata with borough="Unspecified" rather than one of the 5 real
  // boroughs. Everywhere real API rows flow straight into a chart/marker
  // (Borough Volume, the map, the Ask chart) already had `|| INK_MUTED` as
  // a fallback, so this doesn't change how it looks -- it just makes the
  // choice explicit instead of incidental. It deliberately isn't added to
  // BOROUGHS (the fixed 5-borough list driving filter dropdowns, the map's
  // borough chips, and every per-borough chart series) -- treating a
  // 0.0001%-of-the-data artifact as a 6th first-class, filterable borough
  // would add real UI clutter for negligible value.
  Unspecified: INK_MUTED,
};
const DAY_NIGHT_COLORS = { Day: CATEGORICAL[0], Night: CATEGORICAL[1] };
const SEASON_ORDER = ["Winter", "Spring", "Summer", "Fall"];

const FONT_SANS = "'IBM Plex Sans', system-ui, -apple-system, 'Segoe UI', sans-serif";

Chart.defaults.font.family = FONT_SANS;
Chart.defaults.color = INK_SECONDARY;
Chart.defaults.borderColor = GRIDLINE;
Chart.defaults.plugins.legend.labels.color = INK_PRIMARY;
Chart.defaults.plugins.legend.labels.boxWidth = 12;
Chart.defaults.plugins.legend.labels.usePointStyle = true;

async function getJSON(path) {
  if (STATIC_MODE) return staticApi.get(path, DATASET); // no bridge on GitHub Pages
  // Every endpoint that reads from staging_311 (dashboard views,
  // top-complaints, area-complaint-types, stats) accepts a "dataset" query
  // param on the bridge; the couple that don't (search, ask) just ignore
  // an extra param they weren't expecting, so it's simplest to append it
  // here once rather than thread it through every individual call site.
  const separator = path.includes("?") ? "&" : "?";
  const res = await fetch(`${API_BASE}${path}${separator}dataset=${DATASET}`);
  if (!res.ok) throw new Error(`${path} -> HTTP ${res.status}`);
  return res.json();
}

function formatNumber(n) {
  return Number(n).toLocaleString("en-US");
}

// Animates a KPI number counting up from 0 to its real value on first paint,
// rather than the value just appearing. Non-numeric tiles (hotspot area)
// don't go through this at all.
function animateValue(el, target, { decimals = 0, suffix = "", duration = 900 } = {}) {
  const start = performance.now();
  function format(v) {
    return `${v.toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}${suffix}`;
  }
  function tick(now) {
    const progress = Math.min(1, (now - start) / duration);
    const eased = 1 - Math.pow(1 - progress, 3); // easeOutCubic
    el.textContent = format(target * eased);
    if (progress < 1) requestAnimationFrame(tick);
    else el.textContent = format(target);
  }
  requestAnimationFrame(tick);
}

// Minimal inline-SVG line icons for the KPI badges -- deliberately not
// emoji and not a full icon-library import, just enough of a glyph to give
// each tile a distinct silhouette at a glance (list / check / clock / pin).
const KPI_ICONS = {
  list: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><line x1="3" y1="4" x2="13" y2="4"/><line x1="3" y1="8" x2="13" y2="8"/><line x1="3" y1="12" x2="13" y2="12"/></svg>',
  check: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3.2 3.2L13 4.8"/></svg>',
  clock: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6"/><path d="M8 4.5V8l2.6 1.6"/></svg>',
  pin: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M8 14.5S3 9.8 3 6.3a5 5 0 0 1 10 0C13 9.8 8 14.5 8 14.5z"/><circle cx="8" cy="6.3" r="1.7"/></svg>',
};

// ---------- Card 1: KPI Summary ----------
async function initKpiSummary() {
  const [row] = await getJSON("/api/dashboard/kpi_summary");
  // Badge colors vary per tile (borrowed from the categorical ramp used
  // elsewhere) so the row reads with some visual rhythm at a glance, the
  // way Veltrix's KPI cards do -- but the KPI number itself, card border,
  // and every other accent on the page stays the established brand green.
  const numericTiles = [
    { label: "Total Complaints", target: Number(row.total_complaints), decimals: 0, suffix: "", icon: "list", badge: CATEGORICAL[0] },
    { label: "Resolved Within 48h", target: Number(row.pct_resolved_within_48h), decimals: 2, suffix: "%", icon: "check", badge: ACCENT },
    { label: "Median Resolution Time", target: Number(row.median_resolution_hours), decimals: 2, suffix: "h", icon: "clock", badge: CATEGORICAL[2] },
  ];
  const el = document.getElementById("kpi-summary");
  const tileMarkup = (icon, badge, eyebrow, valueHtml) =>
    `<div class="kpi-tile">
       <span class="kpi-icon-badge" style="background:${badge}1a; color:${badge};">${KPI_ICONS[icon]}</span>
       <span class="kpi-eyebrow">${eyebrow}</span>
       ${valueHtml}
     </div>`;
  el.innerHTML =
    numericTiles
      .map((t, i) => tileMarkup(t.icon, t.badge, t.label, `<div class="kpi-value" id="kpi-value-${i}">0</div>`))
      .join("") +
    tileMarkup("pin", CATEGORICAL[4], "Hotspot Area", `<div class="kpi-value">${row.hotspot_area}</div>`);
  numericTiles.forEach((t, i) => animateValue(document.getElementById(`kpi-value-${i}`), t.target, t));
}

// ---------- Card 2: Borough Complaint Volume ----------
// Clicking a bar auto-selects that borough in the Drill-down Filters card
// (the only other card actually parameterized by borough) and refreshes it.
let selectBoroughFilter = null;
// Same idea, but also scopes the Major Area dropdown -- set by initFilters(),
// used by the map card's popup "View in filters" button.
let selectAreaFilter = null;

// All 5 boroughs are always fetched once; the global filter bar re-renders
// this (and every other borough-aware card below) by fading out boroughs
// that don't match the current selection, rather than re-fetching --
// borough_volume already contains every borough's row, so there's nothing a
// second network call would add.
let boroughVolumeRows = [];
let boroughVolumeChart = null;
async function initBoroughVolume() {
  boroughVolumeRows = await getJSON("/api/dashboard/borough_volume");
  renderBoroughVolume();
}
function renderBoroughVolume(activeBoroughs = []) {
  const rows = activeBoroughs.length ? boroughVolumeRows.filter((r) => activeBoroughs.includes(r.borough)) : boroughVolumeRows;
  const data = {
    labels: rows.map((r) => r.borough),
    datasets: [
      {
        label: "Complaints",
        data: rows.map((r) => r.total_complaints),
        backgroundColor: rows.map((r) => BOROUGH_COLORS[r.borough] || INK_MUTED),
        borderRadius: 4,
        categoryPercentage: 0.7,
      },
    ],
  };
  if (boroughVolumeChart) {
    boroughVolumeChart.data = data;
    boroughVolumeChart.update();
    return;
  }
  boroughVolumeChart = new Chart(document.getElementById("chart-borough-volume"), {
    type: "bar",
    data,
    options: {
      indexAxis: "y",
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { callback: formatNumber }, grid: { color: GRIDLINE } },
        y: { grid: { display: false } },
      },
      onHover: (evt, elements) => {
        evt.native.target.style.cursor = elements.length ? "pointer" : "default";
      },
      onClick: (evt, elements, chart) => {
        if (!elements.length) return;
        const borough = chart.data.labels[elements[0].index];
        if (selectBoroughFilter) selectBoroughFilter(borough);
      },
    },
  });
}

// ---------- Card 3: Seasonal / Monthly Trends ----------
// monthly_seasonal_trends has a borough column, so the global borough filter
// narrows this down to just that borough's line, same as every other card.
let seasonalChart = null;
let seasonalRows = [];
let seasonalCurrentView = "month";
async function initSeasonalTrends() {
  seasonalRows = await getJSON("/api/dashboard/monthly_seasonal_trends");
  renderSeasonalTrends(seasonalCurrentView, []);

  document.querySelectorAll('#card-seasonal-trends .toggle-btn').forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll('#card-seasonal-trends .toggle-btn').forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      seasonalCurrentView = btn.dataset.view;
      renderSeasonalTrends(seasonalCurrentView, currentGlobalBoroughs());
    });
  });
}
function renderSeasonalTrends(view, activeBoroughs = []) {
  seasonalCurrentView = view;
  const labels = view === "month" ? [1,2,3,4,5,6,7,8,9,10,11,12] : SEASON_ORDER;
  const keyFn = view === "month" ? (r) => r.complaint_month : (r) => r.complaint_season;

  const boroughsToShow = activeBoroughs.length ? activeBoroughs : BOROUGHS;
  const datasets = boroughsToShow.map((borough) => {
    const totals = new Map();
    seasonalRows
      .filter((r) => r.borough === borough)
      .forEach((r) => {
        const key = keyFn(r);
        totals.set(key, (totals.get(key) || 0) + r.total_complaints);
      });
    return {
      label: borough,
      data: labels.map((l) => totals.get(l) || 0),
      borderColor: BOROUGH_COLORS[borough],
      backgroundColor: BOROUGH_COLORS[borough],
      borderWidth: 2,
      pointRadius: 4,
      pointHoverRadius: 6,
      tension: 0.25,
    };
  });

  const data = {
    labels: view === "month" ? labels.map((m) => new Date(2000, m - 1, 1).toLocaleString("en-US", { month: "short" })) : labels,
    datasets,
  };
  if (seasonalChart) {
    seasonalChart.data = data;
    seasonalChart.update();
  } else {
    seasonalChart = new Chart(document.getElementById("chart-seasonal-trends"), {
      type: "line",
      data,
      options: {
        maintainAspectRatio: false,
        scales: {
          y: { ticks: { callback: formatNumber }, grid: { color: GRIDLINE } },
          x: { grid: { display: false } },
        },
      },
    });
  }
}

// ---------- Card 3b: Year-over-Year Monthly Trends ----------
// Unlike every other card, this one intentionally ignores the dataset
// toggle (2025 / Till Now) -- see get_yearly_monthly_trends's docstring --
// so it always shows every year present in the data as its own line. It
// does respond to the Borough filter, but that requires a fresh server
// query each time (the endpoint groups by year+month only, not per
// borough -- multiple checked boroughs are OR'd together into one
// combined total, since this chart's series are years, not boroughs),
// unlike Seasonal Trends' client-side re-filter of an already-fetched set.
let yearlyTrendsChart = null;
async function initYearlyTrends(boroughs = []) {
  const params = new URLSearchParams();
  boroughs.forEach((b) => params.append("boroughs", b));
  const qs = params.toString() ? `?${params.toString()}` : "";
  const rows = await getJSON(`/api/yearly-trends${qs}`);
  renderYearlyTrends(rows);
}
function renderYearlyTrends(rows) {
  const years = [...new Set(rows.map((r) => r.year))].sort((a, b) => a - b);
  const monthLabels = Array.from({ length: 12 }, (_, i) =>
    new Date(2000, i, 1).toLocaleString("en-US", { month: "short" })
  );
  // Cycles through the categorical ramp rather than a fixed 2-color scheme,
  // so a 3rd year (2027 onward) picks up its own distinct line automatically
  // instead of colliding with an existing one.
  const yearColors = [ACCENT, CATEGORICAL[0], CATEGORICAL[2], CATEGORICAL[4], CATEGORICAL[1]];

  const datasets = years.map((year, i) => {
    const byMonth = new Map(rows.filter((r) => r.year === year).map((r) => [r.month, r.complaint_count]));
    // Only plot up through the latest month that actually has data for this
    // year -- a partial current year shouldn't draw a false line dropping
    // to zero for months that haven't happened yet.
    const monthsWithData = [...byMonth.keys()];
    const maxMonth = monthsWithData.length ? Math.max(...monthsWithData) : 0;
    const color = yearColors[i % yearColors.length];
    return {
      label: String(year),
      data: Array.from({ length: maxMonth }, (_, m) => byMonth.get(m + 1) ?? null),
      borderColor: color,
      backgroundColor: color,
      borderWidth: 2,
      pointRadius: 4,
      pointHoverRadius: 6,
      tension: 0.25,
    };
  });

  const data = { labels: monthLabels, datasets };
  if (yearlyTrendsChart) {
    yearlyTrendsChart.data = data;
    yearlyTrendsChart.update();
  } else {
    yearlyTrendsChart = new Chart(document.getElementById("chart-yearly-trends"), {
      type: "line",
      data,
      options: {
        maintainAspectRatio: false,
        scales: {
          y: { ticks: { callback: formatNumber }, grid: { color: GRIDLINE } },
          x: { grid: { display: false } },
        },
      },
    });
  }
}

// ---------- Card 4: Complaint Trends vs Temperature ----------
// Genuine dual-axis chart: complaints and temperature sit at very different
// scales, so each gets its own y-scale (y for counts, y1 for degrees) rather
// than being squashed onto one shared axis. Only the left axis draws
// gridlines -- two overlapping grids would just be visual noise. The line's
// lower `order` value draws it after (on top of) the bars.
//
// Each monthly bar is stacked from the top N complaint types by volume,
// where N is the shared "Top N complaints" sidebar filter (#gf-topn) --
// the same control that drives Cards 5 and 9, so all three always agree
// on how many types they're covering. /api/complaint-trends ranks types
// dynamically server-side, unlike the old fixed HEAT/HOT WATER + Noise -
// Street/Sidewalk pivot. Hovering shows every visible segment's label and
// count via the shared tooltip.
let temperatureChart = null;
// 10 visually distinct colors -- covers the largest Top N option (20 wraps
// after 10) without repeating within a single stack; the first 8 are the
// shared categorical ramp.
const TEMPERATURE_TYPE_COLORS = [...FULL_CATEGORICAL, "#96795F", "#3D9BA1"];

async function initTemperature(n = currentGlobalTopN(), types = currentGlobalTypes()) {
  await renderTemperature(n, types);
}

// If `types` is non-empty (one or more boxes checked in the sidebar's
// Complaint type filter), those exact types are shown and `topN` is
// ignored server-side -- selection always beats ranking, same rule as
// Card 5 and Card 9.
async function renderTemperature(topN, types = []) {
  const params = new URLSearchParams();
  if (types.length) {
    types.forEach((t) => params.append("types", t));
  } else {
    params.set("top_n", topN);
  }
  const rows = await getJSON(`/api/complaint-trends?${params.toString()}`);

  const monthKeys = [...new Set(rows.map((r) => r.complaint_month))].sort((a, b) => a - b);
  const labels = monthKeys.map((m) => new Date(2000, m - 1, 1).toLocaleString("en-US", { month: "short" }));
  const tempByMonth = new Map(rows.map((r) => [r.complaint_month, Number(r.avg_monthly_temp)]));

  // Preserve each type's first-seen order -- the backend already ranks by
  // volume (or returns exactly the requested `types` in that order), so
  // this keeps the stack ordered consistently rather than resorting
  // alphabetically. Named separately from the `types` param above since
  // that's the filter input and this is the derived display order.
  const shownTypes = [];
  rows.forEach((r) => { if (!shownTypes.includes(r.complaint_type)) shownTypes.push(r.complaint_type); });

  const lineColor = "#8F5A46";
  const barDatasets = shownTypes.map((type, i) => {
    const countByMonth = new Map(
      rows.filter((r) => r.complaint_type === type).map((r) => [r.complaint_month, r.complaint_count])
    );
    return {
      type: "bar",
      label: type,
      data: monthKeys.map((m) => countByMonth.get(m) || 0),
      backgroundColor: TEMPERATURE_TYPE_COLORS[i % TEMPERATURE_TYPE_COLORS.length],
      borderWidth: 0,
      stack: "complaints",
      yAxisID: "y",
      order: 1,
    };
  });

  const data = {
    labels,
    datasets: [
      ...barDatasets,
      {
        type: "line",
        label: "Avg. Temp (°F)",
        data: monthKeys.map((m) => tempByMonth.get(m)),
        borderColor: lineColor,
        backgroundColor: lineColor,
        borderWidth: 3,
        pointRadius: 4,
        tension: 0.3,
        yAxisID: "y1",
        order: 0,
      },
    ],
  };

  if (temperatureChart) {
    temperatureChart.data = data;
    temperatureChart.update();
  } else {
    temperatureChart = new Chart(document.getElementById("chart-temperature"), {
      data,
      options: {
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          y: {
            stacked: true,
            position: "left",
            ticks: { callback: formatNumber, color: ACCENT },
            grid: { color: GRIDLINE },
            title: { display: true, text: "Complaints", color: ACCENT },
          },
          y1: {
            position: "right",
            ticks: { color: lineColor },
            grid: { display: false },
            title: { display: true, text: "Avg. Temperature (°F)", color: lineColor },
          },
          x: { stacked: true, grid: { display: false } },
        },
      },
    });
  }
}

// ---------- Card 5: Day vs Night Distribution ----------
// day_night_distribution has a complaint_type column (no borough), so the
// global complaint-type filter narrows this to whichever type(s) are
// checked in the sidebar's multi-select (not just one -- comparing several
// types side by side is the whole point); the borough filter has no
// effect here since there's no borough to match. The Top N control (same
// one that drives Cards 4/6/9) only kicks in when no types are explicitly
// selected -- an explicit selection always wins over N, same as the old
// single-type behavior.
let dayNightChart = null;
let dayNightRows = [];
async function initDayNight(n = 10) {
  dayNightRows = await getJSON("/api/dashboard/day_night_distribution");
  renderDayNight([], n);
}
function renderDayNight(activeTypes = [], n = 10) {
  const rows = dayNightRows;
  const totals = new Map();
  rows.forEach((r) => totals.set(r.complaint_type, (totals.get(r.complaint_type) || 0) + r.total_complaints));

  const topTypes = activeTypes.length
    ? [...activeTypes].sort((a, b) => (totals.get(b) || 0) - (totals.get(a) || 0))
    : [...totals.entries()].sort((a, b) => b[1] - a[1]).slice(0, n).map(([t]) => t);

  const byType = new Map(topTypes.map((t) => [t, { Day: 0, Night: 0 }]));
  rows.forEach((r) => {
    if (byType.has(r.complaint_type)) byType.get(r.complaint_type)[r.day_night] = r.total_complaints;
  });

  const noteEl = document.querySelector("#card-day-night .card-note");
  if (noteEl) {
    noteEl.textContent =
      activeTypes.length === 0 ? `Top ${n} complaint types by volume`
      : activeTypes.length === 1 ? `Showing: ${topTypes[0]}`
      : `Showing ${activeTypes.length} selected types`;
  }

  const data = {
    labels: topTypes,
    datasets: [
      { label: "Day", data: topTypes.map((t) => byType.get(t).Day), backgroundColor: DAY_NIGHT_COLORS.Day, borderRadius: 3 },
      { label: "Night", data: topTypes.map((t) => byType.get(t).Night), backgroundColor: DAY_NIGHT_COLORS.Night, borderRadius: 3 },
    ],
  };
  if (dayNightChart) {
    dayNightChart.data = data;
    dayNightChart.update();
    return;
  }
  dayNightChart = new Chart(document.getElementById("chart-day-night"), {
    type: "bar",
    data,
    options: {
      indexAxis: "y",
      maintainAspectRatio: false,
      scales: {
        x: { stacked: true, ticks: { callback: formatNumber }, grid: { color: GRIDLINE } },
        y: { stacked: true, grid: { display: false } },
      },
    },
  });
}

// ---------- Card 6: Operational Bottleneck Analysis ----------
// bottleneckRows is shared, unfiltered "source of truth" data reused by
// Card 8 (map) and Card 11 (hotspots) -- it always stays complete so those
// other cards don't go stale. This chart's own view of it is filtered
// separately in render(): checked boroughs narrow which bubbles are
// eligible (multiple checked boroughs are OR'd together, not intersected),
// and the shared "Top N complaints" sidebar filter (#gf-topn, same control
// driving Cards 4/5/9) caps it to the N highest-volume areas within that
// scope -- one bubble per nyc_major_area, so "Top N" here means top N
// areas by total complaints, not N complaint types (there's no
// complaint-type series in this chart to rank).
let bottleneckRows = [];
let bottleneckChart = null;
async function initBottleneck() {
  bottleneckRows = await getJSON("/api/dashboard/bottleneck_analysis");
  renderBottleneck([], currentGlobalTopN());
}
function renderBottleneck(activeBoroughs = [], n = currentGlobalTopN()) {
  const scoped = activeBoroughs.length ? bottleneckRows.filter((r) => activeBoroughs.includes(r.borough)) : bottleneckRows;
  const topAreas = [...scoped].sort((a, b) => b.total_complaints - a.total_complaints).slice(0, n);
  const maxComplaints = Math.max(...topAreas.map((r) => r.total_complaints));
  // Filtered against the known 5-borough list (not just "whatever's in
  // topAreas") so a stray non-standard borough value never gets its own
  // untinted dataset -- same safety property the old fixed BOROUGHS
  // iteration had implicitly.
  const boroughsToShow = activeBoroughs.length ? activeBoroughs : BOROUGHS.filter((b) => topAreas.some((r) => r.borough === b));
  const datasets = boroughsToShow.map((borough) => ({
    label: borough,
    backgroundColor: BOROUGH_COLORS[borough],
    borderColor: SURFACE,
    borderWidth: 2,
    hoverBorderWidth: 2,
    data: topAreas
      .filter((r) => r.borough === borough)
      .map((r) => ({
        x: Number(r.median_resolution_hours),
        y: r.total_complaints,
        r: Math.max(4, 20 * Math.sqrt(r.total_complaints / maxComplaints)),
        area: r.nyc_major_area,
        topType: r.top_complaint_type,
      })),
  }));
  const data = { datasets };
  if (bottleneckChart) {
    bottleneckChart.data = data;
    bottleneckChart.update();
    return;
  }
  bottleneckChart = new Chart(document.getElementById("chart-bottleneck"), {
    type: "bubble",
    data,
    options: {
      maintainAspectRatio: false,
      scales: {
        x: { title: { display: true, text: "Median resolution time (hours)", color: INK_SECONDARY }, grid: { color: GRIDLINE } },
        y: { title: { display: true, text: "Total complaints", color: INK_SECONDARY }, ticks: { callback: formatNumber }, grid: { color: GRIDLINE } },
      },
      plugins: {
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const d = ctx.raw;
              return `${d.area}: ${formatNumber(d.y)} complaints, ${d.x}h median, top: ${d.topType}`;
            },
          },
        },
      },
    },
  });
}

// ---------- Card 8: NYC Complaint Map by Area ----------
// Real geographic map (Leaflet + OpenStreetMap tiles) instead of a flat
// area x agency grid. Each NYC major area gets one circle marker, placed at
// the average lat/lng of its complaints (area_locations view). The area x
// agency breakdown isn't lost, it moves into each marker's popup (from
// area_agency_heatmap). Also supports:
//  - color mode toggle: borough (categorical) vs. resolution speed
//    (sequential, reusing bottleneck_analysis's median_resolution_hours --
//    already loaded globally by initBottleneck(), no extra fetch needed)
//  - a borough filter so individual boroughs can be hidden
//  - marker clustering at low zoom (Leaflet.markercluster), so 53 markers
//    don't overlap into an unreadable blob when zoomed out
//  - a "View in filters" popup button that jumps to Card 12, scoped to
//    that marker's borough + major area
const RESOLUTION_RAMP = ["#FBEAE6", "#F3CFC7", "#E8ADA0", "#D98873", "#BE6650", "#9C4A38"];
// Sequential blue ramp for the Area x Agency heatmap table below (Card 9) --
// same "light to dark = low to high" convention as RESOLUTION_RAMP, just a
// different hue so the two heatmap-style visuals stay visually distinct.
const BLUE_RAMP = ["#F0F6FB", "#D8E7F3", "#B3D0E8", "#8AB4D6", "#5F92BE", "#3D6E99"];
function blueRampColor(value, maxValue) {
  if (!maxValue) return BLUE_RAMP[0];
  const t = value / maxValue;
  const idx = Math.min(BLUE_RAMP.length - 1, Math.floor(t * BLUE_RAMP.length));
  return BLUE_RAMP[idx];
}

// Set by initAreaMap() once the map exists; lets the global filter bar drive
// the map's own borough chips (rather than duplicating the show/hide logic)
// when the global Borough select changes.
let applyMapBoroughFilter = null;

function resolutionColor(hours, minHours, maxHours) {
  if (maxHours === minHours) return RESOLUTION_RAMP[0];
  const t = (hours - minHours) / (maxHours - minHours);
  const idx = Math.min(RESOLUTION_RAMP.length - 1, Math.floor(t * RESOLUTION_RAMP.length));
  return RESOLUTION_RAMP[idx];
}

async function initAreaMap() {
  const [locations, agencyRows] = await Promise.all([
    getJSON("/api/dashboard/area_locations"),
    getJSON("/api/dashboard/area_agency_heatmap"),
  ]);

  // area -> top agencies, sorted by volume, for the popup breakdown.
  const agenciesByArea = new Map();
  agencyRows.forEach((r) => {
    if (!agenciesByArea.has(r.nyc_major_area)) agenciesByArea.set(r.nyc_major_area, []);
    agenciesByArea.get(r.nyc_major_area).push({ agency: r.agency, count: r.complaint_count });
  });
  agenciesByArea.forEach((list) => list.sort((a, b) => b.count - a.count));

  // area -> median resolution hours, from the same data Card 6/11 already use.
  const resolutionByArea = new Map(bottleneckRows.map((r) => [r.nyc_major_area, Number(r.median_resolution_hours)]));
  const resolutionValues = [...resolutionByArea.values()].filter((v) => !Number.isNaN(v));
  const minResolution = Math.min(...resolutionValues);
  const maxResolution = Math.max(...resolutionValues);

  const maxComplaints = Math.max(...locations.map((r) => r.total_complaints));
  function radiusFor(total) {
    return Math.max(6, 26 * Math.sqrt(total / maxComplaints));
  }

  const map = L.map("area-map", { scrollWheelZoom: false }).setView([40.7128, -73.94], 10);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    maxZoom: 18,
  }).addTo(map);

  const clusterGroup = L.markerClusterGroup({
    maxClusterRadius: 45,
    spiderfyOnMaxZoom: true,
    iconCreateFunction: (cluster) => {
      const count = cluster.getChildCount();
      const size = count >= 10 ? 40 : 32;
      return L.divIcon({
        html: `<div class="cluster-bubble">${count}</div>`,
        className: "cluster-icon-wrap",
        iconSize: [size, size],
      });
    },
  });

  let colorMode = "borough";
  const markerEntries = []; // { marker, row, layerAdded }

  function colorFor(row) {
    if (colorMode === "resolution") {
      const hours = resolutionByArea.get(row.nyc_major_area);
      return Number.isNaN(hours) || hours === undefined ? INK_MUTED : resolutionColor(hours, minResolution, maxResolution);
    }
    return BOROUGH_COLORS[row.borough] || INK_MUTED;
  }

  function buildPopup(row, color) {
    const wrap = document.createElement("div");
    wrap.className = "map-popup";

    const title = document.createElement("div");
    title.className = "map-popup-title";
    title.textContent = row.nyc_major_area;
    wrap.appendChild(title);

    const boroughLine = document.createElement("div");
    boroughLine.className = "map-popup-borough";
    boroughLine.style.color = BOROUGH_COLORS[row.borough] || INK_MUTED;
    boroughLine.textContent = row.borough;
    wrap.appendChild(boroughLine);

    const totalLine = document.createElement("div");
    totalLine.className = "map-popup-total";
    const hours = resolutionByArea.get(row.nyc_major_area);
    totalLine.textContent = `${formatNumber(row.total_complaints)} complaints${
      hours !== undefined && !Number.isNaN(hours) ? ` · ${hours}h median resolution` : ""
    }`;
    wrap.appendChild(totalLine);

    const agencyList = document.createElement("ul");
    agencyList.className = "map-popup-agencies";
    (agenciesByArea.get(row.nyc_major_area) || []).slice(0, 3).forEach((a) => {
      const li = document.createElement("li");
      li.textContent = `${a.agency} · ${formatNumber(a.count)}`;
      agencyList.appendChild(li);
    });
    wrap.appendChild(agencyList);

    const filterBtn = document.createElement("button");
    filterBtn.type = "button";
    filterBtn.className = "map-popup-filter-btn";
    filterBtn.textContent = "View in filters ↓";
    filterBtn.addEventListener("click", () => {
      if (selectAreaFilter) selectAreaFilter(row.borough, row.nyc_major_area);
    });
    wrap.appendChild(filterBtn);

    return wrap;
  }

  locations.forEach((row) => {
    const lat = Number(row.avg_latitude);
    const lng = Number(row.avg_longitude);
    if (!lat || !lng) return;

    const marker = L.circleMarker([lat, lng], {
      radius: radiusFor(row.total_complaints),
      fillColor: colorFor(row),
      color: SURFACE,
      weight: 2,
      fillOpacity: 0.8,
    });
    marker.bindPopup(buildPopup(row, colorFor(row)));
    clusterGroup.addLayer(marker);
    markerEntries.push({ marker, row });
  });

  map.addLayer(clusterGroup);

  // ---- Color mode toggle ----
  function renderLegend() {
    const legendEl = document.getElementById("map-legend");
    if (colorMode === "borough") {
      legendEl.innerHTML = BOROUGHS.map(
        (b) => `<span class="legend-item"><span class="legend-swatch" style="background:${BOROUGH_COLORS[b]}"></span>${b}</span>`
      ).join("");
    } else {
      const steps = RESOLUTION_RAMP.map((c) => `<span class="legend-swatch legend-swatch-square" style="background:${c}"></span>`).join("");
      legendEl.innerHTML = `<span class="legend-item legend-ramp">Faster ${steps} Slower &middot; median hours to resolve</span>`;
    }
  }

  document.querySelectorAll("#map-color-toggle .toggle-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#map-color-toggle .toggle-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      colorMode = btn.dataset.mode;
      markerEntries.forEach(({ marker, row }) => marker.setStyle({ fillColor: colorFor(row) }));
      renderLegend();
    });
  });
  renderLegend();

  // ---- Borough filter toggle ----
  const activeBoroughs = new Set(BOROUGHS);
  const filterEl = document.getElementById("map-borough-filter");
  filterEl.innerHTML = BOROUGHS.map(
    (b) => `<button class="borough-chip active" type="button" data-borough="${b}" style="--chip-color:${BOROUGH_COLORS[b]}">
      <span class="legend-swatch" style="background:${BOROUGH_COLORS[b]}"></span>${b}
    </button>`
  ).join("");

  function applyActiveBoroughs() {
    markerEntries.forEach(({ marker, row }) => {
      // A marker whose borough has no chip at all (e.g. "Unspecified" --
      // see the BOROUGH_COLORS comment) is never gated by this filter, so
      // it can't be permanently hidden with no chip left to bring it back.
      const shouldShow = !BOROUGHS.includes(row.borough) || activeBoroughs.has(row.borough);
      const isShown = clusterGroup.hasLayer(marker);
      if (shouldShow && !isShown) clusterGroup.addLayer(marker);
      if (!shouldShow && isShown) clusterGroup.removeLayer(marker);
    });
  }

  filterEl.querySelectorAll(".borough-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const borough = chip.dataset.borough;
      if (activeBoroughs.has(borough)) {
        activeBoroughs.delete(borough);
        chip.classList.remove("active");
      } else {
        activeBoroughs.add(borough);
        chip.classList.add("active");
      }
      applyActiveBoroughs();
    });
  });

  // Lets the global filter bar drive this same chip set: checking one or
  // more boroughs up top shows only those boroughs' markers down here;
  // clearing it (back to "All boroughs") restores every chip to active.
  applyMapBoroughFilter = (boroughs) => {
    activeBoroughs.clear();
    (boroughs && boroughs.length ? boroughs : BOROUGHS).forEach((b) => activeBoroughs.add(b));
    filterEl.querySelectorAll(".borough-chip").forEach((chip) => {
      chip.classList.toggle("active", activeBoroughs.has(chip.dataset.borough));
    });
    applyActiveBoroughs();
  };
}

// ---------- Card 9: Top Complaint Types by Area & Agency ----------
// Two linked pieces:
//  - A heatmap table (area_agency_heatmap, same data the map's popups
//    already use) with major areas as rows and the 5 busiest agencies as
//    columns, cell color intensity showing total complaint volume.
//  - A bar chart of complaint types for whichever cell was last clicked,
//    fetched on demand via the get_top_complaint_types_for_area tool --
//    the heatmap view only carries a total per area+agency pair, not a
//    type breakdown, so that has to be a separate, narrower query. Shows
//    the top N types by volume, unless one or more types are checked in
//    the sidebar's Complaint type filter, in which case it shows exactly
//    those (ignoring N), same priority rule as Cards 4 and 5.
let areaAgencyChart = null;
// Set inside initAreaAgencyTypes() once the click handlers exist; lets the
// global Top N control (and the Complaint type filter) re-run the
// currently-shown cell's chart at the new N/selection without needing to
// click the cell again. Tracks the last-clicked cell so there's something
// to re-run against.
let refreshAreaAgencyDetail = null;
let lastAreaAgencySelection = null;
async function initAreaAgencyTypes() {
  const rows = await getJSON("/api/dashboard/area_agency_heatmap");

  const totalsByAgency = new Map();
  const totalsByArea = new Map();
  rows.forEach((r) => {
    totalsByAgency.set(r.agency, (totalsByAgency.get(r.agency) || 0) + r.complaint_count);
    totalsByArea.set(r.nyc_major_area, (totalsByArea.get(r.nyc_major_area) || 0) + r.complaint_count);
  });

  const topAgencies = [...totalsByAgency.entries()].sort((a, b) => b[1] - a[1]).slice(0, 5).map(([a]) => a);
  const areasByVolume = [...totalsByArea.entries()].sort((a, b) => b[1] - a[1]).map(([a]) => a);

  const cellValue = new Map(); // "area||agency" -> count
  rows.forEach((r) => cellValue.set(`${r.nyc_major_area}||${r.agency}`, r.complaint_count));
  const maxCell = Math.max(...rows.map((r) => r.complaint_count));

  const labelEl = document.getElementById("area-agency-detail-label");

  async function showDetail(area, agency) {
    lastAreaAgencySelection = { area, agency };
    const n = currentGlobalTopN();
    const selectedTypes = currentGlobalTypes();
    labelEl.textContent = `Loading ${area} × ${agency}...`;
    const params = new URLSearchParams({ nyc_major_area: area, agency });
    if (selectedTypes.length) selectedTypes.forEach((t) => params.append("types", t));
    else params.set("limit", n);
    let typeRows;
    try {
      typeRows = await getJSON(`/api/area-complaint-types?${params.toString()}`);
    } catch (err) {
      labelEl.textContent = `Couldn't load complaint types: ${err.message}`;
      return;
    }
    labelEl.textContent = selectedTypes.length
      ? `Selected complaint types: ${area} × ${agency}`
      : `Top ${n} complaint types: ${area} × ${agency}`;
    const data = {
      labels: typeRows.map((t) => t.complaint_type),
      datasets: [{ label: "Complaints", data: typeRows.map((t) => t.total_complaints), backgroundColor: ACCENT, borderRadius: 4, categoryPercentage: 0.7 }],
    };
    if (areaAgencyChart) {
      areaAgencyChart.data = data;
      areaAgencyChart.update();
    } else {
      areaAgencyChart = new Chart(document.getElementById("chart-area-agency-types"), {
        type: "bar",
        data,
        options: {
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            y: { ticks: { callback: formatNumber }, grid: { color: GRIDLINE } },
            x: { grid: { display: false } },
          },
        },
      });
    }
  }

  const table = document.getElementById("area-agency-table");
  let html = `<thead><tr><th>NYC Major Area</th>${topAgencies.map((a) => `<th>${a}</th>`).join("")}</tr></thead><tbody>`;
  areasByVolume.forEach((area) => {
    html += `<tr><td>${area}</td>`;
    topAgencies.forEach((agency) => {
      const count = cellValue.get(`${area}||${agency}`) || 0;
      const bg = count ? blueRampColor(count, maxCell) : "transparent";
      html += `<td class="heatmap-cell" style="background:${bg}" data-area="${area}" data-agency="${agency}" tabindex="0" role="button">${count ? formatNumber(count) : ""}</td>`;
    });
    html += "</tr>";
  });
  html += "</tbody>";
  table.innerHTML = html;

  table.querySelectorAll(".heatmap-cell").forEach((cell) => {
    cell.addEventListener("click", () => showDetail(cell.dataset.area, cell.dataset.agency));
    cell.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        showDetail(cell.dataset.area, cell.dataset.agency);
      }
    });
  });

  refreshAreaAgencyDetail = () => {
    if (lastAreaAgencySelection) showDetail(lastAreaAgencySelection.area, lastAreaAgencySelection.agency);
  };
}

// ---------- Hotspot Region Analysis (reuses bottleneck data) ----------
// Now merged into the Drill-down Filters card at the top of the page.
// bottleneckRows stays the shared, unfiltered source (see Card 6) -- this
// just scopes what it displays to the checked global borough(s) (OR'd
// together), without mutating that shared array. The "Show top N" dropdown
// next to the section heading defaults to 3, and is independent of the
// global Top N control (which only covers complaint types, not regions).
let hotspotTopN = 3;
function initHotspots() {
  renderHotspots([], hotspotTopN);
  const topnSelect = document.getElementById("hotspot-topn");
  if (topnSelect) {
    topnSelect.addEventListener("change", () => {
      hotspotTopN = Number(topnSelect.value);
      renderHotspots(currentGlobalBoroughs(), hotspotTopN);
    });
  }
}
function renderHotspots(activeBoroughs = [], n = hotspotTopN) {
  const scoped = activeBoroughs.length ? bottleneckRows.filter((r) => activeBoroughs.includes(r.borough)) : bottleneckRows;
  const top10 = [...scoped].sort((a, b) => b.total_complaints - a.total_complaints).slice(0, n);
  const html = top10
    .map(
      (r) => `<li>
        <div class="hotspot-content">
          <div class="hotspot-heading">
            <span class="hotspot-area">${r.nyc_major_area}</span>
            <span class="hotspot-borough" style="color:${BOROUGH_COLORS[r.borough] || INK_MUTED}">${r.borough}</span>
          </div>
          <span class="hotspot-stats">${formatNumber(r.total_complaints)} complaints &middot; ${r.median_resolution_hours}h median &middot; ${r.top_complaint_type}</span>
        </div>
      </li>`
    )
    .join("");
  document.getElementById("hotspot-list").innerHTML = html || `<p class="card-note">No areas match this filter.</p>`;
}

// ---------- Card 12: Drill-down Filters ----------
async function initFilters() {
  const boroughSelect = document.getElementById("filter-borough");
  const areaSelect = document.getElementById("filter-major-area");
  const typeSelect = document.getElementById("filter-complaint-type");
  const resultEl = document.getElementById("filter-result");

  BOROUGHS.forEach((b) => {
    const opt = document.createElement("option");
    opt.value = b;
    opt.textContent = b;
    boroughSelect.appendChild(opt);
  });

  // Borough -> major-area lookup, built from bottleneck_analysis (already
  // carries both fields per row) so the Major Area dropdown can be scoped
  // to whichever borough is currently selected.
  const areasByBorough = new Map();
  bottleneckRows.forEach((r) => {
    if (!areasByBorough.has(r.borough)) areasByBorough.set(r.borough, new Set());
    areasByBorough.get(r.borough).add(r.nyc_major_area);
  });
  const allAreas = [...new Set(bottleneckRows.map((r) => r.nyc_major_area))].sort();

  function populateAreaOptions(borough) {
    const previousValue = areaSelect.value;
    const areas = borough ? [...(areasByBorough.get(borough) || [])].sort() : allAreas;
    areaSelect.innerHTML =
      '<option value="">All</option>' + areas.map((a) => `<option value="${a}">${a}</option>`).join("");
    areaSelect.value = areas.includes(previousValue) ? previousValue : "";
  }

  populateAreaOptions("");

  const types = [...new Set(dayNightRows.map((r) => r.complaint_type))].sort();
  types.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t;
    opt.textContent = t;
    typeSelect.appendChild(opt);
  });

  async function refresh() {
    const params = new URLSearchParams({
      borough: boroughSelect.value,
      major_area: areaSelect.value,
      complaint_type: typeSelect.value,
    });
    resultEl.classList.add("is-loading");
    resultEl.textContent = "Loading...";
    const data = await getJSON(`/api/stats?${params.toString()}`);
    const activeFilters = Object.entries(data.filters).filter(([, v]) => v);
    const filterText = activeFilters.length ? activeFilters.map(([k, v]) => `${k.replace("_", " ")} = ${v}`).join(", ") : "no filters";
    resultEl.textContent = `${formatNumber(data.count)} complaints match ${filterText}.`;
    resultEl.classList.remove("is-loading");
  }

  boroughSelect.addEventListener("change", () => {
    populateAreaOptions(boroughSelect.value);
    refresh();
  });
  [areaSelect, typeSelect].forEach((el) => el.addEventListener("change", refresh));

  // Wired up for card 2's bar-click interaction: selecting a borough there
  // drives this exact same dropdown + refresh path a manual selection would.
  selectBoroughFilter = (borough) => {
    boroughSelect.value = borough;
    populateAreaOptions(borough);
    refresh();
    document.getElementById("card-filters").scrollIntoView({ behavior: "smooth", block: "center" });
  };

  // Same idea, but also pins the Major Area dropdown -- used by the map
  // card's popup "View in filters" button.
  selectAreaFilter = (borough, area) => {
    boroughSelect.value = borough;
    populateAreaOptions(borough);
    areaSelect.value = area;
    refresh();
    document.getElementById("card-filters").scrollIntoView({ behavior: "smooth", block: "center" });
  };
}

// ---------- Global filter bar (top of dashboard) ----------
// Borough and Complaint type are both multi-select checkbox dropdowns
// (not single-choice <select>s) and drive every card whose backing view
// has a matching column, not just Top Complaint Types + the live count.
// Checking one or more boroughs/types literally narrows each card down to
// just those (not a fade/highlight):
//  - Borough (has a borough column): Card 2 (volume) shows just the
//    checked boroughs' bars, Card 3 (seasonal) shows just their lines,
//    Card 3b (year-over-year) re-queries scoped to them, Card 6
//    (bottleneck) scopes its bubbles to them, Card 8 (map) shows just
//    their markers, Card 11 (hotspots) ranks within them only.
//  - Complaint type (has a complaint_type column): Card 5 (day/night)
//    shows exactly the checked type(s) side by side, in volume order.
//  - Top N: drives Card 5 (day/night)'s and Card 4's stacked complaint-
//    trend bars, plus Card 9's area x agency drill-down chart (re-runs the
//    last clicked cell at the new N) -- but on all three, an explicit
//    Complaint type selection always wins over Top N rather than the two
//    fighting for control: check one or more types and those three cards
//    show exactly those types, ignoring N entirely, until the selection is
//    cleared back to "All types". Card 6's bottleneck bubbles are the one
//    exception -- Top N there ranks *areas*, not complaint types (each
//    bubble is one area, not one type), so there's no type dimension for
//    the Complaint type filter to take priority over in that chart.
// One card can't respond to either global filter and is left as-is on
// purpose: Card 1 (kpi_summary is one aggregate row, no borough/type
// column). Card 4 also ignores the global Borough filter specifically
// (complaint-trends has no borough column to filter on).
// Requires dayNightRows (for the complaint-type list) and bottleneckRows to
// already be loaded, so this is called from main() after initDayNight()
// and initBottleneck().
let globalSelectedBoroughs = [];
let globalSelectedTypes = [];
function currentGlobalBoroughs() {
  return globalSelectedBoroughs;
}
function currentGlobalTopN() {
  return Number(document.getElementById("gf-topn")?.value) || 10;
}
function currentGlobalTypes() {
  return globalSelectedTypes;
}
function bindGlobalFilters() {
  const topnSelect = document.getElementById("gf-topn");

  const types = [...new Set(dayNightRows.map((r) => r.complaint_type))].sort();

  let currentN = Number(topnSelect.value) || 10;

  function applyBoroughEverywhere() {
    const boroughs = globalSelectedBoroughs;
    renderBoroughVolume(boroughs);
    renderSeasonalTrends(seasonalCurrentView, boroughs);
    initYearlyTrends(boroughs);
    renderBottleneck(boroughs, currentN);
    renderHotspots(boroughs, hotspotTopN);
    if (applyMapBoroughFilter) applyMapBoroughFilter(boroughs);
  }

  // Re-runs every card whose Top N is subordinate to the Complaint type
  // selection (see the comment block above) -- called both when the
  // checkboxes change and when Top N itself changes, since either one can
  // move the effective result even though only one of them "wins".
  function applyTypeAndTopNEverywhere() {
    renderDayNight(globalSelectedTypes, currentN);
    renderTemperature(currentN, globalSelectedTypes);
    if (refreshAreaAgencyDetail) refreshAreaAgencyDetail();
  }

  topnSelect.addEventListener("change", () => {
    currentN = Number(topnSelect.value);
    applyTypeAndTopNEverywhere();
    renderBottleneck(globalSelectedBoroughs, currentN);
  });

  bindCheckboxMultiSelect("gf-borough", BOROUGHS, (sel) => {
    globalSelectedBoroughs = sel;
    applyBoroughEverywhere();
  }, { searchable: false, allLabel: "All boroughs" });

  bindCheckboxMultiSelect("gf-complaint-type", types, (sel) => {
    globalSelectedTypes = sel;
    applyTypeAndTopNEverywhere();
  }, { searchable: true, allLabel: "All types" });
}

// Generic checkbox-dropdown multi-select, shared by the Complaint type
// filter (searchable, ~190 items) and the Borough filter (fixed 5-item
// list, no search needed). `idPrefix` must match a family of HTML ids:
// `${idPrefix}-toggle`, `-panel`, `-list`, `-summary`, `-selectall`,
// `-clear`, and (only when `searchable`) `-search`.
function bindCheckboxMultiSelect(idPrefix, items, onChange, { searchable = true, allLabel = "All" } = {}) {
  const toggleBtn = document.getElementById(`${idPrefix}-toggle`);
  const panel = document.getElementById(`${idPrefix}-panel`);
  const searchInput = searchable ? document.getElementById(`${idPrefix}-search`) : null;
  const listEl = document.getElementById(`${idPrefix}-list`);
  const summaryEl = document.getElementById(`${idPrefix}-summary`);
  const selectAllBtn = document.getElementById(`${idPrefix}-selectall`);
  const clearBtn = document.getElementById(`${idPrefix}-clear`);
  if (!toggleBtn || !panel) return;

  let selected = [];

  function visibleItems() {
    if (!searchInput) return items;
    const q = searchInput.value.trim().toLowerCase();
    return q ? items.filter((t) => t.toLowerCase().includes(q)) : items;
  }

  function updateSummary() {
    if (selected.length === 0) summaryEl.textContent = allLabel;
    else if (selected.length === 1) summaryEl.textContent = selected[0];
    else summaryEl.textContent = `${selected.length} selected`;
  }

  function renderList() {
    const visible = visibleItems();
    listEl.innerHTML =
      visible
        .map((t, i) => {
          const id = `${idPrefix}-opt-${i}`;
          const checked = selected.includes(t) ? "checked" : "";
          const escaped = t.replace(/&/g, "&amp;").replace(/</g, "&lt;");
          return `<label class="ms-option" for="${id}">
            <input type="checkbox" id="${id}" data-value="${escaped}" ${checked}>
            <span>${escaped}</span>
          </label>`;
        })
        .join("") || `<p class="ms-empty">No matches.</p>`;
  }

  function openPanel() {
    panel.hidden = false;
    toggleBtn.setAttribute("aria-expanded", "true");
    if (searchInput) searchInput.value = "";
    renderList();
    (searchInput || toggleBtn).focus();
  }
  function closePanel() {
    panel.hidden = true;
    toggleBtn.setAttribute("aria-expanded", "false");
  }

  toggleBtn.addEventListener("click", () => {
    if (panel.hidden) openPanel();
    else closePanel();
  });
  document.addEventListener("click", (e) => {
    if (panel.hidden) return;
    if (!panel.contains(e.target) && !toggleBtn.contains(e.target)) closePanel();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !panel.hidden) closePanel();
  });

  if (searchInput) searchInput.addEventListener("input", renderList);

  listEl.addEventListener("change", (e) => {
    const cb = e.target;
    if (cb.tagName !== "INPUT") return;
    const value = cb.dataset.value;
    if (cb.checked) {
      if (!selected.includes(value)) selected.push(value);
    } else {
      selected = selected.filter((v) => v !== value);
    }
    updateSummary();
    onChange(selected);
  });

  selectAllBtn.addEventListener("click", () => {
    visibleItems().forEach((t) => {
      if (!selected.includes(t)) selected.push(t);
    });
    renderList();
    updateSummary();
    onChange(selected);
  });
  clearBtn.addEventListener("click", () => {
    selected = [];
    renderList();
    updateSummary();
    onChange(selected);
  });
}

// ---------- Ask bar (top of dashboard) ----------
let askChart = null;
function bindAsk() {
  const form = document.getElementById("ask-form");
  const input = document.getElementById("ask-input");
  const resultPanel = document.getElementById("ask-result");
  const answerEl = document.getElementById("ask-answer");
  const chartWrap = document.getElementById("ask-chart-wrap");

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const question = input.value.trim();
    if (!question) return;

    resultPanel.hidden = false;
    answerEl.classList.add("is-loading");
    answerEl.textContent = "Thinking...";
    chartWrap.hidden = true;

    let data;
    try {
      data = await getJSON(`/api/ask?question=${encodeURIComponent(question)}`);
    } catch (err) {
      answerEl.textContent = `Couldn't get an answer: ${err.message}`;
      answerEl.classList.remove("is-loading");
      return;
    }

    answerEl.textContent = data.answer;
    answerEl.classList.remove("is-loading");

    // "How fast do complaints resolve in X?" style questions come back with
    // a median-resolution-hours breakdown per borough instead of a raw
    // complaint count -- same borough color mapping as the default chart
    // (so it still reads as "the borough chart"), just with an hour-
    // formatted value axis and sorted fastest-to-slowest by the backend.
    if (data.breakdown_type === "resolution_time") {
      const rows = (data.resolution_by_borough || []).filter((r) => r.median_resolution_hours !== null);
      if (!rows.length) return;
      chartWrap.hidden = false;
      renderAskChart(
        {
          labels: rows.map((r) => r.borough),
          datasets: [
            {
              label: "Median resolution (hours)",
              data: rows.map((r) => r.median_resolution_hours),
              backgroundColor: rows.map((r) => BOROUGH_COLORS[r.borough] || INK_MUTED),
              borderRadius: 4,
              categoryPercentage: 0.7,
            },
          ],
        },
        "y",
        { valueFormatter: (v) => `${Number(v).toFixed(1)}h` }
      );
      return;
    }

    // "Which day is X loudest?" style questions come back with a
    // day-of-week breakdown instead of the original borough breakdown --
    // rendered as vertical bars (days read left-to-right) with weekends
    // picked out in a warmer color, echoing the Poisson-regression finding
    // elsewhere in this project that weekends run loudest.
    if (data.breakdown_type === "day_of_week") {
      const rows = data.counts_by_day || [];
      if (!rows.length) return;
      chartWrap.hidden = false;
      const WEEKEND_DAYS = new Set(["Saturday", "Sunday"]);
      renderAskChart(
        {
          labels: rows.map((r) => r.day_of_week),
          datasets: [
            {
              label: "Complaints",
              data: rows.map((r) => r.count),
              backgroundColor: rows.map((r) => (WEEKEND_DAYS.has(r.day_of_week) ? CATEGORICAL[2] : ACCENT)),
              borderRadius: 4,
              categoryPercentage: 0.6,
            },
          ],
        },
        "x"
      );
      return;
    }


    const rows = data.counts_by_borough || [];
    if (!rows.length) return;
    chartWrap.hidden = false;
    renderAskChart(
      {
        labels: rows.map((r) => r.borough),
        datasets: [
          {
            label: "Complaints",
            data: rows.map((r) => r.count),
            backgroundColor: rows.map((r) => BOROUGH_COLORS[r.borough] || INK_MUTED),
            borderRadius: 4,
            categoryPercentage: 0.7,
          },
        ],
      },
      "y"
    );
  });
}

// Builds (or rebuilds) the Ask bar's chart. Rebuilt from scratch each time
// rather than mutating an existing instance's `.data`, since consecutive
// questions can switch orientation (day-of-week's vertical bars vs.
// borough's horizontal bars) -- Chart.js doesn't cleanly support flipping
// indexAxis on a live chart, and re-creating is cheap for a once-per-
// question interaction like this.
function renderAskChart(chartData, indexAxis, { valueFormatter = formatNumber } = {}) {
  if (askChart) {
    askChart.destroy();
    askChart = null;
  }
  const valueScale = { ticks: { callback: valueFormatter }, grid: { color: GRIDLINE } };
  const categoryScale = { grid: { display: false } };
  const scales = indexAxis === "y" ? { x: valueScale, y: categoryScale } : { y: valueScale, x: categoryScale };
  askChart = new Chart(document.getElementById("chart-ask"), {
    type: "bar",
    data: chartData,
    options: {
      indexAxis,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales,
    },
  });
}

// ---------- Dataset toggle (2025 / Till Now) ----------
// A real page reload rather than an in-place refetch -- several pieces of
// the dashboard (the Leaflet map, the filter <select> option lists) build
// themselves once on load and aren't safely re-runnable without tearing
// down first, so switching datasets just re-navigates with ?dataset=... in
// the URL and lets the normal boot sequence rebuild everything clean.
function bindDatasetToggle() {
  const buttons = document.querySelectorAll("#dataset-toggle .toggle-btn");
  buttons.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.dataset === DATASET);
    btn.addEventListener("click", () => {
      if (btn.dataset.dataset === DATASET) return;
      const url = new URL(window.location.href);
      if (btn.dataset.dataset === "all") {
        url.searchParams.delete("dataset");
      } else {
        url.searchParams.set("dataset", btn.dataset.dataset);
      }
      window.location.href = url.toString();
    });
  });
}

// ---------- Sidebar "Jump to" nav: highlight the section in view ----------
// Two mechanisms layered together: an IntersectionObserver keeps the link
// synced with whatever section is actually scrolled into view (so it stays
// correct even if the user scrolls with the wheel, not just by clicking a
// link), and the click handler marks the target active immediately plus
// triggers a brief pop animation, so clicking gives instant feedback
// instead of waiting on the scroll to catch up.
function bindSidebarNav() {
  const links = Array.from(document.querySelectorAll(".sidebar-nav a"));
  if (!links.length) return;

  const linkByTargetId = new Map(links.map((a) => [a.getAttribute("href").slice(1), a]));
  const targets = links
    .map((a) => document.getElementById(a.getAttribute("href").slice(1)))
    .filter(Boolean);

  function setActive(link) {
    links.forEach((a) => a.classList.remove("active"));
    if (!link) return;
    link.classList.add("active");
    link.classList.remove("nav-pop");
    // Force a reflow so re-adding the class restarts the animation even
    // when clicking the same link's neighbor back and forth quickly.
    void link.offsetWidth;
    link.classList.add("nav-pop");
  }

  // Flashes the destination card with a gold pop-in, then leaves it in a
  // steady gold-ringed "selected" state that persists until a different
  // Jump To link is clicked (rather than fading after a fixed delay) --
  // so it stays clear which card you jumped to for as long as you're
  // looking at it.
  let flashTimer = null;
  let activeCardEl = null;
  function flashCard(el) {
    if (!el) return;
    if (activeCardEl && activeCardEl !== el) {
      activeCardEl.classList.remove("card-jump-flash", "card-jump-active");
    }
    window.clearTimeout(flashTimer);
    el.classList.remove("card-jump-flash");
    void el.offsetWidth;
    el.classList.add("card-jump-flash", "card-jump-active");
    activeCardEl = el;
    flashTimer = window.setTimeout(() => {
      el.classList.remove("card-jump-flash");
    }, 700);
  }

  let suppressObserver = false;
  links.forEach((a) => {
    a.addEventListener("click", () => {
      setActive(a);
      flashCard(document.getElementById(a.getAttribute("href").slice(1)));
      // Ignore the observer's own updates for a moment while the smooth
      // scroll is still animating toward the target, so it doesn't flicker
      // to an intermediate section passed through along the way.
      suppressObserver = true;
      window.clearTimeout(a._navSuppressTimer);
      a._navSuppressTimer = window.setTimeout(() => {
        suppressObserver = false;
      }, 700);
    });
  });

  const observer = new IntersectionObserver(
    (entries) => {
      if (suppressObserver) return;
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          setActive(linkByTargetId.get(entry.target.id));
        }
      });
    },
    { rootMargin: "-45% 0px -50% 0px", threshold: 0 }
  );
  targets.forEach((el) => observer.observe(el));
}

// ---------- About modal ----------
function bindAboutModal() {
  const btn = document.getElementById("about-btn");
  const modal = document.getElementById("about-modal");
  const closeBtn = document.getElementById("about-close-btn");
  if (!btn || !modal || !closeBtn) return;

  let lastFocused = null;
  function open() {
    lastFocused = document.activeElement;
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    closeBtn.focus();
  }
  function close() {
    modal.hidden = true;
    document.body.style.overflow = "";
    if (lastFocused) lastFocused.focus();
  }

  btn.addEventListener("click", open);
  closeBtn.addEventListener("click", close);
  // Clicking the dimmed backdrop (not the panel itself) also closes it.
  modal.addEventListener("click", (e) => {
    if (e.target === modal) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !modal.hidden) close();
  });
}

// ---------- Boot ----------
async function main() {
  bindDatasetToggle();
  bindSidebarNav();
  bindAboutModal();
  bindAsk();
  if (STATIC_MODE) {
    const { first, last } = await staticApi.meta();
    document.getElementById("snapshot-note").textContent = ` Saved data, ${first} to ${last}.`;
  }
  await initKpiSummary();
  await initBoroughVolume();
  await initSeasonalTrends();
  await initYearlyTrends();
  await initTemperature();
  await initDayNight();
  await initBottleneck();
  await initAreaMap();
  await initAreaAgencyTypes();
  initHotspots();
  await initFilters();
  bindGlobalFilters();
}

main().catch((err) => {
  console.error(err);
  document.body.insertAdjacentHTML(
    "afterbegin",
    `<div class="fatal-error">Failed to load dashboard data: ${err.message}.${STATIC_MODE ? "" : ` Is the bridge running at ${API_BASE}?`}</div>`
  );
});
