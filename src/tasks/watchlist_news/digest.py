"""Render five-field news entries from audited events and optional reviewed revisions."""
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from common import ROOT, inside, locked, now, read, sha, write, record_path


def event_key(event):
    return event['company_id'], event['event_id']


def source_urls(event):
    urls = [s['url'] for s in event['sources']] if 'sources' in event else [event['source_url']]
    urls = list(dict.fromkeys(urls))
    if not urls or any(urlparse(url).scheme not in ('http', 'https') or not urlparse(url).hostname for url in urls):
        raise ValueError('新闻原文链接必须为HTTP(S)地址')
    return urls


def render_event(event):
    title = event.get('title') or (event['sources'][0]['title'] if 'sources' in event else event['source_headline'])
    title = ' '.join(title.split())
    fields = (title, event['fact'], event['investment_readthrough'], event['next_check'])
    if any(not isinstance(value, str) or not value.strip() for value in fields):
        raise ValueError('新闻五项展示内容缺失')
    urls = source_urls(event)
    links = '；'.join(f'[原文{index if len(urls) > 1 else ""}](<{url}>)'
                     for index, url in enumerate(urls, 1))
    return (f'#### {title}\n\n**摘要：** {event["fact"].strip()}\n\n'
            f'**可能影响：** {event["investment_readthrough"].strip()}\n\n'
            f'**后续关注：** {event["next_check"].strip()}\n\n{links}')


