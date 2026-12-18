"""Offline batch, recovery and concurrency regressions. No production side effects."""
import asyncio
import copy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect
import common
import discovery
import run as task
from fixture_scope import fixture_init
from common import locked, read, sha, timed_stage, write
from src.tasks.append_journal import append_jsonl, read_jsonl


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.base = self.root / 'news'
        self.watchlist, self.sources, self.media, self.policy = [self.root / (x + '.json')
                                                              for x in ('watchlist', 'sources', 'media', 'policy')]
        write(self.watchlist, {'companies': [dict(company_id=cid, display_name=cid, enabled=True,
              securities=[dict(market='US', ticker=cid.upper())]) for cid in ('a', 'b')]})
        write(self.sources, {cid: dict(search_en=cid, search_zh=cid, official_urls=[]) for cid in ('a', 'b')})
        write(self.media, dict(version=1, sources=[]))
        self.settings = dict(version=1, recent_hours=24, historical_query_budget=1, index_settle_hours=48)
        write(self.policy, self.settings)
        self.old_gaps = {cid: dict(window_start='2026-10-21T08:00:00+08:00',
                                  window_end='2026-10-26T08:00:00+08:00',
                                  reasons=['historical body unavailable'], run_id='old') for cid in ('a', 'b')}
        write(self.base / 'state.json', dict(research=dict(companies={cid: dict(
              pending_gaps=[copy.deepcopy(gap)], seen_event_ids=['preserved'],
              seen_unverified_event_ids=['unverified']) for cid, gap in self.old_gaps.items()})))

    def init(self, day=27):
        at = f'2026-10-{day:02d}T08:00:00+08:00'
        return fixture_init(self.base, self.watchlist, self.sources, at, [at], 'Asia/Shanghai',
                               media_sources=self.media, discovery_policy=self.policy)

    @staticmethod
    def response(url, **kwargs):
        return SimpleNamespace(content=b'<rss><channel><item><title>Fixture</title><link>https://example.org/fixture</link>'
                               b'<pubDate>Wed, 21 Oct 2026 00:00:00 GMT</pubDate></item></channel></rss>',
                               url=url, status_code=200, raise_for_status=lambda: None)

    def rss(self, run, retry=False):
        with patch('requests.get', side_effect=self.response) as request, \
                patch('collect.now', return_value=read(run / 'run.json')['cutoff']):
            collect.rss(run, retry)
        return request.call_count

    def finish(self, run, *, checked_ids=None, complete=False):
        review = read(run / 'workpapers/review.json')
        review.update(approved=True, reviewed_at=read(run / 'run.json')['cutoff'])
        for checked in review['companies'].values():
            checked.update(status='partial', gaps=['unresolved original-body review'])
            for field in ('coverage', 'financial_checks', 'identity_check', 'search_check',
                          'official_check', 'forward_check', 'reverse_check', 'dedup_check'):
                checked[field] = 'Synthetic evidence, not real research'
        (run / 'workpapers/audit.md').write_text('Synthetic audit, not real research')
        if checked_ids:
            review['companies']['a']['history_review'] = dict(
                query_ids=checked_ids, coverage_sha256=sha(run / 'workpapers/media_discovery_coverage.json'),
                basis='Fixture body and date checked against primary materials')
        if complete:
            review['companies']['a'].update(status='completed_with_stated_scope', gaps=[],
                official_evidence=dict(path='workpapers/audit.md', sha256=sha(run / 'workpapers/audit.md')))
        if checked_ids or complete:
            review['discovery_evidence'] = dict(
                coverage_sha256=sha(run / 'workpapers/media_discovery_coverage.json'), official={})
        write(run / 'workpapers/review.json', review)
        task.finalize(run)

    def test_reviewed_subset_closes_backlog_but_cannot_outlive_evidence(self):
        watch = read(self.watchlist)
        watch['companies'] = watch['companies'][:1]
        write(self.watchlist, watch)
        gap = dict(self.old_gaps['a'], window_start='2026-10-05T12:00:00+08:00')
        write(self.base/'state.json', {'research': {'companies': {'a': {'pending_gaps': [gap]}}}})
        def start(day):
            at = f'2026-10-{day}T12:00:00+08:00'
            run = fixture_init(self.base, self.watchlist, self.sources, at, [at], 'Asia/Shanghai')
            self.rss(run)
            return run, read(run / 'workpapers/rss_plan.json')
        first, plan = start(27)
        self.assertEqual((len(plan['selected']), len(plan['deferred'])), (140, 7))
        with self.assertRaisesRegex(ValueError, '分段审核'):
            self.finish(first, checked_ids=[plan['deferred'][0]['id']])
        approved = [job['id'] for job in plan['selected'] if job['day'] < '2026-10-24']
        self.finish(first, checked_ids=approved)
        self.assertIsNone(read(self.base/'state.json')['research']['companies']['a'].get('last_successful_coverage_end'))
        second, plan = start(28)
        self.assertEqual(set(plan['reviewed']), set(approved))
        self.assertEqual(len(plan['selected']) + len(approved), 154)
        self.assertEqual(plan['deferred'], [])
        proof = first / 'workpapers/audit.md'
        original = proof.read_bytes()
        proof.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '依据失效'):
            self.finish(second, complete=True)
        proof.write_bytes(original)
        self.finish(second, complete=True)
        result = read(self.base/'state.json')['research']['companies']['a']
        self.assertEqual(result['pending_gaps'], [])
        self.assertEqual(result['last_successful_coverage_end'], '2026-10-28T12:00:00+08:00')

    def test_alias_change_invalidates_reviewed_job(self):
        first = self.init()
        self.rss(first)
        job = read(first / 'workpapers/rss_plan.json')['selected'][0]
        self.assertEqual(job['key'][0], 'a')
        self.finish(first, checked_ids=[job['id']])
        seeds = read(self.sources)
        seeds['a']['search_' + job['key'][1]] = 'revised'
        write(self.sources, seeds)
        second = self.init(28)
        self.rss(second)
        self.assertFalse(read(second / 'workpapers/rss_plan.json').get('reviewed'))

    def test_frozen_budget_rotates_across_runs_and_keeps_review_debt(self):
        batches = []
        for day, expected_requests in ((27, 5), (28, 4), (29, 5)):
            run = self.init(day)
            self.assertEqual(self.rss(run), expected_requests)  # one historical, including cache revisits
            plan = read(run / 'workpapers/rss_plan.json')
            batches.append(plan['selected'][0]['id'])
            before = (run / 'workpapers/rss_plan.json').read_bytes()
            self.assertEqual(self.rss(run), 0)
            self.assertEqual((run / 'workpapers/rss_plan.json').read_bytes(), before)
            self.assertFalse(plan['body_review_complete'])
            coverage = read(run / 'workpapers/media_discovery_coverage.json')['coverage']
            self.assertTrue(all(row['status'] == 'incomplete' for row in coverage))
            self.finish(run)
        self.assertEqual(batches[0], batches[1])  # revisit original candidates, using cached response
        self.assertNotEqual(batches[0], batches[2])  # also advance previously unselected work
        for cid, company in read(self.base / 'state.json')['research']['companies'].items():
            self.assertIn(self.old_gaps[cid], company['pending_gaps'])
            self.assertEqual(len(company['pending_gaps']), 4)
            self.assertEqual(company['seen_event_ids'], ['preserved'])
            self.assertEqual(company['seen_unverified_event_ids'], ['unverified'])
            self.assertIsNone(company.get('last_successful_coverage_end'))

    def test_cross_run_reuse_materializes_candidates_and_source_changes_invalidate(self):
        write(self.policy, {**self.settings, 'historical_query_budget': 1000})
        first = self.init()
        self.assertEqual(self.rss(first), 24)
        self.finish(first)
        second = self.init(28)
        self.assertEqual(self.rss(second), 8)  # new recent queries and newly historical day only
        captures = read(second / 'workpapers/rss_access.json')
        reused = [row for row in captures if row.get('reused_from')]
        self.assertEqual(len(reused), 20)
        for row in reused:
            self.assertEqual(sha(second / row['path']), row['reused_from']['sha256'])
            self.assertEqual(row['retrieved_at'], read(first / 'run.json')['cutoff'])
        leads = read(second / 'workpapers/leads.json')
        self.assertTrue(any(len(lead['discoveries']) > 2 for lead in leads))
        self.finish(second)
        sources = read(self.sources)
        sources['a']['search_en'] = 'corrected issuer identity'
        write(self.sources, sources)
        third = self.init(29)
        self.rss(third)
        rows = read(third / 'workpapers/rss_access.json')
        self.assertFalse(any(row.get('reused_from') for row in rows
                             if row['company_id'] == 'a' and row['lang'] == 'en'))
        self.assertTrue(any(row.get('reused_from') for row in rows if row['company_id'] == 'b'))

    def test_explicit_retry_restores_corrupt_cache(self):
        write(self.policy, {**self.settings, 'historical_query_budget': 1000})
        first = self.init()
        self.rss(first)
        self.finish(first)
        for cache in (self.root / 'orch/news/rss_queries').rglob('*.xml'):
            cache.write_text('broken')
        second = self.init(28)
        self.rss(second)
        self.assertEqual(self.rss(second, retry=True), 20)
        # Old gaps remain in the append-only history. The retry appends new successes.
        results = read(second / 'workpapers/rss_access.json')
        self.assertEqual(len(results), 48)
        self.assertTrue(all(row['success'] for row in results[-20:]))
        for cache in (self.root / 'orch/news/rss_queries').rglob('*.xml'):
            self.assertEqual(cache.read_bytes(), self.response('fixture').content)

    def test_cache_loss_stays_gap_until_explicit_retry(self):
        write(self.policy, {**self.settings, 'historical_query_budget': 1000})
        first = self.init()
        self.rss(first)
        self.finish(first)
        for cache in (self.root / 'orch/news/rss_queries').rglob('*.xml'):
            cache.unlink()
        second = self.init(28)
        self.assertEqual(self.rss(second), 8)
        missing = [row for row in read(second / 'workpapers/rss_access.json')
                   if row.get('error_type') == 'CheckpointCacheMissing']
        self.assertEqual(len(missing), 20)
        self.assertTrue(all(row['status'] == 'incomplete' for row in
                            read(second / 'workpapers/media_discovery_coverage.json')['coverage']))
        self.assertEqual(self.rss(second, retry=True), 20)
        self.assertEqual(len(read(second / 'workpapers/rss_access.json')), 48)

    def test_journal_recovers_checkpoint_failure_without_repeating_request_or_budget(self):
        run = self.init()
        with patch.object(discovery.Progress, 'record', side_effect=OSError('synthetic commit interruption')), \
                patch('requests.get', side_effect=self.response) as request:
            with self.assertRaisesRegex(OSError, 'interruption'):
                collect.rss(run)
        self.assertEqual(request.call_count, 5)
        plan = read(run / 'workpapers/rss_plan.json')
        # A torn next row is not a committed acquisition.
        with (run / 'workpapers/rss_access.jsonl').open('ab') as stream:
            stream.write(b'{"unfinished"')
        self.assertEqual(self.rss(run), 0)
        self.assertEqual(read(run / 'workpapers/rss_plan.json'), plan)
        self.assertEqual(len(read_jsonl(run / 'workpapers/rss_access.jsonl')), 5)
        # `with sqlite3.connect(...)` only ends the transaction; the handle must be
        # closed explicitly or Windows keeps the file locked through temp cleanup.
        db = sqlite3.connect(self.base / 'discovery.sqlite3')
        try:
            payload = db.execute('SELECT payload FROM queries WHERE id=?', (plan['selected'][0]['id'],)).fetchone()[0]
        finally:
            db.close()
        self.assertIsNotNone(payload)

    def test_policy_is_frozen_and_legacy_run_keeps_full_window(self):
        run = self.init()
        write(self.policy, {**self.settings, 'historical_query_budget': 1000})
        self.rss(run)
        self.assertEqual(len(read(run / 'workpapers/rss_plan.json')['selected']), 1)
        frozen = run / 'workpapers/discovery_policy.json'
        frozen.write_text('{}')
        with self.assertRaisesRegex(ValueError, '快照'):
            self.rss(run)
        # A genuinely legacy run has neither declaration nor snapshot, preserving its query scope.
        meta = read(run / 'run.json')
        meta.pop('discovery_policy_sha256')
        write(run / 'run.json', meta)
        frozen.unlink()
        with patch('requests.get', side_effect=self.response) as request:
            collect.rss(run)
        self.assertEqual(request.call_count, 4)
        queries = [call.args[0] for call in request.call_args_list]
        self.assertTrue(all('after%3A2026-10-20' in query for query in queries))

    def test_committed_journal_corruption_fails_closed(self):
        path = self.root / 'journal.jsonl'
        append_jsonl(path, dict(original='已提交'))
        with path.open('ab') as stream:
            stream.write(b'{invalid}\n')
        with self.assertRaises(json.JSONDecodeError):
            read_jsonl(path)
        self.assertTrue(path.read_bytes().endswith(b'{invalid}\n'))

    def test_new_historical_arrivals_cannot_starve_previously_selected_candidates(self):
        run = self.init()
        def job(number):
            return dict(id=str(number), key=['a', 'en', 'broad', str(number)], day='2026-01-01')
        for budget in (1, 2):
            with self.subTest(budget=budget):
                progress = discovery.Progress(run)
                try:
                    jobs = [job(f'{budget}-original')]
                    first = progress.reserve(f'{budget}-first', jobs, budget)['selected'][0]['id']
                    reselected = []
                    for round_number in range(1, 5):
                        jobs.extend(job(f'{budget}-new-{round_number}-{n}') for n in range(3))
                        identity = f'{budget}-round-{round_number}'
                        plan = progress.reserve(identity, jobs, budget)
                        self.assertEqual(progress.reserve(identity, jobs, budget), plan)
                        reselected.append(first in {j['id'] for j in plan['selected']})
                    self.assertTrue(any(reselected))
                    self.assertTrue(any(not selected for selected in reselected) or budget == 2)
                finally:
                    progress.close()

    def test_stage_records_version_changes_in_shared_journal_code(self):
        run = self.init()
        path = self.root / 'shared-root/src/tasks/append_journal.py'
        path.parent.mkdir(parents=True)
        capture = self.root / 'shared-root/src/research_tools/capture.py'
        capture.parent.mkdir(parents=True)
        capture.write_text('# shared capture')
        with patch.object(common, 'ROOT', self.root / 'shared-root'):
            path.write_text('# journal version one')
            with timed_stage(run, 'first'):
                pass
            first = read_jsonl(run / 'workpapers/stages.jsonl')[0]['assets']
            path.write_text('# journal version two')
            with timed_stage(run, 'second'):
                pass
            second = read_jsonl(run / 'workpapers/stages.jsonl')[2]['assets']
        self.assertNotEqual(first['src/tasks/append_journal.py'], second['src/tasks/append_journal.py'])
        self.assertEqual(second['src/tasks/append_journal.py'], sha(path))

    def test_collect_overlaps_and_waits_for_both_stages_on_error(self):
        run = self.init()
        started, finished = threading.Event(), threading.Event()
        def rss(*args):
            started.set()
            if not finished.wait(2):
                raise AssertionError('official did not overlap RSS')
            raise ValueError('synthetic RSS failure')
        async def pages(*args):
            deadline = time.monotonic() + 2
            while not started.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(.005)
            self.assertTrue(started.is_set())
            await asyncio.sleep(.02)
            (run / 'workpapers/official-finished.txt').write_text('complete')
            finished.set()
        with patch.object(collect, 'rss', side_effect=rss), patch.object(collect, 'pages', side_effect=pages), \
                patch.object(sys, 'argv', ['run.py', 'collect', '--run', str(run)]):
            with self.assertRaisesRegex(ValueError, 'synthetic RSS failure'):
                task.main()
        self.assertTrue((run / 'workpapers/official-finished.txt').exists())
        stages = read_jsonl(run / 'workpapers/stages.jsonl')
        self.assertEqual({row['stage'] for row in stages}, {'collect', 'rss', 'official'})
        self.assertEqual(sum(row['event'] == 'finished' for row in stages), 3)
        with locked(self.base / '.task.lock'):
            with patch.object(sys, 'argv', ['run.py', 'collect', '--run', str(run)]):
                with self.assertRaises(BlockingIOError):
                    task.main()


if __name__ == '__main__':
    unittest.main()
