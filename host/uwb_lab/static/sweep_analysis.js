// Sweep analysis: compares the combinations of one sweep (data from /api/sweeps/{id}/analysis).
// The ranking, verdict and grid functions are pure so they run under Node (see experiment_analysis.test.cjs).
const SWEEP_TIE_Z = 1.96;
const SWEEP_DEFAULT_METRIC = "sigma_1s_mm";
// Metric columns of the scoreboard; the ranked ones are the server's METRICS, these only add context.
const SWEEP_EXTRA_COLUMNS = [
  {key: "run_scatter_mm", label: "Run-to-run", unit: "mm", hint: "Spread of the per-run mean residual: how repeatable the bias is from one run to the next. Blank with a single run."},
  {key: "outlier_pct", label: "Outliers", unit: "%", hint: "Share of readings further than 5 robust σ from their run's median."},
];
const SWEEP_SCOREBOARD = ["sigma_1s_mm", "sigma_mm", "rmse_mm", "bias_mm", "run_scatter_mm", "outlier_pct", "yield_pct", "rx_power_dbm"];

function sweepValue(row, key) {
  const value = row[key];
  return Number.isFinite(value) ? value : null;
}

function formatSweepValue(value, metric) {
  if (!Number.isFinite(value)) return "—";
  const sign = metric.key === "bias_mm" && value > 0 ? "+" : "";
  if (metric.unit === "mm") return sign + (Math.abs(value) < 10 ? value.toFixed(2) : Math.abs(value) < 100 ? value.toFixed(1) : value.toFixed(0));
  if (metric.unit === "%") return `${value.toFixed(value < 10 ? 1 : 0)}`;
  return value.toFixed(1);
}

// Smaller score wins. A metric without a direction (RX power) lists the highest first.
function sweepScore(value, metric) {
  if (value === null) return null;
  if (metric.better === "low") return value;
  if (metric.better === "zero") return Math.abs(value);
  return -value;
}

// Two combinations are tied when their ratio is within the noise of both estimates (log metrics only).
function sweepTied(best, other, metric) {
  if (metric.kind !== "log" || !(best.value > 0) || !(other.value > 0)) return false;
  const error = Math.hypot(best.row.rel_se ?? Infinity, other.row.rel_se ?? Infinity);
  return Math.abs(Math.log(other.value / best.value)) <= SWEEP_TIE_Z * error;
}

// Combinations with a value, best first and flagged when tied with the best, then those without.
function sweepRanking(rows, metric) {
  const items = rows.map((row) => {
    const value = sweepValue(row, metric.key);
    return {row, value, score: sweepScore(value, metric), tied: false};
  });
  const ranked = items.filter((item) => item.score !== null).sort((a, b) => a.score - b.score || a.row.index - b.row.index);
  const best = ranked[0] || null;
  for (const item of ranked) item.tied = best !== null && item !== best && sweepTied(best, item, metric);
  return {ranked, unranked: items.filter((item) => item.score === null), best};
}

function sweepLevelLabel(factor, value) {
  return factor.levels.find((level) => level.value === value)?.label ?? "?";
}

function sweepSettingsText(data, row) {
  return data.factors.length ? data.factors.map((factor) => sweepLevelLabel(factor, row.settings[factor.key])).join(" · ") : row.label;
}

// The headline: best combination, the setting that moves the metric most, and the gap between best and worst.
function sweepVerdict(data, metric) {
  const ranking = sweepRanking(data.combinations, metric);
  const lever = (data.effects[metric.key] || [])[0] || null;
  const values = ranking.ranked.map((item) => item.value);
  const spread = values.length > 1
    ? metric.kind === "log" ? Math.max(...values) / Math.min(...values) : Math.max(...values) - Math.min(...values)
    : null;
  return {best: ranking.best, tied: ranking.ranked.filter((item) => item.tied).length, lever, spread};
}

// Two-factor table of the metric (the two factors that matter most); other varying factors are averaged.
function sweepGrid(data, metric) {
  const known = data.factors.map((factor) => factor.key);
  const matter = (data.effects[metric.key] || []).map((effect) => effect.factor).filter((key) => known.includes(key));
  const order = [...matter, ...known.filter((key) => !matter.includes(key))];
  const [rowKey, columnKey] = order;
  if (!columnKey) return null;
  const factor = (key) => data.factors.find((item) => item.key === key);
  const [rowFactor, columnFactor] = [factor(rowKey), factor(columnKey)];
  const cells = rowFactor.levels.map((rowLevel) => columnFactor.levels.map((columnLevel) => {
    const values = data.combinations
      .filter((row) => row.settings[rowKey] === rowLevel.value && row.settings[columnKey] === columnLevel.value)
      .map((row) => sweepValue(row, metric.key)).filter((value) => value !== null && (metric.kind !== "log" || value > 0));
    if (!values.length) return null;
    const mean = metric.kind === "log"
      ? Math.exp(values.reduce((sum, value) => sum + Math.log(value), 0) / values.length)
      : values.reduce((sum, value) => sum + value, 0) / values.length;
    return {value: mean, count: values.length};
  }));
  const scores = cells.flat().filter(Boolean).map((cell) => sweepScore(cell.value, metric));
  return {rowFactor, columnFactor, cells, lowScore: Math.min(...scores), highScore: Math.max(...scores)};
}

