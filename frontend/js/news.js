import { ctx, h, card, unavailableCard, errorsNote, ago } from "./lib.js";
import { readButton } from "./reader.js";

function row(it, extra) {
  return h("div", "item news", null, [
    h("div", "rowtitle", it.title),
    h("div", "dim small", `${it.source} · ${ago(it.ts)}${extra ? ` · ${extra}` : ""}`),
    readButton(it, "Read"),
  ]);
}

export function pageNews(d) {
  const t = ctx.ui.newsTab;
  const mk = ([id, label]) => { const b = h("button", null, label); b.setAttribute("aria-pressed", String(id === t)); b.addEventListener("click", () => { ctx.ui.newsTab = id; ctx.rerender(); }); return b; };
  const nodes = [h("div", "tabs", null, [["news", "News"], ["ai", "AI & tech"]].map(mk))];
  if (t === "news") {
    const src = d.sources.news;
    if (!src?.data) return [...nodes, unavailableCard("News", src)];
    for (const cat of src.data.categories) {
      nodes.push(card(cat.label, src, cat.items.length ? cat.items.map((i) => row(i)) : [h("div", "empty", `No items from the last ${src.data.max_age_hours ?? 48} hours.`)]));
    }
    nodes.push(errorsNote(src.data.errors));
  } else {
    const src = d.sources.aitech;
    if (!src?.data) return [...nodes, unavailableCard("AI & tech", src)];
    nodes.push(card("Lab and project posts", src, src.data.items.length ? src.data.items.map((i) => row(i)) : [h("div", "empty", "No recent posts.")]));
    nodes.push(card(`Hacker News (score ≥ ${src.data.hn_min_score ?? 150})`, src, src.data.hn.length ? src.data.hn.map((i) => row(i, `${i.score} points`)) : [h("div", "empty", "Nothing above the threshold.")]));
    nodes.push(errorsNote(src.data.errors));
  }
  return nodes;
}
