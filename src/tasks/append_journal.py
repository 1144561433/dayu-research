"""Single-writer JSONL journal. The caller owns the component's existing lock.

A newline commits a record. Only an uncommitted final fragment is discarded on
recovery; malformed committed records fail closed. No business status is inferred.
"""
import json
import os
from pathlib import Path


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    with path.open('r+b') as stream:
        while True:
            start = stream.tell()
            line = stream.readline()
            if not line:
                break
            if not line.endswith(b'\n'):
                stream.truncate(start)
                stream.flush()
                os.fsync(stream.fileno())
                break
            rows.append(json.loads(line))
    return rows


def append_jsonl(path, row):
    path = Path(path)
    encoded = (json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('ab') as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
