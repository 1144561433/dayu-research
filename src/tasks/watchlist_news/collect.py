"""Reusable discovery/capture stages; successful access is never semantic approval."""
import asyncio
import hashlib
import json
import re
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse

from common import capture_id, context, dt, identifier, inside, now, read, sha, timed_stage, write
from src.tasks.append_journal import append_jsonl, read_jsonl
from src.research_tools.capture import mach_launch_denied
from schemas.file_transactions import write_bytes


def http_url(value):
    if urlparse(value).scheme not in ('http', 'https') or not urlparse(value).hostname:
        raise ValueError('只允许公开 HTTP(S) URL')
    return value


def snapshot(run, cid, suffix, data):
    path = run / 'originals' / identifier(cid) / (uuid.uuid4().hex + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as handle:
        handle.write(data)
    return {'path': path.relative_to(run).as_posix(), 'sha256': sha(path), 'bytes': path.stat().st_size}


def media_registry(path):
    registry = read(path)
    if not isinstance(registry, dict) or registry.get('version') != 1 or not isinstance(registry.get('sources'), list):
        raise ValueError('媒体来源配置版本或结构错误')
    seen = set()
    for source in registry['sources']:
        if not isinstance(source, dict):
            raise ValueError('媒体来源条目必须为对象')
        sid = identifier(source.get('source_id'))
        if sid in seen or sid == 'broad':
            raise ValueError('媒体来源标识重复或占用广搜标识')
        seen.add(sid)
        if type(source.get('enabled')) is not bool or source.get('language') not in ('en', 'zh'):
            raise ValueError('媒体来源必须声明启用状态和适用语言')
        if source.get('discovery_method') != 'google_news_rss_site_query':
            raise ValueError('未知媒体发现接口')
        for field in ('provider', 'access_limitations'):
            if not isinstance(source.get(field), str) or not source[field].strip():
                raise ValueError('媒体来源缺少身份或访问局限')
        domains = source.get('domains')
        if not isinstance(domains, list) or not domains or len(set(domains)) != len(domains):
            raise ValueError('媒体来源域名为空或重复')
        if any(not isinstance(domain, str) or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}', domain)
               for domain in domains):
            raise ValueError('媒体来源域名非法')
    return registry


def query_alias(seed, lang, domains=(), group_alias=True):
    alias = '(' + seed['search_' + lang] + ')' if group_alias else seed['search_' + lang]
    if domains:
        alias += ' (' + ' OR '.join('site:' + domain for domain in domains) + ')'
    return alias


def query_text(seed, lang, start, end, domains=(), group_alias=True):
    # Expanded calendar bounds tolerate index timezone differences; exact filtering is separate.
    alias = query_alias(seed, lang, domains, group_alias)
    return f'{alias} after:{(dt(start) - timedelta(days=1)).date()} before:{(dt(end) + timedelta(days=1)).date()}'


def capture_key(row):
    return row['company_id'], row['lang'], row.get('discovery_source_id', 'broad'), row['query']


def split_capped(primary, latest, recent_starts, meta, seeds, sources, group_alias):
    daily = []
    for cid, lang, sid, query in primary:
        if not latest.get((cid, lang, sid, query), {}).get('possibly_truncated'):
            continue
        day = (dt(recent_starts[cid]) - timedelta(days=1)).date()
        stop = (dt(meta['cutoff']) + timedelta(days=1)).date()
        while day < stop:
            next_day = day + timedelta(days=1)
            alias = query_alias(seeds[cid], lang, sources.get(sid, {}).get('domains', []), group_alias=group_alias)
            daily.append((cid, lang, sid, f"{alias} after:{day} before:{next_day}"))
            day = next_day
    return daily


