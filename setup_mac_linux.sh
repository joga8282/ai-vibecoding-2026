#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/3] Python 가상환경(.venv) 생성 및 최소 패키지 설치..."
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements-prod.txt

echo "[2/3] 오프라인 단위 테스트 및 챔피언 장부 점검..."
.venv/bin/python -B -m unittest scripts/jev_swing/test_swing_study.py
.venv/bin/python -B scripts/jev_swing/champion_paper.py --status

echo "[3/3] 완료!"
echo "다음 단계:"
echo "  1) cp .env.prod.example .env  후 텔레그램 토큰과 Chat ID를 입력하세요."
echo "  2) 연결 확인: .venv/bin/python -B scripts/jev_swing/telegram_cmd_bot.py --test"
echo "  3) 수동 보완 실행: .venv/bin/python -B scripts/jev_swing/run_daily_catchup.py --market ALL --notify"
echo "  4) macOS 30분 자동 실행 plist 출력: .venv/bin/python -B scripts/jev_swing/run_daily_catchup.py --print-launchd"
