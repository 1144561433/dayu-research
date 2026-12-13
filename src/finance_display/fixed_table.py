"""A small decimal worksheet: named cells, fixed formulas, direct references.

Dates and financial eligibility are supplied by the caller, never inferred from
matching amounts. Persistence and UI never evaluate these formulas.
"""
from decimal import Decimal, localcontext
from copy import deepcopy

class Table:
    def __init__(self, reporting_currency=None):
        self.reporting_currency=reporting_currency
        self.cells={}
        self.evidence={}

    def add(self,key,cell):
        if key in self.cells and self.cells[key]!=cell:
            raise ValueError('Conflicting worksheet cell: '+key)
        self.cells[key]=cell
        return key

    def source(self,key,cell):
        value=deepcopy(cell.as_dict())
        # Large source/receipt text is stored once, independently of formulas.
        from .configuration import digest
        for field in ('sources','notes'):
            refs=[]
            for item in value[field]:
                ref=digest(item);self.evidence.setdefault(ref,item);refs.append(ref)
            value[field]=refs
        return self.add(key,value)

    def missing(self,key,period,reason,detail,*,unit='money',currency=None,refs=()):
        if unit=='money' and currency is None:currency=self.reporting_currency
        if unit in ('ratio','days','shares'):currency=None
        return self.add(key,dict(value=None,unit=unit,currency=currency,period=period,
            reference=key,origin='derived',reason=reason,detail=detail,formula='',
            calculation={'operands':list(refs)},sources=[],notes=[],has_limitations=True))

    def formula(self,key,op,refs,*,period,weights=None,qualification=None,years=None,unit=None,nonzero=False,divisor=None):
        if not refs:raise ValueError('A formula requires named inputs')
        if key in self.cells:
            old=self.cells[key]
            if old.get('calculation',{}).get('operands')!=refs or old.get('period')!=period or old.get('formula')!=op:
                raise ValueError('Conflicting formula: '+key)
            c=old.get('calculation',{})
            if c.get('weights')!=([str(x) for x in weights] if weights is not None else None) or c.get('divisor')!=(str(divisor) if divisor is not None else None) or c.get('years')!=years or old.get('qualification')!=qualification:
                raise ValueError('Conflicting formula facts: '+key)
            return key
        values=[self.cells[r] for r in refs]
        result=dict(value=None,unit=unit or values[0]['unit'],currency=values[0]['currency'],
            period=period,origin='derived',reference=key,reason=None,detail='',
            formula=op,calculation=dict(operation=op,operands=refs),
            sources=[],notes=[],has_limitations=any(v.get('has_limitations') for v in values))
        if weights is not None:result['calculation']['weights']=[str(x) for x in weights]
        if divisor is not None:result['calculation']['divisor']=str(divisor)
        if years is not None:result['calculation']['years']=years
        if qualification is not None:result['qualification']=deepcopy(qualification)
        if op in ('ratio','growth','cagr','per_share'):result.update(unit=unit or ('per_share' if op=='per_share' else 'ratio'),currency=values[0]['currency'] if op=='per_share' else None)
        if qualification and qualification.get('limits'):result['has_limitations']=True
        if qualification and qualification['state']!='comparable':
            result.update(reason='incomparable' if qualification['state']=='incomparable' else 'scope_pending',detail=qualification['basis'])
        elif any(v['value'] is None for v in values):
            result.update(reason='input_pending',detail='必要输入尚无完整点值；见直接输入',blocked=[r for r,v in zip(refs,values) if v['value'] is None])
        elif op not in ('research_profit','per_share') and len({v['currency'] for v in values})>1:
            result.update(reason='currency_mismatch',detail='必要输入币种不同')
        else:
            numbers=[Decimal(v['value']) for v in values]
            with localcontext() as ctx:
                span=max(x.adjusted() for x in numbers)-min(x.as_tuple().exponent for x in numbers)
                precision=max(50,sum(len(x.as_tuple().digits) for x in numbers)+20,span+20)
                ctx.prec=precision+(32 if op in ('growth','cagr') else 0)
                result['calculation']['precision']=precision
                result['calculation']['rounding']='ROUND_HALF_EVEN'
                if op=='reference':
                    if len(numbers)!=1:raise ValueError('直接引用只接受一项输入')
                    number=numbers[0]
                elif op in ('sum','weighted'):
                    if len({v['unit'] for v in values})!=1:raise ValueError('Sum unit mismatch')
                    factors=[Decimal(str(x)) for x in weights] if weights is not None else [Decimal(1)]*len(values)
                    if len(factors)!=len(values):raise ValueError('Weights mismatch')
                    number=sum((n*w for n,w in zip(numbers,factors)),Decimal(0))
                    if op=='weighted':
                        if divisor is None or Decimal(divisor)<=0 or result['unit']!='shares':raise ValueError('股数权重或分母不合法')
                        number/=Decimal(divisor)
                        if number<=0:result.update(reason='denominator_invalid',detail='稀释加权平均股数须为正');number=None
                elif op in ('ratio','per_share'):
                    if len(numbers)!=2:raise ValueError('Ratio operands mismatch')
                    if op=='ratio' and values[0]['unit']!=values[1]['unit']:raise ValueError('Ratio units mismatch')
                    if op=='per_share' and (values[0]['unit'],values[1]['unit'])!=('money','shares'):raise ValueError('Per-share units mismatch')
                    if numbers[1]==0 or (numbers[1]<0 and not nonzero):
                        result.update(reason='denominator_invalid',detail='分母须非零' if nonzero else '分母须为正');number=None
                    else:number=numbers[0]/numbers[1]
                elif op in ('growth','cagr'):
                    if len(numbers)!=2 or values[0]['unit']!=values[1]['unit']:raise ValueError('Growth operands mismatch')
                    if numbers[1]<=0 or (op=='cagr' and numbers[0]<=0):
                        detail=('基期金额为零，无法计算增长率。' if numbers[1]==0 else
                                '基期金额为负，普通增长率要求正基期。' if numbers[1]<0 else
                                '本期金额非正，无法计算复合年增长率。')
                        reason=('negative_base' if numbers[1]<0 else 'zero_base') if op=='growth' else 'endpoint_invalid'
                        result.update(reason=reason,detail=detail);number=None
                    elif op=='cagr':
                        if years not in (3,5,10):raise ValueError('Unsupported horizon')
                        number=(numbers[0]/numbers[1])**(Decimal(1)/years)-1
                    else:number=numbers[0]/numbers[1]-1
                elif op=='research_profit':
                    if len(numbers)!=2 or values[1]['unit']!='ratio':raise ValueError('Research operands mismatch')
                    number=numbers[0]*(1-numbers[1])
                else:raise ValueError('Unknown fixed formula: '+op)
                if number is not None:
                    ctx.prec=precision
                    result['value']=str(+number)
                    # Monetary sums carry signed effects and each period's contribution.
                    # Ratios never acquire monetary bridges or effect amounts.
                    if op=='sum' and result['unit']=='money':
                        effects={};contributions=[]
                        for ref,v,w in zip(refs,values,factors):
                            for effect,amount in v.get('effect_amounts',{}).items():
                                delta=Decimal(amount)*w
                                effects[effect]=effects.get(effect,Decimal(0))+delta
                                contributions.append(dict(input=ref,period=v['period'],effect=effect,amount=str(delta)))
                        if effects:
                            result.update(effects=sorted(effects),effect_amounts={k:str(v) for k,v in effects.items()},effect_contributions=contributions)
                    if any(v.get('result_kind')=='known_part' for v in values):
                        result.update(result_kind='known_part',has_limitations=True)
        return self.add(key,result)

    def validate(self):
        """Linear reference/cycle validation; never re-run financial formulas."""
        return dict(cells=len(self.reachable(self.cells)),references='passed')

    def reachable(self, roots):
        """Follow the same result references for validation and scoped display."""
        done=set();active=set()
        pending=list(roots)
        def visit(key):
            if key in active:raise ValueError('Cyclic result reference: '+key)
            if key in done:return
            active.add(key)
            value=self.cells[key]
            for operand in (value.get('calculation') or {}).get('operands',[]):
                ref=operand if isinstance(operand,str) else operand.get('reference')
                if ref:visit(ref)
            for ref in value.get('sources',[])+value.get('notes',[]):
                if ref not in self.evidence:raise ValueError('Missing evidence: '+ref)
            available=value.get('available') or {}
            if available.get('metric'):visit(available['metric'])
            for field in ('issuer_growth_reference','amount_path'):
                if value.get(field):visit(value[field])
            for ref in value.get('debt_comparisons',[]):visit(ref)
            for ref in value.get('scope_evidence',[]):visit(ref)
            # A tax reconciliation can refer back to the result it explains.
            # Include its evidence without treating it as a formula operand.
            bridge = value.get('amount_bridge')
            if bridge:
                pending.append(bridge['reported'])
                pending.extend(term['reference'] for term in bridge['research_terms'])
            if value['value'] is not None and not Decimal(value['value']).is_finite():raise ValueError('Nonfinite value')
            active.remove(key);done.add(key)
        while pending:visit(pending.pop())
        return done
