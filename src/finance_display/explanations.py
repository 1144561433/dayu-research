"""Carrier-independent numeric formulas and evidence-linked short explanations."""
from decimal import Decimal
from types import SimpleNamespace
from .model import unique, precision_context, REASONS

LIMITATION_KINDS = {'retained_effect', 'fact_gap', 'carry_forward', 'original_share_basis', 'reading_limitation', 'basis_change', 'weighted_share_denominator', 'reported_growth'}


def numeric_formula(cell, formats=None):
    if not cell.calculation:
        return cell.formula
    values = []
    def collect(item):
        values.append(item)
        for operand in (item.get('calculation') or {}).get('operands', []):
            collect(operand)
    collect({'value': str(cell.value) if cell.value is not None else None,
             'unit': cell.unit, 'currency': cell.currency, 'calculation': cell.calculation})
    # Use one unit per dimension throughout an equation. Named rows and their
    # drilldowns share the same configured multiplier regardless of cell value.
    scales = {unit: Decimal(1) for unit in ('money','shares','number')}
    unit_names = {}
    assigned = set()
    for item in [{'reference':cell.reference, 'unit':cell.unit, 'currency':cell.currency}, *values]:
        unit = item.get('unit')
        if unit not in scales or unit in assigned:
            continue
        specs = formats or {}
        dimension = unit + (':' + (item.get('currency') or '') if unit == 'money' else '')
        spec = specs.get((item.get('reference') or '').split('|')[0]) or specs.get('@'+dimension)
        if spec:
            scales[unit] = Decimal(spec['display_scale'])
            assigned.add(unit)
            unit_names[unit] = spec.get('display_unit')
    # A per-share equation uses equal money and share multipliers so its
    # displayed quotient remains in currency per individual share.
    if cell.unit == 'per_share' and cell.calculation['operation'] == 'ratio':
        scales['shares'] = scales['money']
    def number(value, unit=None):
        if value is None:
            return '缺失'
        with precision_context(value, scales.get(unit, 1)):
            v = Decimal(value) / scales.get(unit, 1)
        # Formatting only: exact source/operand digits are never replaced by a rounded input.
        text = format(v, ',f')
        return text.rstrip('0').rstrip('.') if '.' in text else text
    def expression(step):
        args = [('(' + expression(v['calculation']) + ')') if v.get('calculation') else number(v['value'], v['unit'])
                for v in step['operands']]
        op = step['operation']
        if op == 'reference':
            return '引用' + step['operands'][0]['label'] + ' ' + args[0]
        if op == 'sum':
            parts = []
            for a, w, operand in zip(args, step['weights'], step['operands']):
                weight = Decimal(w)
                if not operand.get('calculation') and operand['value'] is not None and Decimal(operand['value']) < 0:
                    a = number(str(Decimal(operand['value']).copy_abs()), operand['unit'])
                    weight = weight.copy_negate()
                term = a if abs(weight) == 1 else f'{a} × {number(str(abs(weight)))}'
                parts.append(('− ' if weight < 0 else '+ ' if parts else '') + term)
            return ' '.join(parts)
        if op == 'ratio':
            return f'{args[0]} ÷ {args[1]}'
        if op == 'cagr':
            return f'({args[0]} ÷ {args[1]}) ^ (1/{step["years"]}) − 1'
        if op == 'growth':
            denominator = f'|{args[1]}|' if step['denominator'] == 'absolute' else args[1]
            return f'({args[0]} − {args[1]}) ÷ {denominator}'
        if op == 'after_tax':
            return f'{args[0]} × (1 − {args[1]})'
        if op == 'scale':
            return f'{args[0]} ÷ {step["divisor"]}' if 'divisor' in step else f'{args[0]} × {step["factor"]}'
        raise ValueError('运算表达缺少实际操作：' + op)
    units = []
    for unit, scale in scales.items():
        if any(v.get('unit') == unit for v in values):
            if unit == 'number':
                if unit_names.get(unit):
                    units.append(unit_names[unit])
                continue
            base = '股' if unit == 'shares' else '/'.join(unique([{'CNY':'元人民币','USD':'美元','HKD':'港元','EUR':'欧元','JPY':'日元'}.get(v.get('currency'), v.get('currency') or '货币') for v in values if v.get('unit') == unit]))
            units.append({Decimal(1):'',Decimal(1000):'千',Decimal(10000):'万',Decimal(1000000):'百万',Decimal(100000000):'亿'}.get(scale, str(scale)+' × ') + base)
    if any(v.get('unit') == 'ratio' for v in values):
        units.append('比率以小数代入')
    result = ('不可计算（' + REASONS.get(cell.reason, cell.reason or '输入未齐') + '）'
              if cell.value is None else number(str(cell.value), cell.unit))
    formula = expression(cell.calculation)
    if cell.value is None or cell.calculation['operation'] != 'reference':
        formula += (' → ' if cell.value is None else ' = ') + result
    if cell.calculation.get('method') == 'direct_subtotal':
        formula += '\n可靠直接合计路径：' + cell.calculation['method_basis']
    return formula + ('\n运算单位：' + '；'.join(units) if units else '')


