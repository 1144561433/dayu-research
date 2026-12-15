from pathlib import Path
import re
import unittest
from fastapi.testclient import TestClient

from src.website.app import create_app
from src.website.auth import AuthStore
from src.website.tests.helpers import ScopeClient, fixture, register


class FakeA(ScopeClient):
    def __init__(self, settings):
        super().__init__(settings)
        self.calls = []
    def call(self, method, **arguments):
        if method == 'company_scope':
            return super().call(method, **arguments)
        self.calls.append((method, arguments))
        return [] if method == 'jobs' else {'ok': True}


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture(); self.addCleanup(self.temp.cleanup)
        self.broker = FakeA(self.settings)
        self.client = TestClient(create_app(self.settings, AuthStore.initialize(self.settings.root/'auth/auth.sqlite3', 'local-secret'), self.broker), base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(self.client.close)
        self.origin = {'Origin': 'http://127.0.0.1:8765'}

    def login(self):
        response = self.client.post('/login', json={'username':'user','password':'local-secret'}, headers=self.origin)
        self.assertEqual(response.status_code, 200)
        self.assertIn('HttpOnly', response.headers['set-cookie'])
        self.csrf = re.search(r'name="csrf-token" content="([^"]+)"', self.client.get('/').text)[1]

    def test_password_forms_use_post_before_scripts_load(self):
        self.assertIn('<form id="login-form" method="post">', self.client.get('/login').text)
        self.login()
        self.assertIn('<form id="password-form" method="post">', self.client.get('/').text)

    def test_login_host_origin_csrf_and_file_capability(self):
        self.assertEqual(self.client.get('/api/companies').status_code, 401)
        self.assertEqual(self.client.get('/',headers={'Host':'evil.invalid'}).status_code,403)
        self.assertEqual(self.client.post('/login',json={'username':'user','password':'local-secret'},headers={'Origin':'https://evil.invalid'}).status_code,403)
        self.login()
        self.assertEqual(self.client.post('/api/jobs',json={},headers=self.origin).status_code,403)
        self.assertEqual(self.client.post('/api/jobs',json={},headers={'Origin':'https://evil.invalid','X-CSRF-Token':self.csrf}).status_code,403)
        self.assertEqual(self.client.get('/read',params={'path':'config/setting.json','sig':'fake'}).status_code,400)
        self.assertIn("frame-ancestors 'none'",self.client.get('/').headers['content-security-policy'])

    def test_authenticated_toggle_and_rejected_identity_change(self):
        self.login()
        value = self.client.get('/api/companies').json()
        self.assertNotIn('PRIVATE_', str(value))
        self.assertNotIn('disabled_ids', value)
        self.assertTrue(value['editable'])
        headers = {**self.origin, 'X-CSRF-Token': self.csrf}
        body = dict(name='示例公司', enabled=False, version=value['version'])
        for invalid in ({**body, 'company': {}}, {**body, 'enabled': 0}, {**body, 'name': '非登记'}):
            self.assertEqual(self.client.post('/api/companies', json=invalid, headers=headers).status_code, 400)
        self.assertEqual(self.client.post('/api/companies', json=body, headers=headers).status_code, 200)
        self.assertEqual(self.client.get('/api/companies').json()['value']['companies'], [])
        disabled = self.client.get('/api/companies?enabled=false').json()
        self.assertFalse(disabled['value']['companies'][0]['enabled'])
        self.assertEqual(self.client.post('/api/companies', json=body, headers=headers).status_code, 409)
        self.assertEqual(self.client.get('/api/plan').status_code,200)
        self.assertEqual(self.client.get('/api/jobs').json(),[])

    def test_signed_recording_from_quarter_and_byte_ranges(self):
        from html import unescape
        self.login()
        root = self.settings.root
        quarter = root/'output/transcript/EXAMPLE/EXAMPLE-Q1.md'
        quarter.parent.mkdir(exist_ok=True)
        (root/'output/report/example.md').write_text('[季度](../transcript/EXAMPLE/EXAMPLE-Q1.md)')
        quarter.write_text('[会议录音](../../../1财报/示例/留存.m4a)')
        recording = root/'1财报/示例/留存.m4a'
        recording.parent.mkdir(parents=True, exist_ok=True)
        content = b'0123456789' * 7000
        recording.write_bytes(content)
        url = self.client.get('/api/documents/reports').json()[0]['url']
        for _ in range(2):
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200)
            url = unescape(re.search(r'href="(/read\?[^"]+)"', page.text)[1])
        result = self.client.get(url)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers['content-type'], 'audio/mp4')
        self.assertEqual(result.headers['content-disposition'], 'inline')
        self.assertEqual(result.content, content)
        for span, start, end in [('0-1', 0, 2), ('42-', 42, 70000), ('-10', 69990, 70000),
                                 ('69998-90000', 69998, 70000)]:
            result = self.client.get(url, headers={'Range': 'bytes=' + span})
            self.assertEqual(result.status_code, 206)
            self.assertEqual(result.headers['content-range'], f'bytes {start}-{end-1}/70000')
            self.assertEqual(result.content, content[start:end])
        for span in ('70000-', '-0', '9-4'):
            result = self.client.get(url, headers={'Range': 'bytes=' + span})
            self.assertEqual(result.status_code, 416)
            self.assertEqual(result.headers['content-range'], 'bytes */70000')
        self.assertEqual(self.client.get(url + 'x').status_code, 400)
        recording.unlink()
        recording.symlink_to(quarter)
        self.assertEqual(self.client.get(url).status_code, 400)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(url, follow_redirects=False).status_code, 303)

    def test_recordings_only_under_financial_sources(self):
        from html import unescape
        self.login()
        root = self.settings.root
        (root/'1财报').mkdir(exist_ok=True)
        (root/'1财报/meeting.mp3').write_bytes(b'ID3')
        (root/'output/report/meeting.m4a').write_bytes(b'other')
        (root/'output/report/example.md').write_text('[留存版](../../1财报/meeting.mp3)\n\n[其他](meeting.m4a)')
        page = self.client.get(self.client.get('/api/documents/reports').json()[0]['url'])
        source, other = re.findall(r'href="(/read\?[^"]+)"', page.text)
        result = self.client.get(unescape(source))
        self.assertEqual(result.headers['content-type'], 'audio/mpeg')
        self.assertEqual(result.content, b'ID3')
        self.assertEqual(self.client.get(unescape(other)).status_code, 400)

    def test_real_report_render_and_quarter_link_access(self):
        self.login();root=self.settings.root
        (root/'output/report/example.md').write_text('# Report\n\n[quarter](../transcript/季度总结/EXAMPLE-Q1.md)\n\n<!-- TRACE_SHOULD_STAY_HIDDEN -->')
        (root/'output/transcript/季度总结/EXAMPLE-Q1.md').write_text('# Quarter')
        docs=self.client.get('/api/documents/reports').json()
        response=self.client.get(docs[0]['url']);self.assertEqual(response.status_code,200)
        self.assertNotIn('TRACE_SHOULD_STAY_HIDDEN',response.text)
        from html import unescape
        quarter=re.search(r'href="(/read\?[^\"]+)"',response.text)[1]
        self.assertIn('Quarter',self.client.get(unescape(quarter)).text)

    def test_reader_uses_same_display_metadata_and_company_only_news_toc(self):
        from bs4 import BeautifulSoup
        self.login()
        path = self.settings.root / 'output/news/20261103T200133+0800/自选股新闻汇总.md'
        path.parent.mkdir()
        path.write_text('# 自选股新闻\n\n截至 2026年11月03日 20:01（UTC+08:00）\n\n本期收录 **2 家公司** 的相关新闻。\n\n> 阅读范围：覆盖不完整，未列出不代表无新闻。\n\n## 示例｜新闻摘要\n\n### 重大事项及相关报道\n\n[公司](#示例-新闻摘要)\n\n## 另一示例\n\n### 其他投资相关新闻')
        doc = self.client.get('/api/documents/news').json()[0]
        soup = BeautifulSoup(self.client.get(doc['url']).text, 'html.parser')
        self.assertEqual(soup.select_one('.document-heading h1').get_text(), doc['display']['title'])
        self.assertEqual(soup.select_one('.document-heading .document-subtitle').get_text(), doc['display']['subtitle'])
        self.assertEqual([node.get_text() for node in soup.select('.toc a')], ['示例', '另一示例'])
        self.assertIsNotNone(soup.find(id='自选股新闻'))
        for link in soup.select('.toc a'):
            self.assertIsNotNone(soup.find(id=link['href'][1:]))
        self.assertIn('覆盖不完整', soup.select_one('.prose').get_text())
        self.assertIn('重大事项及相关报道', soup.select_one('.prose').get_text())
        self.assertEqual(len(soup.select('.reader h1')), 1)

    def test_metadata_html_is_escaped_and_schemes_still_filtered(self):
        self.login()
        path = self.settings.root / 'output/report/X-公司定性分析-20261103.md'
        path.write_text('# <img src=x onerror=alert(1)>公司定性分析\n\n[unsafe](javascript:alert(1))')
        doc = self.client.get('/api/documents/reports').json()[0]
        response = self.client.get(doc['url'])
        self.assertNotIn('<img', response.text)
        self.assertNotIn('href="javascript:', response.text)

    def test_title_beyond_metadata_window_is_preserved_in_original_body(self):
        self.login()
        path = self.settings.root / 'output/report/long.md'
        path.write_text('<!--' + 'x' * 20000 + '-->\n\n# 原文较晚出现的标题\n\n正文保留。')
        doc = self.client.get('/api/documents/reports').json()[0]
        self.assertIsNone(doc['display']['source_title'])
        self.assertIn('<h1 id="原文较晚出现的标题">', self.client.get(doc['url']).text)

    def test_ordinary_documents_keep_filename_title_and_original_first_heading(self):
        from bs4 import BeautifulSoup
        self.login()
        (self.settings.root / 'output/report/plain.md').write_text('# 原文标题\n\n原文保持。')
        doc = self.client.get('/api/documents/reports').json()[0]
        self.assertEqual(doc['display']['title'], 'plain')
        soup = BeautifulSoup(self.client.get(doc['url']).text, 'html.parser')
        self.assertEqual(soup.select_one('.document-heading h1').get_text(), 'plain')
        self.assertIsNotNone(soup.select_one('.prose h1'))

    def test_first_use_requires_registry_and_only_creates_watchlist_on_disable(self):
        import shutil
        self.login()
        root = self.settings.root
        watch = self.settings.path("watchlist")
        company = self.client.get('/api/companies').json()['value']['companies'][0]
        watch.unlink()
        for folder in ('output', 'records'):
            shutil.rmtree(root / folder)
        response = self.client.get('/api/companies')
        self.assertEqual(response.status_code, 400)
        plan = self.client.get('/api/plan').json()
        self.assertEqual(plan['items'], [])
        self.assertIsNone(plan['updated_at'])
        for kind in ('news', 'reports', 'transcript'):
            self.assertEqual(self.client.get('/api/documents/' + kind).json(), [])
        self.assertEqual(self.client.get('/api/documents/transcript?company=unknown').status_code, 400)
        self.assertFalse(any(p.exists() for p in (watch, root/'records', root/'output')))
        register(root)
        current = self.client.get('/api/companies').json()
        self.assertEqual(current['value']['companies'], [company])
        self.assertFalse(watch.exists())
        body = dict(name='示例公司', enabled=False, version=current['version'])
        headers = {**self.origin, 'X-CSRF-Token': self.csrf}
        result = self.client.post('/api/companies', json=body, headers=headers)
        self.assertEqual(result.status_code, 200, result.text)
        import json
        self.assertEqual(json.loads(watch.read_text()), {'disabled': ['示例公司']})

    def test_custom_config_paths_plan_links_and_dynamic_refresh_without_source_writes(self):
        import json
        from src.website.config import Settings
        root=self.settings.root
        original=self.settings.path('disclosure_plan').read_bytes()
        custom=root/'orch/data/custom-plan.json';custom.write_bytes(original)
        self.settings.data['disclosure_plan']['path']='orch/data/custom-plan.json'
        self.settings.data['watchlist']['path']='config/custom-watch.json'
        (root/'config/custom-watch.json').write_bytes(self.settings.path('watchlist').with_name('watchlist.json').read_bytes())
        config=root/'config/custom-website.json';config.write_text(json.dumps(self.settings.data))
        settings=Settings.load(root,config)
        with TestClient(create_app(settings,AuthStore(root/'auth/auth.sqlite3'),self.broker),base_url='http://127.0.0.1:8765',client=('127.0.0.1',50000)) as client:
            self.assertEqual(client.post('/login',json={'username':'user','password':'local-secret'},headers=self.origin).status_code,200)
            plan=json.loads(original);item=plan['items'][0]
            item['company']['securities']=[{'market':'HK','ticker':'00700'}]
            item['planned_release']['date']=None
            item['references']=['mailto:investor@example.com','javascript:alert(1)','https://example.com/official','orch/workpapers/source.md']
            custom.write_text(json.dumps(plan));before=custom.read_bytes()
            data=client.get('/api/plan').json()
            self.assertIsNone(data['items'][0]['planned_release']['date'])
            self.assertEqual(data['items'][0]['company']['securities'][0]['ticker'],'00700')
            self.assertEqual([ref['url'] for ref in data['items'][0]['links'][:3]],[None,None,'https://example.com/official'])
            self.assertTrue(data['items'][0]['links'][3]['url'].startswith('/read?'))
            listing=client.get('/api/companies').json()
            self.assertEqual(listing['value']['companies'][0]['company_id'],'示例公司')
            self.assertFalse(listing['editable'])
            csrf=re.search(r'name="csrf-token" content="([^"]+)"',client.get('/').text)[1]
            response=client.post('/api/companies',json=dict(name='示例公司',enabled=False,version=listing['version']),
                                 headers={**self.origin,'X-CSRF-Token':csrf})
            self.assertEqual(response.status_code,400)
            self.assertIn('只读',response.json()['error'])
            self.assertEqual((root/'config/custom-watch.json').read_bytes(),(root/'config/watchlist.json').read_bytes())
            self.assertFalse((root/'config/.custom-watch.json.lock').exists())
            self.assertEqual(custom.read_bytes(),before)
            plan['items']=[];custom.write_text(json.dumps(plan))
            self.assertEqual(client.get('/api/plan').json()['items'],[])
            custom.write_text('{}');self.assertEqual(client.get('/api/plan').status_code,400)
            custom.write_text('{"items":[],"items":[]}');self.assertIn('重复键',client.get('/api/plan').json()['error'])
            custom.unlink();self.assertEqual(client.get('/api/plan').status_code,400)
            custom.write_bytes(original);self.assertEqual(len(client.get('/api/plan').json()['items']),1)
        self.assertEqual((root/'records/disclosure/财报披露计划.json').read_bytes(),original)
