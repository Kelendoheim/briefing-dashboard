"""Regression tests for polish_briefing.py — the local-model polish step.

Covers the selection filters (score thresholds, caps, shorts exclusion),
strict-JSON parsing, the assembly contract (sections, caps, fallbacks), and
the best-effort main() contract: model failure must exit non-zero and leave
NO telegram file so delivery falls back to the unpolished briefing.

The model is stubbed with a loopback HTTP server — zero real inference cost.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.fixture
def stub_model():
    """Loopback OpenAI-shaped stub. Returns (base_url, state, calls).

    state['reply'] is JSON-encoded as the model content; set state['raw_content']
    to return arbitrary text instead (for malformed-output tests).
    """
    state = {'reply': {'lead': 'A considered lead about today.', 'whys': {}}, 'raw_content': None}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == '/v1/models':
                body = json.dumps({'models': [{'name': 'stub-model'}]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            length = int(self.headers.get('Content-Length', 0))
            calls.append(json.loads(self.rfile.read(length) or b'{}'))
            content = state['raw_content'] if state['raw_content'] is not None \
                else json.dumps(state['reply'])
            body = json.dumps({'choices': [{'message': {'content': content}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_address[1]}', state, calls
    server.shutdown()


@pytest.fixture
def env(polish, tmp_path, monkeypatch, stub_model):
    """Point the polish module at tmp paths + the stub server."""
    base_url, state, calls = stub_model
    monkeypatch.setattr(polish, 'BASE_URL', base_url)
    monkeypatch.setenv('BRIEFING_POLISH_API_KEY', 'test-key')
    latest = tmp_path / 'latest.json'
    telegram = tmp_path / 'telegram.md'
    monkeypatch.setattr(polish, 'LATEST_JSON', latest)
    monkeypatch.setattr(polish, 'TELEGRAM_OUT', telegram)
    return SimpleNamespace(base_url=base_url, state=state, calls=calls,
                           latest=latest, telegram=telegram)


def write_latest(env, data):
    env.latest.write_text(json.dumps(data))


SAMPLE_NEWS = [{'title': 'Top story', 'score': 7.0, 'topic': 'security',
                'url': 'https://e.example.com/1', 'summary': 'Summary of the top story.'}]


class TestSelectItems:
    def test_news_threshold_and_cap(self, polish):
        scores = [9, 8, 7, 6.5, 6, 5.9, 5.0]  # 5.0 below MIN_NEWS_SCORE=5.8
        data = {'news_items': [{'title': f'n{i}', 'score': s} for i, s in enumerate(scores)]}
        news, videos, radar = polish.select_items(data)
        assert len(news) == polish.MAX_NEWS == 5
        assert all(i['score'] >= polish.MIN_NEWS_SCORE for i in news)

    def test_videos_exclude_shorts_case_insensitively_and_respect_threshold(self, polish):
        data = {'video_items': [
            {'title': 'v1', 'score': 6.0, 'url': 'https://x.example.com/v1'},
            {'title': 'v2', 'score': 6.0, 'url': 'https://x.example.com/SHORTS/v2'},
            {'title': 'v3', 'score': 6.0, 'url': 'https://x.example.com/shorts/v3'},
            {'title': 'v4', 'score': 5.5, 'url': 'https://x.example.com/v4'},
            {'title': 'v5', 'score': 4.9, 'url': 'https://x.example.com/v5'},
        ]}
        _, videos, _ = polish.select_items(data)
        assert [v['title'] for v in videos] == ['v1', 'v4']

    def test_radar_cap(self, polish):
        data = {'radar_items': [{'title': f'r{i}'} for i in range(5)]}
        _, _, radar = polish.select_items(data)
        assert len(radar) == polish.MAX_RADAR == 2

    def test_empty_data(self, polish):
        assert polish.select_items({}) == ([], [], [])


class TestParseJsonObject:
    def test_bare_object(self, polish):
        assert polish.parse_json_object('{"lead": "x"}') == {'lead': 'x'}

    def test_fenced_object(self, polish):
        assert polish.parse_json_object('```json\n{"lead": "x"}\n```') == {'lead': 'x'}

    def test_surrounding_prose(self, polish):
        assert polish.parse_json_object('here you go: {"lead": "x"} hope that helps') == {'lead': 'x'}

    def test_no_object_raises(self, polish):
        with pytest.raises(ValueError):
            polish.parse_json_object('I cannot help with that.')
        with pytest.raises(ValueError):
            polish.parse_json_object('')
        with pytest.raises(ValueError):
            polish.parse_json_object('{unclosed')


class TestCleanLine:
    def test_collapses_and_strips(self, polish):
        assert polish.clean_line('  hello   world  ', 100) == 'hello world'
        assert polish.clean_line('"quoted"', 100) == 'quoted'
        assert polish.clean_line(None, 100) == ''

    def test_truncates_at_word_boundary_with_ellipsis(self, polish):
        # clean_line collapses+strips whitespace before truncating, so the
        # input must exceed the limit even after that normalization.
        out = polish.clean_line('word ' * 20, 50)
        assert out.endswith('…')
        assert len(out) == 50
        assert out[:-1].split() == ['word'] * 10


class TestDomainOf:
    def test_strips_www(self, polish):
        assert polish.domain_of('https://www.example.com/x') == 'example.com'
        assert polish.domain_of('not a url') == ''


class TestBuildPayload:
    def test_ids_registry_and_summary_cap(self, polish):
        news = [{'title': 'T1', 'source': 'S1', 'summary': 'x' * 700}]
        videos = [{'title': 'V1'}]
        radar = [{'title': 'R1'}]
        payload, registry = polish.build_payload(news, videos, radar)
        assert '[n0] T1' in payload and '[v0] V1' in payload and '[r0] R1' in payload
        assert set(registry) == {'n0', 'v0', 'r0'}
        assert 'x' * 600 in payload and 'x' * 601 not in payload
        assert '(no summary)' in payload  # V1 has no summary


class TestAssemble:
    def _base(self, polish):
        data = {'generated_at': '2026-12-13T08:00:00-05:00'}
        news = [{'title': 'Sec story', 'topic': 'security', 'score': 7.0,
                 'url': 'https://sec.example.com/a',
                 'summary': 'A sufficiently long summary about security stuff.'}]
        videos = [{'title': 'Vid', 'score': 6.0, 'url': 'https://vid.example.com/v',
                   'duration_human': '12:34'}]
        radar = [{'title': 'Repo', 'score': 6.0, 'url': 'https://repo.example.com/r'}]
        registry = {'n0': news[0], 'v0': videos[0], 'r0': radar[0]}
        return data, news, videos, radar, registry

    def test_sections_order_and_content(self, polish):
        data, news, videos, radar, registry = self._base(polish)
        model_out = {'lead': 'A lead long enough to pass the minimum length check.',
                     'whys': {'n0': 'What broke and why it matters for your stack.'}}
        text = polish.assemble(data, news, videos, radar, registry, model_out)
        assert 'MORNING BRIEF — Sunday, December 13, 2026' in text
        assert text.index('🔒 SECURITY') < text.index('🎬 WATCH')
        assert '• Sec story' in text
        assert 'What broke and why it matters for your stack.' in text
        assert 'sec.example.com — https://sec.example.com/a' in text
        assert '📦 RADAR' in text and '🎬 WATCH' in text
        assert '(12:34)' in text  # video duration suffix

    def test_short_lead_falls_back_to_top_story(self, polish):
        data, news, videos, radar, registry = self._base(polish)
        text = polish.assemble(data, news, videos, radar, registry, {'lead': 'x', 'whys': {}})
        assert 'Top story today: Sec story.' in text

    def test_missing_why_falls_back_to_summary(self, polish):
        data, news, videos, radar, registry = self._base(polish)
        text = polish.assemble(data, news, videos, radar, registry, {'lead': '', 'whys': {}})
        assert 'A sufficiently long summary about security stuff.' in text

    def test_hard_cap_at_3900_chars(self, polish):
        data = {'generated_at': '2026-12-13T08:00:00-05:00'}
        news = [{'title': 'T' * 200, 'topic': 'mixed', 'score': 7.0,
                 'url': f'https://e.example.com/{i}', 'summary': 'S' * 300}
                for i in range(50)]
        registry = {f'n{i}': news[i] for i in range(len(news))}
        text = polish.assemble(data, news, [], [], registry, {'lead': '', 'whys': {}})
        assert len(text) <= 3900


class TestMain:
    def test_success_writes_telegram_file(self, polish, env, capfd):
        write_latest(env, {'generated_at': '2026-12-13T08:00:00-05:00',
                           'news_items': SAMPLE_NEWS, 'video_items': [], 'radar_items': []})
        env.state['reply'] = {'lead': 'A lead long enough to pass the minimum length check.',
                              'whys': {'n0': 'Why this matters concretely for the reader.'}}
        assert polish.main() == 0
        text = env.telegram.read_text()
        assert 'MORNING BRIEF' in text
        assert 'Why this matters concretely for the reader.' in text
        call = env.calls[0]
        assert call['model'] == 'stub-model'  # resolved via /v1/models
        assert call['temperature'] == 0.3
        assert call['messages'][0]['role'] == 'system'

    def test_model_down_exits_nonzero_without_file(self, polish, env, monkeypatch, capfd):
        write_latest(env, {'generated_at': '2026-12-13T08:00:00-05:00',
                           'news_items': SAMPLE_NEWS, 'video_items': [], 'radar_items': []})
        dead = f'http://127.0.0.1:{_free_port()}'
        monkeypatch.setattr(polish, 'BASE_URL', dead)
        assert polish.main() == 1
        assert not env.telegram.exists()
        assert 'falling back' in capfd.readouterr().err

    def test_malformed_model_output_exits_nonzero_without_file(self, polish, env):
        write_latest(env, {'generated_at': '2026-12-13T08:00:00-05:00',
                           'news_items': SAMPLE_NEWS, 'video_items': [], 'radar_items': []})
        env.state['raw_content'] = 'Sorry, I cannot help with that.'
        assert polish.main() == 1
        assert not env.telegram.exists()

    def test_missing_latest_exits_nonzero(self, polish, env, capfd):
        assert polish.main() == 1
        assert 'missing' in capfd.readouterr().err

    def test_empty_selection_exits_nonzero(self, polish, env, capfd):
        write_latest(env, {'generated_at': '2026-12-13T08:00:00-05:00',
                           'news_items': [], 'video_items': [], 'radar_items': []})
        assert polish.main() == 1
        assert 'no items selected' in capfd.readouterr().err
        assert not env.telegram.exists()


class TestReadApiKey:
    def test_env_takes_precedence(self, polish, monkeypatch, tmp_path):
        monkeypatch.setenv('BRIEFING_POLISH_API_KEY', ' env-key ')
        keyfile = tmp_path / 'key'
        keyfile.write_text('file-key')
        monkeypatch.setattr(polish, 'API_KEY_FILE', keyfile)
        assert polish.read_api_key() == 'env-key'

    def test_file_fallback_stripped(self, polish, monkeypatch, tmp_path):
        monkeypatch.delenv('BRIEFING_POLISH_API_KEY', raising=False)
        keyfile = tmp_path / 'key'
        keyfile.write_text('file-key\n')
        monkeypatch.setattr(polish, 'API_KEY_FILE', keyfile)
        assert polish.read_api_key() == 'file-key'