def format_cell_formula(item, formats):
    """Refresh numeric presentation only; retain the cell's facts and limitations."""
    if part := item.get('available'):
        if part.get('calculation'):
            part['formula'] = numeric_formula(SimpleNamespace(**{**part, 'reason': None, 'reference': part['metric']}), formats)
        label = part.get('component_label', part['label'])
        item['explanation']['formula'] = (item['label']+' · '+part['label']+'（'+part['scope']+
            '）。'+label+'的计算依据：'+part['formula'])
    elif item.get('calculation'):
        item['explanation']['formula'] = numeric_formula(SimpleNamespace(**item), formats)


def validate_explanations(plan, reader):
    specs = plan.get('limitation_explanations', {})
    if not isinstance(specs, dict):
        raise ValueError('限制短说明须按正式调整或读取附注ID配置')
    known = set(reader.adjustments) | {n['id'] for n in (reader.notes or {}).get('notes', [])}
    for key, item in specs.items():
        if (key not in known or not isinstance(item, dict) or set(item) != {'issue', 'treatment', 'impact'}
                or any(not isinstance(v, str) or not v.strip() for v in item.values())):
            raise ValueError('限制短说明须关联正式依据并写清缺项、当前处理及影响')
    return specs


TREATMENTS = {
    'applied': '这些事项已在相关计算步骤中按核定金额调整，最终计入金额见调整明细。',
    'partial': '这些事项只调整了已核金额，尚未量化的剩余影响仍保留。',
    'unavailable': '这些事项缺少可用调整金额，相关步骤保留原值。',
    'retained': '这些事项按已批准的研究判断保留原影响。',
    'omitted': '这些判断未用于本次计算，实际采用依据见展开说明。',
}


def validate_limitation_groups(plan, reader):
    """Executor-qualified summaries are local to one actual calculation target."""
    groups = plan.get('limitation_groups', {})
    if not isinstance(groups, dict):
        raise ValueError('限制分组须按实际计算引用配置')
    known = set(reader.adjustments) | {n['id'] for n in (reader.notes or {}).get('notes', [])}
    for target, entries in groups.items():
        if not isinstance(target, str) or len(target.split('|')) != 3 or not isinstance(entries, list):
            raise ValueError('限制分组须绑定指标、截止日和视图')
        seen = set()
        for entry in entries:
            if (not isinstance(entry, dict) or set(entry) != {'issue','impact','basis','evidence_ids'}
                    or any(not isinstance(entry[k], str) or not entry[k].strip() for k in ('issue','impact','basis'))):
                raise ValueError('限制分组须给出具体缺项、当前目标影响及归组依据')
            ids = entry['evidence_ids']
            if (not isinstance(ids, list) or not ids or any(not isinstance(k, str) or k not in known for k in ids)
                    or len(set(ids)) != len(ids) or seen.intersection(ids)):
                raise ValueError('限制分组须关联不重复的正式依据')
            seen.update(ids)
    return groups


def explanation_groups(items, specifications):
    def ids(item):
        return item.get('evidence_ids', []) + ([item['evidence_id']] if item.get('evidence_id') else [])
    groups, covered = [], set()
    actual = {k for item in items for k in ids(item)}
    for spec in specifications:
        selected = set(spec['evidence_ids'])
        if not selected <= actual or selected & covered:
            raise ValueError('限制分组依据未关联当前目标的实际限制或重复归组')
        matches = [item for item in items if selected.intersection(ids(item))]
        if any(not set(ids(item)) <= selected for item in matches):
            raise ValueError('同一不可分限制的依据须完整归组')
        groups.append({**spec, 'treatment':'\n'.join(unique([x['treatment'] for x in matches if x['treatment']])),
                       'treatments':unique([t for x in matches for t in x.get('treatments', [])])})
        covered.update(selected)
    for item in items:
        if covered.intersection(ids(item)):
            continue
        match = next((g for g in groups if not g.get('basis') and all(g[k] == item[k]
                     for k in ('issue','treatment','impact'))), None)
        if match is None:
            groups.append({k:item[k] for k in ('issue','treatment','impact')})
            match = groups[-1]
            match.update(evidence_ids=[], treatments=[])
        match['evidence_ids'] = unique(match['evidence_ids'] + ids(item))
        match['treatments'] = unique(match['treatments'] + item.get('treatments', []))
    return groups


def input_basis_details(trace):
    lines = []
    for arg in (trace or {}).get('operands', []):
        period = arg.get('period') or {}
        lines.append((arg.get('label') or arg.get('reference') or '输入')+' · '+
                     (period.get('end') or period.get('instant') or '期间未核')+
                     '：'+(arg.get('basis') or '口径未核定'))
    return lines


