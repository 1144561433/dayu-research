"""One fixed entry point; variable research decisions belong in review.json."""
import argparse
import asyncio
import copy
import hashlib
import json
import re
import sys
import time
from datetime import timedelta, timezone as datetime_timezone
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from common import ASSETS, ROOT, context, dt, fingerprint, identifier, inside, locked, now, read, sha, timed_stage, write, record_path
from review import check_media_coverage
from identities import news_input
from src.notifications.imessage import IMessageTransport

SOURCE_REGISTRY = ASSETS / 'sources.json'
NOTIFICATION_CONFIG = ROOT / "config/schedule/news_notifications.json"
NOTIFICATION_SAMPLE = NOTIFICATION_CONFIG.with_suffix(".sample.json")


def initialize(base, watchlist, sources, cutoff, triggers, timezone, output_base=None, media_sources=None,
               manual_request_ids=None, discovery_policy=None, *, company_dir=None):
    directory = ROOT / 'records/companies' if company_dir is None else company_dir
    return _initialize(base, lambda history, registry: news_input(directory, watchlist, history, registry, base),
                       sources, cutoff, triggers, timezone, output_base, media_sources,
                       manual_request_ids, discovery_policy)


def _check_coverage_cutoff(old, cutoff):
    ends = [old.get('last_successful_coverage_end')]
    ends.extend(gap.get('window_end') for gap in old.get('pending_gaps', []))
    if any(end and dt(end) > cutoff for end in ends):
        raise ValueError('拒绝回退较新覆盖时间或待补窗口')


