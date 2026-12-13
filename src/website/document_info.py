"""Read-only display metadata; content dates and batch identifiers stay distinct."""
from datetime import date, datetime, timedelta, timezone
from pathlib import PurePosixPath
from fnmatch import fnmatchcase
from functools import lru_cache
import json
import re

from markdown_it import MarkdownIt

from .render import visible_text


HEADER_BYTES = 16 * 1024
BEIJING = timezone(timedelta(hours=8))
DATE_PATTERN = r'(\d{4})[-年](\d{1,2})[-月](\d{1,2})日?'
QUALITATIVE = re.compile(r'^(?P<ticker>[^/]+?)-公司定性分析-(?P<date>\d{4}-\d{2}-\d{2}|\d{8})(?:[-_]v(?P<revision>\d+))?$', re.I)


def day_label(value):
    return f'{value.year}年{value.month}月{value.day}日'


def parse_date(value):
    match = re.fullmatch(r'(\d{4})-?(\d{2})-?(\d{2})', value)
    try:
        return date(*map(int, match.groups())) if match else None
    except (ValueError, OverflowError):
        return None


def labelled_date(text, label):
    match = re.search(label + r'\s*[:：]?\s*' + DATE_PATTERN, text)
    try:
        return date(*map(int, match.groups())) if match else None
    except ValueError:
        return None


def header(content):
    if isinstance(content, str):
        content = content.encode()
    text = content[:HEADER_BYTES].decode('utf-8', errors='replace')
    text = re.sub(r'<!--[\s\S]*?(?:-->|$)', '', text)
    tokens = MarkdownIt('commonmark', {'html': False}).parse(text)
    title, intro, skip_title = None, [], False
    for index, token in enumerate(tokens):
        if token.type == 'heading_open' and token.level == 0:
            if token.tag != 'h1' or title is not None:
                break
            title = visible_text(tokens[index + 1].children)
            skip_title = True
        elif token.type == 'inline':
            if skip_title:
                skip_title = False
            else:
                intro.append(visible_text(token.children))
    return title, '\n'.join(intro)


def batch_time(value):
    match = re.fullmatch(r'(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(\d{1,6})?([+-]\d{4}|Z)', value or '')
    if not match:
        return None
    y, m, d, h, minute, second, fraction, zone = match.groups()
    if zone != 'Z' and (int(zone[1:3]) > 23 or int(zone[3:]) > 59):
        return None
    fraction = '.' + fraction.lstrip('.') if fraction else ''
    zone = '+00:00' if zone == 'Z' else zone[:3] + ':' + zone[3:]
    try:
        return datetime.fromisoformat(f'{y}-{m}-{d}T{h}:{minute}:{second}{fraction}{zone}').astimezone(BEIJING)
    except (ValueError, OverflowError):
        return None


def timestamp(text, label):
    iso = re.search(label + r'\s*[:：]?\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:[+-]\d{2}:\d{2}|Z))', text)
    if iso:
        try:
            offset = re.search(r'[+-](\d{2}):(\d{2})$', iso[1])
            if offset and (int(offset[1]) > 23 or int(offset[2]) > 59):
                return None, False
            return datetime.fromisoformat(iso[1].replace('Z', '+00:00')).astimezone(BEIJING), ':' in iso[1][16:19]
        except (ValueError, OverflowError):
            return None, False
    chinese = re.search(label + r'\s*[:：]?\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s+(\d{2}):(\d{2})(?::(\d{2}))?\s*[（(]UTC([+-]\d{2}):(\d{2})[）)]', text)
    if chinese:
        y, m, d, h, minute, second, offset, offset_minute = chinese.groups()
        try:
            if int(offset_minute) > 59:
                return None, False
            delta = timedelta(hours=abs(int(offset)), minutes=int(offset_minute))
            zone = timezone(-delta if offset.startswith('-') else delta)
            return datetime(int(y), int(m), int(d), int(h), int(minute), int(second or 0), tzinfo=zone).astimezone(BEIJING), second is not None
        except (ValueError, OverflowError):
            pass
    return None, False


def matches_glob(path, pattern):
    parts, patterns = PurePosixPath(path).parts, PurePosixPath(pattern).parts
    @lru_cache(None)
    def match(i, j):
        if j == len(patterns):
            return i == len(parts)
        if patterns[j] == '**':
            return match(i, j + 1) or (i < len(parts) and match(i + 1, j))
        return i < len(parts) and fnmatchcase(parts[i], patterns[j]) and match(i + 1, j + 1)
    return match(0, 0)


