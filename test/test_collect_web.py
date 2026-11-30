"""측정 웹 화면 테스트(가짜 보드, 실제 웹서버 왕복 포함): python -X utf8 test/test_collect_web.py"""
import json
import os
import sys
import tempfile
import threading
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "model"))
import collect as C  # noqa: E402
import collect_web as W  # noqa: E402

passed = 0


def check(name, cond, detail=""):
    global passed
    if not cond:
        print(f"실패: {name} {detail}")
        sys.exit(1)
    passed += 1
    print(f"통과: {name} {detail}")


class Board:
    """펌웨어 형식으로 답하는 가짜 보드. level을 바꿔 가며 값을 낸다."""

    def __init__(self):
        self.buf, self.no, self.level = [], 0, 1000.0

    def reset_input_buffer(self):
        self.buf.clear()

    def write(self, b):
        self.no += 1
        off = [0.5] * 18
        on = [0.5 + self.level * (1 + 0.05 * i) for i in range(18)]
        self.buf += [f"# raw810={int(self.level * 10)}", f"{self.no},OFF," + ",".join(map(str, off)),
                     f"{self.no},ON," + ",".join(map(str, on))]

    def readline(self):
        return self.buf.pop(0).encode() if self.buf else b""

    def close(self):
        pass


with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "측정.csv")
    board = Board()
    app = W.App(path, "2026-12-01", open_board=lambda dev, baud: (board, list(C.CHANNELS)), device="COM9")
    check("연결", app.connect()["ok"] and app.state()["connected"])
    check("과일 고르기 전 측정은 안내", app.measure({"target": "fruit"})["ok"] is False)

    # 기준판
    app.measure({"target": "white"})
    check("측정하면 저장 전 대기(값·경고 표시)", app.state()["pending"]["target"] == "white")
    app.save()
    check("기준판 저장", app.state()["white"] != "")

    # 과일 1 실내등: 지름 없으면 측정 안 됨 → 지름 → 5·7·9
    app.select({"fid": 1, "env": "실내등"})
    check("지름 없으면 측정 안 됨", app.measure({"target": "fruit"})["error"].startswith("지름"))
    check("지름 범위 밖은 확인", "confirm" in app.diameter({"value": "785"}))
    app.diameter({"value": "78.5"})
    st = app.state()["cur"]["step"]
    check("지금 단계 = 5cm 1/3", (st["dist"], st["index"], st["total"]) == (5, 1, 3), str(st))
    for dist in ("", "7.2", ""):
        board.level = 300.0
        app.measure({"target": "fruit", "distance": dist})
        app.save()
    rows = app.rec.rows()
    f1 = [r for r in rows if r["과일번호"] == "1"]
    check("과일 1: 5·7.2·9cm 저장", [r["거리(cm)"] for r in f1] == ["5", "7.2", "9"], str([r["거리(cm)"] for r in f1]))
    check("완료 표시", app.state()["cur"]["step"]["complete"])
    g0 = app.state()["groups"][0]
    check("구역 진행 1/80, 칸 상태", g0["complete"] == 1 and g0["cells"][0]["done"] == 3 and g0["cells"][1]["done"] == 0)

    # 다시 재기: 값이 바뀜 / 버리기 / 되돌리기
    app.select({"fid": 2, "env": "실내등"})
    app.diameter({"value": "70"})
    board.level = 300.0
    app.measure({"target": "fruit"})
    board.level = 320.0
    app.retry()
    app.save()
    f2 = [r for r in app.rec.rows() if r["과일번호"] == "2"]
    check("다시 재기는 새 값으로 저장", len(f2) == 1 and float(f2[0]["ON_730"]) == 0.5 + 320 * 1.6)
    app.measure({"target": "fruit"})
    app.undo()
    check("저장 전 되돌리기 = 버리기", app.state()["pending"] is None and len([r for r in app.rec.rows() if r["과일번호"] == "2"]) == 1)
    app.undo()
    check("되돌리기: 2번 5cm 지움", not [r for r in app.rec.rows() if r["과일번호"] == "2"]
          and app.state()["cur"]["step"]["dist"] == 5 and os.path.exists(path + ".bak"))
    app.undo()
    check("이 과일에 지울 게 없으면 앞 과일(1번 9cm)을 되돌림",
          app.state()["cur"]["fid"] == "1" and app.state()["cur"]["step"]["dist"] == 9)

    # 이미 다 잰 과일: 확인 → 지우고 새로, 지름은 기본값으로 남음
    app.measure({"target": "fruit"})
    app.save()
    r = app.select({"fid": 1, "env": "실내등"})
    check("다 잰 과일은 확인", "confirm" in r)
    app.select({"fid": 1, "env": "실내등", "reset": True})
    check("지우고 새로(지름 남음)", not [x for x in app.rec.rows() if x["과일번호"] == "1"] and app.cur["diameter"] == 78.5)

    # 암실 41: 7cm 3번
    app.select({"fid": 41, "env": "암실"})
    app.diameter({"value": "80"})
    for _ in range(3):
        app.measure({"target": "fruit"})
        app.save()
    f41 = [(r["환경"], r["거리(cm)"], r["반복(암실)"]) for r in app.rec.rows() if r["과일번호"] == "41"]
    check("암실 7cm 1·2·3번째", f41 == [("암실", "7", "1"), ("암실", "7", "2"), ("암실", "7", "3")])
    check("실내등 칸에 암실 대상 표시", app.state()["groups"][0]["cells"][40]["dark"])

    # 기준 변경: 이후 측정은 새 기준번호, 다시 잰 과일은 연결이 바뀜
    check("측정 줄마다 지금 기준번호(1번)", all(r["기준번호"] == "1" for r in app.rec.rows()))
    check("화면에 지금 기준판 표시", app.state()["white"]["no"] == "1" and app.state()["white_cm"] == 7)
    app.measure({"target": "white"})
    app.save()
    check("기준 변경 → 2번", app.state()["white"]["no"] == "2" and len(app.rec.refs()) == 2)
    app.select({"fid": 41, "env": "암실", "reset": True})
    for _ in range(3):
        app.measure({"target": "fruit"})
        app.save()
    check("다시 잰 41번 암실은 2번 기준으로", [r["기준번호"] for r in app.rec.rows() if r["과일번호"] == "41"] == ["2", "2", "2"])

    # 장치가 끊기면 안내, 다시 연결
    class Dead(Board):
        def write(self, b):
            raise OSError("장치가 분리됨")
    app.port = Dead()
    app.select({"fid": 3, "env": "실내등"})
    app.diameter({"value": "70"})
    check("측정 중 끊기면 안내", app.measure({"target": "fruit"})["ok"] is False and not app.state()["connected"])
    check("다시 연결", app.connect()["ok"])

    # 실제 웹서버 왕복
    httpd, url = W.serve(app, 0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    page = urllib.request.urlopen(url).read().decode("utf-8")
    check("웹 화면 열림", "귤 측정 기록" in page)
    st = json.loads(urllib.request.urlopen(url + "api/state").read())
    check("상태 API (저장 경로는 상대)", st["session"] == "2026-12-01" and not os.path.isabs(st["path"]), st["path"])
    req = urllib.request.Request(url + "api/select", data=json.dumps({"fid": 5, "env": "실내등"}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    out = json.loads(urllib.request.urlopen(req).read())
    check("POST 동작 + 상태 같이 옴", out["ok"] and out["state"]["cur"]["fid"] == "5")
    urllib.request.urlopen(urllib.request.Request(url + "api/quit", data=b"{}", method="POST"))
    t.join(15)
    check("끝내기", not t.is_alive())

# 데모 모드(화면 연습)
with tempfile.TemporaryDirectory() as d:
    demo = W.App(os.path.join(d, "데모.csv"), "2026-12-01", demo=True)
    demo.connect()
    demo.measure({"target": "white"})
    demo.save()
    demo.select({"fid": 1, "env": "실내등"})
    demo.diameter({"value": "75"})
    demo.measure({"target": "fruit"})
    check("데모 모드 측정", demo.state()["pending"] is not None)

with tempfile.TemporaryDirectory() as d:
    nb = W.App(os.path.join(d, "측정.csv"), "2026-12-01", demo=True)
    nb.connect()
    nb.select({"fid": 1, "env": "실내등"})
    nb.diameter({"value": "70"})
    check("기준판 없으면 과일 측정 막음", "기준 변경" in nb.measure({"target": "fruit"})["error"])
    nb.measure({"target": "white"})
    nb.save()
    nb2 = W.App(os.path.join(d, "측정.csv"), "2026-12-02", demo=True)
    check("다음 날 열면 「어제 기준판」 표시", nb2.state()["white"]["old"])

check("임시 폴더 감지", W.in_temp(os.path.join(os.environ.get("TEMP", "/tmp"), "x", "측정.csv")))
print(f"\n모두 통과 ({passed}개)")
