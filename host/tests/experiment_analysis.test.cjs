const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const {
  experimentPayload, experimentLocked, swapSpacing, sweepCount, sweepSummary, sweepPayload, sweepRows, sweepTimeLeft,
  sweepDefaults, formatSweepDuration,
} = require("../uwb_lab/static/experiments.js");
const {
  resultMatches, chartBounds, validateAnalysisPreferences, directionComparison, formatAnalysisValue, analysisCardSummary,
  analysisSourceSummary, analysisLegendLabels, comparisonMetricRows, overlaySeries, colorWithAlpha,
  comparisonDeltaClass, comparisonMetricTiles, comparisonLegendLabels,
  plotBounds, logTicks, niceTicks, heatColor, drawAnalysisChart, spectrumComparison, formatMetric, spectrogramComparison, acfComparison,
} = require("../uwb_lab/static/analysis.js");
const {sweepRanking, sweepVerdict, sweepGrid, sweepSettingsText, formatSweepValue} = require("../uwb_lab/static/sweep_analysis.js");

test("experiment inputs preserve duration, integer repetitions and interval", () => {
  assert.deepEqual(experimentPayload({
    name: "LOS", notes: "", duration_s: "10", run_count: "3", interval_s: "2",
    start_delay_s: "3", manual_start: "on", swaps_per_run: "3",
  }), {
    name: "LOS", notes: "", duration_s: 10, run_count: 3, interval_s: 2, start_delay_s: 3, manual_start: true,
    swaps_per_run: 3,
  });
  for (const fields of [{duration_s: ""}, {run_count: "1.5"}, {interval_s: "-1"}, {start_delay_s: "-1"}, {swaps_per_run: "-2"}, {swaps_per_run: "1.5"}]) {
    assert.throws(() => experimentPayload({name: "", duration_s: "10", run_count: "3", interval_s: "2", start_delay_s: "0", ...fields}));
  }
  assert.equal(experimentLocked({active: true, phase: "interval"}), true);
  assert.equal(experimentLocked({active: false}), false);
});

test("swap spacing needs an odd swap count and at least 5 s per segment", () => {
  assert.deepEqual(swapSpacing(60, 5), {spacing: 10, perDirection: 30});
  assert.ok(swapSpacing(60, 4).error);
  assert.ok(swapSpacing(20, 7).error);
  assert.ok(swapSpacing(0, 1).error);
  assert.deepEqual(swapSpacing(60, -1), {off: true});
  assert.ok(swapSpacing(60, 0).message);
});

test("analysis results must match both selected job and resolved recipe", () => {
  assert.equal(resultMatches({jobId:"b", recipeKey:"r2"}, {job_id:"a", recipe_key:"r1"}), false);
  assert.equal(resultMatches({jobId:"b", recipeKey:"r2"}, {job_id:"b", recipe_key:"r2"}), true);
});

test("analysis axes support constant series and reject malformed numeric results", () => {
  const bounds = chartBounds([{x:[1,1], y:[0,0]}]);
  assert.ok(bounds.x.max > bounds.x.min);
  assert.ok(bounds.y.max > bounds.y.min);
  assert.throws(() => chartBounds([{x:[1], y:[Infinity]}]));
  assert.throws(() => chartBounds([{x:[1], y:[1,2]}]));
});

test("analysis preferences are independent and validate persisted methods", () => {
  const preferences = validateAnalysisPreferences({
    field:"raw_m", methods:["statistics","gmm"], window_size:100,
    histogram_bins:20, max_lag:10, components:3, seed:4, compare_show_fits: true,
  });
  assert.deepEqual(preferences.methods, ["statistics","distribution"]);
  assert.equal(preferences.fit, "gmm", "legacy GMM selection becomes the GMM distribution model");
  assert.equal(preferences.components, 3);
  assert.equal(preferences.compare_show_fits, true);
  assert.equal(validateAnalysisPreferences({methods:["statistics"]}).compare_show_fits, false);
  assert.throws(() => validateAnalysisPreferences({...preferences, fit:"invented"}));
  assert.throws(() => validateAnalysisPreferences({...preferences, histogram_bins:201}));
  assert.throws(() => validateAnalysisPreferences({...preferences, methods:["invented"]}));
});

test("analysis display uses three decimal places without changing counts or hiding small spectral values", () => {
  assert.equal(formatAnalysisValue(2.123456, "m"), "2.123");
  assert.equal(formatAnalysisValue(-0.0001, "m"), "0.000");
  assert.equal(formatAnalysisValue(-0.0016, "m"), "-0.002");
  assert.equal(formatAnalysisValue(0, "m"), "0.000");
  assert.equal(formatAnalysisValue(3201, ""), "3201");
  assert.equal(formatAnalysisValue(64, "samples"), "64");
  assert.equal(formatAnalysisValue(10, "Hz"), "10.000");
  assert.equal(formatAnalysisValue(12.345678, ""), "12.346");
  assert.equal(formatAnalysisValue(0.12, ""), "0.120");
  assert.equal(formatAnalysisValue(0.0000123456, "m^2/Hz"), "1.235e-5");
  assert.equal(formatAnalysisValue(null, "m"), "--");
  assert.equal(formatAnalysisValue(NaN, "m"), "--");
  assert.equal(formatAnalysisValue(0.01234, "m", true), "+0.012");
  assert.equal(formatAnalysisValue(-0.00001, "m", true), "+0.000");
  assert.equal(formatAnalysisValue(0, "m", true), "+0.000");
  assert.equal(formatAnalysisValue(0.00001, "m", true), "+0.000");
  assert.equal(formatAnalysisValue(-0.01234, "m", true), "-0.012");
  assert.equal(formatAnalysisValue(null, "m", true), "--");
});

