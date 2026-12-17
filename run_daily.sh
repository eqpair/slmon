#!/bin/bash
# slmon 일일 실행 (cron 평일 20:40): 수집 → 지표 → 목록 JSON
# semon venv의 파이썬을 그대로 씀 (pykrx, KRX 로그인, KIS 인증이 이미 갖춰져 있음). semon 파일은 읽기만 함.
set -u
cd "$(dirname "$0")"
PY="${SLMON_PY:-$HOME/semon/venv/bin/python3}"
mkdir -p logs
echo "===== $(date '+%Y-%m-%d %H:%M:%S') 시작"
$PY collect.py daily
$PY metrics.py
$PY screen.py --print
$PY ledger.py                         # 롱 진입 후보 기록장 (docs/data/ledger.json)
$PY backtest.py --json > /dev/null   # 화면 Validation 표용 docs/data/backtest.json
./publish_pages.sh                   # GitHub Pages (켜 둔 경우만)
echo "===== $(date '+%Y-%m-%d %H:%M:%S') 끝"
