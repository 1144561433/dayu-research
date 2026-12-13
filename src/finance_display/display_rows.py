"""The nine requested display pages, built from named worksheet results."""
from datetime import date,timedelta
from .series_math import expand

PAGES=('重点科目','长期业绩','资本配置','营运资金效率','主要经营指标','Reported 利润表','Reported 资产负债表','Reported 现金流量表','分部业绩')
CORE=('revenue','gross_profit','operating_profit','ebt','group_net_income','parent_net_income','cfo','capex','fcf','operating_expenses','selling_marketing_expense','general_administrative_expense','research_development_expense','sbc')
CAPITAL={'acquisitions','disposals','dividends','buybacks','borrowings','principal_repayments','equity_issuance'}
LABELS={'acquisitions':'收购现金净支出','disposals':'处置回收现金','dividends':'向母公司股东分红','buybacks':'回购股份付款','borrowings':'新增融资借款现金','principal_repayments':'偿还融资本金','equity_issuance':'发行股权收款','capex':'资本开支','fcf':'自由现金流','operating_expenses':'营业费用','research_tax_rate':'三年平均有效税率',
'gross_margin':'毛利率','operating_margin':'运营利润率','pbt_margin':'税前利润率','parent_net_margin':'归母净利率',
'selling_rate':'销售费用率','administrative_rate':'行政费用率','rd_rate':'研发费用率','sbc_rate':'SBC / 收入',
'operating_expenses_rate':'营业费用率','cfo_margin':'经营现金流率','fcf_margin':'自由现金流率','fcf_parent_ratio':'FCF / 归母净利润','capex_rate':'资本开支 / 收入','effective_tax_rate':'有效税率'}
RATIOS={'gross_margin':('gross_profit','revenue'),'operating_margin':('operating_profit','revenue'),
'pbt_margin':('ebt','revenue'),'parent_net_margin':('parent_net_income','revenue'),
'selling_rate':('selling_marketing_expense','revenue'),
'administrative_rate':('general_administrative_expense','revenue'),'rd_rate':('research_development_expense','revenue'),
'sbc_rate':('sbc','revenue'),'operating_expenses_rate':('operating_expenses','revenue'),
'cfo_margin':('cfo','revenue'),'fcf_margin':('fcf','revenue'),'fcf_parent_ratio':('fcf','parent_net_income'),
'capex_rate':('capex','revenue'),'effective_tax_rate':('tax_expense','ebt')}


def ratio_values(table, modes, periods, mid, version, native=None, views=None):
    """Shared same-period/window ratio projection; amounts remain named operands."""
    numerator, denominator = RATIOS[mid]
    values = {'period': dict(native or {}), 'ltm': {}}
    views = {'period', 'ltm'} if views is None else set(views)
    if (numerator, version) not in modes or (denominator, version) not in modes:
        return values
    for p in periods:
        end = p['end']
        if 'period' in views and end not in values['period']:
            a = modes[numerator, version]['period'][end]
            b = modes[denominator, version]['period'][end]
            values['period'][end] = table.formula('period-rate|' + mid + '|' + version + '|' + end,
                'ratio', [a, b], period=p, nonzero=mid == 'effective_tax_rate')
        if 'ltm' not in views:
            continue
        a = modes[numerator, version]['ltm'][end]
        b = modes[denominator, version]['ltm'][end]
        key = 'window-rate|' + mid + '|' + version + '|' + end
        table.formula(key, 'ratio', [a, b], period=table.cells[a]['period'], nonzero=mid == 'effective_tax_rate')
        part = (table.cells[a].get('available') or {}).get('metric')
        if part and table.cells[part]['value'] is not None and table.cells[b]['value'] is not None:
            known = table.formula(key + '|known', 'ratio', [part, b], period=table.cells[a]['period'])
            if table.cells[known]['value'] is not None:
                table.cells[known].update(result_kind='known_part', has_limitations=True)
                table.cells[key]['available'] = dict(kind='known_part', metric=known,
                    detail='分子为本窗口已核金额，分母为同窗口完整金额。')
        values['ltm'][end] = key
    return values


