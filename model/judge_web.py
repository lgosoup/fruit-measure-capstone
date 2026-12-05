"""수확 판정 프로그램(노트북): 장치를 USB로 꽂고 실행하면 브라우저 화면이 열리고, 귤을 한 번 재서
덜 익음 / 수확기 / 완숙을 보여 준다. 펌웨어는 측정 기록 때와 같은 것을 그대로 쓴다.

python -X utf8 model/judge_web.py [판정기록.csv] [--port COM3] [--model grade_최종.pkl] [--distance 7] [--demo]
  --distance: 센서를 고정한 거리(센서–귤 표면, cm). 판정 모델은 5–9cm에서 학습했다.
  --demo: 장치 없이 가짜 값으로 화면 연습(판정 값은 의미 없음)

흐름: 연결 → 현장에서 기준판 한 번(센서에서 7cm) → 귤마다 [폰 앱으로 잰 지름 입력 → 측정] → 판정.
잰 값은 측정 프로그램과 같은 형식으로 판정기록.csv(+ _기준판.csv)에 남는다(나중에 학습 자료로 쓸 수 있게).
"""
import argparse
import datetime
import json
import os
import pickle
import random
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect as C  # noqa: E402
import collect_web as CW  # noqa: E402

DEFAULT_DISTANCE_CM = 7  # 고정 거리 기본값: 학습 범위(5–9cm) 가운데, 기준판과 같은 거리


