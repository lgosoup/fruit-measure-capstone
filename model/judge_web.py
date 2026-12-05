"""수확 판정 프로그램(노트북): 장치를 USB로 꽂고 실행하면 브라우저 화면이 열리고, 귤을 한 번 재서
덜 익음 / 수확기 / 완숙을 보여 준다. 펌웨어는 측정 기록 때와 같은 것을 그대로 쓴다.

python -X utf8 model/judge_web.py [판정기록.csv] [--port COM3] [--model grade_최종.pkl] [--distance 7] [--demo]
  --distance: 센서를 고정한 거리(센서–귤 표면, cm). 판정 모델은 5–9cm에서 학습했다.
  --demo: 장치 없이 가짜 값으로 화면 연습(판정 값은 의미 없음)

흐름: 연결 → 현장에서 기준판 한 번(센서에서 7cm) → 귤마다 [폰 앱으로 잰 지름 입력 → 측정] → 판정.
잰 값은 판정기록.csv(+ _기준판.csv)에 남는다(측정 프로그램과 같은 형식).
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


class Server(ThreadingHTTPServer):
    # 윈도우에서 주소 재사용을 켜면 이미 켜진 프로그램과 같은 포트를 같이 잡아 화면이 엉뚱한 쪽에 붙는다
    allow_reuse_address = False


def serve(app, port=0):
    for p in ([port] if port else range(8795, 8820)):
        try:
            httpd = Server(("127.0.0.1", p), None)
            break
        except OSError:
            continue
    else:
        httpd = Server(("127.0.0.1", 0), None)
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
:root{--bg:#f4f1ea;--card:#fff;--ink:#1f2a1f;--sub:#5f6b5f;--line:#e3ddd0;--acc:#e8762b;--accd:#c85f17;--leaf:#2f7d32;
--g0:#4f9a3a;--g0bg:#e9f4e3;--g1:#e39b12;--g1bg:#fdf3dc;--g2:#d9531e;--g2bg:#fce8de;--warn:#c62828;--warnbg:#fdecec;--okbg:#e6f3e6}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 "Malgun Gothic","Apple SD Gothic Neo",system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;padding:12px 22px;background:linear-gradient(90deg,#2f5d2f,#3f7a35);color:#fff}
header .logo{width:34px;height:34px}header b{font-size:21px;letter-spacing:-.3px}header .tag{opacity:.85;font-size:13.5px}
.pill{padding:3px 11px;border-radius:99px;font-size:13px;background:rgba(255,255,255,.15);border:1px solid rgba(255,255,255,.35)}
.pill.ok::before{content:"● ";color:#9be89b}.pill.bad::before{content:"● ";color:#ffb3a8}
.sp{flex:1}button{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:9px;padding:8px 16px;cursor:pointer}
header button{background:rgba(255,255,255,.12);border-color:rgba(255,255,255,.45);color:#fff}header button:hover{background:rgba(255,255,255,.22)}
header button.mini{font-size:12.5px;padding:4px 10px;opacity:.75}header button.mini:hover{opacity:1}
.nowhite{margin-bottom:12px;padding:8px 12px;border-radius:9px;background:var(--warnbg);color:var(--warn);font-size:14px}
button.pri{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:700}button.pri:hover{background:var(--accd)}button:disabled{opacity:.45;cursor:default}
kbd{font:12px ui-monospace,monospace;border:1px solid rgba(255,255,255,.6);border-radius:4px;padding:0 5px;margin-left:8px}
main{max-width:1320px;margin:0 auto;padding:18px 22px;display:grid;grid-template-columns:minmax(0,1.25fr) minmax(330px,.9fr);gap:18px}
@media(max-width:1000px){main{grid-template-columns:1fr}}
.col{display:grid;gap:16px;align-content:start}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 20px;box-shadow:0 1px 2px rgba(60,50,20,.05)}
h3{margin:0 0 10px;font-size:16px;color:var(--leaf)}.muted{color:var(--sub)}.small{font-size:13.5px}
.err{padding:10px 14px;border-radius:10px;background:var(--warnbg);color:var(--warn);border:1px solid #f3c0c0}
/* 단계 */
.steps{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.st{display:flex;gap:10px;align-items:center;padding:10px 12px;border-radius:12px;border:2px solid var(--line);background:#fbfaf6;color:var(--sub)}
.st .n{flex:none;width:30px;height:30px;border-radius:50%;display:grid;place-items:center;font-weight:800;background:var(--line);color:#fff}
.st b{display:block;color:var(--ink);font-size:15px}.st span{font-size:12.5px}
.st.on{border-color:var(--acc);background:#fff6ee}.st.on .n{background:var(--acc)}.st.done .n{background:var(--leaf)}.st.done .n::after{content:"✓"}.st.done .n i{display:none}
/* 입력 */
.row{display:flex;gap:14px;align-items:end;flex-wrap:wrap}label{display:block;font-size:13px;color:var(--sub);margin-bottom:4px}
input{font:inherit;font-size:26px;font-weight:700;padding:8px 12px;border:2px solid var(--line);border-radius:10px;width:160px}
input:focus{outline:none;border-color:var(--acc)}input.s{font-size:18px;width:84px}
.big{font-size:24px;padding:14px 34px;border-radius:12px}
.dist{display:flex;gap:14px;align-items:center;margin-top:14px;padding:10px 12px;background:#fbfaf6;border-radius:12px}
.dist svg{flex:none}
/* 결과 */
.result{border-width:3px}.grade{font-size:68px;font-weight:900;letter-spacing:-2px;line-height:1.1;margin:2px 0 4px}
.verdict{display:flex;gap:18px;align-items:center}.verdict svg{flex:none}
.note{font-size:18px;font-weight:600}
.scale{margin-top:16px}.zones{display:grid;grid-template-columns:1fr 1fr 1fr;gap:4px}
.zone{padding:8px 6px;text-align:center;border-radius:8px;font-weight:700;font-size:14px;opacity:.35;border:2px solid transparent}
.zone small{display:block;font-weight:400;font-size:12px}.zone.on{opacity:1;border-color:currentColor}
.stack{display:flex;height:26px;border-radius:8px;overflow:hidden;margin-top:8px;background:var(--line)}
.stack div{display:grid;place-items:center;color:#fff;font-size:13px;font-weight:700;white-space:nowrap;overflow:hidden;transition:width .4s}
.legend{display:flex;gap:16px;margin-top:6px;font-size:13px;color:var(--sub)}
.warnbox{margin-top:12px;padding:11px 14px;border-radius:10px;background:var(--warnbg);border:2px solid var(--warn);color:var(--warn);font-weight:700}
.empty{display:flex;gap:16px;align-items:center;color:var(--sub)}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:6px;border-bottom:1px solid var(--line);text-align:left}th{color:var(--sub);font-weight:600}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
/* 설명 */
.hw{margin-bottom:14px}.hw b{display:block;margin-bottom:6px}.how ol{margin:0;padding-left:0;list-style:none;counter-reset:h}.how li{counter-increment:h;position:relative;padding-left:34px;margin:0 0 12px}
.how li::before{content:counter(h);position:absolute;left:0;top:1px;width:24px;height:24px;border-radius:50%;background:var(--leaf);color:#fff;font-weight:800;font-size:13px;display:grid;place-items:center}
.how b{display:block}.spec{display:block;height:16px;border-radius:5px;margin:6px 0 2px;
background:linear-gradient(90deg,#7b3fbf 0%,#3a5bd9 12%,#1fa5b8 24%,#3db34a 36%,#e9d43a 48%,#f08a24 60%,#d93b2b 72%,#7a1f1f 84%,#3a2a2a 100%)}
.wl{display:flex;justify-content:space-between;font-size:11px;color:var(--sub)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}.chip{font-size:12.5px;padding:3px 9px;border-radius:99px;background:#f1efe7;border:1px solid var(--line)}
.chip i{font-style:normal;font-weight:700;color:var(--leaf);margin-right:3px}
.trust{display:flex;gap:12px;align-items:center;padding:12px;border-radius:12px;background:var(--okbg)}
.trust .num{font-size:34px;font-weight:900;color:var(--leaf);line-height:1;white-space:nowrap}
#modal{position:fixed;inset:0;background:rgba(20,25,15,.4);display:none;align-items:center;justify-content:center}
#modal .card{max-width:440px;font-size:17px}#modal .row{justify-content:flex-end;margin-top:14px}
</style></head><body>
<header>
<svg class="logo" viewBox="0 0 40 40"><path d="M21 6c3-4 9-4 11-2-3 1-6 3-8 6z" fill="#8fd16a"/><circle cx="20" cy="23" r="14" fill="#f39a2d"/><circle cx="15" cy="18" r="3" fill="#ffc06b" opacity=".7"/></svg>
<div><b>귤 수확 판정</b> <span class="tag">근적외선 + 스마트폰 · 비파괴</span></div>
<span id="h-dev" class="pill"></span><span id="h-white" class="pill"></span>
<span class="sp"></span>
<button id="b-connect">연결</button><button id="b-quit">끝내기</button><button id="b-white" class="mini" title="흰 기준판을 센서에서 7cm에 놓고 누르세요(현장에서 처음 한 번)">기준판</button></header>
<main>
<div class="col">
  <div id="tmp" class="err" style="display:none">⚠ 압축 파일 안에서 바로 실행한 것 같습니다. 기록이 사라질 수 있으니 ZIP을 압축 풀기한 폴더에서 다시 실행하세요.</div>
  <div id="err" class="err" style="display:none"></div>
  <div class="card"><div class="steps" id="steps"></div></div>
  <div class="card" id="panel"></div>
  <div class="card result" id="result"></div>
  <div class="card"><h3>오늘 판정</h3><table id="hist"></table></div>
</div>
<div class="col">
  <div class="card how"><h3>어떻게 판정하나요?</h3>
    <div class="hw"><b>① 파장마다 보는 것이 다르다 <span class="muted small">(비파괴 측정 원리)</span></b>
    <svg viewBox="0 0 400 148" width="100%">
      <defs><linearGradient id="sp" x1="0" x2="1"><stop offset="0" stop-color="#6a3fc0"/><stop offset=".1" stop-color="#3a5bd9"/><stop offset=".2" stop-color="#1fa5b8"/>
        <stop offset=".3" stop-color="#3db34a"/><stop offset=".38" stop-color="#e9d43a"/><stop offset=".45" stop-color="#f08a24"/><stop offset=".5" stop-color="#d93b2b"/>
        <stop offset=".55" stop-color="#7a1f1f"/><stop offset="1" stop-color="#2a2222"/></linearGradient></defs>
      <g font-size="11" fill="#5f6b5f" text-anchor="middle">
      <path d="M20 22v-6h180v6" fill="none" stroke="#bdb8ad"/><text x="110" y="11" fill="#9a958b">실내 빛 · 껍질 색</text>
      <path d="M218 22v-6h126v6" fill="none" stroke="#e8762b" stroke-width="2"/><text x="281" y="11" fill="#c85f17" font-weight="800" font-size="12.5">장치 LED · 근적외선</text>
      <rect x="20" y="26" width="360" height="18" rx="4" fill="url(#sp)"/>
      <text x="20" y="58">400</text><text x="200" y="58">700nm</text><text x="380" y="58">1000</text></g>
      <g font-size="11" text-anchor="middle" font-weight="700">
      <circle cx="56" cy="35" r="7" fill="#fff" stroke="#a9a49a" stroke-width="1.5"/><text x="56" y="39" fill="#8a857b">1</text>
      <circle cx="188" cy="35" r="7" fill="#fff" stroke="#a9a49a" stroke-width="1.5"/><text x="188" y="39" fill="#8a857b">2</text></g>
      <g font-size="12.5" text-anchor="middle" font-weight="800" fill="#fff">
      <circle cx="218" cy="35" r="10.5" fill="#2f7d32" stroke="#fff" stroke-width="2"/><text x="218" y="39.5">3</text>
      <circle cx="320" cy="35" r="10.5" fill="#d9531e" stroke="#fff" stroke-width="2"/><text x="320" y="39.5">4</text>
      <circle cx="344" cy="35" r="10.5" fill="#2b6cb0" stroke="#fff" stroke-width="2"/><text x="344" y="39.5">5</text></g>
      <g font-size="12" fill="#8a857b">
      <text x="20" y="86">1 460nm 주황 색소</text>
      <text x="20" y="108">2 680nm 초록 엽록소</text>
      <text x="20" y="130">+ 폰으로 잰 지름</text></g>
      <rect x="186" y="66" width="208" height="76" rx="10" fill="#fff3e8" stroke="#e8762b" stroke-width="2"/>
      <g font-size="14" font-weight="800">
      <text x="198" y="88"><tspan fill="#2f7d32">3</tspan><tspan fill="#1f2a1f" dx="6">730nm 엽록소 경계</tspan></text>
      <text x="198" y="110"><tspan fill="#d9531e">4</tspan><tspan fill="#1f2a1f" dx="6">900nm 당 (C–H)</tspan></text>
      <text x="198" y="132"><tspan fill="#2b6cb0">5</tspan><tspan fill="#1f2a1f" dx="6">940nm 수분 (O–H)</tspan></text></g>
    </svg></div>
    <div class="hw"><b>② 빛을 켜고 끄며 두 번 잰다 <span class="muted small">(비접촉 원리)</span></b>
    <svg viewBox="0 0 400 118" width="100%">
      <g font-size="13" text-anchor="middle" fill="#1f2a1f">
      <rect x="30" y="18" width="56" height="34" fill="#c9c4b8"/><rect x="30" y="52" width="56" height="44" fill="#e8762b"/>
      <text x="58" y="112">LED 켬</text><text x="58" y="40" font-size="11" fill="#5f6b5f">주변 빛</text><text x="58" y="79" font-size="11" fill="#fff">장치 빛</text>
      <text x="122" y="64" font-size="26" fill="#5f6b5f">−</text>
      <rect x="158" y="62" width="56" height="34" fill="#c9c4b8"/><text x="186" y="112">LED 끔</text><text x="186" y="84" font-size="11" fill="#5f6b5f">주변 빛</text>
      <text x="250" y="64" font-size="26" fill="#5f6b5f">=</text>
      <rect x="286" y="52" width="56" height="44" fill="#e8762b"/><text x="314" y="112" font-weight="700">귤 반사만</text><text x="314" y="79" font-size="11" fill="#fff">장치 빛</text>
      <circle cx="58" cy="8" r="5" fill="#ffb347"/><circle cx="186" cy="8" r="5" fill="none" stroke="#9a9a9a"/></g>
    </svg></div>
  </div>
  <div class="card"><h3>정확도</h3>
    <div style="display:flex;align-items:center;gap:16px">
      <div style="font-size:64px;font-weight:900;color:var(--leaf);line-height:1;white-space:nowrap">98<span style="font-size:34px">%</span></div>
      <div><div style="font-size:17px;font-weight:800">덜 익음 ↔ 완숙 구분</div>
      <div class="small muted">덜 익은 귤을 완숙으로, 완숙 귤을 덜 익음으로 잘못 보지 않음</div></div>
    </div>
    <svg viewBox="0 0 400 64" width="100%" style="margin-top:10px">
      <g font-size="14" font-weight="700" text-anchor="middle">
      <rect x="10" y="20" width="120" height="38" rx="8" fill="#e9f4e3" stroke="#4f9a3a" stroke-width="2"/><text x="70" y="44" fill="#4f9a3a">덜 익음</text>
      <rect x="140" y="20" width="120" height="38" rx="8" fill="#fdf3dc"/><text x="200" y="44" fill="#e39b12">수확기</text>
      <rect x="270" y="20" width="120" height="38" rx="8" fill="#fce8de" stroke="#d9531e" stroke-width="2"/><text x="330" y="44" fill="#d9531e">완숙</text></g>
      <path d="M70 12 H330" stroke="#2f7d32" stroke-width="2.5" marker-start="url(#ar)" marker-end="url(#ar)"/>
      <defs><marker id="ar" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#2f7d32"/></marker></defs>
    </svg>
    <div class="small muted" style="text-align:center">목표: 덜 익은 귤과 완숙 귤을 가려내기</div>
  </div>
</div>
</main>
<div id="modal"><div class="card"><div id="m-text"></div><div class="row"><button id="m-no">아니요</button><button class="pri" id="m-yes">예</button></div></div></div>
<script>
let S=null, busy=false, dia='';
const $=id=>document.getElementById(id);
const COLORS={'덜 익음':'var(--g0)','수확기':'var(--g1)','완숙':'var(--g2)'};
const BG={'덜 익음':'var(--g0bg)','수확기':'var(--g1bg)','완숙':'var(--g2bg)'};
const NOTE={'덜 익음':'더 기다리세요','수확기':'따도 됩니다','완숙':'서둘러 수확하세요'};
const RANGE={'덜 익음':'당도 11.6 미만','수확기':'당도 11.6–13.3','완숙':'당도 13.3 이상'};
function citrus(c, size){ // 판정 색 귤 그림
  const fill={'덜 익음':'#8cbf4a','수확기':'#f2a531','완숙':'#ea6a1f'}[c]||'#cfcfcf';
  return `<svg width="${size}" height="${size}" viewBox="0 0 40 40"><path d="M21 7c3-4 9-4 11-2-3 1-6 3-8 6z" fill="#5fa83f"/><circle cx="20" cy="23" r="14" fill="${fill}"/><circle cx="15" cy="18" r="3.2" fill="#fff" opacity=".35"/></svg>`; }
function distSvg(cm){ // 센서 — 선 — 귤 표면
  return `<svg width="250" height="70" viewBox="0 0 250 70"><rect x="4" y="18" width="26" height="34" rx="4" fill="#3b4a3b"/><circle cx="30" cy="35" r="3" fill="#ff6a5a"/>
  <line x1="34" y1="35" x2="150" y2="35" stroke="#e8762b" stroke-width="2" marker-end="url(#a)" marker-start="url(#a)"/>
  <defs><marker id="a" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#e8762b"/></marker></defs>
  <text x="92" y="27" text-anchor="middle" font-size="14" font-weight="700" fill="#c85f17">${cm}cm</text>
  <line x1="153" y1="6" x2="153" y2="66" stroke="#1f2a1f" stroke-width="2" stroke-dasharray="4 3"/>
  <circle cx="183" cy="35" r="30" fill="#f2a531"/><path d="M185 6c3-4 9-3 10-1-3 1-6 2-8 4z" fill="#5fa83f"/>
  <text x="17" y="66" text-anchor="middle" font-size="10" fill="#5f6b5f">센서</text></svg>`; }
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
  const w=$('h-white'); w.textContent='오늘 기준판 없음'; w.className='pill bad'; w.style.display=S.white?'none':'';
  $('tmp').style.display=S.temp?'block':'none';
  $('b-connect').style.display=S.connected?'none':''; $('b-white').disabled=busy||!S.connected;
  // 단계 표시
  const steps=[['스마트폰 카메라','귤 크기와 거리를 잰다'],['근적외선 측정',''],['수확 시기 판정','덜 익음 / 수확기 / 완숙']];
  $('steps').innerHTML=steps.map((s,i)=>`<div class="st on"><div class="n"><i>${i+1}</i></div><div><b>${s[0]}</b>${s[1]?`<span>${s[1]}</span>`:''}</div></div>`).join('');
  // 입력
  const keep=document.activeElement&&document.activeElement.id; const cur=$('i-dia'); if(cur) dia=cur.value;
  let h;
  h=(S.white?'':`<div class="nowhite">오늘 기준판이 없습니다 · 흰 판을 센서에서 ${S.white_cm}cm에 놓고 오른쪽 위 「기준판」을 한 번 누르세요</div>`)+`<div class="row"><div><label>지름(mm) · 폰 앱에 나온 값</label><input id="i-dia" inputmode="decimal" placeholder="예: 62" value="${dia}"></div>
    <button class="pri big" id="b-measure" ${busy||!S.connected?'disabled':''}>${busy?'측정 중…':'판정'}<kbd>Enter</kbd></button></div>
    <div class="dist">${distSvg(S.distance_cm)}<div><label>센서 고정 거리(cm)</label><input class="s" id="i-dist" inputmode="decimal" value="${S.distance_cm}">
    <div class="small muted" style="margin-top:4px">귤 <b>표면</b>이 이 거리의 선에 닿게 놓습니다</div></div></div>
    <div class="small muted" style="margin-top:8px">${S.next_fid}번째 귤 · 한 번 측정</div>`;
  $('panel').innerHTML=h;
  if(keep&&$(keep)) $(keep).focus(); else if($('i-dia')&&!busy) $('i-dia').focus();
  // 결과
  const L=S.last, R=$('result');
  if(!L){ R.style.borderColor='var(--line)'; R.style.background='var(--card)';
    R.innerHTML=`<div class="empty">${citrus('',64)}<div><div style="font-size:20px;font-weight:700;color:var(--ink)">판정 결과가 여기에 나옵니다</div><div class="small">덜 익음 / 수확기 / 완숙과 각 단계의 확률</div></div></div>`+zones(null,null); }
  else if(!L.grade){ R.style.borderColor='var(--warn)'; R.style.background='var(--warnbg)';
    R.innerHTML=`<div class="muted small">${L.fid}번째 귤 · 지름 ${L.diameter}mm · ${L.time}</div><div class="grade" style="color:var(--warn);font-size:48px">다시 재기</div><div class="note">판정할 수 없는 측정: ${L.problem}</div>`; }
  else{ R.style.borderColor=COLORS[L.grade]; R.style.background=BG[L.grade];
    R.innerHTML=`<div class="muted small">${L.fid}번째 귤 · 지름 ${L.diameter}mm · ${L.time}</div>
      <div class="verdict">${citrus(L.grade,96)}<div><div class="grade" style="color:${COLORS[L.grade]}">${L.grade}</div><div class="note">${NOTE[L.grade]} <span class="muted small">(${RANGE[L.grade]}으로 보임)</span></div></div></div>`+zones(L.grade,L.p)
      +(L.warn.length?`<div class="warnbox">⚠ ${L.warn.join(' · ')} → 다시 재는 것을 권장</div>`:''); }
  $('hist').innerHTML='<tr><th>시각</th><th>번째</th><th>지름</th><th>판정</th></tr>'+(S.history.length?S.history.map(x=>
    `<tr><td>${x.time}</td><td>${x.fid}</td><td>${x.diameter}mm</td><td style="color:${x.grade?COLORS[x.grade]:'var(--warn)'};font-weight:700"><span class="dot" style="background:${x.grade?COLORS[x.grade]:'var(--warn)'}"></span>${x.grade||'다시 재기'}</td></tr>`).join('')
    :'<tr><td colspan="4" class="muted">아직 없음</td></tr>');
}
function zones(g,p){
  let h='<div class="scale"><div class="zones">'+S.names.map(n=>`<div class="zone ${n===g?'on':''}" style="color:${COLORS[n]};background:${BG[n]}">${n}<small>${RANGE[n]}</small></div>`).join('')+'</div>';
  if(p) h+='<div class="stack">'+S.names.map(n=>{ const v=Math.round((p[n]||0)*100); return `<div style="width:${v}%;background:${COLORS[n]}">${v>=12?v+'%':''}</div>`; }).join('')+'</div>'
    +'<div class="legend"><span>세 단계 확률(합 100%)</span><span>'+S.names.map(n=>`${n} ${Math.round((p[n]||0)*100)}%`).join(' · ')+'</span></div>';
  return h+'</div>';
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
