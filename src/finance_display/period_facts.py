"""Approved period applicability facts, without amounts, formulas or application."""
import argparse
from copy import deepcopy
from datetime import date, timedelta
import json

from . import configuration as config

# This contract is confined to the presently supported P&L objects. It does not
# authorize tax, attribution, cash or stock propagation by a generic flow flag.
LAYERS = {'gross_profit', 'operating_profit', 'ebt'}
COMPONENTS = {'revenue', 'cogs', 'operating_expenses', 'selling_marketing_expense',
              'general_administrative_expense', 'research_development_expense',
              'interest_income', 'finance_cost', 'other_operating_gains_net',
              'investment_gains_net_and_other', 'share_of_associates_and_jv_profit'}
# Independently approved nature disclosures can supply a specific P&L effect;
# they are not thereby functional destinations or cumulative recovery targets.
DIRECT_SOURCES = COMPONENTS | {'sbc', 'investment_impairment_pnl'}


def source_targets(item):
    source = item['source']
    return ([source['whole'], *source['parts']] if source['kind'] == 'cumulative'
            else [source['target_id']])


def _target(normal, mapping, tid):
    target = normal['targets'].get(tid)
    if target is None:
        raise ValueError('期间事实引用未知自身目标：'+tid)
    bid = target['mapping']['binding_id']
    if bid not in mapping['bindings']:
        raise ValueError('期间事实目标绑定已移除：'+bid)
    binding = mapping['bindings'][bid]
    metric = mapping['metrics'][binding['metric']]
    if metric['kind'] != 'flow' or metric['unit'] != 'money' or 'instant' in binding['period']:
        raise ValueError('期间事实仅接受实际损益货币流量：'+tid)
    return target, bid, binding, metric


def _choices(normal, tid, ids, *, ready):
    if tid not in normal['targets']:
        raise ValueError('期间事项引用未知自身目标：'+tid)
    choices = {j['id']: j for j in normal['targets'][tid]['judgments']}
    if any(j not in choices for j in ids):
        raise ValueError('期间事项判断不属于所引自身目标：'+tid)
    if ready and (normal['targets'][tid]['state'] != 'ready'
                  or any(choices[j]['use'] != 'selected' for j in ids)):
        raise ValueError('就绪期间事项须引用已核自身selected判断：'+tid)
    return [choices[j] for j in ids]


def _scope(pairs):
    return {(b['variant'], m['scope'], m['attribution'], m['currency']) for _,_,b,m in pairs}


def _presentation_alignment(item, mapping, pairs, ids, aid):
    """A local cumulative qualification, bound to all current source identities."""
    alignment = item.get('presentation_alignment')
    if alignment is not None:
        if item['source']['kind'] != 'cumulative':
            raise ValueError('列报范围核定仅用于累计事项端点：'+aid)
        members = alignment['members']
        if set(members) != set(ids):
            raise ValueError('列报范围核定须完整且仅覆盖目标和全部累计端点：'+aid)
        for tid, (_, bid, _, _) in zip(ids, pairs):
            if members[tid] != {'binding_id':bid, 'identity_sha256':config.binding_identity(mapping,bid)}:
                raise ValueError('列报范围核定绑定已变化，须重新核定：'+aid+'/'+tid)
    scopes = _scope(pairs)
    if len({s[1:] for s in scopes}) != 1:
        raise ValueError('期间事实集团范围/归属/币种不同：'+aid)
    if len({s[0] for s in scopes}) != 1 and alignment is None:
        raise ValueError('期间事实原列变体不同，须明确核定累计端点列报范围：'+aid)


def _partition(destination, sources):
    dp = destination['period']
    whole, *parts = [b['period'] for b in sources]
    if (whole['kind'] not in ('half', 'ytd', 'annual')
            or any(p.get('fiscal_year') != dp['fiscal_year'] for p in [whole, *parts])):
        raise ValueError('累计整体及独立项须为同财年实际期间')
    pieces = sorted([dp, *parts], key=lambda p: p['start'])
    if (whole['start'] != pieces[0]['start'] or whole['end'] != pieces[-1]['end']
            or any(date.fromisoformat(a['end'])+timedelta(days=1) != date.fromisoformat(b['start'])
                   for a,b in zip(pieces,pieces[1:]))):
        raise ValueError('目标与独立项未无重叠无缺日地分割累计整体')


def _descendants(mapping, parent):
    graph = {c['parent']:c['children'] for c in mapping.get('statement_compositions',{}).values()}
    found, todo = set(), list(graph.get(parent, []))
    while todo:
        child = todo.pop()
        if child not in found:
            found.add(child); todo.extend(graph.get(child, []))
    return found


