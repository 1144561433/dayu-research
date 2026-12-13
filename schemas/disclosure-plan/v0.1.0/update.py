"""Commit checked per-item changes under the shared disclosure-plan lock."""
import argparse
import copy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from file_transactions import locked, write_json

spec = importlib.util.spec_from_file_location('plan_update_validation', HERE / 'validate.py')
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)


def parse_timestamp(value):
    if not validation.FormatChecker().conforms(value, 'date-time'):
        raise ValueError('更新时间须为带时区的 RFC 3339 时间')
    return datetime.fromisoformat(value.upper().replace('Z', '+00:00'))


def update_plan(path, changes, now):
    """Each change is {id, before, after}; null means absent/deleted.

    Only touched IDs are compared, so independent edits can commit together.
    Changed touched items must be reviewed again, never blindly overwritten.
    """
    when = parse_timestamp(now)
    if not isinstance(changes, list) or not changes:
        raise ValueError('须提供非空条目变更')
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) != {'id', 'before', 'after'}:
            raise ValueError('变更须含 id、before、after')
        identity = change['id']
        if not isinstance(identity, str) or not identity or identity in seen:
            raise ValueError('变更 ID 无效或重复')
        seen.add(identity)
        if change['before'] is None and change['after'] is None:
            raise ValueError('不能同时缺少前后条目')
        for key in ('before', 'after'):
            item = change[key]
            if item is not None and (not isinstance(item, dict) or item.get('id') != identity):
                raise ValueError('条目 ID 与变更身份不符')
    with locked(path) as destination:
        if destination.exists():
            current = validation.parse_plan(destination.read_bytes())
        elif any(change['before'] is not None for change in changes):
            raise ValueError('原计划缺失，无法核对已有条目')
        else:
            current = {'updated_at': now, 'items': []}
        items = {item['id']: item for item in current['items']}
        changed = False
        for change in changes:
            identity, before, after = (change[k] for k in ('id', 'before', 'after'))
            actual = items.get(identity)
            if actual == after:
                continue  # An already-applied identical change is idempotent.
            if actual != before:
                raise ValueError('条目已变化，须重新核对本条：' + identity)
            if after is not None and after.get('status') == '已完成':
                raise ValueError('已完成仅供兼容历史记录，核实完成并留存依据后请移除条目：' + identity)
            changed = True
            if after is None:
                items.pop(identity)
            else:
                items[identity] = copy.deepcopy(after)
        result = {**current, 'items': list(items.values())}
        if changed:
            result['updated_at'] = max(when, parse_timestamp(current['updated_at'])).isoformat()
        errors = validation.validate_plan(result)
        if errors:
            raise ValueError('\n'.join(errors))
        if changed:
            write_json(destination, result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--changes', type=Path, required=True)
    parser.add_argument('--at', required=True, help='带时区的本次核查时间')
    args = parser.parse_args()
    result = update_plan(args.plan, validation.parse_json(args.changes.read_bytes()), args.at)
    print(json.dumps({'plan': str(args.plan), 'items': len(result['items']),
                      'updated_at': result['updated_at']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
