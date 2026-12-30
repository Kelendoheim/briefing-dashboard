# Briefing stack — regression tests

Protects the daily-critical, unattended briefing pipeline (cron: daily
10:00 America/New_York). The generators changed on 2026-12-13 (CVE dedupe,
boilerplate filter, dated header, Releases template, tightened caps); these
tests lock that behavior in so a silent regression can't degrade the morning
brief unnoticed.

## Run

From `~/hermes-workspace/scripts`:

```sh
uv run --no-project --with pytest --with requests python -m pytest tests/ -q
```

No network access, no real Telegram delivery, no real model inference:
the polish step's model is stubbed with a loopback HTTP server, and the
shell scripts run against a fake workspace with a stub `hermes` binary.

## Coverage map

| File | Protects |
|---|---|
| `test_generator.py` | `daily_news_briefing.py` pure logic: CVE dedupe, title similarity, collapse/sort, boilerplate description filter, transcript excerpts, DDG parsing, discovery merge, radar scoring, dated report header + section thresholds, tightened caps |
| `test_polish.py` | `polish_briefing.py`: selection thresholds/caps/shorts exclusion, strict-JSON parsing, line cleaning, assembly contract (sections, fallbacks, 3900-char cap), and the best-effort main() contract — model failure exits non-zero with NO telegram file (delivery falls back) |
| `test_dashboard.py` | `build_briefing_dashboard.py`: output schema, UTC day_key conversion, history dedupe + 30-entry cap, hero fallbacks |
| `test_stack.py` | Shell orchestration: polish is best-effort inside `run_briefing_stack.sh`; `send_daily_briefing.sh` inline-vs-file fallback, both failure-alert paths, and the **soft test-gate preflight** (red suite → Telegram alert but brief still delivers; `BRIEFING_SKIP_TESTS=1` disables; stub `uv` binary controls pass/fail) |

The preflight is wired into `send_daily_briefing.sh` itself (2026-12-13): every
delivery run executes this suite first (120s timeout, evidence kept in
`briefings/last-test-run.log`). Silent on pass; alerts via Telegram on failure;
never blocks delivery.

## Conventions

- Scripts are imported as modules via `conftest.py` with `HAL_WORKSPACE`
  pointed at a temp dir — tests can never touch the real briefings/dashboard.
- Tests monkeypatch module attributes (`NOW`, `SINCE`, paths, `BASE_URL`)
  rather than editing the scripts.
- If a test fails after a deliberate behavior change, update the test AND
  note why in the commit/PR — the tests are a contract, not a cage.
