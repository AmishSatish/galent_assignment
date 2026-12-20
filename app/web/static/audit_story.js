// The audit log as a readable story: one plain sentence per entry, who did it (code, an AI model or a
// person), when, and the facts that matter. The exact JSON is in the "Download audit log" export.
// Used by the record drawer's Audit log tab and by the pipeline map's stage box.
import { esc, fmtTime, icon, typeLabel, words } from "/static/api.js";
import { readable } from "/static/docview.js";

const ACTION_TEXT = {
  APPROVE_FULL: "approve in full", APPROVE_PARTIAL: "short-pay", HOLD_FOR_RECEIPT: "hold for the goods receipt",
  REQUEST_CREDIT_NOTE: "request a credit note", REJECT_DUPLICATE: "reject as a duplicate",
  ROUTE_SUPPLIER_MASTER: "route to the supplier master team", ROUTE_BUYER: "route to the buyer", NEEDS_HUMAN: "leave it to a person",
};
const DECIDER = { INTAKE: "intake checks", LAYER_A: "code checks", STAGE1: "the Haiku screen", STAGE2: "the Opus second look", HUMAN: "a person" };
const CHECK = {
  PO_FOUND: "PO not found", LINE_ON_PO: "line not on the PO", SUPPLIER_KNOWN: "unknown supplier", QUANTITY_RECEIVED: "more billed than received",
  PRICE_WITHIN_TOLERANCE: "price above tolerance", FREIGHT_APPROVED: "freight not approved", TAX_RATE_MATCHES_PO: "tax rate differs",
  BANK_MATCHES_MASTER: "bank details differ from the master", NOT_DUPLICATE: "possible duplicate",
};
const TECH = new Set(["decision_id", "approval_id", "payload_hash", "fingerprint", "record_versions", "batch_id", "content_hash",
  "index", "email_id", "signal_id", "invoice_id", "record_id", "po_id", "gr_id", "item_id", "contract_id", "rule_id",
  "request_id", "served_model", "prompt_id", "prompt_version", "effort", "stop_reason", "stats", "attempts", "hint"]);

const ENTITY = { PO: "purchase order", GR: "goods receipt", INVOICE: "invoice", EMAIL: "email", ITEM: "item", SUPPLIER: "supplier",
  SUPPLIER_CONTACT: "supplier contact", USER: "user", CONTRACT: "contract", CONTRACT_AMENDMENT: "contract amendment",
  UOM_CONVERSION: "unit conversion", MATCHING_RULE_VERSION: "matching rule version" };

export function modelName(m) {
  const x = String(m || "").match(/claude-([a-z]+)-(\d+)(?:-(\d+))?/);
  return x ? `${x[1][0].toUpperCase()}${x[1].slice(1)} ${x[2]}${x[3] ? "." + x[3] : ""}` : (m || "model");
}

export function errReason(e) {
  if (!e) return "";
  const low = String(e).toLowerCase();
  if (low.includes("credit balance")) return "credit balance too low";
  if (low.includes("timeout") || low.includes("timed out")) return "the call timed out";
  if (low.includes("overloaded")) return "the model was overloaded";
  return String(e).split("(request_id")[0].replace(/^Anthropic\w*Error:\s*/, "").slice(0, 160);
}

/** Replace raw API error dumps inside a sentence with their plain reason. */
export function tidy(text) {
  return String(text ?? "").replace(/\(?\s*Anthropic\w*Error:[\s\S]*?(?:type: \w+\)\)?|$)/g, (m) => {
    const r = errReason(m.replace(/^\(\s*/, ""));
    return m.trim().startsWith("(") ? `(${r})` : r;
  });
}

