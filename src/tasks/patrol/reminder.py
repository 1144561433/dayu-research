"""One local worker; queue-only delivery to the explicitly bound coordinator."""
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta

from schemas.file_transactions import lock_ex_nb

from .core import now


def enabled(control, data):
    return (data.get('main_thread') == control.owner and data.get('cycle_started_at') == control.cycle
            and data.get('lifecycle') == 'active' and data.get('enabled') is True)


def message(control, data, wake_id, probe):
    common = (f'发送方：主 Agent 巡查定时器；来源线程：{control.owner}\n'
              f'本轮启动标识：{control.cycle}；提醒 ID：{wake_id}。'
              f'先读 {control.path}，核对负责人、轮次、lifecycle及启停依据，匹配后保存ID和实际收件时间；入队不等于收件。')
    if probe:
        return common + '【启动验收自检】仅验证发送收件链路，不巡查公司、不补做旧轮次、不新建定时器。'
    return (common + '按 handbook/巡查与指导.md 核心约束及当前节点选章执行；'
            '从控制的resume_path恢复当前范围、授权、通信及队列，禁止按历史名单派发。'
            '只核执行行为、已有证据和交付状态，不回源判数或代用户裁决。'
            f'当前范围：{data.get("scope", "以控制记录为准")}。'
            '收口后主动汇报，仅在无活动、待收口和已授权待接续任务时停止。核对控制记录中的下次提醒及工作器状态。')


def send(control, data, text):
    transport = data['transport']
    if transport.get('kind') != 'codex_queue':
        raise ValueError('提醒仅支持已核定的codex_queue渠道')
    return subprocess.run([transport['codex'], 'queue', '--thread', control.owner,
                           '--message', text, '--resume'], capture_output=True, text=True, timeout=45)


def send_due(control, data, sender=send):
    if not enabled(control, data):
        return None
    reserved = {}
    def reserve(current):
        if not enabled(control, current):
            return
        prior = current.get('reminder_delivery', {})
        same_cycle = (prior.get('main_thread'), prior.get('cycle_started_at')) == (control.owner, control.cycle)
        if same_cycle and prior.get('state') in {'sending', 'send_result_unknown', 'send_failed'}:
            if prior['state'] == 'sending':
                prior.update(state='send_result_unknown', recovery_checked_at=now(), error='发送意图未结；先核原消息结果')
            current['next_wake_at'] = None
            current.setdefault('reminder_health', {}).update(state=prior['state'], updated_at=now())
            if current.get('startup_probe', {}).get('id') == prior.get('wake_id'):
                current['startup_probe']['status'] = prior['state']
            reserved['blocked'] = dict(prior)
            return
        if not current.get('next_wake_at'):
            return
        wake = datetime.fromisoformat(current['next_wake_at'])
        if wake.tzinfo is None:
            raise ValueError('next_wake_at必须有时区')
        if wake > datetime.now().astimezone():
            return
        probe = current.get('startup_probe', {}).get('status') == 'pending'
        wake_id = current['startup_probe']['id'] if probe else str(uuid.uuid4())
        receipt = {'main_thread': control.owner, 'cycle_started_at': control.cycle,
                   'wake_id': wake_id, 'kind': 'startup_probe' if probe else 'periodic',
                   'scheduled_at': current['next_wake_at'], 'attempted_at': now(), 'state': 'sending'}
        current['reminder_delivery'] = dict(receipt)
        reserved.update(data=dict(current), receipt=receipt, probe=probe)
    try:
        control.update(reserve, stopped=True)
    except ValueError:
        if not enabled(control, json.loads(control.path.read_text())):
            return None  # Stopped/replaced before intent was committed; no send occurred.
        raise
    if 'blocked' in reserved:
        return reserved['blocked']
    if 'receipt' not in reserved:
        return None
    receipt, data, probe = reserved['receipt'], reserved['data'], reserved['probe']
    wake_id = receipt['wake_id']
    # A stop/replacement during reservation never authorizes sending the old cycle.
    if not enabled(control, json.loads(control.path.read_text())):
        return None
    try:
        result = sender(control, data, message(control, data, wake_id, probe))
        receipt.update(returncode=result.returncode, stdout=result.stdout[-1500:], stderr=result.stderr[-1500:])
        receipt['state'] = 'queued' if result.returncode == 0 else 'send_failed'
    except Exception as exc:
        receipt.update(error=str(exc), state='send_result_unknown')
    with (control.path.parent / 'wake.jsonl').open('a') as out:
        out.write(json.dumps(receipt, ensure_ascii=False) + '\n')
    def finish(current):
        if not enabled(control, current):
            return
        pending = current.get('reminder_delivery', {})
        if (pending.get('wake_id'), pending.get('scheduled_at')) != (wake_id, receipt['scheduled_at']):
            return
        success = receipt.get('returncode') == 0
        pending.update(receipt)
        current['last_send'] = dict(receipt)
        current['next_wake_at'] = ((datetime.now().astimezone() + timedelta(seconds=current['interval_seconds'])).isoformat()
                                   if success else None)
        if success:
            current['last_enqueued'] = dict(receipt)
        received = current.get('last_reminder_received', {}).get('wake_id') == wake_id
        health = current.setdefault('reminder_health', {})
        health.update(state=('verified' if received else 'queued_awaiting_receipt') if success else receipt['state'],
                      updated_at=now(), consecutive_send_failures=0 if success else health.get('consecutive_send_failures', 0) + 1)
        if probe and current.get('startup_probe', {}).get('id') == wake_id:
            current['startup_probe'].update(status=('received' if received else 'queued_awaiting_receipt') if success else receipt['state'], result=dict(receipt))
    try:
        control.update(finish, stopped=True)
    except ValueError:
        pass  # The immutable receipt remains; never overwrite a superseding cycle.
    return receipt


def run(control):
    with control.path.with_suffix('.lock').open('a') as instance:
        lock_ex_nb(instance)
        data = control.read()
        if not enabled(control, data):
            return
        if not isinstance(data.get('interval_seconds'), int) or data['interval_seconds'] < 60:
            raise ValueError('interval_seconds须至少60；默认由主Agent设为1800')
        control.update(lambda d: d.update(pid=os.getpid(), started_at=now(), process_cycle=control.cycle,
                                          process_owner=control.owner))
        while True:
            data = json.loads(control.path.read_text())
            if not enabled(control, data):
                return
            prior = data.get('reminder_delivery', {})
            if (prior.get('main_thread'), prior.get('cycle_started_at')) == (control.owner, control.cycle) and prior.get('state') in {'sending', 'send_result_unknown', 'send_failed'}:
                send_due(control, data)
                return
            if not data.get('next_wake_at'):
                return  # Pending/failed delivery needs explicit reconciliation; lifecycle is unchanged.
            wake = datetime.fromisoformat(data['next_wake_at'])
            if wake.tzinfo is None:
                raise ValueError('next_wake_at必须有时区')
            remaining = (wake - datetime.now().astimezone()).total_seconds()
            if remaining > 0:
                time.sleep(min(15, remaining))
                continue
            send_due(control, data)
