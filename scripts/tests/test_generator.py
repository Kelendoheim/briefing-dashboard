"""Regression tests for the deterministic parts of daily_news_briefing.py.

Locks in the 2026-12-13 fixes — CVE-based dedupe, boilerplate-description
filter, dated report header, Releases template, tightened caps — plus the
long-standing pure helpers (topic inference, title similarity, DDG parsing,
discovery merge, radar scoring, sorting/collapsing).

No network access anywhere: every function under test is pure or file-free.
"""
from datetime import datetime, timedelta, timezone

import pytest

UTC = timezone.utc


class TestCleanHtml:
    def test_strips_tags_and_collapses_whitespace(self, dnb):
        assert dnb.clean_html('<p>Hello   <b>world</b></p>') == 'Hello world'

    def test_empty_and_none(self, dnb):
        assert dnb.clean_html('') == ''
        assert dnb.clean_html(None) == ''


class TestParseDt:
    def test_rfc822_with_tz(self, dnb):
        dt = dnb.parse_dt('Wed, 09 Dec 2026 06:00:00 GMT')
        assert dt is not None and dt.utcoffset() == timedelta(0)
        assert (dt.year, dt.month, dt.day) == (2026, 12, 9)

    def test_iso_zulu(self, dnb):
        dt = dnb.parse_dt('2026-12-13T10:00:00Z')
        assert dt is not None and dt.hour == 10

    def test_iso_offset(self, dnb):
        assert dnb.parse_dt('2026-12-13T10:00:00+00:00') is not None

    def test_naive_rfc822_gets_utc(self, dnb):
        dt = dnb.parse_dt('Sun, 13 Dec 2026 10:00:00')
        assert dt is not None and dt.utcoffset() == timedelta(0)

    def test_garbage_and_empty(self, dnb):
        assert dnb.parse_dt('not a date') is None
        assert dnb.parse_dt('') is None
        assert dnb.parse_dt(None) is None


class TestRecentEnough:
    def test_none_counts_as_recent(self, dnb):
        assert dnb.recent_enough(None) is True

    def test_uses_since_cutoff(self, dnb, monkeypatch):
        monkeypatch.setattr(dnb, 'SINCE', datetime(2026, 12, 12, tzinfo=UTC))
        assert dnb.recent_enough(datetime(2026, 12, 13, tzinfo=UTC)) is True
        assert dnb.recent_enough(datetime(2026, 12, 11, tzinfo=UTC)) is False


class TestInferTopic:
    def test_security_keywords_win(self, dnb):
        kw = next(iter(dnb.CYBER_KEYWORDS - dnb.AI_KEYWORDS))
        assert dnb.infer_topic(f'foo {kw} bar') == 'security'

    def test_ai_keywords_win(self, dnb):
        kw = next(iter(dnb.AI_KEYWORDS - dnb.CYBER_KEYWORDS))
        assert dnb.infer_topic(f'foo {kw} bar') == 'ai'

    def test_no_hits_is_mixed(self, dnb):
        assert dnb.infer_topic('nothing relevant here at all') == 'mixed'


class TestSummarize:
    def test_short_unchanged_and_html_cleaned(self, dnb):
        assert dnb.summarize('short text') == 'short text'
        assert dnb.summarize('<b>hi</b> there') == 'hi there'

    def test_long_truncates_at_word_boundary(self, dnb):
        out = dnb.summarize('word ' * 100, limit=100)
        assert out.endswith('…')
        assert len(out) <= 101
        assert set(out[:-1].split()) == {'word'}


