"use strict";
// Offer Copilot UI. No framework, no build step, no HTML strings: every element is built with h(),
// so text from offers and models can never become markup.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const money = (x) => "$" + Number(x || 0).toFixed(4);
const safeHref = (u) => (/^https?:\/\//i.test(u || "") ? u : null);

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}
const fill = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));

const STEPS = [
  ["supervisor", "Intake", "URL or text? Is it an offer?"],
  ["offer_analyst", "Offer analysis", "fetch · parse · extract requirements"],
  ["profile_matcher", "Profile match", "GraphRAG per requirement"],
  ["writer", "Writer", "tailored CV + message"],
  ["reviewer", "Reviewer", "grounding · coverage · length"],
  ["human_approval", "Your approval", "approve, edit or ask for changes"],
];
const ui = { runId: null, seq: 0, es: null, cost: 0, steps: {}, refreshTimer: null };

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); setTimeout(() => t.classList.remove("show"), 2200); }
async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = body && body.detail;
    throw new Error(detail ? (typeof detail === "string" ? detail : JSON.stringify(detail)) : res.statusText);
  }
  return body;
}

// ---------- markdown → DOM ----------
function inline(text) {
  const out = [];
  const re = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|(?<![\w*])\*([^*\s][^*]*?)\*(?![\w*])/g;
  let last = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] != null) out.push(h("b", {}, m[1]));
    else if (m[2] != null) out.push(h("code", {}, m[2]));
    else if (m[3] != null) out.push(h("a", { href: safeHref(m[4]), target: "_blank", rel: "noopener" }, m[3]));
    else out.push(h("i", {}, m[5]));
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
function md(src) {
  const frag = document.createDocumentFragment();
  let list = null, para = [];
  const flushP = () => { if (para.length) { frag.append(h("p", {}, inline(para.join(" ")))); para = []; } };
  for (const raw of (src || "").split("\n")) {
    const line = raw.trimEnd();
    let m;
    if (!line.trim()) { flushP(); list = null; continue; }
    if ((m = line.match(/^(#{1,4})\s+(.*)/))) { flushP(); list = null; frag.append(h("h" + m[1].length, {}, inline(m[2]))); continue; }
    if ((m = line.match(/^\s*[-*+]\s+(.*)/)) || (m = line.match(/^\s*\d+[.)]\s+(.*)/))) {
      flushP();
      const kind = /^\s*\d/.test(line) ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== kind) { list = h(kind, {}); frag.append(list); }
      list.append(h("li", {}, inline(m[1])));
      continue;
    }
    if (/^(-{3,}|\*{3,})$/.test(line.trim())) { flushP(); list = null; frag.append(h("hr", {})); continue; }
    list = null;
    para.push(line.trim());
  }
  flushP();
  return frag;
}
const words = (s) => s.split(/\s+/).filter((t) => /\w/.test(t)).length;

// ---------- header: health, profiles, overrides ----------
async function loadHealth() {
  try {
    const hl = await api("/health");
    $("#health .dot").className = "dot " + (hl.status === "ok" ? "ok" : "warn");
    const kb = hl.knowledge_base || {};
    $("#healthText").textContent = hl.status === "ok" ? `ready · ${kb.entities ?? "?"} graph nodes` : "degraded";
    const tips = [`database: ${hl.database?.ok ? "ok" : "down"}`,
      ...Object.entries(hl.mcp || {}).map(([k, v]) => `mcp ${k}: ${v.ok ? "ok" : v.error}`),
      `models (${hl.models?.profile}): ${hl.models?.valid ? "valid" : "invalid"}`,
      ...(hl.models?.issues || []).map((i) => `· ${i.task || ""} ${i.message}`)];
    if (kb.warning) tips.push("knowledge base: " + kb.warning);
    $("#health").title = tips.join("\n");
  } catch (e) { $("#health .dot").className = "dot bad"; $("#healthText").textContent = "offline"; $("#health").title = e.message; }
}
async function loadModels(profile = "") {
  const m = await api("/models" + (profile ? `?profile=${encodeURIComponent(profile)}` : ""));
  const sel = $("#profile");
  if (sel.options.length === 1) {
    if (!profile) sel.options[0].textContent = `server default (${m.profile})`;
    for (const p of m.profiles) sel.add(new Option(`profile: ${p}`, p));
  }
  const box = $("#overrides");
  const keep = Object.fromEntries($$("input", box).map((i) => [i.name, i.value]));
  fill(box, Object.entries(m.tasks).map(([task, t]) => [
    h("label", { for: `ov-${task}` }, task),
    h("input", { type: "text", id: `ov-${task}`, name: task, placeholder: t.model + (t.fallbacks.length ? "|" + t.fallbacks.join("|") : ""), value: keep[task] || "" }),
  ]));
}

// ---------- pipeline & log ----------
function renderSteps() {
  fill($("#steps"), STEPS.map(([key, label, sub]) => {
    const s = ui.steps[key] || {};
    const meta = s.ms != null ? `${(s.ms / 1000).toFixed(1)} s · ${money(s.cost)}` : s.state === "running" ? "running…" : "";
    return h("li", { class: s.state || "" }, h("span", { class: "ico" }),
      h("div", {}, h("div", {}, label, s.runs > 1 ? h("span", { class: "hint" }, ` ×${s.runs}`) : null), h("div", { class: "sub" }, s.error || sub)),
      h("span", { class: "meta" }, meta));
  }));
}
function logLine(cls, text) {
  const log = $("#log");
  if (log.firstElementChild?.classList.contains("hint")) fill(log);
  log.append(h("div", { class: cls }, text));
  log.scrollTop = log.scrollHeight;
}
function setCost(x) { ui.cost = x; $("#costTop").textContent = money(x); }
function banner(kind, ...kids) { fill($("#banner"), kind ? h("div", { class: `banner ${kind}` }, kids) : null); }

// ---------- runs ----------
function resetRun() {
  ui.seq = 0; ui.steps = {}; ui.liveKey = null; ui.liveText = ""; ui.draftShown = null; setCost(0); renderSteps(); banner(); fill($("#log"));
  for (const id of ["#offerCard", "#matchCard", "#draftCard"]) $(id).classList.add("hidden");
  $("#emptyState").classList.add("hidden");
}
async function startRun(mode = "full") {
  const input = $("#input").value.trim();
  if (!input) { $("#input").focus(); return; }
  const overrides = Object.fromEntries($$("#overrides input").filter((i) => i.value.trim()).map((i) => [i.name, i.value.trim()]));
  $("#go").disabled = $("#quick").disabled = true;
  try {
    const r = await api("/runs", { method: "POST", body: JSON.stringify({
      input, mode, model_profile: $("#profile").value || null, model_overrides: overrides, options: { retrieval_mode: $("#retrieval").value } }) });
    resetRun(); setRun(r.run_id); openStream(0);
  } catch (e) { banner("bad", h("b", {}, "Could not start: "), e.message); }
  finally { $("#go").disabled = $("#quick").disabled = false; }
}
function setRun(id) { ui.runId = id; $("#runIdLabel").textContent = id ? `run ${id}` : ""; history.replaceState(null, "", id ? `#run=${id}` : "#"); }

function applyEvent(type, d, live) {
  ui.seq = Math.max(ui.seq, d.seq || 0);
  if (type === "node_started") {
    if (d.node === "writer") { ui.liveKey = null; ui.liveText = ""; }  // a retried writer starts a fresh text
    const s = (ui.steps[d.node] = { ...(ui.steps[d.node] || {}), state: "running", ms: null, error: null });
    // the approval node restarts when resumed (LangGraph interrupt semantics): that is not a second round
    if (d.node !== "human_approval" || !s.runs) s.runs = (s.runs || 0) + 1;
  } else if (type === "node_finished") {
    const prev = ui.steps[d.node] || {};
    const total = (prev.msAcc || 0) + d.ms;
    ui.steps[d.node] = { ...prev, state: d.error ? "error" : "done", ms: total, msAcc: total, cost: prev.costAcc || 0, error: d.error };
    if (live) scheduleRefresh();
  } else if (type === "tool_called") {
    logLine(d.ok ? "l-tool" : "l-err", `${d.ok ? "·" : "✗"} ${d.server}.${d.tool}(${JSON.stringify(d.args).slice(0, 80)}) ${d.ms} ms${d.ok ? "" : " — " + d.error}`);
  } else if (type === "llm_called") {
    if (live) setCost(ui.cost + d.cost_usd);
    if (d.node) ui.steps[d.node] = { ...(ui.steps[d.node] || {}), costAcc: (ui.steps[d.node]?.costAcc || 0) + d.cost_usd };
    logLine("l-llm", `◆ ${d.task} → ${d.provider}:${d.model}${d.fallback_index ? " (fallback)" : ""} · ${d.input_tokens}→${d.output_tokens} tok · ${money(d.cost_usd)} · ${(d.latency_ms / 1000).toFixed(1)} s`);
  } else if (type === "llm_fallback") {
    logLine("l-err", `! ${d.model} failed → trying the fallback (${String(d.error).slice(0, 90)})`);
  } else if (type === "awaiting_approval") {
    ui.steps.human_approval = { ...(ui.steps.human_approval || {}), state: "waiting" };
  } else if (type === "draft_delta") {
    showLiveDraft(d);
    return;
  }
  renderSteps();
}
// The draft while the writer writes (live-only events): text of an older revision or attempt is dropped.
function showLiveDraft(d) {
  const key = `${d.revision}:${d.attempt}`;
  if (ui.liveKey !== key) { ui.liveKey = key; ui.liveText = ""; }
  ui.draftShown = null;  // the boxes hold streamed text now, not a stored draft
  ui.liveText += d.text;
  const t = ui.liveText;
  const cv = t.replace(/^[\s\S]*?<cv>\s*/i, "").split(/<\/cv>|<message>/i)[0];
  const msg = (t.match(/<message>\s*([\s\S]*?)(?:<\/message>|$)/i) || [])[1] || "";
  $("#draftCard").classList.remove("hidden");
  $("#draftMeta").textContent = `· version ${d.revision + 1} · writing…`;
  aiNote(null);
  $("#cvEdit").value = cv; $("#msgEdit").value = msg;
  $("#cvEdit").readOnly = $("#msgEdit").readOnly = true;
  updatePreview(); updateWc();
}
function openStream(after) {
  ui.es?.close();
  const es = new EventSource(`/runs/${ui.runId}/events?after=${after}`);
  ui.es = es;
  const rest = ["awaiting_triage", "awaiting_approval", "done", "error"];  // the server ends the stream after these
  for (const type of ["node_started", "node_finished", "tool_called", "llm_called", "llm_fallback", "draft_delta", ...rest]) {
    es.addEventListener(type, (ev) => {
      const d = JSON.parse(ev.data);
      applyEvent(type, d, true);
      if (rest.includes(type)) { es.close(); refresh(); }
    });
  }
}
function scheduleRefresh() { clearTimeout(ui.refreshTimer); ui.refreshTimer = setTimeout(refresh, 150); }
async function refresh() { if (ui.runId) renderRun(await api(`/runs/${ui.runId}`)); }
async function loadRun(id) {
  showView("analyze"); resetRun(); setRun(id);
  const run = await api(`/runs/${id}`);
  $("#input").value = run.input;
  if (run.status !== "running") {
    const text = await (await fetch(`/runs/${id}/events?after=0`)).text();
    for (const block of text.split("\n\n")) {
      const type = block.match(/^event: (.*)$/m)?.[1], data = block.match(/^data: (.*)$/m)?.[1];
      if (type && data) applyEvent(type, JSON.parse(data), false);
    }
  }
  renderRun(run);
  if (run.status === "running") openStream(0);
}

// ---------- rendering ----------
function renderRun(run) {
  setCost(run.usage?.total?.cost_usd ?? ui.cost);
  if (run.status === "error") {
    banner("bad", h("b", {}, "Stopped: "), run.error || "error",
      run.next?.length ? h("button", { class: "btn", onclick: retryRun }, "Retry from the last step") : null);
  } else if (run.status === "done") {
    banner("ok", h("b", {}, "Saved to your applications. "), h("a", { href: "#", onclick: (e) => { e.preventDefault(); showView("applications"); } }, "Open the tracker →"));
  } else if (run.status === "rejected") banner("info", "Rejected — nothing was saved.");
  else if (run.status === "stopped") banner("info", "Skipped — no application was written for this offer.");
  else if (run.status === "awaiting_triage") banner("warn", h("b", {}, "Quick check done. "), "Write the application for this offer? ",
    h("button", { class: "btn primary", onclick: () => triage("draft") }, "Write the application"), " ",
    h("button", { class: "btn", onclick: () => triage("stop") }, "Skip this offer"));
  else if (run.status === "awaiting_approval") banner("warn", h("b", {}, "Your turn. "), "Review the CV and the message, edit them if needed, then approve, ask for changes or reject.");
  else banner();
  $("#emptyState").classList.toggle("hidden", !!run.offer || run.status !== "running");
  if (run.offer) renderOffer(run.offer);
  if (run.match) renderMatch(run.match, run.evidence || []);
  if (run.draft) renderDraft(run);
}
function renderOffer(o) {
  $("#offerCard").classList.remove("hidden");
  $("#offerTitle").textContent = o.title;
  const sub = [o.company, o.location].filter(Boolean).join(" · ");
  fill($("#offerSub"), sub, safeHref(o.source_url) ? [sub ? " · " : "", h("a", { href: o.source_url, target: "_blank", rel: "noopener" }, "source ↗")] : null);
  const sal = (o.salaries || []).map((s) => `${s.min ?? "?"}–${s.max ?? "?"} ${s.currency || ""}${s.period ? "/" + s.period : ""}${s.contract ? " " + s.contract : ""}`);
  const facts = [o.work_mode !== "unspecified" ? o.work_mode : null, o.seniority, ...(o.contract_types || []), ...sal, `offer in ${o.language === "pl" ? "Polish" : "English"}`].filter(Boolean);
  fill($("#offerFacts"), facts.map((f) => h("span", { class: "chip" }, f)));
}
const LABEL = { direct: "✓ direct", transferable: "↻ transferable", missing: "✗ missing" };
function renderPath(p) {
  let s = p.nodes[0];
  p.relations.forEach((rel, i) => { s += rel.startsWith("<-") ? ` ←${rel.slice(2)}— ${p.nodes[i + 1]}` : ` —${rel}→ ${p.nodes[i + 1]}`; });
  return s;
}
function renderMatch(m, evidence) {
  $("#matchCard").classList.remove("hidden");
  $("#ring").style.setProperty("--p", m.overall_score);
  $("#score").textContent = m.overall_score;
  $("#matchSummary").textContent = m.summary;
  fill($("#matchCounts"), Object.entries(m.counts).map(([k, v]) => h("span", { class: `chip ${k}` }, `${v} ${k}`)),
    h("span", { class: "chip" }, m.retrieval_mode === "graph" ? "GraphRAG" : "hybrid RAG"));
  const items = (xs) => (xs?.length ? xs.map((s) => h("li", {}, s)) : [h("li", { class: "hint" }, "—")]);
  fill($("#strengths"), items(m.strengths));
  fill($("#gaps"), items(m.gaps));
  const byId = Object.fromEntries(evidence.map((e) => [e.chunk_id, e]));
  fill($("#reqs"), m.requirements.map((r) => {
    const quotes = r.evidence_chunk_ids.map((id) => byId[id]).filter(Boolean)
      .map((e) => h("blockquote", {}, h("b", {}, (e.heading || e.doc_title || "").replaceAll(" > ", " › ")), md(e.text.slice(0, 900))));
    const evRow = h("tr", { class: "ev" }, h("td", { colspan: 4 }, quotes.length ? quotes : h("span", { class: "hint" }, "No evidence cited.")));
    const row = h("tr", { class: "clickable", onclick: () => evRow.classList.toggle("open") },
      h("td", {}, h("b", {}, r.requirement), r.nice_to_have ? h("span", { class: "hint" }, " nice-to-have") : null,
        r.level !== "unspecified" ? h("span", { class: "hint" }, ` ${r.level}`) : null),
      h("td", {}, h("span", { class: `chip ${r.status}` }, LABEL[r.status])),
      h("td", {}, String(r.score), h("div", { class: "bar" }, h("i", { style: `width:${Math.max(0, Math.min(100, r.score))}%` }))),
      h("td", { class: "why" }, r.rationale, r.graph_path && r.status === "transferable" ? h("div", { class: "path" }, renderPath(r.graph_path)) : null));
    return [row, evRow];
  }));
}
// specs/013 AC6: the note says a model wrote the draft and which models the run used (as text, never HTML); while
// the draft streams the run is not over, so no list is shown.
function aiNote(models) {
  $("#aiNoteHead").textContent = models ? "Drafted by a model" : "A model is drafting this";
  $("#aiNoteModels").textContent = models && models.length ? ` Models in this run: ${models.join(", ")}.` : "";
}

function renderDraft(run) {
  const d = run.draft, rv = run.review;
  $("#draftCard").classList.remove("hidden");
  aiNote(Object.keys(run.usage?.by_model || {}).sort());
  $("#draftMeta").textContent = `· version ${d.revision + 1} · ${d.language === "pl" ? "Polish" : "English"} · ${run.review_rounds} review round(s)`;
  // Keep what the user is typing only when the box already holds this stored draft: streamed (possibly partial)
  // text or another version is always replaced, so approving never saves it.
  const shown = `${run.run_id}:${d.revision}`, fresh = ui.draftShown !== shown;
  if (fresh || document.activeElement !== $("#cvEdit")) $("#cvEdit").value = d.cv_markdown;
  if (fresh || document.activeElement !== $("#msgEdit")) $("#msgEdit").value = d.recruiter_message;
  ui.draftShown = shown;
  updatePreview();
  updateWc();
  const pct = (x) => (x != null ? Math.round(x * 100) + "%" : "–");
  fill($("#reviewBox"), rv ? h("div", { class: `banner block ${rv.passed ? "ok" : "warn"}` },
    h("b", {}, "Reviewer: "), rv.passed ? "passed" : "has remarks", ` · grounding ${pct(rv.grounding_score)} · coverage ${pct(rv.coverage)}`,
    rv.issues.length ? h("ul", { class: "issues" }, rv.issues.map((x) => h("li", {}, h("span", { class: `sev ${x.severity}` }, x.severity), x.message,
      x.quote ? h("i", {}, ` “${x.quote}”`) : null))) : null) : null);
  const waiting = run.status === "awaiting_approval";
  $$("#approvalActions button").forEach((b) => (b.disabled = !waiting));
  $("#cvEdit").readOnly = $("#msgEdit").readOnly = !waiting;
  $("#downloadCv").href = `/runs/${run.run_id}/cv.md`;
  const left = run.awaiting?.revisions_left;
  $("#revLeft").textContent = left != null ? `${left} revision(s) left` : "";
  $("#revise").disabled = !waiting || left === 0;
  if (!waiting) $("#feedbackBox").classList.remove("open");
}
function updatePreview() { fill($("#cvPreview"), md($("#cvEdit").value)); }
function updateWc() { const n = words($("#msgEdit").value), el = $("#wc"); el.textContent = `${n} / 120 words`; el.classList.toggle("over", n > 120); }

// ---------- approval ----------
async function decide(action, extra = {}) {
  const edits = { cv_markdown: $("#cvEdit").value, recruiter_message: $("#msgEdit").value };
  $$("#approvalActions button").forEach((b) => (b.disabled = true));
  try {
    await api(`/runs/${ui.runId}/resume`, { method: "POST", body: JSON.stringify({ action, edits, ...extra }) });
    ui.steps.human_approval = { ...(ui.steps.human_approval || {}), state: "running" };
    renderSteps(); banner(); openStream(ui.seq);
    toast(action === "approve" ? "Saving…" : action === "revise" ? "Sent to the writer" : "Rejected");
  } catch (e) { banner("bad", e.message); $$("#approvalActions button").forEach((b) => (b.disabled = false)); }
}
async function triage(action) {
  $$("#banner button").forEach((b) => (b.disabled = true));
  try {
    await api(`/runs/${ui.runId}/resume`, { method: "POST", body: JSON.stringify({ action }) });
    banner(); openStream(ui.seq);
    toast(action === "draft" ? "Writing the application" : "Skipped");
  } catch (e) { banner("bad", e.message); }
}
async function retryRun() {
  try { await api(`/runs/${ui.runId}/retry`, { method: "POST" }); banner(); openStream(ui.seq); }
  catch (e) { toast(e.message); }
}

// ---------- history & applications ----------
async function loadHistory() {
  const runs = await api("/runs?limit=60");
  fill($("#runsBody"), runs.length ? runs.map((r) => h("tr", { class: "clickable", onclick: () => loadRun(r.run_id) },
    h("td", { class: "hint" }, new Date(r.created_at).toLocaleString()),
    h("td", {}, h("b", {}, r.title || r.input), h("div", { class: "hint" }, r.company || "")),
    h("td", {}, h("span", { class: "chip" }, r.status.replace("_", " "))),
    h("td", {}, r.match_score ?? "–"), h("td", {}, money(r.cost_usd))))
    : h("tr", {}, h("td", { colspan: 5, class: "hint" }, "No runs yet.")));
}
const STATUSES = ["draft", "sent", "interview", "rejected", "offer"];
async function loadApps() {
  try {
    const apps = await api("/applications");
    fill($("#appsBody"), apps.length ? apps.map((a) => {
      const sel = h("select", { class: "status-select", onchange: async (e) => {
        await api(`/applications/${a.id}`, { method: "PATCH", body: JSON.stringify({ status: e.target.value }) });
        toast(`Marked as ${e.target.value}`);
      } }, STATUSES.map((s) => h("option", { selected: s === a.status }, s)));
      return h("tr", {},
        h("td", { class: "hint" }, new Date(a.updated_at).toLocaleDateString()),
        h("td", {}, h("b", {}, a.title), safeHref(a.offer_url) ? [" ", h("a", { href: a.offer_url, target: "_blank", rel: "noopener" }, "↗")] : null),
        h("td", {}, a.company || ""), h("td", {}, a.match_score ?? "–"), h("td", {}, sel),
        h("td", {}, a.run_id ? h("a", { href: `#run=${a.run_id}`, onclick: (e) => { e.preventDefault(); loadRun(a.run_id); } }, "open run") : null));
    }) : h("tr", {}, h("td", { colspan: 6, class: "hint" }, "Approved applications appear here.")));
  } catch (e) { fill($("#appsBody"), h("tr", {}, h("td", { colspan: 6, class: "hint" }, e.message))); }
}
function showView(v) {
  $$("nav button").forEach((b) => b.classList.toggle("active", b.dataset.view === v));
  for (const id of ["analyze", "history", "applications"]) $(`#view-${id}`).classList.toggle("hidden", id !== v);
  if (v === "history") loadHistory();
  if (v === "applications") loadApps();
}

// ---------- wiring ----------
$$("nav button").forEach((b) => b.addEventListener("click", () => showView(b.dataset.view)));
$("#go").addEventListener("click", () => startRun("full"));
$("#quick").addEventListener("click", () => startRun("quick"));
$("#input").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) startRun(); });
$("#profile").addEventListener("change", () => loadModels($("#profile").value));
$$("#draftTabs button").forEach((b) => b.addEventListener("click", () => {
  $$("#draftTabs button").forEach((x) => x.classList.toggle("active", x === b));
  $$("[data-pane]").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== b.dataset.tab));
}));
$("#cvEdit").addEventListener("input", updatePreview);
$("#msgEdit").addEventListener("input", updateWc);
$("#copyMsg").addEventListener("click", async () => { await navigator.clipboard.writeText($("#msgEdit").value); toast("Message copied"); });
$("#approve").addEventListener("click", () => decide("approve"));
$("#reject").addEventListener("click", () => decide("reject"));
$("#revise").addEventListener("click", () => { $("#feedbackBox").classList.toggle("open"); $("#feedback").focus(); });
$("#sendFeedback").addEventListener("click", () => {
  const f = $("#feedback").value.trim();
  if (!f) { $("#feedback").focus(); return; }
  decide("revise", { feedback: f });
  $("#feedback").value = "";
  $("#feedbackBox").classList.remove("open");
});

renderSteps();
loadHealth();
loadModels().catch(() => {});
setInterval(loadHealth, 30000);
const fromHash = location.hash.match(/run=([\w-]+)/);
if (fromHash) loadRun(fromHash[1]).catch((e) => banner("bad", e.message));
