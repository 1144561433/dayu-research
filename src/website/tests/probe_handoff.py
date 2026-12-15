"""Browser acceptance of protocol inputs and plan provenance, using no real runner."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from src.website.app import create_app
from src.website.auth import AuthStore
from src.website.tests.helpers import ScopeClient, fixture, register


SOURCE_REFERENCE = 'records/source_manifest/source.md'


class Broker(ScopeClient):
    def __init__(self, settings):
        super().__init__(settings)
        self.submitted = []
        self.jobs = []

    def call(self, method, **arguments):
        if method == 'company_scope':
            return super().call(method, **arguments)
        if method == 'activities':
            from src.website.activities import activities
            return activities(self.settings)
        if method == 'submit':
            self.submitted.append(arguments['payload'])
            return {'ok': True}
        if method == 'jobs':
            return self.jobs
        raise AssertionError('No real task/runner calls are allowed')


def plan_fixture(seed):
    example = seed['items'][0]
    items = []
    def add(identity, category, name, date, zone=None, time=None, status='待披露'):
        row = deepcopy(example)
        row.update(id='plan-' + str(len(items)), status=status, notes='具体目标见名称，证券仅为公司身份。')
        row['company'] = {'name': identity, 'directory': '1财报/' + identity,
                          'securities': [{'market': 'HK', 'ticker': '00700'}, {'market': 'US', 'ticker': 'EXAMPLE'}]}
        row['target'] = {'category': category, 'name': name}
        row['planned_release'] = {'date': date, 'time_text': time, 'timezone': zone}
        row['references'] = ['https://example.com/' + row['id'], SOURCE_REFERENCE, 'mailto:investor@example.com']
        items.append(row)
        return row
    add('日期未定公司', 'R', '港股业绩公告', None, status='待确认日期')
    add('多市场公司', 'R', '港股业绩公告', '2026-11-12', 'Asia/Hong_Kong', '16:00 HKT')
    add('多市场公司', 'event', '美股业绩发布活动', '2026-11-13', 'ET', 'after market close')
    add('同日公司', 'R', '季度业绩公告', '2026-11-14', 'ET', '盘后')
    add('同日公司', 'event', '業績發布活動', '2026-11-14', 'ET', '16:30')
    add('同日公司', 'R', '独立公告日期未定', None, status='待确认日期')
    add('配套公司', 'M', '财报电话会', '2026-11-15')
    add('配套公司', 'P', '业绩演示', '2026-11-15')
    add('已披露公司', 'R', '业绩公告', '2026-11-01', status='已披露待取得')
    add('同日公司', 'event', '2026Q3业绩发布电话会议', '2026-11-18')
    add('同日公司', 'event', 'Q3 earnings release conference call', '2026-11-19')
    add('同日公司', 'event', 'Q3 earnings release presentation', '2026-11-20')
    add('同日公司', 'event', 'Q3 earnings release filing', '2026-11-21')
    add('同日公司', 'event', 'Q3 earnings release call', '2026-11-22')
    add('同日公司', 'event', 'Q3 results announcement call', '2026-11-23')
    seed['items'] = items
    return seed


def run(page, broker, plan_path, seed, output, check):
    page.goto('http://127.0.0.1:8765/')
    page.locator('#content tbody tr').wait_for()
    dialog = page.locator('#run-dialog')
    prompt = dialog.locator('textarea')
    for label, key in (('下载财报', 'download'), ('译稿与季度总结', 'transcript'), ('梳理跨季度脉络', 'transcript_timeline')):
        page.locator('[data-page=stocks]').click()
        page.get_by_role('button', name=label, exact=True).click()
        identity = '公司：示例公司（US:EXAMPLE、HK:00700）'
        check('stock_row_' + key, prompt.input_value() == identity)
        dialog.get_by_role('button', name='提交任务', exact=True).click()
        page.get_by_role('columnheader', name='提交时间').wait_for()
        check('stock_row_submit_' + key, broker.submitted[-1]['prompt'] == identity and broker.submitted[-1]['protocol'] == key)
    register(broker.settings.root, '新增登记', ['未披露代码'])
    page.locator('[data-page=stocks]').click()
    row = page.locator('#content tbody tr').filter(has_text='新增登记')
    row.wait_for()
    check('new_registration_without_ticker_is_visible', page.locator('#content tbody tr').count() == 2)
    row.get_by_role('button', name='下载财报', exact=True).click()
    check('name_only_when_no_security_hint', prompt.input_value() == '公司：新增登记')
    dialog.get_by_role('button', name='取消', exact=True).click()
    page.locator('[data-page=jobs]').click()
    page.get_by_role('columnheader', name='提交时间').wait_for()
    # Every configured entry, including an added protocol, shares the same default contract.
    hints = {'download': ('资料类别', '媒体访谈', '股东大会', '指定场次'), 'transcript': ('双语译稿', '全中文发言保留原文'),
             'transcript_timeline': ('观察区间', '无需先做季度总结'),
             'extract': ('统一审核包', '入库需明确批准', '冻结记录'), 'qualitative': ('研究基准日', '信息截止日', '更新已有报告'), 'custom': None}
    for key, hint in hints.items():
        page.locator('#run-open').click()
        select = dialog.locator('select')
        select.select_option(key)
        check('protocol_' + key + '_requires_company_input', prompt.input_value() == '' and prompt.evaluate('(n)=>n.validity.valueMissing'))
        guide = dialog.locator('#run-protocol-note')
        check('protocol_' + key + '_guide', all(part in guide.inner_text() for part in hint) if hint else guide.is_hidden())
        user = '公司：示例公司\n期间：2022Q1 至2023Q4\n目标市场：HK\n仅补缺件；截止2024-01-31\n'
        prompt.fill(user)
        select.select_option('custom' if key != 'custom' else 'download')
        select.select_option(key)
        check('protocol_' + key + '_draft_retained', prompt.input_value() == user)
        check('input_priority_visible', all(text in dialog.inner_text() for text in ('只需填写公司名称或证券代码', '所选协议的默认输入', '你明确填写的要求优先')))
        dialog.get_by_role('button', name='提交任务', exact=True).click()
        page.get_by_role('columnheader', name='提交时间').wait_for()
        check('protocol_' + key + '_explicit_input_preserved', broker.submitted[-1]['prompt'] == user and broker.submitted[-1]['protocol'] == key)
    original = next(item for item in broker.submitted if item['protocol'] == 'transcript_timeline')
    broker.jobs = [{'id': original['id'], 'payload': original, 'status': 'finished', 'created': '2026-11-09T19:00:00+08:00'}]
    page.locator('#refresh').click()
    page.get_by_role('button', name='查看', exact=True).click()
    page.get_by_role('button', name='补充 / 继续', exact=True).click()
    check('continuation_guides_use_parent_inputs', '沿用原任务已核定的范围、信息截止和时区' in dialog.inner_text() and dialog.locator('#run-protocol-note').is_hidden())
    check('continuation_preserves_protocol', dialog.locator('select').is_disabled() and dialog.locator('select').input_value() == 'transcript_timeline')
    dialog.get_by_role('button', name='提交任务', exact=True).click()
    page.get_by_role('columnheader', name='提交时间').wait_for()
    check('continuation_submits_without_optional_inputs', broker.submitted[-1]['parent_id'] == original['id'] and broker.submitted[-1]['prompt'] == '继续原任务。补充说明：\n')
    page.locator('[data-page=activities]').click()
    activity = page.locator('.activities-table tbody tr')
    activity.first.wait_for()
    check('activity_reading_link_is_opaque',activity.locator('a').first.get_attribute('href').startswith('/activity-source/'))
    page.select_option('#activity-kind', label='临时股东大会')
    check('activity_type_filter', activity.count() == 0)
    page.select_option('#activity-kind', label='公开活动')
    page.select_option('#filter', label='缺篇')
    page.get_by_role('button',name='选择当前缺篇').click()
    page.get_by_role('button',name='制作所选（1）').click()
    check('activity_bound_selection',dialog.locator('select').input_value()=='activity' and
          dialog.locator('select').is_disabled() and '示例投资者大会' in dialog.inner_text())
    dialog.get_by_role('button',name='提交任务').click()
    page.get_by_role('columnheader',name='提交时间').wait_for()
    check('activity_request',broker.submitted[-1]['protocol']=='activity' and
          [s['event_id'] for s in broker.submitted[-1]['activities']]==['opaque:one'])
    page.locator('[data-page=plan]').click()
    rows = page.locator('.plan-table tbody tr')
    page.wait_for_function('()=>document.querySelectorAll(".plan-table tbody tr").length===3')
    check('calendar_scope_unchanged', rows.count() == 3 and rows.filter(has_text='配套公司').count() == 0 and rows.filter(has_text='已披露公司').count() == 0)
    for row in rows.all():
        row.locator('summary').click()
    unknown = rows.filter(has_text='日期未定公司')
    conflict = rows.filter(has_text='多市场公司')
    single = rows.filter(has_text='同日公司')
    check('unknown_has_sources', '日期待定' in unknown.inner_text() and unknown.locator('.plan-item a').count() == 2)
    check('conflict_not_collapsed_to_one_market_date', '日期待核实' in conflict.locator('.plan-date').inner_text() and conflict.locator('.plan-item').count() == 2)
    text = conflict.inner_text()
    check('conflict_original_dates_and_timezones', all(value in text for value in ['2026-11-12', '2026-11-13', '16:00 HKT', 'after market close', 'Asia/Hong_Kong', 'ET']))
    check('market_identity_and_stable_ids', all(value in text for value in ['HK:00700', 'US:EXAMPLE', 'plan-1', 'plan-2', '港股业绩公告', '美股业绩发布活动', '2026 Q3']))
    check('mixed_call_presentation_filing_event_names_excluded', all(value not in single.inner_text() for value in ['conference call', '发布电话会议', 'presentation', 'release filing', 'release call', 'announcement call']))
    check('same_date_one_row_all_three_items', '2026年11月14日' in single.inner_text() and single.locator('.plan-item').count() == 3 and single.locator('.plan-item a').count() == 6)
    check('all_http_and_local_sources_retained', conflict.locator('.plan-item a').count() == 4 and conflict.locator('.plan-item a[href^="/read?"]').count() == 2)
    check('unsupported_links_plain_text', page.locator('.plan-item a[href^="mailto:"]').count() == 0 and 'mailto:investor@example.com' in unknown.inner_text())
    check('no_derived_date_in_details', '日期未确认' in unknown.inner_text())
    page.screenshot(path=str(output / 'calendar-desktop.png'))
    for width in (390, 320):
        page.set_viewport_size({'width': width, 'height': 844})
        check('mobile_' + str(width) + '_details_no_overflow', page.locator('.plan-table').evaluate('(n)=>n.scrollWidth<=n.clientWidth') and page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
    page.locator('#search').fill('多市场公司')
    page.screenshot(path=str(output / 'calendar-mobile.png'))
    page.locator('#search').fill('')
    # Removal/invalid/missing are real dynamic-file changes, never stale in-memory data.
    plan_path.write_text(json.dumps({'updated_at': seed['updated_at'], 'items': []}))
    page.locator('#refresh').click()
    page.get_by_text('暂无待跟进的财报发布日期。', exact=True).wait_for()
    check('deleted_items_disappear_after_refresh', rows.count() == 0)
    for name, content in [('invalid', '{}'), ('missing', None)]:
        if content is None:
            plan_path.unlink()
        else:
            plan_path.write_text(content)
        page.locator('#refresh').click()
        if content is None:
            page.get_by_text('暂无待跟进的财报发布日期。', exact=True).wait_for()
            check('missing_default_plan_is_empty', rows.count() == 0)
            continue
        page.locator('#content .error').wait_for()
        check(name + '_is_error_not_empty', rows.count() == 0 and page.locator('#content .empty').count() == 0)
    plan_path.write_text(json.dumps(seed, ensure_ascii=False))
    page.locator('#refresh').click()
    page.wait_for_function('()=>document.querySelectorAll(".plan-table tbody tr").length===3')
    check('valid_file_recovers_without_restart', rows.count() == 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    records = []
    def check(name, value):
        records.append({'name': name, 'pass': bool(value)})
        assert value, name
    temp, settings = fixture()
    try:
        settings.data['execution']['protocols']['custom'] = {'name': '自定义合成协议', 'path': 'handbook/custom.md'}
        register(settings.root, identifiers=['NASDAQ: EXAMPLE', 'HKEX: 00700'])
        plan = settings.path('disclosure_plan')
        seed = plan_fixture(json.loads(plan.read_text()))
        plan.write_text(json.dumps(seed, ensure_ascii=False))
        reference = settings.root / SOURCE_REFERENCE
        reference.parent.mkdir(parents=True)
        reference.write_text('# 合成来源')
        before = hashlib.sha256(plan.read_bytes()).hexdigest()
        from src.website.tests.helpers import example_activity
        example_activity(settings.root)
        settings.data['execution']['provider']='synthetic'
        broker = Broker(settings)
        auth = AuthStore.initialize(settings.root / 'auth/auth.sqlite3', 'SYNTHETIC-ONLY')
        with TestClient(create_app(settings, auth, broker), base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000)) as client:
            assert client.post('/login', json={'username': 'user', 'password': 'SYNTHETIC-ONLY'}, headers={'Origin': 'http://127.0.0.1:8765'}).status_code == 200
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel='chrome', headless=True, args=['--no-proxy-server'])
                try:
                    page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    def request(route):
                        req = route.request
                        assert req.method == 'GET' or (req.method == 'POST' and req.url.endswith('/api/jobs'))
                        headers = {k: v for k, v in req.headers.items() if k.lower() in ('origin', 'content-type', 'x-csrf-token')}
                        response = client.request(req.method, req.url, content=req.post_data_buffer, headers=headers)
                        route.fulfill(status=response.status_code, headers={k: v for k, v in response.headers.items() if k not in ('content-length', 'content-encoding', 'set-cookie')}, body=response.content)
                    page.route('http://127.0.0.1:8765/**', request)
                    run(page, broker, plan, seed, args.output, check)
                    check('no_script_errors', not errors)
                    check('no_unexpected_task_calls', len(broker.submitted) == 11)
                finally:
                    browser.close()
        check('only_test_fixture_writes', hashlib.sha256(plan.read_bytes()).hexdigest() == before)
    finally:
        temp.cleanup()
    result = {'scope': 'synthetic temporary project; intercepted HTTP; no real Agent/download/scheduler calls', 'records': records, 'pass': all(x['pass'] for x in records)}
    (args.output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps({'checks': len(records), 'pass': result['pass']}))


if __name__ == '__main__':
    main()
