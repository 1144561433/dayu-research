"""Bind registry identities to coverage IDs without using history to select issuers."""
import hashlib
import json
import re

from src.tasks.company_scope import aliases, encoded, select


def _legacy_names(base, history):
    """Consult the last hash-bound input only for old IDs without a market match."""
    prior = max((item['last_run_id'] for item in history.values()
                 if item.get('last_run_id') and not item.get('registry_name')), default=None)
    if not prior or not re.fullmatch(r'[0-9]+T[0-9]+[+-][0-9]+', prior):
        return {}
    run = base / 'runs' / prior
    meta = json.loads((run / 'run.json').read_bytes())
    if meta.get('company_scope_version') or not meta.get('watchlist_sha256'):
        return {}
    snapshot = (run / 'originals/watchlist.json').read_bytes()
    if hashlib.sha256(snapshot).hexdigest() != meta['watchlist_sha256']:
        raise ValueError('旧新闻身份快照校验失败')
    return {c['company_id']: c['display_name'].split('（')[0]
            for c in json.loads(snapshot)['companies'] if c['company_id'] in history}


def news_input(directory, watchlist, history, sources, base):
    scope = select(directory, watchlist)
    pinned = {}
    for cid, row in history.items():
        if name := row.get('registry_name'):
            if name in pinned:
                raise ValueError(f'多个新闻 ID 绑定同一登记名：{name}')
            pinned[name] = cid
    known = set(history) | set(sources)
    legacy = None
    assigned = set()
    for company in scope['companies']:
        name = company['name']
        codes = {f"{s['market']}_{s['ticker']}".lower() for s in company['securities']}
        matches = codes & known
        if name in pinned:
            cid = pinned[name]
        else:
            if not matches and history:
                if legacy is None:
                    legacy = _legacy_names(base, history)
                labels = aliases(company)
                matches = {key for key, label in legacy.items() if label in labels}
            if len(matches) > 1:
                raise ValueError(f'登记主体匹配多个新闻 ID，请核实：{name}')
            cid = next(iter(matches), 'registry_' + hashlib.sha256(name.encode()).hexdigest()[:24])
        if (cid in assigned or history.get(cid, {}).get('registry_name', name) != name
                or not re.fullmatch('[a-z][a-z0-9_]*', cid)):
            raise ValueError(f'新闻公司 ID 与登记身份冲突：{name}')
        assigned.add(cid)
        company.update(company_id=cid, display_name=name)
    return encoded(scope)
