#!/usr/bin/env python3
"""
metrics.py — 지표 계산 (연료 SI · 커버링 CA · 스퀴즈 · 촉매 · 시장 경보)

입력: data/master (collect.py) + semon 산출물 (semon_io.py, 읽기 전용)
출력: data/derived/panel.parquet  (date × ticker, 아래 지표 전부)
      data/derived/market.parquet (date, 시장 집단 커버링 경보 등)

"그날 저녁에 실제로 알 수 있었던 값"만 씁니다: 공매도 잔고는 2거래일, 대차는 1거래일 늦게 반영.
그래서 과거 날짜로 계산한 목록도 그날 실제로 뽑을 수 있었던 목록과 같습니다(백테스트에 미래 정보 없음).

정의는 설계 문서 v0.2 (https://claude.ai/artifact/4vh5o7Q8wJ3TJwizo9V2KS)를 따르고,
숫자 기준은 settings.T에 있습니다(모두 임시값).

사용법: python metrics.py [--since YYYY-MM-DD]
"""
import argparse
import warnings

import numpy as np
import pandas as pd

import settings as S
import semon_io as sio
from common import log, atomic_parquet, read_years, in_ban

T = S.T
M = S.MASTER


# ── 입력 → 넓은 표 (행=거래일, 열=종목) ─────────────────────────────
def _wide(df, col, dates, tickers):
    if df is None or df.empty or col not in df:
        return pd.DataFrame(np.nan, index=dates, columns=tickers)
    w = df.pivot_table(index="date", columns="ticker", values=col, aggfunc="last")
    return w.reindex(index=dates, columns=tickers).astype("float64")


def load_inputs(since):
    # 지표 계산에 앞쪽 여유(60일 변동성 등)가 필요해 since보다 약 6개월 앞부터 읽음 (메모리 절약)
    pre = (pd.Timestamp(since) - pd.Timedelta(days=180)).strftime("%Y-%m-%d")
    px = sio.prices(since=pre)
    if px.empty:
        raise SystemExit("semon 가격 데이터가 없습니다 (SEMON_DIR 확인)")
    px = px[px["date"] >= pre]
    tr = read_years(M / "short_trade", since=pre)
    bal = read_years(M / "short_balance", since=pre)
    lend = read_years(M / "lending", since=pre)
    flow = sio.flow(since=pre)
    if tr.empty or bal.empty:
        raise SystemExit("공매도 거래·잔고가 없습니다 — 먼저 collect.py trade / balance 실행")
    return px, tr, bal, lend, flow


def pick_tickers(px, bal, uni):
    """채점 후보가 될 수 있는 종목만: semon 600 + 한 번이라도 잔고 비중이 기준 이상이었던 종목."""
    b = bal[bal["shares"] > 0]
    ever = set(b.loc[b["bal_qty"] / b["shares"] >= T["min_bal_pct"], "ticker"])
    t = (set(uni["ticker"]) | ever) & set(px["ticker"])
    return sorted(t)


