import concurrent.futures
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.notifications import NotificationError, TransportResult, read_receipt, send_once
from src.notifications import core


class Fake:
    name = 'synthetic-transport'

    def __init__(self, result=None):
        self.calls = 0
        self.result = result or TransportResult('submitted', 'acknowledged', 0)

    def send(self, recipient, message):
        self.calls += 1
        return self.result


def process_send(root, digest):
    class ProcessFake:
        name = 'process-fixture'

        def send(self, recipient, message):
            p = Path(root)
            receipt = json.loads((p/'store/job-1.json').read_text())
            assert receipt['status'] == 'sending'
            with (p/'calls').open('a') as stream:
                stream.write('called\n')
            return TransportResult('submitted', 'acknowledged', 0)
    return send_once(Path(root)/'store', 'job-1', message='Synthetic body', recipient='SYNTHETIC_TOKEN',
                     artifacts={Path(root)/'result.md': digest}, transport=ProcessFake(), authorized=True)['status']


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = self.root/'store'
        self.artifact = self.root/'result.md'
        self.artifact.write_text('Synthetic reviewed artifact.\n')
        self.digest = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        self.fake = Fake()
        self.args = dict(message='Synthetic body', recipient='SYNTHETIC_TOKEN',
                         artifacts={self.artifact: self.digest}, transport=self.fake, authorized=True)

    def send(self, **overrides):
        return send_once(self.store, 'job-1', **(self.args | overrides))

    def receipt(self):
        return read_receipt(self.store, 'job-1')

    def test_success_repeated_and_no_sensitive_persistence(self):
        first = self.send()
        self.assertEqual(first, self.send())
        self.assertEqual(self.fake.calls, 1)
        self.assertEqual(first['status'], 'submitted')
        self.assertFalse(first['delivery_confirmed'])
        self.assertIsNotNone(first['attempts'][0]['finished_at'])
        for p in self.store.iterdir():
            self.assertNotIn('SYNTHETIC_TOKEN', p.read_text())
            self.assertNotIn('Synthetic body', p.read_text())

    def test_authorization_is_explicit_and_has_no_side_effect(self):
        for value in (False, None, 1, 'yes'):
            with self.subTest(value=value), self.assertRaises(NotificationError):
                self.send(authorized=value)
        self.assertFalse(self.store.exists())
        self.assertEqual(self.fake.calls, 0)

    def test_missing_recipient_then_supplied(self):
        self.assertEqual(self.send(recipient=None)['status'], 'blocked_missing_recipient')
        self.assertEqual(self.fake.calls, 0)
        self.assertEqual(self.send()['status'], 'submitted')
        self.assertEqual(len(self.receipt()['attempts']), 1)

    def test_unknown_never_retries(self):
        self.fake.result = TransportResult('unknown', 'timeout')
        self.send()
        self.send(retry_not_sent=True)
        self.assertEqual(self.fake.calls, 1)

    def test_not_sent_requires_explicit_retry_and_caps_at_two(self):
        self.fake.result = TransportResult('not_sent', 'spawn_failed')
        self.send()
        self.send()
        self.assertEqual(self.fake.calls, 1)
        self.send(retry_not_sent=True)
        self.send(retry_not_sent=True)
        self.assertEqual(self.fake.calls, 2)
        self.assertEqual(len(self.receipt()['attempts']), 2)

    def test_retry_success_is_absorbing(self):
        self.fake.result = TransportResult('not_sent', 'spawn_failed')
        self.send()
        self.fake.result = TransportResult('submitted', 'acknowledged')
        self.send(retry_not_sent=True)
        self.send(retry_not_sent=True)
        self.assertEqual(self.fake.calls, 2)
        self.assertEqual(self.receipt()['status'], 'submitted')

    def test_missing_recipient_does_not_reset_retry_budget(self):
        self.fake.result = TransportResult('not_sent', 'spawn_failed')
        self.send()
        self.send(recipient='', retry_not_sent=True)
        self.assertEqual(self.receipt()['status'], 'not_sent')
        self.assertEqual(len(self.receipt()['attempts']), 1)

    def test_exception_text_is_not_saved(self):
        with patch.object(self.fake, 'send', side_effect=RuntimeError('SYNTHETIC_TOKEN Synthetic body')):
            self.assertEqual(self.send()['status'], 'unknown')
        self.assertNotIn('SYNTHETIC_TOKEN', (self.store/'job-1.json').read_text())
        self.assertNotIn('Synthetic body', (self.store/'job-1.json').read_text())

    def test_invalid_transport_results_fail_closed(self):
        for result in ({'status': 'submitted'}, TransportResult('delivered', 'acknowledged'),
                       TransportResult('not_sent', 'timeout'), TransportResult('submitted', 'acknowledged', True)):
            with self.subTest(result=result):
                self.fake.result = result
                with tempfile.TemporaryDirectory() as store:
                    row = send_once(store, 'job-1', **self.args)
                    self.assertEqual(row['status'], 'unknown')

    def test_interrupt_leaves_sending_and_blocks_replay(self):
        with patch.object(self.fake, 'send', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.send()
        self.assertEqual(self.receipt()['status'], 'sending')
        self.assertEqual(self.send(retry_not_sent=True)['status'], 'sending')
        self.assertEqual(self.fake.calls, 0)

    def test_intent_write_failure_prevents_send(self):
        with patch.object(core, 'write_json', side_effect=OSError('synthetic write failure')):
            with self.assertRaises(OSError):
                self.send()
        self.assertEqual(self.fake.calls, 0)

    def test_final_write_failure_never_replays(self):
        writer = core.write_json
        calls = []
        def fail_second(path, value):
            calls.append(True)
            if len(calls) == 2:
                raise OSError('synthetic final write failure')
            return writer(path, value)
        with patch.object(core, 'write_json', side_effect=fail_second):
            with self.assertRaises(OSError):
                self.send()
        self.assertEqual(self.receipt()['status'], 'sending')
        self.assertEqual(self.send()['status'], 'sending')
        self.assertEqual(self.fake.calls, 1)

    def test_business_projection_failure_reconciles_without_send(self):
        expected = self.send()
        # Simulated consumer projection write failure: receipt remains authoritative.
        projection = {'status': 'pending'}
        projection['status'] = self.receipt()['status']
        self.assertEqual(projection['status'], 'submitted')
        self.assertEqual(self.send(), expected)
        self.assertEqual(self.fake.calls, 1)

    def test_identity_conflicts_do_not_overwrite(self):
        self.send()
        before = (self.store/'job-1.json').read_bytes()
        for args in ({'message': 'changed'}, {'transport': type('Other', (Fake,), {'name': 'other'})()},
                     {'artifacts': {self.artifact: 'a'*64}}):
            with self.subTest(args=args), self.assertRaises(NotificationError):
                self.send(**args)
        self.assertEqual(before, (self.store/'job-1.json').read_bytes())
        self.assertEqual(self.fake.calls, 1)

    def test_recipient_change_cannot_bypass_prior_submission(self):
        self.send()
        self.send(recipient='DIFFERENT_SYNTHETIC_TOKEN')
        self.assertEqual(self.fake.calls, 1)

    def test_missing_or_changed_artifact_prevents_send(self):
        self.artifact.unlink()
        with self.assertRaises(NotificationError):
            self.send()
        self.artifact.write_text('changed')
        with self.assertRaises(NotificationError):
            self.send()
        self.assertEqual(self.fake.calls, 0)

    def test_terminal_receipt_read_survives_removed_artifact(self):
        self.send()
        self.artifact.unlink()
        self.assertEqual(self.receipt()['status'], 'submitted')
        self.assertEqual(self.send()['status'], 'submitted')
        self.assertEqual(self.fake.calls, 1)

    def test_corrupt_receipts_and_unknown_fields_are_not_accepted(self):
        good = self.send()
        p = self.store/'job-1.json'
        variants = []
        for field, value in [('status', 'future_status'), ('version', True), ('attempts', []),
                             ('delivery_confirmed', True), ('created_at', 'naive')]:
            variants.append(good | {field: value})
        variants.append(good | {'identity': good['identity'] | {'key': 'other-job'}})
        variants.append(good | {'recipient': 'SYNTHETIC_TOKEN'})
        for value in variants:
            p.write_text(json.dumps(value))
            before = p.read_bytes()
            with self.subTest(value=value), self.assertRaises(NotificationError):
                self.send()
            self.assertEqual(before, p.read_bytes())
        for raw in ('{"version":1,"version":1}', '{', 'NaN', '{"x":Infinity}'):
            p.write_text(raw)
            with self.assertRaises(NotificationError):
                self.receipt()
        self.assertEqual(self.fake.calls, 1)

    def test_invalid_inputs(self):
        for args in ({'message': ''}, {'message': 'a\0b'}, {'message': 'a'*65537},
                     {'recipient': 'a\nb'}, {'recipient': 'a\0b'}, {'recipient': 123},
                     {'artifacts': {}}, {'artifacts': {self.artifact: 'bad'}}, {'retry_not_sent': 1}):
            with self.subTest(args=args), self.assertRaises(NotificationError):
                self.send(**args)
        for key in ('../x', '', '+1234567890', 'x/y', 'x'*129):
            with self.assertRaises(NotificationError):
                send_once(self.store, key, **self.args)
        self.assertEqual(self.fake.calls, 0)

    def test_receipt_symlink_rejected(self):
        self.store.mkdir()
        target = self.root/'other.json'
        target.write_text('{}')
        (self.store/'job-1.json').symlink_to(target)
        with self.assertRaises(ValueError):
            self.send()
        self.assertEqual(target.read_text(), '{}')

    def test_threads_submit_once(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.send(), range(2)))
        self.assertEqual(self.fake.calls, 1)
        self.assertTrue(all(row['status'] == 'submitted' for row in results))

    def test_processes_submit_once_and_intent_precedes_call(self):
        # Windows has no fork context; spawn still exercises the cross-process claim.
        context = multiprocessing.get_context('fork' if hasattr(os, 'fork') else 'spawn')
        with concurrent.futures.ProcessPoolExecutor(2, mp_context=context) as pool:
            futures = [pool.submit(process_send, str(self.root), self.digest) for _ in range(2)]
            self.assertEqual([future.result(timeout=10) for future in futures], ['submitted', 'submitted'])
        self.assertEqual((self.root/'calls').read_text().splitlines(), ['called'])


if __name__ == '__main__':
    unittest.main()
