// Shared intake component (ERP and external screens): files or pasted JSON, live batch progress.
import {
  api, badge, emptyState, esc, every, FINAL, icon, REASON, relTime, toast, typeCell,
  typeLabel, words,
} from "/static/api.js";
import { openRecord } from "/static/panel.js";

const root = document.getElementById("upload");
const channel = root.dataset.channel;
const base = channel === "INTERNAL" ? "/api/v1/internal/intake" : "/api/v1/intake";
const MAX_FILES = 200, MAX_BYTES = 10 * 1024 * 1024;

const $ = (id) => document.getElementById(id);
const dropzone = $("dropzone"), input = $("file-input"), list = $("file-list"), paste = $("paste-input"), gutter = $("gutter");
const pasteStatus = $("paste-status"), submit = $("submit-btn"), status = $("upload-status");
let mode = "files";
let files = [];        // {file, ok, error, docs}

// ---------- mode ----------
function setMode(m) {
  mode = m;
  $("mode").querySelectorAll("button").forEach(b => b.classList.toggle("active", b.dataset.mode === m));
  root.querySelectorAll("[data-pane]").forEach(p => (p.hidden = p.dataset.pane !== m));
  refreshSubmit();
  if (m === "paste") paste.focus();
}
$("mode").querySelectorAll("button").forEach(b => b.addEventListener("click", () => setMode(b.dataset.mode)));

// ---------- JSON checks ----------
function countDocs(v) {
  if (Array.isArray(v)) return v.length;
  if (v && typeof v === "object" && Object.keys(v).length === 1 && Array.isArray(v.documents)) return v.documents.length;
  return 1;
}
function docTypes(v) {
  const docs = Array.isArray(v) ? v : (v && Array.isArray(v.documents) && Object.keys(v).length === 1) ? v.documents : [v];
  const types = {};
  docs.forEach(d => { const t = (d && d.document_type) || "untyped"; types[t] = (types[t] || 0) + 1; });
  return types;
}
/** Line/column of a JSON.parse error, from the message's "position N" when the engine gives one. */
function errorLocation(text, message) {
  const m = /position (\d+)/i.exec(message) || /line (\d+) column (\d+)/i.exec(message);
  if (!m) return null;
  if (m.length === 3) return { line: +m[1], col: +m[2] };
  const pos = +m[1];
  const before = text.slice(0, pos);
  return { line: before.split("\n").length, col: pos - before.lastIndexOf("\n") };
}

// ---------- files ----------
async function addFile(file) {
  if (files.length >= MAX_FILES) { toast(`At most ${MAX_FILES} files per upload`, true); return; }
  const entry = { file, ok: false, error: null, docs: 0, types: {} };
  try {
    const parsed = JSON.parse(await file.text());
    entry.ok = true; entry.docs = countDocs(parsed); entry.types = docTypes(parsed);
  } catch (e) { entry.error = e.message; }
  files.push(entry);
}
async function addFiles(fileList) {
  for (const f of fileList) await addFile(f);
  renderFiles();
}
function renderFiles() {
  list.innerHTML = files.map((f, i) => `<li class="${f.ok ? "" : "bad"}">${icon(f.ok ? "file" : "alert")}
    <div class="name truncate">${esc(f.file.name)}<small>${(f.file.size / 1024).toFixed(1)} KB · ${f.ok
      ? Object.entries(f.types).map(([t, n]) => `${n} × ${esc(t === "untyped" ? "untyped" : typeLabel(t))}`).join(", ")
      : `<span class="err">Invalid JSON: ${esc(f.error)} · will still be sent and rejected with a reason</span>`}</small></div>
    ${f.ok ? badge("ACCEPTED", `${f.docs} doc${f.docs === 1 ? "" : "s"}`, { tone: "good" }) : ""}
    <button class="btn ghost icon sm" data-rm="${i}" aria-label="Remove">${icon("x")}</button></li>`).join("");
  list.querySelectorAll("button[data-rm]").forEach(b => b.addEventListener("click", () => { files.splice(+b.dataset.rm, 1); renderFiles(); }));
  refreshSubmit();
}

