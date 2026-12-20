// Invoice case: what code checked, what the agent proposes, and the reviewer's actions.
// Used by the Review queue's "Invoices" section. Nothing changes money until a person approves.
import { api, badge, emptyState, esc, fmtTime, icon, relTime, reviewer, toast, usd, words } from "/static/api.js";
import { resultDialog } from "/static/ui.js";
import { openRecord } from "/static/panel.js";
import { pipelineMap, wirePipeline } from "/static/pipeline.js";

export const ACTION_LABEL = {
  APPROVE_FULL: "Approve in full", APPROVE_PARTIAL: "Short-pay", HOLD_FOR_RECEIPT: "Hold for goods receipt",
  REQUEST_CREDIT_NOTE: "Request a credit note", REJECT_DUPLICATE: "Reject as duplicate",
  ROUTE_SUPPLIER_MASTER: "Route to supplier master", ROUTE_BUYER: "Route to buyer", NEEDS_HUMAN: "Needs a person",
};
const BASIS = {
  FULL_INVOICE: "Full invoice", RECEIVED_QUANTITY: "Received quantity only", AGREED_PRICE: "At the agreed price",
  RECEIVED_QUANTITY_AT_AGREED_PRICE: "Received quantity at the agreed price",
};
const STATUS_LABEL = { AWAITING_APPROVAL: "Awaiting approval", ON_HOLD: "On hold", AWAITING_CORRECTION: "Awaiting correction",
                       APPROVED: "Approved", REJECTED: "Rejected", SUPERSEDED: "Superseded" };
const STATUS_TONE = { AWAITING_APPROVAL: "info", ON_HOLD: "warn", AWAITING_CORRECTION: "warn", APPROVED: "good",
                      REJECTED: "bad", SUPERSEDED: "neutral" };

