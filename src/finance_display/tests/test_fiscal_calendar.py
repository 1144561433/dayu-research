import unittest
from decimal import Decimal

from src.finance_display.fiscal_calendar import FiscalCalendar
from src.finance_display.fixed_table import Table
from src.finance_display.series_math import expand
from src.finance_display.worksheet import research_profits


def period(year, slot, start, end, kind='half'):
    return dict(fiscal_year=year, slot=slot, start=start, end=end, kind=kind,
                label=f"{year}{'H' if kind=='half' else 'Q'}{slot}")


def june_year(year):
    return [period(year,1,f'{year-1}-07-01',f'{year-1}-12-31'),
            period(year,2,f'{year}-01-01',f'{year}-06-30')]


def mapping(periods):
    return {'bindings':{p['label']:{'period':p} for p in periods}}


class FiscalCalendarTests(unittest.TestCase):
    def test_deferred_cash_subtracts_only_the_change_across_the_actual_window(self):
        from types import SimpleNamespace
        from src.finance_display.deferred_cash import observations
        start, end = '2023-12-31', '2024-12-31'
        balances = {'2022-12-31': 90, start: 100, end: 130}
        facts = dict(metrics={'deferred': dict(currency='USD', label='递延余额')},
                     bindings={day: dict(metric='deferred', variant='original', selected_record_id=day,
                                         period={'instant': day}) for day in balances},
                     period_comparability={'pair': dict(member_scope='pairwise_equivalent',
                         state='comparable', members=[dict(binding_id=d) for d in balances],
                         basis='合成同口径余额', limits=[])})
        g = SimpleNamespace(mapping=facts, reader=SimpleNamespace(timezone='Asia/Shanghai'),
                            calendar=SimpleNamespace(previous=lambda p: {'end': start}))
        period = dict(start='2024-01-01', end=end, label='2024FY')
        modes = {('cfo', 'reported'): {mode: {end: ref} for mode, ref in
                 [('period', 'current'), ('ltm', 'current'), ('yoy', 'growth'), ('ltm_yoy', 'growth')]}}
        for missing in (False, True):
            table, series = Table(), {}
            def amount(key, value, span):
                return table.add(key, dict(value=str(value), unit='money', currency='USD', period=span,
                                           reference=key, sources=[], notes=[]))
            amount('current', 70, period)
            amount('prior', 40, dict(start='2023-01-01', end=start))
            table.formula('growth', 'growth', ['current', 'prior'], period=period)
            for day, value in balances.items():
                if not (missing and day == start):
                    series['deferred', 'reported', None, day, 'original'] = amount(day, value, {'end':day})
            result = observations(g, table, series, modes, [period], 'deferred')
            for row, expected in [('increase', '30'), ('adjusted_cfo', '40')]:
                self.assertEqual(table.cells[result[row]['period'][end]]['value'], None if missing else expected)

    def test_ltm_fact_uses_the_same_frequency_and_contiguous_dates_as_the_window(self):
        from src.finance_display.windows import complete_ltm_periods
        h1,h2=june_year(2024)
        self.assertTrue(complete_ltm_periods([h2,h1]))
        self.assertFalse(complete_ltm_periods([h1,{**h2,'kind':'quarter'}]))
        self.assertFalse(complete_ltm_periods([h1,{**h2,'start':'2024-01-02'}]))
        self.assertFalse(complete_ltm_periods([h1,h1]))

    def test_half_year_axis_and_annual_remainder(self):
        p1,p2=june_year(2024)
        annual=dict(kind='annual',fiscal_year=2024,label='2024FY',start=p1['start'],end=p2['end'])
        calendar=FiscalCalendar(mapping([p1,annual]),'2024H1','2024H2')
        self.assertEqual(calendar.periods(),[p1,p2])
        self.assertEqual(calendar.prior_end(p2),'2023-06-30')
        with self.assertRaisesRegex(ValueError,'半年'):
            FiscalCalendar(mapping([p1,annual]),'2024Q1','2024Q4')

    def test_reporting_frequency_comes_from_primary_statements(self):
        h1,h2=june_year(2024)
        kpi=period(2024,1,'2023-09-01','2023-11-30',kind='quarter')
        m=mapping([h1,h2,kpi])
        for b in m['bindings'].values():
            b['metric']='company.kpi' if b['period'] is kpi else 'revenue'
            b['selected_record_id']=b['metric']+b['period']['label']
        self.assertEqual(FiscalCalendar(m,'2024H1','2024H2').periods(),[h1,h2])
        annual=dict(kind='annual',fiscal_year=2024,start=h1['start'],end=h2['end'],label='2024FY')
        with self.assertRaisesRegex(ValueError,'频率'):
            FiscalCalendar(mapping([annual]),'2024Q1','2024Q4')

    def test_default_axis_uses_publication_cutoff_and_fiscal_year(self):
        from datetime import date
        from types import SimpleNamespace
        m=mapping([*june_year(2024),*june_year(2025)])
        by_date={'2024H1':'2024-02-15','2024H2':'2024-08-22',
                 '2025H1':'2025-02-15','2025H2':'2025-08-29'}
        packets={label:{'source':{'id':label,'published_at':dt}} for label,dt in by_date.items()}
        records={}
        for label,b in m['bindings'].items():
            b.update(metric='revenue',selected_record_id=label)
            records[label]=({'origin':'source'},packets[label]['source'])
        reader=SimpleNamespace(reported=set(packets),packets=packets,records=records,
                               source_day=lambda s:date.fromisoformat(s['published_at']))
        # July 2025 falls in FY2026. FY2025 H2 has ended, but its publication
        # is still in the future. The available interval ends at FY2025 H1.
        cal=FiscalCalendar.from_request(m,reader,'2025-07-25')
        self.assertEqual((cal.first,cal.last),('2016H1','2025H1'))
        self.assertEqual(cal.periods()[0]['start'],'2015-07-01')
        cal=FiscalCalendar.from_request(m,reader,'2025-09-01',first='2025H1')
        self.assertEqual((cal.first,cal.last),('2025H1','2025H2'))
        with self.assertRaisesRegex(ValueError,'补映射'):
            FiscalCalendar.from_request(m,reader,'2025-07-25',statement_units={'EUR':{'period_end':'2025-06-30'}})

    def test_53_week_year_uses_observed_edges(self):
        periods=[period(2023,2,'2022-07-31','2023-01-28'),
                 period(2024,1,'2023-01-29','2023-07-29'),
                 period(2024,2,'2023-07-30','2024-02-03')]
        calendar=FiscalCalendar(mapping(periods),'2024H1','2024H2')
        self.assertEqual(calendar.prior_end(periods[-1]),'2023-01-28')
        self.assertIsNone(calendar.previous(periods[0])['end'])
        with self.assertRaisesRegex(ValueError,'起止'):
            FiscalCalendar(mapping(periods),'2021H1','2021H2')

    def test_latest_only_default_does_not_require_ten_year_week_calendar(self):
        from datetime import date
        from types import SimpleNamespace
        periods=[period(2023,2,'2022-07-31','2023-01-28'),
                 period(2024,1,'2023-01-29','2023-07-29'),
                 period(2024,2,'2023-07-30','2024-02-03')]
        m=mapping(periods);packets={};records={}
        for label,b in m['bindings'].items():
            b.update(metric='revenue',selected_record_id=label)
            source={'id':label,'published_at':'2024-02-03'}
            packets[label]={'source':source};records[label]=({'origin':'source'},source)
        reader=SimpleNamespace(reported=set(packets),packets=packets,records=records,
                               source_day=lambda s:date.fromisoformat(s['published_at']))
        cal=FiscalCalendar.from_request(m,reader,'2024-02-03',latest_only=True)
        self.assertEqual(cal.periods(),[periods[-1]])
        self.assertEqual((cal.first,cal.last),('2024H2','2024H2'))
        from src.finance_display.selection import input_scope
        for b in m['bindings'].values():b['variant']='original'
        g=SimpleNamespace(mapping=m,normal={'targets':{}},cutoff='2024-02-03',timezone='Asia/Shanghai')
        request={'schema_version':'1.0.0','targets':[{'metric':'revenue','version':'reported','views':['ltm_yoy']}]}
        scope=input_scope(g,request,cal)
        self.assertEqual(scope['bindings'],set(m['bindings']))

        from src.finance_display.display_rows import build
        m['metrics']={'revenue':dict(kind='flow',unit='money',currency='USD',definition_id='revenue',label='Revenue')}
        table, series = Table('USD'), {}
        for label, b in m['bindings'].items():
            p=b['period']
            b['candidates']=[]
            series['revenue','reported',p['start'],p['end'],'original']=table.add(label,dict(
                reference=label,value='100',period=p,unit='money',currency='USD',sources=[],notes=[]))
        g.reader=SimpleNamespace(notes={},records={})
        g.calendar, g.cash_comparisons, g.company_fcf, g.deferred_revenue, g.links=cal, {}, None, None, {}
        pages, *_=build(g,table,series,cal.first,cal.last)
        self.assertEqual(len(pages),9)
        prior=table.cells['share-average|2023-01-28|ltm']
        self.assertIsNone(prior['period']['start'])
        self.assertEqual(prior['reason'],'input_pending')
        self.assertEqual(table.cells[cal.last]['value'],'100')

    def test_conflicting_fiscal_dates_cannot_select_arbitrary_metric(self):
        h1,h2=june_year(2024)
        bad=mapping([h1,h2])
        bad['bindings']['different_source']={'period':{**h1,'end':'2023-12-30'}}
        with self.assertRaisesRegex(ValueError,'不一致'):
            FiscalCalendar(bad,'2024H1','2024H2')

    def test_annual_remainder_uses_every_independent_quarter(self):
        from src.finance_display.windows import recover_expenses
        periods=[period(2024,i,*dates,kind='quarter') for i,dates in enumerate([
            ('2023-07-01','2023-09-30'), ('2023-10-01','2023-12-31'),
            ('2024-01-01','2024-03-31')],1)]
        periods.append(dict(kind='annual',label='2024FY',fiscal_year=2024,start='2023-07-01',end='2024-06-30'))
        m=mapping(periods);series={};table=Table()
        for b,v in zip(m['bindings'].values(),[3,4,5,20]):
            p=b['period'];ref=p['label']
            b.update(metric='sales',variant='original')
            series['sales','reported',p['start'],p['end'],'original']=ref
            table.add(ref,dict(value=str(v),unit='money',currency='EUR',period=p,reference=ref,sources=[],notes=[]))
        m['metrics']={'sales':dict(definition_id='revenue',kind='flow',unit='money')}
        m['period_comparability']={'annual_parts':dict(state='comparable',basis='original',
            limits=[],members=[dict(binding_id=b) for b in m['bindings']])}
        cal=FiscalCalendar(m,'2024Q1','2024Q4')
        recover_expenses(table,series,m,{'targets':{}},cal)
        ref=series['sales','reported','2024-04-01','2024-06-30','original']
        self.assertEqual(table.cells[ref]['value'],'8')
        self.assertEqual(table.cells[ref]['calculation']['operands'],['2024FY','2024Q1','2024Q2','2024Q3'])

    def test_half_year_profit_and_ltm_use_each_periods_own_tax(self):
        periods=[p for year in range(2021,2025) for p in june_year(year)]
        m={'bindings':{},'metrics':{},'period_comparability':{}}
        table=Table();series={}
        def add(mid,v,p,value):
            ref='|'.join([mid,v,p['label']])
            table.add(ref,dict(reference=ref,period=p,unit='money',currency='USD',
                               value=str(value),sources=[],notes=[]))
            series[(mid,v,p['start'],p['end'],'original')]=ref
            if v=='reported':
                m['bindings'][ref]=dict(period=p,metric=mid,variant='original',selected_record_id=ref)
        for mid in ('ebt','tax_expense','noncontrolling_net_income','parent_net_income'):
            m['metrics'][mid]=dict(definition_id=mid,unit='money',currency='USD',kind='flow')
        for p in periods:
            add('ebt','reported',p,100)
            add('ebt','normalized',p,120)
            add('tax_expense','reported',p,30 if p['label']=='2024H2' else 12)
            add('noncontrolling_net_income','reported',p,1)
            add('parent_net_income','reported',p,87)
        m['period_comparability']['same_profit_scope']=dict(member_scope='pairwise_equivalent',
            state='comparable',basis='same reporting scope',limits=[],
            members=[dict(binding_id=b) for b,f in m['bindings'].items() if f['metric']=='parent_net_income'])
        cal=FiscalCalendar(m,'2024H1','2024H2')
        research_profits(table,series,m,cal)
        modes,shown,_=expand(table,series,m,'2024H1','2024H2',{'parent_net_income'},calendar=cal)
        self.assertEqual(shown,june_year(2024))
        for q,numerator in zip(shown,(72,90)):
            rate=series['research_tax_rate','normalized',q['start'],q['end'],'original']
            self.assertEqual(Decimal(table.cells[rate]['value']),Decimal(numerator)/600)
            self.assertEqual(len(table.cells['research|'+q['label']+'|tax']['calculation']['operands']),6)
        ltm=table.cells[modes['parent_net_income','normalized']['ltm']['2024-06-30']]
        self.assertEqual(ltm['calculation']['operands'],['research|2024H1|parent','research|2024H2|parent'])
        self.assertEqual(Decimal(ltm['value']),Decimal('205.6'))
        self.assertEqual(ltm['period']['start'],'2023-07-01')
        from src.finance_display.capital_ratios import add
        more,_,_=expand(table,series,m,'2024H1','2024H2',{'parent_net_income','fcf'},calendar=cal)
        rows,_=add(table,series,more,shown)
        for p in shown:
            for metric in ('distribution_fcf_ratio','dividend_parent_ratio'):
                cell=table.cells[rows[metric]['period'][p['end']]]
                self.assertEqual(cell['period']['start'],p['start'])
                self.assertEqual(cell['period']['end'],p['end'])
                self.assertTrue(cell['blocked'])
        for item in ('distribution_fcf_ratio','dividend_parent_ratio_3','distribution_fcf_ratio_5'):
            cell=table.cells[rows[item]['ltm'][shown[-1]['end']]]
            self.assertIsNone(cell['value'])
            self.assertTrue(cell['calculation']['operands'])
        yoy=table.cells[modes['parent_net_income','reported']['yoy']['2024-06-30']]
        self.assertEqual(yoy['comparison_period'],june_year(2023)[1])


if __name__=='__main__':
    unittest.main()
