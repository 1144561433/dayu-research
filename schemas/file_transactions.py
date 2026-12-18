"""Local cooperative file transactions; lock files are stable and never removed."""
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import tempfile
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# Windows reports a held byte-range lock as EACCES/EDEADLOCK rather than EAGAIN.
_CONTENTION = frozenset({errno.EACCES, errno.EAGAIN, errno.EDEADLOCK})


def _win_lock(handle, blocking):
    # msvcrt locks the range starting at the current file position, so every
    # acquisition anchors at byte 0 to keep flock's whole-file scope.
    handle.seek(0)
    delay = 0.005
    while True:
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError as error:
            if error.errno not in _CONTENTION:
                raise
            if not blocking:
                raise BlockingIOError(error.errno,
                                      error.strerror or "Resource temporarily unavailable") from error
            time.sleep(delay)
            delay = min(delay * 2, 0.1)


def lock_ex(handle):
    """Blocking exclusive lock held until the handle closes."""
    if os.name == "nt":
        _win_lock(handle, blocking=True)
    else:
        fcntl.flock(handle, fcntl.LOCK_EX)


def lock_ex_nb(handle):
    """Non-blocking exclusive lock; raises BlockingIOError when already held."""
    if os.name == "nt":
        _win_lock(handle, blocking=False)
    else:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def lock_un(handle):
    """Release the lock. Releasing a lock this handle does not hold is a no-op."""
    if os.name == "nt":
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError as error:
            if error.errno not in _CONTENTION:
                raise
    else:
        fcntl.flock(handle, fcntl.LOCK_UN)


def sync_directory(directory):
    """Flush a completed rename so it survives a crash.

    Windows has no directory fsync and refuses to fsync a directory handle, but
    os.replace() is already atomic there, so the durability step is unnecessary.
    """
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def locked(path):
    path = Path(path).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError('事务目标不得为符号链接')
    path = path.resolve()
    with path.with_name('.' + path.name + '.lock').open('a') as handle:
        lock_ex(handle)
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
        sync_directory(path.parent)
        if path.read_bytes() != encoded:
            raise ValueError('保存读回不一致')
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
