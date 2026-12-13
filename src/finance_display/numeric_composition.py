"""Public P&L composition of already-read Cells; no reader or Normalize application."""
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal

from . import configuration as config, composition_facts
from .model import Cell, addition, product, decimal, total, scale_cell, calculation_step, unique
from .normalize_result import validate_operand_references

EXPENSES = {'cogs', 'selling_marketing_expense', 'general_administrative_expense',
            'research_development_expense', 'finance_cost', 'operating_expenses', 'sbc'}
PARENTS = {'gross_profit', 'operating_profit', 'ebt'}
ALLOWED = {
    'gross_profit': {'revenue', 'cogs'},
    'operating_profit': {'gross_profit', 'revenue', 'cogs', 'operating_expenses',
        'selling_marketing_expense', 'general_administrative_expense',
        'research_development_expense', 'interest_income', 'other_operating_gains_net'},
    'ebt': {'operating_profit', 'finance_cost', 'interest_income',
        'investment_gains_net_and_other', 'other_operating_gains_net',
        'share_of_associates_and_jv_profit'},
}


def factual_unavailability(cell):
    # Reader 'missing' may also mean invalid notes or unknown publication time;
    # those are qualification failures, not evidence that a reported amount lacks.
    return (cell.reason in {'non_numeric','reported_range','not_separately_disclosed'}
            or cell.reason == 'missing' and any(n.get('kind') == 'reading_gap'
                and n.get('cause') in {'unpublished','no_period_record','not_separately_disclosed'}
                for n in cell.notes))


class Pending(Exception):
    def __init__(self, code, detail, *, fact=False):
        self.code, self.detail, self.fact = code, detail, fact
        super().__init__(detail)


@dataclass
class Value:
    cell: Cell
    # A judgment is support for an actual carried effect, never an extra addend.
    lineage: dict = field(default_factory=dict)
    # Broader actual path membership cannot be used to authorize whole amounts.
    paths: dict = field(default_factory=dict)
    # A whole period control can span independent effect keys, including zero
    # net aggregates. It is not a fabricated formal-quarter judgment lineage.
    period_support: dict = field(default_factory=dict)


def merge_lineages(items):
    result = {}
    for item in items:
        for key, targets in item.items():
            dest = result.setdefault(key, {})
            for tid, ids in targets.items():
                dest.setdefault(tid, set()).update(ids)
    return result


