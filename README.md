# Briefing Dashboard

Daily news briefing pipeline plus a local, cyberpunk-styled static dashboard.
Runs on a home server (aarch64 Ubuntu), cron-scheduled daily at 10:00
America/New_York; the dashboard is accessed over an SSH tunnel (local-only).

## What it does

- `scripts/daily_news_briefing.py` — fetches and curates the daily brief
  (cybersecurity, AI, high-signal news/community sources, creator updates)
- `scripts/polish_briefing.py` — LLM polish pass; delivery falls back to the
  unpolished brief if it fails, so the brief is never withheld for style
- `scripts/build_briefing_dashboard.py` — regenerates the static dashboard
  site from the latest brief
- `scripts/run_briefing_stack.sh` — orchestrator: soft-gated regression
  suite, then generate, polish, build
- `scripts/send_daily_briefing.sh` — delivers the brief over Telegram; a
  red test suite alerts but never blocks delivery (the brief is the product;
  a failing suite is a warning about the code, not grounds to withhold it)
- `scripts/tests/` — regression suite running as that soft gate
- `dashboard/site/` — the dashboard itself: vanilla JS, no build step.
  Generated briefing data is deliberately not committed (`.gitignore`).

## Notes

- No secrets in the repo: the GitHub API token is read from the environment
  (`GITHUB_TOKEN`/`GH_TOKEN`); Telegram delivery goes through the local
  `hermes` CLI, so no bot token lives in code.
- This repo is a snapshot of the live workspace copy as of 2026-12-30; the
  live deployment runs from `~/hermes-workspace/{scripts,dashboard}`.
