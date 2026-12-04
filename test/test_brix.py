"""당도 모델 테스트: python -X utf8 test/test_brix.py

정답은 model/sample_data.py가 모델 코드와 따로 계산한 값이다.
"""
import os
import sys
import tempfile

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "model"))
import brix  # noqa: E402
import sample_data  # noqa: E402

passed = 0


def check(name, cond, detail=""):
    global passed
    if not cond:
        print(f"실패: {name} {detail}")
        sys.exit(1)
    passed += 1
    print(f"통과: {name} {detail}")


# 1. 잡음 없으면 반사율이 정답(거리 영향 포함한 겉보기 반사율)과 같다
df, truth = sample_data.make(20, noiseless=True)
for mode in ["noncontact", "contact"]:
    got = brix.reflectance(df[df["mode"] == mode]).sort_values(["fruit_id", "rep"])
    want = truth[truth["mode"] == mode].sort_values(["fruit_id", "rep"])
    cols = [f"r_{c}" for c in brix.CHANNELS]
    err = np.max(np.abs(got[cols].to_numpy() / want[cols].to_numpy() - 1))
    check(f"반사율 복원({mode})", err < 1e-9, f"최대 상대오차 {err:.1e}")

# 2. 주변광이 있어도 켠−끈 차감으로 사라진다(잡음만 끄고 주변광은 켠 데이터를 직접 만듦)
amb = df.copy()
on_cols = [f"on_{c}" for c in brix.CHANNELS]
off_cols = [f"off_{c}" for c in brix.CHANNELS]
amb[on_cols] = amb[on_cols].to_numpy() + 500.0
amb[off_cols] = amb[off_cols].to_numpy() + 500.0
a = brix.reflectance(amb[amb["mode"] == "contact"])[[f"r_{c}" for c in brix.CHANNELS]].to_numpy()
b = brix.reflectance(df[df["mode"] == "contact"])[[f"r_{c}" for c in brix.CHANNELS]].to_numpy()
check("주변광 차감", np.max(np.abs(a / b - 1)) < 1e-9)

# 3. 기준판이 없는 세션이면 멈춘다
try:
    brix.reflectance(df[(df["mode"] == "contact") & ~((df["kind"] == "white") & (df["session"] == "s1"))])
    check("기준판 없음 오류", False)
except ValueError as e:
    check("기준판 없음 오류", "s1" in str(e), str(e))

# 4. 교차검증 겹에서 같은 과일이 학습·평가에 동시에 들어가지 않는다
groups = np.repeat(np.arange(30), 3)
leak = any(set(groups[tr]) & set(groups[te]) for tr, te in brix._folds(groups, 5).split(groups, groups, groups))
check("과일 단위로 겹 나누기", not leak)

# 5. 내보낸 선형식 = PLS 예측
rng = np.random.default_rng(1)
X, y = rng.normal(size=(40, 8)), rng.normal(size=40)
m = brix._fit(X, y, 3)
icpt, coef = brix.linear_model(m, 8)
Xt = rng.normal(size=(10, 8)) * 5
check("선형식 내보내기", np.allclose(icpt + Xt @ coef, m.predict(Xt).ravel(), atol=1e-9))

# 6a. 잡음·껍질 차이가 없으면 정답을 거의 그대로 맞힌다(거리 50–120mm로 바뀌어도)
clean, _ = sample_data.make(200, seed=2, noiseless=True, skin_sd=0.0)
for mode in ["noncontact", "contact"]:
    model, _, _, _ = brix.train(clean, mode)
    cv = model["report"]["cv"]
    check(f"구조 검증({mode})", cv["rmse"] < 0.05, f"RMSE {cv['rmse']:.3f}")

# 6b. 잡음·껍질 차이가 있는 데이터: 당도를 의미 있게 맞히고, 비접촉도 거리 보정으로 접촉에 가깝다
df, _ = sample_data.make(200, seed=2)
spread = df[df["kind"] == "fruit"].groupby("fruit_id")["brix"].first().std()
res = {}
for mode in ["noncontact", "contact"]:
    model, pred, ids, yf = brix.train(df, mode)
    res[mode] = model["report"]["cv"]
    check(f"당도 추정({mode})", res[mode]["r2"] > 0.6,
          f"RMSE {res[mode]['rmse']:.2f} (Brix 표준편차 {spread:.2f}), R² {res[mode]['r2']:.2f}, 성분 {model['report']['components']}")
