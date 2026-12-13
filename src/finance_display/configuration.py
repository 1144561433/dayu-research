"""Step 1/2 contracts and cooperative configuration storage; no financial calculations."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
import argparse
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from schemas.file_transactions import locked, write_bytes

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / 'schemas/finance-display-config/v1.0.0'
KINDS = {'mapping': 'finance_display_mapping', 'normalization': 'finance_display_normalization'}
COLLECTIONS = {'mapping': ('sources', 'metrics', 'disclosure_lifecycle', 'bindings', 'value_conventions', 'statement_compositions', 'cash_scopes', 'period_comparability', 'segment_scopes', 'capital_components', 'reported_breakdowns', 'fcf_comparisons'),
               'normalization': ('targets', 'relationships', 'period_applications', 'cash_assessments', 'comparison_effects', 'fcf_comparisons')}


def loads(content):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('重复JSON键：' + key)
            result[key] = value
        return result
    def invalid(value):
        raise ValueError('非法JSON数字：' + value)
    def finite(value):
        number=float(value)
        if not math.isfinite(number):
            invalid(value)
        return number
    return json.loads(content, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode()


def digest(value):
    return sha256(encoded(value)).hexdigest()


def public_definitions():
    return loads((CONTRACT / 'public-definitions.json').read_bytes())


def validate_structure(value, kind):
    if kind not in KINDS:
        raise ValueError('未知配置类别')
    common = loads((CONTRACT / 'common.schema.json').read_bytes())
    schema = loads((CONTRACT / (kind+'.schema.json')).read_bytes())
    registry = Registry().with_resource(common['$id'], Resource.from_contents(common))
    validator = Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(value), key=lambda error: str(error.path))
    if errors:
        raise ValueError('配置结构不符：'+errors[0].json_path+': '+errors[0].message)
    from .reader import publication
    publication.company_name(value['company'])


def _period_identity(period):
    return {k: period[k] for k in ('start', 'end', 'instant') if period.get(k) is not None}


def _check_period(period):
    if 'instant' in period:
        value = period['instant']
        if len(value) == 10:
            date.fromisoformat(value)
        elif datetime.fromisoformat(value.upper().replace('Z','+00:00')).utcoffset() is None:
            raise ValueError('时点timestamp须带时区')
        return
    start, end = date.fromisoformat(period['start']), date.fromisoformat(period['end'])
    days = (end-start).days+1
    if days <= 0:
        raise ValueError('实际期间倒置')
    if 'slot' in period and (period['kind'] not in ('quarter', 'half')
                           or period['slot'] > (4 if period['kind'] == 'quarter' else 2)):
        raise ValueError('期序仅对应真实季度或半年')


def binding_identity(mapping, binding_id):
    """Identity of the binding, definition, selected/candidate records and source headers."""
    binding = mapping['bindings'][binding_id]
    return digest({'binding': binding, 'metric': mapping['metrics'][binding['metric']],
                   'sources': {r['source_id']: mapping['sources'][r['source_id']]['identity_sha256']
                               for r in binding['candidates']}})


def validate_mapping(mapping):
    validate_structure(mapping, 'mapping')
    definitions = public_definitions()
    objects = set()
    for mid, metric in mapping['metrics'].items():
        definition = metric['definition_id']
        if definition in definitions:
            if any(metric[k] != definitions[definition][k] for k in ('kind', 'unit')):
                raise ValueError('公共定义性质/量纲不能被覆盖：'+mid)
        elif not definition.startswith('company.'):
            raise ValueError('须引用公共定义或明确company.扩展定义：'+definition)
        if metric['currency'] is not None and (len(metric['currency']) != 3 or not metric['currency'].isupper()):
            raise ValueError('币种须为三位大写代码或未知null')
        if metric['unit'] not in ('money', 'per_share') and metric['currency'] is not None:
            raise ValueError('非货币量纲不带币种')
        key = (definition, metric['scope'], metric['attribution'], metric['measurement'])
        if key in objects:
            raise ValueError('同一统一定义/范围/归属/计量重复建指标：'+mid)
        objects.add(key)
    for mid, event in mapping.get('disclosure_lifecycle', {}).items():
        if mid not in mapping['metrics'] or set(event['source_ids']) - mapping['sources'].keys():
            raise ValueError('停止披露须对应已核指标和来源：'+mid)
        if event['last_disclosed'] >= event['stopped_from'] or (
                'resumed_on' in event and event['resumed_on'] <= event['stopped_from']):
            raise ValueError('停止披露与最后披露、恢复日期顺序不符：'+mid)
    slots = set()
    for bid, binding in mapping['bindings'].items():
        if binding['metric'] not in mapping['metrics']:
            raise ValueError('未知统一指标：'+bid)
        _check_period(binding['period'])
        key = (binding['metric'], digest(_period_identity(binding['period'])), binding['variant'])
        if key in slots:
            raise ValueError('同定义/实际期间/来源变体重复绑定：'+bid)
        slots.add(key)
        candidates = {r['record_id']: r for r in binding['candidates']}
        if len(candidates) != len(binding['candidates']):
            raise ValueError('同一绑定重复候选记录：'+bid)
        if any(r['source_id'] not in mapping['sources'] for r in candidates.values()):
            raise ValueError('候选来源引用未闭合：'+bid)
        selected = binding['selected_record_id']
        bound = binding['state'] in ('bound_numeric', 'bound_text')
        if bound != (selected is not None) or selected is not None and selected not in candidates:
            raise ValueError('绑定状态与实际选择不符：'+bid)
        if selected and candidates[selected]['metadata']['column_role'] == 'context' and binding['state'] == 'bound_numeric':
            raise ValueError('上下文列不得作为已绑定数值：'+bid)
        metric = mapping['metrics'][binding['metric']]
        if bound and ((metric['kind'] == 'stock') != ('instant' in binding['period'])) and metric['kind'] in ('stock','flow','weighted_average'):
            raise ValueError('余额/流量/加权平均与实际日期对象不符：'+bid)
        if (selected and metric['definition_id'] in definitions
                and candidates[selected]['metadata']['measure_role'] != 'reported_measure'):
            raise ValueError('公共Reported对象不得混入调整影响或公司调整后结果：'+bid)
        for relation in binding.get('relations', []):
            if (len(set(relation['binding_ids'])) != len(relation['binding_ids'])
                    or any(x not in mapping['bindings'] or x == bid for x in relation['binding_ids'])):
                raise ValueError('映射事实关系引用无效：'+bid)
    from .composition_facts import validate_mapping_facts
    validate_mapping_facts(mapping)
    from .cash_facts import validate_mapping as validate_cash_mapping
    validate_cash_mapping(mapping)
    from .reported_period_facts import validate_mapping as validate_period_mapping
    from .reported_breakdowns import metadata as breakdown_metadata
    for fact in mapping.get('reported_breakdowns',{}).values():breakdown_metadata(mapping,fact)
    validate_period_mapping(mapping)
    from .segment_facts import validate_mapping as validate_segment_mapping
    validate_segment_mapping(mapping)
    from .capital_structure import validate as validate_capital
    validate_capital(mapping)
    return mapping


def validate_normalization(normalization, mapping):
    validate_structure(normalization, 'normalization')
    validate_mapping(mapping)
    try:
        ZoneInfo(normalization['timezone'])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('Normalize适用性须指定有效时区') from exc
    if normalization['company'] != mapping['company']:
        raise ValueError('两配置公司不一致')
    seen = set()
    for tid, target in normalization['targets'].items():
        link = target['mapping']; bid = link['binding_id']
        if bid not in mapping['bindings'] or link['identity_sha256'] != binding_identity(mapping, bid):
            raise ValueError('Normalize引用的映射缺失或已变化，须重新核定：'+tid)
        if bid in seen:
            raise ValueError('同一映射目标存在竞争适用性配置：'+tid)
        seen.add(bid)
        ids = [item['id'] for item in target['judgments']]
        if len(ids) != len(set(ids)):
            raise ValueError('同一目标重复判断：'+tid)
        if target['state'] == 'ready':
            if (target['coverage'] not in ('all_target_judgments', 'no_target_judgments')
                    or mapping['bindings'][bid]['state'] not in ('bound_numeric', 'bound_text')
                    or any(item['use'] == 'pending' for item in target['judgments'])):
                raise ValueError('就绪适用关系仍有未核目标或判断：'+tid)
        if target['coverage'] == 'no_target_judgments':
            if target['judgments']:
                raise ValueError('无自身判断状态不能包含判断：'+tid)
            if target['state'] == 'coverage_gap':
                raise ValueError('没有判断不是覆盖缺口；沿用Reported，实际未决另列：'+tid)
        if target['coverage'] == 'not_published' and normalization['formal_normalize'] is not None:
            raise ValueError('已提供正式Normalize包不能声明未发布覆盖：'+tid)
        effects = [item['effect_key'] for item in target['judgments']
                   if item['use'] == 'selected' and 'effect_key' in item]
        if len(effects) != len(set(effects)):
            raise ValueError('同一目标重复选用经济影响：'+tid)
    for rid, relation in normalization['relationships'].items():
        if (len(set(relation['targets'])) != len(relation['targets'])
                or any(t not in normalization['targets'] for t in relation['targets'])):
            raise ValueError('Normalize关系引用无效：'+rid)
        if relation['state'] == 'ready' and any(normalization['targets'][t]['state'] != 'ready' for t in relation['targets']):
            raise ValueError('未核目标不能形成就绪承接关系：'+rid)
    selected = {j['id'] for t in normalization['targets'].values()
                for j in t['judgments'] if j['use'] == 'selected'}
    for gid, fact in normalization.get('comparison_effects', {}).items():
        group = mapping.get('period_comparability', {}).get(gid)
        if (not group
                or digest(group) != fact['period_fact_sha256']
                or not set(fact['judgments']) <= selected):
            raise ValueError('比较期间或批准判断的适用依据已变化：' + gid)
        if group.get('usage') not in ('issuer_yoy','ltm','ltm_yoy'):
            from .windows import complete_ltm_periods
            periods = [mapping['bindings'][r['binding_id']]['period'] for r in group['members']]
            if not complete_ltm_periods(periods):
                raise ValueError('研究窗口资格须对应四个连续实际季度或两个连续实际半年：'+gid)
        if 'judgments_by_end' in fact:
            from .reported_breakdowns import comparison_leg as metadata
            periods = ([metadata(mapping,s)[0] for s in group['quarter_sources']] if 'quarter_sources' in group
                       else [mapping['bindings'][r['binding_id']]['period'] for r in group['members']])
            legs=fact['judgments_by_end']
            ends=sorted(p['end'] for p in periods)
            if group.get('usage')=='ltm_yoy':
                from .reported_period_facts import window_sides
                ends=[side[-1]['end'] for side in window_sides(sorted(periods,key=lambda p:p['start']),'ltm_yoy')]
            if set(legs)!=set(ends) or set().union(*map(set,legs.values()))!=set(fact['judgments']):
                raise ValueError('各期间实际判断与比较对象不一致：'+gid)
    from .composition_facts import validate_applications
    validate_applications(normalization, mapping)
    from .period_facts import validate as validate_period_facts
    validate_period_facts(normalization, mapping)
    from .cash_facts import validate_assessments
    validate_assessments(normalization, mapping)
    return normalization


class PublishedReferences:
    """Verify metadata references against a single current publication, without computing values."""
    def __init__(self, data_root, company):
        from .reader import publication
        self.root, self.company = Path(data_root).resolve(), company
        self.publication = publication.verify(self.root, company)
        self._packets = {}

    @classmethod
    def from_reader(cls, reader):
        """Reuse Raw packets already byte-checked by this PublishedCompany instance."""
        instance = cls(reader.root, reader.company)
        if (instance.publication['transaction_id'] != reader.publication['transaction_id']
                or instance.publication['files'] != reader.publication['files']):
            raise ValueError('读取实例与配置核验发布不一致')
        instance._packets = {
            str(reader.paths[sid].relative_to(reader.root)): packet
            for sid, packet in reader.packets.items()}
        return instance

    def packet(self, path, expected_hash):
        relative = Path(path)
        if relative.is_absolute() or '..' in relative.parts or path not in self.publication['files']:
            raise ValueError('来源路径不属于当前正式发布集合：'+path)
        if self.publication['files'][path] != expected_hash:
            raise ValueError('来源指纹与当前发布不符：'+path)
        if path not in self._packets:
            raw = (self.root / relative).read_bytes()
            if sha256(raw).hexdigest() != expected_hash:
                raise ValueError('实际来源字节已变化：'+path)
            self._packets[path] = loads(raw)
        return self._packets[path]

    def mapping(self, mapping):
        validate_mapping(mapping)
        if mapping['company'] != self.company or mapping['publication']['transaction_id'] != self.publication['transaction_id']:
            raise ValueError('映射公司或正式发布身份已变化')
        sources = {}
        for sid, source in mapping['sources'].items():
            if not source['path'].startswith(self.company+'/'):
                raise ValueError('Reported来源不在本公司Raw目录')
            packet = self.packet(source['path'], source['sha256'])
            if packet['source']['id'] != sid or sid not in self.publication['raw_admission']['reported_sources']:
                raise ValueError('来源不是本公司已发布Reported来源：'+sid)
            if digest({'subject':packet['subject'],'source':packet['source']}) != source['identity_sha256']:
                raise ValueError('来源主体/原件身份指纹不符：'+sid)
            sources[sid] = {r['id']: r for r in packet['records']}
        for bid, binding in mapping['bindings'].items():
            for candidate in binding['candidates']:
                record = sources[candidate['source_id']].get(candidate['record_id'])
                if record is None or record['origin'] != 'source':
                    raise ValueError('候选不是正式原始记录：'+bid)
                if digest(record) != candidate['record_sha256']:
                    raise ValueError('候选实际记录内容指纹不符：'+bid)
                metadata, context = candidate['metadata'], record['context']
                if metadata['label'] != record['label'] or any(metadata[k] != context.get(k) for k in ('unit','scale','currency')):
                    raise ValueError('原名/原单位元数据与正式记录不符：'+bid)
                if candidate['record_id'] != binding['selected_record_id']:
                    continue
                if _period_identity(binding['period']) != _period_identity(context['period']):
                    raise ValueError('所选记录实际期间不同，不能将累计映射成单季：'+bid)
                if mapping.get('value_conventions',{}).get(bid,{}).get('convention')=='outflow_magnitude':
                    from decimal import Decimal
                    if record['value']['kind']!='decimal' or Decimal(record['value']['decimal'])<0:
                        raise ValueError('流出幅度须为原文明确的非负金额：'+bid)
                numeric = record['value']['kind'] == 'decimal'
                if numeric != (binding['state'] == 'bound_numeric'):
                    raise ValueError('绑定数值/原文状态与正式记录不符：'+bid)
                metric = mapping['metrics'][binding['metric']]
                if (metric['currency'] is not None and context.get('currency') != metric['currency']):
                    raise ValueError('所选记录币种与定义不同：'+bid)
        for gid, fact in mapping.get('period_comparability', {}).items():
            growth = fact.get('reported_growth_binding')
            if not growth:continue
            binding = mapping['bindings'][growth['binding_id']]
            selected = next(c for c in binding['candidates'] if c['record_id']==binding['selected_record_id'])
            r = sources[selected['source_id']][selected['record_id']]
            dimensions = [str(x['value']).casefold() for x in r['context'].get('dimensions', [])]
            dimensions.extend(str(label).casefold() for label in r['context'].get('column_headers', []))
            if not any(any(word in d for word in ('同比','按年','year-on-year','year-over-year','yoy')) for d in dimensions):
                raise ValueError('所选公司增长率缺少正式同比列身份：'+gid)
        self._notes(mapping['bindings'].values())
        return mapping

    def _notes(self, entries):
        ids={nid for item in entries for nid in item.get('note_ids',[])}
        if not ids:
            return
        path='reading_notes/'+self.company+'.json'
        if path not in self.publication['files']:
            raise ValueError('引用的正式读取附注包不存在')
        notes=self.packet(path,self.publication['files'][path])
        if not ids <= {n['id'] for n in notes['notes']}:
            raise ValueError('引用未知正式读取附注')

    def normalization(self, normalization, mapping):
        validate_normalization(normalization, mapping)
        if normalization['publication']['transaction_id'] != self.publication['transaction_id']:
            raise ValueError('Normalize配置正式发布身份已变化')
        path = 'normalize/'+self.company+'.json'
        reference = normalization['formal_normalize']
        self._notes(normalization['targets'].values())
        if reference is None:
            if path in self.publication['files']:
                raise ValueError('正式Normalize包已发布，不能声明不存在')
            if any(t['judgments'] or t['state']=='ready' and t['coverage']!='no_target_judgments' for t in normalization['targets'].values()):
                raise ValueError('无正式Normalize包只能沿用Reported，不能声明已批准调整')
            return normalization
        if reference['path'] != path:
            raise ValueError('Normalize来源须为本公司正式判断包')
        packet = self.packet(path, reference['sha256'])
        judgments = {j['id']: j for j in packet['records']}
        by_target = {}
        for judgment in judgments.values():
            by_target.setdefault(judgment['target_record_id'], set()).add(judgment['id'])
        for tid, target in normalization['targets'].items():
            binding = mapping['bindings'][target['mapping']['binding_id']]
            rid = binding['selected_record_id']
            for choice in target['judgments']:
                judgment = judgments.get(choice['id'])
                if judgment is None or judgment['target_record_id'] != choice['target_record_id']:
                    raise ValueError('判断不属于所选实际Raw目标；不能移挂：'+tid)
                if digest(judgment) != choice['judgment_sha256']:
                    raise ValueError('正式判断内容已变化，须重新核定：'+tid)
                if choice['target_record_id'] not in {r['record_id'] for r in binding['candidates']}:
                    raise ValueError('判断的自身目标不在映射候选中：'+tid)
                if choice['target_record_id'] != rid and (target['state']=='ready' or choice['use']!='pending'):
                    raise ValueError('未选定的实际目标只能登记待核判断：'+tid)
                if target['state']=='ready':
                    from .reader import shares
                    expected = _period_identity(binding['period'])
                    if 'instant' in expected:
                        expected['instant'] = shares.public_day(expected['instant'],normalization['timezone']).isoformat()
                    if _period_identity(judgment['period']) != expected:
                        raise ValueError('判断与目标实际期间不同：'+tid)
                if choice['use']=='selected' and judgment['adjust'] and 'effect_key' not in choice:
                    raise ValueError('选用调整须核定经济影响身份：'+tid)
            if target['state']=='ready' and {j['id'] for j in target['judgments']} != by_target.get(rid,set()):
                raise ValueError('就绪目标必须逐项说明自身全部正式判断：'+tid)
            if target['coverage']=='no_target_judgments' and by_target.get(rid):
                raise ValueError('存在自身正式判断，不能称无判断：'+tid)
            if target['state']=='ready' and not by_target.get(rid) and target['coverage']!='no_target_judgments':
                raise ValueError('无自身判断须明确核定为no_target_judgments：'+tid)
        from .composition_facts import validate_retained_judgments
        validate_retained_judgments(normalization, judgments)
        from .period_facts import validate_formal
        validate_formal(normalization, judgments)
        return normalization

    def assert_current(self):
        from .reader import publication
        now = publication.verify(self.root, self.company)
        if now['transaction_id'] != self.publication['transaction_id'] or now['files'] != self.publication['files']:
            raise ValueError('校验期间正式发布已变化')


def _paths(config_dir, company, data_root=None):
    validate_structure({'schema_version':'1.0.0','kind':KINDS['mapping'],'company':company,
                        'publication':{'transaction_id':'path-check'},'sources':{},'metrics':{},'bindings':{}}, 'mapping')
    directory = Path(config_dir)
    if data_root is not None and directory.resolve() != (Path(data_root).resolve().parent/'config/finance_display').resolve():
        raise ValueError('仅保存到data同项目的config/finance_display')
    if directory.is_symlink() or directory.parent.is_symlink():
        raise ValueError('配置目录不得为符号链接')
    paths = {kind: directory / (company+'.'+kind+'.json') for kind in KINDS}
    lock_target = directory / (company+'.configs')
    if any(p.is_symlink() for p in (*paths.values(), lock_target, directory/('.'+company+'.configs.lock'))):
        raise ValueError('配置或共享锁不得为符号链接')
    return paths, lock_target


@contextmanager
def configuration_lock(config_dir, company, data_root=None):
    paths, target = _paths(config_dir, company, data_root)
    with locked(target):
        paths, _ = _paths(config_dir, company, data_root)
        yield paths


def reported_only(selection):
    return bool(selection and selection['targets']) and all(
        t['version']=='reported' for t in selection['targets'])


def file_identity(path):
    try:
        return sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _read(path):
    raw = path.read_bytes() if path.exists() else None
    return (loads(raw), sha256(raw).hexdigest()) if raw is not None else (None, None)


def read_locked_pair(paths):
    mapping, mh = _read(paths['mapping'])
    normal, nh = _read(paths['normalization'])
    if normal is None and nh is not None:raise ValueError('归一化配置不能是 null')
    return {'mapping':mapping, 'normalization':normal, 'identities':{'mapping':mh,'normalization':nh}}


def read_pair(config_dir, company, *, data_root=None):
    with configuration_lock(config_dir, company, data_root) as paths:
        pair=read_locked_pair(paths)
        mapping, normal=pair['mapping'],pair['normalization']
        if mapping is None:
            raise ValueError('缺映射配置')
        validate_mapping(mapping)
        if normal is not None:
            validate_normalization(normal, mapping)
        if data_root is not None:
            formal = PublishedReferences(data_root, company)
            formal.mapping(mapping)
            if normal is not None:
                formal.normalization(normal, mapping)
            formal.assert_current()
        return pair


def merge_delta(existing, delta, kind, removals=None):
    result = deepcopy(existing or delta)
    if existing:
        for key, value in delta.items():
            if key in COLLECTIONS[kind]:
                result.setdefault(key, {}).update(deepcopy(value))
            else:
                result[key] = deepcopy(value)
    for collection, keys in (removals or {}).items():
        if collection not in COLLECTIONS[kind] or not isinstance(keys,list) or len(keys)!=len(set(keys)):
            raise ValueError('删除须明确合法集合和唯一条目ID')
        for key in keys:
            if key not in result.get(collection,{}) or key in delta.get(collection,{}):
                raise ValueError('删除未知条目或同时删除/更新：'+key)
            del result[collection][key]
    return result


def save_delta(config_dir, delta, expected_sha256, *, data_root, removals=None):
    from .reader import publication
    kind = next((k for k,v in KINDS.items() if delta.get('kind')==v), None)
    if kind is None:
        raise ValueError('缺明确配置类别')
    validate_structure(delta, kind)
    company = delta['company']
    with configuration_lock(config_dir, company, data_root) as paths:
        existing, observed = _read(paths[kind])
        if observed != expected_sha256:
            raise ValueError('配置已变化，禁止过期覆盖；重读后核定差额')
        if existing:
            validate_structure(existing,kind)
            if existing['company'] != company:
                raise ValueError('现有配置公司不同')
        result = merge_delta(existing, delta, kind, removals)
        formal = PublishedReferences(data_root, company)
        if kind == 'mapping':
            formal.mapping(result)
            previous_normal, _ = _read(paths['normalization'])
            stale = []
            stale_cash = []
            if previous_normal:
                validate_structure(previous_normal,'normalization')
                from .composition_facts import validate_containment
                validate_containment(previous_normal,result)
                from .period_facts import validate as validate_period_facts
                validate_period_facts(previous_normal,result)
                from .cash_facts import validate_assessments
                stale_cash = validate_assessments(previous_normal,result,allow_stale=True)
                for tid,t in previous_normal['targets'].items():
                    bid=t['mapping']['binding_id']
                    if bid not in result['bindings'] or binding_identity(result,bid)!=t['mapping']['identity_sha256']:
                        stale.append(tid)
        else:
            mapping, _ = _read(paths['mapping'])
            if mapping is None:
                raise ValueError('先保存映射配置')
            formal.mapping(mapping); formal.normalization(result,mapping)
            stale=[]
            stale_cash=[]
        raw=encoded(result)
        with locked(publication.publication_path(data_root, company)):
            formal.assert_current()
            write_bytes(paths[kind],raw)
            if paths[kind].read_bytes()!=raw:
                raise ValueError('配置保存读回不一致')
        return {'kind':kind,'path':str(paths[kind]),'sha256':sha256(raw).hexdigest(),
                'stale_normalization_targets':stale,'stale_cash_assessments':stale_cash,
                'status':'saved_not_financially_certified'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('definitions')
    check=sub.add_parser('validate')
    check.add_argument('--mapping',type=Path,required=True)
    check.add_argument('--normalization',type=Path)
    check.add_argument('--data-root',type=Path)
    pair=sub.add_parser('read-pair')
    pair.add_argument('--config-dir',type=Path,required=True)
    pair.add_argument('--company',required=True)
    pair.add_argument('--data-root',type=Path)
    save=sub.add_parser('save')
    save.add_argument('--config-dir',type=Path,required=True)
    save.add_argument('--delta',type=Path,required=True)
    save.add_argument('--expected-sha256',required=True,help='absent或最近读回的目标文件SHA256')
    save.add_argument('--data-root',type=Path,required=True)
    save.add_argument('--remove',type=Path,help='明确删除集合及ID的JSON对象')
    args=parser.parse_args()
    try:
        if args.command=='definitions':
            result=public_definitions()
        elif args.command=='validate':
            mapping=loads(args.mapping.read_bytes()); validate_mapping(mapping)
            normal=loads(args.normalization.read_bytes()) if args.normalization else None
            if normal is not None: validate_normalization(normal,mapping)
            if args.data_root:
                formal=PublishedReferences(args.data_root,mapping['company']); formal.mapping(mapping)
                if normal is not None: formal.normalization(normal,mapping)
                formal.assert_current()
            result={'status':'references_validated' if args.data_root else 'structure_validated',
                    'financial_review':'not_certified','binding_identities':{bid:binding_identity(mapping,bid) for bid in mapping['bindings']}}
        elif args.command=='read-pair':
            result=read_pair(args.config_dir,args.company,data_root=args.data_root)
        else:
            delta=loads(args.delta.read_bytes())
            result=save_delta(args.config_dir,delta,None if args.expected_sha256=='absent' else args.expected_sha256,
                              data_root=args.data_root,removals=loads(args.remove.read_bytes()) if args.remove else None)
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        return 0
    except (ValueError,KeyError,TypeError,OSError) as exc:
        parser.exit(1,'配置未接续：'+str(exc)+'\n')


if __name__=='__main__':
    raise SystemExit(main())
