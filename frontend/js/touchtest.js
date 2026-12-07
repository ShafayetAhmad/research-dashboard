// Four-corner tap test. You tap each highlighted circle; the page checks where the touch landed
// and works out whether the touch mapping is correct, rotated or mirrored. Result is sent to the backend.
const stage = document.getElementById("tt-stage");
const msg = document.getElementById("tt-msg");
const log = document.getElementById("tt-log");
const NAMES = { tl: "TOP-LEFT", tr: "TOP-RIGHT", br: "BOTTOM-RIGHT", bl: "BOTTOM-LEFT", c: "CENTRE" };
const ORDER = ["tl", "tr", "br", "bl", "c"];
const POS = { tl: [0.12, 0.12], tr: [0.88, 0.12], br: [0.88, 0.88], bl: [0.12, 0.88], c: [0.5, 0.5] };
const taps = [];
let step = 0;
let ring = null;

function place(el, key) {
  el.style.left = `${POS[key][0] * 100}%`;
  el.style.top = `${POS[key][1] * 100}%`;
}

function nearestCorner(u, v) {
  const cx = u < 0.5 ? "l" : "r", cy = v < 0.5 ? "t" : "b";
  return { tl: "tl", tr: "tr", bl: "bl", br: "br" }[cy + cx];
}

function showTarget() {
  ring?.remove();
  if (step >= ORDER.length) return finish();
  const key = ORDER[step];
  ring = document.createElement("div");
  ring.className = "tt-ring";
  place(ring, key);
  stage.append(ring);
  msg.textContent = `Tap the circle at the ${NAMES[key]} of the screen (${step + 1} of ${ORDER.length}).`;
}

function diagnose() {
  const seen = ORDER.slice(0, 4).map((k, i) => nearestCorner(taps[i].u, taps[i].v));
  const want = ["tl", "tr", "br", "bl"];
  const rot = (n) => want.map((_, i) => want[(i + n) % 4]).join();
  const s = seen.join();
  if (s === want.join()) return "ok";
  if (s === rot(1)) return "rotated_1";
  if (s === rot(2)) return "rotated_180";
  if (s === rot(3)) return "rotated_3";
  if (s === ["tr", "tl", "bl", "br"].join()) return "mirrored_x";
  if (s === ["bl", "br", "tr", "tl"].join()) return "mirrored_y";
  return "unclear";
}

const HELP = {
  ok: "Touch mapping is correct.",
  rotated_1: "Touch is rotated a quarter turn. Check TOUCH_DEVICE and OUTPUT in /etc/dashboard/hardware.conf (touch must be mapped to the panel), or switch TRANSFORM between 90 and 270.",
  rotated_3: "Touch is rotated a quarter turn. Check TOUCH_DEVICE and OUTPUT in /etc/dashboard/hardware.conf (touch must be mapped to the panel), or switch TRANSFORM between 90 and 270.",
  rotated_180: "Touch is upside down. Change TRANSFORM in /etc/dashboard/hardware.conf by 180 (90 <-> 270, 0 <-> 180).",
  mirrored_x: "Touch is mirrored left-right. Check that TOUCH_DEVICE in /etc/dashboard/hardware.conf is mapped to the right output.",
  mirrored_y: "Touch is mirrored top-bottom. Check that TOUCH_DEVICE in /etc/dashboard/hardware.conf is mapped to the right output.",
  unclear: "The pattern is unclear. Repeat the test; the list below has the raw numbers.",
};

async function finish() {
  const d = diagnose();
  msg.textContent = HELP[d];
  msg.classList.add(d === "ok" ? "tt-ok" : "tt-bad");
  try {
    const tok = (await (await fetch("/api/session")).json()).csrf;
    await fetch("/api/touchtest", {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": tok },
      body: JSON.stringify({ diagnosis: d, width: innerWidth, height: innerHeight, taps: taps.map((t) => ({ target: t.key, x: Math.round(t.x), y: Math.round(t.y) })) }),
    });
  } catch { /* result is still on screen */ }
}

stage.addEventListener("pointerdown", (e) => {
  if (e.target.id === "tt-back") return;
  if (step >= ORDER.length) return;
  const r = stage.getBoundingClientRect();
  const key = ORDER[step];
  const t = { key, x: e.clientX - r.left, y: e.clientY - r.top };
  t.u = t.x / r.width; t.v = t.y / r.height;
  taps.push(t);
  const dot = document.createElement("div");
  dot.className = "tt-dot";
  dot.style.left = `${t.x}px`; dot.style.top = `${t.y}px`;
  stage.append(dot);
  const want = POS[key];
  const dx = Math.round((t.u - want[0]) * r.width), dy = Math.round((t.v - want[1]) * r.height);
  const li = document.createElement("li");
  li.textContent = `${NAMES[key]}: touched (${Math.round(t.x)}, ${Math.round(t.y)}), off by (${dx}, ${dy}) px`;
  log.append(li);
  step += 1;
  showTarget();
});

showTarget();
