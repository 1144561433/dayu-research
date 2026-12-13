"""Fiscal slots and actual dates shared by the reporting, calculation and audit paths."""
import re
from datetime import date, timedelta

_DAY = timedelta(days=1)
_PRIMARY = {'revenue', 'gross_profit', 'operating_profit', 'ebt', 'group_net_income',
            'parent_net_income', 'cfo', 'cfi', 'cff'}


def _principal(mapping,binding):
    metric = binding.get('metric')
    if metric in _PRIMARY:
        return True
    if mapping.get('metrics',{}).get(metric,{}).get('definition_id') not in _PRIMARY:
        return False
    # An alias for a primary definition still needs evidence of the consolidated
    # statement role. In particular, segment and KPI aliases are not the issuer.
    from .statement_units import statement_role
    selected = binding.get('selected_record_id')
    for candidate in binding.get('candidates',[]):
        if candidate.get('record_id')==selected:
            title=candidate.get('metadata',{}).get('statement') or ''
            return bool(statement_role(title) and re.search('綜合|合併|综合|合并|consolidated',title,re.I))
    return False


def parse(label):
    match = re.fullmatch(r'([0-9]{4})(Q[1-4]|H[12])', label)
    if not match:
        raise ValueError('财期请求须为财年和财季／半年，如 2026Q1 或 2026H1：' + label)
    return int(match[1]), match[2][0], int(match[2][1])


