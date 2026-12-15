"""A owns durable requests. Runtime completion and scheduler application are distinct."""
from datetime import datetime, timezone
from contextlib import contextmanager
import codecs
import hashlib
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import threading
import time
import uuid

from .config import unique_json
from .data import Conflict, digest
from .files import Files
from .scheduler_bridge import BridgeClient
from .schedule_request import validate_schedule_payload


def now():
    return datetime.now(timezone.utc).isoformat()


class Jobs:
    def __init__(self, settings, state, runner, codex, agent_home=None, scheduler_client=None):
        self.settings, self.state = settings, Path(state)
        self.state.mkdir(parents=True, exist_ok=True)
        self.runner, self.codex, self.agent_home = str(runner), str(codex), agent_home
        self.connection = scheduler_client or BridgeClient(None, None)
        self.database = self.state / 'requests.sqlite3'
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL, result TEXT)')
            db.execute("UPDATE jobs SET status='interrupted', updated=? WHERE status='running'", (now(),))
            db.execute("UPDATE jobs SET status='unknown', updated=? WHERE status='dispatching'", (now(),))
        self.stop = threading.Event()
        self.thread = None

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def start(self):
        self.thread = threading.Thread(target=self.work, daemon=True)
        self.thread.start()

    def scheduler(self):
        return self.settings.data['execution']['scheduler']

    def task_snapshot(self):
        info = self.scheduler()
        root = self.settings.root
        gate = Files(root, [info['tasks_directory']], [info['crontab'], info['state']])
        crontab = gate.read(info['crontab'])
        result = []
        for path in sorted((root / info['tasks_directory']).glob('*.md')):
            rel = path.relative_to(root).as_posix()
            content = gate.read(rel)
            result.append({'name': path.stem, 'path': rel, 'definition': content.decode(), 'version': {'crontab_sha256': digest(crontab), 'task_sha256': digest(content)}})
        status = {'status': '未知', 'next_wake': None}
        try:
            recorded = unique_json(gate.read(info['state']))
            status = {key: recorded.get(key) for key in ('status', 'phase', 'next_wake', 'timezone')}
        except FileNotFoundError:
            pass
        return {'items': result, 'crontab': crontab.decode(), 'version': {'crontab_sha256': digest(crontab), 'task_sha256': None}, 'recorded': status}

    def tasks(self):
        connection = self.connection.status()
        return {**self.task_snapshot(), 'available': connection['available'], 'connection': connection}

    def validate(self, payload):
        if not isinstance(payload, dict):
            raise ValueError('请求必须为 JSON 对象')
        if not isinstance(payload.get('id'), str):
            raise ValueError('请求 ID 必须为 UUID 字符串')
        uuid.UUID(payload['id'])
        if payload['id'] != str(uuid.UUID(payload['id'])):
            raise ValueError('请求 ID 必须为规范 UUID')
        if payload.get('action') == 'execute':
            if set(payload) - {'id', 'action', 'protocol', 'prompt', 'parent_id', 'activities'} or not {'id', 'action', 'protocol', 'prompt'} <= set(payload):
                raise ValueError('未知执行请求字段')
            protocols = self.settings.data['execution']['protocols']
            if payload['protocol'] not in protocols or payload['protocol'] == 'schedule':
                raise ValueError('请选择已登记的执行协议。请在“调度任务”页维护调度。')
            if not isinstance(payload['prompt'], str) or not 1 <= len(payload['prompt'].strip()) <= 30000:
                raise ValueError('请填写公司名称、证券代码或本次补充说明（最多 30000 字）。')
            if not self.settings.data['execution']['provider'] or not self.agent_home:
                raise ValueError('尚未配置 runner provider 和专用 Codex home')
            if payload['protocol'] == 'activity' and 'parent_id' not in payload:
                from .activities import PROTOCOL, validate_selection
                if protocols['activity']['path'] != PROTOCOL:
                    raise ValueError('请核对活动协议登记。')
                validate_selection(self.settings, payload.get('activities'))
            elif 'activities' in payload:
                raise ValueError('仅新建活动任务时可以选择场次。')
            if 'parent_id' in payload:
                parent = self.get(payload['parent_id'])
                if parent['payload']['action'] != 'execute' or parent['payload']['protocol'] != payload['protocol'] or parent['status'] not in ('finished', 'failed', 'interrupted_checked'):
                    raise ValueError('只能接续同一协议下运行已结束、失败或已核对中断情况的任务。')
        elif payload.get('action') == 'schedule':
            validate_schedule_payload(payload)
            if not self.scheduler()['remote']:
                raise ValueError('尚未配置原调度 Agent 的本机通信端点')
            self.check_task_version(payload)
        else:
            raise ValueError('未知请求类型')

    def check_task_version(self, payload):
        tasks = self.task_snapshot()
        item = next((x for x in tasks['items'] if x['name'] == payload['task']), None)
        if (payload['operation'] == 'create') == (item is not None):
            raise Conflict('任务已存在或已删除，请刷新')
        expected = item['version'] if item else tasks['version']
        if payload['version'] != expected:
            raise Conflict('调度配置已变化，请刷新并重新提交')

    def submit(self, payload):
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        # Idempotent replay remains readable even after configuration changes.
        with self.db() as db:
            row = db.execute('SELECT payload FROM jobs WHERE id=?', (payload.get('id') if isinstance(payload, dict) else None,)).fetchone()
            if row:
                if row['payload'] != encoded:
                    raise Conflict('同一请求 ID 不允许改变输入')
                return self.get(payload['id'])
        self.validate(payload)
        with self.db() as db:
            try:
                db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?)', (payload['id'], encoded, 'queued', now(), now(), None))
            except sqlite3.IntegrityError:
                row = db.execute('SELECT payload FROM jobs WHERE id=?', (payload['id'],)).fetchone()
                if row['payload'] != encoded:
                    raise Conflict('同一请求 ID 不允许改变输入')
        return self.get(payload['id'])

    def update(self, job_id, status, result):
        with self.db() as db:
            db.execute('UPDATE jobs SET status=?, updated=?, result=? WHERE id=?', (status, now(), json.dumps(result, ensure_ascii=False), job_id))

    def get(self, job_id):
        if not isinstance(job_id, str) or str(uuid.UUID(job_id)) != job_id:
            raise ValueError('无效请求 ID')
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if row is None:
            raise ValueError('请求不存在')
        data = dict(row)
        data['payload'] = json.loads(data['payload'])
        data['result'] = json.loads(data['result']) if data['result'] else None
        if data['status'] in ('submitted', 'unknown') and data['payload']['action'] == 'schedule':
            try:
                self.receipt(data)
            except (ValueError, OSError):
                data['receipt_error'] = '调度回执异常，保持原状态，请核对原调度记录。'
        return data

    def receipt(self, data):
        info = self.scheduler()
        rel = info['receipts_directory'] + '/' + data['id'] + '.json'
        try:
            receipt = unique_json(Files(self.settings.root, [info['receipts_directory']]).read(rel))
        except FileNotFoundError:
            return
        if (not isinstance(receipt, dict) or receipt.get('request_id') != data['id'] or
            receipt.get('task') != data['payload']['task'] or receipt.get('operation') != data['payload']['operation'] or
            receipt.get('status') not in ('applied', 'needs_input', 'failed') or
            not isinstance(receipt.get('summary'), str) or not receipt['summary'].strip()):
            raise ValueError('原调度回执无效，不能确认已生效')
        self.update(data['id'], receipt['status'], receipt)
        data.update(status=receipt['status'], result=receipt)

    def list(self):
        with self.db() as db:
            ids = [row['id'] for row in db.execute("""
                SELECT id FROM jobs
                WHERE status IN ('queued','running','dispatching','interrupted','submitted','unknown')
                   OR id IN (SELECT id FROM jobs ORDER BY created DESC LIMIT 100)
                ORDER BY created DESC
            """)]
        return [self.get(job_id) for job_id in ids]

    def run_one(self):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM jobs WHERE status='interrupted' LIMIT 1").fetchone():
                return False
            row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if row is None:
                return False
            payload = json.loads(row['payload'])
            state = 'running' if payload['action'] == 'execute' else 'dispatching'
            db.execute('UPDATE jobs SET status=?,updated=? WHERE id=?', (state, now(), row['id']))
        directory = self.state / row['id']
        started = time.monotonic()
        try:
            directory.mkdir(exist_ok=False)
            (directory / 'input.json').write_text(row['payload'])
            if payload['action'] == 'execute':
                self.execute(payload, directory, started)
            else:
                self.dispatch(payload, directory, started)
        except Exception as exc:
            # An exception after queue dispatch has an unknown outcome. Never replay it.
            self.update(row['id'], 'failed' if payload['action'] == 'execute' else 'unknown', {'error': str(exc), 'elapsed_seconds': time.monotonic() - started})
        return True

    def reconcile(self, job_id, confirmed):
        if confirmed is not True:
            raise ValueError('需要明确确认已核对原执行结束')
        row = self.get(job_id)
        if row['status'] != 'interrupted' or row['payload']['action'] != 'execute':
            raise ValueError('该请求无需执行中断核对')
        self.update(job_id, 'interrupted_checked', {'summary': '用户已核对原执行进程结束；未重派原请求', 'previous_result': row['result'], 'checked_at': now()})
        return self.get(job_id)

    def execute(self, payload, directory, started):
        protocol = self.settings.data['execution']['protocols'][payload['protocol']]['path']
        gate = Files(self.settings.root, ['handbook'], ['AGENTS.md'])
        protocol_bytes, agent_bytes = gate.read(protocol), gate.read('AGENTS.md')
        (directory / 'protocol.md').write_bytes(protocol_bytes)
        (directory / 'AGENTS.md').write_bytes(agent_bytes)
        versions = {'protocol': protocol, 'protocol_sha256': digest(protocol_bytes), 'agents_sha256': digest(agent_bytes)}
        (directory / 'versions.json').write_text(json.dumps(versions, ensure_ascii=False))
        instructions = (
            f'项目根目录：{self.settings.root}\n读取项目 AGENTS.md 和公司目录内适用的指令。'
            f'本次请求启动时保存的 {protocol} 副本：{directory / "protocol.md"}（SHA256 {versions["protocol_sha256"]}）。'
            '协议内相对链接以源协议位置解析，项目相对路径以项目根目录为基准。\n'
        )
        if 'parent_id' in payload:
            parent = self.get(payload['parent_id'])
            instructions += (
                f'本次接续原网站请求 {parent["id"]}，原请求目录为 {self.state / parent["id"]}。'
                '先沿关联请求核对原输入、协议副本和实际输出，读回原任务记录中的接续说明（RESUME）及所引依据。'
                '保留原任务 ID。沿用原任务已核定的公司、目标市场、期间、清单、固定截止日及时区。'
                '仅按用户明确补充调整，不因本次缺省而按新的启动日重算。保留原场次、用途、限制和登记分工。原核定范围无法恢复时，仅暂停依赖部分并说明。'
                '对照原任务与本次请求的协议和依赖版本，说明采用的版本及变更影响，禁止静默切换。'
                '从未完成或受变化影响的步骤继续。写入、派发或通知结果未知时先按原身份对账，禁止重复执行。\n'
            )
        else:
            instructions += (
                '按本次请求保存的协议副本执行。用户明确输入优先，未填写的可选项采用本轮协议内置默认值。'
                '首次启动时固定并记录授权范围、信息截止及时区。默认值足以确定的事项直接推进。\n'
            )
        if 'activities' in payload:
            from .activities import instructions as activity_instructions
            instructions += activity_instructions(payload['activities'])
        instructions += (
            '按 handbook/README.md 的“分步执行与接续”核定本轮交付终点，按所选协议读取适用的总纲、模板和规则，'
            '在任务记录中保留实际依赖版本、已核成果和接续依据。预填的公司及证券列表仅提供身份，不等于授权全部上市市场的全部资料。'
            '按协议核实适用的证券、市场、资料用途和范围。仅在用户授权范围内执行。调用其他协议时继承已核输入，不用独立启动默认值扩大范围。'
            '缺少必要输入或必须先取得用户裁决时，仅暂停依赖该输入或裁决的部分，继续可独立执行的工作。'
            '按 handbook/README.md 的“公司登记分工”核定唯一维护者，合并并读回前保留登记待交接，只补未完成部分。'
            '研究任务按“研究取数与截止”核验截止时点可用性。涉及定性或估值时遵循“定性与估值的独立挑战”，无法安排时复查相同问题，在底稿和汇报中注明非独立复查及原因。'
            '按责任协议逐项验收，分别报告实际交付、缺口和接续条件。原输出、运行结束、交审或同意继续均不代替入库批准。'
            '不得启动第二套调度循环。\n\n用户任务：\n阅读并执行 ' + protocol +
            ' 协议，严格遵循 AGENTS.md。\n' + payload['prompt']
        )
        prompt = directory / 'prompt.md'
        prompt.write_text(instructions)
        raw, stderr = directory / 'events.jsonl', directory / 'runtime.stderr'
        argv = [self.runner, '--provider', self.settings.data['execution']['provider'], '--cwd', str(self.settings.root),
                '--no-persist', '--full-access', '--prompt-file', str(prompt), '--output', str(raw), '--stderr', str(stderr)]
        with (directory / 'stdout').open('wb') as out, (directory / 'stderr').open('wb') as err:
            result = subprocess.run(argv, cwd=self.settings.root, stdin=subprocess.DEVNULL, stdout=out, stderr=err, close_fds=True)
        record = {'exit_code': result.returncode, 'elapsed_seconds': time.monotonic() - started, 'versions': versions}
        try:
            summary = unique_json((directory / 'stdout').read_bytes())
            if not isinstance(summary, dict) or summary.get('schema_version') != 2 or summary.get('source') != 'subagent_report':
                raise ValueError('runner 未返回有效 schema2 汇总')
            if type(summary.get('runtime_exit_code')) is not int or not isinstance(summary.get('final_answer'), (str, type(None))):
                raise ValueError('runner 原生退出码或最终答复类型无效')
        except ValueError as error:
            self.update(payload['id'], 'failed', {**record, 'error': str(error) + '；请查看原始日志'})
            return
        self.update(payload['id'], 'finished' if result.returncode == 0 and summary['runtime_exit_code'] == 0 else 'failed',
                    {**record, 'runner': summary})

    def dispatch(self, payload, directory, started):
        # A pre-upgrade queued request has no evidence of whole-task consent.
        if payload['operation'] == 'run' and 'scope' not in payload:
            self.update(payload['id'], 'needs_input', {'summary': '旧请求未记录范围，尚未投递。请核对原授权后明确范围。'})
            return
        try:
            validate_schedule_payload(payload)
            self.check_task_version(payload)
            connection = self.connection.status()
            if not connection['available']:
                raise ValueError(connection['message'])
        except (ValueError, Conflict) as error:
            self.update(payload['id'], 'failed', {'error': str(error), 'message': '尚未投递，可刷新后重新提交'})
            return
        info = self.scheduler()
        request_dir = self.settings.root / 'records/website/requests'
        request_dir.mkdir(parents=True, exist_ok=True)
        target = request_dir / (payload['id'] + '.json')
        request = {**payload, 'web_submitted_at': self.get(payload['id'])['created']}
        with target.open('x') as handle:
            json.dump(request, handle, ensure_ascii=False, indent=2)
        receipt = self.settings.root / info['receipts_directory'] / (payload['id'] + '.json')
        receipt.parent.mkdir(parents=True, exist_ok=True)
        outcome = self.connection.submit(request)
        for channel in ('stdout', 'stderr'):
            (directory / channel).write_text(outcome.get(channel, ''))
        self.update(payload['id'], outcome['status'], {**outcome['result'], 'elapsed_seconds': time.monotonic() - started})

    def log(self, job_id, channel, offset):
        self.get(job_id)
        if channel not in ('stdout', 'stderr', 'events.jsonl', 'runtime.stderr') or not isinstance(offset, int) or offset < 0:
            raise ValueError('无效日志参数')
        path = self.state / job_id / channel
        if not path.exists():
            return {'text': '', 'next_offset': offset, 'eof': True}
        with path.open('rb') as handle:
            handle.seek(offset)
            chunk = handle.read(65536)
            eof = len(chunk) < 65536
            decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
            text = decoder.decode(chunk, final=eof)
            pending, _ = decoder.getstate()
            return {'text': text, 'next_offset': offset + len(chunk) - len(pending), 'eof': eof}

    def work(self):
        while not self.stop.is_set():
            if not self.run_one():
                self.stop.wait(0.5)
