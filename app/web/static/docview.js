// Documents shown as documents: an invoice looks like an invoice, an email like an email, master data as a
// labelled card. The exact JSON is always one click away ("JSON"); for external documents that a model read,
// "As Orvane read it" shows the normalised document next to what was received.
import { esc, icon, typeLabel, words } from "/static/api.js";
import { jsonView } from "/static/ui.js";

const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const blank = (v) => v === null || v === undefined || v === "";

/** Escape, then mark the text the guardrail quoted as suspicious. */
function t(v, hl) {
  if (blank(v)) return '<span class="muted">—</span>';
  let out = esc(String(v));
  for (const h of hl || []) {
    const needle = esc(String(h));
    if (needle.length >= 3) out = out.split(needle).join(`<mark>${needle}</mark>`);
  }
  return out;
}

function money(v, cur = "INR") {
  if (blank(v)) return '<span class="muted">—</span>';
  const n = Number(v);
  if (!Number.isFinite(n)) return esc(String(v));
  const s = n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return esc(cur === "INR" || !cur ? `₹${s}` : `${cur} ${s}`);
}
const qty = (v) => blank(v) ? '<span class="muted">—</span>' : esc(Number(v).toLocaleString("en-IN", { maximumFractionDigits: 6 }));
const pct = (v) => blank(v) ? "—" : `${Number(v)}%`;
function date(v) {
  if (blank(v)) return '<span class="muted">—</span>';
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return esc(String(v));
  const hasTime = String(v).length > 10;
  return esc(d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })
    + (hasTime ? ` ${d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}` : ""));
}
const yes = (v) => v === true ? "Yes" : v === false ? "No" : "—";

/** A row of label/value pairs. `pairs`: [[label, html, {wide, flag}]] — values are already HTML. */
function fields(pairs) {
  const shown = pairs.filter(p => p && p[1] !== undefined);
  return `<dl class="dv-fields">${shown.map(([k, v, o = {}]) =>
    `<div class="${o.wide ? "wide" : ""} ${o.flag ? "flag" : ""}"><dt>${esc(k)}${o.flag ? ` <span class="dv-flag" title="${esc(o.flag)}">${icon("lock")}</span>` : ""}</dt><dd>${v}</dd></div>`).join("")}</dl>`;
}

