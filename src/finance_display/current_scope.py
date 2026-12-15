"""Coverage-preserving selected updates before review, using the existing current/CAS."""
from copy import deepcopy
from .selected_rows import slots, coverage
from .selection import validate as validate_request
from .reader import shares


def validate_selected(value):
    request = value['request']
    validate_request(request['selection'])
    if type(request.get('full_display')) is not bool:
        raise ValueError('精简结果须明确完整展示覆盖状态')
    if 'rebuild_current' in request and type(request['rebuild_current']) is not bool:
        raise ValueError('重建标记须为布尔值')
    actual = slots(value['pages'])
    listed = request.get('coverage')
    if listed != coverage(value['pages']):
        raise ValueError('精简结果覆盖清单与实际输出槽不一致')
    dates = request.get('selected_period_ends')
    if not isinstance(dates, list) or len(dates) != len(set(dates)):
        raise ValueError('缺少精简请求的真实输出日期')
    for item in request['selection']['targets']:
        for view in item['views']:
            ends = [value['cutoff']] if view == 'point' else dates
            if not ends:
                raise ValueError('流量请求缺少实际输出日期')
            for end in ends:
                key = item['metric'], item['version'], view, end
                if key not in actual:
                    raise ValueError('遗漏请求输出：' + str(key))
                cell = value['cells'][actual[key]]
                period = cell['period']
                if view == 'point':
                    if period.get('start') or not period.get('instant', period.get('end')):
                        raise ValueError('时点结果不能使用期间分母')
                    if shares.public_day(period.get('instant', period.get('end')), request['timezone']).isoformat() > value['cutoff']:
                        raise ValueError('时点结果晚于截止')
                elif period.get('end') != end:
                    raise ValueError('输出日期与实际计算期间不符')
    return value


def rebuild_baseline(path, expected_sha256):
    """Read old scope only, including an explicitly invalidated result; no value reuse."""
    from hashlib import sha256
    from pathlib import Path
    from . import configuration as config
    from .current import validate
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Current identity changed')
    return validate(config.loads(raw))


def assert_rebuilt(previous, candidate):
    """A changed identity requires fresh calculation of the entire selected scope."""
    old_request = previous['request']
    if (previous['company'] != candidate['company'] or not isinstance(previous.get('financial_review'), dict)
            or 'selection' not in old_request or old_request.get('full_display') is not False):
        raise ValueError('精简重建须对应同公司的已有已审精简范围，不能降低完整展示覆盖')
    request = candidate['request']
    if request.get('full_display') is not False:
        raise ValueError('精简重建的范围身份不符')
    # All fresh outputs must be requested and audited, not pasted from the old result.
    declared = {(t['metric'], t['version'], view, end)
                for t in request['selection']['targets'] for view in t['views']
                for end in ([candidate['cutoff']] if view == 'point' else request['selected_period_ends'])}
    actual = set(slots(candidate['pages']))
    if actual != declared:
        raise ValueError('重建结果须完整且仅覆盖本次明确请求')
    assert_coverage(previous, candidate)


def assert_coverage(previous, candidate, replacement_ref=None):
    # Full statement rows distinguish original/restated even on the same date.
    selected = previous['request'].get('full_display') is False
    def keys(value):
        return {((row['metric'], row['version']) if selected else row['id'], view,
                 candidate['cutoff'] if view == 'point' else end)
                for rows in value['pages'].values() for row in rows
                for view, refs in row['values'].items() for end in refs}
    if not keys(previous) <= keys(candidate) and not (isinstance(replacement_ref, str) and replacement_ref.strip()):
        raise ValueError('重建遗漏已有覆盖；请请求全部旧指标、视图及流量日期')


def compatible(previous, candidate):
    if not isinstance(previous.get('financial_review'), dict) or 'correction' in previous:
        raise ValueError('只承接已审且未标记纠错的current')
    for key in ('company', 'cutoff', 'publication', 'configuration_sha256'):
        if previous[key] != candidate[key]:
            raise ValueError('局部更新不能自动承接已变化的' + key + '；须核定并重新生成受影响覆盖')
    before, after = previous['request'], candidate['request']
    for key in ('timezone', 'money_scale'):
        if before.get(key) != after.get(key):
            raise ValueError('局部更新的请求口径变化：' + key)
    if before.get('frequency') and after.get('frequency') and before['frequency'] != after['frequency']:
        raise ValueError('局部更新不能混用季度与半年频率')


