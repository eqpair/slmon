"""
trade.py — 스퀴즈형 매매 규칙 시뮬레이션 (검증 전용, 미래 값 사용)

신호가 뜬 날 종가에 사서, 이후 종가가 목표(+tp) 이상이면 그날 팔고, 손절(sl) 이하이면 그날 팔고,
둘 다 아니면 hold거래일째 종가에 팝니다. 같은 기간 semon 600 동일가중 지수의 수익률과 비교합니다.
같은 종목이 보유 중에 다시 신호가 떠도 새로 사지 않습니다(겹치는 매매 제거). 수수료·세금 미반영.
"""
import numpy as np
import pandas as pd


def _wide(pn):
    close = pn.pivot_table(index="date", columns="ticker", values="close", aggfunc="last").sort_index()
    u = pn[pn["in600"]]
    mret = u.pivot_table(index="date", columns="ticker", values="ret1", aggfunc="last").clip(-0.3, 0.3).mean(axis=1)
    midx = (1 + mret.reindex(close.index).fillna(0)).cumprod()
    return close, midx


def simulate(pn, mask, tp=0.15, sl=-0.10, hold=20, wide=None):
    close, midx = wide or _wide(pn)
    C = close.values
    dates = close.index
    pos_d = {d: i for i, d in enumerate(dates)}
    pos_t = {t: j for j, t in enumerate(close.columns)}
    sig = pn.loc[mask, ["date", "ticker"]].sort_values(["ticker", "date"])
    out = []
    busy_until = {}
    for d, t in sig.itertuples(index=False):
        i, j = pos_d[d], pos_t[t]
        if busy_until.get(t, -1) >= i or i + 1 >= len(dates):
            continue
        p0 = C[i, j]
        if not np.isfinite(p0) or p0 <= 0:
            continue
        end = min(i + hold, len(dates) - 1)
        path = C[i + 1:end + 1, j] / p0 - 1
        k_exit, why = len(path) - 1, "time"
        for k, r in enumerate(path):
            if not np.isfinite(r):
                continue
            if tp is not None and r >= tp:
                k_exit, why = k, "tp"
                break
            if sl is not None and r <= sl:
                k_exit, why = k, "sl"
                break
        r = path[k_exit]
        if not np.isfinite(r):
            fin = path[np.isfinite(path)]
            if not len(fin):
                continue
            r = fin[-1]
        ie = i + 1 + k_exit
        busy_until[t] = ie
        mk = midx.iloc[ie] / midx.iloc[i] - 1
        out.append((d, t, r, mk, r - mk, k_exit + 1, why))
    return pd.DataFrame(out, columns=["date", "ticker", "ret", "mkt", "ex", "days", "exit"])


def summary(tr):
    if tr.empty:
        return {"trades": 0}
    return {"trades": int(len(tr)), "stocks": int(tr["ticker"].nunique()),
            "ret": float(tr["ret"].mean()), "ex": float(tr["ex"].mean()), "median": float(tr["ret"].median()),
            "win": float((tr["ret"] > 0).mean()), "win_ex": float((tr["ex"] > 0).mean()),
            "days": float(tr["days"].mean()),
            "tp_share": float((tr["exit"] == "tp").mean()), "sl_share": float((tr["exit"] == "sl").mean()),
            "worst": float(tr["ret"].min()), "best": float(tr["ret"].max())}
