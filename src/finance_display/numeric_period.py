"""Period-specific approved contributions over frozen own returns; no reader calls."""
from copy import deepcopy
from decimal import Decimal

from . import configuration as config, period_facts
from .model import Cell, addition, product, total, scale_cell, calculation_step, unique


def signed_sum(values):
    result=Decimal(0)
    for value in values:result=addition(result,value)
    return result


def scoped_notes(cell, ids):
    # Original full receipts remain provenance and remain arithmetically valid.
    # Only judgment-specific current restrictions outside this selected scope
    # are excluded; the unchanged source Cell is still a named input.
    ids=set(ids)
    return [deepcopy(n) for n in cell.notes if not (
        n.get('kind') in ('fact_gap','retained_effect') and n.get('adjustment_ids')
        and not ids.intersection(n['adjustment_ids']))]


def member_decisions(cell, ids):
    ds={d['id']:d for r in cell.normalization_reads for d in r['decisions']}
    if any(j not in ds or ds[j]['treatment']=='omitted' for j in ids):
        raise ValueError('期间贡献缺少实际自身选中回执')
    return [ds[j] for j in ids]


def contribution_factor(mapping, source_bid, target_bid):
    from .numeric_composition import EXPENSES
    target=mapping['metrics'][mapping['bindings'][target_bid]['metric']]['definition_id']
    source=mapping['value_conventions'][source_bid]['convention']
    return (-1 if source=='expense_positive' else 1)*(-1 if target in EXPENSES else 1)


def evaluate(trace, cells, mapping, normal, own_cells, proofs=None):
    """Re-evaluate one declared new local operation, not the composition graph."""
    op=trace['operation'];aid=trace['application_id'];app=normal['period_applications'][aid]
    if app['state']!='ready':raise ValueError('未核期间事实不能生成数值节点')
    matter=next((m for m in app['matters'] if m['id']==trace.get('matter_id')),None)
    operands=[cells[x['reference']] for x in trace['operands']]
    target_bid=normal['targets'][app['target']]['mapping']['binding_id']
    target=cells[trace['target_reference']]
    period=mapping['bindings'][target_bid]['period']
    if (mapping['bindings'][target_bid]['selected_record_id'] not in target.inputs
            or target.currency!=mapping['metrics'][mapping['bindings'][target_bid]['metric']]['currency']
            or (target.period.get('start'),target.period.get('end'))!=(period['start'],period['end'])):
        raise ValueError('期间贡献目标锚点日期不符')
    if matter is None:raise ValueError('期间事项不存在')
    if op=='period_judgment_component':
        tid=trace['source_target'];member=next((m for m in matter['members'] if m['target_id']==tid),None)
        if member is None or len(operands)!=1 or operands[0].reference!=own_cells[tid].reference:
            raise ValueError('期间贡献来源不属于实际事项端点')
        if matter['treatment']!='apply_known':raise ValueError('未核目标贡献不能投影累计已知金额')
        source=operands[0];ds=member_decisions(source,member['judgment_ids'])
        if any(d['treatment'] not in ('applied','partial') or d['applied_delta'] is None for d in ds):
            raise ValueError('保留或未知回执不是期间零贡献')
        factor=contribution_factor(mapping,normal['targets'][tid]['mapping']['binding_id'],target_bid)
        amount=signed_sum(product(d['applied_delta'],factor) for d in ds)
        result=Cell(value=amount,unit=source.unit,currency=source.currency,basis=source.basis,
                    period=deepcopy(source.period),inputs=deepcopy(source.inputs),sources=deepcopy(source.sources),
                    notes=scoped_notes(source,member['judgment_ids']),formula='已算自身回执中本事项的实际贡献（按目标方向）',
                    effects=[matter['effect_key']],effect_amounts={matter['effect_key']:amount})
    elif op=='period_contribution':
        if matter['treatment']!='apply_known':raise ValueError('非已知事项不能差分')
        tids=period_facts.source_targets(app)
        expected=[(aid,matter['id'],tid) for tid in tids]
        actual=[(c.calculation.get('application_id'),c.calculation.get('matter_id'),c.calculation.get('source_target')) for c in operands]
        if actual!=expected or any(c.calculation['operation']!='period_judgment_component' for c in operands):
            raise ValueError('期间贡献端点顺序或事项不符')
        weights=[1]+([-1]*(len(tids)-1))
        result=total(operands,'整体已应用事项贡献 − 独立期间事项贡献',weights,deduplicate=False)
        result.period=deepcopy(target.period);result.basis=target.basis
    elif op=='period_carried_total':
        if matter['treatment']!='already_carried' or [c.calculation.get('included') for c in operands]!=matter['includes']:
            raise ValueError('独立承接总额须逐一引用实际包含项')
        if any(c.calculation.get('operation')!='period_carried' or c.calculation.get('application_id')!=aid or c.calculation.get('matter_id')!=matter['id'] for c in operands):
            raise ValueError('独立承接总额引用了其他事项')
        result=total(operands,'已独立承接的本期事项',[1]*len(operands),deduplicate=False)
    elif op in ('period_overlap','period_carried'):
        bundle=trace['bundle']
        if not matter.get('includes') or len(operands)!=1:
            raise ValueError('期间包含投影缺少明确控制或载体')
        if any(operands[0].effect_amounts.get(k,Decimal(0))!=Decimal(v) for k,v in bundle.items()):
            raise ValueError('期间包含投影不是载体的实际完整贡献')
        proof=proofs or SupportGraph(cells,mapping,normal,own_cells)
        proof.projection(trace)
        # The declared actual carrier and whole scope have now been verified.
        amount=signed_sum(Decimal(v) for v in bundle.values())
        amount=product(amount,trace['composition_weight'])
        result=Cell(value=amount,unit=target.unit,currency=target.currency,basis=target.basis,
                    period=deepcopy(target.period),inputs=deepcopy(operands[0].inputs),
                    sources=deepcopy(operands[0].sources),notes=deepcopy(operands[0].notes),
                    effects=[matter['effect_key']],effect_amounts={matter['effect_key']:amount},
                    formula='引用已承接事项贡献；本层包含控制，不新增正式调整')
    else:raise ValueError('未知期间局部运算')
    calculation_step(result,op,operands,**{k:deepcopy(v) for k,v in trace.items() if k not in ('operation','operands')})
    return result


