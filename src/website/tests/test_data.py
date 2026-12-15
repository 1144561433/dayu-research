import fcntl
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from src.website.data import Conflict, Repository, publish_new
from src.website.render import render_markdown
from src.website.tests.helpers import ScopeClient, fixture, register


class DataTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture()
        self.addCleanup(self.temp.cleanup)
        self.repo = Repository(self.settings, b'test-secret', ScopeClient(self.settings))

    def test_registry_refresh_and_optimistic_version(self):
        current = self.repo.watchlist()
        path = self.settings.path('watchlist')
        before = path.read_bytes()
        register(self.settings.root, '新登记', ['尚无证券提示'])
        with self.assertRaises(Conflict):
            self.repo.set_enabled('示例公司', False, current['version'])
        self.assertEqual(path.read_bytes(), before)
        rows = self.repo.watchlist()['value']['companies']
        self.assertEqual({c['company_id']: c['securities'] for c in rows},
                         {'新登记': [], '示例公司': [{'market': 'US', 'ticker': 'EXAMPLE'}]})
        self.assertNotIn('PRIVATE_', str(rows))

    def test_legacy_and_explicit_opt_outs_are_preserved(self):
        path = self.settings.path('watchlist')
        value = json.loads(path.read_text())
        old = value['companies'][0]
        old.update(enabled=False, display_name='旧名称')
        value['companies'].append(dict(company_id='legacy', display_name='未登记',
                                       securities=[dict(market='US', ticker='LEGACY')], enabled=True))
        value['disabled'] = ['未匹配', '示例公司', '另一家']
        path.write_text(json.dumps(value))
        register(self.settings.root, '另一家', ['HKEX: 1234'])
        current = self.repo.watchlist()
        self.assertEqual(current['value']['companies'], [])
        self.assertEqual(current['unmatched_count'], 1)
        self.repo.set_enabled('示例公司', True, current['version'])
        self.assertEqual([c['company_id'] for c in self.repo.watchlist()['value']['companies']], ['示例公司'])
        old['enabled'] = True
        value['disabled'].remove('示例公司')
        self.assertEqual(json.loads(path.read_text()), value)
        self.repo.set_enabled('示例公司', False, self.repo.watchlist()['version'])
        value['disabled'].append('示例公司')
        self.assertEqual(json.loads(path.read_text()), value)

    def test_disabled_only_exact_match_and_legacy_only_opt_out(self):
        path = self.settings.path('watchlist')
        value = json.loads(path.read_text())
        value['companies'][0]['enabled'] = False
        path.write_text(json.dumps(value))
        self.assertEqual(self.repo.watchlist()['value']['companies'], [])
        path.write_text(json.dumps({'disabled': ['示例']}))
        self.assertEqual(len(self.repo.watchlist()['value']['companies']), 1)
        self.repo.set_enabled('示例公司', False, self.repo.watchlist()['version'])
        self.assertEqual(json.loads(path.read_text()), {'disabled': ['示例', '示例公司']})

    def test_first_publish_never_exposes_a_hard_link_alias(self):
        company = {**self.repo.watchlist()['value']['companies'][0], 'enabled': False}
        path = self.settings.path('watchlist')
        path.unlink()
        version = self.repo.watchlist()['version']
        with patch('src.website.data.os.unlink', side_effect=OSError('interrupted cleanup')):
            self.repo.set_enabled('示例公司', False, version)
        self.assertEqual(self.repo.watchlist(False)['value']['companies'], [company])
        self.assertEqual(path.stat().st_nlink, 1)
        other = path.with_name('other')
        other.write_bytes(b'other writer')
        parent = os.open(path.parent, os.O_DIRECTORY)
        self.addCleanup(os.close, parent)
        with self.assertRaises(FileExistsError):
            publish_new(parent, other.name, path.name)
        self.assertEqual(self.repo.watchlist(False)['value']['companies'], [company])

    def test_timeline_versions_sort_numerically_for_the_same_period(self):
        directory = self.settings.root / 'output/transcript'
        for suffix in ('', '-v2', '-v10'):
            (directory / f'EXAMPLE-2026Q1-2026Q3-电话会说法脉络{suffix}.md').write_text('# example')
        docs = self.repo.documents('transcript', '示例公司')
        self.assertEqual([d['display']['revision'] for d in docs], [10, 2, 1])

    def test_invalid_settings_and_unresolved_legacy_fail_closed(self):
        path = self.settings.path('watchlist')
        value = json.loads(path.read_text())
        value['companies'][0].update(enabled=False, display_name='未知',
                                     securities=[dict(market='US', ticker='OTHER')])
        for raw in ('{"companies":[],"companies":[]}', json.dumps(value)):
            path.write_text(raw)
            with self.assertRaises(ValueError):
                self.repo.watchlist()
            self.assertEqual(path.read_text(), raw)

    def test_registry_cannot_be_a_web_or_document_root(self):
        from src.website.config import Settings
        for rel in ('records', 'records/companies', 'records/Companies/subdirectory'):
            data = dict(self.settings.data, linked_roots=[rel])
            with self.assertRaisesRegex(ValueError, '登记目录'):
                Settings(self.settings.root, data)
        with self.assertRaises(ValueError):
            self.repo.files.url('records/companies/示例公司.json')

    def test_web_paths_do_not_expose_local_settings(self):
        from src.website.config import Settings
        for section, key, value in [('transcript', 'linked_quarterly_directory', 'config'),
                                    ('watchlist', 'path', 'Config/SETTING.json'),
                                    ('disclosure_plan', 'path', 'config/setting.json')]:
            data = self.settings.data.copy()
            data[section] = {**data[section], key: value}
            with self.assertRaises(ValueError):
                Settings(self.settings.root, data)

    def test_missing_custom_watch_path_is_not_default(self):
        self.settings.data['watchlist']['path'] = 'config/missing-watch.json'
        with self.assertRaises(ValueError):
            self.repo.watchlist()

    def test_registry_rejects_invalid_or_redirected_input(self):
        path = register(self.settings.root)
        other = self.settings.root / 'private.json'
        path.rename(other)
        path.symlink_to(other)
        with self.assertRaises(ValueError):
            self.repo.watchlist()
        path.unlink()
        os.link(other, path)
        with self.assertRaises(ValueError):
            self.repo.watchlist()
        other.unlink()
        path.write_text('{"schema_version": "PRIVATE_VALUE"}')
        with self.assertRaises(ValueError) as error:
            self.repo.watchlist()
        self.assertNotIn('PRIVATE_', str(error.exception))

    def test_offline_scope_does_not_fall_back_to_legacy(self):
        with patch.object(self.repo.client, 'call', side_effect=ConnectionRefusedError):
            with self.assertRaisesRegex(ValueError, '启动器'):
                self.repo.watchlist()
            self.assertEqual(self.repo.documents('reports'), [])

    def test_contract_writer_is_excluded_through_atomic_replace(self):
        current = self.repo.watchlist()
        path = self.settings.path('watchlist')
        common_lock = path.parent / ('.' + path.name + '.lock')
        replace = os.replace
        checked = []

        def guarded_replace(*args, **kwargs):
            # Another contract-compliant writer must remain excluded even
            # after the website's final optimistic version check.
            with common_lock.open('a') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            checked.append(True)
            return replace(*args, **kwargs)

        with patch('src.website.data.os.replace', side_effect=guarded_replace):
            self.repo.set_enabled('示例公司', False, current['version'])
        self.assertEqual(checked, [True])
        self.assertEqual(self.repo.watchlist(False)['value']['companies'][0]['display_name'], '示例公司')
        with common_lock.open('a') as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_files_reject_traversal_symlinks_hardlinks_and_unsigned_paths(self):
        root = self.settings.root
        secret = root / 'private.txt'; secret.write_text('unapproved')
        alias = root / 'output/report/link.md'; alias.symlink_to(secret)
        with self.assertRaises(OSError): self.repo.files.read('output/report/link.md')
        import os
        os.link(secret, root / 'output/report/hard.md')
        with self.assertRaises(ValueError): self.repo.files.read('output/report/hard.md')
        for path in ('../private.txt', '/etc/passwd', 'output/../private.txt', 'config/setting.json', 'orch/website/requests/x.json'):
            with self.subTest(path=path), self.assertRaises(ValueError): self.repo.files.read(path)
        with self.assertRaises(ValueError): self.repo.files.verify('output/report/good.md', 'fake')

    def test_render_preserves_tables_hides_comments_and_blocks_active_urls(self):
        content = '# 标题\n\n<!-- SECRET TRACE -->\n\n<script>alert(1)</script>\n\n[季度](../transcript/季度总结/EXAMPLE-Q1.md)\n\n[bad](javascript:alert)\n\n![x](https://evil.invalid/pixel)\n\n| A | B |\n|---|---|\n| 1 | 2 |'
        html, headings = render_markdown(content, 'output/report/example.md', self.repo.files)
        self.assertNotIn('SECRET TRACE', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img', html)
        self.assertIn('/read?path=', html)
        self.assertIn('<table>', html)
        self.assertEqual(headings[0]['name'], '标题')

    def test_missing_is_not_invalid_unreadable_or_redirected(self):
        root = self.settings.root
        directory = root / "output/report"
        directory.rmdir()
        directory.symlink_to(root / "missing")
        with self.assertRaises((ValueError, OSError)):
            self.repo.documents("reports")
        directory.unlink()
        directory.write_text("not a directory")
        with self.assertRaises(OSError):
            self.repo.documents("reports")
        with patch.object(self.repo.files, "read", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.repo.plan()
        with patch.object(self.repo.config_files, "read", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.repo._config()
        self.settings.path("watchlist").write_text("{")
        with self.assertRaises(ValueError):
            self.repo.watchlist()

    def test_plan_invalid_is_distinct_from_empty_and_null_survives(self):
        path = self.settings.path('disclosure_plan')
        original = json.loads(path.read_text())
        original['items'][0]['planned_release']['date'] = None
        path.write_text(json.dumps(original))
        value = self.repo.plan()
        self.assertTrue(any(x['planned_release']['date'] is None for x in value['items']))
        path.write_text(json.dumps({'updated_at':'2026-10-26T08:00:00+08:00','items':[]}))
        self.assertEqual(self.repo.plan()['items'], [])
        path.write_text('{}')
        with self.assertRaises(ValueError): self.repo.plan()

    def test_company_mapping_uses_securities_and_refuses_ambiguous_prefix(self):
        path = self.settings.root / 'output/transcript/EXAMPLE-2026Q1-2026Q3-电话会说法脉络.md'
        path.write_text('# example')
        self.assertEqual(len(self.repo.documents('transcript', '示例公司')), 1)
        self.settings.data['transcript']['company_prefixes']['example'] = ['OTHER']
        self.assertEqual(len(self.repo.documents('transcript', '示例公司')), 0)
        self.assertEqual(self.repo.documents('reports', '示例公司'), [])

    def test_explicit_prefix_resolves_cross_market_ticker_collision(self):
        register(self.settings.root, '另一示例', ['NYSE: EXAMPLE'])
        (self.settings.root/'output/transcript/UNIQUE-2026Q1-2026Q3-电话会说法脉络.md').write_text('# example')
        with self.assertRaisesRegex(ValueError,'歧义'):self.repo.documents('transcript','示例公司')
        self.settings.data['transcript']['company_prefixes'] = {'example': ['UNIQUE']}
        self.assertEqual(len(self.repo.watchlist()['value']['companies']), 2)
        with self.assertRaisesRegex(ValueError, '歧义'):
            self.repo.documents('transcript', '示例公司')
        self.settings.data['transcript']['company_prefixes']={'示例公司':['UNIQUE'],'另一示例':['DIFFERENT']}
        self.assertEqual(len(self.repo.documents('transcript','示例公司')),1)

    def test_news_history_distinguishes_batches_in_latest_first_order(self):
        for batch in ('20261025T080000+0800','20261026T080000+0800'):
            path=self.settings.root/'output/news'/batch/'自选股新闻汇总.md'
            path.parent.mkdir();path.write_text('# 示例批次新闻')
        docs=self.repo.documents('news')
        self.assertEqual([doc['batch'] for doc in docs],['20261026T080000+0800','20261025T080000+0800'])
        self.assertNotEqual(docs[0]['url'],docs[1]['url'])

    def test_nested_explicit_prefixes_do_not_misattribute_company_documents(self):
        register(self.settings.root, '另一示例', ['NYSE: OTHER'])
        self.settings.data['transcript']['company_prefixes']={'示例公司':['EXAMPLE-US'],'另一示例':['EXAMPLE-US-ALT']}
        (self.settings.root/'output/transcript/EXAMPLE-US-ALT-2026Q1-2026Q3-电话会说法脉络.md').write_text('# belongs to other')
        with self.assertRaisesRegex(ValueError,'歧义'):self.repo.documents('transcript','示例公司')
