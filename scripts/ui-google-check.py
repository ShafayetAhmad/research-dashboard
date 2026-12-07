"""UI check for the Google cards, using made-up test data in a throwaway database (never the real one). No sudo, no network.

Starts the real backend on 127.0.0.1:8752 with fake Calendar, Gmail and Tasks data stored in a temp database, and headless
Chrome. Checks that details are not in the page until "Show details" is pressed, and are gone again afterwards.
Run:  python3 -I scripts/ui-google-check.py     (needs the python3-wsproto package and Chrome/Chromium; set BROWSER=chromium to pick another binary)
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
PORT, DBG = 8752, 9334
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
SHOT = os.environ.get("UI_SHOT_DIR")
(T / "var").mkdir()
(T / "dash.toml").write_text(f'[server]\nport = {PORT}\n[display]\nsocket = "{T}/none.sock"\n[modules]\nenabled = ["calendar", "gmail", "gtasks"]\n[paths]\nstate_dir = "{T}/var"\nfrontend_dir = "{ROOT}/frontend"\n')
cfg = load_config(T / "dash.toml")
h = section_hash(cfg, "google")
now = time.time()
today0 = now - (now % 86400)
store = Store(T / "var" / "dashboard.db")
store.save_success("calendar", {"_cfg": h, "calendars": 2, "calendars_failed": 0, "today": [
    {"title": "TESTSECRET Viva rehearsal", "start": now + 3600, "end": now + 7200, "all_day": False, "place": "TESTSECRET Room 9", "deadline": False, "calendar": "Main"},
    {"title": "TESTSECRET Paper deadline", "start": today0, "end": today0 + 86400, "all_day": True, "place": None, "deadline": True, "calendar": "Deadlines"}],
    "upcoming": [{"title": "TESTSECRET Conference", "start": now + 90000, "end": now + 100000, "all_day": False, "place": None, "deadline": False, "calendar": "Main"}]})
store.save_success("gmail", {"_cfg": h, "unread": 42, "important": [{"from": "TESTSECRET Dr Sender", "subject": "TESTSECRET Review request", "ts": now - 600}]})
store.save_success("gtasks", {"_cfg": h, "total": 2, "overdue": 1, "due_today": 0, "tasks": [
    {"title": "TESTSECRET Write section 3", "due": "2001-01-01", "list": "My Tasks"}, {"title": "TESTSECRET Read paper", "due": None, "list": "My Tasks"}]})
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
    wait(lambda: js("document.querySelectorAll('.gcard').length") >= 2, 10)
    errs = [e for e in events("Runtime.exceptionThrown")] + [e for e in events("Log.entryAdded")
            if e["params"]["entry"]["level"] == "error" and not e["params"]["entry"].get("url", "").endswith("/favicon.ico")]
    check("home loads with no JS exceptions or console errors", not errs, str(errs)[:300])
    page_text = lambda: js("document.body.innerText + ' ' + document.body.innerHTML")
    def shot(name):
        if SHOT:
            import base64
            Path(SHOT).mkdir(parents=True, exist_ok=True)
            (Path(SHOT) / name).write_bytes(base64.b64decode(send("Page.captureScreenshot", format="png")["data"]))
    check("calendar and Gmail cards are on Home", js("document.querySelectorAll('.gcard').length") == 2)
    check("hidden by default: no private text anywhere in the page", "TESTSECRET" not in page_text())
    check("hidden by default: counts and times still visible", js("/42/.test(document.body.innerText) && /deadline/i.test(document.body.innerText)"))
    shot("home-hidden.png")
    js("document.querySelector('.gcard button.reveal').click()")
    check("Show details reveals titles and senders", wait(lambda: "TESTSECRET" in page_text(), 3))
    shot("home-revealed.png")
    js("document.querySelector('.gcard button.reveal').click()")
    check("Hide now removes them from the page again", wait(lambda: "TESTSECRET" not in page_text(), 3))
    js("location.hash = 'tasks'")
    wait(lambda: js("document.querySelectorAll('.gcard').length") >= 3, 5)
    check("Tasks page shows Calendar, Google Tasks and Gmail", js("[...document.querySelectorAll('.gcard h2')].map(x=>x.firstChild.textContent).join()") == "Calendar,Google Tasks,Gmail")
    check("Tasks page also hidden by default", "TESTSECRET" not in page_text())
    shot("tasks-hidden.png")
    js("document.querySelectorAll('.gcard button.reveal')[1].click()")
    check("reveal on Tasks page shows task titles", wait(lambda: "Write section 3" in page_text(), 3))
    shot("tasks-revealed.png")
    check("overdue task is marked", js("!!document.querySelector('.ev-when.late')"))
    st = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/state"))["sources"]
    check("sources are not marked failed (stored data used)", all(st[k]["status"] == "fresh" for k in ("calendar", "gmail", "gtasks")), str({k: st[k]["status"] for k in st}))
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
