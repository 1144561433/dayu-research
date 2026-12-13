import unittest

from test_ledger import A, THREAD, due, ledger, receipt, reserve


class CancelledRunTests(unittest.TestCase):
    def prepare(self, bound=True):
        state = ledger.request_manual(due(), A, 'manual1', '2026-10-26T20:00:00+08:00', scope="whole")
        state, manifest = reserve(state)
        if bound:
            state = ledger.bind(state, 'a1', manifest['expected_child_agent_id'])
        state = ledger.observe(state, '2026-10-26T21:00:00+08:00')
        state = ledger.request_manual(state, A, 'manual2', '2026-10-26T21:01:00+08:00', scope="whole")
        params = dict(run_id='a1', child_agent_id=manifest['expected_child_agent_id'],
                      manifest_sha256=manifest['manifest_sha256'], now='2026-10-26T21:02:00+08:00',
                      user_instruction='User message: terminate this round only',
                      evidence=['audit/identity-stop-and-side-effects.json'], completed_scope='无',
                      cancelled_scope='本轮剩余范围', child_stopped=True, side_effects_resolved=True)
        return state, manifest, params

    def test_cancelled_round_releases_mutex_without_completing_or_replaying_it(self):
        state, manifest, params = self.prepare()
        pending = state['parallel']['tasks'][A]['pending']
        result = ledger.close_cancelled(state, **params)
        self.assertEqual(state['rules'], result['rules'])
        self.assertEqual(pending, result['parallel']['tasks'][A]['pending'])
        self.assertIsNone(result['parallel']['tasks'][A]['active_run'])
        self.assertEqual('cancelled', result['parallel']['manual_requests']['manual1']['status'])
        self.assertEqual('pending', result['parallel']['manual_requests']['manual2']['status'])
        self.assertNotIn('receipt', result['parallel']['runs']['a1'])
        self.assertEqual(result, ledger.close_cancelled(result, **params))
        resumed, next_manifest = ledger.reserve(result, A, '2026-10-26T21:03:00+08:00', '# next', '/root', 'orch/runs', 'a2')
        self.assertEqual(['manual2'], [r['request_id'] for r in next_manifest['manual_requests']])
        self.assertEqual(['2026-10-26T21:00:00+08:00'], [v['first'] for v in next_manifest['coverage'].values()])
        with self.assertRaisesRegex(ValueError, '迟到'):
            ledger.accept(result, receipt(manifest))
        with self.assertRaisesRegex(ValueError, '重新绑定'):
            ledger.bind(result, 'a1', manifest['expected_child_agent_id'])
        self.assertEqual(result, ledger.recovery_required(result, 'a1', 'stale wake'))

    def test_unresolved_or_wrong_identity_keeps_original_state(self):
        state, manifest, params = self.prepare()
        for changes in ({'side_effects_resolved': False}, {'child_stopped': False},
                        {'child_agent_id': '/wrong'}, {'manifest_sha256': 'wrong'}, {'user_instruction': ''}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                ledger.close_cancelled(state, **{**params, **changes})
        self.assertEqual('a1', state['parallel']['tasks'][A]['active_run'])
        self.assertEqual('reserved', state['parallel']['manual_requests']['manual1']['status'])

    def test_never_created_run_can_close_without_fabricating_child_identity(self):
        state, manifest, params = self.prepare(bound=False)
        params.update(child_agent_id=None, child_stopped=False, child_not_created=True)
        result = ledger.close_cancelled(state, **params)
        self.assertEqual(state['rules'], result['rules'])
        run = result['parallel']['runs']['a1']
        self.assertIsNone(run['child_agent_id'])
        self.assertEqual('cancelled', run['status'])
        self.assertNotIn('receipt', run)
        self.assertTrue(run['cancellation']['child_not_created'])
        self.assertEqual(result, ledger.close_cancelled(result, **params))
        _, following = ledger.reserve(result, A, '2026-10-26T21:03:00+08:00', '# next', '/root', 'orch/runs', 'a2')
        self.assertEqual(['manual2'], [r['request_id'] for r in following['manual_requests']])
        self.assertEqual(['2026-10-26T21:00:00+08:00'], [v['first'] for v in following['coverage'].values()])

    def test_unbound_or_unknown_spawn_is_not_proof_of_never_created(self):
        state, _, params = self.prepare(bound=False)
        state = ledger.recovery_required(state, 'a1', 'spawn outcome unknown')
        with self.assertRaises(ValueError):
            ledger.close_cancelled(state, **{**params, 'child_agent_id': None, 'child_stopped': False})
        bound, _, bound_params = self.prepare()
        with self.assertRaises(ValueError):
            ledger.close_cancelled(bound, **{**bound_params, 'child_agent_id': None,
                                             'child_stopped': False, 'child_not_created': True})


if __name__ == '__main__':
    unittest.main()
