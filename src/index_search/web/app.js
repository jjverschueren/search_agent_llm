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
  "panel.xlsx": "Excel (.xlsx)",
  "panel.csv": "panel.csv",
  "dictionary.csv": "dictionary.csv",
  "raw_long.csv": "raw_long.csv",
  "plan.json": "plan.json",
  "qa_report.json": "qa_report.json",
  "report.md": "report.md",
};

const state = { health: null, plan: null, request: "", runId: null, run: null, timer: null, chartVar: null, exampleId: null };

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
    return { ok: false, status: 0, data: null, message: "The local server is not reachable. Start it with: python -m index_search.cli web" };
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
  const width = 760, height = 260, pad = { left: 62, right: 70, top: 14, bottom: 28 };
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
  const stride = Math.max(1, Math.ceil(periods.length / 10));
  periods.forEach((period, i) => {
    if (i % stride === 0 || i === periods.length - 1) root.append(svg("text", { x: x(i), y: height - 8, "text-anchor": "middle" }, period));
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
  const top = $("engine-badge");
  if (!result.ok || !result.data) { top.className = "badge bad"; top.textContent = "Server offline"; return; }
  state.health = result.data;
  const h = result.data;
  if (h.llm_configured) {
    top.className = "badge agent";
    top.textContent = h.fast_model === h.smart_model ? `${h.provider} · ${h.smart_model}` : `${h.smart_model} + ${h.fast_model}`;
    $("run-hint").textContent = `Max cost per run: $${Number(h.run_budget_usd).toFixed(2)}`;
  } else {
    top.className = "badge warn";
    top.textContent = "AI not configured";
    $("plan-button").disabled = true;
    $("request-hint").textContent = "Add GEMINI_API_KEY to .env and restart to run the agents. The example works without a key.";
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
  $("sources").replaceChildren(...h.sources.map((s) =>
    badge(s.enabled ? "ok" : "neutral", s.enabled ? s.label : `${s.label} (no key)`, `${s.coverage} Frequencies: ${s.frequencies.join(", ")}`)));
}

// Public demo: no API docs link, and show what is left on the visitor's access code.
async function loadQuota() {
  const docs = document.querySelector('a[href="/docs"]');
  if (docs) docs.hidden = true;
  const result = await api("/v1/me");
  if (!result.ok || !result.data.public) return;
  const q = result.data;
  const runsLeft = Math.max(0, Math.min(q.runs_per_day - q.runs_today, q.max_runs - q.runs_total));
  $("request-hint").textContent = `Demo access for ${q.label}: ${runsLeft} run${runsLeft === 1 ? "" : "s"} left today · code valid until ${q.expires}.`;
  $("request-hint").hidden = false;
}

async function loadExamples() {
  const result = await api("/v1/examples");
  if (!result.ok) return;
  $("examples").replaceChildren(...result.data.map((example) => {
    const chip = el("button", { className: "chip", text: example.title, title: example.request });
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
  $("example-button").disabled = !(state.exampleId || state.health?.example_url);
  $("runs-count").textContent = String(result.data.length);
  $("runs").replaceChildren(...result.data.map((run) => {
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
      script.onload = () => window.turnstile ? window.turnstile.ready(resolve) : reject(new Error("Turnstile unavailable"));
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
  if (!code || !token) { setDemoError("Enter your CV access code and complete verification."); return; }
  unlockingDemo = true;
  button.disabled = true;
  setDemoError("");
  const result = await api("/v1/access", { method: "POST", body: { code, token } });
  unlockingDemo = false;
  // If the visitor cancelled during verification, don't run the query.
  if (pendingDemoAction !== resume || !$("demo-access").open) {
    if (demoWidget !== null && window.turnstile.getResponse(demoWidget)) button.disabled = false;
    return;
  }
  if (!result.ok) {
    window.turnstile.reset(demoWidget);
    setDemoError(result.message);
    return;
  }
  pendingDemoAction = null;
  $("demo-access").close();
  loadQuota();
  loadRuns();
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
    const session = await api("/v1/me");
    if (!session.ok) {
      button.disabled = false;
      if (session.code === "access_required") askForDemoCode(() => submitPlan(request));
      else showError(session.message, session.code);
      return;
    }
  }
  await submitPlan(request);
}

async function submitPlan(request) {
  const button = $("plan-button");
  button.disabled = true;
  button.textContent = "Parser agent thinking…";
  showError("");
  const result = await api("/v1/plan", { method: "POST", body: { request } });
  button.disabled = false;
  button.textContent = "Draft plan";
  if (result.code === "access_required") { askForDemoCode(() => submitPlan(request)); return; }
  if (!result.ok) { showError(result.message, result.code); return; }
  state.plan = result.data.plan;
  state.request = request;
  $("plan-cost").textContent = `parser ${result.data.model} · $${Number(result.data.cost_usd).toFixed(4)}`;
  renderPlan();
  $("plan-card").scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderPlan() {
  const plan = state.plan;
  $("plan-card").hidden = false;
  $("plan-name").textContent = plan.title;
  $("plan-summary").textContent = plan.summary;
  const collectable = plan.variables.some((v) => v.status === "active");
  $("plan-empty").hidden = collectable;
  if (!collectable) $("coverage").open = true;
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
    const row = el("tr", { className: active ? "" : "off" }, [
      el("td", {}, [box]),
      el("td", {}, [el("div", { text: v.label }), active ? null : el("div", { className: "notes", text: v.notes })]),
      el("td", {}, [active ? badge("neutral", SOURCE_LABEL[v.source] || v.source) : badge("warn", "unresolved")]),
      el("td", { text: v.geos.join(", ") || "—" }),
    ]);
    box.addEventListener("change", () => row.classList.toggle("off", !box.checked));
    return row;
  }));
}

async function runPlan() {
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
  showError("");
  const result = await api("/v1/runs", { method: "POST", body });
  button.disabled = false;
  if (result.code === "access_required") { askForDemoCode(() => submitRun(body)); return; }
  if (!result.ok) { showError(result.message, result.code); return; }
  openRun(result.data.id, true);
}

// ---------------------------------------------------------------- run view

async function openRun(id, scroll) {
  clearTimeout(state.timer);
  if (state.runId !== id) state.chartVar = null;
  state.runId = id;
  const result = await api(`/v1/runs/${encodeURIComponent(id)}`);
  if (!result.ok) { showError(result.message, result.code); return; }
  state.run = result.data;
  renderRun();
  loadRuns();
  if (scroll) $("run-card").scrollIntoView({ behavior: "smooth", block: "start" });
  const status = result.data.state.status;
  if (status === "running" || status === "queued") state.timer = setTimeout(() => openRun(id, false), 1200);
}

function renderRun() {
  const run = state.run.state;
  $("run-card").hidden = false;
  $("run-name").textContent = run.title;
  const runBadge = $("run-badge");
  runBadge.className = `badge ${RUN_STATUS[run.status] || "neutral"}`;
  runBadge.textContent = run.error ? `${run.status}: ${run.error}` : run.status;

  $("run-request").textContent = run.request.trim() || "(a reviewed plan was submitted directly)";
  renderStats(run, state.run.preview);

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
  const notes = [];
  if (running) {
    const current = run.stages.find((s) => s.status === "running");
    notes.push(`Working: ${current ? current.label : "starting"}…`);
  }
  for (const v of vars.filter((x) => ["unresolved", "failed", "rejected"].includes(x.status))) notes.push(`Missing: ${v.label} (${v.message || v.status}).`);
  const unchecked = accepted.filter((v) => v.qa.refetch !== "pass").length;
  if (unchecked) notes.push(`${unchecked} series could not be re-downloaded for checking (source temporarily down).`);
  $("run-note").textContent = notes.join(" ");
}

// ---------------------------------------------------------------- results

function renderResults() {
  const run = state.run.state;
  const preview = state.run.preview;
  const ready = preview.panel.header.length > 1;
  $("results-card").hidden = !ready && !preview.report;
  if ($("results-card").hidden) return;

  $("downloads").replaceChildren(...run.files.map((name) => {
    const link = el("a", { text: FILE_LABEL[name] || name, className: name === "panel.xlsx" ? "main" : "" });
    link.href = `/v1/runs/${encodeURIComponent(run.id)}/files/${encodeURIComponent(name)}`;
    link.setAttribute("download", `${run.id}-${name}`);
    return link;
  }));

  const panel = preview.panel;
  $("panel-head").textContent = ready ? headString(panel.header, panel.rows.slice(0, 10)) : "Empty DataFrame";
  $("panel-shape").textContent = ready ? `[${panel.total} rows x ${panel.header.length - 1} columns] · full panel in the Excel file` : "";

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
  if (state.chartVar) drawChart(groups[state.chartVar]);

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

async function drawChart(group) {
  // The preview holds 12 rows; fetch the full panel CSV for the chart.
  const run = state.run.state;
  const response = await fetch(`/v1/runs/${encodeURIComponent(run.id)}/files/panel.csv`, { cache: "no-store" });
  if (!response.ok) return;
  const lines = (await response.text()).trim().split(/\r?\n/).map((line) => line.split(","));
  const [header, ...rows] = lines;
  const periods = rows.map((r) => r[0]);
  const series = group.columns.map(({ column, geo }) => {
    const index = header.indexOf(column);
    return { label: geo, values: rows.map((r) => (r[index] === "" || r[index] === undefined ? null : Number(r[index]))) };
  });
  $("chart").replaceChildren(lineChart(periods, series));
}

// ---------------------------------------------------------------- wiring

document.addEventListener("DOMContentLoaded", () => {
  loadHealth();
  loadExamples();
  loadRuns();
  $("example-button").addEventListener("click", () => {
    if (!state.exampleId) {
      if (state.health?.example_url) window.location.assign(state.health.example_url);
      return;
    }
    $("request-card").hidden = true;
    $("plan-card").hidden = true;
    openRun(state.exampleId, true);
  });
  $("show-coverage").addEventListener("click", () => {
    $("request-card").hidden = false;
    $("coverage").open = true;
    $("coverage").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("new-button").addEventListener("click", () => {
    clearTimeout(state.timer);
    state.runId = null;
    $("run-card").hidden = true;
    $("results-card").hidden = true;
    $("request-card").hidden = false;
    $("request-card").scrollIntoView({ behavior: "smooth", block: "start" });
    $("request").focus({ preventScroll: true });
  });
  $("request-form").addEventListener("submit", draftPlan);
  $("request").addEventListener("keydown", (event) => {
    // Shift+Enter still inserts a newline, including for multilingual input.
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) $("request-form").requestSubmit();
  });
  $("demo-access-form").addEventListener("submit", unlockDemo);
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
