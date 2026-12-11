#!/usr/bin/env python3
"""
collect.py — 원천 데이터 수집 (대차현황 MASTER)

저장 위치: data/master/
  short_trade/YYYY.parquet   종목별 공매도 거래 (date, ticker, mkt, short_vol, short_val, vol, val,
                             short_vol_up/_ex, short_val_up/_ex = 업틱룰 적용 / 예외(차익·헤지))  KRX, 당일 저녁
  short_balance/YYYY.parquet 종목별 공매도 순보유잔고 (date, ticker, mkt, bal_qty, shares, bal_val, cap) KRX, T+2
  short_investor.parquet     시장별 투자자 공매도 거래대금 (date, mkt, inst, retail, foreign, etc, total)
  lending/YYYY.parquet       종목별 대차 (date, ticker, lend_new, lend_repay, lend_bal, lend_bal_chg, lend_amt_mil) KIS, T+1
  names.parquet              종목명 (ticker, name, mkt)

사용법:
  python collect.py trade    [--start YYYY-MM-DD] [--end YYYY-MM-DD]   # 이어받기 지원
  python collect.py balance  [--start ...] [--end ...]
  python collect.py investor [--start ...] [--end ...]
  python collect.py lending  [--start ...] [--end ...] [--tickers 005930,086520]
  python collect.py names
  python collect.py daily                     # cron용: 최근 거래일만
  python collect.py probe                     # 읽기 전용 점검: 원천 응답 컬럼 확인 (저장 안 함)
  python collect.py status                    # 수집 현황

KRX 호출은 날짜 사이 대기, 연속 실패 시 중단(semon과 같은 방식). semon 배치(18:30)와 겹치지 않게 20:40에 돈다.
"""
import argparse
import asyncio
import json
import time
from datetime import timedelta

import pandas as pd
import requests

import settings as S
import semon_io as sio
from common import (log, atomic_parquet, read_years, write_years, existing_dates,
                    ymd, last_closed_day, recent_weekdays)

M = S.MASTER
TRADE_DIR = M / "short_trade"
BAL_DIR = M / "short_balance"
LEND_DIR = M / "lending"
INVESTOR = M / "short_investor.parquet"
NAMES = M / "names.parquet"
SKIP = M / "skip.json"


def _skip_load():
    return json.loads(SKIP.read_text()) if SKIP.exists() else {}


def _skip_save(s):
    SKIP.parent.mkdir(parents=True, exist_ok=True)
    SKIP.write_text(json.dumps(s, indent=0, sort_keys=True))


def _retry(fn, *a, **k):
    for attempt in range(3):
        try:
            return fn(*a, **k)
        except Exception as e:
            log(f"재시도 {attempt + 1} — {getattr(fn, '__name__', fn)} {a} {e!r}"[:220])
            time.sleep(3 * (attempt + 1))
    return None


# ── KRX: 종목별 공매도 거래 ─────────────────────────────────────────
RAW_MKT = {"KOSPI": "STK", "KOSDAQ": "KSQ"}
RAW_COLS = {"ISU_CD": "ticker", "CVSRTSELL_TRDVOL": "short_vol", "UPTICKRULE_APPL_TRDVOL": "short_vol_up",
            "UPTICKRULE_EXCPT_TRDVOL": "short_vol_ex", "ACC_TRDVOL": "vol", "CVSRTSELL_TRDVAL": "short_val",
            "UPTICKRULE_APPL_TRDVAL": "short_val_up", "UPTICKRULE_EXCPT_TRDVAL": "short_val_ex", "ACC_TRDVAL": "val"}
TRADE_COLS = ["date", "ticker", "mkt", "short_vol", "short_val", "vol", "val",
              "short_vol_up", "short_val_up", "short_vol_ex", "short_val_ex"]


