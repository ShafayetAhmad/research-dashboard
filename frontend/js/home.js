import { ctx, h, card, postJSON, notConnected, unavailableCard, fmtTime, fmtHHMM, fmtWeekday, dur, localISODate, ago } from "./lib.js";
import { hostCard } from "./server.js";
import { paperRow } from "./research.js";
import { readButton } from "./reader.js";
import { calendarCard, mailCard } from "./google.js";

const PRAYERS = [["fajr", "Fajr"], ["dhuhr", "Dhuhr"], ["asr", "Asr"], ["maghrib", "Maghrib"], ["isha", "Isha"]];

// Next prayer from the computed days. Returns null if the data does not cover today (then we say so, never guess).
export function nextPrayer(days, nowMs = Date.now()) {
  const today = days?.find((d) => d.date === localISODate(nowMs));
  if (!today) return null;
  const idx = days.indexOf(today);
  const upcoming = [];
  for (const d of days.slice(idx)) for (const [k, label] of PRAYERS) upcoming.push({ key: k, label, at: d[k] * 1000 });
  const next = upcoming.find((p) => p.at > nowMs);
  return next ? { ...next, today } : null;
}

export function prayerCard(d) {
  const src = d.sources.prayer;
  if (!src) return null;                       // module not enabled
  if (!src.data) return unavailableCard("Prayer times", src);
  const np = nextPrayer(src.data.days);
  if (!np) return card("Prayer times", { ...src, status: "stale" }, [h("div", "empty", "The computed times do not cover today. Waiting for the next update.")]);
  const row = h("div", "prayers", null, [
    ["sunrise", "Sunrise"], ...PRAYERS,
  ].sort((a, b) => np.today[a[0]] - np.today[b[0]]).map(([k, label]) => {
    const cell = h("div", "pt" + (k === np.key && np.at / 1000 === np.today[k] ? " next" : ""), null, [
      h("div", "label", label), h("div", "num", fmtTime(np.today[k] * 1000)),
    ]);
    return cell;
  }));
  const head = h("div", "next", null, [
    h("div", "label", "Next prayer"),
    h("div", "nextname", np.label), h("div", "nextin num"),
  ]);
  head.children[1].id = "next-prayer-name"; head.children[2].id = "next-prayer-in";
  return card("Prayer times", src, [head, row], "focus-keep", "calculated, not a mosque timetable");
}

export function tickPrayer() {
  const el = document.getElementById("next-prayer-in");
  if (!el || !ctx.data?.sources.prayer?.data) return;
  const np = nextPrayer(ctx.data.sources.prayer.data.days);
  if (!np) return;
  const name = document.getElementById("next-prayer-name");
  if (name.textContent !== np.label) name.textContent = np.label;
  const txt = `in ${dur((np.at - Date.now()) / 1000)} · ${fmtTime(np.at)}`;
  if (el.textContent !== txt) el.textContent = txt;
}

export function weatherCard(d) {
  const src = d.sources.weather;
  if (!src) return null;                       // module not enabled
  if (!src.data) return unavailableCard("Weather", src);
  const w = src.data, day0 = w.days[0], r = (v) => (v != null ? Math.round(v) : "–");
  const cur = h("div", "wnow", null, [
    h("div", "wtemp num", `${r(w.temp)}°`),
    h("div", null, null, [h("div", "wsum", w.summary || ""),
      h("div", "dim", `Feels ${r(w.feels)}° · wind ${r(w.wind)} ${w.units?.wind ?? ""}`)]),
  ]);
  const hm = (v) => (v ? fmtHHMM(v.slice(11, 16)) : "–");
  const sun = day0 ? h("div", "dim", `Sunrise ${hm(day0.sunrise)} · Sunset ${hm(day0.sunset)}`) : null;
  const days = h("div", "wdays", null, w.days.slice(0, 4).map((x, i) => h("div", "wd", null, [
    h("div", "label", i === 0 ? "Today" : fmtWeekday(x.date)),
    h("div", "num", `${r(x.max)}° / ${r(x.min)}°`),
    h("div", "label", x.rain_pct != null ? `${Math.round(x.rain_pct)}% rain` : ""),
  ])));
  return card(w.label ? `Weather · ${w.label}` : "Weather", src, [cur, sun, days], "", w.attribution);
}

export function todayCard(d) {
  const open = d.tasks.filter((t) => !t.done).slice(0, 5);
  const body = [open.length ? h("ul", "tasklist private", null, open.map((t) => h("li", null, t.text))) : h("div", "empty", "No open tasks.")];
  const meta = h("span", "meta", null, [d.sources.calendar ? null : h("span", "dim", "calendar not connected · "), h("span", "badge off", "local tasks")]);
  return h("section", "card", null, [h("h2", null, "Today", [meta]), h("div", "body", null, body)]);
}

export function papersCard(d) {
  const src = d.sources.research;
  if (!src) return null;
  if (!src.data) return unavailableCard("Top papers", src);
  const items = src.data.items.slice(0, 3);
  return card("Top papers", src, items.map((p) => paperRow(p, d, { compact: true })), "compact-list");
}

export function headlinesCard(d) {
  const src = d.sources.news;
  if (!src) return null;
  if (!src.data) return unavailableCard("Headlines", src);
  const rows = [];
  const ids = src.data.home_categories ?? src.data.categories.slice(0, 2).map((c) => c.id);
  for (const id of ids) {
    const cat = src.data.categories.find((c) => c.id === id);
    const it = cat?.items[0];
    if (it) rows.push(h("div", "headline", null, [h("div", null, it.title), h("div", "dim small", `${it.source} · ${ago(it.ts)}`), readButton(it, "Read")]));
  }
  return card("Headlines", src, rows.length ? rows : [h("div", "empty", "No recent headlines.")]);
}

export function pageHome(d) {
  const clock = h("section", "card clock focus-keep", null, [h("div", "time num"), h("div", "date")]);
  clock.firstChild.id = "clock-time"; clock.lastChild.id = "clock-date";
  const host = d.sources.host;
  const leave = d.settings.mode !== "focus" ? null : (() => {
    const b = h("button", null, "Leave focus mode");
    b.addEventListener("click", async () => {
      try { ctx.data.settings = await postJSON("/api/settings", { mode: "home" }); ctx.rerender(); } catch { ctx.poll(); }
    });
    return h("section", "card focus-keep", null, [b]);
  })();
  return [clock, weatherCard(d), leave, prayerCard(d), calendarCard(d, { compact: true }), todayCard(d),
    !host ? null : host.data ? hostCard(host, false) : notConnected("Server", "Host metrics have not arrived yet."),
    papersCard(d), headlinesCard(d), mailCard(d, { compact: true })];
}
