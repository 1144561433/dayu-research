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
    if 'context_update' in record:
        plan = record['context_update']
        if (raw_admission.digest(plan) != record['raw_admission']['review_sha256']
                or plan['files_sha256'] != raw_admission.digest(record['files'])):
            raise ValueError('局部更正凭证与发布集合不符')
    if f'normalize/{company}.json' in record['files']:
        name = f'normalize/{company}.json'
        package = _load_audited_file(data_root, name, record['files'][name])
        normalize_admission.verify_receipt(record.get('normalize_admission'), record['files'], package)
        if ('normalize_review_sha256' in record.get('context_update', {})
                and record['normalize_admission']['review_sha256'] != record['raw_admission']['review_sha256']):
            raise ValueError('同步改期凭证与原披露更正计划不符')
    if record.get('change_log') is not None:
        publication_changes.load(data_root, company, record['change_log'], record['transaction_id'],
                                 record['files'], raw_admission.loads_json)
    if path.read_bytes() != before:
        raise ValueError('读取期间发布状态变化')
    return record


# A context correction carries forward a verified, byte-bound baseline.
# It never reconstructs missing historical approvals from financial values.
_CONTEXT_FIELDS = {'period', 'table', 'dimensions', 'row_headers', 'column_headers', 'source_notes'}


def _fixed_fields(row):
    return {**row, 'context': {k: v for k, v in row['context'].items() if k not in _CONTEXT_FIELDS}}


def _context_delta(old, new, fields=None):
    digest = raw_admission.digest
    if digest({**old, 'records': []}) != digest({**new, 'records': []}):
        raise ValueError('局部更正不得改变主体、来源或包元数据')
    frozen_records.check_update(old, new)
    rows = []
    for a, b in zip(old['records'], new['records'], strict=True):
        if digest(a) == digest(b):
            continue
        if fields is not None:
            allowed = {'period', 'dimensions', 'source_notes', 'unit', 'currency', 'scale'}
            if (digest({**a, 'label': b['label'], 'context': b['context']}) != digest(b)
                    or a['context'].keys() != b['context'].keys()):
                raise ValueError('披露更正不得修改原值、身份、冻结状态或增删上下文字段')
            delta = {k for k, v in a['context'].items() if digest(v) != digest(b['context'][k])}
            if not delta <= allowed:
                raise ValueError('超出披露更正字段')
            fields[a['id']] = sorted(['context.' + k for k in delta] +
                                     (['label'] if a['label'] != b['label'] else []))
        elif digest(_fixed_fields(a)) != digest(_fixed_fields(b)):
            raise ValueError('局部更正仅允许上下文字段，不得改变 ID、顺序、原值、标签、单位或冻结状态')
        rows.append(b)
    if not rows:
        raise ValueError('局部更正不得重写无变化的包')
    return rows


def _disclosure_notes(old, new, sources, review):
    """Only append record limitations or bind corrected shares to existing notes."""
    digest = raw_admission.digest
    frozen_records.check_update(old, new)
    prior, rows = old['notes'], new['notes']
    if len(rows) < len(prior) or digest({**old, 'notes': rows}) != digest(new):
        raise ValueError('不得删除附注或改变覆盖以外的附注包信息')
    affected, edits = set(), {}
    for i, note in enumerate(rows):
        before = prior[i] if i < len(prior) else None
        if before and digest(before) == digest(note):
            continue
        if note['category'] not in raw_admission.LIMITATIONS or 'selection' in note:
            raise ValueError('只允许逐记录使用限制，不得改变选值')
        ids = note['record_ids']
        if before:
            offset = len(before['record_ids'])
            extra = ids[offset:]
            expected = {**before, 'record_ids': before['record_ids'] + extra}
            if 'share_basis' in before:
                share = before['share_basis']
                bindings = [dict(record_id=r, measure='shares', reflected_event_ids=[]) for r in extra]
                expected['share_basis'] = dict(share, bindings=share['bindings'] + bindings)
                if share['events']:
                    raise ValueError('涉及拆合股事件须完整审核')
            # A source-wide limitation can acquire an explicit record binding
            # only within its original source scope. Preserve every source ID.
            if (not extra or not set(extra) <= sources.keys()
                    or (before['source_ids'] and any(sources[r] not in before['source_ids'] for r in extra))
                    or digest(expected) != digest(note)):
                raise ValueError('既有附注仅准追加本次更正的记录绑定')
        else:
            if (not ids or note['source_ids'] or set(note) - {
                    'id', 'category', 'record_ids', 'source_ids', 'summary', 'scope', 'basis', 'review_ref'}):
                raise ValueError('新增附注仅限记录级事实限制')
            affected.update(ids)
        edits[note['id']] = digest(note)
    if review != edits or not (sources or affected):
        raise ValueError('读取附注变动与获批版本不符或无实际更正')
    return affected


