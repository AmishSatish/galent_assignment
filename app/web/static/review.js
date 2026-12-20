// Review queue (inbox): pick a case on the left, see why it is held and decide on the right.
import {
  api, badge, emptyState, esc, every, fmtTime, icon, relTime, reviewer, toast, typeCell, typeLabel, words,
} from "/static/api.js";
import { openRecord } from "/static/panel.js";
import { documentView, readable, readAsOf, wireDocs } from "/static/docview.js";
import { caseListItem, renderCase, showResult } from "/static/invoice_case.js";
import { pipelineMap, wirePipeline } from "/static/pipeline.js";
import { tidy } from "/static/audit_story.js";

const $ = (id) => document.getElementById(id);
const listEl = $("list"), detailEl = $("detail");

const SECTIONS = {
  invoices: { title: "Invoices" }, guardrail: { title: "Guardrail" }, duplicates: { title: "Possible duplicates" },
  master_data: { title: "Master data changes" }, problems: { title: "Problems" }, processed: { title: "Processed · last 30 days" },
};
const PROBLEM_KINDS = ["failed", "extraction", "alerts"];
// Filter chips per section: [id, label, predicate]
const FILTERS = {
  invoices: [["all", "All", () => true],
    ["needs_po", "Needs PO", c => (c.failed_codes || []).includes("PO_FOUND")],
    ["exceptions", "Exceptions", c => c.match_status === "EXCEPTIONS" && c.status === "AWAITING_APPROVAL"],
    ["clean", "Clean match", c => c.match_status === "CLEAN" && c.status === "AWAITING_APPROVAL"],
    ["on_hold", "On hold", c => ["ON_HOLD", "AWAITING_CORRECTION"].includes(c.status)]],
  guardrail: [["all", "All", () => true], ["ai_unavailable", "AI unavailable", g => g.ai_unavailable],
    ["ai_unsure", "AI unsure", g => !g.ai_unavailable]],
  problems: [["all", "All", () => true], ["failed", "Failed", x => x._kind === "failed"],
    ["extraction", "Extraction", x => x._kind === "extraction"], ["alerts", "Alerts", x => x._kind === "alerts"]],
  processed: [["all", "All", () => true], ["invoices", "Invoices", x => x._kind === "invoice_done"],
    ["documents", "Documents", x => x._kind === "record_done"]],
};
const filterBy = {};

let section = new URLSearchParams(location.search).get("q") || "invoices";
if (["signals", "alerts", "failed", "extraction"].includes(section)) section = "problems";   // old links
if (!SECTIONS[section]) section = "invoices";
let data = null, selected = null, detailKey = null, busy = false;
const notes = {};            // typed notes survive live refreshes
const caseState = {};        // invoice cases: typed note and email survive live refreshes
const recordCache = new Map();
const openMaps = {};          // stage picked in the pipeline map, per record

// ---------- helpers ----------
const at = (x) => x.last_action?.at || x.updated_at || x.created_at || "";
const newest = (xs) => xs.sort((x, y) => (at(x) < at(y) ? 1 : -1));
const allItems = () => !data ? [] : section === "problems"
  ? newest(PROBLEM_KINDS.flatMap(k => (data[k] || []).map(x => ({ ...x, _kind: k }))))
  : section === "processed" ? newest([...(data.processed?.invoices || []).map(x => ({ ...x, _kind: "invoice_done" })),
                                     ...(data.processed?.records || []).map(x => ({ ...x, _kind: "record_done" }))])
  : (section === "invoices" ? data.invoices : data[section]) || [];
const kindOf = (it) => it._kind || section;
const items = () => {
  const f = (FILTERS[section] || []).find(x => x[0] === (filterBy[section] || "all"));
  return f ? allItems().filter(f[2]) : allItems();
};
const isCase = (it) => ["invoices", "invoice_done"].includes(kindOf(it));
const rawId = (it) => (kindOf(it) === "alerts" ? it.signal_id : isCase(it) ? it.invoice_id : it.record_id);
const idOf = (it) => (it._kind ? `${it._kind}:${rawId(it)}` : rawId(it));
const versionOf = (it) => (kindOf(it) === "alerts" ? `${it.signal_id}:${it.status}`
  : isCase(it) ? `${it.invoice_id}:${it.updated_at}:${it.processing_status}:${it.decision?.decision_id || ""}`
  : `${it.record_id}:${it.updated_at}`);