export const inr = (v, cur = "INR") => v === null || v === undefined || v === "" ? "—"
  : `${cur === "INR" ? "₹" : cur + " "}${Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const qty = (v) => v === null || v === undefined ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 6 });

/** The badge that says where a case stands. */
export function caseBadge(c) {
  const p = c.processing_status;
  if (p === "PENDING" || p === "MATCHING") return badge("PROCESSING", "Matching");
  if (p === "AGENT_RUNNING") return badge("PROCESSING", "Agent working");
  const d = c.decision;
  if (d?.label === "THREE_WAY_MATCH") return badge("x", "3-way match", { tone: "good" });
  if (d?.label === "RECOMMENDED") return badge("x", "Agent recommends", { tone: "info" });
  if (d?.label === "NEEDS_PERSON") return badge("x", "Needs a person", { tone: "warn" });
  return badge("x", STATUS_LABEL[c.status] || words(c.status), { tone: STATUS_TONE[c.status] || "neutral" });
}

/** One line in the queue list. */
export function caseListItem(c, active, id = c.invoice_id) {
  const d = c.decision;
  const la = c.last_action && CLOSED.includes(c.status) ? `by ${c.last_action.by}` : "";
  const what = la || (d ? `${ACTION_LABEL[d.action] || words(d.action)}${d.amount ? ` · ${inr(d.amount, c.currency)}` : ""}`
    : (c.hold_reason || (c.processing_status === "WAITING" ? "Waiting for a document" : "")));
  return `<a class="qi ${active ? "active" : ""}" href="#" data-id="${esc(id)}">
    <div class="l1">${caseBadge(c)}<b>${esc(c.invoice_number)}</b><span class="when">${esc(relTime(c.updated_at))}</span></div>
    <div class="l2">${esc(c.supplier_code || "")} · ${esc(inr(c.total_amount, c.currency))}${what ? ` · ${esc(what)}` : c.failed_checks ? ` · <b>${c.failed_checks} failed check${c.failed_checks > 1 ? "s" : ""}</b>` : ""}</div></a>`;
}

// ---------- detail ----------
function proposalCallout(c) {
  const d = c.decision, inv = c.invoice, cur = inv.currency;
  if (!d) {
    const last = c.last_decision;
    const why = inv.hold_reason || (inv.processing_status === "WAITING" ? "Waiting for a document." : "No open proposal.");
    return `<div class="callout warn">${icon("clock")}<div><strong>${esc(STATUS_LABEL[inv.status] || words(inv.status))}</strong>${esc(why)}
      ${last ? `<div class="small muted" style="margin-top:4px">Last proposal: ${esc(ACTION_LABEL[last.action] || last.action)} (${esc(words(last.status))})</div>` : ""}</div></div>`;
  }
  const v = d.validation || {};
  const tone = d.label === "THREE_WAY_MATCH" ? "good" : d.label === "RECOMMENDED" ? "info" : "warn";
  const head = d.label === "THREE_WAY_MATCH" ? "3-way match: strong evidence for approval"
    : d.label === "RECOMMENDED" ? "The agent recommends, and code checks passed" : "Needs a person";
  const pc = d.proposed_changes || {};
  const effect = [];
  if (pc.invoice_status) effect.push(`invoice becomes <b>${esc(STATUS_LABEL[pc.invoice_status] || words(pc.invoice_status))}</b>`);
  if (pc.approved_amount) effect.push(`approved for payment: <b>${esc(inr(pc.approved_amount, cur))}</b>${d.amount_basis && d.amount_basis !== "FULL_INVOICE" ? ` (${esc(BASIS[d.amount_basis] || d.amount_basis)}; invoice total ${esc(inr(inv.total_amount, cur))})` : ""}`);
  (pc.allocations || []).forEach(a => effect.push(`line ${a.line_number}: ${esc(qty(a.base_quantity))} ${esc(a.base_uom)} counted as invoiced against goods receipts`));
  if (pc.supersedes_invoice) effect.push(`invoice ${esc(pc.supersedes_invoice)} is marked superseded`);
  if (pc.routed_to) effect.push(`routed to the ${esc(words(pc.routed_to).toLowerCase())}`);
  return `<div class="callout ${tone}">${icon(tone === "good" ? "check" : tone === "info" ? "agent" : "alert")}<div>
    <strong>${esc(head)}${d.action !== "NEEDS_HUMAN" ? ` · ${esc(ACTION_LABEL[d.action] || d.action)}` : ""}${d.amount ? ` · ${esc(inr(d.amount, cur))}` : ""}</strong>
    <div>${esc(d.reasoning || d.summary || "")}</div>
    ${v.failures?.length && d.decided_by === "AGENT" ? `<div class="refusals"><b>Code refused this proposal:</b><ul>${v.failures.map(f => `<li>${esc(f)}</li>`).join("")}</ul></div>` : ""}
    ${v.notes?.length ? `<ul class="notes">${v.notes.map(f => `<li>${esc(f)}</li>`).join("")}</ul>` : ""}
    ${d.questions?.length ? `<div class="small"><b>Questions for you:</b> ${d.questions.map(esc).join(" · ")}</div>` : ""}
    ${d.approvable && effect.length ? `<div class="effect"><b>If you approve:</b> ${effect.join("; ")}.</div>` : ""}
    ${!d.approvable ? `<div class="effect">${d.decided_by === "AGENT" ? "This proposal cannot be approved as it stands." : "There is nothing to approve yet."} Use the actions below: email, hold, route${c.agent_enabled ? ", or ask the agent again with a note" : ", or match again after a document arrives"}.</div>` : ""}
  </div></div>`;
}


// Risk signals on this invoice: medium/high ones block approval until a person settles them here.
function signalsSection(c) {
  const sigs = c.signals || [];
  if (!sigs.length) return "";
  const open = sigs.filter(g => g.status === "OPEN");
  const blocking = open.filter(g => g.severity !== "LOW").length;
  return `<div class="section"><h4>Risk signals (${open.length} open)</h4>
    ${blocking ? `<div class="callout bad" style="margin-bottom:10px">${icon("lock")}<div><strong>Blocking approval</strong>
      Medium and high signals must be acknowledged (checked, still safe to pay) or dismissed (not a concern) first. The invoice is then matched again automatically. Uses the note below.</div></div>` : ""}
    <table class="grid-table"><thead><tr><th>Signal</th><th>What was found</th><th>Status</th><th></th></tr></thead><tbody>
    ${sigs.map(g => `<tr><td>${badge(g.severity)} <b>${esc(words(g.signal_code))}</b></td><td>${esc(g.explanation)}</td>
      <td>${g.status === "OPEN" ? badge("OPEN", "Open") : `${esc(words(g.status))} by ${esc(g.reviewed_by || "")}`}</td>
      <td class="nowrap">${g.status === "OPEN" ? `<button class="btn secondary sm" data-sig="${esc(g.signal_id)}" data-sact="ACKNOWLEDGE">Acknowledge</button>
        <button class="btn ghost sm" data-sig="${esc(g.signal_id)}" data-sact="DISMISS">Dismiss</button>` : ""}</td></tr>`).join("")}
    </tbody></table></div>`;
}

// No PO, or one the ERP does not have: code's ranked candidates. A person links one (or types the number).
function poSection(c, s) {
  const pc = c.match?.po_candidates;
  if (!pc || c.invoice.po_id) return "";
  const cs = pc.candidates || [], cur = c.invoice.currency;
  const open = ["AWAITING_APPROVAL", "ON_HOLD", "AWAITING_CORRECTION"].includes(c.invoice.status);
  const head = pc.strength === "STRONG" ? ["good", "check", `Strong match: ${cs[0].po_number}`, "One PO fits clearly better than the rest. Check the line mapping, then link it."]
    : cs.length ? ["info", "search", `${cs.length} possible PO(s)`, "No single PO stands out. Compare the line mappings before linking one."]
    : ["warn", "alert", "No likely PO found", "Ask the supplier or the buyer for the PO number, then type it below."];
  const pct = (v) => `${Math.round(v * 100)}%`;
  const how = (l) => l.how === "SKU" ? "SKU" : l.how === "description" ? `description ${pct(l.similarity)}`
    : l.how === "numbers differ" ? `sizes differ (${(l.invoice_numbers || []).join(", ")} vs ${(l.item_numbers || []).join(", ")})` : "no match";
  const card = (k, i) => `<div class="po-cand ${i === 0 && pc.strength === "STRONG" ? "top" : ""}">
    <div class="po-cand-head"><div><b class="mono">${esc(k.po_number)}</b> <span class="muted small">${esc(k.supplier_code)} · ${esc(k.order_date)} · ${esc(inr(k.total_amount, k.currency))} · ${esc(words(k.status))}</span></div>
      <div class="po-score" title="Code's score, 0 to 100"><span style="width:${pct(k.score)}"></span><b>${Math.round(k.score * 100)}</b></div>
      ${open ? `<button class="btn secondary sm" data-link="${esc(k.po_number)}">${icon("link")}Link to this PO</button>` : ""}</div>
    <div class="small muted">${k.reasons.map(esc).join(" · ")}</div>
    <table class="grid-table po-lines"><thead><tr><th>Invoice line</th><th>PO line</th><th>Matched by</th><th>Price</th><th>Qty</th></tr></thead><tbody>
    ${k.lines.map(l => `<tr class="${l.score > 0 ? "" : "miss"}"><td>${l.invoice_line}. ${esc(l.invoice_text || "—")}</td>
      <td>${l.score > 0 ? `${l.po_line_number}. <span class="mono">${esc(l.sku)}</span> ${esc(l.item || "")}` : "—"}</td>
      <td class="nowrap">${esc(how(l))}</td>
      <td class="nowrap">${l.price_diff_pct === undefined ? (l.uom ? esc(l.uom) : "—") : `${l.price_diff_pct}% off`}</td>
      <td>${l.qty_fits === undefined ? "—" : l.qty_fits ? "within PO" : "above PO"}</td></tr>`).join("")}
    </tbody></table></div>`;
  return `<div class="section"><h4>Which PO is this? ${c.invoice.reported_po_number ? `(invoice says ${esc(c.invoice.reported_po_number)}, not in the ERP)` : "(no PO number on the invoice)"}</h4>
    <div class="callout ${head[0]}" style="margin-bottom:10px">${icon(head[1])}<div><strong>${esc(head[2])}</strong>${esc(head[3])}
      <div class="small muted" style="margin-top:4px">Code searched ${esc(pc.searched || "")}. Scores combine SKU or description similarity, units, price, quantity and dates; numbers in a description (sizes, grades) must agree. Linking re-runs the three-way match; nothing is paid without approval.</div></div></div>
    ${cs.map(card).join("")}
    ${open ? `<div class="row" style="gap:8px;margin-top:8px"><input type="text" id="po-manual" placeholder="Or type a PO number, e.g. PO-2026-0104" value="${esc(s.poManual || "")}" style="max-width:320px">
      <button class="btn secondary sm" data-link="#manual">${icon("link")}Link</button></div>` : ""}</div>`;
}

async function linkPO(po, c, s, el, done) {
  if (po === "#manual") po = (el.querySelector("#po-manual")?.value || "").trim();
  if (po.length < 3) { toast("Type a PO number first", true); return; }
  const note = (s.note || "").trim();
  if (note.length < 3) { toast("Write a note below first (why this PO): it goes into the audit log", true); el.querySelector("#note")?.focus(); return; }
  const name = await reviewer.require();
  if (!name) return;
  if (!confirm(`Link invoice ${c.invoice.invoice_number} to ${po}? The three-way match runs again against it.`)) return;
  try {
    await api.post(`/api/v1/invoice-cases/${c.invoice.invoice_id}/link-po`, { po_number: po, reviewer: name, note });
    s.note = ""; delete s.poManual;
    await done("link-po");
    await showResult({ icon: "link", title: `Linked to ${po}`, lines: [`Invoice ${esc(c.invoice.invoice_number)} is being matched again against this PO.`] },
      { name, recordId: c.record_id, onNext: () => done("next") });
  } catch (e) { toast(e.message, true); }
}

async function settleSignal(id, action, s, el, done) {
  const note = (s.note || "").trim();
  if (note.length < 3) { toast("Write a note below first (at least 3 characters): it goes into the audit log", true); el.querySelector("#note")?.focus(); return; }
  const name = await reviewer.require();
  if (!name) return;
  try {
    const r = await api.post(`/api/v1/risk-signals/${id}/review`, { action, reviewer: name, note });
    s.note = "";
    await done("signal");
    await showResult({ tone: action === "DISMISS" ? "info" : "good", title: `Signal ${action === "DISMISS" ? "dismissed" : "acknowledged"}`,
      lines: [r.invoice_rematched ? "The invoice is being matched again." : ""] }, { name, recordId: c.record_id });
  } catch (e) { toast(e.message, true); }
}

// ---------- match visuals ----------
const show = (v) => v === null || v === undefined ? "—"
  : typeof v === "object" ? (v.value !== undefined ? show(v.value) : Object.entries(v).map(([k, x]) => `${words(k)}: ${show(x)}`).join(" · "))
  : /^-?\d+(\.\d+)?$/.test(String(v)) ? qty(v) : String(v);
const stOf = (x) => x.passed ? "ok" : x.severity === "BLOCK" ? "bad" : "warn";
const MARK = { ok: "check", bad: "x", warn: "alert" };

// Check groups as tiles: a red tile has a failure and opens itself; amber is worth a look.
function checkTiles(c, s) {
  const checks = (c.match || {}).checks || [];
  if (!checks.length) return "";
  const groups = {};
  checks.forEach(x => (groups[x.group] ||= []).push(x));
  const st = (xs) => xs.some(x => stOf(x) === "bad") ? "bad" : xs.some(x => stOf(x) === "warn") ? "warn" : "ok";
  const names = Object.keys(groups);
  const open = s.ckGroup !== undefined ? s.ckGroup : names.find(g => st(groups[g]) === "bad") || null;
  const tiles = names.map(g => {
    const xs = groups[g], ok = xs.filter(x => x.passed).length;
    return `<button class="ck-tile ${st(xs)} ${g === open ? "on" : ""}" data-ckg="${esc(g)}">${icon(MARK[st(xs)])}<span>${esc(g)}</span><b>${ok}/${xs.length}</b></button>`;
  }).join("");
  const xs = open ? groups[open] || [] : [];
  const detail = xs.length ? `<ul class="ck-detail">${xs.sort((a, b) => ["bad", "warn", "ok"].indexOf(stOf(a)) - ["bad", "warn", "ok"].indexOf(stOf(b))).map(x => {
    const k = stOf(x);
    const ev = k !== "ok" && (x.expected !== null || x.actual !== null)
      ? `<div class="ck-ev"><span>Expected <b>${esc(show(x.expected))}</b></span><span>On the invoice <b>${esc(show(x.actual))}</b></span></div>` : "";
    return `<li class="${k}">${icon(MARK[k])}<div><span>${esc(x.message)}</span>${ev}</div></li>`;
  }).join("")}</ul>` : "";
  return `<div class="section"><div class="ck-tiles">${tiles}</div>${detail}</div>`;
}

// Lines: invoice vs PO vs received. A wrong cell is red; hover it for the difference. Click a row for its checks.
function linesTable(c, s) {
  const m = c.match || {}, lines = m.lines || [], cur = c.invoice.currency;
  if (!lines.length) return "";
  const raw = Object.fromEntries((c.lines || []).map(l => [l.line_number, l]));
  const checks = (m.checks || []).filter(x => x.line_number !== null && x.line_number !== undefined);
  return `<div class="section"><table class="grid-table lt"><thead>
      <tr class="grp"><th colspan="2"></th><th colspan="2" class="g-inv">Invoice</th><th class="g-po">PO / agreed</th><th colspan="2" class="g-gr">Received</th><th></th></tr>
      <tr><th>Line</th><th>Item</th><th class="num g-inv">Qty</th><th class="num g-inv">Price / unit</th><th class="num g-po">Price / unit</th>
        <th class="num g-gr">Not yet billed</th><th class="g-gr">Goods receipts</th><th></th></tr></thead><tbody>
    ${lines.map(l => {
      const r = raw[l.line_number] || {}, mine = checks.filter(x => x.line_number === l.line_number);
      const bad = mine.filter(x => stOf(x) === "bad");
      const short = l.qty_base !== null && Number(l.qty_base) > Number(l.available_base);
      const dp = l.invoice_price_base !== null && l.reference_price_base !== null ? Number(l.invoice_price_base) - Number(l.reference_price_base) : 0;
      const pct = dp && Number(l.reference_price_base) ? (dp / Number(l.reference_price_base) * 100).toFixed(2) : null;
      const qtyTip = short ? `Invoiced ${qty(l.qty_base)}, only ${qty(l.available_base)} received and not yet billed (${qty(Number(l.qty_base) - Number(l.available_base))} short)` : "";
      const priceTip = dp > 0 ? `${inr(dp, cur)} per ${l.base_uom || "unit"} above the agreed price (+${pct}%)` : "";
      const open = s.line === l.line_number;
      return `<tr class="lt-row ${open ? "on" : ""}" data-line="${esc(l.line_number)}">
        <td>${esc(l.line_number)}${l.po_line_number ? ` <span class="muted small">→ PO ${esc(l.po_line_number)}</span>` : ""}</td>
        <td><span class="mono small">${esc(l.sku || r.reported_sku || "—")}</span> ${esc(r.reported_description || "")}</td>
        <td class="num g-inv ${short ? "cell-bad" : ""}" ${qtyTip ? `title="${esc(qtyTip)}"` : ""}>${esc(qty(l.qty_base))} <span class="muted small">${esc(l.base_uom || "")}</span></td>
        <td class="num g-inv ${dp > 0 ? "cell-bad" : ""}" ${priceTip ? `title="${esc(priceTip)}"` : ""}>${esc(inr(l.invoice_price_base, cur))}</td>
        <td class="num g-po">${esc(inr(l.reference_price_base, cur))}${l.reference_source === "AMENDMENT" ? ` <span class="muted small" title="Price from a contract amendment">amd</span>` : ""}</td>
        <td class="num g-gr">${esc(qty(l.available_base))}${Number(l.allocated_elsewhere_base) ? ` <span class="muted small" title="Already billed on other invoices">(${esc(qty(l.allocated_elsewhere_base))} billed)</span>` : ""}</td>
        <td class="g-gr small">${esc((l.gr_numbers || []).join(", ") || "—")}</td>
        <td class="lt-st">${bad.length ? `<span class="t-bad" title="${esc(bad.map(x => x.message).join("\n"))}">${icon("x")} ${esc(words(bad[0].code))}</span>` : `<span class="t-good">${icon("check")}</span>`}</td></tr>
        ${open ? `<tr class="lt-sub"><td colspan="8"><ul class="ck-detail">${mine.map(x => `<li class="${stOf(x)}">${icon(MARK[stOf(x)])}<div><span>${esc(x.message)}</span></div></li>`).join("") || "<li>No line-level checks.</li>"}</ul></td></tr>` : ""}`;
    }).join("")}</tbody></table></div>`;
}

// Amounts: what was billed, what is payable (received × agreed), and why they differ.
function amounts(c) {
  const m = c.match || {}, p = m.payable || {}, pr = m.price || {}, f = m.freight || {}, inv = c.invoice, cur = inv.currency;
  if (!m.payable) return "";
  const ck = Object.fromEntries((m.checks || []).filter(x => x.group === "Arithmetic" && !x.line_number).map(x => [x.code, x]));
  const total = Number(inv.total_amount), pay = Number(p.RECEIVED_QUANTITY_AT_AGREED_PRICE ?? m.max_payable ?? 0), diff = total - pay;
  const over = Number(pr.overcharge || 0), allowed = Number(pr.allowed || 0);
  const fill = allowed ? Math.min(100, (over / allowed) * 100) : over ? 100 : 0;
  const mark = (k) => ck[k] ? `<span class="${ck[k].passed ? "t-good" : "t-bad"}" title="${esc(ck[k].message)}">${icon(ck[k].passed ? "check" : "x")}</span>` : "";
  return `<div class="section"><div class="stat-row">
      <div class="stat"><div class="k">Invoice total</div><div class="v">${esc(inr(inv.total_amount, cur))}</div></div>
      <div class="stat-arrow">${icon("arrow-right")}</div>
      <div class="stat"><div class="k" title="Received quantity at the agreed price">Payable · received × agreed</div><div class="v">${esc(inr(pay, cur))}</div></div>
      <div class="stat-arrow">=</div>
      <div class="stat ${Math.abs(diff) >= 0.01 ? "bad" : "good"}"><div class="k">Difference</div><div class="v">${Math.abs(diff) >= 0.01 ? esc(inr(diff, cur)) : `${icon("check")} None`}</div></div>
    </div>
    <div class="meter-row"><div class="k">Price above agreed</div>
      <div class="meter ${pr.within_tolerance ? "ok" : "bad"}" title="${esc(`Allowed: the lower of ${pr.max_pct}% of ${inr(pr.agreed_value, cur)} and ${inr(pr.max_amount, cur)}`)}"><span style="width:${fill}%"></span></div>
      <div class="v">${esc(inr(over, cur))} <span class="muted">of ${esc(inr(allowed, cur))} allowed</span></div></div>
    <div class="meter-row"><div class="k">Freight</div><div class="v" style="grid-column:2/4">${Number(f.invoiced) ? `${esc(inr(f.invoiced, cur))} invoiced · ${esc(inr(f.on_po, cur))} on the PO${Number(f.uncovered) > 0 ? ` · <b class="t-bad">${esc(inr(f.uncovered, cur))} needs the buyer's written approval</b>` : ` <span class="t-good">${icon("check")}</span>`}` : '<span class="muted">None charged</span>'}</div></div>
    <table class="inv-foot"><tbody>
      <tr><td>Subtotal</td><td class="num">${esc(inr(inv.subtotal, cur))}</td><td>${mark("SUBTOTAL")}</td></tr>
      <tr><td>+ Freight</td><td class="num">${esc(inr(inv.freight_amount, cur))}</td><td></td></tr>
      <tr><td>+ Tax</td><td class="num">${esc(inr(inv.tax_amount, cur))}</td><td>${mark("TAX_AMOUNT")}</td></tr>
      <tr class="tot"><td>= Total</td><td class="num">${esc(inr(inv.total_amount, cur))}</td><td>${mark("TOTAL")}</td></tr>
    </tbody></table></div>`;
}

// ---------- emails ----------
const ROLES = ["SUPPLIER", "BUYER", "SUPPLIER_MASTER"];
const who = (r) => r ? `${r.name ? `${esc(r.name)} ` : ""}&lt;${esc(r.email)}&gt;` : '<span class="t-bad">No contact on file</span>';
function emailSection(c, s) {
  const d = c.decision || c.last_decision, draft = d?.draft_email, rc = c.recipients || {};
  const mails = c.emails || [];
  const compose = s.compose ?? (!!draft && !mails.some(e => e.direction === "OUTBOUND"));
  const to = s.to || draft?.to || "SUPPLIER";
  const rows = mails.map(e => {
    const out = e.direction === "OUTBOUND", open = s.mail === e.email_id;
    return `<tr class="mail-row ${open ? "on" : ""}" data-mail="${esc(e.email_id)}">
      <td>${out ? `<span class="mdir out" title="Sent">${icon("arrow-right")}Sent</span>` : `<span class="mdir in" title="Received">${icon("inbox")}Received</span>`}</td>
      <td class="small">${esc(out ? e.recipient_email : e.sender_email)}</td><td><b>${esc(e.subject || "(no subject)")}</b></td>
      <td class="small nowrap" title="${esc(fmtTime(e.received_at))}">${esc(relTime(e.received_at))}</td><td class="small">${esc(out ? e.sent_by || "" : e.sender_verified ? "verified sender" : "")}</td></tr>
      ${open ? `<tr class="mail-sub"><td colspan="5"><pre class="mail-body">${esc(e.body || "")}</pre></td></tr>` : ""}`;
  }).join("");
  return `<div class="section mail-card"><div class="sec-head"><h4>Emails${mails.length ? ` <span class="muted">${mails.length}</span>` : ""}</h4>
      ${compose ? "" : `<button class="btn secondary sm" id="mail-compose">${icon("mail")}Compose${draft ? " · agent draft ready" : ""}</button>`}</div>
    ${rows ? `<table class="grid-table compact mail-list"><tbody>${rows}</tbody></table>` : compose ? "" : '<div class="muted small">No emails on this case yet.</div>'}
    ${compose ? `<div class="mail-form">
      <div class="mail-to"><label class="small muted">To</label>
        <select id="mail-to">${ROLES.map(r => `<option value="${r}" ${r === to ? "selected" : ""}>${esc(words(r))}</option>`).join("")}</select>
        <span class="small" id="mail-who">${who(rc[to])}</span></div>
      <input type="text" id="mail-subject" placeholder="Subject" value="${esc(s.subject ?? draft?.subject ?? `Invoice ${c.invoice.invoice_number}`)}">
      <textarea id="mail-body" placeholder="Message">${esc(s.body ?? draft?.body ?? "")}</textarea>
      <div class="row"><button class="btn sm" data-act="email" title="Sent to the contact on file, never an address from a document. Recorded on this case (demo: nothing leaves the machine).">${icon("mail")}Send</button>
        <button class="btn ghost sm" id="mail-cancel">Cancel</button>${draft && !s.body ? '<span class="small muted">Drafted by the agent: edit before sending.</span>' : ""}</div>
    </div>` : ""}</div>`;
}



function agentSection(c) {
  const d = c.decision || c.last_decision;
  if (!d || d.decided_by !== "AGENT") return "";
  const r = d.recommendation || {}, v = d.validation || {}, checked = v.checked_evidence || [];
  const ev = (r.evidence || []).map((e, i) => {
    const ck = checked[i] || {};
    const ok = ck.exists && ck.quote_found !== false;
    return `<li class="${ok ? "" : "unverified"}"><b>${esc(words(e.source))}</b> <span class="mono small">${esc(String(e.id).slice(0, 8))}</span>
      ${ok ? badge("PASSED", "Verified") : badge("FAILED", ck.exists ? "Quote not found" : "Not found")}
      ${e.quote ? `<div><q>${esc(e.quote)}</q></div>` : ""}<small>${esc(e.why)}</small></li>`;
  }).join("");
  const tools = (d.tool_log || []).map(t => `<li>${icon(t.ok ? "check" : "x")}<code>${esc(t.tool)}</code> <span class="muted">${esc(Object.values(t.args || {}).join(", "))}</span></li>`).join("");
  return `<div class="section"><h4>The agent's work</h4><div class="kv">
      <div>Model</div><div>${esc(d.model_name || "—")} · ${esc(d.prompt_version || "")}</div>
      <div>Confidence</div><div>${d.confidence !== null && d.confidence !== undefined ? Number(d.confidence).toFixed(2) : "—"}</div>
      <div>Cost</div><div>${d.cost_usd ? esc(usd(d.cost_usd)) : "—"} · ${esc(d.input_tokens || 0)} in / ${esc(d.output_tokens || 0)} out tokens · ${esc(((d.latency_ms || 0) / 1000).toFixed(1))} s</div>
    </div>
    ${(r.exception_explanations || []).length ? `<ul class="notes" style="margin-top:10px">${r.exception_explanations.map(x => `<li><b>${esc(words(x.check_code))}${x.line_number ? ` (line ${esc(x.line_number)})` : ""}:</b> ${esc(x.explanation)}</li>`).join("")}</ul>` : ""}
    ${tools ? `<div class="g small muted" style="margin:12px 0 6px">Tools it used (read-only)</div><ul class="tool-list">${tools}</ul>` : ""}
    ${ev ? `<div class="g small muted" style="margin:12px 0 6px">Evidence it cited (checked by code)</div><ul class="evidence">${ev}</ul>` : ""}</div>`;
}


function historySection(c) {
  const rows = (c.actions || []).map(a => `<tr><td>${esc(fmtTime(a.created_at))}</td><td><b>${esc(a.actor_name)}</b></td><td>${esc(words(a.action))}</td><td>${esc(a.note)}</td></tr>`).join("");
  const decs = (c.decisions || []).map(d => `<tr><td>${esc(fmtTime(d.created_at))}</td><td>${esc(d.decided_by === "CODE" ? "Code" : "Agent")}</td><td>${esc(ACTION_LABEL[d.action] || d.action)}${d.amount ? ` · ${esc(inr(d.amount, c.invoice.currency))}` : ""}</td><td>${badge(d.status === "APPROVED" ? "APPROVED" : d.status === "REJECTED" ? "REJECTED" : "x", words(d.status), { tone: d.status === "PENDING" ? "info" : d.status === "SUPERSEDED" ? "neutral" : undefined })}</td></tr>`).join("");
  return `<div class="section"><h4>History</h4>
    ${decs ? `<div class="g small muted" style="margin-bottom:6px">Proposals</div><table class="grid-table compact"><tbody>${decs}</tbody></table>` : ""}
    ${rows ? `<div class="g small muted" style="margin:12px 0 6px">Reviewer actions</div><table class="grid-table compact"><tbody>${rows}</tbody></table>` : ""}
    ${(c.allocations || []).length ? `<div class="g small muted" style="margin:12px 0 6px">Received quantity committed to this invoice</div><div>${c.allocations.map(a => `${esc(qty(a.base_quantity))} from ${esc(a.gr_number)}`).join(" · ")}</div>` : ""}
  </div>`;
}

const CLOSED = ["APPROVED", "REJECTED", "SUPERSEDED", "PAYMENT_RELEASED"];

// Settled invoices: who settled it, when and why.
function settledBanner(c) {
  const inv = c.invoice;
  if (!CLOSED.includes(inv.status)) return "";
  const a = (c.actions || []).find(x => ["APPROVE", "REJECT"].includes(x.action));
  const tone = STATUS_TONE[inv.status] || "neutral";
  return `<div class="settled ${tone}">${icon(tone === "good" ? "check" : tone === "bad" ? "ban" : "clock")}<div>
    <b>${esc(STATUS_LABEL[inv.status] || words(inv.status))}</b>${a ? ` · by ${esc(a.actor_name)} · ${esc(fmtTime(a.created_at))}` : ""}
    ${a?.note ? `<div class="small">“${esc(a.note)}”</div>` : ""}</div></div>`;
}

function actionBar(c, note) {
  const d = c.decision, busy = ["PENDING", "MATCHING", "AGENT_RUNNING"].includes(c.invoice.processing_status);
  if (c.invoice.status === "REJECTED") return `<div class="decision">
    <textarea id="note" placeholder="Why reopen it? (goes into the audit log)">${esc(note || "")}</textarea>
    <div class="row"><button class="btn secondary" data-act="reopen">${icon("refresh")}Reopen · match again</button>
      <span class="hint">Back to the queue for a fresh check.</span></div></div>`;
  if (CLOSED.includes(c.invoice.status)) return `<div class="decision"><div class="row"><span class="hint">${icon("lock")} ${c.invoice.status === "SUPERSEDED"
    ? "Replaced by a corrected invoice." : "An approval is final: a credit note or a corrected invoice fixes it."}</span></div></div>`;
  const approveLabel = !d || d.action === "NEEDS_HUMAN" ? "Approve"
    : d.action.startsWith("APPROVE") ? `Approve · pay ${inr(d.amount, c.invoice.currency)}` : `Approve: ${ACTION_LABEL[d.action] || d.action}`;
  const again = c.agent_enabled ? "Ask the agent again" : "Match again";
  const b = (act, tone, ic, label, on = true, title = "") =>
    `<button class="btn ${tone}" data-act="${act}" ${on && !busy ? "" : "disabled"} ${title ? `title="${esc(title)}"` : ""}>${icon(ic)}${esc(label)}</button>`;
  return `<div class="decision">
    <textarea id="note" placeholder="Note for the audit log">${esc(note || "")}</textarea>
    <div class="row wrap">
      ${b("approve", "good", "check", approveLabel, !!d && d.approvable, d && !d.approvable ? "Code refused this proposal, or it asks for a person" : "")}
      ${b("reject", "bad", "ban", "Reject", !!d)}
      ${b("hold", "secondary", "pause", "Hold")}
      ${b("route-BUYER", "secondary", "user", "Route to buyer")}
      ${b("route-SUPPLIER_MASTER", "secondary", "building", "Route to supplier master")}
      ${b("ask-agent", "ghost", "refresh", again, true, c.agent_enabled ? "" : "The agent is off (AGENT_ENABLED=false): code matches the invoice again")}</div></div>`;
}

/** Render a case into `el`. `state` keeps typed text across refreshes; `done()` is called after an action. */
export async function renderCase(el, invoiceId, state, done) {
  let c;
  try { c = await api.get(`/api/v1/invoice-cases/${invoiceId}`); }
  catch (e) { el.innerHTML = emptyState("alert", "Could not load the invoice", e.message); return null; }
  const inv = c.invoice, s = (state[invoiceId] ||= {});
  const rerender = () => { const y = el.querySelector(".detail-body")?.scrollTop; renderCase(el, invoiceId, state, done).then(() => { const b = el.querySelector(".detail-body"); if (b) b.scrollTop = y; }); };
  el.innerHTML = `<div class="detail-head"><div>
      <h2>${icon("invoice")} ${esc(inv.invoice_number)} ${caseBadge({ ...inv, decision: c.decision })}</h2>
      <div class="meta">${esc(inv.supplier_name || inv.reported_supplier_name || inv.supplier_code || "")} · PO ${esc(inv.po_number || "—")} · ${esc(inr(inv.total_amount, inv.currency))}</div></div>
      <div class="right"><button class="btn secondary sm" id="open-rec">${icon("activity")}Activity</button></div></div>
    <div class="detail-body">${settledBanner(c)}${c.pipeline ? `<div class="pm-section">${pipelineMap(c.pipeline, { selected: s.pmStage })}</div>` : ""}
      ${CLOSED.includes(inv.status) ? "" : proposalCallout(c)}
      ${checkTiles(c, s)}${poSection(c, s)}${signalsSection(c)}
      <details class="more" ${s.linesOpen ? "open" : ""} id="lines-more"><summary>Lines and amounts</summary>${linesTable(c, s)}${amounts(c)}</details>
      ${emailSection(c, s)}
      <details class="more" ${s.agentOpen ? "open" : ""} id="agent-more"><summary>Agent's work and history</summary>${agentSection(c)}${historySection(c)}</details></div>
    ${actionBar(c, s.note)}`;

  el.querySelector("#open-rec").addEventListener("click", () => openRecord(c.record_id, done));
  wirePipeline(el, null, (k) => (s.pmStage = k));
  const note = el.querySelector("#note");
  note?.addEventListener("input", () => (s.note = note.value));
  ["to", "subject", "body"].forEach(k => {
    const f = el.querySelector(`#mail-${k}`);
    f?.addEventListener(k === "to" ? "change" : "input", () => {
      s[k] = f.value;
      if (k === "to") el.querySelector("#mail-who").innerHTML = who((c.recipients || {})[f.value]);
    });
  });
  el.querySelector("#mail-compose")?.addEventListener("click", () => { s.compose = true; rerender(); });
  el.querySelector("#mail-cancel")?.addEventListener("click", () => { s.compose = false; delete s.subject; delete s.body; rerender(); });
  el.querySelectorAll("[data-mail]").forEach(r => r.addEventListener("click", () => { s.mail = s.mail === r.dataset.mail ? null : r.dataset.mail; rerender(); }));
  el.querySelectorAll("[data-ckg]").forEach(b => b.addEventListener("click", () => { s.ckGroup = s.ckGroup === b.dataset.ckg ? null : b.dataset.ckg; rerender(); }));
  el.querySelectorAll("[data-line]").forEach(r => r.addEventListener("click", () => { const n = Number(r.dataset.line); s.line = s.line === n ? null : n; rerender(); }));
  [["#lines-more", "linesOpen"], ["#agent-more", "agentOpen"]].forEach(([sel, k]) => el.querySelector(sel)?.addEventListener("toggle", e => (s[k] = e.target.open)));
  el.querySelectorAll("button[data-act]").forEach(btn => btn.addEventListener("click", () => act(btn.dataset.act, c, s, el, done)));
  el.querySelector("#po-manual")?.addEventListener("input", e => (s.poManual = e.target.value));
  el.querySelectorAll("button[data-link]").forEach(btn => btn.addEventListener("click", () => linkPO(btn.dataset.link, c, s, el, done)));
  el.querySelectorAll("button[data-sig]").forEach(btn => btn.addEventListener("click", () => settleSignal(btn.dataset.sig, btn.dataset.sact, s, el, done)));
  return c;
}

