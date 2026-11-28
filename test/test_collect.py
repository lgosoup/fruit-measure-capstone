"""측정 기록 테스트(하드웨어 없이 가짜 시리얼 포트로): python -X utf8 test/test_collect.py"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "model"))
import brix  # noqa: E402
import collect  # noqa: E402

passed = 0


def check(name, cond, detail=""):
    global passed
    if not cond:
        print(f"실패: {name} {detail}")
        sys.exit(1)
    passed += 1
    print(f"통과: {name} {detail}")


CH = collect.CHANNELS


def line(off, on, order=None):
    """펌웨어가 보내는 측정 한 줄(기본: off 18개, on 18개 순서)."""
    vals = {**{f"off_{c}": off[i] for i, c in enumerate(CH)}, **{f"on_{c}": on[i] for i, c in enumerate(CH)}}
    return ",".join(f"{vals[k]:.2f}" for k in (order or collect.DEFAULT_ORDER))


class FakePort:
    """글자를 받으면 미리 정해 둔 줄들을 내보내는 가짜 보드."""

    def __init__(self, replies):
        self.replies, self.buf, self.writes = list(replies), [], []

    def reset_input_buffer(self):
        self.buf.clear()

    def write(self, b):
        self.writes.append(b)
        self.buf.extend(self.replies.pop(0))

    def readline(self):
        return self.buf.pop(0).encode("utf-8") if self.buf else b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def scripted(answers, log):
    it = iter(answers)

    def ask(prompt):
        log.append(prompt)
        return next(it)
    return ask


off = [0.5] * 18
white_on = [1000.0 + 10 * i for i in range(18)]
f_on = [300.0 + i for i in range(18)]
f_low = list(f_on)
f_low[-1] = 0.2  # 940nm 켠 값 < 끈 값
redo_on = [400.0 + i for i in range(18)]
flipped = [f"on_{c}" for c in CH] + [f"off_{c}" for c in CH]  # 헤더가 다른 순서로 오는 경우(그 뒤 줄도 이 순서)

replies = [
    ["�J��Tii�" + ",".join(collect.DEFAULT_ORDER), "READY: 아무 글자나 ...", line(off, white_on)],  # 보드가 막 켜진 상태
    [",".join(flipped), line(off, f_on, flipped)],  # 반복 1: 열 순서가 바뀐 헤더 뒤 측정값
    [line(off, f_low, flipped)],      # 반복 2 첫 측정: 940 신호 0 이하 → 다시 재기
    [line(off, redo_on, flipped)],    # 반복 2 다시 잰 값
    [line(off, f_on, flipped)],       # 반복 3
]
answers = ["", "",                 # 백색판 놓고 Enter, 저장
           "17", "78.5",           # 과일 번호, 지름
           "", "",                 # 반복 1: 50mm 그대로, 저장
           "83", "r", "",          # 반복 2: 실제 83mm, 다시 재기, 저장
           "", "",                 # 반복 3
           "17", "n",              # 같은 번호 다시 → 안 잼
           "q"]

with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "m.csv")
    port, log, said = FakePort(replies), [], []
    collect.Recorder(path, port, "s1", ask=scripted(answers, log), say=said.append).run()

    check("측정 요청은 한 글자씩(펌웨어가 두 번 재지 않게)", port.writes == [b"m"] * 5, str(port.writes))
    check("신호 0 이하 경고", any("940" in s and "경고" in s for s in said))
    check("같은 과일 번호 확인", any("이미 있습니다" in p for p in log))

    bpath = os.path.join(d, "brix.csv")
    with open(bpath, "w", encoding="utf-8") as f:
        f.write("fruit_id,brix\n17,12.3\n99,10.0\n")
    df = brix.load(path, bpath)
    fr = df[df["kind"] == "fruit"].sort_values("rep")
    check("줄 수: 백색판 1 + 과일 3", (df["kind"] == "white").sum() == 1 and len(fr) == 3, str(len(df)))
    check("거리 50 / 실제 83 / 110", fr["distance_mm"].tolist() == [50.0, 83.0, 110.0], str(fr["distance_mm"].tolist()))
    check("지름·과일 번호 그대로", (fr["diameter_mm"] == 78.5).all() and (fr["fruit_id"] == "17").all())
    check("Brix 표를 과일 번호로 합침", (fr["brix"] == 12.3).all(), str(fr["brix"].tolist()))
    check("다시 잰 값으로 저장", fr.iloc[1]["on_940"] == redo_on[-1], str(fr.iloc[1]["on_940"]))
    check("헤더 순서가 바뀌어도 값이 맞는 열에", fr.iloc[0]["on_410"] == f_on[0] and fr.iloc[0]["off_410"] == off[0])
    r = brix.reflectance(df, brix.NIR)
    want = (f_on[12] - off[12]) / (white_on[12] - off[12])
    check("저장한 파일로 반사율 계산", abs(r.sort_values("rep").iloc[0]["r_730"] - want) < 1e-6,
          f"{r.sort_values('rep').iloc[0]['r_730']:.4f}")
    check("문제 없는 측정은 problems 통과", (brix.problems(r, brix.NIR) == "").all())

    # 이어서 기록: 같은 파일에 다시 열면 헤더를 또 쓰지 않고, 기존 과일 번호를 안다
    rec = collect.Recorder(path, FakePort([]), "s1", ask=scripted([], []), say=lambda s: None)
    check("이어서 열면 기존 과일 번호를 앎", rec.seen == {"17"})
    with open(path, encoding="utf-8") as f:
        check("헤더는 한 번만", sum(1 for x in f if x.startswith("kind,")) == 1)

# 펌웨어 줄 해석
check("깨진 글자 붙은 헤더 해석", collect.parse_header("��x" + ",".join(collect.DEFAULT_ORDER)) == collect.DEFAULT_ORDER)
check("안내 문구는 측정값 아님", collect.parse_values("READY: 시리얼 ...", collect.DEFAULT_ORDER) is None)
check("값 개수가 다르면 측정값 아님", collect.parse_values("1,2,3", collect.DEFAULT_ORDER) is None)
try:
    collect.measure(FakePort([["READY"]]), list(collect.DEFAULT_ORDER), timeout_lines=5)
    check("측정값 안 오면 멈춤", False)
except TimeoutError as e:
    check("측정값 안 오면 멈춤", True, str(e))

# exe 더블클릭용: 포트 자동 선택, 기본 파일 이름
class P:
    def __init__(self, device, description, vid=0x1A86):
        self.device, self.description, self.vid = device, description, vid


said = []
check("포트 하나면 자동 선택(블루투스 제외)",
      collect.pick_port([P("COM4", "Bluetooth 링크를 통한 표준 직렬"), P("COM3", "USB-SERIAL CH340")],
                        scripted([], []), said.append) == "COM3", said[-1] if said else "")
check("포트 여러 개면 번호로 고름(잘못 입력하면 다시)",
      collect.pick_port([P("COM3", "A"), P("COM5", "B")], scripted(["9", "2"], []), lambda s: None) == "COM5")
check("본체 내장 COM1은 보드로 안 봄", collect.pick_port([P("COM1", "통신 포트(COM1)", vid=None)],
                                               scripted([], []), lambda s: None) is None)
check("포트 없으면 None", collect.pick_port([P("COM4", "Standard Serial over Bluetooth link")],
                                           scripted([], []), lambda s: None) is None)
check("파일 이름 Enter = 측정.csv", collect.default_csv(scripted([""], []), "D") == os.path.join("D", "측정.csv"))
check("확장자 없으면 .csv", collect.default_csv(scripted(["감귤1"], []), "D") == os.path.join("D", "감귤1.csv"))

# exe 흐름 전체(main): 포트 자동 → 파일·세션 Enter(기본값) → 백색판 → 끝. pyserial이 있을 때만
try:
    from serial.tools import list_ports
    orig = (list_ports.comports, collect.open_board, collect.app_dir)
    try:
        with tempfile.TemporaryDirectory() as d:
            list_ports.comports = lambda: [P("COM3", "USB-SERIAL CH340")]
            collect.open_board = lambda dev, baud: (FakePort([[line(off, white_on)]]), list(collect.DEFAULT_ORDER))
            collect.app_dir = lambda: d
            code = collect.main([], ask=scripted(["", "", "", "", "q"], []), say=lambda s: None)
            df = brix.load(os.path.join(d, "측정.csv"))
            check("main: Enter만 눌러도 기본값(측정.csv, 오늘 날짜)으로 기록",
                  code == 0 and len(df) == 1 and df["session"].iloc[0] == collect.datetime.date.today().isoformat(),
                  f"종료 코드 {code}, 줄 {len(df)}")
    finally:
        list_ports.comports, collect.open_board, collect.app_dir = orig
except ImportError:
    print("건너뜀: pyserial 없음(main 흐름)")

print(f"\n모두 통과 ({passed}개)")
