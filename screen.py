#!/usr/bin/env python3
"""
screen.py — 오늘의 두 목록과 시장 상태를 JSON으로

입력: data/derived/panel.parquet, market.parquet (metrics.py), data/master (시장 요약용)
출력: docs/data/slmon.json  (화면은 다음 단계에서 이 파일을 읽어 semon 포맷으로 그립니다)

목록
  watch    감시 후보: 연료 80+ 그리고 숏 평가손실 > 0, 연료+촉매+시장 가산점 순
  ignition 점화: 연료 70+ · 숏 손실 · 5일 +3% · 거래량 1.3배 · 커버 신호 1개+, 급등 전
  live   진행 중:   연료 70+ · 가격 급등 · 거래량 2배 · 손실 커버
  covers 커버링 진행 종목 (성격별: loss 손실 / info 정보성 / profit 이익 실현)
  top_si 잔고 비중 상위

사용법: python screen.py [--date YYYY-MM-DD] [--print]
"""
import argparse
import json
from datetime import datetime

import numpy as np
import pandas as pd

import settings as S
from common import KST, log, read_years

T = S.T

COLS = ["ticker", "name", "sector", "fuel", "rank_score", "catalyst", "close", "ret5", "ret20", "z3", "vol_ratio",
        "bal_pct", "dtc", "bal_chg20", "bal_chg5", "cost", "loss_rate", "loss_val", "loss_v20", "pain", "crowded", "otm", "otm_max", "be_near",
        "loss_chg_1w", "loss_chg_1m", "lend_pct", "repay_surge", "dsir5", "short_ratio5", "short_ratio20",
        "flow5", "cap", "bal_val", "n_cover", "cover_type", "c1", "c2", "c3", "c4", "c5", "s1", "s2", "s3",
        "cat_earn", "cat_target", "cat_abnvol", "arb_flag", "exempt_share", "small_cap", "in600", "n_fuel_items"]
FUEL_ITEMS = ["F1_si", "F2_dtc", "F3_balchg", "F4_loss", "F5_otm", "F6_otmmax", "F7_benear",
              "F8_illiq", "F9_lend", "F10_lendvol", "F11_holders", "F12_lossval"]


def _clean(v):
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.floating, float)):
        return None if not np.isfinite(v) else round(float(v), 5)
    if isinstance(v, (np.integer,)):
        return int(v)
    return v


def rows(df, n=None):
    cols = [c for c in COLS + FUEL_ITEMS if c in df.columns]
    d = df[cols].head(n) if n else df[cols]
    return [{k: _clean(v) for k, v in r.items()} for r in d.to_dict("records")]


def market_summary(day):
    """시장별 공매도 거래 비중(5·20일)과 투자자별 비중."""
    tr = read_years(S.MASTER / "short_trade", since=(day - pd.Timedelta(days=60)).strftime("%Y-%m-%d"))
    out = {}
    if not tr.empty:
        tr = tr[tr["date"] <= day]
        g = tr.groupby(["date", "mkt"])[["short_val", "val"]].sum().reset_index()
        for mkt, x in list(g.groupby("mkt")) + [("ALL", g.groupby("date")[["short_val", "val"]].sum().reset_index())]:
            x = x.sort_values("date")
            r = x["short_val"] / x["val"]
            out[mkt] = {"short_ratio": _clean(r.iloc[-1]), "short_ratio_5d": _clean(r.tail(5).mean()),
                        "short_ratio_20d": _clean(r.tail(20).mean()), "asof": str(x["date"].iloc[-1].date())}
    p = S.MASTER / "short_investor.parquet"
    if p.exists():
        iv = pd.read_parquet(p)
        iv = iv[pd.to_datetime(iv["date"]) <= day]
        for mkt, x in iv.groupby("mkt"):
            x = x.sort_values("date")
            sh = lambda n: {k: _clean(x[k].tail(n).sum() / x["total"].tail(n).sum())
                            for k in ("foreign", "inst", "retail", "etc") if k in x}
            out.setdefault(mkt, {})["investor_5d"] = sh(5)
            out[mkt]["investor_20d"] = sh(20)
    return out


def sector_summary(today):
    s = today[today["scored"]]
    if s.empty:
        return []
    g = s.groupby("sector").agg(n=("ticker", "size"), bal_val=("bal_val", "sum"), cap=("cap", "sum"),
                                fuel=("fuel", "mean"), watch=("watch", "sum"), live=("live", "sum"),
                                covering=("covering", "sum"))
    g["bal_cap"] = g["bal_val"] / g["cap"]
    g = g.sort_values("bal_cap", ascending=False).reset_index()
    return [{k: _clean(v) for k, v in r.items()} for r in g.to_dict("records")]


def market_hist(mk, day, n=120):
    """최근 n거래일 시장 경보·바스켓 초과수익·숏 손실 비중 (화면 차트용)."""
    h = mk[mk.index <= day].tail(n)
    cols = [c for c in ("basket_ex1", "basket_z1", "basket_z3", "loss_share", "loss_rate_w", "n", "on", "m5") if c in h]
    return [{"date": str(i.date()), **{c: _clean(r[c]) for c in cols}} for i, r in h.iterrows()]


