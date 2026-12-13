"""DR-11/13/15. Company facts select non-overlapping members; formulas are shared."""
from collections import defaultdict
from datetime import date,timedelta
from . import configuration as config

ROLES = {
    'financing_debt': ('stock', '含租赁及其他实质融资义务的债务'),
    'book_borrowings_notes_leases': ('stock', '账面借款、票据及已确认租赁负债'),
    'book_cash_equivalents': ('stock', '账面现金及现金等价物'),
    'issuer_net_debt': ('stock', '公司自报净债务（净现金转为负值）'),
    'repayable_cash': ('stock', '可用于偿债的非受限自有现金'),
    'nonoperating_assets': ('stock', '可从投入资本扣除的非经营现金及金融投资'),
    'borrowed_cash': ('flow', '新增融资借款现金'),
    'principal_paid': ('flow', '融资本金实付'),
    'roic_operating_profit': ('flow', '与投入资本租赁范围一致的经营利润'),
    'roic_lease_adjustment': ('flow', '已核实的经营利润租赁口径调整额'),
}

def membership_identity(group):
    # Comparison evidence binds both groups' members, coverage and scope basis.
    return config.digest({k:v for k,v in group.items() if k!='prior_year_comparison'})


def validate(mapping):
    seen=set()
    groups=mapping.get('capital_components',{})
    for gid,fact in groups.items():
        role=fact['role'];members=fact['members']
        periods=set();currencies=set();records=set()
        for member in members:
            bid=member['binding_id'];b=mapping['bindings'].get(bid)
            if not b or member['identity_sha256']!=config.binding_identity(mapping,bid):
                raise ValueError('资本组成引用已变化')
            m=mapping['metrics'][b['metric']]
            if m['kind']!=ROLES[role][0] or m['unit']!='money' or not m['currency'] or b['variant']!='original':
                raise ValueError('资本组成期间性质、币种或列报不适用')
            if b['selected_record_id'] is None or b['selected_record_id'] in records:
                raise ValueError('资本组成缺少唯一选中原记录')
            records.add(b['selected_record_id']);currencies.add(m['currency'])
            periods.add(tuple(sorted(config._period_identity(b['period']).items())))
        if len(periods)!=1 or len(currencies)!=1 or (role,next(iter(periods))) in seen:
            raise ValueError('资本组成须为同期间、同币种的唯一范围')
        seen.add((role,next(iter(periods))))
        retained=fact.get('retained_nonoperating_assets')
        if retained:
            if role!='financing_debt' or fact['coverage']!='complete':
                raise ValueError('保留未量化非经营资产需要可靠的融资债务基础')
            for source in retained['evidence_bindings']:
                bid=source['binding_id'];b=mapping['bindings'].get(bid)
                if (not b or not b['selected_record_id'] or source['identity_sha256']!=config.binding_identity(mapping,bid)
                        or tuple(sorted(config._period_identity(b['period']).items())) not in periods
                        or b['variant']!='original' or mapping['metrics'][b['metric']]['currency'] not in currencies):
                    raise ValueError('非经营资产保留依据须为该期末同币种已核范围')
        comp=fact.get('prior_year_comparison')
        if comp:
            previous=groups.get(comp['group_id'])
            if (role not in ('book_borrowings_notes_leases','book_cash_equivalents','financing_debt','repayable_cash') or not previous or previous is fact
                    or previous['role']!=role or membership_identity(previous)!=comp['identity_sha256']
                    or membership_identity(fact)!=comp['current_identity_sha256']):
                raise ValueError('净债务比较范围缺少两端同角色的有效组成依据：'+gid)

