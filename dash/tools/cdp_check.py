#!/usr/bin/env python3
"""Headless-Chrome check via CDP: console errors, exceptions, layout overflow, optional screenshot.
usage: cdp_check.py URL WIDTH HEIGHT OUT.png [mobile]
"""
import asyncio, json, subprocess, sys, time, base64, urllib.request, tempfile
import websockets

url, W, H, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
mobile = len(sys.argv) > 5 and sys.argv[5] == "mobile"
full = len(sys.argv) > 6 and sys.argv[6] == "full"
port = 9333 + (W % 50)
prof = tempfile.mkdtemp()
proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--hide-scrollbars", f"--remote-debugging-port={port}",
                         f"--user-data-dir={prof}", f"--window-size={W},{H}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(50):
        try:
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json")); break
        except Exception:
            time.sleep(0.2)
    ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
    async def main():
        async with websockets.connect(ws_url, max_size=200_000_000) as ws:
            mid = 0; errors = []; pending = {}
            async def send(method, params=None):
                nonlocal mid
                mid += 1; i = mid
                await ws.send(json.dumps({"id": i, "method": method, "params": params or {}}))
                while True:
                    m = json.loads(await ws.recv())
                    if m.get("id") == i:
                        return m.get("result", m)
                    handle(m)
            def handle(m):
                meth = m.get("method"); p = m.get("params", {})
                if meth == "Runtime.consoleAPICalled" and p.get("type") in ("error", "warning"):
                    errors.append("console." + p["type"] + ": " + " ".join(str(a.get("value", a.get("description"))) for a in p.get("args", [])))
                elif meth == "Runtime.exceptionThrown":
                    d = p["exceptionDetails"]; errors.append("exception: " + str(d.get("text")) + " " + str((d.get("exception") or {}).get("description", "")))
                elif meth == "Log.entryAdded" and p["entry"].get("level") == "error":
                    errors.append("log: " + p["entry"].get("text", "") + " " + p["entry"].get("url", ""))
            await send("Runtime.enable"); await send("Log.enable"); await send("Page.enable")
            await send("Emulation.setDeviceMetricsOverride", {"width": W, "height": H, "deviceScaleFactor": 2 if mobile else 1, "mobile": mobile})
            await send("Page.navigate", {"url": url})
            await asyncio.sleep(6.5)  # let it load and refresh at least twice
            # drain events
            try:
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), 0.3)); handle(m)
            except asyncio.TimeoutError:
                pass
            chk = await send("Runtime.evaluate", {"returnByValue": True, "expression": """(() => {
              const de = document.documentElement;
              const over = [];
              document.querySelectorAll('body *').forEach(e => { const r = e.getBoundingClientRect(); if (r.width && (r.right > innerWidth + 1 || r.left < -1)) over.push((e.id||e.className||e.tagName).toString().slice(0,40) + ' L' + Math.round(r.left) + ' R' + Math.round(r.right)); });
              const blank = [...document.querySelectorAll('canvas')].map(c => { const g = c.getContext('2d'); const d = g.getImageData(0,0,c.width,c.height).data; let n=0; for (let i=3;i<d.length;i+=4*7) if (d[i]) n++; return c.id + ':' + n; });
              return {scrollW: de.scrollWidth, innerW: innerWidth, scrollH: de.scrollHeight, overflow: over.slice(0,10), canvas: blank,
                      text: {call: document.getElementById('call').textContent, pup: document.getElementById('pup').textContent, left: document.getElementById('left').textContent}};
            })()"""})
            print(json.dumps(chk.get("result", {}).get("value")))
            params = {"format": "png"}
            if full:
                m = await send("Page.getLayoutMetrics")
                cs = m.get("cssContentSize") or m["contentSize"]
                params["captureBeyondViewport"] = True
                params["clip"] = {"x": 0, "y": 0, "width": W, "height": cs["height"], "scale": 2 if mobile else 1}
            shot = await send("Page.captureScreenshot", params)
            open(out, "wb").write(base64.b64decode(shot["data"]))
            print("errors:", errors if errors else "none")
    asyncio.run(main())
finally:
    proc.terminate()
