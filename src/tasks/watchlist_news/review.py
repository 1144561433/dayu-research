"""Small evidence indexes and mechanical assembly of explicit human judgments."""
import copy
import json
import uuid
from datetime import timedelta
from pathlib import Path, PurePosixPath

from common import ASSETS, context, dt, identifier, inside, now, read, sha, write


EVENT_TEXT = ('title', 'fact', 'investment_readthrough', 'next_check', 'date_basis',
              'event_date', 'verification', 'dedup_note')
COMPANY_TEXT = ('coverage', 'financial_checks', 'identity_check', 'search_check', 'official_check',
                'forward_check', 'reverse_check', 'dedup_check')


def require_text(obj, fields):
    if not isinstance(obj, dict) or any(not isinstance(obj.get(field), str) or not obj[field].strip() for field in fields):
        raise ValueError('人工判断缺少必填文本：' + ', '.join(fields))


def chunks(values, size=40):
    return [values[i:i+size] for i in range(0, len(values), size)]


def packet(run):
    from collect import extract
    run, meta = context(run)
    candidates = extract(run)
    root = run / 'workpapers/review_packet'
    sources = read(run / 'workpapers/sources.json', {})
    leads = read(run / 'workpapers/leads.json', [])
    media = read(run / 'workpapers/media_discovery_coverage.json', {}).get('coverage', [])
    access_evidence = {cid: [] for cid in meta['windows']}
    for path in sorted((run / 'workpapers').glob('*_access.json')):
        if path.name == 'rss_access.json':
            continue
        accesses = read(path, [])
        for cid in meta['windows']:
            selected = [row for row in accesses if row['company_id'] == cid]
            if selected:
                access_evidence[cid].append(dict(path=path.relative_to(run).as_posix(), targets=len(selected),
                    failed_targets=sum(not row.get('success') for row in selected),
                    partial_captures=sum('path' not in cap or 'text' not in cap
                                         for row in selected for cap in row.get('attempts', [])),
                    lifecycle_path=path.with_name(path.name.replace('_access.json', '_lifecycle.json')).relative_to(run).as_posix()
                    if path.with_name(path.name.replace('_access.json', '_lifecycle.json')).exists() else None))
    index = dict(version=1, run_id=meta['run_id'], cutoff=meta['cutoff'], companies=[],
                 limitation='索引及行号仅辅助人工审核；正文、日期及事实均未自动核定。')
    for cid, window in meta['windows'].items():
        identifier(cid)
        folder = root / cid
        entries = []
        for candidate in candidates:
            if candidate['company_id'] != cid:
                continue
            capid, cap = candidate['capture_id'], candidate['capture']
            body = inside(run, candidate['body_path'])
            numbered = folder / (capid + '.lines.txt')
            numbered_text = ''.join(f'{i}\t{line}\n' for i, line in enumerate(body.read_text().splitlines(), 1))
            if not numbered.exists() or numbered.read_text() != numbered_text:
                numbered.parent.mkdir(parents=True, exist_ok=True)
                numbered.write_text(numbered_text)
            detail = {**candidate, 'numbered_body_path': numbered.relative_to(run).as_posix(),
                      'original_body_path': candidate['body_path'],
                      'numbered_body_sha256': sha(numbered),
                      'date_requires_review': True, 'body_requires_review': True}
            detail_path = folder / (capid + '.json')
            write(detail_path, detail)
            entries.append(dict(capture_id=capid, key=candidate['key'], kind=candidate['kind'], mode=cap.get('mode'),
                                success=cap.get('success'), title_raw=cap.get('title'),
                                final_url=cap.get('final_url', cap.get('url')), body_line_count=candidate['body_line_count'],
                                detail_path=detail_path.relative_to(run).as_posix()))
        company_leads = [x for x in leads if x['company_id'] == cid]
        lead_paths, capture_paths = [], []
        for group, values, paths in [('leads', company_leads, lead_paths), ('captures', entries, capture_paths)]:
            for i, batch in enumerate(chunks(values), 1):
                path = folder / f'{group}-{i}.json'
                write(path, batch)
                paths.append(path.relative_to(run).as_posix())
        company_path = folder / 'index.json'
        write(company_path, dict(company_id=cid, window=window, sources=sources.get(cid, {}),
                                 lead_count=len(company_leads), capture_count=len(entries),
                                 lead_pages=lead_paths, capture_pages=capture_paths,
                                 access_evidence=access_evidence[cid],
                                 lifecycle_evidence=[path.relative_to(run).as_posix() for path in
                                                     sorted((run / 'workpapers').glob('*_lifecycle.json'))],
                                 discovery_coverage=[{k: v for k, v in row.items() if k != 'queries'}
                                                     for row in media if row['company_id'] == cid],
                                 discovery_evidence='workpapers/media_discovery_coverage.json'))
        index['companies'].append(dict(company_id=cid, lead_count=len(company_leads), capture_count=len(entries),
                                       path=company_path.relative_to(run).as_posix()))
    write(root / 'index.json', index)
    template_path = run / 'workpapers/judgments.json'
    if not template_path.exists():
        template = read(ASSETS / 'templates/judgments.json')
        company_template = read(ASSETS / 'templates/review.json')['_company_template']
        template['companies'] = {cid: copy.deepcopy(company_template) for cid in meta['windows']}
        write(template_path, template)
    return root / 'index.json'


