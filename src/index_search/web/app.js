"use strict";

// Everything from the server is rendered with textContent / DOM nodes, never as HTML markup.

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";
const SOURCE_LABEL = { worldbank: "World Bank", eurostat: "Eurostat", comtrade: "UN Comtrade", imf: "IMF", fred: "FRED" };
const VAR_STATUS = {
  planned: ["neutral", "planned"],
  scouting: ["agent", "scout searching…"],
  selected: ["agent", "series selected"],
  unresolved: ["warn", "unresolved"],
  downloaded: ["neutral", "downloaded"],
  failed: ["bad", "download failed"],
  accepted: ["ok", "accepted"],
  rejected: ["bad", "rejected by QA"],
};
const RUN_STATUS = { queued: "neutral", running: "agent", completed: "ok", failed: "bad" };
const FILE_LABEL = {
  "panel.xlsx": "Download Excel",
  "panel.csv": "panel.csv",
  "dictionary.csv": "dictionary.csv",
  "raw_long.csv": "raw_long.csv",
  "plan.json": "plan.json",
  "qa_report.json": "qa_report.json",
  "report.md": "report.md",
};

const state = { health: null, plan: null, request: "", runId: null, run: null, timer: null, chartVar: null, exampleId: null, sample: null, recorded: false, viewVersion: 0, chartVersion: 0, chartData: null };

// ---------------------------------------------------------------- helpers

function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.text !== undefined) node.textContent = String(options.text);
  if (options.className) node.className = options.className;
  if (options.title) node.title = options.title;
  for (const child of children) if (child !== null && child !== undefined) node.append(child);
  return node;
}

function svg(tag, attributes = {}, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
  if (text !== undefined) node.textContent = String(text);
  return node;
}

const badge = (kind, text, title) => el("span", { className: `badge ${kind}`, text, title });

function showError(message, code) {
  $("error").textContent = message || "";
  $("error").hidden = !message;
  // Public demo: when a cap is reached, point to the recorded example instead.
  const exampleUrl = state.health && state.health.example_url;
  if (message && code === "demo_limit" && exampleUrl) {
    const link = el("a", { text: "See a recorded run of the agents" });
    link.href = exampleUrl;
    $("error").append(" ", link, ".");
  }
}

async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: "same-origin", cache: "no-store" });
  } catch {
    return { ok: false, status: 0, data: null, message: "Could not reach the server. Check your connection and try again." };
  }
  let data = null;
  try { data = await response.json(); } catch { data = null; }
  const code = data && data.error ? data.error.code : "";
  const message = data && data.error ? data.error.message : response.ok ? "" : `HTTP ${response.status}`;
  return { ok: response.ok, status: response.status, data, message, code };
}

function fmtNumber(text) {
  if (text === "" || text === null || text === undefined) return "";
  const value = Number(text);
  if (!Number.isFinite(value)) return String(text);
  if (Math.abs(value) >= 1e7) return value.toExponential(4);
  return value.toLocaleString("en-US", { maximumFractionDigits: Math.abs(value) >= 100 ? 1 : 3 });
}

function timeOf(iso) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

// ---------------------------------------------------------------- pandas-style text

function columnFormatter(values) {
  // Like pandas: one format per column. Large magnitudes switch to scientific notation.
  const numbers = values.filter((v) => v !== "" && v !== null && v !== undefined).map(Number);
  if (!numbers.length || numbers.some((n) => !Number.isFinite(n))) return (v) => (v === "" || v == null ? "NaN" : String(v));
  const max = Math.max(...numbers.map(Math.abs));
  const integers = numbers.every((n) => Number.isInteger(n));
  if (max >= 1e8) return (v) => (v === "" || v == null ? "NaN" : Number(v).toExponential(4));
  const digits = integers ? 0 : max >= 1000 ? 1 : 3;
  return (v) => (v === "" || v == null ? "NaN" : Number(v).toFixed(digits));
}

function headString(header, rows, { numeric = true } = {}) {
  const formatters = header.map((_, i) =>
    i === 0 || !numeric ? (v) => (v === "" || v == null ? "NaN" : String(v)) : columnFormatter(rows.map((r) => r[i])));
  const cells = rows.map((row) => row.map((value, i) => formatters[i](value)));
  const index = String(Math.max(rows.length - 1, 0)).length;
  const widths = header.map((name, i) => Math.max(String(name).length, ...cells.map((row) => (row[i] || "").length)));
  const line = (label, values) => label.padEnd(index) + values.map((v, i) => `  ${String(v).padStart(widths[i])}`).join("");
  return [line("", header), ...cells.map((row, n) => line(String(n), row))].join("\n");
}

// ---------------------------------------------------------------- chart

function niceStep(range) {
  const raw = range / 4;
  const magnitude = 10 ** Math.floor(Math.log10(raw || 1));
  const ratio = raw / magnitude;
  return (ratio >= 5 ? 10 : ratio >= 2 ? 5 : ratio >= 1 ? 2 : 1) * magnitude;
}

