"""과일 몇 개가 필요한지 가짜 데이터로 감 잡기.

python -X utf8 model/sample_size.py [--seeds 5]

과일 수마다 여러 번(시드) 학습하고, 학습에 없던 과일 500개를 한 번씩(5·8·11cm) 재서 실제 오차를 본다.
- 실제 오차: 처음 보는 과일에서의 RMSE(가짜라 정답을 알아서 잴 수 있음)
- 교차검증 오차: 실제 데이터에서 우리가 볼 수 있는 값. 실제 오차와 얼마나 맞는지도 본다
- 잡음 가정 두 가지: 기본, 나쁨(센서 흔들림·껍질 차이 2배)
"""
import argparse
import contextlib
import copy
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import brix  # noqa: E402
import sample_data as sd  # noqa: E402

SIZES = [20, 30, 50, 75, 100, 150, 200, 300, 400]
CONDITIONS = {"기본": (1.0, 0.02), "나쁨": (2.0, 0.04)}  # (센서 흔들림 배수, 껍질 차이)


@contextlib.contextmanager
def noise(scale):
    orig = copy.deepcopy(sd.MODES)
    sd.MODES["noncontact"]["noise_pct"] *= scale
    sd.MODES["noncontact"]["dark_noise"] *= scale
    try:
        yield
    finally:
        sd.MODES.clear()
        sd.MODES.update(orig)


def make(n, seed, skin):
    return sd.make(n, seed=seed, skin_sd=skin, modes=("noncontact",), distances=sd.PLAN_DISTANCES)[0]


def true_rmse(model, test):
    out = brix.predict(model, test)
    return float(np.sqrt(np.mean((out["brix_pred"] - out["brix"]) ** 2)))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seeds", type=int, default=5)
    a = p.parse_args()
    for name, (scale, skin) in CONDITIONS.items():
        with noise(scale):
            test = make(500, 10_000, skin)
            floor = true_rmse(brix.train(make(3000, 20_000, skin), "noncontact")[0], test)
            print(f"\n[잡음 {name}] 과일을 아주 많이(3000개) 재도 남는 오차: {floor:.2f} °Brix")
            print(" 과일수  실제오차(평균, 최소–최대)  한계 대비   교차검증 오차(평균, 실제와 차이 최대)")
            for n in SIZES:
                real, cv = [], []
                for s in range(a.seeds):
                    model = brix.train(make(n, 1000 * n + s, skin), "noncontact")[0]
                    real.append(true_rmse(model, test))
                    cv.append(model["report"]["cv"]["rmse"])
                real, cv = np.array(real), np.array(cv)
                print(f" {n:>5}   {real.mean():.2f} ({real.min():.2f}–{real.max():.2f})"
                      f"          +{(real.mean() / floor - 1) * 100:>3.0f}%"
                      f"       {cv.mean():.2f} (±{np.abs(cv - real).max():.2f})", flush=True)


if __name__ == "__main__":
    main()
