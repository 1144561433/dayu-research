"""Typed original-statement facts; no amounts, formulas or Normalize application."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from . import configuration as config

FUNCTIONAL_EXPENSES = {'operating_expenses', 'selling_marketing_expense',
                       'general_administrative_expense', 'research_development_expense'}


def _flow(mapping, bid):
    if bid not in mapping['bindings']:
        raise ValueError('组成事实引用未知绑定：'+bid)
    binding = mapping['bindings'][bid]
    metric = mapping['metrics'][binding['metric']]
    if metric['kind'] != 'flow' or metric['unit'] != 'money' or 'instant' in binding['period']:
        raise ValueError('本接口仅表达同期间货币流量组成：'+bid)
    return binding, metric


def _same_period_currency(mapping, bids):
    pairs = [_flow(mapping, bid) for bid in bids]
    periods = [config._period_identity(b['period']) for b, _ in pairs]
    currencies = {m['currency'] for _, m in pairs if m['currency'] is not None}
    if any(p != periods[0] for p in periods) or len(currencies) > 1:
        raise ValueError('原表组成须同实际期间和币种，不做期间恢复或换汇')
    return pairs


def _evidence(mapping, ids):
    if any(bid not in mapping['bindings'] for bid in ids):
        raise ValueError('组成事实证据引用未闭合')


def validate_mapping_facts(mapping):
    for bid, item in mapping.get('value_conventions', {}).items():
        binding, _ = _flow(mapping, bid)
        if binding['selected_record_id'] is None:
            raise ValueError('原始方向须关联已选实际记录：'+bid)
        _evidence(mapping, item['evidence_bindings'])
    parents, graph = set(), {}
    for cid, item in mapping.get('statement_compositions', {}).items():
        bids = [item['parent'], *item['children']]
        if len(bids) != len(set(bids)) or item['parent'] in parents:
            raise ValueError('组成存在重复成员或竞争父项集合：'+cid)
        parents.add(item['parent'])
        pairs = _same_period_currency(mapping, bids)
        # Different variants of the same economic metric are alternatives, not addends.
        metrics = [b['metric'] for b, _ in pairs]
        records = [b['selected_record_id'] for b, _ in pairs if b['selected_record_id']]
        if len(set(metrics)) != len(metrics) or len(set(records)) != len(records):
            raise ValueError('同一经济对象/Raw不能重复充当组成：'+cid)
        _evidence(mapping, item['evidence_bindings'])
        expense_scope = item.get('functional_expenses')
        if expense_scope is not None:
            if pairs[0][1]['definition_id'] != 'operating_profit':
                raise ValueError('功能营业费用范围须附于实际OP原表组成：'+cid)
            members = {bid for bid, (_, metric) in zip(item['children'], pairs[1:])
                       if metric['definition_id'] in FUNCTIONAL_EXPENSES}
            if set(expense_scope['children']) != members:
                raise ValueError('功能费用范围须恰含已声明的全部直接功能费用行：'+cid)
            _evidence(mapping, expense_scope['evidence_bindings'])
        graph[item['parent']] = item['children']
    done = set()
    def visit(bid, active):
        if bid in active:
            raise ValueError('原表包含关系成环')
        if bid in done:
            return
        for child in graph.get(bid, []):
            visit(child, active | {bid})
        done.add(bid)
    for parent in graph:
        visit(parent, set())


def validate_containment(normal, mapping):
    graph = {v['parent']:v['children'] for v in mapping.get('statement_compositions',{}).values()}
    descendants = {}
    def contained(parent):
        if parent not in descendants:
            found, pending = set(), list(graph.get(parent,[]))
            while pending:
                child = pending.pop()
                if child not in found:
                    found.add(child); pending.extend(graph.get(child,[]))
            descendants[parent] = found
        return descendants[parent]
    for rid, relation in normal['relationships'].items():
        app = relation.get('application')
        if app is None or relation['state'] != 'ready':
            continue
        parent_binding = normal['targets'][app['parent_target']]['mapping']['binding_id']
        child_bindings = {normal['targets'][c['target_id']]['mapping']['binding_id'] for c in app['children']}
        if not child_bindings <= contained(parent_binding):
            raise ValueError('就绪承接须沿已声明原表包含链，不能反向/跨变体或删除所依赖组成：'+rid)


def validate_applications(normal, mapping):
    for rid, relation in normal['relationships'].items():
        application = relation.get('application')
        if application is None:
            continue  # Unordered identity facts are never a propagation instruction.
        if relation['kind'] not in ('same_effect', 'includes', 'already_excluded', 'retained') or not relation.get('effect_key'):
            raise ValueError('有方向事项关系须有明确经济事项身份和适用类别：'+rid)
        parent = application['parent_target']
        children = [c['target_id'] for c in application['children']]
        if len(set([parent, *children])) != 1 + len(children) or set([parent, *children]) != set(relation['targets']):
            raise ValueError('有方向父子须精确对应原关系目标：'+rid)
        choices = [(parent, application['parent_judgment_ids'])] + [
            (c['target_id'], c['judgment_ids']) for c in application['children']]
        _same_period_currency(mapping, [normal['targets'][t]['mapping']['binding_id'] for t, _ in choices])
        for tid, ids in choices:
            judgments = {j['id']:j for j in normal['targets'][tid]['judgments']}
            if any(j not in judgments for j in ids):
                raise ValueError('事项关系引用其他目标判断：'+rid)
            for jid in ids:
                j = judgments[jid]
                if j['use'] == 'omitted' or relation['state'] == 'ready' and j['use'] != 'selected':
                    raise ValueError('事项关系不能用排除/未核判断作为已选承接：'+rid)
                if tid == parent and relation['kind'] == 'retained':
                    continue  # Formal adjust=false is checked by PublishedReferences.
                if j.get('effect_key') != relation['effect_key']:
                    raise ValueError('事项关系与自身判断的经济影响身份不符：'+rid)

    validate_containment(normal, mapping)


def validate_retained_judgments(normal, judgments):
    for rid, relation in normal['relationships'].items():
        app = relation.get('application')
        if app and relation['kind'] == 'retained':
            if any(judgments[jid]['adjust'] for jid in app['parent_judgment_ids']):
                raise ValueError('本层保留须引用正式adjust=false判断，不能虚构零影响：'+rid)


def compile_facts(pair, composition_ids):
    """Select exact fact sets; structural completeness is not financial approval."""
    mapping, normal = pair['mapping'], pair['normalization']
    config.validate_mapping(mapping)
    if normal is not None:
        config.validate_normalization(normal, mapping)
    compositions = mapping.get('statement_compositions', {})
    if (not isinstance(composition_ids, list) or not composition_ids
            or any(not isinstance(i, str) for i in composition_ids)
            or len(set(composition_ids)) != len(composition_ids)
            or any(i not in compositions for i in composition_ids)):
        raise ValueError('须明确非空、唯一且存在的组成事实ID')
    by_parent = {v['parent']: k for k,v in compositions.items()}
    selected = {}
    def include(cid):
        if cid in selected:
            return
        item = compositions[cid]
        selected[cid] = deepcopy(item)
        for bid in item['children']:
            if bid in by_parent:
                include(by_parent[bid])
    for cid in composition_ids:
        include(cid)
    bindings = {bid for c in selected.values() for bid in [c['parent'],*c['children']]}
    conventions = {bid:deepcopy(mapping.get('value_conventions',{}).get(bid)) for bid in sorted(bindings)}
    targets = {} if normal is None else {tid:deepcopy(t) for tid,t in normal['targets'].items()
                                       if t['mapping']['binding_id'] in bindings}
    relations = {} if normal is None else {rid:deepcopy(r) for rid,r in normal['relationships'].items()
                                         if set(r['targets']) & set(targets)}
    states = {}
    for cid, item in selected.items():
        issues = []
        if item['coverage'] != 'complete': issues.append('partial_composition')
        if not item['disjoint']: issues.append('overlapping_components')
        for bid in [item['parent'], *item['children']]:
            b,m = _flow(mapping,bid)
            if b['state'] != 'bound_numeric': issues.append('non_numeric_or_unselected:'+bid)
            if m['currency'] is None: issues.append('unknown_currency:'+bid)
            if conventions[bid] is None: issues.append('orientation_unconfirmed:'+bid)
        states[cid] = {'state':'unresolved' if issues else 'fact_set_complete', 'issues':issues}
    # Related targets outside the selected statement remain explicit external references.
    return {'kind':'finance_display_composition_facts', 'company':mapping['company'],
            'configuration_identities':deepcopy(pair['identities']), 'requested_ids':composition_ids[:],
            'compositions':selected, 'states':states, 'value_conventions':conventions,
            'binding_identities':{bid:config.binding_identity(mapping,bid) for bid in sorted(bindings)},
            'normalization_targets':targets, 'relationships':relations,
            'external_target_ids':sorted({t for r in relations.values() for t in r['targets']} - targets.keys()),
            'financial_review':'not_certified', 'calculation':'not_executed'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config-dir', required=True, type=Path)
    parser.add_argument('--data-root', required=True, type=Path)
    parser.add_argument('--company', required=True)
    parser.add_argument('--composition-id', action='append', required=True)
    args = parser.parse_args()
    try:
        pair = config.read_pair(args.config_dir,args.company,data_root=args.data_root)
        print(json.dumps(compile_facts(pair,args.composition_id),ensure_ascii=False,indent=2))
    except (ValueError,TypeError,KeyError,OSError) as exc:
        parser.exit(1,'组成事实未交付：'+str(exc)+'\n')


if __name__ == '__main__':
    main()
