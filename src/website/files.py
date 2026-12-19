"""Capability links and no-symlink descriptor traversal; no arbitrary file endpoint."""
import base64
import errno
import hashlib
import hmac
import os
from pathlib import Path, PurePosixPath
import stat


MAX_DOCUMENT = 16 * 1024 * 1024


class Files:
    def __init__(self, root, roots=(), exact=(), secret=b''):
        self.root, self.roots, self.exact, self.secret = root, tuple(roots), set(exact), secret

    def check(self, rel):
        if not isinstance(rel, str) or '\\' in rel or '\x00' in rel:
            raise ValueError('无效文件路径')
        parts = rel.split('/')
        if any(x in ('', '.', '..') for x in parts) or PurePosixPath(rel).is_absolute():
            raise ValueError('文件路径越界')
        if rel not in self.exact and not any(rel.startswith(prefix + '/') for prefix in self.roots):
            raise ValueError('文件未获准展示')
        return parts

    def _walk(self, parts):
        """Resolve parts under root, refusing symlinks and junctions.

        Windows cannot open a directory descriptor or pass dir_fd, so the
        descriptor walk below is unavailable there. This anchored path walk is
        the closest equivalent the platform offers: it rejects every reparse
        point on the way down and re-checks containment after resolution.
        """
        root = Path(self.root).resolve()
        current = root
        for part in parts:
            current = current / part
            if current.is_symlink() or current.is_junction():
                # POSIX refuses the same path through O_NOFOLLOW, which fails
                # with ELOOP; the contract is OSError, not the ValueError used
                # for traversal and unapproved paths.
                raise OSError(errno.ELOOP, '文件路径越界')
        resolved = current.resolve()
        if resolved != root and root not in resolved.parents:
            raise ValueError('文件路径越界')
        return resolved

    def _directory(self, parts, *, listable=False):
        directory_flags = getattr(os, 'O_SEARCH', getattr(os, 'O_PATH', os.O_RDONLY)) | os.O_DIRECTORY | os.O_NOFOLLOW
        current = os.open(self.root, directory_flags)
        try:
            for index, part in enumerate(parts):
                flags = directory_flags
                if listable and index == len(parts) - 1:
                    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                child = os.open(part, flags, dir_fd=current)
                os.close(current)
                current = child
            return current
        except BaseException:
            os.close(current)
            raise

    def check_directory(self, rel):
        if rel not in self.roots:
            raise ValueError('目录未获准展示')
        if os.name == 'nt':
            with os.scandir(self._walk(rel.split('/'))) as entries:
                next(entries, None)
            return
        directory = self._directory(rel.split('/'), listable=True)
        try:
            # pathlib glob can hide permission errors under an empty result.
            with os.scandir(directory) as entries:
                next(entries, None)
        finally:
            os.close(directory)

    def open(self, rel):
        parts = self.check(rel)
        if os.name == 'nt':
            fd = os.open(self._walk(parts), os.O_RDONLY)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError('只允许无硬链接别名的普通文件')
            except BaseException:
                os.close(fd)
                raise
            return os.fdopen(fd, 'rb')
        current = self._directory(parts[:-1])
        try:
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                os.close(fd)
                raise ValueError('只允许无硬链接别名的普通文件')
            return os.fdopen(fd, 'rb')
        finally:
            os.close(current)

    def read(self, rel):
        with self.open(rel) as handle:
            content = handle.read(MAX_DOCUMENT + 1)
            if len(content) > MAX_DOCUMENT:
                raise ValueError('文档过大，请使用来源附件')
            return content

    def sign(self, rel):
        self.check(rel)
        return hmac.new(self.secret, rel.encode(), hashlib.sha256).hexdigest()

    def verify(self, rel, signature):
        if not hmac.compare_digest(self.sign(rel), signature):
            raise ValueError('无效文档链接')

    def url(self, rel):
        from urllib.parse import urlencode
        return '/read?' + urlencode({'path': rel, 'sig': self.sign(rel)})