def resource(name):
    """exe 안에 같이 넣은 파일(모델) 또는 이 파일 옆 파일."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def load_model(path=None):
    with open(path or resource("grade_최종.pkl"), "rb") as f:
        return pickle.load(f)


def judge(model, vals, white, distance_cm, diameter_mm):
    """측정 한 번(측정 프로그램 형식의 값)과 기준판으로 판정. 반환: {"grade", "p": {이름: 확률}, "problem"}."""
    import pandas as pd
    import brix as B
    fruit = {**vals, "과일번호": "1", "환경": C.INDOOR, "거리(cm)": distance_cm, "반복(암실)": 1,
             "지름(mm)": diameter_mm, "기준번호": "1", "측정일": ""}
    ref = {**white, "기준번호": "1", "거리(cm)": C.WHITE_DISTANCE, "측정일": ""}
    f = B.from_korean(pd.DataFrame([fruit]))
    r = B.from_korean(pd.DataFrame([ref]))
    r["kind"] = "white"
    df = pd.concat([f, r], ignore_index=True)
    df["session"] = "1"
    for col in [f"{k}_{c}" for k in ("on", "off") for c in B.CHANNELS] + B.EXTRA:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    rows, _ = B.predict_grade(model, df)
    row = rows.iloc[0]
    p = {n: (None if pd.isna(row[f"p_{n}"]) else float(row[f"p_{n}"])) for n in model["names"]}
    return {"grade": row["grade"], "p": p, "problem": row["problem"]}


class DemoBoard(CW.DemoBoard):
    """화면 연습용. 실내등 아래처럼 끈 값에도 빛이 있게(색 지표가 「암실」로 막히지 않게)."""

    def write(self, b):
        self.no += 1
        level = self.next_level * random.uniform(0.9, 1.1)
        off = [random.uniform(3, 10) for _ in C.CHANNELS]
        shape = [0.05, 0.08, 0.06, 0.05, 0.07, 0.05, 0.06, 0.07, 0.06, 0.05, 0.08, 0.1, 0.5, 0.45, 2.0, 0.37, 0.17, 0.05]
        on = [o + level * s * random.uniform(0.95, 1.05) for o, s in zip(off, shape)]
        self.buf += [f"# raw810={int(level * 12)}",
                     f"{self.no},OFF," + ",".join(f"{v:.2f}" for v in off),
                     f"{self.no},ON," + ",".join(f"{v:.2f}" for v in on)]


class App:
    def __init__(self, path, session, device=None, baud=115200, demo=False, open_board=None,
                 model=None, distance_cm=DEFAULT_DISTANCE_CM):
        self.msgs = []
        self.rec = C.Recorder(path, None, session, ask=lambda p: "", say=self.msgs.append)
        self.device, self.baud, self.demo = device, baud, demo
        self.open_board = open_board or C.open_board
        self.model = model if model is not None else load_model()
        self.distance_cm = float(distance_cm)
        self.port, self.device_name, self.error = None, "", ""
        self.lock = threading.Lock()
        self.last = None  # 마지막 판정 {"fid", "diameter", "grade", "p", "problem", "warn", "time"}
        self.history = []

    # ---------- 장치 ----------
    def connect(self, _=None):
        if self.demo:
            self.port, self.device_name, self.error = DemoBoard(), "데모", ""
            return {"ok": True}
        try:
            if self.port is not None:
                try:
                    self.port.close()
                except Exception:
                    pass
            dev = self.device
            if not dev:
                from serial.tools import list_ports
                ports = C.board_ports(list_ports.comports())
                if not ports:
                    raise RuntimeError("장치를 찾지 못했습니다. USB 선을 연결했는지 확인하세요.")
                dev = ports[0].device
            self.port, wl = self.open_board(dev, self.baud)
            self.rec.state["wl"] = wl
            self.device_name, self.error = dev, ""
            return {"ok": True}
        except Exception as e:
            self.port = None
            self.error = f"{e} (측정 기록 프로그램이나 아두이노 시리얼 모니터가 켜져 있으면 닫고 「연결」을 다시 누르세요)"
            return {"ok": False, "error": self.error}

    def _read(self, level):
        if self.demo:
            self.port.next_level = level
        with self.lock:
            try:
                return C.measure(self.port, self.rec.state)
            except Exception as e:
                self.port, self.error = None, f"측정 실패: {e}"
                return None

    # ---------- 상태 ----------
    def white_today(self):
        w = self.rec.white()
        return w if w is not None and w["측정일"] == self.rec.session else None

    def next_fid(self):
        ids = [int(C.num(r["과일번호"]) or 0) for r in self.rec.rows()]
        return str(max(ids or [0]) + 1)

    def state(self, _=None):
        w = self.white_today()
        lo, hi = self.model["ranges"]["distance_mm"]
        return {
            "session": self.rec.session, "demo": self.demo, "path": os.path.relpath(self.rec.path, C.app_dir()),
            "temp": CW.in_temp(self.rec.path),
            "connected": self.port is not None, "device": self.device_name, "error": self.error,
            "white": w and {"no": w["기준번호"], "time": w["측정시각"]}, "white_cm": C.WHITE_DISTANCE,
            "distance_cm": self.distance_cm, "distance_range": [lo / 10, hi / 10],
            "next_fid": self.next_fid(), "last": self.last, "history": self.history[-10:][::-1],
            "names": self.model["names"], "msgs": self.msgs[-3:],
        }

    # ---------- 동작 ----------
    def white(self, _=None):
        if self.port is None:
            return {"ok": False, "error": "장치가 연결되지 않았습니다. 「연결」을 누르세요"}
        vals = self._read(1000.0)
        if vals is None:
            return {"ok": False, "error": self.error}
        warn = C.warnings(vals)
        if any("0 이하" in x for x in warn):
            return {"ok": False, "error": "기준판 신호가 0 이하입니다. 기준판을 센서 앞에 바로 놓고 다시 찍으세요"}
        n = self.rec.save_white(vals, warn)
        self.msgs.append(f"기준판 {n}번 저장")
        return {"ok": True}

    def distance(self, a):
        d = C.num(a.get("value"))
        lo, hi = self.model["ranges"]["distance_mm"]
        if d is None or not lo / 10 <= d <= hi / 10:
            return {"ok": False, "error": f"고정 거리는 {lo / 10:g}–{hi / 10:g}cm여야 합니다(판정 모델을 학습한 거리)"}
        self.distance_cm = d
        return {"ok": True}

    def measure(self, a):
        if self.port is None:
            return {"ok": False, "error": "장치가 연결되지 않았습니다. 「연결」을 누르세요"}
        white = self.white_today()
        if white is None:
            return {"ok": False, "error": f"오늘 기준판이 없습니다. 「기준판 찍기」를 먼저 하세요(센서에서 {C.WHITE_DISTANCE}cm)"}
        d = C.num(a.get("diameter"))
        lo, hi = C.DIAMETER_RANGE
        if d is None:
            return {"ok": False, "error": "폰 앱에 나온 지름(mm)을 입력하세요"}
        if not lo <= d <= hi and not a.get("confirm"):
            return {"ok": False, "confirm": f"지름 {d:g}mm가 맞나요?"}
        vals = self._read(1000.0 * (5.0 / self.distance_cm) ** 2 * 0.3)
        if vals is None:
            return {"ok": False, "error": self.error}
        warn = C.warnings(vals, white)
        res = judge(self.model, vals, white, self.distance_cm, d)
        fid, now = self.next_fid(), datetime.datetime.now().strftime("%H:%M:%S")
        self.rec._append({**vals, "과일번호": fid, "환경": C.INDOOR, "거리(cm)": f"{self.distance_cm:g}", "반복(암실)": 1,
                          "지름(mm)": f"{d:g}", "기준번호": white["기준번호"], "경고": "; ".join(warn),
                          "측정일": self.rec.session, "측정시각": now})
        self.last = {"fid": fid, "diameter": d, **res, "warn": warn, "time": now}
        self.history.append(self.last)
        return {"ok": True}

    ACTIONS = ("state", "connect", "white", "distance", "measure")


def make_handler(app, stop):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if self.path == "/api/state":
                return self._send(200, json.dumps(app.state(), ensure_ascii=False), "application/json")
            self._send(404, "not found", "text/plain")

        def do_POST(self):
            name = self.path.removeprefix("/api/")
            if name == "quit":
                self._send(200, "{}", "application/json")
                threading.Thread(target=stop, daemon=True).start()
                return
            if name not in App.ACTIONS:
                return self._send(404, "{}", "application/json")
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            try:
                out = getattr(app, name)(body)
            except Exception as e:
                out = {"ok": False, "error": f"오류: {e}"}
            out["state"] = app.state()
            self._send(200, json.dumps(out, ensure_ascii=False), "application/json")
    return H


def serve(app, port=0):
    for p in ([port] if port else range(8795, 8820)):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), None)
            break
        except OSError:
            continue
    else:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    httpd.RequestHandlerClass = make_handler(app, httpd.shutdown)
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?")
    ap.add_argument("--port", help="예: COM3 (없으면 자동)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--model", help="판정 모델 파일(기본: 같이 들어 있는 grade_최종.pkl)")
    ap.add_argument("--distance", type=float, default=DEFAULT_DISTANCE_CM, help="센서 고정 거리 cm(기본 7)")
    ap.add_argument("--demo", action="store_true", help="장치 없이 화면 연습")
    ap.add_argument("--http", type=int, default=0)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    path = a.csv or os.path.join(C.app_dir(), "판정데모.csv" if a.demo else "판정기록.csv")
    app = App(path, datetime.date.today().isoformat(), a.port, a.baud, a.demo,
              model=load_model(a.model), distance_cm=a.distance)
    app.connect()
    httpd, url = serve(app, a.http)
    print(f"판정 화면: {url}\n기록 파일: {path}\n브라우저가 안 열리면 위 주소를 크롬에 붙여 넣으세요.\n"
          f"이 창을 닫거나 화면의 「끝내기」를 누르면 끝납니다.")
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    finally:
        if app.port is not None:
            try:
                app.port.close()
            except Exception:
                pass
    return 0


PAGE = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>귤 수확 판정</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2330;--sub:#5d6677;--line:#dfe3ea;--ok:#2f9e5b;--okbg:#e3f5ea;
--warn:#c62828;--warnbg:#fdecec;--acc:#2563eb;--g0:#3f8f3f;--g1:#d98a00;--g2:#d4462b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 "Malgun Gothic","Apple SD Gothic Neo",system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;padding:10px 18px;background:var(--card);border-bottom:1px solid var(--line)}
header b{font-size:18px}.pill{padding:3px 10px;border-radius:99px;font-size:13px;background:var(--bg);border:1px solid var(--line)}
.pill.ok{background:var(--okbg);border-color:#b8e3c8;color:#1e6b3e}.pill.bad{background:var(--warnbg);border-color:#f3c0c0;color:var(--warn)}
.sp{flex:1}button{font:inherit;border:1px solid var(--line);background:var(--card);border-radius:8px;padding:8px 16px;cursor:pointer}
button.pri{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:700}button:disabled{opacity:.45;cursor:default}
kbd{font:12px ui-monospace,monospace;border:1px solid rgba(255,255,255,.6);border-radius:4px;padding:0 5px;margin-left:8px}
main{max-width:880px;margin:0 auto;padding:16px 18px;display:grid;gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px}
.row{display:flex;gap:12px;align-items:end;flex-wrap:wrap}label{display:block;font-size:13px;color:var(--sub);margin-bottom:3px}
input{font:inherit;font-size:22px;padding:8px 12px;border:1px solid var(--line);border-radius:8px;width:150px}input.s{font-size:16px;width:80px}
.big{font-size:22px;padding:14px 30px}.err{padding:10px 14px;border-radius:10px;background:var(--warnbg);color:var(--warn);border:1px solid #f3c0c0}
.grade{font-size:56px;font-weight:800;letter-spacing:-1px;margin:4px 0}.note{color:var(--sub)}
.bars{display:grid;grid-template-columns:70px 1fr 50px;gap:6px 10px;align-items:center;margin-top:12px}
.track{background:var(--bg);border-radius:5px;height:18px}.bar{height:18px;border-radius:5px}.num{text-align:right;color:var(--sub)}
.warnbox{margin-top:12px;padding:12px 14px;border-radius:10px;background:var(--warnbg);border:2px solid var(--warn);color:var(--warn);font-weight:700}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:5px 6px;border-bottom:1px solid var(--line);text-align:left}th{color:var(--sub);font-weight:600}
.muted{color:var(--sub)}h3{margin:0 0 8px;font-size:15px}
#modal{position:fixed;inset:0;background:rgba(20,25,35,.35);display:none;align-items:center;justify-content:center}
#modal .card{max-width:420px}#modal .row{justify-content:flex-end;margin-top:12px}
</style></head><body>
<header><b>귤 수확 판정</b><span id="h-dev" class="pill"></span><span id="h-white" class="pill"></span>
<span class="sp"></span><span id="h-file" class="muted" style="font-size:12.5px"></span>
<button id="b-connect">연결</button><button id="b-white">기준판 찍기</button><button id="b-quit">끝내기</button></header>
<main>
<div id="tmp" class="err" style="display:none">⚠ 압축 파일 안에서 바로 실행한 것 같습니다. 기록이 사라질 수 있으니 ZIP을 압축 풀기한 폴더에서 다시 실행하세요.</div>
<div id="err" class="err" style="display:none"></div>
<div class="card" id="panel"></div>
<div class="card" id="result" style="display:none"></div>
<div class="card"><h3>오늘 판정</h3><table id="hist"></table></div>
</main>
<div id="modal"><div class="card"><div id="m-text"></div><div class="row"><button id="m-no">아니요</button><button class="pri" id="m-yes">예</button></div></div></div>
<script>
let S=null, busy=false, dia='';
const $=id=>document.getElementById(id);
const COLORS={'덜 익음':'var(--g0)','수확기':'var(--g1)','완숙':'var(--g2)'};
const NOTE={'덜 익음':'당도 11.6 미만으로 보임 · 더 기다리기','수확기':'당도 11.6–13.3으로 보임 · 따도 됨','완숙':'당도 13.3 이상으로 보임 · 서둘러 수확'};
async function api(name, body){
  if(busy) return; busy=true; render();
  try{
    const r=await fetch('/api/'+name,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
    const j=await r.json(); if(j.state) S=j.state;
    if(j.confirm){ busy=false; if(await ask(j.confirm)) return api(name,{...(body||{}),confirm:true}); }
    showErr(j.ok===false && !j.confirm ? j.error : '');
    return j;
  }catch(e){ showErr('프로그램과 연결이 끊겼습니다. 프로그램 창이 켜져 있는지 확인하세요.'); }
  finally{ busy=false; render(); }
}
function showErr(t){ $('err').style.display=t?'block':'none'; $('err').textContent=t||''; }
function ask(text){ return new Promise(res=>{ $('m-text').textContent=text; $('modal').style.display='flex';
  $('m-yes').onclick=()=>{$('modal').style.display='none';res(true)}; $('m-no').onclick=()=>{$('modal').style.display='none';res(false)}; $('m-yes').focus(); }); }
async function refresh(){ try{ S=await (await fetch('/api/state')).json(); render(); }catch(e){} }
function render(){
  if(!S) return;
  const d=$('h-dev'); d.textContent=S.connected?('장치 연결됨 '+S.device):'장치 연결 안 됨'; d.className='pill '+(S.connected?'ok':'bad');
  const w=$('h-white'); w.textContent=S.white?`기준판 ${S.white.no}번 (${S.white.time.slice(0,5)})`:'오늘 기준판 없음'; w.className='pill '+(S.white?'ok':'bad');
  $('h-file').textContent='기록: '+S.path+(S.demo?' · 데모(판정 의미 없음)':''); $('tmp').style.display=S.temp?'block':'none';
  $('b-connect').style.display=S.connected?'none':''; $('b-white').disabled=busy||!S.connected;
  const keep=document.activeElement&&document.activeElement.id; const cur=$('i-dia'); if(cur) dia=cur.value;
  let h;
  if(!S.white) h=`<div style="font-size:22px;font-weight:700">현장에 왔으면 먼저 「기준판 찍기」</div>
    <div class="note">흰 기준판을 센서에서 ${S.white_cm}cm에 놓고 누르세요. 실내라 조명이 안 바뀌면 오늘 한 번이면 됩니다.</div>`;
  else h=`<div class="row"><div><label>지름(mm) · 폰 앱에 나온 값</label><input id="i-dia" inputmode="decimal" placeholder="예: 62" value="${dia}"></div>
    <button class="pri big" id="b-measure" ${busy||!S.connected?'disabled':''}>판정<kbd>Enter</kbd></button>
    <div><label>센서 고정 거리(cm)</label><input class="s" id="i-dist" inputmode="decimal" value="${S.distance_cm}"></div></div>
    <div class="note" style="margin-top:8px">${S.next_fid}번째 귤 · 귤을 센서 앞 고정 자리에 놓고 판정을 누르세요 (한 번 측정)</div>`;
  $('panel').innerHTML=h;
  if(keep&&$(keep)) $(keep).focus(); else if($('i-dia')&&!busy) $('i-dia').focus();
  const L=S.last, R=$('result');
  if(!L){ R.style.display='none'; }
  else{ R.style.display='';
    let r=`<div class="muted">${L.fid}번째 귤 · 지름 ${L.diameter}mm · ${L.time}</div>`;
    if(L.grade){ r+=`<div class="grade" style="color:${COLORS[L.grade]}">${L.grade}</div><div class="note">${NOTE[L.grade]}</div><div class="bars">`+
      S.names.map(n=>`<span>${n}</span><div class="track"><div class="bar" style="width:${Math.max(1,(L.p[n]||0)*100)}%;background:${COLORS[n]}"></div></div><span class="num">${Math.round((L.p[n]||0)*100)}%</span>`).join('')+'</div>'; }
    else r+=`<div class="grade" style="color:var(--warn);font-size:40px">다시 재기</div><div class="note">판정할 수 없는 측정: ${L.problem}</div>`;
    if(L.warn.length) r+=`<div class="warnbox">⚠ ${L.warn.join(' · ')} → 다시 재는 것을 권장</div>`;
    R.innerHTML=r; }
  $('hist').innerHTML='<tr><th>시각</th><th>번째</th><th>지름</th><th>판정</th></tr>'+S.history.map(x=>
    `<tr><td>${x.time}</td><td>${x.fid}</td><td>${x.diameter}mm</td><td style="color:${x.grade?COLORS[x.grade]:'var(--warn)'};font-weight:700">${x.grade||'다시 재기'}</td></tr>`).join('');
}
async function doMeasure(){
  const di=$('i-dist'); if(di && +di.value!==S.distance_cm){ const r=await api('distance',{value:di.value}); if(!r||r.ok===false) return; }
  const v=$('i-dia').value.trim(); const r=await api('measure',{diameter:v}); if(r&&r.ok){ dia=''; render(); $('i-dia').focus(); }
}
document.addEventListener('click',async e=>{ const t=e.target.closest('button'); if(!t||busy) return; t.blur();
  if(t.id==='b-connect') api('connect');
  else if(t.id==='b-white'){ if(await ask(`흰 기준판을 센서에서 ${S.white_cm}cm에 놓았나요?`)) api('white'); }
  else if(t.id==='b-measure') doMeasure();
  else if(t.id==='b-quit'){ if(await ask('끝낼까요? (기록은 이미 저장되어 있습니다)')){ await fetch('/api/quit',{method:'POST'}); document.body.innerHTML='<p style="padding:30px;font-size:18px">끝났습니다. 이 탭을 닫아도 됩니다.</p>'; } }
});
document.addEventListener('keydown',e=>{
  if($('modal').style.display==='flex'){ if(e.key==='Enter'){e.preventDefault();$('m-yes').click()} if(e.key==='Escape') $('m-no').click(); return; }
  if(e.key==='Enter'&&!busy&&$('b-measure')){ e.preventDefault(); doMeasure(); }
});
refresh(); setInterval(()=>{ if(!busy && document.activeElement.tagName!=='INPUT') refresh(); }, 4000);
</script></body></html>
"""

if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        code = 0
    except Exception as e:
        print(f"\n오류: {e}")
        code = 1
        if getattr(sys, "frozen", False):
            try:
                input("\nEnter를 누르면 창이 닫힙니다")
            except EOFError:
                pass
    sys.exit(code)
