"""Period diluted shares and explicit research denominators; never additive flows."""
from copy import deepcopy
from datetime import date
from .model import missing, total, precision_context, rounding_note, calculation_step, rejected_input


def days(period):
    return (date.fromisoformat(period['end']) - date.fromisoformat(period['start'])).days + 1


def checked(cell):
    result = deepcopy(cell)
    if result.value is None:
        return result
    conversions = [n['conversion'] for n in result.notes if n.get('kind') == 'share_conversion']
    identities = {(c['security_id'], c['share_basis_date']) for c in conversions}
    if (not conversions or len(identities) != 1
            or any(n.get('kind') == 'original_share_basis' for n in result.notes)):
        return rejected_input(cell, 'share_basis_gap', '研究分母须有已核股份类别及统一口径日期')
    elif result.value <= 0:
        reason = 'zero_denominator' if result.value == 0 else 'negative_denominator'
        return rejected_input(cell, reason, '稀释加权平均股数非正，须核查实际输入：' + str(result.value))
    return result


def weighted(cells, weights, divisor, period, formula):
    cells = [checked(c) for c in cells]
    result = total(cells, formula, weights, deduplicate=False)
    result.unit, result.currency, result.period = 'shares', None, dict(period)
    identities = {(n['conversion']['security_id'], n['conversion']['share_basis_date'])
                  for c in cells for n in c.notes if n.get('kind') == 'share_conversion'}
    if not result.reason and (len({c.basis for c in cells}) != 1 or len(identities) != 1):
        result.value, result.reason, result.detail = None, 'incomparable', '股数输入的股份类别、目标口径或实际范围不一致'
    calculation_step(result, 'scale', [result], divisor=str(divisor), factor_label='实际期间天数')
    if not result.reason:
        with precision_context(result.value, divisor) as context:
            result.value /= divisor
            rounding_note(result, context)
    return checked(result)


def evaluate(engine, expression, owner, period, mode):
    metric = expression.get('metric')
    source, target = engine.metrics.get(metric), engine.metrics[owner]
    if (set(expression) != {'op', 'metric'} or not source or 'bindings' not in source
            or any(m['kind'] != 'number' or m['unit'] != 'shares' or m.get('currency') is not None
                   for m in (source, target)) or source['frequency'] != target['frequency']
            or mode not in ('period', 'ltm')):
        raise ValueError('weighted_share_denominator须引用同频率期间稀释股数直接输入，使用period/ltm视图')
    if mode == 'ltm':
        periods = engine.window_periods(owner, period, 1)
        if periods is None:
            return missing('incomplete_window', '缺少完整连续LTM期间股数窗口', unit='shares')
        cells = [engine.cell(owner, p['end']) for p in periods]
        weights = [days(p) for p in periods]
        result = weighted(cells, weights, sum(weights),
                          {'start': periods[0]['start'], 'end': period['end'], 'label': 'LTM', 'window_years': 1},
                          'Σ（各实际期间稀释加权平均股数×期间天数）÷LTM总天数')
        result.notes.append({'kind': 'weighted_share_denominator', 'method': 'ltm_day_weighted',
                             'period_ids': [p['id'] for p in periods], 'days': weights,
                             'text': '按实际期间天数形成的研究分母，不是公司直接披露的LTM股数'})
        return result

    binding = source['bindings'].get(period['id'], {})
    # A qualified no-candidate binding is an observation about this lookup,
    # not an unfinished financial input needed by the annual backsolve. Do not
    # create an unused failed graph node before selecting the actual operands.
    unmatched_q4 = (source['frequency'] == 'Q' and period['slot'] == 4
                    and binding.get('reason') == 'unmapped'
                    and binding.get('gap_kind') == 'no_period_record'
                    and str(period['year']) in source.get('annual_bindings', {}))
    direct = (missing('unmapped', binding['detail'], unit='shares') if unmatched_q4
              else engine.ref(metric, period, 'period'))
    if not (source['frequency'] == 'Q' and period['slot'] == 4
            and (unmatched_q4 or direct.reason in ('missing', 'not_separately_disclosed'))
            and binding.get('reason') == direct.reason
            and str(period['year']) in source.get('annual_bindings', {})):
        return checked(direct)

    periods = engine.window_periods(metric, period, 1)
    if periods is None or any(p['year'] != period['year'] for p in periods):
        return missing('incomplete_window', 'Q4倒算缺少同财年完整四季日历', unit='shares')
    annual = engine.annual_cell(metric, period['year'])
    if annual.value is None:
        return annual
    if any(annual.period.get(k) != v for k, v in
           {'start': periods[0]['start'], 'end': period['end']}.items()):
        return missing('incomparable', '全年股数实际期间未覆盖同财年四季', unit='shares')
    cells = [annual] + [engine.ref(metric, p, 'period') for p in periods[:3]]
    weights = [days(annual.period)] + [-days(p) for p in periods[:3]]
    result = weighted(cells, weights, days(period), {k: period[k] for k in ('label', 'start', 'end')},
                      '（全年稀释加权平均股数×全年天数－Σ（前三季稀释加权平均股数×各季天数））÷Q4天数')
    result.notes.append({'kind': 'reading_limitation', 'method': 'q4_share_backsolve',
                         'period_ids': [p['id'] for p in periods], 'days': [days(p) for p in periods],
                         'direct_gap': direct.detail,
                         'text': 'Q4股数以全年分母为锚按实际天数倒算，属于研究值；可能吸收全年与各季稀释计算差异，不冒称公司披露或精确还原的Q4分母'})
    return result