def preserve(previous, candidate):
    """Return a new, unreviewed candidate. Never alter a candidate after its review."""
    compatible(previous, candidate)
    result = deepcopy(candidate)
    for field in ('cells', 'evidence'):
        shared = previous[field].keys() & candidate[field].keys()
        for key in shared:
            if previous[field][key] != candidate[field][key]:
                raise ValueError('共享计算或依据变化，须复核依赖覆盖：' + field + '/' + key)
        result[field] = {**deepcopy(previous[field]), **result[field]}
    old_series = {(r['metric'], r['version'], r['start'], r['end'], r['variant']): r for r in previous['series']}
    for row in candidate['series']:
        key = row['metric'], row['version'], row['start'], row['end'], row['variant']
        if key in old_series and old_series[key] != row:
            raise ValueError('同一经济序列存在不同结果：' + str(key))
        old_series[key] = deepcopy(row)
    result['series'] = list(old_series.values())
    pages = deepcopy(previous['pages'])
    for page, rows in candidate['pages'].items():
        dest = pages.setdefault(page, [])
        by_id = {r['id']: r for r in dest}
        for row in rows:
            if row['id'] not in by_id:
                dest.append(deepcopy(row)); continue
            old = by_id[row['id']]
            if (old['metric'], old['version']) != (row['metric'], row['version']):
                raise ValueError('展示行身份冲突')
            for view, refs in row['values'].items():
                target = old['values'].setdefault(view, {})
                if any(end in target and target[end] != ref for end, ref in refs.items()):
                    raise ValueError('输出槽改变，须核定依赖更新范围')
                target.update(refs)
            old.setdefault('view_formats', {}).update(row.get('view_formats', {}))
    result['pages'] = pages
    by_mode = deepcopy(previous['periods_by_mode'])
    for mode, periods in candidate['periods_by_mode'].items():
        merged = {p['end']: p for p in by_mode.get(mode, [])}
        for period in periods:
            if period['end'] in merged and merged[period['end']] != period:
                raise ValueError('同一显示日期的财历身份不同')
            merged[period['end']] = deepcopy(period)
        by_mode[mode] = [merged[end] for end in sorted(merged)]
    result['periods_by_mode'] = by_mode
    primary = by_mode.get('period') or by_mode.get('point')
    result['periods'] = primary
    request = result['request']
    request['modules'] = list(pages)
    request['frequency'] = previous['request'].get('frequency') or request['frequency']
    request['first'] = primary[0]['label'] if request['frequency'] else candidate['cutoff']
    request['last'] = primary[-1]['label'] if request['frequency'] else candidate['cutoff']
    request['coverage'] = coverage(pages)
    request['full_display'] = previous['request'].get('full_display', 'selection' not in previous['request'])
    if request['full_display']:
        request['full_period_ends'] = previous['request'].get('full_period_ends', [p['end'] for p in previous['periods']])
        for key in ('company_fcf', 'deferred_revenue'):
            request[key] = previous['request'].get(key)
    for field in ('composition_conditions', 'cash_conditions'):
        result[field] = {**previous.get(field, {}), **candidate.get(field, {})}
    result['statement_units'] = previous.get('statement_units', {}) or candidate.get('statement_units', {})
    assert_preserved(previous, result)
    return result


def assert_preserved(previous, candidate):
    compatible(previous, candidate)
    old_full = previous['request'].get('full_display', 'selection' not in previous['request'])
    if old_full and candidate['request'].get('full_display') is not True:
        raise ValueError('局部候选不能降低完整展示覆盖状态')
    old, new = slots(previous['pages']), slots(candidate['pages'])
    if not old.keys() <= new.keys():
        raise ValueError('局部候选遗漏已有覆盖，不能覆盖current')
    for key, ref in old.items():
        if new[key] != ref or candidate['cells'].get(ref) != previous['cells'][ref]:
            raise ValueError('局部候选改变了已有输出；须按受影响范围重新核定')
    for key, cell in previous['cells'].items():
        if candidate['cells'].get(key) != cell:
            raise ValueError('局部候选遗漏或改变已有计算依据')
    for key, evidence in previous['evidence'].items():
        if candidate['evidence'].get(key) != evidence:
            raise ValueError('局部候选遗漏或改变已有来源依据')
