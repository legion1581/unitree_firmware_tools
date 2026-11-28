#!/usr/bin/env python3
"""
shoot.py — regenerate the README screenshots from a running fwtools web UI.

Logs in with the API (to get the session cookie), drives a headless Chromium over
the DevTools protocol to set that cookie, open a tab by URL hash, and capture it at
the exact pixel size the README images use.

    python3 docs/shoot.py http://192.168.123.161:8080 robolegion

Needs: a Chromium/Chrome binary (auto-detected; or set CHROME=/path) and the Python
packages `requests` + `websockets`. Output goes to docs/img/.
"""
import asyncio
import base64
import glob
import json
import os
import subprocess
import sys
import time

import requests
import websockets

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("SHOOT_OUT") or os.path.join(HERE, "img")
# (hash, filename, logical width, logical height, settle-JS) — @2x => README's 2800-wide PNGs
SHOTS = [
    # refreshAll() samples the "rt/lowcmd on the wire" row so it reads plaintext, not "not probed"
    ("secdev", "hero.png", 1400, 770, "window.refreshAll && refreshAll()"),
    ("status", "status.png", 1400, 590, None),
]


def find_chrome():
    if os.environ.get("CHROME"):
        return os.environ["CHROME"]
    for c in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        p = subprocess.run(["which", c], capture_output=True, text=True)
        if p.returncode == 0:
            return p.stdout.strip()
    for pat in ("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome",):
        g = sorted(glob.glob(os.path.expanduser(pat)))
        if g:
            return g[-1]
    raise SystemExit("no chrome/chromium found; set CHROME=/path/to/chrome")


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.i = 0

    async def cmd(self, method, **params):
        self.i += 1
        mid = self.i
        await self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})


async def shoot(base, sid, host):
    chrome = find_chrome()
    prof = "/tmp/fwtools-shoot-profile"
    proc = subprocess.Popen(
        [chrome, "--headless=new", "--no-sandbox", "--hide-scrollbars",
         "--remote-debugging-port=9333", f"--user-data-dir={prof}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                tabs = requests.get("http://127.0.0.1:9333/json", timeout=1).json()
                wsurl = next(t["webSocketDebuggerUrl"] for t in tabs if t.get("type") == "page")
                break
            except Exception:
                time.sleep(0.2)
        else:
            raise SystemExit("chrome devtools did not come up")

        async with websockets.connect(wsurl, max_size=64 * 1024 * 1024) as ws:
            cdp = CDP(ws)
            await cdp.cmd("Network.enable")
            await cdp.cmd("Page.enable")
            await cdp.cmd("Network.setCookie", name="fwtools_session", value=sid,
                          domain=host.split(":")[0], path="/", httpOnly=True)
            for n, (h, fn, w, ht, js) in enumerate(SHOTS):
                await cdp.cmd("Emulation.setDeviceMetricsOverride",
                              width=w, height=ht, deviceScaleFactor=2, mobile=False)
                # unique query => a full (cross-document) load each time, so the SPA runs
                # showTab() for this hash (it only reads location.hash once, at load).
                await cdp.cmd("Page.navigate", url=f"{base}/?shot={n}#{h}")
                await asyncio.sleep(3.5)       # let /api/status + probes settle
                if js:
                    await cdp.cmd("Runtime.evaluate", expression=js)
                    await asyncio.sleep(4.5)   # let the on-the-wire sample finish
                # deviceScaleFactor already renders @2x; clip scale stays 1 => w*2 px wide
                res = await cdp.cmd("Page.captureScreenshot", format="png",
                                    clip={"x": 0, "y": 0, "width": w, "height": ht, "scale": 1})
                path = os.path.join(OUT, fn)
                with open(path, "wb") as f:
                    f.write(base64.b64decode(res["data"]))
                print(f"wrote {path}")
    finally:
        proc.terminate()


def main():
    if len(sys.argv) < 3:
        raise SystemExit("usage: shoot.py BASE_URL PASSWORD")
    os.makedirs(OUT, exist_ok=True)
    base, password = sys.argv[1].rstrip("/"), sys.argv[2]
    host = base.split("://", 1)[1]
    r = requests.post(f"{base}/api/login", json={"password": password}, timeout=10)
    r.raise_for_status()
    sid = r.cookies.get("fwtools_session")
    if not sid:
        raise SystemExit("login failed (no session cookie)")
    asyncio.run(shoot(base, sid, host))


if __name__ == "__main__":
    main()
