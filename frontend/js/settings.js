import { ctx, h, badge, fmtTime, postJSON } from "./lib.js";
import { disp } from "./display.js";

async function setSetting(body) {
  try { ctx.data.settings = await postJSON("/api/settings", body); ctx.rerender(); } catch { ctx.poll(); }
}

export function pageSettings(d) {
  const rows = Object.entries(d.sources).map(([name, s]) => h("tr", null, null, [
    h("td", "mono", name), h("td", null, null, [badge(s.status)]),
    h("td", "mono", s.updated_at ? fmtTime(s.updated_at * 1000, true) : "never"),
    h("td", "small", s.error || ""),
  ]));
  const privacy = h("button", null, d.settings.privacy ? "On" : "Off");
  privacy.setAttribute("aria-pressed", String(d.settings.privacy));
  privacy.addEventListener("click", () => setSetting({ privacy: !d.settings.privacy }));
  const modes = h("div", "row", null, ["home", "focus", "night"].map((m) => {
    const b = h("button", null, m[0].toUpperCase() + m.slice(1));
    b.setAttribute("aria-pressed", String(d.settings.mode === m));
    b.addEventListener("click", () => setSetting({ mode: m }));
    return b;
  }));
  return [
    h("section", "card", null, [h("h2", null, "Display"),
      h("div", "row", null, [h("span", null, "Hide private details"), privacy]),
      h("div", null, "Mode"), modes,
      h("p", disp.available ? "dim" : "empty", disp.available
        ? `Display helper running. Brightness ${disp.pct}%${disp.local ? "" : " (view only from here)"}.`
        : `Brightness and Screen off are unavailable: ${disp.reason}.`),
      (() => { const b = h("button", null, "Touch test (four corners)"); b.addEventListener("click", () => { location.href = "/touchtest.html"; }); return b; })()]),
    h("section", "card", null, [h("h2", null, "Data sources"),
      h("table", null, null, [h("thead", null, null, [h("tr", null, null, ["Source", "Status", "Updated", "Last error"].map((t) => h("th", null, t)))]),
        h("tbody", null, null, rows)])]),
    h("section", "card", null, [h("h2", null, "About"), h("div", "mono", `v${d.version} · ${d.timezone}`)]),
  ];
}
