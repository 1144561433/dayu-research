import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from ..generate import main as generate
from .. import configuration as config, current, selection
from ..selected_rows import slots
from .selected_fixture import create


class SelectedRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.mapping,self.normal=create(self.root)

    def tearDown(self):self.tmp.cleanup()

    def run_request(self,targets,first='2026Q3',last='2026Q3',cutoff='2026-11-06',rebuild=False):
        path=self.root/'request.json';path.write_bytes(config.encoded(dict(schema_version='1.0.0',targets=targets)))
        args=['--project',str(self.root),'--company','TEST','--cutoff',cutoff,
              '--request',str(path),'--review',str(self.root/'generation.json'),'--draft',str(self.root/'candidate.json')]
        if rebuild:args+=['--rebuild-current']
        if first:args+=['--first',first]
        if last:args+=['--last',last]
        with redirect_stdout(io.StringIO()):generate(args)
        return json.loads((self.root/'candidate.json').read_text())

    def target(self,metric,views=('ltm','ltm_yoy'),version='normalized'):
        return dict(metric=metric,version=version,views=list(views))

    def store(self,value,expected=None):
        review=dict(candidate_sha256=config.digest(value),**{k:dict(passed=True,evidence='仅虚构测试的明确审核；非真实公司批准') for k in ('financial','coverage','forward','reverse')})
        return current.save(self.root,value,review,expected)

    def test_revenue_scope_computes_real_windows_without_unrelated_reads(self):
        value=self.run_request([self.target('revenue')])
        refs=slots(value['pages']);self.assertEqual(len(refs),2)
        cell=value['cells'][refs['revenue','normalized','ltm','2026-09-30']]
        # 2019Q1=1000; 2025Q4..2026Q3=1027..1030.
        self.assertEqual(Decimal(cell['value']),Decimal(4114))
        growth=value['cells'][refs['revenue','normalized','ltm_yoy','2026-09-30']]
        self.assertAlmostEqual(float(growth['value']),4114/4098-1)
        self.assertEqual(cell['period']['start'],'2025-10-01')
        self.assertEqual(list(value['pages']),['指定指标'])
        self.assertFalse(any(c.get('formula')=='cagr' for c in value['cells'].values()))
        log=json.loads((self.root/'generation.json').read_text())
        self.assertTrue(all(b.startswith('revenue_') for b in log['requested_bindings']))
        self.assertEqual(log['own_states'] if 'own_states' in log else log['reported_reads'],len(log['requested_bindings']))
        receipt=self.store(value);self.assertEqual(current.load(receipt['path'],receipt['sha256'])['request']['selection'],value['request']['selection'])

    def test_all_portfolio_flows_and_ratios_use_shared_formulas(self):
        targets=[self.target(m) for m in ('revenue','gross_profit','operating_profit','parent_net_income','cfo','fcf')]
        targets += [self.target(m,('ltm',)) for m in ('gross_margin','operating_margin','parent_net_margin','cfo_margin','fcf_margin')]
        value=self.run_request(targets);refs=slots(value['pages']);self.assertEqual(len(refs),17)
        self.assertTrue(all(value['cells'][r]['value'] is not None for r in refs.values()))
        expected={'revenue':4114,'gross_profit':2514,'operating_profit':1314,'parent_net_income':680,'cfo':1314,'fcf':800}
        for metric,number in expected.items():self.assertEqual(Decimal(value['cells'][refs[metric,'normalized','ltm','2026-09-30']]['value']),number)
        for ratio,numerator in [('gross_margin','gross_profit'),('operating_margin','operating_profit'),('parent_net_margin','parent_net_income'),('cfo_margin','cfo'),('fcf_margin','fcf')]:
            cell=value['cells'][refs[ratio,'normalized','ltm','2026-09-30']]
            self.assertAlmostEqual(float(cell['value']),expected[numerator]/4114)
        audit=json.loads((self.root/'generation.json').read_text())
        self.assertEqual(audit['arithmetic_and_references']['arithmetic_failures'],[])
        self.store(value)

    def test_point_shares_keep_actual_date_and_do_not_use_weighted_count(self):
        value=self.run_request([self.target('shares_outstanding',('point',),'reported')],None,None)
        self.assertIsNone(value['request']['frequency'])
        ref=slots(value['pages'])['shares_outstanding','reported','point','2026-11-06'];cell=value['cells'][ref]
        self.assertEqual(cell['period']['instant'],'2026-09-30')
        self.assertEqual(Decimal(cell['value']),100)
        log=json.loads((self.root/'generation.json').read_text())
        self.assertEqual(log['requested_bindings'],['shares_outstanding_2026Q3'])
        self.store(value)

    def test_default_flow_range_is_latest_period_and_cfo_does_not_read_capex(self):
        value=self.run_request([self.target('cfo')],None,None)
        self.assertEqual(value['request']['first'],'2026Q3')
        self.assertEqual(value['request']['last'],'2026Q3')
        log=json.loads((self.root/'generation.json').read_text())
        self.assertTrue(all(b.startswith('cfo_') for b in log['requested_bindings']))
        self.assertEqual(Decimal(value['cells'][slots(value['pages'])['cfo','normalized','ltm','2026-09-30']]['value']),1314)

    def test_point_excludes_only_provably_later_disclosures(self):
        from types import SimpleNamespace
        from ..reader import PublishedCompany
        reader = PublishedCompany(self.root/'data', 'TEST', '2026-10-15', 'Asia/Shanghai', None)
        early = self.mapping['bindings']['shares_outstanding_2026Q2']['candidates'][0]['source_id']
        reader.packets[early]['source']['published_at'] = '2026-08-01'
        late = dict(reader.packets[early]['source'], id='late', published_at='2026-11-05')
        reader.packets['late'] = {'source': late}
        newer = self.mapping['bindings']['shares_outstanding_2026Q3']
        newer['candidates'][0]['source_id'] = 'late'
        g = SimpleNamespace(mapping=self.mapping, normal=self.normal, reader=reader,
                            timezone=reader.timezone, cutoff=reader.as_of)
        request = {'targets': [self.target('shares_outstanding', ('point',), 'reported')]}
        def selected():
            return selection.input_scope(g, request, None)['bindings']
        self.assertEqual(selected(), {'shares_outstanding_2026Q2'})
        for day in (None, '2026-10-15', '2026-10-14'):
            late['published_at'] = day
            self.assertEqual(selected(), {'shares_outstanding_2026Q3'})
        late['published_at'] = '2026-11-05'
        newer['candidates'].append({'source_id': early})
        self.assertEqual(selected(), {'shares_outstanding_2026Q3'})

    def test_unselected_latest_point_stays_missing_instead_of_using_earlier_shares(self):
        binding=self.mapping['bindings']['shares_outstanding_2026Q3']
        binding.update(state='selection_pending',selected_record_id=None,basis='虚构最新股份类别尚待核定')
        config.validate_mapping(self.mapping)
        (self.root/'config/finance_display/TEST.mapping.json').write_bytes(config.encoded(self.mapping))
        value=self.run_request([self.target('shares_outstanding',('point',),'reported')],None,None)
        cell=value['cells'][slots(value['pages'])['shares_outstanding','reported','point','2026-11-06']]
        self.assertIsNone(cell['value'])
        self.assertEqual(cell['reason'],'selection_pending')
        self.assertIn('股份类别',cell['detail'])
        self.store(value)

    def test_period_only_does_not_make_unrequested_ltm(self):
        value=self.run_request([self.target('revenue',('period',))])
        self.assertEqual(len(slots(value['pages'])),1)
        self.assertFalse(any(key.startswith(('ltm|','ltm_yoy|')) for key in value['cells']))

    def test_full_display_can_receive_a_point_without_losing_coverage(self):
        args=['--project',str(self.root),'--company','TEST','--cutoff','2026-11-06',
              '--first','2026Q3','--last','2026Q3','--review',str(self.root/'generation.json'),
              '--draft',str(self.root/'candidate.json')]
        with redirect_stdout(io.StringIO()):generate(args)
        first=json.loads((self.root/'candidate.json').read_text());saved=self.store(first)
        second=self.run_request([self.target('shares_outstanding',('point',),'reported')],None,None)
        self.assertTrue(second['request']['full_display'])
        self.assertEqual(second['request']['full_period_ends'],['2026-09-30'])
        self.assertTrue(slots(first['pages']).keys()<=slots(second['pages']).keys())
        self.store(second,saved['sha256'])
        with self.assertRaisesRegex(ValueError,'不能降低完整展示'):
            self.run_request([self.target('shares_outstanding',('point',),'reported')],None,None,rebuild=True)

    def test_append_preserves_existing_coverage_and_failed_store_is_unchanged(self):
        first=self.run_request([self.target('revenue')]);saved=self.store(first)
        second=self.run_request([self.target('shares_outstanding',('point',),'reported')],None,None)
        self.assertTrue(slots(first['pages']).keys()<=slots(second['pages']).keys())
        receipt=self.store(second,saved['sha256'])
        before=Path(receipt['path']).read_bytes()
        with self.assertRaisesRegex(ValueError,'基线|concurrently'):self.store(second,saved['sha256'])
        self.assertEqual(Path(receipt['path']).read_bytes(),before)

    def test_mixed_views_do_not_pollute_a_later_expansion(self):
        first=self.run_request([self.target('revenue',('period',)),self.target('cfo',('ltm',))])
        self.assertNotIn('window|revenue|normalized|2026-09-30|1|ordinary',first['cells'])
        saved=self.store(first)
        second=self.run_request([self.target('revenue',('ltm',))])
        self.assertEqual(Decimal(second['cells'][slots(second['pages'])['revenue','normalized','ltm','2026-09-30']]['value']),4114)
        self.store(second,saved['sha256'])

    def test_explicit_rebuild_refreshes_scope_after_cutoff_and_config_change(self):
        targets=[self.target('revenue'),self.target('shares_outstanding',('point',),'reported')]
        saved=self.store(self.run_request(targets))
        with self.assertRaisesRegex(ValueError,'已变化'):
            self.run_request(targets,cutoff='2026-11-07')
        self.normal['targets']['revenue_2026Q3']['basis']='虚构复核后的依据说明'
        (self.root/'config/finance_display/TEST.normalization.json').write_bytes(config.encoded(self.normal))
        second=self.run_request(targets,cutoff='2026-11-07',rebuild=True)
        self.assertNotEqual(second['configuration_sha256']['normalization'],json.loads(Path(saved['path']).read_text())['configuration_sha256']['normalization'])
        self.assertEqual(list(second['pages']),['指定指标'])
        self.assertIn(('shares_outstanding','reported','point','2026-11-07'),slots(second['pages']))
        receipt=self.store(second,saved['sha256'])
        self.assertEqual(current.load(receipt['path'],receipt['sha256'])['cutoff'],'2026-11-07')

    def test_rebuild_repairs_correction_but_cannot_drop_old_scope(self):
        targets=[self.target('revenue')]
        saved=self.store(self.run_request(targets))
        marked=current.mark_correction(self.root,'TEST',saved['sha256'],'虚构纠错练习')
        with self.assertRaisesRegex(ValueError,'待纠错'):self.run_request(targets)
        with self.assertRaisesRegex(ValueError,'遗漏已有覆盖'):
            self.run_request([self.target('revenue',('ltm',))],rebuild=True)
        second=self.run_request(targets,rebuild=True)
        receipt=self.store(second,marked['sha256'])
        self.assertNotIn('correction',current.load(receipt['path'],receipt['sha256']))

    def test_store_independently_blocks_incomplete_rebuild(self):
        first=self.run_request([self.target('revenue')]);saved=self.store(first)
        candidate=deepcopy(first);candidate['basis_current_sha256']=saved['sha256']
        candidate['request']['rebuild_current']=True
        candidate['request']['selection']['targets'][0]['views']=['ltm']
        candidate['pages']['指定指标'][0]['values'].pop('ltm_yoy')
        from ..selected_rows import coverage
        candidate['request']['coverage']=coverage(candidate['pages'])
        with self.assertRaisesRegex(ValueError,'遗漏已有覆盖'):self.store(candidate,saved['sha256'])
        self.assertEqual(sha256(Path(saved['path']).read_bytes()).hexdigest(),saved['sha256'])

    def test_point_validation_uses_task_timezone_for_same_day_timestamp(self):
        value=self.run_request([self.target('shares_outstanding',('point',),'reported')],None,None)
        ref=slots(value['pages'])['shares_outstanding','reported','point','2026-11-06']
        value['cells'][ref]['period']={'instant':'2026-11-06T15:00:00+08:00'}
        current.validate(value)
        value['cells'][ref]['period']={'instant':'2026-11-06T23:00:00-05:00'}
        with self.assertRaisesRegex(ValueError,'晚于截止'):current.validate(value)

    def test_store_rejects_dropped_old_coverage_even_with_valid_review(self):
        first=self.run_request([self.target('revenue')]);saved=self.store(first)
        candidate=deepcopy(first);candidate['basis_current_sha256']=saved['sha256']
        candidate['pages']['指定指标'][0]['values'].pop('ltm_yoy')
        candidate['request']['selection']['targets'][0]['views']=['ltm']
        from ..selected_rows import coverage
        candidate['request']['coverage']=coverage(candidate['pages'])
        with self.assertRaisesRegex(ValueError,'遗漏已有覆盖'):self.store(candidate,saved['sha256'])
        self.assertEqual(sha256(Path(saved['path']).read_bytes()).hexdigest(),saved['sha256'])

    def test_unknown_duplicate_or_share_ltm_requests_fail(self):
        cases=[[self.target('absent')],[self.target('revenue'),self.target('revenue')],
               [self.target('shares_outstanding',('ltm',),'reported')],
               [self.target('diluted_weighted_average_shares',('point',),'reported')],
               [self.target('gross_margin',('ltm_yoy',))]]
        for targets in cases:
            with self.subTest(targets=targets),self.assertRaises(ValueError):
                selection.validate(dict(schema_version='1.0.0',targets=targets),self.mapping)

    def test_changed_inputs_cannot_silently_reuse_old_current(self):
        from ..current_scope import preserve
        first=self.run_request([self.target('revenue')]);saved=self.store(first)
        old=current.load(saved['path'],saved['sha256'])
        for field in ('cutoff','publication','configuration_sha256'):
            changed=deepcopy(first);changed[field]='changed'
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'已变化'):preserve(old,changed)
        changed=deepcopy(first);ref=next(iter(changed['cells']));changed['cells'][ref]['value']='999'
        with self.assertRaisesRegex(ValueError,'共享计算'):preserve(old,changed)


if __name__=='__main__':unittest.main()