test("comparison tables keep metric order and show per-batch deltas", () => {
  const rows = comparisonMetricRows(
    [{key: "bias_m", label: "Bias", value: 0.01, unit: "m"}, {key: "std_m", label: "Std dev", value: 0.02, unit: "m"}],
    [{key: "bias_m", label: "Bias", value: 0.013, unit: "m"}, {key: "std_m", label: "Std dev", value: 0.018, unit: "m"}]
  );
  assert.deepEqual(rows, [
    ["Bias", "0.010", "0.013", "+0.003"],
    ["Std dev", "0.020", "0.018", "-0.002"],
  ]);
});

test("comparison metric tiles include trend metadata for boxed rendering", () => {
  const tiles = comparisonMetricTiles(
    [{key: "bias_m", label: "Bias", value: 0.01, unit: "m"}],
    [{key: "bias_m", label: "Bias", value: 0.013, unit: "m"}]
  );
  assert.deepEqual(tiles, [{
    key: "bias_m",
    label: "Bias",
    left: "0.010",
    right: "0.013",
    delta: "+0.003",
    trend: "up",
  }]);
});

test("comparison overlay keeps only empirical histograms and applies stronger opacity", () => {
  const series = overlaySeries(
    [{label: "Empirical density", style: "bars", x: [0, 1, 2], y: [1, 2, 3]}, {label: "Gaussian", style: "line", x: [0], y: [1]}],
    [{label: "Empirical density", style: "bars", x: [0.5, 1.5, 2.5], y: [3, 2, 1]}, {label: "Laplace", style: "line", x: [0], y: [1]}],
    "A", "B"
  );
  assert.equal(series.length, 2);
  assert.equal(series[0].label, "Empirical density (A)");
  assert.equal(series[0].alpha, 0.62);
  assert.equal(series[1].alpha, 0.62);
  assert.ok(series.every((curve) => curve.style === "bars"));
  assert.equal(series[1].label, "Empirical density (B)");
  assert.deepEqual(series[0].x, [0, 1, 2], "batch A bins should be the alignment anchor");
  assert.deepEqual(series[1].x, [0, 1, 2], "batch B bins should align to batch A without centering");
  assert.ok(series[0].y.every((value) => value > 0), "aligned batch A bars should stay filled");
  assert.ok(series[1].y.every((value) => value > 0), "aligned batch B bars should stay filled");
});

test("comparison overlay can include fitted curves when requested", () => {
  const series = overlaySeries(
    [{label: "Empirical density", style: "bars", x: [0, 1], y: [1, 2]}, {label: "Gaussian", style: "line", x: [0, 1], y: [1, 1]}],
    [{label: "Empirical density", style: "bars", x: [0.2, 1.2], y: [2, 1]}, {label: "Laplace", style: "line", x: [0.2, 1.2], y: [1, 1]}],
    "A", "B", true
  );
  assert.equal(series.length, 4);
  assert.ok(series.some((curve) => curve.label === "Gaussian (A)" && curve.style === "line" && curve.alpha === 1));
  assert.ok(series.some((curve) => curve.label === "Laplace (B)" && curve.style === "line" && curve.alpha === 1));
  const gaussian = series.find((curve) => curve.label === "Gaussian (A)").x;
  const laplace = series.find((curve) => curve.label === "Laplace (B)").x;
  gaussian.forEach((value, index) => assert.ok(Math.abs(value - [0, 1][index]) < 1e-9));
  laplace.forEach((value, index) => assert.ok(Math.abs(value - [0, 1][index]) < 1e-9));
});

test("comparison overlay can center each batch on its histogram mean", () => {
  const series = overlaySeries(
    [{label: "Empirical density", style: "bars", x: [0, 1, 2], y: [1, 2, 1]}, {label: "Gaussian", style: "line", x: [0, 2], y: [1, 1]}],
    [{label: "Empirical density", style: "bars", x: [10, 11, 12], y: [1, 2, 1]}, {label: "Laplace", style: "line", x: [10, 12], y: [1, 1]}],
    "A", "B", true, true
  );
  assert.deepEqual(series.find((curve) => curve.label === "Empirical density (A)").x, [-1, 0, 1]);
  assert.deepEqual(series.find((curve) => curve.label === "Empirical density (B)").x, [-1, 0, 1]);
  assert.deepEqual(series.find((curve) => curve.label === "Laplace (B)").x, [-1, 1]);
});

test("comparison delta color direction maps larger to green and smaller to red", () => {
  assert.equal(comparisonDeltaClass(0.01), "up");
  assert.equal(comparisonDeltaClass(-0.01), "down");
  assert.equal(comparisonDeltaClass(0), "same");
  assert.equal(comparisonDeltaClass(null), "same");
});

test("comparison legend labels are intentionally suppressed", () => {
  assert.deepEqual(
    comparisonLegendLabels([{label: "Empirical density (A)"}, {label: "Gaussian (B)"}]),
    []
  );
});

test("hex chart colors can be converted to rgba transparency", () => {
  assert.equal(colorWithAlpha("#176b87", 0.5), "rgba(23, 107, 135, 0.5)");
  assert.equal(colorWithAlpha("#abc", 0.25), "rgba(170, 187, 204, 0.25)");
  assert.equal(colorWithAlpha("#176b87", 1), "#176b87");
});

test("statistic values and units stay together while tiles reflow", () => {
  const css = fs.readFileSync(require.resolve("../uwb_lab/static/app.css"), "utf8");
  assert.match(css, /\.analysis-metrics \.metric-value \{[^}]*flex-wrap:\s*nowrap/);
  assert.match(css, /\.analysis-metrics \.metric-value \{[^}]*white-space:\s*nowrap/);
  assert.doesNotMatch(css, /\.metric-value strong \{[^}]*overflow-wrap:\s*anywhere/);
  assert.match(css, /\.analysis-metrics \{[^}]*display:\s*flex;[^}]*flex-wrap:\s*wrap/);
  assert.match(css, /\.analysis-metrics \.metric-tile \{[^}]*min-width:\s*max-content/);
  assert.match(css, /\.metrics div \{[^}]*white-space:\s*nowrap/);
});

