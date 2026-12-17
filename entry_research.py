#!/usr/bin/env python3
"""
entry_research.py — 목록 안에서 '롱 진입하기 좋은 종목'만 남기는 조건 찾기

목표가 스퀴즈 확률(lift)이 아니라 롱 수익이므로, 이 스크립트는 수익 기준으로 봅니다.
  ex5 / ex20   이후 5·20거래일 수익률 − 같은 날 semon 600 평균 (시장 대비 초과수익)
  win20        ex20 > 0 인 비율
  max20/min20  이후 20거래일 안 최고가·최저가까지 (진입 후 얻을 여유와 견딜 깊이)
  days         그 조건에 종목이 있었던 날 수 (적으면 우연)
종가에 산다고 가정합니다(실제로는 다음 날 시가라 조금 불리함). 수수료·세금은 빼지 않았습니다.

과정: 바탕 목록(감시·점화·손실 한도·연료 80+·채점 전체) × 조건 0~2개 조합을 모두 만들고,
앞 기간(기본 ~2025-12)에서 ex20 평균이 높은 순으로 고른 뒤 뒤 기간(2026~)에서 유지되는지 봅니다.

사용법: python entry_research.py [--split 2026-01-01] [--top 20] [--min-days 30]
"""
import argparse
import itertools

import numpy as np
import pandas as pd

import settings as S
import trade

T = S.T


def load():
    pn = pd.read_parquet(S.DERIVED / "panel.parquet")
    H = T["eval_horizon"]
    last = sorted(pn["date"].unique())[-H - 1]
    pn = pn[pn["date"] <= last].copy()
    u = pn[pn["in600"]]
    m5 = u.groupby("date")["fwd_ret5"].mean()
    m20 = u.groupby("date")["fwd_ret20"].mean()
    pn["ex5"] = pn["fwd_ret5"] - pn["date"].map(m5)
    pn["ex20"] = pn["fwd_ret20"] - pn["date"].map(m20)
    mp = S.DERIVED / "market.parquet"
    if mp.exists():
        mk = pd.read_parquet(mp).set_index("date")
        for c in ("on", "m5", "m3"):
            if c in mk:
                pn["mk_" + c] = pn["date"].map(mk[c]).fillna(False).astype(bool)
    return pn[pn["scored"]].copy()


BASES = {
    "감시": lambda d: d["watch"],
    "점화": lambda d: d["ignition"],
    "손실한도": lambda d: d["pain"],
    "연료80+": lambda d: d["fuel"] >= 80,
    "연료70+": lambda d: d["fuel"] >= 70,
    "채점전체": lambda d: pd.Series(True, index=d.index),
}

ATOMS = {
    "숏손실>0": lambda d: d["loss_rate"] > 0,
    "숏손실0~15%": lambda d: d["loss_rate"].between(0, 0.15),
    "숏손실15%+": lambda d: d["loss_rate"] >= 0.15,
    "손실숏70%+": lambda d: d["otm"] >= 0.7,
    "5일0~10%": lambda d: d["ret5"].between(0, 0.10),
    "5일<0": lambda d: d["ret5"] < 0,
    "20일<20%": lambda d: d["ret20"] < 0.20,
    "20일<0": lambda d: d["ret20"] < 0,
    "거래량1.3x+": lambda d: d["vol_ratio"] >= 1.3,
    "커버신호1+": lambda d: d["n_cover"] >= 1,
    "손실커버": lambda d: d["cover_type"] == "loss",
    "이익커버아님": lambda d: d["cover_type"] != "profit",
    "잔고5일감소": lambda d: d["bal_chg5"] < 0,
    "잔고5일-5%": lambda d: d["bal_chg5"] <= -0.05,
    "상환급증2x": lambda d: d["repay_surge"] >= 2,
    "외인기관순매수": lambda d: d["flow5"] > 0,
    "촉매있음": lambda d: d["catalyst"] > 0,
    "실적촉매": lambda d: d["cat_earn"].astype(bool),
    "목표가상향": lambda d: d["cat_target"].astype(bool),
    "소형주아님": lambda d: ~d["small_cap"].astype(bool),
    "시총1조+": lambda d: d["cap"] >= 1e12,
    "차익헤지아님": lambda d: ~d["arb_flag"].astype(bool),
    "DTC3+": lambda d: d["dtc"] >= 3,
    "숏쏠림상위50": lambda d: d["crowded"].astype(bool),
    "semon600": lambda d: d["in600"].astype(bool),
    "시장ON": lambda d: d.get("mk_on", pd.Series(False, index=d.index)),
    "동반커버링M5": lambda d: d.get("mk_m5", pd.Series(False, index=d.index)),
}


