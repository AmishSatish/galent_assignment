// Small UI components: JSON viewer, tab bar.
import { esc } from "/static/api.js";

function marked(escapedText, highlights) {
  let out = escapedText;
  for (const h of highlights) {
    const needle = esc(JSON.stringify(h).slice(1, -1));
    if (needle.length < 3) continue;
    out = out.split(needle).join(`<mark>${needle}</mark>`);
  }
  return out;
}

function node(value, key, last, depth, hl) {
  const k = key === null ? "" : `<span class="k">${esc(JSON.stringify(String(key)))}</span><span class="p">: </span>`;
  const comma = last ? "" : '<span class="p">,</span>';
  if (value !== null && typeof value === "object") {
    const isArr = Array.isArray(value);
    const entries = isArr ? value.map((v, i) => [i, v]) : Object.entries(value);
    const [open, close] = isArr ? ["[", "]"] : ["{", "}"];
    if (!entries.length) return `<div>${k}<span class="p">${open}${close}</span>${comma}</div>`;
    const preview = isArr ? ` … ${entries.length} items ]` : ` … ${entries.length} keys }`;
    const kids = entries.map(([ck, cv], i) => node(cv, isArr ? null : ck, i === entries.length - 1, depth + 1, hl)).join("");
    return `<div>${k}<details ${depth < 4 ? "open" : ""} data-preview="${esc(preview)}"><summary><span class="p">${open}</span></summary>` +
      `<div class="ind">${kids}</div><span class="p">${close}</span></details>${comma}</div>`;
  }
  let v;
  if (typeof value === "string") v = `<span class="s">${marked(esc(JSON.stringify(value)), hl)}</span>`;
  else if (typeof value === "number") v = `<span class="n">${esc(String(value))}</span>`;
  else if (typeof value === "boolean") v = `<span class="b">${value}</span>`;
  else v = `<span class="z">null</span>`;
  return `<div>${k}${v}${comma}</div>`;
}

/** Collapsible, syntax-coloured JSON. `highlights`: strings to mark (e.g. quoted guardrail evidence). */
export function jsonView(value, highlights = []) {
  const hl = (highlights || []).filter(Boolean);
  return `<div class="json">${node(value, null, true, 0, hl)}</div>`;
}

/** Render a tab bar into `el`; calls onSelect(id). tabs: [{id, label, count?}] */
export function tabBar(el, tabs, active, onSelect) {
  el.innerHTML = tabs.map(t => `<button data-tab="${t.id}" class="${t.id === active ? "active" : ""}">${esc(t.label)}` +
    `${t.count ? ` <span class="n">${t.count}</span>` : ""}</button>`).join("");
  el.querySelectorAll("button").forEach(b => b.addEventListener("click", () => onSelect(b.dataset.tab)));
}

/** The pop-up after an action: what happened, who it was recorded as, and where to go next.
 *  tone: good | bad | warn | info. actions: [{label, href} | {label, primary, onClick}]. Resolves when closed. */
export function resultDialog({ tone = "good", icon: ic = null, title, lines = [], actions = [] }) {
  const ICON = { good: "check", bad: "ban", warn: "pause", info: "help" };
  const dlg = document.createElement("dialog");
  dlg.className = `result-dlg ${tone}`;
  const acts = [...actions, { label: "Close", close: true }];
  dlg.innerHTML = `<div class="rd-icon"><svg class="i"><use href="#i-${ic || ICON[tone]}"/></svg></div>
    <h3>${esc(title)}</h3>${lines.filter(Boolean).map(l => `<p>${l}</p>`).join("")}
    <div class="rd-actions">${acts.map((a, i) => a.href
      ? `<a class="btn ${a.primary ? "" : "secondary"}" href="${esc(a.href)}">${esc(a.label)}</a>`
      : `<button class="btn ${a.primary ? "" : a.close ? "ghost" : "secondary"}" data-i="${i}">${esc(a.label)}</button>`).join("")}</div>`;
  document.body.appendChild(dlg);
  return new Promise(resolve => {
    const finish = (v) => { dlg.close(); dlg.remove(); resolve(v); };
    dlg.querySelectorAll("button[data-i]").forEach(b => b.addEventListener("click", () => {
      const a = acts[+b.dataset.i];
      finish(a.close ? null : a.label);
      a.onClick?.();
    }));
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); finish(null); });
    dlg.showModal();
    dlg.querySelector(".btn:not(.ghost)")?.focus();
  });
}
