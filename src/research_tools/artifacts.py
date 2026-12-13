"""Small input snapshots and no-clobber output helpers for trial tools.

These helpers describe bytes, not source authority or business correctness.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import codecs
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any


_byte_read_observer = ContextVar("research_tools_byte_read_observer", default=None)


def within_directory(resolved: Path, directory: Path) -> bool:
    """A resolved path can retain a different spelling on a case-insensitive volume."""
    base = directory.resolve()
    if resolved.is_relative_to(base):
        return True
    if len(resolved.parts) < len(base.parts):
        return False
    try:
        return Path(*resolved.parts[:len(base.parts)]).samefile(base)
    except (FileNotFoundError, NotADirectoryError):
        return False


@contextmanager
def _observe_byte_reads(callback):
    """Observe identities at the read boundary, scoped to one CLI invocation."""
    token = _byte_read_observer.set(callback)
    try:
        yield
    finally:
        _byte_read_observer.reset(token)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bytes_checked(path: str | Path, expected_sha256: str | None = None) -> tuple[bytes, dict]:
    """Read once; identity and all downstream parsing use this same snapshot."""
    source = Path(path).resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"Not a regular file: {source}")
    if expected_sha256 is not None and (not isinstance(expected_sha256, str) or
                                        not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256)):
        raise ValueError("expected_sha256 must contain exactly 64 hexadecimal characters")
    data = source.read_bytes()
    digest = sha256_bytes(data)
    identity = {"path": str(source), "sha256": digest, "bytes": len(data)}
    observer = _byte_read_observer.get()
    if observer is not None:
        observer(dict(identity))
    if expected_sha256 is not None and digest != expected_sha256.lower():
        raise ValueError(f"Source hash mismatch: {source}")
    return data, identity


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number: {value}")


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Non-finite JSON number: {value}")
    return result


def check_html_encoding(content, encoding, tree):
    """Reject ambiguous libxml HTML fallback instead of silently returning mojibake."""
    if encoding is not None or content.isascii() or content.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        return
    if (tree.docinfo.encoding or "").lower() not in ("", "iso-8859-1", "latin-1"):
        return
    for meta in tree.iter("meta"):
        charset = meta.get("charset")
        if not charset and meta.get("http-equiv", "").strip().lower() == "content-type":
            match = re.search(r"(?:^|;)\s*charset\s*=\s*([^;\s]+)", meta.get("content", ""), re.I)
            if match:
                charset = match[1].strip("\"'")
        if charset:
            try:
                if codecs.lookup(charset).name == "iso8859-1":
                    return
            except LookupError:
                pass
            break
    raise ValueError("Non-ASCII HTML has no reliable encoding declaration; verify and supply --encoding")


def strict_json_loads(data: str | bytes) -> Any:
    return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
                      parse_float=_finite_float)


def read_json_checked(path: str | Path, expected_sha256: str | None = None) -> tuple[Any, dict]:
    data, identity = read_bytes_checked(path, expected_sha256)
    return strict_json_loads(data), identity


def write_bytes_new(path: str | Path, data: bytes) -> dict:
    """Atomically publish a complete new file. Existing files/symlinks are never replaced."""
    output = Path(path).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # link, unlike replace/rename, fails atomically if the destination exists.
        os.link(temporary, output)
    finally:
        os.unlink(temporary)
    return {"path": str(output.resolve()), "sha256": sha256_bytes(data), "bytes": len(data)}


def write_json_new(path: str | Path, value: Any) -> dict:
    content = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    return write_bytes_new(path, content)


def new_workpaper_directory(path: str | Path) -> Path:
    """Reserve a new output directory under this checkout's workpapers only."""
    root = (Path(__file__).resolve().parents[2] / "orch/workpapers").resolve()
    output = Path(path).resolve()
    if output == root or not output.is_relative_to(root):
        raise ValueError("Output must be a new directory under this checkout's orch/workpapers/")
    output.mkdir(parents=True, exist_ok=False)
    return output