// ---------- editor ----------
function paintGutter(errLine) {
  const n = paste.value.split("\n").length;
  gutter.innerHTML = Array.from({ length: n }, (_, i) => `<div class="${i + 1 === errLine ? "err-line" : ""}">${i + 1}</div>`).join("");
  gutter.scrollTop = paste.scrollTop;
}
paste.addEventListener("scroll", () => (gutter.scrollTop = paste.scrollTop));
paste.addEventListener("keydown", e => {
  if (e.key === "Tab") { e.preventDefault(); document.execCommand("insertText", false, "  "); }
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !submit.disabled) submit.click();
});
$("format-btn").addEventListener("click", () => {
  try { paste.value = JSON.stringify(JSON.parse(paste.value), null, 2); refreshSubmit(); }
  catch { toast("Fix the JSON error first", true); }
});

function refreshSubmit() {
  if (mode === "files") {
    const valid = files.filter(f => f.ok);
    const bytes = files.reduce((a, f) => a + f.file.size, 0);
    submit.disabled = !files.length || bytes > MAX_BYTES;
    const docs = valid.reduce((a, f) => a + f.docs, 0);
    status.innerHTML = files.length
      ? `<b>${files.length}</b> file(s) · <b>${docs}</b> document(s)` + (files.length > valid.length ? ` · <span class="err">${files.length - valid.length} invalid</span>` : "")
        + (bytes > MAX_BYTES ? ` · <span class="err">over the 10 MB limit</span>` : "")
      : "Nothing selected yet.";
    return;
  }
  const text = paste.value.trim();
  if (!text) { submit.disabled = true; pasteStatus.innerHTML = ""; status.textContent = "Paste JSON to submit."; paintGutter(); return; }
  try {
    const v = JSON.parse(text);
    const types = docTypes(v);
    submit.disabled = false;
    pasteStatus.innerHTML = `${badge("ACCEPTED", "Valid JSON", { tone: "good" })}<span class="muted">${Object.entries(types)
      .map(([t, n]) => `${n} × ${esc(t === "untyped" ? "untyped" : typeLabel(t))}`).join(", ")}</span>`;
    status.innerHTML = `<b>${countDocs(v)}</b> document(s) ready · <kbd>Ctrl</kbd>+<kbd>Enter</kbd> to submit`;
    paintGutter();
  } catch (e) {
    const loc = errorLocation(paste.value, e.message);
    submit.disabled = true;
    pasteStatus.innerHTML = `${badge("FAILED", loc ? `Line ${loc.line}, col ${loc.col}` : "Invalid JSON")}<span class="err">${esc(e.message)}</span>`;
    status.textContent = "Fix the JSON to submit.";
    paintGutter(loc?.line);
  }
}

// ---------- templates (ERP and External data screens) ----------
// One template = one business event with every document it needs, what it refers to, and caveats.
const TYPE_NAME = { SUPPLIER: "supplier", ITEM: "item", USER: "active user", CONTRACT: "contract", PO: "purchase order", "PO line": "line on that PO" };
let templates = [];
let inserted = [];      // templates currently in the editor, for the notes panel

