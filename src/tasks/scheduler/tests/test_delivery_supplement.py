import contextlib
import copy
import io
from pathlib import Path
import tempfile
import unittest

from test_ledger import A, THREAD, due, ledger, receipt, reserve


class DeliverySupplementTests(unittest.TestCase):
    def prepare(self, accepted=True):
        state, manifest = reserve(due())
        state = ledger.bind(state, 'a1', manifest['expected_child_agent_id'])
        result = receipt(manifest)
        if accepted:
            state = ledger.accept(state, result)
            state = ledger.stop(state, '2026-10-26T20:30:00+08:00')
        params = dict(run_id='a1', receipt_sha256=ledger.digest(result), supplement_id='notification-omission',
            declaration={'action': 'notify_fixture', 'business_run_id': 'synthetic-business'},
            now='2026-10-26T20:31:00+08:00', authorization='synthetic existing user instruction',
            evidence=['synthetic/checked-no-prior-side-effect.json'], reason='verified omitted declaration')
        return state, result, params

    def test_empty_receipt_supplement_reuses_deliveries_without_restarting_stopped_wait(self):
        state, original, params = self.prepare()
        before_rules = copy.deepcopy(state['parallel']['rules'])
        before_run = copy.deepcopy(state['parallel']['runs']['a1'])
        self.assertIsNone(ledger.next_wake(state, params['now']))
        updated = ledger.supplement_delivery(state, **params)
        steps = ledger.unfinished_deliveries(updated)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]['status'], 'pending')
        self.assertIsNone(ledger.next_wake(updated, params['now']))
        self.assertEqual(updated['status'], 'stopped')
        self.assertEqual(updated['parallel']['rules'], before_rules)
        run = updated['parallel']['runs']['a1']
        for field in ('status', 'manifest', 'receipt', 'receipt_sha256'):
            self.assertEqual(run[field], before_run[field])
        self.assertEqual(updated, ledger.supplement_delivery(updated, **{**params, 'now': '2026-10-26T20:32:00+08:00'}))
        delivery_id = steps[0]['delivery_id']
        updated = ledger.record_delivery(updated, 'a1', delivery_id, 'unknown', params['now'], ['synthetic/intent'], 'before action')
        self.assertEqual(updated, ledger.supplement_delivery(updated, **params))
        self.assertEqual(ledger.unfinished_deliveries(updated)[0]['status'], 'unknown')
        self.assertIsNone(ledger.next_wake(updated, params['now']))
        updated = ledger.record_delivery(updated, 'a1', delivery_id, 'completed', params['now'], ['synthetic/receipt'],
                                         'confirmed original task return', task_result={'status': 'submitted', 'delivery_confirmed': False})
        self.assertEqual(updated, ledger.supplement_delivery(updated, **params))
        self.assertEqual(ledger.unfinished_deliveries(updated), [])
        self.assertIsNone(ledger.next_wake(updated, params['now']))
        self.assertEqual(updated['parallel']['runs']['a1']['receipt'], original)

    def test_conflict_wrong_receipt_invalid_evidence_and_cancelled_run_rejected(self):
        state, _, params = self.prepare()
        updated = ledger.supplement_delivery(state, **params)
        for changed in ({'declaration': {'action': 'different'}}, {'receipt_sha256': 'wrong'},
                        {'authorization': ''}, {'evidence': []}, {'reason': ''}, {'supplement_id': '../escape'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                ledger.supplement_delivery(updated, **{**params, **changed})
        with self.assertRaises(ValueError):
            ledger.supplement_delivery(updated, **{**params, 'supplement_id': 'another-id'})
        unaccepted, _, params = self.prepare(accepted=False)
        with self.assertRaises(ValueError):
            ledger.supplement_delivery(unaccepted, **params)
        run = unaccepted['parallel']['runs']['a1']
        cancelled = ledger.close_cancelled(unaccepted, 'a1', run['child_agent_id'], run['manifest']['manifest_sha256'],
            params['now'], 'synthetic explicit termination', ['synthetic/stop-evidence'], '无', 'remaining scope',
            child_stopped=True, side_effects_resolved=True)
        with self.assertRaises(ValueError):
            ledger.supplement_delivery(cancelled, **params)

    def test_cli_owner_and_atomic_accept_with_supplement_preserve_receipt_bytes(self):
        state, original, params = self.prepare(accepted=False)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state_path, receipt_path, input_path = [root / name for name in ('state.json', 'receipt.json', 'input.json')]
            ledger.write_json(state_path, state)
            ledger.write_json(receipt_path, original, exclusive=True)
            original_bytes = receipt_path.read_bytes()
            supplement = {k: v for k, v in params.items() if k not in ('run_id', 'receipt_sha256')}
            def invoke(operation, payload, owner=THREAD, expected_hash=None):
                ledger.write_json(input_path, {'expected_state_sha256': expected_hash or ledger.digest(ledger.read_json(state_path)), **payload})
                with contextlib.redirect_stdout(io.StringIO()):
                    ledger.main([operation, '--state', str(state_path), '--thread-id', owner, '--input', str(input_path)])
            payload = {'receipt_path': str(receipt_path), 'supplements': [supplement]}
            before = state_path.read_bytes()
            with self.assertRaises(ValueError):
                invoke('accept', payload, owner='wrong-owner')
            with self.assertRaises(ValueError):
                invoke('accept', {**payload, 'supplements': [{**supplement, 'authorization': ''}]})
            with self.assertRaises(ValueError):
                invoke('accept', {**payload, 'supplements': [supplement,
                    {**supplement, 'supplement_id': 'second', 'authorization': ''}]})
            self.assertEqual(state_path.read_bytes(), before)
            invoke('accept', payload)
            once = state_path.read_bytes()
            self.assertEqual(len(ledger.unfinished_deliveries(ledger.read_json(state_path))), 1)
            invoke('accept', payload)
            self.assertEqual(state_path.read_bytes(), once)
            invoke('supplement-delivery', params)
            self.assertEqual(state_path.read_bytes(), once)
            with self.assertRaises(ValueError):
                invoke('supplement-delivery', params, owner='wrong-owner')
            with self.assertRaisesRegex(ValueError, 'state 哈希不符'):
                invoke('supplement-delivery', params, expected_hash=ledger.digest(state))
            self.assertEqual(state_path.read_bytes(), once)
            self.assertEqual(receipt_path.read_bytes(), original_bytes)


if __name__ == '__main__':
    unittest.main()
