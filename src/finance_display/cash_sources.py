"""Cash source period roles. These are identities and calendar facts, not values."""
from datetime import date, timedelta
from . import configuration as config


def leaves(source):
    if 'binding_id' in source:
        return [source]
    return ([source['whole'], *source['independent']] if source['kind'] == 'remainder'
            else source['parts'])


def positions(scope):
    out = {'cfo': scope['cfo']}
    out.update({'payment:'+k:p['source'] for k,p in scope['payments'].items()})
    for prefix, entries in [('overlap:', scope['payment_relations']), ('cfo_overlap:', scope['lease_cfo'])]:
        out.update({prefix+k:v['portion']['source'] for k,v in entries.items() if 'portion' in v})
    return out


def binding(mapping, ref):
    bid = ref['binding_id']
    if bid not in mapping['bindings'] or ref['identity_sha256'] != config.binding_identity(mapping, bid):
        raise ValueError('现金事实绑定身份缺失或已变化：'+bid)
    b = mapping['bindings'][bid]; m = mapping['metrics'][b['metric']]
    if m['kind'] != 'flow' or m['unit'] != 'money' or 'instant' in b['period']:
        raise ValueError('现金事实只引用实际期间货币流量：'+bid)
    return b,m


def interval(p):
    return date.fromisoformat(p['start']), date.fromisoformat(p['end'])


def semantic(m):
    return tuple(m[k] for k in ('definition_id','scope','attribution','measurement','currency'))


def metadata(mapping, source):
    pairs = [binding(mapping, r) for r in leaves(source)]
    b,m = pairs[0]
    if 'binding_id' in source:
        return b['period'],m,b['variant']
    period = source['period']; config._check_period(period)
    if 'instant' in period: raise ValueError('现金期间来源不能为余额时点')
    if any(semantic(other)!=semantic(m) or v['variant']!=b['variant'] for v,other in pairs):
        raise ValueError('现金期间来源须同经济定义/范围/计量/币种及列报变体')
    ids=[r['binding_id'] for r in leaves(source)]
    records=[v['selected_record_id'] for v,_ in pairs if v['selected_record_id'] is not None]
    if len(ids)!=len(set(ids)) or len(records)!=len(set(records)):
        raise ValueError('现金期间来源不能重复绑定或Raw')
    start,end=interval(period)
    spans=[interval(v['period']) for v,_ in pairs]
    if source['kind']=='remainder':
        whole=spans[0]; segments=sorted([*spans[1:],(start,end)])
        if segments[0][0]!=whole[0] or segments[-1][1]!=whole[1]:
            raise ValueError('现金独立段与目标须恰覆盖累计整体')
        if any(a[1]+timedelta(days=1)!=z[0] for a,z in zip(segments,segments[1:])):
            raise ValueError('现金独立段与目标缺日或重叠')
    else:
        segments=sorted(spans)
        if any(a<start or z>end for a,z in segments) or any(a[1]>=z[0] for a,z in zip(segments,segments[1:])):
            raise ValueError('现金组成须在目标期间内且不重叠')
        complete=(segments[0][0]==start and segments[-1][1]==end and
                  all(a[1]+timedelta(days=1)==z[0] for a,z in zip(segments,segments[1:])))
        if complete != (source['coverage']=='complete'):
            raise ValueError('现金期间组成完整/部分声明须对应实际日历')
    # Prefer already selected same-object direct observations. A source's own
    # single direct part cannot be re-labelled as recovery of the same period.
    for candidate in mapping['bindings'].values():
        cm=mapping['metrics'][candidate['metric']]
        if (candidate['state']=='bound_numeric' and semantic(cm)==semantic(m)
                and candidate['variant']==b['variant']
                and config._period_identity(candidate['period'])==config._period_identity(period)):
            raise ValueError('已有合格同对象同期间直接绑定，现金来源应优先直接使用')
    return period,m,b['variant']
