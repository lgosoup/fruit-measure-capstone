"""측정 기록: 하드웨어(시리얼) → 노트북 → CSV. 잴 때마다 한 줄씩 바로 저장.

fruit-collect.exe를 더블클릭하거나: python -X utf8 model/collect.py [측정.csv] [--port COM3] [--session 2026-12-01]
  포트는 자동으로 찾고, 파일 이름·측정일은 Enter면 기본값(측정.csv, 오늘 날짜). 파이썬으로 돌릴 땐 pip install pyserial

흐름
  기준판 측정 → 목차(1–80 / 81–160 / 161–240 / 검증 241–300 / 암실) → 과일 번호(Enter = 다음 번호) → 지름
  실내등: 5·7·9cm에서 한 번씩. 암실: 7cm에서 3번.
  잴 때마다 값과 경고를 보여 주고 Enter=저장, r=다시 재기, u=한 단계 되돌리기(저장한 것 지움, 백업 남김).
  당도(Brix)는 여기서 넣지 않는다. 나중에 「과일번호,당도」 표로 받아 brix.py --brix로 합친다.

펌웨어(학습/펌웨어.c++): 글자를 받으면 「# raw810=값」, 「번호,OFF,값18개」, 「번호,ON,값18개」를 보낸다.
"""
import argparse
import csv
import datetime
import os
import shutil
import statistics
import sys

CHANNELS = [410, 435, 460, 485, 510, 535, 560, 585, 610, 645, 680, 705, 730, 760, 810, 860, 900, 940]
NIR = [730, 760, 810, 860, 900, 940]
OFF = [f"OFF_{c}" for c in CHANNELS]
ON = [f"ON_{c}" for c in CHANNELS]
COLUMNS = ["과일번호", "환경", "거리(cm)", "반복(암실)", "지름(mm)", "기준번호", "경고", "측정일", "측정시각", "810원값"] + OFF + ON
REF_COLUMNS = ["기준번호", "측정일", "측정시각", "거리(cm)", "경고", "810원값"] + OFF + ON
WHITE_DISTANCE = 7  # 기준판은 항상 센서에서 7cm


def ref_path(path):
    """측정 파일 옆의 기준판 파일: 측정.csv → 측정_기준판.csv"""
    base, ext = os.path.splitext(path)
    return f"{base}_기준판{ext or '.csv'}"

INDOOR, DARK = "실내등", "암실"
STEPS = {INDOOR: [(5, 1), (7, 1), (9, 1)], DARK: [(7, 1), (7, 2), (7, 3)]}  # (거리 cm, 반복)
DARK_IDS = list(range(41, 51)) + list(range(141, 151)) + list(range(261, 271))
GROUPS = [("1–80", list(range(1, 81)), INDOOR), ("81–160", list(range(81, 161)), INDOOR),
          ("161–240", list(range(161, 241)), INDOOR), ("검증 241–300", list(range(241, 301)), INDOOR),
          ("암실 7cm (41–50, 141–150, 261–270)", DARK_IDS, DARK)]

# 이상값 경고 기준
RAW_SATURATION = 60000   # 810nm 원값이 이 이상이면 포화에 가까움(최대 65535)
AMBIENT_MAX = 0.3        # 근적외선 끈 값 ÷ 켠 값이 이 이상이면 빛이 새어 들어옴
PEER_MIN = 10            # 같은 환경·거리에서 이만큼 모이면 앞 귤들과 비교
PEER_Z, PEER_REL = 5.0, 0.25  # 가운데값에서 (흩어짐의 5배) 그리고 (25%) 넘게 벗어나면 경고
DIAMETER_RANGE = (40, 120)
DISTANCE_RANGE = (3, 12)


# ---------- 펌웨어 줄 읽기 ----------

def parse_header(line):
    """「no,type,410,…,940」 헤더면 파장 목록, 아니면 None. 앞에 붙은 깨진 글자는 무시."""
    i = line.find("no,type,")
    if i < 0:
        return None
    try:
        wl = [int(x) for x in line[i:].strip().split(",")[2:]]
    except ValueError:
        return None
    return wl if sorted(wl) == sorted(CHANNELS) else None


def parse_row(line, wl):
    """「번호,OFF|ON,값…」이면 (번호, 종류, {파장: 값}), 아니면 None."""
    parts = [p.strip() for p in line.strip().split(",")]
    if len(parts) != 2 + len(wl) or parts[1] not in ("OFF", "ON"):
        return None
    try:
        return parts[0], parts[1], dict(zip(wl, (float(p) for p in parts[2:])))
    except ValueError:
        return None


