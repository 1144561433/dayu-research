"""Source-owned contracts, watchlist transactions and final-output indexing."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import uuid

from schemas.file_transactions import lock_ex, sync_directory

from .files import Files
from .document_info import HEADER_BYTES, describe, matches_glob


def transcript_revision_pattern(kind, pattern):
    if kind == 'transcript' and pattern == '*-电话会说法脉络.md':
        return pattern[:-3] + '-v[0-9]*.md'
    return None


def is_listed(path, kind, pattern):
    if matches_glob(path, pattern):
        return True
    if transcript_revision_pattern(kind, pattern):
        revision = re.fullmatch(r'(.+)-v([2-9]|[1-9]\d+)\.md', path.name)
        return bool(revision and matches_glob(path.with_name(revision[1] + '.md'), pattern))
    return False


def digest(content):
    return hashlib.sha256(content).hexdigest()


def contract(settings, section):
    path = settings.contracts / settings.data[section]['contract_directory'] / 'validate.py'
    spec = importlib.util.spec_from_file_location('website_' + section, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Only the standard fresh-install locations are optional. Missing overrides
# indicate a configuration error. The sentinel cannot equal a SHA-256 digest.
DEFAULT_OUTPUTS = {'news': 'output/news', 'reports': 'output/report', 'transcript': 'output/transcript'}
MISSING_VERSION = 'absent'


class Conflict(ValueError):
    pass


# Windows has neither O_NOFOLLOW nor directory descriptors; callers pass this
# constant instead of the bare attribute so both platforms share one expression.
_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)


class _Directory:
    """One directory-relative transaction.

    POSIX keeps the descriptor walk (O_NOFOLLOW plus dir_fd) so a swapped
    parent cannot redirect the write. Windows offers neither, so it operates on
    absolute names under a parent the caller already validated with _config().
    """

    def __init__(self, path):
        self.path = Path(path)
        self.fd = None if os.name == 'nt' else os.open(
            self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def open(self, name, flags, mode=0o600):
        if self.fd is None:
            return os.open(self.path / name, flags, mode)
        return os.open(name, flags, mode, dir_fd=self.fd)

    def replace(self, source, target):
        if self.fd is None:
            os.replace(self.path / source, self.path / target)
        else:
            os.replace(source, target, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def unlink(self, name):
        if self.fd is None:
            os.unlink(self.path / name)
        else:
            os.unlink(name, dir_fd=self.fd)

    def sync(self):
        if self.fd is not None:
            os.fsync(self.fd)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)

    @property
    def handle(self):
        """What publish_new expects: the descriptor on POSIX, the path on Windows."""
        return self.path if self.fd is None else self.fd


def publish_new(parent, temporary, target):
    # A link/unlink pair can strand two names for the same file after a crash.
    # Readers deliberately reject such files. Keep first creation exclusive.
    if os.name == 'nt':
        # Windows rename refuses to replace an existing target, which is exactly
        # the exclusive first-creation semantics this helper exists for.
        os.rename(Path(parent) / temporary, Path(parent) / target)
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rename, exclusive = libc.renameatx_np, 0x00000004  # RENAME_EXCL
    else:
        rename, exclusive = libc.renameat2, 1  # Linux RENAME_NOREPLACE
    if rename(parent, os.fsencode(temporary), parent, os.fsencode(target), exclusive):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


class Repository:
    def __init__(self, settings, secret, client=None):
        self.client = client
        self.settings = settings
        self.watch_contract = contract(settings, 'watchlist')
        self.plan_contract = contract(settings, 'disclosure_plan')
        self.files = Files(settings.root, settings.public_roots, [settings.data['disclosure_plan']['path']], secret)
        self.config_files = Files(settings.root, exact=[settings.data['watchlist']['path']])

    def _scope(self):
        try:
            return self.client.call('company_scope')
        except OSError:
            raise ValueError('无法读取登记公司，请检查执行启动器 A 是否在线。') from None

    @staticmethod
    def _version(scope):
        return scope['registry_version'] + ':' + (scope['config_version'] or MISSING_VERSION)

    def watchlist(self, enabled=True):
        scope = self._scope()
        rows = [c for c in scope['companies'] if c['enabled'] is enabled]
        return {'value': {'companies': rows}, 'version': self._version(scope),
                'unmatched_count': scope['unmatched_count'], 'editable': self.settings.shared_watchlist}

    def _config(self):
        rel = self.settings.data['watchlist']['path']
        try:
            raw = self.config_files.read(rel)
        except FileNotFoundError:
            if not self.settings.shared_watchlist:
                raise
            return {'disabled': []}, None
        self.watch_contract.parse_watchlist(raw)
        # Preserve the document shape even when the validator supplies defaults.
        return json.loads(raw), digest(raw)

    def set_enabled(self, name, enabled, version):
        if not isinstance(name, str) or type(enabled) is not bool or not isinstance(version, str):
            raise ValueError('请指定登记公司、启停状态及名单版本。')
        if not self.settings.shared_watchlist:
            raise ValueError('自定义名单只读。请切回任务共用的停用设置后修改。')
        path = self.settings.path('watchlist')
        self._config()  # Reject redirected parents before creating a lock.
        parent = _Directory(path.parent)
        lockname = '.' + path.name + '.lock'
        temp = '.' + path.name + '.website-' + uuid.uuid4().hex
        try:
            with os.fdopen(parent.open(lockname, os.O_WRONLY | os.O_CREAT | _NOFOLLOW), 'w') as holder:
                lock_ex(holder)
                scope = self._scope()
                if version != self._version(scope):
                    raise Conflict('公司登记或停用设置已变化，请刷新后重新修改。')
                row = next((c for c in scope['companies'] if c['company_id'] == name), None)
                if row is None:
                    raise ValueError('找不到对应的登记公司。')
                if row['enabled'] is enabled:
                    return {'ok': True}
                value, original = self._config()
                if original != scope['config_version']:
                    raise Conflict('停用设置已变化，请刷新后重新修改。')
                if enabled:
                    if 'disabled' in value:
                        value['disabled'] = [x for x in value['disabled'] if x != name]
                    ids = scope['disabled_ids'].get(name, [])
                    for legacy in value.get('companies', []):
                        if legacy['company_id'] in ids:
                            legacy['enabled'] = True
                else:
                    value.setdefault('disabled', []).append(name)
                encoded = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
                self.watch_contract.parse_watchlist(encoded)
                fd = parent.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW)
                with os.fdopen(fd, 'wb') as writer:
                    writer.write(encoded)
                    writer.flush()
                    os.fsync(writer.fileno())
                if self._version(self._scope()) != version:
                    raise Conflict('名单在保存前被外部修改，请重读并合并')
                if original is None:
                    try:
                        publish_new(parent.handle, temp, path.name)
                    except FileExistsError as exc:
                        raise Conflict('名单已建立，请刷新后重新修改') from exc
                else:
                    parent.replace(temp, path.name)
                temp = None
                parent.sync()
                if self._config()[1] != digest(encoded):
                    raise Conflict('停用设置读回不一致，请刷新核对。')
                return {'ok': True}
        finally:
            try:
                if temp is not None:
                    parent.unlink(temp)
            except FileNotFoundError:
                pass
            finally:
                parent.close()

    def plan(self):
        rel = self.settings.data['disclosure_plan']['path']
        try:
            content = self.files.read(rel)
        except FileNotFoundError:
            if rel != 'records/disclosure/财报披露计划.json':
                raise
            return {'items': [], 'updated_at': None}
        return self.plan_contract.parse_plan(content)

    def document_info(self, rel, content):
        kind = None
        for candidate in ('news', 'reports', 'transcript'):
            info = self.settings.data[candidate]
            try:
                short = PurePosixPath(rel).relative_to(info['directory'])
            except ValueError:
                continue
            if is_listed(short, candidate, info['include']):
                kind = candidate
                break
        batch = PurePosixPath(rel).parent.name if kind == 'news' else None
        return describe(rel, content, kind, batch)

    def documents(self, kind, company=None):
        if kind not in ('news', 'reports', 'transcript'):
            raise ValueError('未知报告类别')
        info = self.settings.data[kind]
        directory = self.settings.root / info['directory']
        prefixes = None
        if company is not None:
            scope = self._scope()
            companies = scope['companies']
            selected = next((x for x in companies if x['company_id'] == company), None)
            if selected is None:
                raise ValueError('公司不存在')
            if scope['prefix_conflict']:
                raise ValueError('旧名单的报告前缀关联有歧义，请改用登记名配置。')
            aliases = {**scope['prefixes'], **self.settings.data['transcript'].get('company_prefixes', {})}
            def names(row):
                if row['company_id'] in aliases:
                    return set(aliases[row['company_id']])
                result = set()
                for security in row['securities']:
                    result.add(security['ticker'])
                    if security['market'] == 'HK':
                        result.add(security['ticker'].lstrip('0').zfill(4))
                        result.add(security['ticker'].lstrip('0').zfill(5))
                return result
            prefixes = names(selected)
            for other in companies:
                if other['company_id'] != company:
                    for mine in prefixes:
                        for theirs in names(other):
                            if mine == theirs or mine.startswith(theirs + '-') or theirs.startswith(mine + '-'):
                                raise ValueError('报告代码关联有歧义，请配置互不相等且不按连字符互相包含的公司文件前缀')
        result = []
        try:
            self.files.check_directory(info['directory'])
        except FileNotFoundError:
            if info['directory'] != DEFAULT_OUTPUTS[kind]:
                raise
            return []
        candidates = set(directory.glob(info['include']))
        revisions = transcript_revision_pattern(kind, info['include'])
        if revisions:
            candidates.update(p for p in directory.glob(revisions)
                              if is_listed(p.relative_to(directory), kind, info['include']))
        for path in sorted(candidates, reverse=True):
            if path.suffix.lower() != '.md' or (prefixes is not None and not any(path.name.startswith(x + '-') for x in prefixes)):
                continue
            rel = path.relative_to(self.settings.root).as_posix()
            # Opening each candidate also prevents symlinked final-output roots or files.
            with self.files.open(rel) as handle:
                display = self.document_info(rel, handle.read(HEADER_BYTES))
            result.append({'name': path.stem, 'path': rel, 'url': self.files.url(rel),
                           'batch': path.parent.name if kind == 'news' else None, 'display': display})
        result.sort(key=lambda item: (item['display']['sort_key'], item['display']['revision'], item['path']), reverse=True)
        return result
