import unittest
from src.finance_display.windows import partition,qualification

class WindowTests(unittest.TestCase):
    def test_leap_day_and_partition(self):
        self.assertTrue(partition([{'start':'2024-01-01','end':'2024-02-29'},{'start':'2024-03-01','end':'2024-03-31'}],'2024-01-01','2024-03-31'))
        self.assertFalse(partition([{'start':'2024-01-01','end':'2024-02-28'},{'start':'2024-03-01','end':'2024-03-31'}],'2024-01-01','2024-03-31'))
    def test_overlap_rejected(self):
        self.assertFalse(partition([{'start':'2024-01-01','end':'2024-02-29'},{'start':'2024-02-29','end':'2024-03-31'}],'2024-01-01','2024-03-31'))
    def test_larger_group_cannot_override_exact_pending(self):
        groups={frozenset(['a','b']):[('exact',{'state':'pending','basis':'scope unknown','limits':[]})],frozenset(['a','b','c']):[('larger',{'state':'comparable','basis':'different scope','limits':[]})]}
        self.assertEqual(qualification(groups,['a','b'])['state'],'pending')

    def test_subset_needs_explicit_equivalence_fact(self):
        from src.finance_display.windows import qualification
        f={'state':'comparable','basis':'same financial scope','limits':[]}
        groups={frozenset(['a','b','c']):[('one_window',f)]}
        self.assertEqual(qualification(groups,['a','b'])['state'],'pending')
        groups[frozenset(['a','b','c'])]=[('arbitrary_identifier',{**f,'member_scope':'pairwise_equivalent'})]
        self.assertEqual(qualification(groups,['a','b'])['state'],'comparable')
        groups[frozenset(['a','b'])]=[('specific_policy_pending',{'state':'pending','basis':'unresolved transition','limits':[]})]
        self.assertEqual(qualification(groups,['a','b'])['state'],'pending')

    def test_comparative_window_uses_restatement_only_for_comparison(self):
        from decimal import Decimal
        from src.finance_display.fixed_table import Table
        from src.finance_display.series_math import expand
        from .test_fiscal_calendar import june_year
        mid='company.test_fcf'
        m={'metrics':{mid:{'definition_id':mid,'kind':'flow','unit':'money','currency':'EUR'}},
           'bindings':{},'period_comparability':{}}
        table=Table();series={};selected=[]
        for year in (2023,2024):
            for p in june_year(year):
                for variant,value in ([('original',4),('restated',8)] if year==2023 else [('original',10)]):
                    bid=p['label']+'_'+variant
                    m['bindings'][bid]=dict(metric=mid,period=p,variant=variant,selected_record_id=bid)
                    table.add(bid,dict(value=str(value),period=p,unit='money',currency='EUR',sources=[],notes=[]))
                    series[mid,'reported',p['start'],p['end'],variant]=bid
                    if year==2024 or variant=='restated':selected.append(dict(binding_id=bid))
        facts=m['period_comparability']
        facts['issuer_scope']=dict(member_scope='pairwise_equivalent',members=[dict(binding_id=b) for b in m['bindings'] if b.endswith('_original')],
                                                  state='comparable',basis='测试原列范围',limits=[])
        facts['comparison']=dict(usage='ltm_yoy',members=selected,state='comparable',basis='采用重列比较列',limits=[])
        rows,_,_=expand(table,series,m,'2024H2','2024H2',[mid])
        result=table.cells[rows[mid,'reported']['ltm_yoy']['2024-06-30']]
        self.assertEqual(Decimal(result['value']),Decimal('.25'))
        base=table.cells[result['calculation']['operands'][1]]
        self.assertEqual(base['calculation']['operands'],['2023H1_restated','2023H2_restated'])
        self.assertEqual(table.cells['window|'+mid+'|reported|2023-06-30|1|ordinary']['value'],'8')

    def test_multi_year_window_uses_fiscal_year_without_fabricating_half_year_research_profit(self):
        from .test_fiscal_calendar import june_year
        from src.finance_display.fixed_table import Table
        from src.finance_display.series_math import expand
        table=Table('EUR');series={};windows={}
        m={'bindings':{},'metrics':{},'period_comparability':{}}
        annual=dict(kind='annual',label='2022FY',fiscal_year=2022,start='2021-07-01',end='2022-06-30')
        for mid in ('revenue','parent_net_income'):
            m['metrics'][mid]=dict(definition_id=mid,kind='flow',unit='money',currency='EUR')
            members=[]
            for p in [annual,*june_year(2023),*june_year(2024)]:
                bid=mid+p['label'];members.append(dict(binding_id=bid))
                m['bindings'][bid]=dict(metric=mid,period=p,variant='original',selected_record_id=bid)
                for v in ('reported','normalized'):
                    ref=v+bid
                    table.add(ref,dict(value='20' if p is annual else '10',unit='money',currency='EUR',period=p,sources=[],notes=[]))
                    series[mid,v,p['start'],p['end'],'original']=ref
            m['period_comparability'][mid]=dict(member_scope='pairwise_equivalent',state='comparable',basis='集团同范围',limits=[],members=members)
        modes,_,_=expand(table,series,m,'2024H2','2024H2',set(m['metrics']),window_refs=windows)
        for v,expected in [('reported','1'),('normalized',None)]:
            ratio=table.cells[modes['parent_net_income_average_3',v]['ltm']['2024-06-30']]
            self.assertEqual(ratio['value'],expected)
            if expected:
                profit=table.cells[ratio['calculation']['operands'][0]]
                self.assertEqual(profit['calculation']['operands'],['reportedparent_net_income'+p['label'] for p in [annual,*june_year(2023),*june_year(2024)]])
        self.assertEqual(windows['revenue','reported','2024-06-30',1,True],modes['revenue','reported']['ltm']['2024-06-30'])

    def test_annual_comparative_and_current_four_quarters(self):
        from src.finance_display.reported_period_facts import window_sides
        annual=dict(kind='annual',fiscal_year=2022,start='2022-01-01',end='2022-12-31')
        quarters=[dict(kind='quarter',fiscal_year=2023,slot=i,start='2023-'+s,end='2023-'+e)
                  for i,(s,e) in enumerate([('01-01','03-31'),('04-01','06-30'),('07-01','09-30'),('10-01','12-31')],1)]
        self.assertEqual(window_sides([annual,*quarters],'ltm_yoy'),[[annual],quarters])
        with self.assertRaises(ValueError):window_sides([annual,*quarters[1:]],'ltm_yoy')

    def test_common_window_partial_is_not_complete_or_a_growth_rate(self):
        from src.finance_display.common_cash import attach
        from src.finance_display.fixed_table import Table
        table=Table('EUR')
        entries={};ps=[];item=('plant','company_capex')
        for i,(s,e) in enumerate([('01-01','03-31'),('04-01','06-30'),('07-01','09-30'),('10-01','12-31')],1):
            p=dict(start='2024-'+s,end='2024-'+e);ps.append(p);r='pay'+str(i)
            table.add(r,dict(value=str(i),period=p,unit='money',currency='EUR',reference=r,sources=[],notes=[]))
            entries['reported',p['start'],p['end'],'original']=dict(items={item:('equipment',r)},credits={item:[]},disjoint=set())
        output=table.missing('window',dict(start=ps[0]['start'],end=ps[-1]['end']),'input_pending','lease payments unknown')
        attach(table,entries,'reported',ps,[],output,dict(state='comparable',basis='identical paid purchases'),['original']*4,'capex')
        known=table.cells[table.cells[output]['available']['metric']]
        self.assertEqual((known['value'],known['result_kind']),('10','known_part'))
        self.assertEqual(known['calculation']['operands'],['pay1','pay2','pay3','pay4'])
        self.assertIsNone(table.cells[output]['value'])

    def test_disclosed_breakdown_keeps_direct_annual_anchor_out_of_quarter_sum(self):
        from src.finance_display.configuration import binding_identity
        from src.finance_display.reported_breakdowns import build, metadata
        from src.finance_display.fixed_table import Table
        p=dict(start='2024-01-01',end='2024-03-31',kind='quarter',fiscal_year=2024,slot=1)
        fy=dict(start='2024-01-01',end='2024-12-31',kind='annual',fiscal_year=2024)
        m=dict(metrics={},bindings={});table=Table('EUR');series={}
        for name,period,value in [('expense',fy,95),('equity',p,19),('cash',p,6)]:
            m['metrics'][name]=dict(kind='flow',unit='money',definition_id='sbc',measurement=name,
                                    currency='EUR',scope='group',attribution='group')
            m['bindings'][name]=dict(metric=name,period=period,variant='original',candidates=[],
                                     selected_record_id=name,state='bound_numeric')
            table.add(name,dict(value=str(value),currency='EUR',unit='money',period=period,
                                origin='reported',sources=[],notes=[],reference=name))
            series[name,'reported',period['start'],period['end'],'original']=name
        def ref(name):return dict(binding_id=name,identity_sha256=binding_identity(m,name))
        f=dict(method='disjoint_components',variant='original',anchor=ref('expense'),
               parts=[ref('equity'),ref('cash')],basis='complete group split by settlement',limits=[])
        m['reported_breakdowns']={'split':f}
        build(table,series,m)
        cell=table.cells[series['expense','reported',p['start'],p['end'],'original']]
        self.assertEqual((cell['value'],cell['origin'],cell['calculation']['operands']),('25','derived',['equity','cash']))
        with self.assertRaises(ValueError):metadata(m,{**f,'parts':[ref('cash'),ref('cash')]})