/** The pop-up after every action: what happened, who it is recorded as, and where to go next. */
export function showResult(o, { name, recordId, onNext } = {}) {
  return resultDialog({
    tone: o.tone || "good", icon: o.icon, title: o.title,
    lines: [...(o.lines || []), name ? `<span class="muted">Recorded in the audit log as <b>${esc(name)}</b>.</span>` : ""],
    actions: [...(onNext ? [{ label: "Next case", primary: true, onClick: onNext }] : []),
              ...(recordId ? [{ label: "Open in Activity", href: `/activity?record=${recordId}` }] : [])],
  });
}

async function act(what, c, s, el, done) {
  const id = c.invoice.invoice_id, d = c.decision, num = c.invoice.invoice_number, cur = c.invoice.currency;
  let note = (s.note || "").trim();
  let to, subject, text;
  if (what === "email") {
    to = el.querySelector("#mail-to").value; subject = el.querySelector("#mail-subject").value.trim(); text = el.querySelector("#mail-body").value.trim();
    if (subject.length < 3 || text.length < 10) { toast("Write a subject and a message first", true); return; }
    if (!(c.recipients || {})[to]) { toast(`No ${words(to).toLowerCase()} contact on file: nothing can be sent`, true); return; }
    if (note.length < 3) note = `Emailed the ${words(to).toLowerCase()}: ${subject}`.slice(0, 1000);
  }
  if (note.length < 3) { toast("Add a note of at least 3 characters: it goes into the audit log", true); el.querySelector("#note")?.focus(); return; }
  const name = await reviewer.require();
  if (!name) return;
  const base = { reviewer: name, note };
  let path, body = base, res;
  const rc = (c.recipients || {})[to];
  if (what === "approve") {
    const msg = d.action.startsWith("APPROVE")
      ? `Approve ${inr(d.amount, cur)} for payment on invoice ${num}?`
      : `Approve "${ACTION_LABEL[d.action]}" for invoice ${num}?`;
    if (!confirm(msg)) return;
    path = "approve"; body = { ...base, decision_id: d.decision_id, payload_hash: d.payload_hash };
    res = { title: `Invoice ${num} approved`, lines: [d.action.startsWith("APPROVE") ? `${esc(inr(d.amount, cur))} released for payment.` : esc(ACTION_LABEL[d.action] || d.action)], leaves: true };
  } else if (what === "reject") {
    if (!confirm(`Reject invoice ${num}? It leaves the queue; you can reopen it from Processed.`)) return;
    path = "reject"; body = { ...base, decision_id: d.decision_id };
    res = { tone: "bad", title: `Invoice ${num} rejected`, lines: ["Moved to <b>Processed</b>. Reopen it there if needed."], leaves: true };
  } else if (what === "reopen") {
    path = "reopen"; res = { tone: "info", icon: "refresh", title: `Invoice ${num} reopened`, lines: ["Back in the queue; the three-way match runs again."], leaves: true };
  } else if (what === "hold") { path = "hold"; res = { tone: "warn", title: `Invoice ${num} on hold`, lines: ["It is matched again when a related document arrives."] }; }
  else if (what.startsWith("route-")) {
    path = "route"; body = { ...base, to: what.slice(6) };
    res = { tone: "info", icon: "user", title: `Routed to the ${words(what.slice(6)).toLowerCase()}`, lines: [`Invoice ${esc(num)} is on hold until they respond.`] };
  } else if (what === "ask-agent") {
    path = "ask-agent"; res = { tone: "info", icon: "refresh", title: c.agent_enabled ? "Sent back to the agent" : "Queued for a fresh match", lines: [`Invoice ${esc(num)} with your note.`] };
  } else if (what === "email") {
    path = "email"; body = { ...base, to, subject, body: text };
    res = { icon: "mail", title: "Email sent", lines: [`To ${who(rc)} (${esc(words(to).toLowerCase())})`, `<b>${esc(subject)}</b>`, '<span class="muted small">Demo: recorded on the case; nothing leaves the machine.</span>'] };
  }
  el.querySelectorAll("button[data-act]").forEach(b => (b.disabled = true));
  try {
    await api.post(`/api/v1/invoice-cases/${id}/${path}`, body);
    s.note = "";
    if (what === "email") { delete s.subject; delete s.body; s.compose = false; }
    await done(what);
    await showResult(res, { name, recordId: c.record_id, onNext: res.leaves ? null : () => done("next") });
  } catch (e) {
    toast(e.message, true);
    await done("error");
  }
}
