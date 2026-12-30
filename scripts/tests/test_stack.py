"""Orchestration tests for the briefing shell scripts.

Verifies the delivery contract of send_daily_briefing.sh (soft test-gate
preflight, inline vs file fallback, failure alerts) and the best-effort
polish step of run_briefing_stack.sh — using fake python scripts, a stub
`hermes` binary, and a stub `uv` binary in a tmp HAL_WORKSPACE. No network,
no real Telegram delivery, no real test-runner invocation.
"""
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent


@pytest.fixture
def sandbox(tmp_path):
    """Fake workspace + stub binaries.

    `hermes` logs every invocation; `uv` logs its invocation and exits with
    $FAKE_UV_EXIT (default 0) — so tests control whether the preflight suite
    "passes" or "fails" without running anything real.
    """
    ws = tmp_path / 'ws'
    (ws / 'scripts').mkdir(parents=True)
    (ws / 'briefings').mkdir()
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    hermes_log = tmp_path / 'hermes-calls.log'
    uv_log = tmp_path / 'uv-calls.log'

    hermes = bin_dir / 'hermes'
    hermes.write_text(f'#!/usr/bin/env bash\necho "CALL: $@" >> "{hermes_log}"\nexit 0\n')
    hermes.chmod(0o755)

    uv = bin_dir / 'uv'
    uv.write_text(
        f'#!/usr/bin/env bash\n'
        f'echo "UV CALL: $*" >> "{uv_log}"\n'
        f'echo "fake pytest output"\n'
        f'exit "${{FAKE_UV_EXIT:-0}}"\n'
    )
    uv.chmod(0o755)

    return SimpleNamespace(ws=ws, bin_dir=bin_dir, hermes_log=hermes_log, uv_log=uv_log)


def run_script(name, ws, bin_dir, extra_env=None):
    env = dict(os.environ)
    env['HAL_WORKSPACE'] = str(ws)
    env['PATH'] = f'{bin_dir}:{env["PATH"]}'
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ['bash', str(SCRIPTS / name)],
        env=env, capture_output=True, text=True, timeout=60,
    )


def write_fake_generator(ws):
    (ws / 'scripts' / 'daily_news_briefing.py').write_text('import sys; sys.exit(0)\n')


def write_fake_dashboard(ws):
    (ws / 'scripts' / 'build_briefing_dashboard.py').write_text(
        'import os, pathlib\n'
        'pathlib.Path(os.environ["HAL_WORKSPACE"], "dashboard-ran.marker").write_text("x")\n'
    )


def write_fake_polish(ws, exit_code):
    (ws / 'scripts' / 'polish_briefing.py').write_text(
        f'import sys\nprint("polish: simulated failure", file=sys.stderr)\nsys.exit({exit_code})\n'
    )


def write_fake_stack(ws, write_md=True, write_telegram=False, exit_code=0):
    stack = ws / 'scripts' / 'run_briefing_stack.sh'
    stack.write_text(f'''#!/usr/bin/env bash
set -euo pipefail
WS="${{HAL_WORKSPACE:?}}"
if [ "{1 if exit_code else 0}" = "1" ]; then echo "simulated stack failure" >&2; exit 1; fi
mkdir -p "$WS/briefings"
if [ "{1 if write_md else 0}" = "1" ]; then
  echo '# Morning Brief — test' > "$WS/briefings/daily-briefing-latest.md"
fi
if [ "{1 if write_telegram else 0}" = "1" ]; then
  echo '🌅 MORNING BRIEF — Sunday, December 13, 2026' > "$WS/briefings/daily-briefing-latest-telegram.md"
  echo 'A polished line.' >> "$WS/briefings/daily-briefing-latest-telegram.md"
fi
''')
    stack.chmod(0o755)


class TestRunBriefingStack:
    def test_polish_failure_is_best_effort(self, sandbox):
        write_fake_generator(sandbox.ws)
        write_fake_polish(sandbox.ws, exit_code=1)
        write_fake_dashboard(sandbox.ws)
        result = run_script('run_briefing_stack.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 0  # polish failure must not block the stack
        assert (sandbox.ws / 'dashboard-ran.marker').exists()  # dashboard still ran
        assert 'polish step failed' in result.stderr

    def test_polish_success_path(self, sandbox):
        write_fake_generator(sandbox.ws)
        write_fake_polish(sandbox.ws, exit_code=0)
        write_fake_dashboard(sandbox.ws)
        result = run_script('run_briefing_stack.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 0
        assert (sandbox.ws / 'dashboard-ran.marker').exists()
        assert 'polish step failed' not in result.stderr


class TestSendDailyBriefing:
    def test_happy_path_sends_inline_telegram_text(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=True, write_telegram=True)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 0
        calls = sandbox.hermes_log.read_text()
        assert 'MORNING BRIEF' in calls
        assert '--file' not in calls  # inline text, not an attachment
        assert 'regression tests FAILED' not in calls  # passing suite stays silent
        assert sandbox.uv_log.exists()  # preflight actually ran

    def test_fallback_attaches_file_when_polish_absent(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=True, write_telegram=False)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 0
        calls = sandbox.hermes_log.read_text()
        assert '--file' in calls
        assert 'daily-briefing-latest.md' in calls

    def test_stack_failure_alerts_and_exits_nonzero(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=True, write_telegram=True, exit_code=1)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 1
        assert 'generation failed' in sandbox.hermes_log.read_text()

    def test_missing_briefing_file_alerts_and_exits_nonzero(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=False, write_telegram=False)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 1
        assert 'missing or empty' in sandbox.hermes_log.read_text()


class TestPreflightGate:
    """The regression suite gates delivery softly: alert on red, never block."""

    def test_preflight_failure_alerts_but_still_delivers(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=True, write_telegram=True)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir,
                            extra_env={'FAKE_UV_EXIT': '1'})
        assert result.returncode == 0  # brief still delivered despite red suite
        calls = sandbox.hermes_log.read_text()
        assert 'regression tests FAILED' in calls
        assert 'MORNING BRIEF' in calls
        # evidence log of the failing run is kept
        assert (sandbox.ws / 'briefings' / 'last-test-run.log').exists()

    def test_preflight_pass_writes_evidence_and_stays_silent(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=True, write_telegram=True)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir)
        assert result.returncode == 0
        log = sandbox.ws / 'briefings' / 'last-test-run.log'
        assert log.exists()
        assert 'fake pytest output' in log.read_text()
        assert 'regression tests FAILED' not in sandbox.hermes_log.read_text()

    def test_preflight_skippable_via_flag(self, sandbox):
        write_fake_stack(sandbox.ws, write_md=True, write_telegram=True)
        result = run_script('send_daily_briefing.sh', sandbox.ws, sandbox.bin_dir,
                            extra_env={'BRIEFING_SKIP_TESTS': '1'})
        assert result.returncode == 0
        assert not sandbox.uv_log.exists()  # suite never invoked
        assert 'MORNING BRIEF' in sandbox.hermes_log.read_text()  # delivery normal
