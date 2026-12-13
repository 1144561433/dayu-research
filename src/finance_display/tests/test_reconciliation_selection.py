"""Producer decisions survive publication and restart; all financial data are fictional."""
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from ..reader import PublishedCompany, publication
from .fixtures import dump, fixture, publish_fixture, uid


class ReconciliationSelectionTests(unittest.TestCase):
    def test_published_decision_blocks_other_representation_without_rejudging(self):
        with tempfile.TemporaryDirectory() as directory:
            plan, data = fixture(Path(directory), 2026, 2026)
            metric = next(m for m in plan['metrics'] if m['id'] == 'parent_equity')
            binding = deepcopy(metric['bindings']['2026Q3'])
            raw_path = data / 'TEST/fictional.json'
            notes_path = data / 'reading_notes/TEST.json'
            packet = json.loads(raw_path.read_text())
            selected = next(x for x in packet['records'] if x['id'] == binding['record_id'])
            rejected = deepcopy(selected)
            rejected['id'] = uid('data', 990001)
            rejected['value'] = {'kind': 'decimal', 'raw': '-2002', 'decimal': '-2002'}
            rejected['context']['source_notes'] = ['虚构同申报另一表示，与已核权益桥不符。']
            packet['records'].append(rejected)
            tx = publication.begin(data, 'TEST', publication.snapshot(data, 'TEST'),
                                   'synthetic approval; never a real company authorization')
            dump(raw_path, packet)
            notes = json.loads(notes_path.read_text())
            note = {
                'id': 'fictional-equity-reconciliation',
                'category': '有重大影响的未解释披露差异',
                'record_ids': [selected['id'], rejected['id']], 'source_ids': [],
                'summary': '虚构正文余额2002与另一表示-2002不同，原因仍未解释。',
                'scope': '仅虚构主体2026Q3期末普通股权益余额，同一申报及单位。',
                'basis': [{'kind': 'company_disclosure',
                           'text': '虚构同申报披露期初3002、变动-1000、期末2002，另一表示为-2002。',
                           'reference': 'fictional source, not real financial evidence'},
                          {'kind': 'review_conclusion',
                           'text': '虚构审核：期初3002减变动1000=期末2002，采用正文；-2002不勾稽。',
                           'reference': 'fictional source equity bridge, not real financial evidence'}],
                'selection': {'kind': 'reconciliation',
                              'preferred_record_ids': [selected['id']],
                              'explanation': '已核虚构勾稽裁决；不含用户逐项选值。'},
            }
            notes['notes'].append(note)
            for source in notes['covered_sources']:
                if source['source_id'] == packet['source']['id']:
                    source['content_sha256'] = hashlib.sha256(raw_path.read_bytes()).hexdigest()
            dump(notes_path, notes)
            publish_fixture(data, 'TEST', tx['transaction_id'], publication.snapshot(data, 'TEST'),
                            {key: 'synthetic checked fixture, not real audit'
                             for key in ('forward', 'reverse', 'data_only')})
            before = {p: p.read_bytes() for p in data.rglob('*.json')}
            # Fresh constructor consumes only the persisted, published decision.
            reader = PublishedCompany(data, 'TEST', plan['as_of'], plan['timezone'], plan['source_roles'])
            period = plan['calendars']['Q'][-1]
            result = reader.read(binding, period, unit='money', currency='USD', kind='stock')
            self.assertEqual(result.value, Decimal('2002'))
            self.assertIn(note, result.notes)
            wrong = dict(binding, record_id=rejected['id'])
            blocked = reader.read(wrong, period, unit='money', currency='USD', kind='stock')
            self.assertIsNone(blocked.value)
            self.assertEqual(blocked.reason, 'selection_conflict')
            self.assertNotIn('用户选值', blocked.detail)
            reader.assert_current()
            self.assertEqual(before, {p: p.read_bytes() for p in data.rglob('*.json')})
            self.assertEqual(2, sum(r['id'] in note['record_ids'] for r in packet['records']))


if __name__ == '__main__':
    unittest.main()