check("비접촉이 접촉의 1.15배 안", res["noncontact"]["rmse"] < 1.15 * res["contact"]["rmse"],
      f"{res['noncontact']['rmse']:.2f} / {res['contact']['rmse']:.2f}")

# 6c. 수집 계획(과일마다 5·8·11cm에서 한 번씩)으로 학습해도, 실제 사용처럼 한 번만 잰 값이
#     어느 거리에서든 치우치지 않는다. 반복을 평균해 학습하면 과일마다 평균 거리가 같아져 거리 영향을 못 배운다.
plan, _ = sample_data.make(400, seed=5, distances=sample_data.PLAN_DISTANCES)
field, _ = sample_data.make(200, seed=6, distances=sample_data.PLAN_DISTANCES)  # 학습에 없던 과일
single = {}
for mode in ["noncontact", "contact"]:
    m, _, _, _ = brix.train(plan, mode)
    out = brix.predict(m, field)
    single[mode] = out.assign(err=out["brix_pred"] - out["brix"])
nc_single = single["noncontact"]
# 평가용 과일 묶음 자체의 치우침(모든 거리에 똑같이 생김)은 빼고, 거리에 따라 달라지는지만 본다.
# 반복 평균 학습에서는 5·8·11cm 치우침이 +0.09 / −0.22 / −0.45로 0.54 벌어졌다.
bias_d = [nc_single.loc[nc_single["rep"] == rep, "err"].mean() for rep in [1, 2, 3]]
check("한 번 측정 치우침이 거리에 따라 같음(5·8·11cm)", max(bias_d) - min(bias_d) < 0.1,
      " / ".join(f"{b:+.2f}" for b in bias_d))
rmse1 = {k: float(np.sqrt(np.mean(v["err"] ** 2))) for k, v in single.items()}
check("한 번 측정 오차: 비접촉이 접촉의 1.1배 안", rmse1["noncontact"] < 1.1 * rmse1["contact"],
      f"{rmse1['noncontact']:.2f} / {rmse1['contact']:.2f}")

# 7. 거리·지름을 빼면 비접촉 오차가 커진다(보정 변수가 실제로 쓰인다)
orig = brix.EXTRA
brix.EXTRA = []
try:
    no_extra, _, _, _ = brix.train(df, "noncontact")
finally:
    brix.EXTRA = orig
check("거리·지름 보정 효과", no_extra["report"]["cv"]["rmse"] > res["noncontact"]["rmse"] * 1.2,
      f"빼면 {no_extra['report']['cv']['rmse']:.2f}, 넣으면 {res['noncontact']['rmse']:.2f}")

# 8. 스펙트럼이 당도와 무관하면 좋은 척하지 않는다(과적합·누수 검사)
null, _ = sample_data.make(200, seed=3, sugar_scale=0.0)
nm, _, _, _ = brix.train(null, "contact")
check("당도 정보 없으면 R²≈0", nm["report"]["cv"]["r2"] < 0.15, f"R² {nm['report']['cv']['r2']:.2f}")

# 9. 저장한 모델로 예측(JSON 왕복)
import json  # noqa: E402
model, _, _, _ = brix.train(df, "contact")
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "m.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(model, f)
    with open(path, encoding="utf-8") as f:
        loaded = json.load(f)
out = brix.predict(loaded, df)
err = np.sqrt(np.mean((out["brix_pred"] - out["brix"]) ** 2))
check("저장 모델 예측", err < 0.6 * spread, f"RMSE {err:.2f}")

# 10. 과일 몇 개로 접촉/비접촉 비교: 접촉 조건이 좋으면 숫자로 드러난다
few, _ = sample_data.make(6, reps=5, seed=4)
cmp = brix.compare(few)
nc = cmp["noncontact"]["channels"]
ct = cmp["contact"]["channels"]
mean = lambda d, k: np.nanmean([d[c][k] for c in brix.NIR])  # noqa: E731
check("비교: 주변광 비율", mean(ct, "ambient") < mean(nc, "ambient"),
      f"접촉 {mean(ct, 'ambient'):.1%} / 비접촉 {mean(nc, 'ambient'):.1%}")
check("비교: 반복 흔들림", mean(ct, "repeat_pct") < mean(nc, "repeat_pct"),
      f"접촉 {mean(ct, 'repeat_pct'):.2f}% / 비접촉 {mean(nc, 'repeat_pct'):.2f}%")
check("비교: 과일 구분", mean(ct, "separation") > mean(nc, "separation"),
      f"접촉 {mean(ct, 'separation'):.1f} / 비접촉 {mean(nc, 'separation'):.1f}")