function table(cols, rows) {
  return `<table class="dv-table"><thead><tr>${cols.map(c => `<th class="${c.num ? "num" : ""}">${esc(c.label)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(r => `<tr>${cols.map(c => `<td class="${c.num ? "num" : ""}">${c.get(r)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

function head(kind, ic, title, sub, right = "") {
  return `<div class="dv-head"><div class="dv-kind">${icon(ic)}${esc(kind)}</div>
    <div class="dv-title">${title}</div>${sub ? `<div class="dv-sub">${sub}</div>` : ""}${right ? `<div class="dv-right">${right}</div>` : ""}</div>`;
}

// ---------- one renderer per document type ----------

function invoice(d, hl) {
  const cur = d.currency || "INR";
  const lines = Array.isArray(d.lines) ? d.lines : [];
  const totals = [["Subtotal", d.subtotal], ["Freight", d.freight_amount], ["Tax", d.tax_amount]]
    .filter(([, v]) => !blank(v) && !(Number(v) === 0 && v !== d.subtotal));
  return `<div class="dv-doc dv-invoice">
    ${head("Invoice", "invoice", t(d.invoice_number, hl), `from <b>${t(d.supplier_name, hl)}</b>${d.supplier_code ? ` · ${t(d.supplier_code, hl)}` : ""}`,
      `<div class="dv-big">${money(d.total_amount, cur)}</div><div class="muted small">total</div>`)}
    ${fields([
      ["Invoice date", date(d.invoice_date)], ["PO number", d.po_number ? `<b class="mono">${t(d.po_number, hl)}</b>` : '<span class="dv-miss">not given</span>'],
      ["Payment terms", blank(d.payment_terms_days) ? "—" : `${esc(d.payment_terms_days)} days`], ["Currency", t(cur, hl)],
      d.original_invoice_number ? ["Corrects invoice", `<span class="mono">${t(d.original_invoice_number, hl)}</span>`] : null,
    ])}
    ${lines.length ? table([
      { label: "#", get: l => esc(l.line_number ?? "") },
      { label: "Item", get: l => `${l.sku ? `<span class="mono">${t(l.sku, hl)}</span> ` : ""}${t(l.description || (l.sku ? "" : null), hl)}${l.po_line_number ? `<div class="muted small">PO line ${esc(l.po_line_number)}</div>` : ""}` },
      { label: "Qty", num: true, get: l => `${qty(l.quantity)} ${t(l.uom, hl)}` },
      { label: "Unit price", num: true, get: l => money(l.unit_price, cur) },
      { label: "Tax", num: true, get: l => esc(pct(l.tax_rate)) },
      { label: "Amount", num: true, get: l => money(l.line_amount, cur) },
    ], lines) : '<div class="dv-miss">No line items</div>'}
    <div class="dv-totals">${totals.map(([k, v]) => `<div><span>${k}</span><span>${money(v, cur)}</span></div>`).join("")}
      <div class="grand"><span>Total</span><span>${money(d.total_amount, cur)}</span></div></div>
    <div class="dv-foot"><h5>Payment and contact details on the invoice</h5>${fields([
      ["Tax ID (GSTIN)", t(d.supplier_tax_id, hl)], ["Bank account", `<span class="mono">${t(d.bank_account, hl)}</span>`],
      ["IFSC", `<span class="mono">${t(d.ifsc_code, hl)}</span>`], ["Contact email", t(d.contact_email, hl)],
    ])}<div class="muted small">Compared with the supplier master by code: a mismatch raises a risk signal. Only the supplier master team can change bank details.</div></div>
  </div>`;
}

function po(d, hl) {
  const cur = d.currency || "INR";
  return `<div class="dv-doc">
    ${head("Purchase order", "file", `<span class="mono">${t(d.po_number, hl)}</span>`, `to supplier <b>${t(d.supplier_code, hl)}</b>`,
      `<div class="dv-big">${money(d.total_amount, cur)}</div><div class="muted small">total</div>`)}
    ${fields([["Order date", date(d.order_date)], ["Buyer", t(d.buyer_email, hl)], ["Payment terms", blank(d.payment_terms_days) ? "—" : `${esc(d.payment_terms_days)} days`],
      ["Freight on the PO", money(d.freight_amount || 0, cur)], ["Status", esc(words(d.status || "OPEN"))]])}
    ${table([
      { label: "#", get: l => esc(l.line_number ?? "") },
      { label: "SKU", get: l => `<span class="mono">${t(l.sku, hl)}</span>${l.contract_number ? `<div class="muted small">contract ${t(l.contract_number, hl)}</div>` : ""}` },
      { label: "Qty", num: true, get: l => `${qty(l.quantity)} ${t(l.uom, hl)}` },
      { label: "Unit price", num: true, get: l => money(l.unit_price, cur) },
      { label: "Tax", num: true, get: l => esc(pct(l.tax_rate)) },
      { label: "Amount", num: true, get: l => money(l.line_amount, cur) },
    ], d.lines || [])}
  </div>`;
}

function gr(d, hl) {
  return `<div class="dv-doc">
    ${head("Goods receipt", "truck", `<span class="mono">${t(d.gr_number, hl)}</span>`, `against PO <b class="mono">${t(d.po_number, hl)}</b>`)}
    ${fields([["Received on", date(d.receipt_date)], ["Status", esc(words(d.status || "POSTED"))]])}
    ${table([
      { label: "PO line", get: l => esc(l.po_line_number ?? "") },
      { label: "Received", num: true, get: l => `${qty(l.received_quantity)} ${t(l.uom, hl)}` },
      { label: "Rejected", num: true, get: l => qty(l.rejected_quantity || 0) },
      { label: "Returned", num: true, get: l => qty(l.returned_quantity || 0) },
      { label: "Accepted", num: true, get: l => `<b>${qty(Number(l.received_quantity || 0) - Number(l.rejected_quantity || 0) - Number(l.returned_quantity || 0))}</b>` },
    ], d.lines || [])}
  </div>`;
}

function email(d, hl) {
  return `<div class="dv-doc dv-email">
    <div class="dv-mailhead">
      <div class="dv-subject">${t(d.subject || "(no subject)", hl)}</div>
      ${fields([["From", t(d.from ?? d.sender, hl)], ["To", t(d.to ?? d.recipient, hl)], ["Received", date(d.received_at)],
        d.thread_id ? ["Thread", `<span class="mono small">${t(d.thread_id, hl)}</span>`] : null])}
    </div>
    <div class="dv-body">${t(d.body, hl)}</div>
  </div>`;
}

function card(kind, ic, title, sub, pairs, note = "") {
  return `<div class="dv-doc">${head(kind, ic, title, sub)}${fields(pairs)}${note ? `<div class="muted small" style="margin-top:8px">${note}</div>` : ""}</div>`;
}

const SENSITIVE = "Sensitive: a change needs a person's approval (the supplier master team, after calling a contact on file).";

const RENDER = {
  INVOICE: invoice, PO: po, GR: gr, EMAIL: email,
  SUPPLIER: (d, hl) => card("Supplier", "building", t(d.supplier_name, hl), `<span class="mono">${t(d.supplier_code, hl)}</span>`, [
    ["Tax ID (GSTIN)", `<span class="mono">${t(d.tax_id, hl)}</span>`, { flag: SENSITIVE }],
    ["Bank account", `<span class="mono">${t(d.bank_account, hl)}</span>`, { flag: SENSITIVE }],
    ["IFSC", `<span class="mono">${t(d.ifsc_code, hl)}</span>`, { flag: SENSITIVE }],
    ["Beneficiary name", t(d.beneficiary_name, hl), { flag: SENSITIVE }],
    ["Payment terms", blank(d.payment_terms_days) ? "—" : `${esc(d.payment_terms_days)} days`], ["Status", esc(words(d.status || "ACTIVE"))]],
    `${icon("lock")} marks fields only the supplier master team may change.`),
  SUPPLIER_CONTACT: (d, hl) => card("Supplier contact", "user", t(d.contact_name, hl), `for supplier <b>${t(d.supplier_code, hl)}</b>`, [
    ["Email", t(d.email, hl)], ["Phone", t(d.phone, hl), { flag: "Used for bank-change callbacks: a change needs approval." }],
    ["Verified", esc(yes(d.is_verified)), { flag: "Only verified contacts may confirm bank changes." }], ["Active", esc(yes(d.is_active ?? true))]]),
  ITEM: (d, hl) => card("Item", "box", t(d.item_name, hl), `<span class="mono">${t(d.sku, hl)}</span>`, [
    ["Base unit", t(d.base_uom, hl)], ["Description", t(d.description, hl), { wide: true }]]),
  UOM_CONVERSION: (d, hl) => card("Unit conversion", "rule", `1 ${t(d.from_uom, hl)} = ${qty(d.conversion_factor)} ${t(d.to_uom, hl)}`,
    `for item <span class="mono">${t(d.sku, hl)}</span>`, []),
  MATCHING_RULE: (d, hl) => card("Matching rule", "rule", `<span class="mono">${t(d.rule_code, hl)}</span>`, t(d.rule_description, hl), [
    ...Object.entries(d.rule_parameters || {}).map(([k, v]) => [words(k), t(typeof v === "object" ? JSON.stringify(v) : v, hl)]),
    ["Effective from", date(d.effective_from)], ["Active", esc(yes(d.is_active ?? true))]]),
  USER: (d, hl) => card("User", "user", t(d.name, hl), t(d.email, hl), [["Role", esc(words(d.role))], ["Active", esc(yes(d.is_active ?? true))]]),
  CONTRACT: (d, hl) => `<div class="dv-doc">${head("Contract", "contract", `<span class="mono">${t(d.contract_number, hl)}</span>`, `with supplier <b>${t(d.supplier_code, hl)}</b>`)}
    ${fields([["Effective", `${date(d.effective_from)} → ${d.effective_to ? date(d.effective_to) : "open-ended"}`], ["Currency", t(d.currency || "INR", hl)],
      ["Payment terms", blank(d.payment_terms_days) ? "—" : `${esc(d.payment_terms_days)} days`], ["Status", esc(words(d.status || "ACTIVE"))]])}
    ${table([
      { label: "SKU", get: l => `<span class="mono">${t(l.sku, hl)}</span>` },
      { label: "Agreed price", num: true, get: l => `${money(l.agreed_unit_price, d.currency)} / ${t(l.uom, hl)}` },
      { label: "Min. order", num: true, get: l => qty(l.minimum_order_quantity) },
      { label: "Multiple", num: true, get: l => qty(l.order_multiple) },
    ], d.lines || [])}
    ${d.terms_and_conditions ? `<div class="dv-foot"><h5>Terms and conditions</h5><div class="dv-body">${t(d.terms_and_conditions, hl)}</div></div>` : ""}</div>`,
  CONTRACT_AMENDMENT: (d, hl) => card("Contract amendment", "contract", `<span class="mono">${t(d.contract_number, hl)}</span> · <span class="mono">${t(d.sku, hl)}</span>`,
    `new price <b>${money(d.revised_unit_price)}</b>`, [
      ["Effective", `${date(d.effective_from)} → ${d.effective_to ? date(d.effective_to) : "open-ended"}`],
      ["Approved by", t(d.approved_by_email, hl)], ["Approved at", date(d.approved_at)], ["Status", esc(words(d.status || "APPROVED"))],
      ["Reason", t(d.reason, hl), { wide: true }]]),
};

/** Any object, readably: labelled values, lists as short tables. Used when the shape is not a known document. */
export function readable(v, hl = [], depth = 0) {
  if (blank(v)) return '<span class="muted">—</span>';
  if (Array.isArray(v)) {
    if (!v.length) return '<span class="muted">none</span>';
    if (v.every(x => !isObj(x) && !Array.isArray(x))) return v.map(x => t(x, hl)).join(", ");
    if (v.every(isObj) && depth < 3) {
      const keys = [...new Set(v.flatMap(Object.keys))].slice(0, 7);
      return table(keys.map(k => ({ label: words(k), get: r => readable(r[k], hl, depth + 1) })), v);
    }
    return v.map(x => readable(x, hl, depth + 1)).join("<br>");
  }
  if (isObj(v)) {
    const entries = Object.entries(v);
    if (!entries.length) return '<span class="muted">—</span>';
    if (depth > 3) return `<span class="mono small">${esc(JSON.stringify(v))}</span>`;
    return fields(entries.map(([k, x]) => [words(k), readable(x, hl, depth + 1), { wide: isObj(x) || Array.isArray(x) || String(x ?? "").length > 60 }]));
  }
  if (typeof v === "boolean") return yes(v);
  return t(v, hl);
}

function looksLike(type, d) {
  if (!isObj(d)) return false;
  const need = { INVOICE: ["invoice_number", "lines"], PO: ["po_number", "lines"], GR: ["gr_number", "lines"], EMAIL: ["body"],
    SUPPLIER: ["supplier_code"], SUPPLIER_CONTACT: ["email"], ITEM: ["sku"], UOM_CONVERSION: ["from_uom"],
    MATCHING_RULE: ["rule_code"], USER: ["email"], CONTRACT: ["contract_number", "lines"], CONTRACT_AMENDMENT: ["contract_number"] }[type];
  return !!need && need.every(k => k in d);
}

function render(type, d, hl) {
  if (RENDER[type] && looksLike(type, d)) {
    try { return RENDER[type](d, hl); } catch { /* fall through to the generic view */ }
  }
  if (isObj(d)) return `<div class="dv-doc">${head(type ? typeLabel(type) : "Document", "file", t(d.document_type ? words(d.document_type) : type ? typeLabel(type) : "Document", hl), "")}${readable(d, hl)}</div>`;
  return null;
}

/**
 * The document, readably. `raw`: payload as received. `type`: record type. `readAs`: the normalised
 * document the pipeline produced (external documents). `highlights`: text to mark.
 */
export function documentView(raw, { type, readAs = null, highlights = [], note = "", stored = null } = {}) {
  const hl = (highlights || []).filter(Boolean);
  const kind = type && type !== "UNKNOWN" ? type : isObj(raw) ? raw.document_type : null;
  const asReceived = render(kind, raw, hl);
  const sameAsRead = readAs && JSON.stringify(readAs) === JSON.stringify(raw);
  const asRead = readAs && !sameAsRead ? render(kind || readAs.document_type, readAs, hl) : null;
  const tabs = [
    stored ? ["stored", "Orvane's record"] : null,
    asReceived ? ["doc", "As received"] : null,
    asRead ? ["read", "As Orvane read it"] : null,
    ["json", "JSON"],
  ].filter(Boolean);
  const first = tabs[0][0];
  return `<div class="docv" data-mode="${first}">
    <div class="docv-bar"><div class="seg">${tabs.map(([k, l]) => `<button type="button" data-docmode="${k}" class="${k === first ? "active" : ""}">${esc(l)}</button>`).join("")}</div>
      ${note ? `<span class="muted small">${note}</span>` : ""}
      ${hl.length ? `<span class="docv-hl">${icon("alert")}Text the guardrail quoted as suspicious is highlighted</span>` : ""}</div>
    ${stored ? `<div class="docv-pane" data-pane="stored">${stored}</div>` : ""}
    ${asReceived ? `<div class="docv-pane" data-pane="doc" ${first === "doc" ? "" : "hidden"}>${asReceived}</div>` : ""}
    ${asRead ? `<div class="docv-pane" data-pane="read" hidden><div class="callout info" style="margin-bottom:10px">${icon("sparkle")}<div>The document did not fit Orvane's format, so a model mapped it. Code then checked that every amount and ID here appears in what was received.</div></div>${asRead}</div>` : ""}
    <div class="docv-pane" data-pane="json" ${first === "json" ? "" : "hidden"}><div class="muted small" style="margin-bottom:6px">Exactly as received.</div>${jsonView(raw, hl)}</div>
  </div>`;
}

/**
 * The invoice as Orvane stored it (from the invoice case): what matching and approval work from.
 * Payment details are compared with the supplier master by the match checks.
 */
export function storedInvoice(c) {
  const inv = c.invoice || {}, cur = inv.currency || "INR";
  const ck = Object.fromEntries(((c.match || {}).checks || []).map(x => [x.code, x]));
  const vs = (code) => { const x = ck[code]; return x ? ` <span class="${x.passed ? "t-good" : "t-bad"}" title="${esc(x.message)}">${icon(x.passed ? "check" : "x")}${x.passed ? "" : " differs from the master"}</span>` : ""; };
  const lines = c.lines || [];
  const totals = [["Subtotal", inv.subtotal], ["Freight", inv.freight_amount], ["Tax", inv.tax_amount]].filter(([k, v]) => k === "Subtotal" || Number(v));
  return `<div class="dv-doc dv-invoice">
    ${head("Invoice", "invoice", esc(inv.invoice_number), `from <b>${esc(inv.supplier_name || inv.reported_supplier_name || "—")}</b>${inv.supplier_code ? ` · ${esc(inv.supplier_code)}` : ""}${vs("SUPPLIER_KNOWN")}`,
      `<div class="dv-big">${money(inv.total_amount, cur)}</div><div class="muted small">total</div>`)}
    ${fields([
      ["Invoice date", date(inv.invoice_date)],
      ["PO", inv.po_number ? `<b class="mono">${esc(inv.po_number)}</b>${inv.po_id ? "" : ' <span class="dv-miss">not in the ERP</span>'}` : '<span class="dv-miss">none</span>'],
      ["Payment terms", blank(inv.payment_terms_days) ? "—" : `${esc(inv.payment_terms_days)} days${vs("PAYMENT_TERMS_MATCH_PO")}`],
      ["Currency", `${esc(cur)}${vs("CURRENCY_MATCHES_PO")}`],
      ["Status", esc(words(inv.status))],
    ])}
    ${lines.length ? table([
      { label: "#", get: l => esc(l.line_number) },
      { label: "Item", get: l => `${l.reported_sku ? `<span class="mono">${esc(l.reported_sku)}</span> ` : ""}${esc(l.reported_description || "")}${l.reported_po_line_number ? `<div class="muted small">PO line ${esc(l.reported_po_line_number)}</div>` : ""}` },
      { label: "Qty", num: true, get: l => `${qty(l.quantity)} ${esc(l.uom)}` },
      { label: "Unit price", num: true, get: l => money(l.unit_price, cur) },
      { label: "Tax", num: true, get: l => esc(pct(l.tax_rate)) },
      { label: "Amount", num: true, get: l => money(l.line_amount, cur) },
    ], lines) : '<div class="dv-miss">No line items</div>'}
    <div class="dv-totals">${totals.map(([k, v]) => `<div><span>${k}</span><span>${money(v, cur)}</span></div>`).join("")}
      <div class="grand"><span>Total</span><span>${money(inv.total_amount, cur)}</span></div></div>
    <div class="dv-foot"><h5>Payment details, compared with the supplier master</h5>${fields([
      ["Tax ID (GSTIN)", `<span class="mono">${t(inv.reported_tax_id)}</span>${vs("TAX_ID_MATCHES_MASTER")}`],
      ["Bank account", `<span class="mono">${t(inv.reported_bank_account)}</span>${vs("BANK_MATCHES_MASTER")}`],
      ["IFSC", `<span class="mono">${t(inv.reported_ifsc_code)}</span>`], ["Contact email", t(inv.reported_contact_email)],
    ])}</div>
  </div>`;
}

/** The normalised document, only when a model mapped it (otherwise it is the document as received). */
export function readAsOf(rec) {
  const c = rec?.classification_details || {};
  return String(c.method || "").includes("LLM_EXTRACTION") ? c.document || null : null;
}

/** Wire the As received / As read / JSON switches inside `root`. */
export function wireDocs(root) {
  root.querySelectorAll(".docv").forEach(dv => dv.querySelectorAll("button[data-docmode]").forEach(b => b.addEventListener("click", () => {
    dv.dataset.mode = b.dataset.docmode;
    dv.querySelectorAll("button[data-docmode]").forEach(x => x.classList.toggle("active", x === b));
    dv.querySelectorAll(".docv-pane").forEach(p => (p.hidden = p.dataset.pane !== b.dataset.docmode));
  })));
}