def _raw_trade(mkt, d):
    """KRX 원본(MDCSTAT30101): 한 번에 수량·금액과 업틱룰 적용/예외(차익·헤지) 구분까지 (서버 확인 2026-12-11)."""
    from pykrx.website.krx.market.core import 개별종목_공매도_거래_전종목
    raw = 개별종목_공매도_거래_전종목().fetch(d, RAW_MKT[mkt], ["STMFRTSCIFDRFS"])
    if raw is None or raw.empty or "CVSRTSELL_TRDVOL" not in raw.columns:
        return None
    df = raw[[c for c in RAW_COLS if c in raw.columns]].rename(columns=RAW_COLS)
    for c in df.columns:
        if c != "ticker":
            df[c] = pd.to_numeric(df[c].astype(str).str.replace(",", "", regex=False), errors="coerce")
    df["ticker"] = df["ticker"].astype(str).str.zfill(6)
    return df


def _pykrx_trade(stock, mkt, d):
    """예비 경로: pykrx 함수 (업틱룰 구분 없음). 컬럼: 공매도 / 매수(=그날 전체 거래) / 비중."""
    v = _retry(stock.get_shorting_volume_by_ticker, d, market=mkt)
    time.sleep(0.3)
    a = _retry(stock.get_shorting_value_by_ticker, d, market=mkt)
    if v is None or a is None or v.empty or a.empty or "공매도" not in v.columns:
        return None
    df = pd.DataFrame({"short_vol": v["공매도"], "vol": v["매수"],
                       "short_val": a["공매도"].reindex(v.index), "val": a["매수"].reindex(v.index)})
    df.index.name = "ticker"
    return df.reset_index()


def _fetch_trade(stock, d):
    frames = []
    for mkt in S.MARKETS:
        df = _retry(_raw_trade, mkt, d)
        if df is None:
            df = _pykrx_trade(stock, mkt, d)
        time.sleep(0.3)
        if df is None or df.empty:
            return None
        df["mkt"] = mkt
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    if out[["short_vol", "vol"]].sum().sum() == 0:
        return None
    out["date"] = pd.Timestamp(d)
    for c in TRADE_COLS:
        if c not in out:
            out[c] = float("nan")
    return out[TRADE_COLS]


# ── KRX: 종목별 공매도 순보유잔고 (T+2) ──────────────────────────────
def _fetch_balance(stock, d):
    frames = []
    for mkt in S.MARKETS:
        b = _retry(stock.get_shorting_balance_by_ticker, d, market=mkt)
        time.sleep(0.3)
        if b is None or b.empty or "공매도잔고" not in b.columns:
            return None
        df = b.rename(columns={"공매도잔고": "bal_qty", "상장주식수": "shares",
                               "공매도금액": "bal_val", "시가총액": "cap"})
        df = df[["bal_qty", "shares", "bal_val", "cap"]].copy()
        df.index.name = "ticker"
        df = df.reset_index()
        df["mkt"] = mkt
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    if out["bal_qty"].sum() == 0:
        return None
    out["date"] = pd.Timestamp(d)
    return out[["date", "ticker", "mkt", "bal_qty", "shares", "bal_val", "cap"]]


def _collect_krx(kind, fetch, d_dir, days, record_skip):
    stock = sio.krx_stock()
    have, skip = existing_dates(d_dir), _skip_load()
    skip_k = set(skip.get(kind, []))
    todo = [d for d in days if d not in have and d not in skip_k]
    log(f"{kind}: 대상 {len(days)}일 / 수집 필요 {len(todo)}일")
    buf, got, fails, pending = [], 0, 0, []
    for i, d in enumerate(todo, 1):
        df = fetch(stock, d)
        if df is None:
            fails += 1
            pending.append(d)
            log(f"{kind}: {d} 데이터 없음")
            if fails >= S.KRX_MAX_FAIL_STREAK:
                # 연속 실패는 차단·로그인 문제일 수 있으니 건너뜀 목록에 남기지 않음 (다시 실행하면 재시도)
                log(f"{kind}: 연속 {fails}회 실패 — 중단 (KRX 차단·로그인 확인 후 같은 명령 다시 실행)")
                break
            continue
        if record_skip:
            skip_k.update(pending)      # 앞뒤로 성공한 사이의 단발 실패만 '데이터 없는 날'로 기록
        pending, fails = [], 0
        buf.append(df)
        got += 1
        if len(buf) >= 20:
            write_years(pd.concat(buf, ignore_index=True), d_dir)
            buf.clear()
            skip[kind] = sorted(skip_k)
            _skip_save(skip)
            log(f"{kind}: {i}/{len(todo)} ({d})")
        time.sleep(S.KRX_PAUSE)
    if buf:
        write_years(pd.concat(buf, ignore_index=True), d_dir)
    skip[kind] = sorted(skip_k)
    _skip_save(skip)
    log(f"{kind}: 완료 — 신규 {got}일")
    return got


