// Activity & audit log: filters (kept in the URL), keyset paging, live updates every 3 seconds.
import {
  api, badge, emptyState, esc, every, icon, num, REASON, setLive, skeletonRows, timeCell, typeCell, usd, words,
} from "/static/api.js";
import { openRecord } from "/static/panel.js";
import { tidy } from "/static/audit_story.js";

const $ = (id) => document.getElementById(id);
const tbody = $("rows"), filtersEl = $("filters"), moreBtn = $("more"), totalEl = $("total"), pauseBtn = $("pause-btn");
const seg = $("channel-seg");
const COLS = 4;
const OVERLAP_MS = 15000;   // re-ask for a window so concurrent commits are never missed

let ticks = 0;
let rows = new Map(), order = [], cursor = null, lastUpdated = null, paused = false, channel = "";

// ---------- filters <-> URL ----------
function readUrl() {
  const q = new URLSearchParams(location.search);
  channel = q.get("channel") || "";
  filtersEl.querySelectorAll("select, input").forEach(el => (el.value = q.get(el.name) || ""));
  paintSeg();
}
function writeUrl() {
  const q = new URLSearchParams(location.search);
  ["channel", "type", "status", "date_from", "date_to"].forEach(k => q.delete(k));
  if (channel) q.set("channel", channel);
  filtersEl.querySelectorAll("select, input").forEach(el => el.value && q.set(el.name, el.value));
  history.replaceState(null, "", `${location.pathname}${q.toString() ? "?" + q : ""}`);
}
function paintSeg() { seg.querySelectorAll("button").forEach(b => b.classList.toggle("active", b.dataset.v === channel)); }

function params() {
  const p = new URLSearchParams();
  if (channel) p.set("channel", channel);
  filtersEl.querySelectorAll("select, input").forEach(el => {
    if (!el.value) return;
    if (el.name === "date_from") p.set("date_from", new Date(el.value + "T00:00:00").toISOString());
    else if (el.name === "date_to") p.set("date_to", new Date(el.value + "T23:59:59").toISOString());
    else p.set(el.name, el.value);
  });
  return p;
}

// ---------- rows ----------
// ---------- KPIs ----------
function kpi(label, ic, value, foot, accent, href) {
  return `<div class="card kpi">${accent ? `<span class="accent ${accent}"></span>` : ""}
    <div class="label">${icon(ic)}${esc(label)}</div><div class="value">${value}</div><div class="foot">${foot}</div>
    ${href ? `<a class="stretch" href="${href}" aria-label="${esc(label)}"></a>` : ""}</div>`;
}
async function renderKpis() {
  const d = await api.get("/api/v1/overview");
  const rs = d.recent_by_status || {};
  const top = Object.entries(d.review_by_reason).sort((a, b) => b[1] - a[1])[0];
  const ai = d.llm_all_time, inv = d.invoice_cases?.awaiting_approval || 0;
  const bad = (rs.REJECTED || 0) + (rs.FAILED || 0), waiting = d.held_total + inv;
  $("kpis").innerHTML = [
    kpi("Received · 24 h", "inbox", num(d.received), `ERP ${num(d.received_by_channel.INTERNAL)} · External ${num(d.received_by_channel.EXTERNAL)}`, "info"),
    kpi("Needs a person", "clock", num(waiting), `Invoices ${num(inv)}${top ? ` · ${esc(REASON[top[0]] || words(top[0]))} ${top[1]}` : ""}`,
      waiting ? "warn" : "good", "/review"),
    kpi("Rejected or failed · 24 h", "ban", num(bad), `Rejected ${num(rs.REJECTED)} · Failed ${num(rs.FAILED)}`, bad ? "bad" : "", "/review?q=problems"),
    kpi("AI spend", "sparkle", usd(ai.cost_usd),
      ai.calls ? `${num(ai.ok)} ok · <span class="${ai.failed ? "t-bad" : ""}">${num(ai.failed)} failed</span>` : "No model calls yet",
      ai.failed && !ai.ok ? "bad" : "", ai.failed ? "/review?q=guardrail" : null),
  ].join("");
}

// For an invoice, the case decides what the row says (intake "Processed" only means it was stored).
const CASE = {
  AWAITING_APPROVAL: ["warn", "Waiting for approval"], ON_HOLD: ["warn", "On hold"], AWAITING_CORRECTION: ["warn", "Awaiting correction"],
  APPROVED: ["good", "Approved"], PAYMENT_RELEASED: ["good", "Paid"], REJECTED: ["bad", "Rejected"], SUPERSEDED: ["neutral", "Superseded"],
};
function statusCell(r) {
  const c = r.case;
  if (c && ["PENDING", "MATCHING", "AGENT_RUNNING"].includes(c.processing_status)) return badge("PROCESSING", "Matching");
  if (c && CASE[c.status]) return badge("x", CASE[c.status][1], { tone: CASE[c.status][0] });
  return badge(r.processing_status);
}