class PeriodEngine:
    def __init__(self,host):
        self.host=host
        bids={bid for fact in host.compositions.values() for bid in [fact['parent'],*fact['children']]}
        bids.update(host.component_bindings)
        self.facts=period_facts.for_bindings(host.pair,bids)
        self.apps=(self.facts or {}).get('applications',{})
        self.by_target={}
        for aid,a in self.apps.items():self.by_target.setdefault(a['target'],[]).append(aid)
        self.controls={};self.resolved={};self.active=set();self.proofs_by_binding={};self.qualified_paths={}

    def fail(self,code,detail):
        from .numeric_composition import Pending
        raise Pending(code,detail)

    def node(self,op,aid,mid,operands,target,**params):
        trace={'operation':op,'application_id':aid,'matter_id':mid,'target_reference':target.reference,
               'operands':[{'reference':c.reference} for c in operands],**params}
        cell=evaluate(trace,self.host.cells,self.host.mapping,self.host.normal,self.host.own_cells)
        return self.host.put(cell,['period',trace],cell.formula)

    def own_source(self,tid):
        target=self.host.normal['targets'][tid]
        cell=self.host.own_cells.get(tid)
        if cell is None or cell.value is None:
            self.fail('period_source_unavailable','期间端点无实际可复用自身返回：'+tid)
        # Close the frozen original reference without treating a nature-source
        # (e.g. positive SBC) as a functional statement expense.
        self.host.put(self.host.base.cell(target['mapping']['binding_id']))
        return self.host.put(cell)

    def supports(self,included,children,weights):
        """One complete actual carrier, not leaf occurrence in an ancestor."""
        found=[]
        for i,(child,w) in enumerate(zip(children,weights)):
            if 'application_id' in included:
                token=included['application_id']+'#'+included['matter_id']
                bundle=child.period_support.get(token)
                if bundle is not None and all(child.cell.effect_amounts.get(k,Decimal(0))==v for k,v in bundle.items()):
                    found.append((i,bundle,w))
            else:
                tid=included['target_id'];ids=set(included['judgment_ids'])
                choices={j['id']:j for j in self.host.normal['targets'][tid]['judgments']}
                keys={choices[j]['effect_key'] for j in ids}
                if all(ids.intersection(j['id'] for j in self.host.normal['targets'][tid]['judgments'] if j.get('effect_key')==k)
                       <= child.lineage.get(k,{}).get(tid,set()) for k in keys):
                    ds=member_decisions(self.own_source(tid),included['judgment_ids'])
                    if any(d['treatment'] not in ('applied','partial') for d in ds):
                        self.fail('period_included_unquantified','被承接季度事项尚无已量化实际贡献：'+tid)
                    found.append((i,{k:child.cell.effect_amounts.get(k,Decimal(0)) for k in keys},w))
        if len(found)!=1:self.fail('period_carrier_pending','包含引用缺唯一完整实际载体：'+str(included))
        return found[0]

    def selections(self,matter,children,weights):
        selected=[];seen=set()
        for included in matter.get('includes',[]):
            i,bundle,w=self.supports(included,children,weights)
            keys={(i,k) for k in bundle}
            if seen & keys:self.fail('period_overlap_scope_pending','同事项载体被嵌套或重复包含')
            seen |= keys;selected.append((i,bundle,w,included))
        return selected

    def own(self,bid,native):
        from .numeric_composition import Value
        tid=self.host.targets.get(bid);ids=self.by_target.get(tid,[])
        if not ids:return native
        if bid in self.resolved:return self.resolved[bid]
        if bid in self.active:self.fail('period_cycle','期间承接循环：'+bid)
        if any(self.apps[aid]['state']!='ready' for aid in ids):
            self.fail('period_application_pending','本目标仍有必要期间事实未核：'+tid)
        # Complete retain-only endpoint proofs are not prerequisites for keeping
        # an unadjusted Raw. Preserve paths containing real gaps or adjustments.
        if native is not None and not self.host.normal['targets'][tid]['judgments']:
            retain_only=True
            for aid in ids:
                app=self.apps[aid]
                if app.get('limitations'):retain_only=False
                for matter in app['matters']:
                    if matter['treatment']!='retain' or matter.get('attribution_gap'):
                        retain_only=False;continue
                    for member in matter['members']:
                        source=self.host.own_cells.get(member['target_id'])
                        if source is None or any(d['category']!='retain_complete' for d in member_decisions(source,member['judgment_ids'])):
                            retain_only=False
            if retain_only:return native
        self.active.add(bid)
        try:
            base=native.cell if native else self.host.raw(bid)
            terms=[];notes=destination_notes(self.host.normal,tid);supports={};controls=[]
            for aid in ids:
                app=self.apps[aid]
                notes.extend({'kind':'reading_limitation','text':s,'period_application':aid} for s in app.get('limitations',[]))
                for matter in app['matters']:
                    mid=matter['id'];key=matter.get('effect_key');sources=[]
                    for member in matter['members']:
                        source=self.own_source(member['target_id']);sources.append(source)
                        notes.extend(scoped_notes(source,member['judgment_ids']))
                    if matter['treatment']=='retain':
                        if matter.get('attribution_gap'):notes.append({'kind':'fact_gap','text':matter['attribution_gap'],'period_application':aid,'matter_id':mid})
                        continue
                    if matter['treatment']=='already_carried':
                        fact=self.host.by_parent.get(bid)
                        if fact is None:self.fail('period_carrier_pending','独立承接控制须有实际下层组成')
                        included_tids=[self.apps[x['application_id']]['target'] if 'application_id' in x else x['target_id'] for x in matter['includes']]
                        included_bids={self.host.normal['targets'][t]['mapping']['binding_id'] for t in included_tids}
                        carrier_bids=[b for b in fact[1]['children'] if ({b}|period_facts._descendants(self.host.mapping,b)) & included_bids]
                        children=[self.host.build(b) for b in carrier_bids];weights=[self.host.weight(b) for b in carrier_bids]
                        selected=self.selections(matter,children,weights)
                        pieces=[self.node('period_carried',aid,mid,[children[i].cell],base,
                             bundle={k:str(v) for k,v in bundle.items()},composition_weight=str(w),included=deepcopy(included),carrier_binding=carrier_bids[i]) for i,bundle,w,included in selected]
                        term=self.node('period_carried_total',aid,mid,pieces,base)
                    else:
                        parts=[self.node('period_judgment_component',aid,mid,[self.own_source(st)],base,source_target=st) for st in period_facts.source_targets(app)]
                        term=self.node('period_contribution',aid,mid,parts,base)
                    if term.value is None:self.fail('period_contribution_pending','期间贡献无值：'+aid+'/'+mid)
                    terms.append(term);supports[aid+'#'+mid]={key:term.value}
                    controls.append({'application_id':aid,'matter':matter,'reference':term.reference})
                    if matter.get('attribution_gap'):notes.append({'kind':'fact_gap','text':matter['attribution_gap'],'period_application':aid,'matter_id':mid})
            result=total([base,*terms],'直接本期基础 ＋ 本期已核事项贡献',[1]*(1+len(terms)),deduplicate=False)
            result.notes=unique(result.notes+notes)
            result.period=deepcopy(base.period);result.basis=base.basis
            result.notes.append({'kind':'period_applicability','applications':ids,'target':tid,
                'text':'仅承接已批准事项的本期贡献；端点回执为原期间，不生成本期自身Normalize判断。'})
            cell=self.host.put(result,['period',bid,'own_control'],'本期损益基础及期间事项控制')
            lineage=deepcopy(native.lineage) if native else {}
            paths=deepcopy(native.paths) if native else {}
            for key in cell.effect_amounts:paths.setdefault(key,set()).add(tid)
            value=Value(cell,lineage,paths,{**(native.period_support if native else {}),**supports})
            self.controls[bid]=controls;self.resolved[bid]=value
            return value
        finally:self.active.remove(bid)

    def overlaps(self,bid,children,weights,own,child_ids):
        """Return control projections and the specifically authorized child keys."""
        overlaps=[];handled=set();evidence={};bundle_updates={}
        self.proofs_by_binding[bid]=[]
        for control in self.controls.get(bid,[]):
            aid=control['application_id'];matter=control['matter'];key=matter['effect_key'];mid=matter['id']
            if not matter.get('includes'):continue
            selected=self.selections(matter,children,weights)
            pieces=[];bundle={}
            for i,part,w,included in selected:
                entries={(i,k) for k in part}
                if handled & entries:self.fail('period_overlap_scope_pending','多个父事项重复控制同一子贡献')
                # A differently keyed parent aggregate cannot silently replace
                # another direct-quarter own control on the same child matter.
                native_keys={d['effect_key'] for d in self.host.decisions(bid).values() if d['effect_key']}
                if (set(part)&native_keys)-{key}:self.fail('period_overlap_scope_pending','父层独立季度控制与期间合列包含范围重叠')
                handled |= entries
                self.qualified_paths.setdefault((bid,key),set()).update(*(children[i].paths.get(k,set()) for k in part))
                pieces.append(self.node('period_overlap',aid,mid,[children[i].cell],own.cell,
                        bundle={k:str(v) for k,v in part.items()},composition_weight=str(w),included=deepcopy(included),carrier_binding=child_ids[i]))
                for k,v in part.items():bundle[k]=addition(bundle.get(k,0),product(v,w))
            combined=self.host.sum(pieces,[1]*len(pieces),['period',aid,mid,'overlap'],'下层已承接事项（父层控制方向）')
            parent=self.host.cells[control['reference']]
            if matter.get('includes_mode')=='aggregate':
                if matter['includes_coverage']=='complete' and combined.value!=parent.value:
                    self.fail('period_aggregate_reconciliation_pending','完整父合列与实际独立组成不符：'+aid+'/'+mid)
                remainder=addition(parent.value,combined.value.copy_negate())
                bundle[key]=addition(bundle.get(key,0),remainder)
            else:
                # Partial endpoint judgments remain partial controls; complete
                # same-effect containment cannot exceed or reverse the parent.
                decisions=[d for member in matter['members'] for d in member_decisions(self.own_source(member['target_id']),member['judgment_ids'])]
                if matter['treatment']!='already_carried' and not any(d['treatment']=='partial' for d in decisions):
                    if (combined.value and (not parent.value or product(combined.value,parent.value)<0 or combined.value.copy_abs()>parent.value.copy_abs())):
                        self.fail('effect_overlap_amount_pending','期间父控制与实际子贡献方向或金额不符：'+aid+'/'+mid)
                remainder=addition(parent.value,combined.value.copy_negate())
                bundle[key]=addition(bundle.get(key,0),remainder)
            overlaps.append(combined);evidence.setdefault(key,[]).append('period:'+aid+'#'+mid)
            bundle_updates[aid+'#'+mid]=bundle
            self.proofs_by_binding[bid].append({'application_id':aid,'matter_id':mid,
                'parent_reference':parent.reference,'projections':[p.reference for p in pieces]})
        return overlaps,handled,evidence,bundle_updates