def _initialize(base, snapshot, sources, cutoff, triggers, timezone, output_base=None, media_sources=None,
               manual_request_ids=None, discovery_policy=None):
    base = record_path(base)
    manual_request_ids = [] if manual_request_ids is None else manual_request_ids
    if (not isinstance(manual_request_ids, list)
            or any(not isinstance(value, str) or not value.strip() or value != value.strip()
                   for value in manual_request_ids)
            or len(manual_request_ids) != len(set(manual_request_ids))):
        raise ValueError('手动请求ID须为唯一非空字符串列表')
    if not triggers and not manual_request_ids:
        raise ValueError('提供计划触发或手动请求ID')
    schedule_zone = ZoneInfo(timezone)
    cutoff_utc = dt(cutoff).astimezone(datetime_timezone.utc)
    cutoff_dt = cutoff_utc.astimezone(schedule_zone)
    initial_start = (cutoff_utc - timedelta(hours=24)).astimezone(schedule_zone)
    instants = {dt(trigger).astimezone(datetime_timezone.utc) for trigger in triggers}
    if len(instants) != len(triggers):
        raise ValueError('同一触发时刻重复')
    for instant in instants:
        if instant > cutoff_utc:
            raise ValueError('触发时刻不能晚于本轮截止')
    run_id = cutoff_dt.strftime('%Y%m%dT%H%M%S%f%z')
    run = base / 'runs' / run_id
    state = read(base / 'state.json')
    if state is None:
        if (base / 'state.json').exists():
            raise ValueError('已有运行但总状态缺失，先核对原轮与通知记录')
        state = {}
    # An interrupted directory publication can leave the *previous* state intact.
    # Only the exact frozen run below may finish its missing state projection.
    known = set(state.get('runs', {})) | {state.get('active_run_id'), run_id}
    for directory in run.parent.glob('*'):
        if directory.name in known or directory.name.startswith('.init-') or not directory.is_dir():
            continue
        prior = read(directory / 'run.json') or {}
        if (prior.get('run_id') == directory.name and prior.get('status') == 'cancelled'
                and 'research' in state):
            continue
        raise ValueError('已有运行但总状态缺失或不完整，先核对原轮与通知记录')
    history = state.get('research', {}).get('companies')
    if state.get('runs') and (not isinstance(history, dict) or
            not history and any(r.get('total') for r in state['runs'].values())):
        raise ValueError('已有研究结果但公司覆盖和事件防重记录不完整，须先核对原轮')
    for prior_id, result in state.get('runs', {}).items():
        covered = result.get('scheduled_triggers')
        manual_covered = result.get('manual_request_ids')
        if covered is None or manual_request_ids and manual_covered is None:
            previous = read(base / 'runs' / identifier(prior_id) / 'run.json')
            if not previous:
                raise ValueError('缺少历史运行的防重依据')
            if covered is None:
                covered = previous.get('scheduled_triggers', [])
            if manual_covered is None:
                manual_covered = previous.get('manual_request_ids', [])
        if instants and any(dt(item) in instants for item in covered):
            raise ValueError('该触发已有研究结果，不得创建重复运行')
        if set(manual_covered or []) & set(manual_request_ids):
            raise ValueError('该手动请求已有研究结果，不得创建重复运行')
    active = state.get('active_run_id')
    if active:
        previous = read(base / 'runs' / identifier(active) / 'run.json')
        if not previous or previous.get('run_id') != active:
            raise ValueError('活动运行记录缺失或身份不符，先核对原轮')
        if previous.get('asset_contract') == 1 and previous.get('status') == 'cancelled':
            _project_cancellation(base, previous)
            state = read(base / 'state.json')
        elif previous.get('status') not in ('finalized', 'completed', 'completed_with_gaps') or active not in state.get('runs', {}):
            raise ValueError('已有未完成运行，请使用原 run 目录恢复')
    try:
        registry = json.loads(sources.read_bytes())
    except FileNotFoundError:
        if sources != SOURCE_REGISTRY or sources.is_symlink():
            raise
        registry = {}  # A new checkout has no personal company source registry.
    if not isinstance(registry, dict):
        raise ValueError('公司来源表须为 JSON 对象')
    from collect import media_registry
    from discovery import policy
    media = media_registry(media_sources or ASSETS / 'media_sources.json')
    discovery_settings = policy(discovery_policy)
    history = state.get('research', {}).get('companies', {})
    watchlist_bytes = snapshot(history, registry)
    companies = json.loads(watchlist_bytes)['companies']
    enabled = [c for c in companies if c['enabled']]
    windows, selected = {}, {}
    for company in enabled:
        cid = company['company_id']
        old = history.get(cid, {})
        _check_coverage_cutoff(old, cutoff_utc)
        last = old.get('last_successful_coverage_end')
        start = dt(last) - timedelta(hours=2) if last and old.get('enabled', True) else initial_start
        for gap in old.get('pending_gaps', []):
            start = min(start, dt(gap['window_start']))
        if start > cutoff_dt:
            raise ValueError('覆盖状态晚于当前截止')
        windows[cid] = {'start': start.isoformat(), 'end': cutoff_dt.isoformat()}
        selected[cid] = registry.get(cid, {'search_en': company['display_name'], 'search_zh': company['display_name'],
                                        'official_urls': [], 'identity_status': '待核实新增公司及官方入口'})
    run.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a complete initial run. The task lock covers both directory
    # publication and state projection, but a process can stop between them.
    with TemporaryDirectory(prefix='.init-', dir=run.parent) as temporary:
        staged = Path(temporary)
        for folder in ('originals', 'workpapers'):
            (staged / folder).mkdir()
        (staged / 'originals/watchlist.json').write_bytes(watchlist_bytes)
        snapshots = {'sources': selected, 'media_sources': media, 'state_before': state,
                     'discovery_policy': discovery_settings}
        for name, value in snapshots.items():
            write(staged / 'workpapers' / (name + '.json'), value)
        meta = dict(asset_contract=1, run_id=run_id, started_at=now(), cutoff=cutoff_dt.isoformat(),
                    scheduled_triggers=triggers, timezone=timezone, windows=windows,
                    watchlist_sha256=hashlib.sha256(watchlist_bytes).hexdigest(), status='researching', assets=fingerprint(),
                    media_sources_sha256=sha(staged / 'workpapers/media_sources.json'),
                    discovery_policy_sha256=sha(staged / 'workpapers/discovery_policy.json'),
                    company_scope_version=1, coverage_version=2,
                    output_dir=str((output_base or base.parent / 'output/news').resolve() / run_id))
        if manual_request_ids:
            meta['manual_request_ids'] = list(manual_request_ids)
        skeleton = read(ASSETS / 'templates/review.json')
        template = skeleton.pop('_company_template')
        skeleton['companies'] = {c['company_id']: copy.deepcopy(template) for c in enabled}
        write(staged / 'workpapers/review.json', skeleton)
        write(staged / 'run.json', meta)
        if run.exists():
            previous = read(run / 'run.json', {})
            same = (previous.get('started_at') is not None
                    and {k: v for k, v in previous.items() if k != 'started_at'}
                        == {k: v for k, v in meta.items() if k != 'started_at'}
                    and (run / 'originals/watchlist.json').read_bytes() == watchlist_bytes
                    and all(read(run / 'workpapers' / (name + '.json')) == value
                            for name, value in snapshots.items())
                    and sha(run / 'workpapers/media_sources.json') == previous['media_sources_sha256']
                    and isinstance(read(run / 'workpapers/review.json'), dict))
            if not same:
                raise ValueError('已有初始化目录与本轮身份、快照或写前状态不符，禁止覆盖')
            # Preserve original snapshots, timestamps and any research work;
            # retry only the interrupted active-state projection.
        else:
            staged.rename(run)
    state['active_run_id'] = run_id
    write(base / 'state.json', state)
    return run


