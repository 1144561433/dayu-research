from pathlib import Path
import socket
import threading
import unittest

from src.website.ipc import Client, Server
from src.website.jobs import Jobs
from src.website.tests.helpers import fixture


class IpcTests(unittest.TestCase):
    def test_authentication_and_closed_command_surface(self):
        temp,settings=fixture();self.addCleanup(temp.cleanup)
        jobs=Jobs(settings,settings.root/'state','runner','codex')
        endpoint=settings.root/'broker.sock'
        server=Server(endpoint,'ipc-secret',jobs)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        self.assertEqual(Client(endpoint,'ipc-secret').call('jobs'),[])
        client = Client(endpoint, 'ipc-secret')
        scope = client.call('company_scope')
        self.assertEqual(scope['companies'][0]['display_name'], '示例公司')
        self.assertNotIn('PRIVATE_', str(scope))
        with self.assertRaisesRegex(ValueError, '未知接口'):
            client.call('company_scope', path='records/companies')
        with self.assertRaisesRegex(ValueError,'身份验证'):Client(endpoint,'wrong').call('jobs')
        with self.assertRaisesRegex(ValueError,'未知接口'):Client(endpoint,'ipc-secret').call('shell',command='touch /tmp/no')
        with self.assertRaisesRegex(ValueError,'未知接口'):Client(endpoint,'ipc-secret').call('jobs',extra='forbidden')
