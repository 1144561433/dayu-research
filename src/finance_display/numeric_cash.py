"""Fixed cash-period and DR-08 operations over already qualified frozen Cells."""
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal

from . import configuration as config, cash_facts as facts, cash_sources
from .model import Cell, total, scale_cell, combine, calculation_step, unique, product, addition
from .adjustment_summary import summarize

READY = 'calculated_not_financially_certified'


@dataclass
class Result:
    reference: str
    complete: bool
    known: str | None
    issues: list


def issue(code, item):
    return {'code':code,'item':item}


class Graph:
    """Select named sources and fixed roles; no amount arithmetic while building."""
    def __init__(self, base, own, own_states, scope_ids):
        self.base,self.own,self.own_states=base,own,own_states
        self.pair=base.current_pair;self.mapping=self.pair['mapping']
        self.facts=facts.compile_facts(self.pair,scope_ids)
        self.sources,self.steps,self.outputs={}, {}, {}
        self.current=None
        self.comparison_parts={}

    def emit(self, tag, operation, refs=(), **parameters):
        step={'operation':operation,'operands':list(refs),'period':deepcopy(self.period),
              'currency':self.currency,'label':tag,'basis':self.basis,**parameters}
        reference='cash|'+config.digest({'scope':self.current,'tag':tag,'step':step})+'|derived'
        self.steps[reference]=step
        return reference

    def absent(self, tag, issues, refs=(), known=None):
        scope=self.mapping.get('cash_scopes',{}).get(self.current,{})
        reasons=[]
        labels={'payment_union_unresolved':'付款之间的包含或重复范围待核','payment_union_incomplete':'尚未核齐互不重复的资本付款',
                'reported_unavailable':'付款原记录没有可用数值','non_numeric':'公司原文没有点值',
                'cash_period_attribution_pending':'累计调整在本期的归属待核','period_adjustment_attribution_pending':'累计调整的未知部分尚不能分配至本期',
                'configuration_pending':'本期批准调整的适用关系待核','cash_period_partial':'整体期间仅有部分实际付款',
                'normalization_cash_assessment_pending':'本期现金调整的适用范围待核','lease_not_in_known_capex':'租赁付款是否已计入这部分资本开支待核'}
        for issue_item in issues:
            code,item=issue_item['code'],issue_item['item']
            if code=='payment_coverage_unresolved':
                reasons.append(scope.get('coverage',{}).get(item,{}).get('basis','资本付款范围待核'))
            elif code.startswith('lease_') or code.startswith('cfo_lease'):
                reasons.append(scope.get('lease_cfo',{}).get(item,{}).get('basis') or scope.get('coverage',{}).get('lease',{}).get('basis') or labels.get(code,'同笔租赁付款的范围待核'))
            else:reasons.append(labels.get(code,'本期现金来源或付款范围尚未核定'))
        ref=self.emit(tag,'unresolved',refs,issues=unique(issues),known=known,detail=' '.join(dict.fromkeys(reasons)))
        return Result(ref,False,known,unique(issues))

    def get_leaf(self, ref, version, assessment):
        bid=ref['binding_id'];link=self.base.value['bindings'].get(bid)
        if link is None:
            return self.absent(bid,[issue('input_not_requested',bid)])
        if version=='reported':
            if link.get('read_status')!='returned':
                return self.absent(bid,[issue('reported_unavailable',bid)])
            cell=self.base.cell(bid)
        else:
            target=(assessment or {}).get('targets',{}).get(bid)
            if not target or target['target_id'] not in self.own:
                tid=target['target_id'] if target else bid
                return self.absent(bid,[issue(self.own_states.get(tid,'normalization_target_unavailable'),tid)])
            cell=deepcopy(self.own[target['target_id']])
        self.sources[cell.reference]=cell
        if cell.value is None:
            return self.absent(bid,[issue(cell.reason or 'non_numeric',bid)],[cell.reference])
        return Result(cell.reference,True,cell.reference,[])

    def source(self, source, key, version, assessment):
        leaves=[self.get_leaf(ref,version,assessment) for ref in cash_sources.leaves(source)]
        if 'binding_id' in source:
            return leaves[0]
        issues=[i for leaf in leaves for i in leaf.issues]
        if version=='normalized':
            q=(assessment or {}).get('period_qualifications',{}).get(key,{})
            if q.get('state')!='ready':issues.append(issue('cash_period_attribution_pending',key))
            actual={}
            for leaf in leaves:
                if leaf.reference in self.sources:
                    for receipt in self.sources[leaf.reference].normalization_reads:
                        for decision in receipt['decisions']:
                            if decision['treatment']!='omitted':actual[decision['id']]=decision
            if set(actual)!=set(q.get('judgment_ids',[])):
                issues.append(issue('cash_period_receipt_set_pending',key))
            if (key=='cfo' and source['kind']=='remainder' and not issues
                    and any(d['treatment']=='unavailable' for d in actual.values())
                    and all(d['treatment'] in ('retained','unavailable') and d['applied_delta'] is None for d in actual.values())):
                baseline = self.outputs[self.current]['reported']['cfo']['reference']
                ref = self.emit('normalized:cfo-disclosed-base','retained_base',[baseline],
                                qualified_sources=[leaf.reference for leaf in leaves],detail=q['basis'])
                return Result(ref,True,ref,[])
            if source['kind']=='remainder' and any(d['treatment'] in ('partial','unavailable') for d in actual.values()):
                issues.append(issue('period_adjustment_attribution_pending',key))
        refs=[leaf.reference for leaf in leaves]
        if source['kind']=='remainder':
            if issues:return self.absent(key,issues,refs)
            result=self.emit(key,'sum',refs,weights=['1',*['-1']*(len(refs)-1)],deduplicate=False)
            return Result(result,True,result,[])
        if source['coverage']=='partial':issues.append(issue('cash_period_partial',key))
        # Partial amount support is only for the actually known independent
        # periods. It never invents the absent quarter or the cumulative Raw.
        usable=[leaf.known for leaf in leaves if leaf.known]
        eligibility=[i for i in issues if i['code'] in ('cash_period_attribution_pending','cash_period_receipt_set_pending')]
        known=self.emit(key+':known-periods','sum',usable,weights=['1']*len(usable)) if usable and not eligibility else None
        if issues:return self.absent(key,issues,refs,known)
        return Result(known,True,known,[])

    def direction(self, result, key, direction):
        if direction=='unassessed':return self.absent(key,[issue('cash_direction_unresolved',key)],[result.reference])
        ref=self.emit(key,'scale',[result.reference],factor='-1' if direction=='cash_contribution' else '1')
        if result.complete:return Result(ref,True,ref,[])
        known=self.emit(key+':known','scale',[result.known],factor='-1' if direction=='cash_contribution' else '1') if result.known else None
        return self.absent(key,result.issues,[ref],known)

    def pair_kind(self, left, right, contained, disjoint, relations):
        if right in contained[left]:return 'includes',None
        if left in contained[right]:return 'inside',None
        if frozenset((left,right)) in disjoint:return 'disjoint',None
        for rid,r in relations.items():
            if {r['left'],r['right']}=={left,right}:return r['kind'],rid
        return 'unknown',None

    def capex(self, scope, payments, portions, version, assessment):
        contained=facts._contained(scope);disjoint=facts._disjoint(scope,contained)
        relationships=scope['payment_relations']
        if version=='normalized' and (assessment or {}).get('state')!='ready':
            contained={p:set() for p in payments};disjoint=set();relationships={}
        roots=[p for p in payments if not any(p in c for c in contained.values())]
        # Source-complete outer objects are authoritative. If an outer source
        # is unavailable, a proven child is still a usable known component.
        ordered=sorted(payments,key=lambda p:(-len(contained[p]),scope['payments'][p]['role']!='company_capex',p))
        chosen=[];subtract=[];overlap_nodes=set();issues=[]
        for role,cov in scope['coverage'].items():
            if cov['status'] in ('partial','unassessed'):issues.append(issue('payment_coverage_unresolved',role))
        if version=='normalized' and (assessment or {}).get('state')!='ready':
            issues.append(issue('normalization_cash_assessment_pending',self.current))
        for root in roots:issues.extend(payments[root].issues)
        for pid in ordered:
            result=payments[pid]
            if not result.known:continue
            if any(pid in contained[c] for c in chosen):continue
            proposed=[];safe=True
            for other in chosen:
                kind,rid=self.pair_kind(pid,other,contained,disjoint,relationships)
                if kind=='disjoint':continue
                if (kind=='overlap' and result.complete and payments[other].complete
                        and portions.get(rid) and portions[rid].complete
                        and pid not in overlap_nodes and other not in overlap_nodes and not proposed):
                    proposed=[(rid,other)];continue
                safe=False;break
            if not safe:
                issues.append(issue('payment_union_unresolved',pid));continue
            chosen.append(pid)
            for rid,other in proposed:
                subtract.append(portions[rid].reference);overlap_nodes.update((pid,other))
        if set(roots)-set(chosen):issues.append(issue('payment_union_incomplete',','.join(sorted(set(roots)-set(chosen)))))
        # Do not use a single Raw intersection for distinct pairs without a
        # true multi-way intersection model.
        used_sources=[config.digest(scope['payment_relations'][rid]['portion']['source']) for rid in portions if portions[rid].reference in subtract]
        if len(used_sources)!=len(set(used_sources)):
            issues.append(issue('multiple_intersection_pending',self.current));subtract=[];chosen=chosen[:1]
        refs=[payments[p].known for p in chosen]+subtract
        known=self.emit(version+':capex-known','sum',refs,weights=['1']*len(chosen)+['-1']*len(subtract)) if refs else None
        if issues or not known:
            return self.absent(version+':capex',issues or [issue('payment_sources_unavailable',self.current)],
                               [payments[p].reference for p in roots],known),chosen,contained,disjoint
        return Result(known,True,known,[]),chosen,contained,disjoint

    def overlap(self, scope, payments, portions, capex, chosen, contained, disjoint, version):
        leases=[p for p,x in scope['payments'].items() if x['role']=='lease']
        selected=[];issues=[]
        if not leases and scope['coverage']['lease']['status']=='complete':
            issues.append(issue('cfo_lease_membership_unresolved',self.current))
        if scope['coverage']['lease']['status'] in ('partial','unassessed'):
            issues.append(issue('lease_coverage_unresolved',self.current))
        for pid in sorted(leases,key=lambda p:(-len(contained[p]),p)):
            r=scope['lease_cfo'].get(pid,{'extent':'unknown'})
            if r['extent']=='none':continue
            covered=any((pid==c or pid in contained[c]) and payments[c].complete for c in chosen)
            if not covered:
                issues.append(issue('lease_not_in_known_capex',pid));continue
            if r['extent']=='unknown':
                issues.append(issue('cfo_lease_relationship_unresolved',pid));continue
            value=payments[pid] if r['extent']=='full' else portions.get(pid)
            if value is None or not value.complete:
                issues.append(issue('cfo_lease_amount_unresolved',pid));continue
            skip=False;safe=True
            for previous,extent,_ in selected:
                if pid in contained[previous] and extent=='full':skip=True;break
                if frozenset((pid,previous)) not in disjoint:
                    safe=False;break
            if skip:continue
            if not safe:
                issues.append(issue('cfo_lease_union_unresolved',pid));continue
            selected.append((pid,r['extent'],value.reference))
        refs=[r for _,_,r in selected]
        if refs:known=self.emit(version+':lease-overlap-known','sum',refs,weights=['1']*len(refs))
        elif not issues:
            known=self.emit(version+':lease-overlap-zero','zero',basis='本范围实际租赁均未扣CFO，或未识别额外租赁付款；不推未知为零')
        else:known=None
        if issues:return self.absent(version+':lease-overlap',issues,[payments[p].reference for p in leases],known)
        return Result(known,True,known,[])

    def build(self, *, roles=None):
        for sid,view in self.facts['scopes'].items():
            self.current=sid;self.outputs[sid]={}
            for version in ('reported','normalized'):
                entry=view[version];scope=entry.get('facts',view['reported']['facts']);assessment=entry.get('assessment')
                self.period,metric,variant=cash_sources.metadata(self.mapping,scope['cfo'])
                self.currency=metric['currency'];self.basis=scope['basis']
                cfo=self.source(scope['cfo'],'cfo',version,assessment)
                # Derived wrapper names the actual CFO separately from the
                # retained original source and never changes its source dates.
                cref=self.emit(version+':cfo','sum',[cfo.reference],weights=['1'])
                cfo=(Result(cref,True,cref,[]) if cfo.complete else self.absent(version+':cfo',cfo.issues,[cref],cfo.known))
                if roles == {'cfo'}:
                    ref=cfo.reference
                    if version=='normalized':
                        ref=self.emit(version+':cfo:bridge','bridge',[ref,self.outputs[sid]['reported']['cfo']['reference']])
                    self.outputs[sid][version]={'cfo':{'reference':ref,'state':READY if cfo.complete else 'pending','issues':deepcopy(cfo.issues)}}
                    continue
                payments={p:self.direction(self.source(v['source'],'payment:'+p,version,assessment),
                                          version+':payment:'+p,v['direction']) for p,v in scope['payments'].items()}
                portions={rid:self.direction(self.source(r['portion']['source'],'overlap:'+rid,version,assessment),
                                            version+':portion:'+rid,r['portion']['direction'])
                          for rid,r in scope['payment_relations'].items() if 'portion' in r}
                capex,chosen,contained,disjoint=self.capex(scope,payments,portions,version,assessment)
                cparts={pid:self.direction(self.source(r['portion']['source'],'cfo_overlap:'+pid,version,assessment),
                                          version+':cfo-portion:'+pid,r['portion']['direction'])
                        for pid,r in scope['lease_cfo'].items() if 'portion' in r}
                overlap=(self.absent(version+':lease-overlap',[issue('normalization_cash_assessment_pending',sid)], [capex.reference])
                         if version=='normalized' and (assessment or {}).get('state')!='ready'
                         else self.overlap(scope,payments,cparts,capex,chosen,contained,disjoint,version))
                issues=unique(cfo.issues+capex.issues+overlap.issues)
                refs=[cfo.reference,capex.reference,overlap.reference]
                if cfo.complete and capex.complete and overlap.complete:
                    ref=self.emit(version+':fcf','sum',refs,weights=['1','-1','1'])
                    fcf=Result(ref,True,ref,[])
                else:
                    # CFO and a real known capital component are necessary.
                    # An unknown credit is an explicit missing additive term,
                    # not a zero observation or a complete FCF.
                    kr=[cfo.known,capex.known];weights=['1','-1']
                    if overlap.known:kr.append(overlap.known);weights.append('1')
                    known=self.emit(version+':fcf-known','sum',kr,weights=weights) if all(kr[:2]) else None
                    fcf=self.absent(version+':fcf',issues,refs,known)
                results={'cfo':cfo,'capex':capex,'lease_overlap':overlap,'fcf':fcf}
                self.outputs[sid][version]={}
                for role,result in results.items():
                    if version=='normalized':
                        baseline=self.outputs[sid]['reported'][role]['reference']
                        ref=self.emit(version+':'+role+':bridge','bridge',[result.reference,baseline])
                    else:ref=result.reference
                    self.outputs[sid][version][role]={'reference':ref,'state':READY if result.complete else 'pending',
                                                     'issues':deepcopy(result.issues)}
                from .common_cash import record
                record(self,scope,assessment,version,variant,self.outputs[sid][version]['cfo']['reference'],
                       payments,cparts,contained,disjoint)
        return self

    def as_dict(self):
        return {'steps':deepcopy(self.steps),'outputs':deepcopy(self.outputs),'source_references':sorted(self.sources)}


