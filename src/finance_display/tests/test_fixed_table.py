import unittest
from decimal import Decimal
from src.finance_display.fixed_table import Table
from src.finance_display.model import Cell

class FixedTableTests(unittest.TestCase):
    def table(self):
        t=Table()
        for key,value in [('income','100'),('cost','-60'),('tax','-20'),('loss','-100')]:
            t.source(key,Cell(value=Decimal(value),unit='money',currency='CNY',reference=key))
        return t
    def test_signed_cost_and_tax(self):
        t=self.table()
        t.formula('profit','sum',['income','cost'],period={})
        self.assertEqual(t.cells['profit']['value'],'40')
        t.formula('etr','ratio',['tax','loss'],period={},nonzero=True)
        self.assertEqual(Decimal(t.cells['etr']['value']),Decimal('.2'))
        t.validate()
    def test_pending_does_not_become_zero(self):
        t=self.table();t.source('unknown',Cell(reason='scope_pending',reference='unknown'))
        t.formula('total','sum',['income','unknown'],period={})
        self.assertIsNone(t.cells['total']['value'])
        self.assertEqual(t.cells['total']['reason'],'input_pending')
    def test_qualification_blocks_positive_values(self):
        t=self.table();t.formula('growth','growth',['income','income'],period={},qualification={'state':'pending','basis':'actual scope unconfirmed'})
        self.assertIsNone(t.cells['growth']['value'])
    def test_reader_does_not_recalculate(self):
        t=self.table();t.formula('sum','sum',['income','cost'],period={})
        t.formula=lambda *a,**kw: self.fail('must not calculate')
        self.assertEqual(t.validate()['cells'],5)
    def test_reference_cycle_rejected(self):
        t=self.table();t.cells['income']['calculation']={'operands':['income']}
        with self.assertRaisesRegex(ValueError,'Cyclic'):t.validate()
    def test_exact_decimal(self):
        t=self.table();t.cells['income']['value']='100000000000000000000000000000000000000000000000001'
        t.formula('sum','sum',['income','cost'],period={})
        self.assertEqual(t.cells['sum']['value'],'99999999999999999999999999999999999999999999999941')

    def test_growth_rounds_once_after_subtraction(self):
        t=self.table();t.cells['income']['value']='21144000000';t.cells['cost']['value']='12110000000'
        t.formula('growth','growth',['income','cost'],period={})
        from decimal import localcontext
        with localcontext() as ctx:
            ctx.prec=400;expected=Decimal('21144000000')/Decimal('12110000000')-1
            ctx.prec=t.cells['growth']['calculation']['precision'];expected=+expected
        self.assertEqual(Decimal(t.cells['growth']['value']),expected)

    def test_zero_net_effect_keeps_both_period_contributions(self):
        t=self.table()
        t.cells['income']['effect_amounts']={'same':'10'}
        t.cells['cost']['effect_amounts']={'same':'-10'}
        t.formula('sum','sum',['income','cost'],period={})
        self.assertEqual(t.cells['sum']['effect_amounts'],{'same':'0'})
        self.assertEqual(len(t.cells['sum']['effect_contributions']),2)
        t.formula('ratio','ratio',['sum','income'],period={})
        self.assertFalse(t.cells['ratio'].get('effect_amounts'))
