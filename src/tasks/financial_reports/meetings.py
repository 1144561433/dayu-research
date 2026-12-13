"""Select shareholder meeting checks for one financial download run, without network or writes."""
import argparse
from datetime import date, datetime, timedelta
import hashlib
import re
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator

from schemas.file_transactions import locked, write_json
from src.research_tools.artifacts import strict_json_loads
from src.tasks.company_scope import ROOT, encoded, registered_companies

FOLLOWUP = ROOT / 'records/disclosure/股东大会到期下载跟进.json'
PUBLIC_EVENTS = ROOT / 'records/disclosure/公司公开活动资料跟进.json'
SCHEMA = ROOT / 'schemas/shareholder-meetings/v0.1.0/schema.json'
_validator = Draft202012Validator(strict_json_loads(SCHEMA.read_bytes()))

# Untagged historical entries are leads for human review, never automatic classifications.
_LEGACY = re.compile(
    r'股[东東](?:[週周]年|特[别別])?大?[会會]|\b(?:AGM|EGM|SGM)\b|'
    r"\b(?:annual|extraordinary|special)\s+(?:general|(?:share|stock)holders[’']?)\s+meeting\b|"
    r'\bmeeting\s+of\s+(?:the\s+)?(?:share|stock)holders\b', re.I)


def _instant(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError('核查时间、发现截止和到期门槛必须带时区')
    return stamp


def validate(state):
    _validator.validate(state)
    aliases = set()
    for row in state['companies'].values():
        _instant(row['through'])
    for key, row in state['events'].items():
        day = row['meeting_date']
        if day is not None and date.fromisoformat(day).isoformat() != day:
            raise ValueError(f'股东大会日期须为 YYYY-MM-DD：{key}')
        if row['eligible_at'] is not None:
            _instant(row['eligible_at'])
        alias = row.get('ir_event_id', key)
        if alias in aliases:
            raise ValueError(f'公开活动重复关联股东大会：{alias}')
        aliases.add(alias)


def _load(path):
    raw = path.read_bytes()
    return strict_json_loads(raw), hashlib.sha256(raw).hexdigest()


def _state(path):
    try:
        state, digest = _load(path)
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return {'schema_version': '0.1.0', 'companies': {}, 'events': {}}, None
    validate(state)
    return state, digest


def save_changes(*, expected_sha256, companies, events, path=FOLLOWUP):
    """Merge reviewed changes only. Refuse stale snapshots and rebinding of a meeting."""
    with locked(path) as target:
        state, digest = _state(target)
        if expected_sha256 != digest:
            raise ValueError('股东大会跟进已经变化，重读核实后再合并')
        for name, row in companies.items():
            old = state['companies'].get(name)
            if old and _instant(row['through']) < _instant(old['through']):
                raise ValueError(f'不能回退已核的发现截止：{name}')
        for key, row in events.items():
            old = state['events'].get(key)
            if old and any(row.get(field) != old[field] for field in ('company', 'kind', 'ir_event_id') if field in old):
                raise ValueError(f'股东大会身份冲突：{key}')
        state['companies'].update(companies)
        state['events'].update(events)
        validate(state)
        write_json(target, state)


def _handoffs(path, names, events):
    try:
        public, digest = _load(path)
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return {}, None
    if not isinstance(public, dict) or public.get('schema_version') != 1 or not isinstance(public.get('events'), dict):
        raise ValueError('公开活动跟进格式有误')
    linked = {event.get('ir_event_id', key): key for key, event in events.items()}
    leads = {}
    for key, row in public['events'].items():
        if not isinstance(row, dict):
            raise ValueError(f'公开活动条目有误：{key}')
        if not isinstance(row.get('company'), str):
            raise ValueError(f'公开活动缺少登记主体：{key}')
        if row['company'] not in names:
            continue
        titles = [t for t in (row.get('title'), row.get('official_title_as_recorded')) if isinstance(t, str)]
        match = linked.get(key)
        if match is not None or row.get('meeting_kind') or any(_LEGACY.search(t) for t in titles):
            if match and events[match]['company'] != row['company']:
                raise ValueError(f'股东大会交接主体冲突：{key}')
            leads[key] = dict(company=row['company'], titles=titles, meeting_kind=row.get('meeting_kind'),
                              linked_event=match, evidence_sha256=hashlib.sha256(encoded(row)).hexdigest())
    return leads, digest


def select(checked_at, timezone, *, lookback_days, overlap_days, upcoming_days,
           directory=ROOT / 'records/companies', names=None,
           followup=FOLLOWUP, public_events=PUBLIC_EVENTS):
    """Return discovery windows and time gates. Publication still requires source evidence."""
    now = _instant(checked_at).astimezone(ZoneInfo(timezone))
    if min(lookback_days, overlap_days, upcoming_days) < 0:
        raise ValueError('发现窗口天数不能为负')
    companies = registered_companies(directory, names=names)
    state, digest = _state(followup)
    discovery = {}
    for name in companies:
        previous = state['companies'].get(name)
        if previous:
            start = _instant(previous['through']).astimezone(now.tzinfo) - timedelta(days=overlap_days)
        else:
            start = now - timedelta(days=lookback_days)
        discovery[name] = dict(start=start.date().isoformat(), previous=previous)
    review, waiting = {}, {}
    for key, event in state['events'].items():
        if event['company'] not in companies or event['status'] in ('已结', '已取消'):
            continue
        gate = event['eligible_at']
        bucket = waiting if gate and now < _instant(gate) else review
        bucket[key] = event
    result = dict(actual_check_at=checked_at, timezone=timezone, companies=companies,
                  registry_sha256=hashlib.sha256(encoded(companies)).hexdigest(),
                  followup_sha256=digest, inventory_required=digest is None,
                  discovery=discovery, upcoming_until=(now.date() + timedelta(days=upcoming_days)).isoformat(),
                  review=review, waiting=waiting)
    try:
        result['ir_leads'], result['ir_sha256'] = _handoffs(public_events, companies, state['events'])
    except (ValueError, OSError) as exc:
        result['ir_error'] = str(exc)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--at', required=True)
    parser.add_argument('--timezone', required=True)
    parser.add_argument('--lookback-days', type=int, required=True)
    parser.add_argument('--overlap-days', type=int, required=True)
    parser.add_argument('--upcoming-days', type=int, required=True)
    parser.add_argument('--company', action='append', help='仅用于明确限定主体的请求，可重复')
    args = parser.parse_args()
    selection = select(args.at, args.timezone, names=args.company, lookback_days=args.lookback_days,
                       overlap_days=args.overlap_days, upcoming_days=args.upcoming_days)
    print(encoded(selection).decode(), end='')


if __name__ == '__main__':
    main()
