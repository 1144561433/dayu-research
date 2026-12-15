"""Explicit control identity, one-shot delivery, and evidence-only readback."""
import json
import time
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from schemas.file_transactions import locked, write_json
from schemas.persistent_paths import record_path

ROOT = Path(__file__).resolve().parents[3]


def now():
    return datetime.now(timezone.utc).astimezone().isoformat()


class Control:
    def __init__(self, path, owner, cycle, root=ROOT):
        self.path = record_path(path, root=root)
        self.root = Path(root).resolve()
        if not self.path.is_relative_to(self.root / 'records/patrol'):
            raise ValueError('控制记录须位于本项目 records/patrol')
        self.owner, self.cycle = owner, cycle

    def validate(self, data, stopped=False):
        if data.get('main_thread') != self.owner or data.get('cycle_started_at') != self.cycle:
            raise ValueError('负责人或轮次不匹配')
        if data.get('lifecycle') not in ({'active', 'stopped'} if stopped else {'active'}):
            raise ValueError('巡查未启用；仅停止告知可用于已停止轮次')
        return data

    def read(self, stopped=False):
        return self.validate(json.loads(self.path.read_text()), stopped)

    def update(self, fn, stopped=False):
        with locked(self.path):
            data = self.read(stopped)
            fn(data)
            write_json(self.path, data)
            return data


class RPC:
    def __init__(self, socket_path):
        self.socket_path = socket_path

    def __enter__(self):
        from websockets.sync.client import unix_connect
        self.ws = unix_connect(self.socket_path, uri='ws://localhost/', open_timeout=10,
                               close_timeout=3, max_size=None)
        self.counter = 0
        try:
            self.call('initialize', {'clientInfo': {'name': 'investment_patrol', 'version': '1.0'},
                                    'capabilities': {'experimentalApi': True}})
            self.ws.send(json.dumps({'method': 'initialized'}))
        except Exception:
            self.ws.close()
            raise
        return self

    def call(self, method, params):
        self.counter += 1
        request_id = self.counter
        self.ws.send(json.dumps({'id': request_id, 'method': method, 'params': params}, ensure_ascii=False))
        deadline = time.monotonic() + 30
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(method)
            message = json.loads(self.ws.recv(timeout=remaining))
            if message.get('id') == request_id:
                if 'error' in message:
                    raise RuntimeError(json.dumps(message['error'], ensure_ascii=False))
                return message['result']

    def __exit__(self, *exc):
        self.ws.close()


def target_for(control, data, company):
    target = data['companies'][company]['thread_id']
    if target == control.owner:
        raise ValueError('公司通知不能发给主线程自身')
    return target


def verify_target(control, rpc, target):
    thread = rpc.call('thread/read', {'threadId': target, 'includeTurns': False})['thread']
    if thread['id'] != target or not Path(thread['cwd']).resolve().is_relative_to(control.root):
        raise ValueError('线程身份或项目目录不匹配')
    return thread


def verify_notice(control, record):
    if (record.get('owner'), record.get('cycle_started_at')) != (control.owner, control.cycle):
        raise ValueError('通知记录属于其他负责人或轮次；保留历史并核定当前通知身份')


def current_notice(control, data, key, expected):
    record = data['communications'][key]
    verify_notice(control, record)
    identity = ('owner', 'cycle_started_at', 'thread_id', 'sha256', 'purpose', 'clientUserMessageId')
    if any(record.get(k) != expected.get(k) for k in identity):
        raise ValueError('通知身份在查询或发送期间变化')
    return record


def merge_send_result(control, data, key, result):
    current = current_notice(control, data, key, result)
    state = current['state']
    # Send completion owns send fields; receipt/confirmation belongs to later observations.
    fields = ('method', 'expectedTurnId', 'attempted_at', 'turn_id', 'response', 'error',
              'finished_at', 'receipt_path')
    current.update({k: result[k] for k in fields if k in result})
    if state not in {'received_pending_agent_confirmation', 'agent_confirmed'}:
        current['state'] = result['state']
    return current