def stat(x):
    if len(x) == 0:
        return None
    return {"n": len(x), "days": x["date"].nunique(), "stocks": x["ticker"].nunique(),
            "ex5": x["ex5"].mean(), "ex20": x["ex20"].mean(), "med20": x["ex20"].median(),
            "win20": (x["ex20"] > 0).mean(), "r20": x["fwd_ret20"].mean(),
            "max20": x["fwd_max20"].mean() if "fwd_max20" in x else np.nan,
            "min20": x["fwd_min20"].mean() if "fwd_min20" in x else np.nan,
            "hit": x["event_fwd"].mean()}


def fmt(s):
    if s is None:
        return "n=0"
    p = lambda v: "   —" if v is None or not np.isfinite(v) else f"{v * 100:+5.1f}%"
    return (f"n={s['n']:>6,} 일={s['days']:>3} 종목={s['stocks']:>4} | 초과5일 {p(s['ex5'])} 초과20일 {p(s['ex20'])} "
            f"(중앙 {p(s['med20'])}) 승률 {s['win20'] * 100:4.0f}% | 20일 {p(s['r20'])} 최고 {p(s['max20'])} 최저 {p(s['min20'])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="2026-01-01")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--min-days", type=int, default=30)
    ap.add_argument("--exits", action="store_true", help="Long Setup에 목표·손절·보유일 규칙을 바꿔 가며 매매 시뮬레이션")
    ap.add_argument("--caps", action="store_true", help="Long Setup을 시총 기준별로 잘라 매매 규칙 비교")
    a = ap.parse_args()
    if a.caps:
        return caps(a.split)
    if a.exits:
        return exits(a.split)
    d = load()
    tr, te = d[d["date"] < a.split], d[d["date"] >= a.split]
    print(f"앞 기간 {tr['date'].min().date()}~{tr['date'].max().date()} · 뒤 기간 {te['date'].min().date()}~{te['date'].max().date()}")
    print("\n== 바탕 목록 (조건 없이)")
    for b, f in BASES.items():
        print(f"{b:8s} 앞 {fmt(stat(tr[f(tr)]))}\n{'':8s} 뒤 {fmt(stat(te[f(te)]))}")

    atom_tr = {k: f(tr).fillna(False).astype(bool).values for k, f in ATOMS.items()}
    atom_te = {k: f(te).fillna(False).astype(bool).values for k, f in ATOMS.items()}
    rows = []
    for b, f in BASES.items():
        btr, bte = f(tr).fillna(False).astype(bool).values, f(te).fillna(False).astype(bool).values
        for k in range(0, 3):
            for combo in itertools.combinations(ATOMS, k):
                mtr, mte = btr.copy(), bte.copy()
                for c in combo:
                    mtr &= atom_tr[c]
                    mte &= atom_te[c]
                x = tr[mtr]
                if x["date"].nunique() < a.min_days:
                    continue
                rows.append((b, combo, stat(x), mte))
    rows.sort(key=lambda r: -r[2]["ex20"])
    print(f"\n== 앞 기간 초과20일 상위 {a.top} (앞 기간 {a.min_days}일 이상 등장한 조합만) → 뒤 기간 확인")
    for b, combo, s, mte in rows[:a.top]:
        print(f"\n[{b}] {' + '.join(combo) or '(조건 없음)'}\n   앞 {fmt(s)}\n   뒤 {fmt(stat(te[mte]))}")
    # 양쪽 다 좋은 조합: 앞·뒤 모두 초과20일 > 0, 뒤 기간도 20일 이상 등장, 앞+뒤 최소값 순
    both = []
    for b, combo, s, mte in rows:
        t = stat(te[mte])
        if t and t["days"] >= max(10, a.min_days // 2) and s["ex20"] > 0 and t["ex20"] > 0:
            both.append((min(s["ex20"], t["ex20"]), b, combo, s, t))
    both.sort(key=lambda r: -r[0])
    print(f"\n== 앞·뒤 기간 모두 시장보다 나았던 조합 (두 기간 중 낮은 쪽 초과20일 순) 상위 {a.top}")
    for _, b, combo, s, t in both[:a.top]:
        print(f"\n[{b}] {' + '.join(combo) or '(조건 없음)'}\n   앞 {fmt(s)}\n   뒤 {fmt(t)}")


def caps(split):
    """시총 기준별 Long Setup (+ 점화 + 잔고 감소를 semon 600 밖까지 넓힌 안) 매매 결과."""
    pn = pd.read_parquet(S.DERIVED / "panel.parquet")
    wide = trade._wide(pn)
    p = lambda v: f"{v * 100:+5.1f}%"
    f = lambda x: (f"{x['trades']:>5,} {x['stocks']:>4} {p(x['ret'])} {p(x['ex']):>7} {x['win'] * 100:3.0f}% {x['days']:4.1f}"
                   if x["trades"] else f"{0:>5} {'':>4} {'—':>6} {'—':>7} {'—':>4} {'—':>4}")
    ign_dec = pn["ignition"] & pn["scored"] & (pn["bal_chg5"] < 0)
    print(f"목표 없음 · 최대 20일 | 앞 ~{split} | 뒤 {split}~   (매매 종목 평균 시장대비 승률 일수)")
    for base, bm in (("600 안", ign_dec & pn["in600"]), ("전체", ign_dec)):
        for cap in (0, 3e11, 5e11, 1e12, 2e12, 5e12):
            m = bm & (pn["cap"] >= cap)
            for sl in (-0.07, -0.10, None):
                tr = trade.simulate(pn, m, None, sl, 20, wide)
                a_, b_ = trade.summary(tr[tr["date"] < split]), trade.summary(tr[tr["date"] >= split])
                capl = "전부" if cap == 0 else (f"{cap / 1e12:g}조+" if cap >= 1e12 else f"{cap / 1e8:,.0f}억+")
                print(f"{base:5s} 시총 {capl:>7} 손절 {'-' if sl is None else f'{sl:.0%}':>5} | {f(a_)} | {f(b_)}")


def exits(split):
    pn = pd.read_parquet(S.DERIVED / "panel.parquet")
    wide = trade._wide(pn)
    sets = {"롱 진입 후보": pn["long_setup"] & pn["scored"], "점화": pn["ignition"] & pn["scored"]}
    p = lambda v: f"{v * 100:+5.1f}%"
    for name, m in sets.items():
        print(f"\n== {name}: 종가 매수 → 목표/손절/최대 보유일 (앞 ~{split} | 뒤 {split}~)")
        print(f"{'목표':>5} {'손절':>5} {'보유':>3} | {'앞: 매매':>8} {'평균':>6} {'시장대비':>7} {'승률':>4} {'일수':>4} | "
              f"{'뒤: 매매':>8} {'평균':>6} {'시장대비':>7} {'승률':>4} {'일수':>4} 목표도달 손절")
        for tp in (0.10, 0.15, 0.20, 0.30, None):
            for sl in (-0.07, -0.10, -0.15, None):
                for hold in (10, 20):
                    tr = trade.simulate(pn, m, tp, sl, hold, wide)
                    a_, b_ = trade.summary(tr[tr["date"] < split]), trade.summary(tr[tr["date"] >= split])
                    if not a_["trades"] or not b_["trades"]:
                        continue
                    f = lambda x: f"{x['trades']:>8,} {p(x['ret'])} {p(x['ex']):>7} {x['win'] * 100:3.0f}% {x['days']:4.1f}"
                    print(f"{'-' if tp is None else f'{tp:.0%}':>5} {'-' if sl is None else f'{sl:.0%}':>5} {hold:>3} | {f(a_)} | {f(b_)} "
                          f"{b_['tp_share'] * 100:4.0f}% {b_['sl_share'] * 100:4.0f}%")


if __name__ == "__main__":
    main()