def explain(cell, summaries=None, qualified_groups=None, *, formats=None):
    supplement = cell.available
    formula = numeric_formula(cell, formats)
    if supplement:
        formula = (cell.label + ' · ' + supplement['label'] + '（' + supplement['scope'] + '）' +
                   '。已核部分的计算依据：' + supplement['formula'])
    items = []
    comparisons = []
    for n in cell.notes:
        if n.get('kind') == 'operation_comparability':
            from .operation_comparability import describe
            comparisons.append(describe(n))
            items.extend({'issue': text, 'treatment': '本次比较保留此限制。', 'impact': '', 'evidence_ids': []}
                         for text in n['remaining_limitations'])
            continue
        if n.get('kind') not in LIMITATION_KINDS:
            continue
        ids = unique([*n.get('adjustment_ids', []), *n.get('note_ids', []), *([n['note_id']] if n.get('note_id') else [])])
        matched = [dict(summaries[k], evidence_id=k) for k in ids if k in (summaries or {})]
        if matched:
            items += matched
            if all(k in (summaries or {}) for k in ids):
                continue
        text = n.get('text') or n.get('basis') or n.get('reason')
        if n.get('kind') == 'reported_growth':
            unavailable = n.get('calculation_unavailable', {})
            text = '采用公司原披露同比；本地计算未通过：'+(unavailable.get('detail') or unavailable.get('reason', '未记录原因'))
            text += '\n'+'\n'.join(input_basis_details(unavailable.get('calculation')))
        if not text:
            continue
        if n.get('kind') == 'retained_effect':
            names = unique([x['record']['item'] for x in cell.notes if x.get('kind') == 'normalize'
                            and x['record']['id'] in ids])
            items.append({'issue': '、'.join(names) + ('：' if names else '') + text,
                          'treatment': '按实际输入和已核范围保留数值；已应用金额见读取回执及计算追溯。',
                          'impact': '本值受上述未量化或未分配部分影响；具体差额及方向以原文依据为准。',
                          'evidence_ids': ids, 'full_text': text})
        else:
            items.append({'issue': text, 'treatment': '', 'impact': '', 'evidence_ids': ids})
    items = unique(items)
    treatments = {}
    for note in cell.normalization_reads:
        for decision in note['decisions']:
            treatments.setdefault(decision['id'], []).append(decision['treatment'])
    for item in items:
        ids = item.get('evidence_ids', []) + ([item['evidence_id']] if item.get('evidence_id') else [])
        actual = unique([state for key in ids for state in treatments.get(key, [])])
        if actual:
            item['treatments'] = actual
            # Keep full targets, periods and amounts in the existing read receipts.
            item['treatment'] = '\n'.join(TREATMENTS[t] for t in actual)
    groups = explanation_groups(items, (qualified_groups or {}).get(cell.reference, []))
    labels = {'applied':'已调整','partial':'仅调整已核部分','unavailable':'暂未调整',
              'retained':'研究保留','omitted':'未采用'}
    limitations = unique([i['issue'] + ('（'+'、'.join(labels[t] for t in i['treatments'])+'）'
                          if i.get('treatments') else '') for i in groups])
    if supplement:
        limitations = unique([supplement['label']+'：'+supplement['scope'], *supplement['unresolved'], *limitations])
    elif cell.value is None:
        limitations = unique([cell.detail or cell.reason or '必要输入不足', *limitations])
        if cell.reason == 'incomparable':
            limitations.extend(input_basis_details(cell.calculation))
            limitations.append('上述为实际输入口径；具体政策影响须见本轮逐科目评估及关联依据，标签差异本身不能证明不可比。')
    if not limitations:
        impact = '无'
    elif supplement and supplement['kind'] in ('lower_bound', 'upper_bound'):
        impact = '完整值' + ('不低于' if supplement['kind'] == 'lower_bound' else '不高于') + '所示界限；差额尚未确定。'
    elif supplement:
        impact = '仅列所示已核范围；' + '、'.join(supplement['unresolved']) + '尚未解决。完整目标与所示值的差额及方向未知。'
    elif cell.reason == 'incomparable':
        impact = '本项未通过可比性核定；需区分真实影响、可选比较列与尚未完成的影响评估，不能据此认定金额缺失。'
    elif cell.value is None and not supplement:
        impact = '上述必要输入未满足，暂不能计算本项结果。'
    else:
        impact = '\n'.join(unique([i['impact'] for i in groups if i['impact']])) or '本值按所列期间与口径使用；具体限制见对应输入。'
    return {'formula': formula or '必要输入不足，尚未形成可计算结果',
            'limitation': '\n'.join(limitations) or '无', 'impact': impact, 'items': items, 'groups': groups,
            **({'comparability': '\n\n'.join(unique(comparisons))} if comparisons else {})}
