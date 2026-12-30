"""Shared fixtures for the briefing-stack regression tests.

The three Python scripts compute WORKSPACE-derived paths from HAL_WORKSPACE
at import time, so we point that at a throwaway temp dir before loading them.
Importing (or even accidentally calling main()) therefore never touches the
real briefings/ or dashboard/ trees. Tests that need specific input files
monkeypatch the module's Path attributes per-test.

Run the suite from ~/hermes-workspace/scripts:
    uv run --no-project --with pytest --with requests python -m pytest tests/ -q
"""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str, tmp_ws: Path):
    old = os.environ.get('HAL_WORKSPACE')
    os.environ['HAL_WORKSPACE'] = str(tmp_ws)
    try:
        spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        if old is None:
            os.environ.pop('HAL_WORKSPACE', None)
        else:
            os.environ['HAL_WORKSPACE'] = old
    return mod


@pytest.fixture(scope='session')
def dnb(tmp_path_factory):
    """daily_news_briefing module. NOW/SINCE are import-time; monkeypatch per test."""
    return _load('briefing_generator', 'daily_news_briefing.py', tmp_path_factory.mktemp('ws_gen'))


@pytest.fixture(scope='session')
def polish(tmp_path_factory):
    return _load('briefing_polish', 'polish_briefing.py', tmp_path_factory.mktemp('ws_polish'))


@pytest.fixture(scope='session')
def dash(tmp_path_factory):
    return _load('briefing_dashboard', 'build_briefing_dashboard.py', tmp_path_factory.mktemp('ws_dash'))


@pytest.fixture
def item(dnb):
    """Factory for Item instances with sensible defaults."""
    def _make(**kw):
        defaults = dict(
            kind='news', source='test-source', title='Test item',
            url='https://example.com/article', published=None, summary='A summary.',
            score=5.0, rationale=[], topic='mixed',
        )
        defaults.update(kw)
        return dnb.Item(**defaults)
    return _make
