#!/usr/bin/env bash
set -euo pipefail

WORKSPACE="${HAL_WORKSPACE:-$HOME/hermes-workspace}"
BRIEFING_SCRIPT="$WORKSPACE/scripts/run_briefing_stack.sh"
BRIEFING_FILE="$WORKSPACE/briefings/daily-briefing-latest.md"
TARGET="telegram:6394461319"

send_message() {
  local body="$1"
  hermes send --to "$TARGET" --quiet "$body"
}

# Preflight: the regression suite runs as a SOFT gate before generation.
# A failure alerts Dane but never blocks delivery — the brief is the product;
# a red suite is a warning about the code, not grounds to withhold the brief.
# The latest run (pass or fail) is kept as evidence in briefings/last-test-run.log.
# BRIEFING_SKIP_TESTS=1 disables the gate entirely (used by the stack tests).
if [[ "${BRIEFING_SKIP_TESTS:-0}" != "1" ]] && command -v uv >/dev/null 2>&1; then
  mkdir -p "$WORKSPACE/briefings"
  TESTS_LOG="$WORKSPACE/briefings/last-test-run.log"
  if timeout 120 bash -c "cd \"$WORKSPACE/scripts\" && exec uv run --no-project --with pytest --with requests python -m pytest tests/ -q" >"$TESTS_LOG" 2>&1; then
    :
  else
    send_message "⚠ Briefing preflight: regression tests FAILED — pipeline code may have regressed. Today's brief is being delivered anyway; details: $TESTS_LOG"
  fi
fi

if ! bash "$BRIEFING_SCRIPT"; then
  send_message "Daily briefing generation failed. Likely source or fetch limitation in the local pipeline."
  exit 1
fi

if [[ ! -s "$BRIEFING_FILE" ]]; then
  send_message "Daily briefing generation finished, but the latest briefing file was missing or empty."
  exit 1
fi

# Prefer the polished, compact inline version (reads directly in Telegram);
# fall back to attaching the full markdown file when polish did not run.
TELEGRAM_FILE="$WORKSPACE/briefings/daily-briefing-latest-telegram.md"
if [[ -s "$TELEGRAM_FILE" ]]; then
  hermes send --to "$TARGET" --quiet "$(cat "$TELEGRAM_FILE")"
else
  hermes send --to "$TARGET" --file "$BRIEFING_FILE" --quiet
fi