# 11. 비교는 거리 영향을 빼고 한다: 잡음 없는 비접촉은 반복할 때마다 거리가 50–120mm로 달라도 흔들림 ≈ 0
#     (모델이 거리로 보정하는 부분까지 흔들림으로 세면 비접촉이 무조건 진다)
calm, _ = sample_data.make(6, reps=5, seed=4, noiseless=True, modes=("noncontact",))
nc0 = brix.compare(calm)["noncontact"]["channels"]
check("비교: 거리 보정 후 흔들림(거리 0.1mm 반올림 기록 → 약 0.06%)", mean(nc0, "repeat_pct") < 0.1, f"{mean(nc0, 'repeat_pct'):.3f}%")
check("비교: 거리 보정 후 과일 구분", mean(nc0, "separation") > 100, f"{mean(nc0, 'separation'):.0f}")
check("비교: 거리 기울기(1/거리²이면 2)", abs(mean(nc0, "distance_slope") - 2) < 0.01, f"{mean(nc0, 'distance_slope'):.3f}")

# 12. 신호가 0 이하인 측정(켠 값 < 끈 값) 하나가 모델을 망치지 않는다: 그 측정은 빼고 알려준다
#     (고치기 전: 경고 없이 흡광도 4.0으로 들어가 RMSE 1.07 → 8.56)
base, _ = sample_data.make(40, seed=1, distances=sample_data.PLAN_DISTANCES)
clean_rmse = brix.train(base, "noncontact")[0]["report"]["cv"]["rmse"]
bad = base.copy()
i = bad.index[(bad["kind"] == "fruit") & (bad["mode"] == "noncontact")][0]
bad.loc[i, "on_940"] = bad.loc[i, "off_940"] - 5
bm = brix.train(bad, "noncontact")[0]
sk = bm["report"].get("skipped", [])
check("신호 0 이하 측정은 빼고 학습", bm["report"]["cv"]["rmse"] < 1.2 * clean_rmse and len(sk) == 1
      and "940" in sk[0]["problem"], f"RMSE {bm['report']['cv']['rmse']:.2f} (정상 {clean_rmse:.2f}), 뺀 측정 {sk}")

# 13. 빈칸: 지름 빈칸은 그 측정만 빼고 알려준다. 접촉인데 거리가 빈칸이면 0(접촉)으로 본다
blank = base.copy()
blank.loc[i, "diameter_mm"] = np.nan
try:
    sk = brix.train(blank, "noncontact")[0]["report"].get("skipped", [])
    check("지름 빈칸은 빼고 알려줌", len(sk) == 1 and "지름" in sk[0]["problem"], str(sk))
except ValueError as e:
    check("지름 빈칸은 빼고 알려줌", False, str(e)[:60])
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "c.csv")
    c = base.copy()
    c.loc[c["mode"] == "contact", "distance_mm"] = np.nan
    c.to_csv(path, index=False)
    try:
        cm = brix.train(brix.load(path), "contact")[0]
        check("접촉 거리 빈칸 = 0", cm["report"].get("skipped", []) == [], f"과일 {cm['report']['fruits']}개")
    except ValueError as e:
        check("접촉 거리 빈칸 = 0", False, str(e)[:60])

# 14. 예측: 학습 범위 밖(지름 140mm)이나 신호 0 이하면 당도를 내지 않고 이유를 적는다(다시 재기)
#     (고치기 전: 지름 140mm에 0.0 °Brix를 경고 없이 냄)
pm = brix.train(base, "noncontact")[0]
far = base.copy()
far.loc[far["kind"] == "fruit", "diameter_mm"] = 140.0
out = brix.predict(pm, far)
check("범위 밖 지름은 예측 안 함", out["brix_pred"].isna().all() and "problem" in out
      and out["problem"].str.contains("지름").all(), f"예측 평균 {out['brix_pred'].mean():.1f}")
out = brix.predict(pm, bad)
check("신호 0 이하 측정만 예측 안 함", np.isnan(out.loc[i, "brix_pred"]) and out["brix_pred"].drop(i).notna().all(),
      f"{out.loc[i, 'problem'] if 'problem' in out else ''}")

# 15. 학습·비교는 계획대로 근적외선 6채널만
cmp_ch = list(brix.compare(few)["noncontact"]["channels"])
check("비교는 근적외선 채널만", cmp_ch == brix.NIR, str(cmp_ch))

