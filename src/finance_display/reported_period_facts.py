"""Company period comparability facts and metadata-only DR-02 selection.

Facts carry endpoint identities, never formulas. Only additive monetary flow
definitions used by the public rates are supported in this entry point.
"""
from copy import deepcopy
from datetime import date, timedelta

from . import configuration as config

ADDITIVE = {'revenue', 'gross_profit', 'operating_profit', 'parent_net_income',
            'cogs', 'operating_expenses', 'selling_marketing_expense',
            'general_administrative_expense', 'research_development_expense',
            'sbc', 'tax_expense', 'ebt', 'noncontrolling_net_income'}


def window_sides(ordered, usage):
    """Split actual source periods into the one or two consecutive LTM windows."""
    from .windows import complete_ltm_periods, partition
    sides = []
    cursor = 0
    while cursor < len(ordered):
        kind = ordered[cursor].get('kind')
        size = {'quarter':4, 'half':2, 'annual':1}.get(kind)
        if not size:
            raise ValueError('LTM须使用实际季度、半年或完整财年备用')
        side = ordered[cursor:cursor+size]
        if len(side)!=size or (kind!='annual' and not complete_ltm_periods(side)):
            raise ValueError('两个实际窗口的组成须完整且同频' if usage=='ltm_yoy' else 'LTM窗口组成重复、缺期或混用频率')
        sides.append(side)
        cursor += size
    if len(sides)!=(2 if usage=='ltm_yoy' else 1) or not partition(ordered,ordered[0]['start'],ordered[-1]['end']):
        raise ValueError('LTM须为相邻且完整的实际窗口')
    if len(sides)==2:
        old,new = sides
        if new[-1]['fiscal_year']!=old[-1]['fiscal_year']+1:
            raise ValueError('LTM同比两端须相隔一个财年')
        if len(old)==len(new) and len(old)>1 and any(a['slot']!=b['slot'] for a,b in zip(old,new)):
            raise ValueError('LTM同比须为上年同一财期')
        if len(old)!=len(new) and len(old)>1 and len(new)>1:
            raise ValueError('LTM同比两端混用财季和半年')
    return sides


def validate_mapping(mapping):
    for gid, fact in mapping.get('period_comparability', {}).items():
        if fact.get('member_scope') == 'pairwise_equivalent' and (fact['state'] != 'comparable' or fact.get('usage')):
            raise ValueError('成员间同口径须核为可比，且不能由特定窗口选列推定：' + gid)
        refs = fact['members']
        ids = [r['binding_id'] for r in refs]
        if len(ids) != len(set(ids)):
            raise ValueError('期间口径组重复成员：' + gid)
        for ref in refs + fact['evidence_bindings']:
            bid = ref['binding_id']
            if (bid not in mapping['bindings'] or
                    ref['identity_sha256'] != config.binding_identity(mapping, bid)):
                raise ValueError('期间口径事实引用缺失或已变化：' + gid)
        evidence = [r['binding_id'] for r in fact['evidence_bindings']]
        if len(evidence) != len(set(evidence)) or not set(evidence) <= set(ids):
            raise ValueError('期间口径证据须为不重复的实际端点成员：' + gid)
        bindings = [mapping['bindings'][bid] for bid in ids]
        periods = [b['period'] for b in bindings]
        if 'quarter_sources' in fact:
            from .cash_sources import leaves
            from .reported_breakdowns import comparison_leg as metadata
            sources = fact['quarter_sources']
            if (fact.get('usage') not in ('issuer_yoy','ltm','ltm_yoy') or
                    any(s.get('kind') not in (None, 'remainder') for s in sources) or
                    {r['binding_id'] for s in sources for r in ([mapping['reported_breakdowns'][s['breakdown']]['anchor']] if 'breakdown' in s else leaves(s))} != set(ids)):
                raise ValueError('同比所选季度来源须恰好覆盖已核直接或累计端点')
            periods = [metadata(mapping, s)[0] for s in sources]
        if fact.get('usage')=='issuer_yoy' and (len(periods) != 2 or {p.get('kind') for p in periods} not in ({'quarter'}, {'half'})):
            raise ValueError('公司同期比较须对应两个同频季或半年：' + gid)
        if fact.get('usage')=='issuer_yoy':
            earlier,later=sorted(periods,key=lambda p:p['end'])
            if later.get('slot')!=earlier.get('slot') or int(later['fiscal_year'])!=int(earlier['fiscal_year'])+1:
                raise ValueError('公司同期比较须为相邻财年同一季或半年：'+gid)
        if fact.get('usage') in ('ltm','ltm_yoy'):
            window_sides(sorted(periods,key=lambda p:p['start']),fact['usage'])
        if fact.get('reported_growth_binding'):
            growth=fact['reported_growth_binding'];bid=growth['binding_id']
            rate=mapping['bindings'].get(bid)
            if (fact.get('usage')!='issuer_yoy' or not rate or rate['state'] not in ('bound_numeric','bound_text')
                    or growth['identity_sha256']!=config.binding_identity(mapping,bid)
                    or mapping['metrics'][rate['metric']]['unit']!='ratio'
                    or config._period_identity(rate['period'])!=max(map(config._period_identity,periods),key=lambda p:p['end'])):
                raise ValueError('公司正式同比须绑定本期同对象已核同比原记录：'+gid)
        if len({b['metric'] for b in bindings}) != 1:
            raise ValueError('期间口径成员须为同一经济指标：' + gid)
        metric = mapping['metrics'][bindings[0]['metric']]
        if metric['kind']=='stock' and metric['unit']=='money' and metric['currency'] and not fact.get('usage') and all('instant' in p for p in periods):
            continue
        if (metric['kind'] != 'flow' or
                metric['unit'] != 'money' or not metric['currency']):
            raise ValueError('期间恢复仅接已支持的可加总货币流量：' + gid)
        if any('instant' in b['period'] for b in bindings):
            raise ValueError('期间口径成员须为实际期间流量：' + gid)


