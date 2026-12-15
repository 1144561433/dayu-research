"""Fixed, authenticated Unix-socket API between sibling Web and A processes."""
import hmac
import json
import os
from pathlib import Path
import socket
import socketserver

from .config import unique_json
from .data import Conflict


class Client:
    def __init__(self, path, token, timeout=20):
        self.path, self.token = str(path), token
        self.timeout = timeout

    def call(self, method, **arguments):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(self.timeout)
            connection.connect(self.path)
            connection.sendall((json.dumps({'token': self.token, 'method': method, 'arguments': arguments}, ensure_ascii=False) + '\n').encode())
            with connection.makefile('rb') as reader:
                result = unique_json(reader.readline())
        if 'error' in result:
            if result.get('conflict'):
                raise Conflict(result['error'])
            raise ValueError(result['error'])
        return result['value']


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, token, jobs):
        self.token, self.jobs = token, jobs
        super().__init__(str(path), Handler)
        os.chmod(path, 0o600)

    def dispatch(self, method, args):
        if method == 'submit' and set(args) == {'payload'}:
            return self.jobs.submit(args['payload'])
        if method == 'activities' and not args:
            from .activities import activities
            return activities(self.jobs.settings)
        if method == 'company_scope' and not args:
            from .registry import company_scope
            return company_scope(self.jobs.settings)
        if method == 'jobs' and not args:
            return self.jobs.list()
        if method == 'tasks' and not args:
            return self.jobs.tasks()
        if method == 'log' and set(args) == {'id', 'channel', 'offset'}:
            return self.jobs.log(args['id'], args['channel'], args['offset'])
        if method == 'reconcile' and set(args) == {'id', 'confirmed'}:
            return self.jobs.reconcile(args['id'], args['confirmed'])
        raise ValueError('未知接口或字段')


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(20)
        try:
            raw = self.rfile.readline(1000001)
            if len(raw) > 1000000 or not raw.endswith(b'\n'):
                raise ValueError('请求过大或不完整')
            request = unique_json(raw)
            if not isinstance(request, dict) or set(request) != {'token', 'method', 'arguments'}:
                raise ValueError('无效通信请求')
            if not isinstance(request['token'], str) or not hmac.compare_digest(request['token'], self.server.token):
                raise ValueError('A 身份验证失败')
            if not isinstance(request['arguments'], dict):
                raise ValueError('无效接口参数')
            result = {'value': self.server.dispatch(request['method'], request['arguments'])}
        except Exception as exc:
            result = {'error': str(exc), 'conflict': isinstance(exc, Conflict)}
        self.wfile.write((json.dumps(result, ensure_ascii=False) + '\n').encode())
