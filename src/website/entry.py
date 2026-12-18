"""Loaded only after the generated launcher has entered its role's Seatbelt."""
import json
import os
from pathlib import Path
import socket
import sys

from .config import Settings


def main():
    role, path = sys.argv[1:]
    runtime = json.loads(Path(path).read_text())
    control, release = Path(runtime['control']), Path(runtime['release'])
    settings = Settings.load(runtime['root'], release / 'config.json', release)
    token = (control / 'ipc/token').read_text().strip() if role in ('web', 'agent') else None
    endpoint = control / 'ipc/broker.sock'
    if role == 'web':
        from .app import create_app
        from .auth import AuthStore, database_path
        from .ipc import Client
        import uvicorn
        app = create_app(settings, AuthStore(database_path(control)), Client(endpoint, token), runtime['port'])
        uvicorn.run(app, host=settings.network.listen_host, port=runtime['port'],
                    proxy_headers=False, access_log=False, log_level='info')
    elif role == 'agent':
        from schemas.file_transactions import lock_ex_nb
        from .ipc import Server
        from .jobs import Jobs
        from .scheduler_bridge import BridgeClient
        # One A per installation, including during restarts. Never unlink a live socket.
        with (control / 'agent-state/service.lock').open('w') as lock:
            lock_ex_nb(lock)
            endpoint.unlink(missing_ok=True)
            scheduler = BridgeClient(control / 'scheduler-ipc/bridge.sock', (control / 'scheduler-ipc/token').read_text().strip())
            jobs = Jobs(settings, control / 'agent-state/jobs', runtime['runner'], runtime['codex'], runtime['agent_home'], scheduler)
            with Server(endpoint, token, jobs) as server:
                jobs.start()
                server.serve_forever()
    elif role == 'scheduler-bridge':
        from schemas.file_transactions import lock_ex_nb
        from .scheduler_bridge import Bridge, BridgeServer
        endpoint = control / 'scheduler-ipc/bridge.sock'
        with (control / 'scheduler-state/service.lock').open('w') as lock:
            lock_ex_nb(lock)
            endpoint.unlink(missing_ok=True)
            bridge = Bridge(settings, control / 'scheduler-state/jobs', runtime['codex'])
            with BridgeServer(endpoint, (control / 'scheduler-ipc/token').read_text().strip(), bridge) as server:
                server.serve_forever()
    else:
        raise ValueError('未知服务角色')
