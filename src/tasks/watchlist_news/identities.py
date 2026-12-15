"""Bind registry identities to coverage IDs without using history to select issuers."""
import hashlib
import json
import re

from src.tasks.company_scope import encoded, match_legacy_company, select


def _legacy_names(base, history, companies):
    """Resolve each unbound ID against its own last hash-bound input."""
    by_run = {}
    for cid, item in history.items():
        prior = item.get('last_run_id')
        if prior and not item.get('registry_name') and re.fullmatch(r'[0-9]+T[0-9]+[+-][0-9]+', prior):
            by_run.setdefault(prior, set()).add(cid)
    names = {}
    for prior, ids in by_run.items():
        run = base / 'runs' / prior
        meta = json.loads((run / 'run.json').read_bytes())
        if meta.get('company_scope_version') or not meta.get('watchlist_sha256'):
            continue
        snapshot = (run / 'originals/watchlist.json').read_bytes()
        if meta.get('run_id') != prior or hashlib.sha256(snapshot).hexdigest() != meta['watchlist_sha256']:
            raise ValueError('旧新闻身份快照校验失败')
        for row in json.loads(snapshot)['companies']:
            if row['company_id'] in ids:
                names[row['company_id']] = match_legacy_company({'securities': [], **row}, companies)
    return names


def news_input(directory, watchlist, history, sources, base):
    scope = select(directory, watchlist)
    pinned = {}
    for cid, row in history.items():
        if name := row.get('registry_name'):
            if name in pinned:
                raise ValueError(f'多个新闻 ID 绑定同一登记名：{name}')
            pinned[name] = cid
    legacy = None
    assigned = set()
    for company in scope['companies']:
        name = company['name']
        codes = {f"{s['market']}_{s['ticker']}".lower() for s in company['securities']}
        if name in pinned:
            cid = pinned[name]
        else:
            if legacy is None:
                legacy = _legacy_names(base, history, {c['name']: c for c in scope['companies']})
            matches = {key for key, label in legacy.items() if label == name}
            matches.update(codes & history.keys())
            if any(key in legacy and legacy[key] != name for key in matches):
                raise ValueError(f'旧证券与登记主体冲突：{name}')
            if not matches:
                matches = codes & sources.keys()
            if len(matches) > 1:
                raise ValueError(f'登记主体匹配多个新闻 ID，请核实：{name}')
            cid = next(iter(matches), 'registry_' + hashlib.sha256(name.encode()).hexdigest()[:24])
        if (cid in assigned or history.get(cid, {}).get('registry_name', name) != name
                or not re.fullmatch('[a-z][a-z0-9_]*', cid)):
            raise ValueError(f'新闻公司 ID 与登记身份冲突：{name}')
        assigned.add(cid)
        company.update(company_id=cid, display_name=name)
    return encoded(scope)
