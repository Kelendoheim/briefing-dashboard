#!/usr/bin/env bash
set -euo pipefail
WORKSPACE="${HAL_WORKSPACE:-$HOME/hermes-workspace}"
cd "$WORKSPACE"
python3 "$WORKSPACE/scripts/daily_news_briefing.py"
if ! python3 "$WORKSPACE/scripts/polish_briefing.py"; then
  echo "polish step failed; delivery falls back to the unpolished briefing" >&2
fi
python3 "$WORKSPACE/scripts/build_briefing_dashboard.py"
