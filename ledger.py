#!/usr/bin/env python3
"""
ledger.py — 롱 진입 후보(Long Setup) 기록장

매일 그날 뜬 Long Setup 종목을 '뜬 날의 값 그대로' data/ledger/long_ledger.parquet 에 덧붙입니다.
나중에 정의(settings)를 바꿔도 이미 적힌 기록은 바뀌지 않습니다. 이것이 백테스트와 다른 점입니다.
기록된 종목은 매일 매매 규칙(종가 매수, 손절 long_sl, 목표 long_tp, 최대 long_hold일)으로 추적합니다.
  - 같은 종목이 보유 중이면 새로 적지 않습니다.
  - 기록장 시작 전 구간은 같은 규칙의 백테스트 매매로 채우고 source="backtest"로 구분합니다(화면에서 따로 집계).
출력: docs/data/ledger.json (보유 중, 종료, 성과 요약, 월별)
사용법: python ledger.py [--reset]   (--reset: 기록장을 지우고 오늘부터 새로 시작, 확인 질문 있음)
"""
import argparse
import json

import numpy as np
import pandas as pd

import settings as S
import trade
from common import atomic_parquet, log

T = S.T
SNAP = ["name", "sector", "close", "fuel", "loss_rate", "otm", "bal_pct", "dtc", "bal_chg5", "ret5", "vol_ratio",
        "n_cover", "cover_type", "repay_surge", "cap", "catalyst", "cat_earn", "cat_target"]


def _f(v, n=5):
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return None if not np.isfinite(v) else round(float(v), n)
    if isinstance(v, pd.Timestamp):
        return str(v.date())
    return v


def track(entries, close, midx, sl, tp, hold):
    """각 기록의 현재 상태: 종료(손절·목표·기간) 또는 보유 중."""
    pos_d = {d: i for i, d in enumerate(close.index)}
    C = close.values
    cols = {t: j for j, t in enumerate(close.columns)}
    last = len(close.index) - 1
    out = []
    for e in entries.itertuples(index=False):
        i, j = pos_d.get(e.date), cols.get(e.ticker)
        st = {"status": "open", "exit_date": None, "exit": None, "ret": 0.0, "mkt": 0.0, "days": 0, "max": 0.0, "min": 0.0,
              "last_close": e.entry}
        if i is None or j is None or not e.entry:
            out.append(st)
            continue
        end = min(i + hold, last)
        path = C[i + 1:end + 1, j] / e.entry - 1
        k_exit, why = None, None
        for k, r in enumerate(path):
            if not np.isfinite(r):
                continue
            if sl is not None and r <= sl:
                k_exit, why = k, "stop"
                break
            if tp is not None and r >= tp:
                k_exit, why = k, "target"
                break
        if k_exit is None and i + hold <= last:
            k_exit, why = len(path) - 1, "time"
        fin = path[np.isfinite(path)]
        if k_exit is None:                     # 아직 보유 중
            k = len(path) - 1
            r = fin[-1] if len(fin) else 0.0
        else:
            k = k_exit
            r = path[k] if np.isfinite(path[k]) else (fin[-1] if len(fin) else 0.0)
        seen = path[:k + 1] if k >= 0 else path[:0]
        seen = seen[np.isfinite(seen)]
        ie = i + 1 + k if k >= 0 else i
        st.update(ret=float(r), days=int(k + 1) if k >= 0 else 0, mkt=float(midx.iloc[ie] / midx.iloc[i] - 1),
                  max=float(seen.max()) if len(seen) else 0.0, min=float(seen.min()) if len(seen) else 0.0,
                  last_close=float(C[ie, j]) if np.isfinite(C[ie, j]) else e.entry)
        if k_exit is not None:
            st.update(status="closed", exit=why, exit_date=str(close.index[ie].date()))
        out.append(st)
    return pd.DataFrame(out, index=entries.index)


def stats(x):
    c = x[x["status"] == "closed"]
    if c.empty:
        return {"trades": 0, "open": int((x["status"] == "open").sum())}
    ex = c["ret"] - c["mkt"]
    return {"trades": int(len(c)), "open": int((x["status"] == "open").sum()),
            "ret": _f(c["ret"].mean()), "median": _f(c["ret"].median()), "ex": _f(ex.mean()),
            "win": _f((c["ret"] > 0).mean()), "win_ex": _f((ex > 0).mean()), "days": _f(c["days"].mean(), 2),
            "stop_share": _f((c["exit"] == "stop").mean()), "best": _f(c["ret"].max()), "worst": _f(c["ret"].min()),
            "sum": _f(c["ret"].sum())}


