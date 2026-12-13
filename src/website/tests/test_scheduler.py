from contextlib import contextmanager
import json
import threading
import unittest
from unittest.mock import patch

from websockets.sync.server import unix_serve
from websockets.exceptions import ConnectionClosed

from src.website.scheduler import Scheduler
from src.website.jobs import Jobs
from src.website.tests.helpers import fixture


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture(); self.addCleanup(self.temp.cleanup)
        self.info = self.settings.data['execution']['scheduler']
        self.info['thread'] = '00000000-0000-0000-0000-000000000001'
        self.connection = Scheduler(self.settings)

    @contextmanager
    def server(self, malformed=False, **overrides):
        path = self.settings.root / 'control.sock'
        self.info['remote'] = 'unix://' + str(path)
        methods = []
        def handler(connection):
            while True:
                try:
                    raw = connection.recv()
                except ConnectionClosed:
                    return
                request = json.loads(raw)
                methods.append(request['method'])
                if request['method'] == 'initialize':
                    connection.send('[]' if malformed else json.dumps({'id': request['id'], 'result': {}}))
                elif request['method'] == 'thread/read':
                    thread = {'id': self.info['thread'], 'cwd': str(self.settings.root), 'status': {'type': 'idle'}}
                    thread.update(overrides)
                    connection.send(json.dumps({'id': request['id'], 'result': {'thread': thread}}))
        with unix_serve(handler, str(path), close_timeout=.1) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                yield methods
            finally:
                server.shutdown(); worker.join(5)
        path.unlink(missing_ok=True)

    def test_real_unix_handshake_reads_only_the_configured_thread(self):
        with self.server() as methods:
            result = self.connection.status()
        self.assertTrue(result['available'])
        self.assertEqual(methods, ['initialize', 'initialized', 'thread/read'])

    def test_identity_directory_and_readiness_mismatches_fail_closed(self):
        for override in ({'id': 'wrong'}, {'cwd': '/private/tmp'}, {'status': {'type': 'notLoaded'}}):
            with self.subTest(override=override), self.server(**override):
                self.assertFalse(self.connection.status()['available'])

    def test_missing_offline_and_timeout_are_distinct_from_connected(self):
        self.assertEqual(self.connection.status()['state'], 'unconfigured')
        self.info['remote'] = 'unix://' + str(self.settings.root / 'missing.sock')
        self.assertEqual(self.connection.status()['state'], 'offline')
        with patch('src.website.scheduler.unix_connect', side_effect=TimeoutError):
            self.assertFalse(self.connection.status()['available'])

    def test_malformed_endpoint_response_keeps_tasks_readable(self):
        jobs = Jobs(self.settings, self.settings.root / 'state', 'unused', 'unused', scheduler_client=self.connection)
        with self.server(malformed=True):
            tasks = jobs.tasks()
        self.assertFalse(tasks['available'])
        self.assertEqual(len(tasks['items']), 1)
        self.assertEqual(tasks['connection']['state'], 'unavailable')
