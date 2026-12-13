"""Entirely fictional data. Never reads or writes project company data."""
import calendar
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from uuid import UUID
from ..reader import publication


def uid(prefix, n):
    return prefix+'_'+str(UUID(int=n,version=4))


def dump(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')


def publish_fixture(data_root, company, transaction_id, audited_files, checks):
    """Publish ONLY fictional fixture facts explicitly accepted by the calling test.

    This synthetic approval constructor must never be used for real audit packets.
    Admission adversarial tests supply independent classifications instead.
    """
    from schemas.normalize_admission import digest, raw_digest
    data_root = Path(data_root)
    path = data_root / 'normalize' / (company + '.json')
    review = None
    raws = [json.loads(p.read_text()) for p in (data_root / company).rglob('*.json')]
    notes_path = data_root / 'reading_notes' / (company + '.json')
    notes_package = json.loads(notes_path.read_bytes()) if notes_path.exists() else None
    notes = notes_package['notes'] if notes_package else []
    # This factory creates a synthetic audited scope; independent adversarial
    # tests never use it to infer real source roles or repair broken coverage.
    reported_sources = {s['source_id'] for s in (notes_package or {}).get('covered_sources', [])}

    raw_rows = []
    for packet in raws:
        for record in packet['records']:
            # Test-only synthetic classifications; real review must never be
            # inferred from the current data or existence of a note.
            limits = [{'note_id': n['id'], 'note_sha256': digest(n)} for n in notes
                      if n['category'] is not None and record['id'] in n['record_ids']]
            raw_rows.append({'id': record['id'], 'category': 'use_limited' if limits else 'uncontested',
                             'disposition': 'save', 'record_sha256': raw_digest(packet, record),
                             'approval_ref': 'synthetic fixture authorization; never real user approval',
                             'limitations': limits})
    raw_review = {'schema_version': '1.0', 'kind': 'raw_admission',
                  'subject_id': raws[0]['subject']['id'],
                  'review_ref': 'synthetic fixture classification', 'records': raw_rows,
                  'source_roles': {p['source']['id']: {
                      'role': 'reported' if p['source']['id'] in reported_sources else 'excluded',
                      'basis': 'synthetic fixture declared scope; never real audit',
                      'source_sha256': digest({'subject': p['subject'], 'source': p['source']})} for p in raws}}
    if path.exists():
        package = json.loads(path.read_text())
        targets = {r['id']: (p, r) for p in raws for r in p['records']}
        rows = []
        for record in package['records']:
            packet, target = targets[record['target_record_id']]
            rows.append({'id': record['id'],
                         'category': ('adjust_' if record['adjust'] else 'retain_') + record['fact_status'],
                         'record_sha256': digest(record),
                         'raw_dependencies': [{'record_id': target['id'],
                                               'record_sha256': raw_digest(packet, target), 'status': 'confirmed'}],
                         'approval_ref': 'synthetic fixture authorization; never real user approval'})
        review = {'schema_version': '1.0', 'kind': 'normalize_admission', 'timezone': 'Asia/Shanghai',
                  'subject_id': package['subject']['id'],
                  'review_ref': 'src/finance_display/tests/fixtures.py synthetic fixture', 'records': rows}
    return publication.publish(data_root, company, transaction_id, audited_files, checks,
                               normalize_review=review, raw_review=raw_review)


def fixture(root, first=2012, last=2026):
    root=Path(root)
    data=root/'data'
    data.mkdir()
    entity={'id':uid('entity',1),'name':'虚构验证公司（非真实财务数据）'}
    sid=uid('source',2)
    source={'id':sid,'title':'虚构财务记录测试集','source_type':'company_filing',
            'publisher':{'name':'虚构验证公司'},'published_at':'2026-11-05','url':'https://example.invalid/fictional'}
    periods=[]
    for y in range(first,last+1):
        for q in range(1,5):
            if y==2026 and q>3:break
            m=q*3
            periods.append({'id':f'{y}Q{q}','label':f'{y}Q{q}','start':f'{y}-{m-2:02}-01',
                            'end':f'{y}-{m:02}-{calendar.monthrange(y,m)[1]}','year':y,'slot':q})
    flow={'revenue':1000,'gross_profit':600,'operating_profit':300,'parent_net_income':200,
          'cfo':300,'capex':100,'sbc':30,'tax_expense':60,'ebt':240,'cogs':400,'wc_cash_flow':10,
          'acquisitions':20,'disposals':5,'dividends':40,'buybacks':60,'borrowings':10,
          'principal_repayments':20,'equity_issuance':1,'lease_consistent_operating_profit':300,
          'research_expense':90,'operating_expenses':300,'segment_revenue':700,'segment_profit':210,'kpi_sales':100}
    stock={'parent_equity':2000,'consolidated_equity':2200,'debt_including_leases':800,
           'deductible_cash':400,'nonoperating_assets':500,'trade_receivables':100,
           'inventory':80,'trade_payables':90,'end_shares':100}
    metrics=[]; records=[]; n=100
    for name,base in {**flow,**stock,'diluted_weighted_average_shares':100,'group_net_income':210,
                      'noncontrolling_net_income':10}.items():
        kind='number' if name=='diluted_weighted_average_shares' else 'shares' if name=='end_shares' else 'stock' if name in stock else 'flow'
        unit='shares' if kind=='shares' or name=='diluted_weighted_average_shares' else 'number' if name=='kpi_sales' else 'money'
        currency=None if unit!='money' else 'USD'
        metric={'id':name,'label':name,'kind':kind,'unit':unit,'currency':currency,'frequency':'Q',
                'scope':'虚构合并范围；归母项目按假设归母','display_scale':'1','bindings':{}}
        for i,p in enumerate(periods):
            n+=1; rid=uid('data',n)
            value=str(base+i) if name not in ('tax_expense','ebt','end_shares','diluted_weighted_average_shares','noncontrolling_net_income') else str(base)
            period={'label':p['label'],'instant':p['end']} if kind in ('stock','shares') else {k:p[k] for k in ('label','start','end')}
            records.append({'id':rid,'origin':'source','label':name,'value':{'kind':'decimal','raw':value,'decimal':value},
                            'context':{'period':period,'unit':'股' if unit=='shares' else 'USD' if currency else '件','scale':'1',
                                       'currency':currency,'source_notes':['全部内容虚构，仅验证工程行为。']}})
            metric['bindings'][p['id']]={'record_id':rid,'selection_basis':'虚构测试：唯一对应正式输入',
                                        'comparability':'fictional_v1','locator':'虚构表/'+name,'scope_basis':'测试明确映射'}
            if kind=='shares':metric['bindings'][p['id']]['share_basis']='original'
            if name=='diluted_weighted_average_shares':
                metric['bindings'][p['id']].update(share_basis='unified',share_basis_date='2026-11-06')
        if unit=='number':metric['display_unit']='件'
        metrics.append(metric)
    for name in ('revenue','gross_profit','operating_profit','parent_net_income','cfo','capex','research_expense','operating_expenses','group_net_income','ebt'):
        m=deepcopy(next(x for x in metrics if x['id']==name));m['id']='normalized_'+name
        for b in m['bindings'].values():b['normalized']={'coverage':'complete','basis':'虚构测试无一次性项目；非真实研究裁决','adjustments':[],'omitted':{}}
        metrics.append(m)
    packet={'schema_version':'0.2.0','subject':entity,'source':source,'records':records}
    before={}; tx=publication.begin(data,'TEST',before,'测试授权；非真实公司',initialize=True)
    path=data/'TEST'/'fictional.json';dump(path,packet)
    note={'schema_version':'0.1.0','kind':'reading_notes','subject':entity,
          'covered_sources':[{'source_id':sid,'content_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}],
          'notes':[],'source_availability':[]}
    share_ids = [b['record_id'] for m in metrics if m['id']=='diluted_weighted_average_shares'
                 for b in m['bindings'].values()]
    basis = {'kind':'company_disclosure','text':'虚构无股份事件的完整覆盖','reference':'合成测试'}
    note['notes'].append({'id':'fixture-period-share-basis','category':'其他使用限制',
        'record_ids':share_ids,'source_ids':[],'summary':'虚构期间股数的统一口径',
        'scope':'虚构稀释加权平均股数','basis':[basis],
        'share_basis':{'security_id':'fixture_period_ordinary','coverage_start':periods[0]['start'],
                      'coverage_end':'2026-11-06','known_by':'2026-11-06','events':[],
                      'bindings':[{'record_id':rid,'measure':'shares','reflected_event_ids':[]} for rid in share_ids]}})
    dump(data/'reading_notes'/'TEST.json',note)
    norm={'schema_version':'0.2.0','kind':'normalize','subject':entity,'records':[]}
    dump(data/'normalize'/'TEST.json',norm)
    publish_fixture(data,'TEST',tx['transaction_id'],publication.snapshot(data,'TEST'),
                        {k:'合成测试，不是实际财务审核' for k in ('forward','reverse','data_only')})
    rows=[{'metric':'revenue','page':'Reported 利润表','group':'原披露','views':['period']},
          {'metric':'parent_equity','page':'Reported 资产负债表','group':'原披露','views':['period']},
          {'metric':'cfo','page':'Reported 现金流量表','group':'原披露','views':['period']},
          {'metric':'kpi_sales','page':'主要经营指标','group':'原披露','views':['period']}]
    plan={'version':1,'company':'TEST','display_name':entity['name'],'currency':'USD','as_of':'2026-11-06',
          'timezone':'Asia/Shanghai','default_frequency':'Q','display_start':'2019-01-01',
          'source_roles':{sid:{'role':'reported','basis':'合成公司披露身份，仅测试'}},
          'calendars':{'Q':periods},'metrics':metrics,'rows':rows,
          'expenses':[{'metric':'research_expense','label':'研发费用'}],
          'segments':[{'id':'fiction','name':'虚构分部','revenue':'segment_revenue','profit':'segment_profit',
                       'totals':{'profit':'operating_profit'}}]}
    dump(root/'plan.json',plan)
    return plan,data