def rss(run, retry_failed=False):
    run, meta = context(run)
    seeds = read(run / 'workpapers/sources.json')
    media_path = run / 'workpapers/media_sources.json'
    if meta.get('media_sources_sha256') and (not media_path.exists() or sha(media_path) != meta['media_sources_sha256']):
        raise ValueError('媒体来源快照缺失或哈希变化')
    registry = media_registry(media_path) if media_path.exists() else {'version': 1, 'sources': []}
    sources = {source['source_id']: source for source in registry['sources']}
    from discovery import prepare
    primary, recent_starts, plan, progress = prepare(run, meta, seeds, sources, query_text, query_alias, media_path.exists())
    dest, journal = run / 'workpapers/rss_access.json', run / 'workpapers/rss_access.jsonl'
    try:
        if not journal.exists():
            # Atomic one-time import; an interrupted import cannot publish a prefix.
            previous = read(dest, [])
            write_bytes(journal, b''.join((json.dumps(row, ensure_ascii=False) + '\n').encode() for row in previous))
        access = read_jsonl(journal)
        try:
            _rss(run, meta, seeds, sources, media_path, primary, recent_starts, plan, progress,
                 access, journal, retry_failed)
        finally:
            # Compatibility projection, not the recovery authority. One full write per stage.
            write(dest, access)
    finally:
        if progress:
            progress.close()