class Compiler:
    """Internal kernel. The batch entry supplies qualified frozen input objects."""
    def __init__(self, reported, own_cells, own_states, composition_ids, *, component_bindings=()):
        self.base = reported
        self.pair = reported.current_pair
        self.mapping = self.pair['mapping']
        self.normal = self.pair['normalization'] or {'targets': {}, 'relationships': {}}
        # Independent components use the same own/period kernel without a
        # fabricated statement parent or unrelated parent amount requirements.
        self.component_bindings = tuple(component_bindings)
        self.facts = (composition_facts.compile_facts(self.pair, composition_ids)
                      if composition_ids else {'compositions': {}})
        self.compositions = self.facts['compositions']
        self.by_parent = {v['parent']: (k, v) for k, v in self.compositions.items()}
        self.targets = {t['mapping']['binding_id']: tid for tid, t in self.normal['targets'].items()}
        self.own_cells, self.own_states = own_cells, own_states
        self.cells, self.outputs, self.cache, self.reported = {}, {}, {}, {}
        self.reconciliations = {}
        self.functional_subtotals = {}
        from .numeric_period import PeriodEngine
        self.period_engine = PeriodEngine(self)

    def definition(self, bid):
        return self.mapping['metrics'][self.mapping['bindings'][bid]['metric']]['definition_id']

    def put(self, cell, identity=None, label=None):
        cell = deepcopy(cell)
        if identity is not None:
            cell.reference = 'composition|' + config.digest(identity) + '|derived'
        if label is not None:
            cell.label = label
        if not cell.reference:
            raise ValueError('数值组成节点必须命名')
        old = self.cells.get(cell.reference)
        if old is not None and old.as_dict() != cell.as_dict():
            raise ValueError('命名节点存在竞争值或元数据：' + cell.reference)
        self.cells[cell.reference] = cell
        return cell

    def sum(self, cells, weights, identity, label):
        # All repeated effect contributions are reconciled explicitly below.
        return self.put(total(cells, label, weights, deduplicate=False), identity, label)

    def direction(self, cell, bid, version):
        convention = self.mapping.get('value_conventions', {}).get(bid)
        if convention is None:
            raise Pending('orientation_unconfirmed', '原表金额方向尚未核定：' + bid)
        expense = self.definition(bid) in EXPENSES
        if convention['convention'] == 'expense_positive' and not expense:
            raise Pending('public_role_pending', '非费用定义不能按费用正方向消费：' + bid)
        if expense and convention['convention'] == 'profit_contribution':
            cell = self.put(scale_cell(cell, Decimal(-1), '费用正／收益负方向'),
                            [bid, version, 'expense_direction'], '费用正方向：' + self.mapping['metrics'][self.mapping['bindings'][bid]['metric']]['label'])
        return cell

    def raw(self, bid):
        if bid in self.reported:
            return self.reported[bid]
        link = self.base.value['bindings'].get(bid)
        if link is None:
            raise Pending('input_not_requested', '本次Reported池未请求：' + bid)
        if link['read_status'] != 'returned':
            raise Pending('input_unselected', '本绑定尚无选中返回：' + bid)
        cell = self.put(self.base.cell(bid))
        if cell.value is None:
            raise Pending(cell.reason or 'reported_unavailable', cell.detail or cell.reason or bid,
                          fact=factual_unavailability(cell))
        if cell.unit != 'money' or cell.currency is None:
            raise Pending('money_qualification', '须已核货币金额及币种：' + bid)
        cell = self.direction(cell, bid, 'reported')
        self.reported[bid] = cell
        return cell

    def own(self, bid):
        native, gap = None, None
        try:
            native = self.native_own(bid)
        except Pending as exc:
            if exc.code != 'own_coverage_gap':raise
            gap = exc
        result = self.period_engine.own(bid,native)
        if result is None:raise gap
        return result

    def native_own(self, bid):
        tid = self.targets.get(bid)
        if tid is None:
            raise Pending('configuration_pending', '缺自身适用性配置：' + bid)
        target = self.normal['targets'][tid]
        if target['state'] == 'coverage_gap':
            if target['judgments']:
                raise Pending('own_controls_pending', '自身覆盖缺口仍有须核定的本层判断：' + tid)
            raise Pending('own_coverage_gap', '本Raw自身正式判断覆盖缺口：' + tid, fact=True)
        if target['state'] != 'ready':
            raise Pending('configuration_pending', '本层适用性尚未核定：' + tid)
        if target['coverage'] == 'no_target_judgments' and not target['judgments'] and not target.get('limitations'):
            return Value(self.raw(bid))
        cell = self.own_cells.get(tid)
        if cell is None:
            state = self.own_states.get(tid, 'application_not_requested')
            raise Pending(state, '自身公共应用未返回可复用Cell：' + tid,
                          fact=False)
        original = self.put(cell)
        if original.value is None:
            raise Pending(original.reason or 'own_unavailable', original.detail or original.reason or tid,
                          fact=factual_unavailability(original))
        self.raw(bid)  # Closes the own return's direct Reported reference.
        lineage = {}
        for receipt in original.normalization_reads:
            for d in receipt['decisions']:
                if d['effect_key'] and d['treatment'] != 'omitted':
                    lineage.setdefault(d['effect_key'], {}).setdefault(tid, set()).add(d['id'])
        directed = self.direction(original, bid, 'own')
        return Value(directed, lineage, {key:set(support) for key,support in lineage.items()
                                        if directed.effect_amounts.get(key)})

    def weight(self, bid):
        return -1 if self.definition(bid) in EXPENSES else 1

    def projection(self, cell, key):
        """Select an already-calculated effect ledger; not another application."""
        value = cell.effect_amounts.get(key, Decimal(0))
        result = Cell(value=value, unit=cell.unit, currency=cell.currency,
                      basis=cell.basis, period=deepcopy(cell.period), inputs=deepcopy(cell.inputs),
                      sources=deepcopy(cell.sources), notes=deepcopy(cell.notes),
                      effects=[key] if value else [], effect_amounts={key: value} if value else {},
                      formula='引用已算结果中本事项的已应用贡献')
        calculation_step(result, 'effect_component', [cell], effect_key=key)
        return self.put(result, ['effect_component', cell.reference, key], '已应用事项贡献：' + key)

    def decisions(self, bid):
        tid = self.targets.get(bid)
        cell = self.own_cells.get(tid)
        if cell is None:
            return {}
        return {d['id']: d for r in cell.normalization_reads for d in r['decisions']}

    def supported_carriers(self, application, key, children):
        return supported_carriers(application,key,children)

    def authority(self,bid,key,children,own,weights):
        return effect_authority(self.normal,self.decisions(bid),self.targets.get(bid),key,children,own,weights)

    def unresolved_relations(self,bid,children,evidence):
        return check_unresolved_relations(self.normal,self.targets.get(bid),children,evidence,
            {key:paths for (parent,key),paths in self.period_engine.qualified_paths.items() if parent==bid})

    def build(self, bid):
        if bid in self.cache:
            saved = self.cache[bid]
            if isinstance(saved, Pending):
                raise saved
            return saved
        try:
            result = self.compose(bid) if bid in self.by_parent else self.own(bid)
            self.cache[bid] = result
            return result
        except Pending as exc:
            self.cache[bid] = exc
            raise

    def compose(self, bid):
        cid, fact = self.by_parent[bid]
        definition = self.definition(bid)
        if definition not in PARENTS:
            raise Pending('public_formula_not_supported', '本入口尚不处理此合计定义：' + definition)
        child_defs = {self.definition(b) for b in fact['children']}
        if not child_defs <= ALLOWED[definition] or not fact['disjoint']:
            raise Pending('component_scope_pending', '组成定义未接续或实际范围不是互斥组成：' + cid)
        if (('gross_profit' in child_defs and child_defs & {'revenue','cogs'})
                or ('operating_expenses' in child_defs and child_defs & (EXPENSES - {'operating_expenses','cogs','finance_cost'}))):
            raise Pending('overlapping_components', '合计与其组成不能相加：' + cid)
        base = self.raw(bid)
        own, own_gap = None, None
        try:
            own = self.own(bid)
        except Pending as exc:
            if exc.code != 'own_coverage_gap':
                raise
            own_gap = exc
        children, raw_children, weights, child_ids, omitted = [], [], [], [], []
        for child_bid in fact['children']:
            try:
                raw = self.raw(child_bid)
                child = self.build(child_bid)
                children.append(child); raw_children.append(raw); weights.append(self.weight(child_bid)); child_ids.append(child_bid)
            except Pending as exc:
                if not exc.fact or own is None:
                    raise Pending(exc.code, cid + ' → ' + exc.detail, fact=exc.fact)
                omitted.append({'binding_id':child_bid, 'code':exc.code, 'detail':exc.detail})
        full = fact['coverage'] == 'complete' and not omitted
        if not full and own is None:
            raise Pending('reliable_subtotal_unavailable', '部分组成缺可用可靠自身合计：' + cid)
        check = {'method':'complete_composition' if full else 'reliable_subtotal',
                 'omitted_fact_inputs':omitted, 'reported_check':'not_testable'}
        self.reconciliations[cid] = check
        if full:
            raw_sum = self.sum(raw_children, weights, [cid,'reported_check'], 'Reported组成勾稽')
            check.update(reported_check='passed' if raw_sum.value == base.value else 'failed',
                         reported_reference=base.reference, components_reference=raw_sum.reference)
            if raw_sum.value != base.value:
                raise Pending('reported_reconciliation_pending', '原表组成与合计不一致，禁止差额补项：' + cid)
        keys = {k for c in children for k,v in c.cell.effect_amounts.items() if v}
        own_keys = set(own.cell.effect_amounts) if own else set()
        parent_keys = {d['effect_key'] for d in self.decisions(bid).values() if d['effect_key']}
        controlled = {r.get('effect_key') for r in self.normal['relationships'].values()
                      if r.get('application',{}).get('parent_target') == self.targets.get(bid)}
        period_overlaps, handled, period_evidence, period_updates = self.period_engine.overlaps(bid,children,weights,own,child_ids)
        evidence = {}
        for key in sorted(keys):
            if any((i,key) in handled for i in range(len(children))):
                if not {i for i,c in enumerate(children) if key in c.cell.effect_amounts} <= {i for i,k in handled if k==key}:
                    raise Pending('period_overlap_scope_pending','同key仍有未授权的独立子贡献：'+key)
                continue
            hits = sum(key in c.cell.effect_amounts for c in children)
            if key in own_keys | parent_keys | controlled or hits > 1:
                evidence[key] = self.authority(bid,key,children,own,weights)
        self.unresolved_relations(bid, children, evidence)
        overlaps = list(period_overlaps)
        for key in evidence:
            parts = [(self.projection(c.cell,key),w) for c,w in zip(children,weights)
                     if key in c.cell.effect_amounts]
            overlaps.append(self.sum([p for p,w in parts],[w for p,w in parts],
                                     [cid,'overlap',key], '下层已承接影响：'+key))
        if full:
            operands, actual_weights = [c.cell for c in children], list(weights)
            functional = {'selling_marketing_expense','general_administrative_expense',
                          'research_development_expense','operating_expenses'}
            group = ([i for i,b in enumerate(child_ids) if self.definition(b) in functional]
                     if definition == 'operating_profit' else
                     [i for i,b in enumerate(child_ids) if self.definition(b) != 'operating_profit']
                     if definition == 'ebt' else [])
            if group:
                label = 'Normalized营业费用' if definition == 'operating_profit' else 'Normalized实际运营外组成净额'
                subtotal = self.sum([children[i].cell for i in group],
                                    [1 for i in group] if definition == 'operating_profit' else [weights[i] for i in group],
                                    [cid,'functional_expenses' if definition == 'operating_profit' else 'nonoperating_net'],label)
                if definition == 'operating_profit':
                    self.functional_subtotals[cid] = subtotal.reference
                operands = [c.cell for i,c in enumerate(children) if i not in group]+[subtotal]
                actual_weights = [w for i,w in enumerate(weights) if i not in group]+[-1 if definition == 'operating_profit' else 1]
            # Formal own result minus its own Reported value is an already-read
            # adjustment bridge, not another Normalize application.
            if own:
                delta = self.sum([own.cell,base],[1,-1],[cid,'own_delta'],'本层自身已应用净影响')
                local = self.sum([delta,*overlaps],[1,*([-1]*len(overlaps))],
                                 [cid,'local_remainder'],'本层尚未承接净影响')
                operands.append(local); actual_weights.append(1)
        else:
            operands, actual_weights = [own.cell], [1]
            for i,(child,raw,w) in enumerate(zip(children,raw_children,weights)):
                delta = self.sum([child.cell,raw],[1,-1],[cid,'child_delta',i], '已核子项净变化')
                operands.append(delta); actual_weights.append(w)
            operands.extend(overlaps); actual_weights.extend([-1]*len(overlaps))
        result = total(operands,'Normalized损益组成',actual_weights,deduplicate=False)
        returned = self.put(result,[cid,'returned_total'],'公共合计实际返回（待核）')
        check['returned_total_reference'] = returned.reference
        # Independent exact bridge. No manual result correction after comparison.
        expected = own.cell.value if own else base.value
        ledger = deepcopy(own.cell.effect_amounts) if own else {}
        for child,raw,w in zip(children,raw_children,weights):
            expected = addition(expected,product(addition(child.cell.value,raw.value.copy_negate()),w))
            for key,amount in child.cell.effect_amounts.items():
                ledger[key] = addition(ledger.get(key,0),product(amount,w))
        for overlap in overlaps:
            expected = addition(expected,overlap.value.copy_negate())
            for key,amount in overlap.effect_amounts.items():
                ledger[key] = addition(ledger.get(key,0),amount.copy_negate())
        ledger = {k:v for k,v in ledger.items() if v}
        if result.value != expected or result.effect_amounts != ledger:
            raise ValueError('完整组成与独立金额/事项桥不一致：' + cid)
        result.period, result.basis = deepcopy(base.period), base.basis
        # The original subtotal is audit evidence even when its own Normalize
        # coverage is absent; it remains outside the complete numeric formula.
        for name in ('inputs','sources','notes'):
            setattr(result,name,unique(getattr(result,name)+deepcopy(getattr(base,name))))
        if own_gap:
            tid = self.targets[bid]
            target = self.normal['targets'][tid]
            result.notes += [{'kind':'reading_limitation','text':text,'scope':target['scope'],
                              'configuration_target':tid,'target_identity':config.digest(target)}
                             for text in target.get('limitations',[])]
        # IDs are opaque. Combine these only for display, after checking each kind of proof.
        for key, proofs in period_evidence.items():
            evidence.setdefault(key, []).extend(proofs)
        result.notes.append({'kind':'composition_reconciliation','composition_id':cid,
            'method':check['method'],'reported_check':check['reported_check'],
            'relationship_evidence':evidence,'independent_bridge':str(expected),
            'own_coverage_gap':own_gap.detail if own_gap else None})
        result.notes += [{'kind':'reading_limitation','text':x['detail'],
                         'scope':'可靠合计保留原未知影响','binding_id':x['binding_id']} for x in omitted]
        controls=self.period_engine.proofs_by_binding.get(bid,[])
        if controls:result.calculation['period_controls']=deepcopy(controls)
        result = self.put(result, [cid,'normalized'], 'Normalized '+self.mapping['metrics'][self.mapping['bindings'][bid]['metric']]['label'])
        # Only a target supporting the whole carried contribution can qualify an
        # ancestor overlap. A leaf's 10 does not authorize removing an aggregate
        # 15 after an intervening local remainder or partial-control change.
        lineage = {}
        lineage_keys=set(result.effect_amounts)|{k for c in children for k in c.lineage}|(set(own.lineage) if own else set())
        for key in lineage_keys:
            amount=result.effect_amounts.get(key,Decimal(0))
            supports = []
            if own and key in own.lineage and own.cell.effect_amounts.get(key,Decimal(0)) == amount:
                supports.append({key: own.lineage.get(key,{})})
            carriers = [(child,w) for child,w in zip(children,weights) if key in child.lineage]
            if len(carriers) == 1:
                child,w = carriers[0]
                if product(child.cell.effect_amounts.get(key,Decimal(0)),w) == amount:
                    supports.append({key: child.lineage.get(key,{})})
            lineage.update(merge_lineages(supports))
        paths = {key:set().union(*(c.paths.get(key,set()) for c in children),
                                own.paths.get(key,set()) if own else set())
                 for key in result.effect_amounts}
        period_support={}
        for value,w in [(c,w) for c,w in zip(children,weights)]+([(own,1)] if own else []):
            for token,bundle in value.period_support.items():
                transformed={k:product(v,w) for k,v in bundle.items()}
                if all(result.effect_amounts.get(k,Decimal(0))==v for k,v in transformed.items()):
                    period_support[token]=transformed
        period_support.update(period_updates)
        return Value(result,lineage,paths,period_support)

    def run(self):
        for cid,fact in self.compositions.items():
            try:
                result = self.build(fact['parent'])
                self.outputs[cid] = {'state':'calculated_not_financially_certified',
                                     'reference':result.cell.reference,'issues':[]}
            except Pending as exc:
                self.outputs[cid] = {'state':'composition_pending','reference':None,
                                     'issues':[{'code':exc.code,'detail':exc.detail,'fact_unavailable':exc.fact}]}
        validate_operand_references({'calculations':{k:v.as_dict() for k,v in self.cells.items()}})
        return self

