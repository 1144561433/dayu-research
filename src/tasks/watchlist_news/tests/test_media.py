import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixture_scope import fixture_init
from common import ASSETS, read, write
from collect import media_registry, query_text, rss, snapshot


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = self.root / 'news'
        self.watchlist = self.root / 'watchlist.json'
        self.sources = self.root / 'sources.json'
        self.media = self.root / 'media.json'
        write(self.watchlist, {'companies': [dict(company_id='new_company', display_name='测试', enabled=True,
                                                securities=[dict(market='US', ticker='TEST')])]})
        write(self.sources, {'new_company': dict(search_en='"Alpha" OR "Beta"', search_zh='甲 OR 乙', official_urls=[])})
        self.en = dict(source_id='wire', provider='Fixture Wire', enabled=True, language='en',
                       domains=['wire.example.org'], discovery_method='google_news_rss_site_query',
                       access_limitations='合成来源；正文和原页日期待核')
        self.zh = {**self.en, 'source_id': 'zhwire', 'provider': '合成中文媒体', 'language': 'zh',
                   'domains': ['zh.example.org']}
        write(self.media, {'version': 1, 'sources': [self.en, self.zh, {**self.en, 'source_id': 'disabled', 'enabled': False}]})

    def init(self):
        return fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:00:00+08:00',
                               ['2026-10-27T08:00:00+08:00'], 'Asia/Shanghai', media_sources=self.media)

    def response(self, url, body=None, status=200, **kwargs):
        if body is None:
            body = b'''<rss><channel><item><title>Fixture headline</title><link>https://news.google.com/rss/articles/fixture</link>
                <pubDate>Tue, 27 Oct 2026 00:00:00 GMT</pubDate><description>Aggregator snippet only</description>
                <source url="https://different.example.org">Different publisher</source></item></channel></rss>'''
        def raise_for_status():
            if status >= 400:
                import requests
                raise requests.HTTPError('fixture restriction')
        return SimpleNamespace(content=body, status_code=status, url=url, raise_for_status=raise_for_status)

    def test_fixed_sources_are_executable_and_language_scoped(self):
        sources = media_registry(ASSETS / 'media_sources.json')['sources']
        self.assertEqual({s['source_id'] for s in sources}, {'reuters', 'ap', 'cls', 'yicai', 'stcn'})
        self.assertEqual({s['language'] for s in sources if s['source_id'] in ('reuters', 'ap')}, {'en'})
        self.assertEqual({s['language'] for s in sources if s['source_id'] in ('cls', 'yicai', 'stcn')}, {'zh'})
        with patch('requests.get', side_effect=self.response) as request:
            run = fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:00:00+08:00',
                                  ['2026-10-27T08:00:00+08:00'], 'Asia/Shanghai')
            rss(run)
        self.assertEqual(request.call_count, 7)  # two broad searches and one per configured source

    def test_corrected_search_alias_replaces_current_coverage_without_erasing_history(self):
        run = self.init()
        with patch('requests.get', side_effect=RuntimeError('fictional old query failure')):
            rss(run)
        before = read(run/'workpapers/rss_access.json')
        seeds = read(run/'workpapers/sources.json')
        seeds['new_company'].update(search_en='Corrected issuer', search_zh='更正主体')
        write(run/'workpapers/sources.json', seeds)
        with patch('requests.get', side_effect=self.response):
            rss(run, retry_failed=True)
        access = read(run/'workpapers/rss_access.json')
        self.assertEqual(before, access[:len(before)])
        coverage = read(run/'workpapers/media_discovery_coverage.json')['coverage']
        self.assertTrue(coverage)
        for row in coverage:
            self.assertEqual([], row['unresolved_queries'])
            self.assertEqual('returned_index_leads', row['status'])
            self.assertTrue(all(c['success'] for c in row['queries']))

    def test_query_scope_and_discovery_identity_survive_dedup(self):
        run = self.init()
        with patch('requests.get', side_effect=self.response) as request:
            rss(run)
        self.assertEqual(request.call_count, 4)
        queries = [parse_qs(urlparse(call.args[0]).query)['q'][0] for call in request.call_args_list]
        self.assertTrue(any(q.startswith('("Alpha" OR "Beta") (site:wire.example.org) after:') for q in queries))
        self.assertTrue(any(q.startswith('(甲 OR 乙) (site:zh.example.org) after:') for q in queries))
        self.assertFalse(any('site:disabled' in q for q in queries))
        lead = read(run / 'workpapers/leads.json')[0]
        self.assertEqual(len(lead['discoveries']), 4)
        self.assertEqual({d['discovery_source_id'] for d in lead['discoveries']}, {'broad', 'wire', 'zhwire'})
        self.assertEqual(lead['publisher_raw'], 'Different publisher')
        self.assertTrue(lead['date_requires_review'])
        self.assertFalse(lead['publication_time_verified'])
        self.assertFalse(lead['article_body_verified'])
        self.assertFalse(lead['publisher_identity_verified'])
        raw = [json.loads(line) for line in (run / 'raw_news.jsonl').read_text().splitlines()]
        targeted = next(row for row in raw if row['discovery_source_id'] == 'wire')
        self.assertEqual(targeted['target_provider'], 'Fixture Wire')
        self.assertEqual(targeted['publisher_raw'], 'Different publisher')
        self.assertEqual(targeted['aggregation_provider'], 'Google News')
        self.assertEqual((run / targeted['source_file']).read_bytes(), self.response('').content)
        self.assertNotIn('published_at_parsed', targeted)
        self.assertEqual(read(run / 'workpapers/media_discovery_coverage.json')['disabled_sources'], ['disabled'])

    def test_media_snapshot_is_fixed_for_the_run(self):
        run = self.init()
        write(self.media, {'version': 1, 'sources': []})
        with patch('requests.get', side_effect=self.response) as request:
            rss(run)
        self.assertEqual(request.call_count, 4)
        self.assertEqual(read(run / 'workpapers/media_sources.json')['sources'][0]['source_id'], 'wire')
        self.assertTrue(read(run / 'run.json')['media_sources_sha256'])

    def test_missing_or_modified_snapshot_is_not_misclassified_as_legacy(self):
        run = self.init()
        path = run / 'workpapers/media_sources.json'
        write(path, {'version': 1, 'sources': []})
        with patch('requests.get', side_effect=AssertionError('changed snapshot must stop before retrieval')):
            with self.assertRaisesRegex(ValueError, '快照缺失或哈希变化'):
                rss(run)
            path.unlink()
            with self.assertRaisesRegex(ValueError, '快照缺失或哈希变化'):
                rss(run)

    def test_failed_source_keeps_error_original_and_only_explicit_retry_retries(self):
        run = self.init()
        def blocked(url, **kwargs):
            return self.response(url, b'<html>Access denied</html>', 403) if 'site%3Awire.example.org' in url else self.response(url)
        with patch('requests.get', side_effect=blocked) as request:
            rss(run)
            rss(run)
            self.assertEqual(request.call_count, 4)
        failed = next(row for row in read(run / 'workpapers/rss_access.json') if not row['success'])
        self.assertEqual((run / failed['path']).read_bytes(), b'<html>Access denied</html>')
        coverage = read(run / 'workpapers/media_discovery_coverage.json')['coverage']
        self.assertEqual(next(row for row in coverage if row['discovery_source_id'] == 'wire')['status'], 'incomplete')
        with patch('requests.get', side_effect=self.response) as request:
            rss(run, retry_failed=True)
            self.assertEqual(request.call_count, 1)
        access = read(run / 'workpapers/rss_access.json')
        self.assertEqual(len(access), 5)
        self.assertEqual((run / failed['path']).read_bytes(), b'<html>Access denied</html>')
        self.assertNotEqual(access[-1]['path'], failed['path'])

    def test_capped_targeted_search_retains_site_scope_and_daily_gap(self):
        write(self.media, {'version': 1, 'sources': [self.en]})
        run = self.init()
        item = '<item><title>Capped</title><link>https://example.org/cap</link><pubDate>Tue, 27 Oct 2026 00:00:00 GMT</pubDate></item>'
        capped = ('<rss><channel>' + item * 100 + '</channel></rss>').encode()
        def get(url, **kwargs):
            return self.response(url, capped if 'site%3Awire.example.org' in url else b'<rss><channel/></rss>')
        with patch('requests.get', side_effect=get) as request:
            rss(run)
            self.assertEqual(request.call_count, 6)
            rss(run)
            self.assertEqual(request.call_count, 6)
        access = [row for row in read(run / 'workpapers/rss_access.json') if row['discovery_source_id'] == 'wire']
        self.assertEqual(len(access), 4)
        self.assertTrue(all('(site:wire.example.org)' in row['query'] for row in access))
        self.assertTrue(all(row['possibly_truncated'] for row in access))
        coverage = next(row for row in read(run / 'workpapers/media_discovery_coverage.json')['coverage']
                        if row['discovery_source_id'] == 'wire')
        self.assertEqual(coverage['status'], 'incomplete')
        self.assertEqual(len(coverage['unresolved_queries']), 3)
        self.assertEqual(coverage['body_coverage'], 'not_established')

    def test_legacy_run_preserves_queries_and_does_not_inject_new_sources(self):
        run = self.init()
        (run / 'workpapers/media_sources.json').unlink()
        meta = read(run / 'run.json')
        meta.pop('media_sources_sha256')
        meta.pop('coverage_version')
        write(run / 'run.json', meta)
        seed = read(run / 'workpapers/sources.json')['new_company']
        captures = []
        for lang in ('en', 'zh'):
            query = query_text(seed, lang, meta['windows']['new_company']['start'], meta['cutoff'], group_alias=False)
            cap = snapshot(run, 'new_company', '.xml', b'<rss><channel/></rss>')
            captures.append(dict(company_id='new_company', lang=lang, query=query, success=True, item_count=0, **cap))
        write(run / 'workpapers/rss_access.json', captures)
        with patch('requests.get', side_effect=AssertionError('legacy resume must not change query scope')):
            rss(run)
        self.assertEqual(read(run / 'workpapers/rss_access.json'), captures)
        coverage = read(run / 'workpapers/media_discovery_coverage.json')
        self.assertEqual(coverage['configuration_status'], 'legacy_without_media_snapshot')
        from review import check_media_coverage
        check_media_coverage(run, {'new_company': {'status': 'complete'}})
        self.assertEqual({r['discovery_source_id'] for r in coverage['coverage']}, {'broad'})
        self.assertFalse((run / 'workpapers/media_sources.json').exists())

    def test_successful_http_non_rss_remains_failed_and_config_rejects_query_injection(self):
        run = self.init()
        with patch('requests.get', side_effect=lambda url, **kwargs: self.response(url, b'<html><body>Consent</body></html>')):
            rss(run)
        self.assertTrue(all(not row['success'] for row in read(run / 'workpapers/rss_access.json')))
        self.assertEqual(read(run / 'workpapers/leads.json'), [])
        write(self.media, {'version': 1, 'sources': [{**self.en, 'domains': ['wire.example.org OR company']}]})
        with self.assertRaisesRegex(ValueError, '域名非法'):
            media_registry(self.media)


if __name__ == '__main__':
    unittest.main()
