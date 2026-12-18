import json
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from schemas.file_transactions import lock_ex

from src.tasks.patrol.core import Control, notify, readback
from src.tasks.patrol.reminder import send, send_due


class FakeRPC:
    def __init__(self, root, status='active', error=False):
        self.root, self.status, self.error = root, status, error
        self.calls, self.pages = [], []

    def call(self, method, params):
        self.calls.append((method, params))
        if method == 'thread/read':
            return {'thread': {'id': 'worker', 'cwd': str(self.root), 'status': {'type': self.status}}}
        if method == 'thread/turns/list':
            return {'data': [{'id': 'turn', 'status': 'inProgress'}]}
        if method == 'thread/items/list':
            return self.pages.pop(0)
        if self.error:
            raise TimeoutError('response lost')
        if method == 'turn/steer':
            return {'turnId': 'turn'}
        if method == 'turn/start':
            return {'turn': {'id': 'next-turn'}}
        raise AssertionError(method)


class PatrolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'records/patrol/patrol/timer.json'
        self.path.parent.mkdir(parents=True)
        self.data = {'main_thread': 'main', 'cycle_started_at': 'cycle', 'lifecycle': 'active',
                     'companies': {'公司': {'thread_id': 'worker'}}, 'enabled': True,
                     'transport': {'kind': 'codex_queue', 'codex': '/fake/codex'},
                     'interval_seconds': 1800, 'next_wake_at': (datetime.now().astimezone() - timedelta(seconds=1)).isoformat(),
                     'startup_probe': {'id': 'probe', 'status': 'pending'}}
        self.write(self.data)
        self.control = Control(self.path, 'main', 'cycle', self.root)
        self.text = '主 Agent 公司 main cycle 本次节点通知'

    def write(self, data):
        self.path.write_text(json.dumps(data))

    def test_invalid_turn_identity_before_and_after_dispatch(self):
        class InvalidTurn(FakeRPC):
            def call(self, method, params):
                result = super().call(method, params)
                if method == 'thread/turns/list':
                    result['data'][0]['id'] = ' '
                if method == 'turn/start':
                    result['turn']['id'] = None
                return result

        for status, expected, sends in [('active', 'not_sent', 0), ('idle', 'send_result_unknown', 1)]:
            with self.subTest(status=status):
                rpc = InvalidTurn(self.root, status=status)
                for _ in range(2):
                    result = notify(self.control, rpc, '公司', status, self.text + status)
                    self.assertEqual(result['state'], expected)
                self.assertEqual(sum(m.startswith('turn/') for m, _ in rpc.calls), sends)
                with self.assertRaises(ValueError):
                    readback(self.control, rpc, status)

    def test_owner_and_cycle_rejected_before_send(self):
        for key in ['main_thread', 'cycle_started_at']:
            with self.subTest(key=key):
                data = {**self.data, key: 'other'}
                self.write(data)
                rpc = FakeRPC(self.root)
                with self.assertRaises(ValueError):
                    notify(self.control, rpc, '公司', 'k', self.text)
                self.assertEqual(rpc.calls, [])

    def test_active_steer_and_duplicate_no_resend(self):
        rpc = FakeRPC(self.root)
        first = notify(self.control, rpc, '公司', 'k', self.text)
        self.assertEqual(first['state'], 'server_accepted_pending_receipt')
        calls = len(rpc.calls)
        self.assertEqual(notify(self.control, rpc, '公司', 'k', self.text), first)
        self.assertEqual(len(rpc.calls), calls)
        params = rpc.calls[-1][1]
        self.assertEqual(params['expectedTurnId'], 'turn')
        self.assertNotIn('model', params)
        with self.assertRaises(ValueError):
            notify(self.control, rpc, '公司', 'k', self.text + ' changed')
        with self.assertRaises(ValueError):
            notify(self.control, rpc, '公司', 'another-key', self.text)

    def test_unknown_send_not_retried(self):
        rpc = FakeRPC(self.root, error=True)
        self.assertEqual(notify(self.control, rpc, '公司', 'k', self.text)['state'], 'send_result_unknown')
        calls = len(rpc.calls)
        notify(self.control, rpc, '公司', 'k', self.text)
        self.assertEqual(len(rpc.calls), calls)

    def test_steer_timeout_reconciles_only_on_evidence_in_bound_turn(self):
        rpc = FakeRPC(self.root, error=True)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        rpc.pages = [{'data': []}, {'data': [{'turnId': 'turn', 'item': {
            'type': 'userMessage', 'id': 'actual', 'clientId': record['clientUserMessageId']}}]}]
        self.assertEqual(readback(self.control, rpc, 'k')['state'], 'send_result_unknown')
        received = readback(self.control, rpc, 'k')
        self.assertEqual(received['state'], 'received_pending_agent_confirmation')
        self.assertEqual(received['turn_id'], 'turn')
        self.assertFalse(received['readback']['agent_acknowledged'])
        self.assertEqual([p['turnId'] for m, p in rpc.calls if m == 'thread/items/list'], ['turn', 'turn'])
        self.assertEqual(sum(m == 'turn/steer' for m, _ in rpc.calls), 1)

    def test_start_timeout_does_not_guess_a_turn(self):
        rpc = FakeRPC(self.root, status='idle', error=True)
        notify(self.control, rpc, '公司', 'k', self.text)
        with self.assertRaisesRegex(ValueError, '目标轮次'):
            readback(self.control, rpc, 'k')
        self.assertFalse(any(m == 'thread/items/list' for m, _ in rpc.calls))

    def test_old_notice_not_reused_as_current_contact(self):
        rpc = FakeRPC(self.root)
        notify(self.control, rpc, '公司', 'k', self.text)
        self.control.update(lambda d: d.update(cycle_started_at='new-cycle'))
        next_control = Control(self.path, 'main', 'new-cycle', self.root)
        calls = len(rpc.calls)
        with self.assertRaises(ValueError):
            notify(next_control, rpc, '公司', 'k', self.text + ' new-cycle')
        with self.assertRaises(ValueError):
            readback(next_control, rpc, 'k')
        self.assertEqual(len(rpc.calls), calls)

    def test_other_project_and_not_loaded_never_sent(self):
        for status, root in [('active', self.root.parent), ('notLoaded', self.root)]:
            self.write(self.data)
            rpc = FakeRPC(root, status)
            result = notify(self.control, rpc, '公司', 'k', self.text)
            self.assertEqual(result['state'], 'not_sent')
            self.assertFalse(any(m in {'turn/steer', 'turn/start', 'thread/resume'} for m, _ in rpc.calls))

    def test_idle_notification_and_stopped_guard(self):
        rpc = FakeRPC(self.root, 'idle')
        with self.assertRaisesRegex(ValueError, '尚未停止'):
            notify(self.control, rpc, '公司', 'stop', self.text, 'stop')
        self.assertEqual(rpc.calls, [])
        self.assertNotIn('communications', self.control.read())
        self.assertEqual(notify(self.control, rpc, '公司', 'k', self.text)['turn_id'], 'next-turn')
        self.assertEqual(rpc.calls[-1][0], 'turn/start')
        self.write({**self.data, 'lifecycle': 'stopped'})
        with self.assertRaises(ValueError):
            notify(self.control, rpc, '公司', 'k', self.text)
        self.assertEqual(notify(self.control, rpc, '公司', 'stop', self.text, 'stop')['state'], 'server_accepted_pending_receipt')

    def test_wrong_turn_does_not_establish_receipt_or_supply_responses(self):
        rpc = FakeRPC(self.root)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        for item in (
            {'type': 'userMessage', 'id': 'm', 'clientId': record['clientUserMessageId']},
            {'type': 'userMessage', 'id': 'n', 'content': [{'type': 'text', 'text': record['text']}]},
            {'type': 'agentMessage', 'id': 'a', 'text': 'confirmed'},
        ):
            rpc.pages = [{'data': [], 'nextCursor': 'next'},
                         {'data': [{'turnId': 'another', 'item': item}]}]
            with self.assertRaisesRegex(ValueError, '轮次'):
                readback(self.control, rpc, 'k')
            self.assertEqual(self.control.read()['communications']['k'], record)

    def test_readback_paginates_and_does_not_infer_ack(self):
        rpc = FakeRPC(self.root)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        rpc.pages = [
            {'data': [{'turnId': 'turn', 'item': {'type': 'userMessage', 'id': 'other', 'content': [{'type': 'text', 'text': 'same cycle but different notice'}]}}], 'nextCursor': 'next'},
            {'data': [{'turnId': 'turn', 'item': {'type': 'userMessage', 'id': 'actual', 'clientId': record['clientUserMessageId']}}], 'nextCursor': None}]
        result = readback(self.control, rpc, 'k')
        self.assertEqual(result['state'], 'received_pending_agent_confirmation')
        self.assertEqual(result['readback']['pages_checked'], 2)
        self.assertFalse(result['readback']['agent_acknowledged'])

    def test_earlier_hit_committed_after_a_miss_preserves_the_positive_receipt(self):
        rpc = FakeRPC(self.root)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        rpc.pages = [{'data': [{'turnId': 'turn', 'item': {'type': 'userMessage', 'id': 'actual',
                     'clientId': record['clientUserMessageId']}}]}, {'data': []}]
        update = self.control.update
        def interleave(fn, stopped):
            with patch.object(self.control, 'update', update):
                readback(self.control, rpc, 'k')
            return update(fn, stopped)
        times = ['2026-10-26T12:00:01+08:00', '2026-10-26T12:00:02+08:00']
        with patch.object(self.control, 'update', interleave), patch('src.tasks.patrol.core.now', side_effect=times):
            result = readback(self.control, rpc, 'k')
        self.assertFalse(result['last_readback']['message_in_context'])
        self.assertEqual(result['readback']['item_id'], 'actual')
        self.assertEqual(result['state'], 'received_pending_agent_confirmation')

    def test_readback_preserves_actual_manual_confirmation(self):
        rpc = FakeRPC(self.root)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        def confirm(data):
            data['communications']['k'].update(state='agent_confirmed', readback={'agent_acknowledged': True})
        self.control.update(confirm)
        rpc.pages = [{'data': [{'turnId': 'turn', 'item': {'type': 'userMessage', 'id': 'actual', 'clientId': record['clientUserMessageId']}}], 'nextCursor': None}]
        result = readback(self.control, rpc, 'k')
        self.assertEqual(result['state'], 'agent_confirmed')
        self.assertTrue(result['readback']['agent_acknowledged'])

    def test_readback_union_types_and_exact_text_match(self):
        rpc = FakeRPC(self.root)
        notify(self.control, rpc, '公司', 'k', self.text)
        rpc.pages = [
            {'data': [{'turnId': 'turn', 'item': {'type': 'reasoning', 'id': 'reasoning', 'content': ['Reasoning text'], 'summary': []}},
                      {'turnId': 'turn', 'item': {'type': 'commandExecution', 'id': 'cmd', 'aggregatedOutput': 'output'}}], 'nextCursor': 'next'},
            {'data': [{'turnId': 'turn', 'item': {'type': 'userMessage', 'id': 'actual', 'content': [{'type': 'text', 'text': self.text}]}}]}]
        result = readback(self.control, rpc, 'k')
        self.assertEqual(result['state'], 'received_pending_agent_confirmation')
        self.assertEqual(result['readback']['pages_checked'], 2)

    def test_conflicting_id_or_ambiguous_text_cannot_confirm_receipt(self):
        rpc = FakeRPC(self.root)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        def message(identity, client=None):
            return {'turnId': 'turn', 'item': dict(type='userMessage', id=identity, clientId=client,
                                                   content=[dict(type='text', text=self.text)])}
        for rows in ([message('conflict', 'different')], [message('a'), message('b')]):
            rpc.pages = [{'data': rows}]
            result = readback(self.control, rpc, 'k')
            self.assertFalse(result['readback']['message_in_context'])
        rpc.pages = [{'data': [message('same')], 'nextCursor': 'next'},
                     {'data': [message('exact', record['clientUserMessageId'])]}]
        result = readback(self.control, rpc, 'k')
        self.assertEqual(result['readback']['item_id'], 'exact')
        self.assertFalse(result['readback']['agent_acknowledged'])

    def test_readback_preserves_concurrent_confirmation(self):
        rpc = FakeRPC(self.root)
        record = notify(self.control, rpc, '公司', 'k', self.text)
        outer = self
        class Concurrent(FakeRPC):
            def call(self, method, params):
                if method == 'thread/items/list':
                    outer.control.update(lambda d: d['communications']['k'].update(
                        state='agent_confirmed', readback={'agent_acknowledged': True, 'ack_evidence': 'actual node'}))
                    return {'data': [{'turnId': 'turn', 'item': {'type': 'userMessage', 'id': 'actual', 'clientId': record['clientUserMessageId']}}]}
                return super().call(method, params)
        result = readback(self.control, Concurrent(self.root), 'k')
        self.assertEqual(result['state'], 'agent_confirmed')
        self.assertTrue(result['readback']['agent_acknowledged'])
        self.assertEqual(result['readback']['ack_evidence'], 'actual node')

    def test_notify_preserves_concurrent_confirmation(self):
        outer = self
        class Concurrent(FakeRPC):
            def call(self, method, params):
                result = super().call(method, params)
                if method == 'turn/steer':
                    outer.control.update(lambda d: d['communications']['k'].update(
                        state='agent_confirmed', readback={'agent_acknowledged': True, 'ack_evidence': 'actual node'}))
                return result
        result = notify(self.control, Concurrent(self.root), '公司', 'k', self.text)
        self.assertEqual(result['state'], 'agent_confirmed')
        self.assertEqual(result['readback']['ack_evidence'], 'actual node')
        self.assertEqual(result['response'], {'turnId': 'turn'})

    def test_owner_handoff_and_stop_use_common_control_lock(self):
        for change in [{'main_thread': 'next', 'cycle_started_at': 'next-cycle'}, {'lifecycle': 'stopped', 'enabled': False}]:
            with self.subTest(change=change):
                self.write(self.data)
                started, finished = threading.Event(), threading.Event()
                errors = []
                def transition():
                    try:
                        with (self.root / 'records/patrol/patrol_owner.lock').open('a') as handle:
                            lock_ex(handle)
                            started.set()
                            self.control.update(lambda d: d.update(change))
                    except Exception as exc:
                        errors.append(exc)
                    finally:
                        finished.set()
                writer = threading.Thread(target=transition)
                def worker_update(current):
                    writer.start()
                    self.assertTrue(started.wait(2))
                    self.assertFalse(finished.wait(0.05))
                    current['worker_evidence'] = 'saved before transition'
                self.control.update(worker_update)
                writer.join(2)
                self.assertFalse(writer.is_alive())
                self.assertEqual(errors, [])
                latest = json.loads(self.path.read_text())
                self.assertEqual(latest['worker_evidence'], 'saved before transition')
                for key, value in change.items():
                    self.assertEqual(latest[key], value)
                with self.assertRaises(ValueError):
                    self.control.update(lambda d: d.update(lifecycle='active'))

    def test_superseding_cycle_keeps_send_receipt(self):
        outer = self
        class Superseded(FakeRPC):
            def call(self, method, params):
                result = super().call(method, params)
                if method == 'turn/steer':
                    outer.write({**outer.data, 'cycle_started_at': 'next'})
                return result
        result = notify(self.control, Superseded(self.root), '公司', 'k', self.text)
        self.assertTrue(result['control_update_deferred'])
        self.assertTrue(Path(result['receipt_path']).exists())
        self.assertEqual(json.loads(self.path.read_text())['cycle_started_at'], 'next')

    def test_reminder_only_queues_to_owner(self):
        with patch('src.tasks.patrol.reminder.subprocess.run') as proc:
            proc.return_value = subprocess.CompletedProcess([], 0, 'queued', '')
            send_due(self.control, self.data)
            argv = proc.call_args.args[0]
            self.assertEqual(argv[:4], ['/fake/codex', 'queue', '--thread', 'main'])
            self.assertEqual(argv[-1], '--resume')
        data = self.control.read()
        self.assertEqual(data['startup_probe']['status'], 'queued_awaiting_receipt')
        self.assertNotIn('last_reminder_received', data)
        self.assertNotIn('last_patrol_completed', data)

    def test_stop_and_stale_cycle_send_nothing(self):
        for key, val in [('enabled', False), ('lifecycle', 'stopped'), ('cycle_started_at', 'new')]:
            with self.subTest(key=key):
                self.write({**self.data, key: val})
                with patch('src.tasks.patrol.reminder.subprocess.run') as proc:
                    self.assertIsNone(send_due(self.control, self.data))
                    proc.assert_not_called()

    def test_failed_send_health_and_no_tight_retry(self):
        def failure(*args):
            raise TimeoutError('queue failure')
        send_due(self.control, self.data, failure)
        data = self.control.read()
        self.assertEqual(data['reminder_health']['state'], 'send_result_unknown')
        self.assertNotIn('last_enqueued', data)
        self.assertEqual(data['startup_probe']['status'], 'send_result_unknown')
        self.assertIsNone(data['next_wake_at'])
        with patch('src.tasks.patrol.reminder.subprocess.run') as proc:
            send_due(self.control, data)
            proc.assert_not_called()

    def test_reminder_crash_after_acceptance_never_resends(self):
        sent = []
        def crash(*args):
            sent.append(args[2])
            raise SystemExit('after queue acceptance, before local receipt')
        with self.assertRaises(SystemExit):
            send_due(self.control, self.data, crash)
        self.assertEqual(self.control.read()['reminder_delivery']['state'], 'sending')
        send_due(self.control, self.control.read(), crash)
        latest = self.control.read()
        self.assertEqual(len(sent), 1)
        self.assertEqual(latest['reminder_delivery']['state'], 'send_result_unknown')
        self.assertEqual(latest['reminder_delivery']['wake_id'], 'probe')
        self.assertEqual(latest['lifecycle'], 'active')
        self.assertIsNone(latest['next_wake_at'])

    def test_reminder_crash_after_log_before_control_never_resends(self):
        original_update = self.control.update
        updates = 0
        sent = []
        def accepted(*args):
            sent.append(args[2])
            return subprocess.CompletedProcess([], 0, 'queued', '')
        def failing_update(*args, **kwargs):
            nonlocal updates
            updates += 1
            if updates == 2:
                raise OSError('control storage failure after log')
            return original_update(*args, **kwargs)
        with patch.object(self.control, 'update', side_effect=failing_update):
            with self.assertRaises(OSError):
                send_due(self.control, self.data, accepted)
        self.assertTrue((self.path.parent / 'wake.jsonl').exists())
        send_due(self.control, self.control.read(), accepted)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.control.read()['reminder_delivery']['state'], 'send_result_unknown')

    def test_old_reminder_result_cannot_overwrite_new_cycle(self):
        def supersede(*args):
            self.control.update(lambda d: d.update(cycle_started_at='next-cycle', next_wake_at='2030-01-01T00:00:00+08:00'))
            return subprocess.CompletedProcess([], 0, 'queued', '')
        send_due(self.control, self.data, supersede)
        latest = json.loads(self.path.read_text())
        self.assertEqual(latest['cycle_started_at'], 'next-cycle')
        self.assertEqual(latest['next_wake_at'], '2030-01-01T00:00:00+08:00')
        self.assertNotIn('last_enqueued', latest)
        self.assertTrue((self.path.parent / 'wake.jsonl').exists())

    def test_stop_during_send_not_overwritten(self):
        def stop(*args):
            self.write({**self.data, 'lifecycle': 'stopped', 'enabled': False, 'next_wake_at': None})
            return subprocess.CompletedProcess([], 0, 'queued', '')
        send_due(self.control, self.data, stop)
        data = json.loads(self.path.read_text())
        self.assertFalse(data['enabled'])
        self.assertIsNone(data['next_wake_at'])
        self.assertTrue((self.path.parent / 'wake.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
