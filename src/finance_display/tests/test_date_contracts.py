"""Accepted date encodings retain the same cutoff and target semantics."""
from copy import deepcopy
from decimal import Decimal
import tempfile
import unittest

from ..reader import PublishedCompany, financial, normalize_validator
from .fixtures import fixture, uid


class DateContractTests(unittest.TestCase):
    def test_nullable_raw_dates_match_the_same_normalize_target(self):
        for kind, metric_id, expected_value in (
                ('flow', 'revenue', '990'), ('stock', 'debt_including_leases', '790')):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                plan, data = fixture(tmp, first=2025, last=2025)
                reader = PublishedCompany(data, 'TEST', plan['as_of'], plan['timezone'], plan['source_roles'])
                metric = next(m for m in plan['metrics'] if m['id'] == metric_id)
                binding = deepcopy(metric['bindings']['2025Q1'])
                record, source = reader.records[binding['record_id']]
                period = record['context']['period']
                adjustment = {
                    'id': uid('adjustment', 98765), 'item': '合成日期契约测试',
                    'target_record_id': record['id'],
                    'period': {**period, 'basis': 'instant' if kind == 'stock' else 'single_quarter'},
                    'adjust': True, 'fact_status': 'complete', 'direction': 'subtract',
                    'amount': {'value': '10', 'unit': 'USD', 'scale': '1',
                               'currency': 'USD', 'origin': 'source'},
                    'sources': [{'source_id': source['id'], 'name': '合成来源',
                                 'locator': '合成附注', 'quote': '合成原文'}],
                    'note': '合成判断', 'review_ref': '合成审核依据'}
                packet = reader.packets[source['id']]
                norm = {'schema_version': '0.2.0', 'kind': 'normalize',
                        'subject': packet['subject'], 'records': [adjustment]}
                self.assertEqual([], normalize_validator.validate_package(norm))
                reader.adjustments[adjustment['id']] = adjustment
                binding['normalized'] = {'coverage': 'complete', 'basis': '合成完整覆盖',
                    'adjustments': [{'id': adjustment['id'], 'effect_key': 'synthetic'}], 'omitted': {}}
                expected = plan['calendars']['Q'][0]
                for explicit_null in (False, True):
                    if explicit_null:
                        period.update({'start': None, 'end': None} if kind == 'stock' else {'instant': None})
                    self.assertEqual([], financial.validate_bundles([('synthetic', packet)]))
                    cell = reader.read(binding, expected, kind=kind, unit='money', currency='USD')
                    self.assertEqual(cell.value, Decimal(expected_value))
                # Null equivalence must not relax actual period matching.
                adjustment['period']['instant' if kind == 'stock' else 'end'] = '2025-06-30'
                with self.assertRaisesRegex(ValueError, '实际期间/时点不一致'):
                    reader.read(binding, expected, kind=kind, unit='money', currency='USD')


if __name__ == '__main__':
    unittest.main()
