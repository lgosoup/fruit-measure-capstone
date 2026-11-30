"""측정 기록 테스트(하드웨어 없이 가짜 보드로): python -X utf8 test/test_collect.py

가짜 보드는 학습/펌웨어.c++과 같은 형식(헤더 no,type,파장…, # 안내 줄, 번호,OFF/ON,값18개)을 보낸다.
"""
import os
import sys
import tempfile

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
HEADER = "no,type," + ",".join(map(str, CH))


class FakeBoard:
    """글자를 받으면 미리 정해 둔 (off, on, raw810)을 펌웨어 형식으로 내보내는 가짜 보드."""

    def __init__(self, replies, boot=()):
        self.replies, self.buf, self.writes, self.no = list(replies), list(boot), [], 0

    def reset_input_buffer(self):
        self.buf.clear()

    def write(self, b):
        self.writes.append(b)
        off, on, raw = self.replies.pop(0)
        self.no += 1
        self.buf += [f"# raw810={raw}",
                     f"{self.no},OFF," + ",".join(f"{v:.2f}" for v in off),
                     f"{self.no},ON," + ",".join(f"{v:.2f}" for v in on)]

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
        try:
            return next(it)
        except StopIteration:
            raise AssertionError(f"입력이 더 필요함: {prompt}")
    return ask


def spec(level, amb=0.5):
    """채널마다 조금씩 다른 켠 값. level로 밝기 조절."""
    return [amb] * 18, [amb + level * (1 + 0.05 * i) for i in range(18)]


W = spec(1000)
F5, F7, F7b, F9, F9b = spec(400), spec(300), spec(310), spec(200), spec(205)
D1, D2, D3 = spec(301), spec(302), spec(303)


def rep(s, raw=20000):
    return (s[0], s[1], raw)


