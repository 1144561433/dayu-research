"""Period arithmetic on explicitly qualified members. No record selection by amount."""
from datetime import date,timedelta


def partition(periods,start,end):
    if not periods:return False
    cursor=date.fromisoformat(start)
    for p in sorted(periods,key=lambda p:p['start']):
        if date.fromisoformat(p['start'])!=cursor:return False
        if p['end']<p['start']:return False
        cursor=date.fromisoformat(p['end'])+timedelta(days=1)
    return cursor==date.fromisoformat(end)+timedelta(days=1)


def complete_ltm_periods(periods):
    """Recognize a complete reporting year from its actual consecutive periods."""
    kinds = {p.get('kind') for p in periods}
    if not ((kinds == {'quarter'} and len(periods) == 4) or
            (kinds == {'half'} and len(periods) == 2)):
        return False
    return partition(periods, min(p['start'] for p in periods), max(p['end'] for p in periods))


def recover(table,key,whole,parts,target,qualification):
    """DR-02; caller supplies same-object comparable membership, not a formula graph."""
    w=table.cells[whole];ps=[table.cells[r]['period'] for r in parts]
    if not partition([target,*ps],w['period']['start'],w['period']['end']):
        raise ValueError('Target and independent periods do not partition the whole')
    return table.formula(key,'sum',[whole,*parts],weights=[1,*[-1]*len(parts)],period=target,qualification=qualification)


def window(table,key,refs,start,end,qualification):
    if len(refs) not in (2,4):raise ValueError('LTM must use four quarters or two halves')
    if not partition([table.cells[r]['period'] for r in refs],start,end):raise ValueError('LTM has a gap or overlap')
    return table.formula(key,'sum',refs,period=dict(start=start,end=end,window_years=1),qualification=qualification)


def same_object_groups(mapping):
    """Keep exact members, including explicit pending, never select by matching values."""
    result={}
    for gid,fact in mapping.get('period_comparability',{}).items():
        if fact.get('usage'):continue
        members=frozenset(x['binding_id'] for x in fact['members'])
        result.setdefault(members,[]).append((gid,fact))
    return result


def qualification(groups,members):
    selected=groups.get(frozenset(members),[])
    if not selected:
        members=frozenset(members)
        selected=[(gid,f) for ids,items in groups.items() if members<=ids for gid,f in items if f.get('member_scope')=='pairwise_equivalent']
    if not selected:return dict(state='pending',basis='本组实际跨期范围尚无已核适用关系')
    states={f['state'] for _,f in selected}
    if len(states)>1:return dict(state='pending',basis='同一成员组存在相冲突的口径判断')
    return dict(state=next(iter(states)),basis='\n'.join(f['basis'] for _,f in selected),
                evidence_groups=[k for k,_ in selected],limits=[s for _,f in selected for s in f['limits']])


def recover_expenses(table,series,mapping,normal,calendar=None):
    """DR-02: recover an actual additive fiscal slot from an explicitly qualified partition."""
    from .reported_period_facts import _partition
    from collections import defaultdict
    by_binding={t['mapping']['binding_id']:tid for tid,t in normal['targets'].items()}
    groups=same_object_groups(mapping)
    direct={(b['metric'],b['variant'],b['period'].get('start'),b['period'].get('end')) for b in mapping['bindings'].values()}
    candidates=defaultdict(list)
    for gid,f in mapping.get('period_comparability',{}).items():
        if f.get('usage') or f['state']!='comparable' or not 2<=len(f['members'])<=5:continue
        bids=[r['binding_id'] for r in f['members']]
        bindings=[mapping['bindings'][bid] for bid in bids]
        if qualification(groups,bids)['state']!='comparable':continue
        first=bindings[0];metric=mapping['metrics'][first['metric']]
        if metric['kind']!='flow' or metric['unit']!='money' or calendar is None:continue
        identities={(b['metric'],b['variant'],b['period'].get('fiscal_year')) for b in bindings}
        if len(identities)!=1 or not all(b['period'].get('start') for b in bindings):continue
        mid,variant,year=identities.pop()
        if year is None:continue
        for target in calendar.parts(year):
            if not target['start'] or not target['end']:continue
            ordered=_partition(mapping,bids,target)
            if ordered:candidates[mid,variant,target['start'],target['end']].append((gid,f,ordered,target))
    for (mid,variant,start,end),options in candidates.items():
        if len(options)!=1 or (mid,variant,start,end) in direct:continue
        gid,f,bids,target=options[0]
        bindings=[mapping['bindings'][bid] for bid in bids]
        for version in ('reported','normalized'):
            dest=(mid,version,start,end,variant)
            if dest in series:continue
            # Complete research-profit subtotals have tax/attribution and
            # cross-level effects. They cannot be differenced between periods.
            if version=='normalized' and mapping['metrics'][mid]['definition_id'] in {
                    'gross_profit','operating_profit','ebt','group_net_income','parent_net_income'}:continue
            refs=[series.get((mid,version,b['period']['start'],b['period']['end'],variant)) for b in bindings]
            if not all(refs):continue
            if version=='normalized':
                tids=[by_binding.get(bid) for bid in bids]
                if any(tid is None or normal['targets'][tid]['state']!='ready' for tid in tids):continue
                eligible=True
                for tid in tids:
                    target_fact=normal['targets'][tid]
                    if target_fact['coverage']=='no_target_judgments' and not target_fact['judgments']:
                        continue
                    cell=table.cells.get('normalized|'+tid+'|input')
                    receipts=[] if cell is None else [table.evidence[n] for n in cell['notes'] if table.evidence[n].get('kind')=='normalize_read']
                    if len(receipts)!=1 or any(d['treatment']!='retained' for r in receipts for d in r['decisions']):eligible=False
                if not eligible:continue
            ref='recovery|'+gid+'|'+version
            recover(table,ref,refs[0],refs[1:],target,dict(state='comparable',basis=f['basis'],evidence_groups=[gid],limits=f['limits']))
            series[dest]=ref


