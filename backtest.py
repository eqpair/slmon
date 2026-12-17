#!/usr/bin/env python3
"""
backtest.py — "실제로 추출이 되는가" 검증

정답지(스퀴즈 발생 라벨, metrics.py):
  3일 수익률 ≥ 직전 60일 변동성의 3σ, 그리고 이후 5일 중 4일 이상 대차 상환 우위 또는 공매도 잔고 감소.
보는 것:
  1. 감시 후보·진행 중이 된 뒤 20거래일 안의 발생률 vs 채점 대상 전체 평균 (lift)
  2. 연료 점수 10분위별 발생률과 20일 수익률
  3. 연료 항목별 예측력 (상위 10% vs 하위 10% 발생률) → 예측력 없는 항목은 빼는 근거
  4. 커버 성격(손실·정보성·이익 실현)별 이후 5·20일 수익률
  5. 사례 점검: SK하이닉스 2026-11-25, 대원전선 2026-08 초

목록 계산에는 미래 정보를 쓰지 않습니다(잔고 T+2, 대차 T+1 지연 반영). 라벨과 이후 수익률만 미래 값입니다.
한계: semon 600 유니버스는 현재 명단이라 과거에 대한 생존 편향이 조금 있습니다.

사용법: python backtest.py [--since 2025-04-01] [--json]
"""
import argparse
import json

import numpy as np
import pandas as pd

import settings as S
from common import log

T = S.T
CASES = [("000660", "SK하이닉스", "2026-11-17", "2026-12-03"),
         ("006340", "대원전선", "2026-07-22", "2026-08-10")]
ITEMS = ["F1_si", "F2_dtc", "F3_balchg", "F4_loss", "F5_otm", "F6_otmmax", "F7_benear",
         "F8_illiq", "F9_lend", "F10_lendvol", "F11_holders", "F12_lossval"]


def _r(v, n=4):
    return None if v is None or (isinstance(v, float) and not np.isfinite(v)) else round(float(v), n)


def run(since="2025-04-01"):
    p = S.DERIVED / "panel.parquet"
    if not p.exists():
        raise SystemExit("panel.parquet 없음 — 먼저 metrics.py 실행")
    pn = pd.read_parquet(p)
    last_eval = sorted(pn["date"].unique())[-T["eval_horizon"] - 1] if pn["date"].nunique() > T["eval_horizon"] else None
    if last_eval is None:
        raise SystemExit("검증할 기간이 너무 짧습니다")
    d = pn[(pn["date"] >= since) & (pn["date"] <= last_eval) & pn["scored"]].copy()
    res = {"since": since, "until": str(pd.Timestamp(last_eval).date()), "rows": int(len(d)),
           "days": int(d["date"].nunique()), "events": int(pn["event"].sum())}
    if d.empty:
        raise SystemExit("채점된 행이 없습니다")
    base = d["event_fwd"].mean()
    res["base_rate"] = _r(base)

    def grp(mask, name):
        x = d[mask]
        return {"name": name, "n": int(len(x)), "stocks": int(x["ticker"].nunique()),
                "hit_rate": _r(x["event_fwd"].mean()), "lift": _r(x["event_fwd"].mean() / base if base else None, 2),
                "fwd_ret5": _r(x["fwd_ret5"].mean()), "fwd_ret20": _r(x["fwd_ret20"].mean()),
                "fwd_ret20_median": _r(x["fwd_ret20"].median()),
                "fwd_max20": _r(x["fwd_max20"].mean()) if "fwd_max20" in x else None}

    res["lists"] = [grp(d["watch"], "감시 후보"), grp(d["ignition"], "점화"), grp(d["long_setup"], "롱 진입 후보") if "long_setup" in d else grp(d["ignition"] & False, "롱 진입 후보"), grp(d["live"], "진행 중"),
                    grp(d["covering"], "커버링 진행"), grp(d["fuel"] >= T["watch_fuel_min"], "연료 80+ (손실 조건 없이)"),
                    grp(pd.Series(True, index=d.index), "채점 대상 전체")]
    if "pain" in d:
        res["lists"].insert(4, grp(d["pain"], "손실 한도 돌파 (+15%)"))
    res["market"] = market_check(pn, d, since, last_eval, base)
    if "long_setup" in pn:
        import trade
        m = pn["long_setup"] & pn["scored"] & (pn["date"] >= since)
        tr = trade.simulate(pn, m, T["long_tp"], T["long_sl"], T["long_hold"])
        res["long_trades"] = {"rule": {"tp": T["long_tp"], "sl": T["long_sl"], "hold": T["long_hold"]},
                              "all": {k: _r(v) if isinstance(v, float) else v for k, v in trade.summary(tr).items()},
                              "recent": [{"date": str(r.date.date()), "ticker": r.ticker, "ret": _r(r.ret), "ex": _r(r.ex),
                                          "days": int(r.days), "exit": r.exit} for r in tr.tail(30).itertuples()]}

    d["fuel_dec"] = d.groupby("date")["fuel"].transform(lambda s: pd.qcut(s.rank(method="first"), 10, labels=False)
                                                        if s.notna().sum() >= 10 else np.nan)
    res["fuel_deciles"] = [dict(grp(d["fuel_dec"] == k, f"D{k + 1}"), decile=int(k + 1)) for k in range(10)]

    items = []
    for it in ITEMS:
        if it not in d or d[it].notna().sum() < 100:
            continue
        rk = d.groupby("date")[it].rank(pct=True, method="first")
        hi, lo = rk >= 0.9, rk <= 0.1
        items.append({"item": it, "top10_hit": _r(d.loc[hi, "event_fwd"].mean()),
                      "bottom10_hit": _r(d.loc[lo, "event_fwd"].mean()),
                      "top10_ret20": _r(d.loc[hi, "fwd_ret20"].mean()), "bottom10_ret20": _r(d.loc[lo, "fwd_ret20"].mean()),
                      "coverage": _r(d[it].notna().mean(), 3)})
    res["items"] = items
    res["cover_types"] = [grp(d["cover_type"] == k, k) for k in ("loss", "info", "profit", "other")]

    cases = []
    for tk, nm, a, b in CASES:
        x = pn[(pn["ticker"] == tk) & (pn["date"] >= a) & (pn["date"] <= b)]
        cases.append({"ticker": tk, "name": nm, "rows": [
            {"date": str(r.date.date()), "fuel": _r(r.fuel, 1), "watch": bool(r.watch), "live": bool(r.live),
             "cover": r.cover_type, "n_cover": _r(r.n_cover, 0), "bal_chg5": _r(r.bal_chg5), "loss_rate": _r(r.loss_rate),
             "ret5": _r(r.ret5), "ignition": bool(r.ignition), "repay_surge": _r(r.repay_surge, 2), "event": bool(r.event)}
            for r in x.itertuples()]})
    res["cases"] = cases
    res["monthly"] = (d.assign(m=d["date"].dt.strftime("%Y-%m")).groupby("m")
                      .agg(watch=("watch", "sum"), live=("live", "sum"), events=("event", "sum"))
                      .astype(int).reset_index().to_dict("records"))
    return res


