"""Average balances and turnover use actual window endpoints, never balance deltas as cash."""
from datetime import date,timedelta


def add(table,series,modes,periods,calendar=None):
    def balance(metric,end):
        ref=series.get((metric,'reported',None,end,'original'))
        if ref:return ref
        return table.missing('balance-missing|'+metric+'|'+end,{'end':end},'input_pending',
            '此实际时点缺少已核余额；没有沿用其它时点或用余额变化代现金。')
    output={k:{'ltm':{}} for k in ('roe','dso','dio','dpo','ccc')}
    for p in periods:
        end=p['end']
        # The opening stock is measured one day before the actual LTM starts.
        # This also covers leap days and 52/53-week fiscal years.
        period=table.cells[modes['revenue','reported']['ltm'][end]]['period']
        start=period.get('start')
        if not start:
            for name in output:
                output[name]['ltm'][end]=table.missing('balance-window|'+name+'|'+end,period,'input_pending',
                    '缺可核定的滚动窗口期初，不能计算平均余额。',unit='ratio' if name=='roe' else 'days')
            continue
        prior=(date.fromisoformat(start)-timedelta(days=1)).isoformat()
        for name,metric,denominator in [('roe','parent_equity','parent_net_income'),('dso','trade_receivables','revenue'),('dio','inventory','cogs'),('dpo','trade_payables','cogs')]:
            a,b=balance(metric,prior),balance(metric,end)
            avg=table.formula('average-balance|'+metric+'|'+end,'sum',[a,b],weights=['0.5','0.5'],period=period)
            amount=modes[denominator,'reported']['ltm'][end]
            refs=[amount,avg] if name=='roe' else [avg,amount]
            ratio=table.formula('balance-ratio|'+name+'|'+end,'ratio',refs,period=period)
            if name!='roe':
                result=table.formula('turnover-days|'+name+'|'+end,'sum',[ratio],weights=[(date.fromisoformat(end)-date.fromisoformat(start)).days+1],period=period,unit='days')
                table.cells[result]['detail']='收入代理赊销、成本代理采购；使用实际窗口天数，贸易对象余额取期初期末均值。'
            else:result=ratio
            output[name]['ltm'][end]=result
        output['ccc']['ltm'][end]=table.formula('ccc|'+end,'sum',[output[k]['ltm'][end] for k in ('dso','dio','dpo')],weights=[1,1,-1],period=period,unit='days')
    return output
