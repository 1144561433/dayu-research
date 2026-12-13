"""Check declared Normalize admission against exact candidates and approved scope.

This verifies consistency, not the truth of research, facts or user approval.
The review manifest is an audit input; it is not a source of reading judgments.
"""
import argparse
from datetime import date, datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
CLASSES = {
    'adjust_complete': (True, 'complete'),
    'retain_complete': (False, 'complete'),
    'adjust_gap': (True, 'gap'),
    'retain_gap': (False, 'gap'),
}


def _load_contract(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


NORMALIZE = _load_contract('_admission_normalize', HERE / 'normalize/v0.2.0/validate.py')
common = _load_contract('_normalize_admission_common', HERE / 'admission_common.py')
RAW = common.RAW
load_json, loads_json = common.load_json, common.loads_json
digest, raw_digest = common.digest, common.raw_digest
SCHEMA = load_json(HERE / 'normalize-admission/v1.0/schema.json')
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)


def _instant_day(value, zone):
    if len(value) == 10:
        return date.fromisoformat(value)
    instant = datetime.fromisoformat(value.upper().replace('Z', '+00:00'))
    if instant.utcoffset() is None:
        raise ValueError('Normalize 目标 Raw 时点缺少时区')
    return instant.astimezone(zone).date()


def check(package, raw_packets, review, *, reported_source_ids=None,
          raw_validation_session=None):
    """Return a receipt or raise; check the entire intended Normalize collection.

Extra review entries may be withheld. Every record being saved must have one
matching admissible, approved entry and confirmed exact Raw dependencies.
An optional ValidationSession reuses only same-operation Raw structure checks.
"""
    raw_packets = list(raw_packets)
    errors = NORMALIZE.validate_package(package)
    if errors:
        raise ValueError('Normalize 结构无效: ' + '; '.join(errors[:8]))
    errors = list(VALIDATOR.iter_errors(review))
    if errors:
        raise ValueError('Normalize 入库资格清单无效: ' + '; '.join(e.message for e in errors[:8]))
    try:
        zone = ZoneInfo(review['timezone'])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('Normalize 入库资格清单须使用有效 IANA 时区') from exc
    validate_raw = (RAW.validate_bundles if raw_validation_session is None
                    else raw_validation_session.validate_bundles)
    errors = validate_raw([(str(i), packet) for i, packet in enumerate(raw_packets)])
    if errors:
        raise ValueError('Raw 结构或身份无效: ' + '; '.join(errors[:8]))
    subject = package['subject']['id']
    if review['subject_id'] != subject or any(p['subject']['id'] != subject for p in raw_packets):
        raise ValueError('Normalize 入库资格主体不符')
    entries = {}
    for entry in review['records']:
        if entry['id'] in entries:
            raise ValueError('Normalize 入库资格条目重复: ' + entry['id'])
        dependencies = [d['record_id'] for d in entry['raw_dependencies']]
        if len(dependencies) != len(set(dependencies)):
            raise ValueError('Normalize 入库资格 Raw 依赖重复: ' + entry['id'])
        entries[entry['id']] = entry
    raw = {r['id']: (p, r) for p in raw_packets for r in p['records']}
    reported = set(reported_source_ids) if reported_source_ids is not None else None
    saved_ids = set()
    for record in package['records']:
        identity = record['id']
        saved_ids.add(identity)
        entry = entries.get(identity)
        if entry is None:
            raise ValueError('Normalize 记录缺入库资格核定: ' + identity)
        expected = CLASSES.get(entry['category'])
        if expected is None:
            raise ValueError('Normalize 未决或尚未形成的研究判断禁止入库: ' + identity)
        if expected != (record['adjust'], record['fact_status']):
            raise ValueError('Normalize 研究分类与实际保存判断不符: ' + identity)
        if not entry['approval_ref'] or not entry['approval_ref'].strip():
            raise ValueError('Normalize 记录缺实际适用的批准入口: ' + identity)
        if entry['record_sha256'] != digest(record):
            raise ValueError('Normalize 实际内容与获批核定版本不符: ' + identity)
        dependencies = {d['record_id']: d for d in entry['raw_dependencies']}
        if record['target_record_id'] not in dependencies:
            raise ValueError('Normalize 目标未列入 Raw 依赖核定: ' + identity)
        for target, dependency in dependencies.items():
            if dependency['status'] != 'confirmed':
                raise ValueError('Normalize 依赖取数待判断 Raw，禁止入库: ' + identity + '/' + target)
            if target not in raw:
                raise ValueError('Normalize 依赖未进入本次实际 Raw 集合: ' + identity + '/' + target)
            packet, value = raw[target]
            if dependency['record_sha256'] != raw_digest(packet, value):
                raise ValueError('Normalize Raw 依赖或来源与核定版本不符: ' + identity + '/' + target)
        packet, target = raw[record['target_record_id']]
        source = packet['source']
        if (target['origin'] != 'source' or RAW.is_non_company_source_type(source['source_type'])
                or (reported is not None and source['id'] not in reported)):
            raise ValueError('Normalize 目标不是已核定的公司原披露记录: ' + identity)
        target_period = target['context']['period']
        actual_period = record['period']
        if actual_period['basis'] == 'instant':
            matches = (bool(target_period.get('instant'))
                       and not target_period.get('start') and not target_period.get('end')
                       and actual_period['instant'] == _instant_day(target_period['instant'], zone).isoformat())
        else:
            matches = (not target_period.get('instant')
                       and all(actual_period.get(k) == target_period.get(k) for k in ('start', 'end')))
        if not matches:
            raise ValueError('Normalize 目标实际期间与判断不符: ' + identity)
    for identity in entries.keys() - saved_ids:
        entry = entries[identity]
        if entry['category'] not in CLASSES or not entry['approval_ref'] or not entry['record_sha256']:
            continue
        dependencies = entry['raw_dependencies']
        if dependencies and all(
                d['status'] == 'confirmed' and d['record_id'] in raw
                and d['record_sha256'] == raw_digest(*raw[d['record_id']]) for d in dependencies):
            raise ValueError('Normalize 计划保存的已批准判断漏存: ' + identity)
    return {'version': 1, 'review_sha256': digest(review),
            'normalize_sha256': digest(package),
            'reviewed_count': len(entries), 'admitted_count': len(package['records'])}


