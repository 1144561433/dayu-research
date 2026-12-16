"""Exercise direct EPS decisions through the reader on fictional records."""
import unittest
from decimal import Decimal

from ..reader import PublishedCompany
from .fixtures import uid


class PerShareNormalizeTests(unittest.TestCase):
    def setUp(self):
        r = self.reader = object.__new__(PublishedCompany)
        r.timezone, r.as_of = 'Asia/Shanghai', '2026-12-15'
        rid, sid, aid = uid('data', 1), uid('source', 2), uid('adjustment', 3)
        self.period = {'start': '2025-01-01', 'end': '2025-03-31', 'label': '2025Q1'}
        self.context = dict(unit='USD/shares', currency='USD', scale='1', period=self.period)
        source = dict(id=sid, published_at='2025-04-15')
        record = dict(id=rid, label='Diluted EPS', origin='source', context=self.context,
                      value=dict(kind='decimal', raw='0.90', decimal='0.90'))
        r.records, r.paths = {rid: (record, source)}, {sid: 'fixture.json'}
        r.packets, r.reported = {sid: dict(source=source)}, {sid}
        self.binding = dict(record_id=rid, measure='per_share', reflected_event_ids=[])
        split = dict(id='split', new_shares=3, old_shares=1, effective_date='2025-07-01')
        basis = dict(coverage_start='2025-01-01', coverage_end=r.as_of, known_by=r.as_of,
                     security_id='TEST', bindings=[self.binding], events=[split])
        r.notes_errors = []
        r.notes = dict(notes=[dict(id='split_note', record_ids=[rid], source_ids=[], share_basis=basis)])
        r.normalize_subject = 'TEST'
        self.amount = dict(unit='USD/shares', currency='USD', scale='0.01', value='6')
        self.adjustment = dict(id=aid, target_record_id=rid, period=dict(self.period, basis='single_quarter'),
                               item='Special item', adjust=True, fact_status='gap', amount=self.amount,
                               direction='add', sources=[dict(source_id=sid)], note='Direct EPS component',
                               execution=dict(status='partial', reason='unallocated', detail='Tax not split'))
        r.adjustments = {aid: self.adjustment}
        decision = dict(coverage='complete', basis='Test EPS', omitted={},
                        adjustments=[dict(id=aid, effect_key='special')])
        self.request = dict(record_id=rid, selection_basis='Current quarter', comparability='Diluted EPS',
                            normalized=decision, share_basis='original')

    def read(self, unit='per_share'):
        return self.reader.read(self.request, self.period, unit=unit, currency='USD', kind='per_share')

    def test_direct_partial_preserves_tax_limitation(self):
        cell = self.read()
        self.assertEqual(cell.value, Decimal('0.96'))
        decision = cell.normalization_reads[0]['decisions'][0]
        self.assertEqual(decision['treatment'], 'partial')
        self.assertEqual(decision['limitation'], 'Tax not split')
        self.assertEqual(Decimal(decision['applied_delta']), Decimal('0.06'))

    def test_split_is_applied_to_base_and_delta_once(self):
        self.request['share_basis'] = 'unified'
        self.adjustment['direction'] = 'subtract'
        cell = self.read()
        self.assertEqual(cell.value, Decimal('0.28'))
        self.assertEqual(cell.effect_amounts['special'], Decimal('-0.02'))
        self.binding['reflected_event_ids'] = ['split']
        self.assertEqual(self.read().value, Decimal('0.84'))
        self.binding['reflected_event_ids'] = None
        self.assertEqual(self.read().reason, 'share_basis_gap')

    def test_mixed_units_or_currencies_are_rejected(self):
        with self.assertRaises(ValueError):
            self.read('money')
        self.amount['currency'] = 'EUR'
        with self.assertRaises(ValueError):
            self.read()
        self.amount.update(currency='USD', unit='USD')
        with self.assertRaises(ValueError):
            self.read()
        self.context['unit'] = 'USD'
        with self.assertRaises(ValueError):
            self.read()
