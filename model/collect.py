"""측정 기록: 하드웨어(시리얼) → 노트북 → CSV(README 「측정 데이터 형식」)에 한 번 잴 때마다 한 줄씩 바로 저장.

exe(fruit-collect.exe)를 더블클릭하거나: python -X utf8 model/collect.py [측정.csv] [--port COM3] [--session 이름]
  포트는 자동으로 찾고, 파일 이름·세션은 Enter면 기본값(측정.csv, 오늘 날짜). 파이썬으로 돌릴 땐 pip install pyserial

흐름
  1. 세션 시작: 백색판을 재서 kind=white 줄 저장(언제든 w로 다시 잴 수 있음)
  2. 과일마다: 과일 번호, 지름(mm) 입력 → 반복 1·2·3을 50·80·110mm에서 잼
     거리는 Enter면 그대로, 실제로 다르면 숫자 입력
  3. 잰 뒤 근적외선 값을 보여 줌 → Enter=저장, r=다시 재기
     켠 값이 끈 값보다 크지 않은 채널이 있으면 경고(다시 재기 권장)
  Brix는 여기서 넣지 않는다. 나중에 「fruit_id,brix」 표로 받아 brix.py --brix로 합친다.

펌웨어는 아무 글자나 받으면 한 번 재고 「off 18개, on 18개」 한 줄을 보낸다(펌웨어코드.c++).
"""
import argparse
import csv
import datetime
import os
import sys

CHANNELS = [410, 435, 460, 485, 510, 535, 560, 585, 610, 645, 680, 705, 730, 760, 810, 860, 900, 940]
NIR = [730, 760, 810, 860, 900, 940]
DEFAULT_ORDER = [f"off_{c}" for c in CHANNELS] + [f"on_{c}" for c in CHANNELS]  # 펌웨어 헤더 순서
COLUMNS = (["kind", "session", "mode", "fruit_id", "rep", "distance_mm", "diameter_mm", "brix"]
           + [f"on_{c}" for c in CHANNELS] + [f"off_{c}" for c in CHANNELS] + ["time"])
PLAN_DISTANCES = [50.0, 80.0, 110.0]


def parse_header(line):
    """펌웨어 CSV 헤더면 열 순서를, 아니면 None. 앞에 붙은 깨진 글자(보드 켜질 때 잡음)는 무시."""
    i = line.find("off_")
    j = line.find("on_")
    start = min(k for k in (i, j) if k >= 0) if (i >= 0 or j >= 0) else -1
    if start < 0:
        return None
    cols = [c.strip() for c in line[start:].split(",")]
    return cols if set(DEFAULT_ORDER) <= set(cols) else None


def parse_values(line, order):
    """측정값 줄이면 {열 이름: 값}, 아니면(READY 안내, 오류 문구 등) None."""
    parts = [p.strip() for p in line.strip().split(",")]
    if len(parts) != len(order):
        return None
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        return None
    return dict(zip(order, vals))


def measure(port, order, timeout_lines=50, max_empty=5):
    """펌웨어에 한 번 재라고 보내고 측정값 한 줄을 받는다. 헤더가 다시 오면 열 순서를 갱신."""
    port.reset_input_buffer()  # 이전에 남은 줄은 버림
    port.write(b"m")  # 줄바꿈을 같이 보내면 펌웨어가 한 번 더 잴 수 있어 한 글자만
    empty = 0
    for _ in range(timeout_lines):
        raw = port.readline()
        if not raw:  # 포트 timeout(3초)마다 빈 값. max_empty번(약 15초) 연속이면 포기
            empty += 1
            if empty >= max_empty:
                break
            continue
        line = raw.decode("utf-8", errors="replace")
        cols = parse_header(line)
        if cols:
            order[:] = cols
            continue
        vals = parse_values(line, order)
        if vals:
            return vals
    raise TimeoutError("측정값이 오지 않습니다. 포트·펌웨어를 확인하세요.")


def low_channels(vals):
    """근적외선 중 켠 값이 끈 값보다 크지 않은 채널."""
    return [c for c in NIR if not vals[f"on_{c}"] - vals[f"off_{c}"] > 0]


def summary(vals):
    return "  ".join(f"{c}:{vals[f'on_{c}'] - vals[f'off_{c}']:.1f}" for c in NIR)


