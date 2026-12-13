"""Ordinary FCF growth for the same non-overlapping payment objects on both sides."""
from . import cash_sources

def record(graph,scope,assessment,version,variant,cfo,payments,portions,contained,disjoint):
    if version=='normalized' and (assessment or {}).get('state')!='ready':
        return
    full={}
    for pid,payment in payments.items():
        if not payment.complete:continue
        spec=scope['payments'][pid];b=graph.mapping['bindings'][cash_sources.leaves(spec['source'])[0]['binding_id']]
        key=(b['metric'],spec['role'])
        if key in full:raise ValueError('同一期现金对象存在竞争付款')
        full[key]=(pid,payment.reference)
    by_pid={pid:key for key,(pid,_) in full.items()}
    # Record only the deductions actually supported for a single included payment.
    credits={}
    for key,(pid,ref) in full.items():
        claims=[]
        for lease in scope['lease_cfo']:
            if lease!=pid and lease not in contained[pid]:continue
            rule=scope['lease_cfo'][lease];extent=rule['extent']
            if extent=='none':continue
            credit=payments[lease] if extent=='full' else portions.get(lease)
            if not credit or not credit.complete or any(frozenset((old,lease)) not in disjoint for old,_ in claims):
                continue
            claims.append((lease,credit.reference))
        credits[key]=[ref for _,ref in claims]
    signature=(version,graph.period['start'],graph.period['end'],variant)
    graph.comparison_parts[signature]=dict(scope_id=graph.current,cfo=cfo,items=full,credits=credits,
        objects=frozenset((graph.mapping['bindings'][cash_sources.leaves(v['source'])[0]['binding_id']]['metric'],v['role']) for v in scope['payments'].values()),
        names={k:graph.mapping['metrics'][k[0]]['label'] for k in full},
        limitations=[v['basis'] for v in scope['coverage'].values() if v['status'] in ('unassessed','partial')],
        disjoint={frozenset(by_pid[p] for p in pair) for pair in disjoint if all(p in by_pid for p in pair)},
        )

def attach(table,inventory,version,periods,comparison,output,eligibility,variants,metric='fcf'):
    """Each side is an actual quarter or a consecutive four-quarter window."""
    c=table.cells[output]
    if c['value'] is not None or c.get('reason') in ('endpoint_invalid','negative_base','zero_base','currency_mismatch'):return
    parts=periods+comparison
    eligibility=eligibility.get('common_qualification',eligibility)
    if eligibility['state']!='comparable':return
    entries=[inventory.get((version,p['start'],p['end'],variant)) for p,variant in zip(parts,variants)]
    if not all(entries):return
    common=set.intersection(*(set(e['items']) for e in entries))
    reviewed={(p['metric'],p['role']) for p in eligibility.get('common_payments',[])}
    if reviewed and not reviewed<=common:return
    chosen=[]
    for key in sorted(reviewed or common,key=lambda k:(k[1]!='company_capex',k)):
        if all(frozenset((key,other)) in e['disjoint'] for e in entries for other in chosen):
            chosen.append(key)
    if not chosen:return
    if reviewed and set(chosen)!=reviewed:return
    subtotals=[]
    shared=metric+'-common|'+version+'|'+'+'.join(metric+'@'+role for metric,role in chosen)
    for p,e,variant in zip(parts,entries,variants):
        payments=[e['items'][key][1] for key in chosen]
        credits=list(dict.fromkeys(ref for key in chosen for ref in e['credits'][key]))
        prefix=shared+'|'+p['start']+'|'+p['end']+'|'+variant
        def subtotal_of(refs, role):
            if len(refs)==1:return refs[0]
            ref=table.formula(prefix+'|'+role,'sum',refs,period=p)
            table.cells[ref]['label']=role
            return ref
        capex=subtotal_of(payments,'共同已核资本付款')
        if metric=='capex':
            subtotals.append(capex)
            continue
        operands=[e['cfo'],capex]
        if credits:operands.append(subtotal_of(credits,'已包含且在CFO扣除的租赁付款'))
        subtotal=table.formula(prefix,'sum',operands,weights=[1,-1,1][:len(operands)],period=p)
        table.cells[subtotal].update(result_kind='known_part',has_limitations=True,
            detail='原分类经营现金流减两端共同已核付款，仅加回其中已证实也在经营现金流扣除的租赁付款。其他付款及未量化交集保留。')
        excluded=[name for k,name in e['names'].items() if k not in chosen]
        table.cells[subtotal]['detail']+=' 共同扣除：'+'、'.join(e['names'][k] for k in chosen)+'。'
        if excluded:table.cells[subtotal]['detail']+=' 未纳入本次共同范围：'+'、'.join(excluded)+'。'
        table.cells[subtotal]['detail']+=' '.join(e['limitations'])
        subtotals.append(subtotal)
    if not comparison:
        detail = '仅加总本窗口各期共同核实的付款范围，其他付款、包含及租赁交集见季度明细。'
        known = table.formula(output+'|known-window','sum',subtotals,period=c['period'],qualification=eligibility)
        if table.cells[known]['value'] is not None:
            table.cells[known].update(result_kind='known_part',has_limitations=True,detail=detail,
                                      complete_target_inputs=c['calculation']['operands'])
            c['available'] = dict(kind='known_part',metric=known,detail=detail)
        return
    n=len(periods);ends=[]
    for side,refs,ps in [('current',subtotals[:n],periods),('prior',subtotals[n:],comparison)]:
        ends.append(refs[0] if len(refs)==1 else table.formula(output+'|common-window|'+side,'sum',refs,
                    period=dict(start=ps[0]['start'],end=ps[-1]['end'],window_years=1)))
    known=table.formula(output+'|common-growth','growth',ends,period=c['period'],qualification=eligibility)
    table.cells[known]['comparison_period']=table.cells[ends[1]]['period']
    if table.cells[known]['value'] is not None:
        table.cells[known].update(result_kind='known_part',has_limitations=True)
        c['available']=dict(kind='known_part',metric=known,detail='仅比较两端相同的已核付款组成，完整目标的剩余条件见各期输入。')
