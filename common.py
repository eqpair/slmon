"""common.py — 로그, parquet 입출력, 거래일 도우미"""
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

import settings as S

KST = ZoneInfo("Asia/Seoul")


def log(*a):
    print(datetime.now(KST).strftime("%m-%d %H:%M:%S"), *a, flush=True)


def atomic_parquet(df, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp)
    os.replace(tmp, path)


def read_years(d: Path, cols=None, since=None):
    """연도별 parquet 폴더를 읽어 하나로. since(YYYY-MM-DD)가 있으면 그 해부터."""
    if not d.exists():
        return pd.DataFrame()
    files = sorted(f for f in d.glob("*.parquet") if f.stem.isdigit())
    if since:
        y0 = pd.Timestamp(since).year
        files = [f for f in files if int(f.stem) >= y0]
    fr = []
    for f in files:
        try:
            fr.append(pd.read_parquet(f, columns=cols))
        except Exception as e:
            log(f"{d.name}/{f.name} 읽기 실패 {e!r}")
    if not fr:
        return pd.DataFrame()
    out = pd.concat(fr, ignore_index=True)
    if "date" in out:
        out["date"] = pd.to_datetime(out["date"])
    if "ticker" in out:
        out["ticker"] = out["ticker"].astype(str).str.zfill(6)
    return out


def write_years(new: pd.DataFrame, d: Path, keys=("date", "ticker")):
    """연도별 parquet에 합쳐 쓰기 (같은 키는 새 값으로 덮어씀)."""
    if new is None or new.empty:
        return
    new = new.copy()
    new["date"] = pd.to_datetime(new["date"])
    for y, part in new.groupby(new["date"].dt.year):
        f = d / f"{y}.parquet"
        if f.exists():
            old = pd.read_parquet(f)
            old["date"] = pd.to_datetime(old["date"])
            part = pd.concat([old, part], ignore_index=True)
        part = (part.drop_duplicates(list(keys), keep="last")
                    .sort_values(list(keys)).reset_index(drop=True))
        atomic_parquet(part, f)


def existing_dates(d: Path):
    have = set()
    if not d.exists():
        return have
    for f in d.glob("*.parquet"):
        try:
            have.update(pd.Timestamp(x).strftime("%Y%m%d")
                        for x in pd.read_parquet(f, columns=["date"])["date"].unique())
        except Exception as e:
            log(f"{d.name}: {f.name} 읽기 실패 {e!r}")
    return have


def ymd(s):
    return pd.Timestamp(s).strftime("%Y%m%d")


def last_closed_day():
    """장 마감(15:40) 전이면 어제까지."""
    now = datetime.now(KST)
    d = now.date() if (now.hour, now.minute) >= (15, 40) else now.date() - timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def recent_weekdays(n=10):
    last = pd.Timestamp(last_closed_day())
    days, d = [], last
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return sorted(days)


def in_ban(dates):
    """공매도 금지 기간이면 True (Series/Index of Timestamp)."""
    dates = pd.to_datetime(pd.Series(dates))
    m = pd.Series(False, index=dates.index)
    for a, b in S.BAN_PERIODS:
        m |= (dates >= pd.Timestamp(a)) & (dates <= pd.Timestamp(b))
    return m.values