def supported_carriers(application, key, children):
    """Actual full-effect receipt support, not mere descendant membership."""
    return {i for i, child in enumerate(children)
            if key in child.cell.effect_amounts and any(
                set(c['judgment_ids']) <= child.lineage.get(key, {}).get(c['target_id'], set())
                for c in application['children'])}


def effect_authority(normal,parent_decisions,tid,key,children,own,weights):
    relations = []
    for rid, rel in normal['relationships'].items():
        app = rel.get('application')
        if (rel['state'] == 'ready' and app and app['parent_target'] == tid
                and rel.get('effect_key') == key):
            relations.append((rid, rel))
    supported, controls, evidence = set(), set(), []
    for rid, rel in relations:
        app = rel['application']
        decisions = [parent_decisions.get(j) for j in app['parent_judgment_ids']]
        if any(d is None or d['treatment'] == 'omitted' for d in decisions):
            continue
        if rel['kind'] == 'already_excluded' and any(d['treatment'] != 'retained' for d in decisions):
            continue
        matched = supported_carriers(app, key, children)
        if matched:
            supported.update(matched)
            controls.update(d['treatment'] for d in decisions)
            evidence.append(rid)
    needed = {i for i, c in enumerate(children) if key in c.cell.effect_amounts}
    if supported != needed or not evidence:
        raise Pending('effect_relationship_pending', '本层/子层同事项缺实际回执支持的有方向承接：' + key)
    amount = own.cell.effect_amounts.get(key, Decimal(0)) if own else Decimal(0)
    if not controls & {'retained', 'unavailable', 'partial'}:
        parts = [product(c.cell.effect_amounts[key], w) for c,w in zip(children,weights)
                 if key in c.cell.effect_amounts]
        incoming = Decimal(0)
        for part in parts:
            incoming = addition(incoming, part)
        if (not amount or any(product(part, amount) < 0 for part in parts)
                or incoming.copy_abs() > amount.copy_abs()):
            raise Pending('effect_overlap_amount_pending', '包含金额方向或覆盖范围未勾稽：' + key)
    return evidence


