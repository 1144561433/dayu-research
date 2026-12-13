"""Persistent cash object/range facts, never amounts or financial calculations."""
import argparse
from copy import deepcopy
import json

from . import configuration as config, cash_sources

PAYMENT_DEFINITIONS = {
    'company_capex': {'capital_expenditure_payments', 'ppe_purchase_payments',
                     'land_use_rights_purchase_payments', 'land_use_rights_purchase_payments_and_refunds_cash'},
    'intangible': {'intangible_asset_purchase_payments'},
    'lease': {'lease_principal_payments_cash', 'lease_liability_payments_cash', 'cash_interest_paid'},
}
ALL_PAYMENTS = set.union(*PAYMENT_DEFINITIONS.values())


def source_refs(scope):
    return [ref for source in cash_sources.positions(scope).values() for ref in cash_sources.leaves(source)]


def _source(mapping, ref):
    return cash_sources.binding(mapping, ref)


def _evidence(mapping, ids):
    if any(bid not in mapping['bindings'] for bid in ids):
        raise ValueError('现金事实证据引用未闭合')


def evidence_identity(mapping, ids):
    _evidence(mapping, ids)
    return config.digest({bid:config.binding_identity(mapping, bid) for bid in ids})


def _contained(scope):
    graph, result = {}, {}
    for relation in scope['payment_relations'].values():
        if relation['kind'] == 'includes':
            graph.setdefault(relation['left'], []).append(relation['right'])
    def visit(pid, active):
        if pid in active:
            raise ValueError('现金付款完整包含关系成环')
        if pid not in result:
            children = set()
            for child in graph.get(pid, []):
                children.add(child)
                children.update(visit(child, active | {pid}))
            result[pid] = children
        return result[pid]
    for pid in scope['payments']:
        visit(pid, set())
    return result


def _disjoint(scope, contained):
    pairs = set()
    for relation in scope['payment_relations'].values():
        if relation['kind'] != 'disjoint':
            continue
        left, right = relation['left'], relation['right']
        left_scope, right_scope = {left, *contained[left]}, {right, *contained[right]}
        if left_scope & right_scope:
            raise ValueError('互斥付款包含共同分量，事实冲突')
        pairs.update(frozenset((a,b)) for a in left_scope for b in right_scope)
    for relation in scope['payment_relations'].values():
        if (relation['kind'] in ('includes', 'overlap')
                and frozenset((relation['left'], relation['right'])) in pairs):
            raise ValueError('付款范围派生互斥与包含/部分重叠事实冲突')
    return pairs