function lineChart(periods, series) {
  const width = Math.max(300, $("chart").clientWidth || 760), height = 260, pad = { left: 62, right: 52, top: 14, bottom: 28 };
  const values = series.flatMap((s) => s.values.filter((v) => v !== null));
  if (values.length === 0) return el("p", { className: "small", text: "No values to chart." });
  let low = Math.min(0, ...values), high = Math.max(0, ...values);
  if (Math.min(...values) > 0 && Math.min(...values) > high * 0.5) low = Math.min(...values) * 0.9;
  const step = niceStep(high - low || 1);
  low = Math.floor(low / step) * step;
  high = Math.ceil(high / step) * step;
  const x = (i) => pad.left + (periods.length === 1 ? 0.5 : i / (periods.length - 1)) * (width - pad.left - pad.right);
  const y = (v) => pad.top + ((high - v) / (high - low || 1)) * (height - pad.top - pad.bottom);
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, class: "chart", role: "img" });
  root.append(svg("title", {}, "Line chart of " + series.map((s) => s.label).join(", ")));
  for (let tick = low; tick <= high + step / 2; tick += step) {
    root.append(svg("line", { x1: pad.left, x2: width - pad.right, y1: y(tick), y2: y(tick), class: Math.abs(tick) < 1e-12 ? "zero-line" : "grid-line" }));
    root.append(svg("text", { x: pad.left - 6, y: y(tick) + 4, "text-anchor": "end" }, fmtNumber(tick)));
  }
  const stride = Math.max(1, Math.ceil(periods.length / Math.max(2, Math.floor((width - 114) / 70))));
  periods.forEach((period, i) => {
    if ((i % stride === 0 && i < periods.length - stride / 2) || i === periods.length - 1) root.append(svg("text", { x: x(i), y: height - 8, "text-anchor": "middle" }, period));
  });
  const labels = [];
  series.forEach((item, index) => {
    const css = `s${index % 5}`;
    let segment = [];
    const flush = () => {
      if (segment.length > 1) root.append(svg("polyline", { class: `series ${css}`, points: segment.join(" ") }));
      segment = [];
    };
    item.values.forEach((value, i) => {
      if (value === null) { flush(); return; }
      segment.push(`${x(i)},${y(value)}`);
      if (periods.length <= 40) {
        const dot = svg("circle", { cx: x(i), cy: y(value), r: 3, class: css });
        dot.append(svg("title", {}, `${item.label} ${periods[i]}: ${fmtNumber(value)}`));
        root.append(dot);
      }
    });
    flush();
    const last = item.values.map((v, i) => [v, i]).filter(([v]) => v !== null).pop();
    if (last) labels.push({ y: y(last[0]), x: x(last[1]) + 8, text: item.label, css });
  });
  labels.sort((a, b) => a.y - b.y);
  for (let i = 1; i < labels.length; i += 1) labels[i].y = Math.max(labels[i].y, labels[i - 1].y + 14);
  for (const label of labels) root.append(svg("text", { x: label.x, y: label.y + 4, class: `label ${label.css}` }, label.text));
  return root;
}

// ---------------------------------------------------------------- markdown (safe subset)

function inline(text) {
  const nodes = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) nodes.push(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    nodes.push(token.startsWith("**") ? el("strong", { text: token.slice(2, -2) }) : el("code", { text: token.slice(1, -1) }));
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(document.createTextNode(text.slice(last)));
  return nodes;
}