class Recorder:
    """입력(ask)·출력(say)·포트를 받아 측정 흐름을 돌린다(테스트에서는 가짜로 바꿔 끼움)."""

    def __init__(self, path, port, session, mode="noncontact", ask=input, say=print):
        self.path, self.port, self.session, self.mode = path, port, session, mode
        self.ask, self.say = ask, say
        self.order = list(DEFAULT_ORDER)
        self.seen = self._existing_fruits()
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            with open(path, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(COLUMNS)

    def _existing_fruits(self):
        if not os.path.exists(self.path):
            return set()
        with open(self.path, newline="", encoding="utf-8") as f:
            return {r["fruit_id"] for r in csv.DictReader(f) if r.get("kind") == "fruit"}

    def _save(self, row, vals):
        row = {**row, **{k: vals[k] for k in vals if k in COLUMNS},
               "time": datetime.datetime.now().isoformat(timespec="seconds")}
        with open(self.path, "a", newline="", encoding="utf-8") as f:  # 한 줄마다 바로 저장(끊겨도 안 날아감)
            csv.writer(f).writerow([row.get(c, "") for c in COLUMNS])

    def _measure_until_ok(self, label):
        """잰 값을 보여 주고 Enter면 반환, r이면 다시 잼."""
        while True:
            vals = measure(self.port, self.order)
            low = low_channels(vals)
            self.say(f"[{label}] 근적외선(켠−끈) {summary(vals)}")
            if low:
                self.say(f"  경고: 신호 0 이하 채널 {low}nm. 다시 재는 것을 권장합니다.")
            a = self.ask("  Enter=저장, r=다시 재기: ").strip().lower()
            if a != "r":
                return vals

    def white(self):
        self.ask("백색판을 놓고 Enter: ")
        vals = self._measure_until_ok("백색판")
        self._save({"kind": "white", "session": self.session, "mode": self.mode}, vals)
        self.say("  백색판 저장")

    def fruit(self, fruit_id):
        if fruit_id in self.seen:
            a = self.ask(f"과일 {fruit_id}은 이미 있습니다. 그래도 잴까요? (y/N): ").strip().lower()
            if a != "y":
                return
        while True:
            d = self.ask("  지름(mm): ").strip()
            try:
                diameter = float(d)
                break
            except ValueError:
                self.say("  숫자로 입력하세요")
        for rep, plan in enumerate(PLAN_DISTANCES, start=1):
            while True:
                a = self.ask(f"  반복 {rep}: {plan:g}mm에 두고 Enter (다르면 실제 거리 숫자): ").strip()
                try:
                    distance = float(a) if a else plan
                    break
                except ValueError:
                    self.say("  숫자로 입력하세요")
            vals = self._measure_until_ok(f"과일 {fruit_id} 반복 {rep}")
            self._save({"kind": "fruit", "session": self.session, "mode": self.mode, "fruit_id": fruit_id,
                        "rep": rep, "distance_mm": distance, "diameter_mm": diameter}, vals)
        self.seen.add(fruit_id)
        self.say(f"  과일 {fruit_id} 저장(3줄)")

    def run(self):
        self.say(f"세션 {self.session}, 방식 {self.mode}, 저장 {self.path}")
        self.white()
        while True:
            a = self.ask("\n과일 번호 (w=백색판 다시, q=끝): ").strip()
            if a.lower() == "q":
                break
            if a.lower() == "w":
                self.white()
            elif a:
                self.fruit(a)
        self.say("끝")


def app_dir():
    """exe로 실행하면 exe가 있는 폴더, 아니면 지금 폴더. 기본 저장 파일은 여기에 만든다."""
    return os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.getcwd()


def board_ports(ports):
    """USB로 연결된 포트만(본체 내장 COM1, 블루투스 가상 포트 제외)."""
    return [p for p in ports if getattr(p, "vid", None) is not None
            and "bluetooth" not in (p.description or "").lower()]


def pick_port(ports, ask, say):
    """보드 포트 고르기: 하나면 그것, 여러 개면 번호로 고름, 없으면 None."""
    ports = board_ports(ports)
    if not ports:
        return None
    if len(ports) == 1:
        say(f"보드 포트: {ports[0].device} ({ports[0].description})")
        return ports[0].device
    for i, p in enumerate(ports, start=1):
        say(f"  {i}. {p.device} ({p.description})")
    while True:
        a = ask("보드 포트 번호: ").strip()
        if a.isdigit() and 1 <= int(a) <= len(ports):
            return ports[int(a) - 1].device
        say("  목록의 번호를 입력하세요")


def default_csv(ask, base):
    name = ask("저장할 파일 이름 (Enter = 측정.csv, 같은 파일이면 이어서 기록): ").strip() or "측정.csv"
    if not name.lower().endswith(".csv"):
        name += ".csv"
    return name if os.path.isabs(name) else os.path.join(base, name)


def open_board(device, baud):
    import serial
    import time
    port = serial.Serial(device, baud, timeout=3)
    port.reset_input_buffer()
    time.sleep(2)  # 포트를 열면 보드가 다시 켜짐. 헤더·READY가 나올 때까지 기다림
    order = list(DEFAULT_ORDER)
    for raw in port.readlines():
        cols = parse_header(raw.decode("utf-8", errors="replace"))
        if cols:
            order = cols
    return port, order


def main(argv=None, ask=input, say=print):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", nargs="?", help="저장할 CSV(없으면 물어봄)")
    p.add_argument("--port", help="예: COM3 (없으면 자동으로 찾음)")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--session", help="같은 날·같은 설정 묶음(없으면 물어봄, 기본: 오늘 날짜)")
    p.add_argument("--mode", default="noncontact", choices=["noncontact", "contact"])
    a = p.parse_args(argv)
    try:
        import serial  # noqa: F401
        from serial.tools import list_ports
    except ImportError:
        say("pyserial이 없습니다: pip install pyserial")
        return 1

    device = a.port or pick_port(list_ports.comports(), ask, say)
    if not device:
        say("보드를 찾지 못했습니다. USB 선을 연결했는지 확인하세요.")
        return 1
    path = a.csv or default_csv(ask, app_dir())
    today = datetime.date.today().isoformat()
    session = a.session or ask(f"세션 이름 (Enter = {today}): ").strip() or today
    try:
        port, order = open_board(device, a.baud)
    except Exception as e:  # 포트가 이미 쓰이는 중 등
        say(f"{device}를 열 수 없습니다: {e}")
        say("아두이노 IDE의 시리얼 모니터가 켜져 있으면 닫고 다시 실행하세요.")
        return 1
    with port:
        rec = Recorder(path, port, session, a.mode, ask=ask, say=say)
        rec.order = order
        rec.run()
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except (KeyboardInterrupt, EOFError):
        code = 0
    except Exception as e:
        print(f"\n오류: {e}")
        code = 1
    if getattr(sys, "frozen", False):  # exe를 더블클릭했을 때 창이 바로 닫히지 않게
        try:
            input("\nEnter를 누르면 창이 닫힙니다")
        except EOFError:
            pass
    sys.exit(code)
