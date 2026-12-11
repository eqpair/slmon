#!/usr/bin/env python3
"""
research.py — 정의를 고치기 전에 여러 안을 비교 (앞 기간에서 고르고 뒤 기간에서 확인)

앞 기간(기본 2025-04 ~ 2025-12)에서 좋아 보이는 안이 뒤 기간(2026-01 ~)에서도 유지되는지 봅니다.
한쪽에서만 좋은 안은 우연일 가능성이 큽니다.

보는 값 (목록에 든 날 기준):
  hit    이후 20거래일 안 스퀴즈 발생률 (lift = 채점 대상 평균 대비 배수)
  r5/r20 이후 5·20거래일 수익률 평균
  max20  이후 20거래일 안 최고가까지 상승 폭 평균,  p20 = 그 상승 폭이 20% 이상인 비율

사용법: python research.py [--split 2026-01-01]
"""
import argparse

import numpy as np
import pandas as pd

import settings as S

T = S.T
STRONG = ["F1_si", "F2_dtc", "F4_loss", "F5_otm", "F9_lend"]
ALL = ["F1_si", "F2_dtc", "F3_balchg", "F4_loss", "F5_otm", "F6_otmmax", "F7_benear",
       "F8_illiq", "F9_lend", "F10_lendvol"]


def fuel_from(d, items, flip=()):
    x = d[items].copy()
    for c in flip:
        if c in x:
            x[c] = 100 - x[c]
    raw = x.mean(axis=1, skipna=True)
    return raw.groupby(d["date"]).rank(pct=True) * 100


def stats(x, base):
    if len(x) == 0:
        return "n=0"
    hit = x["event_fwd"].mean()
    return (f"n={len(x):>6,} 종목 {x['ticker'].nunique():>4}  hit {hit * 100:5.1f}% lift {hit / base:4.2f}  "
            f"r5 {x['fwd_ret5'].mean() * 100:+5.1f}% r20 {x['fwd_ret20'].mean() * 100:+5.1f}%  "
            f"max20 {x['fwd_max20'].mean() * 100:5.1f}% p20 {(x['fwd_max20'] >= 0.2).mean() * 100:4.1f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2025-04-01")
    ap.add_argument("--split", default="2026-01-01")
    a = ap.parse_args()
    pn = pd.read_parquet(S.DERIVED / "panel.parquet")
    last = sorted(pn["date"].unique())[-T["eval_horizon"] - 1]
    d = pn[(pn["date"] >= a.since) & (pn["date"] <= last) & pn["scored"]].copy()
    if "fwd_max20" not in d:
        raise SystemExit("panel에 fwd_max20 없음 — metrics.py를 먼저 다시 실행")

    variants = {
        "현재 (10항목)": d["fuel"],
        "강한 5항목": fuel_from(d, STRONG),
        "10항목, 반대 4개 뒤집음": fuel_from(d, ALL, flip=("F3_balchg", "F7_benear", "F8_illiq", "F10_lendvol")),
        "강한 5항목 + 대차변동성 낮음": fuel_from(d, STRONG + ["F10_lendvol"], flip=("F10_lendvol",)),
    }
    up = d["ret5"] > 0.03
    vol_up = d["vol_ratio"] >= 1.3
    loss = d["loss_rate"] > 0
    blow = d["s1"]

    for name, part in (("앞 기간", d["date"] < a.split), ("뒤 기간", d["date"] >= a.split)):
        x = d[part]
        base = x["event_fwd"].mean()
        print(f"\n===== {name} ({x['date'].min().date()} ~ {x['date'].max().date()}) 기준 발생률 {base * 100:.1f}%")
        print(f"{'채점 대상 전체':34s} {stats(x, base)}")
        print(f"{'진행 중 (현재 정의)':34s} {stats(x[x['live']], base)}")
        for vn, f in variants.items():
            f = f[part]
            print(f"\n-- 연료: {vn}")
            print(f"  {'상위 10%':32s} {stats(x[f >= 90], base)}")
            print(f"  {'감시 (상위 20% + 숏 손실)':32s} {stats(x[(f >= 80) & loss[part]], base)}")
            ign = (f >= 70) & loss[part] & up[part] & vol_up[part] & ~blow[part]
            print(f"  {'점화 (상위 30%+손실+상승+거래량, 급등 전)':28s} {stats(x[ign], base)}")
            ign2 = ign & (x["n_cover"] >= 1)
            print(f"  {'점화 + 커버 신호 1개 이상':30s} {stats(x[ign2], base)}")

    # 커버 성격별 이후 상승 폭
    print("\n===== 커버 성격별 (전체 기간)")
    base = d["event_fwd"].mean()
    for k in ("loss", "info", "profit", "other"):
        print(f"{k:8s} {stats(d[d['cover_type'] == k], base)}")
    # 시가총액 구간별
    print("\n===== 시총 구간별 진행 중 (전체 기간)")
    q = pd.cut(d["cap"], [0, 3e11, 1e12, 5e12, np.inf], labels=["<3천억", "3천억~1조", "1~5조", "5조+"])
    for k in q.cat.categories:
        x = d[(q == k)]
        print(f"{k:10s} 전체 {stats(x, base)}")
        print(f"{'':10s} 진행 {stats(x[x['live']], base)}")


if __name__ == "__main__":
    main()
