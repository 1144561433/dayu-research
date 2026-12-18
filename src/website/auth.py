"""Disk-backed accounts and revocable sessions, owned only by the Web role."""
from contextlib import contextmanager
import getpass
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time


SESSION_SECONDS = 43200


def database_path(control):
    return Path(control) / 'web-state/auth/auth.sqlite3'


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3,
                          dklen=32, maxmem=128 * 1024 * 1024)


def valid_password(value):
    return isinstance(value, str) and 1 <= len(value) <= 1024


class AuthStore:
    def __init__(self, path):
        self.path = Path(path).absolute()
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or self.path.parent.is_symlink():
            raise ValueError('认证数据库必须是专属目录中的普通文件')
        with self.db() as db:
            if not db.execute('SELECT 1 FROM users LIMIT 1').fetchone():
                raise ValueError('尚未初始化网站账号')
            row = db.execute("SELECT value FROM metadata WHERE name='signing_key'").fetchone()
            if row is None or len(row[0]) != 32:
                raise ValueError('认证数据库缺少签名密钥')
            self.signing_key = row[0]

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    @classmethod
    def initialize(cls, path, password, username='user'):
        if not valid_password(password) or not isinstance(username, str) or not 1 <= len(username) <= 100:
            raise ValueError('请填写用户名及密码（密码最多1024字）')
        path = Path(path).absolute()
        # Installation/CLI only: never follow a mutable alias into another directory.
        if path.parent.resolve() != path.parent:
            raise ValueError('认证目录不能是符号链接')
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        except FileExistsError:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('认证数据库不能有文件别名')
        else:
            os.close(fd)
        salt = secrets.token_bytes(16)
        hashed = password_hash(password, salt)
        # `with sqlite3.connect(...)` only ends the transaction; the handle must be
        # closed explicitly or Windows keeps auth.sqlite3 locked through cleanup.
        db = sqlite3.connect(path)
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, algorithm TEXT NOT NULL, salt BLOB NOT NULL, password_hash BLOB NOT NULL)')
                db.execute('CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value BLOB NOT NULL)')
                db.execute('CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, csrf TEXT NOT NULL, expires REAL NOT NULL)')
                db.row_factory = sqlite3.Row
                users = db.execute('SELECT * FROM users').fetchall()
                if users:
                    if len(users) != 1 or users[0]['username'] != username or not cls.verifies(users[0], password):
                        raise ValueError('账号已初始化，不能覆盖现有凭据')
                else:
                    db.execute('INSERT INTO users(username,algorithm,salt,password_hash) VALUES (?,?,?,?)', (username, 'scrypt-v1', salt, hashed))
                db.execute("INSERT OR IGNORE INTO metadata VALUES ('signing_key',?)", (secrets.token_bytes(32),))
        finally:
            db.close()
        path.chmod(0o600)
        return cls(path)

    @staticmethod
    def verifies(row, password):
        if not valid_password(password):
            return False
        # Wrong usernames still perform the same KDF, without creating a session.
        salt = row['salt'] if row is not None else bytes(16)
        computed = password_hash(password, salt)
        return row is not None and row['algorithm'] == 'scrypt-v1' and hmac.compare_digest(computed, row['password_hash'])

    def password_matches(self, username, password):
        with self.db() as db:
            row = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
            return self.verifies(row, password)

    def login(self, username, password):
        if not isinstance(username, str) or not 1 <= len(username) <= 100 or not valid_password(password):
            return None
        # Serialize with password changes: a checked old password cannot insert a
        # new valid session after the password-change transaction has committed.
        with self.db(write=True) as db:
            row = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
            if not self.verifies(row, password):
                return None
            token = secrets.token_urlsafe(32)
            db.execute('DELETE FROM sessions WHERE expires<=?', (time.time(),))
            db.execute('INSERT INTO sessions VALUES (?,?,?,?)',
                       (self.token_hash(token), row['id'], secrets.token_urlsafe(32), time.time() + SESSION_SECONDS))
            return token

    @staticmethod
    def token_hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def session(self, token):
        if not isinstance(token, str) or not 1 <= len(token) <= 128:
            return None
        with self.db() as db:
            row = db.execute('SELECT users.id,users.username,sessions.csrf FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=? AND expires>?',
                             (self.token_hash(token), time.time())).fetchone()
            return dict(row) if row else None

    def logout(self, token):
        with self.db(write=True) as db:
            db.execute('DELETE FROM sessions WHERE token_hash=?', (self.token_hash(token),))

    def change_password(self, token, current, new):
        if not valid_password(new):
            raise ValueError('新密码不能为空且不能超过1024字')
        with self.db(write=True) as db:
            row = db.execute('SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=? AND expires>?',
                             (self.token_hash(token), time.time())).fetchone()
            if row is None or not self.verifies(row, current):
                raise ValueError('当前密码不正确或登录已过期')
            salt = secrets.token_bytes(16)
            db.execute("UPDATE users SET algorithm='scrypt-v1',salt=?,password_hash=? WHERE id=?", (salt, password_hash(new, salt), row['id']))
            db.execute('DELETE FROM sessions WHERE user_id=?', (row['id'],))


def migrate_legacy(control):
    """Called by trusted installation while the old Web is stopped."""
    path, legacy = database_path(control), Path(control) / 'web-token'
    if legacy.exists():
        info = legacy.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('旧口令文件不能有别名')
        password = legacy.read_text().strip()
        store = AuthStore.initialize(path, password)
        if not store.password_matches('user', password):
            raise ValueError('旧口令与已初始化账号不一致，未删除旧文件')
        legacy.unlink()  # Only after committed credentials have been re-verified.
        return store
    if not path.exists():
        raise ValueError('请先运行 .venv/bin/python -m src.website.auth init 初始化网站密码')
    return AuthStore(path)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['init'])
    parser.add_argument('--root', type=Path, default=Path.cwd())
    args = parser.parse_args()
    control = args.root.resolve(strict=True) / '.website-control'
    if control.is_symlink():
        raise ValueError('控制目录不能是符号链接')
    password = getpass.getpass('设置初始密码：')
    if password != getpass.getpass('再次输入密码：'):
        raise ValueError('两次输入的密码不一致')
    AuthStore.initialize(database_path(control), password)
    print('账号 user 已初始化；密码以加盐哈希保存。')


if __name__ == '__main__':
    main()
