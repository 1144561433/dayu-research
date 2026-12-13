"""Fixed worksheet construction; sources and calculated nodes stay in one table."""
from .fixed_table import Table
from .numeric_composition import Pending, EXPENSES


def build(g, *, scope=None):
    mapping=g.mapping;series={}
    table=Table(mapping['metrics'].get('revenue',{}).get('currency'))
    def put(metric,version,period,variant,ref):
        end=period.get('end')
        if end is None and 'instant' in period:
            from .reader import shares
            end=shares.public_day(period['instant'],g.timezone).isoformat()
        key=(metric,version,period.get('start'),end,variant)
        if key in series and series[key]!=ref:raise ValueError('Conflicting economic result: '+str(key))
        series[key]=ref
    for bid,link in g.links.items():
        b=mapping['bindings'][bid]
        if link['reference']:
            put(b['metric'],'reported',b['period'],b['variant'],link['reference'])
    # Reuse the same fixed composition kernel, including its qualified period paths.
    for tid,target in g.normal['targets'].items():
        bid=target['mapping']['binding_id'];b=mapping['bindings'][bid];m=mapping['metrics'][b['metric']]
        if scope is not None and bid not in scope['normalized']:continue
        if m['kind']!='flow' or m['unit']!='money' or m['definition_id'] in ('group_net_income','parent_net_income','noncontrolling_net_income','tax_expense'):continue
        try:
            value=g.composition.build(bid)
            put(b['metric'],'normalized',b['period'],b['variant'],value.cell.reference)
        except Pending as pending:
            # A visible condition points to the actual Raw/target facts; no
            # missing-value inference or fictitious empty Normalize receipt.
            ref='normalized-pending|'+tid
            table.missing(ref,b['period'],pending.code,pending.detail,
                          unit=m['unit'],currency=m['currency'])
            table.cells[ref]['target_id']=tid
            table.cells[ref]['mapping_binding']=bid
            put(b['metric'],'normalized',b['period'],b['variant'],ref)
    g.cells.update(g.composition.cells)
    for ref,cell in g.cells.items():table.source(ref,cell)
    # Expense-positive presentation is explicit; Raw itself remains untouched.
    for bid,fact in mapping.get('value_conventions',{}).items():
        b=mapping['bindings'][bid];m=mapping['metrics'][b['metric']]
        expense=m['definition_id'] in EXPENSES|{'tax_expense'}
        payment=m['definition_id'] in {'acquisitions','dividends','buybacks','principal_repayments'}
        negative_flow=fact['convention']=='outflow_magnitude'
        if not expense and not payment and not negative_flow:continue
        key=(b['metric'],'reported',b['period'].get('start'),b['period'].get('end'),b['variant'])
        if key not in series:continue
        if negative_flow or expense and fact['convention']=='profit_contribution' or payment and fact['convention']=='cash_contribution':
            ref=('signed-cash|' if negative_flow else 'expense|')+bid
            table.formula(ref,'sum',[series[key]],weights=[-1],period=b['period'])
            if negative_flow:table.cells[ref]['detail']=fact['basis']
            series[key]=ref
    # Cash scope outputs already retain complete/known-part identities.
    from .cash_sources import metadata as cash_metadata
    for sid,versions in g.cash.items():
        _,_,cash_variant=cash_metadata(mapping,mapping['cash_scopes'][sid]['cfo'])
        for version,roles in versions.items():
            for role,item in roles.items():
                if role=='lease_overlap':continue
                ref=item['reference'];p=table.cells[ref]['period']
                key=(role,version,p.get('start'),p.get('end'),cash_variant)
                # Cash CFO is the qualified same-date quarterly recovery where needed.
                series[key]=ref
    from .reported_breakdowns import build as build_reported_breakdowns
    build_reported_breakdowns(table,series,mapping,requested_bindings=None if scope is None else scope['bindings'])
    from .windows import recover_expenses
    recover_expenses(table,series,mapping,g.normal,getattr(g,'calendar',None))
    if 'ebt' in mapping['metrics'] and 'tax_expense' in mapping['metrics'] and g.calendar is not None and (scope is None or any(mapping['bindings'][b]['metric'] in ('parent_net_income','group_net_income') for b in scope['normalized'])):
        research_profits(table,series,mapping,g.calendar)
    # Functional expense scope is separate from whole-OP completeness.
    for cid,f in mapping.get('statement_compositions',{}).items():
        if scope is not None and cid not in scope['compositions']:continue
        b=mapping['bindings'][f['parent']]
        if mapping['metrics'][b['metric']]['definition_id']!='operating_profit':continue
        fact=f.get('functional_expenses')
        children=(fact or {}).get('children',[x for x in f['children'] if mapping['metrics'][mapping['bindings'][x]['metric']]['definition_id'] in {'selling_marketing_expense','general_administrative_expense'}])
        if (fact or f).get('coverage')!='complete' or not children:continue
        for version in ('reported','normalized'):
            refs=[]
            for bid in children:
                c=mapping['bindings'][bid]
                refs.append(series.get((c['metric'],version,c['period'].get('start'),c['period'].get('end'),c['variant'])))
            if all(refs):
                ref=g.composition.functional_subtotals.get(cid) if version=='normalized' else None
                if ref:
                    operands=table.cells[ref]['calculation']['operands']
                    if refs != [op if isinstance(op,str) else op['reference'] for op in operands]:
                        raise ValueError('运营利润与展示行的功能费用成员不一致：'+cid)
                else:
                    ref=table.formula('opex|'+version+'|'+cid,'sum',refs,period=b['period'])
                put('operating_expenses',version,b['period'],b['variant'],ref)
    # Same-period ratios use exact actual dates, currencies and version.
    indicators={'gross_profit':'gross_margin','operating_profit':'operating_margin','ebt':'pbt_margin',
        'parent_net_income':'parent_net_margin','cogs':'cost_rate','selling_marketing_expense':'selling_rate',
        'general_administrative_expense':'administrative_rate','research_development_expense':'rd_rate',
        'sbc':'sbc_rate','operating_expenses':'operating_expenses_rate','cfo':'cfo_margin','fcf':'fcf_margin'}
    for (mid,version,start,end,variant),ref in list(series.items()):
        if mid not in indicators:continue
        denominator=series.get(('revenue',version,start,end,variant))
        if denominator:
            name=indicators[mid];key='rate|'+version+'|'+name+'|'+str(start)+'|'+end+'|'+variant
            table.formula(key,'ratio',[ref,denominator],period={'start':start,'end':end})
            series[(name,version,start,end,variant)]=key
    from .ratios import add
    add(table,series,mapping)
    from .windows import apply_windows
    apply_windows(table,series,mapping,g.normal)
    table.validate()
    return table,series