def _validate_scope(mapping, scope):
    pairs = [cash_sources.metadata(mapping, source) for source in cash_sources.positions(scope).values()]
    cfo_period, metric, _ = pairs[0]
    if metric['definition_id'] != 'cfo':
        raise ValueError('现金经营活动原分类锚点须为CFO')
    for period, other, _ in pairs[1:]:
        if (config._period_identity(period) != config._period_identity(cfo_period)
                or other['currency'] != metric['currency'] or metric['currency'] is None):
            raise ValueError('现金来源须同实际期间和已知币种，不以累计替代单季')
    if metric['currency'] is None:
        raise ValueError('现金来源币种尚未核定')
    _evidence(mapping, scope['evidence_bindings'])
    for key, source in cash_sources.positions(scope).items():
        if 'binding_id' in source: continue
        if key == 'cfo': direction = 'cash_contribution'
        elif key.startswith('payment:'): direction = scope['payments'][key.split(':',1)[1]]['direction']
        elif key.startswith('overlap:'): direction = scope['payment_relations'][key.split(':',1)[1]]['portion']['direction']
        else: direction = scope['lease_cfo'][key.split(':',1)[1]]['portion']['direction']
        if direction != 'unassessed' and source['direction'] != direction:
            raise ValueError('现金期间各叶须统一声明方向，不能先混符号相加再转换')
    payments = scope['payments']
    bids = [r['binding_id'] for source in [scope['cfo'], *[p['source'] for p in payments.values()]] for r in cash_sources.leaves(source)]
    selected = [mapping['bindings'][bid]['selected_record_id'] for bid in bids
                if mapping['bindings'][bid]['selected_record_id'] is not None]
    if len(bids) != len(set(bids)) or len(selected) != len(set(selected)):
        raise ValueError('同一现金绑定/Raw不能重复充当CFO和付款或两个付款项')
    for payment in payments.values():
        _, actual, _ = cash_sources.metadata(mapping, payment['source'])
        qualified_content = actual['definition_id'] == 'media_content_payments_cash' and payment['role'] == 'intangible'
        if qualified_content:
            proof = payment.get('purchase_evidence', [])
            needed = {ref['binding_id'] for ref in cash_sources.leaves(payment['source'])}
            if (not needed <= {ref['binding_id'] for ref in proof}
                    or any(ref['binding_id'] not in scope['evidence_bindings']
                           or ref['identity_sha256'] != config.binding_identity(mapping,ref['binding_id']) for ref in proof)):
                raise ValueError('媒体内容付款作为采购须关联本期已核采购性质及扣款范围依据')
        elif payment.get('purchase_evidence') or actual['definition_id'] not in PAYMENT_DEFINITIONS[payment['role']]:
            raise ValueError('付款角色与原现金经济对象不符，不能用损益、权责或融资偿付替代资本付款')
    if scope['coverage']['company_capex']['status'] == 'complete' and not any(
            p['role'] == 'company_capex' for p in payments.values()):
        raise ValueError('公司资本付款完整覆盖须有实际付款来源；零也须有原披露依据')
    leases = {pid for pid, payment in payments.items() if payment['role'] == 'lease'}
    if scope['coverage']['lease']['status'] == 'not_identified' and leases:
        raise ValueError('已有识别的租赁付款不能声明未识别额外租赁')
    if set(scope['lease_cfo']) - leases:
        raise ValueError('CFO扣除事实只能指向本组实际租赁付款')
    seen = set()
    for relation in scope['payment_relations'].values():
        left, right = relation['left'], relation['right']
        key = frozenset((left, right))
        if left not in payments or right not in payments or left == right or key in seen:
            raise ValueError('付款关系含未知/自身成员或竞争关系')
        seen.add(key)
        if 'portion' in relation:
            part = relation['portion']['source']
            _, actual, _ = cash_sources.metadata(mapping, part)
            if actual['definition_id'] not in ALL_PAYMENTS:
                raise ValueError('共同分量须是实际资本/无形/租赁现金来源')
            for ref in cash_sources.leaves(part):
                binding, _ = _source(mapping, ref)
                if ref['binding_id'] in bids or binding['selected_record_id'] in selected:
                    raise ValueError('部分重叠分量不能以付款整体或重复付款槽冒充')
    contained = _contained(scope)
    _disjoint(scope, contained)
    for relation in scope['payment_relations'].values():
        left, right = relation['left'], relation['right']
        if relation['kind'] in ('disjoint','overlap') and (right in contained[left] or left in contained[right]):
            raise ValueError('完整包含与互斥/部分重叠事实冲突')
    for pid, relation in scope['lease_cfo'].items():
        if 'portion' in relation:
            part = relation['portion']['source']
            _, actual, _ = cash_sources.metadata(mapping, part)
            if actual['definition_id'] not in ALL_PAYMENTS:
                raise ValueError('CFO部分扣除须引用独立实际现金分量')
            for ref in cash_sources.leaves(part):
                binding, _ = _source(mapping, ref)
                if ref['binding_id'] in bids or binding['selected_record_id'] in selected:
                    raise ValueError('CFO部分扣除不能以整个租赁款冒充')


def validate_mapping(mapping):
    seen=set()
    for scope in mapping.get('cash_scopes', {}).values():
        _validate_scope(mapping, scope)
        period,_,variant=cash_sources.metadata(mapping, scope['cfo'])
        key=(period['start'],period['end'],variant)
        if key in seen:raise ValueError('同一实际期间和列报存在竞争现金范围')
        seen.add(key)
    from . import fcf_comparison
    fcf_comparison.validate(mapping, mapping)


def scope_identity(mapping, scope_id):
    scope = mapping['cash_scopes'][scope_id]
    return config.digest({'scope':scope, 'bindings':{
        ref['binding_id']:config.binding_identity(mapping, ref['binding_id']) for ref in source_refs(scope)},
        'evidence_identity_sha256':evidence_identity(mapping, scope['evidence_bindings'])})


def effective_scope(scope, assessment):
    result = deepcopy(scope)
    if assessment['treatment'] == 'changed':
        result.update(deepcopy(assessment['changes']))
    return result


