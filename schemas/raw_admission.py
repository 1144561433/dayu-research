"""Validate declared Raw admission against the complete actual saved collection.

The manifest is audit evidence, not a financial reading input. Passing verifies
consistency, not the truth of extraction, classification or user approval.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('raw_admission_common', HERE / 'admission_common.py')
common = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(common)
load_json, loads_json = common.load_json, common.loads_json
digest, raw_digest = common.digest, common.raw_digest
RAW = common.RAW
NOTES = common.load_contract('_raw_admission_notes', HERE / 'reading-notes/v0.1.0/validate.py')
SCHEMA = load_json(HERE / 'raw-admission/v1.0/schema.json')
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)
NOTES_SCHEMA = load_json(HERE / 'reading-notes/v0.1.0/schema.json')
NOTES_VALIDATOR = Draft202012Validator(NOTES_SCHEMA, format_checker=FormatChecker())
LIMITATIONS = {v for v in NOTES_SCHEMA['$defs']['note']['properties']['category']['enum'] if v is not None}


def _notes_index(package, subject):
    if package is None:
        return {}
    errors = list(NOTES_VALIDATOR.iter_errors(package))
    if errors:
        raise ValueError('Raw 使用限制附注结构无效: ' + '; '.join(e.message for e in errors[:8]))
    if package['subject']['id'] != subject:
        raise ValueError('Raw 使用限制附注主体不符')
    notes = {}
    for note in package['notes']:
        if note['id'] in notes:
            raise ValueError('Raw 使用限制附注 ID 重复: ' + note['id'])
        notes[note['id']] = note
    return notes


def reported_source_ids(packets, review):
    roles = review['source_roles']
    sources = {p['source']['id']: p for p in packets}
    if roles.keys() != sources.keys():
        raise ValueError('Raw 入库资格须独立核定完整来源角色集合')
    reported = []
    for sid, packet in sources.items():
        role = roles[sid]
        if role['source_sha256'] != common.raw_source_digest(packet):
            raise ValueError('Raw 来源角色与核定身份版本不符: ' + sid)
        if role['role'] == 'reported':
            if RAW.is_non_company_source_type(packet['source']['source_type']):
                raise ValueError('用户/第三方/派生来源不得核定为公司原披露: ' + sid)
            reported.append(sid)
    return sorted(reported)


def check(raw_packets, review, reading_notes=None, *, raw_validation_session=None):
    """Check admission; optionally reuse Raw structure checks within this operation."""
    packets = list(raw_packets)
    validate_raw = (RAW.validate_bundles if raw_validation_session is None
                    else raw_validation_session.validate_bundles)
    errors = validate_raw([(str(i), p) for i, p in enumerate(packets)])
    if errors:
        raise ValueError('Raw 结构或身份无效: ' + '; '.join(errors[:8]))
    errors = list(VALIDATOR.iter_errors(review))
    if errors:
        raise ValueError('Raw 入库资格清单无效: ' + '; '.join(e.message for e in errors[:8]))
    if any(p['subject']['id'] != review['subject_id'] for p in packets):
        raise ValueError('Raw 入库资格主体不符')
    reported = reported_source_ids(packets, review)
    notes = _notes_index(reading_notes, review['subject_id'])
    entries = {}
    for entry in review['records']:
        if entry['id'] in entries:
            raise ValueError('Raw 入库资格条目重复: ' + entry['id'])
        refs = [ref['note_id'] for ref in entry['limitations']]
        if len(refs) != len(set(refs)):
            raise ValueError('Raw 使用限制引用重复: ' + entry['id'])
        entries[entry['id']] = entry
    raw = {r['id']: (p, r) for p in packets for r in p['records']}
    known_by_record = {}
    for note in notes.values():
        if note['category'] in LIMITATIONS:
            for rid in note['record_ids']:
                known_by_record.setdefault(rid, set()).add(note['id'])
    for identity, (packet, record) in raw.items():
        entry = entries.get(identity)
        if entry is None:
            raise ValueError('Raw 记录缺入库资格核定: ' + identity)
        if entry['category'] == 'pending':
            raise ValueError('Raw 待判断事项禁止入库: ' + identity)
        if entry['disposition'] != 'save':
            raise ValueError('Raw 暂缓或排除记录禁止入库: ' + identity)
        if not entry['approval_ref']:
            raise ValueError('Raw 记录缺实际适用的批准入口: ' + identity)
        if entry['record_sha256'] != raw_digest(packet, record):
            raise ValueError('Raw 实际内容或来源与获批核定版本不符: ' + identity)
        refs = {ref['note_id']: ref for ref in entry['limitations']}
        # A declared record-specific limitation cannot disappear merely by
        # calling the same record uncontested. Source-level notes stay scoped.
        known = known_by_record.get(identity, set())
        if not known <= refs.keys():
            raise ValueError('Raw 已声明的逐记录使用限制未完整承接: ' + identity)
        if bool(refs) != (entry['category'] == 'use_limited'):
            raise ValueError('Raw 使用限制分类与附注绑定不符: ' + identity)
        for nid, ref in refs.items():
            note = notes.get(nid)
            if note is None or note['category'] not in LIMITATIONS:
                raise ValueError('Raw 缺少正式四类使用限制附注: ' + identity + '/' + nid)
            if (identity not in note['record_ids'] and
                    (note['record_ids'] or packet['source']['id'] not in note['source_ids'])):
                raise ValueError('Raw 使用限制附注不适用于本记录: ' + identity + '/' + nid)
            if ref['note_sha256'] != digest(note):
                raise ValueError('Raw 使用限制附注与核定版本不符: ' + identity + '/' + nid)
    # The complete save scope is two-way: eligible entries cannot silently go
    # missing. Withheld/excluded review entries may remain outside the data.
    selected = {e['id'] for e in entries.values() if e['disposition'] == 'save'}
    if selected != raw.keys():
        raise ValueError('Raw 计划保存与实际集合不符，存在漏存或多存记录')
    return {'version': 1, 'review_sha256': digest(review),
            'raw_sha256': common.raw_collection_digest(packets),
            'reviewed_count': len(entries), 'admitted_count': len(raw),
            'reported_sources': reported}


def bind_receipt(receipt, files):
    return {**receipt, 'files_sha256': digest(files)}


def verify_receipt(receipt, files, packets):
    fields = {'version', 'review_sha256', 'raw_sha256', 'reviewed_count',
              'admitted_count', 'files_sha256', 'reported_sources'}
    if (not isinstance(receipt, dict) or set(receipt) != fields
            or type(receipt['version']) is not int or receipt['version'] != 1):
        raise ValueError('缺少有效 Raw 入库资格发布凭证')
    for key in ('review_sha256', 'raw_sha256', 'files_sha256'):
        if not isinstance(receipt[key], str) or not re.fullmatch('[0-9a-f]{64}', receipt[key]):
            raise ValueError('Raw 入库资格凭证哈希无效')
    if any(type(receipt[k]) is not int or receipt[k] < 0 for k in ('reviewed_count', 'admitted_count')):
        raise ValueError('Raw 入库资格凭证计数无效')
    if receipt['admitted_count'] > receipt['reviewed_count'] or receipt['files_sha256'] != digest(files):
        raise ValueError('Raw 入库资格凭证与发布集合不符')
    try:
        actual_digest = common.raw_collection_digest(packets)
        count = sum(len(p['records']) for p in packets)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('Raw 入库资格凭证对应的实际集合无效') from exc
    reported = receipt['reported_sources']
    sources = {p['source']['id']: p for p in packets}
    if (not isinstance(reported, list) or any(not isinstance(sid, str) for sid in reported)
            or reported != sorted(set(reported)) or not set(reported) <= sources.keys()
            or any(RAW.is_non_company_source_type(sources[sid]['source']['source_type'])
                   for sid in reported)):
        raise ValueError('Raw 入库资格凭证原披露来源范围无效')
    if receipt['raw_sha256'] != actual_digest or receipt['admitted_count'] != count:
        raise ValueError('Raw 入库资格凭证与实际内容或计数不符')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--raw', required=True, nargs='+', type=Path)
    parser.add_argument('--review', required=True, type=Path)
    parser.add_argument('--reading-notes', type=Path)
    args = parser.parse_args(argv)
    try:
        snapshots = [(str(p), p.read_bytes()) for p in args.raw]
        bundles = [(path, loads_json(content)) for path, content in snapshots]
        hashes = {path: hashlib.sha256(content).hexdigest() for path, content in snapshots}
        packets = [packet for _, packet in bundles]
        notes = load_json(args.reading_notes) if args.reading_notes else None
        receipt = check(packets, load_json(args.review), notes)
        if notes is not None:
            errors = NOTES.validate_bound_bundles(
                notes, bundles, hashes, reported_source_ids=receipt['reported_sources'])
            if errors:
                raise ValueError('Raw 配套读取附注无效: ' + '; '.join(errors[:8]))

    except (OSError, ValueError) as exc:
        print('Raw 入库资格未通过: ' + str(exc), file=sys.stderr)
        return 1
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
