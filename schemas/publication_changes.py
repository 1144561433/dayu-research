"""Publication-owned record changes; no financial values or display decisions."""
import hashlib
import json
import re
from pathlib import Path
from jsonschema import Draft202012Validator

if __package__:
    from .file_transactions import write_json
else:
    from file_transactions import write_json

VALIDATOR = Draft202012Validator(json.loads(
    (Path(__file__).parent / 'publication-changes/v1.0/schema.json').read_text()))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def index_files(root, company, files, loads):
    """Read the exact transaction bytes, retaining identities rather than values."""
    result = {}
    for name, expected in files.items():
        content = (Path(root) / name).read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError('变更索引读取字节与发布集合不符：' + name)
        value = loads(content)
        kind = ('raw' if name.startswith(company + '/') else
                'normalize' if name == f'normalize/{company}.json' else 'reading_notes')
        lists = {'records': 'id'} if kind != 'reading_notes' else {
            'notes': 'id', 'covered_sources': 'source_id', 'source_availability': 'source_id'}
        collections = {}
        for field, identity in lists.items():
            rows = value.get(field, [])
            indexed = {row[identity]: digest(row) for row in rows}
            if len(indexed) != len(rows):
                raise ValueError('变更索引存在重复记录身份：' + name + '/' + field)
            collections[field] = indexed
        result[name] = {'kind': kind, 'source_id': value.get('source', {}).get('id'),
                        'metadata': {k: digest(v) for k, v in value.items() if k not in lists},
                        'collections': collections}
    return result


def changed_ids(before, after):
    return {'added': sorted(after.keys() - before.keys()),
            'modified': sorted(k for k in before.keys() & after.keys() if before[k] != after[k]),
            'removed': sorted(before.keys() - after.keys())}


def build(record, after_files, after_index):
    before_files, before_index = record['before_files'], record['before_index']
    changes = {}
    for name in sorted(before_files.keys() | after_files.keys()):
        if before_files.get(name) == after_files.get(name):
            continue
        old, new = before_index.get(name, {}), after_index.get(name, {})
        a, b = old.get('collections', {}), new.get('collections', {})
        changes[name] = {'kind': (new or old)['kind'], 'source_id': (new or old)['source_id'],
                         'before_sha256': before_files.get(name), 'after_sha256': after_files.get(name),
                         'metadata': changed_ids(old.get('metadata', {}), new.get('metadata', {})),
                         'collections': {key: changed_ids(a.get(key, {}), b.get(key, {}))
                                         for key in sorted(a.keys() | b.keys())}}
    return {'version': 1, 'company': record['company'], 'transaction_id': record['transaction_id'],
            'from_transaction_id': record['from_transaction_id'],
            'previous': record.get('previous_change_log'),
            'before_files': before_files, 'after_files': after_files, 'changes': changes}


def persist(root, record, after_files, after_index):
    value = build(record, after_files, after_index)
    relative = f"publications/{record['company']}/{record['transaction_id']}.json"
    path = Path(root) / relative
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError('发布变更记录不得为符号链接')
    path.parent.mkdir(parents=True, exist_ok=True)
    # Only the still-pending transaction can rebuild its own unpublished orphan.
    # A published transaction returns from publish() before reaching this call.
    write_json(path, value)
    return {'path': relative, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def load(root, company, reference, transaction_id, after_files, loads):
    if not isinstance(transaction_id, str) or not re.fullmatch(r'[0-9a-f]{32}', transaction_id):
        raise ValueError('发布变更事务身份无效')
    relative = f'publications/{company}/{transaction_id}.json'
    if (not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}
            or reference['path'] != relative):
        raise ValueError('发布变更记录身份或路径无效')
    path = Path(root) / relative
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('发布变更记录不得为符号链接')
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ValueError('已声明的发布变更记录不可读取：' + relative) from exc
    if hashlib.sha256(content).hexdigest() != reference['sha256']:
        raise ValueError('发布变更记录字节与绑定不符：' + relative)
    value = loads(content)
    errors = list(VALIDATOR.iter_errors(value))
    if errors:
        raise ValueError('发布变更记录契约不符：' + errors[0].message)
    if (set(value) != {'version', 'company', 'transaction_id', 'from_transaction_id', 'previous',
                       'before_files', 'after_files', 'changes'}
            or value['version'] != 1 or value['company'] != company
            or value['transaction_id'] != transaction_id or value['after_files'] != after_files
            or not isinstance(value['before_files'], dict) or not isinstance(value['changes'], dict)):
        raise ValueError('发布变更记录与发布版本不符')
    expected = {p for p in value['before_files'].keys() | after_files.keys()
                if value['before_files'].get(p) != after_files.get(p)}
    if set(value['changes']) != expected:
        raise ValueError('发布变更文件覆盖不完整')
    for name, change in value['changes'].items():
        if (change.get('before_sha256') != value['before_files'].get(name)
                or change.get('after_sha256') != after_files.get(name)
                or change.get('kind') not in ('raw', 'normalize', 'reading_notes')):
            raise ValueError('发布变更文件身份不符')
        for group in [change.get('metadata', {})] + list(change.get('collections', {}).values()):
            if (set(group) != {'added', 'modified', 'removed'}
                    or any(not isinstance(rows, list) or len(rows) != len(set(rows))
                           or any(not isinstance(r, str) or not r for r in rows) for rows in group.values())
                    or len(set().union(*map(set, group.values()))) != sum(map(len, group.values()))):
                raise ValueError('发布变更记录分类不符')
    return value


def since(root, company, baseline, current, loads):
    """Return every published batch after baseline; None means legacy chain gap."""
    transaction, files = current['transaction_id'], current['files']
    reference, batches, seen = current.get('change_log'), [], set()
    while transaction != baseline['transaction_id']:
        if transaction in seen:
            raise ValueError('发布变更链存在循环')
        seen.add(transaction)
        if reference is None:
            return None
        item = load(root, company, reference, transaction, files, loads)
        batches.append(item)
        transaction, files = item['from_transaction_id'], item['before_files']
        reference = item['previous']
    if files != baseline['files']:
        raise ValueError('发布变更链起点与展示基线不符')
    return list(reversed(batches))