def _project_cancellation(base, meta):
    """Run metadata owns cancellation; caller holds the task lock."""
    state = read(base / 'state.json')
    if state.get('active_run_id') != meta['run_id']:
        return  # A completed projection or a newer run must not be overwritten.
    history = state.setdefault('research', {}).setdefault('companies', {})
    if meta.get('company_scope_version'):
        snapshot = base / 'runs' / meta['run_id'] / 'originals/watchlist.json'
        if sha(snapshot) != meta['watchlist_sha256']:
            raise ValueError('公司范围快照已改变')
        for company in read(snapshot)['companies']:
            if company.get('name') and company['enabled']:
                history.setdefault(company['company_id'], {})['registry_name'] = company['name']
    for cid, window in meta['windows'].items():
        gaps = history.setdefault(cid, {}).setdefault('pending_gaps', [])
        if not any(gap.get('run_id') == meta['run_id'] for gap in gaps):
            gaps.append({'window_start': window['start'], 'window_end': window['end'],
                         'run_id': meta['run_id'], 'reasons': ['该轮已取消，未完成完整研究验收']})
    state['active_run_id'] = None
    write(base / 'state.json', state)


def cancel(run, cancellation):
    """Record verified termination, then release only this business run's active slot."""
    run, meta = context(run, mutable=False, allow_cancelled=True)
    fields = {'run_id', 'cancelled_at', 'user_instruction', 'completed_scope', 'cancelled_scope',
              'evidence', 'no_active_executor', 'side_effects_resolved'}
    if (not isinstance(cancellation, dict) or set(cancellation) != fields
            or cancellation['run_id'] != meta['run_id']
            or cancellation['no_active_executor'] is not True
            or cancellation['side_effects_resolved'] is not True
            or any(not isinstance(cancellation[k], str) or not cancellation[k].strip()
                   for k in ('cancelled_at', 'user_instruction', 'completed_scope', 'cancelled_scope'))
            or not isinstance(cancellation['evidence'], list) or not cancellation['evidence']
            or any(not isinstance(v, str) or not v.strip() for v in cancellation['evidence'])):
        raise ValueError('取消须绑定本轮身份、用户指令、实际范围、无活动执行者及已核副作用证据')
    if dt(cancellation['cancelled_at']) < dt(meta['started_at']):
        raise ValueError('取消时间早于本轮启动')
    base = run.parent.parent
    state = read(base / 'state.json')
    if meta['status'] == 'cancelled':
        if meta['cancellation'] != cancellation:
            raise ValueError('已有取消依据不同，禁止改写历史')
    else:
        if (meta['status'] != 'researching' or state.get('active_run_id') != meta['run_id']
                or (run / 'workpapers/final_qa.json').exists()
                or (Path(meta['output_dir']) / '自选股新闻汇总.md').exists()
                or meta['run_id'] in state.get('runs', {})):
            raise ValueError('仅可取消当前尚未形成研究结果的运行；已有结果须核对原交付')
        meta.update(status='cancelled', cancellation=copy.deepcopy(cancellation))
        write(run / 'run.json', meta)
    _project_cancellation(base, meta)
    return meta['cancellation']


def require_text(obj, fields):
    for field in fields:
        if not isinstance(obj.get(field), str) or not obj[field].strip():
            raise ValueError('缺少审核字段：' + field)


