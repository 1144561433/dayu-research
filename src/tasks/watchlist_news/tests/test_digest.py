import copy
import json
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import sha, write, read
from digest import publish, regenerate, revised_events
import digest


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name) / 'run'
        self.output = Path(self.tmp.name) / 'output'
        (self.run / 'originals').mkdir(parents=True)
        self.output.mkdir()
        self.source = self.run / 'originals/article.txt'
        self.source.write_text('Original report: the product is launching, subject to approval.')
        self.audit = self.run / 'workpapers/audit.md'
        self.audit.parent.mkdir()
        self.audit.write_text('合成资料审核记录')
        self.companies = [dict(company_id='a', display_name='甲', enabled=True), dict(company_id='b', display_name='乙', enabled=True)]
        self.event = dict(company_id='a', event_id='EVENT-a', major=True, title='甲发布具体产品计划',
                          fact='媒体报道甲将推出产品，仍需取得批准。', investment_readthrough='可能扩展业务。', next_check='跟踪批准进度。',
                          source_url='https://example.org/article', source_headline='Original headline', source_document_id='TECH-ID',
                          source_provider='Fixture', published_at_raw='2026-10-25', text_path=str(self.source))
        self.ledger = self.run / 'workpapers/approved_ledger.json'
        write(self.ledger, [self.event])

    def revision(self):
        review = dict(approved=True, reviewed_at='2026-10-26T07:00:00+08:00', base_ledger_sha256=sha(self.ledger),
                      audit_path='workpapers/audit.md', events=[dict(company_id='a', event_id='EVENT-a', title='产品进入发布准备阶段',
                      fact='媒体报道，甲正在准备推出产品。推出计划仍以取得批准为条件。', investment_readthrough='可能扩展业务。', next_check='跟踪批准进度。',
                      evidence=[dict(path='originals/article.txt', sha256=sha(self.source), quote='the product is launching, subject to approval')])])
        path = self.run / 'workpapers/revision.json'
        write(path, review)
        return path

    def test_revision_cannot_replace_reviewed_source_with_new_hash(self):
        self.event.update(sources=[dict(text_path='originals/article.txt',
                                       text_sha256=sha(self.source), url='https://example.org/news')])
        write(self.ledger, [self.event])
        self.source.write_text(self.source.read_text() + ' changed')
        with self.assertRaisesRegex(ValueError, '哈希'):
            revised_events(self.run, [self.event], self.ledger, self.revision())

    def test_digest_contains_five_fields_and_omits_source_metadata_and_empty_company(self):
        publish(self.run, self.output, self.companies, {'a'}, '2026-10-25T20:00:00+08:00', {'a': 'completed', 'b': 'partial'}, self.audit, [self.event])
        text = (self.output / '自选股新闻汇总.md').read_text()
        for value in ('#### 甲发布具体产品计划', '**摘要：**', '**可能影响：**', '**后续关注：**', '[原文](<https://example.org/article>)'):
            self.assertIn(value, text)
        for value in ('TECH-ID', 'source_provider', '原页发表', '事件日期', '正文定位', '## 乙｜', 'summaries/', 'news/'):
            self.assertNotIn(value, text)
        self.assertEqual({p.name for p in self.output.iterdir()}, {'自选股新闻汇总.md'})

    def test_trace_is_hidden_but_limits_sources_and_review_mapping_remain(self):
        audit = self.run / 'workpapers/internal-->marker.md'
        cutoff = '2026-10-25T20:00:15.123456+08:00'
        publish(self.run, self.output, self.companies, {'a'}, cutoff, {'a': 'completed', 'b': 'partial'}, audit, [self.event])
        text = (self.output / '自选股新闻汇总.md').read_text()
        comments = re.findall(r'<!--(.*?)-->', text, flags=re.S)
        self.assertEqual(len(comments), 1)
        trace = json.loads(comments[0])
        self.assertEqual(trace['audit_path'], str(audit))
        self.assertEqual(trace['cutoff'], cutoff)
        visible = re.sub(r'<!--.*?-->', '', text, flags=re.S)
        for value in ('internal', 'workpapers', 'audit_path', cutoff):
            self.assertNotIn(value, visible)
        for value in ('2026年10月25日 20:00（UTC+08:00）', '部分自选公司的资料覆盖不完整', self.event['fact'], self.event['source_url']):
            self.assertIn(value, visible)
        rendered = BeautifulSoup(MarkdownIt('commonmark').render(text), 'html.parser')
        self.assertNotIn('audit_path', rendered.get_text())
        self.assertIn('部分自选公司的资料覆盖不完整', rendered.get_text())
        self.assertEqual([a['href'] for a in rendered.find_all('a')], [self.event['source_url']])

    def test_empty_news_keeps_scope_and_does_not_hide_incomplete_coverage(self):
        for statuses, expected in [
            ({'a': 'partial', 'b': 'partial'}, '0 家公司完成检索，2 家检索不完整'),
            ({'a': 'completed', 'b': 'partial'}, '1 家公司完成检索，1 家检索不完整'),
            ({'a': 'completed', 'b': 'completed'}, '在已覆盖的 2 家自选公司资料中'),
            ({}, '本轮没有启用的自选公司'),
        ]:
            with self.subTest(statuses=statuses):
                companies = self.companies if statuses else []
                publish(self.run, self.output, companies, set(), '2026-10-25T20:00:00+08:00', statuses, self.audit, [])
                text = (self.output / '自选股新闻汇总.md').read_text()
                visible = BeautifulSoup(MarkdownIt('commonmark').render(text), 'html.parser').get_text()
                self.assertIn(expected, visible)
                if 'partial' in statuses.values():
                    self.assertNotIn('在已覆盖的', visible)
                self.assertNotIn('## 甲', text)

    def test_revision_rejects_unapproved_wrong_source_quote_and_changed_event_scope(self):
        path = self.revision(); valid = read(path)
        bad_reviews = []
        bad = copy.deepcopy(valid); bad['approved'] = False; bad_reviews.append(bad)
        bad = copy.deepcopy(valid); bad['events'][0]['event_id'] = 'EXTRA'; bad_reviews.append(bad)
        bad = copy.deepcopy(valid); bad['events'][0]['evidence'][0]['quote'] = 'absent text'; bad_reviews.append(bad)
        other = self.run / 'originals/unrelated.txt'; other.write_text(self.source.read_text())
        bad = copy.deepcopy(valid); bad['events'][0]['evidence'][0]['path'] = 'originals/unrelated.txt'; bad_reviews.append(bad)
        for bad in bad_reviews:
            with self.subTest(bad=bad):
                write(path, bad)
                with self.assertRaises(ValueError): revised_events(self.run, [self.event], self.ledger, path)

    def test_migrated_legacy_absolute_sources_keep_ledger_identity(self):
        import common
        from schemas.persistent_paths import record_path

        root = Path(self.tmp.name).resolve()
        old = root / 'orch/news/runs/legacy'
        current = root / 'records/news/runs/legacy'
        current.parent.mkdir(parents=True)
        self.run.rename(current)
        self.run = current
        self.source = current / 'originals/article.txt'
        self.ledger = current / 'workpapers/approved_ledger.json'
        self.event['text_path'] = str(old / 'originals/article.txt')
        write(self.ledger, [self.event])
        write(current / 'originals/watchlist_input.json', {'companies': self.companies})
        write(current / 'run.json', dict(status='completed_with_gaps', cutoff='2026-10-25T20:00:00+08:00',
              output_dir=str(self.output), company_results={'a': {'status': 'completed'}, 'b': {'status': 'partial'}}))
        self.revision()
        ledger_before = self.ledger.read_bytes()
        physical = lambda path: record_path(path, root=root)
        with patch.object(common, 'record_path', physical), patch.object(digest, 'record_path', physical):
            regenerate(old, old / 'workpapers/revision.json')
            before = (self.output / '自选股新闻汇总.md').read_bytes()
            regenerate(old)
        self.assertEqual(self.ledger.read_bytes(), ledger_before)
        self.assertEqual((self.output / '自选股新闻汇总.md').read_bytes(), before)
        self.assertIn('产品进入发布准备阶段', before.decode())
        self.assertFalse((root / 'orch').exists())

    def test_approved_revision_is_pinned_and_regeneration_preserves_ledger_and_prior_digest(self):
        write(self.run / 'originals/watchlist_input.json', {'companies': self.companies})
        write(self.run / 'run.json', dict(status='completed_with_gaps', cutoff='2026-10-25T20:00:00+08:00', output_dir=str(self.output),
                                         company_results={'a': {'status': 'completed'}, 'b': {'status': 'partial'}}))
        old = self.output / '自选股新闻汇总.md'; old.write_text('previous digest')
        old_sha = sha(old); ledger_sha = sha(self.ledger); revision = self.revision()
        regenerate(self.run, revision)
        self.assertIn('产品进入发布准备阶段', old.read_text())
        self.assertEqual((self.run / 'workpapers/digest_revisions' / (old_sha + '.md')).read_text(), 'previous digest')
        digest_sha = sha(old); regenerate(self.run)
        self.assertEqual(sha(old), digest_sha)
        self.assertEqual(sha(self.ledger), ledger_sha)
        review = read(revision); review['events'][0]['fact'] += ' changed'; write(revision, review)
        with self.assertRaises(ValueError): regenerate(self.run)

    def test_revision_pointer_and_output_failures_resume_without_silent_reversion(self):
        write(self.run/'originals/watchlist_input.json', {'companies': self.companies})
        write(self.run/'run.json', dict(status='completed_with_gaps', cutoff='2026-10-25T20:00:00+08:00',
            output_dir=str(self.output), company_results={'a': {'status': 'completed'}, 'b': {'status': 'partial'}}))
        regenerate(self.run)
        target = self.output/'自选股新闻汇总.md'
        previous = target.read_bytes()
        revision = self.revision()
        original = digest.write
        def fail_pointer(path, value):
            if path.name == 'active_review.json':
                raise OSError('fictional pointer write failure')
            return original(path, value)
        with patch.object(digest, 'write', side_effect=fail_pointer), self.assertRaises(OSError):
            regenerate(self.run, revision)
        self.assertEqual(previous, target.read_bytes())
        with patch.object(digest, 'publish', side_effect=OSError('fictional output failure')), self.assertRaises(OSError):
            regenerate(self.run, revision)
        self.assertEqual(previous, target.read_bytes())
        self.assertTrue((self.run/'workpapers/digest_revisions/active_review.json').exists())
        regenerate(self.run)
        self.assertIn('产品进入发布准备阶段', target.read_text())
        current = target.read_bytes()
        regenerate(self.run)
        self.assertEqual(current, target.read_bytes())


if __name__ == '__main__':
    unittest.main()