function docsOf(v) {
  if (Array.isArray(v)) return v;
  if (v && typeof v === "object" && Array.isArray(v.documents) && Object.keys(v).length === 1) return v.documents;
  return [v];
}
function renderNotes() {
  const el = $("tpl-notes");
  if (!el) return;
  el.innerHTML = inserted.map((t, i) => `<div class="tpl-note">
    <div class="th">${icon("file")}<b>${esc(t.title)}</b><span class="muted">· ${t.documents.length} document(s)${t.tier ? `, tier ${t.tier}` : ""}</span>
      <button class="btn ghost icon sm x" data-close="${i}" aria-label="Hide this note">${icon("x")}</button></div>
    <div class="desc">${esc(t.description)}</div>
    ${t.checks ? `<h4>Checked against</h4>
    <table>${t.checks.map(c => `<tr><td class="f"><code>${esc(c.field)}</code></td>
        <td>→ ${esc(TYPE_NAME[c.against] || c.against)} <code>${esc(c.value)}</code></td>
        <td class="muted">If not: ${esc(c.if_missing)}</td></tr>`).join("")}</table>`
    : `<h4>Must already exist</h4>
    ${t.needs.length ? `<table>${t.needs.map(n => `<tr><td class="f"><code>${esc(n.field)}</code></td>
        <td class="f">→ ${esc(TYPE_NAME[n.must_exist] || n.must_exist)} <code>${esc(n.value)}</code></td>
        <td class="muted">${esc(n.how)}</td></tr>`).join("")}</table>`
      : `<div class="ok">${icon("check")} Nothing: this template brings everything it needs.</div>`}`}
    <h4>Before you send</h4>
    <ul>${t.caveats.map(c => `<li>${esc(c)}</li>`).join("")}</ul>
  </div>`).join("");
  el.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", () => { inserted.splice(+b.dataset.close, 1); renderNotes(); }));
}
/** Ask Replace / Add / Cancel when the editor already has content. Resolves to "replace" | "add" | "cancel". */
function askInsertMode(title, canAdd) {
  const dlg = $("tpl-dialog");
  $("tpl-dialog-text").textContent = canAdd
    ? `Replace it with "${title}", or add the template's documents to what is there?`
    : `The current content is not valid JSON, so "${title}" can only replace it.`;
  $("tpl-add").disabled = !canAdd;
  return new Promise(resolve => {
    dlg.addEventListener("close", () => resolve(dlg.returnValue || "cancel"), { once: true });
    dlg.returnValue = "";
    dlg.showModal();
  });
}
async function insertTemplate(t) {
  setMode("paste");
  const current = paste.value.trim();
  let docs = structuredClone(t.documents);
  if (current) {
    let existing = null;
    try { existing = docsOf(JSON.parse(current)); } catch { /* invalid: replace only */ }
    const choice = await askInsertMode(t.title, existing !== null);
    if (choice === "cancel") return;
    if (choice === "add") docs = existing.concat(docs);
    else inserted = [];
  }
  paste.value = JSON.stringify(docs, null, 2);
  inserted = inserted.filter(x => x.id !== t.id).concat([t]);
  renderNotes();
  refreshSubmit();
  paste.scrollTop = 0;
  toast(`Inserted "${t.title}". Edit the values, then submit.`);
}
async function loadTemplates() {
  const sel = $("template-select");
  try {
    templates = (await api.get(`/api/v1/templates?channel=${channel}`)).templates;
  } catch { sel.hidden = true; return; }
  const groups = channel === "INTERNAL"
    ? [["Register (tier 1–2)", t => t.tier <= 2], ["Contracts (tier 3)", t => t.tier === 3], ["Purchasing (tier 4)", t => t.tier === 4]]
    : [...new Set(templates.map(t => t.group))].map(g => [g, t => t.group === g]);
  sel.innerHTML = '<option value="">Insert a template…</option>' + groups.map(([label, f]) =>
    `<optgroup label="${esc(label)}">${templates.filter(f).map(t => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("")}</optgroup>`).join("");
  sel.addEventListener("change", () => {
    const t = templates.find(x => x.id === sel.value);
    sel.value = "";
    if (t) insertTemplate(t);
  });
}

// ---------- events ----------
dropzone.addEventListener("click", () => input.click());
dropzone.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
input.addEventListener("change", () => { addFiles(input.files); input.value = ""; });
["dragenter", "dragover"].forEach(ev => dropzone.addEventListener(ev, e => { e.preventDefault(); dropzone.classList.add("drag"); }));
["dragleave", "drop"].forEach(ev => dropzone.addEventListener(ev, e => { e.preventDefault(); dropzone.classList.remove("drag"); }));
dropzone.addEventListener("drop", e => addFiles(e.dataTransfer.files));
paste.addEventListener("input", refreshSubmit);
$("clear-btn").addEventListener("click", () => { files = []; paste.value = ""; inserted = []; renderNotes(); renderFiles(); refreshSubmit(); });