def _rss(run, meta, seeds, sources, media_path, primary, recent_starts, plan, progress,
         access, journal, retry_failed):
    import requests
    latest = {capture_key(x): x for x in access}
    historical = {tuple(job['key']): job for job in plan['selected']} if plan else {}
    for key, job in historical.items():
        if key in latest and (progress.saved(job) or {}).get('capture') != latest[key]:
            # Repair a checkpoint commit interrupted after its acquisition journal.
            progress.record(job, latest[key])

    def get(job):
        cid, lang, sid, query = job
        url = 'https://news.google.com/rss/search?' + urlencode({
            'q': query, 'hl': 'en-US' if lang == 'en' else 'zh-CN',
            'gl': 'US' if lang == 'en' else 'CN', 'ceid': 'US:en' if lang == 'en' else 'CN:zh-Hans'})
        source = sources.get(sid, {})
        tick = time.monotonic()
        result = dict(company_id=cid, lang=lang, discovery_source_id=sid, query=query, url=url,
                      aggregation_provider='Google News', target_provider=source.get('provider'),
                      target_domains=source.get('domains', []), started_at=now(), retrieved_at=None, success=False,
                      limitation=source.get('access_limitations', '中英文广搜聚合线索；正文及原页日期待核'))
        try:
            response = requests.get(url, timeout=25)
            result.update(snapshot(run, cid, '.xml', response.content), retrieved_at=now(),
                          status=response.status_code, final_url=response.url)
            response.raise_for_status()
            tree = ET.fromstring(response.content)
            if tree.tag != 'rss' or tree.find('channel') is None:
                raise ValueError('响应不是RSS新闻频道')
            result.update(success=True, item_count=len(tree.findall('.//item')))
            result['possibly_truncated'] = result['item_count'] >= 100
        except Exception as exc:
            result['error_type'] = type(exc).__name__
        result.update(completed_at=now(), elapsed_seconds=round(time.monotonic()-tick, 6))
        return result

    def fetch(jobs):
        pending = [job for job in jobs if job not in latest or (retry_failed and not latest[job]['success'])]
        reused, network = [], []
        for key in pending:
            saved = progress.reuse(historical[key], plan['settings']['index_settle_hours'], retry_failed) if key in historical else None
            if saved is None:
                network.append(key)
            else:
                reused.append(saved)
        def commit(result):
            append_jsonl(journal, result)
            access.append(result)
            key = capture_key(result)
            latest[key] = result
            if key in historical:
                progress.record(historical[key], result)
        for result in reused:
            commit(result)
        with ThreadPoolExecutor(max_workers=5) as pool:
            for result in pool.map(get, network):
                commit(result)

    fetch(primary)
    # A capped query cannot establish coverage. Preserve it and supplement
    # with calendar-day queries; a still-capped day remains an explicit audit gap.
    daily = split_capped(primary, latest, recent_starts, meta, seeds, sources, media_path.exists())
    fetch(daily)
    fetch(list(historical))
    raw, leads = [], []
    for (cid, lang, sid, query), capture in latest.items():
        if not capture['success']:
            continue
        if sha(inside(run, capture['path'])) != capture['sha256']:
            raise ValueError('RSS原件哈希变化')
        for node in ET.parse(inside(run, capture['path'])).findall('.//item'):
            source = node.find('source')
            item = dict(company_id=cid, lang=lang, title_raw=node.findtext('title'),
                        url_raw=node.findtext('link'), published_at_raw=node.findtext('pubDate'),
                        description_raw=node.findtext('description'),
                        publisher_raw=source.text if source is not None else None,
                        publisher_url_raw=source.get('url') if source is not None else None,
                        aggregation_provider=capture.get('aggregation_provider', 'Google News'),
                        discovery_source_id=sid, discovery_query=query,
                        target_provider=capture.get('target_provider'), target_domains=capture.get('target_domains', []),
                        publisher_identity_verified=False, publication_time_verified=False, article_body_verified=False,
                        source_file=capture['path'], source_sha256=capture['sha256'],
                        source_kind='Google News RSS 聚合线索，未核实正文及原页发布时间',
                        raw_fields=['title_raw', 'url_raw', 'published_at_raw', 'description_raw', 'publisher_raw', 'publisher_url_raw'],
                        label='Raw data仅限raw_fields列示的RSS字段；其余为取得及发现元数据；本地线索ID')
            item['source_id'] = 'LEAD-' + hashlib.sha256((cid + str(item['url_raw'])).encode()).hexdigest()[:20]
            raw.append(item)
            try:
                published = parsedate_to_datetime(item['published_at_raw'])
                if published.tzinfo is None:
                    raise ValueError('未知时区')
            except (ValueError, TypeError, IndexError, OverflowError):
                published = None
            # RSS timestamps are unverified discovery metadata, even when parsed.
            # Keep queried candidates for original-page date/window review.
            leads.append({**item, 'published_at_parsed': published.isoformat() if published else None,
                          'rss_date_parse_status': 'parsed' if published else 'unknown',
                          'date_requires_review': True})
    (run / 'raw_news.jsonl').write_text(''.join(json.dumps(x, ensure_ascii=False) + '\n' for x in raw))
    merged = {}
    for lead in leads:
        key = lead['company_id'], lead['url_raw']
        merged.setdefault(key, {**lead, 'discoveries': []})['discoveries'].append({
            field: lead[field] for field in ('discovery_source_id', 'discovery_query', 'target_provider', 'target_domains',
                                            'aggregation_provider', 'publisher_raw', 'publisher_url_raw',
                                            'source_file', 'source_sha256')})
    write(run / 'workpapers/leads.json', list(merged.values()))
    coverage = []
    daily_keys = set(daily)
    current_keys = set(primary) | daily_keys | set(historical)
    for cid, lang, sid, query in primary:
        captures = [cap for key, cap in latest.items()
                    if key in current_keys and key[:3] == (cid, lang, sid)]
        unresolved = [cap for cap in captures if not cap['success'] or
                      (cap.get('possibly_truncated') and capture_key(cap) in daily_keys | set(historical))]
        deferred = [job for job in plan['deferred'] if job['key'][:3] == [cid, lang, sid]] if plan else []
        coverage.append(dict(company_id=cid, lang=lang, discovery_source_id=sid,
                             target_provider=sources.get(sid, {}).get('provider'),
                             status='incomplete' if unresolved or deferred else 'returned_index_leads' if any(c.get('item_count') for c in captures) else 'empty_in_index',
                             queries=captures, unresolved_queries=[cap['query'] for cap in unresolved],
                             deferred_historical_queries=[job['key'][3] for job in deferred],
                             historical_plan='workpapers/rss_plan.json' if plan else None,
                             body_coverage='not_established', publication_time_verified=False))
    write(run / 'workpapers/media_discovery_coverage.json', {
        'run_id': meta['run_id'], 'rss_journal_sha256': sha(journal),
        **({'sources_sha256': sha(run / 'workpapers/sources.json'),
            'plan_sha256': sha(run / 'workpapers/rss_plan.json') if plan else None}
           if meta.get('coverage_version') == 2 else {}),
        'configuration_status': 'snapshot' if media_path.exists() else 'legacy_without_media_snapshot',
        'media_sources_sha256': sha(media_path) if media_path.exists() else None,
        'disabled_sources': [s['source_id'] for s in sources.values() if not s['enabled']],
        'coverage': coverage,
        'limitation': '仅记录实际索引发现及失败/截断；媒体身份、正文和原页日期由Agent回源核定；空结果不证明无新闻。'})


