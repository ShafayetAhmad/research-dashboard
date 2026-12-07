// Shared helpers. Untrusted text only ever reaches the DOM through textContent.
export const ctx = {
  data: null,            // last /api/state
  tz: "UTC",             // replaced by the server's [locale] settings on the first poll
  lang: "en-GB",
  hour12: false,
  csrf: null,
  kiosk: new URLSearchParams(location.search).has("kiosk"),
  ui: { researchTab: "ranked", newsTab: "news", open: null },
  rerender: () => {},
  poll: () => {},
};

export function h(tag, cls, text, kids) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  if (kids) for (const k of kids) if (k) el.append(k);
  return el;
}

export const fmtTime = (ts, secs = false) =>
  new Intl.DateTimeFormat(ctx.lang, { timeZone: ctx.tz, hour: "2-digit", minute: "2-digit", ...(secs ? { second: "2-digit" } : {}), hour12: ctx.hour12 }).format(ts);
export const fmtDate = (ts) =>
  new Intl.DateTimeFormat(ctx.lang, { timeZone: ctx.tz, weekday: "long", day: "numeric", month: "short", year: "numeric" }).format(ts);
export const fmtDay = (ts) =>
  new Intl.DateTimeFormat(ctx.lang, { timeZone: ctx.tz, day: "numeric", month: "short", year: "numeric" }).format(ts);
export const fmtShort = (ts) =>
  new Intl.DateTimeFormat(ctx.lang, { timeZone: ctx.tz, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: ctx.hour12 }).format(ts);
// Wall-clock "HH:MM" text that is already local (for example sunrise from the weather API), in the configured clock style.
export const fmtHHMM = (hhmm) => {
  if (!hhmm || !ctx.hour12) return hhmm;
  const [hh, mm] = hhmm.split(":").map(Number);
  return `${hh % 12 || 12}:${String(mm).padStart(2, "0")} ${hh < 12 ? "AM" : "PM"}`;
};
// A calendar date "YYYY-MM-DD" as a short day and month in the configured language.
export const fmtDayMonth = (isoDate) =>
  new Intl.DateTimeFormat(ctx.lang, { day: "numeric", month: "short", timeZone: "UTC" }).format(new Date(isoDate + "T12:00:00Z"));
export const fmtWeekday = (isoDate) =>
  new Intl.DateTimeFormat(ctx.lang, { weekday: "short", timeZone: "UTC" }).format(new Date(isoDate + "T12:00:00Z"));
export const localISODate = (ts = Date.now()) => new Intl.DateTimeFormat("en-CA", { timeZone: ctx.tz }).format(ts); // YYYY-MM-DD

export function ago(tsSeconds) {
  if (!tsSeconds) return "date unknown";
  const s = Math.max(0, Date.now() / 1000 - tsSeconds);
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function dur(seconds) {
  const m = Math.max(0, Math.round(seconds / 60));
  const hh = Math.floor(m / 60);
  return hh ? `${hh} h ${String(m % 60).padStart(2, "0")} min` : `${m} min`;
}

// ---- cards ----
export function badge(status) { return h("span", `badge ${status}`, status === "fresh" ? "live" : status); }

export function card(title, src, bodyNodes, extraCls = "", note = null) {
  const status = src?.status ?? "off";
  const meta = h("span", "meta");
  if (src) for (const n of [note ? h("span", "dim", `${note} · `) : null, src.updated_at ? h("span", "mono", `updated ${fmtTime(src.updated_at * 1000)} `) : null, badge(status)]) if (n) meta.append(n);
  const cls = status === "stale" || status === "unavailable" ? status : "";
  return h("section", `card ${cls} ${extraCls}`, null, [h("h2", null, title, [meta]), h("div", "body", null, bodyNodes)]);
}

export function notConnected(title, what, label = "not connected") {
  return h("section", "card", null, [h("h2", null, title, [h("span", "meta", null, [h("span", "badge off", label)])]),
    h("div", "empty", null, [h("strong", null, "No data. "), document.createTextNode(what)])]);
}

// A source that exists but has no usable data (never succeeded).
export function unavailableCard(title, src) {
  const why = src?.error ? `Last error: ${src.error}` : "Waiting for the first successful update.";
  return card(title, src, [h("div", "empty", null, [h("strong", null, "No data. "), document.createTextNode(why)])]);
}

// Partial-failure note under a list ("2 of 6 feeds failed").
export function errorsNote(errors) {
  if (!errors || !errors.length) return null;
  return h("div", "empty small", `Could not read: ${errors.map((e) => e.source).join(", ")}.`);
}

// Links: clickable in a normal browser; in the kiosk navigation is blocked, so show the address as text.
export function linkNode(url, label) {
  if (ctx.kiosk) return h("span", "url mono", url);
  const a = h("a", "link", label || url);
  a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
  return a;
}

export function stat(label, value, unit, pct, level) {
  const s = h("div", `stat ${level || ""}`, null, [
    h("div", "label", label),
    h("div", "value num", value == null ? "–" : String(value), unit && value != null ? [h("small", null, ` ${unit}`)] : null),
  ]);
  if (pct != null) { const b = h("div", "bar", null, [h("i")]); b.firstChild.style.setProperty("--p", Math.max(0, Math.min(100, pct))); s.append(b); }
  return s;
}

// ---- network ----
export async function ensureCsrf() {
  if (!ctx.csrf) ctx.csrf = (await (await fetch("/api/session")).json()).csrf;
  return ctx.csrf;
}

export async function postJSON(path, body) {
  // After a backend restart the page's CSRF token is stale. The middleware rejects that request before any handler
  // runs, so one retry with a fresh token cannot apply an action twice. Other 403s (for example "only the screen
  // itself may do this") are real refusals and are not retried.
  let r;
  for (let attempt = 0; attempt < 2; attempt++) {
    const token = await ensureCsrf();
    r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": token }, body: JSON.stringify(body) });
    if (r.status !== 403) break;
    ctx.csrf = null;
    const err = await r.clone().json().catch(() => ({}));
    if (err.error !== "bad csrf token") break;
  }
  if (!r.ok) throw new Error(String(r.status));
  return r.json();
}