def measure(port, state, timeout_lines=50, max_empty=5):
    """펌웨어에 한 번 재라고 보내고 OFF·ON 한 쌍을 받는다. state["wl"]은 헤더의 파장 순서."""
    port.reset_input_buffer()
    port.write(b"m")
    raw810, off = None, None
    empty = 0
    for _ in range(timeout_lines):
        b = port.readline()
        if not b:  # 포트 timeout(3초)마다 빈 값. max_empty번 연속이면 포기
            empty += 1
            if empty >= max_empty:
                break
            continue
        line = b.decode("utf-8", errors="replace")
        wl = parse_header(line)
        if wl:
            state["wl"] = wl
            continue
        s = line.strip()
        if s.startswith("#"):
            if "ERROR" in s:
                raise RuntimeError(s.lstrip("# "))
            if s.startswith("# raw810="):
                try:
                    raw810 = float(s.split("=", 1)[1])
                except ValueError:
                    pass
            continue
        row = parse_row(s, state["wl"])
        if not row:
            continue
        no, kind, vals = row
        if kind == "OFF":
            off = (no, vals)
        elif off and off[0] == no:
            out = {f"OFF_{c}": off[1][c] for c in CHANNELS}
            out.update({f"ON_{c}": vals[c] for c in CHANNELS})
            out["810원값"] = f"{raw810:g}" if raw810 is not None else ""
            return out
    raise TimeoutError("측정값이 오지 않습니다. USB 연결과 펌웨어를 확인하세요.")


# ---------- 이상값 ----------

def net(vals, c):
    return float(vals[f"ON_{c}"]) - float(vals[f"OFF_{c}"])


def reflectance(vals, white):
    """근적외선 채널별 (켠−끈) ÷ 기준판(켠−끈). 기준판 신호가 0 이하인 채널은 뺀다."""
    out = {}
    for c in NIR:
        w = net(white, c)
        if w > 0:
            out[c] = net(vals, c) / w
    return out


def warnings(vals, white=None, peers=()):
    """측정 하나에 대한 경고 목록. peers: 같은 환경·거리에서 앞서 잰 귤들의 반사율(dict) 목록."""
    w = []
    low = [c for c in NIR if not net(vals, c) > 0]
    if low:
        w.append(f"신호 0 이하({','.join(map(str, low))}nm)")
    raw = vals.get("810원값", "")
    if raw != "" and float(raw) >= RAW_SATURATION:
        w.append(f"810nm 포화 가까움(원값 {float(raw):.0f})")
    on = sum(float(vals[f"ON_{c}"]) for c in NIR)
    off = sum(float(vals[f"OFF_{c}"]) for c in NIR)
    if on > 0 and off / on >= AMBIENT_MAX:
        w.append(f"주변광 많음(끈 값이 켠 값의 {off / on:.0%})")
    if white is not None and len(peers) >= PEER_MIN:
        r = reflectance(vals, white)
        odd = []
        for c, x in r.items():
            xs = [p[c] for p in peers if c in p]
            if len(xs) < PEER_MIN:
                continue
            med = statistics.median(xs)
            mad = statistics.median(abs(v - med) for v in xs) * 1.4826
            if abs(x - med) > PEER_Z * mad and abs(x - med) > PEER_REL * abs(med):
                odd.append(c)
        if odd:
            w.append(f"앞 귤들과 많이 다름({','.join(map(str, odd))}nm)")
    return w


def summary(vals):
    return "  ".join(f"{c}:{net(vals, c):.1f}" for c in NIR)


# ---------- 기록 ----------

def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


