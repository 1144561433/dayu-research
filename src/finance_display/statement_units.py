"""Read the presentation scale from the latest published consolidated statements."""
from collections import defaultdict
import re

from .reader import shares
from .display_units import numeric_scale


def statement_role(caption, *, include_notes=False):
    title = re.sub(r'\s+', ' ', (caption or '').strip().lower())
    title=re.sub(r'\s*[（(](?:續|续|continued)[)）]$','',title).strip()
    if include_notes:title=re.sub(r'(?:附註|附注| notes)$','',title).strip()
    for role, suffixes in {
        'cash_flow': ('現金流量表','现金流量表','statements of cash flows','statement of cash flows'),
        'balance_sheet': ('財務狀況表','财务状况表','資產負債表','资产负债表','balance sheets','balance sheet','statements of financial position','statement of financial position'),
        'income': ('收益表','損益表','损益表','利润表','利潤表','statements of operations','statement of operations','statements of income','statement of income','income statements','income statement','statement of profit or loss','statements of profit or loss'),
    }.items():
        if any(title.endswith(suffix) for suffix in suffixes):
            return role
    return None


def latest_units(reader):
    filings = {}
    for sid in reader.reported:
        packet = reader.packets[sid]
        source = packet['source']
        classification=source['source_type'].casefold()
        if re.search(r'演示|簡報|简报|路演|presentation|slides|transcript|电话会',classification):
            continue
        if not re.search(r'年报|年報|年度報告|年度报告|中报|中報|中期報告|中期报告|季报|季報|季度报|季度報|业绩公告|業績公[告佈]|财报|財報|財務報告|财务报告|report|filing|form\s+(?:10-[kq]|20-f|6-k)|\b(?:10-[kq]|20-f|6-k)\b|results announcement|financial statements',classification,re.I):
            continue
        published = reader.source_day(source)
        if published is None or published.isoformat() > reader.as_of:
            continue
        rows = []
        filing_ends=[]
        currencies=set()
        for record in packet['records']:
            ctx = record['context']
            caption = ctx.get('statement') or ''
            period=ctx['period']
            end = period.get('end')
            if not end and period.get('instant'):
                end = shares.public_day(period['instant'], reader.timezone).isoformat()
            if not end or end>published.isoformat() or record['origin']!='source':continue
            if ctx.get('currency'):
                filing_ends.append(end)
                currencies.add(ctx['currency'])
            role = statement_role(caption)
            consolidated = caption + ' ' + ' '.join(d['value'] for d in ctx.get('dimensions', []) if d.get('name') in ('报表范围','報表範圍','scope'))
            if not role or not re.search('綜合|合併|综合|合并|consolidated', consolidated, re.I):
                continue
            if not ctx.get('currency') or not ctx.get('scale') or record['origin'] != 'source':
                continue
            if re.search(r'每股|per\s+share|[/／]股|%|％', str(ctx.get('unit',''))+' '+str(record['label']), re.I):
                continue
            scale = numeric_scale(ctx['scale'])
            if scale is not None:
                rows.append((end, ctx['currency'], role, str(scale)))
        if filing_ends:
            end = max(filing_ends)
            filings[sid] = ((end, published.isoformat()), [row for row in rows if row[0] == end],currencies)
    if not filings:
        return {}
    latest = max(record[0] for record in filings.values())
    units = defaultdict(lambda: defaultdict(set))
    sources = defaultdict(set)
    for sid,(rank,rows,currencies) in filings.items():
        if rank != latest: continue
        for currency in (set(r[1] for r in rows) or currencies):
            units[currency]
            sources[currency].add(sid)
        for _,currency,role,scale in rows:
            units[currency][role].add(scale)
            sources[currency].add(sid)
    results = {}
    for currency, roles in units.items():
        primary = roles.get('income',set())
        all_scales = set().union(*roles.values())
        scale = next(iter(all_scales)) if len(roles)==3 and len(all_scales)==1 else next(iter(primary)) if len(primary)==1 else None
        results[currency] = dict(scale=scale, statement_scales={k:sorted(v) for k,v in roles.items()},
                                 source_ids=sorted(sources[currency]), period_end=latest[0], published=latest[1])
    return results
