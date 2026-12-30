"""Regression tests for build_briefing_dashboard.py — the dashboard data builder.

Pins the latest.json/history.json/archive schema, the pick() filters, history
dedupe by day_key, the 30-entry history cap, the UTC day_key conversion, and
hero fallbacks. Runs entirely against a tmp workspace — never touches the
real dashboard tree.
"""
import json

import pytest


@pytest.fixture
def ws(dash, tmp_path, monkeypatch):
    """Fresh tmp workspace wired into the dashboard module's paths."""
    briefings = tmp_path / 'briefings'
    site = tmp_path / 'dashboard' / 'site'
    briefings.mkdir(parents=True)
    monkeypatch.setattr(dash, 'BRIEFINGS', briefings)
    monkeypatch.setattr(dash, 'SITE', site)
    monkeypatch.setattr(dash, 'DATA', site / 'data')
    monkeypatch.setattr(dash, 'BRIEFING_ARCHIVE', site / 'data' / 'briefings')
    return tmp_path


def write_latest(ws, generated_at='2026-12-13T10:00:00+00:00', news=None,
                 videos=None, discovery=None, radar=None, notes=None):
    data = {
        'generated_at': generated_at,
        'window_start': '2026-12-12T10:00:00+00:00',
        'window_end': generated_at,
        'news_items': news or [],
        'video_items': videos or [],
        'discovery_items': discovery or [],
        'radar_items': radar or [],
        'notes': notes or [],
    }
    (ws / 'briefings' / 'daily-briefing-latest.json').write_text(json.dumps(data))
    return data


RICH_NEWS = [
    {'title': 'A', 'score': 7.0, 'topic': 'security', 'url': 'https://e.example.com/1',
     'summary': 'sa', 'published': '2026-12-13'},
    {'title': 'B', 'score': 8.5, 'topic': 'ai', 'url': 'https://e.example.com/2',
     'summary': 'sb', 'published': '2026-12-13'},
]
RICH_VIDEOS = [
    {'title': 'V', 'score': 6.5, 'url': 'https://e.example.com/v', 'published': '2026-12-13'},
]


class TestPick:
    def test_filters_sorts_and_limits(self, dash):
        items = [
            {'title': 'a', 'score': 5.0, 'published': '2026-12-13'},
            {'title': 'b', 'score': 9.0, 'published': '2026-12-12'},
            {'title': 'c', 'score': 9.0, 'published': '2026-12-13'},
            {'title': 'd', 'score': 9.0, 'published': '2026-12-11', 'topic': 'security'},
        ]
        out = dash.pick(items, min_score=6.0, limit=2)
        assert [i['title'] for i in out] == ['c', 'b']  # score desc, then published desc
        assert [i['title'] for i in dash.pick(items, topic='security', limit=10)] == ['d']

    def test_missing_score_treated_as_zero(self, dash):
        assert dash.pick([{'title': 'x'}], min_score=0.1) == []
        assert len(dash.pick([{'title': 'x'}])) == 1


class TestMain:
    def test_output_schema(self, dash, ws):
        write_latest(ws, news=RICH_NEWS, videos=RICH_VIDEOS, notes=['note1'])
        assert dash.main() == 0
        latest = json.loads((ws / 'dashboard' / 'site' / 'data' / 'latest.json').read_text())
        assert set(latest) == {'meta', 'stats', 'sections', 'topic_counts',
                               'source_counts', 'notes', 'hero'}
        assert latest['meta']['day_key'] == '2026-12-13'
        assert latest['stats']['news_reviewed'] == 2
        assert latest['stats']['videos_reviewed'] == 1
        assert [i['title'] for i in latest['sections']['must_read']] == ['B']  # >= 8.0
        assert [i['title'] for i in latest['sections']['security']] == ['A']
        assert latest['hero']['headline'] == 'B'  # highest-scored top news
        assert latest['topic_counts'] == {'security': 1, 'ai': 1}
        assert latest['notes'] == ['note1']
        # archive mirrors latest
        archive = json.loads((ws / 'dashboard' / 'site' / 'data' / 'briefings'
                              / '2026-12-13.json').read_text())
        assert archive == latest
        # history entry
        history = json.loads((ws / 'dashboard' / 'site' / 'data' / 'history.json').read_text())
        assert len(history['entries']) == 1
        entry = history['entries'][0]
        assert entry['day_key'] == '2026-12-13'
        assert entry['archive'] == 'data/briefings/2026-12-13.json'

    def test_day_key_uses_utc(self, dash, ws):
        # 23:30 in New York on Dec 13 is already Dec 14 in UTC
        write_latest(ws, generated_at='2026-12-13T23:30:00-05:00', news=RICH_NEWS)
        assert dash.main() == 0
        latest = json.loads((ws / 'dashboard' / 'site' / 'data' / 'latest.json').read_text())
        assert latest['meta']['day_key'] == '2026-12-14'
        assert (ws / 'dashboard' / 'site' / 'data' / 'briefings'
                / '2026-12-14.json').exists()

    def test_history_dedupes_same_day(self, dash, ws):
        write_latest(ws, news=RICH_NEWS)
        assert dash.main() == 0
        assert dash.main() == 0  # rerun same day
        history = json.loads((ws / 'dashboard' / 'site' / 'data' / 'history.json').read_text())
        assert len(history['entries']) == 1

    def test_history_sorts_newest_first_and_caps_at_30(self, dash, ws):
        data_dir = ws / 'dashboard' / 'site' / 'data'
        data_dir.mkdir(parents=True, exist_ok=True)
        seeded = {'entries': [{'day_key': f'2026-11-{d:02d}', 'generated_at': '',
                               'headline': f'old {d}', 'score': 0, 'news_reviewed': 0,
                               'videos_reviewed': 0, 'must_read_count': 0,
                               'watchworthy_count': 0, 'archive': ''}
                              for d in range(1, 31)]}
        (data_dir / 'history.json').write_text(json.dumps(seeded))
        write_latest(ws, news=RICH_NEWS)
        assert dash.main() == 0
        history = json.loads((data_dir / 'history.json').read_text())
        assert len(history['entries']) == 30
        assert history['entries'][0]['day_key'] == '2026-12-13'  # newest first
        assert history['entries'][-1]['day_key'] == '2026-11-02'  # oldest dropped

    def test_hero_fallback_on_empty_day(self, dash, ws):
        write_latest(ws, news=[], videos=[])
        assert dash.main() == 0
        latest = json.loads((ws / 'dashboard' / 'site' / 'data' / 'latest.json').read_text())
        assert latest['hero']['headline'] == 'Low-noise day in the signal matrix'
        assert latest['hero']['dek'] == 'Nothing cracked the upper threat/interest band today.'
        assert latest['hero']['url'] == ''
        assert latest['hero']['score'] == 0
        assert latest['stats']['avg_news_score'] == 0.0  # division guard
