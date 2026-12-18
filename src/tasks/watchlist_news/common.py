"""Fixed task helpers. Runtime paths are explicit; originals are append-only."""
import hashlib
import json
import re
import time
import uuid
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ASSETS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from schemas.file_transactions import lock_ex, lock_ex_nb, lock_un
from schemas.persistent_paths import record_path

_stage_log_lock = threading.Lock()


def read(path, default=None):
    return json.loads(Path(path).read_text()) if Path(path).exists() else default


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temp.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def capture_id(capture):
    values = [capture.get('path'), capture.get('sha256'), capture.get('text', {}).get('path'),
              capture.get('text', {}).get('sha256')]
    return 'CAP-' + hashlib.sha256(json.dumps(values).encode()).hexdigest()[:24]


def now():
    return datetime.now(timezone.utc).isoformat()


def dt(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError('时间必须带时区')
    return result


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_+.-]+', value) or value in ('.', '..'):
        raise ValueError('非法本地标识')
    return value


def inside(run, relative):
    run = record_path(run)
    path = record_path(run / relative)
    if not path.is_relative_to(run):
        raise ValueError('路径超出本轮目录')
    return path


def fingerprint():
    assets = {p.relative_to(ASSETS).as_posix(): sha(p) for p in sorted(ASSETS.rglob('*'))
              if p.is_file() and p.suffix in ('.py', '.json', '.md') and '__pycache__' not in p.parts}
    from src.tasks import company_scope
    from src.notifications import imessage, transport
    assets['src/tasks/append_journal.py'] = sha(ROOT / 'src/tasks/append_journal.py')
    assets['src/research_tools/capture.py'] = sha(ROOT / 'src/research_tools/capture.py')
    for shared in (Path(company_scope.__file__), Path(imessage.__file__), Path(transport.__file__),
                   company_scope.REGISTRY, company_scope.CONTRACT, company_scope.CONTRACT.with_name('schema.json')):
        assets[shared.relative_to(company_scope.ROOT).as_posix()] = sha(shared)
    return assets


@contextmanager
def locked(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open('a') as handle:
        lock_ex_nb(handle)
        try:
            yield
        finally:
            lock_un(handle)


def context(run, mutable=True, allow_cancelled=False):
    run = record_path(run)
    if run.name.startswith('.init-'):
        raise ValueError('初始化暂存目录不是可执行运行')
    meta = read(run / 'run.json')
    if not meta or meta.get('asset_contract') != 1:
        raise ValueError('只接受固定入口创建的运行；旧运行只读保留')
    if meta.get('status') == 'cancelled' and not allow_cancelled:
        raise ValueError('已取消运行禁止接续；保留原资料及取消依据')
    if mutable and meta.get('status') == 'finalized':
        raise ValueError('已完成运行不可覆盖')
    if mutable and ((run/'workpapers/final_qa.json').exists()
                    or meta.get('output_dir') and (Path(meta['output_dir']) / '自选股新闻汇总.md').exists()):
        raise ValueError('已固定审核结果，不可覆盖；中断时沿原轮恢复 finalize')
    return run, meta


@contextmanager
def timed_stage(run, stage, details=None, started_at=None, started_tick=None):
    """Append paired records; failures retain a real end time without error payloads."""
    path = Path(run) / 'workpapers/stages.jsonl'
    stage_id = uuid.uuid4().hex
    started = started_at or now()
    tick = time.monotonic() if started_tick is None else started_tick
    def append(row):
        with _stage_log_lock, path.open('a') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    append(dict(stage=stage, stage_id=stage_id, event='started', at=started,
                assets=fingerprint(), **(details or {})))
    status, error = 'completed', None
    try:
        yield
    except BaseException as exc:
        status, error = 'failed', type(exc).__name__
        raise
    finally:
        append(dict(stage=stage, stage_id=stage_id, event='finished', status=status,
                    started_at=started, completed_at=now(), elapsed_seconds=round(time.monotonic()-tick, 6),
                    error_type=error))
