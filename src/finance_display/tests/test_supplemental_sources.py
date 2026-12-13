"""Formal supplemental evidence, using only isolated fictional published data."""
import json
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from ..reader import PublishedCompany, publication
from .fixtures import publish_fixture
from .fixtures import fixture, dump, uid


class SupplementalSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plan, self.data = fixture(self.root, 2025, 2026)
        self.sid, self.aid = uid('source', 9000), uid('adjustment', 9001)
        metric = next(m for m in self.plan['metrics'] if m['id'] == 'revenue')
        self.binding = deepcopy(metric['bindings']['2026Q3'])
        self.binding['normalized'] = {'coverage': 'complete', 'basis': '虚构完整核定',
                                     'adjustments': [{'id': self.aid, 'effect_key': 'supplement'}], 'omitted': {}}
        self.source = {'source_id': self.sid, 'name': '虚构补充说明（名称中的日期不作证据）',
                       'locator': '虚构说明第一节', 'quote': '虚构一次性收入10',
                       'availability': {'public_by': '2026-11-06', 'basis': '虚构已核公开说明',
                                        'reference': 'https://example.invalid/publication-evidence'}}

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, source, raw_evidence=None):
        tx = publication.begin(self.data, 'TEST', publication.snapshot(self.data, 'TEST'), '合成测试授权')
        path = self.data / 'normalize/TEST.json'
        package = json.loads(path.read_text())
        package['records'] = [{'id': self.aid, 'item': '虚构一次性收入',
            'period': {'label': '2026Q3', 'basis': 'single_quarter', 'start': '2026-07-01', 'end': '2026-09-30'},
            'adjust': True, 'fact_status': 'complete', 'target_record_id': self.binding['record_id'],
            'amount': {'value': '10', 'unit': 'USD', 'currency': 'USD', 'scale': '1', 'origin': 'source'},
            'direction': 'subtract', 'sources': [source], 'note': '虚构已审核判断', 'review_ref': 'fictional-review'}]
        dump(path, package)
        if raw_evidence is not None:
            dump(self.data / 'TEST/evidence.json', raw_evidence)
            self.plan['source_roles'][self.sid] = {'role': 'excluded', 'basis': '合成仅作调整证据'}
        publish_fixture(self.data, 'TEST', tx['transaction_id'], publication.snapshot(self.data, 'TEST'),
                            {k: '合成测试非真实审核' for k in ('forward', 'reverse', 'data_only')})

    def read(self):
        reader = PublishedCompany(self.data, 'TEST', self.plan['as_of'], self.plan['timezone'], self.plan['source_roles'])
        return reader.read(self.binding, self.plan['calendars']['Q'][-1], unit='money', currency='USD', kind='flow')

    def test_supplement_without_raw_uses_published_evidence_and_preserves_it(self):
        self.publish(self.source)
        before = {p: p.read_bytes() for p in self.data.rglob('*.json')}
        cell = self.read()
        self.assertEqual(cell.value, Decimal('996'))
        note = next(n for n in cell.notes if n['kind'] == 'normalize')
        self.assertEqual(note['record']['sources'], [self.source])
        self.assertEqual({p: p.read_bytes() for p in self.data.rglob('*.json')}, before)
        self.assertEqual(len(list((self.data / 'TEST').glob('*.json'))), 1)

    def test_normalization_never_changes_the_callers_reported_cell(self):
        binding = {k:v for k,v in self.binding.items() if k != 'normalized'}
        for day in ('2026-11-06','2026-11-07'):
            self.source['availability']['public_by'] = day
            self.publish(self.source)
            reader = PublishedCompany(self.data, 'TEST', self.plan['as_of'], self.plan['timezone'], self.plan['source_roles'])
            cell = reader.read(binding, self.plan['calendars']['Q'][-1], unit='money', currency='USD', kind='flow')
            before = deepcopy(cell)
            reader.normalize(cell, reader.records[binding['record_id']][0], self.binding['normalized'])
            self.assertEqual(cell, before)

    def test_absent_and_future_evidence_remain_gaps(self):
        absent = {k: v for k, v in self.source.items() if k != 'availability'}
        absent['name'] = '虚构早期说明：2020-01-01，名称不能充当公开时间证据'
        future = deepcopy(self.source)
        future['availability']['public_by'] = '2026-11-07'
        for source in (absent, future):
            with self.subTest(source=source):
                self.publish(source)
                cell = self.read()
                self.assertIsNone(cell.value)
                self.assertEqual(cell.reason, 'normalize_gap')

    def test_timestamp_cutoff_is_in_task_timezone(self):
        for stamp, expected in [('2026-11-06T15:59:59Z', Decimal('996')),
                                ('2026-11-06t16:00:00z', None),
                                ('2026-11-06T23:59:59+08:00', Decimal('996'))]:
            with self.subTest(stamp=stamp):
                source = deepcopy(self.source)
                source['availability']['public_by'] = stamp
                self.publish(source)
                cell = self.read()
                self.assertEqual(cell.value, expected)
                self.assertEqual(cell.reason, 'normalize_gap' if expected is None else None)

    def test_raw_date_has_priority_over_supplemental_metadata(self):
        packet = json.loads((self.data / 'TEST/fictional.json').read_text())
        packet['source']['id'] = self.sid
        packet['records'] = [deepcopy(packet['records'][0])]
        packet['records'][0]['id'] = uid('data', 99000)
        for raw_day, supplemental_day, expected in [
                ('2026-11-07', '2020-01-01', None),
                (None, '2020-01-01', None),
                ('2026-11-05', '2099-01-01', Decimal('996'))]:
            with self.subTest(raw_day=raw_day):
                packet['source']['published_at'] = raw_day
                source = deepcopy(self.source)
                source['availability']['public_by'] = supplemental_day
                self.publish(source, packet)
                cell = self.read()
                self.assertEqual(cell.value, expected)
                self.assertEqual(cell.reason, 'normalize_gap' if expected is None else None)