class NativeFinancingWindowTests(unittest.TestCase):
    def test_fiscal_year_and_half_cover_long_cash_windows(self):
        from decimal import Decimal
        from src.finance_display.fixed_table import Table
        from src.finance_display.series_math import expand
        from src.finance_display.fiscal_calendar import FiscalCalendar
        from .test_fiscal_calendar import june_year
        mid='issuer_payout'
        m={'metrics':{mid:dict(definition_id='dividends',kind='flow',unit='money',currency='EUR')},
           'bindings':{},'period_comparability':{}}
        table=Table('EUR');series={};members=[]
        for year in range(2018,2025):
            h1,h2=june_year(year)
            annual=dict(kind='annual',fiscal_year=year,label=str(year)+'FY',start=h1['start'],end=h2['end'])
            for p,v in [(h1,6),(annual,10+year-2018)]:
                bid=p['label'];m['bindings'][bid]=dict(metric=mid,period=p,variant='original',selected_record_id=bid)
                series[mid,'reported',p['start'],p['end'],'original']=bid
                table.add(bid,dict(value=str(v),period=p,unit='money',currency='EUR',sources=[],notes=[]))
                members.append(dict(binding_id=bid))
        # Explicit quarterly company calendar; fiscal year closes in June.
        cal=FiscalCalendar({'bindings':{'calendar':{'period':dict(kind='quarter',fiscal_year=2024,slot=1,
            label='2024Q1',start='2023-07-01',end='2023-09-30')}}},'2024Q2','2024Q4')
        m['period_comparability']['same']=dict(state='comparable',basis='Same issuer cash paid',limits=[],
                                             member_scope='pairwise_equivalent',members=members)
        rows,_,_=expand(table,series,m,'2024Q2','2024Q4',{mid},calendar=cal)
        end='2023-12-31'
        three=table.cells[rows[mid+'_cumulative_3','reported']['ltm'][end]]
        self.assertEqual(Decimal(three['value']), (13-6)+14+15+6)
        self.assertEqual(table.cells[three['calculation']['operands'][0]]['calculation']['operands'],['2021FY','2021H1'])
        growth=table.cells[rows[mid,'reported']['ltm_yoy']['2024-06-30']]
        self.assertAlmostEqual(float(growth['value']),16/15-1)
        m['period_comparability']['different']=dict(state='pending',basis='Issuer perimeter changed',
                   limits=[],members=[dict(binding_id='2023FY'),dict(binding_id='2024FY')])
        blocked=Table('EUR')
        for r in series.values():blocked.add(r,table.cells[r])
        rr,_,_=expand(blocked,series,m,'2024Q2','2024Q4',{mid},calendar=cal)
        self.assertEqual(blocked.cells[rr[mid,'reported']['ltm_yoy']['2024-06-30']]['reason'],'scope_pending')
