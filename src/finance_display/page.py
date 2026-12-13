"""Offline display of the saved worksheet; no financial formulas in the page."""
import base64
import gzip
import json
from pathlib import Path
from .current import load, guard_outputs
from .configuration import digest, loads
from .fixed_table import Table
from .selected_rows import PAGE, coverage


def render(current_path,current_sha256,output,*,all_saved=False,modules=None):
    guard_outputs([output],current_path)
    value=load(current_path,current_sha256)
    if not isinstance(value.get('financial_review'),dict):raise ValueError('Current is not reviewed')
    if all_saved and modules:
        raise ValueError('完整范围与指定模块不能同时使用')
    if not all_saved:
        value = _delivery(value, modules)
    value['current_sha256'] = current_sha256
    return _write(value,output)


def _delivery(value, modules):
    """Select authorized output rows without changing the saved worksheet."""
    request = value['request']
    if modules:
        if set(modules) - value['pages'].keys():
            raise ValueError('指定模块不在当前结果中')
        dates = {mode:{p['end'] for p in columns} for mode,columns in value['periods_by_mode'].items()}
        dates['native_yoy'] = dates.get('native', set())
        def visible_row(row):
            views = {v:{end:k for end,k in refs.items() if end in dates[v]}
                     for v,refs in row['values'].items()}
            return {**row, 'values':views}
        pages = {name: [visible_row(r) for r in value['pages'][name]] for name in modules}
    elif 'selection' in request:
        rows = {(r['metric'], r['version']): r for r in value['pages'][PAGE]}
        pages = {PAGE: []}
        for item in request['selection']['targets']:
            row = rows[item['metric'], item['version']]
            views = {v: {end: row['values'][v][end] for end in
                         ([value['cutoff']] if v == 'point' else request['selected_period_ends'])}
                     for v in item['views']}
            formats = {v: f for v, f in row.get('view_formats', {}).items() if v in views}
            pages[PAGE].append({**row, 'values': views, 'view_formats': formats})
    else:
        return value
    table = Table()
    table.cells, table.evidence = value['cells'], value['evidence']
    # Statement rows can carry both the original and a later restatement.
    # Their names and period ends may match, but their row IDs are distinct.
    roots = set()
    by_mode = {}
    for rows in pages.values():
        for row in rows:
            for view, refs in row['values'].items():
                roots.update(refs.values())
                by_mode.setdefault('native' if view == 'native_yoy' else view, set()).update(refs)
    keys = table.reachable(roots)
    cells = {k: c for k, c in table.cells.items() if k in keys}
    evidence = {key: table.evidence[key] for c in cells.values()
                for key in c.get('sources', []) + c.get('notes', [])}
    periods = {mode: [p for p in value['periods_by_mode'].get(mode, []) if p['end'] in ends]
               for mode, ends in by_mode.items()}
    if 'native' in periods:
        periods['native'].sort(key=lambda p: (p['date'], p['end']))
    primary = next((periods[v] for v in ('period','ltm','yoy','ltm_yoy','point','native') if periods.get(v)), [])
    scope = {**request, 'modules':list(pages), 'full_display':False}
    if modules:
        for field in ('selection', 'selected_period_ends', 'coverage'):
            scope.pop(field, None)
    else:
        scope['coverage'] = coverage(pages)
    scope.pop('full_period_ends', None)
    if primary:
        scope.update(first=primary[0]['label'], last=primary[-1]['label'])
    # Review and publication records can describe other approved work.
    # Retain their identities, not unrestricted prose from the whole company.
    review = value['financial_review']
    if isinstance(review, dict):
        review = dict(candidate_sha256=review['candidate_sha256'], review_sha256=digest(review),
                      passed={k:review[k]['passed'] for k in ('financial','coverage','forward','reverse')})
    return {**{k:value[k] for k in ('format','company','cutoff','display_name','configuration_sha256','statement_units')},
            'financial_review':review, 'publication':{'transaction_id':value['publication']['transaction_id']},
            'pages':pages, 'request':scope, 'periods':primary, 'periods_by_mode':periods,
            'cells':cells, 'evidence':evidence,
            'series':[r for r in value['series'] if r['reference'] in keys]}

def preview(candidate_path,output):
    guard_outputs([output],candidate_path)
    value=loads(Path(candidate_path).read_bytes())
    if value.get('financial_review')!='not_certified':raise ValueError('Preview requires an explicitly unapproved draft')
    return _write(value,output)

def _write(value,output):
    payload=base64.b64encode(gzip.compress(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())).decode()
    template=Path(__file__).with_name('worksheet.html').read_text()
    target=Path(output);target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(template.replace('__PAYLOAD__',payload),encoding='utf-8')
    return target
