"""Generate from published data and two configs in one process; no historical pools."""
from collections import Counter
from copy import deepcopy
from hashlib import file_digest, sha256
from pathlib import Path
from time import monotonic
import argparse
import json
from . import configuration as config
from .reader import PublishedCompany, publication, shares
from .numeric_composition import Compiler
from . import numeric_cash

class Generation:
    def __init__(self, project, company, cutoff, timezone="Asia/Shanghai"):
        self.timezone = timezone
        self.project=Path(project).resolve()
        self.company,self.cutoff=company,cutoff
        self.started=monotonic()
        self.cells,self.own,self.own_states,self.links,self.timings={},{},{},{},{}
        self.scope=None

    def event(self,stage,**detail):
        self.timings[stage]=round(monotonic()-self.started,3)
        print(json.dumps(dict(stage=stage,elapsed_seconds=self.timings[stage],**detail),ensure_ascii=False),flush=True)

    def verify(self, request=None):
        target = self.project / 'data/_derived/finance_display' / publication.company_name(self.company) / 'current.json'
        try:
            with target.open('rb') as handle:
                self.basis_current_sha256 = file_digest(handle, 'sha256').hexdigest()
        except FileNotFoundError:
            self.basis_current_sha256 = None
        with config.configuration_lock(self.project/'config/finance_display',self.company) as paths:
            self.current_pair=config.read_locked_pair(paths)
        self.mapping=self.current_pair['mapping']
        if self.mapping is None:raise ValueError('缺映射配置')
        self.selection=None
        if request is not None:
            from .selection import validate
            self.selection=validate(request,self.mapping)
        self.normal=self.current_pair['normalization']
        if self.normal is None:
            if not config.reported_only(self.selection):
                raise ValueError('完整展示或含研究目标的请求须提供归一化配置')
            self.normal={'targets':{},'relationships':{}}
        self.reader=PublishedCompany(self.project/'data',self.company,self.cutoff,self.timezone,None)
        self.event('published_data_verified',records=len(self.reader.records))
        formal=config.PublishedReferences.from_reader(self.reader)
        formal.mapping(self.mapping)
        if self.current_pair['normalization'] is not None:
            formal.normalization(self.normal,self.mapping)
        self.review=dict(company=self.company,cutoff=self.cutoff,timezone=self.timezone,
            basis_current_sha256=self.basis_current_sha256,
            configuration_sha256=self.current_pair['identities'],publication=self.reader.publication,
            formal_reference_check='passed',financial_review='in_progress',
            checks=['published sources and bytes','all candidate Raw identities',
                    'selected original labels/units/scales/currencies/dates',
                    'formal judgment identities/targets/periods/coverage' if self.current_pair['normalization'] is not None else 'reported only, normalization not applicable',
                    'statement containment, direction, period and cash scope references'],
            binding_states=dict(Counter(x['state'] for x in self.mapping['bindings'].values())),
            target_states=dict(Counter(x['state'] for x in self.normal['targets'].values())),
            relationship_states=dict(Counter(x['state'] for x in self.normal['relationships'].values())),
            boundary='Reference checks do not certify every financial selection or downstream result.')
        self.event('configurations_verified',**self.review['binding_states'])
        return self

    def cell(self,bid):return deepcopy(self.cells[self.links[bid]['reference']])

    def read(self):
        self.growth_bindings={f['reported_growth_binding']['binding_id'] for f in self.mapping.get('period_comparability',{}).values() if f.get('reported_growth_binding')}
        cache={}
        for bid,b in self.mapping['bindings'].items():
            rid=b['selected_record_id']
            self.links[bid]=dict(reference=None,read_status='not_requested',state=b['state'])
            if self.scope is not None and bid not in self.scope['bindings']:continue
            if rid is None:continue
            m=self.mapping['metrics'][b['metric']];p=b['period']
            candidate=next(c for c in b['candidates'] if c['record_id']==rid)
            expected=({'end':shares.public_day(p['instant'],self.timezone).isoformat()} if 'instant' in p else {k:p[k] for k in ('start','end')})
            kind=('shares' if m['unit']=='shares' else 'stock') if 'instant' in p else ('per_share' if m['unit']=='per_share' else 'number' if m['kind'] in ('weighted_average','observation','text') else m['kind'])
            identity={k:m[k] for k in ('definition_id','scope','attribution','measurement')};identity['variant']=b['variant']
            binding=dict(record_id=rid,comparability=config.encoded(identity).decode().strip(),selection_basis=b['basis'],locator=candidate['metadata']['locator'],scope_basis=m['scope'])
            if m['unit'] in ('shares','per_share'):binding['share_basis']='original'
            args=dict(binding=binding,expected=expected,unit=m['unit'],currency=m['currency'],kind=kind)
            if bid in self.growth_bindings:
                args['reported_growth']=True
                binding['issuer_yoy']=candidate['metadata'].get('issuer_yoy')
                binding['sign_meaning']=candidate['metadata']['sign_meaning']
            key=config.digest(args)
            if key not in cache:
                cell=self.reader.read(**args);cell.reference='reported|'+key+'|input'
                cache[key]=cell;self.cells[cell.reference]=cell
            self.links[bid].update(reference=cache[key].reference,read_status='returned')
        self.value={'bindings':self.links}
        self.review['reported_reads']=len(cache)
        self.event('reported_read',returned=len(cache));return self

    def normalize(self):
        for tid,t in self.normal['targets'].items():
            bid=t['mapping']['binding_id'];self.own_states[tid]=t['state']
            if self.scope is not None and bid not in self.scope['normalized']:continue
            if t['state']!='ready':continue
            if self.links[bid]['read_status']!='returned':
                self.own_states[tid]='input_unselected';continue
            original=self.cell(bid)
            if original.value is None:
                self.own_states[tid]='reported_unavailable';continue
            # No applicable judgment: reuse the exact Reported Cell, without a
            # manufactured Normalize call, receipt, zero adjustment or warning.
            if t['coverage']=='no_target_judgments' and not t['judgments']:
                if t.get('limitations'):
                    original.reference='normalized|'+tid+'|input'
                    original.notes += [dict(kind='reading_limitation',text=s,scope=t['scope']) for s in t['limitations']]
                    self.cells[original.reference]=original
                self.own[tid]=original
                continue
            spec=dict(coverage='complete',basis=t['basis'],target_period_timezone=self.normal['timezone'],
                adjustments=[{k:j[k] for k in ('id','effect_key') if k in j} for j in t['judgments'] if j['use']=='selected'],
                omitted={j['id']:j['basis'] for j in t['judgments'] if j['use']=='omitted'})
            record=self.reader.records[self.mapping['bindings'][bid]['selected_record_id']][0]
            cell=self.reader.normalize(original,record,spec);cell.reference='normalized|'+tid+'|input'
            cell.notes += [dict(kind='reading_limitation',text=s,scope=t['scope']) for s in t.get('limitations',[])]
            self.own[tid]=cell;self.cells[cell.reference]=cell
        self.event('own_normalized',returned=len(self.own),
                   normalize_calls=sum(bool(c.normalization_reads) for c in self.own.values()),
                   reported_passthrough=sum(not c.normalization_reads for c in self.own.values()));return self

    def calculate(self):
        composition_ids=list(self.mapping.get('statement_compositions',{})) if self.scope is None else sorted(self.scope['compositions'])
        components=([t['mapping']['binding_id'] for t in self.normal['targets'].values()]
                    if self.scope is None else sorted(self.scope['normalized']))
        self.composition=Compiler(self,self.own,self.own_states,composition_ids,component_bindings=components).run()
        self.cells.update(self.composition.cells)
        self.event('compositions_calculated',states=dict(Counter(v['state'] for v in self.composition.outputs.values())))
        scope_ids=list(self.mapping.get('cash_scopes',{})) if self.scope is None else sorted(self.scope['cash'])
        if not scope_ids:
            self.cash={};self.cash_comparisons={}
            self.event('cash_calculated',scopes=0)
            return self
        graph=numeric_cash.Graph(self,self.own,self.own_states,scope_ids).build(roles=None if self.scope is None else self.scope['cash_roles'])
        self.cells.update(graph.sources);self.cells.update(numeric_cash.calculate(graph))
        self.cash=numeric_cash.completed_outputs(graph,self.cells)
        self.cash_comparisons=graph.comparison_parts
        self.event('cash_calculated',scopes=len(self.cash));return self

    def write_review(self,path):
        self.reader.assert_current()
        for kind,expected in self.current_pair['identities'].items():
            if config.file_identity(self.project/'config/finance_display'/f'{self.company}.{kind}.json')!=expected:
                raise ValueError('Configuration changed during generation: '+kind)
        path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
        self.review['timings']=self.timings
        path.write_bytes(config.encoded(self.review))

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,required=True);p.add_argument('--company',required=True)
    p.add_argument('--timezone', default='Asia/Shanghai', help='信息截止日的 IANA 时区')
    p.add_argument('--cutoff',required=True);p.add_argument('--review',type=Path,required=True)
    p.add_argument('--first',help='起始财季或半年；缺省完整展示取截止财年前十年首期，精简请求仅最近一期');p.add_argument('--last',help='结束财季或半年，缺省取截止日已披露的最新主表期间')
    p.add_argument('--money-scale',help='同币种金额显示倍率；默认取截止日最新合并主表')
    p.add_argument('--company-fcf', help='公司自报实际自由现金流的已映射指标 ID')
    p.add_argument('--deferred-revenue', help='递延收入与经营现金流观察使用的已映射余额 ID')
    p.add_argument('--request',type=Path,help='明确指标、版本及视图的精简计算请求JSON；省略时保持完整展示')
    p.add_argument('--rebuild-current',action='store_true',help='配合request完整重算已有精简覆盖，不承接旧数值；仍须新审核')
    p.add_argument('--verify-only',action='store_true');p.add_argument('--draft',type=Path);a=p.parse_args(argv)
    if a.rebuild_current and not a.request:
        p.error('--rebuild-current须配合--request')
    from .current import guard_outputs
    guard_outputs([a.review,a.draft],a.request,a.project)
    request=config.loads(a.request.read_bytes()) if a.request else None
    if a.request and request is None:raise ValueError('空请求')
    g=Generation(a.project,a.company,a.cutoff,a.timezone).verify(request)
    g.write_review(a.review)
    if a.rebuild_current and g.basis_current_sha256 is None:
        raise ValueError('无已有current，不需要重建标记')
    selection=g.selection
    if a.request:
        from .selection import input_scope
        if a.company_fcf or a.deferred_revenue:
            raise ValueError('精简请求须在targets列明指标，不能同时指定完整展示附加组')
    if not a.verify_only:
        from .fiscal_calendar import FiscalCalendar
        from .statement_units import latest_units
        point_only=selection is not None and all(t['views']==['point'] for t in selection['targets'])
        units={} if point_only else latest_units(g.reader)
        if point_only:
            if a.first or a.last:raise ValueError('纯时点请求使用cutoff，不接受财期起止')
            g.calendar=None
            a.first=a.last=g.cutoff
        else:
            g.calendar=FiscalCalendar.from_request(g.mapping,g.reader,g.cutoff,a.first,a.last,units,latest_only=selection is not None)
            a.first,a.last=g.calendar.first,g.calendar.last
        if selection is not None:
            g.scope=input_scope(g,selection,g.calendar)
            g.review['selection']=selection
            g.review['requested_bindings']=sorted(g.scope['bindings'])
        g.company_fcf=a.company_fcf
        g.deferred_revenue=a.deferred_revenue
        for mid,kind in ((a.company_fcf,'flow'),(a.deferred_revenue,'stock')):
            if mid is None:continue
            metric=g.mapping['metrics'].get(mid,{})
            if mid==a.deferred_revenue and metric.get('definition_id')!='deferred_revenue':
                raise ValueError('递延收入观察须引用已核递延收入余额定义')
            if mid==a.company_fcf and metric.get('definition_id')!='company.reported_fcf':
                raise ValueError('公司自报实际FCF须引用company.reported_fcf公司定义')
            if metric.get('kind')!=kind or metric.get('unit')!='money' or not metric.get('currency'):
                raise ValueError('公司附加展示须指定已映射的相应货币流量或余额：'+mid)
        g.read().normalize().calculate()
        from .worksheet import build
        table,series=build(g,scope=g.scope)
        if selection is None:
            from .display_rows import build as catalog
            pages,periods,native,modes=catalog(g,table,series,a.first,a.last)
            periods_by_mode={'period':periods,'ltm':periods,'yoy':periods,'ltm_yoy':periods,'native':native}
        else:
            from .selected_rows import build as catalog
            pages,periods,periods_by_mode=catalog(g,table,series,selection)
        from .display_rows import annotate_disclosures
        annotate_disclosures(pages, g.mapping, g.reader, g.cutoff)
        from .display_units import assign
        assign(table,pages,a.money_scale,units)
        g.review['statement_units']=units
        from .bridges import add as bridges
        g.review['amount_bridges']=bridges(table,series)
        from .audit import inspect
        g.review['arithmetic_and_references']=inspect(g,table,series)
        g.event('worksheet_calculated',cells=len(table.cells),series=len(series),pages=len(pages),
            arithmetic_failures=len(g.review['arithmetic_and_references']['arithmetic_failures']))
        if a.draft:
            a.draft.parent.mkdir(parents=True,exist_ok=True)
            payload=dict(format='finance_display_current_v2',company=a.company,cutoff=a.cutoff,
                basis_current_sha256=g.basis_current_sha256,
                configuration_sha256=g.current_pair['identities'],publication=g.reader.publication,
                display_name=g.reader.notes['subject']['name'],financial_review='not_certified',cells=table.cells,evidence=table.evidence,
                statement_units=units,request=dict(timezone=g.timezone,first=a.first,last=a.last,frequency=g.calendar.year_steps if g.calendar else None,company_fcf=a.company_fcf,deferred_revenue=a.deferred_revenue,modules=list(pages),**({'money_scale':a.money_scale} if a.money_scale else {})),pages=pages,periods=periods,
                periods_by_mode=periods_by_mode,
                series=[dict(metric=k[0],version=k[1],start=k[2],end=k[3],variant=k[4],reference=v) for k,v in series.items()],
                composition_conditions=g.composition.outputs,cash_conditions=g.cash)
            if selection is not None:
                from .selected_rows import coverage
                payload['request'].update(selection=selection,full_display=False,coverage=coverage(pages),
                    selected_period_ends=[p['end'] for p in periods] if g.calendar else [])
                if g.basis_current_sha256 is not None:
                    from .current import load
                    from .current_scope import preserve, rebuild_baseline, assert_rebuilt
                    path=g.project/'data/_derived/finance_display'/g.company/'current.json'
                    if a.rebuild_current:
                        previous=rebuild_baseline(path,g.basis_current_sha256)
                        payload['request']['rebuild_current']=True
                        assert_rebuilt(previous,payload)
                        g.review['rebuilt_current_sha256']=g.basis_current_sha256
                    else:
                        previous=load(path,g.basis_current_sha256)
                        payload=preserve(previous,payload)
                        g.review['retained_current_sha256']=g.basis_current_sha256
            from .current import validate as validate_current
            validate_current(payload)
            a.draft.write_bytes(config.encoded(payload))
        g.write_review(a.review)

if __name__=='__main__':main()
