"""
semon_io.py — semon 산출물 읽기 (읽기 전용)

slmon은 semon 파일을 읽기만 합니다. 파일이 없으면 빈 값으로 돌아가고,
그 항목은 계산에서 빠집니다(화면에 기준일과 함께 표시).
"""
import json
import sys

import pandas as pd

import settings as S
from common import log, read_years

SD = S.SEMON_DIR


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"semon 파일 읽기 실패 {path}: {e!r}")
        return None


def prices(since=None):
    """종가·거래량·거래대금·시총 (date, ticker, close, volume, value, chg, cap, mkt)."""
    df = read_years(SD / "data" / "reflex" / "krx", since=since)
    if df.empty:
        log("semon 가격 데이터 없음: data/reflex/krx")
    return df


def trading_days(start, end):
    """semon이 쌓은 KRX 실제 거래일. 없으면 평일."""
    days = set()
    d = SD / "data" / "reflex" / "krx"
    for f in sorted(d.glob("*.parquet")) if d.exists() else []:
        try:
            days.update(pd.read_parquet(f, columns=["date"])["date"].unique())
        except Exception as e:
            log(f"거래일: {f.name} 읽기 실패 {e!r}")
    idx = pd.DatetimeIndex(sorted(pd.to_datetime(list(days)))) if days else pd.bdate_range(start, end)
    idx = idx[(idx >= pd.Timestamp(start)) & (idx <= pd.Timestamp(end))]
    return [x.strftime("%Y%m%d") for x in idx]


def universe():
    """semon 600종목: ticker, name, sector."""
    sec = _json(SD / "data" / "sectors_krx.json") or {}
    rows = [(str(c).zfill(6), n, s) for s, items in sec.items() for c, n in items]
    return pd.DataFrame(rows, columns=["ticker", "name", "sector"]).drop_duplicates("ticker")


def sector_map():
    """전 종목 업종 {ticker: sector}."""
    m = _json(SD / "docs" / "data" / "sector_map.json") or {}
    return {str(k).zfill(6): v for k, v in m.items()}


def flow(since=None):
    """외국인·기관 순매수 거래대금 (date, ticker, foreign, inst)."""
    return read_years(SD / "data" / "stocks" / "flow", since=since)


def reflex_history():
    """Reflex 일별 (date, M, F, stage)."""
    r = _json(SD / "docs" / "data" / "reflex.json")
    if not r or not r.get("history"):
        return pd.DataFrame(columns=["date", "M", "F", "stage"]), None
    h = pd.DataFrame(r["history"]).rename(columns={"d": "date", "s": "stage"})
    h["date"] = pd.to_datetime(h["date"])
    return h[["date", "M", "F", "stage"]], r.get("stage_defs", {})


def earnings():
    """실적 발표일 (date, ticker)."""
    e = _json(SD / "docs" / "data" / "earnings.json") or {}
    rows = [(x["date"], str(x["code"]).zfill(6)) for x in e.get("earnings", []) if x.get("code")]
    df = pd.DataFrame(rows, columns=["date", "ticker"])
    df["date"] = pd.to_datetime(df["date"])
    return df.drop_duplicates()


def target_raises():
    """증권사 목표가 상향 (date, ticker). 같은 증권사의 직전 목표가보다 높아진 날."""
    p = SD / "data" / "consensus" / "opinions.parquet"
    if not p.exists():
        return pd.DataFrame(columns=["date", "ticker"])
    try:
        o = pd.read_parquet(p, columns=["date", "ticker", "broker", "target"])
    except Exception as e:
        log(f"consensus 읽기 실패 {e!r}")
        return pd.DataFrame(columns=["date", "ticker"])
    o["date"] = pd.to_datetime(o["date"])
    o["ticker"] = o["ticker"].astype(str).str.zfill(6)
    o = o.dropna(subset=["target"]).sort_values(["ticker", "broker", "date"])
    o["prev"] = o.groupby(["ticker", "broker"])["target"].shift(1)
    up = o[(o["prev"] > 0) & (o["target"] > o["prev"])]
    return up[["date", "ticker"]].drop_duplicates()


def kis():
    """semon의 kis_auth를 그대로 씀 (토큰 파일도 semon과 공유 → 토큰을 새로 발급하지 않음)."""
    if str(SD) not in sys.path:
        sys.path.insert(0, str(SD))
    import kis_auth  # noqa: E402
    return kis_auth


def krx_stock():
    """pykrx (KRX 로그인 정보는 ~/.krx_env)."""
    import os
    from pathlib import Path
    p = Path.home() / ".krx_env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    else:
        log("경고: ~/.krx_env 없음 — KRX 로그인 실패 가능")
    from pykrx import stock
    return stock