# 16. 측정 프로그램(collect.py)의 한글 열 파일: 실내등만 학습, 거리별 오차, 암실은 비교에서 따로
_place = sample_data.PLACE_SD
sample_data.PLACE_SD = 0.0  # 여기서는 파일 읽기·학습 연결만 본다(놓는 오차의 영향은 README 「거리 정확도」)
ko, _ = sample_data.make(60, seed=7, modes=("noncontact",), distances=(50.0, 70.0, 90.0))
sample_data.PLACE_SD = _place
ko = ko.assign(light=ko["kind"].map({"fruit": "실내등"}))
fr_ko = ko["kind"] == "fruit"
ko.loc[fr_ko, "distance_mm"] = ko.loc[fr_ko, "rep"].map({1: 50.0, 2: 70.0, 3: 90.0})  # 기록은 계획 거리(실제 ±3mm)
dark = ko[(ko["kind"] == "fruit") & (ko["rep"] == 2)].copy()
dark["light"] = "암실"
dark[[f"on_{c}" for c in brix.CHANNELS]] = 1.0  # 학습에 섞이면 망가지는 값
ko = pd.concat([ko, dark], ignore_index=True)
ko_csv = ko.rename(columns={"kind": "구분", "fruit_id": "과일번호", "light": "환경", "rep": "반복(암실)",
                            "diameter_mm": "지름(mm)", "session": "측정일"})
ko_csv["구분"] = ko_csv["구분"].map({"fruit": "과일", "white": "기준판"})
ko_csv["거리(cm)"] = ko_csv.pop("distance_mm") / 10
ko_csv = ko_csv.rename(columns={f"on_{c}": f"ON_{c}" for c in brix.CHANNELS} | {f"off_{c}": f"OFF_{c}" for c in brix.CHANNELS})
with tempfile.TemporaryDirectory() as d:
    kp, bp = os.path.join(d, "k.csv"), os.path.join(d, "b.csv")
    ko_csv.drop(columns=["brix", "mode"]).to_csv(kp, index=False, encoding="utf-8-sig")
    ko[ko["kind"] == "fruit"].groupby("fruit_id")["brix"].first().rename_axis("과일번호").rename("당도").to_csv(bp, encoding="utf-8-sig")
    km_data = brix.load(kp, bp)
    km = brix.train(km_data, "noncontact")[0]
km_r = km["report"]
check("한글 파일: 실내등만 학습(암실 줄 제외)", km_r["rows"] == 180 and km_r["skipped"] == [], f"측정 {km_r['rows']}번")
check("한글 파일: 거리별 오차 50·70·90mm", list(km_r["cv_by_distance"]) == ["50mm", "70mm", "90mm"],
      str(list(km_r["cv_by_distance"])))
check("한글 파일: 당도 추정", km_r["cv"]["r2"] > 0.5, f"R² {km_r['cv']['r2']:.2f}")

# 17. 과일이 쓰지 않는 옛 기준판(이전 장치 기록)에 신호 0 이하 채널이 있어도 멈추지 않는다
#     (실제 측정_기준판.csv의 1–50번: 고치기 전에는 기준판 44번 때문에 학습이 멈춤)
old = df[(df["kind"] == "white") & (df["mode"] == "contact")].head(1).copy()
old["session"] = "옛장치"
old[[f"on_{c}" for c in brix.CHANNELS]] = 0.0
try:
    got = brix.reflectance(pd.concat([df[df["mode"] == "contact"], old], ignore_index=True))
    check("쓰지 않는 옛 기준판은 무시", len(got) == (df[df["mode"] == "contact"]["kind"] == "fruit").sum())
except ValueError as e:
    check("쓰지 않는 옛 기준판은 무시", False, str(e))

# 18. 학습/검증 나누기: 낮은 당도가 끝번호에 몰려도(실제: 나들가게 285–300) 당도순으로 고르게,
#     암실 과일도 따로 줄 세워 5개마다 1개. 검증 과일은 학습에 들어가지 않는다
sp = pd.DataFrame({"kind": "fruit", "fruit_id": [str(i) for i in range(1, 101)],
                   "brix": [12.0 + (i % 7) * 0.3 if i <= 80 else 9.5 + i * 0.01 for i in range(1, 101)],
                   "light": "실내등"})
