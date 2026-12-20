// Record drawer: summary (pipeline map + key facts), the document, the audit log as a story.
import {
  api, badge, copyButton, emptyState, esc, every, FINAL, fmtTime, icon, relTime, typeLabel, words,
} from "/static/api.js";
import { tabBar } from "/static/ui.js";
import { pipelineMap, wirePipeline } from "/static/pipeline.js";
import { auditStory } from "/static/audit_story.js";
import { documentView, readAsOf, storedInvoice, wireDocs } from "/static/docview.js";

const drawer = document.getElementById("drawer");
const scrim = document.getElementById("scrim");
const body = document.getElementById("dr-body");
const titleEl = document.getElementById("dr-title");
const metaEl = document.getElementById("dr-meta");
const tabsEl = document.getElementById("dr-tabs");

export const DECIDER = { INTAKE: "Intake checks", LAYER_A: "Code checks", STAGE1: "Haiku · stage 1", STAGE2: "Opus · stage 2", HUMAN: "A person" };

let pmStage = null;
const TAB_OK = new Set(["summary", "payload", "timeline"]);
const caseCache = { key: null, c: null };
let current = null, record = null, tab = "summary", stopPoll = null, lastAudit = null, onChange = null;

function close() {
  drawer.classList.remove("open");
  scrim.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  if (stopPoll) stopPoll();
  stopPoll = null;
  current = null;
  const u = new URL(location.href);
  if (u.searchParams.has("record")) { u.searchParams.delete("record"); history.replaceState(null, "", u); }
}
document.getElementById("dr-close").addEventListener("click", close);
scrim.addEventListener("click", close);
document.addEventListener("keydown", e => { if (e.key === "Escape" && current && !document.querySelector("dialog[open]")) close(); });


// ---------- summary ----------
// Key facts only: the pipeline map already says what happened and where it stopped.
function facts(r) {
  const c = r.invoice_case;
  const rows = [];
  if (c) {
    const d = c.decision;
    rows.push(["Invoice", `${esc(c.invoice_number)} ${badge("x", words(c.status), { tone: c.status === "APPROVED" ? "good" : c.status === "REJECTED" ? "bad" : "info", nodot: true })}`]);
    if (d) rows.push(["Proposal", `${esc(words(d.action))}${d.amount ? ` · <b>${esc(d.amount)}</b>` : ""} <span class="muted">by ${esc(d.decided_by === "CODE" ? "code" : "the agent")}</span>`]);
    if (c.approved_amount) rows.push(["Approved", esc(c.approved_amount)]);
    if (c.hold_reason) rows.push(["On hold", esc(c.hold_reason)]);
  }
  const open = c && !["APPROVED", "REJECTED", "SUPERSEDED", "PAYMENT_RELEASED"].includes(c.status);
  return (rows.length ? `<div class="kv facts">${rows.map(([k, v]) => `<div>${esc(k)}</div><div>${v}</div>`).join("")}</div>` : "")
    + (open ? `<a class="btn secondary sm" style="margin-top:10px" href="/review?q=invoices&item=${esc(c.invoice_id)}">${icon("review")}Open in Review</a>` : "");
}

// The audit log exactly as stored, for auditors and support.
function downloadAudit(r) {
  const doc = { record_id: r.record_id, trace_id: r.trace_id, record_type: r.record_type, source_filename: r.source_filename,
                content_hash: r.content_hash, batch_id: r.batch_id, exported_at: new Date().toISOString(), entries: r.audit_trail };
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }));
  a.download = `audit-${String(r.record_id).slice(0, 8)}.json`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function highlights(r) {
  const dec = (r.guardrail_details || {}).decision || {};
  return (dec.verified_suspicions || []).map(s => s.quoted_text);
}

