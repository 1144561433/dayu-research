"""Company-level publication gate for Raw, Normalize and reading notes.

Save validates the entire prospective collection before writing business bytes.
A caller must verify authorization and audits; hash equality proves byte identity,
never financial correctness or approval.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import uuid

if __package__:
    from .file_transactions import locked, write_bytes, write_json
    from . import publication_changes
else:  # Direct CLI and schema-directory tests.
    from file_transactions import locked, write_bytes, write_json
    import publication_changes

_admission_spec = importlib.util.spec_from_file_location(
    'publication_normalize_admission', Path(__file__).with_name('normalize_admission.py'))
normalize_admission = importlib.util.module_from_spec(_admission_spec)
_admission_spec.loader.exec_module(normalize_admission)
_raw_spec = importlib.util.spec_from_file_location(
    'publication_raw_admission', Path(__file__).with_name('raw_admission.py'))
raw_admission = importlib.util.module_from_spec(_raw_spec)
_raw_spec.loader.exec_module(raw_admission)

_freeze_spec = importlib.util.spec_from_file_location(
    'publication_frozen_records', Path(__file__).with_name('frozen_records.py'))
frozen_records = importlib.util.module_from_spec(_freeze_spec)
_freeze_spec.loader.exec_module(frozen_records)



def company_name(value):
    if (not isinstance(value, str) or not re.fullmatch(r'[\w.-]+', value)
            or value.casefold() in {'.', '..', 'normalize', 'reading_notes', 'publications', '_derived'}):
        raise ValueError('公司目录名无效')
    return value


def publication_path(data_root, company):
    return Path(data_root) / 'publications' / (company_name(company) + '.json')


def file_set(data_root, company):
    root = Path(data_root).resolve()
    company_name(company)
    directories = [root / company, root / 'normalize', root / 'reading_notes']
    if any(path.is_symlink() for path in directories):
        raise ValueError('正式数据目录不得为符号链接')
    paths = list((root / company).rglob('*.json')) if (root / company).exists() else []
    paths += [root / kind / (company + '.json') for kind in ('normalize', 'reading_notes')
              if (root / kind / (company + '.json')).exists()]
    for path in paths:
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root and root in p.parents):
            raise ValueError('正式数据文件或目录不得为符号链接')
        if not path.is_file():
            raise ValueError('正式数据入口不是文件')
    return sorted(paths)


def snapshot(data_root, company):
    root = Path(data_root).resolve()
    paths = file_set(root, company)
    result = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    if paths != file_set(root, company):
        raise ValueError('读取期间文件集合变化')
    return result


def load_record(path, company):
    record = raw_admission.loads_json(Path(path).read_bytes())
    if record.get('version') != 1 or record.get('company') != company or record.get('status') not in {'pending', 'published'}:
        raise ValueError('发布记录身份或状态无效')
    if not isinstance(record.get('transaction_id'), str) or not record['transaction_id']:
        raise ValueError('缺少发布事务身份')
    return record


def _load_audited_file(data_root, name, expected_sha256):
    """Parse exactly the bytes whose identity is in the audited collection."""
    content = (Path(data_root) / name).read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError('入库资格实际读取字节与核查输入不符: ' + name)
    return normalize_admission.loads_json(content)


def verify(data_root, company):
    """Read-only gate; callers also bind actual read bytes to this returned map."""
    path = publication_path(data_root, company)
    if not path.is_file() or path.is_symlink():
        raise ValueError('缺少有效发布记录，不能认定已完成保存核查')
    before = path.read_bytes()
    record = load_record(path, company)
    if record['status'] != 'published':
        raise ValueError('本公司存在待核查写入，暂停正式读取')
    if not isinstance(record.get('files'), dict) or snapshot(data_root, company) != record['files']:
        raise ValueError('正式文件集合或字节与已核查发布版本不符')
    packets = [_load_audited_file(data_root, name, record['files'][name])
               for name in sorted(record['files']) if name.startswith(company + '/')]
    raw_admission.verify_receipt(record.get('raw_admission'), record['files'], packets)
    if f'normalize/{company}.json' in record['files']:
        name = f'normalize/{company}.json'
        package = _load_audited_file(data_root, name, record['files'][name])
        normalize_admission.verify_receipt(record.get('normalize_admission'), record['files'], package)
    if record.get('change_log') is not None:
        publication_changes.load(data_root, company, record['change_log'], record['transaction_id'],
                                 record['files'], raw_admission.loads_json)
    if path.read_bytes() != before:
        raise ValueError('读取期间发布状态变化')
    return record


def begin(data_root, company, expected_files, authorization_ref, initialize=False):
    if not isinstance(initialize, bool):
        raise ValueError('initialize 须为布尔值')
    if not isinstance(authorization_ref, str) or not authorization_ref.strip():
        raise ValueError('须记录实际适用的用户指令或保存授权入口')
    if not isinstance(expected_files, dict):
        raise ValueError('须提供写入前完整文件哈希集合')
    with locked(publication_path(data_root, company)) as path:
        previous = None
        if path.exists():
            record = load_record(path, company)
            if record['status'] == 'pending':
                raise ValueError('已有未完成事务；沿原事务核清，不新开并行写入')
            previous = verify(data_root, company)
        elif not initialize:
            raise ValueError('首次保存或历史发布补建须明确 initialize')
        if snapshot(data_root, company) != expected_files:
            raise ValueError('写入前文件已变化，须重读并核对')
        before_index = publication_changes.index_files(data_root, company, expected_files, raw_admission.loads_json)
        if snapshot(data_root, company) != expected_files:
            raise ValueError('建立变更索引期间写前文件已变化')
        record = {'version': 1, 'company': company, 'status': 'pending',
                  'transaction_id': uuid.uuid4().hex, 'authorization_ref': authorization_ref,
                  'started_at': datetime.now(timezone.utc).isoformat(), 'before_files': expected_files,
                  'before_index': before_index,
                  'from_transaction_id': previous['transaction_id'] if previous else None,
                  'previous_change_log': previous.get('change_log') if previous else None}
        write_json(path, record)
        return record


def _check_collection(company, documents, hashes, raw_review, normalize_review):
    """One admission rule owner for prospective saves and actual publication."""
    if raw_review is None:
        raise ValueError('须提供本次完整 Raw 集合的 raw_review 入库资格清单')
    bundles = [(name, packet) for name, packet in sorted(documents.items())
               if name.startswith(company + '/')]
    packets = [packet for _, packet in bundles]
    notes_name = f'reading_notes/{company}.json'
    notes = documents.get(notes_name)
    # One content-bound cache per collection check; never cache admission or
    # carry a cache from save to publish. Batch identity checks still run.
    raw_validation = raw_admission.RAW.ValidationSession()
    raw_receipt = raw_admission.bind_receipt(
        raw_admission.check(packets, raw_review, notes,
                            raw_validation_session=raw_validation), hashes)
    if notes_name in documents:
        errors = raw_admission.NOTES.validate_bound_bundles(
            notes, bundles, {name: hashes[name] for name, _ in bundles},
            reported_source_ids=raw_receipt['reported_sources'],
            raw_validation_session=raw_validation)
        if errors:
            raise ValueError('Raw 配套读取附注无效: ' + '; '.join(errors[:8]))
    admission = None
    name = f'normalize/{company}.json'
    if name in documents:
        if normalize_review is None:
            raise ValueError('保存或发布 Normalize 须提供本次完整集合的 normalize_review 入库资格清单')
        package = documents[name]
        admission = normalize_admission.bind_receipt(
            normalize_admission.check(package, packets, normalize_review,
                                      reported_source_ids=raw_receipt['reported_sources'],
                                      raw_validation_session=raw_validation), hashes)
        if package['subject']['id'] != raw_review['subject_id']:
            raise ValueError('Raw 与 Normalize 入库资格主体不符')
    elif normalize_review is not None:
        raise ValueError('实际集合没有 Normalize 文件，不接收入库资格清单')
    return raw_receipt, admission


def _save_target(root, company, name):
    if not isinstance(name, str):
        raise ValueError('保存路径须是公司业务文件的相对路径')
    parts = PurePosixPath(name).parts
    allowed = (len(parts) >= 2 and parts[0] == company and name.endswith('.json')) or name in {
        f'normalize/{company}.json', f'reading_notes/{company}.json'}
    if (not allowed or PurePosixPath(name).as_posix() != name or '..' in parts
            or PurePosixPath(name).is_absolute()):
        raise ValueError('保存路径超出本公司业务集合: ' + name)
    path = root / name
    for item in [path, *path.parents]:
        if item == root:
            break
        if item.is_symlink():
            raise ValueError('正式保存路径不得含符号链接: ' + name)
    return path


def save(data_root, company, transaction_id, expected_files, replacements, raw_review,
         normalize_review=None, removals=(), freeze_authorizations=None):
    """Validate everything first; save exact bytes; remain pending for business audit.

    This is not a multi-file atomic commit. An IO failure keeps pending and the
    actual partial state; recovery rereads a snapshot and revalidates this same
    transaction. Never silently filter inadmissible records or auto-publish.
    """
    if not isinstance(expected_files, dict) or not isinstance(replacements, dict):
        raise ValueError('须提供完整 expected_files 及明确 replacements 映射')
    if not isinstance(removals, (list, tuple)) or any(not isinstance(n, str) for n in removals) or len(set(removals)) != len(removals):
        raise ValueError('removals 须为不重复的明确路径列表')
    if set(removals) & replacements.keys():
        raise ValueError('同一路径不能同时保存和删除')
    authorities = {} if freeze_authorizations is None else freeze_authorizations
    if not isinstance(authorities, dict) or not authorities.keys() <= (replacements.keys() | set(removals)):
        raise ValueError('冻结授权只能绑定本次实际变更文件')
    root = Path(data_root).resolve()
    with locked(publication_path(root, company)) as control:
        txn = load_record(control, company)
        if txn['status'] != 'pending' or txn['transaction_id'] != transaction_id:
            raise ValueError('保存须接续本公司指定 pending 事务')
        if snapshot(root, company) != expected_files:
            raise ValueError('保存前实际文件已变化，须重读并核对')
        if not set(removals) <= expected_files.keys():
            raise ValueError('删除路径不在实际当前集合')
        current, content = {}, {}
        for name, expected in expected_files.items():
            path = _save_target(root, company, name)
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError('读取当前业务文件期间版本变化: ' + name)
            content[name] = data
            current[name] = raw_admission.loads_json(data)
        for name, source in replacements.items():
            target = _save_target(root, company, name)
            if target.exists() and name not in expected_files:
                raise ValueError('保存目标已存在但未按此路径列入当前集合，禁止按新增覆盖: ' + name)
            if (not isinstance(source, dict) or set(source) != {'path', 'sha256'}
                    or not isinstance(source['path'], str) or not source['path'].strip()
                    or not isinstance(source['sha256'], str)
                    or not re.fullmatch('[0-9a-f]{64}', source['sha256'])):
                raise ValueError('候选须明确 path 与 SHA-256: ' + name)
            data = Path(source['path']).read_bytes()
            if hashlib.sha256(data).hexdigest() != source['sha256']:
                raise ValueError('候选内容与指定版本不符: ' + name)
            content[name] = data
        for name in removals:
            _save_target(root, company, name)
            del content[name]
        documents = {name: raw_admission.loads_json(data) for name, data in content.items()}
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
        raw_receipt, admission = _check_collection(company, documents, hashes, raw_review, normalize_review)
        for name in replacements.keys() | set(removals):
            authority = authorities.get(name, {})
            if (not isinstance(authority, dict) or set(authority) - {'authorized_ids', 'instruction_ref'}
                    or not isinstance(authority.get('authorized_ids', []), list)):
                raise ValueError('冻结授权须明确 authorized_ids 和 instruction_ref: ' + name)
            frozen_records.check_update(current.get(name), documents.get(name),
                                        authority.get('authorized_ids', []), authority.get('instruction_ref'))
        if snapshot(root, company) != expected_files:
            raise ValueError('资格核验期间正式文件变化，禁止保存')
        # No business file is touched before every prospective record passes.
        for name in sorted(replacements):
            target = _save_target(root, company, name)
            # On case-insensitive filesystems another spelling may now exist,
            # including a file saved earlier in this very batch. Do not replace
            # such a file using the None -> new freeze check performed above.
            if target.exists() and name not in expected_files:
                raise ValueError('新增目标已存在，禁止覆盖别名或本批先前写入，保持 pending: ' + name)
            target.parent.mkdir(parents=True, exist_ok=True)
            write_bytes(target, content[name])
        for name in sorted(removals):
            _save_target(root, company, name).unlink()
        if snapshot(root, company) != hashes:
            raise ValueError('保存后实际文件与已核候选不一致，保持 pending 并核清')
        return {'transaction_id': transaction_id, 'status': 'pending', 'files': hashes,
                'written_files': sorted(replacements), 'removed_files': sorted(removals),
                'raw_admission': raw_receipt, 'normalize_admission': admission}


def publish(data_root, company, transaction_id, audited_files, checks, normalize_review=None, raw_review=None):
    if not isinstance(audited_files, dict):
        raise ValueError('须提供实际核查输入的完整文件集合')
    if not isinstance(checks, dict) or set(checks) != {'forward', 'reverse', 'data_only'} or any(
            not isinstance(value, str) or not value.strip() for value in checks.values()):
        raise ValueError('须提供正向、反向及仅 data 验收的实际通过证据入口')
    with locked(publication_path(data_root, company)) as path:
        record = load_record(path, company)
        if record['transaction_id'] != transaction_id:
            raise ValueError('发布事务不符')
        if snapshot(data_root, company) != audited_files:
            raise ValueError('实际文件与核查输入不符，禁止发布')
        root = Path(data_root).resolve()
        documents = {name: _load_audited_file(root, name, sha) for name, sha in audited_files.items()}
        raw_receipt, admission = _check_collection(company, documents, audited_files, raw_review, normalize_review)
        if snapshot(data_root, company) != audited_files:
            raise ValueError('入库资格核查期间正式文件变化，禁止发布')
        if record['status'] == 'published':
            if (record['files'] == audited_files and record['checks'] == checks
                    and record.get('normalize_admission') == admission
                    and record.get('raw_admission') == raw_receipt):
                return verify(root, company)
            raise ValueError('已发布事务禁止改写')
        change_log = None
        if 'before_index' in record:  # Older pending transactions finish without inventing history.
            after_index = publication_changes.index_files(root, company, audited_files, raw_admission.loads_json)
            change_log = publication_changes.persist(root, record, audited_files, after_index)
        record = {k: v for k, v in record.items() if k not in
                  {'before_files', 'before_index', 'from_transaction_id', 'previous_change_log'}}
        if change_log is not None:
            record['change_log'] = change_log
        record.update(status='published', files=audited_files, checks=checks, raw_admission=raw_receipt,
                      published_at=datetime.now(timezone.utc).isoformat())
        if admission is not None:
            record['normalize_admission'] = admission
        write_json(path, record)
        return record


def changes_since(data_root, company, baseline, current=None):
    current = verify(data_root, company) if current is None else current
    return publication_changes.since(data_root, company, baseline, current, raw_admission.loads_json)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['snapshot', 'verify', 'begin', 'save', 'publish'])
    parser.add_argument('--data-root', type=Path, default=Path('data'))
    parser.add_argument('--company', required=True)
    parser.add_argument('--input', type=Path, help='begin/save/publish 参数 JSON；不得以参数代替事实核验')
    args = parser.parse_args(argv)
    if args.operation in {'snapshot', 'verify'}:
        result = globals()[args.operation](args.data_root, args.company)
    else:
        if not args.input:
            parser.error('写操作须提供 --input')
        params = raw_admission.load_json(args.input)
        result = globals()[args.operation](args.data_root, args.company, **params)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
