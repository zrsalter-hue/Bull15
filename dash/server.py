#!/usr/bin/env python3
"""Read-only live dashboard for the Wrangler BTC 15-min engine (v2 redesign).

Reads data/latest.json and the engine SQLite DB in read-only mode; serves ui.html and local fonts.
Nothing here writes to engine data or talks to Telegram.
"""
import json, sqlite3, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path("/workspace/wrangler-btc")
HERE = Path(__file__).resolve().parent
DB = ROOT / "data" / "wrangler_btc.sqlite"
LATEST = ROOT / "data" / "latest.json"
UI = HERE / "ui.html"
FONTS = {
    "/fonts/space-grotesk.ttf": "/usr/share/fonts/truetype/sand-box/google/Space Grotesk/SpaceGrotesk-VariableFont_wght.ttf",
    "/fonts/inter.ttf": "/usr/share/fonts/truetype/sand-box/google/Inter/Inter-VariableFont_opsz,wght.ttf",
    "/fonts/jetbrains-mono.ttf": "/usr/share/fonts/truetype/sand-box/google/JetBrains Mono/JetBrainsMono-VariableFont_wght.ttf",
}

def ro():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)
    c.row_factory = sqlite3.Row
    return c

def state():
    out = {"now": time.time()}
    try:
        out["latest"] = json.loads(LATEST.read_text())
    except Exception:
        out["latest"] = None
    c = ro()
    latest = out["latest"] or {}
    tk = latest.get("ticker")
    rows = c.execute("select ts,secs_left,brti,spot,strike,p_up,p_mkt,p_phys from predictions where ticker=? order by ts", (tk,)).fetchall()
    step = max(1, len(rows)//600)
    series = [dict(r) for r in rows[::step]]
    if rows and series and series[-1]["ts"] != rows[-1]["ts"]:
        series.append(dict(rows[-1]))
    out["series"] = series
    out["reversals"] = [dict(r) for r in c.execute("select * from reversals order by ts desc limit 15")]
    wins = [dict(r) for r in c.execute("select * from windows order by close_ts desc limit 24")]
    res = {w["ticker"]: w["result"] for w in wins}
    for r in out["reversals"]:
        if r["ticker"] not in res:
            x = c.execute("select result from windows where ticker=?", (r["ticker"],)).fetchone()
            res[r["ticker"]] = x["result"] if x else None
        r["result"] = res[r["ticker"]]
    for w in wins:
        # checkpoints: 5 min elapsed (600s left) and 10 min elapsed (300s left);
        # only a prediction within 20s of the target counts, so open windows stay blank until reached
        r10 = c.execute("select p_up,p_mkt,secs_left from predictions where ticker=? order by abs(secs_left-300) limit 1", (w["ticker"],)).fetchone()
        r5 = c.execute("select p_up,p_mkt,secs_left from predictions where ticker=? order by abs(secs_left-600) limit 1", (w["ticker"],)).fetchone()
        ok10 = r10 is not None and abs(r10["secs_left"] - 300) <= 20
        ok5 = r5 is not None and abs(r5["secs_left"] - 600) <= 20
        w["p10"] = r10["p_up"] if ok10 else None
        w["m10"] = r10["p_mkt"] if ok10 else None
        w["p5"] = r5["p_up"] if ok5 else None
        w["m5"] = r5["p_mkt"] if ok5 else None
        rv = c.execute("select leader_side,threat_side,reason,ts,secs_left from reversals where ticker=? order by ts limit 1", (w["ticker"],)).fetchone()
        w["rev"] = dict(rv) if rv else None
    out["windows"] = wins
    c.close()
    return out

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        p = self.path.split("?")[0]
        cache = "no-store"
        if p.startswith("/api/state"):
            try:
                body = json.dumps(state()).encode(); code = 200
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode(); code = 500
            ctype = "application/json"
        elif p in FONTS:
            try:
                body = Path(FONTS[p]).read_bytes(); code = 200
            except Exception:
                body = b""; code = 404
            ctype = "font/ttf"; cache = "max-age=86400"
        elif p == "/favicon.ico":
            body = b""; code = 204; ctype = "image/x-icon"
        else:
            body = UI.read_bytes(); code = 200; ctype = "text/html; charset=utf-8"
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

if __name__ == "__main__":
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8792
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
