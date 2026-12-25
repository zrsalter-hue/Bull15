#!/usr/bin/env python3
"""Read-only live dashboard for the Wrangler BTC 15-min engine (v2 redesign).

Reads data/latest.json and the engine SQLite DB in read-only mode; serves ui.html and local fonts.
Nothing here writes to engine data or talks to Telegram.
"""
import json, sqlite3, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
import os
# Runtime data directory written by engine.py (override with WRANGLER_DATA_DIR).
DATA = Path(os.environ.get("WRANGLER_DATA_DIR") or (ROOT / "data")).expanduser()
DB = DATA / "wrangler_btc.sqlite"
LATEST = DATA / "latest.json"
UI = HERE / "ui.html"
# Fonts are optional. Each is looked up first in dash/fonts/ (drop the .ttf files there to bundle
# them), then in common system font directories. If none is found the browser gets a 404 and
# ui.html falls back to system-ui / ui-monospace, so the dashboard still renders.
_FONT_FILES = {
    "/fonts/space-grotesk.ttf": ("SpaceGrotesk-VariableFont_wght.ttf", "Space Grotesk/SpaceGrotesk-VariableFont_wght.ttf"),
    "/fonts/inter.ttf": ("Inter-VariableFont_opsz,wght.ttf", "Inter/Inter-VariableFont_opsz,wght.ttf"),
    "/fonts/jetbrains-mono.ttf": ("JetBrainsMono-VariableFont_wght.ttf", "JetBrains Mono/JetBrainsMono-VariableFont_wght.ttf"),
}
_FONT_DIRS = [
    HERE / "fonts",
    Path("/usr/share/fonts/truetype/sand-box/google"),
    Path("/usr/share/fonts/truetype/google"),
    Path("/usr/local/share/fonts"),
    Path.home() / ".local/share/fonts",
    Path.home() / "Library/Fonts",
]

def _find_font(bundled: str, system: str) -> Path | None:
    for d in _FONT_DIRS:
        for cand in (d / bundled, d / system, d / Path(system).name):
            try:
                if cand.is_file():
                    return cand
            except Exception:
                pass
    return None

def font_bytes(route: str) -> bytes:
    bundled, system = _FONT_FILES[route]
    p = _find_font(bundled, system)
    return p.read_bytes() if p else b""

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
    if not DB.exists():
        # Engine has not written any data yet (fresh clone): return an empty state.
        out.update({"series": [], "reversals": [], "windows": []})
        return out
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
        elif p in _FONT_FILES:
            try:
                body = font_bytes(p); code = 200 if body else 404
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
    # Port: command-line argument, else DASH_PORT, else PORT, else 8792. Host: DASH_HOST (default 127.0.0.1).
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("DASH_PORT") or os.environ.get("PORT") or 8792)
    host = os.environ.get("DASH_HOST", "127.0.0.1")
    print(f"Bull15 dashboard on http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), H).serve_forever()