class SupportGraph:
    """Verify whole-carrier evidence from saved direct edges, without compiling.

    Neither a leaf's occurrence nor a matching total proves whole scope. A period
    aggregate carries a bundle of independent keys; zero-net bundles survive.
    """
    def __init__(self,cells,mapping,normal,own):
        self.cells,self.mapping,self.normal,self.own=cells,mapping,normal,own
        self.memo={};self.active=set()
        self.targets={t['mapping']['binding_id']:tid for tid,t in normal['targets'].items()}
        self.finals={'composition|'+config.digest([cid,'normalized'])+'|derived':(cid,f)
                     for cid,f in mapping.get('statement_compositions',{}).items()}
        self.native={c.reference:tid for tid,c in own.items()}

    def selected_bundle(self,included,ref):
        formal,period=self.support(ref)
        if 'application_id' in included:
            token=included['application_id']+'#'+included['matter_id']
            if token not in period:raise ValueError('期间包含缺完整已承接事项证明')
            return period[token]
        tid=included['target_id'];ids=included['judgment_ids']
        ds=member_decisions(self.own[tid],ids)
        if any(d['treatment'] not in ('applied','partial') or d['applied_delta'] is None for d in ds):
            raise ValueError('未知或保留判断不能提供已知零贡献')
        groups={}
        for d in ds:
            if not d['effect_key']:raise ValueError('包含的季度事项没有实际身份')
            groups.setdefault(d['effect_key'],set()).add(d['id'])
        if any(not js <= formal.get(k,{}).get(tid,set()) for k,js in groups.items()):
            raise ValueError('包含的判断仅是后代叶子，未支持完整实际贡献')
        return {k:self.cells[ref].effect_amounts.get(k,Decimal(0)) for k in groups}

    def projection(self,trace):
        from .numeric_composition import EXPENSES
        app=self.normal['period_applications'][trace['application_id']]
        matter=next(m for m in app['matters'] if m['id']==trace['matter_id'])
        included=trace['included'];bid=trace['carrier_binding']
        parent=self.normal['targets'][app['target']]['mapping']['binding_id']
        fact=next((f for f in self.mapping.get('statement_compositions',{}).values() if f['parent']==parent),None)
        if included not in matter.get('includes',[]) or fact is None or bid not in fact['children']:
            raise ValueError('期间包含引用不属于本层真实直接组成')
        ref=trace['operands'][0]['reference']
        cid=next((cid for cid,f in self.mapping.get('statement_compositions',{}).items() if f['parent']==bid),None)
        tid=self.targets[bid]
        possible={'composition|'+config.digest([bid,'own','expense_direction'])+'|derived'}
        if cid:possible={'composition|'+config.digest([cid,'normalized'])+'|derived'}
        else:
            if tid in self.own:possible.add(self.own[tid].reference)
            possible.add('composition|'+config.digest(['period',bid,'own_control'])+'|derived')
        definition=self.mapping['metrics'][self.mapping['bindings'][bid]['metric']]['definition_id']
        if ref not in possible or Decimal(trace['composition_weight'])!=(-1 if definition in EXPENSES else 1):
            raise ValueError('期间包含载体或方向不属于实际子项')
        actual=self.selected_bundle(included,ref)
        if actual!={k:Decimal(v) for k,v in trace['bundle'].items()}:
            raise ValueError('期间包含范围不是实际完整事项集合')
        if trace['operation']=='period_carried' and matter['treatment']!='already_carried':
            raise ValueError('只有独立承接角色可生成季度承接控制')
        return actual

    def control_bundle(self,proof):
        aid,mid=proof['application_id'],proof['matter_id']
        app=self.normal['period_applications'][aid];matter=next(m for m in app['matters'] if m['id']==mid)
        parent=self.cells[proof['parent_reference']];t=parent.calculation
        expected_op='period_carried_total' if matter['treatment']=='already_carried' else 'period_contribution'
        if (t.get('operation'),t.get('application_id'),t.get('matter_id'))!=(expected_op,aid,mid):
            raise ValueError('父层期间控制不是本事项实际贡献')
        parts=[self.cells[r] for r in proof['projections']]
        if [p.calculation.get('included') for p in parts]!=matter['includes']:
            raise ValueError('父层控制漏列或重复包含项')
        bundle={};seen=set()
        for part in parts:
            trace=part.calculation
            if (trace.get('operation'),trace.get('application_id'),trace.get('matter_id'))!=('period_overlap',aid,mid):
                raise ValueError('父层控制引用其他事项投影')
            actual=self.projection(trace);w=Decimal(trace['composition_weight'])
            entries={(trace['operands'][0]['reference'],k) for k in actual}
            if seen & entries:raise ValueError('父合列包含范围重叠')
            seen |= entries
            for k,v in actual.items():bundle[k]=addition(bundle.get(k,0),product(v,w))
        included=signed_sum(bundle.values())
        if matter.get('includes_mode')=='aggregate' and matter['includes_coverage']=='complete' and included!=parent.value:
            raise ValueError('完整父合列与实际独立组成不符')
        key=matter['effect_key'];bundle[key]=addition(bundle.get(key,0),addition(parent.value,included.copy_negate()))
        return aid+'#'+mid,bundle

    def support(self,ref):
        if ref in self.memo:return self.memo[ref]
        if ref in self.active:raise ValueError('期间承接证明成环')
        self.active.add(ref)
        try:
            cell=self.cells[ref];trace=cell.calculation or {};formal={};period={}
            if ref in self.native:
                tid=self.native[ref]
                for r in self.own[tid].normalization_reads:
                    for d in r['decisions']:
                        if d['effect_key'] and d['treatment']!='omitted':
                            formal.setdefault(d['effect_key'],{}).setdefault(tid,set()).add(d['id'])
            elif trace.get('operation') in ('sum','scale'):
                operands=trace['operands'];weights=trace.get('weights',[trace.get('factor','1')])
                incoming=[(self.support(x['reference']),self.cells[x['reference']],Decimal(w)) for x,w in zip(operands,weights)]
                keys={k for (f,p),c,w in incoming for k in f}
                for key in keys:
                    matches=[(f,c,w) for (f,p),c,w in incoming if key in f]
                    if len(matches)==1:
                        f,c,w=matches[0]
                        if product(c.effect_amounts.get(key,Decimal(0)),w)==cell.effect_amounts.get(key,Decimal(0)):
                            formal[key]=deepcopy(f[key])
                for (f,p),c,w in incoming:
                    for token,bundle in p.items():
                        scaled={k:product(v,w) for k,v in bundle.items()}
                        if all(cell.effect_amounts.get(k,Decimal(0))==v for k,v in scaled.items()):period[token]=scaled
            elif trace.get('operation') in ('period_contribution','period_carried_total'):
                app=self.normal['period_applications'][trace['application_id']]
                matter=next(m for m in app['matters'] if m['id']==trace['matter_id'])
                period[trace['application_id']+'#'+matter['id']]={matter['effect_key']:cell.value}
            if ref in self.finals:
                cid,fact=self.finals[ref];tid=self.targets.get(fact['parent'])
                native=self.own.get(tid)
                if native:
                    from .numeric_composition import EXPENSES
                    definition=self.mapping['metrics'][self.mapping['bindings'][fact['parent']]['metric']]['definition_id']
                    factor=-1 if definition in EXPENSES and self.mapping['value_conventions'][fact['parent']]['convention']=='profit_contribution' else 1
                    for k,targets in self.support(native.reference)[0].items():
                        if product(native.effect_amounts.get(k,Decimal(0)),factor)==cell.effect_amounts.get(k,Decimal(0)):
                            for t,js in targets.items():formal.setdefault(k,{}).setdefault(t,set()).update(js)
                expected={(aid,m['id']) for aid,a in self.normal.get('period_applications',{}).items()
                          if a['target']==tid and a['state']=='ready' for m in a['matters'] if m.get('includes') and m['treatment']!='retain'}
                proofs=trace.get('period_controls',[])
                if {(p['application_id'],p['matter_id']) for p in proofs}!=expected or len(proofs)!=len(expected):
                    raise ValueError('本层期间包含控制证明缺失或重复')
                for proof in proofs:
                    token,bundle=self.control_bundle(proof)
                    if any(cell.effect_amounts.get(k,Decimal(0))!=v for k,v in bundle.items()):
                        raise ValueError('父合列的完整事项未实际承接')
                    period[token]=bundle
            elif trace.get('period_controls'):
                raise ValueError('期间父层证明不属于已声明合计')
            self.memo[ref]=(formal,period)
            return self.memo[ref]
        finally:self.active.remove(ref)


