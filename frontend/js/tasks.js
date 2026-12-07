import { ctx, h, postJSON } from "./lib.js";
import { calendarCard, mailCard, googleTasksCard, googleMissing } from "./google.js";

async function act(body) {
  try { ctx.data.tasks = (await postJSON("/api/tasks", body)).tasks; ctx.rerender(); } catch { ctx.poll(); }
}

export function pageTasks(d) {
  const input = h("input", "taskinput");
  input.type = "text"; input.maxLength = 200; input.placeholder = "New task"; input.autocomplete = "off";
  const add = h("button", null, "Add");
  const submit = () => { const v = input.value.trim(); if (v) act({ action: "add", text: v }); };
  add.addEventListener("click", submit);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
  const list = d.tasks.map((t) => {
    const box = h("button", "check", t.done ? "✓" : "");
    box.setAttribute("aria-pressed", String(!!t.done)); box.setAttribute("aria-label", t.done ? "Mark not done" : "Mark done");
    box.addEventListener("click", () => act({ action: "toggle", id: t.id }));
    const del = h("button", "del", "✕"); del.setAttribute("aria-label", "Delete task");
    del.addEventListener("click", () => act({ action: "delete", id: t.id }));
    return h("div", `task${t.done ? " done" : ""}`, null, [box, h("div", "tasktext private", t.text), del]);
  });
  return [
    h("section", "card", null, [h("h2", null, "Tasks (local list)"),
      ...(list.length ? list : [h("div", "empty", "No tasks.")]),
      h("div", "row", null, [input, add]),
      h("div", "empty small", "Typing needs a keyboard (or the remote view). Ticking and deleting work by touch.")]),
    ...(d.sources.calendar || d.sources.gmail || d.sources.gtasks
      ? [calendarCard(d), googleTasksCard(d), mailCard(d)] : [googleMissing()]),
  ];
}
