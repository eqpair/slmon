#!/bin/bash
# GitHub Pages 게시: docs/index.html + docs/data/*.json 을 gh-pages 브랜치에 올림 (run_daily.sh 끝에서 호출)
# - 코드 저장소 작업 폴더는 건드리지 않고 ~/slmon/.pages 에서 따로 커밋
# - gh-pages 는 화면 파일만 담는 게시용 브랜치라 매번 커밋 1개로 새로 만들어 강제 push (기록이 쌓이지 않게)
# - 게시 대상 저장소: SLMON_PAGES_REMOTE (없으면 slmon 저장소 origin)
# - ~/slmon/.pages_on 파일이 있을 때만 동작 (게시 방식이 정해지기 전에는 아무것도 하지 않음)
set -u
cd "$(dirname "$0")"
ROOT="$(pwd)"
[ -f "$ROOT/.pages_on" ] || { echo "pages: .pages_on 없음 — 건너뜀"; exit 0; }
[ -f "$ROOT/.pages_on" ] && . "$ROOT/.pages_on"   # SLMON_PAGES_REMOTE=... 을 적어 둘 수 있음
REMOTE="${SLMON_PAGES_REMOTE:-$(git -C "$ROOT" remote get-url origin)}"
P="$ROOT/.pages"
rm -rf "$P" && mkdir -p "$P/data"
cp "$ROOT/docs/index.html" "$P/"
cp "$ROOT"/docs/data/*.json "$P/data/" 2>/dev/null
touch "$P/.nojekyll"
cd "$P"
git init -q -b gh-pages
git -c user.name="slmon" -c user.email="slmon@localhost" add -A
git -c user.name="slmon" -c user.email="slmon@localhost" commit -q -m "slmon pages $(date '+%Y-%m-%d %H:%M') KST"
if git push -q -f "$REMOTE" gh-pages:gh-pages; then
  echo "pages: push 완료 → gh-pages"
else
  echo "pages: push 실패" >&2
fi