def _read_candidate(source):
    if (not isinstance(source, dict) or set(source) != {'path', 'sha256'}
            or not isinstance(source['path'], str) or not source['path'].strip()
            or not isinstance(source['sha256'], str)
            or not re.fullmatch('[0-9a-f]{64}', source['sha256'])):
        raise ValueError('候选须明确 path 与 SHA-256')
    data = Path(source['path']).read_bytes()
    if hashlib.sha256(data).hexdigest() != source['sha256']:
        raise ValueError('候选内容与指定版本不符')
    return data


def _synchronized_periods(prior, current):
    # Apply the same date-only scope to Raw rows with and without a retained judgment.
    dates = {'start', 'end', 'instant'}
    def metadata(period):
        return {k: v for k, v in period.items() if k not in dates}
    if metadata(prior) != metadata(current) or any(
            p.get('instant') and (p.get('start') or p.get('end')) for p in (prior, current)):
        raise ValueError('同步改期只允许修改原披露日期')
    if (prior.get('instant') and prior['instant'] == current.get('end')
            and current.get('start') and current['start'] < current['end']):
        old_basis, new_basis = 'instant', 'cumulative'
    elif (prior.get('label') == '上年度末' and prior.get('start') and prior.get('end')
          and prior['start'][:4] == prior['end'][:4]
          and current.get('instant') == prior['end'][:4] + '-12-31'):
        # Calendar-year balances only. The reporting date and scope are
        # independently reviewed against the source before admission.
        old_basis, new_basis = 'cumulative', 'instant'
    else:
        raise ValueError('同步改期仅支持同一期末累计数或同一自然年上年度末余额')
    return {**prior, 'basis': old_basis}, {**current, 'basis': new_basis}


def _period_sync(before, after, periods, review, authorization):
    """Match approved retained judgments to the exact old and new Raw dates."""
    digest = raw_admission.digest
    frozen_records.check_update(before, after)
    if digest({**before, 'records': []}) != digest({**after, 'records': []}):
        raise ValueError('同步改期不得修改 Normalize 包信息')
    synced = set()
    for old, new in zip(before['records'], after['records'], strict=True):
        target = old['target_record_id']
        if target not in periods:
            if digest(old) != digest(new):
                raise ValueError('同步改期不得修改其他判断')
            continue
        prior, current = periods[target]
        if (old['adjust'] is not False or old['fact_status'] != 'complete'
                or old['amount'] is not None or old['direction'] is not None
                or old['period'] != prior
                or digest(new) != digest({**old, 'period': current})):
            raise ValueError('已核保留判断仅允许与原披露期间同步')
        synced.add(new['id'])
    if (not synced or not isinstance(review, dict) or not isinstance(review.get('records'), list)
            or any(not isinstance(e, dict) or e.get('approval_ref') != authorization
                   or e.get('category') != 'retain_complete' for e in review['records'])
            or {e.get('id') for e in review['records']} != synced):
        raise ValueError('同步改期必须与批准的 Normalize 清单逐条一致')
    return len(synced)