def annotate_long_changes(table,rows,mapping,normal):
    """Keep the company's dated findings with the long result, including between CAGR endpoints."""
    from .configuration import digest
    changes={}
    for gid,fact in mapping.get('period_comparability',{}).items():
        if fact.get('usage')!='issuer_yoy':continue
        members=[mapping['bindings'][m['binding_id']] for m in fact['members']]
        latest=max(members,key=lambda b:b['period']['end'])
        mid=latest['metric'];end=latest['period']['end']
        for version in ('reported','normalized'):
            assessment=normal.get('comparison_effects',{}).get(gid,{}) if version=='normalized' else {}
            texts=fact['limits']
            if assessment.get('coverage') in ('residual_unresolved','incomparable'):
                texts=[*texts,assessment['basis']]
            if not texts:continue
            basis=' '.join(dict.fromkeys(texts))
            evidence=dict(kind='reading_limitation',applies_to_result=True,group=gid,
                          text=end+' 截止的同期比较，'+mapping['metrics'][mid]['label']+'。'+basis)
            key=digest(evidence)
            changes.setdefault((mid,version),[]).append((end,key,evidence))
    for row in rows:
        metric=row['metric']
        if not metric.endswith(tuple(role+str(n) for role in ('_cagr_','_average_') for n in (3,5,10))):continue
        mid=metric.rsplit('_',2)[0]
        mid={'fcf_per_share':'cfo','fcf':'cfo','parent_eps':'parent_net_income'}.get(mid,mid)
        for ref in row['values']['ltm'].values():
            cell=table.cells[ref]
            start=(cell.get('comparison_period') or cell['period']).get('start')
            if not start:continue
            for end,key,note in changes.get((mid,row['version']),[]):
                if start<=end<=cell['period']['end']:
                    table.evidence.setdefault(key,note)
                    if key not in cell['notes']:cell['notes'].append(key)
                    cell['has_limitations']=True


def annotate_disclosures(pages, mapping, reader, cutoff):
    """Stage only verified disclosure changes, never infer them from missing cells."""
    as_of = date.fromisoformat(cutoff)
    for rows in pages.values():
        for row in rows:
            event = mapping.get('disclosure_lifecycle', {}).get(row['metric'])
            if not event or event['stopped_from'] > cutoff:
                continue
            if any((day := reader.source_day(reader.packets[sid]['source'])) is None or day > as_of
                   for sid in event['source_ids']):
                continue
            stop = date.fromisoformat(event['stopped_from'])
            try:
                anniversary = stop.replace(year=stop.year + 1)
            except ValueError:  # February 29
                anniversary = date(stop.year + 1, 2, 28)
            visible = dict(event)
            if visible.get('resumed_on', '') > cutoff:
                visible.pop('resumed_on')
            row['disclosure'] = dict(visible, historical=anniversary < as_of and 'resumed_on' not in visible)