def validate(normal, mapping):
    """Metadata validation also used on mapping changes; no Raw/amount reads."""
    applications = normal.get('period_applications', {})
    paths, effects, edges = set(), set(), {}
    for aid, item in applications.items():
        ready = item['state'] == 'ready'
        destination = _target(normal, mapping, item['target'])
        target, bid, binding, metric = destination
        definition = metric['definition_id']
        if binding['period']['kind'] not in ('quarter', 'half'):
            raise ValueError('期间承接目标须为真实单季或半年：'+aid)
        if (item['role'] == 'layer_control' and definition not in LAYERS
                or item['role'] == 'component' and definition not in COMPONENTS
                or item['role'] == 'specific_effect' and definition not in COMPONENTS | LAYERS):
            raise ValueError('期间角色不适用于该损益定义，禁止整层利润恢复或跨税/现金：'+aid)
        if item['role'] == 'component' and any(c['parent'] == bid for c in mapping.get('statement_compositions',{}).values()):
            raise ValueError('组成期间承接仅用于明细，不能替代已声明下层组成：'+aid)
        ids = source_targets(item)
        if len(set([item['target'], *ids])) != len(ids)+1:
            raise ValueError('期间整体/独立项须唯一且不得反用目标：'+aid)
        sources = [_target(normal, mapping, tid) for tid in ids]
        pairs = [destination, *sources]
        _presentation_alignment(item, mapping, pairs, [item['target'], *ids], aid)
        if item['source']['kind'] == 'cumulative':
            if len({b['metric'] for _,_,b,_ in pairs}) != 1:
                raise ValueError('累计端点须与目标同一经济指标：'+aid)
            _partition(binding, [b for _,_,b,_ in sources])
        elif (item['role'] != 'specific_effect'
              or sources[0][3]['definition_id'] not in DIRECT_SOURCES
              or config._period_identity(binding['period']) != config._period_identity(sources[0][2]['period'])):
            raise ValueError('独立事项来源须为同真实单期的损益组成，不能移挂累计：'+aid)
        if ready:
            if (target['state'] == 'pending'
                    or target['state'] == 'coverage_gap' and target['judgments']
                    or item['role'] == 'component' and target['judgments']):
                raise ValueError('期间路径不能覆盖合法直接季度或绕过未决自身控制：'+aid)
            if not item['matters'] or any(t['state'] != 'ready' for t,_,_,_ in sources):
                raise ValueError('就绪期间事实须有事项及已核独立自身端点：'+aid)
            conventions = []
            for _, pbid, b, m in pairs:
                value = mapping.get('value_conventions',{}).get(pbid)
                if b['state'] != 'bound_numeric' or m['currency'] is None or value is None:
                    raise ValueError('就绪期间事实须有选中数值、明确币种和方向：'+aid)
                conventions.append(value['convention'])
            if item['source']['kind'] == 'cumulative' and len(set(conventions)) != 1:
                raise ValueError('累计端点和目标原始方向不一致：'+aid)
            path = (item['target'], item['role'], tuple(ids) if item['role']=='specific_effect' else ())
            if path in paths:
                raise ValueError('同一目标有竞争就绪期间路径：'+aid)
            paths.add(path)
        classified, matter_ids = set(), set()
        for matter in item['matters']:
            if matter['id'] in matter_ids:
                raise ValueError('期间事实重复事项ID：'+aid)
            matter_ids.add(matter['id'])
            carried = matter['treatment']=='already_carried'
            aggregate = matter.get('includes_mode')=='aggregate'
            if 'attribution_gap' in matter and not (matter['treatment']=='retain' or carried and matter.get('includes_coverage')=='partial'):
                raise ValueError('期间归属缺口只能保留，不能同时声明已知目标贡献：'+aid)
            if carried or aggregate:
                if (item['role']!='layer_control' or not matter.get('includes')
                        or not matter.get('effect_key') or not matter.get('includes_basis')
                        or matter.get('includes_coverage') not in ('complete','partial')
                        or matter.get('includes_disjoint') is not True):
                    raise ValueError('独立承接或合列控制须明确父层包含、覆盖、互斥和依据：'+aid)
            if aggregate and matter['treatment']!='apply_known':
                raise ValueError('不同事项合列控制须有正式已知父贡献：'+aid)
            if carried and matter.get('includes_coverage')=='partial' and not matter.get('attribution_gap'):
                raise ValueError('独立已知部分承接须保留其余期间归属缺口：'+aid)
            member_targets = [x['target_id'] for x in matter['members']]
            if len(set(member_targets)) != len(member_targets) or not set(member_targets) <= set(ids):
                raise ValueError('期间事项成员须唯一且来自实际整体/独立项：'+aid)
            key = matter.get('effect_key')
            if matter['treatment']=='apply_known' and (not key or ready and set(member_targets)!=set(ids)):
                raise ValueError('已核期间贡献须明确同事项身份及每个真实端点，缺项不是零：'+aid)
            if ready and key:
                identity = (item['target'],key)
                if identity in effects:
                    raise ValueError('同一目标事项存在重复就绪期间承接：'+aid)
                effects.add(identity)
                if any(j['use']=='selected' and j.get('effect_key')==key for j in target['judgments']):
                    raise ValueError('该事项已有直接季度自身控制，不能另建期间应用：'+aid)
            for member in matter['members']:
                _choices(normal, member['target_id'],member['judgment_ids'],ready=ready)
                used = {(member['target_id'],j) for j in member['judgment_ids']}
                if used & classified:
                    raise ValueError('同一端点判断被重复分类为期间事项：'+aid)
                classified.update(used)
            if matter.get('includes') and (item['role']=='component' or not key):
                raise ValueError('包含控制须为父层/独立事项并有明确事项身份：'+aid)
        if ready and item['role'] != 'specific_effect':
            selected = {(tid,j['id']) for tid in ids for j in normal['targets'][tid]['judgments'] if j['use']=='selected'}
            if classified != selected:
                raise ValueError('端点全部实际选用判断须逐项分类，不漏掉保留或未知剩余：'+aid)
        edges[aid] = []
    # Check included quarter controls after all local matter identities exist.
    for aid,item in applications.items():
        _,pbid,pb,pm = _target(normal,mapping,item['target'])
        descendants = _descendants(mapping,pbid)
        for matter in item['matters']:
            seen, own_members = set(), set()
            for included in matter.get('includes',[]):
                ready = item['state']=='ready'
                if 'application_id' in included:
                    child_id = included['application_id']; child = applications.get(child_id)
                    if child is None or child_id == aid:
                        raise ValueError('包含控制引用未知或自身期间事实：'+aid)
                    matches = [m for m in child['matters'] if m['id']==included['matter_id']]
                    if len(matches)!=1 or not matches[0].get('effect_key') or (matter.get('includes_mode')!='aggregate' and matches[0]['effect_key'] != matter['effect_key']):
                        raise ValueError('包含控制须引用同一已核事项：'+aid)
                    if ready and child['state']!='ready':
                        raise ValueError('待核子期间事实不能作为就绪包含控制：'+aid)
                    child_tid = child['target']; edges[aid].append(child_id)
                    identity = ('period',child_id,included['matter_id'])
                else:
                    child_tid = included['target_id']
                    choices = _choices(normal,child_tid,included['judgment_ids'],ready=ready)
                    if any(not j.get('effect_key') or (matter.get('includes_mode')!='aggregate' and j['effect_key'] != matter['effect_key']) for j in choices):
                        raise ValueError('直接季度包含控制的事项身份不符：'+aid)
                    used = {(child_tid,j) for j in included['judgment_ids']}
                    if own_members & used:
                        raise ValueError('包含控制重复引用直接季度判断：'+aid)
                    own_members.update(used)
                    identity = ('own',child_tid,tuple(sorted(included['judgment_ids'])))
                if identity in seen:
                    raise ValueError('包含控制重复引用：'+aid)
                seen.add(identity)
                _,cbid,cb,cm = _target(normal,mapping,child_tid)
                if (cbid not in descendants or _scope([(None,pbid,pb,pm),(None,cbid,cb,cm)]) != _scope([(None,pbid,pb,pm)])
                        or config._period_identity(pb['period']) != config._period_identity(cb['period'])):
                    raise ValueError('包含控制须沿同期间原表真实后代，不能跨期或反向：'+aid)
    done = set()
    def visit(aid, active):
        if aid in active: raise ValueError('期间包含控制成环')
        if aid in done: return
        for child in edges[aid]: visit(child,active | {aid})
        done.add(aid)
    for aid in edges: visit(aid,set())
    # A parent total and its declared child part must not both become qualified
    # applications while their common economic effect has no explicit control.
    # Follow matter edges, not merely application edges containing other effects.
    matter_index = {(aid,m['id']):m for aid,a in applications.items() for m in a['matters']}
    included_cache = {}
    def included_matters(node):
        if node not in included_cache:
            children = {(r['application_id'],r['matter_id']) for r in matter_index[node].get('includes',[]) if 'application_id' in r}
            included_cache[node] = children | {n for child in children for n in included_matters(child)}
        return included_cache[node]
    groups = {}
    for aid,a in applications.items():
        if a['state']!='ready':continue
        _,bid,b,m = _target(normal,mapping,a['target'])
        for matter in a['matters']:
            if matter.get('effect_key'):
                groups.setdefault(matter['effect_key'],[]).append(((aid,matter['id']),bid,b,m))
    for members in groups.values():
        for parent,pbid,pb,pm in members:
            descendants = _descendants(mapping,pbid)
            for child,cbid,cb,cm in members:
                if (cbid in descendants and config._period_identity(pb['period'])==config._period_identity(cb['period'])
                        and _scope([(None,pbid,pb,pm),(None,cbid,cb,cm)])==_scope([(None,pbid,pb,pm)])
                        and child not in included_matters(parent)):
                    raise ValueError('同事项父子期间事实缺少显式包含控制：'+parent[0]+' -> '+child[0])