def describe(path, content, kind=None, batch=None):
    source_title, intro = header(content)
    file = PurePosixPath(path)
    result = {'kind': 'document', 'title': file.stem, 'source_title': source_title, 'subtitle': '', 'group_date': None,
              'group_label': '日期未标明', 'version_group': None, 'revision': 1, 'sort_key': '',
              'details': [{'label': '原文件名', 'value': file.name}, {'label': '文件路径', 'value': path}]}
    if source_title:
        result['details'].append({'label': '原文标题', 'value': source_title})
    if kind == 'news':
        cutoff, seconds = timestamp(intro, r'(?:信息截止|信息截至|截至)')
        identifier_time = batch_time(batch)
        when = cutoff or identifier_time
        result['kind'] = 'news'
        summary = '信息截至时间未能识别'
        if when:
            period = '早间' if 4 <= when.hour < 12 else '午后' if 12 <= when.hour < 18 else '晚间' if when.hour >= 18 else '夜间'
            result.update(title=f'{when.month}月{when.day}日 · {period}新闻', group_date=when.date().isoformat(),
                          group_label=day_label(when),
                          sort_key=when.isoformat(timespec='microseconds'))
            if cutoff is None:
                summary += ' · 按批次日期归档'
            result['details'].append({'label': '日期分组依据', 'value': '正文信息截至' if cutoff else '批次标识日期；信息截至时间未能识别'})
        if cutoff:
            summary = '信息截至 ' + cutoff.strftime('%H:%M')
            result['details'].append({'label': '信息截至', 'value': day_label(cutoff) + ' ' + cutoff.strftime('%H:%M:%S' if seconds else '%H:%M') + '（北京时间）'})
        count = re.search(r'本期收录\s*(\d+)\s*家公司', intro) or re.search(r'(\d+)\s*家有采纳新闻', intro)
        if count:
            summary += f' · 收录 {count[1]} 家公司'
        result['subtitle'] = summary
        generated, generated_seconds = timestamp(intro, r'(?:生成时间|生成于)')
        result['details'].append({'label': '生成时间', 'value': day_label(generated) + ' ' + generated.strftime('%H:%M:%S' if generated_seconds else '%H:%M') + '（北京时间）' if generated else '未能从导语识别'})
        if batch:
            result['details'].append({'label': '原始批次', 'value': batch})
        if identifier_time:
            result['details'].append({'label': '批次标识时间', 'value': day_label(identifier_time) + ' ' + identifier_time.strftime('%H:%M:%S') + '（北京时间；不代表生成时间）'})
        return result
    if kind == 'transcript':
        timeline = re.fullmatch(r'(.+-电话会说法脉络)(?:-v([2-9]|[1-9]\d+))?', file.stem)
        if timeline:
            result.update(sort_key=timeline[1], revision=int(timeline[2] or 1))
    match = QUALITATIVE.fullmatch(file.stem) if kind == 'reports' else None
    if match:
        ticker = match['ticker']
        company, suffix_count = re.subn(r'\s*(?:[｜|·]\s*)?(?:公司定性(?:分析|研究报告)|定性研究报告)\s*$', '', source_title or '')
        company = company.strip()
        company = re.sub(r'\s*[（(]' + re.escape(ticker) + r'[）)]\s*$', '', company, flags=re.I).strip()
        known_company = bool(company and suffix_count)
        filename_date = parse_date(match['date'])
        explicit_date = labelled_date(intro, r'(?:研究)?基准日')
        baseline = explicit_date or filename_date
        cutoff_date = labelled_date(intro, r'信息(?:截止|截至)')
        market, security = '', '代码 ' + ticker
        for code, label in [('SZ', '深市'), ('SH', '沪市'), ('HK', '港股'), ('US', '美股'), ('TW', '台股')]:
            if re.search(r'(?<![A-Za-z0-9])' + re.escape(ticker) + r'\.' + code + r'(?![A-Za-z0-9])', intro, re.I):
                market, security = code, label + ' ' + ticker
                break
        if not market and re.search(r'(?:NASDAQ|NYSE)\s*[:：]\s*' + re.escape(ticker) + r'(?![A-Za-z0-9])', intro, re.I):
            market, security = 'US', '美股 ' + ticker
        revision = int(match['revision'] or 1)
        result.update(kind='qualitative', title=(company if known_company else ticker) + ' · 公司定性分析', revision=revision)
        result['subtitle'] = ('基准日 ' + day_label(baseline) if baseline else '基准日未标明') + ' · ' + security + (f' · v{revision}' if match['revision'] else '')
        if baseline:
            result['sort_key'] = baseline.isoformat()
            result['details'].append({'label': '研究基准日', 'value': day_label(baseline) + ('（正文）' if explicit_date else '（协议文件命名约定）')})
        if filename_date:
            result['details'].append({'label': '文件标注日期', 'value': day_label(filename_date)})
        if cutoff_date:
            result['details'].append({'label': '信息截至', 'value': day_label(cutoff_date)})
        if known_company and baseline:
            normalized = str(int(ticker)) if market == 'HK' and ticker.isdigit() else ticker.casefold()
            result['version_group'] = json.dumps([market, normalized, company.casefold()], ensure_ascii=False)
    return result
