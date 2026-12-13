"""Reuse an audited selection only while its exact plan and time gates remain valid."""
import argparse
import hashlib
import importlib.util
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_contract_path = Path(__file__).resolve().parents[3] / 'schemas/disclosure-plan/v0.1.0/validate.py'
_spec = importlib.util.spec_from_file_location('disclosure_plan_contract', _contract_path)
_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_contract)


def select(plan, previous, checked_at, timezone, *, item_ids=None):
    current = datetime.fromisoformat(checked_at)
    if current.tzinfo is None:
        raise ValueError('时间必须带时区')
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('调度时区必须是有效的IANA时区') from exc
    content = plan.read_bytes()
    entries = _contract.parse_plan(content)['items']
    if item_ids is not None:
        if (not isinstance(item_ids, list) or not item_ids or
                any(not isinstance(i, str) or not i.strip() for i in item_ids) or
                len(set(item_ids)) != len(item_ids) or
                not set(item_ids).issubset(item['id'] for item in entries)):
            raise ValueError('定向范围须为当前计划中明确且不重复的条目 ID')
    allowed = set(item_ids) if item_ids is not None else {item['id'] for item in entries}
    active = {item['id']: item for item in entries if item['status'] not in ('已完成', '已取消')}
    needs = [{'item_id': item['id'], 'target': item['target']['name'], 'action': '核实已有完成证据并按协议办理计划退出'}
             for item in entries if item['status'] == '已完成' and item['id'] in allowed]
    digest = hashlib.sha256(content).hexdigest()
    result = {'actual_check_at': checked_at, 'timezone': timezone,
              'inputs': {'plan': str(plan), 'plan_sha256': digest}, 'items': [],
              'download_attempts': 0, 'new_date_checks': 0,
              'asset_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    if item_ids is not None:
        result['selected_item_ids'] = list(item_ids)
    if not allowed.intersection(active):
        if needs:
            return {**result, 'status': 'needs_review', 'required_items': needs, 'reason': '历史已完成条目待核实留证退出'}
        return {**result, 'status': 'skipped', 'required_items': [], 'reason': '当前计划没有待跟进条目'}
    if ('selected_item_ids' in previous or digest != previous.get('inputs', {}).get('plan_sha256')
            or not previous.get('items')):
        return {**result, 'status': 'needs_review', 'reason': '计划变更或缺少逐项审核；重读计划，按任务协议重新选择'}
    if previous.get('timezone') != timezone:
        return {**result, 'status': 'needs_review', 'reason': '审核时区缺失或变化；核定调度日及时间门槛，复用适用查源证据'}
    reviewed_ids = [item.get('item_id') for item in previous['items']]
    if len(reviewed_ids) != len(set(reviewed_ids)) or set(reviewed_ids) != active.keys():
        return {**result, 'status': 'needs_review', 'reason': '审核记录未逐项覆盖当前待跟进计划ID；重新核定选择'}
    day = current.astimezone(zone).date().isoformat()
    future_skipped = checked_today_skipped = 0
    for item in previous['items']:
        if item['item_id'] not in allowed:
            continue
        row = dict(item)
        gate = item.get('eligibility_at')
        planned = active[item['item_id']]
        if planned['status'] == '已披露待取得':
            row['action'] = '按任务协议核查并取得已披露资料'
            needs.append(row)
        elif (planned['planned_release']['date'] is not None) != bool(gate):
            row['action'] = '审核门槛与计划日期状态不符，重新核定本项'
            needs.append(row)
        elif gate:
            threshold = datetime.fromisoformat(gate)
            if threshold.tzinfo is None:
                raise ValueError('到期门槛缺少时区')
            if current < threshold:
                row['action'] = '已知日期未到，跳过，不查源下载'
                future_skipped += 1
            else:
                row['action'] = '核查到期披露及本轮范围内同期间未知配套事项'
                needs.append(row)
        elif item.get('last_date_check_day') == day:
            row['action'] = '日期未知，当日已完成日期核查，跳过重复查源'
            checked_today_skipped += 1
        else:
            row['action'] = '需要按任务协议执行本日官方日期核查'
            needs.append(row)
        result['items'].append(row)
    result.update(status='needs_review' if needs else 'skipped',
                  required_items=needs, known_future_skipped=future_skipped, unknown_checked_today_skipped=checked_today_skipped,
                  method='核对当前计划、已审核选择、条目状态、时间门槛及调度日；无网络访问。')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, default=Path('records/disclosure/财报披露计划.json'))
    parser.add_argument('--previous', type=Path, required=True)
    parser.add_argument('--at', required=True)
    parser.add_argument('--timezone', default='Asia/Shanghai')
    parser.add_argument('--trigger', action='append', default=[])
    parser.add_argument('--manual-request-id', action='append', default=[])
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--item-id', action='append', help='仅选择获准的计划条目，可重复')
    scope.add_argument('--whole-plan', action='store_true', help='手动请求明确覆盖全计划')
    parser.add_argument('--startup-at', action='append', default=[])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not args.trigger and not args.manual_request_id and not args.startup_at:
        parser.error('提供 --trigger、--manual-request-id 或 --startup-at')
    if args.trigger or args.startup_at:
        if args.item_id or args.whole_plan:
            parser.error('自动轮按计划范围核查，定向请求不兼容时分轮执行')
    elif not (args.item_id or args.whole_plan):
        parser.error('纯手动轮须明确 --item-id 或 --whole-plan')
    if any(not value.strip() or value != value.strip() for value in args.manual_request_id):
        parser.error('手动请求ID必须非空且不含首尾空白')
    if len(args.manual_request_id) != len(set(args.manual_request_id)):
        parser.error('手动请求ID重复')
    try:
        actual = datetime.fromisoformat(args.at)
        for name, values in (('启动', args.startup_at), ('触发', args.trigger)):
            times = [datetime.fromisoformat(value) for value in values]
            if actual.tzinfo is None or any(value.tzinfo is None or value > actual for value in times):
                raise ValueError(name + '时刻必须带时区且不晚于实际核查时间')
            if len(times) != len(set(times)):
                raise ValueError(name + '时刻重复')
    except ValueError as exc:
        parser.error(str(exc))
    result = select(args.plan, _contract.parse_json(args.previous.read_bytes()), args.at, args.timezone,
                    item_ids=args.item_id)
    result['previous_audit'] = str(args.previous)
    result['covered_triggers'] = args.trigger
    if args.manual_request_id:
        result['manual_request_ids'] = args.manual_request_id
    if args.startup_at:
        result['startup_times'] = args.startup_at
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x') as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    print(result['status'])
    return 0 if result['status'] == 'skipped' else 2


if __name__ == '__main__':
    raise SystemExit(main())