def _equivalent(a,b):
    # Decimal ledgers are mappings; JSON sorting does not change effect meaning.
    a,b=deepcopy(a),deepcopy(b)
    for x in (a,b):
        effects=x.get('effects',[])
        if len(effects)!=len(set(effects)):return False
        x['effects']=sorted(effects)
    return a==b


def validate_local_nodes(cells,mapping,normal,own):
    """Check saved local arithmetic/support; no read, Normalize or Compiler run."""
    proofs=SupportGraph(cells,mapping,normal,own)
    validate_period_own(cells,mapping,normal,own)
    period_owns={'composition|'+config.digest(['period',t['mapping']['binding_id'],'own_control'])+'|derived' for t in normal['targets'].values()}
    for ref,cell in cells.items():
        trace=cell.calculation or {};op=trace.get('operation','')
        if not ref.startswith('composition|'):continue
        if op.startswith('period_'):
            expected=evaluate(trace,cells,mapping,normal,own,proofs)
            expected.reference=cell.reference;expected.label=cell.label
            if not _equivalent(expected.as_dict(),cell.as_dict()):raise ValueError('期间局部贡献或继承元数据不符：'+ref)
        elif op in ('sum','scale'):
            parents=[cells[x['reference']] for x in trace['operands']]
            expected=(total(parents,cell.formula,trace['weights'],deduplicate=False) if op=='sum'
                      else scale_cell(parents[0],Decimal(trace['factor']),cell.formula))
            if (expected.value,expected.effect_amounts,expected.unit,expected.currency)!=(cell.value,cell.effect_amounts,cell.unit,cell.currency):
                raise ValueError('组成局部算术/单位/事项账不符：'+ref)
            if any(n not in cell.notes for n in expected.notes):raise ValueError('组成缺少实际输入限制或回执：'+ref)
            if ref not in proofs.finals and ref not in period_owns:
                expected.reference=cell.reference;expected.label=cell.label
                if not _equivalent(expected.as_dict(),cell.as_dict()):raise ValueError('组成局部输入期间/来源/元数据不符：'+ref)
        proofs.support(ref)


