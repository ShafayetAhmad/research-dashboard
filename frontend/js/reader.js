import { ctx, h, postJSON } from "./lib.js";

// Reader view: the backend fetches the page and returns plain text blocks. Everything is shown with textContent.
const IDLE_MS = 3 * 60 * 1000;
let idleTimer = null, token = 0;

const root = () => document.getElementById("reader");

export function closeReader() {
  token++;
  clearTimeout(idleTimer);
  const el = root();
  el.hidden = true;
  el.replaceChildren();
  document.body.classList.remove("reading");
}

function touchIdle() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(closeReader, IDLE_MS);
}

function frame(item, bodyNodes, host) {
  const close = h("button", "rclose", "✕ Close");
  close.addEventListener("click", closeReader);
  const send = h("button", "rsend", "Send to my devices");
  const note = h("div", "dim small rnote");
  note.setAttribute("role", "status");
  send.addEventListener("click", () => sendLink(item, send, note));
  const bar = h("div", "rbar", null, [close, h("div", "rmid", null, [h("div", "dim small rhost", host || ""), note]), send]);
  const el = root();
  el.replaceChildren(bar, h("div", "rbody", null, [h("h1", "rtitle", item.title), ...bodyNodes]));
  el.hidden = false;
  document.body.classList.add("reading");
  touchIdle();
}

const SEND_ERR = { 503: "Sending is not set up, or the notification service is unreachable.", 403: "Only the screen itself can send.", 404: "This item is no longer in the lists.", 429: "Too many sent in the last hour." };

async function sendLink(item, btn, note) {
  btn.disabled = true; note.textContent = "Sending…"; touchIdle();
  try {
    await postJSON("/api/share", { id: item.id });
    note.textContent = "Sent. Check your phone or Mac.";
  } catch (e) {
    note.textContent = SEND_ERR[Number(e.message)] || "Could not send.";
  }
  btn.disabled = false;
}

export async function openReader(item) {
  const mine = ++token;
  let host = "";
  try { host = new URL(item.url).hostname; } catch { /* shown blank */ }
  frame(item, [h("p", "dim", "Loading the page…")], host);
  const el = root();
  el.onscroll = el.ontouchstart = touchIdle;
  let r;
  try {
    r = await postJSON("/api/read", { id: item.id });
  } catch { r = null; }
  if (mine !== token) return;
  let nodes;
  if (r && r.ok === false) r = null;
  if (!r || !r.blocks) {
    nodes = [h("p", "warnline", "Could not load this page here."), h("p", "dim", "The site may block automated readers or need a login. The address is shown so you can open it elsewhere."), h("p", "url mono", item.url)];
  } else if (r.empty) {
    nodes = [h("p", "warnline", "No readable text found. The page probably needs scripts or a login."), h("p", "url mono", item.url)];
  } else {
    nodes = r.blocks.map((b) => b.k === "h" ? h("h2", "rh", b.t) : b.k === "li" ? h("p", "rli", "• " + b.t) : b.k === "q" ? h("blockquote", null, b.t) : h("p", null, b.t));
    nodes.push(h("p", "dim small", `Text extracted from ${r.host}${r.truncated ? " · shortened" : ""}. Not checked by the dashboard.`));
    if (!ctx.kiosk) { const a = h("a", "link", "Open the original page"); a.href = r.url; a.target = "_blank"; a.rel = "noopener noreferrer"; nodes.push(a); }
  }
  frame(item, nodes, r?.host || host);
  root().scrollTop = 0;
}

// A tappable "Read" button for an item that has an id and a url.
export function readButton(item, label = "Read") {
  const b = h("button", "link readbtn", label);
  b.addEventListener("click", (e) => { e.stopPropagation(); openReader(item); });
  return b;
}