def _available(cell, candidate, ref, issues):
    from .explanations import numeric_formula
    proxy=deepcopy(candidate);calculation_step(proxy,'reference',[candidate])
    cell.notes=unique(cell.notes+candidate.notes);cell.sources=unique(cell.sources+candidate.sources)
    cell.inputs=unique(cell.inputs+candidate.inputs)
    cell.available={'kind':'known_part','metric':ref,'view':'period','target_view':'period',
        'label':'实际已核非重复组成','scope':candidate.label,'basis':cell.basis,
        'component_basis':candidate.basis or cell.basis,'unresolved':[x['code']+':'+str(x['item']) for x in issues],
        'value':str(candidate.value),'unit':candidate.unit,'currency':candidate.currency,'period':deepcopy(cell.period),
        'origin':'derived','inputs':deepcopy(candidate.inputs),'effects':deepcopy(candidate.effects),
        'effect_amounts':{k:str(v) for k,v in candidate.effect_amounts.items()},
        'formula':numeric_formula(proxy),'calculation':deepcopy(proxy.calculation)}


def contributions(cell):
    """Current signed source contributions, including cross-period cancellation."""
    ledgers=[n['items'] for n in cell.notes if n.get('kind')=='cash_contributions']
    if ledgers:
        if len(ledgers)!=1:raise ValueError('现金贡献明细必须唯一对应当前结果')
        return deepcopy(ledgers[0])
    items=[]
    for key,amount in sorted(cell.effect_amounts.items()):
        if amount==0:continue
        records=[n['record'] for n in cell.notes if n.get('kind')=='normalize' and n.get('effect_key')==key]
        decisions=[d for r in cell.normalization_reads for d in r['decisions'] if d.get('effect_key')==key]
        items.append({'effect_key':key,'reference':cell.reference,'period':deepcopy(cell.period),
                      'amount':str(amount),'names':unique([r['item'] for r in records]) or ['已核现金调整'],
                      'reasons':unique([d['reason'] for d in decisions if d.get('reason')]),
                      'adjustment_ids':unique([d['id'] for d in decisions])})
    return items


