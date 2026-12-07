// Google cards (Calendar, Gmail, Tasks). Read-only. Details are hidden until someone taps "Show details".
// Hidden means NOT RENDERED: the text is replaced by a neutral word, not blurred, so nothing readable is in the page.
import { ctx, h, card, notConnected, unavailableCard, fmtTime, fmtShort, fmtDayMonth, ago, localISODate } from "./lib.js";

const REVEAL_MS = 30_000;
let timer = null;

export const revealed = () => (ctx.ui.revealUntil || 0) > Date.now();

function setReveal(on) {
  clearTimeout(timer);
  ctx.ui.revealUntil = on ? Date.now() + REVEAL_MS : 0;
  if (on) timer = setTimeout(() => { ctx.ui.revealUntil = 0; ctx.rerender(); }, REVEAL_MS + 50);
  ctx.rerender();
}

function revealButton() {
  const on = revealed();
  const b = h("button", "reveal", on ? "Hide details now" : "Show details for 30 s");
  b.setAttribute("aria-pressed", String(on));
  b.addEventListener("click", () => setReveal(!on));
  return b;
}

// A missing source means the module is not enabled. A source with no data yet gets a plain next step, not a stack trace.
function noData(title, src) {
  const err = src?.error || "";
  if (err.includes("Google not connected"))
    return card(title, src, [h("div", "empty", null, [h("strong", null, "Google not connected. "), document.createTextNode("Sign-in has not been set up on this machine.")])]);
  if (err.includes("sign in again"))
    return card(title, src, [h("div", "empty", null, [h("strong", null, "Google: sign in again. "), document.createTextNode("Google no longer accepts the saved sign-in. Run scripts/google-auth.py --force.")])]);
  return unavailableCard(title, src);
}

const dayKey = (secs) => localISODate(secs * 1000);

function eventRow(e, show) {
  const when = e.all_day ? "All day" : `${fmtTime(e.start * 1000)}–${fmtTime(e.end * 1000)}`;
  const kids = [h("div", "ev-when num", when), h("div", "ev-what", null, [
    h("div", show ? "private" : "dim", show ? e.title : "Event"),
    show && e.place ? h("div", "dim small private", e.place) : null,
  ])];
  if (e.deadline) kids.push(h("span", "tag", "Deadline"));
  return h("div", "ev", null, kids);
}

export function calendarCard(d, { compact = false } = {}) {
  const src = d.sources.calendar;
  if (!src) return null;
  if (!src.data) return noData("Calendar", src);
  const show = revealed(), c = src.data;
  const today = c.today.slice(0, compact ? 4 : 20);
  const body = [
    h("div", "label", `Today · ${c.today.length} ${c.today.length === 1 ? "event" : "events"}`),
    ...(today.length ? today.map((e) => eventRow(e, show)) : [h("div", "empty", "Nothing on today.")]),
  ];
  if (c.today.length > today.length) body.push(h("div", "dim small", `+${c.today.length - today.length} more today`));
  const up = c.upcoming.slice(0, compact ? 3 : 12);
  if (up.length) {
    body.push(h("div", "label gap", "Coming up"));
    for (const e of up) body.push(h("div", "ev", null, [
      h("div", "ev-when num", e.all_day ? fmtShort(e.start * 1000).split(",")[0] : fmtShort(e.start * 1000)),
      h("div", "ev-what", null, [h("div", show ? "private" : "dim", show ? e.title : "Event")]),
      e.deadline ? h("span", "tag", "Deadline") : null,
    ]));
  }
  if (c.calendars_failed) body.push(h("div", "empty small", `${c.calendars_failed} of ${c.calendars} calendars could not be read.`));
  body.push(revealButton());
  return card("Calendar", src, body, "gcard");
}

export function mailCard(d, { compact = false } = {}) {
  const src = d.sources.gmail;
  if (!src) return null;
  if (!src.data) return noData("Gmail", src);
  const show = revealed(), m = src.data;
  const items = m.important.slice(0, compact ? 3 : 5);
  const body = [
    h("div", "mailcount", null, [h("span", "num big", String(m.unread)), h("span", "dim", " unread in Inbox")]),
    h("div", "label", `${m.important.length} important and unread`),
    ...(items.length ? items.map((x) => h("div", "headline", null, [
      h("div", show ? "private" : "dim", show ? x.subject : "Message"),
      h("div", "dim small", null, [h("span", show ? "private" : null, show ? x.from : "Sender hidden"), document.createTextNode(` · ${ago(x.ts)}`)]),
    ])) : [h("div", "empty", "No important unread messages.")]),
    revealButton(),
  ];
  return card("Gmail", src, body, "gcard");
}

export function googleTasksCard(d, { compact = false } = {}) {
  const src = d.sources.gtasks;
  if (!src) return null;
  if (!src.data) return noData("Google Tasks", src);
  const show = revealed(), t = src.data, today = localISODate();
  const items = t.tasks.slice(0, compact ? 4 : 30);
  const body = [
    h("div", "dim", `${t.total} open · ${t.overdue} overdue · ${t.due_today} due today`),
    ...(items.length ? items.map((x) => h("div", "ev", null, [
      h("div", `ev-when num${x.due && x.due < today ? " late" : ""}`, x.due ? (x.due === today ? "Today" : fmtDayMonth(x.due)) : "No date"),
      h("div", "ev-what", null, [h("div", show ? "private" : "dim", show ? x.title : "Task")]),
    ])) : [h("div", "empty", "No open Google tasks.")]),
    revealButton(),
  ];
  return card("Google Tasks", src, body, "gcard");
}

// Whole-Google fallback for pages that always show the section.
export function googleMissing() {
  return notConnected("Google Calendar, Gmail, Tasks", "These modules are not enabled in the configuration.", "off");
}