def evidence_lines(run, capid, first, last):
    run, _ = context(run)
    identifier(capid)
    candidates = read(run / 'workpapers/article_candidates.json', [])
    candidate = next((x for x in candidates if x.get('capture_id') == capid), None)
    if candidate is None:
        raise ValueError('capture_id不在当前正文索引中')
    path = inside(run, candidate['body_path'])
    if sha(path) != candidate['body_sha256']:
        raise ValueError('正文原件哈希变化')
    lines = path.read_text().splitlines()
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(lines) or last-first >= 120:
        raise ValueError('每次读取1—120行有效正文范围')
    return '\n'.join(f'{i}\t{lines[i-1]}' for i in range(first, last+1))


def _verified_file(run, evidence):
    name = evidence.get('path') if isinstance(evidence, dict) else None
    if (not isinstance(name, str) or not name.startswith(('originals/', 'workpapers/'))
            or PurePosixPath(name).as_posix() != name or '..' in PurePosixPath(name).parts):
        return False
    path = inside(run, name)
    return path.is_file() and path.stat().st_size > 0 and sha(path) == evidence.get('sha256')


def _check_official(run, seeds, companies, complete):
    access = read(run / 'workpapers/official_access.json', [])
    latest = {(row['company_id'], row['url']): row for row in access}
    official = {}
    for cid in complete:
        if 'official_evidence' in companies[cid]:
            if not _verified_file(run, companies[cid]['official_evidence']):
                raise ValueError('替代官方入口依据缺失或已改变')
            continue
        urls = seeds[cid]['official_urls']
        if not urls:
            raise ValueError('缺少官方入口核查或替代依据，保留公司缺口')
        official[cid] = []
        for url in urls:
            row = latest.get((cid, url), {})
            attempt = (row.get('attempts') or [{}])[-1]
            if (row.get('success') is not True or row.get('complete') is not True
                    or attempt.get('success') is not True or attempt.get('url') != url
                    or not _verified_file(run, attempt) or not _verified_file(run, attempt.get('text'))):
                raise ValueError('缺少官方入口核查或替代依据，保留公司缺口')
            # Retention follows these references in the approved review.
            official[cid].append(dict(url=url, path=attempt['path'], sha256=attempt['sha256'],
                                      text=attempt['text']))
    return official