class TestTitleMatching:
    def test_normalized_title(self, dnb):
        assert dnb.normalized_title('Hello, World! 123') == 'hello world 123'
        assert dnb.normalized_title('') == ''
        assert dnb.normalized_title(None) == ''

    def test_title_tokens_filters(self, dnb):
        toks = dnb.title_tokens('The New AI Model for Security (2026)')
        assert {'model', 'security'} <= toks
        assert 'the' not in toks and 'new' not in toks  # stopwords
        assert 'ai' not in toks  # too short
        assert '2026' not in toks  # digits

    def test_similarity_identical_is_one(self, dnb):
        assert dnb.title_similarity('Critical flaw in OpenSSH', 'Critical flaw in OpenSSH') == 1.0

    def test_similarity_disjoint_is_zero(self, dnb):
        assert dnb.title_similarity('alpha beta gamma', 'delta epsilon zeta') == 0.0

    def test_similarity_empty_token_set_is_zero(self, dnb):
        assert dnb.title_similarity('the a of', 'anything real') == 0.0

    def test_similarity_partial(self, dnb):
        s = dnb.title_similarity(
            'Critical flaw in OpenSSH patched',
            'Critical flaw in OpenSSH exploited',
        )
        assert 0.0 < s < 1.0


class TestDomains:
    def test_domain_strips_www(self, dnb):
        assert dnb.domain_from_url('https://www.example.com/path') == 'example.com'

    def test_display_source(self, dnb):
        assert dnb.display_source_from_url('https://blog.example.org/x') == 'blog.example.org'
        assert dnb.display_source_from_url('not a url') == 'Unknown source'


class TestTrustedDiscoveryDomains:
    def test_exact_and_subdomains_trusted(self, dnb):
        trusted = sorted(dnb.DISCOVERY_TRUSTED_DOMAINS)[0]
        assert dnb.is_trusted_discovery_domain(trusted) is True
        assert dnb.is_trusted_discovery_domain(f'sub.{trusted}') is True

    def test_untrusted_and_suffix_attacks_rejected(self, dnb):
        trusted = sorted(dnb.DISCOVERY_TRUSTED_DOMAINS)[0]
        assert dnb.is_trusted_discovery_domain(f'evil-{trusted}') is False
        assert dnb.is_trusted_discovery_domain('totally-untrusted.invalid') is False
        assert dnb.is_trusted_discovery_domain('') is False


class TestUniquePreserve:
    def test_dedupes_case_insensitively_preserving_order(self, dnb):
        out = dnb.unique_preserve(['Beta', 'alpha', 'BETA', ' beta ', '', 'gamma'])
        assert out == ['Beta', 'alpha', 'gamma']


class TestGenericDescriptionFilter:
    """Today's fix: YouTube channel boilerplate must not become a summary."""

    def test_none_or_empty_is_generic(self, dnb):
        assert dnb.is_generic_youtube_description(None) is True
        assert dnb.is_generic_youtube_description('') is True

    def test_channel_boilerplate_prefixes(self, dnb):
        assert dnb.is_generic_youtube_description(
            'Enjoy the videos and music you love, upload original content') is True

    def test_subscribe_promo_merch_markers(self, dnb):
        assert dnb.is_generic_youtube_description('Like and subscribe for more!') is True
        assert dnb.is_generic_youtube_description('Use my link for a discount code') is True
        assert dnb.is_generic_youtube_description('New merch available now') is True
        assert dnb.is_generic_youtube_description('Check it out at bit.ly/xyz') is True

    def test_real_description_passes(self, dnb):
        assert dnb.is_generic_youtube_description(
            'A deep dive into how the Linux kernel scheduler changed in 6.x, '
            'with benchmarks on consumer hardware.') is False


class TestTranscriptExcerpt:
    def test_dedupes_and_skips_noise_markers(self, dnb):
        text = '[music]\nFirst line.\nFirst line.\nSecond line.\n[applause]'
        assert dnb.transcript_excerpt(text) == 'First line. Second line.'

    def test_respects_limit(self, dnb):
        text = '\n'.join(f'Sentence number {i}.' for i in range(50))
        out = dnb.transcript_excerpt(text, limit=100)
        assert len(out) <= 100
        assert out.startswith('Sentence number 0.')