def validate(run, meta, review):
    if review.get('approved') is not True:
        raise ValueError('尚未完成执行者数据审核')
    require_text(review, ('reviewed_at', 'audit_path'))
    dt(review['reviewed_at'])
    audit = inside(run, review['audit_path'])
    if not audit.is_file() or not audit.read_text().strip():
        raise ValueError('缺少审核底稿')
    if sha(run / 'originals/watchlist.json') != meta['watchlist_sha256']:
        raise ValueError('名单快照已改变')
    if set(review['companies']) != set(meta['windows']):
        raise ValueError('逐公司审核范围与本轮不一致')
    discovery = check_media_coverage(run, review['companies'])
    if discovery and review.get('discovery_evidence') != discovery:
        raise ValueError('采集版本与审核稿不符，须按实际版本重核')
    seen = set()
    before = read(run / 'workpapers/state_before.json')
    if not isinstance(before, dict):
        raise ValueError('缺少本轮写前状态，不能核对事件防重')
    previous = before.get('research', {}).get('companies', {})
    for cid, company in review['companies'].items():
        require_text(company, ('coverage', 'financial_checks'))
        if company['status'] not in ('completed_with_stated_scope', 'partial'):
            raise ValueError('未审核公司或未知状态')
        if company['status'] == 'partial' and not company['gaps']:
            raise ValueError('部分完成必须记录缺口')
        if company['status'] == 'completed_with_stated_scope' and company['gaps']:
            raise ValueError('存在缺口不能推进成功覆盖')
        for field in ('identity_check', 'search_check', 'official_check', 'forward_check', 'reverse_check', 'dedup_check'):
            require_text(company, (field,))
    raw, manifest, source_versions = [], {}, {}
    for event in review['events']:
        cid = event['company_id']
        if cid not in meta['windows']:
            raise ValueError('事件公司不在本轮范围')
        identifier(event['event_id'])
        key = (cid, event['event_id'])
        prior = previous.get(cid, {})
        notified_ids = set(prior.get('seen_event_ids', [])) | set(prior.get('seen_unverified_event_ids', []))
        if key in seen or event['event_id'] in notified_ids:
            raise ValueError('重复事件；新增进展需独立稳定ID并说明与旧事件关系')
        seen.add(key)
        require_text(event, ('title', 'fact', 'investment_readthrough', 'next_check', 'date_basis', 'event_date', 'verification', 'dedup_note'))
        if event['verification'] not in ('官方披露', '媒体报道', '未核实线索'):
            raise ValueError('未知核实等级')
        if event['verification'] == '未核实线索' and review['companies'][cid]['status'] != 'partial':
            raise ValueError('未解决线索必须保留公司覆盖缺口')
        if type(event.get('major')) is not bool:
            raise ValueError('major 必须为布尔值')
        pub = event.get('published_at')
        precision = event.get('date_precision')
        start, end = dt(meta['windows'][cid]['start']), dt(meta['cutoff'])
        if pub:
            if precision == 'timestamp':
                if not start <= dt(pub) <= end:
                    raise ValueError('原页发布时间不在窗口；旧闻新进展须提供新来源日期')
            elif precision == 'day':
                day = dt(pub).astimezone(ZoneInfo(meta['timezone'])).date()
                if not start.astimezone(ZoneInfo(meta['timezone'])).date() <= day <= end.astimezone(ZoneInfo(meta['timezone'])).date():
                    raise ValueError('原页日期不在窗口')
                if '时刻未知' not in event['date_basis']:
                    raise ValueError('日期粒度必须显式声明时刻未知')
            else:
                raise ValueError('未知日期精度')
        elif event['verification'] != '未核实线索':
            raise ValueError('未知日期不得写成已核实新增事件')
        if not event.get('sources'):
            raise ValueError('事件无来源')
        if event['verification'] != '未核实线索' and all(
                s.get('date_evidence', {}).get('status') == 'unknown' or s.get('published_raw') == '未知'
                for s in event['sources']):
            raise ValueError('全部原页日期未知，只能列为未核实线索')
        if (pub and precision == 'day' and day == end.astimezone(ZoneInfo(meta['timezone'])).date()
                and event['verification'] != '未核实线索'):
            if event.get('public_by'):
                require_text(event, ('public_by_basis',))
                upper = dt(event['public_by'])
                if upper > end or upper.astimezone(ZoneInfo(meta['timezone'])).date() != day:
                    raise ValueError('事件公开上界须在标注日期内且不晚于截止时刻')
            elif not all(s.get('retrieved_at') and dt(s['retrieved_at']) <= end
                         and dt(s['retrieved_at']).astimezone(ZoneInfo(meta['timezone'])).date()==day
                         for s in event['sources']):
                raise ValueError('同日时刻未知须核定公开上界，否则保留未核实线索和公司缺口')
        for source in event['sources']:
            require_text(source, ('source_id', 'provider', 'title', 'url', 'published_raw', 'retrieved_at',
                                  'path', 'sha256', 'text_path', 'text_sha256', 'quote_raw', 'locator', 'source_type'))
            from collect import http_url
            identifier(source['source_id'])
            http_url(source['url'])
            dt(source['retrieved_at'])
            original, text = inside(run, source['path']), inside(run, source['text_path'])
            if not source['path'].startswith('originals/') or not source['text_path'].startswith('originals/'):
                raise ValueError('来源必须指向本轮不可改写原件')
            if sha(original) != source['sha256'] or sha(text) != source['text_sha256']:
                raise ValueError('引用原件哈希不一致')
            if source['quote_raw'] not in text.read_text():
                raise ValueError('Raw data 引文不在保存的原文中')
            lines = text.read_text().splitlines()
            bounds = source.get('body_lines')
            if not isinstance(bounds, list) or len(bounds) != 2 or any(type(n) is not int for n in bounds) or not 1 <= bounds[0] <= bounds[1] <= len(lines):
                raise ValueError('缺少已审核正文行范围 body_lines（从1开始，含末行）')
            if source['quote_raw'] not in '\n'.join(lines[bounds[0]-1:bounds[1]]):
                raise ValueError('引文不在已审核的最终新闻正文范围内')
            signature = (source['sha256'], source['text_sha256'])
            if source['source_id'] in source_versions and source_versions[source['source_id']] != signature:
                raise ValueError('同一本地来源ID指向不同正文，禁止覆盖最终新闻')
            source_versions[source['source_id']] = signature
            raw.append({**source, 'company_id': cid, 'event_id': event['event_id'], 'label': 'Raw data；本地来源ID'})
            for path in (original, text):
                manifest[path.relative_to(run).as_posix()] = {'sha256': sha(path), 'bytes': path.stat().st_size}
    return raw, manifest