def check_unresolved_relations(normal,tid,children,evidence,qualified_paths):
    actual_targets = {t for c in children for key,targets in c.paths.items()
                      if c.cell.effect_amounts.get(key) for t in targets}
    for rid, r in normal['relationships'].items():
        required_targets = (set(r['targets']) - {tid}) & actual_targets
        if tid not in r['targets'] or not required_targets:
            continue
        if r['kind'] not in ('same_effect', 'includes', 'already_excluded', 'retained'):
            continue
        if r['state'] == 'ready' and r.get('application'):
            continue
        qualified_targets = set()
        if r['state'] == 'ready':
            # Only a redundant ready identity can be covered. The directed
            # applications already passed receipt and amount controls above.
            # Expand provenance only from their actual whole-effect carriers;
            # a smaller leaf alone cannot authorize an intervening aggregate.
            key = r.get('effect_key')
            qualified_targets.update(qualified_paths.get(key, set()))
            for qualified_id in evidence.get(key, []):
                app = normal['relationships'][qualified_id]['application']
                for i in supported_carriers(app, key, children):
                    qualified_targets.update(children[i].paths.get(key, set()))
        if not required_targets <= qualified_targets:
            raise Pending('effect_relationship_pending', '具体父子关系尚无已核有方向接续：' + rid)
