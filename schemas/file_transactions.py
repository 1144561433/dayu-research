"""Local cooperative file transactions; lock files are stable and never removed."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile


@contextmanager
def locked(path):
    path = Path(path).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError('事务目标不得为符号链接')
    path = path.resolve()
    with path.with_name('.' + path.name + '.lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield path


def write_json(path, value):
    """Caller holds the common lock through replacement and readback."""
    encoded = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
    write_bytes(path, encoded)


def write_bytes(path, encoded):
    """Atomically replace and read back exact validated bytes under caller's lock."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        if path.read_bytes() != encoded:
            raise ValueError('保存读回不一致')
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