function setUrl() {
  const u = new URL(location.href);
  u.searchParams.set("q", section);
  if (selected) u.searchParams.set("item", selected); else u.searchParams.delete("item");
  history.replaceState(null, "", u);
}

// ---------- list ----------
// What a person did with a record, as a badge.
const OUTCOME = {
  GUARDRAIL_REVIEW_RELEASE: ["Released", "good"], GUARDRAIL_REVIEW_REJECT: ["Rejected", "bad"],
  DUPLICATE_REVIEW_NOT_DUPLICATE: ["Not a duplicate", "good"], DUPLICATE_REVIEW_CONFIRM_DUPLICATE: ["Duplicate", "bad"],
  RECORD_DISMISSED: ["Dismissed", "neutral"], REPROCESS_REQUESTED: ["Reprocessed", "info"],
  RISK_SIGNAL_ACKNOWLEDGED: ["Signal acknowledged", "good"], RISK_SIGNAL_DISMISSED: ["Signal dismissed", "neutral"],
};
const outcomeBadge = (it) => { const [l, tone] = OUTCOME[it.last_action?.action] || [words(it.processing_status), "neutral"]; return badge("x", l, { tone }); };
const chan = (c) => `<span class="ch" title="${c === "INTERNAL" ? "ERP" : "External"}">${icon(c === "INTERNAL" ? "erp" : "inbox")}</span>`;
function listItem(it) {
  const id = idOf(it), k = kindOf(it);
  if (isCase(it)) return caseListItem(it, id === selected, id);
  const row = (title, line, when) => `<a class="qi ${id === selected ? "active" : ""}" href="#" data-id="${esc(id)}">
    <div class="l1">${title}<span class="when">${esc(relTime(when))}</span></div><div class="l2">${line}</div></a>`;
  if (k === "record_done") {
    const la = it.last_action || {};
    return row(`${chan(it.source_channel)}${outcomeBadge(it)}<b>${esc(typeLabel(it.record_type))}</b>`,
      `by ${esc(la.by || "—")}${la.note ? ` · ${esc(la.note)}` : ""}`, la.at || it.updated_at);
  }
  if (k === "alerts") return row(`${icon("alert")}<b>${esc(words(it.signal_code))}</b>`, esc(it.explanation), it.created_at);
  if (k === "failed") return row(`${chan(it.source_channel)}<b>${esc(typeLabel(it.record_type))}</b>`,
    `<b class="t-bad">${esc(it.problem?.label || "Failed")}</b>${it.problem?.detail ? ` · ${esc(tidy(it.problem.detail))}` : ""}`, it.updated_at);
  const why = k === "guardrail" ? (it.ai_unavailable ? '<b class="t-bad">AI unavailable</b> · ' : "<b>AI unsure</b> · ") : "";
  return row(`${chan(it.source_channel)}${it.risk_level === "HIGH" ? `<span class="t-bad" title="High risk signal">${icon("alert")}</span>` : ""}<b>${esc(typeLabel(it.record_type))}</b>`,
    `${why}${esc(tidy(it.held_because || it.processing_remarks || ""))}`, it.updated_at);
}

function renderFilters() {
  const el = $("filters"), fs = FILTERS[section];
  el.hidden = !fs;
  if (!fs) { el.innerHTML = ""; return; }
  const cur = filterBy[section] || "all";
  el.innerHTML = fs.map(([id, label, pred]) => {
    const n = allItems().filter(pred).length;
    return `<button class="fchip${id === cur ? " on" : ""}" data-f="${id}">${esc(label)} <span>${n}</span></button>`;
  }).join("") + (section === "guardrail" && cur === "ai_unavailable" && items().length
    ? `<button class="btn secondary sm" id="rerun-all" style="margin-left:auto">${icon("refresh")}Re-run ${items().length}</button>` : "");
  el.querySelectorAll("[data-f]").forEach(b => b.addEventListener("click", () => {
    filterBy[section] = b.dataset.f; selected = null; detailKey = null; renderFilters(); renderList(); renderDetail(true);
  }));
  $("rerun-all")?.addEventListener("click", rerunAll);
}

