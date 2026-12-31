// =================================================================
// dashboard/static-api.js -- lets the dashboard run on GitHub Pages.
//
// On your own computer the dashboard calls the live bridge. Anywhere else
// there is no bridge, so this file answers the same requests from the JSON
// files that scripts/export_static.py saved in dashboard/data/.
// Add ?static=1 to the address to try this mode locally.
//
// The Ask bar logic mirrors /api/ask in nyc311_mcp_bridge.py. Keep the two
// in step.
// =================================================================
const STATIC_MODE =
  !["localhost", "127.0.0.1", ""].includes(window.location.hostname) ||
  new URLSearchParams(window.location.search).has("static");

const staticApi = (() => {
  const files = new Map();
  function load(name) {
    if (!files.has(name)) {
      const request = fetch(`data/${name}.json`).then((res) => {
        if (!res.ok) throw new Error(`data/${name}.json -> HTTP ${res.status}`);
        return res.json();
      });
      request.catch(() => files.delete(name)); // allow a retry
      files.set(name, request);
    }
    return files.get(name);
  }
  // with no data after 2025, both datasets share one set of files
  async function loadFor(kind, dataset) {
    const meta = await load("meta");
    return load(`${kind}-${dataset === "2025" && !meta.only2025 ? "2025" : "all"}`);
  }

  const add = (map, key, n) => map.set(key, (map.get(key) || 0) + n);
  const ranked = (map) => [...map].sort((a, b) => b[1] - a[1]);

  // ---------- dashboard cards ----------
  function yearlyTrends(data, params) {
    const boroughs = params.getAll("boroughs").map((b) => b.toUpperCase());
    const totals = new Map();
    for (const [year, month, borough, n] of data.yearly) {
      if (!boroughs.length || boroughs.includes(borough)) add(totals, year * 100 + month, n);
    }
    return [...totals]
      .sort((a, b) => a[0] - b[0])
      .map(([key, n]) => ({ year: Math.floor(key / 100), month: key % 100, complaint_count: n }));
  }

  function complaintTrends(data, params) {
    let types = params.getAll("types");
    if (!types.length) {
      const totals = new Map();
      for (const [, t, n] of data.trends) add(totals, data.types[t], n);
      types = ranked(totals).slice(0, Number(params.get("top_n")) || 3).map(([t]) => t);
    }
    return data.trends
      .filter(([, t]) => types.includes(data.types[t]))
      .sort((a, b) => a[0] - b[0])
      .map(([month, t, n]) => ({
        complaint_month: month,
        complaint_type: data.types[t],
        complaint_count: n,
        avg_monthly_temp: data.temps[month],
      }));
  }

  function areaComplaintTypes(data, params) {
    const area = params.get("nyc_major_area");
    const agency = params.get("agency");
    const types = params.getAll("types");
    const totals = new Map();
    for (const [, a, t, g, n] of data.cube) {
      if (data.areas[a] !== area) continue;
      if (agency && data.agencies[g] !== agency) continue;
      if (types.length && !types.includes(data.types[t])) continue;
      add(totals, data.types[t], n);
    }
    const rows = ranked(totals);
    return (types.length ? rows : rows.slice(0, Number(params.get("limit")) || 5)).map(
      ([complaint_type, total_complaints]) => ({ complaint_type, total_complaints })
    );
  }

  function stats(data, params, dataset) {
    const borough = params.get("borough");
    const area = params.get("major_area");
    const type = params.get("complaint_type");
    let count = 0;
    for (const [b, a, t, , n] of data.cube) {
      if (borough && data.boroughs[b] !== borough.toUpperCase()) continue;
      if (area && data.areas[a] !== area) continue;
      if (type && data.types[t] !== type) continue;
      count += n;
    }
    return { filters: { borough, major_area: area, complaint_type: type, dataset }, count };
  }

  // ---------- Ask bar ----------
  const DAY_INTENT = /\bday(s)?\b|weekday|weekend/i;
  const RESOLUTION_INTENT =
    /how (fast|quickly|long)|resolution time|response time|\bresolve(d)?\b|\bresolving\b/i;
  const BOROUGH_STEMS = {
    BRONX: "bronx", BROOKLYN: "brooklyn", MANHATTAN: "manhat", QUEENS: "queens", "STATEN ISLAND": "staten",
  };
  const IGNORED_WORDS = new Set(
    ("how fast fastest quickly quick long day days which what when where who why is are do does did the a an in of " +
      "for to on at about resolve resolved resolving resolution response time times complaint complaints most least " +
      "top many borough boroughs area areas has have had bronx brooklyn manhattan manhatten queens staten island nyc"
    ).split(" ")
  );
  const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const title = (s) => s.toLowerCase().replace(/\b[a-z]/g, (c) => c.toUpperCase());

  // Same model as embed_complaints.py, running in the visitor's browser.
  // About 25 MB, downloaded on the first question and then cached.
  let embedder = null;
  function getEmbedder() {
    if (!embedder) {
      embedder = import("https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.8.1").then(({ pipeline }) =>
        pipeline("feature-extraction", "Xenova/all-MiniLM-L6-v2", { dtype: "q8" })
      );
      embedder.catch(() => (embedder = null));
    }
    return embedder;
  }

  async function matchByMeaning(data, topic) {
    const embed = await getEmbedder();
    const { data: q } = await embed(topic, { pooling: "mean", normalize: true });
    const bytes = Uint8Array.from(atob(data.vectors), (c) => c.charCodeAt(0));
    const vectors = new Float32Array(bytes.buffer);
    const size = q.length;
    return data.details
      .slice(0, data.searchable)
      .map((_, i) => {
        let distance = 0;
        for (let j = 0; j < size; j++) distance += (vectors[i * size + j] - q[j]) ** 2;
        return [i, distance];
      })
      .sort((a, b) => a[1] - b[1])
      .slice(0, 5)
      .map(([i]) => i);
  }

  // used only if the model can't be downloaded
  function matchByWord(data, topic) {
    const stem = (w) => (w.length > 4 ? w.replace(/(ies|es|s|y|ing)$/, "") : w);
    const words = topic.split(" ").map(stem);
    return data.details
      .slice(0, data.searchable)
      .map((d, i) => {
        const inDetail = (d.toLowerCase().match(/[a-z']+/g) || []).map(stem);
        return [i, words.filter((w) => inDetail.includes(w)).length];
      })
      .filter(([, score]) => score > 0)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5)
      .map(([i]) => i);
  }

  function medianFromBins(bins, binSize) {
    const sorted = [...bins].sort((a, b) => a[0] - b[0]);
    const total = sorted.reduce((sum, [, n]) => sum + n, 0);
    let seen = 0;
    for (const [bin, n] of sorted) {
      seen += n;
      if (seen >= total / 2) return { hours: Math.exp((bin + 0.5) * binSize), total };
    }
    return { hours: null, total };
  }

  function resolutionByBorough(data, matched) {
    if (!matched) {
      return data.medians.map(([borough, hours, count]) => ({ borough, median_resolution_hours: hours, count }));
    }
    const byBorough = new Map();
    for (const [d, b, flat] of data.hist) {
      if (!matched.includes(d)) continue;
      if (!byBorough.has(b)) byBorough.set(b, new Map());
      for (let i = 0; i < flat.length; i += 2) add(byBorough.get(b), flat[i], flat[i + 1]);
    }
    return [...byBorough]
      .map(([b, bins]) => {
        const { hours, total } = medianFromBins(bins, data.bin);
        return { borough: data.boroughs[b], median_resolution_hours: Math.round(hours * 100) / 100, count: total };
      })
      .sort((a, b) => a.median_resolution_hours - b.median_resolution_hours);
  }

  async function ask(question) {
    const data = await loadFor("ask", /\b2025\b/.test(question) ? "2025" : "all");
    const lowered = question.toLowerCase();
    const borough = Object.keys(BOROUGH_STEMS).find((b) => lowered.includes(BOROUGH_STEMS[b])) || null;
    const topic = (lowered.match(/[a-z']+/g) || []).filter((w) => !IGNORED_WORDS.has(w)).join(" ");

    let matched = null; // null means every complaint type
    let note = "";
    if (topic) {
      try {
        matched = await matchByMeaning(data, topic);
      } catch (err) {
        console.warn("Search model unavailable, matching by word instead:", err);
        matched = matchByWord(data, topic);
        note = " (Matched by keyword, because the search model could not load.)";
      }
    }
    const result = {
      question,
      borough,
      matched_complaint_types: (matched || []).map((i) => data.details[i]),
    };
    if (matched && !matched.length) {
      return { ...result, breakdown_type: "borough", counts_by_borough: [],
        answer: `No matching complaints found for "${question}".${note}` };
    }

    if (RESOLUTION_INTENT.test(question)) {
      const rows = resolutionByBorough(data, matched);
      const about = matched ? "about " : ""; // binned medians, within about 1%
      const show = (r) => `${about}${r.median_resolution_hours.toFixed(2)}h`;
      let answer = "No resolution-time data found.";
      if (borough) {
        const row = rows.find((r) => r.borough === borough);
        answer = row
          ? `${title(borough)}: median resolution time is ${show(row)}.`
          : `No resolution-time data found for ${title(borough)}.`;
      } else if (rows.length) {
        const slowest = rows[rows.length - 1];
        answer = `Fastest: ${title(rows[0].borough)} (${show(rows[0])}). Slowest: ${title(slowest.borough)} (${show(slowest)}).`;
      }
      return { ...result, breakdown_type: "resolution_time", resolution_by_borough: rows, answer: answer + note };
    }

    const inScope = data.days.filter(([d]) => !matched || matched.includes(d));
    if (DAY_INTENT.test(question)) {
      const counts = Array(7).fill(0);
      for (const [, b, dow, n] of inScope) {
        if (!borough || data.boroughs[b] === borough) counts[dow - 1] += n;
      }
      const top = counts.indexOf(Math.max(...counts));
      const where = borough ? ` in ${title(borough)}` : "";
      const answer = counts[top]
        ? `${DAYS[top]} has the most${where} with ${counts[top].toLocaleString("en-US")} complaints.`
        : `No day-of-week data found${where}.`;
      return { ...result, breakdown_type: "day_of_week", answer: answer + note,
        counts_by_day: DAYS.map((day_of_week, i) => ({ day_of_week, count: counts[i] })) };
    }

    const totals = new Map();
    for (const [, b, , n] of inScope) add(totals, data.boroughs[b], n);
    const rows = ranked(totals).map(([name, count]) => ({ borough: name, count }));
    const answer = rows.length
      ? `${title(rows[0].borough)} has the most with ${rows[0].count.toLocaleString("en-US")} complaints.`
      : `No matching complaints found for "${question}".`;
    return { ...result, breakdown_type: "borough", counts_by_borough: rows, answer: answer + note };
  }

  // ---------- routing ----------
  async function get(path, dataset) {
    const url = new URL(path, "http://static.local");
    const params = url.searchParams;
    if (url.pathname === "/api/ask") return ask(params.get("question"));

    const data = await loadFor("dashboard", dataset);
    if (url.pathname.startsWith("/api/dashboard/")) {
      const rows = data.views[url.pathname.split("/").pop()];
      if (rows) return rows;
    }
    if (url.pathname === "/api/yearly-trends") return yearlyTrends(data, params);
    if (url.pathname === "/api/complaint-trends") return complaintTrends(data, params);
    if (url.pathname === "/api/area-complaint-types") return areaComplaintTypes(data, params);
    if (url.pathname === "/api/stats") return stats(data, params, dataset);
    throw new Error(`${path} is not available in the public version`);
  }
  return { get, meta: () => load("meta") };
})();