const CH = { INTERNAL: ["erp", "ERP"], EXTERNAL: ["inbox", "External"] };
function rowHtml(r) {
  const [ic, ch] = CH[r.source_channel] || ["file", ""];
  const why = r.review_reason ? ` <span class="small muted">· ${esc(REASON[r.review_reason] || words(r.review_reason))}</span>` : "";
  return `<tr class="clickable" data-id="${r.record_id}">
    <td class="time">${timeCell(r.ingested_at)}</td>
    <td><div class="doc-cell">${typeCell(r.record_type, r.case?.invoice_number || r.source_filename)}<span class="ch" title="${ch}">${icon(ic)}</span></div></td>
    <td class="nowrap">${statusCell(r)}${r.risk_level === "HIGH" ? ` <span class="t-bad" title="High risk signal">${icon("alert")}</span>` : ""}${why}</td>
    <td class="remarks"><div title="${esc(r.processing_remarks || "")}">${esc(tidy(r.processing_remarks || ""))}</div></td></tr>`;
}

function draw(flash = new Set()) {
  if (!order.length) {
    tbody.innerHTML = `<tr><td colspan="${COLS}">${emptyState("activity", "No documents match these filters", "Try clearing a filter, or submit documents on an intake screen.")}</td></tr>`;
    return;
  }
  tbody.innerHTML = order.map(id => rowHtml(rows.get(id))).join("");
  tbody.querySelectorAll("tr[data-id]").forEach(tr => {
    if (flash.has(tr.dataset.id)) tr.classList.add("flash");
    tr.addEventListener("click", () => openRecord(tr.dataset.id, poll));
  });
}

function track(items) { items.forEach(r => { if (!lastUpdated || r.updated_at > lastUpdated) lastUpdated = r.updated_at; }); }
function stamp() { $("updated").textContent = `Updated ${new Date().toLocaleTimeString()}`; }

async function loadFirst() {
  rows = new Map(); order = []; cursor = null; lastUpdated = null;
  tbody.innerHTML = skeletonRows(8, COLS);
  const p = params(); p.set("limit", "50");
  const data = await api.get(`/api/v1/records?${p}`);
  data.items.forEach(r => { rows.set(r.record_id, r); order.push(r.record_id); });
  track(data.items);
  cursor = data.next_cursor;
  moreBtn.hidden = !cursor;
  totalEl.innerHTML = `<b>${data.total}</b> document(s)`;
  stamp();
  draw();
}

async function loadMore() {
  const p = params(); p.set("limit", "50"); p.set("cursor", cursor);
  const data = await api.get(`/api/v1/records?${p}`);
  data.items.forEach(r => { if (!rows.has(r.record_id)) order.push(r.record_id); rows.set(r.record_id, r); });
  track(data.items);
  cursor = data.next_cursor;
  moreBtn.hidden = !cursor;
  draw();
}

async function poll() {
  if (paused) return;
  if (!lastUpdated) return loadFirst();
  const p = params();
  p.set("updated_since", new Date(new Date(lastUpdated).getTime() - OVERLAP_MS).toISOString());
  const data = await api.get(`/api/v1/records?${p}`);
  const flash = new Set(), fresh = [];
  data.items.forEach(r => {
    const old = rows.get(r.record_id);
    if (!old) { fresh.push(r); flash.add(r.record_id); }
    else if (old.updated_at !== r.updated_at) flash.add(r.record_id);
    rows.set(r.record_id, r);
  });
  fresh.sort((a, b) => (a.ingested_at < b.ingested_at ? -1 : 1)).forEach(r => order.unshift(r.record_id));
  track(data.items);
  if (fresh.length) {
    const n = Number(totalEl.querySelector("b")?.textContent || 0) + fresh.length;
    totalEl.innerHTML = `<b>${n}</b> document(s)`;
  }
  stamp();
  if (flash.size) { draw(flash); renderKpis().catch(() => {}); }
  else if (++ticks % 10 === 0) draw();   // keep "2 min ago" labels fresh
}

// ---------- events ----------
const reload = () => { writeUrl(); loadFirst().catch(e => console.error(e)); };
filtersEl.querySelectorAll("select, input").forEach(el => el.addEventListener("change", reload));
seg.querySelectorAll("button").forEach(b => b.addEventListener("click", () => { channel = b.dataset.v; paintSeg(); reload(); }));
$("reset-filters").addEventListener("click", () => {
  channel = ""; paintSeg();
  filtersEl.querySelectorAll("select, input").forEach(el => (el.value = ""));
  reload();
});
moreBtn.addEventListener("click", loadMore);
pauseBtn.addEventListener("click", () => {
  paused = !paused;
  setLive(paused ? "paused" : "ok");
  pauseBtn.innerHTML = `<svg class="i"><use href="#i-${paused ? "play" : "pause"}"/></svg>${paused ? "Resume" : "Pause"}`;
  if (!paused) poll();
});

readUrl();
renderKpis().catch(e => console.error(e));
loadFirst().catch(e => { console.error(e); setLive("error"); });
every(poll);