async function rerunAll() {
  const n = items().length;
  const name = await reviewer.require();
  if (!name) return;
  if (!confirm(`Re-run ${n} records whose AI call failed?\n\nThis calls the Anthropic API again and spends credit: about $${(n * 0.001).toFixed(2)}–$${(n * 0.012).toFixed(2)} in total ` +
    `(Haiku for every record; Opus only where Haiku is unsure).\n\nFix the cause first (e.g. the credit balance), or the calls will fail again.`)) return;
  try {
    const res = await api.post("/api/v1/overview/reprocess-ai-failures", { reviewer: name, note: "Re-run after AI call failures (Review queue)" });
    toast(`Re-queued ${res.requeued} record${res.requeued === 1 ? "" : "s"}`);
    await refresh(true);
  } catch (e) { toast(e.message, true); }
}

function renderList() {
  const list = items();
  $("list-title").textContent = SECTIONS[section].title;
  $("list-count").textContent = list.length ? String(list.length) : "";
  renderFilters();
  listEl.innerHTML = list.length ? list.map(listItem).join("")
    : (section === "processed" ? emptyState("check", "Nothing settled in the last 30 days") : emptyState("check", "Nothing waiting here", "New cases appear automatically."));
  listEl.querySelectorAll("[data-id]").forEach(a => a.addEventListener("click", e => { e.preventDefault(); select(a.dataset.id); }));
}

function renderTabs() {
  const counts = { processed: 0, invoices: data.invoices.filter(c => c.decision).length, guardrail: data.guardrail.length, duplicates: data.duplicates.length, master_data: data.master_data.length,
                   problems: PROBLEM_KINDS.reduce((n, k) => n + (data[k] || []).length, 0) };
  $("sections").querySelectorAll("button[data-q]").forEach(b => {
    b.classList.toggle("active", b.dataset.q === section);
    const n = b.querySelector(".n");
    if (!n) return;
    const c = counts[b.dataset.q] || 0;
    n.textContent = c ? String(c) : "";
    n.hidden = !c;
    n.classList.toggle("hot", c > 0);
  });
}

// ---------- detail ----------
function guardrailBody(it, rec) {
  const g = (it.review_details || {}).guardrail || {};
  const ev = (g.verified_suspicions || []).map(s => `<li><q>${esc(s.quoted_text)}</q><small>${esc(s.field_path)} · ${esc(s.explanation)}</small></li>`);
  const hl = (g.verified_suspicions || []).map(s => s.quoted_text);
  return `${ev.length ? `<div class="section"><h4>Quoted evidence</h4><ul class="evidence">${ev.join("")}</ul></div>` : ""}
    <div class="section"><h4>Document</h4>${rec ? documentView(rec.raw_payload, { type: rec.record_type, readAs: readAsOf(rec), highlights: hl }) : '<span class="sk" style="width:60%"></span>'}</div>`;
}

