"""Read-only health of the configured scheduler; never starts or resumes a thread."""
import json
from pathlib import Path
import socket
import time

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect, unix_connect


def open_endpoint(remote):
    """Connect to the configured scheduler endpoint.

    POSIX uses the Unix socket at `unix://...`. Windows Python exposes no
    AF_UNIX, so there the endpoint is a WebSocket URI (`ws://` / `wss://`).
    """
    if remote.startswith('unix://'):
        if not hasattr(socket, 'AF_UNIX'):
            raise OSError('本平台没有 Unix socket，调度端点须使用 ws:// 地址')
        return unix_connect(remote[len('unix://'):], open_timeout=2, close_timeout=.1,
                            max_size=1024 * 1024, proxy=None)
    return connect(remote, open_timeout=2, close_timeout=.1, max_size=1024 * 1024)


class Scheduler:
    def __init__(self, settings):
        self.settings = settings

    def status(self):
        info = self.settings.data['execution']['scheduler']
        if not info['remote'] or not info['thread']:
            return {'available': False, 'state': 'unconfigured', 'message': '尚未配置原调度 Agent 的本机通信端点，请完成网站调度连接配置。'}
        try:
            deadline = time.monotonic() + 3
            with open_endpoint(info['remote']) as connection:
                def request(identifier, method, params):
                    connection.send(json.dumps({'id': identifier, 'method': method, 'params': params}))
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError()
                        response = json.loads(connection.recv(timeout=remaining))
                        if not isinstance(response, dict):
                            raise ValueError('调度服务返回了无效响应，请核对端点及 Codex 版本。')
                        if response.get('id') == identifier:
                            if 'error' in response:
                                raise ValueError('调度服务未能读取指定线程，请确认原线程在该服务上在线。')
                            return response['result']
                request(1, 'initialize', {'clientInfo': {'name': 'research_website', 'version': '1.0'}})
                connection.send(json.dumps({'method': 'initialized', 'params': {}}))
                thread = request(2, 'thread/read', {'threadId': info['thread'], 'includeTurns': False})['thread']
                if thread['id'] != info['thread'] or Path(thread['cwd']).resolve() != self.settings.root:
                    raise ValueError('调度线程身份或项目目录不匹配，请核对连接配置。')
                if thread['status']['type'] not in ('idle', 'active'):
                    raise ValueError('原调度线程尚未就绪，请在原终端恢复该线程。')
            return {'available': True, 'state': 'connected', 'message': '已连接原调度 Agent。'}
        except ValueError as error:
            return {'available': False, 'state': 'unavailable', 'message': str(error)}
        except (OSError, TimeoutError, WebSocketException, KeyError, TypeError):
            return {'available': False, 'state': 'offline', 'message': '无法连接原调度 Agent，请检查原服务、通信地址及 A 的沙箱权限后刷新。'}
