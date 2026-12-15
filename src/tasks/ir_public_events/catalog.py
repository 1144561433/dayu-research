"""Publish the reviewed public-event catalog and its Markdown view. No discovery."""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
from urllib.parse import unquote, urlsplit

from jsonschema import Draft202012Validator
from markdown_it import MarkdownIt

from schemas.file_transactions import locked, write_bytes, write_json

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = ROOT / 'schemas/ir-public-events/v1.0.0/schema.json'
FOLLOWUP = Path('records/disclosure/公司公开活动资料跟进.json')
CATALOG = Path('output/公司公开活动资料.json')
VIEW = CATALOG.with_suffix('.md')
TABLE = """## 发言与录音

按最近新增资料的北京时间倒序排列。活动日期按主办方口径。复用、迁址和单纯转码不计为新增。

| 最近新增 | 公司 | 活动日期与场次 | 阅读与收听 | 来源和限制 |
| --- | --- | --- | --- | --- |"""


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _local(root, name):
    path = Path(name)
    if (not path.parts or path.parts[0] not in ('1财报', 'records') or '..' in path.parts
            or path.as_posix() != name or '\\' in name):
        raise ValueError(f'需项目相对路径 {name}')
    target = root / path
    if not target.resolve().is_relative_to(root / path.parts[0]) or not target.is_file():
        raise ValueError(f'资料缺失或越界 {name}')
    return target


def _day(value, year):
    if value is None:
        return '待核'
    day = date.fromisoformat(value)
    prefix = '' if day.year == year else f'{day.year} 年 '
    return f'{prefix}{day.month} 月 {day.day} 日'


def _link(item):
    path = item['path']
    for char in '% #?()':
        path = path.replace(char, f'%{ord(char):02X}')
    return f"[{item['label']}](../{path})"


def render(data):
    updated = data['updated_on']
    year = date.fromisoformat(updated).year
    events = data['events']
    companies = len({e['company'] for e in events})
    both = events and all({'reading', 'audio'} <= {m['kind'] for m in e['materials']} for e in events)
    total = f"{companies} 家公司，{len(events)} 场活动" + ('，均有阅读稿和录音' if both else '')
    header = f"更新至 **{_day(updated, None)}**　·　{total}"
    lines = [TABLE]
    for event in events:
        company = event['display_name']
        if event['ticker']:
            company = f"**{event['ticker']}** {company}"
        source = []
        if event['source_label']:
            if not event['source_url']:
                raise ValueError('已标注来源的链接缺失')
            source.append(f"[{event['source_label']}]({event['source_url']})")
        if event['limitations']:
            source.append(event['limitations'])
        cells = [_day(event['latest_added_date'], year), company,
                 f"{_day(event['event_date'], year)} · {event['title']}",
                 ' · '.join(map(_link, event['materials'])), ' · '.join(source) or '待核']
        if any('|' in cell or '\n' in cell or '\r' in cell for cell in cells):
            raise ValueError('表格内不允许竖线或换行')
        lines.append('| ' + ' | '.join(cells) + ' |')
    sections = ['# 公司公开活动资料', header, data['summary_md'], '\n'.join(lines), data['notes_md']]
    return ('\n\n'.join(filter(None, sections)) + '\n').encode()


def _check_links(root, markdown):
    targets = []
    for token in MarkdownIt().enable('table').parse(markdown.decode()):
        for child in token.children or ():
            if child.type not in ('link_open', 'image'):
                continue
            url = urlsplit(child.attrGet('href' if child.type == 'link_open' else 'src'))
            if url.scheme in ('http', 'https') or (not url.path and url.fragment):
                continue
            if url.scheme or url.netloc or not url.path.startswith('../'):
                raise ValueError(f'清单链接无效 {url.path}')
            _local(root, unquote(url.path[3:]))
            targets.append(unquote(url.path[3:]))
    return targets


def _versions(value):
    """Follow-up records keep older reviewed editions under media_execution."""
    if isinstance(value, dict):
        if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
            yield value['path'], value['sha256']
        for child in value.values():
            yield from _versions(child)
    elif isinstance(value, list):
        for child in value:
            yield from _versions(child)


def _check_event(root, event, tracked):
    key = event['event_id']
    if not tracked or tracked['event_id'] != key or tracked['company'] != event['company']:
        raise ValueError(f'与跟进身份不一致 {key}')
    actual = tracked.get('event_date_original')
    if actual and event['event_date'] and actual != event['event_date']:
        raise ValueError(f'与活动日期不一致 {key}')
    for path in event['review_paths']:
        _local(root, path)
    files = event['materials']
    audio = {m['sha256'] for m in files if m['kind'] == 'audio'}
    if len({m['path'] for m in files}) != len(files):
        raise ValueError(f'场内重复路径 {key}')
    versions = set(_versions(tracked))
    for item in files:
        if item['kind'] in ('reading', 'audio') and (item['path'], item['sha256']) not in versions:
            raise ValueError(f'跟进记录未关联同场稿件或录音版本 {key}')
        path = _local(root, item['path'])
        if digest(path) != item['sha256']:
            raise ValueError(f'文件版本不符 {path}')
        if item.get('audio_sha256') and (item['kind'] not in ('reading', 'bilingual')
                                         or item['audio_sha256'] not in audio):
            raise ValueError(f'稿件录音未绑定同场版本 {path}')


