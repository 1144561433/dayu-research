"""Executor assessments of one growth operation over existing named results.

An assessment qualifies a comparison, never a source value or an adjustment.
It does not change either operand's accounting basis or remove its limitations.
"""
from datetime import date


CONCLUSIONS = {'comparable': '经评估可比', 'incomparable': '经评估不可比',
               'pending': '影响评估未完成'}


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def validate_spec(spec):
    if (not isinstance(spec, dict)
            or set(spec) != {'current', 'prior', 'conclusion', 'basis', 'evidence', 'remaining_limitations'}
            or not nonempty(spec.get('conclusion')) or spec['conclusion'] not in CONCLUSIONS
            or not nonempty(spec.get('basis'))):
        raise ValueError('运算可比性须明确两端、结论、影响评估依据、证据及剩余限制')
    for field in ('evidence', 'remaining_limitations'):
        values = spec[field]
        if (not isinstance(values, list) or (field == 'evidence' and not values)
                or any(not nonempty(v) for v in values) or len(set(values)) != len(values)):
            raise ValueError('可比性证据须非空；剩余限制须逐项列明，无新增限制用空列表')
    for leg in ('current', 'prior'):
        operand = spec[leg]
        if (not isinstance(operand, dict) or set(operand) != {'reference', 'period', 'basis'}
                or not nonempty(operand['reference']) or not nonempty(operand['basis'])):
            raise ValueError('可比性两端须绑定已有命名结果、实际期间和原可比口径')
        period = operand['period']
        if (not isinstance(period, dict) or set(period) != {'start', 'end'}
                or any(not nonempty(period[k]) for k in ('start', 'end'))
                or date.fromisoformat(period['start']) > date.fromisoformat(period['end'])):
            raise ValueError('可比性两端须使用实际期间start/end')


def validate_plan(plan, metrics):
    assessments = plan.get('operation_comparability', {})
    if not isinstance(assessments, dict):
        raise ValueError('operation_comparability须按实际计算结果引用配置')
    for target, spec in assessments.items():
        parts = target.split('|') if isinstance(target, str) else []
        if len(parts) != 3 or parts[0] not in metrics or parts[2] not in ('yoy', 'ltm_yoy'):
            raise ValueError('运算可比性只适用已有指标的yoy或ltm_yoy结果')
        mid, end, mode = parts
        metric = metrics[mid]
        if (metric['kind'] in ('stock', 'shares')
                or metric.get('expression', {}).get('op') == 'year_over_year'
                or end not in {p['end'] for p in plan['calendars'][metric['frequency']]}):
            raise ValueError('运算可比性须对应期间指标及实际财历，不能再次计算同比行')
        validate_spec(spec)
        # Engine keys belong to the plan adapter, not the shared Cell contract.
        if any(len(spec[leg]['reference'].split('|')) != 3 for leg in ('current', 'prior')):
            raise ValueError('引擎可比性两端须使用三段命名结果引用')
        if (spec['current']['reference'].split('|')[:2] != [mid, end]
                or spec['prior']['reference'].split('|')[0] != mid):
            raise ValueError('可比性评估须对应本指标的实际两端，不能跨指标授权')


def validate_pair(spec, current, prior):
    validate_spec(spec)
    for leg, cell in (('current', current), ('prior', prior)):
        expected = spec[leg]
        if (cell.reference != expected['reference'] or cell.basis != expected['basis']
                or {k: (cell.period or {}).get(k) for k in ('start', 'end')} != expected['period']):
            raise ValueError('可比性评估与实际操作数不符，重新核定本次结果：' + leg)


def describe(note):
    def period(leg):
        p = note[leg]['period']
        return p['start'] + ' 至 ' + p['end']
    return (CONCLUSIONS[note['conclusion']] + '：' + note['basis']
            + '\n本期：' + period('current')
            + '\n比较期：' + period('prior')
            + '\n依据：' + '；'.join(note['evidence']))
