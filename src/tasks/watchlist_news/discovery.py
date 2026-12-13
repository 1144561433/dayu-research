"""Bound historical discovery work, independently of human coverage approval.

The CLI's .task.lock is held throughout. SQLite owns atomic batch selection and
query acquisition checkpoints. Disposable RSS bytes live outside records/.
"""
import hashlib
import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from common import ASSETS, ROOT, dt, identifier, inside, now, read, sha, write
from schemas.file_transactions import write_bytes


def policy(path=None):
    value = read(path or ASSETS / 'discovery_policy.json')
    if (not isinstance(value, dict) or set(value) != {
            'version', 'recent_hours', 'historical_query_budget', 'index_settle_hours'}
            or value['version'] != 1
            or any(type(value[k]) is not int for k in value if k != 'version')
            or not 1 <= value['recent_hours'] <= 168
            or not 0 <= value['historical_query_budget'] <= 10000
            or not 2 <= value['index_settle_hours'] <= 168):
        raise ValueError('发现策略版本、结构或预算错误')
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Progress:
    """A query checkpoint never means article-body review is complete."""
    def __init__(self, run):
        self.run = run
        self.base = run.parent.parent
        self.path = self.base / 'discovery.sqlite3'
        self.cache = (ROOT / 'orch/news/rss_queries' if self.base == ROOT / 'records/news'
                      else self.base.parent / 'orch/news/rss_queries')
        self.db = sqlite3.connect(self.path)
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS queries '
                            '(id TEXT PRIMARY KEY, last_selected INTEGER NOT NULL, payload TEXT)')
            self.db.execute('CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')

    def close(self):
        self.db.close()

    def reserve(self, identity, jobs, budget, reviewed=None):
        """Freeze batch and fairness cursor in the same transaction, before I/O."""
        with self.db:
            previous = self.db.execute('SELECT payload FROM plans WHERE id=?', (identity,)).fetchone()
            if previous:
                return json.loads(previous[0])
            cursors = dict(self.db.execute('SELECT id, last_selected FROM queries'))
            sequence = max(cursors.values(), default=0) + 1
            reviewed = reviewed or {}
            ordered = sorted((j for j in jobs if j['id'] not in reviewed),
                             key=lambda j: (cursors.get(j['id'], 0), j['day'], j['key']))
            fresh = [job for job in ordered if job['id'] not in cursors]
            revisit = [job for job in ordered if job['id'] in cursors]
            # Service both queues even when new historical days keep arriving.
            # An odd one-item budget alternates; spare capacity serves the other queue.
            fresh_quota = budget // 2 + (budget % 2 if sequence % 2 else 0)
            selected = fresh[:fresh_quota] + revisit[:budget - fresh_quota]
            selected_ids = {job['id'] for job in selected}
            remaining = [job for job in ordered if job['id'] not in selected_ids]
            selected.extend(remaining[:budget - len(selected)])
            selected_ids = {job['id'] for job in selected}
            plan = dict(selected=selected, deferred=[job for job in ordered if job['id'] not in selected_ids])
            if reviewed:
                plan['reviewed'] = {j['id']: reviewed[j['id']] for j in jobs if j['id'] in reviewed}
            self.db.executemany('INSERT INTO queries (id,last_selected) VALUES (?,?) '
                                'ON CONFLICT(id) DO UPDATE SET last_selected=excluded.last_selected',
                                [(job['id'], sequence) for job in selected])
            self.db.execute('INSERT INTO plans VALUES (?,?)', (identity, json.dumps(plan, ensure_ascii=False)))
        return plan

    def saved(self, job):
        row = self.db.execute('SELECT payload FROM queries WHERE id=?', (job['id'],)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def record(self, job, capture):
        # Reused/missing-cache results must not overwrite the original acquisition.
        if capture.get('reused_from') or capture.get('error_type') == 'CheckpointCacheMissing':
            return
        saved = dict(run_id=self.run.name, capture=capture, cache_path=None)
        if capture.get('success'):
            source = self.run / capture['path']
            content = source.read_bytes()
            if hashlib.sha256(content).hexdigest() != capture['sha256']:
                raise ValueError('RSS检查点原件哈希变化')
            destination = self.cache / job['id'] / (capture['sha256'] + '.xml')
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists() or sha(destination) != capture['sha256']:
                write_bytes(destination, content)
            if sha(destination) != capture['sha256']:
                raise ValueError('RSS复用缓存哈希变化')
            saved['cache_path'] = str(destination)
        with self.db:
            self.db.execute('UPDATE queries SET payload=? WHERE id=?',
                            (json.dumps(saved, ensure_ascii=False), job['id']))

    def reuse(self, job, settle_hours, retry_failed):
        saved = self.saved(job)
        if not saved or not saved['capture'].get('success'):
            return None
        capture = saved['capture']
        # Day bounds and retrieval times use the run's frozen scheduling zone.
        day_end = dt(job['day_end'])
        if dt(capture['retrieved_at']) < day_end + timedelta(hours=settle_hours):
            return None  # explicit late-index refresh, not a failed business replay
        cache = Path(saved['cache_path'])
        valid = cache.is_file() and sha(cache) == capture['sha256']
        if not valid and retry_failed:
            return None  # caller explicitly requested recovery of failed inputs
        evidence = dict(run_id=saved['run_id'], retrieved_at=capture['retrieved_at'],
                        sha256=capture['sha256'], cache_path=str(cache))
        if not valid:
            return dict(company_id=job['key'][0], lang=job['key'][1], discovery_source_id=job['key'][2],
                        query=job['key'][3], success=False, retrieved_at=now(),
                        error_type='CheckpointCacheMissing', reused_from=evidence)
        from collect import snapshot
        return {**capture, **snapshot(self.run, job['key'][0], '.xml', cache.read_bytes()),
                'reused_from': evidence, 'reused_at': now()}


def reviewed_queries(run, meta, settings):
    """Only finalized, explicitly audited query groups can outlive their discovery cache."""
    before = read(run / 'workpapers/state_before.json')
    history = before.get('research', {}).get('companies', {})
    by_run = {}
    for cid in meta['windows']:
        for gap in history.get(cid, {}).get('pending_gaps', []):
            if gap.get('history_qa_sha256'):
                by_run.setdefault((gap['run_id'], gap['history_qa_sha256']), []).append(cid)
    verified = {}
    for (rid, expected), companies in by_run.items():
        prior = run.parent / identifier(rid)
        folder = prior / 'workpapers'
        try:
            qa = read(folder / 'final_qa.json', {})
            old = read(prior / 'run.json', {})
            if (old.get('status') != 'finalized' or old.get('run_id') != rid or
                    sha(folder / 'final_qa.json') != expected or
                    sha(folder / 'review.json') != qa['review_sha256'] or
                    sha(inside(prior, qa['data_audit'])) != qa['audit_sha256'] or
                    sha(folder / 'media_discovery_coverage.json') != qa['coverage_sha256'] or
                    sha(folder / 'rss_plan.json') != qa['plan_sha256']):
                continue
            original = read(folder / 'rss_plan.json')['settings']
            if (old['timezone'] != meta['timezone'] or
                    original['index_settle_hours'] < settings['index_settle_hours']):
                continue
            reviewed = read(folder / 'review.json')['companies']
            for cid in companies:
                for key in reviewed[cid]['history_review']['query_ids']:
                    verified[key] = rid
        except (OSError, KeyError, ValueError):
            continue  # Unavailable evidence leaves the affected queries in the work queue.
    return verified


def requirements(run, meta, seeds, sources, query_text, query_alias, group_alias):
    """Derive all required queries from frozen inputs without reserving or fetching."""
    path = run / 'workpapers/discovery_policy.json'
    if meta.get('discovery_policy_sha256'):
        if not path.exists() or sha(path) != meta['discovery_policy_sha256']:
            raise ValueError('发现策略快照缺失或哈希变化')
        settings = policy(path)
    else:
        settings = None  # old runs retain their original full-window query plan
    channels = [('en', 'broad', ()), ('zh', 'broad', ())] + [
        (s['language'], s['source_id'], s['domains']) for s in sources.values() if s['enabled']]
    recent_starts, primary, historical = {}, [], []
    companies = {c['company_id']: c for c in read(run / 'originals/watchlist.json')['companies']}
    if sha(run / 'originals/watchlist.json') != meta['watchlist_sha256']:
        raise ValueError('自选池快照哈希变化')
    end_time = dt(meta['cutoff'])
    if meta.get('coverage_version') == 2:
        end_time = end_time.astimezone(ZoneInfo(meta['timezone']))
    for cid, window in meta['windows'].items():
        start = dt(window['start'])
        recent = max(start, dt(meta['cutoff']) - timedelta(hours=settings['recent_hours'])) if settings else start
        recent_starts[cid] = recent.isoformat()
        for lang, sid, domains in channels:
            primary.append((cid, lang, sid, query_text(seeds[cid], lang, recent.isoformat(), meta['cutoff'],
                                                      domains, group_alias=group_alias)))
            day = (start - timedelta(days=1)).date()
            stop = (recent - timedelta(days=1)).date()
            while settings and day < stop:
                end = day + timedelta(days=1)
                query = f'{query_alias(seeds[cid], lang, domains, group_alias)} after:{day} before:{end}'
                key = [cid, lang, sid, query]
                identity = dict(key=key, securities=companies[cid]['securities'], source=sources.get(sid))
                historical.append(dict(id=digest(identity), key=key, day=day.isoformat(),
                                       day_end=end_time.replace(year=end.year, month=end.month, day=end.day,
                                                                 hour=0, minute=0, second=0, microsecond=0).isoformat()))
                day = end
    return primary, recent_starts, historical, settings


def prepare(run, meta, seeds, sources, query_text, query_alias, group_alias):
    primary, recent_starts, historical, settings = requirements(
        run, meta, seeds, sources, query_text, query_alias, group_alias)
    if settings is None:
        return primary, recent_starts, None, None
    # The reservation lives in SQLite. This JSON is a read-only materialized view.
    identity = digest(dict(run_id=meta['run_id'], settings=settings, primary=primary, jobs=historical))
    progress = Progress(run)
    try:
        reviewed = reviewed_queries(run, meta, settings) if historical else {}
        plan = progress.reserve(identity, historical, settings['historical_query_budget'], reviewed)
        plan.update(version=1, plan_id=identity, run_id=meta['run_id'], settings=settings,
                    recent_starts=recent_starts, body_review_complete=False)
        write(run / 'workpapers/rss_plan.json', plan)
    except BaseException:
        progress.close()
        raise
    return primary, recent_starts, plan, progress