def readable_cutoff(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError('信息截止时间必须带时区')
    offset = stamp.strftime('%z')
    return f'{stamp:%Y年%m月%d日 %H:%M}（UTC{offset[:3]}:{offset[3:]}）'


def trace_comment(data):
    # Keep arbitrary paths from closing the HTML comment and leaking metadata.
    payload = json.dumps(data, ensure_ascii=False, indent=2).replace('<', '\\u003c').replace('>', '\\u003e')
    return '<!--\n' + payload + '\n-->'


def revised_events(run, events, ledger, revision):
    review = read(revision)
    if not review or review.get('approved') is not True or not review.get('reviewed_at'):
        raise ValueError('摘要补充尚未完成审核')
    if review.get('base_ledger_sha256') != sha(ledger):
        raise ValueError('摘要补充对应的原审核数据已改变')
    audit = inside(run, review['audit_path'])
    if not audit.is_file() or not audit.read_text().strip():
        raise ValueError('缺少摘要补充审核底稿')
    rows = review['events']
    keyed = {event_key(event): event for event in rows}
    if len(keyed) != len(rows) or set(keyed) != {event_key(event) for event in events}:
        raise ValueError('摘要补充必须逐项对应原事件，禁止增删或重复')
    result = []
    for event in events:
        row = keyed[event_key(event)]
        # Older single-source ledgers can predate text_sha256.
        sources = event.get('sources', [event])
        allowed = {inside(run, source['text_path']): source.get('text_sha256') for source in sources}
        if not row.get('evidence'):
            raise ValueError('详细摘要缺少原文证据')
        for evidence in row['evidence']:
            path = inside(run, evidence['path'])
            if (path not in allowed or (allowed[path] is not None and allowed[path] != evidence['sha256'])
                    or sha(path) != evidence['sha256'] or not evidence.get('quote')
                    or evidence['quote'] not in path.read_text()):
                raise ValueError('摘要证据范围、哈希或引文不一致')
        updated = {**event, **{field: row[field] for field in ('title', 'fact', 'investment_readthrough', 'next_check')}}
        render_event(updated)
        result.append(updated)
    return result, audit


def publish(run, output, companies, news_companies, cutoff, statuses, audit, events, revision=None):
    enabled = [company for company in companies if company.get('enabled') is True]
    expected = {company['company_id'] for company in enabled}
    if not set(news_companies) <= expected:
        raise ValueError('已采纳新闻含本轮名单之外的公司')
    if {event['company_id'] for event in events} != set(news_companies):
        raise ValueError('新闻事件与展示公司范围不一致')
    selected = [company for company in enabled if company['company_id'] in news_companies]
    partial = sum(statuses.get(company['company_id']) == 'partial' for company in enabled)
    intro = f'# 自选股新闻\n\n截至 {readable_cutoff(cutoff)}'
    if selected:
        intro += f'\n\n本期收录 **{len(selected)} 家公司** 的相关新闻。'
    if partial and selected:
        affected = '全部' if partial == len(enabled) else '部分'
        intro += (f'\n\n> 阅读范围：{affected}自选公司的资料覆盖不完整；'
                  '未列出新闻的公司不代表没有新动态。')
    content = [intro]
    for company in selected:
        blocks = [f'## {company["display_name"]}']
        section = None
        for event in sorted((e for e in events if e['company_id'] == company['company_id']), key=lambda e: not e['major']):
            group = '重大事项及相关报道' if event['major'] else '其他投资相关新闻'
            if group != section:
                blocks.append('### ' + group)
                section = group
            blocks.append(render_event(event))
        content.append('\n\n'.join(blocks))
    if not selected:
        if not enabled:
            content.append('本轮没有启用的自选公司。')
        elif partial:
            content.append(f'本轮 {len(enabled) - partial} 家公司完成检索，{partial} 家检索不完整。本期未收录相关新闻。')
        else:
            content.append(f'在已覆盖的 {len(enabled)} 家自选公司资料中，未发现可纳入的新增重大或投资相关新闻。')
    trace = trace_comment({'cutoff': cutoff, 'audit_path': str(audit),
                           'coverage': {'companies': len(enabled), 'with_news': len(selected), 'partial': partial}})
    result = '\n\n---\n\n'.join(content) + '\n\n' + trace + '\n'
    target = output / '自选股新闻汇总.md'
    if target.exists() and target.read_text() == result:
        return len(selected)
    revisions = run / 'workpapers/digest_revisions'
    revisions.mkdir(parents=True, exist_ok=True)
    previous_sha = sha(target) if target.exists() else None
    if previous_sha:
        backup = revisions / (previous_sha + '.md')
        if not backup.exists():
            backup.write_bytes(target.read_bytes())
    result_sha = hashlib.sha256(result.encode()).hexdigest()
    write(revisions / (result_sha + '.json'), {
        'at': now(), 'reason': '按任务定义逐公司展示标题、详细摘要、投资关联、下一核查点及原文链接',
        'previous_sha256': previous_sha, 'result_sha256': result_sha,
        'generator_sha256': sha(Path(__file__)),
        'event_ids': [list(event_key(e)) for e in events],
        'events_sha256': hashlib.sha256(json.dumps(events, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        'reviewed_revision': {'path': str(revision), 'sha256': sha(revision)} if revision else None,
        'omitted_company_ids': [c['company_id'] for c in enabled if c['company_id'] not in news_companies],
        'audit': str(audit)})
    temp = revisions / 'digest.tmp'
    temp.write_text(result)
    temp.replace(target)
    return len(selected)


def regenerate(run, revision=None):
    run = record_path(run)
    meta = read(run / 'run.json')
    output = Path(meta.get('output_dir', ROOT / 'output/news' / run.name))
    if meta.get('asset_contract') == 1:
        if meta['status'] != 'finalized':
            raise ValueError('未完成运行请使用finalize')
        review = read(run / 'workpapers/review.json')
        if not review.get('approved') or sha(run / 'workpapers/review.json') != meta['review_sha256']:
            raise ValueError('已审核底稿发生变化，不能仅重排汇总')
        snapshot = (run / 'originals/watchlist.json').read_bytes()
        if hashlib.sha256(snapshot).hexdigest() != meta['watchlist_sha256']:
            raise ValueError('名单快照已改变，不能重排汇总')
        companies = json.loads(snapshot)['companies']
        events = review['events']
        ledger = run / 'workpapers/review.json'
        statuses = {cid: checked['status'] for cid, checked in review['companies'].items()}
        audit = run / review['audit_path']
    else:
        if meta.get('status') not in ('completed', 'completed_with_gaps'):
            raise ValueError('历史运行尚未完成审核')
        companies = read(run / 'originals/watchlist_input.json')['companies']
        ledger = run / 'workpapers/approved_ledger.json'
        events = read(ledger)
        statuses = {cid: checked['status'] for cid, checked in meta['company_results'].items()}
        audit = run / 'workpapers/audit.md'
    if not audit.is_file():
        raise ValueError('缺少原数据审核入口')
    active_path = run / 'workpapers/digest_revisions/active_review.json'
    if revision is None and active_path.exists():
        active = read(active_path)
        revision = inside(run, active['path'])
        if sha(revision) != active['sha256']:
            raise ValueError('已启用的摘要审核版本发生变化')
    if revision is not None:
        revision = inside(run, record_path(revision).relative_to(run).as_posix())
        events, audit = revised_events(run, events, ledger, revision)
    if revision is not None:
        # Persist the validated selection first. A failed output replacement
        # can then resume the same revision instead of reverting to old prose.
        write(active_path, {'path': revision.relative_to(run).as_posix(), 'sha256': sha(revision)})
    count = publish(run, output, companies, {e['company_id'] for e in events}, meta['cutoff'], statuses, audit, events, revision)
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--revision', type=Path)
    args = parser.parse_args()
    run = record_path(args.run)
    with locked(run.parent.parent / '.task.lock'):
        print(regenerate(run, args.revision))
