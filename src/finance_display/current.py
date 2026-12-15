"""Controlled current storage. Readback checks identity, never executes formulas."""
from hashlib import sha256
from pathlib import Path
from schemas.file_transactions import locked, write_bytes
from . import configuration as config
from .fixed_table import Table
from .reader import publication


def guard_outputs(outputs, source=None, project=None):
    """Disposable reports may not replace inputs, other outputs or controlled data."""
    used={str(Path(source).resolve()).casefold()} if source else set()
    roots={Path(project).resolve(),Path(__file__).resolve().parents[2]} if project else {Path(__file__).resolve().parents[2]}
    if source:
        roots.update(p.parent for p in Path(source).resolve().parents if p.name=='data')
    for output in outputs:
        if output is None:continue
        path=Path(output).resolve()
        if (str(path).casefold() in used or Path(output).is_symlink() or path.exists() and path.stat().st_nlink>1
                or any(path.is_relative_to(root) and path.relative_to(root).parts[:1] and
                       path.relative_to(root).parts[0].casefold() in ('data','config') for root in roots)):
            raise ValueError('产物路径与输入、其他产物或受控目录冲突')
        used.add(str(path).casefold())


def validate(value):
    if value.get('format')!='finance_display_current_v2':raise ValueError('Unsupported current format')
    publication.company_name(value['company'])
    table=Table();table.cells=value['cells'];table.evidence=value['evidence'];table.validate()
    seen=set()
    for row in value['series']:
        key=tuple(row.get(k) for k in ('metric','version','start','end','variant'))
        if key in seen:raise ValueError('Duplicate economic series')
        seen.add(key)
        if row['reference'] not in table.cells:raise ValueError('Unresolved series reference')
    for page,rows in value.get('pages',{}).items():
        for row in rows:
            for refs in row['values'].values():
                if any(ref not in table.cells for ref in refs.values()):raise ValueError('Unresolved display reference: '+page)
    request=value.get('request',{})
    if 'frequency' not in request:raise ValueError('缺已审核的公司披露频率')
    if 'selection' in request:
        from .current_scope import validate_selected
        validate_selected(value)
        if request.get('full_display') is False:
            if not value['periods'] or request['frequency'] not in (None,2,4):
                raise ValueError('精简结果缺实际期间或频率')
            if not request.get('modules') or set(request['modules'])!=set(value['pages']):
                raise ValueError('请求模块与结果不同')
            return value
    from .display_rows import PAGES
    if request['frequency'] not in (2,4) or not value['periods']:
        raise ValueError('缺实际披露频率或期间')
    if not request.get('modules') or set(request['modules']) != set(value['pages']):raise ValueError('请求模块与结果不同')
    if not set(PAGES)<=set(value['pages']):raise ValueError('完整展示缺必要模块')
    ends=set(request.get('full_period_ends',[p['end'] for p in value['periods']]))
    if not ends or not ends <= {p['end'] for p in value['periods']}:
        raise ValueError('完整展示覆盖日期无效')
    for page,expected_rows in (
        (PAGES[1],[(metric,version,'period') for metric in ('parent_net_margin','fcf_margin')
                   for version in ('reported','normalized')]+[(m,'reported','ltm') for m in ('book_roic','roic')]),
        (PAGES[2],[(m,'reported',view) for m in ('borrowed_cash','principal_paid','net_borrowing',
                            'dividend_parent_ratio','distribution_fcf_ratio') for view in ('period','ltm')]
                  +[(m+suffix,'reported','ltm') for n in (3,5) for m,suffix in (
                        ('borrowed_cash',f'_cumulative_{n}'),('principal_paid',f'_cumulative_{n}'),
                        ('net_borrowing',f'_cumulative_{n}'),('dividend_parent_ratio',f'_{n}'),
                        ('distribution_fcf_ratio',f'_{n}'))]
                  +[(f'capex_rate_cumulative_{n}',v,'ltm') for n in (3,5) for v in ('reported','normalized')])):
        by_id={(r['metric'],r['version']):r['values'] for r in value['pages'][page]}
        for metric,version,view in expected_rows:
            refs=by_id.get((metric,version),{}).get(view,{})
            if set(refs)!=ends or any(table.cells[r]['period'].get('end')!=end for end,r in refs.items()):
                raise ValueError(f'{page}缺对应实际日期的结果或原因：{metric}/{version}/{view}')
    rows={r['metric']:r for r in value['pages'][PAGES[0]]}
    expected={'net_debt':('period','yoy'),'research_tax_rate':('period','ltm')}
    if request.get('company_fcf'):expected[request['company_fcf']]=('period','yoy','ltm','ltm_yoy')
    if request.get('deferred_revenue'):
        for role in ('balance','increase','cfo','adjusted_cfo'):
            expected['deferred_observation_'+role]=('period','yoy') if role=='balance' else ('period','yoy','ltm','ltm_yoy')
    for metric,views in expected.items():
        for view in views:
            refs=rows.get(metric,{}).get('values',{}).get(view)
            if refs is None or set(refs)!=ends:raise ValueError('缺展示范围：'+metric+' '+view)
    net=rows['net_debt']['values']
    periods={p['end']:p for p in value['periods']}
    previous_by_slot={(p['fiscal_year'],p['slot']):p['end'] for p in periods.values()}
    for end in ends:
        root=net['period'][end];change=table.cells[net['yoy'][end]]
        if root!='net_debt|'+end or table.cells[root]['period'].get('end')!=end:
            raise ValueError('净债务余额须引用同一期末的DR-11结果')
        if change.get('reason')!='period_pending':
            prior=(change.get('comparison_period') or {}).get('end')
            legs=(change.get('calculation') or {}).get('operands',[])
            p=periods[end]
            expected_prior=previous_by_slot.get((p['fiscal_year']-1,p['slot']))
            if expected_prior and prior!=expected_prior:
                raise ValueError('净债务比较日期与上年同一财期末不符')
            if not prior or prior>=end or change['formula']!='growth' or legs!=[root,'net_debt|'+prior]:
                raise ValueError('净债务同比须直接引用两个已核算的净债务余额')
        balance_ends=[end]
        if change.get('reason')!='period_pending':balance_ends.append(prior)
        for balance_end in balance_ends:
            comp=table.cells['net_debt|'+balance_end]['calculation']
            book=['capital|'+role+'|balance|'+balance_end for role in ('book_borrowings_notes_leases','book_cash_equivalents')]
            if comp.get('operation')!='sum' or comp.get('weights')!=['1','-1'] or comp.get('operands')!=book:
                raise ValueError('净债务两端须用同一期末账面债务减账面现金及等价物')
        detail=table.cells[root].get('debt_comparisons',[])
        allowed=['research-net-debt|'+end,'capital|issuer_net_debt|balance|'+end]
        if detail not in (allowed[:1],allowed) or any(table.cells[r]['period'].get('end')!=end for r in detail):
            raise ValueError('净债务详情引用的口径或期末不符')
    rates=rows['research_tax_rate']['values']
    if rates['period']!=rates['ltm']:raise ValueError('同一期末研究税率引用不一致')
    if request.get('deferred_revenue'):
        cfo=next(r for r in value['pages'][PAGES[0]] if r['metric']=='cfo' and r['version']=='reported')
        if any(rows['deferred_observation_cfo']['values'][v]!=cfo['values'][v] for v in ('period','yoy','ltm','ltm_yoy')):
            raise ValueError('观察组经营现金流引用不一致')
    for page in PAGES[5:8]:
        for item in value['pages'][page]:
            if 'period' not in item['values'] or not item['values'].get('native'):raise ValueError('原表缺当期或原披露入口')
    return value


