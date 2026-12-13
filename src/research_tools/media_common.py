"""Byte identities and private local snapshots for trial media operations.

No media decoding, model loading or company-specific policy runs on import.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import re
import stat
import signal
import threading
import tempfile

from .artifacts import within_directory


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CHUNK_SIZE = 1024 * 1024


@contextmanager
def termination_signal():
    # A library caller in another thread owns its own cancellation. In the main
    # thread, turn SIGTERM into the same cleanup path as Ctrl-C and restore the
    # host's handler afterwards. SIGKILL cannot be intercepted.
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, frame):
        raise KeyboardInterrupt("SIGTERM")
    signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextmanager
def register_child():
    """Defer cancellation only until the parent can clean up its child."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = []
    previous = {}
    def defer(number, frame):
        pending.append((number, frame))
    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            handler = signal.getsignal(number)
            if callable(handler):
                previous[number] = handler
                signal.signal(number, defer)
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if pending:
            number, frame = pending[0]
            previous[number](number, frame)


def _source_file(path: str | Path) -> Path:
    source = Path(path).resolve(strict=True)
    if not stat.S_ISREG(source.stat().st_mode):
        raise ValueError(f"Not a regular local file: {source}")
    return source


def _expected_digest(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("expected_sha256 must contain exactly 64 hexadecimal characters")
    return value.lower()


def file_identity(path: str | Path) -> dict:
    """Stream a regular file; identity is about bytes, not source authority."""
    source = _source_file(path)
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(_CHUNK_SIZE), b""):
            digest.update(block)
            size += len(block)
    return {"path": str(source), "sha256": digest.hexdigest(), "bytes": size}


@contextmanager
def snapshot_file(path: str | Path, expected_sha256: str | None = None):
    """Yield a private copy and the identity of exactly the bytes copied.

    Consumers must decode this copy, not reopen the original. The temporary
    directory exists only inside this context, including on consumer failure.
    An expected digest binds the copy to the caller's previously selected bytes.
    """
    expected = _expected_digest(expected_sha256)
    source = _source_file(path)
    with tempfile.TemporaryDirectory(prefix="research-media-") as directory:
        target = Path(directory) / ("source" + source.suffix)
        digest = hashlib.sha256()
        size = 0
        with source.open("rb") as incoming, target.open("xb") as outgoing:
            for block in iter(lambda: incoming.read(_CHUNK_SIZE), b""):
                outgoing.write(block)
                digest.update(block)
                size += len(block)
        identity = {"path": str(source), "sha256": digest.hexdigest(), "bytes": size}
        if expected is not None and identity["sha256"] != expected:
            raise ValueError(f"Source hash mismatch: {source}")
        yield target, identity


def check_output_path(path: str | Path) -> Path:
    """Reject existing outputs and the project's formal data/source directories.

    This is a preflight check, not a reservation. Callers must still publish
    files atomically without replacement or reserve a new directory with mkdir.
    """
    output = Path(path).absolute()
    resolved = output.resolve(strict=False)
    protected = ("data", "1财报", "orch/companies", "records/companies", "records/scheduler", "records/disclosure", "records/patrol", "records/news", "records/website")
    for relative in protected:
        if within_directory(resolved, _PROJECT_ROOT / relative):
            raise ValueError(f"Trial output is not allowed in {relative}: {output}")
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Output already exists: {output}")
    return output
