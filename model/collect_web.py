"""측정 기록 웹 화면: exe(또는 이 파일)를 실행하면 브라우저가 열리고, 측정·저장은 collect.py 코드가 그대로 한다.

python -X utf8 model/collect_web.py [측정.csv] [--port COM3] [--session 2026-12-01] [--demo]
  --demo: 장치 없이 가짜 값으로 화면 연습(파일은 데모.csv)

화면: 구역 탭(1–80 / 81–160 / 161–240 / 검증 / 암실) + 번호 칸(완료 초록·일부 노랑) + 지금 단계 크게 +
      측정 → 값·경고 확인 → 저장/다시/버리기, 되돌리기. 키보드: Space=측정, Enter=저장, R=다시, U=되돌리기.
데이터 파일 형식은 collect.py와 같다(콘솔로 잰 파일에 이어서 기록 가능).
"""
import argparse
import datetime
import json
import os
import random
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect as C  # noqa: E402


class DemoBoard:
    """장치 없이 화면 연습용. 거리에 따라 어두워지고 가끔 값이 튀는 가짜 보드."""

    def __init__(self):
        self.buf, self.no, self.next_level = [], 0, 1000.0

    def reset_input_buffer(self):
        self.buf.clear()

    def write(self, b):
        self.no += 1
        level = self.next_level * random.uniform(0.97, 1.03)
        off = [random.uniform(0, 2) for _ in C.CHANNELS]
        shape = [0.05, 0.08, 0.06, 0.05, 0.07, 0.05, 0.06, 0.07, 0.06, 0.05, 0.08, 0.1, 0.5, 0.45, 2.0, 0.37, 0.17, 0.05]
        on = [o + level * s for o, s in zip(off, shape)]
        if random.random() < 0.05:  # 가끔 튀는 값(경고 연습)
            on[15] *= 2.5
        self.buf += [f"# raw810={int(level * 12)}",
                     f"{self.no},OFF," + ",".join(f"{v:.2f}" for v in off),
                     f"{self.no},ON," + ",".join(f"{v:.2f}" for v in on)]

    def readline(self):
        return self.buf.pop(0).encode() if self.buf else b""

    def close(self):
        pass


def in_temp(path):
    """압축을 풀지 않고 ZIP 안에서 exe를 실행하면 임시 폴더에서 돌아 기록이 사라질 수 있다."""
    p = os.path.abspath(path).lower()
    tmp = os.path.abspath(os.environ.get("TEMP", "") or "~").lower()
    return bool(os.environ.get("TEMP")) and p.startswith(tmp)