def carry_contributions(cell,args,weights):
    items=[]
    for arg,weight in zip(args,weights):
        for item in contributions(arg):
            item['amount']=str(product(item['amount'],weight))
            if Decimal(item['amount'])!=0:items.append(item)
    # An ancestor ledger describes its own result, never an additional amount
    # to count beside the current weighted contribution ledger.
    cell.notes=[n for n in cell.notes if n.get('kind')!='cash_contributions']
    if items:cell.notes.append({'kind':'cash_contributions','items':items})


def cash_bridge(cell,reported,label):
    summary=summarize(cell,reported,label)
    items=[];net=Decimal(0)
    for contribution in contributions(cell):
        item={k:deepcopy(contribution[k]) for k in ('effect_key','amount','names','reasons','adjustment_ids')}
        period=contribution['period'] or {}
        period_label=(period['start']+'—'+period['end'] if 'start' in period and 'end' in period
                      else period.get('instant',period.get('label','')))
        if period_label:item['names']=[period_label+' · '+name for name in item['names']]
        amount=Decimal(item['amount']);net=addition(net,amount)
        item['direction']='增加' if amount>0 else '减少'
        items.append(item)
    if net!=Decimal(summary['net_adjustment']):raise ValueError('现金逐来源期间贡献与净调整不符')
    summary['items']=items;summary['has_adjustments']=bool(items)
    return summary


