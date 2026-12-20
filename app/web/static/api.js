// API client + shared UI helpers. All business logic lives in the API; this file only formats.

export const FINAL = new Set(["PROCESSED", "IRRELEVANT", "REJECTED", "FAILED", "REVIEW_REQUIRED"]);
export const POLL_MS = 3000;

// ---------- HTTP ----------
async function handle(res) {
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!res.ok) {
    const detail = data && data.detail;
    const msg = Array.isArray(detail) ? detail.map(d => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ") : (detail || res.statusText);
    throw new Error(msg);
  }
  return data;
}

export const api = {
  get: (url) => fetch(url).then(handle),
  text: (url) => fetch(url).then(r => { if (!r.ok) throw new Error(r.statusText); return r.text(); }),
  post: (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(handle),
  postRaw: (url, text, filename) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-Filename": filename }, body: text }).then(handle),
  postFiles: (url, files) => {
    const form = new FormData();
    files.forEach(f => form.append("files", f, f.name));
    return fetch(url, { method: "POST", body: form }).then(handle);
  },
};

// ---------- text ----------
export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
export const words = (v) => String(v ?? "").replaceAll("_", " ").toLowerCase().replace(/^./, c => c.toUpperCase());
export const icon = (name, cls = "") => `<svg class="i ${cls}"><use href="#i-${name}"/></svg>`;

// ---------- status vocabulary ----------
const TONE = {
  PROCESSED: "good", PASSED: "good", ACCEPTED: "good", ACKNOWLEDGED: "good", APPROVED: "good",
  REVIEW_REQUIRED: "warn", OPEN: "warn", MEDIUM: "warn", PENDING_REVIEW: "warn",
  REJECTED: "bad", FAILED: "bad", HIGH: "bad", PROMPT_INJECTION_ATTEMPT: "bad",
  PROCESSING: "info", LOW: "info", INTERNAL: "neutral", EXTERNAL: "violet",
};
const LABEL = {
  REVIEW_REQUIRED: "Needs review", PENDING: "Queued", PROCESSING: "Processing", PROCESSED: "Processed",
  INTERNAL: "ERP", EXTERNAL: "External", PASSED: "Passed", FAILED: "Failed", REJECTED: "Rejected",
  IRRELEVANT: "Irrelevant", DUPLICATE: "Duplicate", NONE: "None",
};
export function badge(value, label, opts = {}) {
  if (!value) return "";
  const tone = opts.tone || TONE[value] || "neutral";
  const spin = value === "PROCESSING";
  return `<span class="badge ${tone}${spin ? " has-spin" : ""}${opts.nodot ? " nodot" : ""}">${spin ? '<span class="spin"></span>' : ""}${esc(label ?? LABEL[value] ?? words(value))}</span>`;
}
export function risk(level) {
  if (!level || level === "NONE") return '<span class="risk"><i></i>None</span>';
  return `<span class="risk ${esc(level)}"><i></i>${esc(words(level))}</span>`;
}
export function signalChips(codes, severity) {
  return (codes || []).map(c => `<span class="chip sig ${esc(severity || "")}">${esc(words(c))}</span>`).join("");
}

const TYPE = {
  INVOICE: ["invoice", "Invoice"], EMAIL: ["mail", "Email"], PO: ["file", "Purchase order"], GR: ["truck", "Goods receipt"],
  SUPPLIER: ["building", "Supplier"], SUPPLIER_CONTACT: ["user", "Supplier contact"], USER: ["user", "User"],
  ITEM: ["box", "Item"], UOM_CONVERSION: ["rule", "Unit conversion"], MATCHING_RULE: ["rule", "Matching rule"],
  CONTRACT: ["contract", "Contract"], CONTRACT_AMENDMENT: ["contract", "Contract amendment"], UNKNOWN: ["help", "Unclassified"],
};
export const typeLabel = (t) => (TYPE[t] || [null, words(t)])[1];
export function typeCell(t, sub) {
  const [ic, label] = TYPE[t] || ["file", words(t)];
  return `<span class="type"><span class="ico ${esc(t)}">${icon(ic)}</span><span>${esc(label)}${sub ? `<small title="${esc(sub)}">${esc(sub)}</small>` : ""}</span></span>`;
}

export const REASON = {
  GUARDRAIL_UNCERTAIN: "Guardrail unsure", POSSIBLE_DUPLICATE: "Possible duplicate", MASTER_DATA_CHANGE: "Master data change",
  EXTERNAL_MASTER_DATA: "Master data from outside", EXTRACTION_INCOMPLETE: "Incomplete extraction",
};

// ---------- time & numbers ----------
export function fmtTime(iso, withSeconds = true) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, { month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", ...(withSeconds ? { second: "2-digit" } : {}) });
}
export function relTime(iso) {
  if (!iso) return "";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 10) return "just now";
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return fmtTime(iso, false);
}
export const timeCell = (iso) => `<span title="${esc(fmtTime(iso))}">${esc(relTime(iso))}</span>`;
export const num = (n) => Number(n || 0).toLocaleString();
export function usd(n) {
  const v = Number(n || 0);
  if (v === 0) return "$0.00";
  return v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;
}
export function duration(sec) {
  if (sec == null) return "—";
  if (sec < 1) return `${Math.round(sec * 1000)} ms`;
  if (sec < 60) return `${sec.toFixed(1)} s`;
  return `${Math.round(sec / 60)} min`;
}

