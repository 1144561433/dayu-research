"""Project explicitly requested results through the shared financial kernels."""
from .display_rows import RATIOS, LABELS, ratio_values
from .series_math import expand
from .reader import shares

PAGE = '指定指标'


def build(g, table, series, request):
    flow_items = [t for t in request['targets'] if t['views'] != ['point']]
    modes = {}
    periods = g.calendar.periods(g.calendar.first, g.calendar.last) if flow_items else []
    # Each distinct version/view scope runs once; no long-term display work.
    for version in ('reported', 'normalized'):
        items = [t for t in flow_items if t['version'] == version]
        if not items:
            continue
        needed = {}
        for item in items:
            for metric in RATIOS.get(item['metric'], (item['metric'],)):
                needed.setdefault(metric, set()).update(item['views'])
        groups = {}
        for metric, views in needed.items():
            groups.setdefault(frozenset(views), set()).add(metric)
        for views, metrics in groups.items():
            current, _, _ = expand(table, series, g.mapping, g.calendar.first, g.calendar.last,
                metrics, g.normal, g.cash_comparisons, calendar=g.calendar,
                views=views, long_term=False, versions=(version,))
            modes.update(current)
    rows = []
    for item in request['targets']:
        mid, version = item['metric'], item['version']
        fact = g.mapping['metrics'].get(mid, {})
        if item['views'] == ['point']:
            candidates = [bid for bid in g.scope['bindings'] if g.mapping['bindings'][bid]['metric'] == mid
                          and 'instant' in g.mapping['bindings'][bid]['period']]
            bid = candidates[0] if candidates else None
            ref = g.links[bid]['reference'] if bid else None
            if not ref:
                binding = g.mapping['bindings'].get(bid, {})
                ref = table.missing('point-missing|' + mid + '|' + g.cutoff, binding.get('period', {'instant': g.cutoff}),
                    binding.get('state', 'input_pending'), binding.get('basis', '截止日前没有已核定的时点绑定。'),
                    unit=fact['unit'], currency=fact['currency'])
            values = {'point': {g.cutoff: ref}}
        elif mid in RATIOS:
            native = {end: ref for (m, v, start, end, variant), ref in series.items()
                      if (m, v, variant) == (mid, version, 'original')
                      and any(p['start'] == start and p['end'] == end for p in periods)}
            values = ratio_values(table, modes, periods, mid, version, native, item['views'])
            values = {v: values[v] for v in item['views']}
        else:
            values = {v: modes[mid, version][v] for v in item['views']}
        rows.append(dict(id=mid + '|' + version, metric=mid, version=version,
            label=LABELS.get(mid, fact.get('label', mid)) + (' · Normalized' if version == 'normalized' else ''),
            values=values, scale='1', unit_label=''))
    point_periods = [{'end': g.cutoff, 'label': '截至' + g.cutoff}]
    by_mode = {v: periods for v in ('period', 'ltm', 'yoy', 'ltm_yoy')}
    if any(t['views'] == ['point'] for t in request['targets']):
        by_mode['point'] = point_periods
    return {PAGE: rows}, periods or point_periods, by_mode


def slots(pages):
    """One stable economic output slot, regardless of how many pages reference it."""
    result = {}
    for rows in pages.values():
        for row in rows:
            for view, refs in row['values'].items():
                for end, ref in refs.items():
                    key = row['metric'], row['version'], view, end
                    old = result.setdefault(key, ref)
                    if old != ref:
                        raise ValueError('同一经济输出槽存在竞争结果：' + str(key))
    return result


def coverage(pages):
    return [dict(metric=m, version=v, view=w, end=e) for m, v, w, e in sorted(slots(pages))]