def validate(data, root, existing_ids=None):
    """Validate a reviewed snapshot against current tracking and local bytes."""
    schema = json.loads(SCHEMA.read_bytes())
    Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER).validate(data)
    tracked = json.loads((root / FOLLOWUP).read_bytes())['events']
    seen = set()
    last = data['updated_on']
    for event in data['events']:
        key = event['event_id']
        if key in seen:
            raise ValueError(f'活动 ID 重复 {key}')
        seen.add(key)
        added = event['latest_added_date'] or ''
        if added > last:
            raise ValueError('资料新增日越界或未按倒序排列')
        last = added
        record = tracked.get(key)
        if existing_ids is not None and key not in existing_ids and record and record.get('meeting_kind'):
            raise ValueError(f'股东大会不可新增到公开活动清单 {key}')
        _check_event(root, event, record)
    view = render(data)
    targets = _check_links(root, view)
    files = {item['path'] for e in data['events'] for item in e['materials']}
    if not files.issubset(targets):
        raise ValueError('Markdown 未生成全部资料链接')
    return view, len(targets)


def _read_pair(root, catalog, view):
    data = json.loads(catalog.read_bytes())
    expected, links = validate(data, root)
    if view.read_bytes() != expected:
        raise ValueError('Markdown 与已核 JSON 不一致')
    events = data['events']
    return data, dict(json_sha256=digest(catalog), markdown_sha256=digest(view), local_links=links,
                      companies=len({e['company'] for e in events}), events=len(events),
                      materials=sum(len(e['materials']) for e in events))


def read_catalog(root=ROOT):
    """Read a consistent, verified pair under the same locks as the writer."""
    root = Path(root).resolve()
    if not (root / CATALOG).is_file() or not (root / VIEW).is_file():
        raise FileNotFoundError('累计清单缺失')
    with locked(root / VIEW) as view, locked(root / CATALOG) as catalog:
        return _read_pair(root, catalog, view)


def publish(data, base_sha256, root=ROOT):
    """Compare and swap a complete reviewed snapshot, preserving the legacy view lock."""
    root = Path(root).resolve()
    with locked(root / VIEW) as view, locked(root / CATALOG) as catalog:
        base = catalog if catalog.exists() else view
        if base_sha256 != (digest(base) if base.exists() else 'new'):
            raise ValueError('清单版本已变化，请重读并合并')
        previous = json.loads(catalog.read_bytes()) if catalog.exists() else None
        current = view.read_bytes() if view.exists() else None
        old = {e['event_id']: e for e in previous['events']} if previous else {}
        bootstrap = previous is None and current is not None
        expected, _ = validate(data, root, None if bootstrap else old.keys())
        if previous is not None:
            new = {e['event_id']: e for e in data['events']}
            if not old.keys() <= new.keys() or data['updated_on'] < previous['updated_on']:
                raise ValueError('禁止遗漏历史场次或回退清单日期')
            for key, event in old.items():
                if new[key]['company'] != event['company']:
                    raise ValueError(f'活动主体改变 {key}')
                before, after = event['latest_added_date'], new[key]['latest_added_date']
                prior_versions = {m['sha256'] for m in event['materials']}
                added = any(m['sha256'] not in prior_versions for m in new[key]['materials'])
                if before and after and after > before and not added:
                    raise ValueError(f'没有新版本时不得刷新新增日 {key}')
            if current not in (render(previous), expected):
                raise ValueError('现有 Markdown 已另行变更，请先核对')
        elif bootstrap and current != expected:
            raise ValueError('首次接续必须完整复现历史 Markdown')
        # JSON is the commit point. If interrupted between replacements, repeat
        # the identical reviewed input against the unchanged JSON digest.
        if current != expected:
            write_bytes(view, expected)
        if previous != data:
            write_json(catalog, data)
        saved, result = _read_pair(root, catalog, view)
        if saved != data:
            raise ValueError('清单读回与交审值不一致')
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish', type=Path, help='已核完整候选 JSON，省略则只核验')
    parser.add_argument('--base-sha256', help='原 JSON 哈希，首次接续用原 Markdown 哈希，全新用 new')
    args = parser.parse_args()
    if bool(args.publish) != bool(args.base_sha256):
        parser.error('发布时同时指定候选和原版本')
    if args.publish:
        result = publish(json.loads(args.publish.read_bytes()), args.base_sha256)
    else:
        _, result = read_catalog()
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
