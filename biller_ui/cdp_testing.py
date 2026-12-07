"""Tiny headless-Chrome driver (DevTools protocol) for the billing-screen browser tests."""
import json, subprocess, time, urllib.request, tempfile, itertools
import websocket

class Chrome:
    def __init__(self, port=9351):
        self.prof = tempfile.mkdtemp(prefix="rbchrome")
        self.p = subprocess.Popen(["google-chrome", "--headless=new", f"--remote-debugging-port={port}",
                                   f"--user-data-dir={self.prof}", "--no-first-run", "--disable-gpu",
                                   "--window-size=1400,900", "about:blank"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                tab = [t for t in tabs if t["type"] == "page"][0]
                break
            except Exception:
                time.sleep(0.1)
        self.ws = websocket.create_connection(tab["webSocketDebuggerUrl"], suppress_origin=True)
        self.ids = itertools.count(1)

    def cmd(self, method, **params):
        i = next(self.ids)
        self.ws.send(json.dumps({"id": i, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == i:
                if "error" in m: raise RuntimeError(m["error"])
                return m.get("result")

    def js(self, expr, wait=True):
        r = self.cmd("Runtime.evaluate", expression=expr, awaitPromise=wait, returnByValue=True)
        if "exceptionDetails" in r: raise RuntimeError(r["exceptionDetails"])
        return r["result"].get("value")

    def goto(self, url):
        self.cmd("Page.enable")
        self.cmd("Page.navigate", url=url)
        time.sleep(1.2)

    def key(self, key, code=None, text=None, vk=None, mods=0):
        p = dict(type="keyDown", key=key, code=code or key, modifiers=mods)
        if vk: p["windowsVirtualKeyCode"] = vk
        if text: p["text"] = text
        self.cmd("Input.dispatchKeyEvent", **p)
        self.cmd("Input.dispatchKeyEvent", type="keyUp", key=key, code=code or key, modifiers=mods,
                 **({"windowsVirtualKeyCode": vk} if vk else {}))

    def enter(self): self.key("Enter", vk=13, text="\r")
    def esc(self): self.key("Escape", vk=27)
    def fkey(self, n): self.key(f"F{n}", vk=111 + n)
    def type(self, s):
        for ch in s: self.cmd("Input.insertText", text=ch)

    def close(self):
        try: self.ws.close()
        finally: self.p.kill()
