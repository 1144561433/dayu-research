import asyncio
import copy
import json
from pathlib import Path
import sys
import tempfile
import contextlib
import io
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run as task
from fixture_scope import fixture_init
from src.tasks.company_scope import select
from src.notifications.transport import TransportResult
from common import read, sha, write
from collect import query_text, snapshot, pages, rss, extract


class TaskTests(unittest.TestCase):
    def setUp(self):
        platform_patch = patch.object(task.sys, 'platform', 'darwin')
        platform_patch.start()
        self.addCleanup(platform_patch.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.base = self.root / 'news'
        self.watchlist = self.root / 'watchlist.json'
        self.sources = self.root / 'sources.json'
        self.media_sources = self.root / 'media_sources.json'
        write(self.watchlist, {'companies': [dict(company_id='test', display_name='测试', enabled=True,
                                                securities=[dict(market='US', ticker='TEST')])]})
        write(self.sources, {'test': dict(search_en='Test company', search_zh='测试公司', official_urls=[])})
        write(self.media_sources, {'version': 1, 'sources': []})

    def init(self, date='2026-10-27T08:00:00+08:00'):
        return fixture_init(self.base, self.watchlist, self.sources, date, [date], 'Asia/Shanghai',
                               media_sources=self.media_sources)

    def reviewed(self, run, partial=False, *, collect=True):
        if collect and not partial and not (run / 'workpapers/rss_access.jsonl').exists():
            from types import SimpleNamespace
            response = SimpleNamespace(content=b'<rss><channel/></rss>', url='https://example.org',
                                       status_code=200, raise_for_status=lambda: None)
            with patch('requests.get', return_value=response):
                rss(run)

        review = read(run / 'workpapers/review.json')
        review.update(approved=True, reviewed_at='2026-10-27T08:05:00+08:00')
        for company in review['companies'].values():
            company.update(status='partial' if partial else 'completed_with_stated_scope', gaps=['fixture gap'] if partial else [])
            for field in ('coverage', 'financial_checks', 'identity_check', 'search_check', 'official_check', 'forward_check', 'reverse_check', 'dedup_check'):
                company[field] = '合成测试证据；非真实研究结论'
        (run / 'workpapers/audit.md').write_text('合成测试审核；非真实研究结论')
        for company in review['companies'].values():
            company['official_evidence'] = dict(path='workpapers/audit.md', sha256=sha(run / 'workpapers/audit.md'))
        if not partial and (run / 'workpapers/media_discovery_coverage.json').is_file():
            review['discovery_evidence'] = dict(
                coverage_sha256=sha(run / 'workpapers/media_discovery_coverage.json'), official={})
        write(run / 'workpapers/review.json', review)
        return review

    def event(self, run):
        cap = snapshot(run, 'test', '.txt', b'Original quotation from fixture.')
        return dict(company_id='test', event_id='EVENT-fixture', major=True, title='具体测试事件', fact='测试事实',
                    investment_readthrough='测试判断', next_check='测试核查点', event_date='2026-10-27',
                    date_basis='fixture original date', dedup_note='fixture event', verification='媒体报道',
                    published_at='2026-10-27T07:00:00+08:00', date_precision='timestamp', sources=[dict(
                        source_id='LOCAL-fixture', provider='Fixture', title='Fixture article', source_type='媒体',
                        url='https://example.org/fixture', published_raw='2026-10-27',
                        retrieved_at='2026-10-27T08:00:00+08:00', **cap, text_path=cap['path'],
                        text_sha256=cap['sha256'], quote_raw='Original quotation', locator='paragraph 1', body_lines=[1, 1])])

    def test_trigger_dedup_uses_instants(self):
        cutoff = '2026-10-27T08:00:00+08:00'
        alias = '2026-10-27T00:00:00+00:00'
        with self.assertRaisesRegex(ValueError, '重复'):
            fixture_init(self.base, self.watchlist, self.sources, cutoff, [cutoff, alias],
                            'Asia/Shanghai', media_sources=self.media_sources)
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        with self.assertRaisesRegex(ValueError, '已有研究结果'):
            fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T09:00:00+08:00',
                            [alias], 'Asia/Shanghai', media_sources=self.media_sources)

    def test_separate_events_can_quote_different_lines_of_one_capture(self):
        run = self.init()
        review = self.reviewed(run)
        first = self.event(run)
        source = first['sources'][0]
        path = run / source['path']
        path.write_text('Original quotation\nSecond quote')
        source.update(sha256=sha(path), text_sha256=sha(path))
        second = copy.deepcopy(first)
        second['event_id'] = 'different'
        second['sources'][0].update(quote_raw='Second quote', body_lines=[2, 2])
        review['events'] = [first, second]
        raw, _ = task.validate(run, read(run / 'run.json'), review)
        self.assertEqual([item['body_lines'] for item in raw], [[1, 1], [2, 2]])
        second['sources'][0]['body_lines'] = [1, 1]
        with self.assertRaisesRegex(ValueError, '引文'):
            task.validate(run, read(run / 'run.json'), review)

    def test_same_day_needs_upper_bound_or_partial_unverified(self):
        run = self.init()
        meta = read(run / 'run.json')
        review = self.reviewed(run)
        event = self.event(run)
        review['events'] = [event]
        event.update(date_precision='day', date_basis='时刻未知 Asia/Shanghai',
                     published_at='2026-10-27T00:00:00+08:00')
        task.validate(run, meta, review)
        event['sources'][0]['retrieved_at'] = '2026-10-27T13:00:00+08:00'
        with self.assertRaisesRegex(ValueError, '公开上界'):
            task.validate(run, meta, review)
        event['sources'].append(dict(event['sources'][0],retrieved_at='2026-10-27T07:00:00+08:00'))
        with self.assertRaisesRegex(ValueError, '公开上界'):
            task.validate(run, meta, review)
        event['sources'].pop()
        event.update(public_by='2026-10-27T07:55:00+08:00', public_by_basis='早报存档')
        task.validate(run, meta, review)
        event['public_by'] = '2026-10-27T08:01:00+08:00'
        with self.assertRaisesRegex(ValueError, '公开上界'):
            task.validate(run, meta, review)
        event.update(verification='未核实线索')
        review['companies']['test'].update(status='partial', gaps=['需核公开上界'])
        task.validate(run, meta, review)

    def test_lost_or_mismatched_receipt_must_not_authorize_new_notification(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        receipt = run / 'workpapers/notification.json'
        state = read(self.base / 'state.json')
        state['runs'][run.name]['notification_status'] = 'submitted'
        write(self.base / 'state.json', state)
        with patch.object(sys, 'stdin') as stdin, patch.object(task.IMessageTransport, 'send') as sender:
            for record in (None, {}, {'status': 'blocked_missing_recipient'},
                           {'status': 'submitted', 'run_id': 'another'}):
                if record is not None:
                    write(receipt, record)
                with self.assertRaisesRegex(ValueError, '对账'):
                    task.notify(run, config)
            stdin.readline.assert_not_called()
            sender.assert_not_called()
            self.assertEqual(state, read(self.base / 'state.json'))

    def test_earlier_cutoff_cannot_replace_a_gap_or_successful_coverage(self):
        for hour, partial in ((9, True), (10, False)):
            first = self.init(f'2026-10-27T{hour:02}:00:00+08:00')
            self.reviewed(first, partial=partial)
            task.finalize(first)
            before = read(self.base / 'state.json')
            with self.assertRaisesRegex(ValueError, '回退'):
                self.init()
            self.assertEqual(read(self.base / 'state.json'), before)
            self.assertFalse((self.base / 'runs/20261027T080000000000+0800').exists())

    def test_failed_first_run_retains_old_gap(self):
        write(self.base / 'state.json', {'research': {'companies': {'test': {'last_successful_coverage_end': None,
              'pending_gaps': [{'window_start': '2026-10-24T20:00:00+08:00'}]}}}})
        run = self.init()
        self.assertEqual(read(run / 'run.json')['windows']['test']['start'], '2026-10-24T20:00:00+08:00')
        with self.assertRaises(ValueError):
            self.init('2026-10-27T20:00:00+08:00')

    def interrupted_init(self):
        def failing_write(path, value):
            if path == self.base / 'state.json':
                raise OSError('synthetic state projection interruption')
            return write(path, value)
        with patch.object(task, 'write', failing_write), self.assertRaises(OSError):
            self.init()
        return next(p for p in (self.base/'runs').iterdir() if not p.name.startswith('.'))

    def test_unprojected_run_prevents_new_cutoff_even_with_previous_state(self):
        first = self.init()
        self.reviewed(first)
        task.finalize(first)
        second = '2026-10-27T09:00:00+08:00'
        def fail_projection(path, value):
            if path == self.base / 'state.json':
                raise OSError('interrupted')
            write(path, value)
        with patch.object(task, 'write', fail_projection), self.assertRaises(OSError):
            self.init(second)
        with self.assertRaisesRegex(ValueError, '总状态'):
            self.init('2026-10-27T09:05:00+08:00')
        self.assertTrue(self.init(second).is_dir())
        write(self.base / 'state.json', {})
        with self.assertRaisesRegex(ValueError, '总状态'):
            self.init('2026-10-27T09:05:00+08:00')

    def test_interrupted_init_retries_state_only_and_can_finalize(self):
        run = self.interrupted_init()
        self.reviewed(run)
        before = {p.relative_to(run):p.read_bytes() for p in run.rglob('*') if p.is_file()}
        self.assertEqual(self.init(), run)
        self.assertEqual({p.relative_to(run):p.read_bytes() for p in run.rglob('*') if p.is_file()}, before)
        self.assertEqual(read(self.base/'state.json')['active_run_id'], run.name)
        with self.assertRaisesRegex(ValueError, '未完成运行'):
            self.init()
        task.finalize(run)
        self.assertEqual(read(run/'run.json')['status'], 'finalized')

    def test_early_initialization_failure_does_not_publish_partial_run(self):
        def failing_write(path, value):
            if path.name == 'review.json':
                raise OSError('synthetic early interruption')
            return write(path, value)
        with patch.object(task, 'write', failing_write), self.assertRaises(OSError):
            self.init()
        self.assertEqual(list((self.base/'runs').iterdir()), [])
        self.assertFalse((self.base/'state.json').exists())
        self.assertTrue(self.init().is_dir())

    def test_interrupted_init_rejects_changed_inputs_state_and_newer_run(self):
        run = self.interrupted_init()
        before = {p.relative_to(run):p.read_bytes() for p in run.rglob('*') if p.is_file()}
        changes = ((self.watchlist, {'companies':[]}), (self.sources, {}),
                   (self.media_sources, {'version':1, 'sources':[{'invalid':True}]}),
                   (self.base/'state.json', {'research': {'companies':{}}}),
                   (self.base/'state.json', {'active_run_id':'newer-run'}))
        for path, value in changes:
            prior = path.read_bytes() if path.exists() else None
            write(path, value)
            with self.subTest(path=path, value=value), self.assertRaises(ValueError):
                self.init()
            if prior is None:
                path.unlink()
            else:
                path.write_bytes(prior)
        with patch.object(task, 'fingerprint', return_value={'changed':'asset'}), self.assertRaises(ValueError):
            self.init()
        with self.assertRaises(ValueError):
            fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:00:00+08:00',
                            [], 'Asia/Shanghai', media_sources=self.media_sources, manual_request_ids=['other'])
        media = run/'workpapers/media_sources.json'
        original = media.read_bytes()
        media.write_bytes(original + b'\n')
        with self.assertRaisesRegex(ValueError, '快照'):
            self.init()
        media.write_bytes(original)
        self.assertEqual({p.relative_to(run):p.read_bytes() for p in run.rglob('*') if p.is_file()}, before)
        self.assertFalse((self.base/'state.json').exists())

    def test_incomplete_or_staged_initialization_cannot_be_adopted(self):
        run = self.interrupted_init()
        (run/'workpapers/review.json').unlink()
        with self.assertRaisesRegex(ValueError, '初始化目录'):
            self.init()
        staging = run.with_name('.init-crash')
        run.rename(staging)
        with self.assertRaisesRegex(ValueError, '暂存目录'):
            task.context(staging)
        self.assertTrue(self.init().is_dir())
        self.assertTrue(staging.is_dir())

    def test_initial_window_is_24_elapsed_hours_across_dst(self):
        for cutoff, expected_start in [('2026-03-08T08:00:00-04:00', '2026-03-07T07:00:00-05:00'),
                                       ('2026-11-01T08:00:00-05:00', '2026-10-31T09:00:00-04:00')]:
            with self.subTest(cutoff=cutoff):
                run = fixture_init(self.base / cutoff[:10], self.watchlist, self.sources, cutoff, [cutoff],
                                      'America/New_York', media_sources=self.media_sources)
                self.assertEqual(read(run / 'run.json')['windows']['test'], {'start': expected_start, 'end': cutoff})

    def register(self, name, *identifiers):
        write(self.root / 'companies' / (name + '.json'), {
            'schema_version': '0.1.0', 'company': dict(name=name, identifiers=list(identifiers)),
            'operations': {'private': 'not in snapshot'}})

    def registered_init(self, date='2026-10-27T08:00:00+08:00'):
        return task.initialize(self.base, self.watchlist, self.sources, date, [date], 'Asia/Shanghai',
                               media_sources=self.media_sources, company_dir=self.root / 'companies')

    def test_targeted_scope_never_reads_or_returns_other_companies(self):
        self.register('甲', 'SSE 600099')
        directory = self.root / 'companies'
        (directory / '乙.json').write_text('out of scope')
        write(self.watchlist, {'disabled': ['甲', '乙'], 'companies': []})
        result = select(directory, self.watchlist, names=['甲'])
        self.assertEqual(result['disabled'], ['甲'])
        self.assertEqual(result['unmatched'], [])
        self.assertEqual([r['name'] for r in result['companies']], ['甲'])
        self.assertFalse(result['companies'][0]['enabled'])
        for names in ([], '甲', ['未知']):
            with self.assertRaises(ValueError):
                select(directory, self.watchlist, names=names)

    def test_registry_selects_both_tasks_and_preserves_ids(self):
        self.register('甲', 'SSE 600099 / HKEX 00999')
        self.register('乙', '未上市')
        self.register('丙', 'NYSE EX')
        write(self.base/'state.json', {'research': {'companies': {'hk_00999': {
            'seen_event_ids': ['old'], 'last_successful_coverage_end': '2026-10-26T22:00:00+08:00'}}}})
        write(self.watchlist, {'disabled': ['丙', '未登记'], 'companies': read(self.watchlist)['companies']})
        scope = select(self.root / 'companies', self.watchlist)
        self.assertEqual(scope['unmatched'], ['未登记'])
        run = self.registered_init()
        snap = read(run / 'originals/watchlist.json')
        self.assertNotIn('private', json.dumps(snap))
        rows = {c['name']: c for c in snap['companies']}
        self.assertEqual({c['name'] for c in scope['companies'] if c['enabled']}, {'甲', '乙'})
        self.assertEqual(set(rows), {'甲', '乙', '丙'})
        self.assertEqual(len(rows['甲']['securities']), 2)
        self.assertEqual(rows['甲']['company_id'], 'hk_00999')
        windows = read(run / 'run.json')['windows']
        self.assertEqual(set(windows), {'hk_00999', rows['乙']['company_id']})
        self.assertEqual(windows['hk_00999']['start'], '2026-10-26T20:00:00+08:00')
        self.assertEqual(read(run / 'workpapers/sources.json')[rows['乙']['company_id']]['official_urls'], [])
        self.register('甲', '新别名')
        self.register('丁')
        write(self.watchlist, {'disabled': ['乙']})
        self.reviewed(run)
        task.finalize(run)
        self.assertEqual(read(run / 'originals/watchlist.json'), snap)
        self.assertEqual(read(self.base/'state.json')['research']['companies']['hk_00999']['seen_event_ids'], ['old'])
        next_run = self.registered_init('2026-10-27T20:00:00+08:00')
        rows = {c['name']: c for c in read(next_run / 'originals/watchlist.json')['companies']}
        self.assertEqual({name for name, c in rows.items() if c['enabled']}, {'甲', '丙', '丁'})
        self.assertEqual(rows['甲']['company_id'], 'hk_00999')

    def test_old_ids_keep_their_own_windows_across_different_last_runs(self):
        state = {'runs': {}, 'research': {'companies': {}}}
        start = '2026-10-24T08:00:00+08:00'
        for day, cid, name in ((25, 'old_a', '甲'), (26, 'old_b', '乙')):
            ticker = 'ABCA' if day == 25 else 'ABCB'
            self.register(name, 'NYSE ' + ticker)
            prior = f'202610{day}T080000000000+0800'
            run = self.base / 'runs' / prior
            path = run / 'originals/watchlist.json'
            write(path, {'companies': [dict(company_id=cid, display_name='旧' + name, enabled=True,
                                            securities=[dict(market='US', ticker=ticker)])]})
            write(run/'run.json', dict(run_id=prior, watchlist_sha256=sha(path)))
            state['runs'][prior] = dict(scheduled_triggers=[])
            state['research']['companies'][cid] = dict(last_run_id=prior, pending_gaps=[dict(window_start=start)])
        write(self.base/'state.json', state)
        write(self.sources, {'us_abca': dict(search_en='ABCA', search_zh='甲', official_urls=[])})
        windows = read(self.registered_init()/'run.json')['windows']
        self.assertEqual({k: v['start'] for k, v in windows.items()}, {'old_a': start, 'old_b': start})

    def test_direct_ticker_match_cannot_bypass_snapshot_identity(self):
        prior = '20261026T080000000000+0800'
        run = self.base / 'runs' / prior
        path = run / 'originals/watchlist.json'
        self.register('甲', 'NYSE ABCA')
        self.register('乙', 'NYSE ABCB')
        rows = [dict(company_id='us_' + ticker.lower(), display_name=name, enabled=True,
                     securities=[dict(market='US', ticker=ticker)]) for name, ticker in [('甲','ABCB'), ('乙','ABCA')]]
        write(path, {'companies': rows})
        write(run/'run.json', dict(run_id=prior, watchlist_sha256=sha(path)))
        history = {row['company_id']: dict(last_run_id=prior) for row in rows}
        write(self.base/'state.json', dict(runs={prior: {'scheduled_triggers': []}}, research=dict(companies=history)))
        with self.assertRaisesRegex(ValueError, '旧证券与登记主体冲突'):
            self.registered_init()

    def test_old_display_alias_uses_verified_input_only(self):
        self.register('甲', '境外发行人、示例集团')
        prior = '20261026T080000000000+0800'
        old = self.base / 'runs' / prior
        path = old / 'originals/watchlist.json'
        write(path, {'companies': [dict(company_id='old_id', display_name='示例集团')]})
        write(old/'run.json', dict(run_id=prior, watchlist_sha256=sha(path)))
        write(self.base/'state.json', dict(runs={prior: {'scheduled_triggers': []}},
              research=dict(companies={'old_id': dict(last_run_id=prior)})))
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        with self.assertRaisesRegex(ValueError, '快照校验失败'):
            self.registered_init()
        path.write_bytes(original)
        run = self.registered_init()
        self.assertEqual(set(read(run/'run.json')['windows']), {'old_id'})

    def test_registry_and_news_ids_must_not_conflict(self):
        self.register('甲', 'NYSE TEST')
        self.register('乙', 'NYSE TEST')
        write(self.sources, {'us_test': {}})
        with self.assertRaisesRegex(ValueError, '冲突'):
            self.registered_init()
        self.assertFalse((self.base/'runs').exists())

    def test_missing_optional_config_and_legacy_disable(self):
        self.register('甲', 'NASDAQ TEST')
        self.watchlist.unlink()
        self.assertTrue(select(self.root / 'companies', self.watchlist)['companies'][0]['enabled'])
        write(self.watchlist, {'companies': [dict(company_id='test', display_name='旧别名', enabled=False,
                                                  securities=[dict(market='US', ticker='TEST')])]})
        self.assertFalse(select(self.root / 'companies', self.watchlist)['companies'][0]['enabled'])
        self.assertEqual(read(self.registered_init() / 'run.json')['windows'], {})

    def test_invalid_registry_or_settings_never_fall_back(self):
        with self.assertRaisesRegex(ValueError, '未找到公司登记'):
            self.registered_init()
        self.register('甲')
        for bad in ('{"disabled":["甲","甲"]}', '{"disabled":[],"disabled":[]}', '{"disabled":[" "]}', '{'):
            self.watchlist.write_text(bad)
            with self.assertRaises(ValueError):
                self.registered_init()
        write(self.watchlist, {'disabled': []})
        (self.root/'companies/甲.json').rename(self.root/'companies/乙.json')
        with self.assertRaisesRegex(ValueError, '登记名'):
            self.registered_init()
        self.assertFalse((self.base / 'runs').exists())

    def test_external_edit_during_init_cannot_split_snapshot_and_scope(self):
        self.register('甲')
        self.register('乙')
        write(self.watchlist, {'disabled': ['甲']})
        original_read = Path.read_bytes
        calls = []

        def external_edit(path):
            data = original_read(path)
            if path == self.watchlist:
                calls.append(path)
                write(path, {'disabled': ['乙']})
            return data

        with patch.object(Path, 'read_bytes', external_edit):
            run = self.registered_init()
        meta = read(run / 'run.json')
        self.assertEqual(len(calls), 1)
        self.assertEqual(read(run / 'originals/watchlist.json')['disabled'], ['甲'])
        self.assertEqual(sha(run / 'originals/watchlist.json'), meta['watchlist_sha256'])
        self.assertEqual(read(self.watchlist)['disabled'], ['乙'])

    def test_missing_news_state_is_not_a_fresh_run(self):
        run = self.init()
        meta = run/'run.json'
        original = meta.read_bytes()
        meta.unlink()
        with self.assertRaises(ValueError):
            self.init('2026-10-27T09:00:00+08:00')
        meta.write_bytes(original)
        self.reviewed(run)
        task.finalize(run)
        (self.base/'state.json').unlink()
        with self.assertRaises(ValueError):
            self.init('2026-10-27T09:00:00+08:00')

    def test_missing_or_replaced_dedup_history_cannot_close_the_window(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        state = read(self.base/'state.json')
        write(self.base/'state.json', {k:v for k,v in state.items() if k != 'research'})
        with self.assertRaisesRegex(ValueError, '防重记录'):
            self.init('2026-10-27T09:00:00+08:00')
        write(self.base/'state.json', state)
        later = self.init('2026-10-27T09:00:00+08:00')
        self.reviewed(later)
        before = later/'workpapers/state_before.json'
        before.unlink()
        with self.assertRaises(ValueError):
            task.finalize(later)
        write(before, {})
        with self.assertRaises(ValueError):
            task.finalize(later)

    def test_interrupted_finalize_can_only_resume_the_same_audit(self):
        run = self.init()
        revision = self.reviewed(run)
        for failure in (self.base/'state.json', run/'run.json'):
            def interrupt(path, value):
                if path == failure:
                    raise OSError('interrupted')
                write(path, value)

            with patch.object(task, 'write', side_effect=interrupt), self.assertRaises(OSError):
                task.finalize(run)
            with self.assertRaises(ValueError):
                task.cancel(run, self.cancellation(run))
            qa = run/'workpapers/final_qa.json'
            original_qa = read(qa)
            qa.unlink()
            with self.assertRaisesRegex(ValueError, '缺少原审核'):
                task.finalize(run)
            write(qa, original_qa)
            self.reviewed(run, partial=True)
            with self.assertRaises(ValueError):
                task.finalize(run)
            write(run/'workpapers/review.json', revision)
        before = sha(self.base/'state.json')
        task.finalize(run)
        self.assertEqual(sha(self.base/'state.json'), before)
        self.assertEqual(read(run/'run.json')['status'], 'finalized')

    def test_finalized_summary_cannot_change_company_from_mutated_watchlist(self):
        from digest import regenerate
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        path = run/'originals/watchlist.json'
        changed = read(path)
        changed['companies'][0]['display_name'] = '另一家虚构公司'
        write(path, changed)
        with self.assertRaises(ValueError):
            regenerate(run)

    def test_no_rss_missing_channel_or_missing_official_evidence_cannot_advance(self):
        run = self.init()
        self.reviewed(run, collect=False)
        with self.assertRaisesRegex(ValueError, '索引核查'):
            task.finalize(run)
        review = self.reviewed(run)
        path = run / 'workpapers/media_discovery_coverage.json'
        evidence = read(path)
        write(path, dict(evidence, coverage=evidence['coverage'][:1]))
        with self.assertRaisesRegex(ValueError, '来源覆盖'):
            task.finalize(run)
        write(path, evidence)
        del review['companies']['test']['official_evidence']
        write(run / 'workpapers/review.json', review)
        with self.assertRaisesRegex(ValueError, '官方入口'):
            task.finalize(run)
        self.assertNotIn('research', read(self.base / 'state.json'))

    def test_recollection_cannot_reuse_earlier_approval_or_missing_files(self):
        from types import SimpleNamespace
        run = self.init()
        review = self.reviewed(run)
        original = run / read(run / 'workpapers/rss_access.json')[0]['path']
        raw = original.read_bytes()
        original.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '成功查询'):
            task.finalize(run)
        original.write_bytes(raw)
        evidence = review['companies']['test']['official_evidence']
        evidence['path'] = './workpapers/audit.md'
        write(run / 'workpapers/review.json', review)
        with self.assertRaisesRegex(ValueError, '官方入口'):
            task.finalize(run)
        evidence['path'] = 'workpapers/audit.md'
        write(run / 'workpapers/review.json', review)
        seeds = read(self.sources)
        seeds['test']['search_en'] = 'changed'
        write(run / 'workpapers/sources.json', seeds)
        response = SimpleNamespace(content=raw, url='https://example.org', status_code=200, raise_for_status=lambda: None)
        with patch('requests.get', return_value=response):
            rss(run)
        with self.assertRaisesRegex(ValueError, '采集版本'):
            task.finalize(run)
        self.assertNotIn('research', read(self.base / 'state.json'))

    def test_official_capture_must_still_match_the_recorded_files(self):
        from retention import release_cache
        from review import assemble
        url = 'https://example.org/ir'
        sources = read(self.sources)
        sources['test']['official_urls'] = [url]
        write(self.sources, sources)
        run = self.init()
        review = self.reviewed(run)
        del review['companies']['test']['official_evidence']
        write(run / 'workpapers/review.json', review)
        body = snapshot(run, 'test', '.txt', b'official text')
        attempt = dict(snapshot(run, 'test', '.html', b'official'), success=True, url=url, text=body)
        write(run / 'workpapers/official_access.json',
              [dict(company_id='test', key='official-0', url=url, complete=True, success=True, attempts=[attempt])])
        review['approved'] = False
        write(run / 'workpapers/review.json', review)
        judgments = run / 'workpapers/judgments.json'
        write(judgments, review)
        assembled = read(assemble(run, judgments))
        self.assertFalse(assembled['approved'])
        assembled.update(approved=True, reviewed_at=review['reviewed_at'])
        write(run / 'workpapers/review.json', assembled)
        (run / body['path']).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '官方入口'):
            task.finalize(run)
        (run / body['path']).write_bytes(b'official text')
        task.finalize(run)
        release_cache(run, assembled, self.root / 'cache')
        self.assertTrue((run / body['path']).exists())
        self.assertTrue((run / attempt['path']).exists())

    def test_interrupted_rss_cannot_claim_full_coverage(self):
        run = self.init()
        def interrupt(path, value):
            if path.name == 'media_discovery_coverage.json':
                raise OSError('interrupted')
            write(path, value)
        with patch('requests.get', side_effect=RuntimeError('offline')), patch('collect.write', side_effect=interrupt):
            with self.assertRaises(OSError):
                rss(run)
        self.reviewed(run)
        with self.assertRaises(ValueError):
            task.finalize(run)
        self.reviewed(run, partial=True)
        task.finalize(run)
        self.assertEqual(read(run/'run.json')['result']['partial'], 1)

    def test_finalization_is_idempotent_and_no_code_in_run(self):
        run = self.init()
        review = self.reviewed(run)
        review['events'] = [self.event(run)]
        write(run / 'workpapers/review.json', review)
        task.finalize(run)
        before = sha(self.base / 'state.json')
        task.finalize(run)
        self.assertEqual(sha(self.base / 'state.json'), before)
        self.assertFalse(list(run.rglob('*.py')))
        output = Path(read(run / 'run.json')['output_dir'])
        self.assertIn('**可能影响：**', (output / '自选股新闻汇总.md').read_text())
        self.assertEqual({p.name for p in output.iterdir()}, {'自选股新闻汇总.md'})
        self.assertFalse((output / 'originals').exists())
        self.assertFalse((output / 'workpapers').exists())
        self.assertFalse((output / 'state.json').exists())

    def test_partial_does_not_advance_success(self):
        run = self.init()
        self.reviewed(run, partial=True)
        task.finalize(run)
        company = read(self.base / 'state.json')['research']['companies']['test']
        self.assertIsNone(company.get('last_successful_coverage_end'))
        self.assertEqual(company['pending_gaps'][0]['window_start'], read(run / 'run.json')['windows']['test']['start'])

    def test_finalization_rechecks_unresolved_media_gaps(self):
        run = self.init()
        self.reviewed(run)
        write(run / 'workpapers/media_discovery_coverage.json',
              {'coverage': [{'company_id': 'test', 'status': 'incomplete'}]})
        with self.assertRaisesRegex(ValueError, '索引缺口'):
            task.finalize(run)
        self.assertNotIn('research', read(self.base / 'state.json'))
        self.assertEqual(read(run / 'run.json')['status'], 'researching')
        self.reviewed(run, partial=True)
        task.finalize(run)
        company = read(self.base / 'state.json')['research']['companies']['test']
        self.assertEqual(company['last_status'], 'partial')
        self.assertIsNone(company.get('last_successful_coverage_end'))
        self.assertTrue(company['pending_gaps'])

    def test_duplicate_trigger_and_prior_event_rejected(self):
        run = self.init()
        review = self.reviewed(run)
        review['events'] = [self.event(run)]
        write(run / 'workpapers/review.json', review)
        task.finalize(run)
        with self.assertRaises(ValueError):
            self.init()
        next_run = self.init('2026-10-27T20:00:00+08:00')
        review = self.reviewed(next_run)
        review['events'] = [self.event(next_run)]
        with self.assertRaisesRegex(ValueError, '重复事件'):
            task.validate(next_run, read(next_run / 'run.json'), review)

    def test_manual_requests_have_independent_identity_and_persist_through_finalize(self):
        run = fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:15:00+08:00',
                              [], 'Asia/Shanghai', media_sources=self.media_sources,
                              manual_request_ids=['manual-1'])
        meta = read(run / 'run.json')
        self.assertEqual(meta['scheduled_triggers'], [])
        self.assertEqual(meta['manual_request_ids'], ['manual-1'])
        self.assertEqual(meta['windows']['test']['end'], meta['cutoff'])
        self.reviewed(run)
        task.finalize(run)
        state = read(self.base / 'state.json')
        self.assertEqual(state['runs'][meta['run_id']]['manual_request_ids'], ['manual-1'])
        before = set((self.base / 'runs').iterdir())
        with self.assertRaisesRegex(ValueError, '手动请求'):
            fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:30:00+08:00',
                            [], 'Asia/Shanghai', media_sources=self.media_sources,
                            manual_request_ids=['manual-1'])
        self.assertEqual(set((self.base / 'runs').iterdir()), before)
        # A result written without the optional field still points to its saved run metadata.
        state['runs'][meta['run_id']].pop('manual_request_ids')
        write(self.base / 'state.json', state)
        with self.assertRaisesRegex(ValueError, '手动请求'):
            fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:30:00+08:00',
                            [], 'Asia/Shanghai', media_sources=self.media_sources,
                            manual_request_ids=['manual-1'])
        next_run = fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:30:00+08:00',
                                  [], 'Asia/Shanghai', media_sources=self.media_sources,
                                  manual_request_ids=['manual-2'])
        self.assertEqual(read(next_run / 'run.json')['windows']['test']['start'], '2026-10-27T06:15:00+08:00')

    def test_mixed_manual_and_cron_keep_both_dedup_keys(self):
        at = '2026-10-27T08:00:00+08:00'
        run = fixture_init(self.base, self.watchlist, self.sources, at, [at], 'Asia/Shanghai',
                              media_sources=self.media_sources, manual_request_ids=['manual'])
        self.reviewed(run)
        task.finalize(run)
        meta = read(run / 'run.json')
        self.assertEqual(meta['scheduled_triggers'], [at])
        self.assertEqual(meta['result']['manual_request_ids'], ['manual'])
        with self.assertRaisesRegex(ValueError, '触发已有'):
            fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T09:00:00+08:00',
                            [at], 'Asia/Shanghai', media_sources=self.media_sources,
                            manual_request_ids=['new'])

    def test_invalid_manual_requests_fail_before_creating_a_run(self):
        for identities in [None, [], 'manual', [''], ['manual', 'manual'], [' manual']]:
            with self.subTest(identities=identities), self.assertRaises(ValueError):
                fixture_init(self.base, self.watchlist, self.sources, '2026-10-27T08:00:00+08:00',
                                [], 'Asia/Shanghai', media_sources=self.media_sources,
                                manual_request_ids=identities)
        self.assertFalse((self.base / 'runs').exists())

    def test_cli_init_passes_manual_ids_without_a_scheduled_trigger(self):
        run = self.init()
        with patch.object(task, 'initialize', return_value=run) as init, \
                patch.object(sys, 'argv', ['run.py', 'init', '--base', str(self.base),
                    '--cutoff', '2026-10-27T08:15:00+08:00', '--manual-request-id', 'manual']), \
                contextlib.redirect_stdout(io.StringIO()):
            task.main()
        self.assertEqual(init.call_args.args[4], [])
        self.assertEqual(init.call_args.kwargs['manual_request_ids'], ['manual'])

    def test_unverified_event_is_deduplicated_without_becoming_verified(self):
        run = self.init()
        review = self.reviewed(run, partial=True)
        event = self.event(run)
        event.update(verification='未核实线索', published_at=None, date_precision='unknown')
        review['events'] = [event]
        write(run / 'workpapers/review.json', review)
        task.finalize(run)
        old = read(self.base / 'state.json')['research']['companies']['test']
        self.assertEqual(old['seen_event_ids'], [])
        self.assertEqual(old['seen_unverified_event_ids'], ['EVENT-fixture'])
        self.assertIsNone(old.get('last_successful_coverage_end'))
        next_run = self.init('2026-10-27T20:00:00+08:00')
        review = self.reviewed(next_run, partial=True)
        review['events'] = [event]
        with self.assertRaisesRegex(ValueError, '重复事件'):
            task.validate(next_run, read(next_run / 'run.json'), review)

    def test_reject_unreviewed_and_bad_dates_and_quotes(self):
        run = self.init()
        with self.assertRaises(ValueError):
            task.finalize(run)
        review = self.reviewed(run)
        event = self.event(run)
        for change in ({'published_at': '2026-10-25T07:00:00+08:00'}, {'published_at': None},
                       {'published_at': '2026-10-28T07:00:00+08:00'}):
            review['events'] = [{**event, **change}]
            with self.assertRaises(ValueError):
                task.validate(run, read(run / 'run.json'), review)
        review['events'] = [event]
        event['sources'][0]['quote_raw'] = 'Not in source'
        with self.assertRaises(ValueError):
            task.validate(run, read(run / 'run.json'), review)

    def test_originals_not_overwritten_and_escape_rejected(self):
        run = self.init()
        a = snapshot(run, 'test', '.txt', b'old')
        b = snapshot(run, 'test', '.txt', b'new')
        self.assertNotEqual(a['path'], b['path'])
        self.assertEqual((run / a['path']).read_text(), 'old')
        with self.assertRaises(ValueError):
            snapshot(run, '../outside', '.txt', b'bad')

    def test_long_search_window_is_not_when_one_day(self):
        q = query_text({'search_en': 'Company'}, 'en', '2026-10-20T08:00:00+08:00', '2026-10-27T08:00:00+08:00')
        self.assertIn('after:2026-10-19', q)
        self.assertNotIn('when:1d', q)

    def test_rss_bad_date_kept_for_review_and_resume_avoids_network(self):
        from types import SimpleNamespace
        run = self.init()
        xml = b'''<rss><channel>
          <item><title>Current</title><link>https://example.org/current</link><pubDate>Tue, 27 Oct 2026 00:00:00 GMT</pubDate></item>
          <item><title>Unknown</title><link>https://example.org/unknown</link><pubDate>bad date</pubDate></item>
          <item><title>Old</title><link>https://example.org/old</link><pubDate>Sun, 25 Oct 2026 00:00:00 GMT</pubDate></item>
        </channel></rss>'''
        response = SimpleNamespace(content=xml, status_code=200, url='https://example.org/rss', raise_for_status=lambda: None)
        with patch('requests.get', return_value=response) as request:
            rss(run)
            self.assertEqual(request.call_count, 2)
            rss(run)
            self.assertEqual(request.call_count, 2)
        leads = read(run / 'workpapers/leads.json')
        self.assertEqual({x['title_raw'] for x in leads}, {'Current', 'Unknown', 'Old'})
        self.assertTrue(all(x['date_requires_review'] and not x['publication_time_verified'] for x in leads))
        self.assertTrue(next(x for x in leads if x['title_raw'] == 'Unknown')['date_requires_review'])
        raw = [json.loads(line) for line in (run / 'raw_news.jsonl').read_text().splitlines()]
        self.assertNotIn('published_at_parsed', raw[0])

    def test_capped_rss_is_split_and_supplement_survives_resume(self):
        from types import SimpleNamespace
        run = self.init()
        item = '<item><title>Broad</title><link>https://example.org/broad</link><pubDate>Tue, 27 Oct 2026 00:00:00 GMT</pubDate></item>'
        capped = ('<rss><channel>' + item * 100 + '</channel></rss>').encode()
        extra = b'<rss><channel><item><title>Extra</title><link>https://example.org/extra</link><pubDate>Tue, 27 Oct 2026 00:00:00 GMT</pubDate></item></channel></rss>'
        def get(url, **kwargs):
            from urllib.parse import parse_qs, urlparse
            query = parse_qs(urlparse(url).query)['q'][0]
            body = capped if 'after:2026-10-25 before:2026-10-28' in query else extra
            return SimpleNamespace(content=body, status_code=200, url=url, raise_for_status=lambda: None)
        with patch('requests.get', side_effect=get) as request:
            rss(run)
            count = request.call_count
            self.assertGreater(count, 2)
            rss(run)
            self.assertEqual(request.call_count, count)
        access = read(run / 'workpapers/rss_access.json')
        self.assertEqual(len(access), count)
        self.assertEqual({x['title_raw'] for x in read(run / 'workpapers/leads.json')}, {'Broad', 'Extra'})
        self.assertTrue(any(x['possibly_truncated'] for x in access))

    def test_extraction_preserves_competing_dates_without_approval(self):
        run = self.init()
        html = snapshot(run, 'test', '.html', b'<html><meta property="article:published_time" content="fixture-date"><script type="application/ld+json">{"datePublished":"another-date"}</script></html>')
        text = snapshot(run, 'test', '.txt', b'Fixture text')
        write(run / 'workpapers/articles_access.json', [{'company_id': 'test', 'key': 'one', 'attempts': [{**html, 'text': text}]}])
        extract(run)
        row = read(run / 'workpapers/article_candidates.json')[0]
        self.assertFalse(row['reviewed'])
        self.assertEqual(row['date_candidates_raw'][0]['value_raw'], 'fixture-date')
        self.assertIn('another-date', row['structured_raw'][0])

    def test_browser_launch_failure_falls_back_and_records_both(self):
        run = self.init()
        class BrowserContext:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            @property
            def chromium(self):
                return self
            async def launch(self, **kwargs):
                raise RuntimeError('fixture launch failure')
        with patch('playwright.async_api.async_playwright', return_value=BrowserContext()):
            asyncio.run(pages(run, [dict(company_id='test', key='one', url='https://example.org')], 'test'))
        attempts = read(run / 'workpapers/test_access.json')[0]['attempts']
        self.assertEqual([a['mode'] for a in attempts], ['headless', 'normal'])
        self.assertFalse(any(a['success'] for a in attempts))

    def test_finalize_repairs_only_the_missing_run_index_once(self):
        run = self.init()
        self.reviewed(run, partial=True)
        index = self.base/'运行记录.md'
        index.mkdir()
        # Windows reports opening a directory as PermissionError, not IsADirectoryError.
        with self.assertRaises((IsADirectoryError, PermissionError)):
            task.finalize(run)
        index.rmdir()
        before = (self.base/'state.json').read_bytes()
        with patch.object(task, 'validate', side_effect=AssertionError('already reviewed')):
            task.finalize(run)
            task.finalize(run)
        self.assertEqual(index.read_text().count('- ' + run.name), 1)
        self.assertIn('1 家有缺口', index.read_text())
        self.assertEqual(before, (self.base/'state.json').read_bytes())

    def test_notification_unknown_not_retried_and_input_not_persisted(self):
        import io
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        # Synthetic non-phone token, the transport is mocked. No actual messaging.
        with patch.object(sys, 'stdin', io.StringIO('SECRET_TEST_TOKEN\n')), \
             patch.object(task.IMessageTransport, 'send', return_value=TransportResult('unknown', 'timeout')) as sender:
            task.notify(run, config)
            task.notify(run, config, retry_not_sent=True)
            self.assertEqual(sender.call_count, 1)
        self.assertEqual(read(run / 'workpapers/notification.json')['status'], 'unknown')
        for path in self.base.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'SECRET_TEST_TOKEN', path.read_bytes())

    def test_non_macos_notification_records_not_sent_without_recipient_or_shell(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        with patch.object(task.sys, 'platform', 'linux'), \
             patch.object(task.sys, 'stdin') as stdin, \
             patch.object(task.IMessageTransport, 'send') as sender:
            stdin.readline.side_effect = AssertionError('must not read recipient')
            task.notify(run, config)
            task.notify(run, config, retry_not_sent=True)
        sender.assert_not_called()
        receipt = read(run / 'workpapers/notification.json')
        self.assertEqual((receipt['status'], receipt['reason']), ('not_sent', 'platform_unsupported'))
        self.assertEqual(read(self.base / 'state.json')['runs'][run.name]['notification_status'], 'not_sent')
        self.assertEqual(read(run / 'run.json')['status'], 'finalized')

    def test_notification_includes_first_three_reviewed_major_titles(self):
        run = self.init()
        review = self.reviewed(run, partial=True)
        event = self.event(run)
        review['events'] = [dict(event, event_id=f'event-{i}', title=f'合成事项{i}', major=i > 0,
                                 verification='未核实线索' if i == 2 else '媒体报道') for i in range(5)]
        review_path = run / 'workpapers/review.json'
        write(review_path, review)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        with patch.object(sys, 'stdin', io.StringIO('fixture\nfixture\n')), patch.object(task.IMessageTransport, 'send',
                  return_value=TransportResult('submitted', 'acknowledged', 0)) as sender:
            write(review_path, dict(review, events=[]))
            with self.assertRaisesRegex(ValueError, '审核底稿已改变'):
                task.notify(run, config)
            sender.assert_not_called()
            write(review_path, review)
            task.notify(run, config)
            lines = sender.call_args.args[-1].splitlines()
            self.assertEqual(lines[1:-1], ['• 合成事项1（媒体报道）', '• 合成事项2（未核实线索）', '• 合成事项3（媒体报道）'])
            self.assertEqual(lines[-1], read(run / 'run.json')['result']['summary_path'])
            task.notify(run, config, retry_not_sent=True)
            sender.assert_called_once()

    def test_confirmed_shell_start_failure_is_terminal_even_with_old_retry_flag(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        receipt = run / 'workpapers/notification.json'
        failure = TransportResult('not_sent', 'spawn_failed')
        with patch.object(task.IMessageTransport, 'send', return_value=failure) as sender:
            with patch.object(sys, 'stdin', io.StringIO('fixture\n')):
                task.notify(run, config)
            original = read(receipt)
            original_bytes = receipt.read_bytes()
            self.assertEqual(original['status'], 'not_sent')
            self.assertEqual(read(self.base / 'state.json')['runs'][run.name]['notification_status'], 'not_sent')
            with patch.object(sys, 'stdin', io.StringIO('')):
                task.notify(run, config)
                task.notify(run, config, retry_not_sent=True)
            self.assertEqual(read(receipt), original)
            with patch.object(sys, 'stdin', io.StringIO('fixture\nfixture\n')):
                task.notify(run, config, retry_not_sent=True)
                task.notify(run, config, retry_not_sent=True)
            self.assertEqual(sender.call_count, 1)
            self.assertEqual(receipt.read_bytes(), original_bytes)
            # Later configuration changes cannot rewrite a failed attempt as skipped.
            write(config, {'enabled': False})
            task.notify(run, config, retry_not_sent=True)
            self.assertEqual(receipt.read_bytes(), original_bytes)
            self.assertEqual(read(self.base / 'state.json')['runs'][run.name]['notification_status'], 'not_sent')

    def test_rss_outside_window_stays_in_packet_until_original_date_review(self):
        from types import SimpleNamespace
        from review import packet
        run = self.init()
        xml = b'''<rss><channel>
          <item><title>Earlier RSS time</title><link>https://example.org/earlier</link><pubDate>Sun, 25 Oct 2026 23:30:00 GMT</pubDate></item>
          <item><title>Later RSS time</title><link>https://example.org/later</link><pubDate>Tue, 27 Oct 2026 00:30:00 GMT</pubDate></item>
        </channel></rss>'''
        response = SimpleNamespace(content=xml, status_code=200, url='https://example.org/rss', raise_for_status=lambda: None)
        with patch('requests.get', return_value=response):
            rss(run)
        leads = read(run / 'workpapers/leads.json')
        self.assertEqual(len(leads), 2)
        self.assertEqual({lead['published_at_raw'] for lead in leads}, {
            'Sun, 25 Oct 2026 23:30:00 GMT', 'Tue, 27 Oct 2026 00:30:00 GMT'})
        self.assertTrue(all(lead['date_requires_review'] and not lead['publication_time_verified'] for lead in leads))
        self.assertTrue(all(len(lead['discoveries']) == 2 for lead in leads))
        self.assertEqual(read(packet(run))['companies'][0]['lead_count'], 2)
        review = self.reviewed(run)
        event = self.event(run)
        event['published_at'] = '2026-10-27T08:30:00+08:00'
        review['events'] = [event]
        with self.assertRaisesRegex(ValueError, '原页发布时间不在窗口'):
            task.validate(run, read(run / 'run.json'), review)

    def test_notification_missing_recipient_projects_then_original_run_can_send(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        rid = read(run / 'run.json')['run_id']
        with patch.object(sys, 'stdin', io.StringIO('')), patch.object(task.IMessageTransport, 'send') as sender:
            task.notify(run, config)
            sender.assert_not_called()
        self.assertEqual(read(self.base / 'state.json')['runs'][rid]['notification_status'], 'blocked_missing_recipient')
        with patch.object(sys, 'stdin', io.StringIO('SYNTHETIC_TOKEN\n')), patch.object(task.IMessageTransport, 'send',
                return_value=TransportResult('submitted', 'acknowledged', 0)) as sender:
            task.notify(run, config)
            task.notify(run, config)
            self.assertEqual(sender.call_count, 1)
        state = read(self.base / 'state.json')
        self.assertEqual(state['runs'][rid]['notification_status'], 'submitted')
        self.assertEqual(state['runs'][rid]['research_status'], 'completed')

    def test_notification_existing_receipts_reconcile_when_disabled_and_preserve_newer_run(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': False, 'persist_recipient': False, 'function_name': 'imessage'})
        rid = read(run / 'run.json')['run_id']
        state = read(self.base / 'state.json')
        state['active_run_id'] = 'newer-run'
        state['runs']['newer-run'] = {'notification_status': 'pending', 'research_status': 'completed_with_gaps'}
        for status in ('sending', 'submitted', 'unknown'):
            with self.subTest(status=status):
                write(self.base / 'state.json', state)
                write(run / 'workpapers/notification.json', {'status': status})
                receipt_hash = sha(run / 'workpapers/notification.json')
                with patch.object(sys, 'stdin') as stdin, patch.object(task.IMessageTransport, 'send') as sender:
                    stdin.readline.side_effect = AssertionError('reconciliation must not read recipient')
                    task.notify(run, config)
                    before = sha(self.base / 'state.json')
                    task.notify(run, config)
                    self.assertEqual(sha(self.base / 'state.json'), before)
                    sender.assert_not_called()
                expected = copy.deepcopy(state)
                expected['runs'][rid]['notification_status'] = status
                self.assertEqual(read(self.base / 'state.json'), expected)
                self.assertEqual(sha(run / 'workpapers/notification.json'), receipt_hash)

    def test_disabled_notification_records_terminal_receipt_without_recipient_or_send(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config, receipt = self.root / 'notify.json', run / 'workpapers/notification.json'
        for previous in (None, 'blocked_missing_recipient'):
            with self.subTest(previous=previous):
                if previous:
                    # Independent starting state, not a replacement of a prior terminal receipt.
                    state = read(self.base / 'state.json')
                    state['runs'][run.name]['notification_status'] = previous
                    write(self.base / 'state.json', state)
                    write(receipt, {'status': previous})
                write(config, {'enabled': False, 'persist_recipient': False, 'function_name': 'imessage'})
                with patch.object(sys, 'stdin') as stdin, patch.object(task.IMessageTransport, 'send') as sender:
                    stdin.readline.side_effect = AssertionError('disabled must not read recipient')
                    task.notify(run, config)
                    saved = read(receipt)
                    self.assertEqual(saved['status'], 'skipped_disabled')
                    self.assertEqual(saved['config']['sha256'], sha(config))
                    self.assertFalse(saved['delivery_confirmed'])
                    self.assertEqual(read(self.base / 'state.json')['runs'][run.name]['notification_status'], 'skipped_disabled')
                    # Re-enabling config cannot reopen this run's completed notification.
                    write(config, {'enabled': True})
                    task.notify(run, config)
                    self.assertEqual(read(receipt), saved)
                    sender.assert_not_called()

    def test_disabled_receipt_recovers_projection_without_changing_newer_run(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': False})
        writer, state_path = task.write, self.base / 'state.json'
        def fail_projection(path, value):
            if path == state_path:
                raise OSError('synthetic projection interruption')
            return writer(path, value)
        with patch.object(task, 'write', side_effect=fail_projection):
            with self.assertRaises(OSError):
                task.notify(run, config)
        receipt = read(run / 'workpapers/notification.json')
        state = read(state_path)
        state['active_run_id'] = 'newer-run'
        state.setdefault('runs', {})['newer-run'] = {'notification_status': 'pending'}
        write(state_path, state)
        with patch.object(task.IMessageTransport, 'send') as sender:
            task.notify(run, config)
            sender.assert_not_called()
        expected = copy.deepcopy(state)
        expected['runs'][run.name]['notification_status'] = 'skipped_disabled'
        self.assertEqual(read(state_path), expected)
        self.assertEqual(read(run / 'workpapers/notification.json'), receipt)

    def test_new_checkout_uses_unverified_names_without_personal_source_registry(self):
        self.sources.unlink()
        with patch.object(task, 'SOURCE_REGISTRY', self.sources):
            run = self.init()
        selected = read(run/'workpapers/sources.json')
        self.assertEqual(set(selected), {'test'})
        self.assertEqual(selected['test']['search_zh'], '测试')
        self.assertEqual(selected['test']['official_urls'], [])
        self.assertIn('待核实', selected['test']['identity_status'])
        self.assertFalse(self.sources.exists())

    def test_registry_fallback_only_for_missing_default_file(self):
        self.sources.unlink()
        with self.assertRaises(FileNotFoundError):
            self.init()
        with patch.object(task, 'SOURCE_REGISTRY', self.sources):
            for invalid in ('{', '[]'):
                self.sources.write_text(invalid)
                with self.assertRaises(ValueError):
                    self.init()
            self.sources.unlink()
            self.sources.symlink_to(self.root / 'missing')
            with self.assertRaises(FileNotFoundError):
                self.init()

    def test_enabled_notification_template_cannot_authorize_sending(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'news_notifications.json'
        sample = self.root / 'news_notifications.sample.json'
        sample.write_text('{"enabled":true,"persist_recipient":false,"function_name":"imessage"}')
        with patch.object(task, 'NOTIFICATION_CONFIG', config), patch.object(task, 'NOTIFICATION_SAMPLE', sample), \
                patch.object(sys, 'stdin') as stdin, patch.object(task.IMessageTransport, 'send') as sender:
            with self.assertRaisesRegex(ValueError, '样例不能启用'):
                task.notify(run, config)
            stdin.readline.assert_not_called()
            sender.assert_not_called()

    def test_unconfigured_news_never_reads_a_recipient_or_sends(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'news_notifications.json'
        template = task.ROOT / 'config/schedule/news_notifications.sample.json'
        with patch.object(task, 'NOTIFICATION_CONFIG', config), patch.object(sys, 'stdin') as stdin, \
                patch.object(task.IMessageTransport, 'send') as sender:
            task.notify(run, config)
            stdin.readline.assert_not_called()
            sender.assert_not_called()
        saved = read(run / 'workpapers/notification.json')
        self.assertEqual(saved['status'], 'skipped_disabled')
        self.assertEqual(saved['config']['sha256'], sha(template))
        self.assertEqual(saved['config']['path'], str(template.resolve()))
        self.assertFalse(config.exists())

    def test_morning_notification_is_skipped_and_receipt_prevents_reopening(self):
        cases = {
            'morning': (['2026-10-26T22:00:00+00:00'], []),
            'merged': (['2026-10-27T06:00:00+08:00', '2026-10-26T18:00:00+08:00'], ['manual']),
        }
        for name, (triggers, manual_ids) in cases.items():
            with self.subTest(name=name):
                base = self.base / name
                run = fixture_init(base, self.watchlist, self.sources, '2026-10-27T07:00:00+08:00',
                                      triggers, 'Asia/Shanghai', media_sources=self.media_sources,
                                      manual_request_ids=manual_ids, output_base=base/'output')
                self.reviewed(run)
                task.finalize(run)
                config = self.root / 'notify.json'
                write(config, {'enabled': True, 'skip_cron_time': '06:00'})
                receipt = run / 'workpapers/notification.json'
                with patch.object(sys, 'stdin') as stdin, patch.object(task.IMessageTransport, 'send') as sender:
                    stdin.readline.side_effect = AssertionError('morning must not read recipient')
                    task.notify(run, config)
                    saved = read(receipt)
                    self.assertEqual(saved['status'], 'skipped_schedule')
                    self.assertEqual(saved['trigger_at'], '2026-10-27T06:00:00+08:00')
                    self.assertEqual(saved['config']['sha256'], sha(config))
                    state_path = base / 'state.json'
                    state = read(state_path)
                    state['runs'][run.name]['notification_status'] = 'pending'
                    write(state_path, state)
                    write(config, {'enabled': True})
                    task.notify(run, config)
                    self.assertEqual(read(receipt), saved)
                    self.assertEqual(read(state_path)['runs'][run.name]['notification_status'], 'skipped_schedule')
                    sender.assert_not_called()

    def test_evening_and_manual_notifications_remain_eligible(self):
        cases = {'evening': (['2026-10-26T18:00:00+08:00'], []), 'manual': ([], ['manual'])}
        for name, (triggers, manual_ids) in cases.items():
            with self.subTest(name=name):
                base = self.base / name
                run = fixture_init(base, self.watchlist, self.sources, '2026-10-27T06:00:00+08:00',
                                      triggers, 'Asia/Shanghai', media_sources=self.media_sources,
                                      manual_request_ids=manual_ids, output_base=base/'output')
                self.reviewed(run)
                task.finalize(run)
                config = self.root / 'notify.json'
                write(config, {'enabled': True, 'skip_cron_time': '06:00',
                               'persist_recipient': False, 'function_name': 'imessage'})
                response = TransportResult('submitted', 'acknowledged', 0)
                with patch.object(sys, 'stdin', io.StringIO('SYNTHETIC_TOKEN\n')), patch.object(
                        task.IMessageTransport, 'send', return_value=response) as sender:
                    task.notify(run, config)
                    sender.assert_called_once()
                self.assertEqual(read(run / 'workpapers/notification.json')['status'], 'submitted')

    def test_missing_enabled_is_not_evidence_of_disabled_notification(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {})
        with patch.object(task.IMessageTransport, 'send') as sender:
            with self.assertRaisesRegex(ValueError, 'enabled'):
                task.notify(run, config)
            sender.assert_not_called()
        self.assertFalse((run / 'workpapers/notification.json').exists())

    def test_notification_after_projection_failure_reconciles_without_second_send(self):
        run = self.init()
        self.reviewed(run)
        task.finalize(run)
        config = self.root / 'notify.json'
        write(config, {'enabled': True, 'persist_recipient': False, 'function_name': 'imessage'})
        state_path = self.base / 'state.json'
        rid = read(run / 'run.json')['run_id']
        writer = task.write
        def fail_projection(path, value):
            if (path.resolve() == state_path.resolve()
                    and value['runs'][rid]['notification_status'] == 'submitted'):
                raise OSError('synthetic projection failure')
            return writer(path, value)
        with patch.object(task.IMessageTransport, 'send', return_value=TransportResult('submitted', 'acknowledged', 0)) as sender:
            with patch.object(sys, 'stdin', io.StringIO('SYNTHETIC_TOKEN\n')), \
                 patch.object(task, 'write', side_effect=fail_projection):
                with self.assertRaises(OSError):
                    task.notify(run, config)
            self.assertEqual(read(run / 'workpapers/notification.json')['status'], 'submitted')
            self.assertEqual(read(state_path)['runs'][rid]['notification_status'], 'sending')
            with patch.object(sys, 'stdin') as stdin:
                stdin.readline.side_effect = AssertionError('existing receipt must not read recipient')
                task.notify(run, config)
            self.assertEqual(sender.call_count, 1)
        self.assertEqual(read(state_path)['runs'][rid]['notification_status'], 'submitted')

    def cancellation(self, run):
        return {'run_id': run.name, 'cancelled_at': task.now(), 'user_instruction': '虚构授权：仅取消本轮',
                'completed_scope': '仅已保存虚构输入', 'cancelled_scope': '其余研究',
                'evidence': ['合成证据：身份相符，执行者已停止，副作用已核清'],
                'no_active_executor': True, 'side_effects_resolved': True}

    def test_cancel_releases_business_before_parent_and_next_authorized_round(self):
        from src.tasks.scheduler import ledger
        from datetime import timedelta
        run = self.init()
        meta = read(run / 'run.json')
        original = {p: sha(p) for p in (run / 'originals').rglob('*') if p.is_file()}
        path, at = 'config/schedule/tasks/fixture.md', task.now()
        state = ledger.migrate({'thread_id': 'fixture-parent', 'status': 'running', 'timezone': 'Asia/Shanghai',
                                'started_at': at, 'rules': [], 'startup_tasks': []}, 'fixture-parent')
        state = ledger.request_manual(state, path, 'cancel_me', at, scope="whole")
        state, manifest = ledger.reserve(state, path, at, '# synthetic task', '/root', 'fixture/runs',
            run_id='old_run', task_context={'news_run': {'run_id': run.name, 'run_path': str(run)}})
        state = ledger.bind(state, 'old_run', manifest['expected_child_agent_id'])
        cancellation = self.cancellation(run)
        task.cancel(run, cancellation)
        state = ledger.close_cancelled(state, 'old_run', manifest['expected_child_agent_id'],
            manifest['manifest_sha256'], cancellation['cancelled_at'], cancellation['user_instruction'],
            cancellation['evidence'], cancellation['completed_scope'], cancellation['cancelled_scope'],
            child_stopped=True, side_effects_resolved=True)
        later = (task.dt(cancellation['cancelled_at']) + timedelta(days=2)).isoformat()
        state = ledger.request_manual(state, path, 'next_request', later, scope="whole")
        state, _ = ledger.reserve(state, path, later, '# synthetic task', '/root', 'fixture/runs', run_id='next_run')
        next_run = fixture_init(self.base, self.watchlist, self.sources, later, [], 'Asia/Shanghai',
                                  media_sources=self.media_sources, manual_request_ids=['next_request'])
        self.assertEqual(state['parallel']['runs']['old_run']['status'], 'cancelled')
        self.assertEqual(state['parallel']['runs']['next_run']['status'], 'reserved')
        self.assertEqual(read(next_run / 'run.json')['windows']['test']['start'], meta['windows']['test']['start'])
        self.assertNotIn('last_successful_coverage_end', read(self.base / 'state.json')['research']['companies']['test'])
        self.assertEqual(read(run / 'run.json')['cancellation'], cancellation)
        self.assertEqual(original, {p: sha(p) for p in original})
        before = sha(self.base / 'state.json')
        task.cancel(run, cancellation)
        self.assertEqual(sha(self.base / 'state.json'), before)
        for operation in (lambda: task.finalize(run), lambda: task.notify(run, self.root / 'absent.json'),
                          lambda: extract(run)):
            with self.assertRaisesRegex(ValueError, '已取消'):
                operation()

    def test_cancel_interruption_is_recovered_by_same_request_or_next_cron_init(self):
        from datetime import timedelta
        for retry in ('cancel', 'init'):
            with self.subTest(retry=retry):
                # Separate business state for the two recovery entry points.
                self.base = self.root / retry
                run = self.init()
                cancellation = self.cancellation(run)
                writer, state_path = task.write, self.base / 'state.json'
                def fail_projection(path, value):
                    if path == state_path:
                        raise OSError('synthetic interruption after durable cancellation')
                    return writer(path, value)
                with patch.object(task, 'write', side_effect=fail_projection):
                    with self.assertRaises(OSError):
                        task.cancel(run, cancellation)
                self.assertEqual(read(run / 'run.json')['status'], 'cancelled')
                self.assertEqual(read(state_path)['active_run_id'], run.name)
                if retry == 'cancel':
                    task.cancel(run, cancellation)
                    self.assertIsNone(read(state_path)['active_run_id'])
                else:
                    later = (task.dt(cancellation['cancelled_at']) + timedelta(days=2)).isoformat()
                    next_run = self.init(later)
                    self.assertEqual(read(state_path)['active_run_id'], next_run.name)
                    self.assertEqual(read(next_run / 'run.json')['windows']['test']['start'],
                                     read(run / 'run.json')['windows']['test']['start'])
                self.assertEqual(len(read(state_path)['research']['companies']['test']['pending_gaps']), 1)

    def test_cancel_requires_identity_authority_and_unfinished_current_run(self):
        run = self.init()
        original = sha(run / 'run.json'), sha(self.base / 'state.json')
        cancellation = self.cancellation(run)
        for changes in ({'run_id': 'wrong'}, {'side_effects_resolved': False}, {'no_active_executor': False},
                        {'evidence': []}, {'cancelled_at': '2020-01-01T00:00:00+00:00'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                task.cancel(run, {**cancellation, **changes})
            self.assertEqual((sha(run / 'run.json'), sha(self.base / 'state.json')), original)
        self.reviewed(run)
        task.finalize(run)
        with self.assertRaisesRegex(ValueError, '已有结果'):
            task.cancel(run, cancellation)

    def test_cancel_cli_is_idempotent_and_preserves_existing_research_watermark(self):
        import subprocess
        history = {'last_successful_coverage_end': '2026-10-25T08:00:00+08:00',
                   'seen_event_ids': ['old_event'], 'pending_gaps': []}
        write(self.base / 'state.json', {'research': {'companies': {'test': history}}})
        run = self.init()
        payload = self.root / 'cancellation.json'
        write(payload, self.cancellation(run))
        command = [sys.executable, '-B', str(Path(task.__file__)), 'cancel', '--run', str(run),
                   '--cancellation', str(payload)]
        completed = subprocess.run(command, text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(completed.stdout), read(payload))
        saved = read(self.base / 'state.json')['research']['companies']['test']
        self.assertEqual(saved['last_successful_coverage_end'], history['last_successful_coverage_end'])
        self.assertEqual(saved['seen_event_ids'], history['seen_event_ids'])
        before = sha(self.base / 'state.json')
        subprocess.run(command, text=True, capture_output=True, check=True)
        self.assertEqual(sha(self.base / 'state.json'), before)
        altered = {**read(payload), 'completed_scope': 'different claim'}
        with self.assertRaisesRegex(ValueError, '禁止改写'):
            task.cancel(run, altered)


if __name__ == '__main__':
    unittest.main()
