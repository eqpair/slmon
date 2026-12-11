"""수집 파싱 시험: 서버에서 확인한 pykrx·KIS 응답 모양(2026-12-11)을 흉내 내 파싱만 확인."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect  # noqa: E402


class FakeStock:
    def get_shorting_volume_by_ticker(self, d, market):
        return pd.DataFrame({"공매도": [2451, 2], "매수": [74668, 24133], "비중": [3.28, 0.01]},
                            index=pd.Index(["095570", "006840"], name="티커"))

    def get_shorting_value_by_ticker(self, d, market):
        return pd.DataFrame({"공매도": [1.0e7, 2.0e4], "매수": [3.0e8, 1.0e8], "비중": [3.3, 0.02]},
                            index=pd.Index(["095570", "006840"], name="티커"))

    def get_shorting_balance_by_ticker(self, d, market):
        return pd.DataFrame({"공매도잔고": [107990, 0], "상장주식수": [45252759, 13247561],
                             "공매도금액": [461657250, 0], "시가총액": [1.93e11, 1.2e11], "비중": [0.24, 0.0]},
                            index=pd.Index(["095570", "006840"], name="티커"))


def test_trade_raw():
    raw = pd.DataFrame({"ISU_CD": ["095570"], "ISU_ABBRV": ["AJ네트웍스"], "SECUGRP_NM": ["주권"],
                        "CVSRTSELL_TRDVOL": ["2,451"], "UPTICKRULE_APPL_TRDVOL": ["1,874"], "UPTICKRULE_EXCPT_TRDVOL": ["577"],
                        "ACC_TRDVOL": ["74,668"], "TRDVOL_WT": ["3.28"], "CVSRTSELL_TRDVAL": ["10,556,335"],
                        "UPTICKRULE_APPL_TRDVAL": ["8,075,235"], "UPTICKRULE_EXCPT_TRDVAL": ["2,481,100"],
                        "ACC_TRDVAL": ["321,320,358"], "TRDVAL_WT": ["3.29"]})
    import types
    mod = types.ModuleType("core")
    mod.개별종목_공매도_거래_전종목 = lambda: types.SimpleNamespace(fetch=lambda d, m, g: raw.copy())
    sys.modules["pykrx.website.krx.market.core"] = mod
    collect.time.sleep = lambda s: None
    df = collect._fetch_trade(FakeStock(), "20261210")
    del sys.modules["pykrx.website.krx.market.core"]
    r = df.iloc[0]
    assert r.short_vol == 2451 and r.short_vol_up == 1874 and r.short_vol_ex == 577 and r.val == 321320358


def test_trade():
    collect.time.sleep = lambda s: None
    collect._raw_trade = lambda mkt, d: None
    df = collect._fetch_trade(FakeStock(), "20261210")
    assert list(df.columns) == collect.TRADE_COLS
    assert len(df) == 4 and df.loc[0, "short_vol"] == 2451 and df.loc[0, "vol"] == 74668


def test_balance():
    df = collect._fetch_balance(FakeStock(), "20261208")
    assert df.loc[0, "bal_qty"] == 107990 and df.loc[0, "shares"] == 45252759


def test_lending():
    row = {"bsop_date": "20261210", "stck_prpr": "186900.00", "acml_vol": "25155133", "new_stcn": "1083034",
           "rdmp_stcn": "2331716", "prdy_rmnd_vrss": "-1248682", "rmnd_stcn": "81881421", "rmnd_amt": "15303637"}

    class R:
        def json(self):
            return {"rt_cd": "0", "msg1": "정상처리 되었습니다.", "output1": [row]}
    collect.requests.get = lambda *a, **k: R()
    df = collect._fetch_lending("x", {}, "005930", pd.Timestamp("2026-12-01"), pd.Timestamp("2026-12-10"))
    assert df.loc[0, "lend_repay"] == 2331716 and df.loc[0, "lend_bal"] == 81881421


if __name__ == "__main__":
    test_trade_raw(); test_trade(); test_balance(); test_lending()
    print("ok")
