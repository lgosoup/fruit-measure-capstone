"""만감류 당도(Brix) 추정 모델: 값 다듬기 → PLS 회귀 → 과일 단위 교차검증, 그리고 접촉/비접촉 신호 비교.

사용법 (python -X utf8 model/brix.py ...):
  train   데이터.csv [--mode noncontact] [--out model.json]
  predict model.json 데이터.csv
  compare 데이터.csv
  grade-train 측정.csv --brix 당도.csv [--split] [--out grade.pkl]   수확 판정(덜 익음/수확기/완숙)
  grade grade.pkl 측정.csv

데이터 형식은 README의 「측정 데이터 형식」 참고. 입력은 계획대로 근적외선 6채널(켠−끈, 기준판 보정) + 거리 + 지름.
쓸 수 없는 측정(신호 0 이하, 빈칸, 학습 범위 밖)은 학습에서 빼고, 예측에서는 당도 대신 이유를 적는다.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd
from sklearn.cross_decomposition import PLSRegression
from sklearn.model_selection import GroupKFold

# AS7265x 18채널(nm), 파장 순서. SparkFun 라이브러리 글자: A410 B435 C460 D485 E510 F535 G560 H585
# R610 I645 S680 J705 T730 U760 V810 W860 K900 L940
CHANNELS = [410, 435, 460, 485, 510, 535, 560, 585, 610, 645, 680, 705, 730, 760, 810, 860, 900, 940]
NIR = [730, 760, 810, 860, 900, 940]
EXTRA = ["distance_mm", "diameter_mm"]  # 보정 변수(측정 앱 값)
EXTRA_NAMES = {"distance_mm": "거리", "diameter_mm": "지름"}
MIN_REFLECTANCE = 1e-4  # 신호가 0 이하로 나와도 log가 터지지 않게


# ---------- 값 다듬기 ----------

def reflectance(df, channels=CHANNELS):
    """과일 행마다 반사율 = (켠 값 − 끈 값) / (같은 세션·방식 기준판의 켠 값 − 끈 값).

    반환: 과일 행만 남긴 DataFrame(원래 열 + r_<파장> 열).
    """
    on = [f"on_{c}" for c in channels]
    off = [f"off_{c}" for c in channels]
    white = df[df["kind"] == "white"]
    fruit = df[df["kind"] == "fruit"].copy()
    if fruit.empty:
        raise ValueError("kind=fruit 행이 없습니다")

    used = set(zip(fruit["session"], fruit["mode"]))  # 과일이 쓰지 않는 기준판(이전 장치 기록 등)은 보지 않는다
    white_net = {}
    for key, g in white.groupby(["session", "mode"]):
        if key not in used:
            continue
        net = (g[on].to_numpy(float) - g[off].to_numpy(float)).mean(axis=0)
        if np.any(net <= 0):
            raise ValueError(f"기준판 신호가 0 이하인 채널이 있습니다: 세션 {key}")
        white_net[key] = net

    rows = []
    for key in zip(fruit["session"], fruit["mode"]):
        if key not in white_net:
            raise ValueError(f"기준판 측정이 없습니다: 세션 {key[0]}, 방식 {key[1]}")
        rows.append(white_net[key])
    fruit_net = fruit[on].to_numpy(float) - fruit[off].to_numpy(float)
    r = fruit_net / np.array(rows)
    for i, c in enumerate(channels):
        fruit[f"r_{c}"] = r[:, i]
    return fruit


def features(fruit, channels):
    """모델 입력: 채널별 흡광도 log10(1/반사율) + log10(거리) + 지름.

    거리는 빛을 곱셈으로 줄이므로(대략 1/거리²) 흡광도에서는 log10(거리)에 비례하는 덧셈이 된다.
    거리를 그대로 넣으면 가짜 데이터에서 비접촉 오차가 1.5배로 커졌다. 접촉(거리 0)은 1mm로 잘라 상수가 된다.
    """
    r = fruit[[f"r_{c}" for c in channels]].to_numpy(float)
    a = -np.log10(np.clip(r, MIN_REFLECTANCE, None))
    extra = []
    for col in EXTRA:
        v = fruit[col].to_numpy(float)
        extra.append(np.log10(np.clip(v, 1.0, None)) if col == "distance_mm" else v)
    return np.column_stack([a] + extra) if extra else a


def problems(fruit, channels, ranges=None):
    """측정마다 쓸 수 없는 이유(쓸 수 있으면 빈 문자열).

    - 켠 값 − 끈 값이 0 이하(또는 빈칸)인 채널: 흡광도가 하한(1e-4)에 걸려 극단값이 되므로 모델을 망친다
    - 거리·지름 빈칸
    - ranges(학습한 거리·지름 범위)가 있으면 그 밖: 선형식이라 범위 밖에서는 엉뚱한 값이 나온다
    """
    on = fruit[[f"on_{c}" for c in channels]].to_numpy(float)
    off = fruit[[f"off_{c}" for c in channels]].to_numpy(float)
    net = on - off
    out = []
    for j in range(len(fruit)):
        p = []
        low = [str(c) for c, v in zip(channels, net[j]) if not v > 0]  # NaN도 여기 걸림
        if low:
            p.append(f"신호 0 이하({','.join(low)}nm)")
        for col in EXTRA:
            v = float(fruit[col].iloc[j])
            name = EXTRA_NAMES.get(col, col)
            if np.isnan(v):
                p.append(f"{name} 없음")
            elif ranges and col in ranges and not ranges[col][0] <= v <= ranges[col][1]:
                lo, hi = ranges[col]
                p.append(f"{name} {v:g}mm가 학습 범위({lo:g}–{hi:g}mm) 밖")
        out.append(", ".join(p))
    return pd.Series(out, index=fruit.index, dtype=object)


def feature_names(channels):
    return [f"a_{c}" for c in channels] + ["log10_distance_mm" if c == "distance_mm" else c for c in EXTRA]


# ---------- 학습·평가 ----------

def _folds(groups, k):
    n_groups = len(np.unique(groups))
    return GroupKFold(n_splits=min(k, n_groups))


def _max_components(n_rows, n_features):
    return max(1, min(10, n_features, n_rows - 2))


def _fit(X, y, n_comp):
    m = PLSRegression(n_components=n_comp, scale=True)
    m.fit(X, y)
    return m


def choose_components(X, y, groups, k=5):
    """과일 단위 교차검증 오차가 가장 작은 성분 수. 반환: (성분 수, 성분 수별 RMSE 목록)."""
    folds = list(_folds(groups, k).split(X, y, groups))
    top = _max_components(min(len(tr) for tr, _ in folds), X.shape[1])
    rmses = []
    for n in range(1, top + 1):
        pred = np.empty_like(y)
        for tr, te in folds:
            pred[te] = _fit(X[tr], y[tr], n).predict(X[te]).ravel()
        rmses.append(float(np.sqrt(np.mean((pred - y) ** 2))))
    return int(np.argmin(rmses)) + 1, rmses


def nested_cv_predictions(X, y, groups, k=5):
    """바깥 겹마다 안쪽 교차검증으로 성분 수를 고른 예측값. 같은 과일은 학습·평가에 동시에 들어가지 않는다."""
    pred = np.empty_like(y)
    chosen = []
    for tr, te in _folds(groups, k).split(X, y, groups):
        n, _ = choose_components(X[tr], y[tr], groups[tr], k)
        chosen.append(n)
        pred[te] = _fit(X[tr], y[tr], n).predict(X[te]).ravel()
    return pred, chosen


def scores(y, pred):
    err = pred - y
    ss_tot = float(np.sum((y - y.mean()) ** 2))
    return {
        "rmse": float(np.sqrt(np.mean(err ** 2))),
        "bias": float(np.mean(err)),
        "r2": float(1 - np.sum(err ** 2) / ss_tot) if ss_tot > 0 else float("nan"),
    }


def linear_model(m, n_features):
    """학습된 PLS를 「Brix = 절편 + Σ 계수·입력」으로 바꾼다(PLS 예측은 입력에 대해 선형)."""
    zero = np.zeros((1, n_features))
    intercept = float(m.predict(zero).ravel()[0])
    coef = m.predict(np.eye(n_features)).ravel() - intercept
    return intercept, coef


def distance_groups(d):
    """거리별 오차를 볼 묶음. 거리가 몇 가지뿐이면(5·7·9cm) 그대로, 아니면 3등분."""
    d = pd.Series(d)
    if d.round().nunique() <= 5:
        return d.round().map(lambda v: f"{v:g}mm").to_numpy()
    q = pd.qcut(d, 3, duplicates="drop")
    return q.map(lambda iv: f"{iv.left:.0f}–{iv.right:.0f}mm").astype(str).to_numpy()


def split_fruits(df, every=5):
    """검증 과일 번호(집합). 암실 측정한 과일과 안 한 과일로 두 줄을 세워, 각 줄을 실측 당도순(같으면 번호순)으로
    정렬한 뒤 every개마다 1개(3번째)를 검증으로 뺀다. 구입처 같은 라벨은 쓰지 않는다.
    번호 순서로 나누면 낮은 당도 귤이 끝번호(검증)에 몰려 학습에 거의 없었다."""
    fr = df[(df["kind"] == "fruit") & df["brix"].notna()].copy()
    fr["fruit_id"] = fr["fruit_id"].astype(str).str.strip()
    dark = set(fr.loc[fr["light"] != INDOOR, "fruit_id"]) if "light" in fr else set()
    t = fr.groupby("fruit_id")["brix"].first().reset_index()
    t["dark"] = t["fruit_id"].isin(dark)
    t["num"] = pd.to_numeric(t["fruit_id"], errors="coerce")
    val = set()
    for _, g in t.groupby("dark"):
        g = g.sort_values(["brix", "num", "fruit_id"]).reset_index(drop=True)
        val |= set(g.loc[g.index % every == min(2, every - 1), "fruit_id"])
    return val


def train(df, mode, k=5, val_ids=None):
    """측정 1번 = 학습 1행. 반복을 평균하지 않는다.

    실제 사용은 한 번만, 12cm 안의 아무 거리에서 잰다. 반복(예: 5·8·11cm)을 평균하면 과일마다 평균 거리가
    같아져 모델이 거리 영향을 배우지 못한다. 교차검증은 과일 단위로 나눠 같은 과일이 학습·평가에 함께 들어가지 않고,
    오차는 「한 번 잰 값으로 맞힌 오차」다.
    """
    channels = NIR
    if "light" in df:  # 측정 프로그램 파일: 학습은 실내등만(암실은 보정 확인용)
        df = df[(df["kind"] == "white") | (df["light"] == INDOOR)]
    fruit = reflectance(df[df["mode"] == mode], channels)
    fruit = fruit[fruit["brix"].notna()]
    prob = problems(fruit, channels)
    skipped = [{"fruit_id": str(f), "rep": int(r) if pd.notna(r) else None, "problem": p}
               for f, r, p in zip(fruit["fruit_id"], fruit["rep"], prob) if p]
    fruit = fruit[prob == ""]
    held = None
    if val_ids is not None:  # 검증 과일은 학습·성분 수 고르기에 전혀 넣지 않는다
        is_val = fruit["fruit_id"].astype(str).str.strip().isin(val_ids)
        held, fruit = fruit[is_val], fruit[~is_val]
    X = features(fruit, channels)
    y = fruit["brix"].to_numpy(float)
    ids = fruit["fruit_id"].astype(str).to_numpy()
    n_fruits = len(np.unique(ids))
    if n_fruits < 4:
        raise ValueError(f"Brix가 있는 과일이 {n_fruits}개뿐입니다(최소 4개)")

    pred, chosen = nested_cv_predictions(X, y, ids, k)
    n_comp, curve = choose_components(X, y, ids, k)
    m = _fit(X, y, n_comp)
    intercept, coef = linear_model(m, X.shape[1])
    dgroup = distance_groups(fruit["distance_mm"].to_numpy(float))
    ranges = {col: [float(fruit[col].min()), float(fruit[col].max())] for col in EXTRA}
    report = {
        "fruits": int(n_fruits),
        "rows": int(len(y)),
        "brix_range": [float(y.min()), float(y.max())],
        "cv": scores(y, pred),
        "cv_by_distance": {
            g: scores(y[dgroup == g], pred[dgroup == g])
            for g in sorted(np.unique(dgroup), key=lambda s: float(s.split("–")[0].rstrip("m")))
        },
        "cv_components": chosen,
        "components": n_comp,
        "rmse_by_components": curve,
        "skipped": skipped,
    }
    if held is not None and len(held):
        yv = held["brix"].to_numpy(float)
        pv = m.predict(features(held, channels)).ravel()
        dv = distance_groups(held["distance_mm"].to_numpy(float))
        report["val"] = {
            "fruits": int(held["fruit_id"].nunique()),
            "rows": int(len(yv)),
            **scores(yv, pv),
            "guess_mean_rmse": float(np.sqrt(np.mean((yv - y.mean()) ** 2))),  # 학습 평균으로 전부 찍었을 때
            "by_distance": {g: scores(yv[dv == g], pv[dv == g]) for g in sorted(np.unique(dv))},
            "fruit_ids": sorted(held["fruit_id"].astype(str).unique(), key=lambda s: (len(s), s)),
        }
    model = {
        "mode": mode,
        "channels": channels,
        "inputs": feature_names(channels),
        "preprocess": "reflectance=(on-off)/(white_on-white_off); a=-log10(max(reflectance,1e-4)); log10_distance_mm=log10(max(distance_mm,1))",
        "intercept": intercept,
        "coef": coef.tolist(),
        "ranges": ranges,
        "report": report,
    }
    return model, pred, ids, y


def predict(model, df):
    channels = model["channels"]
    fruit = reflectance(df[df["mode"] == model["mode"]], channels)
    prob = problems(fruit, channels, model.get("ranges"))
    X = features(fruit, channels)
    pred = model["intercept"] + X @ np.array(model["coef"])
    fruit["brix_pred"] = np.where(prob == "", pred, np.nan)
    fruit["problem"] = prob
    return fruit


# ---------- 접촉 / 비접촉 비교 ----------

def compare(df, channels=NIR):
    """방식별·채널별 신호 품질. 과일이 몇 개뿐일 때 당도 모델 대신 보는 값.

    흡광도 a = log10(1/반사율)에서 거리 영향(같은 과일 안에서 a와 log10 거리의 기울기)을 빼고 계산한다.
    모델이 거리로 보정하는 부분까지 흔들림으로 세면 비접촉이 무조건 불리해지기 때문.

    signal          켠 값 − 끈 값 중앙값(신호 세기)
    ambient         끈 값 / 켠 값 중앙값(주변광 비율, 낮을수록 좋음)
    distance_slope  a가 log10 거리 1당 늘어나는 정도(1/거리²이면 2, 접촉은 0)
    repeat_pct      같은 과일 반복 측정의 흔들림, 반사율 %로 환산(낮을수록 좋음)
    separation      과일 사이 차이 / 반복 흔들림(높을수록 과일끼리 구분됨, 1 이하면 구분 못 함)
    brix_r          과일 평균 흡광도와 Brix의 상관(과일 5개 이상일 때만)
    """
    out = {}
    keys = ["mode", "light"] if "light" in df else ["mode"]
    for key, g in df.groupby(keys, dropna=False):
        mode = "·".join(str(x) for x in key) if isinstance(key, tuple) and len(key) > 1 else (key[0] if isinstance(key, tuple) else key)
        if "light" in df:  # 기준판 줄(환경 없음)은 모든 환경에 같이 씀
            if pd.isna(key[1]):
                continue
            g = pd.concat([df[(df["kind"] == "white") & (df["mode"] == key[0])], g])
        fruit = reflectance(g, channels)
        prob = problems(fruit, channels)
        skipped = int((prob != "").sum())
        fruit = fruit[prob == ""]
        ids = fruit["fruit_id"].astype(str).to_numpy()
        uniq = list(dict.fromkeys(ids))
        logd = np.log10(np.clip(fruit["distance_mm"].fillna(0).to_numpy(float), 1.0, None))
        dl = logd - np.array([logd[ids == u].mean() for u in ids])  # 같은 과일 안에서의 거리 차이
        has_reps = any((ids == u).sum() > 1 for u in uniq)
        res = {"fruits": len(uniq), "rows": int(len(fruit)), "skipped": skipped, "channels": {}}
        brix = fruit["brix"].groupby(ids).mean().dropna()
        for c in channels:
            on, off = fruit[f"on_{c}"].astype(float), fruit[f"off_{c}"].astype(float)
            a = -np.log10(np.clip(fruit[f"r_{c}"].to_numpy(float), MIN_REFLECTANCE, None))
            da = a - np.array([a[ids == u].mean() for u in ids])
            slope = float(np.sum(da * dl) / np.sum(dl ** 2)) if np.sum(dl ** 2) > 1e-12 else 0.0
            ac = a - slope * (logd - logd.mean())  # 모두 같은 거리에서 잰 것처럼
            means = np.array([ac[ids == u].mean() for u in uniq])
            resid = ac - np.array([ac[ids == u].mean() for u in ids])
            dof = len(ac) - len(uniq) - (1 if slope else 0)
            within = float(np.sqrt(np.sum(resid ** 2) / dof)) if has_reps and dof > 0 else float("nan")
            item = {
                "signal": float(np.median(on - off)),
                "ambient": float(np.median(off / on.where(on > 0))),
                "distance_slope": slope,
                "repeat_pct": within * np.log(10) * 100,
                "separation": float(means.std(ddof=1) / within) if len(uniq) > 1 and within > 0 else float("nan"),
                "brix_r": float("nan"),
            }
            if len(brix) >= 5:
                m = dict(zip(uniq, means))
                item["brix_r"] = float(np.corrcoef([m[u] for u in brix.index], brix.to_numpy())[0, 1])
            res["channels"][c] = item
        out[mode] = res
    return out


# ---------- 수확 판정: 당도 3범위 ----------
# 당도를 숫자로 맞히는 대신 세 범위로 가른다(model/파장_메모.md, 범위_조명_분석.py).
# 경계는 학습 귤 당도 사분위(11.6, 13.3). 가운데 두 사분위는 장치가 구분하지 못해 하나로 합쳤다.
# 참고 기준: 고품질 감귤 12 °Brix 이상, 고급 12.5 °Brix 이상(산도는 재지 않음).

GRADE_CUTS = [11.6, 13.3]
GRADE_NAMES = ["덜 익음", "수확기", "완숙"]
# 근적외선 지표(LED 반사율 비, 거리 곡선 보정): 당(C–H 약 910nm), 수분(O–H 970nm 어깨), 당 대 수분,
# 적색 경계(과피 엽록소), 적색 경계 기울기. 810nm는 흡수가 적은 기준 파장.
GRADE_NIR = [(900, 810), (940, 810), (900, 940), (730, 810), (760, 810)]
# 껍질 색 지표(LED 끈 값 = 주변 조명 아래 껍질, 같은 조명의 기준판으로 나눠 조명색을 지움):
# 엽록소 흡수(680), 카로티노이드 흡수(460), 초록 대 주황(560), 주황 진하기(585). 610nm 기준.
GRADE_COLOR = [(680, 610), (460, 610), (560, 610), (585, 610)]
MIN_OFF = 0.5  # 끈 값이 0이면(암실) 색을 볼 수 없다


def _grade_channels():
    return sorted({c for p in GRADE_NIR for c in p})


def grade_features(df, curves=None):
    """수확 판정 입력. 반환: (과일 행 DataFrame, 입력 행렬, 거리 곡선, 쓸 수 없는 이유 Series).

    curves(지표별 log 거리 2차식 계수)가 없으면 이 데이터로 맞춘다(학습). 거리에 따른 변화는 LED 자리가 정하는
    고정 모양이라(거리_분석.py) 곡선을 빼면 귤 차이만 남는다. 색은 귤의 끈 값 ÷ 같은 기준판의 끈 값이라
    조명 색·밝기가 바뀌어도 기준판을 그 조명에서 찍으면 지워진다."""
    nir = _grade_channels()
    fruit = reflectance(df, nir)
    white = df[df["kind"] == "white"]
    vis = sorted({c for p in GRADE_COLOR for c in p})
    wo = white.groupby(["session", "mode"])[[f"off_{c}" for c in vis]].mean()
    keys = list(zip(fruit["session"], fruit["mode"]))
    wv = wo.loc[keys].to_numpy(float)
    prob = problems(fruit, nir)
    fv = fruit[[f"off_{c}" for c in vis]].to_numpy(float)
    dark = (fv < MIN_OFF).any(axis=1) | (wv < MIN_OFF).any(axis=1)
    prob = pd.Series([", ".join([p for p in [q, "주변 조명 색 없음(끈 값 0, 암실?)" if dk else ""] if p])
                      for q, dk in zip(prob, dark)], index=fruit.index, dtype=object)
    cref = np.log(np.clip(fv, MIN_OFF, None) / np.clip(wv, MIN_OFF, None))
    ci = {c: i for i, c in enumerate(vis)}
    logd = np.log(np.clip(fruit["distance_mm"].to_numpy(float), 1.0, None))
    ok = (prob == "").to_numpy()
    cols, new_curves = [], {}
    for a, b in GRADE_NIR:
        v = np.log(np.clip(fruit[f"r_{a}"].to_numpy(float), 1e-3, None) / np.clip(fruit[f"r_{b}"].to_numpy(float), 1e-3, None))
        key = f"{a}/{b}"
        coef = curves[key] if curves else np.polyfit(logd[ok], v[ok], 2).tolist()
        new_curves[key] = coef
        cols.append(v - np.polyval(coef, logd))
    for a, b in GRADE_COLOR:
        cols.append(cref[:, ci[a]] - cref[:, ci[b]])
    cols.append(fruit["diameter_mm"].to_numpy(float))
    return fruit, np.column_stack(cols), new_curves, prob


def _grade_forest(seed=0):
    from sklearn.ensemble import RandomForestClassifier
    return RandomForestClassifier(400, min_samples_leaf=5, max_features=0.5, random_state=seed, n_jobs=-1)


def _grade_fit(X, y, cuts=GRADE_CUTS):
    """경계마다 「당도 ≥ 경계」 분류기 하나씩(누적 분류). 순서가 있는 범위라 한 번에 3분류보다 끝↔끝 실수가 적다."""
    return [_grade_forest().fit(X, y >= c) for c in cuts]


def _grade_proba(forests, X):
    """범위별 확률(행마다 합 1). 위 경계 확률이 아래 경계보다 크지 않게 맞춘다."""
    ps = np.column_stack([f.predict_proba(X)[:, list(f.classes_).index(True)] if True in f.classes_ else np.zeros(len(X))
                          for f in forests])
    for j in range(1, ps.shape[1]):
        ps[:, j] = np.minimum(ps[:, j], ps[:, j - 1])
    return np.column_stack([1 - ps[:, 0]] + [ps[:, j] - ps[:, j + 1] for j in range(ps.shape[1] - 1)] + [ps[:, -1]])


def _grade_scores(true_bin, pred_bin, n=len(GRADE_NAMES)):
    return {
        "accuracy": float(np.mean(pred_bin == true_bin)),
        "guess": float(np.bincount(true_bin, minlength=n).max() / len(true_bin)),
        "recall": [float(np.mean(pred_bin[true_bin == k] == k)) if np.any(true_bin == k) else float("nan") for k in range(n)],
        "opposite": float(np.mean(np.abs(pred_bin - true_bin) >= n - 1)),  # 덜 익음 ↔ 완숙
        "confusion": pd.crosstab(pd.Series(true_bin), pd.Series(pred_bin)).reindex(
            index=range(n), columns=range(n), fill_value=0).to_numpy().tolist(),
    }


def _per_fruit(P, ids):
    """같은 귤을 여러 번 쟀으면 확률을 평균(세 번 재면 학습 안 교차검증 정확도 51 → 55%)."""
    g = pd.DataFrame(P).groupby(ids, sort=False).mean()
    return g.to_numpy(), g.index.to_numpy()


def train_grade(df, mode="noncontact", k=5, val_ids=None):
    """수확 판정 모델(3범위). 학습은 실내등만, 과일 단위 교차검증. val_ids가 있으면 그 과일은 학습에 넣지 않고 따로 평가."""
    from sklearn.model_selection import GroupKFold
    if "light" in df:
        df = df[(df["kind"] == "white") | (df["light"] == INDOOR)]
    df = df[df["mode"] == mode]
    fr = df["kind"] == "fruit"
    df = df[~fr | df["brix"].notna()]
    ids_all = df.loc[df["kind"] == "fruit", "fruit_id"].astype(str).str.strip()
    is_val = ids_all.isin(val_ids) if val_ids is not None else pd.Series(False, index=ids_all.index)
    tr_df = df.drop(index=is_val[is_val].index)
    fruit, X, curves, prob = grade_features(tr_df)
    skipped = [{"fruit_id": str(f), "problem": p} for f, p in zip(fruit["fruit_id"], prob) if p]
    ok = (prob == "").to_numpy()
    fruit, X = fruit[ok], X[ok]
    y = fruit["brix"].to_numpy(float)
    ids = fruit["fruit_id"].astype(str).str.strip().to_numpy()
    if len(np.unique(ids)) < 10:
        raise ValueError(f"당도가 있는 과일이 {len(np.unique(ids))}개뿐입니다(최소 10개)")
    true_bin = np.digitize(y, GRADE_CUTS)
    P = np.empty((len(y), len(GRADE_NAMES)))
    for a, b in _folds(ids, k).split(X, y, ids):
        P[b] = _grade_proba(_grade_fit(X[a], y[a]), X[b])
    Pf, fid = _per_fruit(P, ids)
    tf = pd.Series(true_bin).groupby(ids, sort=False).first().loc[fid].to_numpy()
    forests = _grade_fit(X, y)
    ranges = {col: [float(fruit[col].min()), float(fruit[col].max())] for col in EXTRA}
    report = {
        "fruits": int(len(np.unique(ids))), "rows": int(len(y)),
        "cv_one": _grade_scores(true_bin, P.argmax(1)),
        "cv_fruit_avg": _grade_scores(tf, Pf.argmax(1)),
        "skipped": skipped,
    }
    model = {"kind": "grade", "mode": mode, "cuts": GRADE_CUTS, "names": GRADE_NAMES, "nir": GRADE_NIR,
             "color": GRADE_COLOR, "curves": curves, "forests": forests, "ranges": ranges, "report": report}
    if val_ids is not None and is_val.any():
        vdf = df.drop(index=is_val[~is_val].index)
        vf, Xv, _, vp = grade_features(vdf, curves)
        vok = (vp == "").to_numpy()
        vf, Xv = vf[vok], Xv[vok]
        yv = vf["brix"].to_numpy(float)
        vb = np.digitize(yv, GRADE_CUTS)
        Pv = _grade_proba(forests, Xv)
        vids = vf["fruit_id"].astype(str).str.strip().to_numpy()
        Pvf, vfid = _per_fruit(Pv, vids)
        vbf = pd.Series(vb).groupby(vids, sort=False).first().loc[vfid].to_numpy()
        report["val_one"] = _grade_scores(vb, Pv.argmax(1))
        report["val_fruit_avg"] = _grade_scores(vbf, Pvf.argmax(1))
        report["val_fruits"] = int(len(vfid))
    return model


def predict_grade(model, df):
    """측정마다 범위 확률과 판정. 쓸 수 없는 측정(신호 0 이하, 암실, 학습 범위 밖)은 판정 대신 이유를 적는다.
    반환: (측정별 DataFrame, 과일별 DataFrame — 같은 귤 여러 번 잰 확률 평균)."""
    if "light" in df:  # 측정 프로그램 파일: 판정은 조명 아래 측정만(암실은 색이 없음)
        df = df[(df["kind"] == "white") | (df["light"] != "암실")]
    df = df[df["mode"] == model["mode"]]
    fruit, X, _, prob = grade_features(df, model["curves"])
    extra = problems(fruit, _grade_channels(), model.get("ranges"))
    # extra(신호·범위)는 「, 」로 이어진 짧은 이유들. 이미 prob에 있는 것(신호 0 이하)은 다시 적지 않는다
    prob = pd.Series([", ".join([p for p in [a] + [q for q in b.split(", ") if q and q not in a] if p])
                      for a, b in zip(prob, extra)], index=fruit.index, dtype=object)
    ok = (prob == "").to_numpy()
    P = np.full((len(fruit), len(model["names"])), np.nan)
    if ok.any():
        P[ok] = _grade_proba(model["forests"], X[ok])
    out = fruit[["fruit_id", "distance_mm", "diameter_mm"]].copy()
    if "brix" in fruit:
        out["brix"] = fruit["brix"]
    for j, n in enumerate(model["names"]):
        out[f"p_{n}"] = P[:, j]
    out["grade"] = [model["names"][int(np.argmax(p))] if o else "" for p, o in zip(P, ok)]
    out["problem"] = prob.to_numpy()
    good = out[ok]
    per = good.groupby(good["fruit_id"].astype(str), sort=False)[[f"p_{n}" for n in model["names"]]].mean()
    per["measurements"] = good.groupby(good["fruit_id"].astype(str), sort=False).size()
    per["grade"] = [model["names"][int(np.argmax(r))] for r in per[[f"p_{n}" for n in model["names"]]].to_numpy()]
    return out, per.reset_index().rename(columns={"index": "fruit_id"})


def _print_grade(model):
    r = model["report"]
    names = model["names"]
    print(f"수확 판정 3범위: {names[0]} < {model['cuts'][0]} ≤ {names[1]} < {model['cuts'][1]} ≤ {names[2]} (°Brix)")
    print(f"학습 과일 {r['fruits']}개(측정 {r['rows']}번)")

    def line(title, s):
        rec = ", ".join(f"{n} {x:.0%}" for n, x in zip(names, s["recall"]))
        print(f"  {title}: 맞힘 {s['accuracy']:.0%} (찍기 {s['guess']:.0%}), 범위별 {rec}, 덜 익음↔완숙 반대 {s['opposite']:.1%}")
    line("교차검증·한 번 측정", r["cv_one"])
    line("교차검증·귤마다 여러 번 평균", r["cv_fruit_avg"])
    if "val_one" in r:
        line(f"검증 {r['val_fruits']}개·한 번 측정", r["val_one"])
        line(f"검증 {r['val_fruits']}개·여러 번 평균", r["val_fruit_avg"])
    if r["skipped"]:
        print(f"뺀 측정 {len(r['skipped'])}번")


# ---------- 명령줄 ----------

KO_COLUMNS = {"구분": "kind", "과일번호": "fruit_id", "환경": "light", "반복(암실)": "rep", "지름(mm)": "diameter_mm",
              "측정일": "session", "경고": "warn", "측정시각": "time", "810원값": "raw810"}
INDOOR = "실내등"


def from_korean(df):
    """측정 프로그램(collect.py)의 한글 열 파일을 모델 안에서 쓰는 이름으로 바꾼다."""
    df = df.rename(columns=KO_COLUMNS)
    if "kind" not in df:  # 새 형식: 측정 파일에는 과일만(기준판은 따로)
        df["kind"] = "과일"
    df["kind"] = df["kind"].map({"과일": "fruit", "기준판": "white"}).fillna(df["kind"])
    df["distance_mm"] = pd.to_numeric(df.pop("거리(cm)"), errors="coerce") * 10
    df = df.rename(columns={f"OFF_{c}": f"off_{c}" for c in CHANNELS} | {f"ON_{c}": f"on_{c}" for c in CHANNELS})
    if "mode" not in df:
        df["mode"] = "noncontact"
    return df


def load(path, brix_path=None):
    """측정 CSV를 읽는다(영문 열 또는 측정 프로그램의 한글 열).
    brix_path(「과일번호,당도」 또는 「fruit_id,brix」 표)가 있으면 과일 번호로 Brix를 채운다."""
    df = pd.read_csv(path, encoding="utf-8-sig",
                     dtype={"fruit_id": str, "과일번호": str, "session": str, "측정일": str, "기준번호": str})
    if "과일번호" in df:
        df = from_korean(df)
        if "기준번호" in df:  # 새 형식: 기준판은 「측정_기준판.csv」, 각 측정 줄의 기준번호로 연결
            base, ext = os.path.splitext(path)
            rp = f"{base}_기준판{ext or '.csv'}"
            if not os.path.exists(rp):
                raise ValueError(f"기준판 파일이 없습니다: {rp}")
            ref = from_korean(pd.read_csv(rp, encoding="utf-8-sig", dtype={"기준번호": str, "측정일": str}))
            ref["kind"] = "white"
            df["session"] = df["기준번호"]
            ref["session"] = ref["기준번호"]
            df = pd.concat([df, ref], ignore_index=True)
    for col in ["kind", "session", "mode", "fruit_id"]:
        if col not in df:
            raise ValueError(f"열이 없습니다: {col}")
    for col in EXTRA + ["brix"]:
        if col not in df:
            df[col] = np.nan
    if "rep" not in df:
        df["rep"] = 1
    contact = (df["mode"] == "contact") & df["distance_mm"].isna()
    df.loc[contact, "distance_mm"] = 0.0  # 접촉은 거리 0
    df["session"] = df["session"].astype(str)
    if brix_path:
        b = pd.read_csv(brix_path, encoding="utf-8-sig", dtype={"fruit_id": str, "과일번호": str})
        b = b.rename(columns={"과일번호": "fruit_id", "당도": "brix", "당도_디지털": "brix", "Brix": "brix"})
        for col in ["fruit_id", "brix"]:
            if col not in b:
                raise ValueError(f"Brix 표에 열이 없습니다: {col}")
        # 실측 당도만 쓴다. 구입처·단거/안단거 같은 라벨은 현장에서 미리 알 수 없으므로 읽지 않는다.
        b = b[["fruit_id", "brix"]]
        b["fruit_id"] = b["fruit_id"].str.strip()
        dup = b.loc[b["fruit_id"].duplicated(), "fruit_id"].tolist()
        if dup:
            raise ValueError(f"Brix 표에 같은 과일 번호가 여러 번 있습니다: {dup}")
        fr = df["kind"] == "fruit"
        ids = df.loc[fr, "fruit_id"].str.strip()
        got = ids.map(dict(zip(b["fruit_id"], b["brix"].astype(float))))
        df.loc[fr, "brix"] = got.where(got.notna(), df.loc[fr, "brix"])
        missing = sorted(set(b["fruit_id"]) - set(ids))
        if missing:
            print(f"주의: Brix 표에만 있고 측정이 없는 과일 {missing}", file=sys.stderr)
    return df


def _print_train(model):
    r = model["report"]
    print(f"방식 {model['mode']}, 채널 {len(model['channels'])}개, 과일 {r['fruits']}개(측정 {r['rows']}번), "
          f"Brix {r['brix_range'][0]:.1f}–{r['brix_range'][1]:.1f}")
    cv = r["cv"]
    print(f"교차검증(과일 단위, 성분 수도 안쪽에서 고름), 한 번 잰 값 기준: 오차 RMSE {cv['rmse']:.2f} °Brix, "
          f"치우침 {cv['bias']:+.2f}, R² {cv['r2']:.2f}")
    for g, x in r["cv_by_distance"].items():
        print(f"  거리 {g}: RMSE {x['rmse']:.2f}, 치우침 {x['bias']:+.2f}")
    print(f"최종 모델 성분 수 {r['components']} (겹별 선택 {r['cv_components']})")
    rg = model["ranges"]
    print(f"학습 범위: 거리 {rg['distance_mm'][0]:g}–{rg['distance_mm'][1]:g}mm, "
          f"지름 {rg['diameter_mm'][0]:g}–{rg['diameter_mm'][1]:g}mm (밖이면 예측하지 않음)")
    if r["skipped"]:
        print(f"뺀 측정 {len(r['skipped'])}번:")
        for x in r["skipped"]:
            print(f"  과일 {x['fruit_id']} 반복 {x['rep']}: {x['problem']}")
    if "val" in r:
        v = r["val"]
        print(f"검증(학습에 안 넣은 과일 {v['fruits']}개, 측정 {v['rows']}번): RMSE {v['rmse']:.2f} °Brix, "
              f"치우침 {v['bias']:+.2f}, R² {v['r2']:.2f} / 학습 평균으로 전부 찍으면 RMSE {v['guess_mean_rmse']:.2f}")
        for g, x in v["by_distance"].items():
            print(f"  거리 {g}: RMSE {x['rmse']:.2f}, 치우침 {x['bias']:+.2f}")
    if r["fruits"] < 30:
        print("주의: 과일이 30개 미만이라 이 오차는 믿기 어렵습니다. 신호 비교(compare)를 보세요.")


def _print_compare(res, channels):
    for mode, m in res.items():
        print(f"\n[{mode}] 과일 {m['fruits']}개, 측정 {m['rows']}회"
              + (f" (쓸 수 없어 뺀 측정 {m['skipped']}회)" if m["skipped"] else ""))
        print(" 파장   신호      주변광  거리기울기  반복흔들림  과일구분  Brix상관")
        for c in channels:
            x = m["channels"][c]
            print(f" {c:>4} {x['signal']:>9.1f} {x['ambient']:>8.1%} {x['distance_slope']:>9.2f} "
                  f"{x['repeat_pct']:>9.2f}% {x['separation']:>8.2f} {x['brix_r']:>8.2f}")
        nir = [m["channels"][c] for c in NIR if c in m["channels"]]
        if nir:
            print(f" 근적외선 평균: 신호 {np.mean([x['signal'] for x in nir]):.1f}, "
                  f"주변광 {np.mean([x['ambient'] for x in nir]):.1%}, "
                  f"반복흔들림 {np.nanmean([x['repeat_pct'] for x in nir]):.2f}%, "
                  f"과일구분 {np.nanmean([x['separation'] for x in nir]):.2f}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("csv")
    t.add_argument("--brix", help="Brix 표(fruit_id,brix). 측정 CSV에 Brix가 없을 때")
    t.add_argument("--mode", default="noncontact")
    t.add_argument("--out", default="model.json")
    t.add_argument("--split", action="store_true",
                   help="암실 여부로 두 줄, 실측 당도순 5개마다 1개를 검증으로 빼고 학습(검증 오차를 따로 보고)")
    pr = sub.add_parser("predict")
    pr.add_argument("model")
    pr.add_argument("csv")
    gt = sub.add_parser("grade-train", help="수확 판정(당도 3범위) 모델 학습")
    gt.add_argument("csv")
    gt.add_argument("--brix")
    gt.add_argument("--mode", default="noncontact")
    gt.add_argument("--split", action="store_true", help="검증 과일을 빼고 학습해 따로 평가")
    gt.add_argument("--out", default="grade.pkl")
    gp = sub.add_parser("grade", help="수확 판정")
    gp.add_argument("model")
    gp.add_argument("csv")
    c = sub.add_parser("compare")
    c.add_argument("csv")
    c.add_argument("--brix", help="Brix 표(fruit_id,brix)")
    a = p.parse_args(argv)

    if a.cmd == "train":
        data = load(a.csv, a.brix)
        model, _, _, _ = train(data, a.mode, val_ids=split_fruits(data) if a.split else None)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(model, f, ensure_ascii=False, indent=1)
        _print_train(model)
        print(f"저장: {a.out}")
    elif a.cmd == "grade-train":
        import pickle
        data = load(a.csv, a.brix)
        model = train_grade(data, a.mode, val_ids=split_fruits(data) if a.split else None)
        with open(a.out, "wb") as f:
            pickle.dump(model, f)
        _print_grade(model)
        print(f"저장: {a.out}")
    elif a.cmd == "grade":
        import pickle
        with open(a.model, "rb") as f:  # 직접 만든 모델 파일만 연다(pickle)
            model = pickle.load(f)
        _, per = predict_grade(model, load(a.csv))
        per.to_csv(sys.stdout, index=False, float_format="%.2f")
    elif a.cmd == "predict":
        with open(a.model, encoding="utf-8") as f:
            model = json.load(f)
        out = predict(model, load(a.csv))
        out[["fruit_id", "rep", "brix_pred", "brix", "problem"]].to_csv(sys.stdout, index=False, float_format="%.2f")
    else:
        _print_compare(compare(load(a.csv, a.brix)), NIR)


if __name__ == "__main__":
    main()