def market_check(pn, d, since, last_eval, base):
    """시장 경보(M1~M5, ON)가 켜진 날 vs 아닌 날: 숏 상위 바스켓의 이후 발생률·시장 대비 초과수익."""
    mp = S.DERIVED / "market.parquet"
    if not mp.exists() or "crowded" not in d:
        return None
    mk = pd.read_parquet(mp).set_index("date")
    mk = mk[(mk.index >= pd.Timestamp(since)) & (mk.index <= pd.Timestamp(last_eval))]
    u = pn[(pn["date"] >= since) & (pn["date"] <= last_eval) & pn["in600"]]
    m20 = u.groupby("date")["fwd_ret20"].mean()
    m5 = u.groupby("date")["fwd_ret5"].mean()
    b = d[d["crowded"]]
    day = b.groupby("date").agg(hit=("event_fwd", "mean"), r5=("fwd_ret5", "mean"), r20=("fwd_ret20", "mean"))
    day["ex5"] = day["r5"] - m5.reindex(day.index)
    day["ex20"] = day["r20"] - m20.reindex(day.index)
    out = {"basket_base_hit": _r(day["hit"].mean()), "base_rate": _r(base), "rows": []}
    for c, nm in [("m1", "M1 잔고 상위 절반 감소"), ("m2", "M2 공매도 비중 급락"), ("m3", "M3 대차 상환 급증"),
                  ("m4", "M4 Reflex 반등"), ("m5", "M5 동반 커버링 (바스켓 초과 상승)"), ("on", "집단 커버링 ON")]:
        if c not in mk:
            continue
        f = mk[c].reindex(day.index).fillna(False).astype(bool)
        x, y = day[f], day[~f]
        out["rows"].append({"name": nm, "key": c, "days": int(f.sum()),
                            "hit": _r(x["hit"].mean()), "hit_off": _r(y["hit"].mean()),
                            "lift": _r(x["hit"].mean() / y["hit"].mean() if len(x) and y["hit"].mean() else None, 2),
                            "ex5": _r(x["ex5"].mean()), "ex20": _r(x["ex20"].mean()),
                            "ex5_off": _r(y["ex5"].mean()), "ex20_off": _r(y["ex20"].mean())})
    return out


