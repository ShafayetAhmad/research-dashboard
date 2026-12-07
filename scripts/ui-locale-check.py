#!/usr/bin/env python3
"""End-to-end UI check for locale, units and module visibility. Needs no sudo, no network and no hardware.

Seeds a throwaway database with weather and news data, starts the real backend on 127.0.0.1:8754 with a US locale
(12-hour clock, Fahrenheit, mph) and headless Chrome (DevTools on 127.0.0.1:9336), then checks what Home shows.
Run:  python3 -I scripts/ui-locale-check.py     (needs the python3-wsproto package and Chrome/Chromium; set BROWSER=chromium to pick another binary)
"""
import json, os, signal, socket, struct, subprocess, sys, tempfile, time, urllib.request, getpass
from pathlib import Path
from wsproto import WSConnection, ConnectionType
from wsproto.events import Request, AcceptConnection, TextMessage, CloseConnection

ROOT = Path(__file__).resolve().parents[1]
T = Path(tempfile.mkdtemp(prefix="uicheck-"))
BL = T / "bl"; BL.mkdir()
(BL / "max_brightness").write_text("87272"); (BL / "brightness").write_text("30248"); (BL / "bl_power").write_text("0")
os.mkfifo(T / "touch")
PORT, DBG = 8754, 9336
procs = []
def start(cmd, **kw):
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(T / (Path(cmd[0]).name + ".err"), "ab"), **kw); procs.append(p); return p
def power(): return (BL / "bl_power").read_text()
def bright(): return int((BL / "brightness").read_text())
results = []
def check(name, ok, extra=""):
    results.append(ok); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


sys.path.insert(0, str(ROOT / "backend"))
from dashboard.config import load_config, section_hash
from dashboard.store import Store
(T / "var").mkdir()
(T / "dash.toml").write_text(f'''[server]
port = {PORT}
allowed_hosts = ["127.0.0.1:{PORT}", "localhost:{PORT}"]
[locale]
timezone = "America/New_York"
language = "en-US"
hour12 = true
temperature_unit = "fahrenheit"
wind_unit = "mph"
[display]
socket = "{T}/none.sock"
[modules]
enabled = ["weather", "news"]
[paths]
state_dir = "{T}/var"
frontend_dir = "{ROOT}/frontend"
''')
(T / "sources.toml").write_text('''[weather]
latitude = 40.7
longitude = -74.0
label = "Testville"
[news]
home_categories = ["science"]
[[news.category]]
id = "world"
label = "World"
feeds = [{ name = "W", url = "https://example.invalid/w.xml" }]
[[news.category]]
id = "science"
label = "Science"
feeds = [{ name = "S", url = "https://example.invalid/s.xml" }]
''')
cfg = load_config(T / "dash.toml")
now = time.time()
store = Store(T / "var" / "dashboard.db")
store.save_success("weather", {"_cfg": section_hash(cfg, "weather"), "label": "Testville", "observed": "2026-12-01T10:00",
    "temp": 71.6, "feels": 70.2, "summary": "Clear", "wind": 12.4, "gust": 20.0, "is_day": True,
    "units": {"temperature": "°F", "wind": "mph"}, "attribution": "Open-Meteo.com",
    "days": [{"date": "2026-12-01", "summary": "Clear", "max": 75.0, "min": 60.0, "rain_pct": 10, "wind_max": 15.0,
              "sunrise": "2026-12-01T07:05", "sunset": "2026-12-01T16:30"},
             {"date": "2026-12-02", "summary": "Rain", "max": 65.0, "min": 55.0, "rain_pct": 80, "wind_max": 18.0,
              "sunrise": "2026-12-02T07:06", "sunset": "2026-12-02T16:30"}]})
item = lambda i, t: {"id": i, "title": t, "url": "https://example.com/" + i, "source": "Feed", "ts": now - 600}
store.save_success("news", {"_cfg": section_hash(cfg, "news"), "errors": [], "home_categories": ["science"], "max_age_hours": 48,
    "categories": [{"id": "world", "label": "World", "items": [item("w1", "WORLDHEADLINE")]},
                   {"id": "science", "label": "Science", "items": [item("s1", "SCIENCEHEADLINE")]}]})