const an = (w) => `${/^[aeiou]/i.test(String(w)) ? "an" : "a"} ${w}`;
const inr = (v) => v === null || v === undefined || v === "" ? "—"
  : `₹${Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const conf = (c) => c === null || c === undefined ? "" : ` (confidence ${Number(c).toFixed(2)})`;
const q = (s) => s ? ` “${esc(s)}”` : "";
const list = (xs) => xs.filter(Boolean).join(", ");

/** Who did it. */
function actorOf(a) {
  if (a.actor_type === "HUMAN") return { kind: "PERSON", who: a.actor_id || "a person" };
  if (a.actor_type === "AI_AGENT") return { kind: "AI", who: modelName(a.actor_id || a.details?.model) };
  const id = a.actor_id || "";
  return { kind: "CODE", who: id === "invoice-matcher" ? "invoice matcher" : id === "ingestion-pipeline" ? "intake pipeline" : (id || "code") };
}

/** One entry as {text (HTML), tone, facts: [[label, html]]}. */
export function sentence(a) {
  const d = a.details || {}, o = d.output || {};
  const before = a.before_value ?? a.before, after = a.after_value ?? a.after;
  const facts = [];
  let text, tone = "";
  switch (a.action) {
    case "INTAKE_RECEIVED": text = `Received <b>${esc(d.filename || "a document")}</b> through the ${d.channel === "INTERNAL" ? "ERP" : "external"} intake.`; break;
    case "DUPLICATE_SUBMISSION": text = `The same file content arrived again (${esc(d.filename || "")}); the copy was not processed a second time.`; break;
    case "INTAKE_REJECTED": tone = "bad"; text = `Rejected before processing: ${esc(d.error || "")}.`; break;
    case "PROCESSING_STARTED": text = `Started processing${d.attempt > 1 ? ` (attempt ${d.attempt})` : ""}.`; break;
    case "GUARDRAIL_LAYER_A": {
      const hard = (d.hard || []).map(f => words(f.code)), soft = [...new Set((d.soft || []).map(f => words(f.code)))];
      if (hard.length) { tone = "bad"; text = `Safety checks failed: ${esc(list(hard))}.`; }
      else if (soft.length) { tone = "warn"; text = `Safety checks flagged: ${esc(list(soft))}.`; }
      else text = "Safety checks found nothing suspicious (size, structure, hidden characters, scripts, instructions).";
      (d.hard || []).concat(d.soft || []).slice(0, 6).forEach(f => facts.push([words(f.code), esc(f.message || f.detail || f.path || "")]));
      break;
    }
    case "SCHEMA_VALIDATION":
      if (d.valid) text = `Matches the ERP format for ${esc(an(typeLabel(d.document_type).toLowerCase()))}.`;
      else { tone = "bad"; text = "Does not match the ERP format."; (d.errors || []).slice(0, 6).forEach(e => facts.push([e.loc || "field", esc(e.msg || "")])); }
      break;
    case "SCHEMA_MATCH":
      if (d.chosen_type) text = `Recognised as ${esc(an(typeLabel(d.chosen_type).toLowerCase()))} from its fields${d.removed_keys?.length ? `; ignored extra fields: ${esc(d.removed_keys.join(", "))}` : ""}.`;
      else if (d.matched_types?.length > 1) { tone = "warn"; text = `Fits several formats (${esc(d.matched_types.map(typeLabel).join(", "))}).`; }
      else text = "Does not fit a known format as it stands, so an AI model reads it.";
      break;
    case "GUARDRAIL_STAGE1": case "GUARDRAIL_STAGE2": {
      const what = a.action === "GUARDRAIL_STAGE1" ? "screened it for fraud and hidden instructions" : "took a second look";
      if (d.error) { tone = "bad"; text = `Could not run: ${esc(errReason(d.error))}.`; }
      else { tone = o.verdict && o.verdict !== "SAFE" && o.verdict !== "PASS" ? "warn" : ""; text = `${what[0].toUpperCase()}${what.slice(1)}: <b>${esc(words(o.verdict || "done"))}</b>${conf(o.confidence)}.${o.summary || o.reason ? ` ${esc(o.summary || o.reason)}` : ""}`; }
      break;
    }
    case "GUARDRAIL_DECISION":
      tone = d.decision === "REJECT" ? "bad" : d.decision === "PASS" ? "good" : "warn";
      text = `Guardrail decision: <b>${esc(words(d.decision))}</b>, decided by ${esc(DECIDER[d.decided_by] || words(d.decided_by))}${d.reason ? `. ${esc(d.reason)}` : ""}.`;
      break;
    case "CLASSIFICATION_LLM":
      if (d.error) { tone = "bad"; text = `Could not classify it: ${esc(errReason(d.error))}.`; }
      else text = `Classified it as <b>${esc(an(typeLabel(o.document_type).toLowerCase()))}</b>${conf(o.confidence)}.${o.reason ? ` ${esc(o.reason)}` : ""}`;
      break;
    case "CLASSIFIED": text = `Document type: <b>${esc(typeLabel(d.document_type))}</b> (${d.method === "SCHEMA" || d.method === "STRICT_SCHEMA" ? "by its fields" : "by an AI model"})${d.reason ? `: ${esc(d.reason)}` : ""}.`; break;
    case "EXTRACTION_LLM":
      if (d.error) { tone = "bad"; text = `Could not read the fields: ${esc(errReason(d.error))}.`; }
      else text = "Read the fields of the free-form document into Orvane's format.";
      break;
    case "EXTRACTION_VERIFIED": {
      const p = d.problems || d.errors || [];
      if (p.length) { tone = "warn"; text = `Some values are missing or not found in the original: ${esc(list(p.map(x => x.field || x.loc)))}.`; }
      else text = "Checked: every amount and ID is present in the original document.";
      break;
    }
    case "PERSISTED": tone = "good"; text = `Saved. ${esc(d.remarks || "")}`; break;
    case "HELD_FOR_REVIEW": tone = "warn"; text = `Held for a person. ${esc(d.remarks || "")}`; break;
    case "PERSIST_FAILED": tone = "bad"; text = `Could not be saved: ${esc(d.error || "")}.`; break;
    case "PIPELINE_ERROR": tone = "bad"; text = `Unexpected error: ${esc(d.error || "")}.`; break;
    case "DEPENDENCY_WAIT": tone = "warn"; text = `Waiting for ${esc(d.missing)}, which is still in the queue; trying again in ${esc(d.retry_in_seconds)} s.`; break;
    case "DEPENDENCY_MISSING": tone = "bad"; text = `${esc(d.missing)} was never sent. Send it first, then reprocess this document.`; break;
    case "RISK_SIGNAL_RAISED":
      tone = d.severity === "LOW" ? "" : "warn";
      text = `Raised a <b>${esc(words(d.severity))}</b> risk signal, ${esc(words(d.signal_code).toLowerCase())}: ${esc(d.explanation || "")}`;
      break;
    case "PROCESSING_FINISHED": tone = d.status === "PROCESSED" ? "good" : d.status === "REVIEW_REQUIRED" ? "warn" : d.status === "IRRELEVANT" ? "" : "bad";
      text = `Finished: ${esc(words(d.status).toLowerCase())}.`; break;
    case "PO_STATUS_RECOMPUTED": text = `PO ${esc(d.po_number || "")} status: ${esc(words(before?.status))} → <b>${esc(words(after?.status))}</b>.`; break;

    case "INVOICE_MATCHED": {
      const fc = d.failed_checks || [];
      if (d.outcome === "CLEAN") { tone = "good"; text = "Compared the invoice with the PO, goods receipts and contract: <b>everything agrees</b>."; }
      else if (d.outcome === "AWAITING_RECEIPT") { tone = "warn"; text = "Compared the invoice with the PO: nothing has been received yet, so it waits for the goods receipt."; }
      else { tone = "warn"; text = `Compared the invoice with the PO, goods receipts and contract: <b>${fc.length} problem${fc.length === 1 ? "" : "s"}</b>.`; }
      (d.problems || fc.map(c => CHECK[c] || words(c))).forEach((p, i) => facts.push([`Problem ${i + 1}`, esc(p)]));
      if (d.payable?.FULL_INVOICE) facts.push(["Invoice amount", esc(inr(d.payable.FULL_INVOICE))]);
      if (d.earlier_proposals_superseded) facts.push(["Earlier proposals", `${esc(d.earlier_proposals_superseded)} replaced by this run`]);
      break;
    }
    case "INVOICE_ON_HOLD": tone = "warn"; text = `On hold. ${esc(d.reason || "")}`; break;
    case "PO_CANDIDATES_FOUND": {
      const cs = d.candidates || [];
      tone = cs.length ? "" : "warn";
      text = cs.length
        ? `Searched for the right PO: <b>${cs.length} possible</b>${d.strength === "STRONG" ? ", one clearly best" : ""}; best <b class="mono">${esc(d.top?.po_number)}</b>.`
        : "Searched for the right PO: none fits. Ask the supplier or buyer for the PO number.";
      if (d.searched) facts.push(["Searched", esc(d.searched)]);
      if (cs.length) facts.push(["Candidates", cs.map(c => `<span class="mono">${esc(c.po_number)}</span> ${Math.round(c.score * 100)}`).join(" · ")]);
      (d.top?.reasons || []).forEach((r, i) => facts.push([i ? "" : "Why the best", esc(r)]));
      break;
    }
    case "INVOICE_PO_LINKED":
      tone = "good";
      text = a.actor_type === "HUMAN" ? `Linked the invoice to <b class="mono">${esc(d.po_number)}</b>; it is matched again.`
        : `Linked the invoice to <b class="mono">${esc(d.po_number)}</b> automatically: the PO named on the invoice arrived.`;
      if (d.reported_po_number !== d.po_number) facts.push(["PO on the invoice", esc(d.reported_po_number || "none")]);
      if (d.lines_mapped?.length) facts.push(["Lines paired", d.lines_mapped.map(m => `invoice line ${esc(m.invoice_line)} → PO line ${esc(m.po_line_number)} (${esc(words(m.how).toLowerCase())})`).join("<br>")]);
      if (d.lines_unmapped?.length) facts.push(["Not paired", `line ${esc(d.lines_unmapped.join(", "))}`]);
      break;
    case "AGENT_INVESTIGATED":
      if (d.error && !o.action) { tone = "bad"; text = `The exception agent could not finish: ${esc(errReason(d.error))}.`; }
      else text = `Investigated with ${esc(d.tool_calls ?? 0)} look-up${d.tool_calls === 1 ? "" : "s"} and proposes to <b>${esc(ACTION_TEXT[o.action] || words(o.action))}</b>.${o.summary ? ` ${esc(o.summary)}` : ""}`;
      if (d.cost_usd) facts.push(["Cost", `$${Number(d.cost_usd).toFixed(4)} · ${esc(d.input_tokens)} → ${esc(d.output_tokens)} tokens`]);
      break;
    case "AGENT_OUTPUT_CHECKED":
      if (d.passed) { tone = "good"; text = `Checked the agent's proposal: <b>accepted</b> (${esc(words(d.label).toLowerCase())}).`; }
      else { tone = "warn"; text = "Checked the agent's proposal: <b>refused</b>."; (d.failures || []).forEach((f, i) => facts.push([i ? "" : "Why", esc(f)])); }
      break;
    case "PROPOSAL_READY":
      text = d.action === "NEEDS_HUMAN" ? "Made no automatic proposal: <b>a person must decide</b>."
        : `${d.decided_by === "CODE" ? "Proposes" : "Passes on the agent's proposal"}: <b>${esc(ACTION_TEXT[d.action] || words(d.action))}</b>${d.amount ? ` for ${esc(inr(d.amount))}` : ""}${d.review_label === "THREE_WAY_MATCH" ? " (clean three-way match)" : ""}.`;
      break;
    case "PROPOSAL_APPROVED": tone = "good"; text = `Approved: <b>${esc(ACTION_TEXT[d.action] || words(d.action))}</b>${d.amount ? ` for ${esc(inr(d.amount))}` : ""}.${q(d.note)}`;
      (d.allocations || []).forEach(x => facts.push(["Counted as invoiced", `${esc(x.base_quantity)} ${esc(x.base_uom)} on ${esc(x.gr_number)}`])); break;
    case "PROPOSAL_REJECTED": tone = "bad"; text = `Rejected the invoice (the proposal was to ${esc(ACTION_TEXT[d.action] || words(d.action))}).${q(d.note)}`; break;
    case "INVOICE_REOPENED": tone = "warn"; text = `Reopened the rejected invoice: code matches it again and makes a new proposal.${q(d.note)}`; break;
    case "APPROVAL_REFUSED_STALE": {
      tone = "bad"; text = `Tried to approve, but the facts had changed since the proposal, so the approval was refused and the invoice is matched again.${q(d.note)}`;
      const then = d.versions_then || {}, now = d.versions_now || {};
      for (const k of Object.keys(now)) {
        if (typeof now[k] === "object") Object.keys(now[k]).forEach(g => { if (now[k][g] !== then[k]?.[g]) facts.push(["Changed", `${esc(g)}: version ${esc(then[k]?.[g] ?? "—")} → ${esc(now[k][g])}`]); });
        else if (now[k] !== then[k]) facts.push(["Changed", `${esc(k)}: version ${esc(then[k])} → ${esc(now[k])}`]);
      }
      break;
    }
    case "EMAIL_SENT": text = `Sent an email to ${esc(d.to?.name || "")} &lt;${esc(d.to?.email || "")}&gt;: “${esc(d.subject || "")}”.${q(d.note)}`;
      if (d.delivery) facts.push(["Delivery", esc(d.delivery)]); if (d.to?.source) facts.push(["Address from", esc(d.to.source)]); break;
    case "REVIEWER_ROUTE": text = `Routed the invoice to the ${esc(words(d.to).toLowerCase())}.${q(d.note)}`; break;
    case "REVIEWER_HOLD": tone = "warn"; text = `Put the invoice on hold.${q(d.note)}`; break;
    case "REVIEWER_ASK_AGENT_AGAIN": text = `${d.agent_enabled ? "Sent the invoice back to the agent for another look" : "Asked code to match the invoice again"}.${q(d.note)}`; break;
    case "INVOICE_SUPERSEDED": text = `Replaced by a corrected invoice.${q(d.note)}`; break;
    case "INVOICE_PROCESSING_FAILED": tone = "bad"; text = `Invoice processing failed: ${esc(d.error || "")}.`; break;
    case "GUARDRAIL_REVIEW_RELEASE": tone = "good"; text = `Released the document past the guardrail.${q(d.note)}`; break;
    case "GUARDRAIL_REVIEW_REJECT": tone = "bad"; text = `Rejected the document at the guardrail.${q(d.note)}`; break;
    case "DUPLICATE_REVIEW_NOT_DUPLICATE": tone = "good"; text = `Cleared it: not a duplicate.${q(d.note)}`; break;
    case "DUPLICATE_REVIEW_CONFIRM_DUPLICATE": tone = "bad"; text = `Confirmed it as a duplicate.${q(d.note)}`; break;
    case "REPROCESS_REQUESTED": text = `Asked for the document to be processed again.${q(d.note)}`; break;
    case "RISK_SIGNAL_ACKNOWLEDGED": text = `Acknowledged the ${esc(words(d.signal_code).toLowerCase())} signal: checked, still safe to continue.${q(d.note)}`; break;
    case "RISK_SIGNAL_DISMISSED": text = `Dismissed the ${esc(words(d.signal_code).toLowerCase())} signal: not a concern.${q(d.note)}`; break;
    case "RECORD_DISMISSED": text = `Dismissed the failed document from the queue.${q(d.note)}`; break;
    default: {
      const m = String(a.action).match(/^([A-Z_]+?)_(CREATED|UPDATED)$/);
      if (m) {
        const v = after || {};
        const key = v.po_number || v.gr_number || v.invoice_number || v.sku || v.supplier_code || v.contract_number || v.email || v.name || v.subject || "";
        text = `${m[2] === "CREATED" ? "Created" : "Updated"} the ${esc(ENTITY[m[1]] || words(m[1]).toLowerCase())}${key ? ` <b>${esc(key)}</b>` : ""}${v.version > 1 ? ` (version ${esc(v.version)})` : ""}.`;
        (d.references || []).forEach(r => facts.push(["Linked", esc(r)]));
        if (d.sender_verified === false) facts.push(["Sender", "not a verified contact"]);
      } else text = `${esc(words(a.action))}.${q(d.note)}`;
    }
  }
  return { text, tone, facts };
}

