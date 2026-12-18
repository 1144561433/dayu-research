import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.website.app import create_app
from src.website.auth import AuthStore, database_path, migrate_legacy
from src.website.tests.helpers import fixture
from src.website.tests.test_web import FakeA


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture()
        self.addCleanup(self.temp.cleanup)
        self.path = database_path(self.settings.root / '.website-control')
        self.password = 'synthetic-original-password'
        self.auth = AuthStore.initialize(self.path, self.password)

    def test_persisted_username_salts_and_hashes_without_plaintext(self):
        other = AuthStore.initialize(self.settings.root / 'other/auth.sqlite3', self.password, username='other-name')
        self.assertIsNotNone(other.login('other-name', self.password))
        self.assertIsNone(other.login('user', self.password))
        with self.auth.db() as db, other.db() as second:
            first_row = db.execute('SELECT * FROM users').fetchone()
            second_row = second.execute('SELECT * FROM users').fetchone()
            self.assertEqual(first_row['username'], 'user')
            self.assertNotEqual(first_row['salt'], second_row['salt'])
            self.assertNotEqual(first_row['password_hash'], second_row['password_hash'])
        if os.name == 'nt':
            # Windows collapses permissions onto one read-only bit (0o666/0o444),
            # so 0o600 and 0o700 are not observable here; assert what is.
            self.assertTrue(self.path.stat().st_mode & 0o200, '认证数据库不应是只读')
            self.assertTrue(self.path.parent.stat().st_mode & 0o200, '认证目录不应是只读')
        else:
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        for file in self.path.parent.iterdir():
            self.assertNotIn(self.password.encode(), file.read_bytes())

    def test_login_session_expiration_logout_and_restart(self):
        self.assertIsNone(self.auth.login('user', 'wrong'))
        token = self.auth.login('user', self.password)
        restored = AuthStore(self.path)
        self.assertEqual(restored.session(token)['username'], 'user')
        self.assertIsNone(restored.session('forged'))
        with restored.db(write=True) as db:
            self.assertNotEqual(db.execute('SELECT token_hash FROM sessions').fetchone()[0], token)
            db.execute('UPDATE sessions SET expires=?', (time.time() - 1,))
        self.assertIsNone(restored.session(token))
        new_token = restored.login('user', self.password)
        restored.logout(new_token)
        self.assertIsNone(restored.session(new_token))

    def test_change_password_invalidates_all_sessions_but_not_file_key(self):
        first = self.auth.login('user', self.password)
        second = self.auth.login('user', self.password)
        key = self.auth.signing_key
        with self.assertRaises(ValueError):
            self.auth.change_password(first, 'wrong', 'new-password')
        self.assertIsNotNone(self.auth.session(second))
        self.auth.change_password(first, self.password, 'new-password')
        self.assertIsNone(self.auth.session(first))
        self.assertIsNone(self.auth.session(second))
        self.assertIsNone(self.auth.login('user', self.password))
        self.assertIsNotNone(AuthStore(self.path).login('user', 'new-password'))
        self.assertEqual(AuthStore(self.path).signing_key, key)

    def test_migration_commit_before_unlink_and_retry_after_crash(self):
        control = self.settings.root / 'migration/.website-control'
        control.mkdir(parents=True)
        legacy = control / 'web-token'
        legacy.write_text(self.password)
        original_unlink = Path.unlink
        def interrupted_unlink(path, *args, **kwargs):
            if path == legacy:
                raise OSError('synthetic crash after commit')
            return original_unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', interrupted_unlink), self.assertRaises(OSError):
            migrate_legacy(control)
        self.assertTrue(legacy.exists())
        self.assertTrue(AuthStore(database_path(control)).password_matches('user', self.password))
        store = migrate_legacy(control)
        self.assertFalse(legacy.exists())
        self.assertEqual(migrate_legacy(control).signing_key, store.signing_key)
        # An empty file left before SQLite's first commit can also be resumed.
        empty_control = self.settings.root / 'empty/.website-control'
        empty_path = database_path(empty_control)
        empty_path.parent.mkdir(parents=True)
        empty_path.touch()
        (empty_control / 'web-token').write_text(self.password)
        self.assertTrue(migrate_legacy(empty_control).password_matches('user', self.password))

    def test_migration_does_not_overwrite_existing_changed_password(self):
        control = self.settings.root / '.website-control'
        (control / 'web-token').write_text('different-old-password')
        with self.assertRaises(ValueError):
            migrate_legacy(control)
        self.assertTrue((control / 'web-token').exists())
        self.assertTrue(self.auth.password_matches('user', self.password))

    def test_aliases_are_rejected(self):
        alias = self.settings.root / 'alias'
        alias.symlink_to(self.path.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            AuthStore.initialize(alias / 'new.sqlite3', self.password)
        hard = self.path.with_name('hard.sqlite3')
        import os
        os.link(self.path, hard)
        with self.assertRaises(ValueError):
            AuthStore(self.path)

    def test_old_login_cannot_create_session_after_password_change(self):
        token = self.auth.login('user', self.password)
        entered, release = threading.Event(), threading.Event()
        original = self.auth.verifies
        def pause(row, password):
            result = original(row, password)
            if threading.current_thread().name == 'old-login':
                entered.set()
                self.assertTrue(release.wait(5))
            return result
        output, errors = [], []
        def login():
            try: output.append(self.auth.login('user', self.password))
            except Exception as error: errors.append(error)
        def change():
            try: self.auth.change_password(token, self.password, 'new-password')
            except Exception as error: errors.append(error)
        with patch.object(self.auth, 'verifies', side_effect=pause):
            first = threading.Thread(target=login, name='old-login')
            first.start(); self.assertTrue(entered.wait(5))
            second = threading.Thread(target=change)
            second.start(); release.set()
            first.join(10); second.join(10)
        self.assertFalse(errors)
        self.assertEqual(len(output), 1)
        self.assertIsNone(self.auth.session(output[0]))

    def test_web_password_boundary_and_revocation(self):
        origin = {'Origin': 'http://127.0.0.1:8765'}
        with TestClient(create_app(self.settings, self.auth, FakeA(self.settings)), base_url=origin['Origin'], client=('127.0.0.1', 50000)) as client:
            self.assertEqual(client.post('/login', json={'token': self.password}, headers=origin).status_code, 400)
            self.assertEqual(client.post('/login', json={'username': 'user', 'password': self.password}, headers=origin).status_code, 200)
            old_cookie = client.cookies.get('research_session')
            csrf = re.search(r'name="csrf-token" content="([^"]+)"', client.get('/').text)[1]
            payload = {'current_password': self.password, 'new_password': 'new-password', 'confirmation': 'new-password'}
            self.assertEqual(client.post('/api/password', json=payload, headers=origin).status_code, 403)
            headers = {**origin, 'X-CSRF-Token': csrf}
            self.assertEqual(client.post('/api/password', json={**payload, 'username': 'someone-else'}, headers=headers).status_code, 400)
            self.assertEqual(client.post('/api/password', json={**payload, 'confirmation': 'mismatch'}, headers=headers).status_code, 400)
            self.assertEqual(client.post('/api/password', json=payload, headers=headers).status_code, 200)
            self.assertIsNone(self.auth.session(old_cookie))
            self.assertEqual(client.get('/api/companies').status_code, 401)
            self.assertEqual(client.post('/login', json={'username': 'user', 'password': 'new-password'}, headers=origin).status_code, 200)