class TestDdgParsing:
    def test_extracts_uddg_target(self, dnb):
        href = '/url?uddg=https%3A%2F%2Fexample.com%2Fstory&rut=abc'
        assert dnb.extract_ddg_result_url(href) == 'https://example.com/story'

    def test_protocol_relative_and_passthrough(self, dnb):
        assert dnb.extract_ddg_result_url('//example.com/x') == 'https://example.com/x'
        assert dnb.extract_ddg_result_url('https://direct.example.com/a') == 'https://direct.example.com/a'

    def test_empty(self, dnb):
        assert dnb.extract_ddg_result_url('') == ''
        assert dnb.extract_ddg_result_url(None) == ''

    DDG_HTML = '''
    <html><body>
    <div class="result">
    <a href="/url?uddg=https%3A%2F%2Fexample.com%2Fone" class="result-link">Real <b>Story</b> Title</a>
    <td class="result-snippet">A <i>useful</i> snippet about security.</td>
    <span class="link-text">example.com/one</span>
    </div>
    <div class="result">
    <a href="/url?uddg=https%3A%2F%2Fsponsored.example%2Fads" class="result-link">Sponsored Result</a>
    <td class="result-snippet">Buy stuff now</td>
    <span class="link-text">sponsored.example</span>
    </div>
    </body></html>
    '''

    def test_parses_and_drops_sponsored(self, dnb):
        results = dnb.parse_ddg_lite_results(self.DDG_HTML)
        assert len(results) == 1
        r = results[0]
        assert r['title'] == 'Real Story Title'
        assert r['url'] == 'https://example.com/one'
        assert 'useful' in r['snippet']
        assert r['display_url'] == 'example.com/one'

    def test_empty_input(self, dnb):
        assert dnb.parse_ddg_lite_results('') == []
        assert dnb.parse_ddg_lite_results(None) == []


class TestCveDedupe:
    """Today's fix: the same CVE from multiple outlets is one story."""

    def test_ids_extracted_from_title_summary_and_url(self, dnb, item):
        i = item(title='Flaw in thing', summary='See CVE-2026-1234 for details',
                 url='https://x.example.com/cve-2026-5678')
        assert dnb.cve_ids_for(i) == {'CVE-2026-1234', 'CVE-2026-5678'}

    def test_same_cve_different_headlines_merge_highest_score_wins(self, dnb, item):
        a = item(title='Outlets report vuln', source='Outlet A', url='https://a.example.com/1',
                 summary='CVE-2026-1234 details', score=6.0)
        b = item(title='Different headline same flaw', source='Outlet B', url='https://b.example.com/2',
                 summary='CVE-2026-1234 explained', score=7.5)
        out = dnb.dedupe([a, b])
        assert len(out) == 1
        assert out[0].score == 7.5 and out[0].source == 'Outlet B'

    def test_different_cves_stay_separate(self, dnb, item):
        a = item(title='A', summary='CVE-2026-1234', url='https://a.example.com')
        b = item(title='B', summary='CVE-2026-9999', url='https://b.example.com')
        assert len(dnb.dedupe([a, b])) == 2

    def test_multi_cve_items_key_on_lowest_id(self, dnb, item):
        a = item(title='X', summary='CVE-2026-1234 and CVE-2020-0001', url='https://a.example.com', score=5.0)
        b = item(title='Y', summary='CVE-2020-0001 only', url='https://b.example.com', score=6.0)
        out = dnb.dedupe([a, b])
        assert len(out) == 1 and out[0].score == 6.0

    def test_no_cve_falls_back_to_normalized_title(self, dnb, item):
        a = item(title='Same story here', url='https://a.example.com')
        b = item(title='SAME STORY HERE', url='https://b.example.com')
        assert len(dnb.dedupe([a, b])) == 1

    def test_empty_item_without_cve_dropped(self, dnb, item):
        assert dnb.dedupe([item(title='', summary='', url='')]) == []


