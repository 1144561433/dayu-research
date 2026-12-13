"""Read-only registered identities and the public events/news exclusion filter."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from src.research_tools.artifacts import strict_json_loads

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / 'schemas/watchlist/v0.1.0/validate.py'
REGISTRY = ROOT / 'schemas/company-registry/v0.1.0/schema.json'
_spec = importlib.util.spec_from_file_location('watchlist_contract', CONTRACT)
_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_contract)
_schema = strict_json_loads(REGISTRY.read_bytes())['properties']
_identity = Draft202012Validator(_schema['company'])


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + '\n').encode()


def _securities(identifiers):
    """Extract explicit market/code pairs only. Retain the full identity for human review."""
    result = []
    for line in identifiers:
        for market, exchange, code in (
            ('HK', r'HKEX|香港联合交易所主板', r'\d{4,5}'),
            ('SH', 'SSE', r'\d{6}'), ('SZ', 'SZSE', r'\d{6}'),
            ('US', r'NASDAQ(?: Global Select Market)?|NYSE|OTC|Cboe BZX Exchange', r'[A-Z][A-Z0-9.-]{0,9}'),
        ):
            venue = rf'(?i:{exchange})'
            patterns = [rf'(?<![a-zA-Z]){venue}[：:\s]+(?:主板\s*|上市 B 类股份港币柜台\s*)?({code})(?![a-zA-Z0-9])']
            if market == 'US':
                patterns.append(rf'(?<![a-zA-Z0-9])({code})\s*[（(/]\s*(?:美国 )?{venue}(?![a-zA-Z])')
            else:
                patterns.append(rf'(?<!\d)({code})\.{market}\b')
            for pattern in patterns:
                for match in re.finditer(pattern, line):
                    if re.search(r'历史|退市|不含|排除|非本', re.split('[；;。，]', line[:match.start()])[-1]):
                        continue
                    if '退市' in re.split('[；;。，]', line[match.end():])[0]:
                        continue
                    ticker = match[1].zfill(5) if market == 'HK' else match[1]
                    item = dict(market=market, ticker=ticker)
                    if item not in result:
                        result.append(item)
    return result


def registered_companies(directory=ROOT / 'records/companies', *, names=None):
    """Read registered identities without applying the public events/news watchlist."""
    companies = {}
    for path in sorted(directory.glob('*.json')):
        if names is not None and path.stem not in names:
            continue
        doc = strict_json_loads(path.read_bytes())
        if not isinstance(doc, dict) or doc.get('schema_version') != _schema['schema_version']['const']:
            raise ValueError(f'登记版本有误：{path.name}')
        identity = doc.get('company')
        if not _identity.is_valid(identity):
            raise ValueError(f'公司登记身份或文件名有误：{path.name}')
        if identity['name'] != path.stem or path.stem in companies:
            raise ValueError(f'公司登记名冲突：{path.name}')
        companies[path.stem] = dict(**identity, securities=_securities(identity['identifiers']))
    if names and set(names) - companies.keys():
        raise ValueError(f'未找到指定的公司登记：{sorted(set(names) - companies.keys())}')
    if not companies:
        raise ValueError('未找到公司登记，请先按 schemas/company-registry/README.md 建立 records/companies/*.json')
    return companies


def aliases(company):
    return {company['name']} | {part.strip() for line in company['identifiers']
                                for part in re.split('[、；;]', line) if part.strip()}


def match_legacy_company(row, companies):
    """Resolve a historical stock row to one registered name, refusing conflicting identities."""
    names = {name for name, company in companies.items()
             if any(s in company['securities'] for s in row['securities'])}
    if row['display_name'] in companies:
        names.add(row['display_name'])
    if not names:
        names = {name for name, company in companies.items()
                 if row['display_name'].split('（')[0] in aliases(company)}
    if len(names) > 1:
        raise ValueError(f"旧证券与登记主体冲突：{row['company_id']}")
    return next(iter(names), None)


def select(directory=ROOT / 'records/companies', watchlist=ROOT / 'config/watchlist.json', *, names=None):
    """Freeze only requested registered identities. Apply the same exclusions in either mode."""
    if names is not None and (not isinstance(names, list) or not names or
                              any(not isinstance(n, str) or not n.strip() for n in names)):
        raise ValueError('定向请求须提供登记名列表')
    companies = registered_companies(directory, names=names)
    try:
        raw = watchlist.read_bytes()
    except FileNotFoundError:
        if watchlist.is_symlink():
            raise
        raw = None
    settings = _contract.parse_watchlist(raw) if raw is not None else {'companies': []}
    disabled = set(settings.get('disabled', []))
    for row in settings['companies']:
        if not row['enabled']:
            name = match_legacy_company(row, companies)
            if not name:
                raise ValueError(f"请将旧停用项核对为登记名：{row['company_id']}")
            disabled.add(name)
    if names is not None:
        disabled.intersection_update(companies)
    identities = [dict(name=c['name'], identifiers=c['identifiers']) for c in companies.values()]
    return dict(registry_sha256=hashlib.sha256(encoded(identities)).hexdigest(),
                config_sha256=hashlib.sha256(raw).hexdigest() if raw is not None else None,
                disabled=sorted(disabled), unmatched=sorted(disabled - companies.keys()),
                companies=[dict(**c, enabled=name not in disabled) for name, c in companies.items()])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--company', action='append', help='只读取指定登记主体，可重复')
    print(encoded(select(names=parser.parse_args().company)).decode(), end='')