def check_media_coverage(run, companies):
    """Reconcile the fixed window with actual captures before assembly and publication."""
    from collect import capture_key, query_text, query_alias, split_capped, media_registry
    from discovery import requirements

    folder = run / 'workpapers'
    report = read(folder / 'media_discovery_coverage.json', {})
    journal = folder / 'rss_access.jsonl'
    rows = report.get('coverage', [])
    complete = {cid for cid, c in companies.items() if c.get('status') != 'partial'}
    audited = {cid for cid, c in companies.items() if 'history_review' in c}
    if not (complete or audited):
        return
    meta = read(run / 'run.json')
    if any(row.get('status') == 'incomplete' and row['company_id'] in complete for row in rows):
        raise ValueError('存在未补齐索引缺口的公司不能标记为完成')
    current = (journal.is_file() and report.get('run_id') == run.name and
               report.get('rss_journal_sha256') == sha(journal))
    if 'coverage_version' not in meta:
        if audited:
            raise ValueError('旧轮不能新增跨轮审核')
        if (folder / 'final_qa.json').is_file() or (
                current and 'plan_sha256' not in report and complete <= {row['company_id'] for row in rows}):
            return
        raise ValueError('旧轮缺少原索引核查依据，须核实原版本或保留缺口')
    if meta.get('coverage_version') != 2 or not current:
        raise ValueError('本轮索引核查与采集记录不符，须恢复覆盖记录或保留缺口')
    for name, expected in [('media_sources', meta['media_sources_sha256']),
                           ('sources', report.get('sources_sha256')), ('rss_plan', report.get('plan_sha256'))]:
        path = folder / (name + '.json')
        if not path.is_file() or sha(path) != expected:
            raise ValueError('本轮索引核查缺少同版依据：' + name)
    seeds = read(folder / 'sources.json')
    sources = {s['source_id']: s for s in media_registry(folder / 'media_sources.json')['sources']}
    primary, starts, jobs, settings = requirements(run, meta, seeds, sources, query_text, query_alias, True)
    plan = read(folder / 'rss_plan.json')
    latest = {capture_key(row): row for row in map(json.loads, journal.read_bytes().splitlines())}
    daily = set(split_capped(primary, latest, starts, meta, seeds, sources, True))
    groups = [(row['company_id'], row['lang'], row['discovery_source_id']) for row in rows
              if row['company_id'] in complete and row['status'] in ('returned_index_leads', 'empty_in_index')]
    if sorted(groups) != sorted(key[:3] for key in primary if key[0] in complete):
        raise ValueError('公司、语言或启用来源覆盖不全')
    for key in set(primary) | daily:
        hit = latest.get(key, {})
        if key[0] in complete and (hit.get('success') is not True or not _verified_file(run, hit)
                                   or key in daily and hit.get('possibly_truncated')):
            raise ValueError('本轮索引核查缺少成功查询')
    coverage_sha = sha(folder / 'media_discovery_coverage.json')
    _check_history(run, meta, settings, jobs, plan, latest, companies, complete, audited, coverage_sha)
    return dict(coverage_sha256=coverage_sha, official=_check_official(run, seeds, companies, complete))


def _check_history(run, meta, settings, jobs, plan, latest, companies, complete, audited, coverage_sha):
    from discovery import reviewed_queries

    carried = plan.get('reviewed', {})
    verified = reviewed_queries(run, meta, settings) if carried else {}
    selected = {job['id'] for job in plan['selected']}
    eligible = {cid: set() for cid in audited}
    for job in jobs:
        identity, cid = job['id'], job['key'][0]
        if cid not in complete and cid not in audited:
            continue
        if identity in verified and verified[identity] == carried.get(identity):
            continue
        hit = latest.get(tuple(job['key']), {})
        if (identity not in selected or hit.get('success') is not True or hit.get('possibly_truncated')
                or not _verified_file(run, hit)):
            if cid in complete:
                raise ValueError('历史索引缺口或已核依据失效')
            continue
        if cid in audited and dt(hit['retrieved_at']) >= dt(job['day_end']) + timedelta(hours=settings['index_settle_hours']):
            eligible[cid].add(identity)
    for cid in audited:
        proof = companies[cid]['history_review']
        require_text(proof, ('basis', 'coverage_sha256'))
        ids = proof.get('query_ids')
        if (cid in complete or proof['coverage_sha256'] != coverage_sha
                or not isinstance(ids, list) or not ids or not all(isinstance(q, str) for q in ids)
                or len(ids) != len(set(ids))
                or not set(ids) <= eligible[cid]):
            raise ValueError('分段审核须绑定本公司本轮已稳定、未截断且已核正文的历史查询')


