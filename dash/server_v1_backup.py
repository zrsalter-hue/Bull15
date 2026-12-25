#!/usr/bin/env python3
"""Read-only live dashboard for the Wrangler BTC 15-min engine."""
import json, sqlite3, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "wrangler_btc.sqlite"
LATEST = ROOT / "data" / "latest.json"

def ro():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)
    c.row_factory = sqlite3.Row
    return c

def state():
    out = {"now": time.time()}
    try:
        out["latest"] = json.loads(LATEST.read_text())
    except Exception as e:
        out["latest"] = None
    c = ro()
    latest = out["latest"] or {}
    tk = latest.get("ticker")
    rows = c.execute("select ts,secs_left,brti,spot,strike,p_up,p_mkt,p_phys from predictions where ticker=? order by ts", (tk,)).fetchall()
    step = max(1, len(rows)//600)
    out["series"] = [dict(r) for r in rows[::step]]
    out["reversals"] = [dict(r) for r in c.execute("select * from reversals order by ts desc limit 15")]
    wins = [dict(r) for r in c.execute("select * from windows order by close_ts desc limit 24")]
    for w in wins:
        # call at 10 min elapsed (300s left) and 5 min left
        for key, target in (("call_10m", 300), ("call_5m", 300)):
            pass
        for key, target in (("at10", 300), ("at5left", 300)):
            pass
        r10 = c.execute("select p_up,p_mkt,secs_left from predictions where ticker=? order by abs(secs_left-300) limit 1", (w["ticker"],)).fetchone()
        r5 = c.execute("select p_up,p_mkt,secs_left from predictions where ticker=? order by abs(secs_left-600) limit 1", (w["ticker"],)).fetchone()
        ok10 = r10 is not None and abs(r10["secs_left"] - 300) <= 20
        ok5 = r5 is not None and abs(r5["secs_left"] - 600) <= 20
        w["p10"] = r10["p_up"] if ok10 else None
        w["m10"] = r10["p_mkt"] if ok10 else None
        w["p5"] = r5["p_up"] if ok5 else None
        w["m5"] = r5["p_mkt"] if ok5 else None
        rv = c.execute("select leader_side,threat_side,reason from reversals where ticker=? order by ts limit 1", (w["ticker"],)).fetchone()
        w["rev"] = dict(rv) if rv else None
    out["windows"] = wins
    c.close()
    return out

HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Wrangler BTC 15-min engine (shadow)</title>
<style>
body{background:#0b0f14;color:#e6edf3;font-family:system-ui,Segoe UI,Roboto,sans-serif;margin:0;padding:18px}
h1{font-size:20px;margin:0 0 12px}.muted{color:#8b949e}
.grid{display:grid;grid-template-columns:repeat(6,1fr);gap:12px;margin-bottom:14px}
.card{background:#141b24;border:1px solid #243040;border-radius:10px;padding:12px}
.card .k{font-size:12px;color:#8b949e}.card .v{font-size:26px;font-weight:700;margin-top:4px}
.up{color:#3fb950}.down{color:#f85149}.warn{color:#d29922}
canvas{width:100%;height:300px;background:#141b24;border:1px solid #243040;border-radius:10px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px 8px;border-bottom:1px solid #243040;text-align:left}
h2{font-size:15px;margin:18px 0 8px}
.pill{display:inline-block;padding:2px 8px;border-radius:10px;background:#243040;font-size:12px}
</style></head><body>
<h1>Wrangler BTC 15-min engine <span class="pill">shadow mode</span> <span class="pill" id="tg">Telegram off</span> <span class="muted" id="age" style="font-size:12px"></span></h1>
<div class="grid">
<div class="card"><div class="k">Call</div><div class="v" id="call">–</div><div class="muted" id="tier"></div></div>
<div class="card"><div class="k">P(above strike)</div><div class="v" id="pup">–</div><div class="muted" id="pmkt"></div></div>
<div class="card"><div class="k">BTC (BRTI)</div><div class="v" id="px">–</div><div class="muted" id="spot"></div></div>
<div class="card"><div class="k">Strike</div><div class="v" id="strike">–</div><div class="muted" id="dist"></div></div>
<div class="card"><div class="k">Time left</div><div class="v" id="left">–</div><div class="muted" id="tk"></div></div>
<div class="card"><div class="k">Last reversal alert</div><div class="v warn" id="rev" style="font-size:18px">none</div><div class="muted" id="revwhy"></div></div>
</div>
<canvas id="ch" width="1240" height="300"></canvas>
<h2>Reversal alerts</h2><table id="rt"><thead><tr><th>Time</th><th>Window</th><th>Left</th><th>Leader → threat</th><th>Reason</th></tr></thead><tbody></tbody></table>
<h2>Recent windows</h2><table id="wt"><thead><tr><th>Close</th><th>Strike</th><th>Engine @5m in</th><th>Kalshi @5m in</th><th>Engine @10m in</th><th>Kalshi @10m in</th><th>Result</th><th>Reversal alert</th></tr></thead><tbody></tbody></table>
<script>
const f=(x,d=2)=>x==null?"–":Number(x).toLocaleString(undefined,{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=x=>x==null?"–":(x*100).toFixed(1)+"%";
const tm=t=>new Date(t*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});
function side(p){return p==null?"":(p>=0.5?"UP":"DOWN")}
function draw(s,strike){const c=document.getElementById('ch'),g=c.getContext('2d');g.clearRect(0,0,c.width,c.height);
 if(!s.length)return;const W=c.width,H=c.height,pad=40;
 const xs=s.map(r=>900-r.secs_left);let ys=[];s.forEach(r=>{if(r.brti)ys.push(r.brti);if(r.spot)ys.push(r.spot)});if(strike)ys.push(strike);
 let lo=Math.min(...ys),hi=Math.max(...ys);const m=(hi-lo)*0.1||10;lo-=m;hi+=m;
 const X=x=>pad+(x/900)*(W-pad-220),Y=y=>H-pad-(y-lo)/(hi-lo)*(H-2*pad);
 g.strokeStyle="#243040";g.fillStyle="#8b949e";g.font="11px sans-serif";
 for(let i=0;i<=5;i++){const y=lo+(hi-lo)*i/5;g.beginPath();g.moveTo(pad,Y(y));g.lineTo(W-220,Y(y));g.stroke();g.fillText(y.toFixed(0),4,Y(y)+3)}
 for(let mm=0;mm<=15;mm+=3){g.fillText(mm+"m",X(mm*60)-6,H-pad+16)}
 if(strike){g.strokeStyle="#d29922";g.setLineDash([6,4]);g.beginPath();g.moveTo(pad,Y(strike));g.lineTo(W-220,Y(strike));g.stroke();g.setLineDash([]);g.fillStyle="#d29922";g.fillText("strike "+strike.toFixed(0),W-215,Y(strike)+3)}
 const line=(k,col)=>{g.strokeStyle=col;g.lineWidth=2;g.beginPath();let st=false;s.forEach(r=>{if(r[k]==null)return;const x=X(900-r.secs_left),y=Y(r[k]);st?g.lineTo(x,y):g.moveTo(x,y);st=true});g.stroke()};
 line('brti','#58a6ff');line('spot','#8b949e');
 // probability panel on right
 const px0=W-200,pw=180;g.strokeStyle="#243040";g.strokeRect(px0,pad,pw,H-2*pad);
 const YP=p=>H-pad-p*(H-2*pad);g.fillStyle="#8b949e";g.fillText("100%",px0+pw+4,pad+4);g.fillText("50%",px0+pw+4,YP(.5)+3);g.fillText("0%",px0+pw+4,H-pad);
 g.strokeStyle="#30363d";g.beginPath();g.moveTo(px0,YP(.5));g.lineTo(px0+pw,YP(.5));g.stroke();
 const pl=(k,col)=>{g.strokeStyle=col;g.beginPath();let st=false;s.forEach(r=>{if(r[k]==null)return;const x=px0+((900-r.secs_left)/900)*pw,y=YP(r[k]);st?g.lineTo(x,y):g.moveTo(x,y);st=true});g.stroke()};
 pl('p_mkt','#8b949e');pl('p_up','#3fb950');
 g.fillStyle="#58a6ff";g.fillText("BRTI",pad+6,pad-8>10?pad-8:12);g.fillStyle="#3fb950";g.fillText("engine P(UP)",px0+6,pad-8>10?pad-8:12);g.fillStyle="#8b949e";g.fillText("Kalshi",px0+90,pad-8>10?pad-8:12);
}
async function tick(){try{const d=await (await fetch('/api/state')).json();const L=d.latest;
 if(L){const up=L.p_up>=0.5;const ce=document.getElementById('call');ce.textContent=L.call||side(L.p_up);ce.className='v '+(up?'up':'down');
 document.getElementById('tier').textContent=L.tier||'';document.getElementById('pup').textContent=pct(L.p_up);
 document.getElementById('pmkt').textContent='Kalshi '+pct(L.p_mkt)+' · model '+pct(L.p_phys);
 document.getElementById('px').textContent='$'+f(L.brti);document.getElementById('spot').textContent='spot $'+f(L.spot)+' ('+(L.spot_src||'')+')';
 document.getElementById('strike').textContent='$'+f(L.strike);const dd=L.brti-L.strike;document.getElementById('dist').textContent=(dd>=0?'+':'')+f(dd)+' vs strike';
 const s=Math.max(0,Math.round(L.secs_left));document.getElementById('left').textContent=Math.floor(s/60)+':'+String(s%60).padStart(2,'0');
 document.getElementById('tk').textContent=L.ticker;const age=Math.round(d.now-L.ts);document.getElementById('age').textContent='updated '+age+'s ago';}
 const rv=(d.reversals||[]).find(r=>L&&r.ticker===L.ticker);
 document.getElementById('rev').textContent=rv?(rv.leader_side+' → '+rv.threat_side):'none';document.getElementById('revwhy').textContent=rv?tm(rv.ts):'';
 draw(d.series||[],L&&L.strike);
 document.querySelector('#rt tbody').innerHTML=(d.reversals||[]).map(r=>`<tr><td>${tm(r.ts)}</td><td>${r.ticker.replace('KXBTC15M-','')}</td><td>${Math.floor(r.secs_left/60)}:${String(Math.round(r.secs_left%60)).padStart(2,'0')}</td><td>${r.leader_side} → ${r.threat_side}</td><td class="muted">${r.reason||''}</td></tr>`).join('');
 document.querySelector('#wt tbody').innerHTML=(d.windows||[]).map(w=>{const res=w.result?w.result.toUpperCase():'open';
  const mark=(p)=>{if(p==null)return '–';if(!w.result)return pct(p);const ok=(p>=0.5)===(res==='YES');return pct(p)+(ok?' ✓':' ✗')};
  let rvtxt='';if(w.rev){const lost=w.result?((res==='YES')!==(w.rev.leader_side==='UP')):null;rvtxt=w.rev.leader_side+' → '+w.rev.threat_side+(lost==null?'':(lost?' · leader lost':' · leader held'))}
  return `<tr><td>${new Date(w.close_ts*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})}</td><td>${f(w.strike)}</td><td>${mark(w.p5)}</td><td>${mark(w.m5)}</td><td>${mark(w.p10)}</td><td>${mark(w.m10)}</td><td class="${res==='YES'?'up':res==='NO'?'down':''}">${res}</td><td>${rvtxt}</td></tr>`}).join('');
}catch(e){document.getElementById('age').textContent='dashboard error: '+e}}
tick();setInterval(tick,2000);
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.startswith("/api/state"):
            try:
                body = json.dumps(state()).encode(); code = 200
            except Exception as e:
                body = json.dumps({"error": str(e)}).encode(); code = 500
            self.send_response(code); self.send_header("Content-Type", "application/json")
        else:
            body = HTML.encode(); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8792), H).serve_forever()
