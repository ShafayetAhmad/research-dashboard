"""End-to-end UI check for the display controls. Needs no sudo and touches no hardware.

Starts the real display helper on a fake sysfs directory and a FIFO standing in for the touchscreen, the real backend
on 127.0.0.1:8751, and headless Chrome (own throwaway profile, DevTools on 127.0.0.1:9333). Then it clicks through
Screen off, the wake guard, touch wake, brightness, reload while off, and helper death.
Run:  python3 -I scripts/ui-display-check.py     (needs the python3-wsproto package and Chrome/Chromium; set BROWSER=chromium to pick another binary)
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
PORT, DBG = 8751, 9333
procs = []
def start(cmd, **kw):
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(T / (Path(cmd[0]).name + ".err"), "ab"), **kw); procs.append(p); return p
def power(): return (BL / "bl_power").read_text()
def bright(): return int((BL / "brightness").read_text())
results = []
def check(name, ok, extra=""):
    results.append(ok); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""))

env = {"PATH": os.environ["PATH"], "DASH_BL_DIR": str(BL), "DASH_TOUCH": str(T / "touch"), "DASH_SOCK": str(T / "d.sock"),
       "DASH_STATE": str(T / "st" / "s.json"), "DASH_ALLOWED_USERS": getpass.getuser()}
(T / "dash.toml").write_text(f'[server]\nport = {PORT}\n[display]\nsocket = "{T}/d.sock"\n[modules]\nenabled = ["host"]\n[paths]\nstate_dir = "{T}/var"\nfrontend_dir = "{ROOT}/frontend"\n')
(T / "var").mkdir()
try:
    start([sys.executable, "-I", str(ROOT / "display/helper.py")], env=env)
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
        try: data = s.recv(65536)
        except socket.timeout: return
        ws.receive_data(data)
        for ev in ws.events():
            if isinstance(ev, TextMessage):
                nonlocal_buf.append(ev.data)
    nonlocal_buf = []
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
    wait(lambda: js("document.querySelectorAll('#nav button').length") >= 8, 10)
    wait(lambda: js("!document.querySelector('#nav button:last-child').disabled"), 8)
    errs = [e for e in events("Runtime.exceptionThrown")] + [e for e in events("Log.entryAdded")
            if e["params"]["entry"]["level"] == "error" and not e["params"]["entry"].get("url", "").endswith("/favicon.ico")]
    check("page loads with no JS exceptions or console errors", not errs, str(errs)[:300])
    check("Brightness and Screen off buttons enabled", js("[...document.querySelectorAll('#nav button')].slice(-2).every(b=>!b.disabled)"))
    check("overlay hidden at start", js("document.getElementById('sleep-overlay').hidden") is True)

    clickoff = "[...document.querySelectorAll('#nav button')].at(-1).click()"
    js(clickoff)
    check("Screen off: overlay up and panel powered down", wait(lambda: power() == "4", 3) and js("!document.getElementById('sleep-overlay').hidden"), f"bl_power={power()}")
    time.sleep(0.15); press(450, 700)
    time.sleep(0.3)
    check("tap inside guard time does not wake", power() == "4" and js("!document.getElementById('sleep-overlay').hidden"))
    time.sleep(0.5)
    press(450, 700)
    check("tap after guard wakes the panel", wait(lambda: power() == "0", 3), f"bl_power={power()}")
    check("overlay held ~400 ms then released", js("!document.getElementById('sleep-overlay').hidden") and wait(lambda: js("document.getElementById('sleep-overlay').hidden"), 3))

    # touch wake by the helper (BTN_TOUCH down on the fake touch node)
    js(clickoff); wait(lambda: power() == "4", 3); time.sleep(0.8)
    w = os.open(T / "touch", os.O_WRONLY | os.O_NONBLOCK)
    os.write(w, struct.pack("llHHi", 0, 0, 1, 330, 1))
    check("helper wakes on touch-down from the touch device", wait(lambda: power() == "0", 3))
    check("page drops the overlay after the helper woke the panel", wait(lambda: js("document.getElementById('sleep-overlay').hidden"), 8))

    # brightness panel
    js("[...document.querySelectorAll('#nav button')].at(-2).click()")
    check("brightness panel opens", wait(lambda: js("!!document.getElementById('bright-panel')"), 3))
    js("[...document.querySelectorAll('#bright-panel button')].find(b=>b.textContent==='75').click()")
    check("preset 75 writes brightness 65454", wait(lambda: bright() == 65454, 3), f"brightness={bright()}")
    js("[...document.querySelectorAll('#bright-panel button')].find(b=>b.textContent==='10').click()")
    wait(lambda: bright() == round(87272 * 10 / 100), 3)
    js("[...document.querySelectorAll('#bright-panel button')].find(b=>b.textContent==='−').click()")
    check("minus below the floor stays at 5 %", wait(lambda: bright() == round(87272 * 5 / 100), 3), f"brightness={bright()}")

    # reload while off
    js(clickoff); wait(lambda: power() == "4", 3)
    send("Page.navigate", url=f"http://127.0.0.1:{PORT}/?kiosk")
    check("page reloaded while off shows the overlay", wait(lambda: js("document.getElementById('sleep-overlay') && !document.getElementById('sleep-overlay').hidden"), 8))
    press(450, 700)
    check("first tap on a reloaded page wakes at once", wait(lambda: power() == "0", 3))

    # backend restarts under the open page: its CSRF token is now stale, but the FIRST press must still work
    procs[1].terminate(); procs[1].wait(10)
    start([sys.executable, "-m", "dashboard"], env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "backend"), "DASHBOARD_CONFIG": str(T / "dash.toml")}, cwd=str(ROOT))
    for _ in range(100):
        try: urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=1); break
        except Exception: time.sleep(0.2)
    wait(lambda: js("!document.querySelector('#nav button:last-child').disabled"), 15)    # the page re-enables them at its next poll
    js(clickoff)
    ok_first = wait(lambda: power() == "4", 4)
    check("first Screen off after a backend restart works (stale CSRF token is retried)", ok_first,
          f"bl_power={power()}" + ("" if ok_first else f" toast={js('document.getElementById(\'toast\') && document.getElementById(\'toast\').textContent')!r}"))
    time.sleep(0.8); press(450, 700)
    check("and the panel wakes again", wait(lambda: power() == "0", 3), f"bl_power={power()}")
    wait(lambda: js("document.getElementById('sleep-overlay').hidden"), 4)

    # helper dies while the overlay is up (kill the helper, lit panel) -> page must not trap the user
    js(clickoff); wait(lambda: power() == "4", 3)
    procs[0].send_signal(signal.SIGTERM); procs[0].wait(5)
    check("helper exit lights the panel", power() == "0")
    released = wait(lambda: js("document.getElementById('sleep-overlay').hidden"), 15)
    check("overlay released when the helper is gone", released,
          "" if released else "page state: " + str(js("import('/js/display.js').then(m => JSON.stringify(m.disp))")) + " api: " + urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/display").read().decode()[:150])
    check("buttons disabled with the reason shown", js("[...document.querySelectorAll('#nav button')].at(-1).disabled && /unavailable/.test([...document.querySelectorAll('#nav button')].at(-1).title)"))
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
