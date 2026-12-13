"""Explicit research treatments; never manufacture source facts or override read failures."""
from copy import deepcopy
from .model import missing


EVIDENCE_KEYS = {'note_ids', 'record_ids', 'adjustment_ids'}


def validate_retained(item, *, transfer=False, period=False):
    required = ({'id', 'reason', 'detail', 'basis'} | ({'component'} if transfer else set())
                | ({'treatment'} if period else set()))
    if (not isinstance(item, dict) or not required <= set(item)
            or set(item) - required - EVIDENCE_KEYS
            or item['reason'] not in ('unquantified', 'unallocated')
            or any(not isinstance(item[k], str) or not item[k].strip()
                   for k in required - {'reason'})):
        raise ValueError('保留事项须有身份、未量化／未分配原因、说明及处理依据')
    validate_evidence(item)


def retain_effects(reader, expression, cell):
    """Keep a verified base or known portion; never rescue a missing base or undo effects."""
    if (set(expression) != {'op', 'arg', 'items'} or not isinstance(expression['arg'], dict)
            or not isinstance(expression['items'], list) or not expression['items']):
        raise ValueError('with_retained_effects须有实际输入表达式及非空保留事项列表')
    ids = []
    for item in expression['items']:
        validate_retained(item)
        ids.append(item['id'])
    if len(ids) != len(set(ids)):
        raise ValueError('重复保留事项')
    result = deepcopy(cell)
    if result.value is not None:
        result.notes += retained_notes(reader, expression['items'], result)
    return result


def validate_evidence(item):
    if not any(item.get(k) for k in EVIDENCE_KEYS):
        raise ValueError('处理依据须引用正式Raw、Normalize或读取附注')
    for key in EVIDENCE_KEYS & set(item):
        ids = item[key]
        if (not isinstance(ids, list) or not ids
                or any(not isinstance(i, str) or not i.strip() for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('正式依据须为非空、不重复的ID列表：' + key)


def formal_notes(reader, ids, cell):
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(nid, str) or not nid.strip() for nid in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('限制须引用不重复的正式读取附注ID')
    notes = {n['id']: n for n in (reader.notes or {}).get('notes', [])}
    sources = {s['source_id'] for s in cell.sources}
    for nid in ids:
        n = notes.get(nid)
        if not n or not (set(n.get('record_ids', [])) & set(cell.inputs)
                         or set(n.get('source_ids', [])) & sources):
            raise ValueError('限制附注不在本次正式输入的适用范围：' + str(nid))
    return [deepcopy(notes[nid]) for nid in ids]


def formal_evidence(reader, item, cell):
    """Resolve treatment evidence from this published company, never from plan prose."""
    validate_evidence(item)
    out = formal_notes(reader, item['note_ids'], cell) if item.get('note_ids') else []
    sources = {s['source_id'] for s in cell.sources}
    for rid in item.get('record_ids', []):
        pair = reader.records.get(rid)
        if not pair:
            raise ValueError('处理依据不在正式输入：' + rid)
        record, source = pair
        if source['id'] not in reader.reported or not (rid in cell.inputs or source['id'] in sources):
            raise ValueError('Raw处理依据不在实际输入范围：' + rid)
        day = reader.source_day(source)
        if day is None or day.isoformat() > reader.as_of:
            raise ValueError('处理依据未能确认在截止日前公开：' + rid)
        out.append({'kind': 'calculation_evidence', 'record': deepcopy(record),
                    'source': deepcopy(source)})
        availability = reader.source_availability_note(source)
        if availability is not None:
            out.append(availability)
    for aid in item.get('adjustment_ids', []):
        adjustment = reader.adjustments.get(aid)
        if not adjustment or adjustment['target_record_id'] not in cell.inputs:
            raise ValueError('Normalize处理依据不在实际正式输入范围：' + aid)
        for source in adjustment['sources']:
            day = reader.normalize_source_day(source)
            if day is None or day.isoformat() > reader.as_of:
                raise ValueError('处理依据未能确认在截止日前公开：' + aid)
            if source['source_id'] in reader.packets:
                availability = reader.source_availability_note(reader.packets[source['source_id']]['source'])
                if availability is not None and availability not in out:
                    out.append(availability)
        out.append({'kind': 'calculation_evidence', 'record': deepcopy(adjustment)})
    return out


def retained_notes(reader, items, cell):
    out = []
    for item in items:
        out.extend(formal_evidence(reader, item, cell))
        out.append({'kind': 'retained_effect', 'limitation_id': item['id'],
                    'reason': item['reason'], 'text': item['detail'],
                    'basis': item['basis'],
                    **{k: item[k] for k in EVIDENCE_KEYS if k in item}})
    return out


def carry_forward(engine, expression, owner, period):
    required = {'op', 'metric', 'source_period', 'basis'}
    if (not required <= set(expression) or set(expression) - required - EVIDENCE_KEYS
            or not isinstance(expression['basis'], str) or not expression['basis'].strip()):
        raise ValueError('carry_forward须明确真实输入、原时点、适用性依据及正式引用')
    validate_evidence(expression)
    mid = expression['metric']
    m = engine.metrics.get(mid)
    target = engine.metrics[owner]
    if (not m or mid == owner or m['kind'] not in ('stock', 'shares') or m['unit'] == 'ratio'
            or any(m.get(k) != target.get(k) for k in ('kind', 'unit', 'currency', 'frequency'))
            or 'bindings' not in m):
        raise ValueError('时点沿用须使用独立的同口径余额输入，不能沿用流量、比率或派生假设')
    current = engine.cell(mid, period['end'])
    if current.value is not None:
        return deepcopy(current)
    binding = m['bindings'].get(period['id'], {})
    last = 4 if m['frequency'] == 'Q' else 2
    if (period['slot'] == last or current.reason != 'missing'
            or binding.get('reason') != 'missing' or binding.get('availability') != 'not_disclosed'):
        return missing(current.reason or 'missing', '仅经查本期未披露可沿用；' + current.detail)
    calendar = engine.calendars[m['frequency']]
    floor = next((p for p in calendar if p['year'] == period['year'] - 1 and p['slot'] == last), None)
    if floor is None:
        return missing('incomplete_window', '缺少上一公司财年末时点，不能任意沿用更早值')
    candidates = []
    for p in calendar:
        if floor['end'] <= p['end'] < period['end']:
            c = engine.cell(mid, p['end'])
            if c.value is not None and c.period.get('instant') == p['end']:
                candidates.append((p, c))
    if not candidates:
        return missing('missing', '上一财年末至目标时点没有合格的已披露余额')
    source, cell = candidates[-1]
    if source['id'] != expression['source_period']:
        raise ValueError('沿用来源须是上一财年末或本年更近的合格已披露值，不能用未来或更旧值')
    if any(n.get('kind') in ('carry_forward', 'original_share_basis') for n in cell.notes):
        return missing('incomparable', '不能接力沿用假设或绕过股份口径统一')
    result = deepcopy(cell)
    result.notes += formal_evidence(engine.reader, expression, cell)
    result.notes.append({'kind': 'carry_forward', 'text': '本期未披露，沿用已披露时点余额；不代表本期实际值或真实无变动',
                         'source_instant': source['end'], 'target_instant': period['end'],
                         'basis': expression['basis'],
                         **{k: expression[k] for k in EVIDENCE_KEYS if k in expression},
                         'missing_basis': binding['detail']})
    result.origin, result.formula = 'assumption', '研究沿用：' + source['end'] + ' → ' + period['end']
    result.period = {'instant': period['end']}
    result.inputs += current.inputs
    return result