def cmd_trade(start=None, end=None, recent=False):
    if recent:
        days, rec = recent_weekdays(10), False
    else:
        days, rec = sio.trading_days(start or S.START_DEFAULT, end or last_closed_day()), True
    return _collect_krx("trade", _fetch_trade, TRADE_DIR, days, rec)


def cmd_balance(start=None, end=None, recent=False):
    if recent:
        # T+2 공시 — 최근 날짜는 아직 없을 수 있으니 skip에 기록하지 않음
        days, rec = recent_weekdays(12), False
    else:
        days = sio.trading_days(start or S.START_DEFAULT, end or last_closed_day())
        days, rec = (days[:-S.LAG_BALANCE] if len(days) > S.LAG_BALANCE else []), True
    return _collect_krx("balance", _fetch_balance, BAL_DIR, days, rec)


# ── KRX: 시장별 투자자 공매도 거래대금 ───────────────────────────────
def cmd_investor(start=None, end=None, recent=False):
    stock = sio.krx_stock()
    end = pd.Timestamp(end or last_closed_day())
    if recent:
        start = end - timedelta(days=20)
    elif start is None and INVESTOR.exists():
        start = pd.read_parquet(INVESTOR, columns=["date"])["date"].max() - timedelta(days=7)
    start = pd.Timestamp(start or S.START_DEFAULT)
    cols = {"기관": "inst", "개인": "retail", "외국인": "foreign", "기타": "etc", "합계": "total"}
    frames = []
    for s in pd.date_range(start, end, freq="365D"):
        e = min(s + timedelta(days=364), end)
        for mkt in S.MARKETS:
            df = _retry(stock.get_shorting_investor_value_by_date, ymd(s), ymd(e), market=mkt)
            time.sleep(S.KRX_PAUSE)
            if df is None or df.empty:
                log(f"investor: {mkt} {s:%Y-%m-%d}~{e:%Y-%m-%d} 데이터 없음")
                continue
            df = df.rename(columns=cols)
            df = df[[c for c in cols.values() if c in df.columns]]
            df.index.name = "date"
            df = df.reset_index()
            df["date"] = pd.to_datetime(df["date"])
            df["mkt"] = mkt
            frames.append(df)
    if not frames:
        log("investor: 신규 없음")
        return 0
    new = pd.concat(frames, ignore_index=True)
    if INVESTOR.exists():
        new = pd.concat([pd.read_parquet(INVESTOR), new], ignore_index=True)
    new = new.drop_duplicates(["date", "mkt"], keep="last").sort_values(["date", "mkt"]).reset_index(drop=True)
    atomic_parquet(new, INVESTOR)
    log(f"investor: 완료 — {len(new)}행")
    return len(frames)


# ── KRX: 종목명 ─────────────────────────────────────────────────────
def cmd_names():
    stock = sio.krx_stock()
    d = ymd(last_closed_day())
    rows = []
    for mkt in S.MARKETS:
        tick = _retry(stock.get_market_ticker_list, d, market=mkt) or []
        for t in tick:
            try:
                rows.append((t, stock.get_market_ticker_name(t), mkt))
            except Exception:
                rows.append((t, None, mkt))
    if not rows:
        log("names: 실패")
        return
    df = pd.DataFrame(rows, columns=["ticker", "name", "mkt"])
    if NAMES.exists():
        old = pd.read_parquet(NAMES)
        df = pd.concat([old, df], ignore_index=True).drop_duplicates("ticker", keep="last")
    atomic_parquet(df.reset_index(drop=True), NAMES)
    log(f"names: {len(df)}종목")


