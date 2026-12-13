"""Explicit calculation requests and input scope; financial formulas stay in their owners."""
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
from . import configuration as config
from .display_rows import RATIOS
from .reader import shares

NORMALIZED = {'revenue', 'cogs', 'gross_profit', 'operating_profit', 'ebt',
              'group_net_income', 'parent_net_income', 'cfo', 'capex', 'fcf',
              'operating_expenses', 'selling_marketing_expense',
              'general_administrative_expense', 'research_development_expense'}


def validate(request, mapping=None):
    path = Path(__file__).resolve().parents[2] / 'schemas/finance-display-request/v1.0.0/schema.json'
    try:
        Draft202012Validator(config.loads(path.read_bytes())).validate(request)
    except ValidationError as exc:
        raise ValueError('指标范围请求结构无效：' + exc.message) from exc
    seen = set()
    for item in request['targets']:
        metric, version, views = item['metric'], item['version'], item['views']
        key = (metric, version)
        if key in seen:
            raise ValueError('请求中的指标及版本重复：' + metric + '/' + version)
        seen.add(key)
        if 'point' in views and (views != ['point'] or version != 'reported'):
            raise ValueError('时点只支持reported/point，不做LTM或Normalize：' + metric)
        if mapping is None:
            continue
        fact = mapping['metrics'].get(metric)
        if views == ['point']:
            if not fact or fact['kind'] != 'stock':
                raise ValueError('point须引用已映射时点指标：' + metric)
        elif metric in RATIOS:
            if any(v not in ('period', 'ltm') for v in views):
                raise ValueError('比率只显示当期或LTM水平：' + metric)
            if version == 'normalized' and RATIOS[metric][0] not in NORMALIZED:
                raise ValueError('该比率没有Normalized计算定义：' + metric)
        elif metric not in ('capex', 'fcf') and (not fact or fact['kind'] != 'flow' or fact['unit'] != 'money'):
            raise ValueError('请求须引用已映射货币流量、公共比率或point：' + metric)
        elif version == 'normalized' and metric not in NORMALIZED:
            raise ValueError('该指标没有公共Normalized计算定义：' + metric)
    return deepcopy(request)