def _span(period):
    return date.fromisoformat(period['start']), date.fromisoformat(period['end'])


def _partition(mapping, ids, target):
    """Use every endpoint: target and disjoint deductions exactly cover a whole."""
    t0, t1 = _span(target)
    for whole in ids:
        w0, w1 = _span(mapping['bindings'][whole]['period'])
        if not w0 <= t0 <= t1 <= w1:
            continue
        deductions = sorted((bid for bid in ids if bid != whole),
                            key=lambda bid: (*_span(mapping['bindings'][bid]['period']), bid))
        spans = sorted([_span(mapping['bindings'][bid]['period']) for bid in deductions] + [(t0, t1)])
        if (spans[0][0] == w0 and spans[-1][1] == w1 and
                all(a1 + timedelta(days=1) == b0 for (_, a1), (b0, _) in zip(spans, spans[1:]))):
            return [whole, *deductions]
    return None


def select(mapping, selector, target):
    """No amount reads, calendar guessing, recursive recovery or source fallback."""
    if target.get('kind') not in ('quarter', 'half') or 'fiscal_year' not in target:
        return None
    candidates = []
    for gid, fact in sorted(mapping.get('period_comparability', {}).items()):
        if fact.get('usage'):continue
        ids = [r['binding_id'] for r in fact['members']]
        first = mapping['bindings'][ids[0]]
        if 'instant' in first['period']:continue
        # DR-02 recovery remains same-year/same-presentation; ordinary LTM
        # qualification groups may legitimately span financial years.
        if any(mapping['bindings'][bid]['variant'] != first['variant'] or mapping['bindings'][bid]['period'].get('fiscal_year') != target['fiscal_year'] for bid in ids):
            continue
        if (first['metric'] != selector['metric_id'] or first['variant'] != selector['variant'] or
                first['period']['fiscal_year'] != target['fiscal_year']):
            continue
        members = _partition(mapping, ids, target)
        if members:
            candidates.append((gid, fact, members))
    if not candidates:
        return None
    ready = [item for item in candidates if item[1]['state'] == 'comparable']
    if len(ready) != 1:
        return {'kind': 'period_recovery', 'member_bindings': [], 'conditions': [{
            'code': 'period_recovery_ambiguous' if len(ready) > 1 else 'period_comparability_pending',
            'detail': {'groups': [gid for gid, _, _ in candidates], 'period': deepcopy(target)}}]}
    gid, fact, members = ready[0]
    return {'kind': 'period_recovery', 'comparability_id': gid, 'fact': deepcopy(fact),
            'member_bindings': members, 'weights': ['1', *['-1'] * (len(members) - 1)],
            'target_period': deepcopy(target), 'conditions': []}
