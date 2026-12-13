"""Explain normalized amounts with actual approved effects and research tax only."""
from decimal import Decimal,localcontext


def add(table,series):
    summary={'complete':0,'unresolved':0,'unavailable':0,'reported_passthrough':0}
    for (mid,version,start,end,variant),ref in list(series.items()):
        if version!='normalized':continue
        cell=table.cells[ref]
        if cell['unit']!='money':continue
        reported=series.get((mid,'reported',start,end,variant))
        if reported==ref:
            summary['reported_passthrough']+=1
            continue  # One original Cell: no artificial zero bridge on the Raw.
        if not reported or cell['value'] is None or table.cells[reported]['value'] is None:
            summary['unavailable']+=1;continue
        terms=[];effects=cell.get('effect_amounts',{})
        with localcontext() as ctx:
            ctx.prec=400
            explained=sum((Decimal(x) for x in effects.values()),Decimal(0))
            if mid in ('group_net_income','parent_net_income') and variant=='original':
                pbt=series.get(('ebt','normalized',start,end,variant));raw_pbt=series.get(('ebt','reported',start,end,variant))
                tax=series.get(('tax_expense','reported',start,end,variant));group=series.get(('group_net_income','normalized',start,end,variant))
                if all([pbt,raw_pbt,tax,group]) and all(table.cells[x]['value'] is not None for x in [pbt,raw_pbt,tax,group]):
                    estimated=table.formula('bridge-tax|'+start+'|'+end,'sum',[pbt,group],weights=[1,-1],period=cell['period'])
                    difference=table.formula('bridge-tax-change|'+start+'|'+end,'sum',[tax,estimated],weights=[1,-1],period=cell['period'])
                    effects=table.cells[pbt].get('effect_amounts',{})
                    explained=sum((Decimal(x) for x in effects.values()),Decimal(0))+Decimal(table.cells[difference]['value'])
                    terms=[{'role':'approved_pre_tax_effects','reference':pbt},
                           {'role':'research_tax_difference','reference':difference,'basis':'原损益税费与按研究税率估算税费之差；不是正式逐项税效或现金税。'}]
            calculation=cell.get('calculation') or {}
            operands=calculation.get('operands',[])
            ids=[x if isinstance(x,str) else x.get('reference') for x in operands]
            if calculation.get('operation')=='sum' and len(ids)>1 and all(ids):
                prior=[table.cells[x].get('amount_bridge') for x in ids]
                if all(b and b['state']=='complete' for b in prior):
                    weights=calculation.get('weights',['1']*len(ids))
                    explained=sum((Decimal(b['explained'])*Decimal(w) for b,w in zip(prior,weights)),Decimal(0))
                    terms=[dict(role='period_bridge',reference=r,weight=w,period=table.cells[r]['period']) for r,w in zip(ids,weights)]
            delta=Decimal(cell['value'])-Decimal(table.cells[reported]['value'])
            state='complete' if delta==explained else 'unresolved'
            cell['amount_bridge']=dict(state=state,reported=reported,normalized=ref,approved_effect_amounts=effects,
                research_terms=terms,difference=str(delta),explained=str(explained),unexplained=str(delta-explained),
                basis='差额只作桥的核对，不生成未批准的调整；完整勾稽不清除原限制。')
            if state=='unresolved':cell['has_limitations']=True
            summary[state]+=1
    return summary
