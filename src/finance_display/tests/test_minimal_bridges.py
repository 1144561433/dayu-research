import unittest
from decimal import Decimal
from src.finance_display.fixed_table import Table
from src.finance_display.model import Cell
from src.finance_display.bridges import add

class BridgeTests(unittest.TestCase):
    def test_unknown_difference_is_not_an_adjustment(self):
        t=Table();p={'start':'2025-01-01','end':'2025-03-31'}
        t.source('raw',Cell(value=Decimal('100'),unit='money',currency='CNY',period=p,reference='raw'))
        t.source('normalized',Cell(value=Decimal('110'),unit='money',currency='CNY',period=p,reference='normalized'))
        s={('revenue',v,p['start'],p['end'],'original'):r for v,r in [('reported','raw'),('normalized','normalized')]}
        result=add(t,s)
        self.assertEqual(result['unresolved'],1)
        self.assertEqual(t.cells['normalized']['amount_bridge']['unexplained'],'10')
        self.assertFalse(t.cells['normalized']['effect_amounts'])

    def test_confirmed_effect_reconciles_without_erasing_limitation(self):
        t=Table();p={'start':'2025-01-01','end':'2025-03-31'}
        t.source('raw',Cell(value=Decimal('100'),unit='money',currency='CNY',period=p,reference='raw'))
        t.source('normalized',Cell(value=Decimal('110'),unit='money',currency='CNY',period=p,reference='normalized',effect_amounts={'approved':Decimal(10)},notes=[{'kind':'reading_limitation','text':'unquantified remaining scope'}]))
        s={('revenue',v,p['start'],p['end'],'original'):r for v,r in [('reported','raw'),('normalized','normalized')]}
        add(t,s)
        self.assertEqual(t.cells['normalized']['amount_bridge']['state'],'complete')
        self.assertTrue(t.cells['normalized']['has_limitations'])

    def test_passthrough_does_not_add_zero_bridge_to_raw(self):
        t=Table();p={'start':'2026-01-01','end':'2026-03-31'}
        t.source('raw',Cell(value=Decimal('100'),unit='money',currency='CNY',period=p,reference='raw'))
        before=dict(t.cells['raw'])
        s={('revenue',v,p['start'],p['end'],'original'):'raw' for v in ('reported','normalized')}
        result=add(t,s)
        self.assertEqual(result['reported_passthrough'],1)
        self.assertEqual(t.cells['raw'],before)
        self.assertNotIn('amount_bridge',t.cells['raw'])
