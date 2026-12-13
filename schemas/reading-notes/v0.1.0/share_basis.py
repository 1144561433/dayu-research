"""Read-only split conversion for an already selected financial record.

Source selection and evidence review remain governed by 财务数据读取.md.
This command neither selects a source nor writes financial data.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('share_notes_validator', HERE / 'validate.py')
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


def public_day(value, timezone='Asia/Shanghai'):
    zone = ZoneInfo(timezone)
    if len(value) == 10:
        return date.fromisoformat(value)
    instant = datetime.fromisoformat(value.upper().replace('Z', '+00:00'))
    if instant.utcoffset() is None:
        raise ValueError('来源发布时间缺少时区')
    return instant.astimezone(zone).date()


def _split_ratio(event):
    # JSON Schema integer accepts 25.0. Never truncate a fractional share count.
    counts = event['new_shares'], event['old_shares']
    if any(not (type(n) is int or (type(n) is float and n.is_integer())) or n <= 0 for n in counts):
        raise ValueError('拆合股比例须为正整数之比')
    return Fraction(int(counts[0]), int(counts[1]))


def convert_record(record, note, as_of, basis_date=None, timezone='Asia/Shanghai', *,
                   scale_conversion=None, expected_measure=None):
    """Apply share events in original units; an explicit scale is applied separately by the caller."""
    ZoneInfo(timezone)  # Validate even when all supplied dates have no time component.
    cutoff = date.fromisoformat(as_of)
    target = date.fromisoformat(basis_date or as_of)
    share = note['share_basis']
    start, end = (date.fromisoformat(share[k]) for k in ('coverage_start', 'coverage_end'))
    if target > cutoff:
        raise ValueError('目标股份口径日期晚于信息截止日')
    if not start <= target <= end:
        raise ValueError('目标日期超出已核拆股覆盖，不能宣称已统一至该日口径')
    if date.fromisoformat(share['known_by']) > cutoff:
        raise ValueError('拆股说明的必要证据不能确认在信息截止日前可用')
    period = record['context']['period']
    if period.get('instant'):
        if period.get('start') or period.get('end'):
            raise ValueError('记录同时给出期间与时点，须先核定实际适用范围')
        dates = [public_day(period['instant'], timezone)]
    elif period.get('start') and period.get('end'):
        dates = [date.fromisoformat(period[k]) for k in ('start', 'end')]
        if dates[0] > dates[1]:
            raise ValueError('记录实际期间起止倒置')
    else:
        raise ValueError('记录实际期间不完整，不能仅凭标签推定覆盖')
    if max(dates) > cutoff:
        raise ValueError('记录实际期间晚于信息截止日')
    if min(dates) < start or max(dates) > end:
        raise ValueError('记录实际期间超出已核事件覆盖')
    bindings = [b for b in share['bindings'] if b['record_id'] == record['id']]
    if len(bindings) != 1 or bindings[0]['reflected_event_ids'] is None:
        raise ValueError('记录股份口径未核定，不能推定尚未拆股或已反映全部拆股')
    binding = bindings[0]
    if expected_measure is not None and binding['measure'] != expected_measure:
        raise ValueError('股份附注的股数或每股口径与所选指标不符')
    if record['value']['kind'] != 'decimal':
        raise ValueError('非数值披露不能换算，保留原表达')
    if record['context']['unit'] is None:
        raise ValueError('原单位或数量级未知，不能换算')
    if scale_conversion is not None:
        if (not isinstance(scale_conversion, dict) or 'reported_scale' not in scale_conversion
                or scale_conversion['reported_scale'] != record['context']['scale']
                or not isinstance(scale_conversion.get('basis'), str) or not scale_conversion['basis'].strip()):
            raise ValueError('数量级换算须匹配原scale并提供明确依据')
        try:
            scale = Decimal(str(scale_conversion.get('factor')))
        except InvalidOperation as exc:
            raise ValueError('数量级换算因子须为有限正数') from exc
        if not scale.is_finite() or scale <= 0:
            raise ValueError('数量级换算因子须为有限正数')
    elif record['context']['scale'] is None:
        raise ValueError('原单位或数量级未知，不能换算')
    events = {e['id']: e for e in share['events']}
    reflected = set(binding['reflected_event_ids'])
    wanted = {eid for eid, e in events.items() if date.fromisoformat(e['effective_date']) <= target}
    factor = Fraction(1)
    for eid in wanted - reflected:
        factor *= _split_ratio(events[eid])
    for eid in reflected - wanted:
        factor /= _split_ratio(events[eid])
    if binding['measure'] == 'per_share':
        factor = 1 / factor
    exact = Fraction(record['value']['decimal']) * factor
    with localcontext() as ctx:
        ctx.prec = max(50, len(str(abs(exact.numerator))) + len(str(exact.denominator)) + 10)
        decimal = format(Decimal(exact.numerator) / Decimal(exact.denominator), 'f')
    unchanged = factor == 1
    result = {
        'record_id': record['id'], 'note_id': note['id'], 'security_id': share['security_id'],
        'information_cutoff': as_of, 'information_timezone': timezone,
        'share_basis_date': target.isoformat(),
        'original_value': record['value'], 'context': record['context'],
        'origin': record['origin'] if unchanged else 'derived',
        'decimal': record['value']['decimal'] if unchanged else decimal,
        'factor': {'numerator': str(factor.numerator), 'denominator': str(factor.denominator)},
        'exact_result': {'numerator': str(exact.numerator), 'denominator': str(exact.denominator)},
        'decimal_rounded': False if unchanged else Fraction(decimal) != exact,
        'added_event_ids': sorted(wanted - reflected),
        'reversed_event_ids': sorted(reflected - wanted),
        'unit_handling': '原单位和scale保持；单位换算另行处理，不增加原披露精度',
    }
    if scale_conversion is not None:
        result['scale_conversion'] = dict(scale_conversion)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('notes', type=Path)
    parser.add_argument('--data-files', nargs='+', type=Path, required=True)
    parser.add_argument('--reported-source-ids', nargs='*', default=None,
                        help='独立核定的原披露覆盖 ID；省略表示全部输入')
    parser.add_argument('--record-id', required=True)
    parser.add_argument('--as-of', required=True, help='信息截止日 YYYY-MM-DD')
    parser.add_argument('--timezone', default='Asia/Shanghai', help='信息截止日的 IANA 时区；默认 Asia/Shanghai')
    parser.add_argument('--basis-date', help='目标股份口径日期；默认信息截止日')
    args = parser.parse_args(argv)
    try:
        note_bytes = args.notes.read_bytes()
        notes = validator.financial.loads_json(note_bytes)
        snapshots = [(str(path), path.read_bytes()) for path in args.data_files]
        bundles = [(path, validator.financial.loads_json(content))
                   for path, content in snapshots]
        hashes = {path: hashlib.sha256(content).hexdigest() for path, content in snapshots}
        errors = validator.validate_bound_bundles(
            notes, bundles, hashes, reported_source_ids=args.reported_source_ids)
        if errors:
            raise ValueError('\n'.join(errors))
        source_hashes = {packet['source']['id']: hashes[path] for path, packet in bundles}
        selected = None
        for _, packet in bundles:
            for record in packet['records']:
                if record['id'] == args.record_id:
                    selected = record, packet['source']
        if selected is None:
            raise ValueError('未找到所选记录')
        record, source = selected
        published = source['published_at']
        if published is None:
            published = next((x['public_by'] for x in notes['source_availability']
                              if x['source_id'] == source['id']), None)
        if published is None or public_day(published, args.timezone) > date.fromisoformat(args.as_of):
            raise ValueError('所选来源不能确认在信息截止日前公开')
        matched = [n for n in notes['notes'] if 'share_basis' in n and args.record_id in n['record_ids']]
        if len(matched) != 1:
            raise ValueError('缺少唯一适用的结构化股份口径说明')
        result = convert_record(record, matched[0], args.as_of, args.basis_date, args.timezone)
        if args.notes.read_bytes() != note_bytes:
            raise ValueError('读取附注在计算期间变化，请重读受影响输入')
        if any(Path(path).read_bytes() != content for path, content in snapshots):
            raise ValueError('校验后数据输入变化，请重读受影响输入')
        result['source'] = source
        result['notes_sha256'] = hashlib.sha256(note_bytes).hexdigest()
        result['source_sha256'] = source_hashes[source['id']]
    except (OSError, ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        print(f'无法统一股份口径：{exc}', file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