function renderMarkdown(markdown) {
  const out = [];
  const lines = markdown.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (!line.trim()) continue;
    const heading = line.match(/^(#{1,3})\s+(.*)$/);
    if (heading) { out.push(el(`h${heading[1].length}`, {}, inline(heading[2]))); continue; }
    if (line.startsWith("> ")) { out.push(el("blockquote", {}, inline(line.slice(2)))); continue; }
    if (line.startsWith("|")) {
      const rows = [];
      while (i < lines.length && lines[i].startsWith("|")) { rows.push(lines[i]); i += 1; }
      i -= 1;
      const parse = (row) => row.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const table = el("table");
      const [head, , ...body] = rows;
      table.append(el("thead", {}, [el("tr", {}, parse(head).map((c) => el("th", {}, inline(c))))]));
      table.append(el("tbody", {}, body.map((r) => el("tr", {}, parse(r).map((c) => el("td", {}, inline(c)))))));
      out.push(el("div", { className: "table-wrap" }, [table]));
      continue;
    }
    if (line.startsWith("- ")) {
      const items = [];
      while (i < lines.length && lines[i].startsWith("- ")) { items.push(el("li", {}, inline(lines[i].slice(2)))); i += 1; }
      i -= 1;
      out.push(el("ul", {}, items));
      continue;
    }
    out.push(el("p", {}, inline(line)));
  }
  return out;
}

// ---------------------------------------------------------------- health, examples, runs list

async function loadHealth() {
  const result = await api("/v1/health"); // not /healthz: Cloud Run reserves paths ending in "z"
  if (!result.ok || !result.data) {
    showError(result.message || "Could not connect. Please reload the page.");
    return;
  }
  state.health = result.data;
  const h = result.data;
  $("plan-button").disabled = !h.llm_configured;
  document.querySelector('a[href="/docs"]').hidden = h.public;
  if (!h.llm_configured) {
    $("request-hint").textContent = h.public
      ? "Live requests are unavailable right now. You can still view the completed example."
      : "Add GEMINI_API_KEY to .env and restart to create datasets. The example works without a key.";
    $("request-hint").hidden = false;
  }
  if (h.public) {
    loadQuota();
    if (h.example_url) {
      $("demo-example-link").href = h.example_url;
      $("demo-example-line").hidden = false;
      $("example-button").disabled = false;
    }
  }
  $("coverage-sources").replaceChildren(...h.sources.map((s) => el("div", { className: "source-card" }, [
    el("div", { className: "top" }, [el("strong", { text: s.label }), badge(s.enabled ? "ok" : "neutral", s.enabled ? "on" : "needs key")]),
    el("div", { text: s.coverage.replace(/^[^:]+:\s*/, "") }),
    el("div", { className: "freq", text: `Frequencies: ${s.frequencies.join(", ")}` }),
  ])));

}

// Check the active code, not the shared network or spending caps.
let codeLimit = "";

async function loadQuota() {
  const result = await api("/v1/me");
  if (!result.ok || !result.data?.public) return result;
  const q = result.data;
  const runsLeft = Math.max(0, Math.min(q.runs_per_day - q.runs_today, q.max_runs - q.runs_total));
  codeLimit = q.runs_total >= q.max_runs ? "This code has no runs left."
    : runsLeft === 0 ? "This code has no runs left today." : "";
  $("request-hint").textContent = `${runsLeft} demo run${runsLeft === 1 ? "" : "s"} remaining · code valid until ${q.expires}.`;
  $("request-hint").hidden = !!codeLimit;
  renderCodeLimit();
  return result;
}

function renderCodeLimit() {
  const notice = $("code-limit");
  const onRun = !$("run-card").hidden && !state.recorded;
  // Keep the current session while polling and let the visitor download the last run.
  notice.hidden = !codeLimit || (onRun && ["queued", "running"].includes(state.run.state.status));
  if (notice.hidden) return;
  const anchor = onRun ? "result-actions" : $("plan-card").hidden ? "request-hint" : "run-hint";
  $(anchor).after(notice);
  $("code-limit-message").textContent = codeLimit +
    (onRun && state.run.state.files.length ? " Download your files before switching codes." : "");
}

async function loadExamples() {
  const result = await api("/v1/examples");
  if (!result.ok) return;
  const featured = result.data.filter((example) => example.demo_title);
  $("examples").replaceChildren(...(featured.length ? featured : result.data).slice(0, 3).map((example) => {
    const chip = el("button", { className: "chip", title: example.request }, [
      el("strong", { text: example.demo_title || example.title }),
      example.demo_description ? el("span", { text: example.demo_description }) : null,
    ]);
    chip.type = "button";
    chip.addEventListener("click", () => { $("request").value = example.request; $("request").focus(); });
    return chip;
  }));
}

async function loadRuns() {
  const result = await api("/v1/runs");
  if (!result.ok) return;
  const example = result.data.find((run) => run.example && run.status === "completed");
  state.exampleId = example ? example.id : null;
  $("example-button").disabled = !(state.sample || state.exampleId || state.health?.example_url);
  const personal = result.data.filter((run) => !run.example);
  $("runs-box").hidden = personal.length === 0;
  $("runs-count").textContent = String(personal.length);
  $("runs").replaceChildren(...personal.map((run) => {
    const right = el("span", { className: "row tight" }, [
      run.example ? badge("agent", "example") : null,
      badge(RUN_STATUS[run.status] || "neutral", `${run.status}${run.variables ? ` · ${run.accepted}/${run.variables} series` : ""}`),
      el("span", { className: "when", text: new Date(run.created_at).toLocaleString() }),
    ]);
    const button = el("button", {}, [el("span", { text: run.title }), right]);
    button.type = "button";
    if (run.id === state.runId) button.classList.add("current");
    button.addEventListener("click", () => openRun(run.id, true));
    return el("li", {}, [button]);
  }));
}

// A visitor can inspect the bundled example without unlocking or spending a run.
function fileURL(run, name) {
  const base = state.recorded ? "/v1/example" : `/v1/runs/${encodeURIComponent(run.id)}`;
  return `${base}/files/${encodeURIComponent(name)}`;
}

function elapsed(run) {
  if (!run.finished_at) return "—";
  const seconds = (new Date(run.finished_at) - new Date(run.created_at)) / 1000;
  return Number.isFinite(seconds) && seconds >= 0 ? `${Math.round(seconds)} s` : "—";
}

function costLabel(run) {
  return run.budget?.estimated ? "estimated AI cost" : "AI cost";
}

function costValue(run) {
  const value = run.budget?.spent_usd;
  return typeof value === "number" && Number.isFinite(value) ? `$${value.toFixed(2)}` : "—";
}

async function loadSample() {
  const result = await api("/v1/example");
  if (!result.ok) return;
  state.sample = result.data;
  const { state: run, preview } = result.data;
  $("sample-card").hidden = true;
  $("example-button").setAttribute("aria-expanded", "false");
  $("example-button").textContent = "Show example";
  $("example-button").disabled = false;
  $("sample-description").textContent = run.title;
  $("sample-shape").textContent = `${preview.panel.total} rows × ${Math.max(0, preview.panel.header.length - 1)} columns`;
  const dict = preview.dictionary;
  const column = dict.header.indexOf("column");
  const geo = dict.header.indexOf("geo");
  const label = dict.header.indexOf("label");
  const unit = dict.header.indexOf("unit");
  const first = dict.rows[0];
  // Two series of the same indicator make a legible, truthful workbook preview.
  const selected = first ? dict.rows.filter((r) => r[column].split("__")[0] === first[column].split("__")[0]).slice(0, 2) : [];
  const indexes = [0, ...selected.map((r) => preview.panel.header.indexOf(r[column]))];
  const header = ["Year", ...selected.map((r) => r[geo])];
  $("sample-table").replaceChildren(
    el("thead", {}, [el("tr", {}, header.map((text) => el("th", { text })))]),
    el("tbody", {}, preview.panel.rows.slice(0, 3).map((row) => el("tr", {}, indexes.map((i) => el("td", { text: i ? fmtNumber(row[i]) : row[i] }))))),
  );
  $("sample-caption").textContent = first ? `${first[label]} · ${first[unit]}` : "Saved workbook preview";
  $("sample-metrics").replaceChildren(
    stat(`${run.variables.filter((v) => v.status === "accepted").length}/${run.variables.length}`, "variables included"),
    stat(elapsed(run), "run time"),
    stat(costValue(run), costLabel(run)),
  );
  $("sample-download").hidden = !run.files.includes("panel.xlsx");
}

function toggleSample() {
  if ($("request").readOnly) return;
  const alreadyOpen = state.recorded && !$("run-card").hidden && !$("request-view").hidden;
  if (alreadyOpen) {
    state.recorded = false;
    showView("request");
    return;
  }
  openSample();
}

function openSample() {
  if ($("request").readOnly) return;
  if (!state.sample) {
    if (state.exampleId) openRun(state.exampleId, true);
    else if (state.health?.example_url) window.location.assign(state.health.example_url);
    return;
  }
  clearTimeout(state.timer);
  state.viewVersion += 1;
  state.chartVersion += 1;
  state.chartData = null;
  state.chartVar = null;
  state.recorded = true;
  state.run = state.sample;
  state.runId = state.sample.state.id;
  $("technical-details").open = false;
  showError("");
  renderRun();
  $("run-card").scrollIntoView({ behavior: "smooth", block: "start" });
}

// ---------------------------------------------------------------- access on demand

let pendingDemoAction = null;
let demoWidget = null;
let turnstileLoaded = null;
let unlockingDemo = false;

function setDemoError(message) {
  const error = $("demo-access-error");
  error.textContent = message;
  error.hidden = !message;
}

function loadTurnstile() {
  if (!turnstileLoaded) {
    turnstileLoaded = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      // The native load event means the API is ready. turnstile.ready() rejects
      // dynamically loaded async scripts and would leave this promise pending.
      script.onload = () => window.turnstile ? resolve() : reject(new Error("Turnstile unavailable"));
      script.onerror = () => {
        script.remove();
        reject(new Error("Turnstile unavailable"));
      };
      document.head.append(script);
    }).catch((error) => {
      turnstileLoaded = null;
      throw error;
    });
  }
  return turnstileLoaded;
}

