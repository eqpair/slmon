"""
settings.py — slmon 경로와 기준값 (한 곳에 모음)

모든 숫자 기준은 임시값입니다. 과거 사례 검증(backtest.py) 결과로 다시 정합니다.
서버에서 바꾸고 싶으면 이 파일을 고치지 말고 같은 폴더에 settings_local.json을 두세요.
  예) {"T": {"watch_fuel_min": 75}, "SEMON_DIR": "/home/ubuntu/semon"}
settings_local.json은 git에 올라가지 않습니다.
"""
import json
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent

# ── 경로 ────────────────────────────────────────────────────────────
# semon은 읽기 전용으로만 참조합니다 (파일을 쓰거나 고치지 않음).
SEMON_DIR = Path(os.environ.get("SEMON_DIR", str(Path.home() / "semon")))
DATA = Path(os.environ.get("SLMON_DATA", str(BASE / "data")))
MASTER = DATA / "master"          # 원천 데이터 (대차현황 MASTER)
DERIVED = DATA / "derived"        # 계산 결과 (panel.parquet 등)
OUT_DIR = Path(os.environ.get("SLMON_OUT", str(BASE / "docs" / "data")))
OUT_JSON = OUT_DIR / "slmon.json"
BACKTEST_JSON = OUT_DIR / "backtest.json"
LEDGER = DATA / "ledger" / "long_ledger.parquet"   # 롱 진입 후보 실제 기록 (지우지 말 것)
LEDGER_JSON = OUT_DIR / "ledger.json"

# ── 수집 ────────────────────────────────────────────────────────────
START_DEFAULT = "2025-03-31"      # 공매도 전면 재개일. 금지 이전 백필은 --start로 지정
BAN_PERIODS = [("2020-03-16", "2021-05-02"),   # 코로나 금지 (대형주 외 전면 금지)
               ("2023-11-06", "2025-03-30")]   # 전면 금지
MARKETS = ("KOSPI", "KOSDAQ")
KRX_PAUSE = 1.2                   # KRX 날짜 사이 대기(초)
KRX_MAX_FAIL_STREAK = 5           # 연속 실패 시 중단 (차단 상태에서 계속 두드리지 않음)
KIS_PAUSE = 0.08                  # KIS 호출 간격(초) — 초당 20건 제한 아래
LENDING_EXTRA_TOP = 300           # 대차 수집: semon 600 + 잔고 비중 상위 N종목
LEND_WINDOW_DAYS = 90             # KIS 대차 한 번에 요청하는 기간 (120일 = 82행 정상 확인)

# 데이터가 알려지는 시점 (거래일 기준 지연). 신호 계산은 "그날 저녁에 실제로 알 수 있었던 값"만 씁니다.
LAG_BALANCE = 2                   # 공매도 잔고 T+2
LAG_LENDING = 1                   # 대차 체결·상환 T+1