def build(g,table,series,first,last):
    mapping=g.mapping;metrics=mapping['metrics'];pages={p:[] for p in PAGES}
    capital=[mid for mid,m in metrics.items() if m['definition_id'] in CAPITAL]
    # The cash-allocation request includes financing uses even when the
    # company has no direct binding; keep those conditions in its catalogue.
    found={metrics[mid]['definition_id'] for mid in capital}
    capital.extend(sorted(CAPITAL-found))
    segment=[mid for mid in metrics if '__segment_' in mid]
    window_refs={}
    modes,periods,period_scope=expand(table,series,mapping,first,last,set(CORE)|{'cogs','tax_expense'}|set(capital)|set(segment)|({g.company_fcf} if g.company_fcf else set()),g.normal,g.cash_comparisons,calendar=g.calendar,window_refs=window_refs)
    def title(mid):return metrics[mid]['label'] if mid in CAPITAL and mid in metrics else LABELS.get(mid,metrics.get(mid,{}).get('label',mid))
    def row(page,mid,version,values,label=None,unit=None):
        native=metrics.get(mid,{})
        unit=unit or native.get('unit','money')
        item=dict(id=mid+'|'+version,label=(label or title(mid))+(' · Normalized' if version=='normalized' and mid!='research_tax_rate' else ''),
                  metric=mid,version=version,values=values,scale='1',
                  unit_label={'money':native.get('currency') or '货币单位待核','ratio':'%','shares':'股','per_share':'元/股','days':'天'}.get(unit,unit))
        pages[page].append(item);return item
    requested_ends = {p['end']: p['start'] for p in periods}
    def native_values(mid,version):
        return {end:ref for (m,v,start,end,variant),ref in series.items() if m==mid and v==version and variant=='original' and
                end in requested_ends and (start is None or requested_ends[end]==start)}
    for mid in CORE:
        for version in ('reported','normalized'):
            if (mid,version) in modes:row(PAGES[0],mid,version,modes[mid,version])
    for mid,(numerator,denominator) in RATIOS.items():
        for version in ('reported','normalized'):
            if mid in ('effective_tax_rate','sbc_rate') and version=='normalized':continue
            values=ratio_values(table,modes,periods,mid,version,native_values(mid,version))
            row(PAGES[0],mid,version,values,unit='ratio')
            if mid in ('parent_net_margin','fcf_margin'):
                row(PAGES[1],mid,version,{'period':values['period']},unit='ratio')
    rates=native_values('research_tax_rate','normalized')
    steps=g.calendar.year_steps
    history=g.calendar.history(3)
    pos={p['label']:i for i,p in enumerate(history)}
    for p in periods:
        if p['end'] in rates:continue
        i=pos[p['label']];window=history[i-3*steps+1:i+1]
        gaps=[q['label']+' '+label for q in window for mid,label in (('tax_expense','损益税费'),('ebt','集团税前利润'))
              if not series.get((mid,'reported',q['start'],q['end'],'original'))]
        reason='缺少已核实的三年连续财期或有效税率。' if not gaps else '三年窗口尚缺已核输入：'+'、'.join(gaps)
        rates[p['end']]=table.missing('tax-window-pending|'+p['label'],dict(start=window[0]['start'],end=p['end']),
                                      'input_pending',reason,unit='ratio')
    row(PAGES[0],'research_tax_rate','normalized',{'period':rates,'ltm':rates},unit='ratio')
    # Original disclosed shares remain visible. Research shares require the
    # actual formal event chain to cover the fixed cutoff, never a default 1.
    from .share_series import build as share_series
    shares=share_series(g,table,series,modes,periods,window_refs,calendar=g.calendar)
    original=native_values('diluted_weighted_average_shares','reported')
    for p in periods:
        if p['end'] in original:continue
        research=shares['research_diluted_shares','reported']['period'][p['end']]
        original[p['end']]=table.missing('original-shares-unavailable|'+p['end'],p,'input_pending',
            p['label']+' 缺少此单期独立列报的已选稀释股数。统一口径研究分母及其计算或待核原因见下方。',unit='shares',refs=[research])
    row(PAGES[1],'diluted_weighted_average_shares','reported',{'period':original},label='原披露稀释加权平均股数')
    share_order=['research_diluted_shares',*[name for mid in ('parent_eps','fcf_per_share')
                  for name in (mid,*(mid+'_cagr_'+str(year) for year in (3,5,10)))]]
    for mid,version in sorted(shares,key=lambda k:(share_order.index(k[0]),k[1]!='reported')):
        values=shares[mid,version]
        prefix=mid.split('_cagr_')[0]
        label={'research_diluted_shares':'统一口径稀释加权平均股数','parent_eps':'每股归母净利润','fcf_per_share':'每股FCF'}[prefix]
        if '_cagr_' in mid:label+=' '+mid.split('_cagr_')[1]+'年CAGR'
        unit='ratio' if '_cagr_' in mid else 'shares' if prefix=='research_diluted_shares' else 'per_share'
        row(PAGES[1],mid,version,values,label=label,unit=unit)
    for mid in ('revenue','parent_net_income','cfo','fcf'):
        for years in (3,5,10):
            for version in ('reported','normalized'):
                name=mid+'_cagr_'+str(years)
                row(PAGES[1],name,version,modes[name,version],label=title(mid)+f' {years}年CAGR',unit='ratio')
            if mid in ('parent_net_income','fcf'):
                for version in ('reported','normalized'):
                    name=mid+'_average_'+str(years)
                    label='平均归母净利率' if mid=='parent_net_income' else '平均 FCF 率'
                    row(PAGES[1],name,version,modes[name,version],label=f'{years}年'+label,unit='ratio')
    annotate_long_changes(table,pages[PAGES[1]],mapping,g.normal)
    from .balance_ratios import add
    balances=add(table,series,modes,periods,calendar=g.calendar)
    for mid,label in [('roe','ROE'),('dso','应收账款周转天数DSO'),('dio','存货周转天数DIO'),('dpo','应付账款周转天数DPO'),('ccc','现金转换周期CCC')]:
        row(PAGES[1] if mid=='roe' else PAGES[3],mid,'reported',balances[mid],label=label,unit='ratio' if mid=='roe' else 'days')
    for mid in ['capex',*capital]:
        for version in (('reported','normalized') if mid=='capex' else ('reported',)):
            row(PAGES[2],mid,version,modes[mid,version])
            for years in (3,5):
                name=mid+'_cumulative_'+str(years)
                row(PAGES[2],name,version,modes[name,version],label=title(mid)+f' · {years}年累计')
    for mid in ('trade_receivables','inventory','trade_payables'):
        row(PAGES[3],mid,'reported',{'period':native_values(mid,'reported')})
    detail_metrics={mapping['bindings'][member['binding_id']]['metric']
                    for fact in mapping.get('capital_components',{}).values() if fact['role']=='issuer_net_debt'
                    for member in fact['members']}
    detail_metrics.update(mapping['bindings'][fact['reported_growth_binding']['binding_id']]['metric']
                          for fact in mapping.get('period_comparability',{}).values() if fact.get('reported_growth_binding'))
    for mid,m in metrics.items():
        if m['definition_id']=='wc_cash_flow':row(PAGES[3],mid,'reported',{'period':native_values(mid,'reported')})
        if mid.startswith('company.') and mid!=g.company_fcf and mid not in detail_metrics:
            row(PAGES[4],mid,'reported',{'period':native_values(mid,'reported')})
    # Native statements have their own real duration/instant columns. A FY row
    # never occupies a quarterly slot, and original signed Raw is used directly.
    record_order={rid:i for i,rid in enumerate(g.reader.records)}
    native_periods={};statements={p:{} for p in PAGES[5:8]};metric_pages={}
    from .statement_units import statement_role
    statement_pages={'cash_flow':PAGES[7],'balance_sheet':PAGES[6],'income':PAGES[5]}
    for b in mapping['bindings'].values():
        if '__segment_' in b['metric'] or b['metric'].startswith('company.'):continue
        selected=next((x for x in b['candidates'] if x['record_id']==b['selected_record_id']),None)
        if not selected:continue
        statement=selected['metadata'].get('statement') or ''
        role=statement_role(statement, include_notes=True)
        if role:metric_pages.setdefault(b['metric'],set()).add(statement_pages[role])
    # The mapped economic object persists when a quarterly comparison table
    # has no extracted statement caption. Do not discard those valid bindings.
    from .reader import shares
    for bid,link in g.links.items():
        b=mapping['bindings'][bid];p=b['period']
        end=p.get('end') or (shares.public_day(p['instant'],g.timezone).isoformat() if 'instant' in p else None)
        if not end or end<periods[0]['start'] or end>periods[-1]['end']:continue
        destinations=metric_pages.get(b['metric'],set())
        if not destinations:continue
        ref=link['reference']
        if not ref:
            ref='unselected-statement|'+bid
            table.missing(ref,p,b['state'],b['basis'],unit=metrics[b['metric']]['unit'],currency=metrics[b['metric']]['currency'])
            table.cells[ref]['mapping_binding']=bid
        token='|'.join([p.get('start',''),end,b['variant']])
        native_periods[token]={'end':token,'date':end,'label':(p.get('label') or end)+' · '+b['variant']}
        for page in destinations:
            key=b['metric']+'|'+b['variant'];entry=statements[page].setdefault(key,dict(metric=b['metric'],variant=b['variant'],refs={},order=record_order.get(b['selected_record_id'],999999),latest=end))
            if token in entry['refs'] and entry['refs'][token]!=ref:raise ValueError('Duplicate statement slot')
            entry['refs'][token]=ref
            if end>=entry['latest']:entry.update(latest=end,order=record_order.get(b['selected_record_id'],999999))
    for page,rows in statements.items():
        for x in sorted(rows.values(),key=lambda x:(-int(x['latest'][:10].replace('-','')),x['order'])):
            item=row(page,x['metric'],'reported',{'native':x['refs']},label=title(x['metric'])+(' · '+x['variant'] if x['variant']!='original' else ''))
            item['id']+='|'+x['variant']
    # Only a true primary period or its exact closing balance belongs in a
    # primary column. Keep the original cumulative and comparison columns in detail.
    for page in PAGES[5:8]:
        for item in pages[page]:
            variant=item['id'].rsplit('|',1)[-1]
            native=item['values']['native']
            primary={}
            for p in periods:
                end=p['end']
                direct=native.get('|'.join([p['start'],end,variant])) or native.get('|'.join(['',end,variant]))
                if not direct:
                    # Derived Reported amounts are legal here only for a signed
                    # original statement flow; presentation sign stays as filed.
                    recovered=series.get((item['metric'],'reported',p['start'],end,variant))
                    if recovered and recovered.startswith('recovery|'):
                        operands=table.cells[recovered]['calculation']['operands']
                        if all(r.startswith('reported|') for r in operands):direct=recovered
                if direct:
                    primary[end]=direct
                else:
                    same_end=[r for key,r in native.items() if key.split('|')[1]==end]
                    label=title(item['metric'])
                    detail=(f'{label}在该期末有原披露列，未取得可用于本期的独立值或已核同口径差额。' if same_end else
                            f'本行在{p["label"]}尚无匹配实际日期及列报版本的正式单期记录。')
                    key='|'.join(('statement-slot',item['metric'],variant,end))
                    m=metrics[item['metric']]
                    primary[end]=table.missing(key,p,'statement_period_pending',detail,refs=same_end,unit=m['unit'],currency=m['currency'])
            item['values']['period']=primary
    segment_pairs={}
    for (metric,version,_,_,_),ref in series.items():
        if version!='reported' or '__segment_' not in metric:continue
        cell=table.cells[ref]
        if cell.get('formula')=='ratio' and cell.get('qualification'):
            segment_pairs[metric,*cell['calculation']['operands']]=cell['qualification']

    def members(ref):
        cell=table.cells[ref]
        return cell['calculation']['operands'] if cell.get('formula')=='sum' else [ref]

    segment_order=sorted({m.split('__segment_',1)[1] for m in segment})
    for name in segment_order:
        rev='revenue__segment_'+name
        income=[role for role in ('group_net_income','parent_net_income') if role+'__segment_'+name in metrics]
        for layer in ('revenue','gross_profit','operating_profit',*(income or ['net_income'])):
            mid=layer+'__segment_'+name
            if mid not in metrics:
                if layer not in ('operating_profit','net_income'):continue
                vals={}
                for p in periods:
                    key='segment-layer-pending|'+mid+'|'+p['end']
                    observed=[series.get((obj,'reported',p['start'],p['end'],variant))
                              for obj in (rev,'gross_profit__segment_'+name) for variant in ('original','restated_disclosure')]
                    observed=[r for r in observed if r]
                    segment_name=metrics[rev]['scope'] if rev in metrics else name
                    layer_name='运营利润' if layer=='operating_profit' else '净利润'
                    detail=(f'{segment_name}在该季度已映射收入或毛利；分部{layer_name}的原表归属尚未核定。' if observed else
                            f'本季尚无{segment_name}独立单季收入或毛利的映射，分部{layer_name}的列报层级仍待核。')
                    table.missing(key,p,'segment_layer_scope_pending',detail,refs=observed)
                    vals[p['end']]=key
                row(PAGES[8],mid,'reported',{'period':vals},label=name+(' · 运营利润（适用性待核）' if layer=='operating_profit' else ' · 净利润（适用性待核）'))
                continue
            row(PAGES[8],mid,'reported',modes[mid,'reported'])
            for suffix,label,denominator in ([('_margin','利润率',rev)] if layer!='revenue' else [])+[('_share','占集团比重',layer)]:
                values={'period':{},'ltm':{}}
                # Bind a window only to the exact pairs used by its two sums.
                for mode in values:
                    for p in periods:
                        direct=native_values(mid+suffix,'reported').get(p['end']) if mode=='period' else None
                        if direct:values[mode][p['end']]=direct;continue
                        a=modes[mid,'reported'][mode][p['end']]
                        den=modes.get((denominator,'reported'),{}).get(mode,{}).get(p['end'])
                        if not den:continue
                        left,right=members(a),members(den)
                        pairs=list(zip(left,right))
                        matches=[segment_pairs[mid+suffix,*pair] for pair in pairs if (mid+suffix,*pair) in segment_pairs]
                        qualified=(len(left)==len(right)==len(matches)>0 and all(q['state']=='comparable' for q in matches))
                        qual=dict(state='comparable' if qualified else 'pending',
                                  basis='逐期核对分部与集团及层级。' if qualified else '本期或窗口实际选列的分部范围尚未逐项核定。',
                                  limits=list(dict.fromkeys(x for q in matches for x in q.get('limits',[]))))
                        ref='segment-rate|'+mid+suffix+'|'+mode+'|'+p['end']
                        table.formula(ref,'ratio',[a,den],period=table.cells[a]['period'],qualification=qual)
                        values[mode][p['end']]=ref
                row(PAGES[8],mid+suffix,'reported',values,label=title(mid)+' · '+label,unit='ratio')
    # Native supplements also expose actual half-year/FY cash and off-calendar
    # operating observations; no values are moved to a convenient quarter end.
    for page in PAGES[:5]:
        for r in pages[page]:
            refs={}
            for (mid,version,start,end,variant),ref in series.items():
                if mid!=r['metric'] or version!=r['version'] or (variant!='original' and page!=PAGES[4]):continue
                if end<periods[0]['start'] or end>periods[-1]['end']:continue
                c=table.cells[ref];p=c['period'];token='|'.join([start or '',end,variant])
                native_periods.setdefault(token,{'end':token,'date':end,'label':(p.get('label') or ((start+'—') if start else '')+end)+(' · '+variant if variant!='original' else '')})
                refs[token]=ref
            if refs:
                r['values']['native']=refs
                if page==PAGES[2] and r['metric'] in capital:
                    growth={}
                    for token,ref in refs.items():
                        c=table.cells[ref];p=c['period'];start=p.get('start');end=p.get('end')
                        if not start or not end:continue
                        prior={'start':str(int(start[:4])-1)+start[4:],'end':str(int(end[:4])-1)+end[4:]}
                        base=series.get((r['metric'],r['version'],prior['start'],prior['end'],'original'))
                        if not base:continue
                        key='native-yoy|'+r['metric']+'|'+token
                        table.formula(key,'growth',[ref,base],period=p,qualification=period_scope(r['metric'],[p,prior]))
                        table.cells[key]['comparison_period']=table.cells[base]['period'];growth[token]=key
                    if growth:r['values']['native_yoy']=growth
    from .capital_ratios import add as capital_rates
    cash_ratios,cash_periods=capital_rates(table,series,modes,periods,metrics)
    native_periods.update({k:v for k,v in cash_periods.items() if periods[0]['start']<=v['date']<=periods[-1]['end']})
    for mid,values in cash_ratios.items():
        label='现金分红 / 归母净利润' if mid.startswith('dividend_') else '现金分红及回购 / FCF'
        if mid[-1:] in ('3','5'):label+=' · '+mid[-1]+'年累计'
        row(PAGES[2],mid,'reported',values,label=label,unit='ratio')
    for version in ('reported','normalized'):
        prior=next(r for r in pages[PAGES[0]] if r['metric']=='capex_rate' and r['version']==version)
        pages[PAGES[2]].append(prior)
        for years in (3,5):
            name=f'capex_rate_cumulative_{years}'
            vals={}
            for p in periods:
                end=p['end']
                amount=modes[f'capex_cumulative_{years}',version]['ltm'][end]
                revenue=window_refs['revenue',version,end,years,True]
                vals[end]=table.formula('|'.join((name,version,end)),'ratio',[amount,revenue],period=table.cells[amount]['period'])
            row(PAGES[2],name,version,{'ltm':vals},label=f'资本开支 / 收入 · {years}年累计',unit='ratio')
    # Protocol order: profit layers and each amount's rate stay together.
    old=pages[PAGES[0]];ordered=[]
    for mid in CORE:
        if mid=='ebt':
            for name,version in [('ebt','normalized'),('effective_tax_rate','reported'),('research_tax_rate','normalized'),('pbt_margin','normalized')]:
                ordered.extend(r for r in old if r['metric']==name and r['version']==version)
            continue
        for version in ('reported','normalized'):
            ordered.extend(r for r in old if r['metric']==mid and r['version']==version)
            for rate,(numerator,_) in RATIOS.items():
                if numerator==mid:ordered.extend(r for r in old if r['metric']==rate and r['version']==version)
    ordered.extend(r for r in old if r not in ordered and r['metric'] not in ('ebt','pbt_margin'))
    pages[PAGES[0]]=ordered
    from .capital_structure import calculate as capital_structure
    capital_values=capital_structure(g,table,series,modes,periods)
    row(PAGES[0],'net_debt','reported',{'period':capital_values['net_debt']},label='账面净债务（含租赁）')
    for mid,label in [('book_roic','账面 ROIC（含租赁）'),('roic','研究 ROIC')]:
        row(PAGES[1],mid,'reported',{'ltm':capital_values[mid]},label=label,unit='ratio')
    from .financing_windows import build as financing_windows
    financing=financing_windows(g,table,series,periods)
    for metric,label in [('borrowed_cash','融资现金流入合计'),('principal_paid','融资本金实付合计'),('net_borrowing','净借款')]:
        for years in (1,3,5):
            name=metric if years==1 else f'{metric}_cumulative_{years}'
            row(PAGES[2],name,'reported',financing[name],label=label if years==1 else f'{label} · {years}年累计')
    net=next(r for r in pages[PAGES[0]] if r['metric']=='net_debt')
    net['values']['yoy']=capital_values['net_debt_yoy']
    if g.company_fcf:
        row(PAGES[0],g.company_fcf,'reported',modes[g.company_fcf,'reported'],label='公司自报自由现金流')
    if g.deferred_revenue:
        from .deferred_cash import observations
        obs=observations(g,table,series,modes,periods,g.deferred_revenue)
        for name,label in [('balance',title(g.deferred_revenue)),('increase','递延收入净增量'),('cfo',title('cfo')),
                           ('adjusted_cfo','经营现金流减递延收入净增量')]:
            item=row(PAGES[0],'deferred_observation_'+name,'reported',obs[name],label=label)
            item['group']='递延收入与经营现金流观察'
    for metric in ('borrowed_cash','principal_paid','net_borrowing'):
        items={f'{s}|{e}|original':ref for (m,v,s,e,var),ref in series.items()
               if m==metric and v=='reported' and var=='original' and periods[0]['start']<=e<=periods[-1]['end']}
        if not items:continue
        dest=next(r for r in pages[PAGES[2]] if r['metric']==metric)
        dest['values']['native']=items
        for key,ref in items.items():
            p=table.cells[ref]['period']
            native_periods.setdefault(key,dict(end=key,date=p['end'],label=p['start']+'—'+p['end']))
    # A native-only source remains discoverable from its row in the primary view.
    for rows in pages.values():
        for item in rows:
            if 'native' in item['values'] and not item['values'].get('period'):
                exact={}
                for p in periods:
                    for token in (p['start']+'|'+p['end']+'|original','|'+p['end']+'|original'):
                        if token in item['values']['native']:exact[p['end']]=item['values']['native'][token]
                if 'period' not in item['values'] or exact:item['values']['period']=exact
    return pages,periods,sorted(native_periods.values(),key=lambda p:(p['date'],p['end'])),modes
