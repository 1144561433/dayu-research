"""Published-byte reader. Semantic selection belongs to 财务数据读取.md, not label guessing."""
from __future__ import annotations
import hashlib
import importlib.util
from schemas import publication
from copy import deepcopy
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo
from .model import Cell, decimal, missing, unique, product, addition, precision_context, calculation_step
from .normalize_result import decision_result, validate_read_result

ROOT = Path(__file__).resolve().parents[2]


def load_module(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


financial = load_module('display_financial', 'schemas/research-data/v0.2.0/validate.py')
notes_validator = load_module('display_notes', 'schemas/reading-notes/v0.1.0/validate.py')
normalize_validator = load_module('display_normalize', 'schemas/normalize/v0.2.0/validate.py')
shares = load_module('display_shares', 'schemas/reading-notes/v0.1.0/share_basis.py')


def _adjustment_impact(cell, record, amount):
    """Scale a direct adjustment in the same share basis as its target."""
    if amount['currency'] != cell.currency or decimal(amount['scale']) <= 0:
        raise ValueError('调整币种/数量级与目标不符')
    impact = product(amount['value'], amount['scale'])
    raw_unit = record['context']['unit']
    share_unit = f"{cell.currency}/shares"
    if cell.unit == 'per_share' or share_unit in (raw_unit, amount['unit']):
        if (cell.unit != 'per_share' or not cell.currency or raw_unit != share_unit
                or amount['unit'] != share_unit):
            raise ValueError('每股调整与目标的币种及每股单位须一致')
        for note in cell.notes:
            if note.get('kind') == 'share_conversion':
                conversion = note['conversion']
                if conversion['record_id'] != record['id']:
                    raise ValueError('每股调整与股份换算目标不符')
                factor = conversion['factor']
                with precision_context(impact, factor['numerator'], factor['denominator']):
                    return impact * decimal(factor['numerator']) / decimal(factor['denominator'])
        return impact
    if cell.unit != 'money' or raw_unit in ('%', 'percent', 'percentage'):
        raise ValueError('货币金额Normalize调整只能作用于货币金额目标')
    return impact


def _record_limitation(note, rid):
    return {'kind': 'reading_limitation', 'note_id': note['id'], 'target_record_id': rid,
            'text': note['summary'], 'scope': note['scope'], 'note': deepcopy(note)}


class PublishedCompany:
    def __init__(self, data_root, company, as_of, timezone, source_roles):
        self.root = Path(data_root).resolve()
        self.company, self.as_of, self.timezone = company, as_of, timezone
        if date.fromisoformat(as_of).isoformat()!=as_of:raise ValueError('信息截止日须为 YYYY-MM-DD')
        ZoneInfo(timezone)
        self.publication = publication.verify(self.root, company)
        self.packets, self.records, self.paths = {}, {}, {}
        self.notes, self.adjustments = None, {}
        self.normalize_subject = None
        bundles, hashes = [], {}
        for relative, expected in self.publication['files'].items():
            path = self.root / relative
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError('实际读取字节与发布版本不符')
            package = financial.loads_json(content)
            if relative.startswith(company + '/'):
                bundles.append((str(path),package))
                hashes[str(path)] = expected
                sid = package['source']['id']
                self.packets[sid], self.paths[sid] = package, path
            elif relative == f'normalize/{company}.json':
                errors = normalize_validator.validate_package(package)
                if errors:
                    raise ValueError('\n'.join(errors))
                self.normalize_subject = package['subject']['id']
                self.adjustments = {a['id']: a for a in package['records']}
            elif relative == f'reading_notes/{company}.json':
                self.notes = package
        errors = financial.validate_bundles(bundles)
        if errors:
            raise ValueError('\n'.join(errors))
        identities = {p['subject']['id'] for p in self.packets.values()}
        if len(identities) != 1:
            raise ValueError('没有唯一公司主体')
        self.subject_id = next(iter(identities))
        if self.normalize_subject is not None and self.normalize_subject != self.subject_id:
            raise ValueError('Normalize主体不同')
        if source_roles is None:
            admitted = set(self.publication['raw_admission']['reported_sources'])
            source_roles = {sid:{'role':'reported' if sid in admitted else 'excluded',
                                 'basis':'当前发布事务的原披露来源身份核查'} for sid in self.packets}
        self.source_roles = source_roles
        if set(source_roles) != set(self.packets):
            raise ValueError('须逐来源核定reported或excluded，不能依附注覆盖反推正式集合')
        self.reported = set()
        for sid, role in source_roles.items():
            if role.get('role') not in ('reported', 'excluded') or not role.get('basis'):
                raise ValueError('来源分类缺少类型或身份依据')
            if role['role'] == 'reported':
                if financial.is_non_company_source_type(self.packets[sid]['source']['source_type']):
                    raise ValueError('用户/第三方/派生包不得分类为公司Reported')
                self.reported.add(sid)
        admitted_reported = set(self.publication['raw_admission']['reported_sources'])
        if not self.reported <= admitted_reported:
            raise ValueError('本次Reported来源超出已发布的原披露身份核定范围')
        self.notes_errors = (['缺读取附注'] if self.notes is None else
                             notes_validator.validate_bound_bundles(
                                 self.notes, bundles, hashes, reported_source_ids=admitted_reported))
        for sid, packet in self.packets.items():
            for record in packet['records']:
                self.records[record['id']] = (record, packet['source'])
        eligible = {sid for sid in self.reported if (day := self.source_day(self.packets[sid]['source'])) is not None and day <= date.fromisoformat(as_of)}
        self.publication_ends_by_type = {}
        for record, source in self.records.values():
            if source['id'] in eligible and record['origin'] == 'source':
                period = record['context']['period']
                end = period.get('end')
                if not end and period.get('instant'):
                    end = shares.public_day(period['instant'], self.timezone).isoformat()
                if not end:
                    continue
                self.publication_ends_by_type.setdefault(source['source_type'],set()).add(end)
        self.published_period_ends = set().union(*self.publication_ends_by_type.values())
        self.assert_current()

    def assert_current(self):
        now = publication.verify(self.root, self.company)
        if now['transaction_id'] != self.publication['transaction_id'] or now['files'] != self.publication['files']:
            raise ValueError('展示期间发布版本变化；须重读复查，当前结果不可交付')

    def source_day(self, source):
        value = source['published_at']
        if value is None and self.notes and not self.notes_errors:
            value = next((x['public_by'] for x in self.notes.get('source_availability', [])
                          if x['source_id'] == source['id']), None)
        return shares.public_day(value, self.timezone) if value else None

    def source_availability_note(self, source):
        """Snapshot the actual public-by evidence without changing the source date."""
        if source['published_at'] is not None or self.notes is None or self.notes_errors:
            return None
        item = next((x for x in self.notes.get('source_availability', [])
                     if x['source_id'] == source['id']), None)
        if item is None:
            return None
        return {'kind': 'source_availability', 'source_id': source['id'],
                'published_at': None, 'public_by': item['public_by'],
                'basis': deepcopy(item['basis']), 'information_cutoff': self.as_of,
                'information_timezone': self.timezone,
                'text': '准确发布日期未知；依据正式读取附注的最迟公开界限核定截止前可用'}

    def normalize_source_day(self, source_ref):
        sid = source_ref['source_id']
        if sid in self.packets:
            # Supplemental metadata cannot override a Raw source's future/unknown date.
            return self.source_day(self.packets[sid]['source'])
        availability = source_ref.get('availability')
        if availability is None:
            return None
        return shares.public_day(availability['public_by'].upper(), self.timezone)

    def read(self, binding, expected, *, unit, currency, kind, reported_growth=False):
        """Read one explicitly selected record; preserve stored notes and decision basis."""
        period_shares = kind == 'number' and unit == 'shares'
        if period_shares and 'share_basis' in binding and binding['share_basis'] not in ('original', 'unified'):
            raise ValueError('期间股数的share_basis须为original或unified')
        if 'share_basis_fallback' in binding and (binding['share_basis_fallback'] is not True
                or binding.get('share_basis') != 'original' or not (kind in ('shares', 'per_share') or period_shares)):
            raise ValueError('股份补充标记须为true且显式选择原披露股份／每股口径')
        rid = binding.get('record_id')
        if rid not in self.records or not binding.get('selection_basis') or not binding.get('comparability'):
            raise ValueError('记录引用、择源依据和可比口径键必须明确')
        record, source = self.records[rid]
        if source['id'] not in self.reported or record['origin'] != 'source':
            raise ValueError('基础Reported输入须为核定的公司原披露')
        context = record['context']
        period = context['period']
        evidence = {'record_id': rid, 'source_id': source['id'], 'source': source,
                    'file': str(self.paths[source['id']]), 'raw': record['value'],
                    'label': record['label'], 'context': context,
                    'selection_basis': binding['selection_basis'],
                    'alternatives': binding.get('alternatives', []),
                    'locator': binding.get('locator', ''), 'scope_basis': binding.get('scope_basis', '')}
        cell = Cell(unit=unit, currency=currency, origin='source', basis=binding['comparability'],
                    sources=[evidence], inputs=[rid], label=record['label'], formula='正式原披露记录', period=dict(period))
        cell.notes = [{'kind': 'source', 'text': text} for text in
                      context.get('source_notes', []) + context.get('unknowns', [])]
        if self.notes_errors:
            cell.reason, cell.detail = 'missing', '读取附注缺失或无效；须先核定该项选值/使用限制：' + '; '.join(self.notes_errors[:3])
            return cell
        matched = [n for n in self.notes['notes'] if rid in n['record_ids']]
        cell.notes += matched
        cell.notes += [_record_limitation(n, rid) for n in matched if n.get('category')]
        # Source-level gaps stay explicitly source-scoped; never turn them into a record-specific conclusion.
        cell.notes += [{'kind': 'source_scope', 'note': n} for n in self.notes['notes']
                       if source['id'] in n['source_ids'] and rid not in n['record_ids']]
        for n in matched:
            selected = n.get('selection', {}).get('preferred_record_ids', [])
            if selected and rid not in selected:
                decision = '勾稽裁决' if n['selection'].get('kind') == 'reconciliation' else '用户选值'
                cell.reason, cell.detail = 'selection_conflict', '所选记录不符合已入库' + decision + '：' + n['id']
                return cell
        public = self.source_day(source)
        if public is None or public > date.fromisoformat(self.as_of):
            cell.reason, cell.detail = 'missing', '来源在信息截止日前公开的依据不足'
            return cell
        availability = self.source_availability_note(source)
        if availability is not None:
            cell.notes.append(availability)
        if kind in ('stock', 'shares'):
            actual = period.get('instant')
            if not actual or shares.public_day(actual, self.timezone).isoformat() != expected['end']:
                raise ValueError('时点记录与请求期末不同；不能用期间股数代替期末股数')
            # Computational dates use the requested timezone; source evidence keeps the original literal.
            cell.period['instant'] = shares.public_day(actual, self.timezone).isoformat()
        elif period.get('start') != expected['start'] or period.get('end') != expected['end']:
            raise ValueError('记录实际期间与请求不一致，累计拆分须显式使用difference')
        if expected['end'] > self.as_of:
            raise ValueError('数据期间晚于信息截止日')
        if 'zero_from_disclosure' in binding:
            proof = binding['zero_from_disclosure']
            fields = {'quote', 'object', 'basis', 'exceptions'}
            if (kind not in ('flow', 'stock') or unit != 'money'
                    or record['value']['kind'] != 'verbatim'
                    or not isinstance(proof, dict) or set(proof) != fields
                    or any(not isinstance(proof[k], str) or not proof[k].strip() for k in fields)
                    or not any(c.isalpha() for c in proof['quote'])
                    or proof['quote'] not in record['value']['raw']
                    or not binding.get('scope_basis')
                    or context['currency'] not in (None, currency)):
                raise ValueError('派生零值须有正式否定原文、完整对象/期间/例外核查及对应金额口径')
            cell.value, cell.origin = decimal('0'), 'derived'
            cell.formula = '已核明确否定披露推出本对象本期金额为零；不是Raw数值'
            cell.notes.append({'kind': 'derived_zero', **proof,
                               'text': '原文含义及覆盖由执行者核验，程序仅核来源、期间与推导声明'})
            if binding.get('normalized') is not None:
                cell = self.normalize(cell, record, binding['normalized'])
            return cell
        if record['value']['kind'] == 'range':
            # Preserve the issuer's literal and original unit, including strict endpoints.
            cell.reason = 'reported_range'
            cell.detail = record['value']['raw'] + '（原单位：' + str(context.get('unit') or '未知') + '）'
            cell.formula = '正式原披露范围（原单位：' + str(context.get('unit') or '未知') + '）'
            return cell
        if record['value']['kind'] != 'decimal':
            cell.reason, cell.detail = 'non_numeric', '保留原表达：' + str(record['value'].get('raw', ''))
            return cell
        if context['unit'] is None or context['currency'] != currency:
            cell.reason, cell.detail = 'incomparable', '原单位/数量级未知或币种不同'
            return cell
        raw_unit = context['unit'].strip().casefold()
        percent_unit = raw_unit in ('%', '％', 'percent', 'percentage', '百分比')
        if reported_growth and not (percent_unit or raw_unit in ('ratio', '1', '比率', '比例')):
            raise ValueError('公司披露同比须绑定百分数或小数比率单位')
        scale_conversion = None
        try:
            scale = decimal(context['scale'])
        except ValueError:
            conversion=binding.get('scale_conversion')
            if (not isinstance(conversion,dict) or 'reported_scale' not in conversion
                    or conversion['reported_scale']!=context['scale']
                    or not isinstance(conversion.get('basis'),str) or not conversion['basis'].strip()):
                cell.reason,cell.detail='incomparable','非数值或未知数量级须有明确换算依据：'+str(context['scale'])
                return cell
            scale=decimal(conversion.get('factor'))
            scale_conversion = conversion
            cell.notes.append({'kind':'scale_conversion',**conversion})
        if scale <= 0:
            raise ValueError('数量级必须为正')
        value = decimal(record['value']['decimal'])
        original_value = product(value, scale)
        conversion = None
        if kind in ('shares', 'per_share') or (period_shares and 'share_basis' in binding):
            if binding.get('share_basis') == 'original':
                cell.notes.append({'kind': 'scope', 'text': '明确选用原披露股份口径；不可冒称统一至截止日'})
                if binding.get('share_basis_fallback') is True:
                    cell.notes.append({'kind': 'original_share_basis', 'text': '补充原披露口径：尚未统一至截止日，不用于统一口径比较'})
            else:
                eligible = [n for n in matched if 'share_basis' in n]
                try:
                    if len(eligible) != 1:
                        raise ValueError('缺少唯一结构化股份口径说明')
                    with precision_context(value,scale):
                        conversion = shares.convert_record(record, eligible[0], self.as_of,
                                                           binding.get('share_basis_date'), self.timezone,
                                                           scale_conversion=scale_conversion,
                                                           expected_measure='shares' if period_shares else kind)
                    value = decimal(conversion['decimal'])
                    cell.origin = conversion['origin']
                    cell.notes.append({'kind': 'share_conversion', 'conversion': conversion})
                except ValueError as exc:
                    cell.reason, cell.detail = 'share_basis_gap', str(exc)
                    return cell
        cell.value = product(value, scale)
        if reported_growth:
            growth = binding.get('issuer_yoy')
            # An explicit contrary comparison defeats the mapping. A label alone cannot qualify it.
            comparisons = [d['value'] for d in context.get('dimensions', [])]
            if growth:
                comparisons.append(growth['comparison'])
            if any(s.strip().casefold() in ('环比', '環比', 'qoq', 'quarter-over-quarter') for s in comparisons):
                cell.value, cell.reason, cell.detail = None, 'scope_pending', '正式记录的比较基础与所请求的同比不同'
                return cell
            raw_text = record['value']['raw'].lstrip()
            if (not growth or (growth['sign'] != 'signed' and value < 0)
                    or (raw_text.startswith(('+', '＋')) and (growth['sign'] == 'decrease' or value < 0))
                    or (raw_text.startswith(('-', '−', '－')) and value > 0)):
                cell.value, cell.reason, cell.detail = None, 'scope_pending', '原披露同比方向与数值符号待核'
                return cell
            if growth['sign'] == 'decrease' and value:
                raw = deepcopy(cell)
                raw.unit = 'number'
                calculation_step(cell, 'scale', [raw], factor='-1')
                cell.value = cell.value.copy_negate()
                cell.origin = 'derived'
                cell.formula = '原披露下降幅度转为有符号同比（乘以−1）'
            cell.notes.append({'kind': 'scope', 'text': growth['comparison'] + ' · ' + binding['sign_meaning']})
        cell.notes.append({'kind': 'display_scale', 'factor': str(scale),
                           'reported_unit': context['unit'], 'reported_scale': context['scale']})
        if conversion and conversion['origin'] == 'derived':
            raw = deepcopy(cell)
            raw.value, raw.label = original_value, record.get('label', '原披露股份口径')
            raw.origin = 'source'
            factor = conversion['factor']
            calculation_step(cell, 'scale', [raw], factor=factor['numerator'])
            intermediate = deepcopy(cell)
            intermediate.value = product(original_value, factor['numerator'])
            calculation_step(cell, 'scale', [intermediate], divisor=factor['denominator'])
        if unit == 'ratio' and percent_unit:
            raw_percent = deepcopy(cell)
            raw_percent.unit, raw_percent.label = 'number', (record.get('label') or '原披露百分数') + '（%）'
            calculation_step(cell, 'scale', [raw_percent], divisor='100')
            cell.value = product(cell.value,'0.01')
            cell.origin = 'derived'
            cell.formula = ((raw_percent.formula + '，再除以100') if raw_percent.origin == 'derived'
                            else '原披露百分数转为比率值（除以100）')
        if binding.get('normalized') is not None:
            cell = self.normalize(cell, record, binding['normalized'])
        return cell

    def normalize(self, cell, record, spec):
        # A read receipt is target-local provenance, never permission to apply twice.
        if cell.normalization_reads:
            raise ValueError('该输入已完成Normalize读取，禁止再次应用目标调整')
        original = deepcopy(cell)
        cell = deepcopy(cell)
        if cell.value is None:
            return cell
        if 'coverage' in spec and (spec['coverage'] != 'complete' or not spec.get('basis')):
            cell.value, cell.reason, cell.detail = None, 'adjustment_pending', spec.get('basis', '该目标的调整覆盖未核定')
            return cell
        if self.normalize_subject is None and not spec.get('adjustments') and not spec.get('omitted'):
            return cell
        if self.normalize_subject is None:
            cell.value, cell.reason, cell.detail = None, 'normalize_gap', '正式发布集合缺Normalize包，不能据此推定无调整'
            return cell
        if 'coverage' not in spec:
            cell.value, cell.reason, cell.detail = None, 'adjustment_pending', spec.get('basis', '该目标的调整覆盖未核定')
            return cell
        if 'limitation_note_ids' in spec:
            # Applicability is explicit for this normalized target, not inferred
            # from a note's prose or expanded from a whole-source context note.
            from .limitations import formal_notes
            for note in formal_notes(self, spec['limitation_note_ids'], cell):
                if not note.get('category') or record['id'] not in note.get('record_ids', []):
                    raise ValueError('目标限制须为正式四类限制且明确关联该Raw目标')
                restriction = _record_limitation(note, record['id'])
                if restriction not in cell.notes:
                    cell.notes.append(restriction)
        selected = spec.get('adjustments', [])
        omitted = spec.get('omitted', {})
        relevant = {a['id'] for a in self.adjustments.values() if a['target_record_id'] == record['id']}
        ids = [a['id'] for a in selected]
        if len(ids) != len(set(ids)) or set(ids) & set(omitted) or set(ids) | set(omitted) != relevant:
            raise ValueError('须逐项说明该目标全部Normalize判断的应用/不应用，禁止遗漏或重复')
        if any(not isinstance(text, str) or not text.strip() for text in omitted.values()):
            raise ValueError('不应用项须说明原因')
        if not relevant:
            return cell  # Keep actual reading notes; no fabricated retention receipt.
        decisions = []
        for aid, reason in omitted.items():
            decisions.append(decision_result(self.adjustments[aid], 'omitted', reason=reason))
        keys, selected_keys = [], set()
        for item in selected:
            adjustment = self.adjustments[item['id']]
            ap = adjustment['period']
            rp = record['context']['period']
            if ap['basis'] == 'instant':
                matches = (bool(rp.get('instant')) and ap['instant'] == shares.public_day(
                           rp['instant'], spec.get('target_period_timezone', self.timezone)).isoformat()
                           and rp.get('start') is None and rp.get('end') is None)
            else:
                matches = rp.get('instant') is None and ap['start'] == rp.get('start') and ap['end'] == rp.get('end')
            if not matches:
                raise ValueError('调整和目标实际期间/时点不一致')
            execution = adjustment.get('execution')
            unavailable = execution is not None and execution['status'] == 'unavailable'
            for source_ref in adjustment['sources']:
                public_day = self.normalize_source_day(source_ref)
                if public_day is None or public_day.isoformat() > self.as_of:
                    original.value, original.reason, original.detail = None, 'normalize_gap', '调整证据未能确认在截止日前公开'
                    return original
                if source_ref['source_id'] in self.packets:
                    availability = self.source_availability_note(self.packets[source_ref['source_id']]['source'])
                    if availability is not None and availability not in cell.notes:
                        cell.notes.append(availability)
            cell.notes.append({'kind': 'normalize', 'record': adjustment, 'effect_key': item.get('effect_key')})
            cell.inputs.append(adjustment['id'])
            if adjustment['fact_status'] == 'gap' and execution is None:
                cell.notes.append({'kind': 'fact_gap', 'text': adjustment['note'],
                                   'adjustment_ids': [adjustment['id']],
                                   'target_record_id': record['id'], 'adjust': adjustment['adjust']})
            key = item.get('effect_key')
            if adjustment['adjust'] or key is not None:
                if not isinstance(key, str) or not key.strip() or key in selected_keys:
                    raise ValueError('须给出唯一经济影响分量键，禁止重复调整')
                selected_keys.add(key)
            if adjustment['adjust']:
                if execution is not None:
                    cell.notes.append({'kind': 'retained_effect', 'limitation_id': key,
                                       'reason': execution['reason'], 'text': execution['detail'],
                                       'basis': adjustment['note'], 'adjustment_ids': [adjustment['id']],
                                       'execution_status': execution['status'],
                                       'target_record_id': record['id']})
                if unavailable:
                    # The approved decision is evidence, not a zero-valued adjustment.
                    decisions.append(decision_result(adjustment, 'unavailable', effect_key=key))
                    continue
                keys.append(key)
                impact = _adjustment_impact(cell, record, adjustment['amount'])
                signed = impact if adjustment['direction'] == 'add' else impact.copy_negate()
                cell.value = addition(cell.value,signed)
                cell.effect_amounts[key] = signed
                decisions.append(decision_result(adjustment, 'partial' if execution else 'applied',
                                                 effect_key=key, applied_delta=str(signed)))
            else:
                decisions.append(decision_result(adjustment, 'retained', effect_key=key))
        operands = [original]
        operands[0].label = (record.get('label') or '本目标') + '（Reported）'
        for decision in decisions:
            if decision['treatment'] in ('applied', 'partial'):
                adjustment = self.adjustments[decision['id']]
                operands.append(Cell(value=decimal(decision['applied_delta']), unit=cell.unit,
                                     currency=cell.currency, period=cell.period, label=adjustment['item'],
                                     inputs=[decision['id']]))
        calculation_step(cell, 'sum', operands, weights=['1'] * len(operands))
        cell.effects = keys
        cell.origin = 'derived'
        names = {n['effect_key']: n['record']['item'] for n in cell.notes
                 if n.get('kind')=='normalize' and n.get('effect_key')}
        applied = [f'{"＋" if value >= 0 else "－"}{names.get(key, "已核目标调整")}'
                   for key,value in cell.effect_amounts.items() if value != 0]
        cell.formula = (record.get('label') or '本目标')+'（原披露）'+(''.join(applied) or '；无已应用金额调整')
        cell.notes.append({'kind': 'normalize_coverage', 'basis': spec['basis'], 'omitted': omitted})
        receipt = {'kind': 'normalize_read', 'target_record_id': record['id'],
                   'period': deepcopy(record['context']['period']),
                   'unit': cell.unit, 'currency': cell.currency,
                   'base_value': str(original.value), 'result_value': str(cell.value),
                   'coverage_basis': spec['basis'], 'decisions': decisions}
        validate_read_result(receipt)
        cell.notes.append(receipt)
        return cell