class App:
    """웹 화면의 상태와 동작. 파일 읽기·쓰기·되돌리기는 collect.Recorder의 것을 그대로 쓴다."""

    def __init__(self, path, session, device=None, baud=115200, demo=False, open_board=None):
        self.msgs = []
        self.rec = C.Recorder(path, None, session, ask=lambda p: "", say=self.msgs.append)
        self.device, self.baud, self.demo = device, baud, demo
        self.open_board = open_board or C.open_board
        self.port = None
        self.lock = threading.Lock()
        self.cur = None       # {"fid", "env", "diameter"}
        self.pending = None   # 저장 전 측정값 {"target", "vals", "warn", "dist", "rep", "label"}
        self.error = ""

    # ---------- 장치 ----------
    def connect(self, _=None):
        if self.demo:
            self.port, self.error = DemoBoard(), ""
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
                    raise RuntimeError("보드를 찾지 못했습니다. USB 선을 연결했는지 확인하세요.")
                dev = ports[0].device
            self.port, wl = self.open_board(dev, self.baud)
            self.rec.port = self.port
            self.rec.state["wl"] = wl
            self.device_name, self.error = dev, ""
            return {"ok": True}
        except Exception as e:
            self.port = None
            self.error = f"{e} (아두이노 IDE 시리얼 모니터가 켜져 있으면 닫고 「연결」을 다시 누르세요)"
            return {"ok": False, "error": self.error}

    # ---------- 상태 ----------
    def step_info(self, rows):
        if not self.cur:
            return None
        fid, env = self.cur["fid"], self.cur["env"]
        done = self.rec.done_steps(fid, env, rows)
        steps = C.STEPS[env]
        todo = [i for i, s in enumerate(steps) if s not in done]
        if not todo:
            return {"complete": True, "index": len(steps), "total": len(steps)}
        dist, rep = steps[todo[0]]
        return {"complete": False, "index": todo[0] + 1, "total": len(steps), "dist": dist, "rep": rep}

    def state(self, _=None):
        rows = self.rec.rows()
        white = self.rec.white()
        groups = []
        for name, ids, env in C.GROUPS:
            cells = []
            for i in ids:
                n = len(self.rec.done_steps(str(i), env, rows))
                cells.append({"id": i, "done": n, "dark": env == C.INDOOR and i in C.DARK_IDS})
            groups.append({"name": name, "env": env, "total": len(ids),
                           "complete": sum(c["done"] >= len(C.STEPS[env]) for c in cells), "cells": cells})
        recent = rows[-8:][::-1]
        p = self.pending
        return {
            "session": self.rec.session, "path": os.path.relpath(self.rec.path, C.app_dir()), "demo": self.demo,
            "temp": in_temp(self.rec.path),
            "connected": self.port is not None, "device": getattr(self, "device_name", "") or ("데모" if self.demo else ""),
            "error": self.error,
            "white": white and {"no": white["기준번호"], "date": white["측정일"], "time": white["측정시각"],
                                "old": white["측정일"] != self.rec.session},
            "white_cm": C.WHITE_DISTANCE,
            "groups": groups, "steps": {k: len(v) for k, v in C.STEPS.items()},
            "cur": self.cur and {**self.cur, "step": self.step_info(rows)},
            "pending": p and {"target": p["target"], "label": p["label"], "warn": p["warn"],
                              "nir": [{"c": c, "v": C.net(p["vals"], c)} for c in C.NIR]},
            "recent": [{"ref": r["기준번호"], "fid": r["과일번호"], "env": r["환경"], "dist": r["거리(cm)"],
                        "rep": r["반복(암실)"], "warn": r["경고"], "time": r["측정시각"]} for r in recent],
            "msgs": self.msgs[-5:],
        }

    # ---------- 동작 ----------
    def select(self, a):
        fid, env = str(int(a["fid"])), a["env"]
        rows = self.rec.rows()
        if self.rec.complete(fid, env, rows) and not a.get("reset"):
            return {"ok": False, "confirm": f"{fid}번 {env}은 이미 다 쟀습니다. 이전 기록을 지우고 다시 잴까요? (백업 남음)"}
        old = self.rec.diameter_of(fid, rows)
        if a.get("reset"):
            self.rec._rewrite([r for r in rows if not (r["과일번호"] == fid and r["환경"] == env)])
            self.msgs.append(f"{fid}번 {env} 이전 기록 지움(백업 남음)")
        self.cur, self.pending = {"fid": fid, "env": env, "diameter": old}, None
        return {"ok": True}

    def diameter(self, a):
        d = C.num(a.get("value"))
        if d is None:
            return {"ok": False, "error": "지름을 숫자로 입력하세요"}
        lo, hi = C.DIAMETER_RANGE
        if not lo <= d <= hi and not a.get("confirm"):
            return {"ok": False, "confirm": f"지름 {d:g}mm가 맞나요?"}
        if self.cur:
            self.cur["diameter"] = d
        return {"ok": True}

    def measure(self, a):
        if self.port is None:
            return {"ok": False, "error": "장치가 연결되지 않았습니다. 「연결」을 누르세요"}
        target = a.get("target", "fruit")
        rows = self.rec.rows()
        meta = {"target": target, "dist": None, "rep": None, "label": f"새 기준판({C.WHITE_DISTANCE}cm)"}
        white, peers = None, ()
        if target == "fruit":
            if not self.cur:
                return {"ok": False, "error": "과일 번호를 먼저 고르세요"}
            if not self.cur.get("diameter"):
                return {"ok": False, "error": "지름을 먼저 입력하세요"}
            if self.rec.white() is None:
                return {"ok": False, "error": "기준판이 없습니다. 「기준 변경」으로 먼저 찍으세요"}
            st = self.step_info(rows)
            if st["complete"]:
                return {"ok": False, "error": "이 과일은 다 쟀습니다. 다음 번호를 고르세요"}
            real = C.num(a.get("distance")) if a.get("distance") not in (None, "") else st["dist"]
            lo, hi = C.DISTANCE_RANGE
            if real is None or not lo <= real <= hi:
                return {"ok": False, "error": f"거리는 {lo}–{hi}cm 숫자로 입력하세요"}
            env = self.cur["env"]
            meta.update(dist=real, rep=st["rep"],
                        label=f"{self.cur['fid']}번 · {env} · {st['dist']}cm" + (f" {st['rep']}번째" if env == C.DARK else ""))
            white, peers = self.rec.white(), self.rec.peers(env, st["dist"], self.cur["fid"], rows)
        if target == "fruit" and self.demo:  # 데모: 거리에 따라 어둡게
            self.port.next_level = 1000.0 * (5.0 / meta["dist"]) ** 2 * 0.3
        elif target == "white" and self.demo:
            self.port.next_level = 1000.0
        with self.lock:
            try:
                vals = C.measure(self.port, self.rec.state)
            except Exception as e:
                self.port, self.error = None, f"측정 실패: {e}"
                return {"ok": False, "error": self.error}
        self.pending = {**meta, "vals": vals, "warn": C.warnings(vals, white, peers)}
        return {"ok": True}

    def save(self, _=None):
        p = self.pending
        if not p:
            return {"ok": False, "error": "저장할 측정이 없습니다"}
        now = datetime.datetime.now().strftime("%H:%M:%S")
        base = {**p["vals"], "경고": "; ".join(p["warn"]), "측정일": self.rec.session, "측정시각": now}
        if p["target"] == "white":
            n = self.rec.save_white(p["vals"], p["warn"])
            self.msgs.append(f"기준판 {n}번 저장 → 이제부터 이 기준")
        else:
            c = self.cur
            self.rec._append({**base, "기준번호": self.rec.white()["기준번호"], "과일번호": c["fid"], "환경": c["env"], "거리(cm)": f"{p['dist']:g}",
                              "반복(암실)": p["rep"], "지름(mm)": f"{c['diameter']:g}"})
        self.pending = None
        return {"ok": True}

    def retry(self, _=None):
        if not self.pending:
            return {"ok": False, "error": "다시 잴 측정이 없습니다"}
        t = self.pending["target"]
        d = self.pending["dist"]
        self.pending = None
        return self.measure({"target": t, "distance": d})

    def discard(self, _=None):
        self.pending = None
        return {"ok": True}

    def undo(self, _=None):
        if self.pending:  # 저장 전이면 그냥 버림
            self.pending = None
            return {"ok": True}
        r = self.rec.undo_last(self.cur["fid"], self.cur["env"]) if self.cur else None
        if r is None:
            r = self.rec.undo_last()
        if r is None:
            return {"ok": False, "error": "되돌릴 측정이 없습니다"}
        self.cur = {"fid": r["과일번호"], "env": r["환경"], "diameter": C.num(r["지름(mm)"])}
        return {"ok": True}

    ACTIONS = ("state", "connect", "select", "diameter", "measure", "save", "retry", "discard", "undo")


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
    """서버를 만들어 (서버, 주소)를 돌려준다. port=0이면 8765부터 빈 포트."""
    for p in ([port] if port else range(8765, 8790)):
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
    ap.add_argument("--session", help="측정일(기본: 오늘)")
    ap.add_argument("--demo", action="store_true", help="장치 없이 화면 연습")
    ap.add_argument("--http", type=int, default=0, help="웹 포트(기본 8765부터 빈 곳)")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args(argv)
    path = a.csv or os.path.join(C.app_dir(), "데모.csv" if a.demo else "측정.csv")
    app = App(path, a.session or datetime.date.today().isoformat(), a.port, a.baud, a.demo)
    app.connect()
    httpd, url = serve(app, a.http)
    print(f"측정 화면: {url}\n저장 파일: {path}\n브라우저가 안 열리면 위 주소를 크롬에 붙여 넣으세요.\n"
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
<title>귤 측정 기록</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2330;--sub:#5d6677;--line:#dfe3ea;--ok:#2f9e5b;--okbg:#e3f5ea;--part:#e0a100;--partbg:#fff4cf;
--warn:#c62828;--warnbg:#fdecec;--acc:#2563eb;--accbg:#e8efff;--dark:#6b4fd8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 "Malgun Gothic","Apple SD Gothic Neo",system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center;padding:10px 18px;background:var(--card);border-bottom:1px solid var(--line)}
header b{font-size:17px}.pill{padding:3px 10px;border-radius:99px;font-size:13px;background:var(--bg);border:1px solid var(--line)}
.pill.ok{background:var(--okbg);border-color:#b8e3c8;color:#1e6b3e}.pill.bad{background:var(--warnbg);border-color:#f3c0c0;color:var(--warn)}
.sp{flex:1}button{font:inherit;border:1px solid var(--line);background:var(--card);border-radius:8px;padding:7px 14px;cursor:pointer}
button:hover{border-color:#b9c1cf}button.pri{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:700}
button.okb{background:var(--ok);border-color:var(--ok);color:#fff;font-weight:700}button:disabled{opacity:.45;cursor:default}
kbd{font:12px ui-monospace,monospace;border:1px solid var(--line);border-bottom-width:2px;border-radius:4px;padding:0 5px;margin-left:6px;background:#fff;color:var(--sub)}
button.pri kbd,button.okb kbd{background:transparent;color:#fff;border-color:rgba(255,255,255,.6)}
main{display:grid;grid-template-columns:minmax(320px,1fr) minmax(360px,1.15fr);gap:16px;padding:16px 18px;max-width:1400px;margin:0 auto}
@media(max-width:900px){main{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.tabs{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}.tab{padding:6px 12px;border-radius:8px}
.tab.on{background:var(--accbg);border-color:var(--acc);color:var(--acc);font-weight:700}.tab small{color:var(--sub);font-weight:400;margin-left:4px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(44px,1fr));gap:5px}
.cell{position:relative;padding:7px 0;text-align:center;border-radius:6px;border:1px solid var(--line);background:#fafbfc;font-size:13px;cursor:pointer}
.cell.part{background:var(--partbg);border-color:#f0d27a}.cell.done{background:var(--okbg);border-color:#9fd8b4;color:#1e6b3e}
.cell.cur{outline:3px solid var(--acc);outline-offset:1px}.cell.dk::after{content:"";position:absolute;top:3px;right:3px;width:6px;height:6px;border-radius:50%;background:var(--dark)}
.legend{display:flex;gap:14px;flex-wrap:wrap;margin-top:10px;color:var(--sub);font-size:12.5px}.legend i{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:4px;vertical-align:-1px;border:1px solid var(--line)}
.now{font-size:30px;font-weight:800;letter-spacing:-.5px}.now .env{color:var(--dark)}.now .dist{color:var(--acc)}.step{color:var(--sub);margin-top:2px}
.row{display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin-top:14px}label{display:block;font-size:12.5px;color:var(--sub);margin-bottom:3px}
input{font:inherit;font-size:17px;padding:7px 10px;border:1px solid var(--line);border-radius:8px;width:110px}input:focus{outline:2px solid var(--acc);border-color:var(--acc)}
.big{font-size:18px;padding:12px 22px}.warnbox{margin-top:12px;padding:12px 14px;border-radius:10px;background:var(--warnbg);border:2px solid var(--warn);color:var(--warn);font-weight:700}
.warnbox div{margin:2px 0}.goodbox{margin-top:12px;padding:10px 14px;border-radius:10px;background:var(--okbg);color:#1e6b3e;font-weight:600}
.bars{display:grid;grid-template-columns:44px 1fr 70px;gap:5px 8px;align-items:center;margin-top:12px;font-size:13px}
.bar{height:14px;border-radius:4px;background:var(--acc)}.bar.neg{background:var(--warn)}.track{background:var(--bg);border-radius:4px}
.num{text-align:right;font-variant-numeric:tabular-nums;color:var(--sub)}
.err{margin:10px 18px 0;padding:10px 14px;border-radius:10px;background:var(--warnbg);color:var(--warn);border:1px solid #f3c0c0}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:5px 6px;border-bottom:1px solid var(--line);text-align:left}th{color:var(--sub);font-weight:600}
.w{color:var(--warn)}.muted{color:var(--sub)}h3{margin:0 0 8px;font-size:15px}
#modal{position:fixed;inset:0;background:rgba(20,25,35,.35);display:none;align-items:center;justify-content:center}
#modal .card{max-width:420px;font-size:16px}#modal .row{justify-content:flex-end}
</style></head><body>
<header><b>귤 측정 기록</b><span id="h-date" class="pill"></span><span id="h-dev" class="pill"></span><span id="h-white" class="pill"></span>
<span class="sp"></span><span id="h-file" class="muted" style="font-size:12.5px"></span>
<button id="b-connect">연결</button><button id="b-white">기준 변경</button><button id="b-quit">끝내기</button></header>
<div id="oldref" class="err" style="display:none"></div>
<div id="tmp" class="err" style="display:none">⚠ 압축 파일 안에서 바로 실행한 것 같습니다. 이대로 재면 기록이 임시 폴더에 저장되어 사라질 수 있습니다. 「끝내기」 후 ZIP을 <b>압축 풀기</b>한 폴더에서 fruit-collect.exe를 다시 실행하세요.</div>
<div id="err" class="err" style="display:none"></div>
<main>
<section class="card"><div class="tabs" id="tabs"></div><div class="grid" id="grid"></div>
<div class="legend"><span><i style="background:#fafbfc"></i>안 잼</span><span><i style="background:var(--partbg)"></i>일부</span>
<span><i style="background:var(--okbg)"></i>완료</span><span><i style="background:var(--dark);border-radius:50%"></i>암실도 재는 번호</span></div></section>
<section>
<div class="card" id="panel"></div>
<div class="card" style="margin-top:16px"><h3>최근 저장</h3><table id="recent"></table></div>
</section></main>
<div id="modal"><div class="card"><div id="m-text"></div><div class="row"><button id="m-no">아니요</button><button class="pri" id="m-yes">예</button></div></div></div>
<script>
let S=null, tab=0, busy=false;
const $=id=>document.getElementById(id);
async function api(name, body){
  if(busy) return; busy=true; render();
  try{
    const r=await fetch('/api/'+name,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
    const j=await r.json(); if(j.state) S=j.state;
    if(j.confirm){ busy=false; if(await ask(j.confirm)) return api(name,{...(body||{}),reset:true,confirm:true}); }
    showErr(j.ok===false && !j.confirm ? j.error : '');
    return j;
  }catch(e){ showErr('프로그램과 연결이 끊겼습니다. exe 창이 켜져 있는지 확인하세요.'); }
  finally{ busy=false; render(); }
}
function showErr(t){ $('err').style.display=t?'block':'none'; $('err').textContent=t||''; }
function ask(text){ return new Promise(res=>{ $('m-text').textContent=text; $('modal').style.display='flex';
  $('m-yes').onclick=()=>{$('modal').style.display='none';res(true)}; $('m-no').onclick=()=>{$('modal').style.display='none';res(false)}; $('m-yes').focus(); }); }
async function refresh(){ try{ S=await (await fetch('/api/state')).json(); render(); }catch(e){} }
function nextIn(g){ const need=S.steps[g.env]; const c=g.cells.find(c=>c.done<need); return c&&c.id; }
function render(){
  if(!S) return;
  $('h-date').textContent='측정일 '+S.session+(S.demo?' · 데모':'');
  const d=$('h-dev'); d.textContent=S.connected?('장치 연결됨 '+S.device):'장치 연결 안 됨'; d.className='pill '+(S.connected?'ok':'bad');
  const w=$('h-white'), W=S.white; w.textContent=W?(`지금 기준판 ${W.no}번 (${W.date.slice(5)} ${W.time.slice(0,5)})`):'기준판 없음';
  w.className='pill '+(W&&!W.old?'ok':'bad');
  $('oldref').style.display=W&&W.old?'block':'none';
  if(W&&W.old) $('oldref').textContent=`지금 기준판은 ${W.date}에 찍은 ${W.no}번입니다. 오늘 처음이면 「기준 변경」으로 새로 찍으세요(센서에서 ${S.white_cm}cm).`;
  $('h-file').textContent='저장: '+S.path; $('tmp').style.display=S.temp?'block':'none'; $('b-connect').style.display=S.connected?'none':'';
  $('b-white').disabled=busy||!S.connected||!!S.pending;
  // 탭과 칸
  $('tabs').innerHTML=S.groups.map((g,i)=>`<button class="tab ${i===tab?'on':''}" data-t="${i}">${g.name}<small>${g.complete}/${g.total}</small></button>`).join('');
  const g=S.groups[tab], need=S.steps[g.env], cur=S.cur;
  $('grid').innerHTML=g.cells.map(c=>{ const cls=c.done>=need?'done':c.done>0?'part':''; const on=cur&&cur.fid==c.id&&cur.env==g.env;
    return `<div class="cell ${cls} ${on?'cur':''} ${c.dark?'dk':''}" data-id="${c.id}">${c.id}</div>`}).join('');
  renderPanel(); renderRecent();
}
function renderPanel(){
  const p=$('panel'), c=S.cur, P=S.pending;
  let h='';
  if(P && P.target==='white'){ h+=`<div class="now">기준 변경</div><div class="step">새 기준판 값을 확인하고 저장하세요. 저장하면 다음 기준 변경 전까지 모든 측정이 이 기준으로 기록됩니다.</div>`; }
  else if(!c){ const g=S.groups[tab], n=nextIn(g);
    h+=`<div class="now muted" style="font-size:22px">${S.white?'과일 번호를 고르세요':`먼저 「기준 변경」으로 기준판을 찍으세요 (센서에서 ${S.white_cm}cm)`}</div>
        <div class="step">왼쪽 칸을 누르거나 번호를 입력${n?` · 다음 안 잰 번호 <b>${n}</b>`:''}</div>
        <div class="row"><div><label>과일 번호</label><input id="i-fid" inputmode="numeric" value="${n||''}"></div>
        <button class="pri" id="b-go">시작<kbd>Enter</kbd></button></div>`; }
  else{
    const st=c.step;
    if(st.complete){ const g=S.groups[tab], n=nextIn(g);
      h+=`<div class="now">${c.fid}번 · <span class="env">${c.env}</span> 완료 ✓</div><div class="step">${n?`다음 번호 ${n}`:'이 구역 완료'}</div>
          <div class="row">${n?`<button class="pri big" id="b-next">다음 ${n}번<kbd>N</kbd></button>`:''}<button id="b-other">다른 번호</button><button id="b-undo">되돌리기<kbd>U</kbd></button></div>`; }
    else{
      h+=`<div class="now">${c.fid}번 · <span class="env">${c.env}</span> · <span class="dist">${st.dist}cm</span>${c.env==='암실'?` ${st.rep}번째`:''}</div>
          <div class="step">${st.index}/${st.total}단계 · 센서와 귤 표면 사이 ${st.dist}cm</div>
          <div class="row"><div><label>지름(mm)</label><input id="i-dia" inputmode="decimal" value="${c.diameter??''}" placeholder="예: 78.5"></div>
          <div><label>실제 거리(cm)</label><input id="i-dist" inputmode="decimal" value="${st.dist}"></div>
          ${P?'':`<button class="pri big" id="b-measure" ${busy||!S.connected?'disabled':''}>측정<kbd>Space</kbd></button>`}
          <button id="b-other">다른 번호</button><button id="b-undo">되돌리기<kbd>U</kbd></button></div>`; }
  }
  if(P){ const mx=Math.max(1,...P.nir.map(x=>Math.abs(x.v)));
    h+=`<div class="step" style="margin-top:14px"><b>${P.label}</b> 측정값 (근적외선 켠−끈)</div><div class="bars">`+
      P.nir.map(x=>`<span>${x.c}</span><div class="track"><div class="bar ${x.v<=0?'neg':''}" style="width:${Math.max(2,Math.abs(x.v)/mx*100)}%"></div></div><span class="num">${x.v.toFixed(1)}</span>`).join('')+`</div>`;
    h+= P.warn.length?`<div class="warnbox">⚠ 경고 — 다시 재는 것을 권장<br>${P.warn.map(x=>`<div>· ${x}</div>`).join('')}</div>`:`<div class="goodbox">이상 없음</div>`;
    h+=`<div class="row"><button class="okb big" id="b-save">저장<kbd>Enter</kbd></button><button class="big" id="b-retry">다시 재기<kbd>R</kbd></button><button id="b-discard">버리기</button></div>`; }
  p.innerHTML=h;
  const fid=$('i-fid'); if(fid){ fid.focus(); fid.select(); }
}
function renderRecent(){
  $('recent').innerHTML='<tr><th>시각</th><th>번호</th><th>환경</th><th>거리</th><th>기준</th><th>경고</th></tr>'+S.recent.map(r=>
    `<tr><td>${r.time}</td><td>${r.fid}</td><td>${r.env}</td><td>${r.dist}cm${r.env==='암실'?' '+r.rep+'번째':''}</td><td>${r.ref}번</td><td class="w">${r.warn||''}</td></tr>`).join('')
    +(S.msgs.length?`<tr><td colspan="6" class="muted">${S.msgs[S.msgs.length-1]}</td></tr>`:'');
}
async function selectFid(id){ const g=S.groups[tab]; await api('select',{fid:id,env:g.env}); focusDia(); }
function focusDia(){ const d=$('i-dia'); if(d&&!d.value){ d.focus(); } }
async function doMeasure(){ const d=$('i-dia'); if(d && String(S.cur.diameter??'')!==d.value){ const r=await api('diameter',{value:d.value}); if(!r||r.ok===false) return; }
  await api('measure',{target:'fruit',distance:$('i-dist')?$('i-dist').value:''}); }
document.addEventListener('click',async e=>{ const t=e.target.closest('[data-t],[data-id],button'); if(!t||busy) return;
  if(t.tagName==='BUTTON') t.blur(); // 버튼에 포커스가 남으면 Space가 클릭으로 한 번 더 눌림
  if(t.dataset.t!==undefined){ tab=+t.dataset.t; render(); return; }
  if(t.dataset.id){ return selectFid(+t.dataset.id); }
  const id=t.id;
  if(id==='b-connect') api('connect'); else if(id==='b-white'){ if(await ask(`기준판(백색판)을 센서에서 ${S.white_cm}cm에 놓았나요? 측정합니다.`)) api('measure',{target:'white'}); }
  else if(id==='b-quit'){ if(await ask('끝낼까요? (저장은 이미 되어 있습니다)')){ await fetch('/api/quit',{method:'POST'}); document.body.innerHTML='<p style="padding:30px;font-size:18px">끝났습니다. 이 탭을 닫아도 됩니다.</p>'; } }
  else if(id==='b-go'){ const v=$('i-fid').value.trim(); if(v) selectFid(+v); }
  else if(id==='b-next'){ selectFid(nextIn(S.groups[tab])); }
  else if(id==='b-other'){ S.cur=null; api('discard'); }
  else if(id==='b-undo') api('undo'); else if(id==='b-measure') doMeasure();
  else if(id==='b-save') api('save'); else if(id==='b-retry') api('retry'); else if(id==='b-discard') api('discard');
});
document.addEventListener('keydown',async e=>{
  if($('modal').style.display==='flex'){ if(e.key==='Enter'){e.preventDefault();$('m-yes').click()} if(e.key==='Escape') $('m-no').click(); return; }
  if(busy||!S) return; const tag=e.target.tagName, inInput=tag==='INPUT';
  if(e.key==='Enter'){ e.preventDefault();
    if(S.pending) return api('save');
    if(e.target.id==='i-fid'){ const v=e.target.value.trim(); if(v) return selectFid(+v); }
    if(e.target.id==='i-dia'){ const r=await api('diameter',{value:e.target.value}); if(r&&r.ok) document.activeElement.blur(); return; }
    if(e.target.id==='i-dist' || $('b-measure')) return doMeasure();
    if($('b-next')) return $('b-next').click();
    return; }
  if(inInput) return;
  const k=e.key.toLowerCase();
  if(k===' '){ e.preventDefault(); if($('b-measure')) doMeasure(); }
  else if(k==='r'&&S.pending) api('retry'); else if(k==='u') api('undo'); else if(k==='n'&&$('b-next')) $('b-next').click();
});
document.addEventListener('keyup',e=>{ if(e.key===' '&&e.target.tagName==='BUTTON') e.preventDefault(); });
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