function sweepHeat(score, grid) {
  const span = grid.highScore - grid.lowScore;
  const worse = span > 0 ? (score - grid.lowScore) / span : 0;
  return `hsla(${Math.round(150 - 140 * worse)}, 55%, 42%, .45)`;
}

function startSweepAnalysisPanel({request, showError}) {
  const byId = (id) => document.getElementById(id);
  const node = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  const svg = (tag, attributes = {}, text = null) => {
    const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
    if (text !== null) element.textContent = text;
    return element;
  };
  let sweeps = [], selected = "", metricKey = SWEEP_DEFAULT_METRIC, data = null, generation = 0, watching = "";

  const metricOf = (key) => data.metrics.find((metric) => metric.key === key) ||
    SWEEP_EXTRA_COLUMNS.find((metric) => metric.key === key);

  function tile(strong, unit, caption, hint) {
    const element = node("div", null, "metric-tile");
    const value = node("dd", null, "metric-value");
    value.append(node("strong", strong), node("span", unit, "metric-unit"));
    const label = node("dt", caption);
    if (hint) label.title = hint;
    element.append(value, label);
    return element;
  }

  function renderVerdict(metric) {
    const verdict = sweepVerdict(data, metric);
    const tiles = [];
    if (verdict.best) {
      const tied = verdict.tied ? ` · ${verdict.tied} more within noise` : "";
      tiles.push(tile(sweepSettingsText(data, verdict.best.row), `${formatSweepValue(verdict.best.value, metric)} ${metric.unit}`,
        `${metric.better ? "Best" : "Highest"} by ${metric.label.toLowerCase()}${tied}`, metric.hint));
    }
    if (verdict.lever) {
      const factor = data.factors.find((item) => item.key === verdict.lever.factor);
      const span = metric.kind === "log" ? `×${verdict.lever.span.toFixed(2)}` : `${formatSweepValue(verdict.lever.span, metric)} ${metric.unit}`;
      tiles.push(tile(factor.title, `${Math.round(100 * verdict.lever.share)} % of the variation`,
        `Biggest lever · ${span} between its levels`,
        "Share of the variation between combinations that this setting alone explains (averaging the others). It describes this sweep, it is not a significance test."));
    }
    if (verdict.spread !== null) {
      const text = metric.kind === "log" ? `×${verdict.spread.toFixed(2)}` : `${formatSweepValue(verdict.spread, metric)}`;
      tiles.push(tile(text, metric.kind === "log" ? "worst / best" : metric.unit, "Spread across the combinations"));
    }
    byId("sweep-verdict").replaceChildren(...tiles);
  }

  function renderScoreboard(metric) {
    const ranking = sweepRanking(data.combinations, metric);
    const columns = SWEEP_SCOREBOARD.map(metricOf);
    const wrapper = node("div", null, "table-scroll");
    const table = node("table", null, "analysis-table sweep-table");
    const head = node("tr");
    head.append(node("th", "#"));
    for (const factor of data.factors) head.append(node("th", factor.title));
    if (!data.factors.length) head.append(node("th", "Combination"));
    for (const column of columns) {
      const cell = node("th", null, column.key === metric.key ? "is-ranked" : "");
      cell.title = column.hint || "";
      const ranks = Boolean(data.metrics.find((item) => item.key === column.key));
      if (ranks) {
        const button = node("button", `${column.label} (${column.unit})`, "sweep-rank-by");
        button.type = "button";
        button.addEventListener("click", () => { metricKey = column.key; render(); });
        cell.append(button);
      } else cell.textContent = `${column.label} (${column.unit})`;
      head.append(cell);
    }
    head.append(node("th", "Samples"));
    const thead = node("thead");
    thead.append(head);
    const body = node("tbody");
    const scores = ranking.ranked.map((item) => item.value);
    const scale = Math.max(...scores.map(Math.abs), 0) || 1;
    const add = (item, position) => {
      const row = node("tr", null, item === ranking.best ? "is-best" : item.tied ? "is-tied" : item.value === null ? "is-empty" : "");
      row.append(node("td", position));
      if (data.factors.length) for (const factor of data.factors) row.append(node("td", sweepLevelLabel(factor, item.row.settings[factor.key])));
      else row.append(node("td", item.row.label));
      if (item.row.n === 0) {
        const reason = node("td", `no usable measurements${item.row.reason ? ` — ${item.row.reason}` : ""}`);
        reason.colSpan = columns.length + 1;
        row.append(reason);
      } else {
        for (const column of columns) {
          const value = sweepValue(item.row, column.key);
          const cell = node("td", formatSweepValue(value, column));
          if (column.key === metric.key && value !== null && metric.better) {
            cell.className = "is-ranked sweep-bar";
            cell.style.setProperty("--bar", `${Math.max(2, 100 * Math.abs(value) / scale)}%`);
          }
          row.append(cell);
        }
        row.append(node("td", String(item.row.n)));
      }
      body.append(row);
    };
    ranking.ranked.forEach((item, index) => add(item, index + 1));
    ranking.unranked.forEach((item) => add(item, "–"));
    table.append(thead, body);
    wrapper.append(table);
    byId("sweep-scoreboard").replaceChildren(wrapper);
  }

  // One row per varying setting on a shared axis: how far the metric moves between its levels.
  function renderEffects(metric) {
    const effects = data.effects[metric.key] || [];
    const holder = byId("sweep-effects");
    if (!effects.length) { holder.replaceChildren(node("p", "Not enough varying combinations with data for this metric.", "plot-note")); return; }
    const log = metric.kind === "log";
    const transform = (value) => (log ? Math.log(value) : value);
    const all = [...effects.flatMap((effect) => effect.levels.map((level) => level.mean)),
      ...data.combinations.map((row) => sweepValue(row, metric.key)).filter((value) => value !== null && (!log || value > 0))];
    const [lowest, highest] = [Math.min(...all), Math.max(...all)];
    const width = 640, left = 120, right = 24, rowHeight = 54, top = 6;
    const span = transform(highest) - transform(lowest) || 1;
    const x = (value) => left + 12 + ((transform(value) - transform(lowest)) / span) * (width - left - right - 24);
    const height = top + effects.length * rowHeight + 22;
    const chart = svg("svg", {viewBox: `0 0 ${width} ${height}`, class: "sweep-effects-chart", role: "img",
      "aria-label": `Main effect of each setting on ${metric.label}`});
    effects.forEach((effect, index) => {
      const factor = data.factors.find((item) => item.key === effect.factor);
      const y = top + index * rowHeight + 26;
      const label = svg("text", {x: 0, y: y - 4, class: "sweep-effect-title"}, factor.title);
      const share = svg("text", {x: 0, y: y + 11, class: "sweep-effect-share"}, `${Math.round(100 * effect.share)} % of variation`);
      chart.append(label, share);
      const levels = [...effect.levels].sort((a, b) => a.mean - b.mean);
      chart.append(svg("line", {x1: x(levels[0].mean), x2: x(levels.at(-1).mean), y1: y, y2: y, class: "sweep-effect-span"}));
      for (const row of data.combinations) {
        const value = sweepValue(row, metric.key);
        if (value !== null && (!log || value > 0) && row.settings[effect.factor] !== null) {
          chart.append(svg("circle", {cx: x(value), cy: y, r: 2.5, class: "sweep-effect-combo"}, null));
        }
      }
      const scores = levels.map((level) => sweepScore(level.mean, metric));
      levels.forEach((level, position) => {
        const score = scores[position];
        const cls = !metric.better || levels.length < 2 ? "mid"
          : score === Math.min(...scores) ? "best" : score === Math.max(...scores) ? "worst" : "mid";
        const dot = svg("circle", {cx: x(level.mean), cy: y, r: 5, class: `sweep-effect-level sweep-effect-level--${cls}`});
        dot.append(svg("title", {}, `${factor.title} ${level.label}: ${formatSweepValue(level.mean, metric)} ${metric.unit} (${level.count} combination${level.count === 1 ? "" : "s"})`));
        chart.append(dot, svg("text", {x: x(level.mean), y: y + (position % 2 ? 22 : -10), class: "sweep-effect-label", "text-anchor": "middle"}, level.label));
      });
    });
    const axisY = height - 14;
    chart.append(svg("line", {x1: left, x2: width - right, y1: axisY, y2: axisY, class: "sweep-effect-axis"}),
      svg("text", {x: x(lowest), y: axisY + 11, class: "sweep-effect-label", "text-anchor": "middle"}, formatSweepValue(lowest, metric)),
      svg("text", {x: x(highest), y: axisY + 11, class: "sweep-effect-label", "text-anchor": "middle"}, `${formatSweepValue(highest, metric)} ${metric.unit}`));
    holder.replaceChildren(chart);
  }

  function renderGrid(metric) {
    const grid = sweepGrid(data, metric);
    byId("sweep-grid-panel").hidden = !grid;
    if (!grid) return;
    const element = node("table", null, "analysis-table sweep-grid");
    const head = node("tr");
    head.append(node("th", `${grid.rowFactor.title} ↓  ${grid.columnFactor.title} →`));
    grid.columnFactor.levels.forEach((level) => head.append(node("th", level.label)));
    const thead = node("thead");
    thead.append(head);
    const body = node("tbody");
    grid.rowFactor.levels.forEach((level, rowIndex) => {
      const row = node("tr");
      row.append(node("th", level.label));
      grid.cells[rowIndex].forEach((cell) => {
        const entry = node("td", cell ? formatSweepValue(cell.value, metric) : "—");
        if (cell) entry.style.background = sweepHeat(sweepScore(cell.value, metric), grid);
        row.append(entry);
      });
      body.append(row);
    });
    element.append(thead, body);
    const others = data.factors.length > 2 ? " Other varying settings are averaged." : "";
    byId("sweep-grid").replaceChildren(element, node("p", `${metric.label} (${metric.unit}); greener is better.${others}`, "plot-note"));
  }

  function render() {
    const empty = !data;
    for (const id of ["sweep-verdict", "sweep-scoreboard-panel", "sweep-effects-panel"]) byId(id).hidden = empty;
    if (empty) { byId("sweep-grid-panel").hidden = true; return; }
    const metric = metricOf(metricKey) || metricOf(SWEEP_DEFAULT_METRIC);
    const fixed = data.fixed.map((item) => `${item.title} ${item.label}`).join(" · ");
    byId("sweep-analysis-state").textContent =
      `${data.with_data}/${data.planned || data.recorded} combinations with data${fixed ? ` · fixed: ${fixed}` : ""}`;
    byId("sweep-analysis-warnings").replaceChildren(...data.warnings.map((text) => node("p", text, "sweep-warning")));
    byId("sweep-rank-note").textContent = `Ranked by ${metric.label.toLowerCase()}${metric.better ? "" : " (highest first)"}; click a column title to rank by it. Green: best, light green: not distinguishable from the best given the sample noise.`;
    renderVerdict(metric);
    renderScoreboard(metric);
    renderEffects(metric);
    renderGrid(metric);
  }

  async function load() {
    if (!selected) { data = null; render(); return; }
    const mine = ++generation;
    byId("sweep-analysis-state").textContent = "Analysing…";
    try {
      const result = await request(`/api/sweeps/${selected}/analysis?field=${byId("sweep-field").value}`);
      if (mine !== generation) return;
      data = result;
      showError("sweep-analysis-error", "");
    } catch (error) {
      if (mine === generation) { data = null; showError("sweep-analysis-error", error.message); }
    }
    if (mine === generation) render();
  }

  async function loadList(prefer = "") {
    try {
      sweeps = (await request("/api/sweeps")).sweeps;
    } catch (error) { showError("sweep-analysis-error", error.message); return; }
    const select = byId("sweep-select");
    select.replaceChildren(...sweeps.map((sweep) => {
      const option = node("option", `${sweep.name} · ${(sweep.started_at || "").slice(0, 16).replace("T", " ")} · ${sweep.recorded}/${sweep.planned}`);
      option.value = sweep.sweep_id;
      return option;
    }));
    byId("sweep-analysis").hidden = !sweeps.length;
    const keep = prefer || (sweeps.some((sweep) => sweep.sweep_id === selected) ? selected : sweeps[0]?.sweep_id || "");
    select.value = selected = keep;
    await load();
  }

  byId("sweep-select").addEventListener("change", (event) => { selected = event.target.value; load(); });
  byId("sweep-field").addEventListener("change", load);
  byId("sweep-refresh").addEventListener("click", () => loadList());
  loadList();

  return {
    // Follows a running sweep: refreshes whenever a combination finishes or the sweep ends.
    update(status) {
      const sweep = status.sweep;
      if (!sweep?.sweep_id) return;
      const key = `${sweep.sweep_id}:${sweep.results?.length || 0}:${sweep.active}`;
      if (key === watching) return;
      const first = watching === "";
      watching = key;
      if (!first || sweep.active) loadList(sweep.sweep_id);
    },
  };
}

if (typeof module !== "undefined") {
  module.exports = {sweepRanking, sweepVerdict, sweepGrid, sweepTied, sweepSettingsText, formatSweepValue, sweepScore};
}