def show(res):
    pc = lambda v: "—" if v is None else f"{v * 100:.1f}%"
    print(f"\n== 검증 {res['since']} ~ {res['until']} | {res['days']}일 · {res['rows']:,}행 · 발생 {res['events']}건")
    print(f"기준 발생률(채점 대상 전체, 20거래일 안): {pc(res['base_rate'])}")
    print(f"\n{'목록':24s} {'행':>7s} {'종목':>5s} {'발생률':>7s} {'lift':>5s} {'5일':>7s} {'20일':>7s}")
    for g in res["lists"]:
        print(f"{g['name']:24s} {g['n']:>7,} {g['stocks']:>5} {pc(g['hit_rate']):>7s} {g['lift'] or 0:>5.2f} "
              f"{pc(g['fwd_ret5']):>7s} {pc(g['fwd_ret20']):>7s}")
    print("\n연료 10분위 (D10 = 연료 최상위)")
    for g in res["fuel_deciles"]:
        print(f"  D{g['decile']:<2} 발생률 {pc(g['hit_rate']):>6s}  20일 {pc(g['fwd_ret20']):>7s}  (n={g['n']:,})")
    print("\n연료 항목별 예측력 (상위 10% vs 하위 10% 발생률)")
    for it in res["items"]:
        print(f"  {it['item']:12s} {pc(it['top10_hit']):>6s} vs {pc(it['bottom10_hit']):>6s} | 20일 "
              f"{pc(it['top10_ret20']):>7s} vs {pc(it['bottom10_ret20']):>7s} | 커버리지 {pc(it['coverage'])}")
    mc = res.get("market")
    if mc:
        print(f"\n시장 경보별: 숏 상위 바스켓의 이후 20일 발생률·초과수익 (바스켓 평소 발생률 {pc(mc['basket_base_hit'])})")
        for g in mc["rows"]:
            print(f"  {g['name']:28s} {g['days']:>4}일  발생률 {pc(g['hit']):>6s} vs {pc(g['hit_off']):>6s} ({g['lift'] or 0:.2f}배) "
                  f"| 초과 5일 {pc(g['ex5']):>6s} vs {pc(g['ex5_off']):>6s} · 20일 {pc(g['ex20']):>6s} vs {pc(g['ex20_off']):>6s}")
    lt = res.get("long_trades")
    if lt and lt["all"].get("trades"):
        x = lt["all"]
        print(f"\n롱 진입 후보 매매 규칙 (목표 {pc(lt['rule']['tp']) if lt['rule']['tp'] is not None else '없음'} 손절 {pc(lt['rule']['sl'])} 최대 {lt['rule']['hold']}일): "
              f"매매 {x['trades']}건 평균 {pc(x['ret'])} 시장 대비 {pc(x['ex'])} 승률 {pc(x['win'])} 평균 {x['days']:.1f}일 "
              f"목표 도달 {pc(x['tp_share'])} 손절 {pc(x['sl_share'])}")
    print("\n커버 성격별 이후 수익률")
    for g in res["cover_types"]:
        print(f"  {g['name']:7s} n={g['n']:>6,} 5일 {pc(g['fwd_ret5']):>7s} 20일 {pc(g['fwd_ret20']):>7s} 발생률 {pc(g['hit_rate'])}")
    for c in res["cases"]:
        print(f"\n사례 {c['name']} ({c['ticker']})")
        for r in c["rows"]:
            print(f"  {r['date']} 연료 {r['fuel']} 감시 {'O' if r['watch'] else '.'} 점화 {'O' if r['ignition'] else '.'} 진행 {'O' if r['live'] else '.'} "
                  f"커버 {r['cover'] or '-':6s} 잔고5일 {pc(r['bal_chg5'])} 숏평가손실 {pc(r['loss_rate'])} "
                  f"5일 {pc(r['ret5'])} 상환배수 {r['repay_surge']} 발생 {'O' if r['event'] else '.'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2025-04-01")
    ap.add_argument("--json", action="store_true", help="docs/data/backtest.json 저장")
    a = ap.parse_args()
    res = run(a.since)
    show(res)
    if a.json:
        S.BACKTEST_JSON.parent.mkdir(parents=True, exist_ok=True)
        S.BACKTEST_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        log(f"backtest: 저장 {S.BACKTEST_JSON}")


if __name__ == "__main__":
    main()
