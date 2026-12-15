"""DR-15 financing-role totals from dated groups of signed, selected cash receipts."""
from .capital_structure import ROLES
from .windows import partition, qualification, recover, same_object_groups


def build(g,table,series,periods):
    roles=('borrowed_cash','principal_paid')
    groups={}
    facts=same_object_groups(g.mapping)
    for f in g.mapping.get('capital_components',{}).values():
        if f['role'] not in roles:continue
        members=f['members']
        p=g.mapping['bindings'][members[0]['binding_id']]['period']
        groups[f['role'],p['start'],p['end']]=members
    history=g.calendar.history(5)
    pos={p['label']:i for i,p in enumerate(history)}

    def point(ref):
        if not ref:return None
        c=table.cells[ref]
        if c['value'] is not None:return ref
        known=c.get('available',{}).get('metric')
        return known if known and table.cells[known]['value'] is not None else None

    def attach(key,refs,weights,period,detail):
        table.formula(key,'sum',refs,period=period,weights=weights)
        parts=[point(ref) for ref in refs]
        if all(parts) and parts!=refs:
            known=table.formula(key+'|known','sum',parts,period=period,weights=weights)
            table.cells[known].update(result_kind='known_part',has_limitations=True,detail=detail)
            table.cells[key]['available']=dict(kind='known_part',metric=known,detail=detail)
        return key

    def half(role,year):
        # Recover each common cash object separately. A changing set of notes or
        # borrowings cannot be subtracted as two complete financing subtotals.
        cal=g.calendar
        start,h1=cal.get(year,1)['start'],cal.get(year,cal.year_steps//2)['end']
        h2,end=cal.get(year,cal.year_steps//2+1)['start'],cal.get(year,cal.year_steps)['end']
        p=dict(start=h2,end=end)
        key=f'financing-half|{role}|{end}'
        if key in table.cells:return key
        def by_metric(end):
            result={}
            for m in groups.get((role,start,end),[]):
                metric=g.mapping['bindings'][m['binding_id']]['metric']
                result[metric]=m
            return result
        fy,first=by_metric(end),by_metric(h1)
        if not fy or not first:return None
        refs=[];signs=[]
        for mid in sorted(fy.keys() & first.keys()):
            members=[f[mid] for f in (fy,first)]
            bids=[m['binding_id'] for m in members]
            if members[0]['sign']!=members[1]['sign']:continue
            q=qualification(facts,bids)
            operands=[g.links[b]['reference'] for b in bids]
            if q['state']!='comparable' or not all(point(r)==r and r for r in operands):continue
            identity='|'.join(('financing-half-member',role,mid,end))
            refs.append(recover(table,identity,operands[0],operands[1:],p,q))
            signs.append(members[0]['sign'])
        if not refs:return None
        complete=(len(refs)==len(fy)==len(first) and all(
            table.cells[series[role,'reported',start,d,'original']]['value'] is not None for d in (h1,end)))
        known=table.formula(key if complete else key+'|known','sum',refs,period=p,weights=signs)
        if not complete:
            detail='仅能恢复全年和上半年均已核定的同一融资现金项目，其余组成仍待核。'
            table.cells[known].update(result_kind='known_part',has_limitations=True,detail=detail)
            table.missing(key,p,'scope_pending',detail,refs=[known])
            table.cells[key]['available']=dict(kind='known_part',metric=known)
        return key

    def window(role,p,years):
        j=pos[p['label']]
        size=years*g.calendar.year_steps
        ps=history[max(0,j-size+1):j+1]
        end=p['end'];period=dict(start=ps[0]['start'],end=end,window_years=years)
        key=f'capital-window|{role}|{years}|{end}'
        if len(ps)!=size or any(not s['start'] or not s['end'] for s in ps) or not partition(ps,period['start'],end):
            return table.missing(key,period,'period_pending','该融资窗口尚缺连续实际财期。')
        # Select the whole partition before summing. A long partial period
        # cannot displace a complete sequence of independent fiscal periods.
        costs={size:(0,0,0)}
        choices={}
        for i in reversed(range(size)):
            gaps,partial,merged=costs[i+1]
            costs[i]=(gaps+1,partial,merged)
            choices[i]=(None,1,None)
            for n in range(1,min(size-i,g.calendar.year_steps)+1):
                block=ps[i:i+n];s=block[0]['start'];e=block[-1]['end']
                if block[0]['fiscal_year']!=block[-1]['fiscal_year']:continue
                ref=series.get((role,'reported',s,e,'original'))
                members=groups.get((role,s,e))
                if not ref and n*2==g.calendar.year_steps and block[-1]['slot']==g.calendar.year_steps:
                    ref=half(role,block[-1]['fiscal_year'])
                    if ref:
                        # The H2 qualification already binds both fiscal endpoints.
                        yr=block[-1]['fiscal_year'];a=g.calendar.get(yr,1)['start']
                        members=[*groups[role,a,e],*groups[role,a,g.calendar.get(yr,n)['end']]]
                if not ref or not point(ref):continue
                gaps,partial,merged=costs[i+n]
                score=(gaps,partial+(n if table.cells[ref]['value'] is None else 0),merged+n-1)
                if score<costs[i]:
                    costs[i],choices[i]=score,(ref,n,members)
                    if score==(0,0,0):break
        refs=[];i=0
        member_sets=[]
        while i<size:
            ref,n,members=choices[i]
            if ref is None:
                missing=table.missing(f'financing-gap|{role}|'+ps[i]['end'],ps[i],'scope_pending',
                    ps[i]['label']+' 缺同范围的'+ROLES[role][1]+'或可覆盖该段的原生现金期间。')
                refs.append(missing);i+=1
            else:
                refs.append(ref);member_sets.append(members);i+=n
        if years==1 and len(refs)>1 and all(point(r) for r in refs):
            by_metric={}
            for members in member_sets:
                for member in members:
                    bid=member['binding_id'];mid=g.mapping['bindings'][bid]['metric']
                    by_metric.setdefault(mid,set()).add(bid)
            selections=[{g.mapping['bindings'][m['binding_id']]['metric'] for m in ms} for ms in member_sets]
            if (any(ms!=selections[0] for ms in selections) or
                    any(qualification(facts,ids)['state']!='comparable' for ids in by_metric.values())):
                return table.missing(key,period,'scope_pending','融资收付各段的已核组成或比较范围仍有差异。',refs=refs)
        return attach(key,refs,[1]*len(refs),period,'该窗口含已核融资收付部分，逐段保留实际范围。')

    rows={}
    for p in periods:
        end=p['end']
        for years in (0,1,3,5):
            mode='period' if years==0 else 'ltm'
            suffix=f'_cumulative_{years}' if years>1 else ''
            operands=[]
            for role in roles:
                if years:ref=window(role,p,years)
                else:ref='capital|'+role+'|'+p['start']+'|'+end
                rows.setdefault(role+suffix,{}).setdefault(mode,{})[end]=ref
                operands.append(ref)
            ref=('net_borrowing|'+p['start']+'|'+end if not years else
                 attach(f'net-borrowing-window|{years}|{end}',operands,[1,-1],table.cells[operands[0]]['period'],
                        '同窗已核融资流入减已核本金偿付，未纳入范围见两项组成。'))
            rows.setdefault('net_borrowing'+suffix,{}).setdefault(mode,{})[end]=ref
    return rows