test("residual cards keep concise error labels without repeating shared counts or descriptions", () => {
  const metrics = [
    {key: "count", label: "Eligible samples", value: 3201, unit: ""},
    {key: "bias_m", label: "Bias", value: 0.012345, unit: "m"},
    {key: "std_m", label: "Sample standard deviation", value: 0.004567, unit: "m"},
    {key: "rmse_m", label: "RMSE", value: 0.013456, unit: "m"},
    {key: "p95_abs_m", label: "P95 absolute error", value: 0.024567, unit: "m"},
  ];
  const summary = analysisCardSummary("statistics", metrics);
  assert.equal(summary.badges, undefined);
  assert.equal(summary.description, undefined);
  assert.deepEqual(summary.metrics.map((metric) => metric.key), ["bias_m", "std_m", "rmse_m", "p95_abs_m"]);
  assert.equal(summary.metrics[0].value, 0.012345, "presentation must not round source values");
  assert.equal(summary.metrics[1].label, "Std dev");
  assert.equal(summary.metrics[1].title, "Sample standard deviation");
});

test("spectrum summary distinguishes Welch density from timestamp-aware Lomb-Scargle power", () => {
  const shared = [
    {key: "count", value: 294, unit: ""},
    {key: "runs", value: 5, unit: ""},
  ];
  const welch = analysisCardSummary("psd", [...shared,
    {key: "fs_hz", value: 10, unit: "Hz"}, {key: "segment", value: 59, unit: "samples"},
    {key: "resolution_hz", value: 10 / 59, unit: "Hz"},
  ]);
  assert.equal(welch.badges, undefined);
  assert.equal(welch.estimator, "Welch PSD");
  assert.deepEqual(welch.metrics.map((metric) => metric.key), ["fs_hz", "segment", "resolution_hz"]);
  const lomb = analysisCardSummary("psd", [...shared,
    {key: "missing_samples", value: 3, unit: ""},
    {key: "resolution_hz", value: 0.018857, unit: "Hz"},
  ]);
  assert.equal(lomb.estimator, "Lomb-Scargle");
  assert.deepEqual(lomb.metrics.map((metric) => metric.key), ["resolution_hz"]);
  const unavailable = analysisCardSummary("psd", []);
  assert.equal(unavailable.estimator, null);
  assert.deepEqual(unavailable.metrics, []);
});

test("analysis context shows shared counts once and keeps provenance in Details", () => {
  const output = {
    included_count: 294, mode: "cumulative", excluded: {invalid: 2, missing_prior: 0},
    provenance: {runs: [{run_id: "one"}, {run_id: "two"}], batch_outcome: "completed",
      batch_id: "batch-a", source_sha256: "abcdef123456", analysis_version: "noise-3", spectrum_runs: ["one", "two"]},
  };
  const source = analysisSourceSummary(output, "corrected_m");
  assert.equal(source.text, "294 samples / 2 runs / Corrected residuals / 2 excluded");
  assert.ok(source.text.length < 85);
  assert.match(source.details, /Batch completed/);
  assert.match(source.details, /abcdef123456/);
  assert.match(source.details, /noise-3/);
  assert.match(source.details, /recorded expected distance/);
  assert.match(source.details, /spectrum pools all 2 recorded runs/);
});

test("legends retain short multi-curve names but omit redundant single-curve captions", () => {
  assert.deepEqual(analysisLegendLabels([{label: "Pooled Welch PSD"}]), []);
  assert.deepEqual(analysisLegendLabels([{label: "Empirical density"}, {label: "Gaussian"}]),
    ["Samples", "Gaussian"]);
  assert.deepEqual(
    analysisLegendLabels([{label: "Empirical density"}, {label: "Gaussian mixture (2)"}, {label: "Component 1"}]),
    ["Samples", "Gaussian mixture (2)", "C1"]);
});

test("distribution cards show fit diagnostics directly with short labels", () => {
  const summary = analysisCardSummary("distribution", [
    {key: "log_likelihood", label: "Mean log likelihood", value: 0.5}, {key: "aic", label: "AIC", value: 10},
    {key: "bic", label: "BIC", value: 20}, {key: "ks", label: "KS distance", value: 0.02},
  ]);
  assert.deepEqual(summary.metrics.map((metric) => metric.key), ["log_likelihood", "aic", "bic", "ks"]);
  assert.equal(summary.metrics[0].label, "Log-lik / sample");
  assert.equal(summary.detailMetrics, undefined);
});