async def collect(run, retry_failed=False, normal_only=False, headless_workers=4, normal_workers=1):
    """Overlap independent outputs inside the caller's one exclusive task lock."""
    run, _ = context(run)
    targets = [dict(company_id=cid, key='official-' + str(i), url=url, kind='official')
               for cid, seed in read(run / 'workpapers/sources.json').items()
               for i, url in enumerate(seed['official_urls'])]
    def collect_rss():
        with timed_stage(run, 'rss'):
            rss(run, retry_failed)
    async def official():
        with timed_stage(run, 'official'):
            await pages(run, targets, 'official', retry_failed, normal_only, headless_workers, normal_workers)
    results = await asyncio.gather(asyncio.get_running_loop().run_in_executor(None, collect_rss),
                                   official(), return_exceptions=True)
    # Wait for both sides before propagating failure, keeping all writes under the task lock.
    for result in results:
        if isinstance(result, BaseException):
            raise result


BAD = ('access denied', 'verify you are human', 'just a moment', '安全验证', '页面不存在',
       'page not found', '403 forbidden', 'enable javascript and cookies', 'you have been blocked',
       'request could not be satisfied', "we've detected unusual activity", '安全策略拦截')

DEFAULT_ATTEMPT_TIMEOUT_MS = 60000
CLEANUP_TIMEOUT_SECONDS = 3
PLAYWRIGHT_START_TIMEOUT_SECONDS = 15


async def bounded_cleanup(operation, event, record):
    row = dict(event=event, started_at=now(), success=False)
    tick = time.monotonic()
    try:
        await asyncio.wait_for(operation, CLEANUP_TIMEOUT_SECONDS)
        row['success'] = True
    except Exception as exc:
        row['error_type'] = type(exc).__name__
    finally:
        row.update(completed_at=now(), elapsed_seconds=round(time.monotonic()-tick, 6))
        record(row)
    return row


@asynccontextmanager
async def bounded_playwright(manager, record):
    row = dict(event='playwright_start', started_at=now(), success=False)
    tick = time.monotonic()
    try:
        playwright = await asyncio.wait_for(manager.__aenter__(), PLAYWRIGHT_START_TIMEOUT_SECONDS)
        row['success'] = True
    except Exception as exc:
        row['error_type'] = type(exc).__name__
        row.update(completed_at=now(), elapsed_seconds=round(time.monotonic()-tick, 6))
        record(row)
        # A partly started driver also gets a bounded cleanup attempt.
        await bounded_cleanup(manager.__aexit__(None, None, None), 'playwright_stop_after_start_failure', record)
        raise
    else:
        row.update(completed_at=now(), elapsed_seconds=round(time.monotonic()-tick, 6))
        record(row)
    try:
        yield playwright
    finally:
        await bounded_cleanup(manager.__aexit__(None, None, None), 'playwright_stop', record)


