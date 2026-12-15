import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from src.research_tools import capture


class CaptureTests(unittest.TestCase):
    def test_explicit_batch_reuses_session_but_new_batch_is_isolated(self):
        first, second = MagicMock(), MagicMock()
        first.request.return_value = self.response('https://example.org/a')
        second.request.return_value = self.response('https://example.org/b')
        with patch.object(capture.requests, 'Session', side_effect=[first, second]) as factory:
            with capture.HTTPCaptureBatch() as batch:
                batch.capture({'url': 'https://example.org/a'})
                batch.capture({'url': 'https://example.org/b'})
            self.assertEqual(first.request.call_count, 2);first.close.assert_called_once()
            with self.assertRaises(ValueError):batch.capture({'url': 'https://example.org/c'})
            with capture.HTTPCaptureBatch() as batch:
                batch.capture({'url': 'https://example.org/b'})
            self.assertEqual(factory.call_count, 2);second.close.assert_called_once()

    def test_document_base_resolves_relative_links_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = '<base href="/issued/"><base href="/wrong/"><a href="q1.pdf">Q1</a>'
            files = capture.html_fields(Path(tmp), page, 'https://example.org/ir/index.html')
            links = json.loads((Path(tmp) / files['links']['path']).read_text())
            self.assertEqual(links, [{'text': 'Q1', 'url': 'https://example.org/issued/q1.pdf'}])

    def test_batch_still_checks_sec_redirect_and_closes_on_failure(self):
        session=MagicMock()
        session.request.return_value=self.response('https://example.org/a',302,'https://www.sec.gov./a')
        with patch.object(capture.requests,'Session',return_value=session),patch.object(capture,'sec_agent',return_value=''):
            with self.assertRaises(capture.SECConfigurationError):
                with capture.HTTPCaptureBatch() as batch:batch.capture({'url':'https://example.org/a'})
        self.assertEqual(session.request.call_count,1);session.close.assert_called_once()
        with patch.object(capture, 'sec_agent', return_value='test'):
            self.assertEqual(capture.request_headers('https://data.sec.gov./a'), {'User-Agent': 'test'})

    def test_resume_rejects_removed_request_fields_and_accepts_equivalent_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            targets, ledger = root/'targets.json', root/'access.json'
            old = {'name': 'query', 'url': 'https://example.org/query', 'method': 'POST',
                   'data': {'q': 'fictional'}, 'kind': 'json', 'attempts': [],
                   'reviewed': False, 'access_ok': True}
            ledger.write_text(json.dumps([old]))
            args = ['capture', '--targets', str(targets), '--output', str(root)]
            for field in ('method', 'data', 'kind'):
                new = {k: v for k, v in old.items() if k not in ('attempts', 'reviewed', 'access_ok', field)}
                targets.write_text(json.dumps([new]))
                with patch.object(sys, 'argv', args), patch.object(capture, 'capture') as call:
                    with self.subTest(field=field), self.assertRaisesRegex(ValueError, '目标发生变更'):
                        capture.main()
                    call.assert_not_called()
            ledger.write_text(json.dumps([{**old, 'data': {'pageNum': 1}}]))
            for value in (True, 1.0):
                targets.write_text(json.dumps([{**old, 'data': {'pageNum': value}}]))
                with patch.object(sys, 'argv', args), patch.object(capture, 'capture') as call:
                    with self.assertRaisesRegex(ValueError, '目标发生变更'):
                        capture.main()
                    call.assert_not_called()
            ledger.write_text(json.dumps([{'name': 'query', 'url': old['url'], 'access_ok': True}]))
            targets.write_text(json.dumps([{'name': 'query', 'url': old['url'], 'method': 'GET', 'kind': 'html'}]))
            with patch.object(sys, 'argv', args), patch.object(capture, 'capture') as call:
                capture.main()
                call.assert_not_called()

    def test_access_write_failure_preserves_previous_ledger_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'access.json'
            old = [{'name': 'first', 'attempts': []}]
            path.write_text(json.dumps(old))
            before = path.read_bytes()
            with patch.object(capture.os, 'fsync', side_effect=OSError('fictional disk full')):
                with self.assertRaises(OSError):
                    capture.save_access(path, old + [{'name': 'next'}])
            self.assertEqual(before, path.read_bytes())
            self.assertEqual([path], list(path.parent.iterdir()))
            capture.save_access(path, old + [{'name': 'next'}])
            self.assertEqual(2, len(json.loads(path.read_text())))

    def test_child_targets_are_guarded_before_running(self):
        for kind in ('iframe',):
            for agent in ('Research test@example.com', ''):
                with self.subTest(kind=kind, configured=bool(agent)):
                    async def check():
                        handlers, commands, row = {}, [], {}
                        async def send(method, params=None):
                            if method == 'Target.sendMessageToTarget':
                                message = json.loads(params['message'])
                                commands.append(message)
                                await handlers['Target.receivedMessageFromTarget']({
                                    'sessionId': params['sessionId'],
                                    'message': json.dumps({'id': message['id'], 'result': {}})})
                            return {}
                        parent = SimpleNamespace(send=send, on=lambda m, f: handlers.update({m: f}))
                        await capture.install_sec_guard(parent, row)
                        await handlers['Target.attachedToTarget']({
                            'sessionId': 'child', 'targetInfo': {'type': kind}})
                        self.assertEqual(['Fetch.enable', 'Target.setAutoAttach', 'Runtime.runIfWaitingForDebugger'],
                                         [c['method'] for c in commands])
                        for url in ('https://www.sec.gov/first', 'https://data.sec.gov/redirected'):
                            await handlers['Target.receivedMessageFromTarget']({
                                'sessionId': 'child', 'message': json.dumps({'method': 'Fetch.requestPaused',
                                    'params': {'requestId': url, 'request': {
                                        'url': url, 'headers': {'User-Agent': 'default', 'Accept': 'text/html'}}}})})
                            command = commands[-1]
                            self.assertEqual('Fetch.continueRequest' if agent else 'Fetch.failRequest', command['method'])
                            if agent:
                                headers = {x['name'].lower(): x['value'] for x in command['params']['headers']}
                                self.assertEqual(agent, headers['user-agent'])
                        self.assertEqual(None if agent else 'SEC_USER_AGENT缺失', row.get('blocker'))
                    with patch.object(capture, 'sec_agent', return_value=agent):
                        asyncio.run(check())

    def response(self, url, status=200, location=None):
        return SimpleNamespace(url=url, status_code=status,
                               headers={'Location': location} if location else {},
                               close=MagicMock())

    def test_redirect_to_sec_checks_identity_before_request(self):
        first = self.response('https://example.org/report', 302, 'https://www.sec.gov/report')
        last = self.response('https://www.sec.gov/report')
        with patch.object(capture, 'sec_agent', return_value='Research test@example.com'), \
             patch.object(capture.requests.Session, 'request', side_effect=[first, last]) as request:
            self.assertIs(last, capture.http_capture({'url': first.url}))
            self.assertEqual({}, request.call_args_list[0].kwargs['headers'])
            self.assertEqual({'User-Agent': 'Research test@example.com'}, request.call_args_list[1].kwargs['headers'])
            self.assertTrue(all(c.kwargs['allow_redirects'] is False for c in request.call_args_list))

    def test_missing_sec_identity_stops_redirect_and_browser_fallback(self):
        first = self.response('https://example.org/report', 302, 'https://data.sec.gov/report')
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(capture, 'sec_agent', return_value=''), \
             patch.object(capture.requests.Session, 'request', return_value=first) as request, \
             patch.object(capture, 'browser_capture', new_callable=AsyncMock) as browser:
            result = capture.capture(Path(tmp), {'url': first.url})
            self.assertEqual('SEC_USER_AGENT缺失', result['blocker'])
            self.assertEqual(1, request.call_count)
            browser.assert_not_called()

    def test_redirects_validate_destination_and_preserve_307_post(self):
        first = self.response('https://example.org/query', 307, '/result')
        last = self.response('https://example.org/result')
        with patch.object(capture.requests.Session, 'request', side_effect=[first, last]) as request:
            capture.http_capture({'url': first.url, 'method': 'POST', 'data': {'q': 'x'}})
            self.assertEqual(('POST', last.url), request.call_args.args)
            self.assertEqual({'q': 'x'}, request.call_args.kwargs['data'])
        first.headers['Location'] = 'mailto:example@example.com'
        with patch.object(capture.requests.Session, 'request', return_value=first) as request:
            with self.assertRaises(ValueError):
                capture.http_capture({'url': first.url})
            self.assertEqual(1, request.call_count)

    def test_disallowed_redirect_stops_browser_fallback(self):
        for destination in ('MaIlTo:example@example.com', 'file:///tmp/report',
                            'https://user:password@example.org/report'):
            with self.subTest(destination=destination), tempfile.TemporaryDirectory() as tmp:
                first = self.response('https://example.org/report', 302, destination)
                with patch.object(capture.requests.Session, 'request', return_value=first) as request, \
                     patch.object(capture, 'browser_capture', new_callable=AsyncMock) as browser:
                    result = capture.capture(Path(tmp), {'url': first.url})
                self.assertEqual('只接受公开HTTP(S)入口', result['blocker'])
                self.assertFalse(result['access_ok'])
                self.assertEqual(1, request.call_count)
                browser.assert_not_called()

    def test_browser_rejects_redirect_before_following_external_protocol(self):
        async def check():
            handlers, row = {}, {}
            session = SimpleNamespace(send=AsyncMock(), on=lambda name, fn: handlers.update({name: fn}))
            await capture.install_sec_guard(session, row)
            patterns = session.send.call_args_list[0].args[1]['patterns']
            self.assertIn({'urlPattern': '*', 'requestStage': 'Response'}, patterns)
            for destination, blocked in (('MaIlTo:example@example.com', True),
                                         ('/valid-report', False)):
                row.clear()
                await handlers['Fetch.requestPaused']({
                    'requestId': 'redirect', 'request': {'url': 'https://example.org/ir'},
                    'responseStatusCode': 302,
                    'responseHeaders': [{'name': 'Location', 'value': destination}]})
                self.assertEqual('Fetch.failRequest' if blocked else 'Fetch.continueRequest',
                                 session.send.call_args.args[0])
                self.assertEqual(bool(row.get('blocker')), blocked)
        asyncio.run(check())

    def test_browser_sec_redirect_is_identified_or_blocked_before_send(self):
        for headless in (True, False):
            for agent in ('Research test@example.com', ''):
                with self.subTest(headless=headless, configured=bool(agent)):
                    handlers = {}
                    session = SimpleNamespace(send=AsyncMock(), on=lambda name, fn: handlers.update({name: fn}))
                    async def goto(*args, **kwargs):
                        await handlers['Fetch.requestPaused']({'requestId': 'r1', 'request': {
                            'url': 'https://www.sec.gov/report',
                            'headers': {'User-Agent': 'browser-default', 'Accept': 'text/html'}}})
                        return SimpleNamespace(status=200)
                    page = SimpleNamespace(
                        context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)),
                        goto=goto, wait_for_timeout=AsyncMock(), close=AsyncMock(),
                        content=AsyncMock(return_value='<title>Official report</title><body>content</body>'),
                        locator=lambda _: SimpleNamespace(inner_text=AsyncMock(return_value='content')),
                        url='https://www.sec.gov/report')
                    browser = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())
                    manager = MagicMock()
                    manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(
                        chromium=SimpleNamespace(launch=AsyncMock(return_value=browser))))
                    manager.__aexit__ = AsyncMock(return_value=False)
                    module = SimpleNamespace(async_playwright=lambda: manager)
                    with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {'playwright.async_api': module}), \
                         patch.object(capture, 'sec_agent', return_value=agent):
                        result = asyncio.run(capture.browser_capture(Path(tmp), 'https://example.org/ir', headless))
                    actions = session.send.call_args_list
                    self.assertEqual('Fetch.enable', actions[0].args[0])
                    if agent:
                        continuation = next(c for c in actions if c.args[0] == 'Fetch.continueRequest')
                        headers = {h['name'].lower(): h['value'] for h in continuation.args[1]['headers']}
                        self.assertEqual(agent, headers['user-agent'])
                        self.assertTrue(result['access_ok'])
                    else:
                        self.assertTrue(any(c.args[0] == 'Fetch.failRequest' for c in actions))
                        self.assertFalse(result['access_ok'])
                        self.assertEqual('SEC_USER_AGENT缺失', result['blocker'])
                    self.assertNotIn('test@example.com', json.dumps(result))

    def test_first_sec_access_creates_only_a_blank_local_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config/setting.json"
            with patch.object(capture, "SETTINGS_PATH", path):
                self.assertEqual(capture.request_headers("https://example.org/"), {})
                self.assertFalse(path.exists())
                with self.assertRaises(capture.SECConfigurationError):
                    capture.request_headers("https://www.sec.gov/")
                self.assertEqual(path.read_bytes(), capture.SETTINGS_SAMPLE.read_bytes())
                self.assertFalse(any(json.loads(path.read_bytes())["WEBCAST_REGISTRATION"].values()))
                path.write_text("{broken")
                with self.assertRaises(capture.SECConfigurationError):
                    capture.request_headers("https://www.sec.gov/")
                self.assertEqual(path.read_text(), "{broken")

    def test_sec_agent_reads_settings_instead_of_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'setting.json'
            settings.write_text(json.dumps({'SEC_USER_AGENT': '  Research test@example.com  '}))
            with patch.object(capture, 'SETTINGS_PATH', settings), patch.dict('os.environ', {'SEC_USER_AGENT': 'legacy-value'}):
                self.assertEqual(capture.sec_agent(), 'Research test@example.com')

    def test_invalid_settings_block_sec_requests_without_environment_fallback(self):
        cases = [None, '{', '[]', '{}', '{"SEC_USER_AGENT": null}', '{"SEC_USER_AGENT": 123}', '{"SEC_USER_AGENT": ""}', '{"SEC_USER_AGENT": "   "}']
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / 'setting.json'
            with patch.object(capture, 'SETTINGS_PATH', settings), patch.dict('os.environ', {'SEC_USER_AGENT': 'legacy-value'}), patch.object(capture.requests.Session, 'request') as request:
                for contents in cases:
                    with self.subTest(contents=contents):
                        if contents is None:
                            settings.unlink(missing_ok=True)
                        else:
                            settings.write_text(contents)
                        result = capture.capture(Path(tmp), {'name': 'sec', 'url': 'https://data.sec.gov/submissions/test.json', 'kind': 'json'})
                        self.assertFalse(result['access_ok'])
                        self.assertEqual(result['blocker'], 'SEC_USER_AGENT缺失')
                request.assert_not_called()

    def test_sec_configuration_blocks_request_without_recording_header(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(capture, 'sec_agent', return_value=''), patch.object(capture.requests.Session, 'request') as request:
            result = capture.capture(Path(tmp), {'name': 'sec', 'url': 'https://data.sec.gov/submissions/test.json', 'kind': 'json'})
            request.assert_not_called()
            self.assertEqual(result['blocker'], 'SEC_USER_AGENT缺失')
            self.assertFalse(result['access_ok'])

    def test_html_failure_uses_headless_then_normal_without_claiming_review(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(capture.requests.Session, 'request', side_effect=RuntimeError), patch.object(capture, 'browser_capture', new_callable=AsyncMock) as browser:
            browser.side_effect = [{'method': 'headless', 'access_ok': False}, {'method': 'normal', 'access_ok': True}]
            result = capture.capture(Path(tmp), {'name': 'official', 'url': 'https://example.org/'})
            self.assertEqual([x.args[2] for x in browser.call_args_list], [True, False])
            self.assertTrue(result['access_ok'])
            self.assertFalse(result['reviewed'])
            self.assertEqual(len(result['attempts']), 3)

    def test_resume_preserves_previous_original_and_rejects_changed_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); targets = base / 'targets.json'; output = base / 'run'; target = {'name': 'official', 'url': 'https://example.org/'}
            targets.write_text(json.dumps([target]))
            def record(directory, value, **kwargs):
                return {**value, 'attempts': [capture.save(directory, '.html', b'original')], 'access_ok': True, 'reviewed': False}
            with patch.object(sys, 'argv', ['capture.py', '--targets', str(targets), '--output', str(output)]), patch.object(capture, 'capture', side_effect=record) as call:
                capture.main(); original = (output / 'access.json').read_bytes(); capture.main()
                self.assertEqual(call.call_count, 1)
                self.assertEqual(original, (output / 'access.json').read_bytes())
                self.assertEqual(next((output / 'originals').iterdir()).read_bytes(), b'original')
                targets.write_text(json.dumps([{**target, 'url': 'https://example.org/changed'}]))
                with self.assertRaises(ValueError):
                    capture.main()

    def test_configuration_blocker_keeps_independent_targets_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            targets = base / 'targets.json'
            output = base / 'run'
            targets.write_text(json.dumps([
                {'name': 'sec', 'url': 'https://www.sec.gov/report', 'kind': 'json'},
                {'name': 'later', 'url': 'https://example.org/report', 'kind': 'json'},
                {'name': 'sec-again', 'url': 'https://data.sec.gov/report', 'kind': 'json'}]))
            response = SimpleNamespace(content=b'{"official": true}', status_code=200,
                                       url='https://example.org/report', ok=True,
                                       json=lambda: {'official': True})
            with patch.object(sys, 'argv', ['capture.py', '--targets', str(targets), '--output', str(output)]), \
                 patch.object(capture, 'sec_agent', return_value=''), \
                 patch.object(capture.requests.Session, 'request', return_value=response) as request:
                capture.main()
                request.assert_called_once()
                self.assertEqual('https://example.org/report', request.call_args.args[1])
                saved = (output / 'access.json').read_bytes()
                rows = json.loads(saved)
                self.assertEqual(['sec', 'later', 'sec-again'], [r['name'] for r in rows])
                self.assertEqual([False, True, False], [r['access_ok'] for r in rows])
                self.assertEqual('SEC_USER_AGENT缺失', rows[0]['blocker'])
                self.assertEqual('SEC_USER_AGENT缺失', rows[2]['blocker'])
                self.assertTrue(all(r['reviewed'] is False for r in rows))
                capture.main()
                request.assert_called_once()
                self.assertEqual(saved, (output / 'access.json').read_bytes())

    def test_mach_denial_stops_launches_but_not_http_or_resume(self):
        launch = AsyncMock(side_effect=RuntimeError(
            'TargetClosedError: bootstrap_check_in org.example.MachPortRendezvousServer.12: '
            'Permission denied (1100) /private/profile'))
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(launch=launch)))
        manager.__aexit__ = AsyncMock(return_value=False)
        module = SimpleNamespace(async_playwright=lambda: manager)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            targets = output / 'targets.json'
            targets.write_text(json.dumps([
                {'name': name, 'url': f'https://example.invalid/{name}'}
                for name in ('first', 'second', 'available')]))
            response = SimpleNamespace(content=b'report', text='report', status_code=200,
                                       url='https://example.invalid/available', ok=True)
            with patch.dict(sys.modules, {'playwright.async_api': module}), \
                 patch.object(capture, 'http_capture', side_effect=[RuntimeError, RuntimeError, response]) as http, \
                 patch.object(sys, 'argv', ['capture', '--targets', str(targets), '--output', tmp]):
                capture.main()
                saved = (output / 'access.json').read_text()
                rows = json.loads(saved)
                self.assertNotIn('/private/profile', saved)
                self.assertEqual([False, False, True], [row['access_ok'] for row in rows])
                for row in rows[:2]:
                    self.assertIn('1100', row['blocker'])
                    self.assertNotIn('normal', [a['method'] for a in row['attempts']])
                self.assertIn('跳过', rows[1]['blocker'])
                capture.main()
                self.assertEqual(http.call_count, 3)
                launch.assert_awaited_once_with(channel='chrome', headless=True)
                manager.__aexit__.assert_awaited_once()

    def test_unconfirmed_launch_error_allows_normal_fallback(self):
        for message in ('TargetClosedError', 'bootstrap_check_in Permission denied (1100)',
                        'MachPortRendezvousServer bootstrap_check_in failed'):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as tmp:
                launch = AsyncMock(side_effect=RuntimeError(message))
                pool = capture.BrowserPool()
                pool.playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch))

                def run(directory, url, headless):
                    return asyncio.run(capture.browser_capture(directory, url, headless, pool=pool))

                with patch.object(capture, 'http_capture', side_effect=RuntimeError):
                    result = capture.capture(Path(tmp), {'url': 'https://example.invalid/'}, browser_run=run)
                self.assertEqual([True, False], [call.kwargs['headless'] for call in launch.await_args_list])
                self.assertNotIn('blocker', result)

    def test_batch_reuses_each_mode_but_isolates_and_guards_each_page(self):
        pages, browsers = [], {}
        async def launch(**kwargs):
            mode = kwargs['headless']
            async def new_page(**options):
                self.assertEqual(options, {'service_workers': 'block'})
                session = SimpleNamespace(send=AsyncMock(), on=MagicMock())
                page = SimpleNamespace(
                    context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=session)),
                    goto=AsyncMock(return_value=SimpleNamespace(status=200)),
                    wait_for_timeout=AsyncMock(), close=AsyncMock(),
                    content=AsyncMock(return_value='<title>Official</title><body>report</body>'),
                    locator=lambda _: SimpleNamespace(inner_text=AsyncMock(return_value='report')),
                    url='https://example.invalid/ir')
                if not pages:  # First headless target fails; normal fallback succeeds.
                    page.goto.side_effect = RuntimeError('synthetic navigation failure')
                pages.append((page, session))
                return page
            browser = SimpleNamespace(new_page=AsyncMock(side_effect=new_page),
                                      close=AsyncMock(), is_connected=lambda: True)
            browsers[mode] = browser
            return browser
        launcher = AsyncMock(side_effect=launch)
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(chromium=SimpleNamespace(launch=launcher)))
        manager.__aexit__ = AsyncMock(return_value=False)
        module = SimpleNamespace(async_playwright=lambda: manager)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp); targets = base / 'targets.json'; output = base / 'run'
            targets.write_text(json.dumps([{'name': str(i), 'url': f'https://example.invalid/{i}'} for i in range(3)]))
            with patch.dict(sys.modules, {'playwright.async_api': module}), \
                 patch.object(capture, 'http_capture', side_effect=RuntimeError('synthetic HTTP failure')), \
                 patch.object(sys, 'argv', ['capture.py', '--targets', str(targets), '--output', str(output)]):
                capture.main()
                self.assertEqual([True, False], [c.kwargs['headless'] for c in launcher.call_args_list])
                self.assertEqual(4, len(pages))
                for page, session in pages:
                    page.close.assert_awaited_once()
                    self.assertEqual(['Fetch.enable', 'Target.setAutoAttach'],
                                     [c.args[0] for c in session.send.call_args_list])
                self.assertEqual(3, browsers[True].new_page.await_count)
                self.assertEqual(1, browsers[False].new_page.await_count)
                for browser in browsers.values():
                    browser.close.assert_awaited_once()
                manager.__aenter__.assert_awaited_once()
                manager.__aexit__.assert_awaited_once()
                rows = json.loads((output / 'access.json').read_text())
                self.assertEqual([True, True, True], [r['access_ok'] for r in rows])
                self.assertEqual(['GET', 'headless', 'normal'], [r['method'] for r in rows[0]['attempts']])
                capture.main()  # Already saved targets do not start another runtime.
                self.assertEqual(2, launcher.await_count)
                manager.__aenter__.assert_awaited_once()

    def test_cleanup_failure_preserves_saved_capture_without_normal_retry(self):
        page = SimpleNamespace(
            context=SimpleNamespace(new_cdp_session=AsyncMock(return_value=SimpleNamespace(
                send=AsyncMock(), on=MagicMock()))),
            goto=AsyncMock(return_value=SimpleNamespace(status=200)),
            wait_for_timeout=AsyncMock(), close=AsyncMock(side_effect=RuntimeError('page cleanup failed')),
            content=AsyncMock(return_value='<title>Official</title><body>report</body>'),
            locator=lambda _: SimpleNamespace(inner_text=AsyncMock(return_value='report')),
            url='https://example.invalid/ir')
        browser = SimpleNamespace(new_page=AsyncMock(return_value=page))
        pool = SimpleNamespace(get=AsyncMock(return_value=browser),
                               close=AsyncMock(side_effect=RuntimeError('pool cleanup failed')))
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(capture, 'BrowserPool', return_value=pool), \
             patch.object(capture, 'http_capture', side_effect=RuntimeError('HTTP failed')):
            result = capture.capture(Path(tmp), {'name': 'test', 'url': 'https://example.invalid/ir'})
            self.assertTrue(result['access_ok'])
            self.assertEqual(['GET', 'headless'], [r['method'] for r in result['attempts']])
            self.assertEqual('RuntimeError', result['attempts'][-1]['cleanup_error_type'])
            self.assertTrue((Path(tmp) / result['attempts'][-1]['path']).is_file())
            pool.get.assert_awaited_once_with(True)
            pool.close.assert_awaited_once()

    def test_pool_cleanup_closes_other_mode_when_one_close_fails(self):
        async def check():
            pool = capture.BrowserPool()
            first = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError('synthetic close failure')))
            other = SimpleNamespace(close=AsyncMock())
            pool.browsers = {True: first, False: other}
            pool.playwright = object()
            manager = SimpleNamespace(__aexit__=AsyncMock())
            pool.manager = manager
            with self.assertRaisesRegex(RuntimeError, 'synthetic close failure'):
                await pool.close()
            other.close.assert_awaited_once()
            manager.__aexit__.assert_awaited_once()
            self.assertEqual({}, pool.browsers)
            self.assertIsNone(pool.playwright)
        asyncio.run(check())


if __name__ == '__main__':
    unittest.main()
