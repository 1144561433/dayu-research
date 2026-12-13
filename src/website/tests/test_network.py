import unittest
import re

from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from src.website.app import create_app
from src.website.auth import AuthStore
from src.website.network import NetworkPolicy
from src.website.tests.helpers import fixture
from src.website.tests.test_web import FakeA


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.policy = NetworkPolicy({'network': {'listen_host': '0.0.0.0',
            'allowed_cidrs': ['127.0.0.1/32', '::1/128', '192.0.2.0/24']}})

    def test_cidr_boundaries_and_mapped_addresses(self):
        for peer in ('127.0.0.1', '::1', '192.0.2.0', '192.0.2.255', '::ffff:192.0.2.99'):
            with self.subTest(peer=peer): self.assertTrue(self.policy.permits_peer(peer))
        for peer in ('192.0.1.255', '192.0.3.0', '127.0.0.2', '::ffff:192.0.3.1', '2001:db8::1', '', None, 'testclient', '127.0.0.1%lo0'):
            with self.subTest(peer=peer): self.assertFalse(self.policy.permits_peer(peer))
        mapped = NetworkPolicy({'network': {'listen_host': '::', 'allowed_cidrs': ['::ffff:c000:0200/120']}})
        self.assertTrue(mapped.permits_peer('::ffff:192.0.2.99'))
        self.assertFalse(mapped.permits_peer('::ffff:192.0.3.99'))

    def test_legacy_default_and_empty_deny_all(self):
        legacy = NetworkPolicy({})
        self.assertEqual(legacy.listen_host, '127.0.0.1')
        self.assertTrue(legacy.loopback_only)
        self.assertFalse(legacy.permits_peer('192.0.2.1'))
        empty = NetworkPolicy({'network': {'listen_host': '0.0.0.0', 'allowed_cidrs': []}})
        self.assertFalse(empty.permits_peer('127.0.0.1'))

    def test_invalid_configuration_rejected(self):
        for section in (None, [], {}, {'listen_host': 'localhost', 'allowed_cidrs': []},
                        {'listen_host': '0.0.0.0', 'allowed_cidrs': '192.0.2.0/24'},
                        {'listen_host': '0.0.0.0', 'allowed_cidrs': ['192.0.2.1/24']},
                        {'listen_host': '0.0.0.0', 'allowed_cidrs': ['192.0.2.1']},
                        {'listen_host': '0.0.0.0', 'allowed_cidrs': [True]},
                        {'listen_host': '::1%lo0', 'allowed_cidrs': []},
                        {'listen_host': '0.0.0.0', 'allowed_cidrs': [], 'typo': True}):
            with self.subTest(section=section), self.assertRaises(ValueError):
                NetworkPolicy({'network': section})

    def origin(self, host, server=('192.0.2.197', 8765), scheme='http'):
        return self.policy.origin({'server': server, 'scheme': scheme}, Headers({'Host': host}), 8765)

    def test_host_matches_actual_destination_not_allowed_source_range(self):
        self.assertEqual(self.origin('192.0.2.197:8765'), 'http://192.0.2.197:8765')
        self.assertEqual(self.origin('localhost:8765', ('127.0.0.1', 8765)), 'http://localhost:8765')
        self.assertEqual(self.origin('[::1]:8765', ('::1', 8765)), 'http://[::1]:8765')
        self.assertEqual(self.origin('127.0.0.1:8765', ('::ffff:127.0.0.1', 8765)), 'http://127.0.0.1:8765')
        for host in ('192.0.2.198:8765', 'localhost:8765', 'evil.invalid:8765', '0.0.0.0:8765',
                     '192.0.2.197', '192.0.2.197:80', '192.0.2.197:08765',
                     'user@192.0.2.197:8765', '192.0.2.197:8765/path',
                     '192.0.2.197:8765?x', '192.0.2.197:8765#x',
                     '192.0.2.197:8765\\evil', '192.0.2.197:8765\n',
                     '192.0.2.197:8765,evil.invalid', '192.0.002.197:8765', '[192.0.2.197]:8765'):
            with self.subTest(host=host): self.assertIsNone(self.origin(host))

    def test_missing_malformed_or_wildcard_destination_fails_closed(self):
        for server in (None, 1, (), ('192.0.2.197',), ('not-an-ip', 8765),
                       ('0.0.0.0', 8765), ('::', 8765), ('192.0.2.197', 80),
                       ('192.0.2.197', '8765')):
            with self.subTest(server=server): self.assertIsNone(self.origin('192.0.2.197:8765', server))
        self.assertIsNone(self.origin('192.0.2.197:8765', scheme='ftp'))
        duplicate = Headers(raw=[(b'host', b'192.0.2.197:8765')] * 2)
        self.assertIsNone(self.policy.origin({'server': ('192.0.2.197', 8765), 'scheme': 'http'}, duplicate, 8765))

    def test_http_peer_admission_covers_login_static_and_api(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        settings.network = self.policy  # LAN behavior is explicit, independent of sample defaults.
        app = create_app(settings, AuthStore.initialize(settings.root/'auth/auth.sqlite3', 'synthetic-secret'), FakeA(settings))
        for peer, allowed in (('192.0.2.25', True), ('192.0.3.1', False), ('testclient', False)):
            with TestClient(app, base_url='http://192.0.2.197:8765', client=(peer, 50000)) as client:
                for path, ok_status in (('/login', 200), ('/static/site.js', 200), ('/api/companies', 401)):
                    with self.subTest(peer=peer, path=path):
                        self.assertEqual(client.get(path).status_code, ok_status if allowed else 403)
                headers = {'X-Forwarded-For': '127.0.0.1', 'X-Real-IP': '127.0.0.1',
                           'Forwarded': 'for=127.0.0.1;host=127.0.0.1:8765;proto=https'}
                self.assertEqual(client.get('/login', headers=headers).status_code, 200 if allowed else 403)

    def test_lan_login_origin_csrf_and_duplicate_headers(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        settings.network = self.policy
        broker = FakeA(settings)
        base = 'http://192.0.2.197:8765'
        with TestClient(create_app(settings, AuthStore.initialize(settings.root/'auth/auth.sqlite3', 'synthetic-secret'), broker), base_url=base, client=('192.0.2.25', 50000)) as client:
            body = {'username': 'user', 'password': 'synthetic-secret'}
            for origin in ('http://192.0.2.198:8765', 'http://127.0.0.1:8765', 'https://192.0.2.197:8765'):
                self.assertEqual(client.post('/login', json=body, headers={'Origin': origin}).status_code, 403)
            self.assertEqual(client.get('/login', headers=[('Host', '192.0.2.197:8765')] * 2).status_code, 403)
            self.assertEqual(client.post('/login', json=body, headers=[('Origin', base)] * 2).status_code, 403)
            self.assertEqual(client.post('/login', json=body, headers={'Origin': base}).status_code, 200)
            self.assertEqual(client.get('/api/companies').status_code, 200)
            self.assertEqual(client.post('/api/jobs', json={}, headers={'Origin': base}).status_code, 403)
            self.assertEqual(broker.calls, [])
            csrf = re.search(r'name="csrf-token" content="([^"]+)"', client.get('/').text)[1]
            self.assertEqual(client.post('/api/jobs', json={'synthetic': True}, headers={'Origin': base, 'X-CSRF-Token': csrf}).status_code, 200)
            self.assertEqual(broker.calls, [('submit', {'payload': {'synthetic': True}})])