def _context_plan(root, previous, authorization_ref, update):
    """Validate before pending. Only exact approved output bytes may follow."""
    sync = isinstance(update, dict) and 'normalize_review' in update
    disclosure = isinstance(update, dict) and 'disclosure_review' in update
    fields = {'base_transaction_id', 'replacements', 'raw_review', 'dependency_review'}
    if sync:
        fields.add('normalize_review')
    elif disclosure:
        fields.add('disclosure_review')
    if (not previous or not isinstance(update, dict)
            or set(update) != fields
            or update['base_transaction_id'] != previous['transaction_id']):
        raise ValueError('局部更正须指定已验证的原发布事务和完整更正计划')
    company = previous['company']
    files = previous['files']
    note_name = f'reading_notes/{company}.json'
    norm_name = f'normalize/{company}.json'
    replacements = update['replacements']
    if (not isinstance(replacements, dict) or note_name not in replacements
            or not replacements.keys() <= files.keys() or (not disclosure and len(replacements) < 2)
            or (norm_name in replacements) != sync
            or any(not k.startswith(company + '/') and k not in (note_name, norm_name) for k in replacements)):
        raise ValueError('局部更正仅支持既有 Raw 包及其配套附注覆盖索引')
    proof = raw_admission.loads_json(_read_candidate(update['dependency_review']))
    review = update['raw_review']
    digest = raw_admission.digest
    nr = update.get('normalize_review')
    dr = update.get('disclosure_review')
    status = 'disclosure_correction' if disclosure else ('period_sync' if sync else 'unaffected')
    if (not isinstance(proof, dict) or proof.get('status') != status
            or (disclosure and (not isinstance(dr, dict) or set(dr) != {'fields', 'notes'}
                                or proof.get('disclosure_review_sha256') != digest(dr)))
            or (sync and proof.get('normalize_review_sha256') != digest(nr))
            or proof.get('base_transaction_id') != previous['transaction_id']
            or proof.get('raw_review_sha256') != digest(review)
            or not isinstance(proof.get('basis'), str) or not proof['basis'].strip()):
        raise ValueError('缺少匹配本批的未受影响依赖复核依据')
    documents = {k: _load_audited_file(root, k, h) for k, h in files.items()}
    hashes = dict(files)
    notes = documents[note_name]
    coverage = {x['source_id']: x for x in notes['covered_sources']}
    reported = previous['raw_admission']['reported_sources']
    sources = {}
    edits = {} if disclosure else None
    periods = {}
    for name, source in replacements.items():
        if name == norm_name:
            continue
        candidate = raw_admission.loads_json(_read_candidate(source))
        if name != note_name:
            before = documents[name]
            sid = before['source']['id']
            if (sid not in reported or sid not in coverage
                    or coverage[sid]['content_sha256'] != files[name]):
                raise ValueError('待改来源必须为已发布且覆盖匹配的原披露')
            delta = _context_delta(before, candidate, edits)
            sources.update((r['id'], sid) for r in delta)
            if sync:
                originals = {r['id']: r for r in before['records']}
                for row in delta:
                    old = originals[row['id']]['context']
                    period = row['context']['period']
                    if digest(row['context']) != digest({**old, 'period': period}):
                        raise ValueError('同步改期只允许修改原披露日期')
                    periods[row['id']] = _synchronized_periods(old['period'], period)
            coverage[sid]['content_sha256'] = source['sha256']
        documents[name] = candidate
        hashes[name] = source['sha256']
    changed = set(sources)
    scoped_ids = changed
    if disclosure:
        if edits != dr['fields']:
            raise ValueError('披露更正字段与逐条批准范围不符')
        scoped_ids = changed | _disclosure_notes(notes, documents[note_name], sources, dr['notes'])
    elif digest(notes) != digest(documents[note_name]):
        raise ValueError('仅准按实际变更更新读取附注覆盖哈希')
    if sync:
        source = replacements[norm_name]
        candidate = raw_admission.loads_json(_read_candidate(source))
        count = _period_sync(documents[norm_name], candidate, periods, nr, authorization_ref)
        documents[norm_name] = candidate
        hashes[norm_name] = source['sha256']
    for name in (note_name, norm_name):
        if name in documents:
            content = documents[name]
            if disclosure and name == note_name:
                # raw_admission.check binds every applicable limitation by ID and digest.
                checked = []
                for note in content['notes']:
                    if note['category'] in raw_admission.LIMITATIONS and 'selection' not in note:
                        note = dict(note, record_ids=[])
                        if 'share_basis' in note:
                            note['share_basis'] = dict(note['share_basis'], bindings=[])
                    checked.append(note)
                content = dict(content, notes=checked)
            if sync and name == norm_name:
                # Only target_record_id was verified above. Other references remain prohibited.
                content = {**content, 'records': [dict(r, target_record_id=None) for r in content['records']]}
            ids = set(re.findall(r'data_[0-9a-f-]{36}', json.dumps(content, ensure_ascii=False)))
            if ids & changed:
                raise ValueError('更正涉及读取附注或 Normalize 引用，须走完整审核')
    if (not isinstance(review, dict) or not isinstance(review.get('records'), list)
            or any(not isinstance(e, dict) or e.get('approval_ref') != authorization_ref
                   or (not disclosure and e.get('category') != 'uncontested') or e.get('disposition') != 'save'
                   for e in review['records'])
            or {e.get('id') for e in review['records']} != scoped_ids):
        raise ValueError('局部更正清单必须与获批范围逐条相符')
    plan = dict(base_transaction_id=previous['transaction_id'], base_files_sha256=digest(files),
                base_raw=previous['raw_admission'], base_normalize=previous.get('normalize_admission'),
                dependency_review=update['dependency_review'], review_sha256=digest(review),
                files_sha256=digest(hashes), replacements=sorted(replacements), count=len(changed))
    if sync:
        plan.update(normalize_review_sha256=digest(nr), synchronized_count=count)
    if disclosure:
        plan.update(disclosure_review_sha256=digest(dr), scoped_count=len(scoped_ids))
    _check_context(company, documents, hashes, review, nr, plan)
    return plan