# ── 기준값 (모두 임시) ───────────────────────────────────────────────
T = {
    # 채점 대상
    "min_bal_pct": 0.001,         # 잔고 비중 0.1% 미만은 채점 안 함 (KRX 보고 기준 때문에 작은 잔고는 0)
    "min_base_bal_pct": 0.0002,   # 잔고 변화율의 기준 잔고 최소치 (그 아래면 변화율 계산 안 함)
    "extra_top_bal": 300,         # semon 600 밖에서 잔고 비중 상위 N종목 추가
    "extra_min_cap": 50e9,        # 추가 종목 최소 시총 500억
    "extra_min_value20": 1e9,     # 추가 종목 최소 20일 평균 거래대금 10억

    # 연료 (SI)
    "dtc_window": 14,             # days to cover 평균 거래량 기간 (short1 화이트보드 14일)
    "bal_chg_window": 20,         # 잔고 증가 기간
    "cost_window": 60,            # 숏 평균단가 추정 기간
    "breakeven_band": 0.05,       # 손익분기 근접: 현재가 위 5% 안
    "otm_max_window": 20,         # 손실 중 숏 비율의 최댓값 기간
    "turnover_window": 5,
    "lend_vol_window": 250,       # 대차잔고 변동성 기간 (최소 60일)
    "arb_cap_rank": 50,           # 시총 상위 50: 차익·헤지성 공매도 의심
    "arb_penalty": 0.8,
    "exempt_share_max": 0.5,      # 20일 공매도 중 업틱룰 예외(차익·헤지) 비중이 50% 넘으면 비정보성 의심
    "exempt_window": 20,

    # 커버링 (CA)
    "c1_days": 4,                 # 최근 5일 중 상환 > 신규 일수
    "c2_surge": 3.0,              # 상환 / 20일 평균
    "c2_lookback": 3,             # 최근 3일 중 하루라도
    "c3_bal_chg5": -0.05,         # 잔고 5일 변화
    "c4_dsir": 0.0005,            # 5일 ΔSIR (상장주식수 대비 0.05%p)
    "c5_ratio": 0.7,              # 5일 공매도 비중 < 20일 평균 × 0.7
    "cover_min_signals": 2,       # 위 5개 중 몇 개면 커버링 진행
    "info_abs_ret5": 0.03,        # 정보성 커버: 5일 수익률 ±3% 안
    "profit_loss_rate": -0.05,    # 이익 실현 커버: 숏 평가손실률 -5% 미만(=5% 넘게 이익)

    # 스퀴즈
    "s1_ret5": 0.10,              # 5일 +10%
    "s1_sigma": 3.0,              # 또는 3일 수익률이 60일 변동성의 3σ
    "sigma_window": 60,
    "s2_vol_ratio": 2.0,          # 5일 평균 거래량 / 20일 평균

    # 연료 점수에 넣는 항목 (v0.3, 2026-12-11 research.py: 2025년에서 고르고 2026년에서 확인)
    # 잔고 증가(F3)·손익분기 근접(F7)·유동성 낮음(F8)은 반대로 나와 점수에서 뺌 (표시만)
    "fuel_items": ["F1_si", "F2_dtc", "F4_loss", "F5_otm", "F9_lend", "F10_lendvol", "F11_holders"],
    "fuel_flip": ["F10_lendvol"],  # 대차 변동성은 낮을수록 가점 (실데이터에서 반대 방향)

    # 목록
    "watch_fuel_min": 80,         # 감시: 연료 상위 20% + 숏 평가손실 > 0
    "ign_fuel_min": 70,           # 점화: 연료 상위 30%
    "ign_ret5": 0.03,             #       5일 +3% 넘게 오르기 시작
    "ign_vol_ratio": 1.3,         #       거래량 5일/20일 1.3배
    "ign_min_cover": 1,           #       커버링 신호 1개 이상, 급등(S1) 전
    "live_fuel_min": 70,
    "small_cap": 3e11,            # 시총 3천억 미만 진행 중은 이후 20일 -5.7% (주의 표시)
    "list_max": 40,
    # Long Setup (v0.5, 롱 진입 후보): 점화 + 공매도 잔고 5일 감소 + 유동성(semon 600)
    # entry_research.py: 2025·2026 두 기간 모두 시장 대비 초과(20일 +0.7%/+1.3%)였던 유일한 조합
    "long_bal_chg5_max": 0.0,
    "long_in600": True,
    # 2026-12-17 실데이터(손절 -10%·20일): 시총 5천억+ 시장 대비 +0.6%/+1.7%, 1조+ +0.1%/+1.3%, 2조+ 2026년 -1.4%
    "long_min_cap": 5e11,
    # 스퀴즈형 매매 규칙 (종가 기준): 목표 +tp 또는 손절 sl 또는 최대 hold일 (entry_research.py --exits 로 고름)
    # 2026-12-17 실데이터: 목표가를 두면 큰 상승을 놓쳐 나빠짐. 목표 없음·손절 -10%·20일이 두 기간 모두 시장 대비 +0.7% / +3.3%
    "long_tp": None,
    "long_sl": -0.10,
    "long_hold": 20,

    # 촉매 (합계 최대 +30)
    "cat_earn_before": 5,         # 실적 발표 전 5거래일
    "cat_earn_after": 3,          # 실적 발표 후 3거래일
    "cat_target_days": 10,        # 목표가 상향 후 10거래일
    "cat_points": 10,
    "cat_max": 30,
    "market_bonus": 10,           # 시장 집단 커버링 국면 가산점

    # 시장 집단 커버링 경보 (4개 중 2개 이상)
    "m1_topn": 50,
    "m1_share": 0.5,
    "m2_ratio": 0.8,
    "m3_surge": 2.0,
    "m4_m_jump": 10.0,
    # M5 동반 커버링: 잔고 비중 상위 바스켓(동일가중)이 semon 600 평균보다 크게 오른 날
    "m5_topn": 50,
    "m5_z": 2.0,                  # 1일 또는 3일 초과수익이 직전 60일 초과수익 변동성의 2σ 이상
    "m5_window": 60,
    "m_min_signals": 2,           # M1~M5 중 이 개수 이상이면 집단 커버링 국면
    # 숏 평가손실 보강: 손실 한도 돌파 (숏 평균단가 대비 +15%를 최근 5일 안에 처음 넘음)
    "pain_loss": 0.15,
    "pain_window": 5,

    # 검증
    "label_sigma": 3.0,           # 3일 수익률 ≥ 3σ
    "label_follow_days": 5,       # 이후 5일 중
    "label_follow_min": 4,        # 4일 이상 상환 우위 또는 잔고 감소
    "eval_horizon": 20,           # 후보가 된 뒤 20거래일 안의 발생 여부
}

_local = BASE / "settings_local.json"
if _local.exists():
    _o = json.loads(_local.read_text(encoding="utf-8"))
    T.update(_o.get("T", {}))
    if "SEMON_DIR" in _o:
        SEMON_DIR = Path(_o["SEMON_DIR"])