function duplicateBody(it) {
  const d = it.review_details || {}, inc = d.incoming || {}, m = d.matches || [];
  const col = (k, fmt = (v) => v) => m.map(x => `<td>${esc(fmt(x[k]))}</td>`).join("");
  return `<div class="section"><h4>Incoming vs earlier invoice${m.length > 1 ? "s" : ""}</h4>
    <table class="compare"><thead><tr><th></th><th>Incoming</th>${m.map((_, i) => `<th>Earlier #${i + 1}</th>`).join("")}</tr></thead><tbody>
      <tr><td>Invoice number</td><td><b>${esc(inc.invoice_number)}</b></td>${col("invoice_number")}</tr>
      <tr><td>Invoice date</td><td>${esc(inc.invoice_date)}</td>${col("invoice_date")}</tr>
      <tr><td>Total</td><td>${esc(inc.total_amount)} ${esc(inc.currency || "")}</td>${col("total_amount")}</tr>
      <tr><td>Status</td><td>${badge("PENDING", "Not stored")}</td>${m.map(x => `<td>${esc(words(x.status))}</td>`).join("")}</tr>
    </tbody></table>
    </div>`;
}

function masterBody(it) {
  const d = it.review_details || {}, cur = d.current || {}, req = d.requested || {};
  const keys = d.changed_fields?.length ? d.changed_fields : Object.keys(req);
  const FIELD = { ifsc_code: "IFSC code", tax_id: "Tax ID", bank_account: "Bank account", beneficiary_name: "Beneficiary name", is_verified: "Verified contact" };
  const rows = keys.map(k => `<tr><td>${esc(FIELD[k] || words(k))}</td><td class="from">${esc(cur[k] ?? "—")}</td><td class="to">${esc(req[k] ?? "—")}</td></tr>`).join("");
  return `<div class="section"><h4>Requested change</h4>${keys.length
    ? `<table class="compare"><thead><tr><th>Field</th><th>On file now</th><th>Requested</th></tr></thead><tbody>${rows}</tbody></table>`
    : '<div class="muted">No field-level change recorded.</div>'}</div>
    <div class="note-line">${icon("lock")}Supplier master team only · nothing applied</div>`;
}

function extractionBody(it, rec) {
  const d = it.review_details || {};
  const probs = d.problems || d.errors || [];
  return `${probs.length ? `<div class="section"><h4>Not found in the original</h4><ul class="evidence">${probs.map(p =>
      `<li><b>${esc(p.field || p.loc)}</b><small>${esc(p.problem || p.msg || "")}</small></li>`).join("")}</ul></div>` : ""}
    <div class="section"><h4>Document</h4>${rec ? documentView(rec.raw_payload, { type: rec.record_type, readAs: readAsOf(rec) }) : '<span class="sk" style="width:60%"></span>'}</div>`;
}

function failedBody(it, rec) {
  const p = it.problem || {};
  const HOW = {
    MISSING_REFERENCE: "Send the missing parent record through ERP intake first (the remark names the template), then Reprocess this one.",
    SCHEMA_INVALID: "Correct the field(s) in the source system or file and resend it. Reprocess only helps if the data was changed upstream.",
    DATA_CONFLICT: "The data contradicts what is already on file. Correct the source or the record on file, then Reprocess.",
  };
  return `<div class="section"><div class="kv"><div>Problem</div><div><b>${esc(p.label || "Failed")}</b> · ${esc(tidy(p.detail || it.processing_remarks || ""))}</div>
      <div>Fix</div><div>${esc(HOW[p.code] || "Fix the source and Reprocess, or Dismiss.")}</div></div></div>
    <div class="section"><h4>Document</h4>${rec ? documentView(rec.raw_payload, { type: rec.record_type, readAs: readAsOf(rec) }) : '<span class="sk" style="width:60%"></span>'}</div>`;
}

function signalBody(s) {
  return `<div class="section"><div class="kv">
      <div>Signal</div><div>${badge(s.severity)} ${esc(s.explanation || "")}</div>
      <div>Raised</div><div>${esc(fmtTime(s.created_at))} · ${esc(typeLabel(s.record_type))}</div></div></div>
    ${s.evidence && Object.keys(s.evidence).length ? `<div class="section"><h4>Evidence</h4>${readable(s.evidence)}</div>` : ""}`;
}

function doneBody(it, rec) {
  const la = it.last_action || {}, [label, tone] = OUTCOME[la.action] || [words(it.processing_status), "neutral"];
  return `<div class="settled ${tone}">${icon(tone === "good" ? "check" : tone === "bad" ? "ban" : "clock")}<div>
      <b>${esc(label)}</b> · by ${esc(la.by || "—")} · ${esc(fmtTime(la.at))}${la.note ? `<div class="small">“${esc(la.note)}”</div>` : ""}
      <div class="small muted">Now: ${badge(it.processing_status)}</div></div></div>
    <div class="section"><h4>Document</h4>${rec ? documentView(rec.raw_payload, { type: rec.record_type, readAs: readAsOf(rec) }) : '<span class="sk" style="width:60%"></span>'}</div>`;
}

const ACTIONS = {
  guardrail: [["RELEASE", "good", "check", "Release to pipeline"], ["REJECT", "bad", "ban", "Reject"]],
  duplicates: [["NOT_DUPLICATE", "good", "check", "Not a duplicate · store it"], ["CONFIRM_DUPLICATE", "bad", "dup", "Confirm duplicate · reject"]],
  extraction: [["REPROCESS", "secondary", "refresh", "Reprocess"]],
  failed: [["REPROCESS", "secondary", "refresh", "Reprocess"], ["DISMISS", "ghost", "x", "Dismiss · nothing to redo"]],
  alerts: [["ACKNOWLEDGE", "secondary", "check", "Acknowledge"], ["DISMISS", "ghost", "x", "Dismiss · not a concern"]],
  record_done: [["REPROCESS", "secondary", "refresh", "Reprocess · run the pipeline again"]],
};

function decisionForm(it) {
  const id = idOf(it), acts = ACTIONS[kindOf(it)];
  if (kindOf(it) === "record_done" && !it.can_reprocess) return `<div class="decision"><div class="row"><span class="hint">${icon("lock")} ${
    it.processing_status === "PROCESSED" ? "Already through the pipeline." : "Supplier data changes are final here: send a new request."}</span></div></div>`;
  if (!acts) return "";
  return `<div class="decision">
    <textarea id="note" placeholder="Note for the audit log">${esc(notes[id] || "")}</textarea>
    <div class="row">${acts.map(([v, tone, ic, label]) => `<button class="btn ${tone}" data-dec="${v}">${icon(ic)}${esc(label)}</button>`).join("")}</div></div>`;
}

async function renderDetail(force = false) {
  const it = items().find(x => idOf(x) === selected);
  if (!it) {
    detailKey = null;
    detailEl.innerHTML = emptyState(items().length ? "arrow-right" : "check",
      items().length ? "Select a case" : "All clear", items().length ? "Pick a case on the left to see why it is waiting." : "Nothing to decide in this section.");
    return;
  }
  const key = versionOf(it);
  if (!force && key === detailKey) return;
  detailKey = key;
  const k = kindOf(it);
  if (isCase(it)) {
    await renderCase(detailEl, it.invoice_id, caseState, async (what) => {
      // An approved, rejected or reopened case leaves this list; "next" comes from the result pop-up.
      if (["approve", "reject", "reopen", "next"].includes(what)) { moveNext(idOf(it)); setUrl(); }
      await refresh(true);
    });
    return;
  }
  const recId = it.record_id;
  const cacheKey = `${recId}:${key}`;
  let rec = recordCache.get(cacheKey);
  const head = k === "alerts"
    ? `<div><h2>${badge(it.severity)} ${esc(words(it.signal_code))}</h2></div>`
    : `<div>${typeCell(it.record_type, it.source_filename)}</div>`;
  const body = k === "record_done" ? doneBody(it, rec) : k === "guardrail" ? guardrailBody(it, rec) : k === "duplicates" ? duplicateBody(it)
    : k === "master_data" ? masterBody(it) : k === "extraction" ? extractionBody(it, rec)
    : k === "failed" ? failedBody(it, rec) : signalBody(it);
  const pm = k === "alerts" ? "" : rec?.pipeline ? `<div class="pm-section">${pipelineMap(rec.pipeline, { selected: openMaps[recId] })}</div>`
    : `<div class="pm-section"><span class="sk" style="width:70%;height:40px"></span></div>`;
  detailEl.innerHTML = `<div class="detail-head">${head}<div class="right"><button class="btn secondary sm" id="open-rec">${icon("file")}Full record</button></div></div>
    <div class="detail-body">${pm}${body}</div>
    ${decisionForm(it)}`;
  wirePipeline(detailEl, null, (k) => (openMaps[recId] = k));
  wireDocs(detailEl);
  $("open-rec").addEventListener("click", () => openRecord(recId, refresh));
  const note = $("note");
  if (note) {
    note.addEventListener("input", () => (notes[idOf(it)] = note.value));
    note.addEventListener("keydown", e => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) detailEl.querySelector("button[data-dec]")?.click(); });
  }
  detailEl.querySelectorAll("button[data-dec]").forEach(b => b.addEventListener("click", () => decide(it, b.dataset.dec)));

  if (!rec) {
    rec = await api.get(`/api/v1/records/${recId}`).catch(() => null);
    if (rec) { recordCache.set(cacheKey, rec); if (selected === idOf(it)) renderDetail(true); }
  }
}

// ---------- actions ----------
async function decide(it, decision) {
  if (busy) return;
  const id = idOf(it);
  const note = (notes[id] || "").trim();
  if (note.length < 3) { toast("Add a note of at least 3 characters: it goes into the audit log", true); $("note")?.focus(); return; }
  const name = await reviewer.require();
  if (!name) return;
  const body = { reviewer: name, note };
  const k = kindOf(it), rid = rawId(it);
  let url, ok;
  if (k === "guardrail") { url = `/api/v1/records/${rid}/guardrail-review`; body.decision = decision; ok = decision === "RELEASE" ? "Released to the pipeline" : "Rejected"; }
  else if (k === "duplicates") { url = `/api/v1/records/${rid}/duplicate-review`; body.decision = decision; ok = decision === "NOT_DUPLICATE" ? "Not a duplicate: stored" : "Rejected as a duplicate"; }
  else if (decision === "REPROCESS") { url = `/api/v1/records/${rid}/reprocess`; ok = "Queued for reprocessing"; }
  else if (k === "failed") { url = `/api/v1/records/${rid}/dismiss`; ok = "Dismissed"; }
  else { url = `/api/v1/risk-signals/${rid}/review`; body.action = decision; ok = decision === "DISMISS" ? "Signal dismissed" : "Signal acknowledged"; }
  busy = true;
  detailEl.querySelectorAll("button[data-dec]").forEach(b => (b.disabled = true));
  try {
    await api.post(url, body);
    delete notes[id];
    moveNext(id);
    recordCache.clear();
    await refresh(true);
    const bad = ["REJECT", "CONFIRM_DUPLICATE"].includes(decision);
    showResult({ tone: bad ? "bad" : decision === "REPROCESS" ? "info" : "good", icon: decision === "REPROCESS" ? "refresh" : null,
      title: ok, lines: [`${esc(typeLabel(it.record_type || "") || "Signal")}${it.source_filename ? ` · ${esc(it.source_filename)}` : ""}`,
        decision === "REPROCESS" ? "It runs through the pipeline again; watch it in Activity." : "Moved to <b>Processed</b>."] },
      { name, recordId: it.record_id });
  } catch (e) {
    toast(e.message, true);
    detailEl.querySelectorAll("button[data-dec]").forEach(b => (b.disabled = false));
  } finally { busy = false; }
}

function moveNext(id) {
  const list = items(), i = list.findIndex(x => idOf(x) === id);
  const next = list[i + 1] || list[i - 1];
  selected = next ? idOf(next) : null;
}

function select(id) {
  selected = id;
  setUrl();
  renderList();
  renderDetail();
}

async function refresh(force = false) {
  const proc = section === "processed";
  const [queue, inv, pi, pr] = await Promise.all([api.get("/api/v1/review-queue"), api.get("/api/v1/invoice-cases"),
    proc ? api.get("/api/v1/invoice-cases?view=processed") : null, proc ? api.get("/api/v1/review-queue/processed") : null]);
  data = { ...queue, invoices: inv.cases, processed: proc ? { invoices: pi.cases, records: pr.records } : data?.processed };
  renderTabs();
  const list = items();
  if (selected && !list.some(x => idOf(x) === selected)) selected = null;
  if (!selected && list.length) selected = idOf(list[0]);
  renderList();
  // Never re-render the form while someone is typing in it.
  if (!force && detailEl.contains(document.activeElement) && document.activeElement.matches("textarea, input, select")) return;
  renderDetail(force);
}

// ---------- events ----------
$("sections").querySelectorAll("button[data-q]").forEach(b => b.addEventListener("click", () => {
  if (b.disabled) return;
  section = b.dataset.q; selected = null; detailKey = null;
  setUrl(); refresh(true);
}));
document.addEventListener("keydown", e => {
  if (e.target.matches("input, textarea, select") || document.querySelector("dialog[open]") || document.getElementById("drawer").classList.contains("open")) return;
  if (e.key !== "j" && e.key !== "k") return;
  const list = items(), i = list.findIndex(x => idOf(x) === selected);
  const next = list[e.key === "j" ? Math.min(i + 1, list.length - 1) : Math.max(i - 1, 0)];
  if (next) { select(idOf(next)); listEl.querySelector(".qi.active")?.scrollIntoView({ block: "nearest" }); }
});
reviewer.onChange(() => renderDetail(true));

selected = new URLSearchParams(location.search).get("item");
refresh(true).catch(e => { detailEl.innerHTML = emptyState("alert", "Could not load the queue", e.message); });
every(() => refresh());