# ---------- 전체 흐름: 기준판 → 1–80 → 과일 1(되돌리기 포함) → 암실 41 ----------
replies = [rep(W), rep(F5), rep(spec(999)), rep(spec(298)), rep(F7), rep(F9), rep(F9b), rep(D1), rep(D2), rep(D3)]
answers = [
    "", "",            # 기준판 놓고 Enter, 저장
    "1",               # 목차: 1–80
    "",                # 과일 번호 Enter = 1
    "78.5",            # 지름
    "", "",            # [1/3] 5cm, 저장
    "7.5", "r", "",    # [2/3] 실제 7.5cm, 다시 재기, 저장
    "u",               # [3/3]에서 되돌리기 → 7cm 측정 지움
    "", "",            # [2/3] 7cm 다시, 저장
    "", "",            # [3/3] 9cm, 저장 → 과일 1 완료
    "u",               # 번호 입력에서 되돌리기 → 9cm 지우고 과일 1 이어서
    "",                # 지름 Enter = 78.5
    "", "",            # [3/3] 9cm 다시, 저장
    "b",               # 목차로
    "5",               # 암실
    "41", "80",        # 과일 41, 지름
    "", "", "", "", "", "",  # 7cm 1·2·3번째
    "1", "n",          # 구역 밖 번호 → 안 잼
    "b", "q",
]
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "측정.csv")
    board, log, said = FakeBoard(replies, boot=["�J�T" + HEADER, "# READY: ..."]), [], []
    rec = collect.Recorder(path, board, "2026-12-01", ask=scripted(answers, log), say=said.append)
    rec.run()
    rows = rec.rows()

    check("측정 요청은 한 글자씩", board.writes == [b"m"] * len(replies), f"{len(board.writes)}번")
    with open(path, "rb") as f:
        check("엑셀용 BOM", f.read(3) == b"\xef\xbb\xbf")
    with open(path, encoding="utf-8-sig") as f:
        check("한글 열 이름", f.readline().startswith("과일번호,환경,거리(cm),반복(암실),지름(mm),기준번호,경고"))
    white = rec.refs()
    f1 = [r for r in rows if r["과일번호"] == "1"]
    f41 = [r for r in rows if r["과일번호"] == "41"]
    check("기준판은 따로 파일(측정_기준판.csv), 1번·7cm", len(white) == 1 and white[0]["기준번호"] == "1"
          and white[0]["거리(cm)"] == "7" and os.path.exists(os.path.join(d, "측정_기준판.csv")))
    check("측정 줄마다 기준번호", all(r["기준번호"] == "1" for r in rows))
    check("과일 1: 5·7·9cm 한 줄씩", [r["거리(cm)"] for r in f1] == ["5", "7", "9"], str([r["거리(cm)"] for r in f1]))
    check("되돌린 7.5cm 줄은 지워지고 다시 잰 값", float(f1[1]["ON_730"]) == F7[1][12], f1[1]["ON_730"])
    check("되돌린 9cm 줄 대신 다시 잰 값", float(f1[2]["ON_730"]) == F9b[1][12], f1[2]["ON_730"])
    check("실내등은 반복 1", all(r["반복(암실)"] == "1" and r["환경"] == "실내등" for r in f1))
    check("암실 41: 7cm에서 1·2·3번째", [(r["환경"], r["거리(cm)"], r["반복(암실)"]) for r in f41]
          == [("암실", "7", "1"), ("암실", "7", "2"), ("암실", "7", "3")])
    check("지름 기록", f1[0]["지름(mm)"] == "78.5" and f41[0]["지름(mm)"] == "80")
    check("백업 파일", os.path.exists(path + ".bak"))
    check("되돌림 안내", any("되돌림" in s for s in said))
    check("목차 진행: 1–80 완료 1, 암실 완료 1",
          rec.progress(collect.GROUPS[0], rows) == (1, 80) and rec.progress(collect.GROUPS[4], rows) == (1, 30))
    check("다음 번호 제안", any("Enter = 2" in p for p in log))
    check("구역 밖 번호 확인", any("구역 밖" in p for p in log))
    check("810원값 저장", f1[0]["810원값"] == "20000")

    # 학습 코드가 이 파일을 읽는다(당도 표도 한글 열)
    bpath = os.path.join(d, "당도.csv")
    with open(bpath, "w", encoding="utf-8-sig") as f:
        f.write("과일번호,당도\n1,12.3\n41,11.0\n")
    df = brix.load(path, bpath)
    fr = df[df["kind"] == "fruit"]
    check("brix.load: 거리 cm → mm", sorted(fr.loc[fr["light"] == "실내등", "distance_mm"]) == [50, 70, 90])
    check("brix.load: 당도 표 합침", (fr["brix"].notna()).all() and set(fr["brix"]) == {12.3, 11.0})
    r = brix.reflectance(df, brix.NIR)
    want = (F5[1][12] - F5[0][12]) / (W[1][12] - W[0][12])
    got = r[(r["fruit_id"] == "1") & (r["distance_mm"] == 50)]["r_730"].iloc[0]
    check("저장한 파일로 반사율 계산", abs(got - want) < 1e-4, f"{got:.4f}")

    # 이미 다 잰 과일을 다시 고르면 확인 후 지우고 새로
    rec2 = collect.Recorder(path, FakeBoard([rep(F5), rep(F7), rep(F9)]), "2026-12-01",
                            ask=scripted(["y", "", "", "", "", "", "", ""], []), say=lambda s: None)
    rec2.fruit("1", "실내등")
    f1b = [r for r in rec2.rows() if r["과일번호"] == "1"]
    check("다시 재기: 이전 기록 지우고 3줄", len(f1b) == 3 and float(f1b[1]["ON_730"]) == F7[1][12])

    # 이어서 열기: 같은 날이면 기준판을 다시 묻지 않음
    rec3 = collect.Recorder(path, FakeBoard([]), "2026-12-01", ask=scripted(["q"], []), say=lambda s: None)
    rec3.run()
    check("같은 날 이어서 열면 지금 기준판 그대로", True)

    # 기준 변경: 그 뒤 측정은 새 기준번호, 다시 잰 과일은 연결이 새 기준으로 바뀜
    rec4 = collect.Recorder(path, FakeBoard([rep(W), rep(F5), rep(F7), rep(F9), rep(F5), rep(F7), rep(F9)]),
                            "2026-12-01", ask=scripted(["", ""] + ["70"] + ["", ""] * 3 + ["y", ""] + ["", ""] * 3, []),
                            say=lambda s: None)
    rec4.measure_white()
    rec4.fruit("2", "실내등")
    f2 = [r for r in rec4.rows() if r["과일번호"] == "2"]
    check("기준 변경 뒤 측정은 2번 기준", len(f2) == 3 and all(r["기준번호"] == "2" for r in f2))
    check("이전 과일은 1번 기준 그대로", all(r["기준번호"] == "1" for r in rec4.rows() if r["과일번호"] == "41"))
    rec4.fruit("1", "실내등")
    check("다시 잰 과일 1은 연결이 2번 기준으로 바뀜",
          [r["기준번호"] for r in rec4.rows() if r["과일번호"] == "1"] == ["2", "2", "2"])
    df2 = brix.load(path)
    r2 = brix.reflectance(df2, brix.NIR)
    check("brix.load: 각 측정을 자기 기준판으로 나눔(41번은 1번, 2번은 2번 기준)",
          set(r2.loc[r2["fruit_id"] == "41", "session"]) == {"1"} and set(r2.loc[r2["fruit_id"] == "2", "session"]) == {"2"})

    # 다음 날 열면 새 기준판을 찍을지 물음
    log5 = []
    rec5 = collect.Recorder(path, FakeBoard([rep(W)]), "2026-12-02", ask=scripted(["", "", "", "q"], log5),
                            say=lambda s: None)
    rec5.run()
    check("다음 날: 「새로 찍을까요」 → 3번 기준(오늘)", any("새로 찍을까요" in x for x in log5)
          and rec5.white()["기준번호"] == "3" and rec5.white()["측정일"] == "2026-12-02")