def _check_context(company, documents, hashes, review, normalize_review, plan):
    """Recheck the same reviewed subset and the complete file set on save and publish."""
    digest = raw_admission.digest
    sync = 'normalize_review_sha256' in plan
    if ((normalize_review is not None) != sync
            or (sync and digest(normalize_review) != plan['normalize_review_sha256'])
            or digest(review) != plan['review_sha256']
            or digest(hashes) != plan['files_sha256']):
        raise ValueError('局部更正的完整集合或资格清单与预验不符')
    _read_candidate(plan['dependency_review'])
    bundles = [(k, v) for k, v in documents.items() if k.startswith(company + '/')]
    notes = documents[f'reading_notes/{company}.json']
    prior = plan['base_raw']
    errors = raw_admission.NOTES.validate_bound_bundles(
        notes, bundles, {k: hashes[k] for k, _ in bundles},
        reported_source_ids=prior['reported_sources'])
    if errors:
        raise ValueError('局部更正完整集合校验失败: ' + '; '.join(errors[:8]))
    ids = {e['id'] for e in review['records']}
    subset = []
    for k, p in bundles:
        if k in plan['replacements'] or 'disclosure_review_sha256' in plan:
            rows = [r for r in p['records'] if r['id'] in ids]
            if any(r['origin'] != 'source' for r in rows):
                raise ValueError('局部更正仅适用于来源直接披露的记录')
            if rows:
                subset.append({**p, 'records': rows})
    scoped = raw_admission.check(subset, review, notes)
    if (scoped['admitted_count'] != plan.get('scoped_count', plan['count'])
            or not set(scoped['reported_sources']) <= set(prior['reported_sources'])
            or set(scoped['reported_sources']) != {p['source']['id'] for p in subset}):
        raise ValueError('更正记录或原披露来源角色不符')
    packets = [p for _, p in bundles]
    if sum(len(p['records']) for p in packets) != prior['admitted_count']:
        raise ValueError('原披露记录数量变化')
    # The new receipt covers the approved delta plus the inherited identities.
    raw = raw_admission.bind_receipt(dict(
        version=1, review_sha256=digest(plan), reported_sources=prior['reported_sources'],
        reviewed_count=prior['admitted_count'], admitted_count=prior['admitted_count'],
        raw_sha256=raw_admission.common.raw_collection_digest(packets)), hashes)
    norm = None
    if plan['base_normalize'] is not None:
        package = documents[f'normalize/{company}.json']
        previous = plan['base_normalize']
        if sync:
            errors = normalize_admission.NORMALIZE.validate_package(package)
            if errors:
                raise ValueError('同步改期结构无效: ' + '; '.join(errors[:8]))
            records = [r for r in package['records'] if r['target_record_id'] in ids]
            if len(records) != plan['synchronized_count']:
                raise ValueError('同步改期数量不符')
            normalize_admission.check({**package, 'records': records}, subset, normalize_review,
                                      reported_source_ids=prior['reported_sources'])
            previous = dict(previous, review_sha256=digest(plan), normalize_sha256=digest(package))
        norm = normalize_admission.bind_receipt(previous, hashes)
        normalize_admission.verify_receipt(norm, hashes, package)
    return raw, norm


def begin(data_root, company, expected_files, authorization_ref, initialize=False, context_update=None):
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
        if context_update is not None:
            record['context_update'] = _context_plan(data_root, previous, authorization_ref, context_update)
            if snapshot(data_root, company) != expected_files or load_record(path, company) != previous:
                raise ValueError('局部更正预验期间发布基线变化')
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
            content[name] = _read_candidate(source)
        for name in removals:
            _save_target(root, company, name)
            del content[name]
        documents = {name: raw_admission.loads_json(data) for name, data in content.items()}
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in content.items()}
        if 'context_update' in txn:
            plan = txn['context_update']
            if (removals or authorities or sorted(replacements) != plan['replacements']
                    or any(h != txn['before_files'].get(k) and h != hashes.get(k)
                           for k, h in expected_files.items())
                    or expected_files.keys() != txn['before_files'].keys()):
                raise ValueError('局部更正不得超出原计划或覆盖未知版本')
            raw_receipt, admission = _check_context(
                company, documents, hashes, raw_review, normalize_review, plan)
        else:
            raw_receipt, admission = _check_collection(company, documents, hashes, raw_review, normalize_review)
        for name in replacements.keys() | set(removals):
            if name.startswith(company + '/') and name in current and name in replacements:
                if any(current[name][key]['id'] != documents[name][key]['id']
                       for key in ('subject', 'source')):
                    raise ValueError('原披露同路径不得替换主体或来源 ID: ' + name)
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
        if 'context_update' in txn:
            txn['context_saved'] = True
            write_json(control, txn)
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
        if 'context_update' in record:
            if record['status'] == 'pending' and record.get('context_saved') is not True:
                raise ValueError('局部更正须先完成受控保存')
            raw_receipt, admission = _check_context(
                company, documents, audited_files, raw_review, normalize_review, record['context_update'])
        else:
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
                  {'before_files', 'before_index', 'from_transaction_id', 'previous_change_log', 'context_saved'}}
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
