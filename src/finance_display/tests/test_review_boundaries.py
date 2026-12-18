"""Synthetic published TEST only. Exercise the public request and save boundaries."""
import hashlib
import io
import json
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from schemas.file_transactions import lock_ex_nb

from .. import configuration as cfg, current, page, __main__ as cli
from ..display_rows import PAGES
from ..generate import main as generate
from ..reader import PublishedCompany
from ..selected_rows import slots
from .fixtures import publication, publish_fixture, dump, uid
from . import test_selected_request


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.case=test_selected_request.SelectedRequestTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.root=self.case.root
        self.mp=self.root/'config/finance_display/TEST.mapping.json'
        self.np=self.root/'config/finance_display/TEST.normalization.json'
        self.m,self.n=self.case.mapping,self.case.normal

    def read(self,name,view,version='reported',period='2026Q3'):
        dump(self.mp,self.m)
        dump(self.np,self.n)
        value=self.case.run_request([self.case.target(name,(view,),version)],period,period)
        return value['cells'][next(iter(slots(value['pages']).values()))]

    def full(self, period='2026Q3', last=None):
        r=self.root
        dump(self.np,self.n)
        args=['--project',str(r),'--company','TEST','--cutoff','2026-11-06','--first',period,'--last',last or period,'--review',str(r/'generation.json'),'--draft',str(r/'full.json')]
        with redirect_stdout(io.StringIO()):generate(args)
        value=json.loads((r/'full.json').read_text())
        return value

    def test_full_recalculation_preserves_distinct_statement_variants(self):
        packet=json.loads((self.root/'data/TEST/fictional.json').read_text())
        bid='revenue_2026Q3'
        prior=deepcopy(next(x for x in packet['records'] if x['id']==self.m['bindings'][bid]['selected_record_id']))
        prior['id']=uid('data',12345)
        prior['context']['statement']='Income Statement'
        prior['value'].update(raw='1000', decimal='1000')
        packet['records'].append(prior)
        binding=self.add('revenue','revenue_restated',bid,prior)
        binding['variant']='restated'
        binding['candidates'][0]['metadata']['statement']='Income Statement'
        self.update(packet)
        dump(self.mp,self.m)
        saved = self.case.store(self.full())
        self.case.store(self.full(),saved['sha256'])

    def test_full_recalculation_cannot_drop_prior_period_by_default(self):
        saved = self.case.store(self.full('2026Q2'))
        saved = self.case.store(self.full('2026Q2', '2026Q3'), saved['sha256'])
        original = Path(saved['path']).read_bytes()
        candidate = self.full('2026Q3')
        with self.assertRaisesRegex(ValueError, '遗漏已有覆盖'):
            self.case.store(candidate, saved['sha256'])
        self.assertEqual(Path(saved['path']).read_bytes(), original)
        review = dict(candidate_sha256=cfg.digest(candidate), **{k:dict(passed=True,evidence='test')
                      for k in ('financial','coverage','forward','reverse')})
        review['coverage']['replacement_ref'] = 'synthetic user request for Q3 only'
        result = current.save(self.root,candidate,review,saved['sha256'])
        self.assertEqual(current.load(result['path'],result['sha256'])['request']['first'], '2026Q3')

    def test_validation_rejects_explicit_null_normalization(self):
        from contextlib import redirect_stderr
        self.np.write_text('null')
        args=['configuration','validate','--mapping',str(self.mp)]
        with patch('sys.argv',args), redirect_stdout(io.StringIO()):
            self.assertEqual(cfg.main(),0)
        for extra in ([], ['--data-root',str(self.root/'data')]):
            with patch('sys.argv',args+['--normalization',str(self.np)]+extra), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    cfg.main()
                self.assertEqual(exc.exception.code,1)

    def test_mapping_only(self):
        self.np.unlink()
        for name,view in [('shares_outstanding','point'),('revenue','period'),('fcf','period')]:
            with self.subTest(name=name):
                value=self.case.run_request([self.case.target(name,(view,),'reported')],None,None)
                self.assertIsNotNone(value['cells'][next(iter(slots(value['pages']).values()))]['value'])
                if name=='shares_outstanding':
                    self.case.store(value)
        with self.assertRaises((ValueError,FileNotFoundError)):
            self.case.run_request([self.case.target('revenue')])

    def candidate(self):
        value=self.case.run_request([self.case.target('revenue',('period',),'reported')])
        review=dict(candidate_sha256=cfg.digest(value),**{k:dict(passed=True,evidence='test') for k in ('financial','coverage','forward','reverse')})
        return value,review

    def test_publication_cannot_change_during_either_write(self):
        value, review = self.candidate()
        control = publication.publication_path(self.root/'data', 'TEST')
        lock = control.with_name('.' + control.name + '.lock')
        write = current.write_bytes

        def checked_write(path, raw):
            with lock.open('a') as contender, self.assertRaises(BlockingIOError):
                lock_ex_nb(contender)
            write(path, raw)

        with self.subTest('current'), patch.object(current, 'write_bytes', checked_write):
            current.save(self.root, value, review)
        with self.subTest('configuration'), patch.object(cfg, 'write_bytes', checked_write):
            cfg.save_delta(self.mp.parent, self.m, cfg.file_identity(self.mp), data_root=self.root/'data')

    def publish_notes(self, doc, encoding='utf-8'):
        data = self.root/'data'
        tx = publication.begin(data, 'TEST', publication.snapshot(data, 'TEST'), 'synthetic case')
        (data/'reading_notes/TEST.json').write_bytes(json.dumps(doc).encode(encoding))
        publish_fixture(data, 'TEST', tx['transaction_id'], publication.snapshot(data, 'TEST'),
                        {k:'synthetic case' for k in ('forward','reverse','data_only')})
        self.m['publication'] = self.n['publication'] = dict(transaction_id=tx['transaction_id'])
        dump(self.mp, self.m)
        dump(self.np, self.n)
        return PublishedCompany(data, 'TEST', '2026-11-06', 'Asia/Shanghai', None)

    def test_reader_parses_the_same_bytes_as_admission(self):
        doc = json.loads((self.root/'data/reading_notes/TEST.json').read_bytes())
        for encoding in ('utf-8-sig', 'utf-16'):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.publish_notes(doc, encoding).notes, doc)

    def test_record_limitation_follows_actual_operands_only(self):
        doc = json.loads((self.root/'data/reading_notes/TEST.json').read_bytes())
        rid = self.m['bindings']['revenue_2026Q3']['selected_record_id']
        doc['notes'].append(dict(id='limit', category='其他使用限制', record_ids=[rid], source_ids=[],
            summary='虚构合并范围变化', scope='仅本季度收入',
            basis=[dict(kind='review_conclusion', reference='synthetic', text='synthetic limitation')]))
        self.publish_notes(doc)
        names = ('revenue', 'gross_margin', 'gross_profit')
        value = self.case.run_request([self.case.target(n, ('period',), 'reported') for n in names])
        cells = {key[0]:value['cells'][ref] for key, ref in slots(value['pages']).items()}
        self.assertTrue(cells['revenue']['has_limitations'])
        self.assertTrue(cells['gross_margin']['has_limitations'])
        self.assertFalse(cells['gross_profit']['has_limitations'])
        self.assertTrue(any(value['evidence'][r].get('kind') == 'reading_limitation' for r in cells['revenue']['notes']))

    def test_share_count_cannot_use_inverse_per_share_conversion(self):
        doc = json.loads((self.root/'data/reading_notes/TEST.json').read_bytes())
        rid = self.m['bindings']['diluted_weighted_average_shares_2026Q3']['selected_record_id']
        note = next(n for n in doc['notes'] if rid in n['record_ids'])
        basis = note['share_basis']
        basis['events'] = [dict(id='split', effective_date='2026-10-01',
                                new_shares=2, old_shares=1, basis=note['basis'])]
        next(b for b in basis['bindings'] if b['record_id'] == rid)['measure'] = 'per_share'
        reader = self.publish_notes(doc)
        raw = reader.read(dict(record_id=rid, selection_basis='synthetic', comparability='test', share_basis='unified'),
                          dict(start='2026-07-01', end='2026-09-30'), unit='shares', currency=None, kind='number')
        with self.subTest('direct'):
            self.assertIsNone(raw.value)
            self.assertEqual(raw.reason, 'share_basis_gap')
        value = self.full()
        cells = value['cells']
        self.assertEqual(cells['unified-shares|2026-07-01|2026-09-30']['reason'], 'share_basis_gap')
        rows = [row for row in value['pages']['长期业绩'] if row['metric'] in ('parent_eps', 'fcf_per_share')]
        self.assertTrue(rows)
        for row in rows:
            self.assertIsNone(cells[row['values']['period']['2026-09-30']]['value'])

    def test_duplicate(self):
        value,review=self.candidate()
        p=self.root/'final.json'
        p.write_text(json.dumps(review).replace('"passed": true','"passed": false, "passed": true',1))
        args=['fi','store','--project',str(self.root),'--candidate',str(self.root/'candidate.json'),'--review',str(p)]
        with patch('sys.argv',args),self.assertRaises(ValueError):
            cli.main()

    def test_blank(self):
        value,review=self.candidate()
        review['financial']['evidence']='   '
        with self.assertRaises(ValueError):
            current.save(self.root,value,review)

    def test_structured_review(self):
        value,review=self.candidate()
        review['coverage']['evidence']=[{'reference':'   '}]
        with self.assertRaises(ValueError):
            current.save(self.root,value,review)
        review['coverage']['evidence']=[{'reference':'synthetic-check'}]
        self.assertIn('sha256',current.save(self.root,value,review))

    def test_reserved(self):
        r=self.root
        receipt=self.case.store(self.candidate()[0])
        p=Path(receipt['path'])
        original=p.read_bytes()
        for target in (p,r/'request.json',r/'candidate.json',self.mp):
            with self.subTest(path=target),self.assertRaises(ValueError):
                generate(['--project',str(r),'--company','TEST','--cutoff','2026-11-06','--verify-only',
                          '--request',str(r/'request.json'),'--review',str(target),'--draft',str(r/'candidate.json')])
        with self.assertRaises(ValueError):
            page.render(p,receipt['sha256'],p)
        self.assertEqual(original,p.read_bytes())

    def test_page_limits_saved_history_to_the_request_and_its_inputs(self):
        import base64, gzip, re
        case = self.case
        prior = case.store(case.run_request([case.target('shares_outstanding', ('point',), 'reported')], None, None))
        candidate = case.run_request([case.target('revenue')])
        saved = case.store(candidate, prior['sha256'])
        source = Path(saved['path'])
        original = source.read_bytes()
        def render(**options):
            result = page.render(source, saved['sha256'], self.root/'test.html', **options)
            payload = re.search(r"atob\('([^']+)'", result.read_text())[1]
            return json.loads(gzip.decompress(base64.b64decode(payload)))
        selected = render()
        self.assertEqual({r['metric'] for r in selected['request']['coverage']}, {'revenue'})
        old = next(r for r in candidate['series'] if r['metric'] == 'shares_outstanding')
        self.assertNotIn(old['reference'], selected['cells'])
        self.assertNotIn('coverage', selected['financial_review'])
        self.assertEqual(selected['current_sha256'], saved['sha256'])
        self.assertGreater(len(selected['cells']), len(slots(selected['pages'])))
        current.validate(selected)
        self.assertEqual(render(all_saved=True)['pages'], candidate['pages'])
        self.assertEqual(source.read_bytes(), original)

    def test_stopped_disclosure_requires_dates_and_cutoff_eligible_evidence(self):
        from datetime import date
        from ..display_rows import annotate_disclosures
        metric = 'revenue'
        entry = dict(last_disclosed='2024-09-30', stopped_from='2025-11-05',
                     source_ids=list(self.m['sources']), basis='合成附注，旧定义停止披露')
        self.m['disclosure_lifecycle'] = {metric:entry}
        cfg.validate_mapping(self.m)
        row = {'metric':metric}
        def check(end, published='2025-11-05'):
            row.clear()
            row['metric'] = metric
            with patch('src.finance_display.reader.PublishedCompany') as reader:
                reader.source_day.return_value = date.fromisoformat(published)
                annotate_disclosures({'test':[row]}, self.m, reader, end)
            return row.get('disclosure', {}).get('historical')
        self.assertFalse(check('2026-11-05'))
        self.assertTrue(check('2026-11-06'))
        self.assertIsNone(check('2026-11-06', '2026-11-07'))
        entry['resumed_on']='2026-11-06'
        self.assertFalse(check('2026-11-06'))
        entry['stopped_from']='2024-09-01'
        with self.assertRaises(ValueError):
            cfg.validate_mapping(self.m)

    def test_page_keeps_amount_reconciliations_without_circular_calculation(self):
        candidate = self.case.run_request([self.case.target(metric, ('period',))
                                           for metric in ('parent_net_income', 'fcf')])
        cells = page._delivery(candidate, None)['cells']
        bridges = [c['amount_bridge'] for c in cells.values() if c.get('amount_bridge')]
        self.assertTrue(any(b['research_terms'] for b in bridges))
        for bridge in bridges:
            self.assertIn(bridge['reported'], cells)
            for term in bridge['research_terms']:
                self.assertIn(term['reference'], cells)

    def test_one_module_keeps_dependencies_without_other_modules(self):
        metric = 'company.share_count'
        self.m['metrics'][metric] = {**self.m['metrics']['shares_outstanding'],'definition_id':metric}
        for bid,b in list(self.m['bindings'].items()):
            if b['metric']=='shares_outstanding':
                self.m['bindings']['extra_'+bid] = {**deepcopy(b),'metric':metric}
        dump(self.mp,self.m)
        full = self.full()
        chosen = PAGES[4]
        self.assertEqual(list(full['pages'][chosen][0]['values']['period']), ['2026-09-30'])
        subset = page._delivery(full, [chosen])
        self.assertEqual(subset['request']['modules'], [chosen])
        self.assertEqual(subset['pages'], {chosen:full['pages'][chosen]})
        self.assertTrue(set(subset['cells']) < set(full['cells']))
        self.assertTrue(set(slots(subset['pages']).values()) <= subset['cells'].keys())
        with self.assertRaises(ValueError):
            page._delivery(full, ['unknown'])

    def test_missing_module(self):
        full=self.full()
        del full['pages'][PAGES[-1]]
        full['request']['modules'].remove(PAGES[-1])
        with self.assertRaises(ValueError):
            current.validate(full)

    def test_conflicts(self):
        groups=self.m['period_comparability']
        refs=[self.ref('revenue_'+p) for p in ('2025Q4','2026Q1','2026Q2','2026Q3')]
        groups['A']=self.group(refs,'pending')
        groups['B']=self.group(refs)
        for _ in range(2):
            self.assertEqual(self.read('revenue','ltm')['reason'],'scope_pending')
            groups['A'],groups['B']=groups['B'],groups['A']

    def test_cash_conflict(self):
        cash=self.m['cash_scopes']
        cash['Z']=deepcopy(cash['2026Q3'])
        cash['Z']['coverage']['intangible'].update(status='unassessed',basis='different opinion')
        with self.assertRaises(ValueError):
            self.read('fcf','period')

    def test_limitation(self):
        self.n['targets']['revenue_2026Q3'].update(limitations=['本次归属受限'])
        self.assertTrue(self.read('revenue','period','normalized')['has_limitations'])
        self.assertIn('本次归属受限',(self.root/'candidate.json').read_text())
        self.assertFalse(self.read('revenue','period')['has_limitations'])

    def test_period_application(self):
        self.n['period_applications']={'a':dict(state='pending',target='ebt_2026Q3',role='specific_effect',source=dict(kind='direct',target_id='revenue_2026Q3'),matters=[],scope='synthetic',basis='awaiting decision',period_basis='test Q3')}
        self.assertEqual(self.read('ebt','period','normalized')['reason'],'period_application_pending')
        full=self.full()
        cells={s['metric']:full['cells'][s['reference']] for s in full['series'] if s['version']=='normalized' and s['end']=='2026-09-30' and s['variant']=='original'}
        self.assertEqual(cells['ebt']['reason'],'period_application_pending')
        self.assertIsNone(cells['parent_net_income']['value'])

    @staticmethod
    def group(refs,state='comparable',**kw):
        return dict(members=refs,evidence_bindings=refs,state=state,basis='synthetic',limits=[],**kw)

    def ref(self,bid):
        m=self.m
        return dict(binding_id=bid,identity_sha256=cfg.binding_identity(m,bid))

    def update(self,raw,doc=None):
        m,n,d=self.m,self.n,self.root/"data"
        p=d/'TEST/fictional.json';note=d/'reading_notes/TEST.json'
        tx=publication.begin(d,'TEST',publication.snapshot(d,'TEST'),'synthetic case')
        dump(p,raw)
        if doc is None:
            doc=json.loads(note.read_text())
        doc['covered_sources'][0]['content_sha256']=hashlib.sha256(p.read_bytes()).hexdigest()
        dump(note,doc)
        publish_fixture(d,'TEST',tx['transaction_id'],publication.snapshot(d,'TEST'),{k:'synthetic case' for k in ('forward','reverse','data_only')})
        m['sources'][raw['source']['id']]['sha256']=doc['covered_sources'][0]['content_sha256']
        m['publication']=n['publication']=dict(transaction_id=tx['transaction_id'])

    def add(self,mid,bid,source,record):
        m=self.m
        b=deepcopy(m['bindings'][source])
        b.update(metric=mid,selected_record_id=record['id'])
        c=b['candidates'][0];c.update(record_id=record['id'],record_sha256=cfg.digest(record))
        c['metadata'].update(label=record['label'],currency=record['context']['currency'],unit=record['context']['unit'])
        m['bindings'][bid]=b
        return b

    def test_pending_direct_share_count_is_not_an_absent_fourth_quarter(self):
        name = 'diluted_weighted_average_shares'
        bid = name + '_2024Q4'
        data = self.root/'data'
        packet = json.loads((data/'TEST/fictional.json').read_bytes())
        bindings = self.m['bindings']
        direct = bindings[bid]
        annual = deepcopy(next(row for row in packet['records'] if row['id'] == direct['selected_record_id']))
        annual['id'] = uid('data', 12444)
        annual['context']['period'].update(label='2024FY', start='2024-01-01')
        annual['value'].update(raw='101', decimal='101')
        packet['records'].append(annual)
        year = self.add(name, 'annual', bid, annual)['period']
        year.update(start='2024-01-01', kind='annual', label='2024FY')
        year.pop('slot')
        doc = json.loads((data/'reading_notes/TEST.json').read_bytes())
        note = doc['notes'][0]
        note['record_ids'].append(annual['id'])
        note['share_basis']['bindings'].append(dict(record_id=annual['id'], measure='shares', reflected_event_ids=[]))
        self.update(packet, doc)
        direct.update(state='selection_pending', selected_record_id=None, basis='synthetic conflict')
        for pending in (True, False):
            if not pending:
                del bindings[bid]
            dump(self.mp, self.m)
            value = self.full('2024Q4')
            rows = [r for r in value['pages']['长期业绩'] if r['metric'] in ('research_diluted_shares','parent_eps','fcf_per_share')]
            self.assertTrue(rows)
            with self.subTest(pending=pending):
                for row in rows:
                    cell = value['cells'][row['values']['period']['2024-12-31']]
                    self.assertEqual(cell['value'] is None, pending)

    def test_relationship_name_cannot_turn_a_shared_adjustment_into_a_period_control(self):
        m, n, data = self.m, self.n, self.root/'data'
        path = data/'normalize/TEST.json'
        doc = json.loads(path.read_bytes())
        parent, child = 'gross_profit_2026Q3', 'revenue_2026Q3'
        ids = {}
        for index, bid in enumerate([parent, child]):
            record = m['bindings'][bid]['selected_record_id']
            jid = ids[bid] = uid('adjustment', 5000+index)
            adjustment = dict(id=jid, item='synthetic revenue', adjust=True, fact_status='complete',
                period=dict(label='2026Q3', basis='single_quarter', start='2026-07-01', end='2026-09-30'),
                target_record_id=record, direction='subtract', note='synthetic', review_ref='synthetic',
                amount=dict(value='10', unit='USD', currency='USD', scale='1', origin='source'),
                sources=[dict(source_id=next(iter(m['sources'])), name='test', locator='synthetic', quote='10')])
            doc['records'].append(adjustment)
            n['targets'][bid].update(coverage='all_target_judgments', judgments=[dict(id=jid,
                target_record_id=record, judgment_sha256=cfg.digest(adjustment), basis='synthetic',
                use='selected', effect_key='effect1')])
        tx = publication.begin(data, 'TEST', publication.snapshot(data, 'TEST'), 'synthetic case')
        dump(path, doc)
        pub = publish_fixture(data, 'TEST', tx['transaction_id'], publication.snapshot(data, 'TEST'),
                              {k:'synthetic case' for k in ('forward','reverse','data_only')})
        m['publication'] = n['publication'] = dict(transaction_id=tx['transaction_id'])
        n['formal_normalize']['sha256'] = pub['files']['normalize/TEST.json']
        m['statement_compositions'] = {'gp':dict(parent=parent, children=[child], coverage='partial',
            disjoint=True, scope_basis='test', basis='case', evidence_bindings=[parent,child])}
        relation = dict(kind='same_effect', targets=[parent,child], effect_key='effect1', state='ready',
            scope='gross', basis='test', application=dict(parent_target=parent, parent_judgment_ids=[ids[parent]],
            children=[dict(target_id=child, judgment_ids=[ids[child]])]))
        for rid in ('same', 'period:same'):
            n['relationships'] = {rid:relation}
            cell = self.read('gross_profit','period','normalized')
            self.assertEqual(cell['value'], '620')
            self.assertEqual(cell['effect_amounts'], {'effect1':'-10'})

    def test_segment_period_and_layers(self):
        m,d=self.m,self.root/'data'
        packet=json.loads((d/'TEST/fictional.json').read_text())
        for i,mid in enumerate(['revenue','group_net_income']):
            metric=mid+'__segment_test'
            m['metrics'][metric]={**m['metrics'][mid],'scope':'segment test'}
            source=mid+'_2026Q3';bid=metric+'_2026Q3'
            record=deepcopy(next(x for x in packet['records'] if x['id']==m['bindings'][source]['selected_record_id']))
            record.update(id=uid('data',25000+i))
            record['value'].update(raw='20',decimal='20')
            packet['records'].append(record)
            self.add(metric,bid,source,record)
        self.update(packet)
        for k in ['2025Q3','2026Q3']:
            m['segment_scopes']={'a':dict(segment={mid:self.ref(mid+'__segment_test_2026Q3') for mid in ['revenue','group_net_income']},company={mid:self.ref(mid+'_'+k) for mid in ['revenue','group_net_income']},basis='synthetic',state='comparable',evidence_bindings=[self.ref('revenue_'+k)],limits=[])}
            if k=='2025Q3':
                with self.assertRaises(ValueError):
                    cfg.validate_mapping(m)
        dump(self.mp,m)
        value=self.full()
        rows={row['metric']:row for row in value['pages']['分部业绩']}
        for metric in ('group_net_income__segment_test','group_net_income__segment_test_share'):
            self.assertIsNotNone(value['cells'][rows[metric]['values']['period']['2026-09-30']]['value'])

    def test_mixed_securities(self):
        m,n,d=self.m,self.n,self.root/'data'
        note=d/'reading_notes/TEST.json'
        doc=json.loads(note.read_text())
        doc['notes']=[]
        for sec,pp in [('ADS',['2025Q4','2026Q1']),('ordinary',['2026Q2','2026Q3'])]:
            ids=[m['bindings']['diluted_weighted_average_shares_'+q]['selected_record_id'] for q in pp]
            doc['notes'].append(dict(id='fictional-'+sec,category='其他使用限制',record_ids=ids,source_ids=[],summary='Synthetic',scope=sec,basis=[dict(kind='company_disclosure',text='Synthetic',reference='Synthetic')],share_basis=dict(security_id=sec,coverage_start='2025-01-01',coverage_end='2026-11-06',known_by='2026-11-06',events=[],bindings=[dict(record_id=rid,measure='shares',reflected_event_ids=[]) for rid in ids])))
        self.publish_notes(doc)
        value=self.full()
        rows=[row for row in value['pages']['长期业绩'] if row['metric'] in ('research_diluted_shares','parent_eps')]
        self.assertTrue(rows)
        for row in rows:
            self.assertIsNone(value['cells'][row['values']['ltm']['2026-09-30']]['value'])

    def test_cutoff(self):
        for day in ('20261106','2026-W45-5'):
            with self.subTest(day=day),self.assertRaises(ValueError):
                self.case.run_request([self.case.target('revenue')],cutoff=day)

    def test_annual(self):
        m,d=self.m,self.root/'data'
        packet=json.loads((d/'TEST/fictional.json').read_text())
        annual=deepcopy(next(x for x in packet['records'] if x['id']==m['bindings']['cfo_2024Q4']['selected_record_id']))
        annual['context']['period'].update(label='2024FY',start='2024-01-01')
        annual['id']=uid('data',12444)
        annual['value'].update(raw='1500',decimal='1500')
        packet['records'].append(annual)
        b=self.add('cfo','cfo_year','cfo_2024Q4',annual)
        b['period'].update(start='2024-01-01',kind='annual',label='2024FY')
        b['period'].pop('slot')
        b['variant']='restated'
        refs=[self.ref('cfo_year')]+[self.ref('cfo_2025Q'+str(q)) for q in range(1,5)]
        m['period_comparability']['mix']=dict(members=refs,evidence_bindings=refs,state='comparable',basis='synthetic',limits=[],usage='ltm_yoy')
        self.update(packet)
        self.assertIsNotNone(self.read('cfo','ltm_yoy',period='2025Q4')['value'])
        self.assertIsNone(self.read('fcf','ltm_yoy',period='2025Q4')['value'])

    def test_disjoint_lease_payments_cannot_add_back_the_same_cash_twice(self):
        from itertools import combinations
        m=self.m
        packet=json.loads((self.root/'data/TEST/fictional.json').read_text())
        base='capital_expenditure_payments_2026Q3'
        prior=next(x for x in packet['records'] if x['id']==m['bindings'][base]['selected_record_id'])
        mids=('lease_principal_payments_cash','lease_liability_payments_cash','cash_interest_paid')
        for i, (mid, number) in enumerate(zip(mids, ('20','30','5'))):
            m['metrics'][mid]={**m['metrics']['capital_expenditure_payments'],'label':mid,'definition_id':mid,'meaning':mid,'measurement':mid}
            r=deepcopy(prior)
            r.update(id=uid('data',12346+i),label=mid)
            r['value'].update(decimal=number,raw=number)
            packet['records'].append(r)
            self.add(mid,mid,base,r)
        scope=m['cash_scopes']['2026Q3']
        scope['coverage']['lease']['status']='complete'
        for pid, mid in zip(('one','two'),mids):
            scope['payments'][pid]=dict(source=self.ref(mid),role='lease',direction='outflow_positive',basis='fiction')
        scope['payment_relations']={a+b:dict(left=a,right=b,kind='disjoint',basis='fiction') for a,b in combinations(scope['payments'],2)}
        partial=dict(extent='partial',basis='fiction',portion=dict(source=self.ref(mids[2]),direction='outflow_positive',basis='fiction'))
        scope['lease_cfo']=dict(one=partial,two=dict(extent='none',basis='fiction'))
        scope['evidence_bindings'].extend(mids)
        del self.n['cash_assessments']['assessment_2026Q3']
        self.update(packet)
        self.assertEqual(Decimal(self.read('fcf','period')['value']), Decimal(155))
        scope['lease_cfo']['two']=partial
        with self.assertRaisesRegex(ValueError,'互斥付款不能共用'):
            cfg.validate_mapping(m)

    def test_issuer_growth_uses_reviewed_sign_across_languages(self):
        m=self.m
        packet=json.loads((self.root/'data/TEST/fictional.json').read_text())
        rate=deepcopy(next(x for x in packet['records'] if x['id']==m['bindings']['revenue_2026Q3']['selected_record_id']))
        rate.update(id=uid('data',12346),label='Revenue YoY')
        rate['context'].update(unit='%',currency=None,dimensions=[dict(name='Comparison',value='Year-over-year'),
                                                                  dict(name='Direction',value='Decrease')])
        rate['value'].update(raw='decreased 5%',decimal='5')
        packet['records'].append(rate)
        m['metrics']['growth_rate']={**m['metrics']['revenue'],'kind':'ratio','unit':'ratio','definition_id':'company.revenue_yoy','currency':None}
        growth=self.add('growth_rate','growth','revenue_2026Q3',rate)
        metadata=growth['candidates'][0]['metadata']
        metadata['sign_meaning']='decrease magnitude'
        groups=m['period_comparability']
        del groups['revenue']
        groups['yoy']=self.group([self.ref('revenue_2025Q3'),self.ref('revenue_2026Q3')],'pending',usage='issuer_yoy',reported_growth_binding=self.ref('growth'))
        self.update(packet)
        self.assertIsNone(self.read('revenue','yoy')['value'])
        metadata['issuer_yoy']=dict(comparison='Year-over-year',sign='decrease')
        groups['yoy']['reported_growth_binding']=self.ref('growth')
        self.assertEqual(Decimal(self.read('revenue','yoy')['value']),Decimal('-0.05'))
        self.assertEqual(json.loads((self.root/'generation.json').read_text())['arithmetic_and_references']['arithmetic_failures'],[])
        source = next(cell for cell in json.loads((self.root/'candidate.json').read_text())['cells'].values()
                      if cell.get('inputs') == [rate['id']])
        self.assertEqual(source['origin'], 'derived')
        self.assertIn('−1', source['formula'])
        metadata['issuer_yoy']['comparison']='different period'
        groups['yoy']['reported_growth_binding']=self.ref('growth')
        with self.assertRaisesRegex(ValueError, '原始表头'):
            cfg.PublishedReferences(self.root/'data','TEST').mapping(m)

    def test_selection_and_issuer(self):
        m,n,d=self.m,self.n,self.root/'data'
        groups=m['period_comparability']
        packet=json.loads((d/'TEST/fictional.json').read_text())
        prior=deepcopy(next(x for x in packet['records'] if x['id']==m['bindings']['revenue_2026Q3']['selected_record_id']))
        h1=deepcopy(prior)
        h1['id']=uid('data',12345)
        h1['context']['period'].update(label='2026H1',start='2026-01-01',end='2026-06-30')
        h1['value'].update(raw='2057',decimal='2057')
        packet['records'].append(h1)
        binding=self.add('revenue','h1','revenue_2026Q3',h1)
        binding['period'].update(start='2026-01-01',end='2026-06-30',label='2026H1',kind='half',slot=1)
        old=m['bindings']['revenue_2026Q2']
        old.update(state='selection_pending',selected_record_id=None,basis='unresolved')
        m['value_conventions'].pop('revenue_2026Q2')
        n['targets'].pop('revenue_2026Q2')
        del groups['revenue']
        groups['fold']=self.group([self.ref('h1'),self.ref('revenue_2026Q1')])
        rate=deepcopy(prior);rate['id']=uid('data',12346)
        rate['context'].update(unit='%',currency=None,dimensions=[dict(name='原文变动',value='同比下降5%')])
        rate['value'].update(raw='下降5%',decimal='5')
        rate['label']='Revenue YoY'
        packet['records'].append(rate)
        m['metrics']['growth_rate']={**m['metrics']['revenue'],'kind':'ratio','unit':'ratio','definition_id':'company.revenue_yoy','currency':None}
        growth=self.add('growth_rate','growth','revenue_2026Q3',rate)
        metadata=growth['candidates'][0]['metadata']
        metadata.update(issuer_yoy=dict(comparison='同比下降5%',sign='decrease'),sign_meaning='下降幅度')
        groups['yoy']=self.group([self.ref('revenue_2025Q3'),self.ref('revenue_2026Q3')],'pending',usage='issuer_yoy',reported_growth_binding=self.ref('growth'))
        dash=deepcopy(prior);dash.update(id=uid('data',12347),value=dict(kind='missing',raw='—',reason='unknown'))
        packet['records'].append(dash)
        m['metrics']['dash']={**m['metrics']['revenue'],'definition_id':'company.dash'}
        b=self.add('dash','dash','revenue_2026Q3',dash);b['state']='bound_text'
        self.update(packet)
        with self.subTest('dash'):
            cfg.PublishedReferences(d,'TEST').mapping(m)
        del m['bindings']['dash']
        with self.subTest('selection'):
            self.assertIsNone(self.read('revenue','period',period='2026Q2')['value'])
        with self.subTest('issuer'):
            self.assertEqual(Decimal(self.read('revenue','yoy')['value']),Decimal('-0.05'))
            log=json.loads((self.root/'generation.json').read_text())
            self.assertEqual(log['arithmetic_and_references']['arithmetic_failures'],[])