async def wait_ready(page, target):
    """Bound DOM settling; technical readiness never approves article completeness."""
    selector = target.get('ready_selector', 'article, main, [role="main"]')
    timeout = target.get('ready_timeout_ms', 2500)
    stable = target.get('ready_stable_ms', 500)
    started = time.monotonic()
    changed, previous, state = started, None, {}
    while True:
        elapsed = (time.monotonic()-started)*1000
        remaining = (timeout-elapsed)/1000
        if remaining <= 0:
            return dict(method='bounded_dom_stability', selector=selector, selected=bool(state.get('selected')),
                        stable=False, waited_ms=round(elapsed), semantic_review_required=True)
        try:
            state = await asyncio.wait_for(page.evaluate('''selector => {
            const node = document.querySelector(selector);
            return {selected: !!node, text: (node || document.body)?.innerText || '',
                dates: [...document.querySelectorAll('meta, script[type="application/ld+json"]')]
                    .map(n => n.tagName === 'META' ? [n.name, n.getAttribute('property'), n.content] : n.textContent)};
            }''', selector), remaining)
        except asyncio.TimeoutError:
            return dict(method='bounded_dom_stability', selector=selector, selected=bool(state.get('selected')),
                        stable=False, timed_out=True, waited_ms=timeout, semantic_review_required=True)
        current = time.monotonic()
        signature = (state.get('text'), json.dumps(state.get('dates'), ensure_ascii=False))
        if signature != previous:
            previous, changed = signature, current
        elapsed = (current-started)*1000
        if state.get('selected') and elapsed >= 750 and (current-changed)*1000 >= stable:
            return dict(method='bounded_dom_stability', selector=selector, selected=True, stable=True,
                        waited_ms=round(elapsed), semantic_review_required=True)
        if elapsed >= timeout:
            return dict(method='bounded_dom_stability', selector=selector, selected=bool(state.get('selected')),
                        stable=False, waited_ms=round(elapsed), semantic_review_required=True)
        await asyncio.sleep(min(0.2, max(0, (timeout-elapsed)/1000)))


