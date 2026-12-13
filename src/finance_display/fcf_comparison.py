"""DR-08/17 comparison facts refer to the cash scopes actually selected."""
from . import cash_facts, cash_sources, configuration


def member_identity(mapping, scope_id, assessment=None):
    identity = cash_facts.scope_identity(mapping, scope_id)
    if assessment is None:
        return identity
    return configuration.digest({'scope': identity, 'assessment': assessment})


def validate(config, mapping, normalized=False):
    facts = config.get('fcf_comparisons', {})
    if not facts:
        return
    scopes = mapping['cash_scopes']
    assessments = {a['cash_scope_id']: a for a in config.get('cash_assessments', {}).values()}
    identities = {}
    seen = set()
    for key, fact in facts.items():
        members = frozenset(fact['members'])
        domain = (members, 'common_payments' in fact)
        if domain in seen:
            raise ValueError('同一自由现金流期间与范围有竞争核定：' + key)
        seen.add(domain)
        periods = set()
        for sid, digest in fact['members'].items():
            assessment = assessments.get(sid) if normalized else None
            if sid not in scopes or normalized and assessment is None:
                raise ValueError('缺少自由现金流比较所指的现金范围：' + sid)
            if sid not in identities:
                identities[sid] = member_identity(mapping, sid, assessment)
            if identities[sid] != digest:
                raise ValueError('自由现金流比较所依据的现金范围已变化：' + sid)
            scope = cash_facts.effective_scope(scopes[sid], assessment) if normalized else scopes[sid]
            period, _, _ = cash_sources.metadata(mapping, scope['cfo'])
            span = (period['start'], period['end'])
            if span in periods:
                raise ValueError('同一次跨期比较不能重复同一实际期间：' + key)
            periods.add(span)
            if fact.get('common_payments'):
                objects = {(mapping['bindings'][cash_sources.leaves(p['source'])[0]['binding_id']]['metric'], p['role'])
                           for p in scope['payments'].values()}
                if any((p['metric'], p['role']) not in objects for p in fact['common_payments']):
                    raise ValueError('共同付款必须出现在每个比较期间：' + key)


def qualification(cfo, entries, facts):
    """Complete FCF and its common subtotal can have different residual policy effects."""
    unknown = {**cfo, 'state': 'pending', 'basis': cfo['basis'] + ' 还须核实两端扣除的付款及其与经营现金流的交集，才能确定自由现金流可比。'}
    full = common = cfo if cfo['state'] == 'comparable' else unknown
    if not all(entries) or not entries:
        return {**unknown, 'common_qualification': unknown}
    objects = [entry.get('objects', frozenset(entry['items'])) for entry in entries]
    if any(obj != objects[0] for obj in objects[1:]):
        full = dict(state='pending', basis='所选期间的资本付款经济对象不同，尚须核定对完整自由现金流的影响。')
    members = frozenset(entry.get('scope_id') for entry in entries)
    if len(members) == len(entries):
        for gid, fact in facts.get(members, ()):
            proof = dict(state=fact['state'], basis=fact['basis'], evidence_groups=[gid])
            if fact['state'] != 'comparable' and cfo['state'] != 'comparable':
                proof['basis'] += ' 经营现金流选列的另项限制：' + cfo['basis']
                proof['limits'] = cfo.get('limits', [])
            if 'common_payments' in fact:
                common = {**proof, 'common_payments': fact['common_payments']}
            else:
                full = proof
    return {**full, 'common_qualification': common}
