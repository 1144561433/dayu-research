import unittest
from decimal import Decimal
from src.finance_display.fcf_comparison import qualification
from src.finance_display.fiscal_calendar import FiscalCalendar
from src.finance_display.fixed_table import Table
from src.finance_display.series_math import expand
from .test_fiscal_calendar import june_year


class FinalCashScopeTests(unittest.TestCase):
    def test_lease_reclassification_through_half_year_growth(self):
        periods = [p for year in range(2022, 2025) for p in june_year(year)]
        m = dict(bindings={}, metrics={}, period_comparability={}, fcf_comparisons={})
        table, series, inventory = Table(), {}, {}
        for p in periods:
            newer = p['fiscal_year'] == 2024
            bid = 'cfo-' + p['label']
            m['bindings'][bid] = dict(metric='cfo',period=p,variant='original',selected_record_id=bid)
            def value(ref, n):
                table.add(ref,dict(reference=ref,period=p,value=str(n),unit='money',currency='USD',sources=[],notes=[]))
                return ref
            cfo = value(bid,110 if newer else 100)
            capex = value('capex-'+bid,30 if newer else 20)
            fcf = table.formula('fcf-'+bid,'sum',[cfo,capex],weights=[1,-1],period=p)
            for mid, ref in [('cfo', cfo), ('fcf', fcf)]:
                series[mid,'reported',p['start'],p['end'],'original'] = ref
            inventory['reported',p['start'],p['end'],'original'] = dict(scope_id=bid,items={})
        old,new = periods[-3],periods[-1]
        ids=['cfo-'+p['label'] for p in (old,new)]
        m['period_comparability']['cash'] = dict(state='incomparable',basis='租赁由经营现金流移至融资。',limits=[],members=[{'binding_id':i} for i in ids])
        m['fcf_comparisons']['final'] = dict(state='comparable',basis='两端均实际扣同笔租金一次，其余范围相同。',members=dict.fromkeys(ids,'fixture'))
        cal=FiscalCalendar(m,'2024H2','2024H2')
        modes,_,_=expand(table,series,m,'2024H2','2024H2',{'fcf'},cash_comparisons=inventory,calendar=cal)
        cell=table.cells[modes['fcf','reported']['yoy'][new['end']]]
        self.assertEqual(Decimal(cell['value']),0)
        self.assertEqual(cell['qualification']['evidence_groups'],['final'])
        self.assertEqual(cell['qualification']['common_qualification']['state'],'pending')
        self.assertEqual(cell['calculation']['operands'],['fcf-'+ids[1],'fcf-'+ids[0]])

    def test_changed_payment_scope_and_unknown_leg(self):
        cfo=dict(state='comparable',basis='经营现金同口径')
        entries=[dict(scope_id='a',items={'plant':1}),dict(scope_id='b',items={'plant':2,'lease':3})]
        self.assertEqual(qualification(cfo,entries,{})['state'],'pending')
        self.assertEqual(qualification(cfo,entries,{})['common_qualification']['state'],'comparable')
        self.assertEqual(qualification(cfo,[entries[0],None],{})['state'],'pending')