def evaluate(step,cells):
    args=[cells[r] for r in step['operands']];op=step['operation']
    if op=='sum':cell=total(args,'已核现金期间/范围按有符号权重相加',weights=[Decimal(w) for w in step['weights']],deduplicate=False)
    elif op=='scale':cell=scale_cell(args[0],Decimal(step['factor']),'按已核现金方向转换一次')
    elif op=='zero':cell=Cell(value=Decimal(0),currency=step['currency'],basis=step['basis'])
    elif op=='unresolved':
        cell=combine(args,'现金实际必要条件尚未齐备')
        cell.value=None;cell.reason='scope_pending';cell.detail=step['detail']
        calculation_step(cell,'reference' if len(args)==1 else 'cash_conditions',args)
    elif op=='retained_base':
        cell=deepcopy(args[0])
        for source in step['qualified_sources']:
            cell.notes=unique(cell.notes+cells[source].notes)
        cell.notes=unique(cell.notes+[{'kind':'reading_limitation','text':step['detail'],'applies_to_result':True}])
        cell.detail=step['detail']
        calculation_step(cell,'reference',[args[0]])
    elif op=='bridge':
        cell=deepcopy(args[0]);calculation_step(cell,'reference',[args[0]])
        if cell.value is not None and args[1].value is not None:
            try:cell.adjustment_summary=cash_bridge(cell,args[1],'同期间Reported '+step['label'])
            except ValueError as exc:
                cell.adjustment_summary=None
                cell.notes.append({'kind':'reading_limitation','text':'现金调整桥待核：'+str(exc),'reported_reference':args[1].reference})
        else:cell.adjustment_summary=None
    else:raise ValueError('未知公共现金操作：'+op)
    if op in ('sum','scale') and cell.value is not None:
        carry_contributions(cell,args,step['weights'] if op=='sum' else [step['factor']])
    cell.period=deepcopy(step['period']);cell.currency=step['currency'];cell.origin='derived'
    cell.label=step['label'];cell.basis=step['basis'] or cell.basis
    if op!='bridge':cell.adjustment_summary=None
    if op=='unresolved' and step['known'] is not None:
        candidate=cells[step['known']]
        if candidate.value is not None:_available(cell,candidate,step['known'],step['issues'])
    return cell


def calculate(graph, outputs=None):
    if outputs is None: outputs={}
    cells=dict(graph.sources)
    for ref,step in graph.steps.items():
        cell=evaluate(step,cells);cell.reference=ref;cells[ref]=cell;outputs[ref]=cell
    return outputs


def completed_outputs(graph,cells):
    outputs=deepcopy(graph.outputs)
    for versions in outputs.values():
        for version,roles in versions.items():
            for role,item in roles.items():
                cell=cells.get(item['reference'])
                if cell is None:
                    item['state']='not_executed'
                    item['issues']=unique(item['issues']+[issue('cash_execution_incomplete',role)])
                    if version=='normalized':
                        item['bridge']={'state':'unavailable','reported_reference':versions['reported'][role]['reference']}
                    continue
                if item['state']==READY and cell.value is None:
                    item['state']='pending'
                    item['issues']=unique(item['issues']+[issue(cell.reason or 'cash_numeric_pending',role)])
                if version=='normalized':
                    item['bridge']={'state':'complete' if cell.adjustment_summary else 'pending' if cell.value is not None else 'unavailable',
                                    'reported_reference':versions['reported'][role]['reference']}
    return outputs
