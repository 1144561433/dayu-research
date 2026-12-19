import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect
import review
from common import read, sha, write
from fake_browser import Browser, BrowserFixture, Page, ready_fixture


# Frozen attempts stall forever, so any budget still exercises the deadline
# itself. What the budget must leave room for is the healthy retry: that path
# records ~32ms of work, which clears 40ms comfortably off Windows but not on
# it, where wall-clock overhead pushes the same retry past the deadline.
ATTEMPT_TIMEOUT_MS = 40 if os.name != 'nt' else 200


class FaultPage(Page):
    async def stall(self, phase):
        if self.mode == 'headless' and self.url.endswith('/' + phase):
            await asyncio.Future()

    async def evaluate(self, *args):
        await self.stall('readiness')
        return dict(selected=not self.url.endswith('/body-only'), text='DOM responds normally', dates=[])

    async def content(self):
        await self.stall('html')
        return await super().content()

    async def inner_text(self, **kwargs):
        await self.stall('body')
        return await super().inner_text(**kwargs)

    async def title(self):
        await self.stall('title')
        return await super().title()

    async def evaluate_all(self, *args):
        await self.stall('links')
        return await super().evaluate_all(*args)

    async def close(self):
        await self.stall('close')
        await super().close()


class FaultBrowser(Browser):
    async def new_page(self):
        if self.mode == 'headless' and self.fixture.freeze == 'new_page':
            await asyncio.Future()
        return FaultPage(self.fixture, self.mode)

    async def close(self):
        if self.fixture.freeze_cleanup:
            await asyncio.Future()


class FaultFixture(BrowserFixture):
    def __init__(self, freeze=None, freeze_cleanup=False):
        super().__init__()
        self.freeze, self.freeze_cleanup = freeze, freeze_cleanup

    async def launch(self, **kwargs):
        mode = 'headless' if kwargs['headless'] else 'normal'
        if mode == 'headless' and self.freeze == 'launch':
            await asyncio.Future()
        return FaultBrowser(self, mode)

    async def __aexit__(self, *args):
        if self.freeze_cleanup:
            await asyncio.Future()


class TimeoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name).resolve()
        write(self.run / 'run.json', dict(asset_contract=1, status='researching', run_id='timeout-fixture',
              cutoff='2026-10-27T08:00:00+08:00', windows={'fixture': {'start': '2026-10-26T08:00:00+08:00',
                                                                   'end': '2026-10-27T08:00:00+08:00'}}))
        write(self.run / 'workpapers/sources.json', {'fixture': dict(search_en='Fixture', search_zh='合成', official_urls=[])})

    def target(self, key, **extra):
        return dict(company_id='fixture', key=key, url='https://example.org/' + key, kind='article', **extra)

    def test_real_deadline_distinguishes_frozen_evaluate_from_responsive_body_page(self):
        class Frozen:
            async def evaluate(self, *args):
                await asyncio.Future()
        class Body:
            async def evaluate(self, *args):
                return dict(selected=False, text='Responsive body without article/main', dates=[])
        async def exercise():
            frozen = await collect.wait_ready(Frozen(), {'ready_timeout_ms': 40})
            body = await collect.wait_ready(Body(), {'ready_timeout_ms': 40})
            return frozen, body
        frozen, body = asyncio.run(asyncio.wait_for(exercise(), 0.5))
        self.assertTrue(frozen['timed_out'])
        self.assertFalse(body.get('timed_out', False))
        self.assertFalse(body['selected'])
        self.assertFalse(body['stable'])

    def test_real_responsive_body_page_still_preserves_candidate_without_normal_retry(self):
        fixture = FaultFixture()
        with patch('playwright.async_api.async_playwright', return_value=fixture):
            asyncio.run(asyncio.wait_for(collect.pages(self.run, [self.target('body-only', ready_timeout_ms=750)], 'body_only'), 2))
        row = read(self.run / 'workpapers/body_only_access.json')[0]
        self.assertEqual([x['mode'] for x in row['attempts']], ['headless'])
        self.assertTrue(row['success'])
        self.assertFalse(row['attempts'][0]['readiness'].get('timed_out', False))
        self.assertTrue((self.run / row['attempts'][0]['text']['path']).exists())

    def test_frozen_evaluate_falls_back_promptly_and_later_target_continues(self):
        fixture = FaultFixture()
        with patch('playwright.async_api.async_playwright', return_value=fixture):
            asyncio.run(asyncio.wait_for(collect.pages(self.run,
                [self.target('readiness', ready_timeout_ms=1000), self.target('healthy')],
                'frozen', headless_workers=1, normal_workers=1), 4))
        rows = read(self.run / 'workpapers/frozen_access.json')
        bad = next(row for row in rows if row['key'] == 'readiness')
        first = bad['attempts'][0]
        self.assertEqual([x['mode'] for x in bad['attempts']], ['headless', 'normal'])
        self.assertTrue(first['timed_out'])
        self.assertEqual(first['failure_phase'], 'readiness')
        self.assertLess(first['elapsed_seconds'], 1.5)
        self.assertEqual(first['missing_capture_fields'], ['path', 'text', 'title', 'links'])
        self.assertTrue(all(row['complete'] and row['success'] for row in rows))

    def test_attempt_and_cleanup_deadlines_preserve_partial_evidence_and_packet_failure_links(self):
        fixture = FaultFixture(freeze_cleanup=True)
        targets = [self.target(key) for key in ('html', 'body', 'title', 'links', 'close', 'healthy')]
        with patch('playwright.async_api.async_playwright', return_value=fixture), \
             patch('collect.wait_ready', side_effect=ready_fixture), \
             patch('collect.DEFAULT_ATTEMPT_TIMEOUT_MS', ATTEMPT_TIMEOUT_MS), patch('collect.CLEANUP_TIMEOUT_SECONDS', 0.03):
            asyncio.run(asyncio.wait_for(collect.pages(self.run, targets, 'timeouts', headless_workers=1), 2))
        rows = read(self.run / 'workpapers/timeouts_access.json')
        self.assertTrue(all(row['complete'] and row['success'] for row in rows))
        for key in ('html', 'body', 'title', 'links'):
            row = next(row for row in rows if row['key'] == key)
            self.assertEqual([x['mode'] for x in row['attempts']], ['headless', 'normal'])
            first = row['attempts'][0]
            self.assertTrue(first['timed_out'])
            self.assertEqual(first['failure_phase'], key)
            if key != 'html':
                self.assertEqual(sha(self.run / first['path']), first['sha256'])
            if key in ('title', 'links'):
                self.assertEqual(sha(self.run / first['text']['path']), first['text']['sha256'])
        close = next(row for row in rows if row['key'] == 'close')['attempts'][0]
        self.assertTrue(close['success'])
        self.assertEqual(close['close_error_type'], 'TimeoutError')
        lifecycle = read(self.run / 'workpapers/timeouts_lifecycle.json')
        for event in ('page_close', 'browser_close', 'playwright_stop'):
            self.assertTrue(any(row['event'] == event and not row['success'] and row['error_type'] == 'TimeoutError'
                                for row in lifecycle))
        review.packet(self.run)
        company = read(self.run / 'workpapers/review_packet/fixture/index.json')
        self.assertEqual(company['access_evidence'][0]['partial_captures'], 2)
        self.assertEqual(company['access_evidence'][0]['path'], 'workpapers/timeouts_access.json')
        self.assertIn('workpapers/timeouts_lifecycle.json', company['lifecycle_evidence'])
        self.assertTrue(all(not row['reviewed'] for row in read(self.run / 'workpapers/article_candidates.json')))
        self.assertEqual(read(self.run / 'workpapers/judgments.json')['companies']['fixture']['status'], 'pending')

    def test_launch_and_new_page_are_bounded_by_attempt_deadline(self):
        for freeze in ('launch', 'new_page'):
            with self.subTest(freeze=freeze):
                fixture = FaultFixture(freeze=freeze)
                with patch('playwright.async_api.async_playwright', return_value=fixture), \
                     patch('collect.wait_ready', side_effect=ready_fixture), patch('collect.DEFAULT_ATTEMPT_TIMEOUT_MS', ATTEMPT_TIMEOUT_MS):
                    asyncio.run(asyncio.wait_for(collect.pages(self.run, [self.target('healthy')], freeze), 1))
                row = read(self.run / 'workpapers' / (freeze + '_access.json'))[0]
                self.assertTrue(row['success'])
                self.assertEqual(row['attempts'][0]['failure_phase'], 'browser_launch' if freeze == 'launch' else 'new_page')
                self.assertTrue(row['attempts'][0]['timed_out'])

    def test_frozen_runtime_start_and_cleanup_failures_are_recorded(self):
        class StartFrozen:
            async def __aenter__(self): await asyncio.Future()
            async def __aexit__(self, *args): await asyncio.Future()
        with patch('playwright.async_api.async_playwright', return_value=StartFrozen()), \
             patch('collect.PLAYWRIGHT_START_TIMEOUT_SECONDS', 0.03), patch('collect.CLEANUP_TIMEOUT_SECONDS', 0.03):
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(asyncio.wait_for(collect.pages(self.run, [self.target('healthy')], 'startup'), 0.5))
        records = read(self.run / 'workpapers/startup_lifecycle.json')
        self.assertEqual({x['event'] for x in records}, {'playwright_start', 'playwright_stop_after_start_failure'})
        self.assertTrue(all(not x['success'] and x['error_type'] == 'TimeoutError' for x in records))
        review.packet(self.run)
        self.assertIn('workpapers/startup_lifecycle.json',
                      read(self.run / 'workpapers/review_packet/fixture/index.json')['lifecycle_evidence'])