def _release_delivered_cache(run):
    # The canonical durable store has a separate disposable discovery cache.
    if run.is_relative_to((ROOT / 'records/news/runs').resolve()):
        from retention import release_cache
        review_path = run / 'workpapers/review.json'
        meta = read(run / 'run.json')
        if not review_path.is_file() or sha(review_path) != meta.get('review_sha256'):
            raise ValueError('Cannot release cache without the original finalized review')
        release_cache(run, read(review_path), ROOT / 'orch/news/cache' / run.name)


def finalize(run):
    run, meta = context(run, mutable=False)
    if meta['status'] == 'finalized':
        return _record_result(run, meta)
    review_path = run / 'workpapers/review.json'
    reviewed = review_path.read_bytes()
    review = json.loads(reviewed)
    raw, manifest = validate(run, meta, review)
    base = run.parent.parent
    state = read(base / 'state.json', {})
    if state.get('active_run_id') != meta['run_id']:
        raise ValueError('不是当前活动运行，禁止覆盖较新状态')
    qa_path = run / 'workpapers/final_qa.json'
    prior = read(qa_path)
    projected = state.get('runs', {}).get(meta['run_id'])
    if projected is None:
        before = read(run / 'workpapers/state_before.json')
        if before.get('research', {}) != state.get('research', {}):
            raise ValueError('本轮写前研究状态与现有记录不符，先核对防重依据')
    if prior is None and (projected is not None or (Path(meta['output_dir']) / '自选股新闻汇总.md').exists()):
        raise ValueError('本轮已有结果但缺少原审核，不能重新推进覆盖')
    companies = [c for c in read(run / 'originals/watchlist.json')['companies'] if c.get('enabled') is True]
    output = Path(meta['output_dir'])
    output.mkdir(parents=True, exist_ok=True)
    by_company = {c['company_id']: [e for e in review['events'] if e['company_id'] == c['company_id']] for c in companies}
    research = state.setdefault('research', {})
    history = research.setdefault('companies', {})
    all_companies = read(run / 'originals/watchlist.json')['companies']
    enabled_ids = set(meta['windows'])
    for cid in set(history) | {c['company_id'] for c in all_companies}:
        history.setdefault(cid, {})['enabled'] = cid in enabled_ids
    for company in all_companies:
        if 'name' in company:
            history[company['company_id']]['registry_name'] = company['name']
    for company in companies:
        cid = company['company_id']
        checked, events = review['companies'][cid], by_company[cid]
        old = history.setdefault(cid, {})
        _check_coverage_cutoff(old, dt(meta['cutoff']))
        old.pop('last_summary', None)
        old.update(last_attempt_at=now(), last_run_id=meta['run_id'], last_digest=str(output / '自选股新闻汇总.md'), last_status=checked['status'])
        old['seen_event_ids'] = sorted(set(old.get('seen_event_ids', [])) | {e['event_id'] for e in events if e['verification'] != '未核实线索'})
        old['seen_unverified_event_ids'] = sorted(set(old.get('seen_unverified_event_ids', [])) |
                                                {e['event_id'] for e in events if e['verification'] == '未核实线索'})
        if checked['status'] == 'completed_with_stated_scope':
            old.update(last_successful_coverage_end=meta['cutoff'], pending_gaps=[])
            old.pop('next_attempt_window_start_no_later_than', None)
        else:
            gaps = old.setdefault('pending_gaps', [])
            gap = {'window_start': meta['windows'][cid]['start'], 'window_end': meta['cutoff'],
                   'reasons': checked['gaps'], 'run_id': meta['run_id']}
            if gap not in gaps:
                gaps.append(gap)
            old['next_attempt_window_start_no_later_than'] = min(
                (g['window_start'] for g in gaps), key=dt)
    for name in ('watchlist.json', 'watchlist_input.json'):
        path = run / 'originals' / name
        if path.is_file():
            manifest[path.relative_to(run).as_posix()] = {'sha256': sha(path), 'bytes': path.stat().st_size}
    # Bind the reviewed inputs before the first visible output. A retry may finish
    # the same projection, never substitute a new review or advance coverage twice.
    qa = {'review_sha256': hashlib.sha256(reviewed).hexdigest(), 'source_count': len(manifest),
          'company_result_count': len(companies), 'digest_count': 1,
          'structural_validation': 'passed', 'data_audit': review['audit_path'],
          'audit_sha256': sha(inside(run, review['audit_path'])),
          'state_before_sha256': sha(run / 'workpapers/state_before.json')}
    if meta.get('coverage_version') == 2 and any(
            c['status'] != 'partial' or 'history_review' in c for c in review['companies'].values()):
        qa.update(coverage_sha256=sha(run / 'workpapers/media_discovery_coverage.json'),
                  plan_sha256=sha(run / 'workpapers/rss_plan.json'))
    if prior is not None and prior != qa:
        raise ValueError('原轮审核或写前依据已变，禁止替换已核定的结果')
    if sha(review_path) != qa['review_sha256']:
        raise ValueError('审核稿在核查期间变化，先核对本轮版本')
    if prior is None:
        write(qa_path, qa)
    if projected is None:
        for cid, checked in review['companies'].items():
            if 'history_review' in checked:
                history[cid]['pending_gaps'][-1]['history_qa_sha256'] = sha(qa_path)
    (run / 'raw_article_data.jsonl').write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in raw))
    write(run / 'workpapers/source_manifest.json', manifest)
    from digest import publish
    publish(run, output, companies, {cid for cid, events in by_company.items() if events},
            meta['cutoff'], {cid: checked['status'] for cid, checked in review['companies'].items()},
            inside(run, review['audit_path']), review['events'])
    completed = sum(c['status'] == 'completed_with_stated_scope' for c in review['companies'].values())
    result = dict(research_status='completed' if completed == len(companies) else 'completed_with_gaps',
                  completed=completed, total=len(companies), partial=len(companies)-completed,
                  major_news_companies=sum(any(e['major'] for e in es) for es in by_company.values()),
                  summary_path=str(output / '自选股新闻汇总.md'), cutoff=meta['cutoff'], notification_status='pending',
                  scheduled_triggers=meta['scheduled_triggers'])
    if 'manual_request_ids' in meta:
        result['manual_request_ids'] = list(meta['manual_request_ids'])
    if projected is None:
        state.setdefault('runs', {})[meta['run_id']] = result
        state.update(status=result['research_status'], timezone=meta['timezone'])
        write(base / 'state.json', state)
    elif projected != result:
        raise ValueError('已有研究结果与原轮不符，先核对写入状态')
    meta.update(status='finalized', completed_at=now(), result=result, review_sha256=qa['review_sha256'])
    write(run / 'run.json', meta)
    _record_result(run, meta)


