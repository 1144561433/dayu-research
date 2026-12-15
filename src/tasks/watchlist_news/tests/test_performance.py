import asyncio
import copy
import json
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect
import review as review_tools
import run as task
from fixture_scope import fixture_init
from common import capture_id, read, sha, timed_stage, write
from collect import snapshot
from fake_browser import BrowserFixture, ready_fixture


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.watchlist = self.root / 'watchlist.json'
        self.sources = self.root / 'sources.json'
        self.media = self.root / 'media.json'
        write(self.watchlist, {'companies': [dict(company_id=cid, display_name=cid, enabled=True,
               securities=[dict(market='US', ticker=cid.upper().replace('_', ''))]) for cid in ('dynamic_one', 'dynamic_two')]})
        write(self.sources, {})
        write(self.media, {'version': 1, 'sources': []})
        self.run = fixture_init(self.root / 'news', self.watchlist, self.sources,
            '2026-10-27T08:00:00+08:00', ['2026-10-27T08:00:00+08:00'], 'Asia/Shanghai', media_sources=self.media)

    def target(self, key, **extra):
        return dict(company_id='dynamic_one', key=key, url='https://example.org/' + key, kind='article', **extra)

    def capture(self, key='one', body='Navigation\n2026-10-27T07:00:00+08:00\nFixture original quotation.'):
        html = snapshot(self.run, 'dynamic_one', '.html', b'<meta property="article:published_time" content="2026-10-27T07:00:00+08:00"><article>Fixture</article>')
        text = snapshot(self.run, 'dynamic_one', '.txt', body.encode())
        cap = {**html, 'text': text, 'mode': 'headless', 'success': True, 'url': 'https://example.org/'+key,
               'final_url': 'https://example.org/'+key, 'retrieved_at': '2026-10-27T08:00:00+08:00', 'title': 'Fixture'}
        return {**self.target(key), 'attempts': [cap], 'success': True}

    def judgments(self, cap):
        companies = {}
        for cid in read(self.run / 'run.json')['windows']:
            companies[cid] = {field: '人工合成判断及证据' for field in review_tools.COMPANY_TEXT}
            companies[cid].update(status='partial', gaps=['合成未完成检查'])
        return dict(audit_path='workpapers/audit.md', companies=companies, events=[dict(
            company_id='dynamic_one', event_id='LOCAL-fixture-event', major=True, title='人工事件标题', fact='人工核对后的事实',
            investment_readthrough='人工判断', next_check='人工下一核查点', date_basis='人工核对原页meta日期',
            event_date='2026-10-27', verification='媒体报道', dedup_note='人工去重依据',
            published_at='2026-10-27T07:00:00+08:00', date_precision='timestamp', sources=[dict(
                capture_id=capture_id(cap), provider='人工核定媒体', title='人工核定原标题', source_type='媒体报道',
                published_raw='2026-10-27T07:00:00+08:00', quote_raw='Fixture original quotation.', locator='正文第3行',
                body_lines=[3, 3], date_evidence=dict(path=cap['path'], quote_raw='2026-10-27T07:00:00+08:00'))])], exclusions=[])

    def test_permission_denial_stops_batch_launches_only_when_confirmed(self):
        class FailedLaunch(BrowserFixture):
            async def launch(self, **kwargs):
                self.launches.append(kwargs['headless'])
                raise RuntimeError(self.message)
        denied = 'MachPortRendezvousServer bootstrap_check_in Permission denied (1100)'
        for stage, message, attempts in [('denied', denied, [True]), ('other', 'TargetClosedError', [True, False])]:
            fixture = FailedLaunch()
            fixture.message = message
            with patch('playwright.async_api.async_playwright', return_value=fixture):
                asyncio.run(collect.pages(self.run, [self.target('a'), self.target('b')], stage))
            self.assertEqual(fixture.launches, attempts)
            rows = read(self.run / f'workpapers/{stage}_access.json')
            self.assertTrue(all(row['complete'] and not row['success'] for row in rows))
            self.assertEqual([len(r['attempts']) for r in rows], [len(attempts)] * 2)

    def test_bounded_concurrency_fallback_failures_and_attempt_timing(self):
        fixture = BrowserFixture()
        targets = [self.target(str(i)) for i in range(10)] + [self.target('fallback-a'), self.target('fallback-b'), self.target('blocked'), self.target('exception')]
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=ready_fixture):
            asyncio.run(collect.pages(self.run, targets, 'parallel', headless_workers=3, normal_workers=1))
        rows = read(self.run / 'workpapers/parallel_access.json')
        self.assertEqual(len(rows), len(targets))
        self.assertLessEqual(fixture.maximum['headless'], 3)
        self.assertGreater(fixture.maximum['headless'], 1)
        self.assertEqual(fixture.maximum['normal'], 1)
        self.assertCountEqual(fixture.launches, ['headless', 'normal'])
        for row in rows:
            self.assertTrue(row['complete'])
            modes = [a['mode'] for a in row['attempts']]
            self.assertEqual(modes[0], 'headless')
            if not row['attempts'][0]['success']:
                self.assertEqual(modes, ['headless', 'normal'])
            for cap in row['attempts']:
                self.assertGreaterEqual(cap['elapsed_seconds'], 0)
                self.assertTrue(cap['completed_at'])
                if 'path' in cap:
                    self.assertEqual(sha(self.run / cap['path']), cap['sha256'])
                    self.assertEqual(sha(self.run / cap['text']['path']), cap['text']['sha256'])
        self.assertEqual(sum(row['success'] for row in rows), 12)

    def test_interrupted_failed_headless_resumes_normal_without_repeating_headless(self):
        fixture = BrowserFixture()
        original_write = collect.write
        def interrupt(path, value):
            original_write(path, value)
            if path.name == 'resume_access.json' and value[-1]['attempts']:
                raise asyncio.CancelledError('fixture interruption after persisted headless')
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=ready_fixture), patch('collect.write', side_effect=interrupt):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(collect.pages(self.run, [self.target('fallback')], 'resume'))
        first = read(self.run / 'workpapers/resume_access.json')[0]
        self.assertFalse(first['complete'])
        original_hash = sha(self.run / first['attempts'][0]['path'])
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=ready_fixture):
            asyncio.run(collect.pages(self.run, [self.target('fallback')], 'resume'))
        result = read(self.run / 'workpapers/resume_access.json')[0]
        self.assertEqual([a['mode'] for a in result['attempts']], ['headless', 'normal'])
        self.assertEqual([mode for _, mode in fixture.order], ['headless', 'normal'])
        self.assertTrue(result['complete'])
        self.assertTrue(result['success'])
        self.assertEqual(sha(self.run / result['attempts'][0]['path']), original_hash)

    def test_retry_and_stage_isolation_preserve_every_original(self):
        fixture = BrowserFixture()
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=ready_fixture):
            asyncio.run(collect.pages(self.run, [self.target('blocked')], 'first'))
            before = read(self.run / 'workpapers/first_access.json')
            asyncio.run(collect.pages(self.run, [self.target('blocked')], 'first'))
            self.assertEqual(len(fixture.order), 2)
            asyncio.run(collect.pages(self.run, [self.target('blocked')], 'first', retry_failed=True))
            asyncio.run(collect.pages(self.run, [self.target('blocked')], 'second', normal_only=True))
        after = read(self.run / 'workpapers/first_access.json')
        self.assertEqual(after[0], before[0])
        self.assertEqual(len(after), 2)
        paths = [cap['path'] for row in after for cap in row['attempts']]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual([a['mode'] for a in read(self.run / 'workpapers/second_access.json')[0]['attempts']], ['normal'])

    def test_readiness_waits_for_late_body_and_date_and_bounds_missing_selector(self):
        class Clock:
            value = 0.0
            def now(self): return self.value
            async def sleep(self, duration): self.value += duration
        class Page:
            async def evaluate(self, script, selector):
                return {'selected': clock.value >= 1.0, 'text': 'Late body' if clock.value >= 1.0 else 'Navigation',
                        'dates': ['late date'] if clock.value >= 1.4 else []}
        clock = Clock()
        with patch('collect.time.monotonic', side_effect=clock.now), patch('collect.asyncio.sleep', side_effect=clock.sleep):
            ready = asyncio.run(collect.wait_ready(Page(), {}))
        self.assertTrue(ready['stable'])
        self.assertGreaterEqual(ready['waited_ms'], 1900)
        clock = Clock()
        class Missing:
            async def evaluate(self, script, selector): return {'selected': False, 'text': 'Navigation', 'dates': []}
        with patch('collect.time.monotonic', side_effect=clock.now), patch('collect.asyncio.sleep', side_effect=clock.sleep):
            ready = asyncio.run(collect.wait_ready(Missing(), {'ready_selector': '#article', 'ready_timeout_ms': 1000}))
        self.assertFalse(ready['selected'])
        self.assertFalse(ready['stable'])
        self.assertEqual(ready['waited_ms'], 1000)

    def test_missing_explicit_selector_triggers_normal_retry(self):
        fixture = BrowserFixture()
        async def absent(page, target): return dict(selected=False, stable=False)
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=absent):
            asyncio.run(collect.pages(self.run, [self.target('ordinary', ready_selector='#article')], 'selector'))
        row = read(self.run / 'workpapers/selector_access.json')[0]
        self.assertEqual([a['mode'] for a in row['attempts']], ['headless', 'normal'])
        self.assertFalse(row['success'])

    def test_unstable_container_retries_normal_and_legacy_completed_row_skips(self):
        fixture = BrowserFixture()
        async def settle(page, target): return dict(selected=True, stable=page.mode == 'normal')
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=settle):
            asyncio.run(collect.pages(self.run, [self.target('late')], 'late'))
        row = read(self.run / 'workpapers/late_access.json')[0]
        self.assertEqual([a['mode'] for a in row['attempts']], ['headless', 'normal'])
        self.assertTrue(row['success'])
        row.pop('complete')
        write(self.run / 'workpapers/legacy_access.json', [row])
        with patch('playwright.async_api.async_playwright', side_effect=AssertionError('completed legacy access must be reused')):
            asyncio.run(collect.pages(self.run, [self.target('late')], 'legacy'))

    def test_unresolved_aggregator_skips_redundant_article_wait_and_preserves_both_attempts(self):
        fixture = BrowserFixture()
        target = {**self.target('unresolved'), 'url': 'https://news.google.com/rss/articles/fixture'}
        with patch('playwright.async_api.async_playwright', return_value=fixture), patch('collect.wait_ready', side_effect=AssertionError('unresolved aggregate is not an article')):
            asyncio.run(collect.pages(self.run, [target], 'unresolved'))
        row = read(self.run / 'workpapers/unresolved_access.json')[0]
        self.assertEqual([a['mode'] for a in row['attempts']], ['headless', 'normal'])
        self.assertFalse(row['success'])
        self.assertTrue(all(a['readiness']['method'] == 'unresolved_aggregator' for a in row['attempts']))
        self.assertTrue(all((self.run / a['path']).exists() for a in row['attempts']))

    def test_delayed_aggregator_redirect_records_captured_publisher_url(self):
        fixture = BrowserFixture()
        target = {**self.target('redirected'), 'url': 'https://news.google.com/rss/articles/fixture'}
        async def redirected(page, *args, **kwargs):
            page.url = 'https://example.org/publisher-article'
        with patch('playwright.async_api.async_playwright', return_value=fixture), \
                patch('fake_browser.Page.wait_for_url', new=redirected), \
                patch('collect.wait_ready', side_effect=ready_fixture):
            asyncio.run(collect.pages(self.run, [target], 'redirected'))
        row = read(self.run / 'workpapers/redirected_access.json')[0]
        self.assertTrue(row['success'])
        self.assertEqual(row['attempts'][0]['url'], target['url'])
        self.assertEqual(row['attempts'][0]['final_url'], 'https://example.org/publisher-article')

    def test_packet_is_small_dynamic_preserves_full_numbered_body_and_raw_dates(self):
        body = 'Navigation\n2026-10-27T07:00:00+08:00\n' + ('Fixture original quotation.\n' * 300)
        rows = [self.capture(str(i), body) for i in range(45)]
        write(self.run / 'workpapers/articles_access.json', rows)
        index_path = review_tools.packet(self.run)
        index = read(index_path)
        self.assertEqual({c['company_id'] for c in index['companies']}, {'dynamic_one', 'dynamic_two'})
        self.assertLess(index_path.stat().st_size, 2000)
        company = read(self.run / 'workpapers/review_packet/dynamic_one/index.json')
        self.assertEqual(len(company['capture_pages']), 2)
        candidates = read(self.run / 'workpapers/article_candidates.json')
        self.assertNotIn('body_raw', candidates[0])
        self.assertEqual(candidates[0]['date_candidates_raw'][0]['value_raw'], '2026-10-27T07:00:00+08:00')
        detail = read(self.run / 'workpapers/review_packet/dynamic_one' / (candidates[0]['capture_id']+'.json'))
        numbered = (self.run / detail['numbered_body_path']).read_text()
        self.assertIn('3\tFixture original quotation.', numbered)
        self.assertEqual(review_tools.evidence_lines(self.run, candidates[0]['capture_id'], 3, 4),
                         '3\tFixture original quotation.\n4\tFixture original quotation.')
        with self.assertRaises(ValueError):
            review_tools.evidence_lines(self.run, candidates[0]['capture_id'], 1, 121)
        self.assertEqual(read(self.run / 'workpapers/judgments.json')['companies']['dynamic_two']['status'], 'pending')

    def test_extraction_cache_cannot_repoint_body_and_original_hash_changes_stop(self):
        row = self.capture()
        write(self.run / 'workpapers/articles_access.json', [row])
        candidate = collect.extract(self.run)[0]
        path = self.run / 'workpapers/extracted' / (candidate['capture_id']+'.json')
        cached = read(path)
        cached['body_path'] = 'workpapers/another.txt'
        write(path, cached)
        with self.assertRaisesRegex(ValueError, '缓存正文'):
            collect.extract(self.run)
        path.unlink()
        (self.run / row['attempts'][0]['text']['path']).write_text('Changed original')
        with self.assertRaisesRegex(ValueError, '原件哈希变化'):
            collect.extract(self.run)

    def test_assembly_uses_manual_facts_and_original_metadata_but_never_approves(self):
        row = self.capture()
        write(self.run / 'workpapers/articles_access.json', [row])
        manual = self.judgments(row['attempts'][0])
        manual.update(approved=True, reviewed_at='2026-10-27T08:05:00+08:00')
        path = self.run / 'workpapers/judgments.json'
        write(path, manual)
        output = read(review_tools.assemble(self.run, path))
        self.assertFalse(output['approved'])
        self.assertEqual(output['reviewed_at'], '')
        self.assertEqual(output['events'][0]['fact'], '人工核对后的事实')
        source = output['events'][0]['sources'][0]
        self.assertEqual(source['path'], row['attempts'][0]['path'])
        self.assertEqual(source['text_sha256'], row['attempts'][0]['text']['sha256'])
        self.assertEqual(source['body_lines'], [3, 3])
        with self.assertRaisesRegex(ValueError, '尚未完成'):
            task.finalize(self.run)
        (self.run / 'workpapers/audit.md').write_text('人工合成审核底稿')
        output.update(approved=True, reviewed_at='2026-10-27T08:05:00+08:00')
        write(self.run / 'workpapers/review.json', output)
        task.validate(self.run, read(self.run / 'run.json'), output)
        with self.assertRaisesRegex(ValueError, '已批准'):
            review_tools.assemble(self.run, path)
        task.finalize(self.run)
        before = sha(self.run / 'workpapers/review.json')
        with self.assertRaisesRegex(ValueError, '已完成'):
            review_tools.packet(self.run)
        with self.assertRaisesRegex(ValueError, '已完成'):
            review_tools.assemble(self.run, path)
        self.assertEqual(sha(self.run / 'workpapers/review.json'), before)

    def test_unknown_original_date_cannot_confirm_an_event(self):
        row = self.capture()
        write(self.run / 'workpapers/articles_access.json', [row])
        manual = self.judgments(row['attempts'][0])
        event = manual['events'][0]
        event['sources'][0].update(published_raw='未知', date_evidence=dict(status='unknown', reason='无原页日期'))
        path = self.run / 'workpapers/judgments.json'
        write(path, manual)
        output = read(review_tools.assemble(self.run, path))
        (self.run / 'workpapers/audit.md').write_text('合成核验')
        output.update(approved=True, reviewed_at='2026-10-27T08:05:00+08:00')
        meta = read(self.run / 'run.json')
        with self.assertRaisesRegex(ValueError, '全部原页日期未知'):
            task.validate(self.run, meta, output)
        output['events'][0].update(verification='未核实线索', published_at=None, date_precision='unknown')
        task.validate(self.run, meta, output)

    def test_assembly_rejects_escape_missing_capture_bad_quote_lines_and_date_evidence(self):
        row = self.capture()
        write(self.run / 'workpapers/articles_access.json', [row])
        manual = self.judgments(row['attempts'][0])
        path = self.run / 'workpapers/judgments.json'
        for change in ({'capture_id': 'CAP-absent'}, {'body_lines': [0, 3]}, {'quote_raw': 'Not in body'},
                       {'date_evidence': {'path': '../../escape', 'quote_raw': 'anything'}},
                       {'date_evidence': {'path': row['attempts'][0]['path'], 'quote_raw': 'RSS date is not original date'}}):
            changed = copy.deepcopy(manual)
            changed['events'][0]['sources'][0].update(change)
            write(path, changed)
            with self.assertRaises(ValueError):
                review_tools.assemble(self.run, path)
        with self.assertRaisesRegex(ValueError, '路径超出'):
            review_tools.assemble(self.run, '../../escape.json')
        changed = copy.deepcopy(manual)
        changed['companies']['dynamic_one']['status'] = 'completed_with_stated_scope'
        changed['companies']['dynamic_one']['gaps'] = []
        write(path, changed)
        write(self.run / 'workpapers/media_discovery_coverage.json', {'coverage': [
            {'company_id': 'dynamic_one', 'status': 'incomplete'}]})
        with self.assertRaisesRegex(ValueError, '索引缺口'):
            review_tools.assemble(self.run, path)

    def test_stage_timing_has_success_and_failure_end_records(self):
        with timed_stage(self.run, 'fixture-success'):
            pass
        with self.assertRaises(RuntimeError):
            with timed_stage(self.run, 'fixture-failure'):
                raise RuntimeError('fixture failure payload must not be recorded')
        path = self.run / 'workpapers/stages.jsonl'
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([r['event'] for r in rows], ['started', 'finished', 'started', 'finished'])
        self.assertEqual(rows[0]['stage_id'], rows[1]['stage_id'])
        self.assertEqual(rows[1]['status'], 'completed')
        self.assertEqual(rows[3]['status'], 'failed')
        self.assertGreaterEqual(rows[3]['elapsed_seconds'], 0)
        self.assertNotIn('payload', path.read_text())

    def test_cli_packet_and_assembly_record_real_stage_ends(self):
        row = self.capture()
        write(self.run / 'workpapers/articles_access.json', [row])
        with patch.object(sys, 'argv', ['run.py', 'packet', '--run', str(self.run)]), patch.object(sys, 'stdout', io.StringIO()):
            task.main()
        write(self.run / 'workpapers/judgments.json', self.judgments(row['attempts'][0]))
        with patch.object(sys, 'argv', ['run.py', 'assemble-review', '--run', str(self.run), '--judgments', 'workpapers/judgments.json']), patch.object(sys, 'stdout', io.StringIO()):
            task.main()
        logs = [json.loads(line) for line in (self.run / 'workpapers/stages.jsonl').read_text().splitlines()]
        self.assertEqual([(x['stage'], x.get('status')) for x in logs if x['event'] == 'finished'],
                         [('packet', 'completed'), ('assemble-review', 'completed')])
        self.assertTrue(all(x.get('elapsed_seconds', 0) >= 0 for x in logs))
        self.assertFalse(read(self.run / 'workpapers/review.json')['approved'])
