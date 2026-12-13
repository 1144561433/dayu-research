import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from src.finance_display.model import Cell
from src.finance_display.worksheet import build

class CashVariantTests(unittest.TestCase):
    def test_original_and_restated_cash_do_not_overwrite(self):
        p={'start':'2018-01-01','end':'2018-03-31'}
        cells={v:Cell(value=Decimal(n),unit='money',currency='CNY',period=p,reference=v)
               for v,n in [('original','19825'),('restated_disclosure','20753')]}
        scopes={v:{'cfo':{'variant':v}} for v in cells}
        g=SimpleNamespace(mapping={'bindings':{},'metrics':{},'cash_scopes':scopes},
            links={},normal={'targets':{}},cells=cells,
            composition=SimpleNamespace(cells={}),
            cash={v:{'reported':{'cfo':{'reference':v}}} for v in cells})
        with patch('src.finance_display.cash_sources.metadata',side_effect=lambda m,s:(p,{},s['variant'])):
            t,series=build(g)
        self.assertEqual(t.cells[series['cfo','reported',p['start'],p['end'],'original']]['value'],'19825')
        self.assertEqual(t.cells[series['cfo','reported',p['start'],p['end'],'restated_disclosure']]['value'],'20753')