async def pages(run, targets, stage, retry_failed=False, normal_only=False, headless_workers=4, normal_workers=1):
    from playwright.async_api import async_playwright
    run, meta = context(run)
    identifier(stage)
    if type(headless_workers) is not int or not 1 <= headless_workers <= 8 or type(normal_workers) is not int or not 1 <= normal_workers <= 2:
        raise ValueError('浏览器并发范围：headless 1—8，normal 1—2')
    for target in targets:
        identifier(target['key'])
        if target['company_id'] not in meta['windows']:
            raise ValueError('采集目标不属于本轮公司')
        http_url(target['url'])
        if 'ready_selector' in target and (not isinstance(target['ready_selector'], str) or not target['ready_selector'].strip()):
            raise ValueError('ready_selector必须为非空CSS选择器')
        for field, low, high in (('ready_timeout_ms', 750, 10000), ('ready_stable_ms', 250, 1500),
                                 ('redirect_timeout_ms', 500, 10000), ('attempt_timeout_ms', 1000, 120000)):
            if field in target and (type(target[field]) is not int or not low <= target[field] <= high):
                raise ValueError('非法页面就绪等待参数：' + field)
    if len({(x['company_id'], x['key'], x['url']) for x in targets}) != len(targets):
        raise ValueError('采集目标重复')
    dest = run / 'workpapers' / (stage + '_access.json')
    output = read(dest, [])
    latest = {(x['company_id'], x['key'], x['url']): x for x in output}
    targets = [x for x in targets if (x['company_id'], x['key'], x['url']) not in latest or
               not latest[x['company_id'], x['key'], x['url']].get('complete', True) or
               (retry_failed and not latest[x['company_id'], x['key'], x['url']]['success'])]
    if not targets:
        return
    lifecycle_path = run / 'workpapers' / (stage + '_lifecycle.json')
    lifecycle = read(lifecycle_path, [])
    invocation = uuid.uuid4().hex
    def record_lifecycle(row):
        lifecycle.append(dict(invocation_id=invocation, **row))
        write(lifecycle_path, lifecycle)
    async with bounded_playwright(async_playwright(), record_lifecycle) as playwright:
        browsers = {}
        launch_errors = {}
        launch_lock = asyncio.Lock()
        slots = {'headless': asyncio.Semaphore(headless_workers), 'normal': asyncio.Semaphore(normal_workers)}
        async def capture(target, mode):
            row = dict(mode=mode, started_at=now(), retrieved_at=None, success=False, url=target['url'])
            tick = time.monotonic()
            page = None
            async def acquire():
                nonlocal page
                row['phase'] = 'browser_launch'
                async with launch_lock:
                    if 'blocker' in launch_errors and mode not in browsers:
                        row.update(error_type=launch_errors['blocker'], blocker='mach_permission_denied',
                                   browser_launch_reused_failure=True)
                        return
                    if mode in launch_errors:
                        row.update(error_type=launch_errors[mode], browser_launch_reused_failure=True)
                        return
                    if mode not in browsers:
                        try:
                            browsers[mode] = await playwright.chromium.launch(channel='chrome', headless=mode == 'headless')
                        except Exception as exc:
                            launch_errors[mode] = type(exc).__name__
                            if mach_launch_denied(exc):
                                launch_errors['blocker'] = type(exc).__name__
                                row['blocker'] = 'mach_permission_denied'
                            raise
                row['phase'] = 'new_page'
                page = await browsers[mode].new_page()
                row['phase'] = 'navigation'
                response = await page.goto(target['url'], wait_until='domcontentloaded', timeout=25000)
                row.update(final_url=page.url, status=response.status if response else None)
                if urlparse(page.url).hostname in ('news.google.com', 'consent.google.com'):
                    row['phase'] = 'redirect'
                    try:
                        await page.wait_for_url(lambda url: urlparse(url).hostname not in ('news.google.com', 'consent.google.com'),
                                                timeout=target.get('redirect_timeout_ms', 2500))
                    except Exception as exc:
                        row['redirect_wait_error_type'] = type(exc).__name__
                if urlparse(page.url).hostname in ('news.google.com', 'consent.google.com'):
                    row['readiness'] = dict(method='unresolved_aggregator', selected=False, stable=False,
                                            semantic_review_required=True)
                else:
                    row['phase'] = 'readiness'
                    row['readiness'] = await wait_ready(page, target)
                    if row['readiness'].get('timed_out'):
                        row.update(error_type='TimeoutError', failure_phase='readiness', timed_out=True)
                        return
                row['phase'] = 'html'
                html = await page.content()
                row.update(snapshot(run, target['company_id'], '.html', html.encode()))
                row['phase'] = 'body'
                body = await page.locator('body').inner_text(timeout=8000)
                row['text'] = snapshot(run, target['company_id'], '.txt', body.encode())
                row.update(retrieved_at=now(), final_url=page.url)
                row['phase'] = 'title'
                title = await page.title()
                row['title'] = title
                row['phase'] = 'links'
                links = await page.locator('a[href]').evaluate_all(
                    '(xs)=>xs.map(a=>({text:a.innerText,url:a.href})).filter(x=>/^https?:/i.test(x.url))')
                row['links'] = snapshot(run, target['company_id'], '.links.json', json.dumps(links, ensure_ascii=False).encode())
                blocked = any(x in (title + body[:2500]).lower() for x in BAD)
                unresolved = target.get('kind') != 'official' and urlparse(page.url).hostname in ('news.google.com', 'consent.google.com')
                explicit_selector_missing = 'ready_selector' in target and not row['readiness']['selected']
                selected_unstable = row['readiness']['selected'] and not row['readiness']['stable']
                row['success'] = not row.get('timed_out') and not blocked and not unresolved and not explicit_selector_missing and not selected_unstable and len(body) >= 180 and (row['status'] or 0) < 400
                row['limitation'] = '仅访问及正文候选检查；公司、事件、日期和正文完整性仍需逐条审核'
                row['phase'] = 'captured'
            try:
                await asyncio.wait_for(acquire(), target.get('attempt_timeout_ms', DEFAULT_ATTEMPT_TIMEOUT_MS)/1000)
            except Exception as exc:
                row['error_type'] = type(exc).__name__
                row['failure_phase'] = row.get('phase')
                row['timed_out'] = isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                if row.get('phase') == 'readiness' and row['timed_out']:
                    row['readiness'] = dict(method='bounded_dom_stability', success=False, timed_out=True,
                                            semantic_review_required=True)
            finally:
                if page is not None:
                    cleanup = await bounded_cleanup(page.close(), 'page_close', lambda result: record_lifecycle(
                        dict(company_id=target['company_id'], key=target['key'], mode=mode, **result)))
                    if not cleanup['success']:
                        row['close_error_type'] = cleanup['error_type']
                row['missing_capture_fields'] = [field for field in ('path', 'text', 'title', 'links') if field not in row]
                row.update(completed_at=now(), elapsed_seconds=round(time.monotonic()-tick, 6))
            return row

        async def process(target):
            previous = latest.get((target['company_id'], target['key'], target['url']))
            if previous and not previous.get('complete', True):
                row = previous
            else:
                row = {**target, 'attempts': [], 'success': False, 'complete': False}
                output.append(row)
                write(dest, output)
            if not row['attempts']:
                mode = 'normal' if normal_only else 'headless'
            elif row['attempts'][-1]['success'] or row['attempts'][-1]['mode'] == 'normal':
                row.update(success=row['attempts'][-1]['success'], complete=True)
                write(dest, output)
                return
            else:
                mode = 'normal'
            while True:
                async with slots[mode]:
                    attempt = await capture(target, mode)
                row['attempts'].append(attempt)
                row.update(success=attempt['success'],
                           complete=attempt['success'] or mode == 'normal' or bool(attempt.get('blocker')))
                write(dest, output)
                if row['complete']:
                    return
                mode = 'normal'
        try:
            await asyncio.gather(*(process(target) for target in targets))
        finally:
            await asyncio.gather(*(bounded_cleanup(browser.close(), 'browser_close',
                lambda result, mode=mode: record_lifecycle(dict(mode=mode, **result))) for mode, browser in browsers.items()))


