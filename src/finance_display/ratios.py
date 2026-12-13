"""Same-period rates and explicit segment containment; no source discovery."""
from .windows import partition, qualification, same_object_groups
from .segment_facts import ROLES


def add(table,series,mapping):
    bindings=mapping['bindings']; metrics=mapping['metrics']
    def binding_series(bid,version):
        b=bindings[bid];p=b['period']
        return series.get((b['metric'],version,p.get('start'),p.get('end',p.get('instant')),b['variant']))
    # Research multi-quarter profits use the already calculated quarter results.
    # A qualification group is a member set, not a formula or replacement amount.
    groups=same_object_groups(mapping)
    for gid,f in mapping.get('period_comparability',{}).items():
        if f.get('usage'):continue
        bs=[bindings[x['binding_id']] for x in f['members']]
        if not bs or bs[0]['metric'] not in ('group_net_income','parent_net_income'):continue
        bs.sort(key=lambda b:b['period'].get('start',''))
        ps=[b['period'] for b in bs]
        if any(p.get('kind')!='quarter' for p in ps):continue
        if ps[0]['start'][:4]!=ps[-1]['end'][:4] or not partition(ps,ps[0]['start'],ps[-1]['end']):continue
        refs=[binding_series(x['binding_id'],'normalized') for x in f['members']]
        if not all(refs):continue
        key=(bs[0]['metric'],'normalized',ps[0]['start'],ps[-1]['end'],'original')
        if key not in series:
            series[key]=table.formula('native-research|'+gid,'sum',refs,period={'start':key[2],'end':key[3]},
                qualification=qualification(groups,[x['binding_id'] for x in f['members']]))
    specs={'tax_expense':('effective_tax_rate','ebt',True),
           'fcf':('fcf_parent_ratio','parent_net_income',False),
           'capex':('capex_rate','revenue',False)}
    for (mid,version,start,end,variant),ref in list(series.items()):
        if mid not in specs or (mid=='tax_expense' and version!='reported'):continue
        name,denominator,nonzero=specs[mid]
        denom=series.get((denominator,version,start,end,variant))
        if not denom:continue
        out='rate|'+version+'|'+name+'|'+str(start)+'|'+end+'|'+variant
        table.formula(out,'ratio',[ref,denom],period={'start':start,'end':end},nonzero=nonzero)
        series[(name,version,start,end,variant)]=out
    # A missing complete FCF remains missing. Its explicit known part gets a
    # separate named ratio with the same complete denominator, never a bound.
    for (mid,version,start,end,variant),ref in list(series.items()):
        if mid not in ('fcf_margin','fcf_parent_ratio','capex_rate'):continue
        cell=table.cells[ref];inputs=cell['calculation']['operands']
        if len(inputs)!=2:continue
        numerator,denominator=inputs;part=(table.cells[numerator].get('available') or {})
        if part.get('kind')!='known_part' or part.get('metric') not in table.cells:continue
        if table.cells[denominator]['value'] is None:continue
        known=table.formula(ref+'|known','ratio',[part['metric'],denominator],period=cell['period'])
        table.cells[known].update(result_kind='known_part',has_limitations=True,complete_target=ref)
        cell['available']={'kind':'known_part','metric':known,'detail':'只对应已核部分；完整目标条件保持。'}
    for sid,f in mapping.get('segment_scopes',{}).items():
        for layer in ROLES:
            if layer not in f['segment'] or layer not in f['company']:continue
            bid=f['segment'][layer]['binding_id'];b=bindings[bid];p=b['period']
            num=binding_series(bid,'reported');den=binding_series(f['company'][layer]['binding_id'],'reported')
            if not num or not den:continue
            qual={k:f[k] for k in ('state','basis','limits')}
            name=b['metric']+'_share';ref=table.formula('segment-share|'+sid+'|'+layer,'ratio',[num,den],period=p,qualification=qual)
            series[(name,'reported',p['start'],p['end'],b['variant'])]=ref
            if layer=='revenue' or 'revenue' not in f['segment']:continue
            revenue=binding_series(f['segment']['revenue']['binding_id'],'reported')
            if revenue:
                name=b['metric']+'_margin';ref=table.formula('segment-margin|'+sid+'|'+layer,'ratio',[num,revenue],period=p,qualification=qual)
                series[(name,'reported',p['start'],p['end'],b['variant'])]=ref