test("old preferences migrate away from autocorrelation without losing other selections", () => {
  const preferences = validateAnalysisPreferences({methods: ["statistics", "acf", "psd"], max_lag: 20});
  assert.deepEqual(preferences.methods, ["statistics", "psd"]);
  assert.ok(!("max_lag" in preferences));
  assert.ok(!("window_size" in preferences));
});

  test("an explicitly selected run refreshes after closure instead of accepting a delayed partial result", async () => {
    class Element {
      constructor() { this.value = ""; this.children = []; this.textContent = ""; this.dataset = {}; }
      append(...children) { this.children.push(...children); }
      replaceChildren(...children) { this.children = children; }
      addEventListener() {}
      get options() { return this.children; }
      querySelector(selector) { return getElement(selector); }
    }
    const elements = new Map();
    function getElement(id) {
      if (!elements.has(id)) elements.set(id, new Element());
      return elements.get(id);
    }
    getElement("analysis-scope").value = "run-0001";
    const timers = new Map();
    let timerId = 0, submitted = 0, delayed;
    let batch = {
      batch_id: "batch-a", outcome: "running", config: {name: "Test"},
      started_at: "2026-10-17T10:00:00Z",
      runs: [{run_id: "run-0001", state: "recording", session: "runs/one"}],
    };
    const output = (count, outcome) => ({
      mode: "live", included_count: count, excluded: {}, results: [],
      provenance: {batch_outcome: outcome, source_sha256: "abcdef123456", analysis_version: "noise-1"},
    });
    const environment = {
      document: {
        getElementById: getElement, createElement: () => new Element(),
        createTextNode: (text) => text,
      },
      window: {addEventListener() {}},
      localStorage: {getItem: () => null},
      Option: class extends Element {
        constructor(text, value) { super(); this.textContent = text; this.value = value; }
      },
      setTimeout: (callback) => { timers.set(++timerId, callback); return timerId; },
      clearTimeout: (id) => timers.delete(id),
    };
    vm.runInNewContext(fs.readFileSync(require.resolve("../uwb_lab/static/analysis.js"), "utf8"), environment);
    const panel = environment.startAnalysisPanel({
      showError() {},
      async request(path, options) {
        if (path === "/api/analysis/methods") return {methods: {statistics: {label: "Statistics"}}};
        if (path === "/api/experiments") return {batches: [structuredClone(batch)]};
        if (path === "/api/experiments/batch-a") return structuredClone(batch);
        if (options?.method === "POST") {
          submitted++;
          return {job_id: `job-${submitted}`, recipe_key: `recipe-${submitted}`};
        }
        if (path.endsWith("/job-1")) return new Promise((resolve) => { delayed = resolve; });
        return {job_id: `job-${submitted}`, recipe_key: `recipe-${submitted}`,
          state: "succeeded", output: output(10, "completed")};
      },
    });
    const flush = () => new Promise(setImmediate);
    const status = (active, outcome) => ({experiment: {
      batch_id: "batch-a", run_id: "run-0001", active, outcome, phase: active ? "recording" : "idle",
    }});
    panel.update(status(true, "running"));
    await flush();
    assert.equal(submitted, 1);
    const [id, callback] = timers.entries().next().value;
    timers.delete(id); callback();
    await flush();
    assert.equal(typeof delayed, "function");
    batch = {...batch, outcome: "completed", runs: [{...batch.runs[0], state: "completed"}]};
    panel.update(status(false, "completed"));
    delayed({job_id: "job-1", recipe_key: "recipe-1", state: "succeeded", output: output(1, "running")});
    await flush();
    panel.update(status(false, "completed"));
    await flush();
    assert.ok(submitted >= 2, "closure must request final data for the explicitly selected run");
    const [nextId, nextCallback] = timers.entries().next().value;
    timers.delete(nextId); nextCallback();
    await flush();
    assert.match(getElement("analysis-source").textContent, /10 samples/);
    assert.match(getElement("analysis-provenance").textContent, /Batch completed/);
  });