def validate_assessments(normal, mapping, *, allow_stale=False):
    stale, seen = [], set()
    for aid, item in normal.get('cash_assessments', {}).items():
        sid = item['cash_scope_id']
        if sid not in mapping.get('cash_scopes', {}):
            raise ValueError('现金适用性引用的原范围不存在；先解除引用再删除：' + aid)
        if sid in seen:
            raise ValueError('同一现金范围存在竞争Normalize适用性')
        seen.add(sid)
        scope = effective_scope(mapping['cash_scopes'][sid], item)
        # Current mapping facts remain authoritative; old assessment identities
        # may be reported stale during the first of the two CAS saves only.
        obsolete = item['scope_identity_sha256'] != scope_identity(mapping, sid)
        obsolete |= item['evidence_identity_sha256'] != evidence_identity(mapping, item['evidence_bindings'])
        for ref in source_refs(scope):
            bid = ref['binding_id']
            if bid not in mapping['bindings']:
                raise ValueError('现金适用性来源已删除；先解除引用再删除：' + bid)
            obsolete |= ref['identity_sha256'] != config.binding_identity(mapping, bid)
        needed = {ref['binding_id'] for ref in source_refs(scope)}
        judgments = set()
        for bid, ref in item['targets'].items():
            tid = ref['target_id']
            if bid not in mapping['bindings'] or tid not in normal['targets']:
                raise ValueError('现金适用性引用未知自身目标：' + tid)
            target = normal['targets'][tid]
            if target['mapping']['binding_id'] != bid:
                raise ValueError('现金适用性目标与实际绑定不同')
            obsolete |= ref['identity_sha256'] != config.digest(target)
            obsolete |= target['mapping']['identity_sha256'] != config.binding_identity(mapping, bid)
            judgments.update(j['id'] for j in target['judgments'] if j['use'] == 'selected')
        if not set(item['judgment_ids']) <= judgments:
            raise ValueError('现金适用性判断须来自所列目标实际selected正式判断')
        _evidence(mapping, item['evidence_bindings'])
        if obsolete:
            if not allow_stale:
                raise ValueError('现金适用性原范围或目标身份已变化：' + aid)
            stale.append(aid)
            continue
        if set(item['targets']) - needed:
            raise ValueError('现金适用性含范围以外的自身目标')
        if item['state'] == 'ready':
            if set(item['targets']) != needed:
                raise ValueError('现金适用性就绪须覆盖全部实际使用来源目标')
            if any(normal['targets'][ref['target_id']]['state'] != 'ready' for ref in item['targets'].values()):
                raise ValueError('尚未核定的目标不能声明现金适用性就绪')
        periods = {key:source for key,source in cash_sources.positions(scope).items() if 'binding_id' not in source}
        quals = item.get('period_qualifications', {})
        if set(quals) != set(periods):
            raise ValueError('现金期间Normalize资格须逐实际来源位置核定')
        for key, source in periods.items():
            expected = {j['id'] for ref in cash_sources.leaves(source) if ref['binding_id'] in item['targets']
                        for j in normal['targets'][item['targets'][ref['binding_id']]['target_id']]['judgments']
                        if j['use'] == 'selected'}
            if set(quals[key]['judgment_ids']) != expected:
                raise ValueError('现金期间资格须对应全部实际selected正式判断')
        _validate_scope(mapping, scope)
    if not allow_stale:
        from . import fcf_comparison
        fcf_comparison.validate(normal, mapping, normalized=True)
    return stale