class FiscalCalendar:
    """Quarter boundaries can also be identified by the company's half/FY endpoints.

    A regular month-end calendar may extend a consistent fiscal month pattern.
    For week-based years, only evidenced boundaries can identify an actual date.
    """

    @classmethod
    def from_request(cls, mapping, reader, cutoff, first=None, last=None, statement_units=None, *, latest_only=False):
        """Resolve omitted range ends using published actual reporting-period identities."""
        cutoff_day = date.fromisoformat(cutoff)
        eligible_sources = {sid for sid in reader.reported
                            if (day := reader.source_day(reader.packets[sid]['source'])) is not None
                            and day <= cutoff_day}
        bindings = {}
        for bid,b in mapping['bindings'].items():
            rid = b.get('selected_record_id')
            p = b['period']
            if (not _principal(mapping,b) or not rid or 'fiscal_year' not in p
                    or p.get('kind') not in ('quarter','half','annual','ytd') or p['end'] > cutoff):
                continue
            record,source = reader.records[rid]
            if source['id'] in eligible_sources and record['origin']=='source':
                bindings[bid]=b
        if not bindings:
            raise ValueError('截止日前缺少已核集团主表流量的正式财历依据')
        facts = {'bindings':bindings,'metrics':mapping.get('metrics',{})}
        scoped = [b['period'] for b in bindings.values()]
        if first and last:
            return cls(facts,first,last)

        observed = [p for p in scoped if p['kind'] in ('quarter','half')]
        if not observed:
            raise ValueError('缺省期间无法识别集团财报的实际季度或半年频率')
        newest_year = max(p['fiscal_year'] for p in observed)
        latest_kinds = {p['kind'] for p in observed if p['fiscal_year']==newest_year}
        frequency = parse(first or last)[1] if (first or last) else ('Q' if 'quarter' in latest_kinds else 'H')
        kind = 'quarter' if frequency=='Q' else 'half'
        samples = [p for p in observed if p['kind']==kind]
        if not samples:
            raise ValueError('请求频率与截止日已披露的集团主表期间不一致')
        sample = max(samples,key=lambda p:p['end'])
        sample_label = f"{sample['fiscal_year']}{frequency}{sample['slot']}"
        calendar = cls(facts,sample_label,sample_label)
        if last is None:
            latest = max(p['end'] for p in scoped)
            published = max((v['period_end'] for v in (statement_units or {}).values()),default=latest)
            if published>latest:
                raise ValueError(f'截止日合并主表已披露至 {published}，已核财历只到 {latest}；请补映射')
            # An FY or YTD can prove the company's latest reported endpoint,
            # without claiming that the individual quarter amount was provided.
            years = {p['fiscal_year'] for p in scoped if p['end']==latest}
            labels = {p['label'] for y in years for p in calendar.parts(y) if p['end']==latest}
            if len(labels)!=1:
                raise ValueError('最近主表日期缺少唯一的实际财季／半年身份：'+latest)
            last = labels.pop()
        if first is None and latest_only:
            first = last
        if first is None:
            # The range is relative to the fiscal year containing the cutoff,
            # which can be later than the latest period published by that date.
            closest = max(scoped,key=lambda p:p['end'])
            latest_year=closest['fiscal_year']
            span=cutoff_day.year-date.fromisoformat(closest['end']).year+2
            year=None
            for y in range(latest_year,latest_year+span):
                start=calendar.get(y,1)['start']
                end=calendar.get(y,calendar.year_steps)['end']
                if start and end and start<=cutoff<=end:
                    year=y
                    break
            if year is None:
                raise ValueError('截止日所属财年的真实年界待核，请补财历或明确起点')
            first = f'{year-10}{frequency}1'
        return cls(facts,first,last)

    def __init__(self, mapping, first, last):
        start_year, frequency, start_slot = parse(first)
        end_year, end_frequency, end_slot = parse(last)
        if frequency != end_frequency or (start_year, start_slot) > (end_year, end_slot):
            raise ValueError('请求的起止财期须同一披露频率并按时间排序')
        self.frequency = frequency
        self.year_steps = 4 if frequency == 'Q' else 2
        self.kind = 'quarter' if frequency == 'Q' else 'half'
        self.first, self.last = first, last
        self._bounds = {}
        self.annual_dates = {}
        frequencies = set()
        observed = set()
        yearly_offsets = {}
        def boundary(year, index, raw):
            old = self._bounds.setdefault(index, raw)
            if old != raw:
                raise ValueError(f'正式期间对同一财期边界的日期不一致：{old} 与 {raw}')
            offset = raw.year * 12 + raw.month - 1 - index * 3 if raw.day == 1 else None
            yearly_offsets.setdefault(year, set()).add(offset)
        bindings = list(mapping['bindings'].values())
        # A subsidiary's KPI quarter must not turn a half-year consolidated
        # reporter into a quarterly reporter. Use the mapped principal statement
        # objects as calendar authority whenever available.
        principal = [b for b in bindings if _principal(mapping,b)
                     and b.get('selected_record_id') and b['period'].get('kind') in
                     ('quarter','half','annual','ytd')]
        for binding in principal or bindings:
            p = binding['period']
            year, kind = p.get('fiscal_year'), p.get('kind')
            if year is None or kind not in ('quarter', 'half', 'annual', 'ytd'):
                continue
            if kind == 'annual':
                self.annual_dates[(p['start'],p['end'])] = year
            if kind in ('quarter','half'):
                observed.add(kind)
                if start_year <= year <= end_year:
                    frequencies.add(kind)
            slot = p.get('slot', 1)
            count = {'quarter':1, 'half':2, 'annual':4, 'ytd':0}[kind]
            if not 1 <= slot <= (2 if kind == 'half' else 4):
                raise ValueError('财期序号超出实际频率：' + p['label'])
            begin = year * 4 + (slot-1) * count
            boundary(year, begin, date.fromisoformat(p['start']))
            if count:
                boundary(year, begin + count, date.fromisoformat(p['end']) + _DAY)
        frequencies = frequencies or observed
        if not frequencies:
            raise ValueError('已映射披露不足以确认季度或半年频率，请核对公司实际财历')
        if self.kind == 'quarter' and frequencies == {'half'}:
            raise ValueError('本范围映射只有半年披露，请使用实际 H1/H2 财期')
        if self.kind == 'half' and 'quarter' in frequencies:
            raise ValueError('本范围存在独立单季披露，请按实际季度序列提出请求')
        all_offsets = set().union(*yearly_offsets.values())
        self.first_evidence_year = min(yearly_offsets, default=start_year)
        self._regular = next(iter(all_offsets)) if len(all_offsets) == 1 else None
        self._offsets = {y:next(iter(values)) for y,values in yearly_offsets.items() if len(values)==1}
        # Validate display coverage here; unknown historical auxiliaries can be
        # represented by a named missing input without inventing dates.
        self.periods(first,last)

    def _boundary(self, quarter_index, year):
        if quarter_index in self._bounds:
            return self._bounds[quarter_index]
        offset = self._regular if self._regular is not None else self._offsets.get(year)
        if offset is None:
            return None
        yr, month = divmod(quarter_index * 3 + offset, 12)
        return date(yr,month+1,1)

    def _slot(self, year, slot, frequency):
        steps = 4 if frequency == 'Q' else 2
        if not 1 <= slot <= steps:
            raise ValueError('期序超出披露频率')
        width = 4 // steps
        begin = year * 4 + (slot-1)*width
        start, after = self._boundary(begin, year), self._boundary(begin+width, year)
        return dict(label=f'{year}{frequency}{slot}', fiscal_year=year, kind='quarter' if frequency=='Q' else 'half', slot=slot,
                    start=start.isoformat() if start else None, end=(after-_DAY).isoformat() if after else None)

    def get(self, year, slot):
        return self._slot(year,slot,self.frequency)

    def parts(self, year, frequency=None):
        frequency = frequency or self.frequency
        count = 4 if frequency=='Q' else 2
        return [self._slot(year,slot,frequency) for slot in range(1,count+1)]

    def periods(self, first=None, last=None, *, historical=False):
        y0, f0, s0 = parse(first or self.first)
        y1, f1, s1 = parse(last or self.last)
        if f0 != self.frequency or f1 != self.frequency:
            raise ValueError('请求的观察频率和公司披露频率不符')
        result = []
        for serial in range(y0*self.year_steps+s0-1, y1*self.year_steps+s1):
            year, slot = divmod(serial,self.year_steps)
            p = self.get(year,slot+1)
            if not historical and (not p['start'] or not p['end']):
                raise ValueError(p['label']+' 缺少公司实际财历起止依据，请核对披露期间')
            result.append(p)
        return result

    def history(self, years=11):
        start_year, _, _ = parse(self.first)
        return self.periods(f'{start_year-years}{self.frequency}1', self.last, historical=True)

    def previous(self, p, years=1):
        y, _, s = parse(p['label'])
        return self.get(y-years, s)

    def prior_end(self, p):
        return self.previous(p)['end']