test("pooled cumulative analysis keeps existing cards visible throughout run and dataset changes", async () => {
  class Element {
    constructor() { this.value = ""; this.children = []; this.textContent = ""; this.dataset = {}; this.listeners = {}; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    setAttribute(name, value) { this[name] = value; }
    get options() { return this.children; }
    querySelector(selector) { return getElement(selector); }
  }
  const elements = new Map();
  function getElement(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  }
  getElement("analysis-scope").value = "batch";
  const timers = new Map(), recipes = [], errors = [];
  let timerId = 0, resultStatus = "ok";
  const legacyPreferences = {
    field: "raw_m", methods: ["statistics", "histogram", "acf", "psd", "gmm"], fit: "laplace",
    window_size: 2000, histogram_bins: 17, max_lag: 30, components: 3, seed: 4,
  };
  const environment = {
    document: {getElementById: getElement, createElement: () => new Element(), createTextNode: (text) => text},
    window: {addEventListener() {}}, localStorage: {getItem: () => JSON.stringify(legacyPreferences)},
    Option: class extends Element { constructor(text, value) { super(); this.textContent = text; this.value = value; } },
    setTimeout: (callback) => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: (id) => timers.delete(id),
  };
  vm.runInNewContext(fs.readFileSync(require.resolve("../uwb_lab/static/analysis.js"), "utf8"), environment);
  const panel = environment.startAnalysisPanel({
    showError: (_, message) => { if (message) errors.push(message); },
    async request(path, options) {
      if (path === "/api/analysis/methods") return {methods: {
        statistics: {label: "Statistics"}, distribution: {label: "Distribution fit"},
        psd: {label: "Spectrum"},
      }};
      if (path === "/api/experiments") return {batches: []};
      if (path === "/api/experiments/batch-a") return {
        outcome: "running", runs: [{run_id: "run-0001", state: "completed", session: "one"},
          {run_id: "run-0002", state: "recording", session: "two"}],
      };
      if (options?.method === "POST") {
        recipes.push(JSON.parse(options.body));
        return {job_id: `job-${recipes.length}`, recipe_key: `recipe-${recipes.length}`};
      }
      return {
        job_id: `job-${recipes.length}`, recipe_key: `recipe-${recipes.length}`, state: "succeeded",
        output: {mode: "cumulative", included_count: 3200, excluded: {},
          provenance: {batch_outcome: "running", source_sha256: "abc123", analysis_version: "noise-2"},
          results: [{method: "statistics", label: "Residual statistics", run_id: null,
            result: {status: resultStatus, reason: resultStatus === "ok" ? null : "Not enough new samples",
              metrics: [], plots: [], tables: [], warnings: []}},
            {method: "distribution", label: "Distribution fit", run_id: null, result: {
              status: "ok", metrics: [], plots: [], tables: [
                {title: "Compare models", columns: ["Model", "AIC"], rows: [["Gaussian", 1]]}],
              warnings: ["Components are exploratory, not LOS/NLOS labels; covariance regularization = 1e-10 m^2",
                "Numerical fit warning"],
            }}]},
      };
    },
  });
  const flush = () => new Promise(setImmediate);
  const status = (run, phase = "recording") => ({experiment: {
    batch_id: "batch-a", run_id: run, active: true, outcome: "running", phase,
  }});
  panel.update(status("run-0001"));
  await flush();
  assert.equal(recipes[0].scope, "batch");
  assert.equal(recipes[0].mode, "cumulative");
  assert.ok(!("window_size" in recipes[0]));
  assert.ok(!("max_lag" in recipes[0]));
  assert.deepEqual(recipes[0].methods, ["statistics", "distribution", "psd"]);
  assert.equal(recipes[0].fit, "laplace");
  assert.equal(recipes[0].field, "raw_m");
  assert.equal(recipes[0].histogram_bins, 17);
  assert.equal(recipes[0].components, 3);
  assert.equal(recipes[0].seed, 4);
  const [id, callback] = timers.entries().next().value;
  timers.delete(id); callback();
  await flush();
  const card = getElement("analysis-cards").children[0];
  assert.ok(card);
  assert.equal(card.dataset.method, "statistics");
  const mixture = getElement("analysis-cards").children[1];
  assert.ok(mixture.children.some((child) => child.textContent === "Numerical fit warning"),
    "numerical warnings must stay visible, not be folded into methodology notes");
  const header = mixture.children.find((child) => child.className === "analysis-card-header");
  const info = header.children[0].children.find((child) => child.className === "info");
  assert.ok(info && info.dataset.tip.startsWith("Components are exploratory"));
  const details = mixture.children.find((child) => child.className === "analysis-method-details");
  assert.ok(details, "model comparison is available behind a disclosure");
  assert.equal(details.open, false);
  resultStatus = "unavailable";
  panel.update(status("run-0002"));
  assert.equal(getElement("analysis-cards").children[0], card);
  assert.match(getElement("analysis-state").textContent, /updating/i);
  await flush();
  assert.deepEqual(errors, []);
  const [nextId, nextCallback] = timers.entries().next().value;
  timers.delete(nextId); nextCallback();
  await flush();
  assert.equal(getElement("analysis-cards").children[0], card,
    "a temporarily unavailable method must retain its last successful result with a notice");
  assert.ok(card.children.some((child) => /Not enough new samples.*previous result/i.test(child.textContent)));
  getElement("analysis-dataset").listeners.change();
  assert.equal(getElement("analysis-cards").children[0], card);
});

test("log spectrum axes skip non-positive values, add no zero baseline and tick on decades", () => {
  const plot = {
    x_scale: "log", y_scale: "log",
    series: [{x: [0, 0.1, 10], y: [0, 1e-8, 1e-6]}, {x: [1, 2], y: [1e-7, 1e-7], y2: [1e-6, 1e-5]}],
  };
  const bounds = plotBounds(plot);
  assert.ok(bounds.x.min < -0.9 && bounds.x.min > -1.1, "x starts at the first positive frequency (0.1 Hz)");
  assert.ok(bounds.y.min > -8.2 && bounds.y.max < -4.8, "y spans 1e-8..1e-5 with no zero baseline");
  assert.deepEqual(logTicks(-1, 2, 3).map((tick) => Number(tick.toFixed(2))), [-1, -0.7, -0.3, 0, 0.3, 0.7, 1, 1.3, 1.7, 2]);
  assert.deepEqual(logTicks(-8, -3, 3), [-8, -7, -6, -5, -4, -3]);
  assert.throws(() => plotBounds({series: [{x: [1, 2], y: [1, 2], y2: [1]}]}));
});

test("legends hide per-run and mirror curves and the heat ramp is monotonic in brightness", () => {
  assert.deepEqual(analysisLegendLabels([
    {label: "Pooled Welch PSD"}, {label: "95% confidence"}, {label: "Run #1", legend: false}, {label: "Noise floor (median)"},
  ]), ["Pooled Welch PSD", "95% confidence", "Noise floor (median)"]);
  assert.deepEqual(analysisLegendLabels([{label: "Only"}, {label: "Hidden", legend: false}]), []);
  const luminance = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
  assert.ok(luminance(heatColor(0)) < luminance(heatColor(0.5)) && luminance(heatColor(0.5)) < luminance(heatColor(1)));
  assert.deepEqual(heatColor(-4), heatColor(0));
  assert.deepEqual(heatColor(Number.NaN), heatColor(0));
});

test("spectrum, spectrogram and correlation plots render with hover readouts", () => {
  const calls = [];
  const context = new Proxy({}, {
    get: (_, name) => name === "measureText" ? () => ({width: 40}) : name === "createImageData"
      ? (w, h) => ({data: new Uint8ClampedArray(w * h * 4)}) : (...args) => calls.push([name, ...args]),
    set: () => true,
  });
  const listeners = {};
  const fakeCanvas = (width, height) => ({
    clientWidth: width, clientHeight: height, getContext: () => context,
    addEventListener: (type, handler) => { listeners[type] = handler; },
    getBoundingClientRect: () => ({left: 0, top: 0}),
  });
  const previous = {document: global.document, window: global.window};
  global.window = {devicePixelRatio: 1};
  global.document = {documentElement: {dataset: {}}, createElement: () => ({...fakeCanvas(1, 1), width: 0, height: 0})};
  try {
    const frequencies = Array.from({length: 128}, (_, index) => (index + 1) * 0.12);
    const spectrum = {
      x_label: "Frequency (Hz)", y_label: "PSD (m^2/Hz)", x_scale: "log", y_scale: "log",
      annotations: [{x: 7.5, y: 1e-6, text: "7.50 Hz +20 dB"}],
      series: [
        {label: "Pooled", x: [0, ...frequencies], y: [0, ...frequencies.map(() => 1e-7)], color: "#4fb3d1", alpha: null},
        {label: "95%", x: frequencies, y: frequencies.map(() => 8e-8), y2: frequencies.map(() => 1.2e-7), style: "band", alpha: 0.2},
        {label: "Floor", x: [0.12, 15], y: [1e-7, 1e-7], dashed: true},
      ],
    };
    const heatmap = {
      x: [1, 2, 3], y: [1, 2], z: [[0, 5, 10], [-3, 0, 12]], z_min: -3, z_max: 12, z_label: "dB", markers: [2.5],
    };
    const canvas = fakeCanvas(500, 220);
    drawAnalysisChart(canvas, spectrum);
    assert.ok(calls.some(([name]) => name === "fill"), "confidence band is filled");
    listeners.mousemove({clientX: 200, clientY: 50});
    assert.ok(calls.some(([name, text]) => name === "fillText" && /Pooled/.test(text)), "hover lists the series values");
    listeners.mouseleave();
    const tall = fakeCanvas(500, 280);
    drawAnalysisChart(tall, {x_label: "Recorded time (s)", y_label: "Frequency (Hz)", series: [], heatmap});
    listeners.mousemove({clientX: 150, clientY: 100});
    assert.ok(calls.some(([name]) => name === "drawImage"), "heatmap is drawn from a cached image");
    assert.ok(calls.some(([name, text]) => name === "fillText" && /dB/.test(text)), "colour bar and hover show dB");
    drawAnalysisChart(fakeCanvas(500, 220), {
      x_label: "Lag (samples)", y_label: "Autocorrelation",
      series: [{label: "ACF", x: [1, 2, 3], y: [0.04, -0.3, 0.01], style: "stems"}],
    });
  } finally {
    global.document = previous.document; global.window = previous.window;
  }
});

test("spectrum comparison flags a tone present in only one experiment and sizes the noise band", () => {
  const spectrum = (scale, fs, windows, tone) => {
    const grid = Array.from({length: 129}, (_, index) => index * fs / 256);
    const density = grid.map((f) => 1e-5 * scale * (tone && Math.abs(f - 5) < 0.3 ? 30 : 1));
    return {
      status: "ok",
      metrics: [{key: "windows", value: windows}],
      plots: [{series: [
        {label: "Pooled Welch PSD", x: grid, y: density},
        {label: "95% confidence", x: grid.slice(1), y: density.slice(1).map((v) => v * 0.9), y2: density.slice(1).map((v) => v * 1.1), style: "band"},
        {label: "Noise floor (median)", x: [grid[1], grid.at(-1)], y: [1e-5 * scale, 1e-5 * scale], dashed: true},
      ]}],
    };
  };
  const result = spectrumComparison(spectrum(1, 31.25, 130, false), spectrum(1, 31.25, 130, true), ["A", "B"]);
  assert.ok(Math.abs(result.limit_db - 1.086) < 0.01);  // 1.96 * 4.343 * sqrt(4 / (1.89 * 130))
  assert.ok(result.significant_pct > 0 && result.significant_pct < 15);
  const worstIndex = result.ratio.series.find((curve) => curve.label === "B vs A").y.reduce((best, v, i, all) => v > all[best] ? i : best, 0);
  assert.ok(Math.abs(result.ratio.series.find((curve) => curve.label === "B vs A").x[worstIndex] - 5) < 0.3);
  assert.equal(result.bands.rows.at(-1)[0], "Total");
  assert.ok(result.bands.rows.at(-1)[3] > 0, "B has more total power");
  assert.match(result.summary, /Largest gap \+14\.8 dB at [45]\.\d\d Hz/);
  const same = spectrumComparison(spectrum(1, 31.25, 130, false), spectrum(1, 31.25, 130, false));
  assert.equal(same.significant_pct, 0);
  // Different sample rates are compared on the overlap only, using the coarser grid.
  const mixed = spectrumComparison(spectrum(1, 31.25, 130, false), spectrum(2, 50, 90, false));
  assert.ok(mixed.ratio.series.at(-1).x.at(-1) <= 15.7);
  assert.ok(Math.abs(mixed.ratio.series.find((curve) => curve.label === "B vs A").y[10] - 3.01) < 0.01);
  assert.equal(spectrumComparison({plots: []}, spectrum(1, 31.25, 130, false)), null);
  for (const plot of [result.overlay, result.ratio]) plotBounds(plot);
});

test("linear ticks land on round values and include zero", () => {
  assert.deepEqual(niceTicks(-3.161, 4.006), [-2, 0, 2, 4]);
  assert.deepEqual(niceTicks(0, 0.047), [0, 0.02, 0.04]);
});

test("spectrogram comparison shares one colour scale and acf comparison flags lag differences", () => {
  const map = (z_min, z_max) => ({title: "Spectrogram", heatmap: {x: [1, 2], y: [1, 2], z: [[0, 1], [1, 0]], z_min, z_max, z_label: "dB", markers: []}});
  const [a, b] = spectrogramComparison({plots: [{title: "PSD", series: []}, map(-3, 6)]}, {plots: [map(-5, 4)]});
  assert.equal(a.heatmap.z_min, -5);
  assert.equal(b.heatmap.z_max, 6);
  assert.equal(a.title, "A: Spectrogram");
  assert.equal(spectrogramComparison({plots: []}, {plots: [map(0, 1)]}), null);

  const acf = (values, n) => ({plots: [{title: "Autocorrelation", series: [
    {label: "Autocorrelation", x: values.map((v, i) => i + 1), y: values},
    {label: "95% white-noise limit", x: values.map((v, i) => i + 1), y: values.map(() => 1.96 / Math.sqrt(n))},
  ]}]});
  const result = acfComparison(acf([0.02, 0.01, 0, 0, 0, 0], 1800), acf([-0.2, 0.01, 0, 0, 0, 0], 1800));
  assert.ok(Math.abs(result.limit - 1.96 * Math.sqrt(2 / 1800)) < 1e-9);
  assert.equal(result.differing, 1);
  assert.equal(result.table.rows[0][4], "yes");
  assert.equal(result.table.rows[1][4], "no");
  assert.match(result.summary, /largest gap -0\.220 at lag 1/);
  assert.equal(acfComparison({plots: []}, acf([0.1], 100)), null);
  plotBounds(result.plot);
});

test("tone wander without a tone reads no tone instead of a dash", () => {
  assert.equal(formatMetric({key: "tone_wander_hz", value: null, unit: "Hz"}), "no tone");
  assert.equal(formatMetric({key: "tone_wander_hz", value: 1.5, unit: "Hz"}), "1.500");
  assert.equal(formatMetric({key: "peak_hz", value: null, unit: "Hz"}), "--");
});

test("direction split preference defaults off and the comparison needs both directions", () => {
  assert.equal(validateAnalysisPreferences({methods:["statistics"]}).split_directions, false);
  assert.throws(() => validateAnalysisPreferences({methods:["statistics"], split_directions: "yes"}));
  const made = [];
  const node = (tag, text) => { const item = {tag, text, children: [], append(...kids) { this.children.push(...kids); }, style: {}}; made.push(item); return item; };
  assert.equal(directionComparison([{key: "forward_count", value: 5}], node), null);
  const metrics = ["forward", "reverse"].flatMap((name, i) =>
    ["count", "bias_m", "std_m", "rmse_m", "p95_abs_m"].map((key) => ({key: `${name}_${key}`, value: i + 1})));
  assert.ok(directionComparison(metrics, node));
  assert.ok(made.some((item) => item.text === "Forward") && made.some((item) => item.text === "Reverse"));
});

test("autocorrelation high-pass window is validated", () => {
  assert.equal(validateAnalysisPreferences({methods:["statistics"]}).acf_highpass, 0);
  assert.equal(validateAnalysisPreferences({methods:["statistics"], acf_highpass: 40}).acf_highpass, 40);
  assert.throws(() => validateAnalysisPreferences({methods:["statistics"], acf_highpass: -1}));
  assert.throws(() => validateAnalysisPreferences({methods:["statistics"], acf_highpass: 1.5}));
});

test("experiment panel starts with swaps off without throwing", () => {
  const note = {hidden: false, textContent: "x", classList: {toggle() {}}};
  const form = {addEventListener() {}, elements: {duration_s: {value: "10"}, swaps_per_run: {value: "-1"}}};
  const elements = {"experiment-form": form, "swap-spacing": note};
  const context = {document: {getElementById: (id) => elements[id] ?? {addEventListener() {}, classList: {toggle() {}}}}};
  vm.runInNewContext(
    `${fs.readFileSync(require.resolve("../uwb_lab/static/experiments.js"), "utf8")}\nstartExperimentPanel({});`,
    context,
  );
  assert.equal(note.hidden, true);
  assert.equal(note.textContent, "");
});

const sweepBatch = {name: "S", notes: "", duration_s: 60, run_count: 5, interval_s: 5, start_delay_s: 0, manual_start: false, swaps_per_run: -1};

test("sweep counts every combination and estimates its duration", () => {
  const selected = {channel: [5, 9], preamble: [64, 128, 256], data_rate: [850], tx_power: [1, 2], sampling_hz: [10]};
  assert.equal(sweepCount(selected), 12);
  // 5 runs of 60 s with 4 intervals of 5 s, plus 4 s of radio changes, per combination
  assert.deepEqual(sweepSummary(sweepBatch, selected), {count: 12, seconds: 12 * (320 + 4)});
  assert.match(sweepSummary(sweepBatch, {...selected, preamble: []}).error, /Preamble/);
  assert.match(sweepSummary(sweepBatch, {...selected, sampling_hz: Array(20).fill(1), preamble: Array(20).fill(1)}).error, /too many/);
  assert.match(sweepSummary({...sweepBatch, manual_start: true}, selected).error, /manually/);
});

test("sweep payload carries the batch settings and the ticked values", () => {
  const selected = {channel: [5], preamble: [128], data_rate: [850, 6800], tx_power: [0xFEFEFEFE], sampling_hz: [1, 10]};
  const payload = sweepPayload(sweepBatch, selected, "2", true);
  assert.deepEqual(payload, {batch: sweepBatch, ...selected, jitter_ms: 2, shuffle: true});
  assert.throws(() => sweepPayload(sweepBatch, selected, "-1", false));
  assert.throws(() => sweepPayload(sweepBatch, {...selected, channel: []}, "0", false));
});

test("sweep rows show done, failed, running and pending combinations", () => {
  const sweep = {active: true, step: "batch", labels: ["a", "b", "c", "d"], total: 4,
    results: [{outcome: "completed"}, {outcome: "failed", error: "No valid measurements in the run"}]};
  assert.deepEqual(sweepRows(sweep).map((row) => row.state), ["done", "failed", "running", "pending"]);
  assert.equal(sweepRows({...sweep, active: false}).at(-1).state, "pending");
  assert.equal(sweepRows({...sweep, results: [{outcome: "stopped"}]})[0].state, "stopped");
});

test("sweep time left adds the combinations that have not started", () => {
  const experiment = {active: false, run_count: 1, duration_s: 10, interval_s: 0, start_delay_s: 0};
  const sweep = {total: 4, results: [{}]};
  assert.equal(sweepTimeLeft(sweep, experiment), 3 * 14);
  const running = {...experiment, active: true, phase: "recording", run_index: 1, remaining_s: 6};
  assert.equal(sweepTimeLeft(sweep, running), 6 + 2 * 14);
});

test("sweep chips default to the current board settings", () => {
  const state = {channel: 9, preamble: 256, data_rate: 6800, tx_power: 0x85858585, period_ms: 100};
  assert.deepEqual(sweepDefaults(state), {channel: [9], preamble: [256], data_rate: [6800], tx_power: [0x85858585], sampling_hz: [10]});
  assert.deepEqual(sweepDefaults({...state, tx_power: 0x12345678}).tx_power, []);
  assert.deepEqual(sweepDefaults({...state, period_ms: 800}).sampling_hz, [1]);
  assert.deepEqual(sweepDefaults(null).channel, [5]);
  assert.equal(formatSweepDuration(45), "45 s");
  assert.equal(formatSweepDuration(14 * 60), "14 min");
  assert.equal(formatSweepDuration(2 * 3600 + 5 * 60), "2 h 05 min");
});

const SWEEP_METRICS = [
  {key: "sigma_1s_mm", label: "1 s precision", unit: "mm", kind: "log", better: "low"},
  {key: "bias_mm", label: "Bias", unit: "mm", kind: "linear", better: "zero"},
  {key: "yield_pct", label: "Yield", unit: "%", kind: "linear", better: "high"},
];
const sweepRow = (index, preamble, power, sigma, bias, yieldPct, extra = {}) => ({
  index, label: `pre${preamble} ${power}dB`, n: 100, rel_se: 0.02, sigma_1s_mm: sigma, bias_mm: bias, yield_pct: yieldPct,
  settings: {preamble, tx_power_db: power}, ...extra,
});
const SWEEP_DATA = {
  metrics: SWEEP_METRICS,
  factors: [
    {key: "preamble", title: "Preamble", levels: [{value: 128, label: "128"}, {value: 512, label: "512"}]},
    {key: "tx_power_db", title: "TX power", levels: [{value: -12, label: "-12 dB"}, {value: 0, label: "0 dB"}]},
  ],
  combinations: [
    sweepRow(1, 128, 0, 3.0, 2, 97), sweepRow(2, 128, -12, 3.03, -4, 90),
    sweepRow(3, 512, 0, 4.5, 1, 97), sweepRow(4, 512, -12, 4.5, 3, 40),
    sweepRow(5, 512, -18, null, null, 0, {n: 0, rel_se: null, settings: {preamble: 512, tx_power_db: -18}}),
  ],
  effects: {
    sigma_1s_mm: [
      {factor: "preamble", share: 0.9, span: 1.5, levels: []},
      {factor: "tx_power_db", share: 0.05, span: 1.0, levels: []},
    ],
  },
};

test("sweep ranking orders by the metric's direction and flags combinations tied with the best", () => {
  const [precision, bias, yieldPct] = SWEEP_METRICS;
  const byPrecision = sweepRanking(SWEEP_DATA.combinations, precision);
  assert.deepEqual(byPrecision.ranked.map((item) => item.row.index), [1, 2, 3, 4]);
  assert.deepEqual(byPrecision.ranked.map((item) => item.tied), [false, true, false, false]);
  assert.deepEqual(byPrecision.unranked.map((item) => item.row.index), [5]);
  assert.deepEqual(sweepRanking(SWEEP_DATA.combinations, bias).ranked.map((item) => item.row.index), [3, 1, 4, 2]);
  assert.equal(sweepRanking(SWEEP_DATA.combinations, bias).ranked.some((item) => item.tied), false);
  assert.deepEqual(sweepRanking(SWEEP_DATA.combinations, yieldPct).ranked.map((item) => item.row.index).slice(0, 2), [1, 3]);
  assert.equal(sweepRanking([], precision).best, null);
});

test("sweep verdict names the best combination, the lever and the spread", () => {
  const verdict = sweepVerdict(SWEEP_DATA, SWEEP_METRICS[0]);
  assert.equal(verdict.best.row.index, 1);
  assert.equal(verdict.tied, 1);
  assert.equal(verdict.lever.factor, "preamble");
  assert.equal(verdict.spread, 1.5);
  assert.equal(sweepSettingsText(SWEEP_DATA, verdict.best.row), "128 · 0 dB");
  assert.equal(sweepSettingsText({factors: [], combinations: []}, {label: "ch5"}), "ch5");
  assert.equal(sweepVerdict(SWEEP_DATA, SWEEP_METRICS[1]).spread, 7);
});

test("sweep grid averages the metric per pair of settings and colours by how good it is", () => {
  const grid = sweepGrid(SWEEP_DATA, SWEEP_METRICS[0]);
  assert.equal(grid.rowFactor.key, "preamble");
  assert.equal(grid.columnFactor.key, "tx_power_db");
  const values = grid.cells.flat().map((cell) => cell.value);
  [3.03, 3.0, 4.5, 4.5].forEach((expected, index) => assert.ok(Math.abs(values[index] - expected) < 1e-9));
  assert.ok(Math.abs(grid.lowScore - 3.0) < 1e-9 && Math.abs(grid.highScore - 4.5) < 1e-9);
  assert.equal(sweepGrid({...SWEEP_DATA, factors: [SWEEP_DATA.factors[0]]}, SWEEP_METRICS[0]), null);
});

test("sweep values keep a sign on the bias and unit-sized precision", () => {
  assert.equal(formatSweepValue(2.345, SWEEP_METRICS[0]), "2.35");
  assert.equal(formatSweepValue(23.45, SWEEP_METRICS[0]), "23.4");
  assert.equal(formatSweepValue(4, SWEEP_METRICS[1]), "+4.00");
  assert.equal(formatSweepValue(-4, SWEEP_METRICS[1]), "-4.00");
  assert.equal(formatSweepValue(null, SWEEP_METRICS[0]), "—");
  assert.equal(formatSweepValue(96.94, SWEEP_METRICS[2]), "97");
});