class Recorder:
    """입력(ask)·출력(say)·포트를 받아 측정 흐름을 돌린다(테스트에서는 가짜로 바꿔 끼움).
    무엇을 쟀는지는 파일이 기준이다(되돌리기·이어서 재기 모두 파일을 다시 읽어 판단)."""

    def __init__(self, path, port, session, ask=input, say=print):
        self.path, self.port, self.session = path, port, session
        self.ask, self.say = ask, say
        self.state = {"wl": list(CHANNELS)}
        self.ref_path = ref_path(path)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            self._migrate_old()
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            self._write([])
        if not os.path.exists(self.ref_path) or os.path.getsize(self.ref_path) == 0:
            self._write_csv(self.ref_path, REF_COLUMNS, [])

    def _migrate_old(self):
        """v1.1·v1.2 파일(구분 열, 기준판도 같은 파일)을 새 형식으로: 기준판은 기준판 파일로,
        과일 줄에는 그 앞에서 마지막으로 잰 기준판 번호를 붙인다. 옮기기 전 원본은 .옛형식.bak"""
        with open(self.path, newline="", encoding="utf-8-sig") as f:
            rd = csv.DictReader(f)
            if "구분" not in (rd.fieldnames or []):
                return
            old = list(rd)
        shutil.copyfile(self.path, self.path + ".옛형식.bak")
        refs = self.refs() if os.path.exists(self.ref_path) and os.path.getsize(self.ref_path) else []
        n = max([int(num(r["기준번호"]) or 0) for r in refs] or [0])
        fruits, cur = [], ""
        for r in old:
            if r["구분"] == "기준판":
                n += 1
                cur = str(n)
                refs.append({**r, "기준번호": cur, "거리(cm)": r.get("거리(cm)") or WHITE_DISTANCE})
            elif r["구분"] == "과일":
                fruits.append({**r, "기준번호": cur})
        self._write_csv(self.ref_path, REF_COLUMNS, refs)
        self._write(fruits)
        self.say(f"옛 형식 파일을 새 형식으로 옮겼습니다(기준판 {n}개 → {os.path.basename(self.ref_path)}, "
                 f"원본 {os.path.basename(self.path)}.옛형식.bak)")

    # 파일
    def rows(self):
        with open(self.path, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    @staticmethod
    def _write_csv(path, columns, rows):
        with open(path, "w", newline="", encoding="utf-8-sig") as f:  # 엑셀에서 한글이 안 깨지게 BOM
            w = csv.DictWriter(f, columns, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)

    def _write(self, rows):
        self._write_csv(self.path, COLUMNS, rows)

    def refs(self):
        with open(self.ref_path, newline="", encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def _append_ref(self, row):
        with open(self.ref_path, "a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, REF_COLUMNS, extrasaction="ignore").writerow(row)

    def _append(self, row):
        with open(self.path, "a", newline="", encoding="utf-8") as f:  # 한 줄마다 바로 저장
            csv.DictWriter(f, COLUMNS, extrasaction="ignore").writerow(row)

    def _rewrite(self, rows):
        """지우기: 파일을 고치기 전에 .bak으로 백업."""
        shutil.copyfile(self.path, self.path + ".bak")
        self._write(rows)

    # 상태
    @staticmethod
    def step_of(r):
        """저장된 줄이 계획의 어느 단계(거리 cm, 반복)인지. 실제 거리를 적었으면 가장 가까운 계획 거리로."""
        plans = sorted({d for d, _ in STEPS[r["환경"]]})
        d = num(r["거리(cm)"])
        return min(plans, key=lambda p: abs(p - d)), int(num(r["반복(암실)"]) or 1)

    def done_steps(self, fid, env, rows=None):
        rows = self.rows() if rows is None else rows
        return {self.step_of(r) for r in rows
                if r["과일번호"] == fid and r["환경"] == env}

    def complete(self, fid, env, rows=None):
        return set(STEPS[env]) <= self.done_steps(fid, env, rows)

    def diameter_of(self, fid, rows=None):
        rows = self.rows() if rows is None else rows
        for r in reversed(rows):
            if r["과일번호"] == fid and num(r["지름(mm)"]):
                return num(r["지름(mm)"])
        return None

    def white(self, rows=None):
        """지금 기준판 = 마지막으로 「기준 변경」에서 찍은 기준판(없으면 None)."""
        refs = self.refs()
        return refs[-1] if refs else None

    def white_is_old(self):
        w = self.white()
        return w is not None and w["측정일"] != self.session

    def peers(self, env, dist, fid, rows):
        """같은 환경·거리에서 앞서 잰 다른 귤들의 반사율(각자 연결된 기준판으로)."""
        refs = {r["기준번호"]: r for r in self.refs()}
        return [reflectance(r, refs[r["기준번호"]]) for r in rows
                if r["환경"] == env and r["과일번호"] != fid and self.step_of(r)[0] == dist
                and r.get("기준번호") in refs]

    # 측정 한 번
    def _measure(self, label, white=None, peers=()):
        """잰 값을 보여 주고 Enter면 (값, 경고) 반환, r이면 다시, u면 None."""
        while True:
            vals = measure(self.port, self.state)
            warn = warnings(vals, white, peers)
            self.say(f"[{label}] 근적외선(켠−끈) {summary(vals)}")
            for x in warn:
                self.say(f"  ⚠ 경고: {x} → 다시 재는 것을 권장")
            a = self.ask("  Enter=저장, r=다시 재기, u=되돌리기: ").strip().lower()
            if a == "u":
                return None
            if a != "r":
                return vals, warn

    def save_white(self, vals, warn):
        """기준 변경: 새 기준판을 저장하고 이후 측정은 모두 이 기준으로."""
        n = max([int(num(r["기준번호"]) or 0) for r in self.refs()] or [0]) + 1
        self._append_ref({**vals, "기준번호": n, "거리(cm)": WHITE_DISTANCE, "경고": "; ".join(warn),
                          "측정일": self.session, "측정시각": datetime.datetime.now().strftime("%H:%M:%S")})
        return n

    def measure_white(self):
        self.ask(f"기준 변경: 기준판(백색판)을 센서에서 {WHITE_DISTANCE}cm에 놓고 Enter: ")
        got = self._measure("기준판")
        if got is None:
            return
        n = self.save_white(*got)
        self.say(f"  기준판 {n}번 저장. 다음 기준 변경 전까지 모든 측정은 이 기준으로 기록합니다")

    # 과일 하나
    def ask_diameter(self, fid, old=None):
        old = old or self.diameter_of(fid)
        while True:
            hint = f" (Enter = {old:g})" if old else ""
            a = self.ask(f"  지름(mm){hint}, u=취소: ").strip().lower()
            if a == "u":
                return None
            if not a and old:
                return old
            d = num(a)
            if d is None:
                self.say("  숫자로 입력하세요")
            elif not DIAMETER_RANGE[0] <= d <= DIAMETER_RANGE[1]:
                if self.ask(f"  {d:g}mm가 맞나요? (y/N): ").strip().lower() == "y":
                    return d
            else:
                return d

    def fruit(self, fid, env):
        old = self.diameter_of(fid)  # 다시 재느라 지워도 지름은 기본값으로 남김
        if self.complete(fid, env):
            a = self.ask(f"과일 {fid} {env}은 이미 다 쟀습니다. 다시 재면 이전 기록을 지웁니다(백업 남음). (y/N): ")
            if a.strip().lower() != "y":
                return
            self._rewrite([r for r in self.rows()
                           if not (r["과일번호"] == fid and r["환경"] == env)])
        diameter = self.ask_diameter(fid, old)
        if diameter is None:
            return
        keys = STEPS[env]
        while True:
            rows = self.rows()
            done = self.done_steps(fid, env, rows)
            todo = [i for i, k in enumerate(keys) if k not in done]
            if not todo:
                self.say(f"  과일 {fid} {env} 완료")
                return
            dist, rep = STEPS[env][todo[0]]
            label = f"{dist}cm" if env == INDOOR else f"{dist}cm {rep}번째"
            a = self.ask(f"  [{todo[0] + 1}/{len(keys)}] {label}에 두고 Enter "
                         f"(거리가 다르면 cm 숫자, u=되돌리기): ").strip().lower()
            if a == "u":
                if not self.undo_last(fid, env):
                    return  # 이 과일에 저장한 게 없으면 번호 입력으로
                continue
            real = dist
            if a:
                real = num(a)
                if real is None or not DISTANCE_RANGE[0] <= real <= DISTANCE_RANGE[1]:
                    self.say(f"  거리는 {DISTANCE_RANGE[0]}–{DISTANCE_RANGE[1]}cm 숫자로 입력하세요")
                    continue
            wh = self.white()
            if wh is None:
                self.say("  기준판이 없습니다. 목차에서 w(기준 변경)로 먼저 찍으세요")
                return
            got = self._measure(f"과일 {fid} {env} {label}", wh, self.peers(env, dist, fid, rows))
            if got is None:
                continue
            vals, warn = got
            self._append({**vals, "기준번호": wh["기준번호"], "과일번호": fid, "환경": env, "거리(cm)": f"{real:g}",
                          "반복(암실)": rep, "지름(mm)": f"{diameter:g}", "경고": "; ".join(warn),
                          "측정일": self.session, "측정시각": datetime.datetime.now().strftime("%H:%M:%S")})

    def undo_last(self, fid=None, env=None):
        """마지막에 저장한 과일 측정 1줄을 지운다(fid·env를 주면 그 과일 것만). 지운 줄 반환."""
        rows = self.rows()
        idx = [i for i, r in enumerate(rows) if fid is None or (r["과일번호"] == fid and r["환경"] == env)]
        if not idx:
            return None
        r = rows.pop(idx[-1])
        self._rewrite(rows)
        self.say(f"  되돌림: 과일 {r['과일번호']} {r['환경']} {r['거리(cm)']}cm"
                 + (f" {r['반복(암실)']}번째" if r["환경"] == DARK else "")
                 + f" 지움(백업 {os.path.basename(self.path)}.bak)")
        return r

    # 목차
    def progress(self, group, rows):
        name, ids, env = group
        return sum(self.complete(str(i), env, rows) for i in ids), len(ids)

    def group_menu(self, group):
        name, ids, env = group
        while True:
            rows = self.rows()
            left = [str(i) for i in ids if not self.complete(str(i), env, rows)]
            n, total = self.progress(group, rows)
            nxt = left[0] if left else None
            hint = f"Enter = {nxt}, " if nxt else ""
            a = self.ask(f"\n[{name}] 완료 {n}/{total}. 과일 번호 ({hint}u=마지막 측정 되돌리기, b=목차): ").strip()
            if a.lower() == "b":
                return
            if a.lower() == "u":
                r = self.undo_last()
                if r:
                    self.fruit(r["과일번호"], r["환경"])  # 지운 단계부터 이어서
                else:
                    self.say("  되돌릴 측정이 없습니다")
                continue
            fid = a or nxt
            if not fid:
                self.say("  이 구역은 모두 완료했습니다")
                continue
            if not fid.isdigit():
                self.say("  과일 번호는 숫자로 입력하세요")
                continue
            fid = str(int(fid))
            if int(fid) not in ids:
                if self.ask(f"  {fid}번은 [{name}] 구역 밖입니다. 그래도 잴까요? (y/N): ").strip().lower() != "y":
                    continue
            self.fruit(fid, env)

    def run(self):
        self.say(f"측정일 {self.session}, 저장 {self.path} (기준판 {os.path.basename(self.ref_path)})")
        if self.white() is None:
            self.measure_white()
        elif self.white_is_old():
            w = self.white()
            if self.ask(f"지금 기준판은 {w['측정일']}에 찍은 {w['기준번호']}번입니다. 새로 찍을까요? (Y/n): ").strip().lower() != "n":
                self.measure_white()
        while True:
            rows = self.rows()
            w = self.white()
            self.say("\n===== 목차 =====" + (f"  (지금 기준판 {w['기준번호']}번, {w['측정일']} {w['측정시각']})" if w else "  (기준판 없음)"))
            for i, g in enumerate(GROUPS, start=1):
                n, total = self.progress(g, rows)
                self.say(f"  {i}) {g[0]}  (완료 {n}/{total})")
            a = self.ask("번호 선택 (w=기준 변경, q=끝): ").strip().lower()
            if a == "q":
                break
            if a == "w":
                self.measure_white()
            elif a.isdigit() and 1 <= int(a) <= len(GROUPS):
                self.group_menu(GROUPS[int(a) - 1])
        self.say("끝")


# ---------- 실행 ----------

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
    time.sleep(2.5)  # 포트를 열면 보드가 다시 켜짐(펌웨어가 1초 기다린 뒤 헤더·READY를 보냄)
    wl = list(CHANNELS)
    for raw in port.readlines():
        line = raw.decode("utf-8", errors="replace")
        got = parse_header(line)
        if got:
            wl = got
        if "ERROR" in line:
            port.close()
            raise RuntimeError(line.strip().lstrip("# "))
    return port, wl


def main(argv=None, ask=input, say=print):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", nargs="?", help="저장할 CSV(없으면 물어봄)")
    p.add_argument("--port", help="예: COM3 (없으면 자동으로 찾음)")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--session", help="측정일(없으면 물어봄, 기본: 오늘 날짜)")
    a = p.parse_args(argv)
    try:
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
    session = a.session or ask(f"측정일 (Enter = {today}): ").strip() or today
    try:
        port, wl = open_board(device, a.baud)
    except RuntimeError as e:
        say(f"보드 오류: {e}")
        return 1
    except Exception as e:  # 포트가 이미 쓰이는 중 등
        say(f"{device}를 열 수 없습니다: {e}")
        say("아두이노 IDE의 시리얼 모니터가 켜져 있으면 닫고 다시 실행하세요.")
        return 1
    with port:
        rec = Recorder(path, port, session, ask=ask, say=say)
        rec.state["wl"] = wl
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
