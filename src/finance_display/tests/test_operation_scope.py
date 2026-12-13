import unittest
from src.finance_display.display_units import assign
from src.finance_display.fixed_table import Table
from src.finance_display.windows import research_qualification


class OperationScopeTests(unittest.TestCase):
    def test_decision_on_other_leg_cannot_authorize_growth(self):
        t=Table()
        t.evidence={'r':{'decisions':[{'id':'a','treatment':'applied'}]}}
        for end,notes in [('2022',[]),('2023',['r'])]:
            t.cells[end]={'period':{'end':end},'notes':notes}
        treatment=dict(basis='scope',judgments=['a'],judgments_by_end={'2022':['a'],'2023':[]},coverage='aligned')
        self.assertEqual(research_qualification(t,['2022','2023'],treatment,{})['state'],'pending')
        treatment['judgments_by_end']={'2022':[],'2023':['a']}
        self.assertEqual(research_qualification(t,['2022','2023'],treatment,{})['state'],'comparable')

    def test_currency_scale_shared_across_views(self):
        t=Table()
        for ref,scale in [('low','1000'),('high','1000000')]:
            t.evidence[ref]={'record_id':ref,'context':{'scale':scale,'currency':'USD'}}
            t.cells[ref]={'sources':[ref],'value':'2000000','unit':'money','currency':'USD'}
        row=dict(id='sales',values={'period':{'a':'low'},'native':{'b':'high'}},unit_label='')
        assign(t,{'p':[row]},statement_units={'USD':{'scale':'1000000'}})
        self.assertEqual(row['view_formats']['period']['unit_label'],'百万USD')
        self.assertEqual(row['view_formats']['native']['scale'],'1000000')
        assign(t,{'p':[row]},'10000')
        self.assertEqual(row['view_formats']['period']['scale'],'10000')
