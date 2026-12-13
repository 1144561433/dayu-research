from datetime import date
from types import SimpleNamespace
import unittest

from src.finance_display.current import validate
from src.finance_display.display_units import assign
from src.finance_display.fixed_table import Table
from src.finance_display.statement_units import latest_units


class StatementUnitsTests(unittest.TestCase):
    def test_text_scale_is_not_a_display_multiplier(self):
        packet = self.packet('quarterly report', ['millions', '1000', '1000'])
        reader = SimpleNamespace(reported={'id'}, packets={'id':packet}, timezone='Asia/Shanghai',
                                 as_of='2025-12-31', source_day=lambda _:date(2025,11,1))
        with self.subTest('unselected statement'):
            self.assertIsNone(latest_units(reader)['USD']['scale'])
        table = Table('USD')
        table.evidence['fact'] = {'record_id':'id', 'context':packet['records'][0]['context']}
        table.missing('missing', {'end':'2025-09-30'}, 'incomparable', '未知数量级')
        table.cells['missing']['sources'] = ['fact']
        row = dict(id='revenue', unit_label='', values={'period':{'2025-09-30':'missing'}})
        assign(table, {'page':[row]})
        self.assertEqual(table.cells['missing']['reason'], 'incomparable')
        self.assertEqual(table.evidence['fact']['context']['scale'], 'millions')
        self.assertIn('待核', row['unit_label'])

    def packet(self, kind, scales):
        captions=['Consolidated Statements of Income','Consolidated Balance Sheets','Consolidated Statements of Cash Flows']
        records=[dict(id=str(i),label='Revenue',origin='source',context=dict(
            statement=name, currency='USD',scale=s,unit='USD',period={'end':'2025-09-30'}))
            for i,(name,s) in enumerate(zip(captions,scales))]
        return {'source':{'source_type':kind},'records':records}

    def test_latest_consolidated_filing_and_income_precedence(self):
        reports={'filing':self.packet('quarterly report',['1000000','1000','1000']),
                 'slides':self.packet('investor presentation',['1','1','1'])}
        reader=SimpleNamespace(timezone='Asia/Shanghai',reported=reports.keys(),packets=reports,as_of='2025-12-31',
            source_day=lambda source:date(2025,11,1 if source['source_type']=='quarterly report' else 2))
        unit=latest_units(reader)['USD']
        self.assertEqual((unit['scale'],unit['source_ids']),('1000000',['filing']))
        reports['filing']['records'].pop(0)
        self.assertIsNone(latest_units(reader)['USD']['scale'])

    def test_balance_timestamp_uses_request_zone_to_group_statement_units(self):
        packet = self.packet('quarterly report', ['1000000'] * 3)
        for row in packet['records']:
            ctx = row['context']
            ctx['period'] = ({'instant': '2025-10-01T00:15:00Z'} if 'Balance' in ctx['statement']
                             else {'end': '2025-09-30'})
        reader = SimpleNamespace(reported={'id'}, packets={'id': packet}, timezone='America/New_York',
                                 as_of='2025-12-31', source_day=lambda _: date(2025, 11, 1))
        unit = latest_units(reader)['USD']
        self.assertEqual(unit['period_end'], '2025-09-30')
        self.assertEqual(set(unit['statement_scales']), {'income', 'balance_sheet', 'cash_flow'})
        self.assertEqual(unit['scale'], '1000000')

    def test_latest_filing_with_unknown_statement_units_is_reported_as_unknown(self):
        old=self.packet('annual report',['1000']*3)
        new=self.packet('quarterly report',['1']*3)
        for r in new['records']:r['context'].update(statement='',period={'end':'2025-12-31'})
        packets={'old':old,'new':new}
        reader=SimpleNamespace(timezone='Asia/Shanghai',reported=packets,packets=packets,as_of='2026-02-01',
            source_day=lambda source:date(2026,1,31) if source['source_type']=='quarterly report' else date(2025,11,1))
        unit=latest_units(reader)['USD']
        self.assertIsNone(unit['scale']);self.assertEqual(unit['source_ids'],['new'])
        self.assertEqual(unit['period_end'],'2025-12-31')

    def test_one_missing_period_does_not_convert_or_block_a_dollar_series(self):
        table=Table('USD')
        table.missing('missing',{'end':'2024-03-31'},'input_pending','缺金额。')
        table.add('value',dict(reference='value',period={'end':'2024-06-30'},value='5000',currency='USD',unit='money',sources=[]))
        row=dict(id='cash',unit_label='',values={'period':{'2024-03-31':'missing','2024-06-30':'value'}})
        assign(table,{'p':[row]},statement_units={'USD':{'scale':'1000'}})
        self.assertEqual(row['unit_label'],'千USD')
        self.assertEqual(table.cells['missing']['currency'],'USD')

    def test_empty_candidate_cannot_bypass_request_validation(self):
        with self.assertRaises(ValueError):
            validate(dict(format='finance_display_current_v2',company='00700',cells={},evidence={},series=[],pages={},request={}))