def research_profits(table,series,mapping,fiscal):
    # DR-12 uses matched PBT/tax amounts across the same three fiscal years.
    primary={}
    for mid,m in mapping['metrics'].items():
        if mid==m['definition_id']:primary[m['definition_id']]=mid
    def get(mid,version,p):return series.get((mid,version,p['start'],p['end'],'original'))
    from .windows import partition
    calendar=fiscal.periods(f'{fiscal.first_evidence_year}{fiscal.frequency}1',fiscal.last,historical=True)
    count=3*fiscal.year_steps
    for i,p in enumerate(calendar):
        if i+1<count:continue
        window=calendar[i-count+1:i+1]
        if not all(q['start'] and q['end'] for q in window) or not partition(window,window[0]['start'],p['end']):continue
        taxes=[get(primary.get('tax_expense','tax_expense'),'reported',q) for q in window]
        profits=[get(primary.get('ebt','ebt'),'reported',q) for q in window]
        if not all(taxes+profits):continue
        wp=dict(start=window[0]['start'],end=p['end'],label='滚动12季' if count==12 else '滚动6个半年')
        prefix='research|'+p['label']
        tr=table.formula(prefix+'|tax','sum',taxes,period=wp)
        pr=table.formula(prefix+'|pbt','sum',profits,period=wp)
        rate=table.formula(prefix+'|rate','ratio',[tr,pr],period=wp)
        series['research_tax_rate','normalized',p['start'],p['end'],'original']=rate
        pbt=get('ebt','normalized',p)
        if not pbt:continue
        group=table.formula(prefix+'|group','research_profit',[pbt,rate],period=p)
        series['group_net_income','normalized',p['start'],p['end'],'original']=group
        nci=get('noncontrolling_net_income','reported',p)
        if nci:
            parent=table.formula(prefix+'|parent','sum',[group,nci],weights=[1,-1],period=p)
            series['parent_net_income','normalized',p['start'],p['end'],'original']=parent