// ---------- toasts ----------
export function toast(message, isError = false) {
  const box = document.getElementById("toasts");
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " error" : "");
  el.innerHTML = `${icon(isError ? "alert" : "check")}<div>${esc(message)}</div>`;
  box.appendChild(el);
  setTimeout(() => el.remove(), isError ? 6000 : 3500);
}

// ---------- reviewer name (sessionStorage; recorded on every human action) ----------
const KEY = "orvane.reviewer";
const listeners = new Set();
export const reviewer = {
  get: () => sessionStorage.getItem(KEY) || "",
  set(name) { sessionStorage.setItem(KEY, name.trim()); listeners.forEach(f => f(name.trim())); },
  onChange: (f) => listeners.add(f),
  /** Ask in a dialog when no name is set yet. Resolves to the name or "" if cancelled. */
  ask() {
    const dlg = document.getElementById("name-dialog");
    const input = document.getElementById("name-input");
    input.value = this.get();
    return new Promise(resolve => {
      dlg.onclose = () => {
        if (dlg.returnValue === "ok" && input.value.trim()) { this.set(input.value); resolve(input.value.trim()); }
        else resolve("");
      };
      dlg.showModal();
      input.focus();
    });
  },
  async require() { return this.get() || await this.ask(); },
};

// ---------- live indicator ----------
let liveState = "ok";
export function setLive(state, text) {
  const el = document.getElementById("live");
  if (!el) return;
  liveState = state;
  el.classList.toggle("paused", state === "paused");
  el.classList.toggle("error", state === "error");
  document.getElementById("live-text").textContent = text || { ok: "Live", paused: "Paused", error: "Offline" }[state];
}

/** Poll every `ms`; skip while the tab is hidden. Feeds the live indicator. Returns a stop function. */
export function every(fn, ms = POLL_MS) {
  let stopped = false;
  let timer = null;
  const tick = async () => {
    if (stopped) return;
    if (!document.hidden) {
      try { await fn(); if (liveState === "error") setLive("ok"); }
      catch (e) { console.warn(e); setLive("error"); }
    }
    timer = setTimeout(tick, ms);
  };
  timer = setTimeout(tick, ms);
  return () => { stopped = true; clearTimeout(timer); };
}

export function copyButton(text) {
  return `<button class="copy" data-copy="${esc(text)}" title="Copy">${icon("copy")}</button>`;
}
document.addEventListener("click", e => {
  const b = e.target.closest("[data-copy]");
  if (!b) return;
  navigator.clipboard?.writeText(b.dataset.copy).then(() => toast("Copied"));
});

export function emptyState(ic, title, text = "") {
  return `<div class="empty"><div class="ico">${icon(ic, "lg")}</div><b>${esc(title)}</b>${esc(text)}</div>`;
}
export function skeletonRows(rows, cols) {
  return Array.from({ length: rows }, () => `<tr>${Array.from({ length: cols }, (_, i) =>
    `<td><span class="sk" style="width:${40 + ((i * 37) % 50)}%"></span></td>`).join("")}</tr>`).join("");
}