submit.addEventListener("click", async () => {
  submit.disabled = true;
  status.textContent = "Uploading…";
  try {
    const result = mode === "files"
      ? await api.postFiles(`${base}/files`, files.map(f => f.file))
      : await api.postRaw(`${base}/json`, paste.value, "pasted.json");
    const t = result.totals;
    toast(`Received: ${t.accepted} new · ${t.duplicates} exact copies · ${t.rejected} rejected at intake`);
    files = []; paste.value = ""; inserted = []; renderNotes(); renderFiles(); refreshSubmit();
    await loadUploads().catch(() => {});
    openUpload(result.batch_id, { scroll: true });
  } catch (e) {
    toast(e.message, true);
    refreshSubmit();
  }
});

// ---------- recent uploads (from the database: this screen or the API) ----------
let uploads = [];
let openId = null;               // the batch whose progress is open under its row
const detailHtml = new Map();    // last rendered progress per batch, so a list refresh does not flicker

function outcomeChips(b) {
  const parts = [
    [b.processed, "good", "stored"], [b.held, "warn", "held for review"], [b.failed, "bad", "failed"],
    [b.waiting, "info", "waiting"], [b.irrelevant, "neutral", "irrelevant"], [b.copies, "neutral", b.copies === 1 ? "exact copy" : "exact copies"],
  ].filter(([n]) => n > 0);
  return parts.length ? parts.map(([n, tone, label]) => badge("X", `${n} ${label}`, { tone })).join(" ") : '<span class="muted">—</span>';
}
function statusCell(b) {
  if (b.waiting > 0) {
    const done = b.documents - b.waiting, pct = b.documents ? Math.round((done / b.documents) * 100) : 0;
    return `${badge("PROCESSING", "Processing")}<div class="progress mini"><div style="width:${pct}%"></div></div>`;
  }
  return b.failed ? badge("X", "Complete · with failures", { tone: "bad" }) : badge("X", "Complete", { tone: "good" });
}
function filesCell(files) {
  if (!files.length) return '<span class="muted">—</span>';
  const shown = files.slice(0, 2).map(f => `<span class="mono">${esc(f)}</span>`).join(", ");
  return files.length > 2 ? `${shown} <span class="muted">+${files.length - 2} more</span>` : shown;
}
function renderUploads() {
  const tbody = $("uploads-rows");
  if (!uploads.length) {
    tbody.innerHTML = `<tr><td colspan="7">${emptyState("inbox", "No uploads yet", "Submit something above and it appears here.")}</td></tr>`;
    return;
  }
  tbody.innerHTML = uploads.map(b => {
    const open = b.batch_id === openId;
    const row = `<tr class="clickable up-row${open ? " open" : ""}" data-batch="${b.batch_id}" aria-expanded="${open}">
      <td class="caret-col">${icon("arrow-right")}</td>
      <td class="nowrap" title="${esc(new Date(b.sent).toLocaleString())}">${esc(relTime(b.sent))}</td>
      <td class="mono">${esc(b.batch_id.slice(0, 8))}</td>
      <td>${filesCell(b.files)}</td>
      <td class="num">${b.documents + b.copies}</td>
      <td>${outcomeChips(b)}</td>
      <td>${statusCell(b)}</td></tr>`;
    const detail = open ? `<tr class="up-detail"><td colspan="7"><div class="up-inner" id="up-inner">${detailHtml.get(b.batch_id) || '<div class="muted small up-loading">Loading…</div>'}</div></td></tr>` : "";
    return row + detail;
  }).join("");
  tbody.querySelectorAll("tr.up-row").forEach(tr => tr.addEventListener("click", () => toggleUpload(tr.dataset.batch)));
  bindDetail();
}
async function loadUploads() {
  const res = await api.get(`/api/v1/intake/batches?channel=${channel}&limit=20`);
  uploads = res.batches;
  // A deep-linked or just-sent batch that is older than the last 20 still gets a row.
  if (openId && !uploads.some(b => b.batch_id === openId)) {
    uploads.unshift({ batch_id: openId, sent: new Date().toISOString(), documents: 0, copies: 0, processed: 0, failed: 0,
                      held: 0, irrelevant: 0, waiting: 0, files: [] });
  }
  renderUploads();
}