def load(path,expected_sha256):
    raw=Path(path).read_bytes()
    if sha256(raw).hexdigest()!=expected_sha256:raise ValueError('Current identity changed')
    value = config.loads(raw)
    if 'correction' in value:
        raise ValueError('当前结果待纠错，不能作为已审结果使用')
    return validate(value)


def mark_correction(project, company, expected_current, reason):
    """Invalidate the exact reviewed version while preserving its numbers and review."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('需要具体的纠错原因')
    target = Path(project).resolve() / 'data/_derived/finance_display' / publication.company_name(company) / 'current.json'
    if any(p.is_symlink() for p in (target, *target.parents)):
        raise ValueError('Symlink in result path')
    with locked(target):
        raw = target.read_bytes()
        observed = sha256(raw).hexdigest()
        value = config.loads(raw)
        marker = {'reviewed_sha256': expected_current, 'reason': reason.strip()}
        if value.get('correction') == marker:
            return dict(path=str(target), sha256=observed)
        if observed != expected_current or 'correction' in value:
            raise ValueError('Current changed concurrently')
        if value.get('company') != company or not isinstance(value.get('financial_review'), dict):
            raise ValueError('需要对应公司的已审结果')
        value['correction'] = marker
        updated = config.encoded(value)
        write_bytes(target, updated)
        if target.read_bytes() != updated:
            raise ValueError('纠错标记读回不一致')
        return dict(path=str(target), sha256=sha256(updated).hexdigest())


def has_evidence(value):
    if isinstance(value,str):return bool(value.strip())
    if isinstance(value,list):return any(map(has_evidence,value))
    if isinstance(value,dict):return any(map(has_evidence,value.values()))
    return False


def save(project,value,review,expected_current=None):
    """The review is bound to the exact candidate; unsuccessful checks cannot publish."""
    if 'correction' in value:
        raise ValueError('待纠错结果不能作为新的交审候选')
    project=Path(project).resolve();validate(value)
    if review.get('candidate_sha256')!=config.digest(value):raise ValueError('Review is for another candidate')
    for field in ('financial','coverage','forward','reverse'):
        check=review.get(field,{})
        evidence=check.get('evidence')
        if check.get('passed') is not True or not has_evidence(evidence):
            raise ValueError('Incomplete review: '+field)
    baseline = value.get('basis_current_sha256', review.get('basis_current_sha256'))
    if baseline != expected_current:
        raise ValueError('保存基线与本次候选或范围审核绑定的版本不同')
    company=publication.company_name(value['company'])
    target=project/'data/_derived/finance_display'/company/'current.json'
    if any(p.is_symlink() for p in [target,*target.parents] if p!=project.parent):raise ValueError('Symlink in result path')
    with config.configuration_lock(project/'config/finance_display',company) as configs:
        with locked(target):
            observed=sha256(target.read_bytes()).hexdigest() if target.exists() else None
            if observed!=expected_current:raise ValueError('Current changed concurrently')
            if observed is None and value.get('request',{}).get('rebuild_current'):
                raise ValueError('精简重建缺少已核已有current基线')
            if observed is not None:
                from .current_scope import assert_preserved, rebuild_baseline, assert_rebuilt, assert_coverage
                if 'selection' not in value['request']:
                    previous = rebuild_baseline(target, observed)
                    if previous['company'] != company or not isinstance(previous.get('financial_review'), dict):
                        raise ValueError('已有结果身份或审核依据不符')
                    assert_coverage(previous, value, review['coverage'].get('replacement_ref'))
                elif value['request'].get('rebuild_current') is True:
                    assert_rebuilt(rebuild_baseline(target,observed),value)
                else:
                    assert_preserved(load(target,observed),value)
            for kind,path in configs.items():
                expected=value['configuration_sha256'][kind]
                if expected is None and not (kind=='normalization' and value['request'].get('full_display') is False
                                             and config.reported_only(value['request'].get('selection'))):
                    raise ValueError('缺少本次计算需要的配置')
                if config.file_identity(path)!=expected:raise ValueError('Configuration changed')
            saved={**value,'financial_review':review}
            raw=config.encoded(saved)
            with locked(publication.publication_path(project/'data',company)):
                actual=publication.verify(project/'data',company)
                if actual!=value['publication']:raise ValueError('Publication changed')
                write_bytes(target,raw)
                result=load(target,sha256(raw).hexdigest())
                if result!=saved:raise ValueError('Readback content differs')
    return dict(path=str(target),sha256=sha256(raw).hexdigest())
