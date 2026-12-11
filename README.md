# slmon — 숏커버링·숏스퀴즈 모니터 (한국 주식)

한국 주식에서 **숏스퀴즈 감시 후보**와 **손실 커버가 진행 중인 종목**을 매일 두 목록으로 뽑습니다.
설계 문서: [slmon 숏 모니터 설계 (v0.2)](https://claude.ai/artifact/4vh5o7Q8wJ3TJwizo9V2KS)

- semon과 별개 시스템입니다. semon 파일(가격, 업종, 수급, Reflex, 실적일, 목표가)은 **읽기만** 합니다.
- 숫자 기준은 모두 **임시값**입니다 (`settings.py`). 과거 사례 검증(`backtest.py`)으로 다시 정합니다.
- 참고용 지표이며 매매 신호가 아닙니다.

## 흐름

1. `collect.py` — 원천 수집 → `data/master/`
   - KRX(pykrx): 종목별 공매도 거래(당일), 공매도 순보유잔고(T+2), 시장별 투자자 공매도
   - KIS: 종목별 대차 신규·상환·잔고(T+1), semon 600 + 잔고 비중 상위 300
2. `metrics.py` — 연료(SI) 11개 항목, 커버링(CA) 5개 신호와 커버 성격, 스퀴즈 판정, 촉매, 시장 집단 커버링 경보 → `data/derived/panel.parquet`
3. `screen.py` — 오늘의 감시 후보·진행 중·커버링 목록 → `docs/data/slmon.json` (화면은 다음 단계)
4. `backtest.py` — 스퀴즈 발생 라벨로 목록이 실제로 맞았는지 검증

잔고는 2거래일, 대차는 1거래일 늦게 반영해서 "그날 저녁에 실제로 알 수 있었던 값"만 씁니다. 그래서 백테스트에 미래 정보가 섞이지 않습니다.

## 서버 설치 (semon 서버, 한 번만)

semon venv의 파이썬을 그대로 씁니다(pykrx, KRX 로그인 `~/.krx_env`, KIS 인증 `~/semon/.env`가 이미 있음).

```bash
cd ~ && git clone "$(git -C ~/semon remote get-url origin | sed 's/semon\(\.git\)\?$/slmon\1/')" slmon
cd ~/slmon && mkdir -p logs
~/semon/venv/bin/python3 collect.py probe      # 읽기 전용 점검 (저장 안 함)
```

## 과거 데이터 받기 (한 번만, 합쳐서 1~2시간)

semon 배치(18:30)와 겹치지 않는 시간에 돌려 주세요. 끊겨도 다시 실행하면 이어서 받습니다.

```bash
cd ~/slmon
nohup sh -c '~/semon/venv/bin/python3 collect.py trade; ~/semon/venv/bin/python3 collect.py balance; \
  ~/semon/venv/bin/python3 collect.py investor; ~/semon/venv/bin/python3 collect.py names; \
  ~/semon/venv/bin/python3 collect.py lending' > logs/backfill.log 2>&1 &
tail -f logs/backfill.log        # 진행 상황 (Ctrl+C로 보기만 멈춤)
~/semon/venv/bin/python3 collect.py status
```

## 계산과 검증

```bash
cd ~/slmon
~/semon/venv/bin/python3 metrics.py
~/semon/venv/bin/python3 screen.py --print     # 오늘의 목록
~/semon/venv/bin/python3 backtest.py --json    # 실제로 추출이 되는가
```

## 매일 자동 실행

`crontab -e`로 `ops/crontab.txt`의 한 줄을 추가합니다 (평일 20:40).

## 기준값 바꾸기

`settings_local.json`을 만들면 `settings.py`를 고치지 않고 바꿀 수 있습니다 (git에 안 올라감).

```json
{"T": {"watch_fuel_min": 75, "cost_window": 40}}
```

## 시험

```bash
python3 tests/test_parse.py                       # 수집 파싱 (서버 응답 모양 기준)
python3 tests/make_fake.py /tmp/slmon_fake        # 합성 데이터
SEMON_DIR=/tmp/slmon_fake/semon SLMON_DATA=/tmp/slmon_fake/slmon_data SLMON_OUT=/tmp/slmon_fake/out \
  sh -c 'python3 metrics.py && python3 screen.py --print && python3 backtest.py'
```

## 아직 없는 것

- 대량보유자 공시 기관 수(F11): 수집 경로 확인 후 `data/master/short_holder.parquet`에 넣으면 자동 반영
- DART 촉매(자사주 취득, 공급계약)와 비정보성 공매도 필터(락업 해제, CB·BW 전환 헤지)
- 업틱룰 예외(차익·헤지) 공매도 분리: `collect.py probe`로 KRX 원본 컬럼 확인 후 추가
- 화면(semon 페이지 포맷), 텔레그램 알림
- 구할 수 없음: 종목별 대차 수수료, utilization, 정확한 유동주식수, 종목 단위 투자자별 공매도
