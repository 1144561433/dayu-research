"""One linear arithmetic/provenance pass over the live worksheet, not a replay."""
from collections import Counter
from decimal import Decimal,localcontext


def check_worksheet_arithmetic(cells, check):
    """Check recorded formulas on a live or saved worksheet using their declared precision."""
    with localcontext() as ctx:
        for ref,cell in cells.items():
            c=cell.get('calculation') or {};op=c.get('operation');operands=c.get('operands',[])
            refs=[x if isinstance(x,str) else x.get('reference') for x in operands]
            if cell['value'] is None or not refs or not all(refs):continue
            inputs=[cells[x] for x in refs]
            if any(x['value'] is None for x in inputs):continue
            # Repeating per-share quotients can carry more digits than the base audit context.
            ctx.prec=max(400,(c.get('precision') or 0)+64)
            ns=[Decimal(x['value']) for x in inputs];expected=None
            if op=='sum':expected=sum((n*Decimal(w) for n,w in zip(ns,c.get('weights',['1']*len(ns)))),Decimal(0))
            elif op=='scale':expected=ns[0]*Decimal(c['factor'])
            elif op=='reference':expected=ns[0]
            elif op in ('ratio','per_share'):expected=ns[0]/ns[1]
            elif op=='weighted':expected=sum((n*Decimal(w) for n,w in zip(ns,c['weights'])),Decimal(0))/Decimal(c['divisor'])
            elif op=='growth':expected=ns[0]/ns[1]-1
            elif op=='research_profit':expected=ns[0]*(1-ns[1])
            elif op=='cagr':expected=(ns[0]/ns[1])**(Decimal(1)/Decimal(c['years']))-1
            if expected is not None:
                # Producers record precision for non-terminating operations.
                # Independent higher-precision arithmetic is rounded once to it.
                if c.get('precision'):
                    with localcontext() as producer:
                        producer.prec=c['precision'];expected=+expected
                check(Decimal(cell['value'])==expected,'arithmetic_'+op,ref)
            if op in ('ratio','growth','cagr'):
                check(not cell.get('effect_amounts'),'ratio_has_no_money_bridge',ref)


