"""Recover a named flow from a complete disclosed breakdown, preserving all source columns."""
from . import cash_sources, configuration as cfg


def comparison_leg(mapping, source):
    if 'breakdown' not in source:
        return cash_sources.metadata(mapping, source)
    fact=mapping.get('reported_breakdowns',{}).get(source['breakdown'])
    if fact is None or cfg.digest(fact)!=source['identity_sha256']:
        raise ValueError('期间选列引用的已核组成已变化')
    return metadata(mapping,fact)


def metadata(mapping,fact):
    anchor,metric=cash_sources.binding(mapping,fact['anchor'])
    if any(s.get('kind') not in (None,'remainder') for s in fact['parts']):
        raise ValueError('完整披露组成仅接受直接记录或完整期间恢复')
    parts=[cash_sources.metadata(mapping,s) for s in fact['parts']]
    period=parts[0][0]
    if any(cfg._period_identity(p)!=cfg._period_identity(period) or m['currency']!=metric['currency']
           for p,m,_ in parts):
        raise ValueError('流量组成的实际日期或币种不一致')
    if not anchor['period']['start']<=period['start']<=period['end']<=anchor['period']['end']:
        raise ValueError('组成超出已核指标的真实列报期间')
    definitions=[m['definition_id'] for _,m,_ in parts]
    if fact['method']=='issuer_cash_payments':
        if metric['definition_id']!='company.reported_fcf' or definitions!=['cfo','capital_expenditure_payments']:
            raise ValueError('公司现金桥须逐项核定经营现金流与实际资本付款')
        if not any(scope['cfo']==fact['parts'][0] and any(
                item['source']==fact['parts'][1] and item['role']=='company_capex' and item['direction']=='outflow_positive'
                for item in scope['payments'].values()) for scope in mapping.get('cash_scopes',{}).values()):
            raise ValueError('公司现金桥须引用已核同季经营现金流及按支出正额列示的实际付款')
        if cfg._period_identity(period)!=cfg._period_identity(anchor['period']) or parts[0][2]!=fact['variant']:
            raise ValueError('公司现金桥须使用同季度且对应目标列报的经营现金流')
    elif len({m['measurement'] for _,m,_ in parts})!=len(parts) or any(
             m['definition_id']!=metric['definition_id'] or m['attribution']!=metric['attribution'] or m['scope']!=metric['scope']
             or v!=fact['variant'] for _,m,v in parts):
        raise ValueError('完整互斥拆分须为同一定义、归属及列报')
    ids=[r['binding_id'] for s in fact['parts'] for r in cash_sources.leaves(s)]
    records=[mapping['bindings'][i]['selected_record_id'] for i in ids]
    if None in records or len(set(records))!=len(records):
        raise ValueError('组成所选来源重复或无正式记录')
    return period,metric,fact['variant']


def build(table,series,mapping,*,requested_bindings=None):
    for key,fact in mapping.get('reported_breakdowns',{}).items():
        if requested_bindings is not None and fact['anchor']['binding_id'] not in requested_bindings:
            continue
        period,_,variant=metadata(mapping,fact)
        metric=mapping['bindings'][fact['anchor']['binding_id']]['metric']
        target=(metric,'reported',period['start'],period['end'],variant)
        if target in series:
            raise ValueError('已存在同口径直接金额或重复组成：'+key)
        refs=[]
        for s in fact['parts']:
            p,_,v=cash_sources.metadata(mapping,s)
            bs=[mapping['bindings'][r['binding_id']] for r in cash_sources.leaves(s)]
            mid=bs[0]['metric']
            ref=series.get((mid,'reported',p['start'],p['end'],v))
            if not ref and s.get('kind')=='remainder':
                from .windows import recover
                direct=[series.get((mid,'reported',b['period']['start'],b['period']['end'],v)) for b in bs]
                if all(direct):
                    ref=recover(table,'reported-part|'+key+'|'+mid,direct[0],direct[1:],p,
                                dict(state='comparable',basis=s['basis']))
            if not ref:
                ref=table.missing('reported-part|'+key+'|'+mid,p,'input_pending','组成的已选期间输入尚无具名金额。')
            refs.append(ref)
        weights=[1,-1] if fact['method']=='issuer_cash_payments' else None
        ref=table.formula('reported-breakdown|'+key,'sum',refs,weights=weights,period=period,
                          qualification=dict(state='comparable',basis=fact['basis'],limits=fact['limits']))
        series[target]=ref
