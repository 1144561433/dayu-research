"""Cash distribution ratios reuse actual cash periods and complete denominators."""


def add(table,series,modes,periods,metrics=None):
    rows={};native_periods={}
    def selected(definition):
        if metrics is None:return definition
        candidates=[mid for mid,m in metrics.items() if m['definition_id']==definition]
        return candidates[0] if len(candidates)==1 else None
    dividend,buybacks=selected('dividends'),selected('buybacks')
    def ratio(name,a,b,p,mode,slot):
        if not a or not b:return
        ref=table.formula('|'.join(['capital-rate',name,mode,slot]),'ratio',[a,b],period=p)
        rows.setdefault(name,{}).setdefault(mode,{})[slot]=ref
    for (mid,version,start,end,variant),ref in list(series.items()):
        if mid!=dividend or version!='reported' or variant!='original':continue
        p=table.cells[ref]['period'];token='|'.join([start or '',end,variant])
        ni=series.get(('parent_net_income','reported',start,end,variant));buyback=series.get((buybacks,'reported',start,end,variant));fcf=series.get(('fcf','reported',start,end,variant))
        ratio('dividend_parent_ratio',ref,ni,p,'native',token)
        if buyback:
            cash=table.formula('shareholder-cash|'+token,'sum',[ref,buyback],period=p)
            ratio('distribution_fcf_ratio',cash,fcf,p,'native',token)
        native_periods[token]={'end':token,'date':end,'label':p.get('label') or (start+'—'+end)}
    def payment(metric, label, years, end, period, currency):
        mid=dividend if metric=='dividends' else buybacks
        source = mid if years<=1 or mid is None else mid+'_cumulative_'+str(years)
        result = modes.get((source,'reported'),{}).get('ltm' if years else 'period',{}).get(end)
        if result and (table.cells[result].get('value') is not None or years or table.cells[result].get('available')):
            return result
        return table.missing(f'capital-rate-input|{metric}|{years}|{end}',period,'input_pending',
                             f'{label}在该期间缺少已核的实际现金付款金额。',currency=currency,refs=[result] if result else [])
    for p in periods:
        end=p['end']
        for years in (0,1,3,5):
            mode='ltm' if years else 'period'
            suffix='' if years<=1 else '_'+str(years)
            if years<=1:
                ni=modes['parent_net_income','reported'][mode][end]
                fcf=modes['fcf','reported'][mode][end]
            else:
                # The long-term ratios already name the same-window money
                # totals. Reuse those exact numerators, including input gaps.
                ni_rate=modes['parent_net_income_average'+suffix,'reported']['ltm'][end]
                fcf_rate=modes['fcf_average'+suffix,'reported']['ltm'][end]
                ni=table.cells[ni_rate]['calculation']['operands'][0]
                fcf=table.cells[fcf_rate]['calculation']['operands'][0]
            period=table.cells[ni]['period']
            currency=table.cells[ni].get('currency')
            div=payment('dividends','母公司股东现金分红',years,end,period,currency)
            buy=payment('buybacks','股票回购实付',years,end,period,currency)
            ratio('dividend_parent_ratio'+suffix,div,ni,period,mode,end)
            key='shareholder-cash-'+('ltm' if years==1 else str(years))+'|'+end
            cash=table.formula(key,'sum',[div,buy],period=period)
            if table.cells[fcf].get('result_kind')=='known_part':
                fcf=table.missing(f'complete-fcf-{years}|'+end,table.cells[fcf]['period'],'complete_denominator_required',
                    '分母只有已核部分，不能冒充完整FCF覆盖比率。',refs=[fcf])
            ratio('distribution_fcf_ratio'+suffix,cash,fcf,period,mode,end)
    return rows,native_periods