# ---------- 옛 형식(v1.1·v1.2: 구분 열, 기준판도 같은 파일) 옮기기 ----------
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "측정.csv")
    old_cols = ["구분", "과일번호", "환경", "거리(cm)", "반복(암실)", "지름(mm)", "경고", "측정일", "측정시각", "810원값"] \
        + collect.OFF + collect.ON
    vals = dict(zip(collect.OFF + collect.ON, W[0] + W[1]))
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        import csv as _csv
        w = _csv.DictWriter(f, old_cols)
        w.writeheader()
        w.writerow({**vals, "구분": "기준판", "측정일": "2026-12-01"})
        w.writerow({**vals, "구분": "과일", "과일번호": "1", "환경": "실내등", "거리(cm)": "5", "반복(암실)": "1", "지름(mm)": "70"})
        w.writerow({**vals, "구분": "기준판", "측정일": "2026-12-01"})
        w.writerow({**vals, "구분": "과일", "과일번호": "2", "환경": "실내등", "거리(cm)": "5", "반복(암실)": "1", "지름(mm)": "71"})
    said = []
    m = collect.Recorder(path, None, "2026-12-01", ask=scripted([], []), say=said.append)
    check("옛 형식 옮기기: 기준판 2개는 기준판 파일로", len(m.refs()) == 2 and any("옛 형식" in x for x in said))
    check("옛 형식 옮기기: 과일은 그 앞 기준판 번호로", [(r["과일번호"], r["기준번호"]) for r in m.rows()] == [("1", "1"), ("2", "2")])
    check("옛 형식 원본 백업", os.path.exists(path + ".옛형식.bak"))