# ── 숏 평균단가 층 (F4~F7) ──────────────────────────────────────────
def cost_layers(short_vol, short_val, close, window, band):
    """
    최근 window일의 날짜별 공매도 평균 진입가(거래대금/수량)를 수량으로 쌓은 "층"에서
      cost    = 수량 가중 평균단가
      otm     = 진입가 < 현재가 인 수량 비율 (손실 중인 숏)
      be_near = 현재가 < 진입가 ≤ 현재가×(1+band) 인 수량 비율 (조금만 올라도 손실로 넘어감)
    누가 이미 커버했는지는 모르므로 근사치.
    """
    q = short_vol.where(short_vol > 0)
    p = short_val / q
    c = close.values
    tot = np.zeros_like(c)
    los = np.zeros_like(c)
    near = np.zeros_like(c)
    amt = np.zeros_like(c)
    qv, pv = q.values, p.values
    n = len(c)
    for k in range(window):
        qk = np.full_like(c, np.nan)
        pk = np.full_like(c, np.nan)
        if k < n:
            qk[k:] = qv[:n - k]
            pk[k:] = pv[:n - k]
        ok = np.isfinite(qk) & np.isfinite(pk)
        qk0 = np.where(ok, qk, 0.0)
        tot += qk0
        amt += np.where(ok, qk * pk, 0.0)
        with np.errstate(invalid="ignore"):
            los += np.where(ok & (pk < c), qk0, 0.0)
            near += np.where(ok & (pk > c) & (pk <= c * (1 + band)), qk0, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        tot_n = np.where(tot > 0, tot, np.nan)
        cost = amt / tot_n
        otm = los / tot_n
        be = near / tot_n
    mk = lambda a: pd.DataFrame(a, index=close.index, columns=close.columns)
    return mk(cost), mk(otm), mk(be)


def pct_rank(x, mask, ascending=True):
    """날짜별(행별) 채점 대상 안의 백분위 0~1."""
    return x.where(mask).rank(axis=1, pct=True, ascending=ascending)


def event_window(events, dates, tickers, before, after):
    """이벤트(date, ticker) 주변 [−before, +after] 거래일을 True로."""
    arr = np.zeros((len(dates), len(tickers)), dtype=bool)
    if events is None or events.empty:
        return pd.DataFrame(arr, index=dates, columns=tickers)
    ev = events[events["ticker"].isin(tickers)]
    pos = np.searchsorted(dates.values, ev["date"].values)
    col = {t: i for i, t in enumerate(tickers)}
    for p, t in zip(pos, ev["ticker"].values):
        a, b = max(p - before, 0), min(p + after, len(dates) - 1)
        if a <= b and p - before < len(dates):
            arr[a:b + 1, col[t]] = True
    return pd.DataFrame(arr, index=dates, columns=tickers)


# ── 본 계산 ─────────────────────────────────────────────────────────
def build(since=S.START_DEFAULT):
    px, tr, bal, lend, flow = load_inputs(since)
    uni = sio.universe()
    tickers = pick_tickers(px, bal, uni)
    dates = pd.DatetimeIndex(sorted(px["date"].unique()))
    log(f"metrics: 거래일 {len(dates)} ({dates[0].date()}~{dates[-1].date()}), 종목 {len(tickers)}")
    W = lambda df, c: _wide(df, c, dates, tickers)

    close, volume, value, cap = W(px, "close"), W(px, "volume"), W(px, "value"), W(px, "cap")
    short_vol, short_val = W(tr, "short_vol"), W(tr, "short_val")
    tvol, tval = W(tr, "vol"), W(tr, "val")
    # 업틱룰 적용분 = 방향성 숏, 예외분 = 차익·헤지 (2026-12-11 이후 수집분부터, 없으면 전체로 대체)
    sv_up, sval_up, sv_ex = W(tr, "short_vol_up"), W(tr, "short_val_up"), W(tr, "short_vol_ex")
    dir_vol = sv_up.where(sv_up.notna(), short_vol)
    dir_val = sval_up.where(sval_up.notna(), short_val)
    bal_raw, shares_raw = W(bal, "bal_qty"), W(bal, "shares")
    lend_new_raw, lend_rep_raw, lend_bal_raw = W(lend, "lend_new"), W(lend, "lend_repay"), W(lend, "lend_bal")
    fl = W(flow.assign(fi=flow.get("foreign", 0) + flow.get("inst", 0)) if not flow.empty else flow, "fi")

    # 그날 알 수 있었던 값 (T+2, T+1 지연)
    LB, LL = S.LAG_BALANCE, S.LAG_LENDING
    bal_k = bal_raw.shift(LB)
    shares = shares_raw.ffill().fillna(cap / close)
    lend_new, lend_rep, lend_bal = lend_new_raw.shift(LL), lend_rep_raw.shift(LL), lend_bal_raw.shift(LL)

    out = {}
    # 가격·거래량
    ret1 = close.pct_change(fill_method=None)
    ret3, ret5, ret20 = (close / close.shift(n) - 1 for n in (3, 5, 20))
    sig = ret1.rolling(T["sigma_window"], min_periods=40).std().shift(3)
    z3 = ret3 / (sig * np.sqrt(3))
    vol5, vol14, vol20 = (volume.rolling(n, min_periods=max(3, n // 2)).mean() for n in (5, T["dtc_window"], 20))
    value20 = value.rolling(20, min_periods=10).mean()
    vol_ratio = vol5 / vol20
    vol_ratio_d = volume / vol20.shift(1)
    out.update(close=close, ret1=ret1, ret3=ret3, ret5=ret5, ret20=ret20, z3=z3, vol_ratio=vol_ratio,
               cap=cap, value20=value20)

    # ── 연료 (SI) ──
    bal_pct = bal_k / shares
    dtc = bal_k / vol14
    # 기준 잔고가 너무 작으면(상장주식 0.02% 미만) 변화율이 수천 %로 튀므로 계산하지 않음
    tiny = shares * T["min_base_bal_pct"]
    b20 = bal_k.shift(T["bal_chg_window"])
    bal_chg20 = (bal_k / b20.where(b20 > tiny) - 1)
    b5 = bal_k.shift(5)
    bal_chg5 = (bal_k / b5.where(b5 > tiny) - 1)
    sr = short_vol / tvol.where(tvol > 0)
    sr5, sr20 = sr.rolling(5, min_periods=3).mean(), sr.rolling(20, min_periods=10).mean()
    cost, otm, be_near = cost_layers(dir_vol, dir_val, close, T["cost_window"], T["breakeven_band"])
    ew = T["exempt_window"]
    ex_share = sv_ex.rolling(ew, min_periods=ew // 2).sum() / short_vol.rolling(ew, min_periods=ew // 2).sum()
    loss_rate = close / cost - 1
    otm_max = otm.rolling(T["otm_max_window"], min_periods=5).max()
    turnover = volume.rolling(T["turnover_window"], min_periods=3).sum() / shares
    lend_pct = lend_bal / shares
    lend_vol = lend_bal.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan) \
                       .rolling(T["lend_vol_window"], min_periods=60).std()
    out.update(bal_pct=bal_pct, dtc=dtc, bal_chg20=bal_chg20, bal_chg5=bal_chg5, short_ratio5=sr5,
               short_ratio20=sr20, cost=cost, loss_rate=loss_rate, otm=otm, otm_max=otm_max,
               be_near=be_near, turnover=turnover, lend_pct=lend_pct, lend_vol=lend_vol,
               loss_chg_1w=loss_rate - loss_rate.shift(5), loss_chg_1m=loss_rate - loss_rate.shift(21),
               flow5=fl.rolling(5, min_periods=3).sum() / cap, exempt_share=ex_share,
               bal_val=bal_k * close)
    # 숏 평가손익 금액: 잔고 × (종가 − 숏 평균단가). + = 숏이 잃고 있는 금액(원)
    loss_val = bal_k * (close - cost)
    loss_v20 = loss_val / value20.where(value20 > 0)       # 손실 금액이 하루 평균 거래대금의 몇 배인가
    pl = T["pain_loss"]
    crossed = (loss_rate >= pl) & (loss_rate.shift(1) < pl)
    pain = crossed.astype(float).rolling(T["pain_window"], min_periods=1).max().fillna(0).astype(bool) & (loss_rate >= pl)
    out.update(loss_val=loss_val, loss_v20=loss_v20, pain=pain)

    # 채점 대상: semon 600 + (600 밖) 잔고 비중 상위 300 (시총·거래대금 문턱), 잔고 0.1% 이상, 금지 기간 제외
    in600 = pd.DataFrame(np.isin(tickers, uni["ticker"].values)[None, :].repeat(len(dates), 0),
                         index=dates, columns=tickers)
    elig_x = (~in600) & (cap >= T["extra_min_cap"]) & (value20 >= T["extra_min_value20"])
    extra = bal_pct.where(elig_x).rank(axis=1, ascending=False) <= T["extra_top_bal"]
    ban = pd.Series(in_ban(dates), index=dates)
    mask = (in600 | extra) & (bal_pct >= T["min_bal_pct"])
    mask = mask.fillna(False).astype(bool)
    mask.loc[ban.values] = False
    out["scored"] = mask
    out["in600"] = in600

    # 연료 점수: 11개 항목 백분위 동일 가중 (없는 항목은 빼고 평균)
    holders = _holders(dates, tickers)
    comps = {
        "F1_si": pct_rank(bal_pct, mask), "F2_dtc": pct_rank(dtc, mask), "F3_balchg": pct_rank(bal_chg20, mask),
        "F4_loss": pct_rank(loss_rate, mask), "F5_otm": pct_rank(otm, mask), "F6_otmmax": pct_rank(otm_max, mask),
        "F7_benear": pct_rank(be_near, mask),
        "F8_illiq": (pct_rank(cap, mask, ascending=False) + pct_rank(turnover, mask, ascending=False)) / 2,
        "F9_lend": pct_rank(lend_pct, mask), "F10_lendvol": pct_rank(lend_vol, mask),
        # 손실 금액 ÷ 시총 (점수에는 아직 안 넣고 검증표에서 예측력 확인)
        "F12_lossval": pct_rank(loss_val / cap, mask),
    }
    if holders is not None:
        comps["F11_holders"] = pct_rank(holders, mask)
    # 점수에 쓰는 항목 (v0.3: 2025년에서 고르고 2026년에도 유지된 '강한 5항목 + 대차 변동성 낮음')
    # 나머지 항목도 계산해 화면·검증에 보여 주되 점수에는 넣지 않음
    use = [k for k in T["fuel_items"] if k in comps]
    stack = np.stack([(1 - comps[k].values) if k in T["fuel_flip"] else comps[k].values for k in use])
    with np.errstate(invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        fuel = np.nanmean(np.where(np.isfinite(stack), stack, np.nan), axis=0) * 100
    fuel_raw = pd.DataFrame(fuel, index=dates, columns=tickers).where(mask)
    cap_rank = cap.rank(axis=1, ascending=False)
    arb = (cap_rank <= T["arb_cap_rank"]) | (ex_share >= T["exempt_share_max"])
    fuel_raw = fuel_raw.where(~arb, fuel_raw * T["arb_penalty"])
    # 여러 백분위의 평균은 50 근처로 몰리므로 그날 안에서 다시 백분위로 → 80 = 상위 20%
    fuel = pct_rank(fuel_raw, mask) * 100
    out.update(fuel=fuel, fuel_raw=fuel_raw, arb_flag=arb & mask, n_fuel_items=pd.DataFrame(
        np.isfinite(stack).sum(0), index=dates, columns=tickers).where(mask))
    for k, v in comps.items():
        out[k] = v * 100

    # ── 커버링 (CA) ──
    has_l = lend_rep.notna() & lend_new.notna()
    rep_gt = (lend_rep > lend_new).astype(float).where(has_l)
    c1 = rep_gt.rolling(5, min_periods=4).sum() >= T["c1_days"]
    rep20 = lend_rep.rolling(20, min_periods=10).mean().shift(1)
    surge = lend_rep / rep20.where(rep20 > 0)
    surge_max3 = surge.rolling(T["c2_lookback"], min_periods=1).max()
    c2 = surge_max3 >= T["c2_surge"]
    c3 = bal_chg5 <= T["c3_bal_chg5"]
    dsir5 = (bal_k.shift(5) - bal_k) / shares
    c4 = dsir5 >= T["c4_dsir"]
    c5 = sr5 < T["c5_ratio"] * sr20
    n_cover = sum(c.fillna(False).astype(int) for c in (c1, c2, c3, c4, c5))
    covering = n_cover >= T["cover_min_signals"]
    loss_cov = covering & (ret5 > 0) & (loss_rate > 0)
    info_cov = covering & ~loss_cov & (ret5.abs() < T["info_abs_ret5"]) & c2
    profit_cov = covering & ~loss_cov & ~info_cov & ((ret20 < 0) | (loss_rate < T["profit_loss_rate"]))
    ctype = pd.DataFrame("", index=dates, columns=tickers)
    ctype = ctype.mask(covering, "other").mask(profit_cov, "profit").mask(info_cov, "info").mask(loss_cov, "loss")
    out.update(c1=c1, c2=c2, c3=c3, c4=c4, c5=c5, n_cover=n_cover, covering=covering, cover_type=ctype,
               repay_surge=surge_max3, dsir5=dsir5)

    # ── 스퀴즈 ──
    s1 = (ret5 >= T["s1_ret5"]) | (z3 >= T["s1_sigma"])
    s2 = vol_ratio >= T["s2_vol_ratio"]
    s3 = loss_cov
    out.update(s1=s1, s2=s2, s3=s3)

    # ── 촉매 ──
    earn = event_window(sio.earnings(), dates, tickers, T["cat_earn_before"], T["cat_earn_after"])
    tgt = event_window(sio.target_raises(), dates, tickers, 0, T["cat_target_days"])
    abn = (vol_ratio_d >= T["s2_vol_ratio"]) & (ret1 > 0)
    cat = (earn.astype(int) + tgt.astype(int) + abn.astype(int)) * T["cat_points"]
    out.update(cat_earn=earn, cat_target=tgt, cat_abnvol=abn, catalyst=cat.clip(upper=T["cat_max"]))

    # ── 시장 집단 커버링 경보 ──
    mk, crowded = market_alert(dates, bal_k, bal_pct, bal_chg5, short_val, tval, lend_rep,
                               mask=mask, in600=in600, ret1=ret1, loss_rate=loss_rate, loss_val=loss_val,
                               bal_val=bal_k * close)
    out["crowded"] = crowded
    bonus = mk["on"].astype(int) * T["market_bonus"]

    # ── 두 목록 ──
    watch = mask & (fuel >= T["watch_fuel_min"]) & (loss_rate > 0)
    # 점화: 연료 상위 + 숏 손실 + 오르기 시작 + 거래량 증가 + 커버 신호, 아직 급등(S1) 전
    ignition = (mask & (fuel >= T["ign_fuel_min"]) & (loss_rate > 0) & (ret5 > T["ign_ret5"])
                & (vol_ratio >= T["ign_vol_ratio"]) & ~s1 & (n_cover >= T["ign_min_cover"]))
    live = mask & (fuel >= T["live_fuel_min"]) & s1 & s2 & s3
    out["small_cap"] = mask & (cap < T["small_cap"])
    out["ignition"] = ignition
    long_setup = ignition & (bal_chg5 < T["long_bal_chg5_max"])
    if T["long_in600"]:
        long_setup = long_setup & in600
    long_setup = long_setup & (cap >= T["long_min_cap"])
    out["long_setup"] = long_setup
    rank_score = fuel + out["catalyst"] + bonus.values[:, None]
    out.update(watch=watch, live=live, rank_score=rank_score.where(mask))

    # ── 검증용 라벨 (미래 정보 사용: 백테스트 전용, 목록 계산에는 쓰지 않음) ──
    sig_now = ret1.rolling(T["sigma_window"], min_periods=40).std().shift(3)
    jump = (ret3 / (sig_now * np.sqrt(3))) >= T["label_sigma"]
    daily_cov = ((lend_rep_raw > lend_new_raw) | (bal_raw < bal_raw.shift(1))).astype(float)
    daily_cov = daily_cov.where(lend_rep_raw.notna() | bal_raw.notna())
    fwd = sum(daily_cov.shift(-k) for k in range(1, T["label_follow_days"] + 1))
    ev = jump & (fwd >= T["label_follow_min"])
    H = T["eval_horizon"]
    out["event"] = ev
    # 내일부터 H거래일 안에 발생이 있었나 (후보가 맞았는지 채점용)
    out["event_fwd"] = (ev.astype(float)[::-1].rolling(H, min_periods=1).max()[::-1].shift(-1) > 0) \
        & pd.DataFrame((np.arange(len(dates)) < len(dates) - H)[:, None].repeat(len(tickers), 1),
                       index=dates, columns=tickers)
    out["fwd_ret5"] = close.shift(-5) / close - 1
    out["fwd_ret20"] = close.shift(-20) / close - 1
    out["fwd_ret1"] = close.shift(-1) / close - 1
    # 이후 20거래일 중 최고가까지의 상승 폭 (스퀴즈의 크기)
    out["fwd_max20"] = close[::-1].rolling(20, min_periods=1).max()[::-1].shift(-1) / close - 1
    # 이후 20거래일 중 최저가까지의 하락 폭 (진입 후 견뎌야 하는 깊이)
    out["fwd_min20"] = close[::-1].rolling(20, min_periods=1).min()[::-1].shift(-1) / close - 1

    # ── 저장 (long) ──
    keep = mask | in600
    keep = keep & pd.DataFrame((dates >= pd.Timestamp(since))[:, None].repeat(len(tickers), 1),
                               index=dates, columns=tickers)
    r, c = np.nonzero(keep.fillna(False).values.astype(bool))
    cols = {"date": dates.values[r], "ticker": np.asarray(tickers, dtype=object)[c]}
    for k, v in out.items():
        a = v.reindex(index=dates, columns=tickers).values[r, c]
        if v.dtypes.eq(bool).all():
            a = a.astype(bool)
        elif all(pd.api.types.is_object_dtype(t) or pd.api.types.is_string_dtype(t) for t in v.dtypes):
            a = np.where(pd.isna(a), "", a).astype(str)
        else:
            a = a.astype("float32")
        cols[k] = a
    panel = pd.DataFrame(cols)
    panel = _attach_names(panel, uni)
    atomic_parquet(panel, S.DERIVED / "panel.parquet")
    atomic_parquet(mk.reset_index().rename(columns={"index": "date"}), S.DERIVED / "market.parquet")
    log(f"metrics: panel {len(panel):,}행 저장, 마지막 {dates[-1].date()} "
        f"감시 {int(watch.iloc[-1].sum())} / 점화 {int(ignition.iloc[-1].sum())} / 진행 {int(live.iloc[-1].sum())}")
    return panel, mk


def _holders(dates, tickers):
    """대량보유자 공시 기관 수 (date, ticker, n_holders). 수집 경로 확인 전까지는 없음."""
    p = M / "short_holder.parquet"
    if not p.exists():
        return None
    h = pd.read_parquet(p)
    h["date"] = pd.to_datetime(h["date"])
    h["ticker"] = h["ticker"].astype(str).str.zfill(6)
    return _wide(h, "n_holders", dates, tickers).ffill(limit=5).shift(S.LAG_BALANCE)


def market_alert(dates, bal_k, bal_pct, bal_chg5, short_val, tval, lend_rep,
                 mask=None, in600=None, ret1=None, loss_rate=None, loss_val=None, bal_val=None):
    """시장 집단 커버링 경보 5개 조건 (m_min_signals개 이상이면 on). (mk, 숏 쏠림 바스켓 bool 표) 반환."""
    mk = pd.DataFrame(index=dates)
    # M1: 잔고 비중 상위 50 중 5일간 잔고 감소 비율
    top = bal_pct.rank(axis=1, ascending=False) <= T["m1_topn"]
    dec = (bal_chg5 < 0) & top
    mk["m1_share"] = dec.sum(axis=1) / top.sum(axis=1).replace(0, np.nan)
    mk["m1"] = mk["m1_share"] >= T["m1_share"]
    # M2: 시장 공매도 거래 비중 급락
    r = short_val.sum(axis=1, min_count=1) / tval.sum(axis=1, min_count=1)
    mk["short_ratio"] = r
    mk["m2"] = r.rolling(5, min_periods=3).mean() < T["m2_ratio"] * r.rolling(20, min_periods=10).mean()
    # M3: 대차 상환 합계 급증
    rs = lend_rep.sum(axis=1, min_count=50)
    mk["repay_sum"] = rs
    mk["m3"] = rs / rs.rolling(20, min_periods=10).mean().shift(1) >= T["m3_surge"]
    # M4: Reflex 하락 단계에서 전환 또는 Momentum 급반등
    rh, defs = sio.reflex_history()
    if not rh.empty:
        rh = rh.drop_duplicates("date").set_index("date").reindex(dates, method="ffill")
        down = rh["stage"].map(lambda s: (defs or {}).get(str(int(s)) if pd.notna(s) else "", {}).get("phase") == "down")
        down = down.astype(bool)
        left_down = down.shift(1, fill_value=False) & ~down & rh["stage"].notna()
        mk["reflex_stage"] = rh["stage"]
        mk["reflex_M"] = rh["M"]
        mk["m4"] = left_down.rolling(5, min_periods=1).max().astype(bool) | \
            ((rh["M"] - rh["M"].shift(5)) >= T["m4_m_jump"])
    else:
        mk["m4"] = False
    # M5: 동반 커버링 — 숏이 몰린 종목(채점 대상 중 잔고 비중 상위 N, 그날 알 수 있던 잔고 기준)이
    # 이유 없이 같이 오르는 날. 바스켓 동일가중 수익률 − semon 600 동일가중 수익률.
    crowded = pd.DataFrame(False, index=dates, columns=bal_pct.columns)
    if mask is not None and ret1 is not None:
        crowded = (bal_pct.where(mask).rank(axis=1, ascending=False) <= T["m5_topn"]) & mask
        r = ret1.clip(-0.3, 0.3)
        bk = r.where(crowded).mean(axis=1)
        mret = r.where(in600).mean(axis=1)
        ex1 = bk - mret
        w = T["m5_window"]
        sd = ex1.rolling(w, min_periods=w // 2).std().shift(1)
        ex3 = ex1.rolling(3, min_periods=3).sum()
        mk["basket_ret"], mk["mkt_ret"], mk["basket_ex1"], mk["basket_ex3"] = bk, mret, ex1, ex3
        mk["basket_z1"] = ex1 / sd
        mk["basket_z3"] = ex3 / (sd * np.sqrt(3))
        mk["basket_up_share"] = (r > 0).where(crowded).sum(axis=1) / crowded.sum(axis=1).replace(0, np.nan)
        mk["m5"] = (mk["basket_z1"] >= T["m5_z"]) | (mk["basket_z3"] >= T["m5_z"])
        # 숏 평가손실 시장 합계 (채점 대상)
        bv = bal_val.where(mask)
        mk["loss_share"] = bv.where(loss_rate > 0).sum(axis=1) / bv.sum(axis=1).replace(0, np.nan)
        mk["loss_rate_w"] = (loss_rate.where(mask) * bv).sum(axis=1) / bv.where(loss_rate.notna()).sum(axis=1).replace(0, np.nan)
        mk["loss_val_sum"] = loss_val.where(mask & (loss_val > 0)).sum(axis=1, min_count=1)
        mk["profit_val_sum"] = -loss_val.where(mask & (loss_val < 0)).sum(axis=1, min_count=1)
    else:
        mk["m5"] = False
    conds = ["m1", "m2", "m3", "m4", "m5"]
    for c in conds:
        mk[c] = mk[c].fillna(False).astype(bool)
    mk["n"] = mk[conds].sum(axis=1)
    mk["on"] = mk["n"] >= T["m_min_signals"]
    return mk, crowded


def _attach_names(panel, uni):
    names = {}
    p = M / "names.parquet"
    if p.exists():
        n = pd.read_parquet(p)
        names.update(dict(zip(n["ticker"].astype(str).str.zfill(6), n["name"])))
    names.update(dict(zip(uni["ticker"], uni["name"])))
    secmap = sio.sector_map()
    secmap.update(dict(zip(uni["ticker"], uni["sector"])))
    panel["name"] = panel["ticker"].map(names).fillna(panel["ticker"])
    panel["sector"] = panel["ticker"].map(secmap).fillna("기타")
    return panel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=S.START_DEFAULT)
    a = ap.parse_args()
    build(a.since)


if __name__ == "__main__":
    main()
