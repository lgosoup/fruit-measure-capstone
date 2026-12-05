"""수확 판정 프로그램 테스트: python -X utf8 test/test_judge_web.py
(1) 실제 측정 줄을 하나씩 넣었을 때 brix.py로 파일 전체를 판정한 값과 같은가(데이터셋이 있을 때)
(2) 가짜 보드로 연결 → 기준판 → 지름 입력 → 판정 → 기록 저장, 실제 웹서버 왕복"""
import json
import os
import sys
import tempfile
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "model"))
import collect as C  # noqa: E402
import judge_web as J  # noqa: E402
import brix as B  # noqa: E402

passed = 0


def check(name, cond, detail=""):
    global passed
    if not cond:
        print(f"실패: {name} {detail}")
        sys.exit(1)
    passed += 1
    print(f"통과: {name} {detail}")


model = J.load_model()

# (1) 실제 데이터와 일치
data = os.path.join(ROOT, "데이터셋", "측정.csv")
if os.path.exists(data):
    import csv
    df = B.load(data)
    rows, _ = B.predict_grade(model, df)
    with open(data, newline="", encoding="utf-8-sig") as f:
        raw = list(csv.DictReader(f))
    with open(os.path.join(ROOT, "데이터셋", "측정_기준판.csv"), newline="", encoding="utf-8-sig") as f:
        refs = {r["기준번호"]: r for r in csv.DictReader(f)}
    indoor = [i for i, r in enumerate(raw) if r["환경"] == C.INDOOR]
    same, graded, n = 0, 0, 0
    for i in indoor[::15]:
        r = raw[i]
        got = J.judge(model, {k: r[k] for k in C.OFF + C.ON + ["810원값"]}, refs[r["기준번호"]],
                      float(r["거리(cm)"]), float(r["지름(mm)"]))
        want = rows.loc[i]
        ok = got["grade"] == want["grade"] and all(
            (got["p"][k] is None and want[f"p_{k}"] != want[f"p_{k}"]) or abs(got["p"][k] - want[f"p_{k}"]) < 1e-9
            for k in model["names"])
        same += ok
        graded += bool(got["grade"])
        n += 1
    check("실제 측정 줄 판정 = brix.py 판정", same == n, f"{same}/{n}, 판정된 것 {graded}")
    check("실내 측정은 대부분 판정됨(보류는 학습 범위 밖 지름 등)", graded >= 0.8 * n, f"{graded}/{n}")
else:
    print("건너뜀: 데이터셋/측정.csv 없음")


# (2) 가짜 보드 흐름
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "판정기록.csv")
    app = J.App(path, "2026-12-05", demo=True, model=model)
    out = app.measure({"diameter": "62"})
    check("연결 전 판정 막음", out["ok"] is False and "연결" in out["error"])
    app.connect()
    out = app.measure({"diameter": "62"})
    check("기준판 없으면 판정 막음", out["ok"] is False and "기준판" in out["error"])
    check("기준판 찍기", app.white()["ok"] and app.state()["white"]["no"] == "1")
    out = app.measure({"diameter": ""})
    check("지름 없으면 막음", out["ok"] is False and "지름" in out["error"])
    out = app.measure({"diameter": "150"})
    check("이상한 지름은 확인", out.get("confirm"))
    out = app.measure({"diameter": "62"})
    last = app.state()["last"]
    check("판정 결과", out["ok"] and last["fid"] == "1" and (last["grade"] in model["names"] or last["problem"]),
          f"{last['grade'] or last['problem']}")
    if last["grade"]:
        check("확률 합 1", abs(sum(last["p"].values()) - 1) < 1e-6)
    rec = C.Recorder(path, None, "2026-12-05", ask=lambda p: "", say=lambda s: None)
    r = rec.rows()
    check("측정 프로그램 형식으로 저장", len(r) == 1 and r[0]["거리(cm)"] == "7" and r[0]["지름(mm)"] == "62"
          and r[0]["환경"] == C.INDOOR and r[0]["기준번호"] == "1")
    app.measure({"diameter": "60"})
    check("번호 자동 증가", app.state()["last"]["fid"] == "2")
    check("학습 범위 밖 고정 거리 막음", app.distance({"value": "12"})["ok"] is False)
    check("고정 거리 바꾸기", app.distance({"value": "6"})["ok"] and app.state()["distance_cm"] == 6)
    check("어제 기준판은 안 씀", J.App(path, "2026-12-06", demo=True, model=model).state()["white"] is None)
    # 저장 파일은 brix.py로 그대로 읽힘(나중에 학습 자료)
    check("brix.py로 읽힘", len(B.load(path)) == 2 + 1)  # 귤 2번 + 기준판 1번

    # 웹서버 왕복(이미 켜진 프로그램이 있어도 같은 포트를 잡지 않아야 함)
    other, other_url = J.serve(J.App(os.path.join(d, "다른.csv"), "2026-12-05", demo=True, model=model))
    httpd, url = J.serve(app)
    check("이미 쓰는 포트는 건너뜀", url != other_url, f"{other_url} / {url}")
    other.server_close()
    import threading
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page = urllib.request.urlopen(url).read().decode("utf-8")
    check("화면 열림", "귤 수확 판정" in page)
    req = urllib.request.Request(url + "api/measure", data=json.dumps({"diameter": "65"}).encode(),
                                 headers={"Content-Type": "application/json"})
    j = json.loads(urllib.request.urlopen(req).read())
    check("웹으로 판정", j["ok"] and j["state"]["last"]["fid"] == "3", str(j.get("error")) + " " + str(j["state"]["last"]["fid"]))
    httpd.shutdown()

print(f"\n모두 통과 ({passed}개)")
