"""Fixed time-series formulas over the worksheet, with explicit scope conditions."""
from decimal import Decimal
from .fiscal_calendar import FiscalCalendar
from .windows import partition, recover, same_object_groups, qualification, window as sum_window


def expand(table,series,mapping,first,last,requested,normal=None,cash_comparisons=None,calendar=None,window_refs=None,*,views=None,long_term=True,versions=('reported','normalized')):
    calendar=calendar or FiscalCalendar(mapping,first,last)
    periods=calendar.periods(first,last);cal=calendar.history();steps=calendar.year_steps
    position={p['label']:i for i,p in enumerate(cal)}
    metrics=mapping['metrics']
    groups=same_object_groups(mapping)
    binding_index={(b['metric'],b['period'].get('start'),b['period'].get('end'),b['variant']):bid for bid,b in mapping['bindings'].items()}
    source_bids={}
    for (mid,v,start,end,variant),r in series.items():
        bid=binding_index.get((mid,start,end,variant))
        if v=='reported' and variant=='original' and bid:source_bids.setdefault(mid,{})[r]=bid
    # Cash recovery refers to original Raw leaves, while the visible CFO series
    # points at its cash formula. Index both identities once for qualification.
    records={}
    for bid,b in mapping['bindings'].items():
        if b['variant']=='original' and b['selected_record_id']:
            records.setdefault(b['selected_record_id'],[]).append((b['metric'],bid))
    for ref,c in table.cells.items():
        if not ref.startswith('reported|'):continue
        for eid in c.get('sources',[]):
            for mid,bid in records.get(table.evidence[eid].get('record_id'),[]):source_bids.setdefault(mid,{})[ref]=bid
    for key,fact in mapping.get('reported_breakdowns',{}).items():
        anchor=fact['anchor']['binding_id']
        if fact['variant']=='original':
            source_bids.setdefault(mapping['bindings'][anchor]['metric'],{})['reported-breakdown|'+key]=anchor
    scope_cache={}
    def scope(mid,ps,version='reported'):
        if any(not p['start'] or not p['end'] for p in ps):
            return dict(state='pending',basis='比较所需的历史财期缺少可核实的起止日。')
        cachekey=(mid,tuple((p['start'],p['end']) for p in ps))
        if cachekey in scope_cache:return scope_cache[cachekey]
        if mid in ('capex','fcf') and cash_comparisons:
            if mid=='fcf':return fcf_qualification(scope('cfo',ps),version,ps,['original']*len(ps))
            if all(any((v,p['start'],p['end'],'original') in cash_comparisons for v in ('reported','normalized')) for p in ps):
                return dict(state='comparable',basis='两端按同一资本付款定义和各自实际覆盖期间比较，部分值另核共同付款范围。')
        if mid=='operating_expenses':
            parts=[scope(m,ps) for m in ('selling_marketing_expense','general_administrative_expense')]
            return dict(state='comparable' if all(x['state']=='comparable' for x in parts) else 'pending',basis='完整功能费用沿销售/行政各实际期间范围；'+ '\n'.join(x['basis'] for x in parts),parts=parts)
        if mid=='tax_expense':
            part=scope('ebt',ps)
            return {**part,'basis':'DR-07同窗损益税费（非现金税）及税前利润；'+part['basis']}
        members=[binding_index.get((mid,p['start'],p['end'],'original')) for p in ps]
        if not all(members):
            expanded=[]
            for p,bid in zip(ps,members):
                if bid:expanded.append(bid);continue
                ref=series.get((mid,'reported',p['start'],p['end'],'original'))
                # A recovered amount is qualified by its actual named Raw
                # endpoints. This does not invent a binding for the quarter.
                found=set();seen=set()
                def visit(r):
                    if r in seen:return
                    seen.add(r)
                    if r in source_bids.get(mid,{}):found.add(source_bids[mid][r]);return
                    for op in (table.cells[r].get('calculation') or {}).get('operands',[]):
                        child=op if isinstance(op,str) else op.get('reference')
                        if child in table.cells:visit(child)
                if ref:visit(ref)
                if not found:return dict(state='pending',basis='必要期间含未核派生端点，普通跨期范围尚未完成核定。')
                expanded.extend(sorted(found))
            members=expanded
        result=qualification(groups,members)
        if result['state']=='pending' and not result.get('evidence_groups') and len(ps) in (steps,2*steps):
            usage='ltm' if len(ps)==steps else 'ltm_yoy'
            pair=windows_by_end.get((mid,ps[-1]['end'],usage))
            if pair and pair[1]['state']!='comparable':
                gid,f,_=pair
                result=dict(state=f['state'],basis=f['basis'],limits=f['limits'],evidence_groups=[gid])
            elif len(ps)==2*steps:
                for sub in (ps[:steps],ps[steps:]):
                    side=scope(mid,sub)
                    if side['state']!='comparable' and side.get('evidence_groups'):
                        result={**side,'basis':f"{sub[0]['start']} 至 {sub[-1]['end']}："+side['basis']}
                        break
        scope_cache[cachekey]=result
        return result

    # The presentation of an earlier observation belongs to the operation.
    issuer_pairs = {}
    windows_by_end = {}
    for gid, fact in mapping.get('period_comparability', {}).items():
        if fact.get('usage') not in ('ltm','ltm_yoy','issuer_yoy'):
            continue
        legs = fact.get('quarter_sources', fact['members'])
        selections = []
        for leg in legs:
            if 'breakdown' in leg:
                from .reported_breakdowns import comparison_leg
                period,_,variant=comparison_leg(mapping,leg)
                binding=mapping['bindings'][mapping['reported_breakdowns'][leg['breakdown']]['anchor']['binding_id']]
            else:
                binding = mapping['bindings'][leg.get('whole', leg)['binding_id']]
                period,variant = leg.get('period', binding['period']),binding['variant']
            selections.append((period['start'], period['end'], variant, leg))
        selections.sort(key=lambda selection: selection[1], reverse=True)
        mid = binding['metric']
        if fact['usage'] in ('ltm','ltm_yoy'):
            key = (mid,selections[0][1],fact['usage'])
            if key in windows_by_end:
                raise ValueError('同一指标、窗口和用途有竞争选列：'+gid)
            windows_by_end[key] = (gid,fact,list(reversed(selections)))
            continue
        key = (mid, selections[0][1], selections[1][1])
        if key in issuer_pairs:
            raise ValueError('同一指标和实际同比期间出现竞争选列：' + gid)
        issuer_pairs[key] = (gid, fact, selections)

    def comparison_operand(mid, version, selection, gid):
        start, end, variant, source = selection
        existing = series.get((mid,version,start,end,variant))
        if existing:
            return existing
        if 'whole' not in source:
            return absent('comparison-input|'+gid+'|'+version+'|'+end,mid,version,dict(start=start,end=end),'input_pending','所选列报的该期具名金额尚不可用。')
        parts = [mapping['bindings'][r['binding_id']] for r in [source['whole'], *source['independent']]]
        refs = [series.get((mid,version,b['period']['start'],b['period']['end'],variant)) for b in parts]
        key = 'comparison-quarter|'+mid+'|'+version+'|'+start+'|'+end+'|'+variant
        if key in table.cells:
            return key
        if not all(refs):
            return table.missing(key, source['period'], 'input_pending', '所选列报的累计端点缺少具名金额。', refs=[r for r in refs if r])
        if version=='normalized':
            for ref in refs:
                cell=table.cells[ref]
                decisions=[d for n in cell.get('notes',[]) for d in table.evidence[n].get('decisions',[])]
                if cell.get('effect_amounts') or any(d['treatment'] not in ('retained','omitted') for d in decisions):
                    return table.missing(key,source['period'],'scope_pending','所选重列累计端点含需单独核定季度归属的调整。',refs=refs)
        from .windows import recover
        return recover(table,key,refs[0],refs[1:],source['period'],
                       dict(state='comparable',basis=source['basis'],evidence_groups=[gid]))

    def comparison(mid, version, ps, operands, pair):
        if not pair:
            return scope(mid,ps,version)
        gid, fact, _ = pair
        proof = dict(evidence_groups=[gid], inputs=operands, limits=fact['limits'])
        if version == 'reported':
            return dict(state=fact['state'], basis=fact['basis'], **proof)
        treatment = (normal or {}).get('comparison_effects', {}).get(gid)
        if not treatment:
            return dict(state='pending',basis='已取得两期列报，尚待核实调整后是否还有影响本指标的政策差异。',**proof)
        from .windows import research_qualification
        return research_qualification(table, operands, treatment, proof)

    def selected_windows(mid, version, periods, defaults, pair):
        """Use only the reviewed columns and compare the actual named research operands."""
        gid,fact,selections = pair
        windows = [periods[i:i+steps] for i in range(0,len(periods),steps)]
        refs = []
        for ps,old in zip(windows,reversed(defaults)):
            start,end = ps[0]['start'],ps[-1]['end']
            legs = [leg for leg in selections if start<=leg[0] and leg[1]<=end]
            spans = [(leg[0],leg[1]) for leg in legs]
            annual = len(legs)==1 and spans==[(start,end)] and ps[-1]['slot']==steps
            if not annual and spans!=[(p['start'],p['end']) for p in ps]:
                raise ValueError('已核选列与公司实际滚动窗口不一致：'+gid)
            p = dict(start=start,end=end,window_years=1)
            key = 'comparison-window|'+gid+'|'+version+'|'+end
            if annual and version=='normalized' and mid in ('parent_net_income','group_net_income'):
                refs.append(absent(key,mid,version,p,'input_pending','研究税后利润需要各组成期间的税率和税后利润。'))
                continue
            inputs = [comparison_operand(mid,version,leg,gid) for leg in legs]
            if annual:
                variant=legs[0][2]
                quarters=[series.get((mid,version,p['start'],p['end'],variant)) for p in ps]
                if all(ref and table.cells[ref]['value'] is not None for ref in quarters):
                    raise ValueError('已有同列报完整分期，应选择分期并以全年独立勾稽：'+gid)
            if old and table.cells[old]['value'] is not None and table.cells[old]['calculation']['operands']==inputs:
                refs.append(old)
                continue
            proof=dict(state=fact['state'],basis=fact['basis'],evidence_groups=[gid],limits=fact['limits'])
            if version=='normalized':
                treatment=(normal or {}).get('comparison_effects',{}).get(gid)
                if len(windows)==1 or not treatment or treatment['coverage']!='aligned':
                    proof=comparison(mid,version,ps,inputs,pair)
            refs.append(table.formula(key,'sum',inputs,period=p,qualification=proof))
        refs.reverse()
        return refs,comparison(mid,version,periods,refs,pair)

    fcf_facts = {'reported': {}, 'normalized': {}}
    for version, config in [('reported', mapping), ('normalized', normal or {})]:
        for gid, fact in config.get('fcf_comparisons', {}).items():
            fcf_facts[version].setdefault(frozenset(fact['members']), []).append((gid, fact))

    def fcf_qualification(cfo, version, periods, variants):
        from .fcf_comparison import qualification as qualify_fcf
        entries = [cash_comparisons.get((version, p['start'], p['end'], v))
                   for p, v in zip(periods, variants)]
        return qualify_fcf(cfo, entries, fcf_facts[version])

    def cash_periods(periods,legs):
        # An approved annual column represents one annual input, never four quarters.
        return [dict(start=start,end=end) for start,end,_,_ in legs
                if periods[0]['start']<=start and end<=periods[-1]['end']]

    def cash_growth_inputs(version,now,before,defaults,ordinary):
        """Carry the CFO comparison's selected columns into both FCF amounts."""
        selected=windows_by_end.get(('cfo',now[-1]['end'],'ltm_yoy')) if len(now)==steps else None
        if selected:
            gid,_,legs=selected
            _,qual=selected_windows('cfo',version,before+now,
                [rolling('cfo',version,p,1) for p in (now[-1],before[-1])],selected)
            now[:]=cash_periods(now,legs)
            before[:]=cash_periods(before,legs)
            chosen={leg[1]:leg[2] for leg in legs}
            variants=[chosen[p['end']] for p in now+before]
            qual=fcf_qualification(qual,version,now+before,variants)
            sides=[]
            for ps in (now,before):
                refs=[point_cash(version,p,chosen[p['end']]) for p in ps]
                sides.append(table.formula('fcf-window|'+gid+'|'+version+'|'+ps[-1]['end'],'sum',refs,
                    period=dict(start=ps[0]['start'],end=ps[-1]['end'],window_years=1),qualification=qual))
            return sides,qual,variants
        pairs=[issuer_pairs.get(('cfo',a['end'],b['end'])) for a,b in zip(now,before)]
        variants=['original']*(len(now)+len(before))
        if not any(pairs):return defaults,ordinary,variants
        members=[];checks=[]
        for i,(a,b,pair) in enumerate(zip(now,before,pairs)):
            if pair:
                gid,_,legs=pair
                cash=[comparison_operand('cfo',version,leg,gid) for leg in legs]
                checks.append(comparison('cfo',version,[a,b],cash,pair))
                for index,leg in zip((i,i+len(now)),legs):
                    variants[index]=leg[2]
                    source=leg[3]
                    leaves=[source] if 'binding_id' in source else [source['whole'],*source['independent']]
                    members.extend(leaf['binding_id'] for leaf in leaves)
            else:
                members.extend(binding_index.get(('cfo',p['start'],p['end'],'original')) for p in (a,b))
        if len(now)>1:
            # Quarterly qualifications cannot authorize a different eight-quarter scope.
            window=qualification(groups,members)
            if not window.get('evidence_groups'):
                window=dict(state='pending',basis='两个完整窗口的经营现金流选列及租赁付款范围尚未统一核定。')
            checks.append(window)
        qual=next((c for state in ('incomparable','pending') for c in checks if c['state']==state),checks[0])
        qual=fcf_qualification(qual,version,now+before,variants)
        sides=[]
        for i,ps in enumerate((now,before)):
            vs=variants[i*len(now):(i+1)*len(now)]
            if all(v=='original' for v in vs):
                sides.append(defaults[i]);continue
            refs=[]
            for period,variant in zip(ps,vs):
                ref=series.get(('fcf',version,period['start'],period['end'],variant))
                if not ref:
                    ref=absent('|'.join(('comparison-fcf',version,period['end'],variant)),
                               'fcf',version,period,'input_pending','尚缺所选经营现金流列报下的资本付款及同笔租赁交集。')
                refs.append(ref)
            sides.append(refs[0] if len(ps)==1 else table.formula(
                '|'.join(('fcf-comparison-window',version,now[-1]['end'],str(i))),'sum',refs,
                period=dict(start=ps[0]['start'],end=ps[-1]['end'],window_years=1),qualification=qual))
        return sides,qual,variants

    def absent(key,mid,version,p,reason,detail,refs=()):
        if key not in table.cells:
            m=metrics.get(mid,{})
            table.add(key,dict(value=None,unit=m.get('unit','money'),currency=m.get('currency',table.reporting_currency),
                period=p,origin='derived',reference=key,reason=reason,detail=detail,
                formula='',calculation={'operands':list(refs)},sources=[],notes=[],has_limitations=True))
        return key
    def point(mid,version,p):
        if not p['start'] or not p['end']:
            return absent('|'.join(['calendar-missing',mid,version,p['label']]),mid,version,p,'input_pending',p['label']+' 的真实财期起止未核实。')
        ref=series.get((mid,version,p.get('start'),p['end'],'original'))
        if ref:return ref
        bid=binding_index.get((mid,p['start'],p['end'],'original'))
        binding=mapping['bindings'].get(bid,{})
        detail=binding.get('basis') if binding and binding.get('selected_record_id') is None else '该期间尚无本指标的已核输入或合法期间恢复。'
        if version=='normalized' and mid in ('group_net_income','parent_net_income'):
            gaps=[]
            for offset in reversed(range(3*steps)):
                year,slot=divmod(p['fiscal_year']*steps+p['slot']-1-offset,steps)
                q=calendar.get(year,slot+1)
                missing=[label for metric,label in [('ebt','税前利润'),('tax_expense','损益所得税')]
                         if not series.get((metric,'reported',q['start'],q['end'],'original'))]
                if missing:gaps.append(q['label']+'的'+'及'.join(missing))
            if gaps:
                detail=p['label']+'的研究税后利润需要该期末完整三年税率。尚缺'+'、'.join(gaps)+'的分期输入。'
        return absent('|'.join(['unresolved',mid,version,p['label']]),mid,version,p,binding.get('state') if binding and not binding.get('selected_record_id') else 'input_pending',detail)
    def point_cash(version,p,variant):
        ref=series.get(('fcf',version,p['start'],p['end'],variant))
        if ref:return ref
        return absent('comparison-fcf|'+version+'|'+p['start']+'|'+p['end']+'|'+variant,'fcf',version,p,'input_pending',
                      '这一列报尚缺同期间资本付款及与经营现金流相交的租赁付款依据。')
    if window_refs is None:window_refs={}
    native_window_inputs={}
    def rolling(mid,version,p,years,long_term=False):
        identity=(mid,version,p['end'] or p['label'],years,long_term)
        if identity not in window_refs:
            window_refs[identity]=make_window(mid,version,p,years,long_term)
        return window_refs[identity]

    def make_window(mid,version,p,years,long_term):
        end=p['end'];j=position[p['label']];qs=cal[max(0,j-steps*years+1):j+1]
        start=qs[0]['start'];period=dict(start=start,end=end,window_years=years)
        key='|'.join(['window',mid,version,end or p['label'],str(years),'long' if long_term else 'ordinary'])
        if key in table.cells:return key
        selected=windows_by_end.get((mid,end,'ltm')) if years==1 and not long_term else None
        if selected and len(qs)==steps:
            return selected_windows(mid,version,qs,[None],selected)[0][0]
        if len(qs)!=steps*years or not all(q['start'] and q['end'] for q in qs) or not partition(qs,start,end):
            return absent(key,mid,version,period,'input_pending','该滚动窗口缺少连续、经核实的真实财期起止。')
        cash_columns=windows_by_end.get(('cfo',end,'ltm')) if years==1 and not long_term and mid=='fcf' else None
        if cash_columns:
            cash_ref=rolling('cfo',version,p,1)
            qs=cash_periods(qs,cash_columns[2])
            variants=[leg[2] for leg in cash_columns[2]]
            qual=fcf_qualification(table.cells[cash_ref]['qualification'],version,qs,variants)
            refs=[point_cash(version,q,v) for q,v in zip(qs,variants)]
            table.formula(key,'sum',refs,period=period,qualification=qual)
            if cash_comparisons:
                from .common_cash import attach
                attach(table,cash_comparisons,version,qs,[],key,qual,variants,mid)
            return key
        # A previously qualified mixed-presentation window is used exactly.
        existing=series.get((mid,version,start,end,'ltm'))
        if years==1 and not long_term and existing:return existing
        selected_periods=qs
        direct=[series.get((mid,version,p['start'],p['end'],'original')) for p in qs]
        refs=direct if all(direct) else [point(mid,version,p) for p in qs]
        research_ni=version=='normalized' and mid in ('parent_net_income','group_net_income')
        if years>1 and not research_ni and any(table.cells[r]['value'] is None for r in refs):
            # Replace only whole, evidenced fiscal blocks inside the exact window.
            covered=[];i=0
            while i<len(qs):
                for size in ((steps,2) if steps==4 else (steps,)):
                    block=qs[i:i+size]
                    if len(block)!=size or block[0]['fiscal_year']!=block[-1]['fiscal_year']:continue
                    if not any(table.cells[r]['value'] is None for r in refs[i:i+size]):continue
                    bounds=(block[0]['start'],block[-1]['end'])
                    bid=binding_index.get((mid,*bounds,'original'))
                    ref=series.get((mid,version,*bounds,'original'))
                    if (bid and mapping['bindings'][bid]['period'].get('kind') in ('annual','half')
                            and ref and table.cells[ref]['value'] is not None):
                        covered.append(ref);i+=size;break
                    # A quarterly reporter may disclose this cash flow only at FY and H1.
                    if (steps==4 and size==2 and block[0]['slot']==3 and version=='reported'
                            and metrics.get(mid,{}).get('kind')=='flow' and metrics[mid]['unit']=='money'
                            and not bid and not ref):
                        year=block[0]['fiscal_year']
                        start_fy=calendar.get(year,1)['start']
                        half_end=calendar.get(year,2)['end']
                        spans=[{'start':start_fy,'end':d} for d in (bounds[1],half_end)]
                        inputs=[series.get((mid,version,s['start'],s['end'],'original')) for s in spans]
                        if all(r and table.cells[r]['value'] is not None for r in inputs):
                            qual=scope(mid,spans,version)
                            if qual['state']=='comparable':
                                half=dict(start=bounds[0],end=bounds[1],kind='half',label=f'{year}H2')
                                covered.append(recover(table,'recovered-half|'+mid+'|'+bounds[1],inputs[0],inputs[1:],half,qual))
                                i+=size;break
                else:
                    covered.append(refs[i]);i+=1
            refs=covered
        if years==1 and any(table.cells[r]['value'] is None for r in refs):
            # A native FY covers this exact interval; research net profit
            # must retain the individual quarterly research taxes (DR-05).
            annual=series.get((mid,version,start,end,'original')) if p['slot']==steps else None
            if annual and table.cells[annual]['value'] is not None and not research_ni:
                if long_term:
                    ordinary=rolling(mid,version,p,1)
                    cell=table.cells[ordinary]
                    if cell['value'] is not None and cell.get('calculation',{}).get('operands')==[annual]:return ordinary
                native_window_inputs[key]=[dict(start=start,end=end)]
                return table.formula(key,'sum',[annual],period=period,qualification=dict(
                    state='comparable',basis='同一指标及列报的原生全年金额恰好覆盖该十二个月。分季资料不足，年度数仅作为本次窗口来源。'))
            if not research_ni and p['slot']!=steps:
                year=p['fiscal_year'];old_year=year-1
                fy={'start':calendar.get(old_year,1)['start'],'end':calendar.get(old_year,steps)['end']}
                ytd={'start':calendar.get(year,1)['start'],'end':end}
                old_ytd={'start':fy['start'],'end':calendar.previous(p)['end']}
                endpoints=[fy,ytd,old_ytd]
                yr=[series.get((mid,version,p['start'],p['end'],'original')) for p in endpoints]
                if all(r and table.cells[r]['value'] is not None for r in yr):
                    qual=scope(mid,endpoints,version)
                    if qual['state']=='comparable':
                        if long_term:
                            ordinary=rolling(mid,version,p,1)
                            cell=table.cells[ordinary]
                            if cell['value'] is not None and cell.get('calculation',{}).get('operands')==yr and cell['calculation'].get('weights')==['1','1','-1']:return ordinary
                        native_window_inputs[key]=endpoints
                        return table.formula(key,'sum',yr,weights=[1,1,-1],period=period,qualification=qual)
        if long_term:
            selected=[];partial=[]
            for ref in refs:
                c=table.cells[ref];part=c.get('available') or {}
                if c['value'] is None and part.get('kind')=='known_part' and part.get('metric') in table.cells:
                    selected.append(part['metric']);partial.append(ref)
                else:selected.append(ref)
            if years==1 and not partial:
                ordinary=rolling(mid,version,p,1)
                cell=table.cells[ordinary]
                calc=cell.get('calculation',{})
                if (cell['value'] is not None and cell['period']==period and cell.get('formula')=='sum'
                        and calc.get('operands')==selected and not calc.get('weights')):
                    return ordinary
            qualifier=dict(state='comparable',basis='DR-14长期统计沿实际完整值或已核部分；保留各期原口径及实际范围限制。')
            table.formula(key,'sum',selected,period=period,qualification=qualifier)
            if partial:
                table.cells[key].update(result_kind='known_part',has_limitations=True,complete_target_inputs=refs,
                    detail='长期统计含已核部分；不代表完整现金流，各期未纳入范围见原目标。')
        else:
            qual = scope(mid,selected_periods,version)
            table.formula(key,'sum',refs,period=period,qualification=qual)
            if years==1 and mid in ('capex','fcf') and cash_comparisons:
                from .common_cash import attach
                attach(table,cash_comparisons,version,qs,[],key,qual,['original']*len(qs),mid)
        return key
    modes={}
    flow_ids=set(requested)
    for mid in sorted(flow_ids):
        for version in versions:
            # Only demand a Normalized branch for the protocol's research objects.
            if version=='normalized' and mid not in {'revenue','cogs','gross_profit','operating_profit','ebt','group_net_income','parent_net_income','cfo','capex','fcf','operating_expenses','selling_marketing_expense','general_administrative_expense','research_development_expense'}:continue
            rows={name:{} for name in ('period','ltm','yoy','ltm_yoy')}
            for p in periods:
                if views is None or {'period','yoy'} & set(views):
                    ref=point(mid,version,p);rows['period'][p['end']]=ref
                if views is None or {'ltm','ltm_yoy'} & set(views):
                    ltm=rolling(mid,version,p,1);rows['ltm'][p['end']]=ltm
                j=position[p['label']];prior=cal[j-steps]
                comparisons=[]
                if views is None or 'yoy' in views:
                    comparisons.append(('yoy',ref,point(mid,version,prior)))
                if views is None or 'ltm_yoy' in views:
                    comparisons.append(('ltm_yoy',ltm,rolling(mid,version,prior,1)))
                for name,current,base in comparisons:
                    key='|'.join([name,mid,version,p['end']])
                    parts=[p,prior] if name=='yoy' else cal[j-2*steps+1:j+1]
                    pair=issuer_pairs.get((mid,p['end'],prior['end'])) if name=='yoy' else None
                    if pair:
                        current,base=[comparison_operand(mid,version,leg,pair[0]) for leg in pair[2]]
                    refs=[current,base]
                    qual=comparison(mid,version,parts,refs,pair) if name=='yoy' else scope(mid,parts,version)
                    if name=='ltm_yoy':
                        if (any(r in native_window_inputs for r in refs)
                                and qual['state']!='incomparable'
                                and not (qual['state']=='pending' and qual.get('evidence_groups'))):
                            actual_periods=[*native_window_inputs.get(base,parts[:steps]),
                                            *native_window_inputs.get(current,parts[steps:])]
                            qual=scope(mid,actual_periods,version)
                        actual=[];has_restatement=False
                        for window,default in zip((base,current),(parts[:steps],parts[steps:])):
                            member_fact=(table.cells[window].get('qualification') or {}).get('evidence_groups',[])
                            facts=mapping.get('period_comparability',{})
                            fact=facts.get(member_fact[0],{}) if len(member_fact)==1 else {}
                            selected=[r['binding_id'] for r in fact.get('members',[])]
                            if len(selected)!=steps:selected=[binding_index.get((mid,q['start'],q['end'],'original')) for q in default]
                            actual.extend(selected)
                            has_restatement|=any(b and mapping['bindings'][b]['variant']!='original' for b in selected)
                        if has_restatement:
                            qual=qualification(groups,actual)
                            if qual['state']!='comparable':
                                qual={**qual,'basis':'本期或比较窗口使用了重列披露。两个完整窗口之间的同口径衔接仍待核。'}
                        if mid=='operating_expenses':
                            checks=[]
                            for child in ('selling_marketing_expense','general_administrative_expense'):
                                child_pair=windows_by_end.get((child,p['end'],'ltm_yoy'))
                                if not child_pair:break
                                _,check=selected_windows(child,version,parts,
                                    [rolling(child,version,q,1) for q in (p,prior)],child_pair)
                                checks.append(check)
                            if len(checks)==2:
                                qual=dict(state=next((c['state'] for c in checks if c['state']!='comparable'),'comparable'),
                                          basis='\n'.join(c['basis'] for c in checks),
                                          limits=list(dict.fromkeys(t for c in checks for t in c.get('limits',[]))),
                                          evidence_groups=[g for c in checks for g in c.get('evidence_groups',[])])
                        selected_pair=windows_by_end.get((mid,p['end'],'ltm_yoy'))
                        if selected_pair:
                            refs,qual=selected_windows(mid,version,parts,refs,selected_pair)
                            current,base=refs
                    now=[p] if name=='yoy' else cal[j-steps+1:j+1]
                    before=[prior] if name=='yoy' else cal[j-2*steps+1:j-steps+1]
                    variants=['original']*(len(now)+len(before))
                    if mid=='fcf' and cash_comparisons:
                        refs,qual,variants=cash_growth_inputs(version,now,before,refs,qual)
                        current,base=refs
                    table.formula(key,'growth',refs,period=table.cells[current]['period'],qualification=qual)
                    table.cells[key]['comparison_period']=table.cells[base]['period']
                    growth_source=pair and pair[1].get('reported_growth_binding')
                    if growth_source and version=='reported':
                        b=mapping['bindings'][growth_source['binding_id']]
                        source=series[(b['metric'],version,b['period']['start'],b['period']['end'],b['variant'])]
                        if (table.cells[key]['reason'] in ('input_pending','scope_pending') and table.cells[source]['value'] is not None
                                and (table.cells[base]['value'] is None or Decimal(table.cells[base]['value'])>0)):
                            original=key;key=table.formula(key+'|issuer','reference',[source],period=table.cells[current]['period'])
                            table.cells[key].update(comparison_period=table.cells[base]['period'],amount_path=original,
                                detail='公司按这两个实际期间披露的同比，保留原披露精度。金额路径待核：'+table.cells[original]['detail'])
                        else:
                            table.cells[key]['issuer_growth_reference']=source
                    if mid in ('capex','fcf') and cash_comparisons:
                        from .common_cash import attach
                        attach(table,cash_comparisons,version,now,before,key,qual,variants,mid)
                    rows[name][p['end']]=key
            modes[(mid,version)]=rows
    if not long_term:
        return modes,periods,scope
    # DR-14 has an explicit public policy; no new company research decisions.
    for mid in ('revenue','parent_net_income','cfo','fcf'):
        for version in ('reported','normalized'):
            for years in (3,5,10):
                row={}
                for p in periods:
                    j=position[p['label']];old=cal[j-steps*years]
                    a=rolling(mid,version,p,1,True);b=rolling(mid,version,old,1,True)
                    key='|'.join(['cagr',mid,version,p['end'],str(years)])
                    table.formula(key,'cagr',[a,b],period=table.cells[a]['period'],years=years,
                        qualification=dict(state='comparable',basis='DR-14：相隔实际年限的LTM端点，保留口径变化和已核部分。'))
                    table.cells[key]['comparison_period']=table.cells[b]['period']
                    if any(table.cells[r].get('result_kind')=='known_part' for r in (a,b)):
                        table.cells[key].update(result_kind='known_part',has_limitations=True)
                    row[p['end']]=key
                modes[(mid+'_cagr_'+str(years),version)]={'ltm':row}
            if mid not in ('parent_net_income','fcf'):continue
            for years in (3,5,10):
                row={}
                for p in periods:
                    a=rolling(mid,version,p,years,True);b=rolling('revenue',version,p,years,True)
                    key='|'.join(['average',mid,version,p['end'],str(years)])
                    table.formula(key,'ratio',[a,b],period=table.cells[a]['period'])
                    if table.cells[a].get('result_kind')=='known_part':table.cells[key].update(result_kind='known_part',has_limitations=True)
                    row[p['end']]=key
                modes[(mid+'_average_'+str(years),version)]={'ltm':row}
    for mid in requested:
        if mid!='capex' and metrics.get(mid,{}).get('definition_id',mid) not in {'acquisitions','disposals','dividends','buybacks','borrowings','principal_repayments','equity_issuance'}:continue
        for version in ('reported','normalized') if mid=='capex' else ('reported',):
            for years in (3,5):
                modes[(mid+'_cumulative_'+str(years),version)]={'ltm':{p['end']:rolling(mid,version,p,years,True) for p in periods}}
    return modes,periods,scope