def extract(run):
    from bs4 import BeautifulSoup
    run, _ = context(run)
    rows = []
    for path in sorted((run / 'workpapers').glob('*_access.json')):
        if path.name == 'rss_access.json':
            continue
        for target in read(path, []):
            for cap in target['attempts']:
                if 'path' not in cap or 'text' not in cap:
                    continue
                html = inside(run, cap['path'])
                text = inside(run, cap['text']['path'])
                if sha(html) != cap['sha256'] or sha(text) != cap['text']['sha256']:
                    raise ValueError('原件哈希变化')
                cid = capture_id(cap)
                cache_path = run / 'workpapers/extracted' / (cid + '.json')
                candidate = read(cache_path)
                if candidate is not None and (candidate.get('body_path') != cap['text']['path'] or
                                               candidate.get('body_sha256') != cap['text']['sha256']):
                    raise ValueError('提取缓存正文与所选原件不一致')
                if candidate is None:
                    soup = BeautifulSoup(html.read_text(), 'html.parser')
                    dates = [{'field': n.get('property', n.get('name')), 'value_raw': n.get('content')}
                             for n in soup.select('meta') if any(s in (n.get('property', n.get('name', ''))).lower()
                                                                for s in ('published', 'modified', 'pubdate'))]
                    # Preserve separate JSON-LD documents and all competing dates for human attribution.
                    candidate = dict(date_candidates_raw=dates,
                                     structured_raw=[n.get_text() for n in soup.select('script[type="application/ld+json"]')],
                                     body_path=cap['text']['path'], body_sha256=cap['text']['sha256'],
                                     body_line_count=len(text.read_text().splitlines()), reviewed=False)
                    write(cache_path, candidate)
                rows.append(dict(company_id=target['company_id'], key=target['key'], kind=target.get('kind'),
                                 access_file=path.relative_to(run).as_posix(), capture_id=cid, capture=cap, **candidate))
    write(run / 'workpapers/article_candidates.json', rows)
    return rows