async function askForDemoCode(resume) {
  const dialog = $("demo-access");
  if (dialog.open) return;
  pendingDemoAction = resume;
  $("demo-access-title").textContent = codeLimit ? "Enter another access code" : "Enter your access code";
  setDemoError("");
  $("demo-continue").disabled = true;
  dialog.showModal();
  try {
    await loadTurnstile();
    if (!dialog.open || pendingDemoAction !== resume || demoWidget !== null) return;
    demoWidget = window.turnstile.render("#demo-check", {
      sitekey: $("demo-check").dataset.sitekey,
      size: "flexible",
      callback: () => { $("demo-continue").disabled = unlockingDemo; setDemoError(""); },
      "expired-callback": () => { $("demo-continue").disabled = true; },
      "error-callback": () => {
        $("demo-continue").disabled = true;
        setDemoError("Verification didn’t load. Close this window and submit your query again to retry.");
      },
    });
  } catch {
    if (dialog.open && pendingDemoAction === resume) {
      setDemoError("Verification didn’t load. Close this window and submit your query again to retry.");
    }
  }
}

async function unlockDemo(event) {
  event.preventDefault();
  const resume = pendingDemoAction;
  const button = $("demo-continue");
  if (!resume || demoWidget === null || button.disabled || unlockingDemo) return;
  const code = $("demo-code").value.trim();
  const token = window.turnstile.getResponse(demoWidget);
  if (!code || !token) { setDemoError("Enter your access code and complete verification."); return; }
  unlockingDemo = true;
  button.disabled = true;
  setDemoError("");
  const result = await api("/v1/access", {
    method: "POST", body: { code, token, require_runs: !!codeLimit },
  });
  let error = result.ok ? "" : result.message;
  if (result.ok) {
    // Run history and downloads belong to the code that created them.
    if (!$("run-card").hidden && !state.recorded) newRequest(true);
    $("runs-box").hidden = true;
    $("runs").replaceChildren();
    loadRuns();
    const session = await loadQuota();
    if (!session.ok) error = session.message;
    else if (codeLimit) error = codeLimit + " Try another code.";
  }
  unlockingDemo = false;
  // If the visitor cancelled during verification, don't run the query.
  if (pendingDemoAction !== resume || !$("demo-access").open) {
    if (demoWidget !== null && window.turnstile.getResponse(demoWidget)) button.disabled = false;
    return;
  }
  if (error) {
    window.turnstile.reset(demoWidget);
    setDemoError(error);
    $("demo-code").select();
    return;
  }
  pendingDemoAction = null;
  $("demo-access").close();
  showError("");
  await resume();
}

// ---------------------------------------------------------------- plan

async function draftPlan(event) {
  event.preventDefault();
  const request = $("request").value.trim();
  if (request.length < 10) { showError("Describe the data you need in a sentence or two."); return; }
  const button = $("plan-button");
  if (button.disabled) return;
  button.disabled = true;
  showError("");
  // Don't send the visitor's query before the server confirms their session.
  if ($("demo-check").dataset.sitekey) {
    const session = await loadQuota();
    if (!session.ok || codeLimit) {
      button.disabled = false;
      if (session.code === "access_required" || session.ok) askForDemoCode(() => submitPlan(request));
      else showError(session.message, session.code);
      return;
    }
  }
  await submitPlan(request);
}

const PLAN_PHASES = [
  "Reading your request…",
  "Selecting official sources and geographies…",
  "Structuring variables and frequency rules…",
];
let planPhaseTimer = null;

function setPlanLoading(active) {
  clearInterval(planPhaseTimer);
  planPhaseTimer = null;
  const button = $("plan-button");
  button.classList.toggle("is-loading", active);
  $("plan-loading").hidden = !active;
  if (!active) return;
  let step = 0;
  $("plan-loading-text").textContent = PLAN_PHASES[0];
  planPhaseTimer = setInterval(() => {
    step = (step + 1) % PLAN_PHASES.length;
    $("plan-loading-text").textContent = PLAN_PHASES[step];
  }, 2200);
}

