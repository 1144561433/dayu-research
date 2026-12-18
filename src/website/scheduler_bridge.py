"""Narrow sibling service: fixed scheduler health and structured queue requests only."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import socketserver
import sqlite3
import subprocess
import time

from .data import Conflict
from .ipc import Client, Handler, _HAS_UNIX, publish_endpoint
from .schedule_request import queue_message, validate_bridge_request
from .scheduler import Scheduler


class BridgeClient:
    def __init__(self, path, token):
        self.client = Client(path, token, timeout=40) if path else None

    def status(self):
        try:
            if self.client:
                return self.client.call('status')
        except (OSError, ValueError):
            pass
        return {'available': False, 'state': 'bridge_offline', 'message': '网站调度通信代理未连接，请检查 start-scheduler-bridge 服务后刷新。'}

    def submit(self, request):
        if not self.client:
            raise ValueError('网站调度通信代理未连接')
        return self.client.call('submit', request=request)


class Bridge:
    def __init__(self, settings, state, codex):
        self.settings, self.state, self.codex = settings, Path(state), str(codex)
        self.state.mkdir(parents=True, exist_ok=True)
        self.endpoint = Scheduler(settings)
        self.database = self.state / 'requests.sqlite3'
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, digest TEXT NOT NULL, status TEXT NOT NULL, result TEXT)')
            db.execute("UPDATE requests SET status='unknown' WHERE status='dispatching'")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def status(self):
        return self.endpoint.status()

    def dispatch(self, method, args):
        if method == 'status' and not args:
            return self.status()
        if method == 'submit' and set(args) == {'request'}:
            return self.submit(args['request'])
        raise ValueError('调度通信代理只接受固定状态查询和结构化任务请求')

    def outcome(self, identifier):
        with self.db() as db:
            row = db.execute('SELECT * FROM requests WHERE id=?', (identifier,)).fetchone()
        result = {'status': row['status'] if row['status'] != 'dispatching' else 'unknown',
                  'result': json.loads(row['result']) if row['result'] else {'message': '投递结果未核清，不自动重试'}}
        for channel in ('stdout', 'stderr'):
            path = self.state / identifier / channel
            result[channel] = path.read_bytes()[:131072].decode(errors='replace') if path.exists() else ''
        return result

    def submit(self, request):
        # Round-trip into a private value so a concurrent caller cannot mutate it.
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True)
        request = json.loads(encoded)
        validate_bridge_request(request)
        fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
        identifier = request['id']
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT digest FROM requests WHERE id=?', (identifier,)).fetchone()
            if row:
                if row['digest'] != fingerprint:
                    raise Conflict('同一通信请求 ID 不允许改变输入')
                return self.outcome(identifier)
            db.execute('INSERT INTO requests VALUES (?,?,?,NULL)', (identifier, fingerprint, 'dispatching'))
        started = time.monotonic()
        status, result = 'unknown', {'message': '投递结果未核清，不自动重试'}
        try:
            connection = self.status()
            if not connection['available']:
                status, result = 'failed', {'error': connection['message'], 'message': '尚未投递'}
            else:
                directory = self.state / identifier
                directory.mkdir()
                (directory / 'request.json').write_text(encoded)
                info = self.settings.data['execution']['scheduler']
                argv = [self.codex, 'queue', '--remote', info['remote'], '--thread', info['thread'], '--message', queue_message(self.settings, request)]
                with (directory / 'stdout').open('wb') as out, (directory / 'stderr').open('wb') as err:
                    process = subprocess.run(argv, cwd=self.settings.root, stdin=subprocess.DEVNULL, stdout=out, stderr=err, close_fds=True, timeout=30)
                status = 'submitted' if process.returncode == 0 else 'unknown'
                result = {'exit_code': process.returncode, 'message': '已投递，等待原调度回执' if process.returncode == 0 else '投递结果未核清，不自动重试'}
        except Exception as error:
            result = {'error': str(error), 'message': '投递结果未核清，不自动重试'}
        result['elapsed_seconds'] = time.monotonic() - started
        with self.db() as db:
            db.execute('UPDATE requests SET status=?,result=? WHERE id=?', (status, json.dumps(result, ensure_ascii=False), identifier))
        return self.outcome(identifier)


class BridgeServer(socketserver.ThreadingUnixStreamServer if _HAS_UNIX else socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, path, token, bridge):
        self.token, self.bridge = token, bridge
        if _HAS_UNIX:
            super().__init__(str(path), Handler)
            os.chmod(path, 0o600)
        else:
            super().__init__(('127.0.0.1', 0), Handler)
            publish_endpoint(path, self.server_address)

    def dispatch(self, method, args):
        return self.bridge.dispatch(method, args)