# ---------- 이상값 경고 ----------
ok = dict(zip(collect.OFF + collect.ON, W[0] + W[1]), **{"810원값": 20000})
check("정상값은 경고 없음", collect.warnings(ok) == [])
low = dict(ok, ON_940=0.1)
check("신호 0 이하", any("940" in w for w in collect.warnings(low)), str(collect.warnings(low)))
check("810 포화", any("포화" in w for w in collect.warnings(dict(ok, **{"810원값": 61000}))))
amb = dict(zip(collect.OFF + collect.ON, [500.0] * 18 + [600.0] * 18), **{"810원값": 100})
check("주변광 많음", any("주변광" in w for w in collect.warnings(amb)))
wh = dict(zip(collect.OFF + collect.ON, W[0] + W[1]))
peers = [collect.reflectance(dict(zip(collect.OFF + collect.ON, spec(300 + i)[0] + spec(300 + i)[1])), wh) for i in range(12)]
normal = dict(zip(collect.OFF + collect.ON, spec(305)[0] + spec(305)[1]), **{"810원값": 100})
odd = dict(normal, ON_860=normal["ON_860"] * 2)
check("앞 귤들과 비슷하면 경고 없음", collect.warnings(normal, wh, peers) == [])
check("앞 귤들과 많이 다르면 경고", any("860" in w for w in collect.warnings(odd, wh, peers)),
      str(collect.warnings(odd, wh, peers)))
check("앞 귤이 10개 안 되면 비교 안 함", collect.warnings(odd, wh, peers[:5]) == [])

# ---------- 펌웨어 줄 해석 ----------
check("깨진 글자 붙은 헤더", collect.parse_header("��" + HEADER) == CH)
check("안내 줄은 데이터 아님", collect.parse_row("# READY: Enter를 누르면", CH) is None)
check("OFF 줄 해석", collect.parse_row("3,OFF," + ",".join(["1.5"] * 18), CH)[:2] == ("3", "OFF"))


class SilentBoard(FakeBoard):
    def write(self, b):
        self.writes.append(b)


try:
    collect.measure(SilentBoard([]), {"wl": CH}, timeout_lines=5)
    check("측정값 안 오면 멈춤", False)
except TimeoutError as e:
    check("측정값 안 오면 멈춤", True, str(e))


class ErrBoard(FakeBoard):
    def write(self, b):
        self.buf += ["# ERROR: AS7265x 센서를 찾을 수 없습니다."]


try:
    collect.measure(ErrBoard([]), {"wl": CH})
    check("보드 오류 문구를 알려 줌", False)
except RuntimeError as e:
    check("보드 오류 문구를 알려 줌", "센서" in str(e), str(e))


# ---------- exe 더블클릭용: 포트, 기본 파일 이름, main ----------
class P:
    def __init__(self, device, description, vid=0x1A86):
        self.device, self.description, self.vid = device, description, vid


check("포트 하나면 자동(블루투스·내장 COM1 제외)",
      collect.pick_port([P("COM4", "Bluetooth 링크", 1), P("COM1", "통신 포트", None), P("COM3", "USB-SERIAL CH340")],
                        scripted([], []), lambda s: None) == "COM3")
check("포트 여러 개면 번호로", collect.pick_port([P("COM3", "A"), P("COM5", "B")], scripted(["9", "2"], []),
                                         lambda s: None) == "COM5")
check("포트 없으면 None", collect.pick_port([P("COM1", "통신 포트", None)], scripted([], []), lambda s: None) is None)
check("파일 이름 Enter = 측정.csv", collect.default_csv(scripted([""], []), "D") == os.path.join("D", "측정.csv"))

try:
    from serial.tools import list_ports
    orig = (list_ports.comports, collect.open_board, collect.app_dir)
    try:
        with tempfile.TemporaryDirectory() as d:
            list_ports.comports = lambda: [P("COM3", "USB-SERIAL CH340")]
            collect.open_board = lambda dev, baud: (FakeBoard([rep(W)]), list(CH))
            collect.app_dir = lambda: d
            code = collect.main([], ask=scripted(["", "", "", "", "q"], []), say=lambda s: None)
            refs = collect.Recorder(os.path.join(d, "측정.csv"), None, "x").refs()
            check("main: Enter만으로 기본값(측정.csv, 오늘 날짜)",
                  code == 0 and len(refs) == 1 and refs[0]["측정일"] == collect.datetime.date.today().isoformat())
    finally:
        list_ports.comports, collect.open_board, collect.app_dir = orig
except ImportError:
    print("건너뜀: pyserial 없음(main 흐름)")

print(f"\n모두 통과 ({passed}개)")
