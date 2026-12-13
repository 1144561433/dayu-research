"""DR-16: compare period-end balances with the already calculated operating cash flow."""
from datetime import date, timedelta

from .reader import shares
from .windows import qualification, same_object_groups


def observations(g, table, series, modes, periods, metric):
    currency = g.mapping['metrics'][metric]['currency']
    groups = same_object_groups(g.mapping)
    bindings = {shares.public_day(b['period']['instant'], g.reader.timezone).isoformat():bid
                for bid,b in g.mapping['bindings'].items()
                if b['metric']==metric and b['variant']=='original' and b['selected_record_id']}
    cfo = modes['cfo','reported']
    rows = {name:{} for name in ('balance','increase','cfo','adjusted_cfo')}

    def balance(end):
        ref = series.get((metric,'reported',None,end,'original'))
        if ref: return ref
        return table.missing('unmapped-balance|'+metric+'|'+end, {'end':end}, 'input_pending',
                             f'{end} 的{g.mapping["metrics"][metric]["label"]}缺少已映射的正式余额。', currency=currency)

    def balance_scope(days):
        ids = [bindings.get(day) for day in days]
        if not all(ids):
            return dict(state='pending',basis='缺少可用于比较的正式余额：'+'、'.join((d or '未知财期端点') for d,b in zip(days,ids) if not b))
        return qualification(groups, ids)

    def flows(p, cash):
        start = (date.fromisoformat(p['start'])-timedelta(days=1)).isoformat()
        end = p['end']
        p={k:p[k] for k in ('start','end','window_years') if k in p}
        delta = table.formula('|'.join(('balance-increase',metric,start,end)), 'sum',
                              [balance(end),balance(start)],weights=[1,-1],period=p,
                              qualification=balance_scope([start,end]))
        adjusted = table.formula('cfo-less-increase|'+cash+'|'+delta,'sum',[cash,delta],weights=[1,-1],period=p)
        return delta,adjusted,[start,end]

    def save(name,view,end,ref):
        rows[name].setdefault(view,{})[end]=ref

    for p in periods:
        end=p['end']
        prior=g.calendar.previous(p)
        b=balance(end)
        if not prior['end']:
            old=table.missing('prior-balance|'+metric+'|'+p['label'],{'label':prior['label']},'period_pending','上年同财期结束日待核。',currency=currency)
        else:old=balance(prior['end'])
        save('balance','period',end,b)
        r=table.formula('deferred-balance-yoy|'+metric+'|'+end,'growth',[b,old],
                        period={'end':end},qualification=balance_scope([end,prior['end']]))
        table.cells[r]['comparison_period']=table.cells[old]['period']
        save('balance','yoy',end,r)
        for view,change in [('period','yoy'),('ltm','ltm_yoy')]:
            ref=cfo[view][end];growth=cfo[change][end]
            period=table.cells[ref]['period']
            if not period.get('start') or not period.get('end'):
                save('cfo',view,end,ref);save('cfo',change,end,growth)
                for name in ('increase','adjusted_cfo'):
                    for v,unit in ((view,'money'),(change,'ratio')):
                        key='|'.join(('deferred',metric,name,v,end))
                        pending=table.missing(key,period,'period_pending','该窗口起止财期尚待核实，无法选定两端余额。',unit=unit,currency=currency,refs=[ref])
                        save(name,v,end,pending)
                continue
            delta,adjusted,now=flows(period,ref)
            save('cfo',view,end,ref);save('cfo',change,end,growth)
            save('increase',view,end,delta);save('adjusted_cfo',view,end,adjusted)
            # The CFO comparison owns any restated comparator. Its disclosed
            # growth alone cannot replace the amount needed for subtraction.
            cell=table.cells[growth]
            amount_path=table.cells.get(cell.get('amount_path'),cell)
            pair=amount_path['calculation']['operands']
            current,base=pair
            before=table.cells[base]['period']
            if not before.get('start') or not before.get('end'):
                for name in ('increase','adjusted_cfo'):
                    ref=table.missing('|'.join((metric,name,change,end)),period,'period_pending','上年比较期间的实际起止待核。',unit='ratio',refs=[base])
                    save(name,change,end,ref)
                continue
            old_delta,old_adjusted,then=flows(before,base)
            compare_adjusted=flows(table.cells[current]['period'],current)[1]
            scope=balance_scope(now+then)
            for name,operands in [('increase',[delta,old_delta]),('adjusted_cfo',[compare_adjusted,old_adjusted])]:
                qual=scope
                if name=='adjusted_cfo' and scope['state']=='comparable':
                    qual=amount_path.get('qualification',scope)
                ref=table.formula('|'.join(('deferred-cash',metric,name,change,end)),'growth',operands,
                                  period=period,qualification=qual)
                table.cells[ref]['comparison_period']=before
                save(name,change,end,ref)
    return rows