// ---------- pipeline progress ----------
const STEPS = channel === "EXTERNAL"
  ? ["Received", "Code checks", "Schema", "AI guardrail", "Classified", "Stored"]
  : ["Received", "Code checks", "Schema", "References", "Stored"];
const LAST = STEPS.length - 1;
const AT = channel === "EXTERNAL"
  ? { INTAKE_RECEIVED: 0, PROCESSING_STARTED: 1, GUARDRAIL_LAYER_A: 2, SCHEMA_MATCH: 3, GUARDRAIL_STAGE1: 3, GUARDRAIL_STAGE2: 3,
      GUARDRAIL_DECISION: 4, CLASSIFICATION_LLM: 4, EXTRACTION_LLM: 4, CLASSIFIED: 5, EXTRACTION_VERIFIED: 5, DEPENDENCY_WAIT: 5 }
  : { INTAKE_RECEIVED: 0, PROCESSING_STARTED: 1, GUARDRAIL_LAYER_A: 2, SCHEMA_VALIDATION: 3, DEPENDENCY_WAIT: 3 };
// Steps grouped into the checkpoints the pipeline map shows.
const CPS = channel === "EXTERNAL"
  ? [{ label: "Received", steps: [0] }, { label: "Guardrail", steps: [1, 2, 3] }, { label: "Read", steps: [4] }, { label: "Save", steps: [5] }]
  : [{ label: "Received", steps: [0] }, { label: "Guardrail", steps: [1, 2] }, { label: "Save", steps: [3, 4] }];
const REF_STEP = channel === "EXTERNAL" ? LAST : 3;

/** Where a finished record stopped, and how (done / held / fail / skip). */
function stopPoint(r) {
  const s = r.processing_status;
  if (s === "PROCESSED") return [LAST, "done", "Stored"];
  if (s === "IRRELEVANT") return [channel === "EXTERNAL" ? 4 : LAST, "skip", "Irrelevant · kept for audit"];
  if (s === "REVIEW_REQUIRED") {
    const at = r.review_reason === "GUARDRAIL_UNCERTAIN" ? 3 : r.review_reason === "EXTRACTION_INCOMPLETE" ? 4 : LAST;
    return [Math.min(at, LAST), "held", `Held · ${REASON[r.review_reason] || words(r.review_reason)}`];
  }
  const remarks = r.processing_remarks || "";
  let at = LAST;
  if (/^Rejected at intake/.test(remarks)) at = 0;
  // Reference failures first: these records passed the code checks, so decided_by is LAYER_A too.
  else if (/^(Missing |Data error)/.test(remarks)) at = REF_STEP;
  else if (r.decided_by === "LAYER_A") at = 1;
  else if (r.guardrail_status === "FAILED") at = channel === "EXTERNAL" ? 3 : 1;
  else if (/schema/i.test(remarks)) at = 2;
  return [at, "fail", `${s === "FAILED" ? "Failed" : "Rejected"} at ${STEPS[at].toLowerCase()}`];
}

function stepper(r) {
  let idx, state, label;
  if (FINAL.has(r.processing_status)) [idx, state, label] = stopPoint(r);
  else {
    idx = Math.min(AT[r.last_action] ?? 0, LAST);
    state = "current";
    label = r.last_action === "DEPENDENCY_WAIT" ? "Waiting for a parent that is still queued…" : r.processing_status === "PENDING" && !r.last_action ? "Queued…" : `${STEPS[idx]}…`;
  }
  // The same checkpoints as the pipeline map, in miniature.
  const cpOf = (k) => CPS.findIndex(c => c.steps.includes(k));
  const at = cpOf(idx), ST = { done: "passed", fail: "failed", held: "held", skip: "exit", current: "running" };
  const MK = { passed: "check", failed: "x", held: "pause", exit: "arrow-right", running: "clock" };
  const boxes = CPS.map((c, i) => {
    const st = state === "done" || i < at ? "passed" : i === at ? ST[state] : "unused";
    return `<span class="mcp s-${st}" title="${esc(`${c.label}: ${st === "unused" ? "not reached" : st}`)}">${esc(c.label)}${st !== "unused" ? `<i>${icon(MK[st])}</i>` : ""}</span>`;
  }).join("");
  return `<div class="mcps">${boxes}</div><div class="step-label">${esc(label)}</div>`;
}

