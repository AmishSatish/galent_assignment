// App shell: theme, reviewer chip, review-count badge, collapsible sidebar, mobile menu.
import { api, every, reviewer } from "/static/api.js";

// theme
const themeBtn = document.getElementById("theme-btn");
function paintThemeIcon() {
  const dark = document.documentElement.dataset.theme === "dark";
  themeBtn.innerHTML = `<svg class="i"><use href="#i-${dark ? "sun" : "moon"}"/></svg>`;
}
themeBtn.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("orvane.theme", next);
  paintThemeIcon();
  window.dispatchEvent(new Event("themechange"));
});
paintThemeIcon();

// reviewer chip
const who = document.getElementById("who-btn");
function paintWho(name) {
  who.classList.toggle("unset", !name);
  document.getElementById("who-name").textContent = name || "Set your name";
  document.getElementById("who-avatar").textContent = name
    ? name.split(/\s+/).map(p => p[0]).join("").slice(0, 2).toUpperCase() : "?";
}
who.addEventListener("click", () => reviewer.ask());
reviewer.onChange(paintWho);
paintWho(reviewer.get());

// review count
const countEl = document.getElementById("nav-review-count");
async function refreshCount() {
  const s = await api.get("/api/v1/stats");
  const held = Object.values(s.review_by_reason || {}).reduce((a, b) => a + b, 0) + (s.invoices_awaiting || 0) + (s.failed_open || 0) + (s.alerts_open || 0);
  countEl.textContent = held ? String(held) : "";
  countEl.title = `${s.invoices_awaiting || 0} invoices awaiting a decision · ${held - (s.invoices_awaiting || 0)} documents held for review · ${s.open_signals} open risk signals`;
}
refreshCount().catch(() => {});
every(refreshCount);

// menu button: on desktop it collapses the sidebar to an icon strip (remembered in this browser; the
// <head> script applies it before first paint); on small screens it slides the sidebar in.
const sidebar = document.getElementById("sidebar"), menuBtn = document.getElementById("menu-btn");
const root = document.documentElement, small = matchMedia("(max-width: 860px)");
function paintMenuBtn() {
  const label = small.matches ? "Menu" : root.classList.contains("side-collapsed") ? "Expand menu" : "Collapse menu";
  menuBtn.setAttribute("aria-label", label);
  menuBtn.title = label;
  menuBtn.setAttribute("aria-expanded", String(small.matches ? sidebar.classList.contains("open") : !root.classList.contains("side-collapsed")));
}
menuBtn.addEventListener("click", () => {
  if (small.matches) sidebar.classList.toggle("open");
  else {
    const collapsed = root.classList.toggle("side-collapsed");
    localStorage.setItem("orvane.sidebar", collapsed ? "collapsed" : "expanded");
    setTimeout(() => window.dispatchEvent(new Event("resize")), 220);   // charts re-measure once the width settles
  }
  paintMenuBtn();
});
document.addEventListener("click", e => {
  if (sidebar.classList.contains("open") && !e.target.closest("#sidebar, #menu-btn")) { sidebar.classList.remove("open"); paintMenuBtn(); }
});
small.addEventListener("change", paintMenuBtn);
paintMenuBtn();