def _record_result(run, meta):
    # This view can be repaired from the finalized run without replaying research.
    result = meta['result']
    key = f'- {meta["run_id"]}：'
    with (run.parent.parent / '运行记录.md').open('a+', encoding='utf-8') as handle:
        handle.seek(0)
        if not any(line.startswith(key) and line.endswith('\n') for line in handle):
            handle.write(f'\n{key}{result["completed"]}/{result["total"]} 公司完成，{result["partial"]} 家有缺口。'
                         f'汇总 {result["summary_path"]}，逐公司依据 [审核稿](runs/{run.name}/workpapers/review.json)\n')


def _project_notification_status(run, run_id, record):
    """Caller holds the task lock; the run receipt owns notification truth."""
    state_path = run.parent.parent / 'state.json'
    state = read(state_path)
    result = state['runs'][run_id]
    if result.get('notification_status') != record['status']:
        result['notification_status'] = record['status']
        write(state_path, state)


def notify(run, config, retry_not_sent=False):
    """Old retry_not_sent input remains compatible but never permits resending."""
    run, meta = context(run, mutable=False)
    if meta['status'] != 'finalized':
        raise ValueError('研究结果尚未落盘')
    dest = run / 'workpapers/notification.json'
    old = read(dest)
    projection = read(run.parent.parent / 'state.json', {}).get('runs', {}).get(meta['run_id'], {})
    projected = projection.get('notification_status')
    terminal = ('sending', 'submitted', 'unknown', 'not_sent', 'skipped_disabled', 'skipped_schedule')
    if projected not in (*terminal, 'pending', 'blocked_missing_recipient'):
        raise ValueError('通知状态缺失或无效，须先对账')
    if dest.exists() or dest.is_symlink():
        if (not isinstance(old, dict) or old.get('run_id', meta['run_id']) != meta['run_id']
                or old.get('status') not in (*terminal, 'blocked_missing_recipient')):
            raise ValueError('通知回执无效或运行身份不符，须先对账')
        if projected in terminal and old['status'] != projected and not (
                projected == 'sending' and old['status'] in ('submitted', 'unknown', 'not_sent')):
            raise ValueError('通知终态与回执冲突，须先对账')
        _project_notification_status(run, meta['run_id'], old)
        if old['status'] in terminal:
            return
    elif projected != 'pending':
        raise ValueError('通知回执缺失，须先对账')
    config = Path(config)
    try:
        config_bytes = config.read_bytes()
    except FileNotFoundError:
        if config != NOTIFICATION_CONFIG or config.is_symlink():
            raise
        config = NOTIFICATION_SAMPLE
        config_bytes = config.read_bytes()
    settings = json.loads(config_bytes)
    if not isinstance(settings, dict) or type(settings.get('enabled')) is not bool:
        raise ValueError('通知配置须明确 enabled=true/false')
    if config == NOTIFICATION_SAMPLE and settings['enabled']:
        raise ValueError('公开样例不能启用通知，请使用本机配置')
    skip_status = None
    schedule_evidence = {}
    if not settings['enabled']:
        skip_status = 'skipped_disabled'
    elif 'skip_cron_time' in settings:
        skip_time = settings['skip_cron_time']
        if not isinstance(skip_time, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', skip_time):
            raise ValueError('skip_cron_time 须为 HH:MM')
        triggers = meta.get('scheduled_triggers', [])
        if triggers:
            latest = max(dt(trigger) for trigger in triggers).astimezone(ZoneInfo(meta['timezone']))
            if latest.strftime('%H:%M') == skip_time:
                skip_status = 'skipped_schedule'
                schedule_evidence = {'trigger_at': latest.isoformat(), 'timezone': meta['timezone']}
    if skip_status:
        record = {'run_id': meta['run_id'], 'status': skip_status, 'at': now(),
                  'recipient_persisted': False, 'delivery_confirmed': False,
                  'config': {'path': str(Path(config).resolve()),
                             'sha256': hashlib.sha256(config_bytes).hexdigest(), 'enabled': settings['enabled']},
                  **schedule_evidence}
        write(dest, record)
        _project_notification_status(run, meta['run_id'], record)
        return
    if settings.get('persist_recipient') is not False or settings.get('function_name') != 'imessage':
        raise ValueError('通知配置不符合本任务授权')
    if sys.platform != 'darwin':
        record = {'run_id': meta['run_id'], 'status': 'not_sent', 'reason': 'platform_unsupported',
                  'at': now(), 'recipient_persisted': False, 'delivery_confirmed': False}
        write(dest, record)
        _project_notification_status(run, meta['run_id'], record)
        return
    # Caller must reread the current function definition before supplying authorization context.
    recipient = sys.stdin.readline().strip()
    if not recipient:
        record = {'run_id': meta['run_id'], 'status': 'blocked_missing_recipient', 'at': now(), 'recipient_persisted': False}
        write(dest, record)
        _project_notification_status(run, meta['run_id'], record)
        return
    result = meta['result']
    lines = [f'自选新闻截止 {meta["cutoff"]}：{result["completed"]}/{result["total"]} 公司完成，'
             f'重大新闻 {result["major_news_companies"]} 家，缺口 {result["partial"]} 家。']
    if result['major_news_companies']:
        review_bytes = (run / 'workpapers/review.json').read_bytes()
        if hashlib.sha256(review_bytes).hexdigest() != meta['review_sha256']:
            raise ValueError('重大变化的审核底稿已改变')
        major = (event for event in json.loads(review_bytes)['events'] if event['major'])
        for event in islice(major, 3):
            lines.append(f'• {event["title"]}（{event["verification"]}）')
    lines.append(result['summary_path'])
    message = '\n'.join(lines)
    record = {'run_id': meta['run_id'], 'status': 'sending', 'at': now(), 'recipient_persisted': False, 'delivery_confirmed': False}
    write(dest, record)
    _project_notification_status(run, meta['run_id'], record)
    try:
        response = IMessageTransport().send(recipient, message)
        record.update(status=response.status, reason=response.reason, returncode=response.returncode)
    except ValueError:
        record.update(status='not_sent', reason='invalid_transport_payload')
    # Never persist process arguments, raw stdout/stderr, exceptions, or recipient.
    write(dest, record)
    _project_notification_status(run, meta['run_id'], record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('init', 'collect', 'rss', 'official', 'pages', 'extract', 'packet', 'assemble-review', 'finalize', 'notify', 'cancel'))
    parser.add_argument('--run', type=Path)
    parser.add_argument('--base', type=Path, default=ROOT / 'records/news')
    parser.add_argument('--cutoff')
    parser.add_argument('--trigger', action='append', default=[])
    parser.add_argument('--manual-request-id', action='append', default=[])
    parser.add_argument('--timezone', default='Asia/Shanghai')
    parser.add_argument('--targets', type=Path)
    parser.add_argument('--name', default='articles')
    parser.add_argument('--retry-failed', action='store_true')
    parser.add_argument('--retry-not-sent', action='store_true', help='已弃用的兼容参数；同一轮 iMessage 禁止重发')
    parser.add_argument('--normal-only', action='store_true')
    parser.add_argument('--headless-workers', type=int, default=4)
    parser.add_argument('--normal-workers', type=int, default=1)
    parser.add_argument('--judgments', type=Path)
    parser.add_argument('--cancellation', type=Path, help='cancel 使用已核定的本轮取消依据 JSON')
    parser.add_argument('--capture-id')
    parser.add_argument('--lines', help='packet正文读取范围，起行:末行，最多120行')
    args = parser.parse_args()
    from collect import collect, extract, pages, rss
    args.base = record_path(args.base)
    args.run = record_path(args.run) if args.run else None
    base = args.base.resolve() if args.stage == 'init' else args.run.resolve().parent.parent if args.run else None
    if base is None:
        parser.error('需要 --run')
    with locked(base / '.task.lock'):
        if args.stage == 'init':
            if not args.cutoff or not (args.trigger or args.manual_request_id):
                parser.error('init 需要 --cutoff，以及 --trigger 或 --manual-request-id')
            started, tick = now(), time.monotonic()
            run = initialize(base, ROOT / 'config/watchlist.json', SOURCE_REGISTRY, args.cutoff,
                             args.trigger, args.timezone, ROOT / 'output/news',
                             manual_request_ids=args.manual_request_id)
            with timed_stage(run, 'init', {'recorded_after_init': True}, started, tick):
                print(run)
            return
        if args.stage == 'cancel':
            if not args.cancellation:
                parser.error('cancel 需要 --cancellation 取消依据JSON')
            print(json.dumps(cancel(args.run, read(args.cancellation)), ensure_ascii=False))
            return
        run, meta = context(args.run, mutable=args.stage not in ('finalize', 'notify'))
        if args.stage == 'notify':
            notify(run, NOTIFICATION_CONFIG, args.retry_not_sent)
            return
        if args.stage == 'finalize' and meta['status'] == 'finalized':
            _record_result(run, meta)
            _release_delivered_cache(run)
            return
        with timed_stage(run, args.stage, {'name': args.name} if args.stage == 'pages' else None):
            if args.stage == 'collect':
                asyncio.run(collect(run, args.retry_failed, args.normal_only,
                                    args.headless_workers, args.normal_workers))
            elif args.stage == 'rss':
                rss(run, args.retry_failed)
            elif args.stage in ('official', 'pages'):
                if args.stage == 'official':
                    targets = [dict(company_id=cid, key='official-' + str(i), url=url, kind='official')
                               for cid, seed in read(run / 'workpapers/sources.json').items() for i, url in enumerate(seed['official_urls'])]
                else:
                    if not args.targets:
                        parser.error('pages 需要 --targets')
                    targets = read(args.targets)
                asyncio.run(pages(run, targets, 'official' if args.stage == 'official' else args.name,
                                  args.retry_failed, args.normal_only, args.headless_workers, args.normal_workers))
            elif args.stage == 'extract':
                extract(run)
            elif args.stage == 'packet':
                from review import evidence_lines, packet
                if args.capture_id:
                    if not args.lines:
                        parser.error('packet --capture-id 需要 --lines 起行:末行')
                    first, last = map(int, args.lines.split(':'))
                    print(evidence_lines(run, args.capture_id, first, last))
                else:
                    print(packet(run))
            elif args.stage == 'assemble-review':
                if not args.judgments:
                    parser.error('assemble-review 需要 --judgments 本轮判断JSON')
                from review import assemble
                print(assemble(run, args.judgments))
            elif args.stage == 'finalize':
                finalize(run)

        if args.stage == 'finalize':
            _release_delivered_cache(run)


if __name__ == '__main__':
    main()