class TestCollapseSimilar:
    def test_same_url_merges_with_corroboration(self, dnb, item):
        a = item(title='Story one', source='Corroborator', url='https://same.example.com/x',
                 score=5.0, rationale=['r1'])
        b = item(title='Story one variant', source='Outlet B', url='https://same.example.com/x',
                 score=6.0, rationale=['r2'])
        out = dnb.collapse_similar_items([a, b])
        assert len(out) == 1
        assert 'also covered by Corroborator' in out[0].rationale
        assert out[0].score == 6.0 and out[0].title == 'Story one variant'

    def test_similar_titles_merge(self, dnb, item):
        a = item(title='Critical vulnerability in backup software', score=5.0)
        b = item(title='Critical vulnerability in backup software exploited', score=6.0)
        assert len(dnb.collapse_similar_items([a, b])) == 1

    def test_different_topic_does_not_merge(self, dnb, item):
        a = item(title='Backup software flaw', topic='security', score=5.0)
        b = item(title='Backup software flaw', topic='ai', score=6.0)
        assert len(dnb.collapse_similar_items([a, b])) == 2

    def test_non_news_kinds_pass_through_uncollapsed(self, dnb, item):
        v = item(kind='video', title='Watch this', score=9.0)
        v2 = item(kind='video', title='Watch this', score=9.5)
        assert len(dnb.collapse_similar_items([v, v2])) == 2


class TestSortItems:
    def test_orders_by_score_then_recency(self, dnb, item):
        a = item(title='a', score=5.0, published='Sun, 13 Dec 2026 10:00:00 GMT')
        b = item(title='b', score=9.0, published='Sun, 13 Dec 2026 09:00:00 GMT')
        c = item(title='c', score=5.0, published='Sun, 13 Dec 2026 11:00:00 GMT')
        assert [i.title for i in dnb.sort_items([a, c, b])] == ['b', 'c', 'a']


class TestFormatReportSummary:
    def test_strips_markdown_and_links(self, dnb):
        out = dnb.format_report_summary('See **[the docs](https://example.com)** for #details')
        assert 'http' not in out
        assert '**' not in out and '#' not in out
        assert 'the docs' in out


class TestBuildReport:
    def _fixed_now(self, dnb, monkeypatch):
        # 2026-12-13 is a Sunday (verified against the runtime calendar)
        monkeypatch.setattr(dnb, 'NOW', datetime(2026, 12, 13, 9, 0, tzinfo=UTC))

    def test_dated_header(self, dnb, monkeypatch):
        self._fixed_now(dnb, monkeypatch)
        report = dnb.build_report([], [], [], [], [])
        assert report.startswith('# Morning Brief — Sunday, December 13, 2026')

    def test_section_thresholds_and_caps(self, dnb, item, monkeypatch):
        self._fixed_now(dnb, monkeypatch)
        news = [item(title=f'Story {i}', score=9.0 - i * 0.1,
                     url=f'https://n.example.com/{i}', summary='s') for i in range(8)]
        videos = [item(kind='video', title=f'Vid {i}', score=8.0 - i,
                       url=f'https://v.example.com/{i}') for i in range(4)]
        radar = [item(kind='repo', title=f'Repo {i}', url=f'https://r.example.com/{i}')
                 for i in range(4)]
        report = dnb.build_report(news, videos, [], radar, [])
        # 5 news (>=6.4 cap) + 2 videos (>=7.0 cap) + 2 radar items
        assert report.count('**') == 18
        assert '## News' in report and '## Releases' in report and '## Videos' in report
        assert report.count('https://n.example.com/') == 5
        assert report.count('https://v.example.com/') == 2
        assert report.count('https://r.example.com/') == 2
        assert '[Watch](' in report

    def test_empty_sections_omitted(self, dnb, monkeypatch):
        self._fixed_now(dnb, monkeypatch)
        report = dnb.build_report([], [], [], [], [])
        assert '##' not in report


class TestTightenedCaps:
    """Today's fix set the caps; these pin them so loosening is a conscious act."""

    def test_cap_values(self, dnb):
        assert dnb.MAX_NEWS == 12
        assert dnb.MAX_VIDEOS == 8
        assert dnb.MAX_ITEMS_PER_SOURCE == 12
        assert dnb.DDG_MAX_DISCOVERY_ITEMS == 4