def assemble(run, judgments_path):
    from collect import extract, http_url
    run, meta = context(run)
    judgments_path = inside(run, str(judgments_path))
    if not judgments_path.relative_to(run).as_posix().startswith('workpapers/'):
        raise ValueError('人工判断文件必须位于本轮workpapers')
    current = read(run / 'workpapers/review.json', {})
    if current.get('approved') is True:
        raise ValueError('已批准审核禁止由组装入口覆盖')
    judgments = read(judgments_path)
    if not isinstance(judgments, dict) or set(judgments.get('companies', {})) != set(meta['windows']):
        raise ValueError('人工逐公司判断必须与本轮名单一致')
    audit_path = judgments.get('audit_path', 'workpapers/audit.md')
    inside(run, audit_path)
    for company in judgments['companies'].values():
        require_text(company, COMPANY_TEXT)
        if company.get('status') not in ('completed_with_stated_scope', 'partial') or not isinstance(company.get('gaps'), list):
            raise ValueError('人工逐公司状态及缺口未填写')
        if bool(company['gaps']) != (company['status'] == 'partial'):
            raise ValueError('人工公司状态与缺口不一致')
    discovery = check_media_coverage(run, judgments['companies'])
    candidates = {x['capture_id']: x for x in extract(run)}
    review = dict(approved=False, reviewed_at='', audit_path=audit_path,
                  companies=copy.deepcopy(judgments['companies']), events=[], exclusions=copy.deepcopy(judgments.get('exclusions', [])))
    if discovery:
        review['discovery_evidence'] = discovery
    for judgment in judgments.get('events', []):
        require_text(judgment, EVENT_TEXT)
        if judgment.get('company_id') not in meta['windows'] or type(judgment.get('major')) is not bool:
            raise ValueError('人工事件公司或major未填写')
        identifier(judgment.get('event_id'))
        if 'published_at' not in judgment or judgment.get('date_precision') not in ('timestamp', 'day', 'unknown'):
            raise ValueError('人工原页日期判断未填写')
        event = {k: copy.deepcopy(v) for k, v in judgment.items() if k != 'sources'}
        event['sources'] = []
        for selection in judgment.get('sources', []):
            candidate = candidates.get(selection.get('capture_id'))
            if candidate is None or candidate['company_id'] != event['company_id']:
                raise ValueError('选中capture不存在或不属于事件公司')
            cap = candidate['capture']
            require_text(selection, ('provider', 'title', 'source_type', 'published_raw', 'quote_raw', 'locator'))
            bounds = selection.get('body_lines')
            lines = inside(run, candidate['body_path']).read_text().splitlines()
            if not isinstance(bounds, list) or len(bounds) != 2 or any(type(n) is not int for n in bounds) or not 1 <= bounds[0] <= bounds[1] <= len(lines):
                raise ValueError('人工正文行范围无效')
            if selection['quote_raw'] not in '\n'.join(lines[bounds[0]-1:bounds[1]]):
                raise ValueError('人工引文不在选中正文行范围')
            date_evidence = selection.get('date_evidence', {})
            if date_evidence.get('status') == 'unknown':
                require_text(date_evidence, ('reason',))
                if selection['published_raw'] != '未知':
                    raise ValueError('未知日期证据必须保留原页日期未知')
            else:
                require_text(date_evidence, ('path', 'quote_raw'))
                if date_evidence['path'] not in (cap['path'], candidate['body_path']):
                    raise ValueError('日期证据必须来自所选capture原件')
                if date_evidence['quote_raw'] not in inside(run, date_evidence['path']).read_text():
                    raise ValueError('人工日期引文不在所选原件')
            url = http_url(cap.get('final_url') or cap.get('url'))
            if url.split('/')[2] in ('news.google.com', 'consent.google.com'):
                raise ValueError('聚合页不能组装为原文来源')
            event['sources'].append(dict(source_id='LOCAL-' + candidate['capture_id'], provider=selection['provider'],
                title=selection['title'], source_type=selection['source_type'], url=url,
                published_raw=selection['published_raw'],
                retrieved_at=cap['retrieved_at'] if 'started_at' in cap else cap.get('completed_at') or cap['retrieved_at'],
                path=cap['path'], sha256=cap['sha256'], text_path=candidate['body_path'],
                text_sha256=candidate['body_sha256'], quote_raw=selection['quote_raw'], locator=selection['locator'],
                body_lines=bounds, date_evidence=date_evidence, capture_id=candidate['capture_id']))
        if not event['sources']:
            raise ValueError('人工事件未选择证据来源')
        review['events'].append(event)
    if current:
        write(run / 'workpapers/review_drafts' / (uuid.uuid4().hex + '.json'), current)
    write(run / 'workpapers/review.json', review)
    write(run / 'workpapers/review_assemblies' / (uuid.uuid4().hex + '.json'),
          dict(assembled_at=now(), judgments_path=judgments_path.relative_to(run).as_posix(), judgments_sha256=sha(judgments_path),
               review_sha256=sha(run / 'workpapers/review.json'), approved=False,
               limitation='仅组装人工判断和可回查元数据；执行者仍须逐项审核并亲自批准。'))
    return run / 'workpapers/review.json'