def calculate(g,table,series,modes,periods):
    from .reader import shares
    groups={}
    for gid,f in g.mapping.get('capital_components',{}).items():
        b=g.mapping['bindings'][f['members'][0]['binding_id']];p=b['period']
        end=p.get('end') or shares.public_day(p['instant'],g.timezone).isoformat()
        groups[f['role'],p.get('start'),end]=(gid,f)
    def amount(role,start,end):
        key=f'capital|{role}|{start or "balance"}|{end}'
        if key in table.cells:return key
        p={'start':start,'end':end} if start else {'end':end}
        group=groups.get((role,start,end));name=ROLES[role][1]
        if not group:
            return table.missing(key,p,'scope_pending',f'{end} 的{name}尚缺已核范围。')
        gid,f=group;refs=[g.links[x['binding_id']]['reference'] for x in f['members']]
        full=f['coverage']=='complete';known=key if full else key+'|known'
        table.formula(known,'sum',refs,period=p,weights=[x['sign'] for x in f['members']])
        table.cells[known].update(label=name,detail=f['basis'])
        if not full:
            table.cells[known].update(result_kind='known_part',has_limitations=True)
            table.missing(key,p,'scope_pending',f['basis'],refs=[known])
            table.cells[key]['available']={'kind':'known_part','metric':known}
        return key
    def invested(end):
        key='invested-capital|'+end
        if key in table.cells:return key
        p={'end':end}
        equity=series.get(('consolidated_equity','reported',None,end,'original')) or table.missing('consolidated-equity|'+end,p,'input_pending','缺期末合并权益（含少数）。')
        debt=amount('financing_debt',None,end)
        retained=groups.get(('financing_debt',None,end),(None,{}))[1].get('retained_nonoperating_assets')
        if retained and ('nonoperating_assets',None,end) not in groups:
            ref=table.formula(key,'sum',[equity,debt],period=p)
            table.cells[ref].update(has_limitations=True,detail=retained['basis'],
                                    scope_evidence=[g.links[r['binding_id']]['reference'] for r in retained['evidence_bindings']])
            return ref
        assets=amount('nonoperating_assets',None,end)
        known=table.cells[assets].get('available',{}).get('metric')
        # DR-13 allows the evidenced deduction on a complete capital base.
        ref=table.formula(key,'sum',[equity,debt,known or assets],weights=[1,1,-1],period=p)
        if known:table.cells[ref].update(has_limitations=True,detail='只扣已核非经营资产，尚未拆分部分留在资本内。')
        return ref
    def borrowing(start,end):
        key='net_borrowing|'+start+'|'+end
        if key in table.cells:return key
        p={'start':start,'end':end}
        refs=[amount(role,start,end) for role in ('borrowed_cash','principal_paid')]
        table.formula(key,'sum',refs,weights=[1,-1],period=p)
        parts=[r if table.cells[r]['value'] is not None else table.cells[r].get('available',{}).get('metric') for r in refs]
        if all(parts) and parts!=refs and all(table.cells[r]['value'] is not None for r in parts):
            known=table.formula(key+'|known','sum',parts,weights=[1,-1],period=p)
            table.cells[known].update(label='已核借款流入减已核本金偿付',result_kind='known_part',has_limitations=True)
            table.cells[key]['available']={'kind':'known_part','metric':known}
        return key
    rows=defaultdict(dict)
    for role,start,end in groups:
        if role in ('borrowed_cash','principal_paid'):
            series[role,'reported',start,end,'original']=amount(role,start,end)
            series['net_borrowing','reported',start,end,'original']=borrowing(start,end)
    def net_debt(end):
        key='net_debt|'+end
        if key in table.cells:return key
        p={'end':end}
        book=[amount(role,None,end) for role in ('book_borrowings_notes_leases','book_cash_equivalents')]
        table.formula(key,'sum',book,weights=[1,-1],period=p)
        table.cells[key]['label']='账面净债务（含租赁）'
        research=[amount(role,None,end) for role in ('financing_debt','repayable_cash')]
        control=table.formula('research-net-debt|'+end,'sum',research,weights=[1,-1],period=p)
        table.cells[control]['label']='保守研究净债务'
        details=[control]
        if ('issuer_net_debt',None,end) in groups:
            details.append(amount('issuer_net_debt',None,end))
        table.cells[key]['debt_comparisons']=details
        return key

    def book_capital(end):
        key='book-capital|'+end
        if key in table.cells:return key
        equity=series.get(('consolidated_equity','reported',None,end,'original'))
        if not equity:
            equity=table.missing('consolidated-equity|'+end,{'end':end},'input_pending','缺期末合并权益（含少数）。')
        return table.formula(key,'sum',[equity,net_debt(end)],period={'end':end})

    for p in periods:
        start,end=p['start'],p['end'];prior=g.calendar.prior_end(p)
        if not prior:
            rows['net_debt'][end]=net_debt(end)
            rows['net_borrowing'][end]=borrowing(start,end)
            for name in ('net_debt_yoy','roic','book_roic'):
                rows[name][end]=table.missing(name+'|calendar-pending|'+end,p,'period_pending','缺上年同财期期末的实际日期。',unit='ratio')
            continue
        window={'start':(date.fromisoformat(prior)+timedelta(days=1)).isoformat(),'end':end,'window_years':1}
        now,previous=net_debt(end),net_debt(prior)
        rows['net_debt'][end]=now
        qualification=None
        if all(table.cells[r]['value'] is not None for r in (now,previous)):
            checks=[]
            for role in ('book_borrowings_notes_leases','book_cash_equivalents'):
                _,f=groups[role,None,end]
                old_group,_=groups[role,None,prior]
                comp=f.get('prior_year_comparison',{})
                checks.append(comp if comp.get('group_id')==old_group else
                              dict(state='pending',basis=ROLES[role][1]+'：尚缺本期与上年同期范围的比较核定。'))
            status=next((state for state in ('incomparable','pending') if any(c['state']==state for c in checks)),'comparable')
            qualification=dict(state=status,basis=' '.join(c['basis'] for c in checks))
        growth=table.formula('net-debt-yoy|'+end,'growth',[now,previous],period={'end':end},qualification=qualification)
        table.cells[growth]['comparison_period']={'end':prior}
        rows['net_debt_yoy'][end]=growth
        rows['net_borrowing'][end]=borrowing(start,end)
        avg=table.formula('average-invested-capital|'+end,'sum',[invested(prior),invested(end)],weights=['0.5','0.5'],period=window)
        op=modes.get(('operating_profit','reported'),{}).get('ltm',{}).get(end)
        adjustment_basis=''
        if ('roic_operating_profit',window['start'],end) in groups or not op:
            op=amount('roic_operating_profit',window['start'],end)
        else:
            # Consume non-overlapping observed adjustments inside this actual window.
            spans=sorted(((s,e) for role,s,e in groups if role=='roic_lease_adjustment'
                          and window['start']<=s<=e<=end),key=lambda span:(span[0],-date.fromisoformat(span[1]).toordinal()))
            selected=[]
            for s,e in spans:
                if selected and s<=selected[-1][1]:
                    if e<=selected[-1][1]:continue
                    raise ValueError('ROIC租赁调整期间交叉，需要核清不重叠范围')
                selected.append((s,e))
            adjustments=[amount('roic_lease_adjustment',s,e) for s,e in selected]
            if adjustments:
                op=table.formula('roic-lease-aligned|'+end,'sum',[op,*adjustments],period=window)
            adjustment_basis='以同窗口已算的合并运营利润为基础，仅计有金额依据的租赁口径调整；其余租赁影响保留在原利润中。'
        rate=series.get(('research_tax_rate','normalized',start,end,'original')) or table.missing('tax-rate-pending|'+end,p,'input_pending','缺截至本期的三年研究税率。',unit='ratio')
        nopat=table.formula('nopat|'+end,'research_profit',[op,rate],period=window)
        if adjustment_basis:table.cells[nopat].update(has_limitations=True,detail=adjustment_basis)
        book_avg=table.formula('average-book-capital|'+end,'sum',[book_capital(prior),book_capital(end)],
                               weights=['0.5','0.5'],period=window)
        rows['book_roic'][end]=table.formula('book-roic|'+end,'ratio',[nopat,book_avg],period=window)
        result=table.formula('roic|'+end,'ratio',[nopat,avg],period=window)
        rows['roic'][end]=result
        if table.cells[result]['value'] is None:
            conditions=[]
            for ref,label in [(op,'同窗口运营利润'),(rate,'期末三年税率')]:
                if table.cells[ref]['value'] is None:
                    conditions.append(label+'：'+table.cells[ref]['detail'])
            for balance_date in (prior,end):
                capital=table.cells[invested(balance_date)]
                if capital['value'] is None:
                    for ref in capital.get('blocked',[]):
                        part=table.cells[ref]
                        conditions.append(balance_date+' '+(part.get('detail') or part.get('label','投入资本组成待核')))
            if conditions:
                table.cells[result]['detail']='；'.join(dict.fromkeys(conditions))
    return rows