# ── KIS: 종목별 대차 체결·상환·잔고 (T+1) ────────────────────────────
LEND_PATH = "/uapi/domestic-stock/v1/quotations/daily-loan-trans"
LEND_TR = "HHPST074500C0"


def _f(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _kis_session():
    ka = sio.kis()
    tok = asyncio.run(ka.get_access_token())
    h = {"authorization": f"Bearer {tok}", "appkey": ka.APP_KEY, "appsecret": ka.APP_SECRET,
         "tr_id": LEND_TR, "custtype": "P", "content-type": "application/json; charset=utf-8"}
    return ka.BASE_URL, h


def _fetch_lending(base, h, ticker, s, e):
    """한 종목·한 구간. 서버 확인(2026-12-11): 120일 요청에 82행 전부 옴 → 90일씩 나눠 페이지 넘김 불필요."""
    params = {"MRKT_DIV_CLS_CODE": "3", "MKSC_SHRN_ISCD": ticker,
              "START_DATE": ymd(s), "END_DATE": ymd(e), "CTS": ""}
    for attempt in range(3):
        try:
            r = requests.get(base + LEND_PATH, headers=h, params=params, timeout=15)
            j = r.json()
            if j.get("rt_cd") != "0":
                msg = j.get("msg1", "")
                if "초당" in msg or "EGW00201" in str(j.get("msg_cd")):
                    time.sleep(1.0)
                    continue
                return None
            rows = j.get("output1") or []
            out = [{"date": pd.Timestamp(x["bsop_date"]), "ticker": ticker,
                    "lend_new": _f(x.get("new_stcn")), "lend_repay": _f(x.get("rdmp_stcn")),
                    "lend_bal": _f(x.get("rmnd_stcn")), "lend_bal_chg": _f(x.get("prdy_rmnd_vrss")),
                    "lend_amt_mil": _f(x.get("rmnd_amt"))}
                   for x in rows if x.get("bsop_date")]
            return pd.DataFrame(out)
        except Exception as ex:
            log(f"lending {ticker} 재시도 {attempt + 1}: {ex!r}"[:200])
            time.sleep(2 * (attempt + 1))
    return None


def lending_tickers():
    """semon 600 + 공매도 잔고 비중 상위 N."""
    u = set(sio.universe()["ticker"])
    bal = read_years(BAL_DIR, cols=["date", "ticker", "bal_qty", "shares"])
    if not bal.empty:
        last = bal[bal["date"] == bal["date"].max()].copy()
        last["bal_pct"] = last["bal_qty"] / last["shares"]
        u |= set(last.nlargest(S.LENDING_EXTRA_TOP, "bal_pct")["ticker"])
    return sorted(u)


def cmd_lending(start=None, end=None, recent=False, tickers=None):
    tickers = tickers or lending_tickers()
    if not tickers:
        log("lending: 대상 종목 없음 (semon sectors_krx.json 확인)")
        return 0
    end = pd.Timestamp(end or last_closed_day())
    have = read_years(LEND_DIR, cols=["date", "ticker"])
    span = have.groupby("ticker")["date"].agg(["min", "max"]) if not have.empty else pd.DataFrame()
    base, h = _kis_session()
    log(f"lending: {len(tickers)}종목")
    buf, calls, got = [], 0, 0
    for i, t in enumerate(tickers, 1):
        if recent:
            windows = [(end - timedelta(days=14), end)]
        else:
            s0 = pd.Timestamp(start or S.START_DEFAULT)
            ranges = []
            if t in span.index:
                lo, hi = span.loc[t, "min"], span.loc[t, "max"]
                if s0 < lo:
                    ranges.append((s0, lo - timedelta(days=1)))
                if hi < end:
                    ranges.append((hi + timedelta(days=1), end))
            else:
                ranges.append((s0, end))
            windows = []
            for a, b in ranges:
                cur = a
                while cur <= b:
                    windows.append((cur, min(cur + timedelta(days=S.LEND_WINDOW_DAYS - 1), b)))
                    cur += timedelta(days=S.LEND_WINDOW_DAYS)
        for a, b in windows:
            df = _fetch_lending(base, h, t, a, b)
            calls += 1
            time.sleep(S.KIS_PAUSE)
            if df is not None and not df.empty:
                buf.append(df)
                got += len(df)
        if len(buf) >= 200 or i == len(tickers):
            if buf:
                write_years(pd.concat(buf, ignore_index=True), LEND_DIR)
                buf.clear()
            log(f"lending: {i}/{len(tickers)} 종목, 호출 {calls}, 행 {got}")
    return got


# ── 점검 (읽기 전용) ─────────────────────────────────────────────────
def cmd_probe():
    """저장하지 않고 원천 응답 모양만 출력. 업틱룰 예외 구분 컬럼, KIS 긴 구간 응답 수 확인용."""
    stock = sio.krx_stock()
    d = ymd(last_closed_day())
    print("\n[1] pykrx 공매도 거래 원본 (KRX MDCSTAT30101) 컬럼")
    try:
        from pykrx.website.krx.market.core import 개별종목_공매도_거래_전종목
        raw = 개별종목_공매도_거래_전종목().fetch(d, "STK", ["STMFRTSCIFDRFS"])
        print("cols:", list(raw.columns))
        print(raw.head(3).to_string())
    except Exception as e:
        print("ERROR", repr(e)[:300])
    print("\n[2] pykrx 공매도 거래대금 컬럼")
    try:
        a = stock.get_shorting_value_by_ticker(d, market="KOSPI")
        print("cols:", list(a.columns)); print(a.head(3).to_string())
    except Exception as e:
        print("ERROR", repr(e)[:300])
    print("\n[3] KIS 대차 120일 한 번에 (페이지 제한 확인)")
    try:
        base, h = _kis_session()
        e = pd.Timestamp(last_closed_day())
        df = _fetch_lending(base, h, "005930", e - timedelta(days=120), e)
        print("rows:", None if df is None else len(df),
              "| 기간:", None if df is None or df.empty else (df.date.min().date(), df.date.max().date()))
    except Exception as ex:
        print("ERROR", repr(ex)[:300])


def cmd_status():
    for name, d in (("short_trade", TRADE_DIR), ("short_balance", BAL_DIR), ("lending", LEND_DIR)):
        df = read_years(d, cols=["date", "ticker"])
        if df.empty:
            print(f"{name:14s} 없음")
            continue
        print(f"{name:14s} {df.date.min().date()} ~ {df.date.max().date()} | {df.date.nunique()}일 | "
              f"종목 {df.ticker.nunique()} | 행 {len(df):,}")
    if INVESTOR.exists():
        iv = pd.read_parquet(INVESTOR)
        print(f"{'short_investor':14s} {iv.date.min().date()} ~ {iv.date.max().date()} | {len(iv)}행")
    print(f"{'names':14s} {len(pd.read_parquet(NAMES)) if NAMES.exists() else '없음'}")


def cmd_daily():
    cmd_trade(recent=True)
    cmd_balance(recent=True)
    cmd_investor(recent=True)
    if not NAMES.exists() or (time.time() - NAMES.stat().st_mtime) > 6 * 86400:
        cmd_names()
    try:
        cmd_lending(recent=True)
    except Exception as e:
        log(f"lending 실패 (KIS): {e!r}"[:300])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["trade", "balance", "investor", "lending", "names", "daily", "probe", "status"])
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--tickers", help="쉼표로 구분 (lending만)")
    a = ap.parse_args()
    if a.cmd == "daily":
        cmd_daily()
    elif a.cmd == "lending":
        cmd_lending(a.start, a.end, tickers=a.tickers.split(",") if a.tickers else None)
    elif a.cmd in ("names", "probe", "status"):
        {"names": cmd_names, "probe": cmd_probe, "status": cmd_status}[a.cmd]()
    else:
        {"trade": cmd_trade, "balance": cmd_balance, "investor": cmd_investor}[a.cmd](a.start, a.end)


if __name__ == "__main__":
    main()