dk = sp[sp["fruit_id"].astype(int).between(41, 50)].assign(light="암실")
sp = pd.concat([sp, dk], ignore_index=True)
val = brix.split_fruits(sp)
low = {str(i) for i in range(81, 101)}
dark_ids = {str(i) for i in range(41, 51)}
check("나누기: 5개마다 1개", len(val) == 20, str(len(val)))
check("나누기: 낮은 당도도 학습에 남음", len(low - val) == 16, f"학습 {len(low - val)}개")
check("나누기: 암실 과일도 고르게", len(val & dark_ids) == 2, f"검증 {len(val & dark_ids)}개")
vm = brix.train(km_data, "noncontact", val_ids={"F003", "F007", "F011"})[0]["report"]
check("검증 과일은 학습에서 빠짐", vm["fruits"] == km_r["fruits"] - 3 and vm["val"]["fruits"] == 3
      and "guess_mean_rmse" in vm["val"], f"학습 {vm['fruits']}, 검증 {vm['val']['fruits']}")

# 19–22. 수확 판정(3범위). 가짜 데이터: 껍질 색(끈 값 585/610)이 당도에 따라 바뀌고, 조명은 기준판과 귤에 똑같이 비춘다
gd, _ = sample_data.make(150, modes=("noncontact",), seed=3)
gd = gd.copy()
vis = [460, 560, 585, 610, 680]
grng = np.random.default_rng(7)
light = {c: 300.0 for c in vis}  # 조명 세기(기준판 끈 값)
gd.loc[gd["kind"] == "white", [f"off_{c}" for c in vis]] = [light[c] for c in vis]
gf = gd["kind"] == "fruit"
color = {c: np.full(gf.sum(), 0.5) for c in vis}
color[585] = 0.5 * np.exp(-0.25 * (gd.loc[gf, "brix"].to_numpy() - 12.4)) * np.exp(grng.normal(0, 0.03, gf.sum()))
for c in vis:
    gd.loc[gf, f"off_{c}"] = light[c] * color[c]
for c in vis:
    gd[f"on_{c}"] = gd[f"off_{c}"] + 1.0
ids_g = sorted(gd.loc[gf, "fruit_id"].unique())

# 19. 조명 색·밝기가 바뀌어도(귤·기준판 끈 값에 똑같이 곱함) 기준판 보정 색 지표는 그대로
lit = gd.copy()
for c, k in zip(vis, [0.4, 0.8, 0.9, 1.0, 1.3]):
    lit[f"off_{c}"] = lit[f"off_{c}"] * k * 2.5
    lit[f"on_{c}"] = lit[f"off_{c}"] + 1.0
_, Xa, cv_a, _ = brix.grade_features(gd)
_, Xb, _, _ = brix.grade_features(lit, cv_a)
check("수확 판정: 조명이 바뀌어도 기준판 보정 색은 같음", np.allclose(Xa, Xb, atol=1e-9), f"최대 차이 {np.max(np.abs(Xa - Xb)):.1e}")

# 20. 범위 확률: 0 이상, 합 1
gm = brix.train_grade(gd, val_ids=set(ids_g[:30]))
_, Xg, _, _ = brix.grade_features(gd, gm["curves"])
Pg = brix._grade_proba(gm["forests"], Xg)
check("수확 판정: 범위 확률 0 이상·합 1", (Pg >= -1e-12).all() and np.allclose(Pg.sum(1), 1))

# 21. 검증 과일은 학습에서 빠지고, 색에 당도 정보가 있으면 찍기보다 잘 가른다
gr = gm["report"]
check("수확 판정: 검증 과일 분리", gr["fruits"] == 120 and gr["val_fruits"] == 30, f"학습 {gr['fruits']}, 검증 {gr['val_fruits']}")
check("수확 판정: 찍기보다 잘 가름", gr["val_one"]["accuracy"] > gr["val_one"]["guess"] + 0.15,
      f"맞힘 {gr['val_one']['accuracy']:.0%}, 찍기 {gr['val_one']['guess']:.0%}")

# 22. 예측: 끈 값 0(암실)인 측정은 판정하지 않고 이유를 적는다. 과일별로 여러 번 잰 확률을 평균한다
dk = gd.copy()
first = dk.index[gf][0]
dk.loc[first, [f"off_{c}" for c in vis]] = 0.0
rows, per = brix.predict_grade(gm, dk)
check("수확 판정: 암실(끈 값 0)은 판정 안 함", rows.loc[first, "grade"] == "" and "주변 조명" in rows.loc[first, "problem"]
      and ((rows["problem"] == "") == (rows["grade"] != "")).all()
      and not rows.drop(index=first)["problem"].str.contains("주변 조명").any(), rows.loc[first, "problem"])
check("수확 판정: 과일별 평균", per["measurements"].sum() == (rows["grade"] != "").sum() and set(per["grade"]) <= set(brix.GRADE_NAMES))

print(f"\n모두 통과 ({passed}개)")