def bind_receipt(receipt, files):
    return {**receipt, 'files_sha256': digest(files)}


def verify_receipt(receipt, files, package):
    """Validate self-contained publication metadata; no audit-file reads."""
    fields = {'version', 'review_sha256', 'normalize_sha256', 'reviewed_count',
              'admitted_count', 'files_sha256'}
    if (not isinstance(receipt, dict) or set(receipt) != fields
            or type(receipt['version']) is not int or receipt['version'] != 1):
        raise ValueError('缺少有效 Normalize 入库资格发布凭证')
    for key in ('review_sha256', 'normalize_sha256', 'files_sha256'):
        if not isinstance(receipt[key], str) or not re.fullmatch('[0-9a-f]{64}', receipt[key]):
            raise ValueError('Normalize 入库资格凭证哈希无效')
    if any(type(receipt[k]) is not int or receipt[k] < 0 for k in ('reviewed_count', 'admitted_count')):
        raise ValueError('Normalize 入库资格凭证计数无效')
    if receipt['admitted_count'] > receipt['reviewed_count'] or receipt['files_sha256'] != digest(files):
        raise ValueError('Normalize 入库资格凭证与发布集合不符')
    if (not isinstance(package, dict) or not isinstance(package.get('records'), list)
            or receipt['normalize_sha256'] != digest(package)
            or receipt['admitted_count'] != len(package['records'])):
        raise ValueError('Normalize 入库资格凭证与实际判断内容或计数不符')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--normalize', required=True, type=Path)
    parser.add_argument('--raw', required=True, nargs='+', type=Path)
    parser.add_argument('--reported-source-ids', nargs='*', help='混合来源集合中独立核定的原披露来源 ID')
    parser.add_argument('--review', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        receipt = check(load_json(args.normalize), [load_json(p) for p in args.raw], load_json(args.review),
                        reported_source_ids=args.reported_source_ids)
    except (OSError, ValueError) as exc:
        print('Normalize 入库资格未通过: ' + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