class TestMergeDiscovery:
    def test_corroborates_existing_item(self, dnb, item):
        n = item(title='Big story', score=6.0, rationale=['from feed'], confidence='medium-low')
        d = item(title='Big story', score=8.0, rationale=['from ddg'])
        merged, novel, corroborated = dnb.merge_discovery_items([n], [d])
        assert corroborated == 1 and novel == []
        assert len(merged) == 1
        assert merged[0].score == 6.3
        assert merged[0].confidence == 'medium'
        assert 'corroborated by broader DDG search' in merged[0].rationale

    def test_novel_items_appended(self, dnb, item):
        n = item(title='Existing')
        d = item(title='Totally different story')
        merged, novel, corroborated = dnb.merge_discovery_items([n], [d])
        assert corroborated == 0 and len(novel) == 1 and len(merged) == 2
        assert 'not present in subscribed feeds' in novel[0].rationale

    def test_score_bump_capped_at_ten(self, dnb, item):
        n = item(title='Hot', score=9.9)
        d = item(title='Hot')
        merged, _, _ = dnb.merge_discovery_items([n], [d])
        assert merged[0].score == 10.0

    def test_empty_title_discovery_skipped(self, dnb, item):
        n = item(title='Existing')
        d = item(title='')
        merged, novel, corroborated = dnb.merge_discovery_items([n], [d])
        assert len(merged) == 1 and novel == [] and corroborated == 0


class TestScoreRepoRadar:
    def test_release_rationale_and_boost(self, dnb):
        text = 'A new release of the tool.'
        with_rel, r_rel, _ = dnb.score_repo_radar(text, 'some/repo', has_release=True)
        without, r_without, _ = dnb.score_repo_radar(text, 'some/repo', has_release=False)
        assert with_rel == pytest.approx(without + 0.9)
        assert 'new release landed in a tracked repo' in r_rel
        assert 'tracked repo saw fresh activity in the last 24h' in r_without

    def test_adjacent_repo_bonus(self, dnb):
        s_rel, r_rel, _ = dnb.score_repo_radar('release notes', 'openclaw/openclaw', has_release=True)
        s_other, r_other, _ = dnb.score_repo_radar('release notes', 'random/repo', has_release=True)
        assert s_rel == pytest.approx(s_other + 0.4)
        assert 'directly adjacent to your tooling world' in r_rel
        assert 'directly adjacent to your tooling world' not in r_other

    def test_security_term_bonus(self, dnb, monkeypatch):
        monkeypatch.setattr(dnb, 'CYBER_KEYWORDS', {'alpha'})
        monkeypatch.setattr(dnb, 'AI_KEYWORDS', set())
        s_plain, r_plain, _ = dnb.score_repo_radar('alpha alpha', 'x/y', has_release=False)
        s_sec, r_sec, _ = dnb.score_repo_radar('alpha security patch', 'x/y', has_release=False)
        assert s_sec == pytest.approx(s_plain + 0.4)
        assert 'may affect security or reliability work' in r_sec
        assert 'may affect security or reliability work' not in r_plain

    def test_keyword_bonus_capped_at_12(self, dnb, monkeypatch):
        kws = {'alpha', 'beta', 'gamma', 'delta', 'eps', 'zeta', 'eta', 'theta'}
        monkeypatch.setattr(dnb, 'CYBER_KEYWORDS', kws)
        monkeypatch.setattr(dnb, 'AI_KEYWORDS', set())
        text = ' '.join(sorted(kws))  # 8 hits × 0.18 = 1.44 → capped at 1.2
        score, rationale, topic = dnb.score_repo_radar(text, 'x/y', has_release=False)
        assert score == pytest.approx(7.1)  # 5.9 base + 1.2 capped bonus
        assert 'matches AI/security/tooling priorities' in rationale
        assert topic == 'security'  # 8 cyber hits vs 0 ai hits

    def test_theoretical_max_score(self, dnb, monkeypatch):
        # Every bonus maxed: 5.9 base + 0.9 release + 0.4 adjacent + 1.2 keyword
        # cap + 0.4 security-term = 8.8. The function's min(10.0, ...) cap is
        # defensive — no bonus combination reaches it.
        kws = {f'kw{i}' for i in range(20)}
        monkeypatch.setattr(dnb, 'CYBER_KEYWORDS', kws)
        monkeypatch.setattr(dnb, 'AI_KEYWORDS', set())
        score, _, _ = dnb.score_repo_radar(
            ' '.join(sorted(kws)) + ' security patch fix', 'openclaw/openclaw', has_release=True)
        assert score == pytest.approx(8.8)
