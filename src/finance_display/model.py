"""Auditable decimal values shared by calculations and output adapters."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, localcontext, Inexact, Context, ROUND_HALF_EVEN, DivisionByZero, Overflow
from typing import Any


def parent_profit_formula():
    return {'op': 'subtract', 'args': [{'op': 'ref', 'metric': 'normalized_group_net_income'},
                                       {'op': 'ref', 'metric': 'noncontrolling_net_income'}]}

REASONS = {
    'missing': '数据缺失', 'zero_denominator': '零分母',
    'negative_denominator': '负分母', 'zero_base': '零基数',
    'negative_base': '负基数', 'zero_endpoint': '零端点',
    'negative_endpoint': '负端点', 'incomparable': '口径不可比',
    'incomplete_window': '窗口不足', 'not_applicable': '不适用',
    'deferred': '口径待处理', 'normalize_gap': '调整依据不足',
    'share_basis_gap': '股份口径缺口', 'selection_conflict': '选值待定',
    'unmapped': '映射未完成', 'scope_pending': '适用范围待核定',
    'adjustment_pending': '调整应用未完成',
    'not_separately_disclosed': '本期未单列', 'non_numeric': '原文非数值', 'reported_range': '公司披露范围',
    'discontinued': '旧口径已停止披露',
}


def decimal(value):
    if isinstance(value, (bool, float)):
        raise ValueError('精确数值必须为十进制字符串或整数')
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError('无效十进制数') from exc
    if not number.is_finite():
        raise ValueError('非有限数值')
    return number


def precision_context(*values):
    numbers=[decimal(v) for v in values]
    digits=sum(len(n.as_tuple().digits) for n in numbers)
    span=max((n.adjusted() for n in numbers),default=0)-min((n.as_tuple().exponent for n in numbers),default=0)
    precision=max(50,digits+max(span,0)+10)
    if precision>10000:
        raise ValueError('数值超出支持精度范围，停止而非静默舍入')
    context=Context(prec=precision, rounding=ROUND_HALF_EVEN,
                    traps=[InvalidOperation, DivisionByZero, Overflow])
    return localcontext(context)


def product(a,b):
    with precision_context(a,b):
        return decimal(a)*decimal(b)


def addition(a,b):
    with precision_context(a,b):
        return decimal(a)+decimal(b)


def rounding_note(result, context):
    if context.flags[Inexact]:
        result.notes.append({'kind':'calculation_precision','text':'非终止小数/幂运算按十进制有效位计算；不表示原披露精度提高','precision':context.prec})


def unique(items):
    result = []
    for item in items:
        if item not in result:
            result.append(item)
    return result


@dataclass
class Cell:
    value: Decimal | None = None
    unit: str = 'money'
    currency: str | None = None
    reason: str | None = None
    detail: str = ''
    origin: str = 'derived'
    basis: str = ''
    formula: str = ''
    inputs: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)
    effects: list[str] = field(default_factory=list)
    effect_amounts: dict[str, Decimal] = field(default_factory=dict)
    period: dict[str, Any] | None = None
    comparison_period: dict[str, Any] | None = None
    available: dict[str, Any] | None = None
    adjustment_summary: dict[str, Any] | None = None
    calculation: dict[str, Any] | None = None
    reference: str | None = None
    label: str = ''

    @property
    def normalization_reads(self):
        """Target-local receipts; later formulas keep them as input provenance."""
        return [n for n in self.notes if n.get('kind') == 'normalize_read']

    def as_dict(self):
        return {**self.__dict__, 'effect_amounts': {k:str(v) for k,v in self.effect_amounts.items()}, 'value': None if self.value is None else str(self.value),
                'has_limitations': self.available is not None or any(n.get('kind') in ('retained_effect', 'fact_gap', 'carry_forward', 'original_share_basis', 'reading_limitation', 'basis_change', 'reported_growth')
                    or (n.get('kind') == 'operation_comparability' and bool(n['remaining_limitations'])) for n in self.notes),
                'reason_label': ('／'.join(unique([GAP_LABELS[n['cause']] for n in self.notes
                      if n.get('kind') == 'reading_gap' and n.get('cause') in GAP_LABELS]))
                      if self.reason == 'missing' else '') or REASONS.get(self.reason, self.reason)}


def missing(reason='missing', detail='', **kwargs):
    if reason not in REASONS:
        raise ValueError(f'未知缺失原因: {reason}')
    return Cell(reason=reason, detail=detail, **kwargs)


def rejected_input(cell, reason, detail):
    """Keep the actual operand trace when a formula cannot use its observation."""
    from copy import deepcopy
    result = deepcopy(cell)
    calculation_step(result, 'sum', [cell], weights=['1'])
    result.value, result.reason, result.detail = None, reason, detail
    return result


GAP_LABELS = {'unpublished':'正式数据未覆盖', 'no_period_record':'本期无匹配记录',
              'not_separately_disclosed':'本期未单列'}


def binding_gap(binding):
    result = configured_missing(binding['reason'], binding['detail'])
    if binding.get('gap_kind') in GAP_LABELS:
        result.notes.append({'kind':'reading_gap','cause':binding['gap_kind'],'text':binding['detail']})
    return result


def configured_missing(reason='missing', detail='', **kwargs):
    if reason == 'normalize_gap':
        raise ValueError('normalize_gap由正式读取核定；配置中尚未完成的调整使用adjustment_pending')
    return missing(reason, detail, **kwargs)


def combine(cells, formula, *, unit=None, currency=None, same_unit=True, deduplicate=False):
    """Propagate evidence and failures; never silently replace missing inputs."""
    if not cells:
        return missing(detail='没有输入', formula=formula, unit=unit or 'money')
    result = Cell(unit=unit or cells[0].unit,
                  currency=currency if currency is not None else cells[0].currency,
                  formula=formula, basis='|'.join(unique([c.basis for c in cells])),
                  inputs=unique([x for c in cells for x in c.inputs]),
                  sources=unique([x for c in cells for x in c.sources]),
                  notes=unique([x for c in cells for x in c.notes]),
                  effects=[x for c in cells for x in c.effects],
                  period=cells[0].period)
    failed = [c for c in cells if c.value is None]
    if failed:
        # A qualified amount can feed the supplemental formula. If another
        # operand has no usable amount at all, expose that actual blocker first.
        blocked = [c for c in failed if (c.available or {}).get('kind') != 'known_part']
        result.reason = (blocked or failed)[0].reason or 'missing'
        result.detail = '；'.join(unique([c.detail or REASONS.get(c.reason, '输入缺失') for c in failed]))
        return result
    if same_unit and len({(c.unit, c.currency) for c in cells}) != 1:
        result.reason, result.detail = 'incomparable', '输入单位或币种不同，未授权汇率转换'
    if deduplicate and len(set(result.effects)) != len(result.effects):
        result.reason, result.detail = 'adjustment_pending', '同一结果包含重复调整影响，须核定包含关系'
    result.effects = unique(result.effects)
    return result


def total(cells, formula='sum', weights=None, *, deduplicate=True):
    result = combine(cells, formula, deduplicate=deduplicate)
    weights = weights or [Decimal(1)] * len(cells)
    if len(weights) != len(cells):
        raise ValueError('权重与输入数量不符')
    calculation_step(result, 'sum', cells, weights=[str(w) for w in weights])
    if result.reason:
        return result
    unquantified={key for c in cells for key in c.effects if key not in c.effect_amounts}
    with precision_context(*[c.value for c in cells],*weights,
                           *[v for c in cells for v in c.effect_amounts.values()]) as ctx:
        result.value = sum((c.value * decimal(w) for c, w in zip(cells, weights)), Decimal(0))
        for c,w in zip(cells,weights):
            for key,amount in c.effect_amounts.items():
                result.effect_amounts[key]=result.effect_amounts.get(key,Decimal(0))+amount*decimal(w)
    result.effect_amounts={k:v for k,v in result.effect_amounts.items() if v!=0 and k not in unquantified}
    result.effects=unique(list(result.effect_amounts)+[k for k in result.effects if k in unquantified])
    return result


def scale_cell(cell, factor, formula):
    result = combine([cell], formula)
    calculation_step(result, 'scale', [cell], factor=str(factor))
    if not result.reason:
        result.value = product(cell.value, factor)
        result.effect_amounts = {k: product(v, factor) for k, v in cell.effect_amounts.items()}
    return result


def ratio(numerator, denominator, formula='ratio', unit='ratio', *, denominator_policy='positive'):
    if denominator_policy not in ('positive', 'nonzero') or (unit != 'ratio' and denominator_policy != 'positive'):
        raise ValueError('比率分母条件不合法')
    result = combine([numerator, denominator], formula, unit=unit, same_unit=False)
    calculation_step(result, 'ratio', [numerator, denominator], denominator_policy=denominator_policy)
    result.currency = numerator.currency if unit == 'per_share' else None
    if result.reason:
        return result
    if unit == 'per_share' and (numerator.unit != 'money' or denominator.unit != 'shares'):
        raise ValueError('每股指标须金额除以股数')
    if unit == 'per_share' and any(n.get('kind') == 'original_share_basis' for n in denominator.notes):
        result.reason, result.detail = 'share_basis_gap', '原披露股份补充值尚未统一，不能替代统一每股分母'
        return result
    if unit == 'ratio' and numerator.unit != denominator.unit:
        raise ValueError('比率分子分母量纲不一致')
    if numerator.currency != denominator.currency and denominator.unit != 'shares':
        result.reason, result.detail = 'incomparable', '分子分母币种不同'
    elif denominator.value == 0 or denominator.value < 0 and denominator_policy == 'positive':
        result.reason = 'zero_denominator' if denominator.value == 0 else 'negative_denominator'
        result.detail = '分母非正，不计算比率'
    else:
        with precision_context(numerator.value,denominator.value) as ctx:
            result.value = numerator.value / denominator.value
            rounding_note(result,ctx)
    return result


def growth(current, prior, *, years=None, denominator='positive', label='本指标', allow_basis_change=False,
           comparability=None):
    if allow_basis_change and years is None:
        raise ValueError('普通同比不可放宽口径一致性')
    if comparability is not None and years is not None:
        raise ValueError('逐运算可比性评估仅用于普通同比；长期运算遵循DR-14')
    if denominator not in ('positive', 'absolute', 'signed') or (years is not None and denominator != 'positive'):
        raise ValueError('增长分母约定无效；CAGR保持正端点规则')
    formula = ((f'（本期{label}－比较期{label}）÷'+('比较期绝对值' if denominator == 'absolute' else f'比较期{label}'))
               if years is None else f'（终点{label}÷起点{label}）^(1/{years})－1')
    result = combine([current, prior], formula, unit='ratio')
    calculation_step(result, 'cagr' if years is not None else 'growth', [current, prior],
                     **({'years': years} if years is not None else {'denominator': denominator}))
    result.currency = None
    result.comparison_period = prior.period
    if result.reason:
        return result
    if any(n.get('kind') == 'original_share_basis' for n in result.notes):
        result.reason, result.detail = 'share_basis_gap', '原披露股份补充值尚未统一，不能用于同比或CAGR'
        return result
    if comparability is not None:
        from copy import deepcopy
        from .operation_comparability import validate_pair
        validate_pair(comparability, current, prior)
        result.notes.append({'kind': 'operation_comparability', **deepcopy(comparability)})
        if comparability['conclusion'] != 'comparable':
            result.reason = 'scope_pending' if comparability['conclusion'] == 'pending' else 'incomparable'
            result.detail = comparability['basis']
            return result
    if current.basis != prior.basis and not allow_basis_change and comparability is None:
        result.reason, result.detail = 'incomparable', '起止值可比口径不同'
    elif years is not None and (current.value <= 0 or prior.value <= 0):
        nonpositive = [('终点', current.value), ('起点', prior.value)]
        result.reason = 'negative_endpoint' if any(v < 0 for _, v in nonpositive) else 'zero_endpoint'
        result.detail = '；'.join(f'{k}为{"零" if v == 0 else "负"}' for k, v in nonpositive if v <= 0)
    elif prior.value == 0 or (prior.value < 0 and denominator == 'positive'):
        result.reason = 'zero_base' if prior.value == 0 else 'negative_base'
        result.detail = '上年同期基数非正，不计算同比'
    else:
        if years is not None and years not in (3, 5, 10):
            raise ValueError('CAGR仅支持已确认的3/5/10年')
        with precision_context(current.value,prior.value) as ctx:
            result.value = ((current.value / prior.value) ** (Decimal(1) / years) - 1 if years is not None
                            else (current.value - prior.value) / (abs(prior.value) if denominator == 'absolute' else prior.value))
            rounding_note(result,ctx)
    return result


def calculation_step(result, operation, operands, **parameters):
    """Capture actual direct operands at the arithmetic site, before mutation.

    Named results link to the calculation pool. Only temporary expressions are
    nested, so a long dependency chain does not duplicate its transitive tree.
    """
    from copy import deepcopy
    if not operands:
        result.calculation = None
        return
    inputs = []
    for cell in operands:
        item = {'value': None if cell.value is None else str(cell.value),
                'unit': cell.unit, 'currency': cell.currency, 'period': deepcopy(cell.period), 'reason': cell.reason,
                'label': cell.label or cell.formula or '输入', 'reference': cell.reference, 'basis': cell.basis,
                'source_ids': [] if cell.reference or cell.calculation else [s for s in cell.inputs if s.startswith(('data_', 'adjustment_'))]}
        if not cell.reference and cell.calculation:
            item['calculation'] = deepcopy(cell.calculation)
        inputs.append(item)
    result.calculation = {'operation': operation, 'operands': inputs, **parameters}
    result.reference = None


def trace_correction(cell, amount, label):
    """Record a known signed correction; this helper performs no arithmetic."""
    adjustment = Cell(value=amount, unit=cell.unit, currency=cell.currency,
                      period=cell.period, label=label)
    calculation_step(cell, 'sum', [cell, adjustment], weights=['1', '1'])
