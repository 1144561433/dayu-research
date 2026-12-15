"""Validate current reading notes against one company's financial packets, read-only."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    'reading_notes_financial_validator', HERE.parents[1] / 'research-data/v0.2.0/validate.py')
financial = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(financial)
load_json = financial.load_json


def validate_package(package, paths, *, reported_source_ids=None):
    snapshots = [(str(p), Path(p).read_bytes()) for p in paths]
    bundles = [(path, financial.loads_json(content))
               for path, content in snapshots]
    hashes = {path: hashlib.sha256(content).hexdigest() for path, content in snapshots}
    return validate_bound_bundles(package, bundles, hashes, reported_source_ids=reported_source_ids)


def validate_bound_bundles(package, bundles, hashes, *, reported_source_ids=None,
                          raw_validation_session=None):
    """Validate already-read packets and hashes of those same bytes, without IO.

    Caller must bind every parsed packet and hash to the very same read. This
    lets publication reuse its audited-byte check instead of rereading files.
    All packets form the reference universe. Coverage follows independently
    established reported IDs; omitted IDs retain the all-reported input API.
    An optional research-data ValidationSession reuses structural checks of
    identical content within this operation; it still checks batch identities.
    """
    schema = load_json(HERE / 'schema.json')
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '$'}: {e.message}"
              for e in validator.iter_errors(package)]
    if errors:
        return errors
    if set(hashes) != {label for label, _ in bundles}:
        return ['原披露实际读取集合与哈希绑定不一致']
    validate_raw = (financial.validate_bundles if raw_validation_session is None
                    else raw_validation_session.validate_bundles)
    errors.extend(validate_raw(bundles))
    if errors:
        return errors
    sources, records = {}, {}
    for path, bundle in bundles:
        if bundle['subject']['id'] != package['subject']['id']:
            errors.append(f'{path}: 附注与原披露公司 ID 不一致')
        sid = bundle['source']['id']
        sources[sid] = hashes[path]
        for r in bundle['records']:
            records[r['id']] = sid
    if reported_source_ids is None:
        reported = set(sources)
    else:
        reported = set(reported_source_ids)
        if not reported <= sources.keys():
            errors.append('原披露覆盖范围引用未知来源')
    disclosure_sources = {p['source']['id'] for _, p in bundles
                          if p['source']['id'] in reported
                          and not financial.is_non_company_source_type(p['source']['source_type'])}
    coverage = {}
    for entry in package['covered_sources']:
        sid = entry['source_id']
        if sid in coverage:
            errors.append(f'重复覆盖来源: {sid}')
        coverage[sid] = entry['content_sha256']
    if coverage.keys() != reported:
        errors.append(f'来源覆盖不一致：缺少 {sorted(reported - coverage.keys())}；'
                      f'多出 {sorted(coverage.keys() - reported)}')
    for sid in coverage.keys() & sources.keys():
        if coverage[sid] != sources[sid]:
            errors.append(f'附注覆盖的来源内容已变化: {sid}')
    seen = set()
    bound_records, securities = set(), set()
    selected_records, blocked_records = [], {}
    for note in package['notes']:
        nid = note['id']
        if nid in seen:
            errors.append(f'重复附注 ID: {nid}')
        seen.add(nid)
        for rid in note['record_ids']:
            if rid not in records:
                errors.append(f'{nid}: 目标记录不在本公司正式集合: {rid}')
        for sid in note['source_ids']:
            if sid not in sources:
                errors.append(f'{nid}: 来源不在本公司正式集合: {sid}')
        if not note['record_ids'] and not note['source_ids']:
            errors.append(f'{nid}: 须关联记录或来源')
        if 'selection' in note:
            if not set(note['selection']['preferred_record_ids']) <= set(note['record_ids']):
                errors.append(f'{nid}: 选定记录不属于本附注适用记录')
            kinds = {b['kind'] for b in note['basis']}
            if note['selection'].get('kind', 'user_selection') == 'reconciliation':
                if not {'company_disclosure', 'review_conclusion'} <= kinds:
                    errors.append(f'{nid}: 勾稽裁决须同时保存公司原文与勾稽核验结论')
            elif 'user_instruction' not in kinds:
                errors.append(f'{nid}: 用户选值缺少原始用户意见')
            preferred = set(note['selection']['preferred_record_ids'])
            selected_records.append((nid, preferred))
            for rid in set(note['record_ids']) - preferred:
                blocked_records[rid] = nid
        if note['category'] is None and 'selection' not in note:
            errors.append(f'{nid}: 空分类仅用于独立选值决定')
        if 'period_disclosure' in note:
            item = note['period_disclosure']
            if (item['start'] > item['end'] or disclosure_sources.isdisjoint(note['source_ids'])
                    or not any(b['kind'] in ('company_disclosure','review_conclusion') for b in note['basis'])):
                errors.append(f'{nid}: 未披露事实须关联已核实际期间、披露来源及核验依据')
        if 'share_basis' in note:
            share = note['share_basis']
            security = share['security_id']
            if security in securities:
                errors.append(f'{nid}: 重复股份类别口径: {security}')
            securities.add(security)
            if not share['coverage_start'] <= share['coverage_end'] <= share['known_by']:
                errors.append(f'{nid}: 股份口径覆盖日期或证据公开界限倒置')
            events = {}
            for event in share['events']:
                eid = event['id']
                if eid in events:
                    errors.append(f'{nid}: 重复拆股事件: {eid}')
                events[eid] = event
                if not share['coverage_start'] < event['effective_date'] <= share['coverage_end']:
                    errors.append(f'{nid}: 拆股事件不在已核覆盖区间: {eid}')
                if event['new_shares'] == event['old_shares']:
                    errors.append(f'{nid}: 拆股比例不得为1:1: {eid}')
                if not any(b['kind'] == 'company_disclosure' for b in event['basis']):
                    errors.append(f'{nid}: 拆股事件缺少公司披露依据: {eid}')
            local_records = set()
            for binding in share['bindings']:
                rid = binding['record_id']
                if rid in bound_records:
                    errors.append(f'{nid}: 股份口径重复绑定记录: {rid}')
                bound_records.add(rid)
                local_records.add(rid)
                reflected = binding['reflected_event_ids']
                if reflected is not None:
                    if not set(reflected) <= events.keys():
                        errors.append(f'{nid}: 已反映拆股引用未知事件: {rid}')
                    else:
                        # A source's share basis is a point in the event sequence.
                        dates = [events[e]['effective_date'] for e in reflected]
                        if dates and any(e['effective_date'] <= max(dates) and eid not in reflected
                                         for eid, e in events.items()):
                            errors.append(f'{nid}: 已反映拆股遗漏较早或同日事件: {rid}')
            if local_records != set(note['record_ids']):
                errors.append(f'{nid}: 股份口径绑定须完整对应本附注record_ids')
    seen = set()
    for nid, preferred in selected_records:
        for rid in preferred & blocked_records.keys():
            errors.append(f'{nid}: 选定记录 {rid} 与当前选值 {blocked_records[rid]} 冲突')
    for item in package['source_availability']:
        sid = item['source_id']
        if sid not in sources:
            errors.append(f'公开时间依据引用未知来源: {sid}')
        if sid in seen:
            errors.append(f'重复来源公开时间依据: {sid}')
        seen.add(sid)
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('notes', type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--data-dir', type=Path,
                        help='仅用于已确认只含本公司完整正式原披露集合的目录')
    source.add_argument('--data-files', nargs='+', type=Path,
                        help='本公司完整实际集合；含补充来源时须显式指定 reported-source-ids')
    parser.add_argument('--reported-source-ids', nargs='*', default=None,
                        help='独立核定的原披露覆盖 ID；省略表示全部输入，空列表表示仅补充集合')
    args = parser.parse_args(argv)
    try:
        paths = sorted(args.data_dir.rglob('*.json')) if args.data_dir else args.data_files
        if not paths:
            raise ValueError('未找到原披露数据包')
        package = load_json(args.notes)
        errors = validate_package(package, paths, reported_source_ids=args.reported_source_ids)
    except (OSError, ValueError) as exc:
        print(f'无法完成校验：{exc}', file=sys.stderr)
        return 1
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        return 1
    print(f'通过：{len(paths)} 个来源、{len(package["notes"])} 条附注；结构、覆盖、当前哈希和引用一致。'
          '说明内容、适用范围及用户意见由执行者核验。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
