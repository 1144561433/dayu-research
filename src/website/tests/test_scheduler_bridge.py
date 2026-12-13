import json
import threading
import unittest
from unittest.mock import patch
import uuid

from src.website.data import Conflict
from src.website.ipc import Client
from src.website.scheduler_bridge import Bridge, BridgeServer
from src.website.tests.helpers import fixture


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture(); self.addCleanup(self.temp.cleanup)
        self.info = self.settings.data['execution']['scheduler']
        self.info.update(thread='00000000-0000-0000-0000-000000000001', remote='unix:///private/tmp/fake-control.sock')
        self.state = self.settings.root / 'bridge'
        self.bridge = Bridge(self.settings, self.state, '/fixed/codex')
        health = patch.object(self.bridge, 'status', return_value={'available': True, 'state': 'connected', 'message': '合成健康'})
        health.start(); self.addCleanup(health.stop)

    def request(self):
        return {'id': str(uuid.uuid4()), 'action': 'schedule', 'operation': 'run', 'scope': 'whole', 'task': '示例',
                'version': {'task_sha256': 'a' * 64, 'crontab_sha256': 'b' * 64}, 'web_submitted_at': '2026-11-02T00:00:00+00:00'}

    def test_only_fixed_methods_and_structured_payloads_are_accepted(self):
        with patch('src.website.scheduler_bridge.subprocess.run') as process:
            for method, args in [('command/exec', {'argv': ['cat', '/outside']}), ('status', {'thread': 'other'}), ('submit', {'request': self.request(), 'remote': 'other'})]:
                with self.subTest(method=method), self.assertRaises(ValueError):
                    self.bridge.dispatch(method, args)
            for key in ['argv', 'cwd', 'remote', 'thread', 'prompt', 'method']:
                with self.subTest(field=key), self.assertRaises(ValueError):
                    self.bridge.submit({**self.request(), key: 'forbidden'})
            missing = self.request()
            del missing['scope']
            with self.assertRaises(ValueError):
                self.bridge.submit(missing)
            process.assert_not_called()

    def test_snapshot_fixed_target_and_persisted_idempotency(self):
        request = self.request()
        audit = self.settings.root / 'records/website/requests' / (request['id'] + '.json')
        audit.parent.mkdir(parents=True); audit.write_text('UNTRUSTED_MUTATED_DESTINATION')
        def process(argv, **kwargs):
            self.assertEqual(argv[:6], ['/fixed/codex', 'queue', '--remote', self.info['remote'], '--thread', self.info['thread']])
            self.assertEqual(kwargs['cwd'], self.settings.root)
            message = argv[argv.index('--message') + 1]
            self.assertIn(json.dumps(request, ensure_ascii=False, sort_keys=True), message)
            self.assertNotIn('UNTRUSTED_MUTATED_DESTINATION', message)
            kwargs['stdout'].write(b'SYNTHETIC_QUEUE_ACK')
            return type('Result', (), {'returncode': 0})()
        with patch('src.website.scheduler_bridge.subprocess.run', side_effect=process) as native:
            self.assertEqual(self.bridge.submit(request)['status'], 'submitted')
            self.assertEqual(self.bridge.submit(request)['stdout'], 'SYNTHETIC_QUEUE_ACK')
            restored = Bridge(self.settings, self.state, '/fixed/codex')
            self.assertEqual(restored.submit(request)['status'], 'submitted')
            self.assertEqual(native.call_count, 1)
            with self.assertRaises(Conflict):
                self.bridge.submit({**request, 'task': 'another-task'})

    def test_concurrent_same_id_does_not_dispatch_twice(self):
        request = self.request(); entered, release = threading.Event(), threading.Event()
        output = []
        def process(*args, **kwargs):
            entered.set(); release.wait(5)
            return type('Result', (), {'returncode': 0})()
        with patch('src.website.scheduler_bridge.subprocess.run', side_effect=process) as native:
            worker = threading.Thread(target=lambda: output.append(self.bridge.submit(request)))
            worker.start(); self.assertTrue(entered.wait(5))
            self.assertEqual(self.bridge.submit(request)['status'], 'unknown')
            release.set(); worker.join(5)
            self.assertEqual(native.call_count, 1)
        self.assertEqual(output[0]['status'], 'submitted')

    def test_unknown_after_restart_is_never_resent(self):
        request = self.request()
        import hashlib
        digest = hashlib.sha256(json.dumps(request, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        with self.bridge.db() as db:
            db.execute('INSERT INTO requests VALUES (?,?,?,NULL)', (request['id'], digest, 'dispatching'))
        restored = Bridge(self.settings, self.state, '/fixed/codex')
        with patch('src.website.scheduler_bridge.subprocess.run') as process:
            self.assertEqual(restored.submit(request)['status'], 'unknown')
            process.assert_not_called()

    def test_real_ipc_rejects_auth_and_arbitrary_rpc(self):
        path = self.settings.root / 'bridge.sock'
        with BridgeServer(path, 'synthetic-secret', self.bridge) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
            try:
                self.assertTrue(Client(path, 'synthetic-secret').call('status')['available'])
                with self.assertRaises(ValueError): Client(path, 'wrong').call('status')
                with self.assertRaises(ValueError): Client(path, 'synthetic-secret').call('command/exec', argv=['cat', '/outside'])
            finally:
                server.shutdown(); worker.join(5)