def field_values(value, field):
    """Follow explicit configuration reference fields, never guess IDs from arbitrary strings."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == field:
                yield item
            yield from field_values(item, field)
    elif isinstance(value, list):
        for item in value:
            yield from field_values(item, field)


def _published_later(reader, binding, cutoff):
    """An unknown date or a later public-by bound cannot prove a filing was still private."""
    candidates = binding['candidates']
    if not candidates:
        return False
    for candidate in candidates:
        source = reader.packets[candidate['source_id']]['source']
        if source['published_at'] is None or reader.source_day(source).isoformat() <= cutoff:
            return False
    return True


def input_scope(g, request, calendar):
    mapping, normal = g.mapping, g.normal
    bindings = mapping['bindings']
    selected, normalized, compositions, cash = set(), set(), set(), set()
    bounds = {}
    end = g.cutoff
    operation_ends = set()
    if calendar:
        history = calendar.history()
        positions = {p['label']: i for i, p in enumerate(history)}
        first = positions[calendar.first]
        end = calendar.get(*_year_slot(calendar.last))['end']
        def floor(index):
            year = history[index]['fiscal_year']
            start = calendar.get(year, 1)['start']
            # Unknown week-calendar history remains missing in the shared window
            # kernel; still read the evidenced part instead of dropping all inputs.
            return start or min(p['start'] for p in history if p['fiscal_year'] >= year and p['start'])
        def need(metric, version, views):
            lookback = (2 * calendar.year_steps - 1 if 'ltm_yoy' in views else
                        calendar.year_steps if 'yoy' in views else
                        calendar.year_steps - 1 if 'ltm' in views else 0)
            index = first - lookback
            # Include the fiscal-year prefixes needed for legal cumulative recovery.
            start = floor(index)
            old = bounds.get((metric, version))
            bounds[metric, version] = min(start, old) if old else start
            if version == 'normalized' and metric in ('parent_net_income', 'group_net_income'):
                tax_start = floor(index - 3 * calendar.year_steps + 1)
                for dependency, dep_version, dependency_start in (
                    ('ebt', 'normalized', start), ('ebt', 'reported', tax_start),
                    ('tax_expense', 'reported', tax_start), ('noncontrolling_net_income', 'reported', start),
                    ('group_net_income', 'reported', start)):
                    old = bounds.get((dependency, dep_version))
                    bounds[dependency, dep_version] = min(dependency_start, old) if old else dependency_start
        for item in request['targets']:
            if item['views'] == ['point']:
                continue
            for metric in RATIOS.get(item['metric'], (item['metric'],)):
                need(metric, item['version'], item['views'])
            for period in calendar.periods(calendar.first, calendar.last):
                operation_ends.add(period['end'])
                if 'ltm_yoy' in item['views']:
                    operation_ends.add(calendar.previous(period)['end'])
        # FCF/Capex consume the same dated cash scope as CFO.
        for (metric, version), start in list(bounds.items()):
            if metric in ('capex', 'fcf'):
                old = bounds.get(('cfo', version))
                bounds['cfo', version] = min(start, old) if old else start
        for bid, binding in bindings.items():
            period = binding['period']
            if 'start' not in period or period['end'] > end:
                continue
            for version in ('reported', 'normalized'):
                start = bounds.get((binding['metric'], version))
                if start and period['end'] >= start:
                    selected.add(bid)
                    if version == 'normalized':
                        normalized.add(bid)
    for item in request['targets']:
        if item['views'] != ['point']:
            continue
        candidates = [(shares.public_day(b['period']['instant'], g.timezone).isoformat(), bid)
                      for bid, b in bindings.items() if b['metric'] == item['metric']
                      and b['variant'] == 'original' and 'instant' in b['period']
                      and shares.public_day(b['period']['instant'], g.timezone).isoformat() <= g.cutoff
                      and not _published_later(g.reader, b, g.cutoff)]
        if candidates:
            latest = max(date for date, _ in candidates)
            hits = [bid for date, bid in candidates if date == latest]
            if len(hits) != 1:
                raise ValueError('时点指标存在竞争绑定：' + item['metric'])
            selected.update(hits)
    target_bindings = {tid: t['mapping']['binding_id'] for tid, t in normal['targets'].items()}
    by_binding = {bid: tid for tid, bid in target_bindings.items()}
    from .cash_sources import metadata
    from .cash_facts import effective_scope
    assessments = {a['cash_scope_id']: a for a in normal.get('cash_assessments', {}).values()}
    cash_roles = {'cfo', 'capex', 'fcf'} if any(m in ('capex', 'fcf') for m, _ in bounds) else {'cfo'}
    for sid, scope in mapping.get('cash_scopes', {}).items():
        period, _, _ = metadata(mapping, scope['cfo'])
        if any(metric == 'cfo' and start <= period['end'] <= end for (metric, _), start in bounds.items()):
            cash.add(sid)
            assessment = assessments.get(sid)
            scopes = [scope] + ([effective_scope(scope, assessment)] if assessment else [])
            refs = set().union(*(set(field_values(s if 'fcf' in cash_roles else s['cfo'], 'binding_id')) for s in scopes))
            selected.update(refs)
            if any(version == 'normalized' for metric, version in bounds if metric == 'cfo'):
                normalized.update(target_bindings[t['target_id']] for bid, t in (assessment or {}).get('targets', {}).items() if bid in refs)
    # Close statement and period relationships before reading/normalizing once.
    while True:
        before = (len(selected), len(normalized), len(compositions))
        for cid, fact in mapping.get('statement_compositions', {}).items():
            if fact['parent'] in normalized:
                compositions.add(cid)
                selected.update(fact['children'])
                normalized.update(fact['children'])
        tids = {by_binding[bid] for bid in normalized if bid in by_binding}
        for app in normal.get('period_applications', {}).values():
            if app['target'] not in tids:
                continue
            from .period_facts import source_targets
            refs = set(source_targets(app)) | set(field_values(app, 'target_id'))
            for tid in refs:
                selected.add(target_bindings[tid]); normalized.add(target_bindings[tid])
        # Explicit comparative columns and reported breakdowns are inputs,
        # broad equivalence groups alone are not instructions to read all history.
        for fact in mapping.get('reported_breakdowns', {}).values():
            refs = set(field_values(fact, 'binding_id'))
            if refs & selected:
                selected.update(refs)
        for fact in mapping.get('period_comparability', {}).values():
            if not fact.get('usage'):
                continue
            refs = set(field_values(fact, 'binding_id'))
            if refs and refs & selected:
                dates = [bindings[bid]['period']['end'] for bid in refs]
                if max(dates) in operation_ends:
                    selected.update(refs)
                    if refs & normalized:
                        normalized.update(refs)
        if before == (len(selected), len(normalized), len(compositions)):
            break
    return dict(bindings=selected, normalized=normalized, compositions=compositions, cash=cash,
                cash_roles=cash_roles)


def _year_slot(label):
    from .fiscal_calendar import parse
    year, _, slot = parse(label)
    return year, slot