def _conditions(mapping, scope):
    result = []
    def add(code, item):
        result.append({'code':code, 'item':item})
    for ref in source_refs(scope):
        state = mapping['bindings'][ref['binding_id']]['state']
        if state != 'bound_numeric':
            add('reported_non_numeric' if state == 'bound_text' else 'binding_unresolved', ref['binding_id'])
    for key, source in cash_sources.positions(scope).items():
        if source.get('kind') == 'parts' and source['coverage'] == 'partial':
            add('cash_period_partial', key)
    for role, coverage in scope['coverage'].items():
        if coverage['status'] in ('partial', 'unassessed'):
            add('payment_coverage_unresolved', role)
    for pid, payment in scope['payments'].items():
        if payment['direction'] == 'unassessed':
            add('cash_direction_unresolved', pid)
    contained = _contained(scope)
    pairs = _disjoint(scope, contained)
    # Inherit already-declared complete containment and disjointness, without
    # asking the executor to restate each transitive pair as another fact.
    for parent, children in contained.items():
        pairs.update(frozenset((parent, child)) for child in children)
    for rid, relation in scope['payment_relations'].items():
        pairs.add(frozenset((relation['left'], relation['right'])))
        if relation['kind'] == 'unknown':
            add('payment_relationship_unresolved', rid)
        if relation['kind'] == 'overlap' and 'portion' not in relation:
            add('overlap_amount_unresolved', rid)
        if relation.get('portion', {}).get('direction') == 'unassessed':
            add('cash_direction_unresolved', rid)
    ids = list(scope['payments'])
    for i, left in enumerate(ids):
        for right in ids[i+1:]:
            if frozenset((left, right)) not in pairs:
                add('payment_relationship_unassessed', left + '/' + right)
    for pid, payment in scope['payments'].items():
        if payment['role'] != 'lease':
            continue
        relation = scope['lease_cfo'].get(pid)
        if relation is None or relation['extent'] == 'unknown':
            add('cfo_lease_relationship_unresolved', pid)
        elif relation['extent'] == 'partial' and 'portion' not in relation:
            add('overlap_amount_unresolved', 'cfo/' + pid)
        if relation and relation.get('portion', {}).get('direction') == 'unassessed':
            add('cash_direction_unresolved', 'cfo/' + pid)
    return list({(v['code'],v['item']):v for v in result}.values())


def compile_facts(pair, scope_ids):
    mapping, normal = pair['mapping'], pair['normalization']
    config.validate_mapping(mapping)
    if normal is not None:
        config.validate_normalization(normal, mapping)
    if not scope_ids or len(scope_ids) != len(set(scope_ids)) or set(scope_ids) - set(mapping.get('cash_scopes', {})):
        raise ValueError('须明确请求已有且唯一的现金范围ID')
    assessments = {a['cash_scope_id']:(aid,a) for aid,a in (normal or {}).get('cash_assessments', {}).items()}
    outputs = {}
    for sid in scope_ids:
        scope = mapping['cash_scopes'][sid]
        conditions = _conditions(mapping, scope)
        item = {'scope_identity_sha256':scope_identity(mapping, sid), 'reported':{
            'state':'unresolved' if conditions else 'fact_set_complete', 'conditions':conditions,
            'facts':deepcopy(scope)}, 'normalized':{'state':'unresolved',
                'conditions':[{'code':'normalization_cash_assessment_missing','item':sid}]}}
        if sid in assessments:
            aid, assessment = assessments[sid]
            effective = effective_scope(scope, assessment)
            nc = _conditions(mapping, effective)
            nc.extend({'code':'cash_period_attribution_pending','item':k} for k,q in assessment.get('period_qualifications',{}).items() if q['state'] != 'ready')
            if assessment['state'] != 'ready':
                nc.append({'code':'normalization_cash_assessment_pending','item':aid})
            item['normalized'] = {'state':'unresolved' if nc else 'fact_set_complete',
                'conditions':nc, 'assessment_id':aid, 'assessment':deepcopy(assessment), 'facts':effective}
        all_refs = source_refs(scope) + (source_refs(effective) if sid in assessments else [])
        item['sources'] = {ref['binding_id']:{'identity_sha256':ref['identity_sha256'],
            'period':deepcopy(mapping['bindings'][ref['binding_id']]['period']),
            'variant':mapping['bindings'][ref['binding_id']]['variant'],
            **{k:deepcopy(mapping['metrics'][mapping['bindings'][ref['binding_id']]['metric']][k])
               for k in ('definition_id','scope','attribution','measurement','currency')}} for ref in all_refs}
        outputs[sid] = item
    return {'kind':'finance_display_cash_facts', 'company':mapping['company'],
            'configuration_identities':deepcopy(pair.get('identities', {})),
            'financial_review':'not_certified', 'calculation':'not_executed', 'scopes':outputs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('config-dir','data-root','company'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--scope-id', action='append', required=True)
    args = parser.parse_args()
    try:
        pair = config.read_pair(args.config_dir, args.company, data_root=args.data_root)
        print(json.dumps(compile_facts(pair,args.scope_id), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(1, '现金事实未交付：' + str(exc) + '\n')


if __name__ == '__main__':
    main()
