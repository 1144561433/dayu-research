"""Target/view-specific Reported-to-Normalized bridge, calculated before rendering."""
from decimal import Decimal
from .model import addition, unique


def validate_bridges(metrics, bridges):
    if not isinstance(bridges, dict):
        raise ValueError('adjustment_bridges须显式映射Normalized输出及Reported基线')
    for target, reported in bridges.items():
        a, b = metrics.get(target), metrics.get(reported) if isinstance(reported, str) else None
        if (not a or not b or not target.startswith('normalized_') or reported.startswith('normalized_')
                or a['kind'] not in ('flow', 'stock') or a['unit'] != 'money'
                or any(a.get(k) != b.get(k) for k in ('kind', 'unit', 'currency', 'frequency'))):
            raise ValueError('调整摘要须绑定同量纲、币种和频率的Normalized金额及Reported基线')


def summarize(cell, reported, label):
    if cell.value is None or reported.value is None:
        return None
    if ((cell.unit, cell.currency) != (reported.unit, reported.currency)
            or any((cell.period or {}).get(k) != (reported.period or {}).get(k)
                   for k in ('instant', 'start', 'end'))):
        raise ValueError('调整摘要的Reported基线与实际输出期间/单位/币种不一致')
    net = addition(cell.value, reported.value.copy_negate())
    applied = Decimal(0)
    for amount in cell.effect_amounts.values():
        applied = addition(applied, amount)
    if applied != net or set(cell.effects) - cell.effect_amounts.keys():
        raise ValueError('调整摘要不能用回执加总代替实际目标贡献；净调整与输出差额不符')
    items = []
    for key, amount in sorted(cell.effect_amounts.items()):
        if amount == 0:
            continue
        records = [n['record'] for n in cell.notes if n.get('kind') == 'normalize' and n.get('effect_key') == key]
        decisions = [d for n in cell.normalization_reads for d in n['decisions'] if d.get('effect_key') == key]
        items.append({'effect_key': key, 'names': unique([r['item'] for r in records]) or (['按三年平均有效税率估算的税后口径差额'] if key == 'research_tax_rate_3y' else ['已核调整']),
                      'amount': str(amount), 'direction': '增加' if amount > 0 else '减少',
                      'reasons': unique([d['reason'] for d in decisions if d.get('reason')]),
                      'adjustment_ids': unique([d['id'] for d in decisions])})
    return {'reported_label': label, 'reported_value': str(reported.value),
            'net_adjustment': str(net), 'normalized_value': str(cell.value),
            'unit': cell.unit, 'currency': cell.currency, 'period': cell.period,
            'items': items, 'reported_inputs': reported.inputs,
            'has_adjustments': bool(items)}


def attach_bridge(engine, metric, result, *, end=None, mode='period', year=None):
    # A bridge belongs to a Normalized amount output, never to an ordinary ref alias.
    result.adjustment_summary = None
    baseline = engine.plan.get('adjustment_bridges', {}).get(metric)
    if baseline is None and metric.startswith('normalized_'):
        candidate = metric.removeprefix('normalized_')
        a, b = engine.metrics[metric], engine.metrics.get(candidate)
        if b and a['kind'] in ('flow', 'stock') and a['unit'] == 'money' and all(a.get(k) == b.get(k) for k in ('kind', 'unit', 'currency', 'frequency')):
            baseline = candidate
    if baseline is None or (year is None and mode not in ('period', 'ltm')):
        return
    reported = engine.annual_cell(baseline, year) if year is not None else engine.cell(baseline, end, mode)
    result.inputs = unique(result.inputs + reported.inputs)
    if metric == 'normalized_parent_net_income' and year is None and result.value is not None and reported.value is not None:
        group = engine.cell('group_net_income', end, mode)
        minority = engine.cell('noncontrolling_net_income', end, mode)
        if group.value is None or minority.value is None:
            issue = '原披露合并净利润与少数股东损益的同期勾稽输入不足'
        elif addition(group.value, minority.value.copy_negate()) != reported.value:
            issue = '原披露合并净利润减去少数股东损益，与原披露归母净利润存在差异'
        else:
            issue = None
        if issue:
            result.notes.append({'kind': 'fact_gap', 'text': issue + '。研究归母利润按两项输入计算，原披露至研究值的调整桥待核。',
                                 'reported_references': [group.reference, minority.reference, reported.reference]})
            return
    result.adjustment_summary = summarize(result, reported, engine.metrics[baseline]['label'])