def inspect(g,table,series):
    failures=[];counts=Counter();equations=[]
    def quantum(ref):
        cell=table.cells[ref]
        if cell.get('sources'):
            q=[]
            for e in cell['sources']:
                source=table.evidence[e];raw=source.get('raw',{});context=source.get('context',{})
                if raw.get('kind')=='decimal' and context.get('scale') is not None:
                    q.append(Decimal(10)**Decimal(raw['decimal']).as_tuple().exponent*Decimal(context['scale']))
            if q:return max(q)
        c=cell.get('calculation') or {};ops=c.get('operands',[])
        ids=[o if isinstance(o,str) else o.get('reference') for o in ops]
        if c.get('operation')=='sum' and all(ids):return sum((abs(Decimal(w))*quantum(r) for r,w in zip(ids,c.get('weights',['1']*len(ids)))),Decimal(0))
        if c.get('operation')=='scale' and all(ids):return abs(Decimal(c['factor']))*quantum(ids[0])
        return Decimal(0)
    def check(ok,kind,ref,detail=''):
        counts[kind]+=1
        if not ok:failures.append(dict(check=kind,reference=ref,detail=detail))
    with localcontext() as ctx:
        ctx.prec=400
        for bid,link in g.links.items():
            if not link['reference']:continue
            cell=table.cells[link['reference']];b=g.mapping['bindings'][bid]
            record,source=g.reader.records[b['selected_record_id']];raw=record['value'];context=record['context']
            evidence=[table.evidence[x] for x in cell['sources']]
            check(any(x.get('record_id')==record['id'] and x.get('source_id')==source['id'] for x in evidence),'source_identity',bid)
            if raw['kind']=='decimal' and cell['value'] is not None:
                expected=Decimal(raw['decimal'])*Decimal(context['scale'])
                if str(context['unit']).strip().casefold() in ('%','％','percent','percentage','百分比'):expected/=100
                if bid in g.growth_bindings:
                    selected=next(c for c in b['candidates'] if c['record_id']==record['id'])
                    sign=selected['metadata']['issuer_yoy']['sign']
                    check(sign=='signed' or expected>=0,'growth_magnitude',bid)
                    if sign=='decrease':expected=-expected
                check(Decimal(cell['value'])==expected,'reported_amount',bid)
            elif raw['kind']!='decimal':check(cell['value'] is None,'non_numeric_preserved',bid)
        for tid,cell in g.own.items():
            receipts=cell.normalization_reads
            target=g.normal['targets'][tid]
            if target['coverage']=='no_target_judgments' and not target['judgments']:
                original=g.cell(target['mapping']['binding_id'])
                if target.get('limitations'):
                    original.reference='normalized|'+tid+'|input'
                    original.notes += [dict(kind='reading_limitation',text=s,scope=target['scope']) for s in target['limitations']]
                check(not receipts and cell.as_dict()==original.as_dict(),'reported_passthrough',tid)
                continue
            check(len(receipts)==1,'own_receipt',tid)
            if len(receipts)!=1:continue
            r=receipts[0];ds=r['decisions']
            delta=sum((Decimal(d['applied_delta']) for d in ds if d.get('applied_delta') is not None),Decimal(0))
            check(Decimal(r['base_value'])+delta==cell.value==Decimal(r['result_value']),'own_addback',tid)
            for d in ds:
                if d['treatment'] in ('retained','unavailable','omitted'):
                    check(d.get('applied_delta') is None,'unknown_not_zero',tid+'/'+d['id'])
        check_worksheet_arithmetic(table.cells,check)
        definitions=[('gross_profit',[('revenue',1),('cogs',-1)]),
                     ('group_net_income',[('ebt',1),('tax_expense',-1)]),
                     ('parent_net_income',[('group_net_income',1),('noncontrolling_net_income',-1)]),
                     ('total_assets',[('total_liabilities',1),('consolidated_equity',1)]),
                     ('total_equity_liabilities',[('total_assets',1)])]
        for (mid,version,start,end,variant),ref in series.items():
            if version!='reported':continue
            for target,terms in definitions:
                if mid!=target:continue
                refs=[series.get((name,version,start,end,variant)) for name,_ in terms]
                if not all(refs):continue
                cs=[table.cells[x] for x in [ref,*refs]]
                if any(c['value'] is None for c in cs):continue
                difference=Decimal(cs[0]['value'])-sum((Decimal(c['value'])*w for c,(_,w) in zip(cs[1:],terms)),Decimal(0))
                bound=sum((quantum(x)/2 for x in [ref,*refs]),Decimal(0))
                equations.append(dict(target=ref,inputs=refs,difference=str(difference),disclosed_precision_bound=str(bound),
                    status='matched' if difference==0 else 'within_disclosed_precision' if abs(difference)<=bound else 'difference_requires_financial_review'))
    annual=[]
    with localcontext() as ctx:
        ctx.prec=400
        for (mid,version,start,end,variant),ref in series.items():
            y=g.calendar.annual_dates.get((start,end)) if g.calendar else None
            if version!='reported' or y is None:continue
            metric=g.mapping['metrics'].get(mid,{})
            if metric.get('kind')!='flow' or metric.get('unit')!='money':continue
            def period_refs(frequency):
                parts=g.calendar.parts(y,frequency)
                return [series.get((mid,version,p['start'],p['end'],variant)) if p['start'] and p['end'] else None for p in parts]
            frequency=g.calendar.kind
            refs=period_refs(g.calendar.frequency)
            def complete(refs):
                return all(r and table.cells[r]['value'] is not None for r in refs)
            if frequency=='quarter' and not complete(refs):
                halves=period_refs('H')
                if complete(halves):refs=halves;frequency='half'
            entry=dict(metric=mid,variant=variant,annual=ref,year=y,frequency=frequency,inputs=refs)
            if not all(refs) or any(table.cells[x]['value'] is None for x in [ref,*[r for r in refs if r]]):
                entry.update(status='conditions_missing',detail='本年度缺完整独立单季或半年点值，原文/缺项未作零。')
            else:
                delta=Decimal(table.cells[ref]['value'])-sum((Decimal(table.cells[x]['value']) for x in refs),Decimal(0))
                bound=sum((quantum(x)/2 for x in [ref,*refs]),Decimal(0))
                # A Q4 derived from this annual total checks recovery, not an
                # independent annual corroboration. Keep that distinction.
                def uses(r,target,seen=None):
                    if r==target:return True
                    seen=set() if seen is None else seen
                    if r in seen:return False
                    seen.add(r)
                    for o in (table.cells[r].get('calculation') or {}).get('operands',[]):
                        rr=o if isinstance(o,str) else o.get('reference')
                        if rr and uses(rr,target,seen):return True
                    return False
                def leaves(r):
                    ops=(table.cells[r].get('calculation') or {}).get('operands',[])
                    children=[o if isinstance(o,str) else o.get('reference') for o in ops]
                    children=[q for q in children if q]
                    return set().union(*(leaves(q) for q in children)) if children else {r}
                yearly_leaves={r for r in leaves(ref) if table.cells[r]['period'].get('start')==start and table.cells[r]['period'].get('end')==end}
                derived=any(uses(r,ref) or bool(leaves(r)&yearly_leaves) for r in refs)
                entry.update(difference=str(delta),disclosed_precision_bound=str(bound),independent=not derived,
                    status=('recovery_identity' if derived else 'matched') if delta==0 else 'within_disclosed_precision' if abs(delta)<=bound else 'difference_requires_financial_review')
            if entry['status']=='difference_requires_financial_review':
                aligned=[];basis=[]
                ltm=series.get((mid,'reported',start,end,'ltm'))
                if ltm and table.cells[ltm].get('qualification',{}).get('state')=='comparable':
                    aligned=(table.cells[ltm].get('calculation') or {}).get('operands',[])
                    basis=table.cells[ltm]['qualification'].get('evidence_groups',[])
                if not aligned:
                    for aid,app in g.normal.get('period_applications',{}).items():
                        source=app.get('source',{})
                        if app['state']!='ready' or not app.get('presentation_alignment') or source.get('kind')!='cumulative':continue
                        ids=[source['whole'],*source['parts'],app['target']]
                        bs=[g.mapping['bindings'][g.normal['targets'][i]['mapping']['binding_id']] for i in ids]
                        w=bs[0]
                        if w['metric']!=mid or w['period'].get('start')!=start or w['period'].get('end')!=end:continue
                        aligned=[series.get((b['metric'],'reported',b['period']['start'],b['period']['end'],b['variant'])) for b in bs[1:]]
                        basis=[aid];break
                if aligned and all(isinstance(r,str) and r in table.cells and table.cells[r]['value'] is not None for r in aligned):
                    aligned_delta=Decimal(table.cells[ref]['value'])-sum((Decimal(table.cells[r]['value']) for r in aligned),Decimal(0))
                    entry['aligned_comparison']=dict(inputs=aligned,basis=basis,difference=str(aligned_delta))
                    if aligned_delta==0:entry['status']='presentation_aligned_match'
            annual.append(entry)
    # Unresolved disclosed differences remain visible, without changing amounts.
    from .configuration import digest
    for e in annual:
        if e['status']!='difference_requires_financial_review':continue
        note=dict(kind='reading_limitation',text=f"年度勾稽待核：{e['metric']} {e['year']} 年度数减独立期间合计差额 {e['difference']} {table.cells[e['annual']].get('currency') or ''}，超过原披露精度界限 {e['disclosed_precision_bound']}；未用补差、置零或替换来源解决。",audit_inputs=e['inputs'],annual=e['annual'])
        nid=digest(note);table.evidence[nid]=note
        for ref in [e['annual'],*e['inputs']]:
            c=table.cells[ref];c['notes']=list(dict.fromkeys([*c.get('notes',[]),nid]));c['has_limitations']=True
    done=set()
    def inherit(ref):
        if ref in done:return table.cells[ref].get('has_limitations',False)
        c=table.cells[ref];limited=c.get('has_limitations',False)
        for op in (c.get('calculation') or {}).get('operands',[]):
            r=op if isinstance(op,str) else op.get('reference')
            if r:limited=inherit(r) or limited
        c['has_limitations']=limited;done.add(ref);return limited
    for ref in table.cells:inherit(ref)
    table.validate()
    return dict(financial_review='not_certified',arithmetic_failures=failures,checks=dict(counts),
                annual_checks=annual,annual_states=dict(Counter(x['status'] for x in annual)),
                equations=equations,equation_states=dict(Counter(x['status'] for x in equations)),
                boundary='This pass verifies actual amounts and references. Semantic scope and disclosed differences require the recorded financial review; no automatic certification.')