let stopDetail = null;
function setBatchParam(id) {
  const u = new URL(location.href);
  if (id) u.searchParams.set("batch", id); else u.searchParams.delete("batch");
  history.replaceState(null, "", u);
}
function toggleUpload(id) {
  if (openId === id) { openId = null; if (stopDetail) stopDetail(); stopDetail = null; setBatchParam(null); renderUploads(); return; }
  openUpload(id);
}
function openUpload(id, { scroll = false } = {}) {
  if (stopDetail) stopDetail();
  openId = id;
  setBatchParam(id);
  if (!uploads.some(b => b.batch_id === id)) loadUploads().catch(e => toast(e.message, true));
  else renderUploads();
  const refresh = async () => {
    const b = await api.get(`/api/v1/intake/batches/${id}`);
    if (openId !== id) return;
    detailHtml.set(id, detailView(b));
    const inner = $("up-inner");
    if (inner) { inner.innerHTML = detailHtml.get(id); bindDetail(); }
    if (b.records.every(r => FINAL.has(r.processing_status)) && stopDetail) { stopDetail(); stopDetail = null; loadUploads().catch(() => {}); }
  };
  refresh().then(() => {
    if (scroll) document.querySelector("tr.up-row.open")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }).catch(e => toast(e.message, true));
  stopDetail = every(refresh);
}
function detailView(b) {
  const rows = b.records.map(r => `<tr class="clickable" data-id="${r.record_id}">
      <td>${typeCell(r.record_type, r.source_filename)}</td>
      <td>${stepper(r)}</td>
      <td>${badge(r.processing_status)}</td>
      <td class="remarks"><div>${esc(r.processing_remarks || "")}</div></td></tr>`);
  const copyRows = (b.copies || []).map(c => `<tr class="clickable" data-id="${c.duplicate_of}"><td>${typeCell(c.record_type || "UNKNOWN", c.filename)}</td>
      <td class="muted small">Not processed again</td><td>${badge("DUPLICATE", "Exact copy")}</td>
      <td class="remarks"><div>Identical to an earlier submission on this channel${c.original_status ? ` (the original was ${esc(words(c.original_status).toLowerCase())})` : ""}. Click to open the original.</div></td></tr>`);
  const pct = b.total ? Math.round((b.finished / b.total) * 100) : 100;
  return `<div class="up-head"><span class="small muted">${b.finished} of ${b.total} finished</span>
      <div class="progress"><div style="width:${pct}%"></div></div>
      <span class="small muted">Click a document for its full timeline.</span></div>
    <table class="inner"><thead><tr><th>Document</th><th>Pipeline</th><th>Outcome</th><th>Remarks</th></tr></thead>
    <tbody>${rows.concat(copyRows).join("") || `<tr><td colspan="4">${emptyState("inbox", "No documents in this upload")}</td></tr>`}</tbody></table>`;
}
function bindDetail() {
  document.querySelectorAll("#up-inner tr[data-id]").forEach(tr => tr.addEventListener("click", e => { e.stopPropagation(); openRecord(tr.dataset.id); }));
}

loadTemplates();
refreshSubmit();
const deepBatch = new URLSearchParams(location.search).get("batch");
loadUploads().then(() => { if (deepBatch) openUpload(deepBatch, { scroll: true }); }).catch(e => toast(e.message, true));
every(loadUploads, 5000);