def validate_formal(normal, judgments):
    for aid,item in normal.get('period_applications',{}).items():
        if item['state'] != 'ready': continue
        for matter in item['matters']:
            for member in matter['members']:
                for jid in member['judgment_ids']:
                    j = judgments[jid]
                    known = j['adjust'] and j['amount'] is not None and j.get('execution',{}).get('status')!='unavailable'
                    if matter['treatment'] == 'apply_known' and not known:
                        raise ValueError('已核期间贡献须有正式已知调整金额；retain/未知不当零：'+aid)
                    if matter['treatment'] == 'retain' and known and not matter.get('attribution_gap'):
                        raise ValueError('正式已知调整不能用保留分类跳过；本期不能归属须明确attribution_gap：'+aid)


def compile_facts(pair, application_ids):
    """Close explicitly requested metadata references; never create numeric Cells."""
    mapping, normal = pair['mapping'], pair['normalization']
    if normal is None: raise ValueError('缺Normalize适用性配置')
    config.validate_normalization(normal,mapping)
    applications = normal.get('period_applications',{})
    if (not isinstance(application_ids,list) or not application_ids
            or any(not isinstance(x,str) or x not in applications for x in application_ids)
            or len(set(application_ids))!=len(application_ids)):
        raise ValueError('须明确非空唯一且存在的期间事实ID')
    selected = {}
    def add(aid):
        if aid in selected:return
        selected[aid] = deepcopy(applications[aid])
        for m in applications[aid]['matters']:
            for ref in m.get('includes',[]):
                if 'application_id' in ref: add(ref['application_id'])
    for aid in application_ids:add(aid)
    tids = {tid for a in selected.values() for tid in [a['target'],*source_targets(a)]}
    tids |= {r['target_id'] for a in selected.values() for m in a['matters'] for r in m.get('includes',[]) if 'target_id' in r}
    targets = {tid:deepcopy(normal['targets'][tid]) for tid in sorted(tids)}
    bids = {t['mapping']['binding_id'] for t in targets.values()}
    sids = {r['source_id'] for bid in bids for r in mapping['bindings'][bid]['candidates']}
    return {'kind':'finance_display_period_facts','company':mapping['company'],
            'configuration_identities':deepcopy(pair['identities']),'requested_ids':application_ids[:],
            'applications':selected,'targets':targets,
            'bindings':{bid:deepcopy(mapping['bindings'][bid]) for bid in sorted(bids)},
            'sources':{sid:deepcopy(mapping['sources'][sid]) for sid in sorted(sids)},
            'binding_identities':{bid:config.binding_identity(mapping,bid) for bid in sorted(bids)},
            'metrics':{mapping['bindings'][bid]['metric']:deepcopy(mapping['metrics'][mapping['bindings'][bid]['metric']]) for bid in bids},
            'value_conventions':{bid:deepcopy(mapping.get('value_conventions',{}).get(bid)) for bid in sorted(bids)},
            'states':{aid:('fact_set_complete' if a['state']=='ready' else 'unresolved') for aid,a in selected.items()},
            'financial_review':'not_certified','calculation':'not_executed'}


def for_bindings(pair, binding_ids):
    """Only statement-request closure plus explicitly included period controls."""
    normal=pair['normalization'] or {'targets':{}}
    requested=[aid for aid,a in normal.get('period_applications',{}).items()
               if normal['targets'][a['target']]['mapping']['binding_id'] in binding_ids]
    return compile_facts(pair,requested) if requested else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('config-dir','data-root','company'):parser.add_argument('--'+name,required=True)
    parser.add_argument('--application-id',action='append',required=True)
    args = parser.parse_args()
    try:
        pair = config.read_pair(args.config_dir,args.company,data_root=args.data_root)
        print(json.dumps(compile_facts(pair,args.application_id),ensure_ascii=False,indent=2))
    except (ValueError,TypeError,KeyError,OSError) as exc:
        parser.exit(1,'期间事实未交付：'+str(exc)+'\n')


if __name__=='__main__':main()
