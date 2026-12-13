"""Fictional selection decisions: enforce alternatives without blocking components."""
import json
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from ..reader import PublishedCompany, publication
from .fixtures import fixture, dump, publish_fixture


class SelectionDecisionTests(unittest.TestCase):
    def check_decision(self, kind):
        with tempfile.TemporaryDirectory() as tmp:
            plan, data = fixture(tmp, 2025, 2025)
            bindings = {m['id']: deepcopy(m['bindings']['2025Q1']) for m in plan['metrics']}
            preferred = bindings['revenue']['record_id']
            rejected = bindings['gross_profit']['record_id']
            path = data / 'reading_notes/TEST.json'
            notes = json.loads(path.read_text())
            selection = {'preferred_record_ids': [preferred], 'explanation': '虚构选值，仅约束两个候选'}
            if kind is not None:
                selection['kind'] = kind
            basis = [{'kind': 'company_disclosure', 'text': '虚构原表，非真实财务数据', 'reference': 'fictional'},
                     {'kind': 'review_conclusion', 'text': '虚构勾稽：组成支持采用项', 'reference': 'fictional'}]
            if kind != 'reconciliation':
                basis.append({'kind': 'user_instruction', 'text': '虚构用户选值', 'reference': 'fictional'})
            notes['notes'].append({'id': 'selection-test', 'category': '其他使用限制',
                'record_ids': [preferred, rejected], 'source_ids': [], 'summary': '虚构两个候选的决定',
                'scope': '仅这两个候选；其他组成不在约束范围', 'basis': basis, 'selection': selection})
            tx = publication.begin(data, 'TEST', publication.snapshot(data, 'TEST'), 'fictional authorization')
            dump(path, notes)
            publish_fixture(data, 'TEST', tx['transaction_id'], publication.snapshot(data, 'TEST'),
                            {k: 'fictional checks' for k in ('forward', 'reverse', 'data_only')})
            reader = PublishedCompany(data, 'TEST', plan['as_of'], plan['timezone'], plan['source_roles'])
            expected = plan['calendars']['Q'][0]
            results = {name: reader.read(bindings[name], expected, unit='money', currency='USD', kind='flow')
                       for name in ['revenue', 'gross_profit', 'operating_profit', 'parent_net_income']}
            self.assertEqual(results['revenue'].value, Decimal('1000'))
            self.assertEqual(results['gross_profit'].reason, 'selection_conflict')
            self.assertIn('勾稽裁决' if kind == 'reconciliation' else '用户选值', results['gross_profit'].detail)
            self.assertEqual(results['operating_profit'].value, Decimal('300'))
            self.assertEqual(results['parent_net_income'].value, Decimal('200'))

    def test_reconciliation_constrains_only_alternatives(self):
        self.check_decision('reconciliation')

    def test_user_selection_is_compatible_with_implicit_legacy_kind(self):
        self.check_decision(None)
        self.check_decision('user_selection')


if __name__ == '__main__':
    unittest.main()