def build(date=None):
    p = S.DERIVED / "panel.parquet"
    if not p.exists():
        raise SystemExit("panel.parquet 없음 — 먼저 metrics.py 실행")
    panel = pd.read_parquet(p)
    mk = pd.read_parquet(S.DERIVED / "market.parquet").set_index("date")
    day = pd.Timestamp(date) if date else panel["date"].max()
    today = panel[panel["date"] == day].copy()
    if today.empty:
        raise SystemExit(f"{day.date()} 데이터 없음")
    m = mk.loc[day] if day in mk.index else None

    sc = today[today["scored"]]
    watch = sc[sc["watch"]].sort_values("rank_score", ascending=False)
    live = sc[sc["live"]].sort_values("fuel", ascending=False)
    ign = sc[sc["ignition"]].sort_values("rank_score", ascending=False)
    lng = sc[sc["long_setup"]].sort_values("rank_score", ascending=False) if "long_setup" in sc else sc.iloc[:0]
    cov = sc[sc["covering"]].sort_values(["n_cover", "fuel"], ascending=False)
    top_si = sc.sort_values("bal_pct", ascending=False)

    # 데이터 기준일
    dates = panel["date"].drop_duplicates().sort_values()
    pos = dates.searchsorted(day)
    asof = lambda lag: str(dates.iloc[pos - lag].date()) if pos - lag >= 0 else None
    res = {
        "version": "slmon_v0.5",
        "generated": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "asof": str(day.date()),
        "data_asof": {"price_trade": str(day.date()), "balance": asof(S.LAG_BALANCE), "lending": asof(S.LAG_LENDING)},
        "params": T,
        "market_alert": None if m is None else {
            "on": bool(m["on"]), "n": int(m["n"]),
            "m1_top50_dec_share": _clean(m.get("m1_share")), "m1": bool(m["m1"]),
            "m2": bool(m["m2"]), "m3": bool(m["m3"]), "m4": bool(m["m4"]), "m5": bool(m.get("m5", False)),
            **{k: _clean(m.get(k)) for k in ("basket_ret", "mkt_ret", "basket_ex1", "basket_ex3", "basket_z1",
                                              "basket_z3", "basket_up_share", "loss_share", "loss_rate_w",
                                              "loss_val_sum", "profit_val_sum")},
            "short_ratio": _clean(m.get("short_ratio")), "reflex_stage": _clean(m.get("reflex_stage")),
            "reflex_M": _clean(m.get("reflex_M"))},
        "market": market_summary(day),
        "market_hist": market_hist(mk, day),
        "counts": {"scored": int(len(sc)), "watch": int(len(watch)), "ignition": int(len(ign)), "long_setup": int(len(lng)), "live": int(len(live)),
                   "covering": int(len(cov)), "pain": int(sc["pain"].sum()) if "pain" in sc else 0,
                   "cover_types": {k: int((cov["cover_type"] == k).sum()) for k in ("loss", "info", "profit", "other")}},
        "watch": rows(watch, T["list_max"]),
        "ignition": rows(ign, T["list_max"]),
        "long_setup": rows(lng, T["list_max"]),
        "live": rows(live, T["list_max"]),
        "covers": {k: rows(cov[cov["cover_type"] == k], T["list_max"]) for k in ("loss", "info", "profit")},
        "top_si": rows(top_si, T["list_max"]),
        "pain": rows(sc[sc["pain"]].sort_values("loss_v20", ascending=False), T["list_max"]) if "pain" in sc else [],
        "top_loss": rows(sc[sc["loss_val"] > 0].sort_values("loss_val", ascending=False), T["list_max"])
        if "loss_val" in sc else [],
        "sectors": sector_summary(today),
        "note": "숫자 기준은 모두 임시값. 공매도 잔고는 T+2, 대차는 T+1 기준. 숏 평균단가는 최근 60일 공매도 "
                "거래대금/수량으로 추정한 근사치. 참고용이며 매매 신호가 아님.",
    }
    S.OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    S.OUT_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"screen: {day.date()} 채점 {len(sc)} · 감시 {len(watch)} · 진행 {len(live)} · 커버링 {len(cov)} → {S.OUT_JSON}")
    return res


def print_summary(res):
    ma = res["market_alert"] or {}
    print(f"\n== slmon {res['asof']} (잔고 기준 {res['data_asof']['balance']}, 대차 기준 {res['data_asof']['lending']})")
    print(f"시장 집단 커버링 경보: {'ON' if ma.get('on') else 'off'} ({ma.get('n')}/5)  "
          f"M1 {ma.get('m1')} M2 {ma.get('m2')} M3 {ma.get('m3')} M4 {ma.get('m4')} M5 {ma.get('m5')} (바스켓 초과 {ma.get('basket_ex1')}, z {ma.get('basket_z1')}) · 숏 손실 중 비중 {ma.get('loss_share')}")
    print(f"채점 {res['counts']['scored']} · 감시 {res['counts']['watch']} · 점화 {res['counts']['ignition']} · 진행 {res['counts']['live']} · "
          f"커버링 {res['counts']['covering']} {res['counts']['cover_types']}")
    fmt = lambda v, p=True, sg=True: "—" if v is None else (
        (f"{v * 100:+.1f}%" if sg else f"{v * 100:.2f}%") if p else f"{v:.1f}")
    for key, title in (("long_setup", "롱 진입 후보 (Long Setup)"), ("live", "진행 중 (Live)"), ("ignition", "점화 (Ignition)"), ("watch", "감시 후보 (Watch)")):
        print(f"\n-- {title}")
        for r in res[key][:20]:
            print(f"{r['name'][:10]:10s} {r['ticker']} 연료 {fmt(r['fuel'], False):>5} 촉매 {r.get('catalyst') or 0:>3.0f} "
                  f"잔고 {fmt(r['bal_pct'], sg=False)} DTC {fmt(r['dtc'], False)} 숏평가손실 {fmt(r['loss_rate'])} "
                  f"손실숏 {fmt(r['otm'], sg=False)} 5일 {fmt(r['ret5'])} 커버 {r['cover_type'] or '-'}"
                  f"{' [소형주 주의]' if r.get('small_cap') and key == 'live' else ''}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--print", action="store_true")
    a = ap.parse_args()
    res = build(a.date)
    if a.print:
        print_summary(res)


if __name__ == "__main__":
    main()