store.close()
try:
    start([sys.executable, "-m", "dashboard"], env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "backend"), "DASHBOARD_CONFIG": str(T / "dash.toml")}, cwd=str(ROOT))
    start([os.environ.get("BROWSER", "google-chrome"), "--headless=new", f"--remote-debugging-port={DBG}", f"--user-data-dir={T}/chrome", "--window-size=900,1500",
           "--no-first-run", "--disable-gpu", "--no-sandbox", "about:blank"])
    for _ in range(100):
        try:
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{DBG}/json")); urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health"); break
        except Exception: time.sleep(0.2)
    page = next(t for t in tabs if t["type"] == "page")
    s = socket.create_connection(("127.0.0.1", DBG)); ws = WSConnection(ConnectionType.CLIENT)
    s.sendall(ws.send(Request(host=f"127.0.0.1:{DBG}", target=page["webSocketDebuggerUrl"].split(str(DBG))[1])))
    msgs, nid, buf = [], [0], ""
    def pump(timeout=0.2):
        s.settimeout(timeout)
        try: data = s.recv(1 << 20)
        except socket.timeout: return
        ws.receive_data(data)
        for ev in ws.events():
            if isinstance(ev, TextMessage):
                part.append(ev.data)                 # large replies (screenshots) arrive in several frames
                if ev.message_finished:
                    nonlocal_buf.append("".join(part)); part.clear()
    nonlocal_buf = []; part = []
    def send(method, **params):
        nid[0] += 1; i = nid[0]
        s.sendall(ws.send(TextMessage(data=json.dumps({"id": i, "method": method, "params": params}))))
        end = time.time() + 10
        while time.time() < end:
            for m in list(nonlocal_buf):
                j = json.loads(m)
                if j.get("id") == i: nonlocal_buf.remove(m); return j.get("result", j)
            pump()
        raise TimeoutError(method)
    def events(name):
        return [json.loads(m) for m in nonlocal_buf if json.loads(m).get("method") == name]
    def js(expr):
        r = send("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r: raise RuntimeError(r["exceptionDetails"])
        return r["result"].get("value")
    def wait(cond, secs=6):
        end = time.time() + secs
        while time.time() < end:
            if cond(): return True
            pump(0.1)
        return False
    def press(x, y):
        for t in ("mousePressed", "mouseReleased"):
            send("Input.dispatchMouseEvent", type=t, x=x, y=y, button="left", clickCount=1)

    while True:
        pump(1)
        if ws.state.name == "OPEN": break
    send("Runtime.enable"); send("Page.enable"); send("Log.enable")
    send("Page.navigate", url=f"http://127.0.0.1:{PORT}/?kiosk")
    wait(lambda: js("document.querySelectorAll('#nav button').length") >= 6, 10)
    wait(lambda: js("/Testville/.test(document.body.innerText)"), 10)
    errs = [e for e in events("Runtime.exceptionThrown")] + [e for e in events("Log.entryAdded")
            if e["params"]["entry"]["level"] == "error" and not e["params"]["entry"].get("url", "").endswith("/favicon.ico")]
    check("home loads with no JS exceptions or console errors", not errs, str(errs)[:300])
    text = lambda: js("document.body.innerText")
    check("page language follows [locale]", js("document.documentElement.lang") == "en-US")
    check("clock uses a 12-hour format", wait(lambda: js("/(AM|PM)/.test(document.getElementById('clock-time').textContent)"), 3),
          js("document.getElementById('clock-time').textContent"))
    wtext = js("[...document.querySelectorAll('section.card')].map(c => c.innerText).find(t => /testville/i.test(t)) || ''")
    check("weather card shows the label and values in the configured units", all(x in wtext for x in ("72°", "Feels 70°", "12 mph")), wtext[:120])
    check("sunrise and sunset follow the 12-hour clock", "Sunrise 7:05 AM · Sunset 4:30 PM" in wtext, wtext[-40:])
    check("forecast shows max/min and a weekday name", "75° / 60°" in text() and js("/Wed|Tue|Thu|Mon|Fri|Sat|Sun/.test(document.querySelector('.wdays').innerText)"))
    check("Home headline comes from home_categories", "SCIENCEHEADLINE" in text() and "WORLDHEADLINE" not in text())
    check("disabled modules have no card (prayer, papers, server)", not any(s in text() for s in ("Prayer times", "Top papers", "Host metrics")))
    js("location.hash = 'server'")
    wait(lambda: js("/Host/.test(document.body.innerText)"), 3)
    check("server page has no placeholder cards", "Proxmox" not in text() and "Service checks" not in text())
    js("location.hash = 'news'")
    check("news page lists both categories", wait(lambda: "WORLDHEADLINE" in text() and "SCIENCEHEADLINE" in text(), 3))
except BaseException:
    import traceback; traceback.print_exc()
finally:
    for p in procs[::-1]:
        if p.poll() is None: p.terminate()
    time.sleep(1)
    for p in procs:
        if p.poll() is None: p.kill()
    print(f"\n{sum(results)}/{len(results)} passed; logs in {T}")
    sys.exit(0 if results and all(results) else 1)
