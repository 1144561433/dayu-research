import unittest
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from src.finance_display.generate import Generation
from src.finance_display.model import Cell
from src.finance_display.numeric_composition import Compiler, Pending, Value
from src.finance_display.numeric_period import PeriodEngine
from src.finance_display.reader import PublishedCompany


class NoAdjustmentTests(unittest.TestCase):
    def setUp(self):
        self.raw=Cell(value=Decimal('196458000000'),unit='money',currency='CNY',
            period={'start':'2026-01-01','end':'2026-03-31'},reference='reported|test|input')
        self.target={'mapping':{'binding_id':'revenue'},'state':'ready',
            'coverage':'no_target_judgments','judgments':[],'basis':'No applicable judgment','limitations':[]}

    def test_no_judgment_reuses_full_reported_without_application(self):
        g=Generation('.', 'TEST', '2026-11-25')
        g.normal={'targets':{'target':self.target}}
        g.links={'revenue':{'read_status':'returned','reference':self.raw.reference}}
        g.cells={self.raw.reference:self.raw};g.reader=Mock();g.event=Mock()
        g.normalize()
        self.assertEqual(g.own['target'].as_dict(),self.raw.as_dict())
        self.assertFalse(g.own['target'].normalization_reads)
        g.reader.normalize.assert_not_called()

    def test_public_reader_does_not_manufacture_empty_receipt(self):
        reader=object.__new__(PublishedCompany);reader.normalize_subject={};reader.adjustments={}
        result=reader.normalize(self.raw,{'id':'raw'}, {'coverage':'complete','basis':'No judgments','adjustments':[]})
        self.assertEqual(result.as_dict(),self.raw.as_dict())
        reader.normalize_subject=None
        self.assertEqual(reader.normalize(self.raw,{'id':'raw'},{'adjustments':[]}).as_dict(),self.raw.as_dict())

    def test_native_own_keeps_raw_but_pending_actual_judgment_blocks(self):
        c=object.__new__(Compiler);c.targets={'revenue':'target'}
        c.normal={'targets':{'target':self.target}};c.raw=Mock(return_value=self.raw)
        self.assertIs(c.native_own('revenue').cell,self.raw)
        c.normal={'targets':{'target':{**self.target,'state':'pending','coverage':'unchecked','judgments':[{'id':'known'}]}}}
        with self.assertRaises(Pending):c.native_own('revenue')

    def test_explicit_pending_coverage_never_becomes_a_pass_through(self):
        reader = object.__new__(PublishedCompany)
        reader.adjustments = {}
        for reader.normalize_subject in (None, 'subject'):
            result = reader.normalize(self.raw, {'id':'raw'}, {'coverage':'pending', 'adjustments':[]})
            self.assertIsNone(result.value)
            self.assertEqual(result.reason, 'adjustment_pending')
            self.assertFalse(result.normalization_reads)

    def test_no_retain_endpoint_proof_needed_for_original_value(self):
        engine=object.__new__(PeriodEngine)
        engine.host=SimpleNamespace(targets={'revenue':'target'},normal={'targets':{'target':self.target}},own_cells={})
        engine.by_target={'target':['app']};engine.apps={'app':{'state':'ready','limitations':[],
            'matters':[{'id':'ordinary','treatment':'retain','members':[]}]}}
        engine.resolved={};engine.active=set()
        native=Value(self.raw)
        self.assertIs(engine.own('revenue',native),native)
        engine.apps['app']['state']='pending'
        with self.assertRaises(Pending):engine.own('revenue',native)

if __name__=='__main__':unittest.main()