def run(reset=False):
    pn = pd.read_parquet(S.DERIVED / "panel.parquet")
    close, midx = trade._wide(pn)
    day = pn["date"].max()
    today = pn[(pn["date"] == day) & pn["scored"] & pn.get("long_setup", False)]

    if S.LEDGER.exists() and not reset:
        led = pd.read_parquet(S.LEDGER)
    else:
        led = pd.DataFrame(columns=["date", "ticker", "entry", "recorded", "def"] + SNAP)
    led["date"] = pd.to_datetime(led["date"])

    # 보유 중인 종목은 다시 적지 않음
    sl, tp, hold = T["long_sl"], T["long_tp"], T["long_hold"]
    cur = track(led, close, midx, sl, tp, hold) if len(led) else pd.DataFrame(columns=["status"])
    open_now = set(led.loc[cur["status"] == "open", "ticker"]) if len(led) else set()
    done_today = set(led.loc[led["date"] == day, "ticker"]) if len(led) else set()
    new = today[~today["ticker"].isin(open_now | done_today)]
    if len(new):
        add = new[["date", "ticker"] + [c for c in SNAP if c in new]].copy()
        add["entry"] = add["close"]
        add["recorded"] = pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y-%m-%d %H:%M")
        add["def"] = (f"v0.5 ignition & bal_chg5<{T['long_bal_chg5_max']} & in600 & cap>={T['long_min_cap']:.0f} | "
                      f"sl {sl} tp {tp} hold {hold}")
        led = pd.concat([led, add], ignore_index=True)
        S.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        atomic_parquet(led, S.LEDGER)
    elif not S.LEDGER.exists():
        S.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        atomic_parquet(led, S.LEDGER)
    log(f"ledger: {day.date()} 새 기록 {len(new)}종목, 기록장 {len(led)}건 (보유 중 {len(open_now)})")

    live = led.copy()
    live = pd.concat([live.reset_index(drop=True), track(live, close, midx, sl, tp, hold).reset_index(drop=True)], axis=1) \
        if len(live) else live.assign(status=[])
    live["source"] = "live"

    # 기록장 시작 전 구간: 같은 규칙의 백테스트 매매
    start = live["date"].min() if len(live) else day + pd.Timedelta(days=1)
    m = pn["long_setup"] & pn["scored"] & (pn["date"] < start) if "long_setup" in pn else pn["scored"] & False
    bt = trade.simulate(pn, m, tp, sl, hold, (close, midx))
    if len(bt):
        info = pn.set_index(["date", "ticker"])[["name", "sector", "close"]]
        bt = bt.join(info, on=["date", "ticker"])
        bt = bt.assign(
            entry=bt["close"], status="closed", source="backtest",
            exit=bt["exit"].map({"sl": "stop", "tp": "target", "time": "time"}))
        bt.loc[(bt["exit"] == "time") & (bt["days"] < hold), "status"] = "open"   # 데이터 끝이라 아직 20일이 안 찬 매매

    def rec(r):
        return {k: _f(r.get(k)) for k in ("date", "ticker", "name", "sector", "entry", "last_close", "status", "exit",
                                           "exit_date", "ret", "mkt", "days", "max", "min", "fuel", "loss_rate", "bal_pct",
                                           "dtc", "bal_chg5", "ret5", "cap", "catalyst", "source", "recorded")}

    lv = live.sort_values("date", ascending=False)
    parts = [x for x in (lv, bt) if len(x)]
    allx = pd.concat(parts, ignore_index=True) if len(parts) > 1 else (parts[0].copy() if parts else lv.copy())
    allx["month"] = pd.to_datetime(allx["date"]).dt.strftime("%Y-%m")
    closed = allx[allx["status"] == "closed"]
    monthly = (closed.assign(ex=closed["ret"] - closed["mkt"]).groupby(["month", "source"])
               .agg(trades=("ret", "size"), ret=("ret", "mean"), ex=("ex", "mean"),
                    win=("ret", lambda s: (s > 0).mean())).reset_index()) if len(closed) else pd.DataFrame()
    res = {
        "asof": str(day.date()),
        "rule": {"sl": sl, "tp": tp, "hold": hold, "min_cap": T["long_min_cap"]},
        "started": str(live["date"].min().date()) if len(live) else None,
        "stats": {"live": stats(lv) if len(lv) else {"trades": 0, "open": 0},
                  "backtest": stats(bt) if len(bt) else {"trades": 0}},
        "open_backtest": [rec(r) for _, r in bt[bt["status"] == "open"].iterrows()] if len(bt) else [],
        "open": [rec(r) for _, r in lv[lv["status"] == "open"].iterrows()],
        "closed_live": [rec(r) for _, r in lv[lv["status"] == "closed"].head(200).iterrows()],
        "closed_backtest": [rec(r) for _, r in bt.sort_values("date", ascending=False).head(60).iterrows()] if len(bt) else [],
        "monthly": [{k: _f(v) for k, v in r.items()} for r in monthly.to_dict("records")] if len(monthly) else [],
    }
    S.LEDGER_JSON.parent.mkdir(parents=True, exist_ok=True)
    S.LEDGER_JSON.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    s = res["stats"]
    log(f"ledger: 실제 기록 종료 {s['live'].get('trades', 0)}건·보유 {s['live'].get('open', 0)} | "
        f"백테스트 {s['backtest'].get('trades', 0)}건 → {S.LEDGER_JSON}")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()
    if a.reset and input("기록장을 지우고 새로 시작할까요? (yes 입력) ").strip() != "yes":
        return
    run(a.reset)


if __name__ == "__main__":
    main()
