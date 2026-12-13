"""Fictional published inputs and reviewed mappings for selected-entry integration tests."""
import json
from pathlib import Path
from .. import configuration as config, cash_facts
from .fixtures import fixture, dump


def create(root):
    plan, data = fixture(root, 2019, 2026)
    packet = json.loads((data/'TEST/fictional.json').read_text())
    records = {r['id']: r for r in packet['records']}
    pub = json.loads((data/'publications/TEST.json').read_text())
    source = packet['source']['id']
    mapping = dict(schema_version='1.0.0', kind='finance_display_mapping', company='TEST',
        publication={'transaction_id':pub['transaction_id']}, sources={source:dict(path='TEST/fictional.json',
        sha256=pub['files']['TEST/fictional.json'],identity_sha256=config.digest({'subject':packet['subject'],'source':packet['source']}))},
        metrics={},bindings={},value_conventions={},period_comparability={},cash_scopes={})
    definitions = config.public_definitions()
    names = ['revenue','gross_profit','operating_profit','parent_net_income','ebt','tax_expense',
             'noncontrolling_net_income','group_net_income','cfo','capital_expenditure_payments',
             'shares_outstanding','diluted_weighted_average_shares']
    for name in names:
        original = {'shares_outstanding':'end_shares','capital_expenditure_payments':'capex'}.get(name,name)
        old = next(m for m in plan['metrics'] if m['id']==original)
        spec = definitions[name]
        mapping['metrics'][name] = dict(definition_id=name,label=spec['label'],meaning='虚构测试经济对象 '+name,
            kind=spec['kind'],unit=spec['unit'],currency=old['currency'],scope='虚构合并范围',
            attribution='母公司' if name=='parent_net_income' else '合并',measurement='虚构同口径 '+name)
        members=[]
        for period in plan['calendars']['Q']:
            rid = old['bindings'][period['id']]['record_id']; record=records[rid];ctx=record['context']
            bid=name+'_'+period['id']
            p=(dict(kind='instant',label=period['id'],instant=period['end']) if name=='shares_outstanding' else
               dict(kind='quarter',label=period['id'],fiscal_year=period['year'],slot=period['slot'],start=period['start'],end=period['end']))
            mapping['bindings'][bid]=dict(metric=name,period=p,variant='original',basis='虚构唯一已核绑定',state='bound_numeric',selected_record_id=rid,
                candidates=[dict(source_id=source,record_id=rid,record_sha256=config.digest(record),basis='虚构测试绑定',
                metadata=dict(label=record['label'],unit=ctx['unit'],scale=ctx['scale'],currency=ctx['currency'],
                    column_role='reported',measure_role='reported_measure',locator='虚构表/'+original,sign_meaning='原披露数值'))])
            if spec['kind']=='flow':
                mapping['value_conventions'][bid]=dict(convention='expense_positive' if name=='tax_expense' else 'profit_contribution',basis='虚构正向金额',evidence_bindings=[bid])
            members.append(bid)
        if spec['kind']=='flow':
            refs=[dict(binding_id=b,identity_sha256=config.binding_identity(mapping,b)) for b in members]
            mapping['period_comparability'][name]=dict(members=refs,evidence_bindings=refs,
                member_scope='pairwise_equivalent',state='comparable',basis='虚构期间同口径',limits=[])
    normal=dict(schema_version='1.0.0',kind='finance_display_normalization',company='TEST',publication=mapping['publication'],
        timezone='Asia/Shanghai',formal_normalize=dict(path='normalize/TEST.json',sha256=pub['files']['normalize/TEST.json']),
        targets={},relationships={},cash_assessments={})
    for bid,b in mapping['bindings'].items():
        if mapping['metrics'][b['metric']]['kind']!='flow':continue
        normal['targets'][bid]=dict(mapping=dict(binding_id=bid,identity_sha256=config.binding_identity(mapping,bid)),
            state='ready',coverage='no_target_judgments',judgments=[],basis='虚构已核无适用判断',scope='虚构本期对象',
            layer={'ebt':'pretax','tax_expense':'tax','noncontrolling_net_income':'other','cfo':'cash_flow','capital_expenditure_payments':'cash_flow'}.get(b['metric'],b['metric']))
    for period in plan['calendars']['Q']:
        cfo='cfo_'+period['id'];capex='capital_expenditure_payments_'+period['id'];sid=period['id']
        ref=lambda bid:dict(binding_id=bid,identity_sha256=config.binding_identity(mapping,bid))
        mapping['cash_scopes'][sid]=dict(cfo=ref(cfo),payments={'ppe':dict(source=ref(capex),role='company_capex',direction='outflow_positive',basis='虚构设备付款')},
            coverage={k:dict(status='not_identified' if k=='lease' else 'complete',basis='虚构完整范围') for k in ('company_capex','intangible','lease')},
            payment_relations={},lease_cfo={},basis='虚构现金范围',evidence_bindings=[cfo,capex])
        normal['cash_assessments']['assessment_'+sid]=dict(cash_scope_id=sid,scope_identity_sha256=cash_facts.scope_identity(mapping,sid),
            targets={bid:dict(target_id=bid,identity_sha256=config.digest(normal['targets'][bid])) for bid in (cfo,capex)},
            state='ready',treatment='inherit_reported',basis='虚构无现金调整',evidence_bindings=[cfo,capex],judgment_ids=[],
            evidence_identity_sha256=cash_facts.evidence_identity(mapping,[cfo,capex]))
    config.validate_mapping(mapping);config.validate_normalization(normal,mapping)
    dump(Path(root)/'config/finance_display/TEST.mapping.json',mapping)
    dump(Path(root)/'config/finance_display/TEST.normalization.json',normal)
    return mapping,normal