def research_qualification(table, refs, treatment, proof):
    by_end = treatment.get('judgments_by_end', {})
    found = set()
    missing = set()
    for ref in refs:
        root = table.cells[ref]
        required = set(by_end.get(root['period']['end'], treatment['judgments']))
        if not required:
            continue
        seen = set()
        decisions = set()
        stack = [ref]
        while stack and required - decisions:
            child = stack.pop()
            if child in seen:
                continue
            seen.add(child)
            cell = table.cells[child]
            for nid in cell.get('notes', []):
                note = table.evidence[nid]
                decisions.update(d['id'] for d in note.get('decisions', []) if d['treatment'] != 'omitted')
            stack.extend(r for op in (cell.get('calculation') or {}).get('operands', [])
                         if (r := op if isinstance(op,str) else op.get('reference')) in table.cells)
        found.update(decisions)
        if by_end:
            missing.update(required - decisions)
    missing.update(set(treatment['judgments']) - found)
    status = {'aligned':'comparable','residual_unresolved':'pending','incomparable':'incomparable'}[treatment['coverage']]
    basis = treatment['basis']
    if missing:
        status = 'pending'
        basis += ' 实际期间输入未承接全部指定批准判断。'
    return dict(state=status,basis=basis,**proof)


def apply_windows(table,series,mapping,normal=None):
    """Produce LTM once for an explicitly qualified set of four quarters or two halves."""
    claimed=set()
    for gid,f in mapping.get('period_comparability',{}).items():
        if f.get('usage'):continue
        bids=[x['binding_id'] for x in f['members']]
        bindings=[mapping['bindings'][bid] for bid in bids]
        if not complete_ltm_periods([b['period'] for b in bindings]):continue
        bindings.sort(key=lambda b:b['period']['start'])
        periods=[b['period'] for b in bindings]
        start,end=periods[0]['start'],periods[-1]['end']
        mid=bindings[0]['metric'];qual=dict(state=f['state'],basis=f['basis'],evidence_groups=[gid],limits=f['limits'])
        for version in ('reported','normalized'):
            refs=[series.get((b['metric'],version,b['period']['start'],b['period']['end'],b['variant'])) for b in bindings]
            if not all(refs):continue
            assessment=(normal or {}).get('comparison_effects',{}).get(gid) if version=='normalized' else None
            actual=research_qualification(table,refs,assessment,dict(evidence_groups=[gid],limits=f['limits'])) if assessment else qual
            ref=window(table,'ltm|'+version+'|'+gid,refs,start,end,actual)
            key=(mid,version,start,end,'ltm')
            if key in claimed:
                # No precedence between competing selections for the same window.
                ref=table.missing('|'.join(('ltm-conflict',mid,version,start,end)),table.cells[ref]['period'],
                    'scope_pending','同一窗口存在多组跨期判断，须先统一成员和口径。',
                    unit=table.cells[ref]['unit'],currency=table.cells[ref]['currency'])
            claimed.add(key)
            series[key]=ref