async function submitPlan(request) {
  const button = $("plan-button");
  button.disabled = true;
  button.textContent = "Creating your plan…";
  setPlanLoading(true);
  $("request").readOnly = true;
  $("examples").inert = true;
  $("runs-box").inert = true;
  $("sample-card").inert = true;
  $("example-button").disabled = true;
  showError("");
  const result = await api("/v1/plan", { method: "POST", body: { request } });
  setPlanLoading(false);
  button.disabled = false;
  button.textContent = "Create a plan";
  $("request").readOnly = false;
  $("examples").inert = false;
  $("runs-box").inert = false;
  $("sample-card").inert = false;
  $("example-button").disabled = !(state.sample || state.exampleId || state.health?.example_url);
  if (result.code === "access_required") { askForDemoCode(() => submitPlan(request)); return; }
  if (result.code === "demo_limit") loadQuota();
  if (!result.ok) { showError(result.message, result.code); return; }
  state.plan = result.data.plan;
  state.request = request;
  $("plan-cost").textContent = `parser ${result.data.model} · $${Number(result.data.cost_usd).toFixed(4)}`;
  $("plan-details").open = false;
  renderPlan();
  $("plan-card").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderPlan() {
  const plan = state.plan;
  showView("plan");
  $("plan-name").textContent = plan.title;
  $("plan-summary").textContent = plan.summary;
  const collectable = plan.variables.some((v) => v.status === "active");
  $("plan-empty").hidden = collectable;
  $("run-button").disabled = !collectable;
  $("start-year").value = plan.start_year;
  $("end-year").value = plan.end_year;
  $("frequency").value = plan.frequency;
  $("plan-rows").replaceChildren(...plan.variables.map((v) => {
    const active = v.status === "active";
    const box = el("input");
    box.type = "checkbox";
    box.checked = active;
    box.disabled = !active;
    box.dataset.slug = v.slug;
    box.setAttribute("aria-label", `Include ${v.label}`);
    const row = el("tr", { className: active ? "" : "off" }, [
      el("td", {}, [box]),
      el("td", {}, [el("div", { text: v.label }), active ? null : el("div", { className: "notes", text: v.notes })]),
      el("td", {}, [active ? badge("neutral", SOURCE_LABEL[v.source] || v.source) : badge("warn", "unresolved")]),
      el("td", { text: v.geos.join(", ") || "—" }),
    ]);
    box.addEventListener("change", () => { row.classList.toggle("off", !box.checked); updatePlanOverview(); });
    return row;
  }));

  updatePlanOverview();
}

function updatePlanOverview() {
  const chosen = new Set([...$("plan-rows").querySelectorAll("input:checked")].map((b) => b.dataset.slug));
  const selected = state.plan.variables.filter((v) => chosen.has(v.slug));
  const geos = [...new Set(selected.flatMap((v) => v.geos))];
  const names = new Intl.DisplayNames(["en"], { type: "region" });
  const geoLabel = (geo) => {
    if (/^[A-Z]{2}$/.test(geo)) return names.of(geo);
    return { CHL: "Chile", PER: "Peru", BRA: "Brazil", MEX: "Mexico", USA: "United States", JPN: "Japan", DEU: "Germany", FRA: "France", ESP: "Spain", WLD: "World", EU27: "European Union" }[geo] || geo;
  };
  $("plan-overview").textContent = `${geos.map(geoLabel).join(", ") || "No variables selected"} · ${$("start-year").value}–${$("end-year").value} · ${$("frequency").selectedOptions[0].textContent}`;
  $("plan-variables").replaceChildren(...selected.map((v) => el("li", { text: v.label })));
  $("run-button").disabled = selected.length === 0;
  const unavailable = state.plan.variables.filter((v) => v.status !== "active");
  $("plan-warnings").hidden = !unavailable.length;
  $("plan-warnings").replaceChildren(...unavailable.map((v) => el("p", { text: `${v.label}: ${v.notes || "Not available from the supported sources."}` })));
}

async function runPlan() {
  if ($("run-button").disabled) return;
  for (const id of ["start-year", "end-year"]) {
    if (!$(id).checkValidity()) {
      $("plan-details").open = true;
      $(id).reportValidity();
      return;
    }
  }
  if (Number($("start-year").value) > Number($("end-year").value)) { showError("The start year must be before the end year."); return; }
  const chosen = new Set([...$("plan-rows").querySelectorAll("input:checked")].map((b) => b.dataset.slug));
  const plan = {
    ...state.plan,
    start_year: Number($("start-year").value),
    end_year: Number($("end-year").value),
    frequency: $("frequency").value,
    variables: state.plan.variables.filter((v) => chosen.has(v.slug) || v.status !== "active"),
  };
  if (!plan.variables.some((v) => v.status === "active")) { showError("Select at least one variable to collect."); return; }
  await submitRun({ request: state.request, plan });
}

async function submitRun(body) {
  const button = $("run-button");
  button.disabled = true;
  button.classList.add("is-loading");
  button.textContent = "Starting…";
  $("edit-request").disabled = true;
  $("new-button").disabled = true;
  $("plan-details").inert = true;
  $("runs-box").inert = true;
  $("sample-card").inert = true;
  showError("");
  const result = await api("/v1/runs", { method: "POST", body });
  button.classList.remove("is-loading");
  button.disabled = false;
  button.textContent = "Build dataset";
  $("edit-request").disabled = false;
  $("new-button").disabled = false;
  $("plan-details").inert = false;
  $("runs-box").inert = false;
  $("sample-card").inert = false;
  if (result.code === "access_required") { askForDemoCode(() => submitRun(body)); return; }
  if (result.code === "demo_limit") loadQuota();
  if (!result.ok) { showError(result.message, result.code); return; }
  if (state.health?.public) loadQuota();
  openRun(result.data.id, true);
}

// ---------------------------------------------------------------- run view

async function openRun(id, scroll) {
  clearTimeout(state.timer);
  if (state.runId !== id) {
    state.chartVar = null;
    state.chartData = null;
    state.viewVersion += 1;
    $("technical-details").open = false;
  }
  const version = state.viewVersion;
  state.runId = id;
  const result = await api(`/v1/runs/${encodeURIComponent(id)}`);
  if (state.runId !== id || version !== state.viewVersion) return;
  if (!result.ok) { showError(result.message, result.code); return; }
  state.recorded = false;
  state.run = result.data;
  showError("");
  renderRun();
  loadRuns();
  if (scroll) $("run-card").scrollIntoView({ behavior: "smooth", block: "start" });
  const status = result.data.state.status;
  if (status === "running" || status === "queued") state.timer = setTimeout(() => openRun(id, false), 1200);
}

function renderRun() {
  const run = state.run.state;
  showView(state.recorded ? "example" : "run");
  const running = run.status === "queued" || run.status === "running";
  const hasExcel = run.files.includes("panel.xlsx");
  const missing = run.variables.some((v) => ["unresolved", "failed", "rejected"].includes(v.status));
  $("run-name").textContent = state.recorded ? "Example run · From question to dataset" : running ? "Building your dataset" : run.status === "failed" ? "This run could not finish" : !hasExcel ? "No dataset could be built" : missing ? "Your dataset is ready, with gaps" : "Your dataset is ready";
  $("another-request").textContent = state.recorded ? "Hide example" : "Start another request";
  $("dataset-name").textContent = run.title;
  renderProgress(run);
  renderNotices(run, state.run.preview);
  const runBadge = $("run-badge");
  runBadge.className = `badge ${RUN_STATUS[run.status] || "neutral"}`;
  runBadge.textContent = run.example ? "Recorded example" : running ? "In progress" : run.status === "failed" ? "Stopped" : "Finished";

  $("run-request").textContent = run.request.trim() || "(a reviewed plan was submitted directly)";
  renderStats(run, state.run.preview);
  $("result-metrics").hidden = running;
  const sourcesUsed = new Set(run.variables.filter((v) => v.status === "accepted").map((v) => v.source)).size;
  $("result-metrics").replaceChildren(stat(elapsed(run), "run time"), stat(costValue(run), costLabel(run)), stat(sourcesUsed, "sources used"));

  $("stages").replaceChildren(...run.stages.map((stage) => el("li", { className: stage.status }, [
    el("div", { className: `kind ${stage.kind}`, text: stage.kind === "agent" ? "AI agent" : "Python" }),
    el("div", { className: "name" }, [stage.status === "running" ? el("span", { className: "pulse" }) : null, document.createTextNode(stage.label)]),
    el("div", { className: "detail", text: stage.detail || stage.status }),
  ])));

  $("var-grid").replaceChildren(...run.variables.map((v) => {
    const [kind, label] = VAR_STATUS[v.status] || ["neutral", v.status];
    const s = v.selection;
    const qa = [];
    if (v.qa.identity !== "not_run") qa.push(badge({ match: "ok", partial: "warn", mismatch: "bad" }[v.qa.identity], `identity: ${v.qa.identity}`, v.qa.identity_reason));
    if (v.qa.refetch !== "not_run") qa.push(badge(v.qa.refetch === "pass" ? "ok" : "bad", `re-download: ${v.qa.refetch}`, v.qa.refetch_detail));
    else if (v.qa.refetch_detail) qa.push(badge("neutral", "re-check unavailable", v.qa.refetch_detail));
    if (v.qa.anomalies.length) qa.push(badge("warn", `${v.qa.anomalies.length} flag${v.qa.anomalies.length > 1 ? "s" : ""}`, v.qa.anomalies.join("\n")));
    return el("div", { className: "var" }, [
      el("div", { className: "var-top" }, [el("div", { className: "label", text: v.label }), badge(kind, label)]),
      el("div", { className: "meta", text: `${SOURCE_LABEL[v.source] || "no source"} · ${v.geos.join(", ")}` }),
      s && s.code ? el("div", { className: "series" }, [el("code", { text: s.code }), document.createTextNode(` ${s.title}`)]) : null,
      v.rows ? el("div", { className: "meta", text: `${v.rows} rows · ${v.native_frequency} · ${v.geos_found.join(", ")}` }) : null,
      v.message && ["unresolved", "failed", "rejected"].includes(v.status) ? el("div", { className: "meta", text: v.message }) : null,
      qa.length ? el("div", { className: "qa" }, qa) : null,
      v.qa.anomalies.length ? el("ul", { className: "qa-notes" }, v.qa.anomalies.map((text) => el("li", { text }))) : null,
    ]);
  }));

  $("log-count").textContent = String(run.events.length);
  $("log").replaceChildren(...[...run.events].reverse().map((e) => el("li", { className: e.level }, [
    el("span", { className: "time", text: timeOf(e.at) }),
    el("span", { className: "stage", text: e.stage }),
    el("span", { text: e.message }),
  ])));

  renderResults();
}

function stat(value, label, good = false) {
  return el("div", { className: "stat" }, [el("div", { className: good ? "value good" : "value", text: value }), el("div", { className: "label", text: label })]);
}

function renderStats(run, preview) {
  const vars = run.variables;
  const accepted = vars.filter((v) => v.status === "accepted");
  const checked = accepted.filter((v) => v.qa.identity === "match" && v.qa.refetch === "pass").length;
  const columns = preview.panel.header.length - 1;
  const running = run.status === "queued" || run.status === "running";
  const cost = run.budget && run.budget.spent_usd !== undefined ? `$${Number(run.budget.spent_usd).toFixed(2)}` : "…";
  $("run-stats").replaceChildren(
    stat(running ? "…" : `${accepted.length} / ${vars.length}`, "variables found", !running && accepted.length === vars.length),
    stat(running ? "…" : `${checked} / ${accepted.length}`, "fully verified", !running && checked === accepted.length),
    stat(columns > 0 ? `${preview.panel.total} × ${columns}` : "…", "rows × columns"),
    stat(cost, "AI cost"),
  );
}

function renderProgress(run) {
  const running = run.status === "queued" || run.status === "running";
  $("progress-area").hidden = !running;
  const groups = [
    ["Finding data", ["scout", "download"]],
    ["Checking sources", ["qa_identity", "qa_refetch", "qa_anomaly"]],
    ["Preparing Excel", ["format", "report"]],
  ];
  $("progress-steps").replaceChildren(...groups.map(([label, names]) => {
    const stages = run.stages.filter((s) => names.includes(s.name));
    const done = stages.length && stages.every((s) => ["done", "skipped"].includes(s.status));
    const active = stages.some((s) => s.status === "running");
    const item = el("li", { className: done ? "done" : active ? "active" : "", text: label });
    if (active) item.setAttribute("aria-current", "step");
    item.append(el("span", { text: done ? "✓ Done" : active ? "In progress" : "Waiting" }));
    return item;
  }));
  const latest = running && run.events.length ? run.events[run.events.length - 1] : null;
  const elapsedSec = run.created_at ? Math.max(0, Math.round((Date.now() - Date.parse(run.created_at)) / 1000)) : 0;
  const clock = `${Math.floor(elapsedSec / 60)}:${String(elapsedSec % 60).padStart(2, "0")}`;
  $("progress-live").hidden = !running;
  $("progress-live-text").textContent = latest ? `${clock} · ${latest.message}` : `${clock} · Starting agents…`;
  const found = run.variables.filter((v) => ["selected", "downloaded", "accepted"].includes(v.status)).length;
  const checked = run.variables.filter((v) => ["accepted", "rejected"].includes(v.status)).length;
  $("progress-message").textContent = run.status === "queued" ? "Starting your request…" : `${found} of ${run.variables.length} variables found · ${checked} checked. You can leave this view and return through Previous runs.`;
}

function renderNotices(run, preview) {
  const running = ["queued", "running"].includes(run.status);
  const accepted = run.variables.filter((v) => v.status === "accepted");
  $("result-summary").hidden = running;
  $("result-summary").textContent = `${accepted.length} of ${run.variables.length} variables included · ${preview.panel.total} rows · ${Math.max(0, preview.panel.header.length - 1)} data columns`;
  const notes = [];
  if (run.error) notes.push(run.error);
  for (const v of run.variables) {
    if (["unresolved", "failed", "rejected"].includes(v.status)) notes.push(`${v.label}: ${v.message || "Could not be included."}`);
    if (v.status === "accepted" && !running) {
      const missing = v.geos.filter((geo) => !v.geos_found.includes(geo));
      if (missing.length) notes.push(`${v.label}: no data for ${missing.join(", ")}.`);
    }
  }
  if (!running) {
    const unchecked = accepted.filter((v) => v.qa.refetch !== "pass").length;
    const flagged = accepted.filter((v) => v.qa.anomalies.length).length;
    if (unchecked) notes.push(`${unchecked} variable${unchecked === 1 ? " has" : "s have"} an incomplete independent source check.`);
    if (flagged) notes.push(`${flagged} variable${flagged === 1 ? " contains" : "s contain"} unusual values to review before analysis.`);
  }
  const coverage = preview.dictionary.header.indexOf("coverage_pct");
  if (!running && coverage >= 0 && preview.dictionary.rows.some((r) => r[coverage] !== "" && Number(r[coverage]) < 100)) notes.push("Some series have missing periods. See Columns, sources and coverage for details.");
  if (!running && !run.files.includes("panel.xlsx")) notes.push("No Excel file is available. Try a narrower request or different indicators.");
  $("run-note").hidden = !notes.length;
  $("run-note").replaceChildren(el("strong", { text: "Before you use this data" }), el("ul", {}, notes.map((text) => el("li", { text }))));
  if (notes.length) {
    const review = el("button", { className: "link-button", text: "Review quality details" });
    review.type = "button";
    review.addEventListener("click", () => {
      $("technical-details").open = true;
      $("var-grid").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    $("run-note").append(review);
  }
}

// ---------------------------------------------------------------- results

function renderResults() {
  const run = state.run.state;
  const preview = state.run.preview;
  const ready = preview.panel.header.length > 1;
  $("results-card").hidden = ["queued", "running"].includes(run.status) || (!ready && !preview.report && !run.files.length);
  $("result-actions").hidden = $("results-card").hidden;
  if ($("results-card").hidden) return;

  const download = (name) => {
    const link = el("a", { text: FILE_LABEL[name] || name, className: name === "panel.xlsx" ? "main" : "" });
    link.href = fileURL(run, name);
    link.setAttribute("download", `${run.id}-${name}`);
    return link;
  };
  $("downloads").replaceChildren(...run.files.filter((name) => name === "panel.xlsx").map(download));
  $("other-downloads").replaceChildren(...run.files.filter((name) => name !== "panel.xlsx").map(download));
  const sources = [...new Set(run.variables.filter((v) => v.status === "accepted").map((v) => SOURCE_LABEL[v.source] || v.source))];
  $("result-sources").hidden = !sources.length;
  $("result-sources").replaceChildren(
    el("span", { className: "source-pills-label", text: "Sources used:" }),
    ...sources.map((name) => badge("ok", name)),
  );

  // Chart: one variable at a time, one line per geography.
  const groups = {};
  const dict = preview.dictionary;
  const col = (name) => dict.header.indexOf(name);
  for (const row of dict.rows) {
    const column = row[col("column")];
    const slug = column.split("__")[0];
    (groups[slug] ||= { label: row[col("label")], unit: row[col("unit")], columns: [] }).columns.push({ column, geo: row[col("geo")] });
  }
  const select = $("chart-variable");
  const slugs = Object.keys(groups);
  if (!state.chartVar || !groups[state.chartVar]) state.chartVar = slugs[0] || null;
  select.replaceChildren(...slugs.map((slug) => {
    const unit = groups[slug].unit;
    const label = groups[slug].label;
    const opt = el("option", { text: unit && !label.includes(unit) ? `${label} (${unit})` : label });
    opt.value = slug;
    opt.selected = slug === state.chartVar;
    return opt;
  }));
  $("chart").replaceChildren();
  state.chartData = null;
  if (state.chartVar) {
    const group = groups[state.chartVar];
    renderDataPreview(group);
    drawChart(group);
    const matching = dict.rows.filter((r) => group.columns.some((c) => c.column === r[col("column")]));
    const sourceNames = [...new Set(matching.map((r) => SOURCE_LABEL[r[col("source")]] || r[col("source")]))];
    $("chart-context").textContent = `${sourceNames.join(" · ")} · ${group.unit} · ${run.plan.frequency}`;
  } else {
    $("panel-head").replaceChildren();
    $("panel-shape").textContent = "No data rows available.";
    $("chart-context").textContent = "";
  }

  $("dictionary").replaceChildren(...dict.rows.map((row) => el("tr", {}, [
    el("td", {}, [el("code", { text: row[col("column")] })]),
    el("td", { text: `${SOURCE_LABEL[row[col("source")]] || row[col("source")]} · ${row[col("code")]}` }),
    el("td", { text: row[col("unit")] }),
    el("td", { className: "num", text: `${row[col("coverage_pct")]}%` }),
    el("td", { className: "small", text: row[col("transformation")] }),
  ])));

  $("raw-frames").replaceChildren(...Object.entries(preview.raw).flatMap(([slug, frame]) => [
    el("p", { className: "prompt mono", text: `>>> raw["${slug}"].head(${frame.rows.length})` }),
    el("pre", { className: "raw", text: headString(frame.header, frame.rows, { numeric: false }) }),
    el("p", { className: "small", text: `[${frame.total} rows x ${frame.header.length} columns]` }),
  ]));

  $("report").replaceChildren(...renderMarkdown(preview.report || ""));
}

function renderDataPreview(group) {
  const panel = state.run.preview.panel;
  const indices = [0, ...group.columns.map((c) => panel.header.indexOf(c.column))];
  const headers = ["Period", ...group.columns.map((c) => c.geo)];
  $("panel-head").replaceChildren(
    el("caption", { className: "sr-only", text: `${group.label}: first ten rows` }),
    el("thead", {}, [el("tr", {}, headers.map((text) => { const th = el("th", { text }); th.scope = "col"; return th; }))]),
    el("tbody", {}, panel.rows.slice(0, 10).map((row) => el("tr", {}, indices.map((i) => el("td", { className: i ? "num" : "", text: row[i] === "" ? "—" : i ? fmtNumber(row[i]) : row[i] }))))),
  );
  $("panel-shape").textContent = `${group.label} · showing ${Math.min(10, panel.rows.length)} of ${panel.total} rows. All ${panel.header.length - 1} data columns are in the Excel file.`;
}

async function drawChart(group) {
  // The preview holds 12 rows; fetch the full panel CSV for the chart.
  const run = state.run.state;
  const version = ++state.chartVersion;
  try {
    const response = await fetch(fileURL(run, "panel.csv"), { cache: "no-store" });
    if (!response.ok) throw new Error("Chart unavailable");
    const lines = (await response.text()).trim().split(/\r?\n/).map((line) => line.split(","));
    if (version !== state.chartVersion || state.runId !== run.id) return;
    const [header, ...rows] = lines;
    const periods = rows.map((r) => r[0]);
    const series = group.columns.map(({ column, geo }) => {
      const index = header.indexOf(column);
      return { label: geo, values: rows.map((r) => (r[index] === "" || r[index] === undefined ? null : Number(r[index]))) };
    });
    state.chartData = { periods, series };
    $("chart").replaceChildren(lineChart(periods, series));
  } catch {
    if (version === state.chartVersion && state.runId === run.id) $("chart").textContent = "Chart unavailable. You can still use the data preview and downloads.";
  }
}

function showView(view) {
  const showRequest = view === "request" || view === "example";
  $("request-view").hidden = !showRequest;
  $("request-card").hidden = !showRequest;
  $("plan-card").hidden = view !== "plan";
  $("run-card").hidden = view !== "run" && view !== "example";
  $("new-button").hidden = showRequest;
  renderCodeLimit();
  const exampleOpen = view === "example";
  $("example-button").setAttribute("aria-expanded", String(exampleOpen));
  $("example-button").textContent = exampleOpen ? "Hide example" : "Show example";
}

function newRequest(keepText = false) {
  clearTimeout(state.timer);
  state.viewVersion += 1;
  state.chartVersion += 1;
  state.chartData = null;
  state.runId = null;
  state.run = null;
  state.recorded = false;
  state.plan = null;
  if (!keepText) $("request").value = "";
  showError("");
  showView("request");
  $("request").focus();
}

// ---------------------------------------------------------------- wiring

document.addEventListener("DOMContentLoaded", () => {
  let chartWidth = 0;
  new ResizeObserver(([entry]) => {
    const width = Math.round(entry.contentRect.width);
    if (width > 0 && width !== chartWidth && state.chartData) {
      chartWidth = width;
      $("chart").replaceChildren(lineChart(state.chartData.periods, state.chartData.series));
    }
  }).observe($("chart"));
  loadHealth();
  loadExamples();
  loadRuns();
  loadSample();
  $("example-button").addEventListener("click", toggleSample);
  $("sample-open").addEventListener("click", openSample);
  $("build-link").addEventListener("click", () => { $("build-note").open = true; });
  $("show-coverage").addEventListener("click", () => {
    newRequest(true);
    $("coverage").open = true;
    $("coverage").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("new-button").addEventListener("click", () => newRequest());
  $("another-request").addEventListener("click", () => state.recorded ? toggleSample() : newRequest());
  $("edit-request").addEventListener("click", () => newRequest(true));
  for (const id of ["start-year", "end-year", "frequency"]) $(id).addEventListener("change", updatePlanOverview);
  $("request-form").addEventListener("submit", draftPlan);
  $("request").addEventListener("keydown", (event) => {
    // Shift+Enter still inserts a newline, including for multilingual input.
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) $("request-form").requestSubmit();
  });
  $("demo-access-form").addEventListener("submit", unlockDemo);
  $("change-code").addEventListener("click", () => askForDemoCode(() => {
    $($("plan-card").hidden ? "request" : "run-button").focus();
  }));
  $("demo-cancel").addEventListener("click", () => $("demo-access").close());
  $("demo-access").addEventListener("close", () => {
    if ($("demo-access").open) return;
    pendingDemoAction = null;
    $("demo-access-form").reset();
    if (demoWidget !== null) {
      window.turnstile.remove(demoWidget);
      demoWidget = null;
    }
  });
  $("run-button").addEventListener("click", runPlan);
  $("chart-variable").addEventListener("change", (e) => { state.chartVar = e.target.value; renderResults(); });
});
