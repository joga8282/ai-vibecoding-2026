#!/usr/bin/env bash
# Mac Auto-Sync & Environment Setup Helper for JEV Swing Briefing (PAPER ONLY)
#
# Usage (on Mac):
#   1) Pull latest code from GitHub & sync venv dependencies:
#      bash scripts/jev_swing/sync_mac.sh
#
#   2) Also install a macOS LaunchAgent that auto-pulls GitHub every 30 min (code sync only,
#      does NOT send duplicate Telegram briefings if Windows is your primary briefing PC):
#      bash scripts/jev_swing/sync_mac.sh --install-code-sync
#
#   3) Switch Mac to be the PRIMARY briefing PC (auto-pulls GitHub + runs 5x daily briefings):
#      bash scripts/jev_swing/sync_mac.sh --install-full-agent
#      (Disable Windows Scheduled Tasks JEV_Brief_* first to avoid duplicate Telegram messages!)
#
# Safety:
#   - PAPER ONLY. Never touches `.env`, `data/`, or live order locks.
#   - Uses `git pull --ff-only` so local uncommitted edits are never overwritten silently.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BRANCH="${JEV_SYNC_BRANCH:-jev-swing-sync}"
MODE="${1:-sync}"

cd "$REPO_DIR"
echo "[JEV-MAC-SYNC] repo=$REPO_DIR branch=$BRANCH mode=$MODE"

if [[ -n "$(git status --porcelain -- scripts/jev_swing)" ]]; then
  echo "[WARN] scripts/jev_swing/ 에 로컬 미커밋 변경이 있어 git pull을 건너뜁니다."
  git status --short -- scripts/jev_swing
  exit 1
fi

git fetch origin "$BRANCH"
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$CURRENT_BRANCH" != "$BRANCH" ]]; then
  git checkout -B "$BRANCH" "origin/$BRANCH"
else
  git pull --ff-only origin "$BRANCH"
fi

# Ensure Python 3.11+ virtualenv exists
PYTHON_BIN=""
for cand in "$REPO_DIR/.venv/bin/python" python3.11 python3.12 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v "$cand")"
    break
  fi
done

if [[ ! -x "$REPO_DIR/.venv/bin/python" ]]; then
  echo "[JEV-MAC-SYNC] Creating .venv using $PYTHON_BIN ..."
  "$PYTHON_BIN" -m venv "$REPO_DIR/.venv"
fi

VENV_PY="$REPO_DIR/.venv/bin/python"
if [[ "$MODE" == "--deps" || ! -f "$REPO_DIR/.venv/.jev_deps_ok" ]]; then
  echo "[JEV-MAC-SYNC] Installing Python dependencies..."
  "$VENV_PY" -m pip install --upgrade pip >/dev/null
  "$VENV_PY" -m pip install -r "$REPO_DIR/requirements.txt"
  if [[ -f "$REPO_DIR/requirements-jev-ml.txt" ]]; then
    "$VENV_PY" -m pip install -r "$REPO_DIR/requirements-jev-ml.txt"
  fi
  touch "$REPO_DIR/.venv/.jev_deps_ok"
fi

echo "[JEV-MAC-SYNC] Running JEV Swing unit tests..."
"$VENV_PY" -B -m unittest "$REPO_DIR/scripts/jev_swing/test_swing_study.py"

if [[ ! -f "$REPO_DIR/.env" ]]; then
  echo "[NOTICE] 루트에 .env 파일이 없습니다. .env.example을 참고해 TELEGRAM_CMD_BOT_TOKEN, TELEGRAM_CMD_ALLOWED_CHAT_ID 를 수동으로 넣어주세요."
fi

install_launchd() {
  local label="$1"
  local script_cmd="$2"
  local plist_path="$HOME/Library/LaunchAgents/${label}.plist"
  mkdir -p "$HOME/Library/LaunchAgents" "$REPO_DIR/.ai-observer/logs"
  cat > "$plist_path" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>-lc</string>
    <string>${script_cmd}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>StartInterval</key>
  <integer>1800</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${REPO_DIR}/.ai-observer/logs/${label}.out.log</string>
  <key>StandardErrorPath</key>
  <string>${REPO_DIR}/.ai-observer/logs/${label}.err.log</string>
</dict>
</plist>
EOF
  launchctl unload "$plist_path" >/dev/null 2>&1 || true
  launchctl load "$plist_path"
  echo "[OK] macOS LaunchAgent 등록 완료: $plist_path"
}

if [[ "$MODE" == "--install-code-sync" ]]; then
  install_launchd "com.jev.swing.github.sync" "cd '$REPO_DIR' && git fetch origin '$BRANCH' && git pull --ff-only origin '$BRANCH'"
elif [[ "$MODE" == "--install-full-agent" ]]; then
  install_launchd "com.jev.swing.paper.catchup" "cd '$REPO_DIR' && git fetch origin '$BRANCH' && git pull --ff-only origin '$BRANCH' && '$VENV_PY' -B scripts/jev_swing/run_daily_catchup.py --slot auto"
fi

echo "[OK] Mac 동기화 완료 (branch=$BRANCH, PAPER_ONLY)."
