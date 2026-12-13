"""Typed, target-local Normalize read receipts shared by all output carriers."""
from pathlib import Path
import json
from jsonschema import Draft202012Validator, FormatChecker
from .model import decimal, addition, product, parent_profit_formula, REASONS

SCHEMA_PATH = Path(__file__).resolve().parents[2] / 'schemas/normalize/v0.2.0/read-result.schema.json'
SCHEMA = json.loads(SCHEMA_PATH.read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
TRANSFER_VALIDATOR = Draft202012Validator(SCHEMA['$defs']['controlled_transfer'])


def decision_result(record, treatment, *, effect_key=None, applied_delta=None, reason=None):
    execution = record.get('execution')
    return {
        'id': record['id'],
        'category': ('adjust_' if record['adjust'] else 'retain_') + record['fact_status'],
        'treatment': treatment, 'effect_key': effect_key, 'applied_delta': applied_delta,
        'reason': reason if reason is not None else record['note'],
        'limitation': ((execution['detail'] if execution else record['note'])
                       if record['fact_status'] == 'gap' and treatment != 'omitted' else None),
        'source_ids': list(dict.fromkeys(s['source_id'] for s in record['sources'])),
    }


def validate_read_result(result):
    errors = list(VALIDATOR.iter_errors(result))
    if errors:
        raise ValueError('Normalize读取结果契约不符：' + errors[0].json_path + ': ' + errors[0].message)
    ids, keys, value = set(), set(), decimal(result['base_value'])
    for item in result['decisions']:
        if item['id'] in ids:
            raise ValueError('Normalize读取结果含重复判断')
        ids.add(item['id'])
        if item['effect_key'] is not None:
            if item['effect_key'] in keys:
                raise ValueError('Normalize读取结果含重复经济影响')
            keys.add(item['effect_key'])
        if item['applied_delta'] is not None:
            value = addition(value, item['applied_delta'])
    if value != decimal(result['result_value']):
        raise ValueError('Normalize读取结果与实际应用金额不一致')


def validate_calculation_receipts(calculation):
    """Use the same read contract at storage and every carrier boundary."""
    if calculation.get('review_contract', 1) >= 3:
        validate_operand_references(calculation)
    notes = list(calculation.get('notes', {}).values())
    decisions = {}
    for note in notes:
        if note.get('kind') == 'normalize_read':
            validate_read_result(note)
            for item in note['decisions']:
                key = (note['target_record_id'], item['id'])
                decisions.setdefault(key, []).append(item)
    for note in notes:
        if note.get('kind') != 'normalize_chain':
            continue
        seen = set()
        for control in note.get('target_controls', []):
            TRANSFER_VALIDATOR.validate(control)
            key = (control['component'], control['effect_key'])
            candidates = decisions.get((control['target_record_id'], control['adjustment_id']), [])
            if (key in seen or control['component'] not in note['components'] or not any(
                    d['effect_key'] == control['effect_key'] and d['treatment'] == control['treatment']
                    and d['applied_delta'] == control['target_applied_delta'] for d in candidates)):
                raise ValueError('合计承接与本目标正式读取回执不一致或重复')
            seen.add(key)
            if product(control['known_component_impact'], note['components'][control['component']]) != decimal(control['untransferred_impact']):
                raise ValueError('未传递金额与实际组成方向不一致')
    cells = list(calculation.get('calculations', {}).values())
    cells += [cell for row in calculation.get('rows', []) for values in row.get('values', {}).values() for cell in values]
    for cell in cells:
        explanation = cell.get('explanation', {})
        items = explanation.get('items', [])
        actual_states = {}
        for key in (cell.get('notes', []) if any('treatments' in i for i in items) else []):
            note = calculation.get('notes', {}).get(key, {})
            if note.get('kind') == 'normalize_read':
                for decision in note['decisions']:
                    actual_states.setdefault(decision['id'], set()).add(decision['treatment'])
        for item in items:
            if 'treatments' not in item:
                continue
            ids = item.get('evidence_ids', []) + ([item['evidence_id']] if item.get('evidence_id') else [])
            actual = {state for key in ids for state in actual_states.get(key, set())}
            if set(item['treatments']) != actual:
                raise ValueError('限制短说明与当前输入目标的实际处理不一致')
        for group in explanation.get('groups', []):
            ids = set(group.get('evidence_ids', []))
            matched = [i for i in items if ids.intersection(i.get('evidence_ids', [])
                       + ([i['evidence_id']] if i.get('evidence_id') else []))]
            if ids and (not ids <= {k for i in matched for k in i.get('evidence_ids', [])
                                   + ([i['evidence_id']] if i.get('evidence_id') else [])}
                        # Overlapping items can contain additional evidence outside this group.
                        or set(group.get('treatments', [])) != {t for k in ids for t in actual_states.get(k, set())}):
                raise ValueError('限制分组与实际事项及处理状态不一致')
        if cell['value'] is None:
            if cell.get('reason') not in REASONS:
                raise ValueError('不可用结果须保留具体原因')
        elif cell.get('reason') is not None:
            raise ValueError('可用数值的限制须以批注表达，不能同时标为缺失')
        else:
            decimal(cell['value'])

def validate_operand_references(report):
    pool = report['calculations']
    plan = report.get('calculation_plan', {})
    metrics = {m['id']: m for m in plan.get('metrics', [])}

    def check(trace, expected=()):
        operands = (trace or {}).get('operands', [])
        for i, operand in enumerate(operands):
            key = operand['reference']
            if key is None:
                if 'result_part' in operand:
                    raise ValueError('已核部分须引用上游命名结果')
                check(operand.get('calculation'))
                continue
            target = pool.get(key)
            snapshot = target
            if operand.get('result_part') == 'available':
                part = (target or {}).get('available') or {}
                if part.get('kind') != 'known_part' or not part.get('component_basis'):
                    raise ValueError('算式引用的已核组成不存在：' + key)
                snapshot = {**part, 'reason':None, 'basis':part['component_basis']}
            if (target is None or target.get('reference') != key or 'calculation' in operand
                    or operand['source_ids'] or any(operand.get(k) != snapshot.get(k)
                    for k in ('value', 'reason', 'unit', 'currency', 'period', 'basis'))):
                raise ValueError('算式引用与实际结果的金额、状态、期间或口径不符：' + key)
            if i < len(expected) and expected[i].get('op') == 'ref' and key.split('|')[0] != expected[i]['metric']:
                raise ValueError('算式引用与指标定义的直接输入不符：' + key)

    for key, cell in pool.items():
        mid, end, mode = key.split('|', 2)
        base_mode, separator, qualifier = mode.partition(':')
        metric = metrics.get(mid, {})
        operation = metric.get('expression', {})
        if base_mode == 'ltm' and metric.get('kind') == 'flow':
            operation = metric.get('ltm_expression', {}).get('expression', {})
        elif base_mode == 'annual':
            operation = metric.get('annual_expressions', {}).get(end, {}).get('expression', {})
        if (mid not in ('normalized_group_net_income', 'normalized_parent_net_income') and
                (metric.get('operation_inputs') or mid.removeprefix('normalized_') in plan.get('presentation_schedule', {}))):
            operation = {}
        trace = cell.get('calculation')
        expected = ()
        if trace and trace['operation'] == 'reference':
            args = trace['operands']
            if len(args) != 1 or not args[0]['reference'] or args[0]['reference'] == key:
                raise ValueError('纯引用须指向一个独立的已算结果：' + key)
            ref = args[0]['reference'].split('|', 2)
            if cell['value'] != args[0]['value'] or cell.get('reason') != args[0]['reason']:
                raise ValueError('纯引用的数值和状态须与上游一致：' + key)
            if (operation.get('op') == 'ref' and ref[0] != operation['metric']
                    and not (base_mode == 'ltm' and ref[0] == mid and ref[2].split(':')[0] == 'annual')):
                raise ValueError('纯引用与声明的上游指标不一致：' + key)
            if base_mode in ('period', 'annual') and operation.get('op') == 'ref' and ref[1:] != [end, mode]:
                raise ValueError('纯引用与声明的上游期间不一致：' + key)
        if (mid == 'normalized_parent_net_income' and base_mode == 'ltm' and not operation
                and metric.get('expression') == parent_profit_formula()
                and (cell.get('period') or {}).get('window_years') == 1):
            frequency = metric['frequency']
            count = 4 if frequency == 'Q' else 2
            periods = [p for p in plan['calendars'][frequency] if cell['period']['start'] <= p['end'] <= end]
            period_mode = 'period' + separator + qualifier
            references = ['|'.join((mid, p['end'], period_mode)) for p in periods]
            if (len(periods) != count or periods[0]['start'] != cell['period']['start'] or periods[-1]['end'] != end
                    or not trace or trace['operation'] != 'sum' or trace.get('weights') != ['1'] * count
                    or [item['reference'] for item in trace['operands']] != references):
                raise ValueError('研究归母净利润LTM须引用本窗口连续、同口径的各期归母净利润：'+key)
        if mid == 'normalized_parent_net_income' and base_mode == 'period' and operation == parent_profit_formula():
            if not trace or trace.get('operation') != 'sum' or trace.get('weights') != ['1', '-1'] or len(trace['operands']) != 2:
                raise ValueError('研究归母净利润须保留两项有符号的直接输入：'+key)
            for arg, item in zip(operation['args'], trace['operands']):
                if item['reference'] != '|'.join((arg['metric'], end, mode)) and not (
                        item['reference'] is None and item['reason'] == 'incomparable' and item['value'] is None):
                    raise ValueError('研究归母净利润须引用同期间合并研究净利润和原披露少数股东损益：'+key)
            if cell['value'] is not None:
                group, minority = (decimal(item['value']) for item in trace['operands'])
                if addition(group, minority.copy_negate()) != decimal(cell['value']):
                    raise ValueError('研究归母净利润与归属公式不符：'+key)
        if mid == 'normalized_group_net_income' and base_mode == 'period' and operation.get('op') == 'after_tax' and cell['value'] is not None:
            if not trace or trace.get('operation') != 'after_tax' or len(trace['operands']) != 2:
                raise ValueError('研究合并净利润须保留实际税前金额和三年税率：'+key)
            profit, tax = [decimal(arg['value']) for arg in trace['operands']]
            if product(profit, addition(1, tax.copy_negate())) != decimal(cell['value']):
                raise ValueError('研究合并净利润与税后公式不符：'+key)
        if (base_mode in ('ltm', 'period') and trace
                and (operation.get('op'), trace['operation']) in (
                    ('ratio', 'ratio'), ('add', 'sum'), ('subtract', 'sum'),
                    ('after_tax','after_tax'))):
            if operation['op'] == 'ratio' and trace.get('denominator_policy', 'positive') != operation.get('denominator_policy', 'positive'):
                raise ValueError('比率分母条件与指标定义不符：' + key)
            expected = ([operation['profit'], operation['tax_rate']] if operation['op'] == 'after_tax'
                        else operation['args'])
            if len(expected) != len(trace['operands']):
                raise ValueError('直接输入数目与实际算式不符：' + key)
            for arg, operand in zip(expected, trace['operands']):
                if arg.get('op') == 'ref':
                    ref = operand['reference']
                    if operand['value'] is None:
                        native = pool.get('|'.join((arg['metric'], end, mode)))
                        if not ref and native and native['value'] is None and native['reason'] == operand.get('reason'):
                            raise ValueError('缺失的直接输入须引用已有结果：' + key)
                        continue
                    wanted = (cell.get('period') or {})
                    period = operand.get('period') or {}
                    if operation['op'] == 'after_tax' and arg == operation['tax_rate']:
                        wrong_window = period.get('end') != end
                    elif 'instant' in period:
                        wrong_window = period['instant'] != end
                    else:
                        wrong_window = any(period.get(k) != wanted[k] for k in ('start', 'end') if k in wanted)
                    if not ref or ref.split('|')[1] != end or wrong_window:
                        raise ValueError('公式须引用实际同截止日的命名输入：' + key)
        check(trace, expected)
        check((cell.get('available') or {}).get('calculation'))
