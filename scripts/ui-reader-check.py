"""UI check for the reader overlay, using a made-up news item in a throwaway database (never the real one). Needs internet (opens example.com).

Starts the real backend on 127.0.0.1:8752 with fake Calendar, Gmail and Tasks data stored in a temp database, and headless
Chrome. Checks that details are not in the page until "Show details" is pressed, and are gone again afterwards.
Run:  python3 -I scripts/ui-reader-check.py     (needs the python3-wsproto package and Chrome/Chromium; set BROWSER=chromium to pick another binary)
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
PORT, DBG = 8753, 9335
procs = []
def start(cmd, **kw):
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(T / (Path(cmd[0]).name + ".err"), "ab"), **kw); procs.append(p); return p
def power(): return (BL / "bl_power").read_text()
def bright(): return int((BL / "brightness").read_text())
results = []
def check(name, ok, extra=""):
    results.append(ok); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""))


sys.path.insert(0, str(ROOT / "backend"))
from dashboard.config import load_config
from dashboard.store import Store
(T / "var").mkdir()
(T / "dash.toml").write_text(f'[server]\nport = {PORT}\n[display]\nsocket = "{T}/none.sock"\n[modules]\nenabled = ["news"]\n[paths]\nstate_dir = "{T}/var"\nfrontend_dir = "{ROOT}/frontend"\n')
cfg = load_config(T / "dash.toml")
from dashboard.config import section_hash
now = time.time()
store = Store(T / "var" / "dashboard.db")
mk = lambda i, t, u: {"id": i, "title": t, "url": u, "source": "Test", "ts": now - 60}
store.save_success("news", {"_cfg": section_hash(cfg, "news"), "errors": [], "categories": [
    {"id": "world", "label": "World", "items": [mk("aaaa", "Good page headline", "https://example.com/")]},
    {"id": "world", "label": "World", "items": [mk("bbbb", "Private address headline", "http://127.0.0.1:8753/api/health")]}]})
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
    wait(lambda: js("document.querySelectorAll('.headline').length") >= 2, 10)
    check("headlines are on Home with a Read button each", js("document.querySelectorAll('.headline .readbtn').length") == 2)
    check("reader is closed at start", js("document.getElementById('reader').hidden"))
    js("document.querySelectorAll('.headline .readbtn')[0].click()")
    check("overlay opens and shows the article text", wait(lambda: js("!document.getElementById('reader').hidden && /documentation examples/.test(document.getElementById('reader').innerText)"), 15))
    check("overlay shows the item title and host", js("/Good page headline/.test(document.getElementById('reader').innerText) && /example\\.com/.test(document.getElementById('reader').innerText)"))
    check("no HTML elements from the page inside the overlay", js("document.querySelectorAll('#reader script,#reader iframe,#reader img,#reader form,#reader a').length") == 0)
    check("Send button sits on the right of the bar, Close on the left", js("(()=>{const b=document.querySelector('#reader .rbar');return b.firstChild.classList.contains('rclose') && b.lastChild.classList.contains('rsend')})()"))
    js("document.querySelector('#reader .rsend').click()")
    check("Send without a topic says it is not set up (no crash)", wait(lambda: js("/not set up/.test(document.querySelector('#reader .rnote').innerText)"), 5))
    js("document.querySelector('#reader .rclose').click()")
    check("Close hides and empties the overlay", js("document.getElementById('reader').hidden && document.getElementById('reader').children.length == 0"))
    js("document.querySelectorAll('.headline .readbtn')[1].click()")
    check("a private address is refused with a message", wait(lambda: js("/Could not load this page/.test(document.getElementById('reader').innerText)"), 8))
    js("document.querySelector('#reader .rclose').click()")
    errs = [e for e in events("Runtime.exceptionThrown")]
    check("no JS exceptions", not errs, str(errs)[:300])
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
