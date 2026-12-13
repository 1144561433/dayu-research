"""Reported segment/company relationships; identities and scope, never formulas."""
from . import configuration as config

ROLES = ('revenue', 'gross_profit', 'operating_profit', 'group_net_income', 'parent_net_income')


def validate_mapping(mapping):
    claimed=set()
    for sid, fact in mapping.get('segment_scopes', {}).items():
        members = []
        scopes = {}
        for group in ('segment', 'company'):
            group_scopes = set()
            for role, ref in fact[group].items():
                bid = ref['binding_id']
                if bid not in mapping['bindings'] or ref['identity_sha256'] != config.binding_identity(mapping, bid):
                    raise ValueError('分部范围成员缺失或身份变化：' + sid)
                binding = mapping['bindings'][bid]
                metric = mapping['metrics'][binding['metric']]
                if (metric['definition_id'] != role or metric['kind'] != 'flow'
                        or metric['unit'] != 'money' or not metric['currency'] or 'instant' in binding['period']):
                    raise ValueError('分部范围须按实际利润层级绑定货币流量：' + sid)
                if group=='segment' and role in fact['company']:
                    if bid in claimed:raise ValueError('同一分部成员存在竞争集团口径：'+sid)
                    claimed.add(bid)
                members.append(ref)
                group_scopes.add(metric['scope'])
            if len(group_scopes) > 1:
                raise ValueError('同一分部/公司组混入不同主体范围：' + sid)
            scopes[group] = group_scopes
        bindings=[mapping['bindings'][ref['binding_id']] for ref in members]
        if len({(b['period']['start'],b['period']['end'],b['variant']) for b in bindings})!=1:
            raise ValueError('分部与公司须为同一实际期间和列报：'+sid)
        if scopes['segment'] & scopes['company']:
            raise ValueError('分部及公司范围不可混为同一主体：' + sid)
        ids = [r['binding_id'] for r in members]
        evidence = [r['binding_id'] for r in fact['evidence_bindings']]
        if len(ids) != len(set(ids)) or len(evidence) != len(set(evidence)):
            raise ValueError('分部范围重复成员/证据：' + sid)
        if any(ref not in members for ref in fact['evidence_bindings']):
            raise ValueError('分部范围证据须引用实际成员及当前身份：' + sid)
