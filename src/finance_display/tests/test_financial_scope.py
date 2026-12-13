from types import SimpleNamespace
import unittest

from src.finance_display.capital_structure import calculate
from src.finance_display.fixed_table import Table
from src.finance_display.windows import same_object_groups


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.table = Table()

    def amount(self, ref, period, value, unit='money'):
        self.table.add(ref, dict(reference=ref, period=period, value=str(value), unit=unit,
                                 currency='CNY' if unit=='money' else None, sources=[], notes=[]))
        return ref

    def test_capital_from_complete_or_partial_cash_components(self):
        period = dict(start='2024-01-01',end='2024-03-31')
        mapping = dict(bindings={},capital_components={})
        links = {}
        series = {}

        def component(role, period, value):
            ref = role+'|'+str(period)
            self.amount(ref,period,value)
            mapping['bindings'][ref] = {'period':period}
            mapping['capital_components'][ref] = dict(role=role,members=[dict(binding_id=ref,sign=1)],
                                                       coverage='complete',basis='测试已核范围')
            links[ref] = dict(reference=ref)
            return ref

        for end,debt in [('2023-03-31',30),('2024-03-31',50)]:
            stock={'instant':end}
            for role,value in [('financing_debt',debt),('repayable_cash',10),('nonoperating_assets',20),('book_borrowings_notes_leases',debt+7),('book_cash_equivalents',12)]:
                component(role,stock,value)
            series['consolidated_equity','reported',None,end,'original']=self.amount('equity'+end,stock,80)
        window=dict(start='2023-04-01',end=period['end'],window_years=1)
        op=self.amount('published-op-window',window,24)
        correction=component('roic_lease_adjustment',period,1)
        modes={('operating_profit','reported'):{'ltm':{period['end']:op}}}
        series['research_tax_rate','normalized',period['start'],period['end'],'original']=self.amount('rate',period,'.2','ratio')
        component('borrowed_cash',period,12)
        component('principal_paid',period,3)
        from src.finance_display.capital_structure import membership_identity
        for role in ('book_borrowings_notes_leases','book_cash_equivalents'):
            previous=role+"|{'instant': '2023-03-31'}"
            this=mapping['capital_components'][role+"|{'instant': '2024-03-31'}"]
            this['prior_year_comparison']=dict(group_id=previous,identity_sha256=membership_identity(mapping['capital_components'][previous]),
                current_identity_sha256=membership_identity(this),state='comparable',basis='两端均为集团同范围净债务，现金限制及义务边界一致。')
        rows=calculate(SimpleNamespace(mapping=mapping,links=links,timezone="Asia/Shanghai",calendar=SimpleNamespace(prior_end=lambda p:"2023-03-31")),self.table,series,modes,[period])
        aligned=self.table.cells[self.table.cells['nopat|'+period['end']]['calculation']['operands'][0]]
        self.assertEqual(aligned['calculation']['operands'],[op,'capital|roic_lease_adjustment|2024-01-01|2024-03-31'])
        self.assertEqual(self.table.cells[aligned['calculation']['operands'][1]]['calculation']['operands'],[correction])
        from decimal import Decimal
        self.assertEqual(self.table.cells['research-net-debt|2024-03-31']['value'],'40')
        for role,expected in [('net_debt','45'),('net_debt_yoy','.8'),('net_borrowing','9'),('roic','.2')]:
            self.assertEqual(Decimal(self.table.cells[rows[role][period['end']]]['value']),Decimal(expected))
        book=self.table.cells[rows['book_roic'][period['end']]]
        nopat,avg=book['calculation']['operands']
        self.assertEqual(nopat,self.table.cells[rows['roic'][period['end']]]['calculation']['operands'][0])
        self.assertEqual(Decimal(self.table.cells[avg]['value']),115)
        self.assertAlmostEqual(float(book['value']),20/115)

    def test_growth_keeps_base_sign_and_comparison_qualification(self):
        p={'end':'2024-06-30'}
        for base,reason in [(-3,'negative_base'),(0,'zero_base'),(8,None)]:
            prior=self.amount('prior'+str(base),p,base)
            now=self.amount('now'+str(base),p,-4)
            ref=self.table.formula('growth'+str(base),'growth',[now,prior],period=p)
            self.assertEqual(self.table.cells[ref]['reason'],reason)
        blocked=self.table.formula('blocked','growth',['now-3','prior-3'],period=p,
                                   qualification={'state':'incomparable','basis':'两期范围不同'})
        self.assertEqual(self.table.cells[blocked]['reason'],'incomparable')

    def test_weighted_shares_and_signed_numerator(self):
        p={'start':'2024-01-01','end':'2024-03-31'}
        ref=self.amount('shares',p,10,'shares')
        den=self.table.formula('unified','weighted',[ref],period=p,weights=['3'],divisor='2')
        profit=self.amount('profit',p,-30)
        out=self.table.formula('eps','per_share',[profit,den],period=p)
        self.assertEqual(self.table.cells[out]['value'],'-2')
        self.assertEqual(self.table.cells[out]['currency'],'CNY')

    def test_arithmetic_review_of_high_precision_per_share_growth(self):
        from src.finance_display.audit import check_worksheet_arithmetic

        period = {'start': '2024-01-01', 'end': '2024-12-31'}
        first = self.amount('first', period, '1.' + '3' * 210, 'per_share')
        last = self.amount('last', period, '2.' + '7' * 210, 'per_share')
        self.table.formula('growth', 'growth', [last, first], period=period)
        self.table.formula('annualized', 'cagr', [last, first], period=period, years=3)
        def failures():
            result = []
            def check(ok, kind, ref):
                if not ok:
                    result.append((kind, ref))
            check_worksheet_arithmetic(self.table.cells, check)
            return result

        self.assertEqual(failures(), [])
        self.table.cells['growth']['value'] = '1'
        self.assertEqual(failures(), [('arithmetic_growth', 'growth')])

    def test_common_cash_growth_uses_selected_comparison_column(self):
        from decimal import Decimal
        from src.finance_display.common_cash import attach
        recent={'start':'2024-01-01','end':'2024-06-30'}
        earlier={'start':'2023-01-01','end':'2023-06-30'}
        obj=('ppe','company_capex')
        inventory={}
        for p,variant,cfo in [(recent,'original',120),(earlier,'original',60),(earlier,'restated_disclosure',100)]:
            entry=p['end']+variant
            cash=self.amount('cfo'+entry,p,cfo)
            payment=self.amount('paid'+entry,p,20)
            inventory['reported',p['start'],p['end'],variant]=dict(cfo=cash,
                items={obj:('ppe',payment)},credits={obj:[]},names={obj:'设备付款'},disjoint=set(),limitations=[])
        ref=self.table.missing('fcf-yoy',recent,'input_pending','额外付款未核')
        attach(self.table,inventory,'reported',[recent],[earlier],ref,
               dict(state='comparable',basis='同期经营现金流已重列'),['original','restated_disclosure'])
        known=self.table.cells[ref]['available']['metric']
        self.assertEqual(Decimal(self.table.cells[known]['value']),Decimal('.25'))
        self.assertIsNone(self.table.cells[ref]['value'])

    def test_full_window_pair_is_specific_to_two_complete_halves_per_year(self):
        from src.finance_display.configuration import binding_identity
        from src.finance_display.reported_period_facts import validate_mapping
        m={'bindings':{},'metrics':{'profit':dict(kind='flow',unit='money',currency='CNY')}}
        members=[]
        for y in [2023,2024]:
            for i,(start,end) in enumerate([('01-01','06-30'),('07-01','12-31')],start=1):
                bid=f'{y}H{i}'
                p=dict(start=f'{y}-{start}',end=f'{y}-{end}',slot=i,kind='half',fiscal_year=y)
                m['bindings'][bid]=dict(period=p,metric='profit',candidates=[])
                members.append(dict(binding_id=bid,identity_sha256=binding_identity(m,bid)))
        fact=dict(usage='ltm_yoy',members=members,evidence_bindings=members)
        m['period_comparability']={'pair':fact}
        validate_mapping(m)
        self.assertEqual(same_object_groups(m),{})
        fact['members']=fact['evidence_bindings']=members[1:]
        with self.assertRaisesRegex(ValueError,'两个实际窗口'):
            validate_mapping(m)

    def test_issuer_pair_does_not_authorize_period_recovery(self):
        facts={'one':dict(usage='issuer_yoy',members=[dict(binding_id='a'),dict(binding_id='b')])}
        self.assertEqual(same_object_groups({'period_comparability':facts}),{})
