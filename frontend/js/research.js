import { ctx, h, card, unavailableCard, errorsNote, ago, fmtDay, postJSON } from "./lib.js";
import { readButton } from "./reader.js";

async function toggleSave(p, saved) {
  try {
    const r = await postJSON("/api/papers", { id: p.id, action: saved ? "unsave" : "save" });
    ctx.data.saved_ids = r.saved_ids;
    ctx.rerender();
  } catch { ctx.poll(); }
}

function chips(list) { return h("div", "chips", null, list.map((k) => h("span", "chip", k))); }

// One paper. `compact` = single line for Home.
export function paperRow(p, d, { compact = false } = {}) {
  const saved = d.saved_ids.includes(p.id);
  const open = ctx.ui.open === p.id && !compact;
  const meta = [p.source, p.venue && p.venue !== p.source ? p.venue : null, p.ts ? fmtDay(p.ts * 1000) : "date unknown"].filter(Boolean).join(" · ");
  const head = h("div", "rowhead", null, [
    h("div", "rowtitle", p.title),
    h("div", "dim small", meta),
    p.tier && !compact ? h("span", `badge tier t${p.tier}`, `T${p.tier}`) : null,
  ]);
  const row = h("div", `item${open ? " open" : ""}`, null, [head]);
  if (compact) row.append(readButton(p, "Read"));
  if (!compact) head.addEventListener("click", () => { ctx.ui.open = open ? null : p.id; ctx.rerender(); });
  if (open) {
    row.append(
      h("div", "src-label", "Source text (as published)"),
      p.authors?.length ? h("div", "dim", p.authors.join(", ")) : null,
      p.abstract ? h("p", "abstract", p.abstract) : h("p", "empty", "No abstract provided by the source."),
      p.matched?.length ? chips(p.matched) : null,
      p.also?.length ? h("div", "dim small", `Also found in: ${p.also.join(", ")}`) : null,
      h("div", "row", null, [readButton(p, "Read original"), h("button", null, saved ? "★ Saved" : "☆ Save", null)]),
    );
    row.querySelector("button").setAttribute("aria-pressed", String(saved));
    row.querySelector("button").addEventListener("click", () => toggleSave(p, saved));
  }
  return row;
}

function tabs(current, options, onPick) {
  return h("div", "tabs", null, options.map(([id, label]) => {
    const b = h("button", null, label);
    b.setAttribute("aria-pressed", String(id === current));
    b.addEventListener("click", () => onPick(id));
    return b;
  }));
}

function opportunityRow(o) {
  const open = ctx.ui.open === o.id;
  const kind = { funding: "Funding", position: "Position", cfp: "Call for papers" }[o.kind] || o.kind;
  const old = o.ts && (Date.now() / 1000 - o.ts) > 45 * 86400;
  const row = h("div", `item${open ? " open" : ""}`, null, [h("div", "rowhead", null, [
    h("div", "rowtitle", o.title), h("div", "dim small", `${kind} · ${o.source} · ${o.ts ? fmtDay(o.ts * 1000) : "date unknown"}${old ? " · may have closed" : ""}`)])]);
  row.firstChild.addEventListener("click", () => { ctx.ui.open = open ? null : o.id; ctx.rerender(); });
  if (open) {
    row.append(
      h("div", "src-label", "Source text (as published)"),
      o.summary ? h("p", "abstract", o.summary) : null,
      o.event_dates ? h("div", null, `Event dates: ${o.event_dates}${o.location ? ` · ${o.location}` : ""}`) : null,
      o.eligibility ? h("div", "dim", `Eligibility, quoted from source: “${o.eligibility}”`) : null,
      h("div", "empty small", `Deadline: ${o.deadline_note}`),
      o.ts && (Date.now() / 1000 - o.ts) > 45 * 86400 ? h("div", "warnline", `Posted ${ago(o.ts)}. It may have closed. Check the original page.`) : null,
      h("div", "row", null, [readButton(o, "Read original")]),
    );
  }
  return row;
}

let savedCache = null;

export function pageResearch(d) {
  const t = ctx.ui.researchTab;
  const nodes = [tabs(t, [["ranked", "Papers"], ["saved", `Saved (${d.saved_ids.length})`], ["opps", "Opportunities"]],
    (id) => { ctx.ui.researchTab = id; ctx.ui.open = null; savedCache = null; ctx.rerender(); })];
  if (t === "ranked") {
    const src = d.sources.research;
    if (!src?.data) return [...nodes, unavailableCard("Research", src)];
    nodes.push(card("Ranked by topic match", src, [
      ...src.data.items.slice(0, 15).map((p) => paperRow(p, d)),
      errorsNote(src.data.errors),
      h("div", "empty small", src.data.note),
    ]));
  } else if (t === "saved") {
    if (savedCache === null) {
      savedCache = "loading";
      fetch("/api/saved").then((r) => r.json()).then((j) => { savedCache = j.items; ctx.rerender(); }).catch(() => { savedCache = []; ctx.rerender(); });
    }
    const list = Array.isArray(savedCache) ? savedCache : [];
    const bib = ctx.kiosk ? null : (() => { const a = h("a", "link", "Download BibTeX"); a.href = "/api/saved.bib"; return a; })();
    nodes.push(h("section", "card", null, [h("h2", null, "Reading list"), ...(list.length ? list.map((p) => paperRow(p, d)) : [h("div", "empty", savedCache === "loading" ? "Loading…" : "Nothing saved yet. Open a paper and tap Save.")]), bib]));
  } else {
    const src = d.sources.opportunities;
    if (!src?.data) return [...nodes, unavailableCard("Opportunities", src)];
    nodes.push(card("Funding, positions and calls", src, [
      h("div", "empty small", "Deadlines are shown only when a source states them. These feeds do not, so check each original page."),
      ...src.data.items.slice(0, 15).map(opportunityRow), errorsNote(src.data.errors)]));
  }
  return nodes;
}
