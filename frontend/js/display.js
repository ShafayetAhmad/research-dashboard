// Brightness and Screen off. The page never talks to hardware: it asks the backend, which asks the display helper.
// Wake-tap swallow: the overlay goes up BEFORE the off request, and it absorbs every touch event. The first
// touch (after a short guard time) asks for a wake; the overlay stays 400 ms longer so that tap cannot reach a button.
import { ctx, h, postJSON } from "./lib.js";

export const disp = { available: false, local: false, off: false, pct: null, min: 5, reason: "Checking the display helper…" };

const GUARD_MS = 600;        // same guard as the helper: the finger that pressed "Screen off" must not wake it
const HOLD_MS = 400;         // overlay stays this long after a wake so the wake tap cannot press anything
const buttons = {};
let overlayShownAt = 0, waking = false, offPending = false, misses = 0, panelTimer = null, toastTimer = null;
const overlay = () => document.getElementById("sleep-overlay");

function fastPoll() { clearTimeout(refresh.timer); refresh.timer = setTimeout(refresh, 3_000); }   // watch closely while the panel is dark
function showOverlay() { overlay().hidden = false; overlayShownAt = performance.now(); fastPoll(); }
function hideOverlay() { overlay().hidden = true; }

function toast(text) {
  let t = document.getElementById("toast");
  if (!t) { t = h("div", "toast"); t.id = "toast"; t.setAttribute("role", "status"); document.body.append(t); }
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, 6000);
}

function paintButtons() {
  const { bright, off } = buttons;
  if (!bright) return;
  const why = !disp.available ? `Display helper unavailable: ${disp.reason}` : !disp.local ? "Only the screen itself can change this" : "";
  for (const b of [bright, off]) { b.disabled = !!why; b.title = why; b.setAttribute("aria-disabled", String(!!why)); }
}

export async function refresh() {
  let changed = false;
  try {
    const r = await fetch("/api/display", { cache: "no-store" });
    if (!r.ok) throw new Error(String(r.status));
    const d = await r.json();
    misses = d.available ? 0 : misses + 1;   // "helper unreachable" answers count as misses too, so the overlay cannot trap a lit panel
    const next = { available: !!d.available, local: !!d.local, off: !!d.off, pct: d.brightness_pct ?? null, min: d.min_pct ?? 5, reason: d.reason || "" };
    changed = JSON.stringify(next) !== JSON.stringify(disp);
    Object.assign(disp, next);
  } catch {
    misses += 1;
    if (disp.available) { disp.available = false; disp.reason = "backend not responding"; changed = true; }
  }
  const ov = overlay();
  if (disp.available && disp.off && ov.hidden) showOverlay0();             // page loaded or reloaded while the panel is off
  if (!ov.hidden && !waking && !offPending && performance.now() - overlayShownAt > GUARD_MS) {
    // Panel is lit again (touch wake by the helper) or the helper is gone, which also leaves the panel lit.
    if ((disp.available && !disp.off) || (!disp.available && misses >= 2)) setTimeout(hideOverlay, HOLD_MS);
  }
  paintButtons();
  if (changed) ctx.rerender();
  clearTimeout(refresh.timer);
  refresh.timer = setTimeout(refresh, ov.hidden ? 10_000 : 3_000);
}

function showOverlay0() { overlay().hidden = false; overlayShownAt = -Infinity; fastPoll(); }   // already dark: first tap may wake at once

async function wakeFromTap() {
  if (waking || performance.now() - overlayShownAt < GUARD_MS) return;
  waking = true;
  try {
    await postJSON("/api/display/wake", {});
    disp.off = false;
    setTimeout(() => { hideOverlay(); waking = false; refresh(); }, HOLD_MS);
  } catch {
    waking = false;                                                          // keep the overlay: a dark panel must stay reachable
    refresh();
  }
}

async function screenOff() {
  if (!disp.available || !disp.local) return;
  closePanel();
  showOverlay();
  offPending = true;
  try {
    const r = await postJSON("/api/display/off", {});
    disp.off = !!r.off;
  } catch (e) {
    hideOverlay();
    toast(`Screen off failed (${e && e.message ? e.message : "error"}). The display helper refused or is not reachable.`);
    refresh();
  } finally {
    offPending = false;
  }
}

function closePanel() { document.getElementById("bright-panel")?.remove(); clearTimeout(panelTimer); }

function openPanel() {
  if (document.getElementById("bright-panel")) { closePanel(); return; }
  const value = h("span", "num", `${disp.pct ?? "–"}%`);
  const panel = h("div", "bright-panel");
  panel.id = "bright-panel";
  const set = async (pct) => {
    pct = Math.max(disp.min, Math.min(100, pct));
    clearTimeout(panelTimer); panelTimer = setTimeout(closePanel, 8000);
    try { const r = await postJSON("/api/display/brightness", { pct }); disp.pct = r.brightness_pct; value.textContent = `${disp.pct}%`; ctx.rerender(); }
    catch { toast("Brightness change failed."); }
  };
  const mk = (label, fn) => { const b = h("button", null, label); b.addEventListener("click", fn); return b; };
  panel.append(h("div", "row", null, [mk("−", () => set((disp.pct ?? 50) - 10)), value, mk("+", () => set((disp.pct ?? 50) + 10))]),
    h("div", "row", null, [10, 25, 50, 75, 100].map((p) => mk(`${p}`, () => set(p)))));
  document.body.append(panel);
  panelTimer = setTimeout(closePanel, 8000);
}

export function displayButtons() {
  const mk = (label, ico, fn) => {
    const b = h("button", null, null, [h("span", "ico", ico), h("span", null, label)]);
    b.disabled = true; b.addEventListener("click", fn);
    return b;
  };
  buttons.bright = mk("Brightness", "☼", openPanel);
  buttons.off = mk("Screen off", "⏻", screenOff);
  return [buttons.bright, buttons.off];
}

export function initDisplay() {
  const ov = overlay();
  const swallow = (e) => { e.preventDefault(); e.stopPropagation(); };
  ov.addEventListener("pointerdown", (e) => { swallow(e); wakeFromTap(); });
  for (const t of ["pointerup", "click", "mousedown", "mouseup", "touchstart", "touchend", "contextmenu"]) ov.addEventListener(t, swallow, { passive: false });
  refresh();
}
