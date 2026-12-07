// Dashboard shell: routing, polling, navigation. Pages live in their own modules.
import { ctx, h, fmtTime, fmtDate } from "./lib.js";
import { pageHome, tickPrayer } from "./home.js";
import { pageResearch } from "./research.js";
import { pageNews } from "./news.js";
import { pageTasks } from "./tasks.js";
import { pageServer } from "./server.js";
import { pageSettings } from "./settings.js";
import { displayButtons, initDisplay } from "./display.js";

const POLL_MS = 10_000;
const PAGES = [
  { id: "home", label: "Home", ico: "⌂", render: pageHome },
  { id: "research", label: "Research", ico: "✎", render: pageResearch },
  { id: "news", label: "News", ico: "☰", render: pageNews },
  { id: "tasks", label: "Tasks", ico: "✓", render: pageTasks },
  { id: "server", label: "Server", ico: "▤", render: pageServer },
  { id: "settings", label: "Settings", ico: "⚙", render: pageSettings },
];
const byId = Object.fromEntries(PAGES.map((p) => [p.id, p]));
const net = { lastOk: null, failures: 0, signature: "" };
let page = "home";

function buildNav() {
  const nav = document.getElementById("nav");
  nav.replaceChildren();
  for (const p of PAGES) {
    const b = h("button", null, null, [h("span", "ico", p.ico), h("span", null, p.label)]);
    b.dataset.page = p.id;
    b.addEventListener("click", () => { ctx.ui.open = null; location.hash = p.id; });
    nav.append(b);
  }
  nav.append(h("span", "sep"));
  nav.append(...displayButtons());
}

function render() {
  const d = ctx.data;
  const main = document.getElementById("page");
  const scroll = main.scrollTop;
  document.body.dataset.page = page;
  document.body.classList.toggle("privacy", !!d?.settings.privacy);
  document.body.classList.remove("mode-home", "mode-focus", "mode-night");
  document.body.classList.add(`mode-${d?.settings.mode || "home"}`);
  for (const b of document.querySelectorAll("#nav button[data-page]")) {
    if (b.dataset.page === page) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  if (!d) { main.replaceChildren(h("section", "card", null, [h("div", "empty", "Waiting for the first response from the backend.")])); return; }
  main.replaceChildren(...byId[page].render(d).filter(Boolean));
  main.scrollTop = scroll;
  tick();
}

function tick() {
  const t = document.getElementById("clock-time"), dt = document.getElementById("clock-date");
  if (t) {
    const now = Date.now(), txt = fmtTime(now), dd = fmtDate(now);
    if (t.textContent !== txt) t.textContent = txt;
    if (dt.textContent !== dd) dt.textContent = dd;
  }
  tickPrayer();
}

function banner() {
  const el = document.getElementById("banner");
  if (net.failures === 0) { el.hidden = true; return; }
  el.hidden = false;
  el.className = "banner" + (net.failures < 3 ? " warn" : "");
  el.textContent = net.lastOk
    ? `Backend not responding. Data below is from ${fmtTime(net.lastOk)} and may be out of date.`
    : "Backend not responding. No data yet.";
}

// Re-render only when something visible changed (keeps scroll position and open items steady).
function signature(d) {
  return JSON.stringify([Object.entries(d.sources).map(([k, s]) => [k, s.updated_at, s.status, s.error]), d.settings, d.saved_ids, d.tasks, Math.floor(Date.now() / 60000)]);
}

async function poll() {
  clearTimeout(poll.timer);
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    if (!r.ok) throw new Error(String(r.status));
    ctx.data = await r.json();
    ctx.tz = ctx.data.timezone || ctx.tz;
    if (ctx.data.locale) {
      ctx.lang = ctx.data.locale.language || ctx.lang;
      ctx.hour12 = !!ctx.data.locale.hour12;
      document.documentElement.lang = ctx.lang;
    }
    net.lastOk = Date.now(); net.failures = 0;
  } catch {
    net.failures += 1;
  }
  banner();
  if (ctx.data) {
    const sig = signature(ctx.data);
    if (sig !== net.signature) { net.signature = sig; render(); }
  } else render();
  poll.timer = setTimeout(poll, net.failures ? Math.min(60_000, POLL_MS * 2 ** (net.failures - 1)) : POLL_MS);
}

ctx.rerender = render;
ctx.poll = poll;

function route() {
  const [id, sub] = location.hash.slice(1).split(":");
  page = byId[id] ? id : "home";
  if (page === "research" && ["ranked", "saved", "opps"].includes(sub)) ctx.ui.researchTab = sub;
  if (page === "news" && ["news", "ai"].includes(sub)) ctx.ui.newsTab = sub;
  render();
}

buildNav();
initDisplay();
window.addEventListener("hashchange", route);
setInterval(tick, 1000);
route();
poll();