// ---------- render ----------
function render() {
  const r = record;
  titleEl.innerHTML = `${esc(typeLabel(r.record_type))} ${badge(r.processing_status)}`;
  metaEl.innerHTML = `<span>${icon(r.source_channel === "INTERNAL" ? "erp" : "inbox")} ${esc(r.source_filename || "pasted")}</span><span title="${esc(fmtTime(r.ingested_at))}">${esc(relTime(r.ingested_at))}</span>` +
    (FINAL.has(r.processing_status) ? "" : `<span class="live" style="padding:2px 8px"><span class="dot"></span>Live</span>`);
  tabBar(tabsEl, [
    { id: "summary", label: "Summary" }, { id: "payload", label: "Document" }, { id: "timeline", label: "Audit log", count: r.audit_trail.length },
  ], tab, (t) => { tab = t; render(); body.scrollTop = 0; });

  if (tab === "summary") {
    body.innerHTML = `${r.pipeline ? `<div class="section">${pipelineMap(r.pipeline, { selected: pmStage })}</div>` : ""}
      <div class="section">${facts(r)}</div>`;
  } else if (tab === "timeline") {
    body.innerHTML = `<div class="audit-bar"><span class="muted small">${r.audit_trail.length} entries · record <span class="mono">${esc(String(r.record_id).slice(0, 8))}</span> ${copyButton(r.record_id)}</span>
        <button class="btn secondary sm" id="dl-audit">${icon("upload", "flip")}Download audit log (JSON)</button></div>
      <div class="section">${auditStory(r.audit_trail, r.pipeline)}</div>`;
    body.querySelector("#dl-audit").addEventListener("click", () => downloadAudit(r));
  } else {
    const ic = r.invoice_case, key = ic ? `${ic.invoice_id}:${ic.status}:${ic.match_status}` : null;
    const stored = ic ? (caseCache.key === key ? storedInvoice(caseCache.c) : '<div class="sk" style="width:70%;height:120px"></div>') : null;
    body.innerHTML = `<div class="section">${documentView(r.raw_payload, {
      type: r.record_type, readAs: readAsOf(r), highlights: highlights(r), stored })}</div>`;
    if (ic && caseCache.key !== key) {
      api.get(`/api/v1/invoice-cases/${ic.invoice_id}`).then(c => {
        caseCache.key = key; caseCache.c = c;
        if (record === r && tab === "payload") { const y = body.scrollTop; render(); body.scrollTop = y; }
      }).catch(() => {});
    }
  }
  wirePipeline(body, null, (stage) => { pmStage = stage; });
  wireDocs(body);
}

async function load(id, full = false) {
  if (!full && lastAudit) {
    const delta = await api.get(`/api/v1/records/${id}?audit_since=${encodeURIComponent(lastAudit)}`);
    if (id !== current || !delta.audit_trail.length) return record;
  }
  const r = await api.get(`/api/v1/records/${id}`);
  if (id !== current) return r;
  record = r;
  const scroll = body.scrollTop;
  render();
  body.scrollTop = scroll;
  const last = r.audit_trail[r.audit_trail.length - 1];
  if (last) lastAudit = last.created_at;
  if (FINAL.has(r.processing_status) && stopPoll) { stopPoll(); stopPoll = null; }
  return r;
}

export async function openRecord(id, changed, opts = {}) {
  if (stopPoll) stopPoll();
  stopPoll = null;
  current = id; record = null; lastAudit = null; pmStage = null; tab = TAB_OK.has(opts.tab) ? opts.tab : "summary"; onChange = changed || null;
  titleEl.textContent = "Loading…"; metaEl.innerHTML = ""; tabsEl.innerHTML = "";
  body.innerHTML = '<span class="sk" style="width:60%"></span><br><span class="sk" style="width:85%"></span><br><span class="sk" style="width:40%"></span>';
  drawer.classList.add("open"); scrim.classList.add("open"); drawer.setAttribute("aria-hidden", "false");
  const u = new URL(location.href);
  u.searchParams.set("record", id);
  history.replaceState(null, "", u);
  try {
    const r = await load(id, true);
    if (!FINAL.has(r.processing_status)) stopPoll = every(() => load(id));
  } catch (e) { body.innerHTML = emptyState("alert", "Could not load this record", e.message); }
}

// Deep link on any page: ?record=<id>
const deepQ = new URLSearchParams(location.search);
const deep = deepQ.get("record");
const TAB = { payload: "payload", timeline: "timeline" };
if (deep) openRecord(deep, null, { tab: TAB[deepQ.get("tab")] || "summary" });
