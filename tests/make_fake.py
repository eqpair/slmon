#!/usr/bin/env python3
"""
tests/make_fake.py — 합성 데이터로 전체 흐름(metrics → screen → backtest) 시험

실제 KRX·KIS 없이 코드 경로만 확인하는 용도입니다. 숫자는 가짜입니다.
종목 3개에 스퀴즈 모양을 심어 두고, 감시 후보·진행 중으로 잡히는지 봅니다.
  SQZ1 (900001): 잔고 많음 → 숏 진입 뒤 주가 급등 + 상환 급증 + 잔고 감소 (손실 커버 = 진행 중)
  PROF (900002): 잔고 많음 → 주가 하락 뒤 커버 (이익 실현 커버)
  WTCH (900003): 잔고 많음 → 주가가 숏 단가 위로 서서히 올라감, 커버 아직 없음 (감시 후보)

사용법: python tests/make_fake.py /tmp/slmon_fake   → 그 아래 semon/, slmon_data/ 생성
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

rng = np.random.default_rng(7)
root = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/slmon_fake")
semon, data = root / "semon", root / "slmon_data"
for p in (semon / "data/reflex/krx", semon / "data/stocks/flow", semon / "data/consensus", semon / "docs/data",
          data / "master/short_trade", data / "master/short_balance", data / "master/lending"):
    p.mkdir(parents=True, exist_ok=True)

dates = pd.bdate_range("2024-10-01", "2026-12-10")
N = 160
tickers = [f"{100000 + i:06d}" for i in range(N)] + ["900001", "900002", "900003"]
sectors = ["반도체", "2차전지", "바이오", "자동차", "은행"]
uni = {s: [] for s in sectors}
for i, t in enumerate(tickers[:120] + ["900001", "900002", "900003"]):
    uni[sectors[i % 5]].append([t, f"종목{t}"])
(semon / "data/sectors_krx.json").write_text(json.dumps(uni, ensure_ascii=False))
(semon / "docs/data/sector_map.json").write_text(json.dumps({t: sectors[i % 5] for i, t in enumerate(tickers)}, ensure_ascii=False))

T, K = len(dates), len(tickers)
ret = rng.normal(0.0003, 0.022, (T, K))
shares = rng.integers(10_000_000, 300_000_000, K).astype(float)
base_px = rng.uniform(3000, 150000, K)
vol_base = shares * rng.uniform(0.002, 0.01, K)
bal_pct = rng.uniform(0.0, 0.02, K)
ix = {t: i for i, t in enumerate(tickers)}
d_ix = lambda s: int(np.searchsorted(dates.values, np.datetime64(s)))

# 시나리오
a, b = d_ix("2026-10-01"), d_ix("2026-11-20")
for t in ("900001", "900002", "900003"):
    bal_pct[ix[t]] = 0.045
    ret[a:b, ix[t]] = rng.normal(-0.002, 0.012, b - a)        # 숏이 쌓이는 동안 약세
s1 = ix["900001"]
ret[b:b + 6, s1] = [0.06, 0.09, 0.12, 0.08, 0.07, 0.05]     # 급등
s2 = ix["900002"]
ret[b - 30:b, s2] = rng.normal(-0.01, 0.01, 30)              # 하락 뒤 커버
s3 = ix["900003"]
ret[b - 10:T, s3] = rng.normal(0.004, 0.008, T - (b - 10))   # 서서히 상승

close = base_px * np.exp(np.cumsum(ret, 0))
vol = vol_base * np.exp(rng.normal(0, 0.3, (T, K)))
vol[b:b + 6, s1] *= 4
bal = np.outer(np.ones(T), bal_pct * shares) * np.exp(np.cumsum(rng.normal(0, 0.01, (T, K)), 0))
bal[a:b, [s1, s2, s3]] *= np.linspace(1, 1.6, b - a)[:, None]
bal[b:, s1] = bal[b - 1, s1] * np.linspace(1, 0.4, T - b)
bal[b - 20:, s2] = bal[b - 21, s2] * np.linspace(1, 0.5, T - (b - 20))
short_vol = vol * rng.uniform(0.01, 0.08, (T, K))
short_vol[a:b, [s1, s2, s3]] *= 3
short_val = short_vol * close * rng.uniform(0.99, 1.01, (T, K))
lend_bal = bal * 15
new = np.abs(rng.normal(1, 0.3, (T, K))) * lend_bal * 0.01
rep = np.abs(rng.normal(1, 0.3, (T, K))) * lend_bal * 0.01
rep[b:b + 8, s1] *= 6
rep[b - 20:b, s2] *= 2.5
ban = (dates >= "2023-11-06") & (dates <= "2025-03-30")
short_vol[ban] = 0; short_val[ban] = 0


def long(**m):
    out = pd.DataFrame({"date": np.repeat(dates.values, K), "ticker": np.tile(tickers, T)})
    for k, v in m.items():
        a = np.asarray(v)
        out[k] = a.reshape(-1) if a.ndim else a
    return out


def years(df, d):
    for y, part in df.groupby(df["date"].dt.year):
        part.reset_index(drop=True).to_parquet(d / f"{y}.parquet")


mkt = np.where(np.arange(K) % 2 == 0, "KOSPI", "KOSDAQ")
px = long(close=close, volume=vol, value=vol * close, chg=ret * 100, cap=close * shares, mkt=np.tile(mkt, T))
years(px, semon / "data/reflex/krx")
fl = long(foreign=rng.normal(0, 1e8, (T, K)), inst=rng.normal(0, 1e8, (T, K)))
years(fl, semon / "data/stocks/flow")
ex = rng.uniform(0.05, 0.4, (T, K))
tr = long(mkt=np.tile(mkt, T), short_vol=short_vol, short_val=short_val, vol=vol, val=vol * close,
          short_vol_up=short_vol * (1 - ex), short_val_up=short_val * (1 - ex), short_vol_ex=short_vol * ex, short_val_ex=short_val * ex)
years(tr[~np.repeat(ban, K)], data / "master/short_trade")
bl = long(mkt=np.tile(mkt, T), bal_qty=bal.round(), shares=np.tile(shares, T), bal_val=bal * close, cap=close * shares)
bl = bl[bl["date"] <= dates[-3]]                              # T+2: 최근 2일 없음
years(bl, data / "master/short_balance")
ld = long(lend_new=new.round(), lend_repay=rep.round(), lend_bal=lend_bal.round(), lend_bal_chg=0.0, lend_amt_mil=0.0)
ld = ld[ld["date"] <= dates[-2]]                              # T+1
years(ld, data / "master/lending")
iv = pd.DataFrame([(d, m, 1e11, 1e10, 3e11, 1e6, 4.11e11) for d in dates[~ban] for m in ("KOSPI", "KOSDAQ")],
                  columns=["date", "mkt", "inst", "retail", "foreign", "etc", "total"])
iv.to_parquet(data / "master/short_investor.parquet")
pd.DataFrame({"ticker": tickers, "name": [f"종목{t}" for t in tickers], "mkt": mkt}).to_parquet(data / "master/names.parquet")

hist = [{"d": str(d.date()), "F": 55.0, "M": 30 + 20 * np.sin(i / 40), "Mf": 0, "g": 0, "s": 9 if i % 90 < 45 else 3, "k": 2500}
        for i, d in enumerate(dates)]
defs = {str(k): {"name": str(k), "phase": "down" if k >= 6 else "up"} for k in range(1, 10)}
(semon / "docs/data/reflex.json").write_text(json.dumps({"history": hist, "stage_defs": defs}))
(semon / "docs/data/earnings.json").write_text(json.dumps(
    {"earnings": [{"date": "2026-11-24", "name": "x", "code": "900001"}, {"date": "2026-12-12", "name": "y", "code": "900003"}]}))
pd.DataFrame({"date": pd.to_datetime(["2026-09-01", "2026-12-02"]), "ticker": ["900003", "900003"],
              "broker": ["A", "A"], "opinion": "BUY", "opinion_code": 2, "prev_opinion": "BUY", "prev_code": 2,
              "target": [10000.0, 13000.0], "prev_close": 0.0}).to_parquet(semon / "data/consensus/opinions.parquet")
print("fake data at", root)
