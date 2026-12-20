// Pipeline map: a row of checkpoints. Fill = who does the work (violet: a model was called; grey: code;
// amber: a person). The corner mark = what happened. Routes out of a checkpoint (rejected, held, shortcut)
// hang under it; the one this record took is coloured. Clicking a checkpoint opens its steps below.
import { esc, fmtTime, icon, usd } from "/static/api.js";
import { modelName, tidy } from "/static/audit_story.js";

const MARK = {
  passed: "check", warning: "alert", failed: "x", exit: "x", held: "pause", waiting: "clock", running: "refresh",
};
const WORD = {
  passed: "Passed", warning: "Issues", failed: "Failed", exit: "Stopped", held: "Waiting for a person",
  waiting: "Waiting", running: "In progress", skipped: "Not needed", not_reached: "Not reached", pending: "Not yet",
};
const UNUSED = new Set(["skipped", "not_reached", "pending"]);
const BR_ICON = { exit: "x", pause: "pause", shortcut: "arrow-right" };
const maps = new Map();          // map id -> pipeline data, for the detail box
let seq = 0;

const cpOf = (p, key) => (p.checkpoints || []).find(c => c.key === key);

/** The AI indicator: a dot in the headline's top-right corner. */
export function aiDot(p) {
  const calls = p.ai_calls || [];
  const failed = calls.filter(c => !c.ok);
  if (!calls.length) return `<span class="ai-dot none" title="No AI model was called"><span class="d"></span>No AI</span>`;
  const tip = calls.map(c => `${c.label} · ${modelName(c.model)}${c.ok ? (c.cost_usd != null ? ` · ${usd(c.cost_usd)}` : "") : ` · failed: ${c.reason || "error"}`}`).join("\n");
  return `<span class="ai-dot ${failed.length ? "bad" : "on"}" title="${esc(tip)}">
    <span class="d">${failed.length ? icon("x") : ""}</span>${failed.length ? "AI failed" : "AI"} <b>${calls.length}</b></span>`;
}

function headline(p) {
  const cp = cpOf(p, p.stopped_cp);
  const tone = p.stop_kind === "exit" ? "bad" : ["held", "waiting"].includes(p.stop_kind) ? "warn" : "good";
  const where = cp && cp.key !== "decide" ? ` · at ${cp.label}` : "";
  return `<div class="pf-head ${tone}" title="${esc(p.since ? `Since ${fmtTime(p.since)}` : "")}">
    <span><b>${esc(p.outcome)}</b>${esc(where)}</span>${aiDot(p)}</div>`;
}

function box(c, sel, next) {
  const used = !UNUSED.has(c.status);
  const mark = MARK[c.status];
  const tip = `${c.label} · ${WORD[c.status] || ""}${c.summary ? `\n${tidy(c.summary)}` : ""}`;
  const flow = next && !UNUSED.has(next.status) ? "on" : "off";
  return `<li class="pf-cp a-${c.actor} s-${c.status} ${used ? "used" : "unused"} ${c.key === sel ? "sel" : ""} f-${flow}">
    <button type="button" data-cp="${esc(c.key)}" title="${esc(tip)}" aria-label="${esc(`${c.label}: ${WORD[c.status] || ""}`)}">
      <span class="pf-t">${esc(c.label)}</span><span class="pf-s">${esc(c.who)}</span>
      ${mark ? `<span class="pf-mark">${icon(mark)}</span>` : ""}${c.signals?.length ? `<span class="pf-sig" title="High risk signal">${icon("alert")}</span>` : ""}
    </button>
    ${c.branches?.length ? `<div class="pf-brs">${c.branches.map(b => `<span class="pf-br ${b.kind} ${b.taken ? "taken" : ""}">${icon(BR_ICON[b.kind])}<span>${esc(b.label)}${b.note ? `<small title="${esc(b.note)}">${esc(b.note.split(" by ")[0])}</small>` : ""}</span></span>`).join("")}</div>` : ""}
  </li>`;
}

/** The box under the map: one checkpoint, its steps, and the audit entries behind them. */
function detail(p, c) {
  if (!c) return "";
  const steps = c.steps.map(k => p.stages.find(s => s.key === k)).filter(Boolean);
  const rows = steps.map(s => {
    const unused = UNUSED.has(s.status);
    const ai = s.actor === "AI" && !unused && s.events?.length;
    const person = s.events?.filter(e => e.actor_type === "HUMAN").pop();
    const tag = ai ? `<span class="pf-tag ai">${icon("sparkle")}${esc(modelName(s.model))}${Number(s.cost_usd) > 0 ? ` · ${usd(s.cost_usd)}` : ""}</span>`
      : person ? `<span class="pf-tag person">${icon("user")}${esc(person.actor_id)}</span>` : "";
    const sum = tidy(s.summary) || (unused ? WORD[s.status] : "");
    return `<li class="s-${s.status} ${unused ? "unused" : ""}"><span class="pf-m">${MARK[s.status] ? icon(MARK[s.status]) : ""}</span>
      <span class="pf-l">${esc(c.step_labels?.[s.key] || s.label)}</span>${tag}<span class="pf-x">${esc(sum)}</span></li>`;
  }).join("");
  const sigs = (c.signals || []).map(g => `<div class="pf-alert">${icon("alert")}<span><b>${esc(String(g.code).replaceAll("_", " ").toLowerCase())}</b> · ${esc(g.explanation || "")}</span></div>`).join("");
  return `<div class="pf-detail s-${c.status}">
    <div class="pf-dh"><b>${esc(c.label)}</b><span class="pf-pill">${esc(WORD[c.status] || "")}</span>${c.at ? `<span class="pf-when">${esc(fmtTime(c.at))}</span>` : ""}</div>
    ${sigs}<ul class="pf-steps">${rows}</ul>
  </div>`;
}

function defaultCp(p) {
  if (p.stopped_cp) return p.stopped_cp;
  const used = (p.checkpoints || []).filter(c => !UNUSED.has(c.status));
  return (used[used.length - 1] || p.checkpoints?.[0])?.key;
}

/** The map. `selected` picks the open checkpoint (default: where the record stopped). */
export function pipelineMap(p, { selected = null } = {}) {
  if (!p?.checkpoints) return "";
  const id = `pm${++seq}`;
  maps.set(id, p);
  if (maps.size > 40) maps.delete(maps.keys().next().value);
  const cps = p.checkpoints;
  const sel = selected && cps.some(c => c.key === selected) ? selected : defaultCp(p);
  return `<div class="pf" data-pm="${id}">${headline(p)}
    <ol class="pf-row" style="--n:${cps.length}">${cps.map((c, i) => box(c, sel, cps[i + 1])).join("")}</ol>
    <div class="pf-dwrap">${detail(p, cpOf(p, sel))}</div></div>`;
}

/** Clicking a checkpoint opens it below. `onSelect(key)` lets the caller remember the choice across refreshes. */
export function wirePipeline(root, _unused, onSelect) {
  root.querySelectorAll(".pf[data-pm]").forEach(pm => {
    const p = maps.get(pm.dataset.pm);
    pm.querySelectorAll(".pf-cp button[data-cp]").forEach(b => b.addEventListener("click", () => {
      const key = b.dataset.cp;
      pm.querySelectorAll(".pf-cp").forEach(n => n.classList.toggle("sel", n.querySelector("button")?.dataset.cp === key));
      const box = pm.querySelector(".pf-dwrap");
      if (box && p) box.innerHTML = detail(p, cpOf(p, key));
      onSelect?.(key);
    }));
  });
}