/** What changed, from the before/after values. */
function changes(a) {
  const b = a.before_value ?? a.before, f = a.after_value ?? a.after;
  if (!b || !f || typeof b !== "object" || typeof f !== "object") return [];
  const skip = new Set(["version", "lines", "updated_at"]);
  return Object.keys(f).filter(k => !skip.has(k) && !TECH.has(k) && JSON.stringify(b[k]) !== JSON.stringify(f[k]) && k in b)
    .map(k => [words(k), `${esc(fmtVal(b[k]))} → <b>${esc(fmtVal(f[k]))}</b>`]);
}
const fmtVal = (v) => v === null || v === undefined || v === "" ? "—" : typeof v === "object" ? JSON.stringify(v) : /^[A-Z_]+$/.test(String(v)) ? words(v) : String(v);

function gap(ms) {
  if (ms < 1000) return "moments later";
  if (ms < 60000) return `${Math.round(ms / 1000)} s later`;
  if (ms < 3600000) return `${Math.round(ms / 60000)} min later`;
  if (ms < 86400000) return `${Math.round(ms / 3600000)} h later`;
  return `${Math.round(ms / 86400000)} days later`;
}

const ACTOR_LABEL = { CODE: "Code", AI: "AI", PERSON: "Person" };
const ACTOR_ICON = { CODE: "gear", AI: "sparkle", PERSON: "user" };

