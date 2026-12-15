"""DR-10/14 applied to the same named amounts used on the other pages."""
from .reader import shares
from .fiscal_calendar import FiscalCalendar
from .weighted_shares import days
from .windows import partition

def build(g,table,series,modes,periods,window_refs,calendar=None):
    fiscal=calendar or FiscalCalendar(g.mapping,periods[0]['label'],periods[-1]['label'])
    calendar=fiscal.history()
    steps=fiscal.year_steps
    bindings={(b['period'].get('start'),b['period'].get('end')):b for b in g.mapping['bindings'].values()
              if b['metric']=='diluted_weighted_average_shares' and b['variant']=='original'}
    notes=[n for n in (g.reader.notes or {}).get('notes',[]) if 'share_basis' in n]
    coverage='、'.join(sorted({n['share_basis']['coverage_end'] for n in notes})) or '未知'
    cache={}
    identities={}
    def qualified(key,op,refs,*,period,**options):
        bases={identities[r] for r in refs if r in identities}
        if len(bases)>1 or any(table.cells[r].get('reason')=='share_basis_gap' for r in refs):
            unit={'weighted':'shares','per_share':'per_share'}.get(op,'ratio')
            return table.missing(key,period,'share_basis_gap','股份类别或统一口径日不一致，或缺少可用股份依据。',unit=unit,refs=refs)
        if bases:identities[key]=next(iter(bases))
        return table.formula(key,op,refs,period=period,**options)

    def direct(p):
        start,end=p['start'],p['end']
        if not start or not end:
            return table.missing('shares-calendar|'+p['label'],p,'input_pending','稀释加权股数缺少本财期的真实起止。',unit='shares')
        key=f'unified-shares|{start}|{end}'
        if key in table.cells:return key
        raw=series.get(('diluted_weighted_average_shares','reported',start,end,'original'))
        binding=bindings.get((start,end));rid=(binding or {}).get('selected_record_id')
        if not raw or not rid:
            reason = binding['state'] if binding and not rid else 'input_pending'
            return table.missing(key,p,reason,(binding or {}).get('basis') or '本期间稀释加权平均股数缺少直接绑定。',unit='shares')
        eligible=[n for n in notes if rid in n['record_ids']]
        try:
            if len(eligible)!=1:raise ValueError('缺唯一适用的正式股份事件说明')
            conversion=shares.convert_record(g.reader.records[rid][0],eligible[0],g.cutoff,None,g.timezone,
                                              expected_measure='shares')
        except ValueError as exc:
            return table.missing(key,p,'share_basis_gap',f'股份事件已核至 {coverage}，本次统一口径日为 {g.cutoff}。{exc}。',unit='shares',refs=[raw])
        identities[key]=(conversion['security_id'],conversion['share_basis_date'])
        factor=conversion['factor']
        qualified(key,'weighted',[raw],weights=[factor['numerator']],divisor=factor['denominator'],period=p)
        table.cells[key]['share_conversion']=conversion
        return key
    def denominator(i,ltm=False):
        if (i,ltm) in cache:return cache[i,ltm]
        p=calendar[i];key=f"share-average|{p['end'] or p['label']}|{'ltm' if ltm else 'period'}"
        if ltm:
            window=calendar[i-steps+1:i+1]
            bounds=dict(start=window[0]['start'],end=p['end'],window_years=1)
            if not all(q['start'] and q['end'] for q in window) or not partition(window,bounds['start'],p['end']):
                return table.missing(key,bounds,'input_pending','缺少连续、可核实的期初期末，不能按真实天数加权。',unit='shares')
            refs=[denominator(j) for j in range(i-steps+1,i+1)]
            if steps==4 and p['slot'] in (2,4) and any(table.cells[r]['value'] is None for r in refs):
                halves=[dict(start=window[k]['start'],end=window[k+1]['end']) for k in (0,2)]
                if all((h['start'],h['end']) in bindings for h in halves):
                    alternate=[direct(h) for h in halves]
                    if all(table.cells[r]['value'] is not None for r in alternate):window,refs=halves,alternate
            qualified(key,'weighted',refs,weights=[days(q) for q in window],divisor=days(bounds),period=bounds)
        else:
            key=direct(p)
            binding = bindings.get((p['start'], p['end']))
            if (binding is None or binding['state'] == 'formal_unmatched') and p['slot']==steps and p['start'] and p['end']:
                qs=calendar[i-steps+1:i+1];fy=dict(start=qs[0]['start'],end=p['end'])
                if (fy['start'],fy['end']) in bindings and all(q['start'] and q['end'] for q in qs) and partition(qs,fy['start'],fy['end']):
                    key=qualified('share-fiscal-remainder|'+p['end'],'weighted',[direct(fy),*[direct(q) for q in qs[:-1]]],
                                      weights=[days(fy),*[-days(q) for q in qs[:-1]]],divisor=days(p),period=p)
                    table.cells[key].update(has_limitations=True,detail='全年与其余独立期间按实际天数倒算的研究分母，可能含各期间稀释计算差异。')
        cache[i,ltm]=key
        return key
    output={};pos={p['end']:i for i,p in enumerate(calendar)}
    def per_share(amount,den):
        period=table.cells[den]['period'];source=table.cells[amount]
        if any(source['period'].get(k)!=period.get(k) for k in ('start','end')):
            raise ValueError('每股分子与稀释分母的实际期间不同')
        ref=qualified('per-share|'+amount+'|'+den,'per_share',[amount,den],period=period)
        part=(source.get('available') or {}).get('metric')
        if source['value'] is None and part and table.cells[den]['value'] is not None:
            known=qualified('per-share|'+part+'|'+den,'per_share',[part,den],period=period)
            if table.cells[known]['value'] is not None:
                table.cells[known].update(result_kind='known_part',has_limitations=True)
                table.cells[ref]['available']=dict(kind='known_part',metric=known,detail='分子采用原金额的已核部分，分母为该期完整统一口径稀释股数。')
        return ref
    for mid,numerator in [('research_diluted_shares',None),('parent_eps','parent_net_income'),('fcf_per_share','fcf')]:
        for ver in (('reported','normalized') if numerator else ('reported',)):
            vals={v:{} for v in ('period','ltm','yoy','ltm_yoy')}
            def value(i,ltm=False,long_term=False):
                p=calendar[i];den=denominator(i,ltm)
                if numerator is None:return den
                w=table.cells[den]['period'];end=p['end']
                if not w.get('start') or not end:
                    return table.missing('share-profit-calendar|'+mid+'|'+ver+'|'+p['label']+'|'+str(ltm),w,'input_pending','缺对应实际期间的每股分子与分母。',unit='per_share',refs=[den])
                a=(modes[numerator,ver]['ltm'].get(end) if ltm else series.get((numerator,ver,p['start'],end,'original')))
                if ltm and (long_term or not a):
                    a=window_refs.get((numerator,ver,end,1,long_term))
                if not a:a=table.missing('share-profit-missing|'+numerator+'|'+ver+'|'+w['start']+'|'+end,w,'input_pending','缺少对应期间的利润或现金流金额。')
                return per_share(a,den)
            for p in periods:
                i=pos[p['end']]
                for mode,ltm in [('period',False),('ltm',True)]:
                    a=value(i,ltm);b=value(i-steps,ltm);w=table.cells[a]['period'];vals[mode][p['end']]=a
                    underlying=modes[numerator,ver]['ltm_yoy' if ltm else 'yoy'][p['end']] if numerator else None
                    money=table.cells[underlying] if underlying else {}
                    if money.get('amount_path'):money=table.cells[money['amount_path']]
                    qual=money.get('qualification')
                    if money.get('formula')=='growth':
                        current,base=money['calculation']['operands']
                        a=per_share(current,denominator(i,ltm))
                        b=per_share(base,denominator(i-steps,ltm))
                    r=qualified(f'{mid}|{mode}-yoy|{ver}|'+p['end'],'growth',[a,b],period=w,qualification=qual)
                    table.cells[r]['comparison_period']=table.cells[b]['period'];vals['ltm_yoy' if ltm else 'yoy'][p['end']]=r
                    common=table.cells.get((money.get('available') or {}).get('metric'),{})
                    if common.get('formula')=='growth' and common['value'] is not None and table.cells[r]['value'] is None:
                        left,right=common['calculation']['operands']
                        parts=[per_share(left,denominator(i,ltm)),per_share(right,denominator(i-steps,ltm))]
                        known=qualified(r+'|common','growth',parts,period=w,qualification=common.get('qualification'))
                        if table.cells[known]['value'] is not None:
                            table.cells[known].update(result_kind='known_part',has_limitations=True,comparison_period=table.cells[parts[1]]['period'])
                            table.cells[r]['available']=dict(kind='known_part',metric=known,detail='两端先用共同已核现金组成和本端稀释股数形成每股额，再算同比。')
                if numerator:
                    for years in (3,5,10):
                        a=value(i,True,True);b=value(i-steps*years,True,True)
                        r=qualified(f'{mid}|cagr|{ver}|{years}|'+p['end'],'cagr',[a,b],period=table.cells[a]['period'],years=years)
                        table.cells[r]['comparison_period']=table.cells[b]['period']
                        output.setdefault((mid+'_cagr_'+str(years),ver),{'ltm':{}})['ltm'][p['end']]=r
            output[mid,ver]=vals
    return output
