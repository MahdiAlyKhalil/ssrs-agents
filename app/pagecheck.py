"""Open an HTML report in a real browser (headless Edge or Chrome on this machine) before any person does.

Signs in to the report server with this Windows account, waits for live data, tries every measure and the click-to-focus,
and looks for script errors, totals that don't match the report, cut-off or overlapping texts and sideways scrolling.
Returns {ok, problems, warnings, shots, rows, checked, seconds}. Screenshots: desktop and phone.
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

WAIT = 180          # seconds for the live data
_one = threading.Lock()


def browser():
    roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for r in roots:
            if r and (Path(r) / rel).is_file():
                return str(Path(r) / rel)
    return None


class _Page:
    """The few DevTools commands needed, over one websocket."""

    def __init__(self, exe, host, profile):
        self.n, self.errors, self.failed, self.blocked = 0, [], [], []
        self.proc = subprocess.Popen(
            [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions", "--hide-scrollbars",
             "--remote-debugging-port=0", f"--auth-server-allowlist={host}", f"--user-data-dir={profile}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file, t0, port = Path(profile) / "DevToolsActivePort", time.time(), None
            while not port:
                if time.time() - t0 > 40:
                    raise RuntimeError("the browser did not start")
                time.sleep(.2)
                try:                        # missing at first, then locked while the browser writes it
                    port = port_file.read_text().split()[0]
                except (OSError, IndexError):
                    pass
            tab = next(t for t in json.loads(urlopen(f"http://127.0.0.1:{port}/json", timeout=10).read()) if t["type"] == "page")
            from websockets.sync.client import connect
            self.ws = connect(tab["webSocketDebuggerUrl"], max_size=None, open_timeout=20)
            for d in ("Page", "Runtime", "Network"):
                self.cmd(d + ".enable")
        except BaseException:
            self.close()
            raise

    def cmd(self, method, timeout=60, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        end = time.time() + timeout
        while True:
            r = json.loads(self.ws.recv(timeout=max(.1, end - time.time())))
            m, p = r.get("method"), r.get("params", {})
            if m == "Runtime.exceptionThrown":
                d = p["exceptionDetails"]
                self.errors.append(((d.get("exception") or {}).get("description") or d.get("text", "script error")).splitlines()[0])
            elif m == "Network.requestWillBeSent":
                u = p["request"]["url"]
                if u.startswith("http") and urlsplit(u).hostname != self.host:
                    self.blocked.append(u[:120])
            if r.get("id") == self.n:
                if "error" in r:
                    raise RuntimeError(r["error"].get("message", "browser error"))
                return r.get("result", {})

    host = None

    def js(self, code):
        r = self.cmd("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            self.errors.append(str((r["exceptionDetails"].get("exception") or {}).get("description", "script error")).splitlines()[0])
        return r.get("result", {}).get("value")

    def size(self, w, h):
        self.cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
        time.sleep(.5)                      # the page redraws itself 80 ms after a resize

    def shot(self, path, width, limit=3200):
        """The whole page in one picture: the window is made as tall as the page, so nothing sticks or repeats."""
        h = min(limit, int(self.js("document.documentElement.scrollHeight") or 900))
        self.size(width, h)
        data = self.cmd("Page.captureScreenshot", format="jpeg", quality=82)["data"]
        Path(path).write_bytes(base64.b64decode(data))

    def close(self):
        try:
            self.cmd("Browser.close", timeout=5)
        except Exception:
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def fragment(params):
    """Test parameters as the page's own link: #P_Company=..&P_Year=.."""
    return urlencode([(k, x) for k, v in (params or {}).items() if v is not None
                      for x in (v if isinstance(v, (list, tuple)) else [v])])


def run(url, params=None, shots=None, probe=True):
    """shots: a path prefix for "<prefix> desktop.jpg" and "<prefix> phone.jpg"."""
    out = {"ok": False, "problems": [], "warnings": [], "shots": [], "rows": 0, "checked": [], "seconds": 0}
    exe = browser()
    if not exe:
        out["problems"].append("The page could not be checked: no Edge or Chrome on this server.")
        return out
    with _one:
        profile = tempfile.mkdtemp(prefix="pagecheck")
        page = None
        try:
            _Page.host = urlsplit(url).hostname
            page = _Page(exe, _Page.host, profile)
            page.size(1440, 900)
            t0 = time.time()
            page.cmd("Page.navigate", url=url + ("#" + fragment(params) if params else ""))
            state = None
            while time.time() - t0 < WAIT:
                time.sleep(.5)
                state = page.js("window.__report?window.__report.state:null")
                if state in ("ready", "empty", "error", "choose") or (state is None and time.time() - t0 > 25):
                    break
            out["seconds"] = round(time.time() - t0, 1)
            rep = page.js("window.__report||{}") or {}
            _judge(page, state, rep, out, probe, shots)
        except Exception as e:
            out["problems"].append(f"The page could not be checked: {type(e).__name__}: {e}"[:300])
        finally:
            if page:
                page.close()
            for _ in range(5):              # the browser lets go of its files a moment after it ends
                shutil.rmtree(profile, ignore_errors=True)
                if not os.path.exists(profile):
                    break
                time.sleep(.5)
    out["ok"] = not out["problems"]
    return out


def _judge(page, state, rep, out, probe, shots):
    bad, warn = out["problems"], out["warnings"]

    def audit(where):
        for x in page.js("window.__audit?window.__audit():[]") or []:
            if len(warn) < 20:
                warn.append(f"{where}: {x}")

    if state is None:
        bad.append("The page did not open, or its script did not start.")
    elif state == "loading":
        bad.append(f"No data after {WAIT} seconds.")
    elif state == "error":
        bad.append("The page shows an error: " + str(rep.get("message"))[:300])
    elif state == "choose":
        bad.append(f"The page is waiting for a filter ({rep.get('missing') or 'press Show report'}): give test parameters for it.")
    elif state == "empty":
        warn.append("No rows for these test parameters, so nothing but the filters could be checked.")
    else:
        out.update(rows=rep.get("rows", 0), checked=rep.get("checked", []))
        if rep.get("mismatch"):
            bad.append("Totals differ from the report's own totals: " + ", ".join(rep["mismatch"]))
        if not rep.get("checked"):
            bad.append("No figure could be compared with the report's own totals.")
        audit("desktop")
    if shots and state is not None:
        page.shot(f"{shots} desktop.jpg", 1440)
        out["shots"].append(f"{shots} desktop.jpg")
    if state == "ready":
        if probe:
            for i in range(1, page.js("document.querySelectorAll('#seg button').length") or 0):
                name = page.js(f"(()=>{{const b=document.querySelectorAll('#seg button')[{i}];b.click();return b.textContent}})()")
                audit(f"desktop, {name}")
            page.js("document.querySelector('#seg button')?.click()")
            page.js("document.querySelector('#tbl tbody tr')?.click()")
            audit("desktop, one item selected")
            page.js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
        page.size(390, 844)
        audit("phone")
        if shots:
            page.shot(f"{shots} phone.jpg", 390, 6000)
            out["shots"].append(f"{shots} phone.jpg")
    for e in dict.fromkeys([*page.errors, *(page.js("window.__report?window.__report.errors:[]") or [])]):
        bad.append("Script error: " + e[:200])
    if page.blocked:
        bad.append("The page loads something from another address: " + page.blocked[0])