def validate_period_own(cells,mapping,normal,own):
    bytarget={}
    for aid,a in normal.get('period_applications',{}).items():
        bytarget.setdefault(a['target'],[]).append((aid,a))
    for tid,apps in bytarget.items():
        bid=normal['targets'][tid]['mapping']['binding_id']
        ref='composition|'+config.digest(['period',bid,'own_control'])+'|derived'
        if ref not in cells:continue
        cell=cells[ref];trace=cell.calculation
        if any(a['state']!='ready' for aid,a in apps):raise ValueError('待核期间事实生成了目标控制')
        expected=[(aid,m['id']) for aid,a in apps for m in a['matters'] if m['treatment']!='retain']
        actual=[]
        for operand in trace['operands'][1:]:
            child=cells[operand['reference']];t=child.calculation or {}
            if t.get('operation') not in ('period_contribution','period_carried_total'):raise ValueError('期间控制引用非事项贡献')
            actual.append((t['application_id'],t['matter_id']))
        if actual!=expected or trace.get('weights')!=['1']*(len(expected)+1):raise ValueError('本期基础和期间事项组合不符')
        base=cells[trace['operands'][0]['reference']]
        if mapping['bindings'][bid]['selected_record_id'] not in base.inputs:raise ValueError('期间控制的本期Reported锚点不符')
        texts={n.get('text') for n in cell.notes}
        required=[text for aid,a in apps for text in a.get('limitations',[])]
        required += [m['attribution_gap'] for aid,a in apps for m in a['matters'] if m.get('attribution_gap')]
        if not set(required)<=texts:raise ValueError('期间控制丢失实际归属限制')

        notes=destination_notes(normal,tid)
        for aid,app in apps:
            notes.extend({'kind':'reading_limitation','text':text,'period_application':aid} for text in app.get('limitations',[]))
            for matter in app['matters']:
                for member in matter['members']:
                    notes.extend(scoped_notes(own[member['target_id']],member['judgment_ids']))
                if matter.get('attribution_gap'):
                    notes.append({'kind':'fact_gap','text':matter['attribution_gap'],'period_application':aid,'matter_id':matter['id']})
        operands=[cells[x['reference']] for x in trace['operands']]
        expected_cell=total(operands,'直接本期基础 ＋ 本期已核事项贡献',[1]*len(operands),deduplicate=False)
        expected_cell.notes=unique(expected_cell.notes+notes)
        expected_cell.period=deepcopy(base.period);expected_cell.basis=base.basis
        expected_cell.notes.append({'kind':'period_applicability','applications':[aid for aid,a in apps],'target':tid,
            'text':'仅承接已批准事项的本期贡献；端点回执为原期间，不生成本期自身Normalize判断。'})
        expected_cell.reference=cell.reference;expected_cell.label=cell.label
        if not _equivalent(expected_cell.as_dict(),cell.as_dict()):raise ValueError('本期控制的输入/公式/限制元数据不符')


def destination_notes(normal,tid):
    target=normal['targets'][tid]
    return [{'kind':'reading_limitation','text':text,'scope':target['scope'],
             'configuration_target':tid,'target_identity':config.digest(target)}
            for text in target.get('limitations',[])]