def notify(control, rpc, company, key, text, purpose='contact'):
    if purpose not in {'contact', 'guidance', 'stop'}:
        raise ValueError('通知用途须为contact/guidance/stop')
    stopped = purpose == 'stop'
    if not text.strip() or not all(s in text for s in (company, control.owner, control.cycle)):
        raise ValueError('消息须包含公司、来源主线程及轮次')
    def notification_target(data):
        if stopped and data['lifecycle'] != 'stopped':
            raise ValueError('巡查尚未停止，不能发送停止告知')
        return target_for(control, data, company)

    digest = sha256(text.encode()).hexdigest()
    with locked(control.path):
        data = control.read(stopped)
        target = notification_target(data)
        records = data.setdefault('communications', {})
        if key in records:
            prior = records[key]
            verify_notice(control, prior)
            if (prior['thread_id'], prior['sha256'], prior['purpose']) != (target, digest, purpose):
                raise ValueError('同一消息key绑定了不同内容或目标')
            return dict(prior)  # Accepted, failed, or unknown: never blindly resend.
        if any((r.get('thread_id'), r.get('sha256'), r.get('purpose')) == (target, digest, purpose)
               for r in records.values()):
            raise ValueError('相同通知已有其他key；核对原消息，禁止换key重发')
        record = {'company': company, 'thread_id': target, 'purpose': purpose,
                  'owner': control.owner, 'cycle_started_at': control.cycle,
                  'sha256': digest, 'text': text, 'clientUserMessageId': str(uuid.uuid4()),
                  'state': 'reserved', 'reserved_at': now()}
        records[key] = record
        write_json(control.path, data)
    attempted = False
    try:
        thread = verify_target(control, rpc, target)
        status = thread['status']['type']
        if status == 'active':
            turns = rpc.call('thread/turns/list', {'threadId': target, 'limit': 1, 'itemsView': 'summary'})['data']
            if not turns or turns[0]['status'] != 'inProgress':
                raise ValueError('无已核当前活动轮次')
            method, turn = 'turn/steer', turns[0]['id']
            if not isinstance(turn, str) or not turn.strip():
                raise ValueError('无法绑定当前活动轮次')
        elif status == 'idle':
            method, turn = 'turn/start', None
        else:
            raise ValueError('线程未确认在线；工具不自动加载或恢复业务')
        params = {'threadId': target, 'clientUserMessageId': record['clientUserMessageId'],
                  'input': [{'type': 'text', 'text': text}]}
        if turn:
            params['expectedTurnId'] = turn
        record.update(method=method, expectedTurnId=turn, state='sending', attempted_at=now())
        def before_send(data):
            if notification_target(data) != target:
                raise ValueError('通信期间执行线程发生变化')
            current = current_notice(control, data, key, record)
            current.update(method=method, expectedTurnId=turn, state='sending', attempted_at=record['attempted_at'])
        control.update(before_send, stopped)
        attempted = True
        result = rpc.call(method, params)
        actual_turn = result['turnId'] if method == 'turn/steer' else result['turn']['id']
        if not isinstance(actual_turn, str) or not actual_turn.strip() or (turn and actual_turn != turn):
            raise ValueError('返回轮次与预期不一致')
        record.update(state='server_accepted_pending_receipt', turn_id=actual_turn, response=result)
    except Exception as exc:
        record.update(state='send_result_unknown' if attempted else 'not_sent', error=str(exc))
    record['finished_at'] = now()
    receipts = control.path.parent / 'communication_receipts'
    receipts.mkdir(exist_ok=True)
    receipt_path = receipts / (record['clientUserMessageId'] + '.json')
    record['receipt_path'] = str(receipt_path)
    with locked(receipt_path):
        write_json(receipt_path, record)
    # Do not write an old-cycle result into a replacement control record.
    try:
        latest = control.update(lambda data: merge_send_result(control, data, key, record), stopped)
        record = dict(latest['communications'][key])
    except ValueError:
        record['control_update_deferred'] = True
    return record


def readback(control, rpc, key):
    data = control.read(stopped=True)
    record = dict(data['communications'][key])
    verify_notice(control, record)
    target = record['thread_id']
    if target != target_for(control, data, record['company']):
        raise ValueError('当前公司线程与原消息不同')
    verify_target(control, rpc, target)
    turn = record.get('turn_id')
    if not turn and record.get('method') == 'turn/steer' and record['state'] in {'sending', 'send_result_unknown'}:
        turn = record.get('expectedTurnId')
    if not isinstance(turn, str) or not turn.strip():
        raise ValueError('消息没有已确认的目标轮次；先核定原发送结果')
    cursor, found, pages, seen = None, None, 0, set()
    after = []
    text_candidate, same_text = None, 0
    while True:
        args = {'threadId': target, 'turnId': turn, 'limit': 100, 'sortDirection': 'desc'}
        if cursor:
            args['cursor'] = cursor
        page = rpc.call('thread/items/list', args)
        pages += 1
        for entry in page['data']:
            # thread/items/list returns a ThreadItem envelope, not a bare item.
            if entry.get('turnId', turn) != turn:
                raise ValueError('消息回读轮次与请求不符')
            item = entry['item']
            if item.get('type') == 'userMessage':
                content = '\n'.join(v.get('text', '') for v in item.get('content', []) if v.get('type') == 'text')
                if item.get('clientId') == record['clientUserMessageId']:
                    found = item['id']
                    break
                if content == record['text']:
                    same_text += 1
                    if item.get('clientId') is None and same_text == 1:
                        # Keep only responses newer than this candidate, while looking for the ID.
                        text_candidate = (item['id'], after.copy())
            if item.get('type') == 'agentMessage' and len(after) < 5:
                after.append({'id': item['id'], 'text': item.get('text', '')[:1500]})
        if found or not page.get('nextCursor'):
            break
        cursor = page['nextCursor']
        if cursor in seen:
            raise ValueError('消息分页游标未前进')
        seen.add(cursor)
    if found is None and text_candidate and same_text == 1:
        found, after = text_candidate
    evidence = {'checked_at': now(), 'message_in_context': bool(found), 'item_id': found,
                'pages_checked': pages, 'agent_responses_after_notice': after if found else []}
    def finish(data):
        current = current_notice(control, data, key, record)
        existing = current.setdefault('readback', {})
        # An older or negative query cannot erase a later receipt or its manual evidence.
        if current.get('last_readback', existing).get('checked_at', '') <= evidence['checked_at']:
            current['last_readback'] = evidence
        if (bool(found), evidence['checked_at']) >= (bool(existing.get('message_in_context')), existing.get('checked_at', '')):
            existing.update(evidence)
            if found:
                current['turn_id'] = turn
        existing.setdefault('agent_acknowledged', False)
        if found and current['state'] != 'agent_confirmed' and not existing['agent_acknowledged']:
            current['state'] = 'received_pending_agent_confirmation'
    latest = control.update(finish, stopped=True)
    return dict(latest['communications'][key])