/** One entry, rendered. */
export function entry(a, prevAt) {
  const s = sentence(a), who = actorOf(a);
  const at = a.created_at || a.at;
  const later = prevAt && at ? gap(new Date(at) - new Date(prevAt)) : "";
  const facts = s.facts.concat(changes(a));
  return `<li class="as-entry a-${who.kind} ${s.tone}">
    <span class="as-who">${icon(ACTOR_ICON[who.kind])}</span>
    <div class="as-main">
      <div class="as-line"><span class="as-actor">${ACTOR_LABEL[who.kind]} · ${esc(who.who)}</span>
        <span class="as-time" title="${esc(fmtTime(at))}">${esc(fmtTime(at))}${later ? ` · ${esc(later)}` : ""}</span></div>
      <div class="as-text">${tidy(s.text)}</div>
      ${facts.length ? `<dl class="as-facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>` : ""}
    </div></li>`;
}

/** A short list of entries (the stage box). */
export function entryList(events) {
  if (!events?.length) return "";
  let prev = null;
  return `<ol class="as-list">${events.map(e => { const h = entry(e, prev); prev = e.created_at || e.at; return h; }).join("")}</ol>`;
}

// ---------- the whole story: grouped into runs, with "where it stands" on top ----------

const RUN_START = { PROCESSING_STARTED: "Intake", INVOICE_MATCHED: "Match" };
const HUMAN_START = (a) => a.actor_type === "HUMAN";

function groups(trail) {
  // Entries written in the same instant: the match first, then what it triggered (older records wrote the PO search first).
  trail = trail.map((a, i) => [a, i]).sort((x, y) => (x[0].created_at < y[0].created_at ? -1 : x[0].created_at > y[0].created_at ? 1
    : (x[0].action === "INVOICE_MATCHED" ? -1 : y[0].action === "INVOICE_MATCHED" ? 1 : x[1] - y[1]))).map(x => x[0]);
  const out = [];
  let cur = null;
  const counts = { Intake: 0, Match: 0 };
  for (const a of trail) {
    if (HUMAN_START(a)) { out.push(cur = { kind: "Person", items: [a] }); cur = null; continue; }
    const k = RUN_START[a.action];
    if (k || !cur) {
      const kind = k || (a.action === "INTAKE_RECEIVED" || a.action === "DUPLICATE_SUBMISSION" ? "Received" : "Code");
      if (k) counts[k] += 1;
      out.push(cur = { kind, n: k ? counts[k] : null, items: [] });
    }
    cur.items.push(a);
  }
  // number runs and mark the latest of each kind
  for (const k of ["Intake", "Match"]) {
    const runs = out.filter(g => g.kind === k);
    runs.forEach((g, i) => { g.total = runs.length; g.latest = i === runs.length - 1; });
  }
  return out;
}

function runTitle(g) {
  if (g.kind === "Person") return null;
  if (g.kind === "Intake") return g.total > 1 ? `Intake, attempt ${g.n} of ${g.total}` : "Intake";
  if (g.kind === "Match") return g.total > 1 ? `Match run ${g.n} of ${g.total}${g.latest ? " (latest)" : ""}` : "Match run";
  if (g.kind === "Received") return "Received";
  return "Code";
}

function keySentence(g) {
  const pick = g.items.find(a => ["PROCESSING_FINISHED", "PROPOSAL_READY", "HELD_FOR_REVIEW"].includes(a.action))
    || g.items.find(a => a.action === "INVOICE_MATCHED") || g.items[g.items.length - 1];
  return sentence(pick).text;
}

const NEXT = {
  guardrail: "Release or reject it in Review queue › Guardrail.",
  save: "See the reason above; fix the cause, then reprocess (Review queue › Failed).",
  decision: "A person decides in the Review queue.",
  find_po: "Pick the right PO in the invoice case (Which PO is this?) and link it.",
  match: "Waits for the goods receipt; it is matched again automatically when it arrives.",
};

/** "Where it stands": the state, since when, and who must act next. */
export function whereItStands(p) {
  if (!p) return "";
  const stop = p.stages.find(s => s.key === p.stopped_at);
  const tone = p.stop_kind === "exit" ? "bad" : ["held", "waiting"].includes(p.stop_kind) ? "warn" : p.stop_kind === "running" ? "info" : "good";
  const ic = tone === "bad" ? "ban" : tone === "warn" ? "clock" : tone === "info" ? "refresh" : "check";
  const since = p.since ? `since ${fmtTime(p.since)}` : "";
  const po = p.stages.find(s => s.key === "find_po" && s.status === "warning");
  const next = po && p.stop_kind === "held" ? NEXT.find_po : stop ? NEXT[stop.key] : "";
  const cp = (p.checkpoints || []).find(c => c.key === p.stopped_cp);
  return `<div class="callout ${tone} as-stand">${icon(ic)}<div><strong>${esc(p.outcome)}${cp && cp.key !== "decide" ? ` at ${esc(cp.label)}` : ""}
      ${since ? `<span class="muted small" style="font-weight:500"> · ${esc(since)}</span>` : ""}</strong>
    ${stop?.summary ? `<div>${esc(tidy(stop.summary))}</div>` : ""}
    ${next ? `<div class="small" style="margin-top:4px"><b>Next:</b> ${esc(next)}</div>` : ""}</div></div>`;
}

/** The audit log tab. */
export function auditStory(trail, pipeline) {
  if (!trail?.length) return `<div class="muted">No entries yet.</div>`;
  const gs = groups(trail);
  let prev = null;
  const html = gs.map(g => {
    const items = g.items.map(a => { const h = entry(a, prev); prev = a.created_at; return h; }).join("");
    const title = runTitle(g);
    if (!title) return `<ol class="as-list">${items}</ol>`;
    const old = g.total > 1 && !g.latest;
    const when = fmtTime(g.items[0].created_at);
    const head = `<span class="as-run-title">${esc(title)}</span><span class="as-run-when">${esc(when)}</span>`;
    return old
      ? `<details class="as-run old"><summary>${head}<span class="as-run-sum">${keySentence(g)}</span></summary><ol class="as-list">${items}</ol></details>`
      : `<div class="as-run"><div class="as-run-head">${head}</div><ol class="as-list">${items}</ol></div>`;
  }).join("");
  return `${whereItStands(pipeline)}
    <div class="as-legend muted small">${icon("gear")} Code · ${icon("sparkle")} AI model · ${icon("user")} Person — every entry is kept for 7 years.</div>
    <div class="as-story">${html}</div>`;
}
