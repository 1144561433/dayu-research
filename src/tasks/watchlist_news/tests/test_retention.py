import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run as task
from fixture_scope import fixture_init
from common import read, write
from retention import release_cache


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.run = self.root / 'records/news/runs/R'
        self.cache = self.root / 'orch/news/cache/R'
        (self.run / 'originals').mkdir(parents=True)
        (self.run / 'workpapers').mkdir()
        self.audit = self.run / 'workpapers/audit.md'
        self.audit.write_text('Synthetic audit; no real research.')
        self.review = {'audit_path': 'workpapers/audit.md', 'events': []}

    def test_markdown_reference_titles_encoded_paths_and_images_remain_evidence(self):
        self.audit.write_text('[evidence][ref]\n\n[ref]: ../originals/a%20b.txt "citation"\n\n'
                              '![page](../originals/p.png "page")')
        for name in ('a b.txt', 'p.png', 'discard.txt'):
            (self.run / 'originals' / name).write_text('fixture')
        release_cache(self.run, self.review, self.cache)
        for name in ('a b.txt', 'p.png'):
            self.assertTrue((self.run / 'originals' / name).is_file())
        self.assertTrue((self.cache / 'originals/discard.txt').is_file())

    def test_adopted_audit_chain_and_audio_survive_repeat_cleanup(self):
        (self.run / 'originals/adopted.txt').write_text('adopted')
        (self.run / 'originals/coverage.txt').write_text('coverage evidence')
        (self.run / 'originals/cache.txt').write_text('discovery')
        (self.run / 'originals/hearing.mp3').write_bytes(b'synthetic audio')
        (self.run / 'workpapers/check.md').write_text('[coverage](../originals/coverage.txt)')
        self.audit.write_text('[check](check.md)')
        self.review['events'] = [{'sources': [{'path': 'originals/adopted.txt'}]}]
        write(self.run / 'workpapers/review.json', self.review)
        before = (self.run / 'workpapers/review.json').read_bytes()
        for _ in range(2):
            release_cache(self.run, self.review, self.cache)
        for name in ('adopted.txt', 'coverage.txt', 'hearing.mp3'):
            self.assertTrue((self.run / 'originals' / name).is_file())
        self.assertFalse((self.run / 'originals/cache.txt').exists())
        self.assertEqual((self.cache / 'originals/cache.txt').read_text(), 'discovery')
        self.assertEqual((self.run / 'workpapers/review.json').read_bytes(), before)

    def test_folded_audit_and_cited_capture_keep_only_their_evidence(self):
        self.audit.write_text('[查源][1]\n\n<details><summary>原件</summary>\n'
                              '[1]: ../originals/coverage.txt\n'
                              '[核对](review_packet/test/CAP-example.json)\n</details>')
        detail = self.run/'workpapers/review_packet/test/CAP-example.json'
        files = {'body_path':'workpapers/extracted/text.txt', 'original_body_path':'originals/article.txt',
                 'numbered_body_path':'workpapers/review_packet/test/CAP-example.lines.txt'}
        write(detail, dict(capture_id='CAP-example', **files))
        adopted = ['originals/coverage.txt', *files.values()]
        for name in [*adopted, 'originals/unused.txt']:
            (self.run/name).parent.mkdir(parents=True, exist_ok=True)
            (self.run/name).write_text('synthetic')
        release_cache(self.run, self.review, self.cache)
        self.assertTrue(detail.exists())
        self.assertEqual([name for name in adopted if not (self.run/name).exists()], [])
        self.assertTrue((self.cache/'originals/unused.txt').exists())

    def test_missing_or_escaping_audit_does_not_release_evidence(self):
        source = self.run / 'originals/coverage.txt'
        source.write_text('evidence')
        for review in (None, {}, {'audit_path': 'workpapers/missing.md'},
                       {'audit_path': '../../outside.md'}):
            with self.subTest(review=review), self.assertRaises(ValueError):
                release_cache(self.run, review, self.cache)
            self.assertTrue(source.exists())
            self.assertFalse(self.cache.exists())

    def test_finalized_review_missing_or_changed_blocks_cleanup(self):
        review_path = self.run / 'workpapers/review.json'
        write(review_path, self.review)
        original = review_path.read_bytes()
        write(self.run / 'run.json', {'asset_contract': 1, 'status': 'finalized',
              'review_sha256': hashlib.sha256(original).hexdigest()})
        source = self.run / 'originals/coverage.txt'
        source.write_text('evidence')
        with patch.object(task, 'ROOT', self.root):
            for content in (None, b'{}'):
                if content is None:
                    review_path.unlink()
                else:
                    review_path.write_bytes(content)
                with self.assertRaises(ValueError):
                    task._release_delivered_cache(self.run)
                self.assertTrue(source.exists())
                self.assertFalse(self.cache.exists())

    def test_cache_collision_keeps_both_original_versions(self):
        source = self.run / 'originals/cache.txt'
        source.write_text('new bytes')
        destination = self.cache / 'originals/cache.txt'
        destination.parent.mkdir(parents=True)
        destination.write_text('existing bytes')
        with self.assertRaisesRegex(ValueError, 'different bytes'):
            release_cache(self.run, self.review, self.cache)
        self.assertEqual(source.read_text(), 'new bytes')
        self.assertEqual(destination.read_text(), 'existing bytes')

    def test_cli_finishes_stage_log_before_cleanup_and_reentry_is_read_only(self):
        # Exercise the actual CLI lifecycle at its canonical records root.
        self.root = self.root / 'clean-project'  # No previous run from the retention-only fixture.
        watchlist, sources, media = (self.root / name for name in ('watchlist.json', 'sources.json', 'media.json'))
        write(watchlist, {'companies': []})
        write(sources, {})
        write(media, {'version': 1, 'sources': []})
        cutoff = '2026-11-27T08:00:00+08:00'
        run = fixture_init(self.root / 'records/news', watchlist, sources, cutoff, [cutoff],
                              'Asia/Shanghai', self.root / 'output/news', media_sources=media)
        review = read(run / 'workpapers/review.json')
        review.update(approved=True, reviewed_at=cutoff)
        (run / 'workpapers/audit.md').write_text('[coverage](../originals/coverage.txt)')
        (run / 'originals/coverage.txt').write_text('Synthetic no-news coverage evidence')
        (run / 'originals/cache.txt').write_text('Discardable synthetic discovery')
        write(run / 'workpapers/review.json', review)
        argv = ['run.py', 'finalize', '--run', str(run)]
        with patch.object(task, 'ROOT', self.root), patch.object(sys, 'argv', argv), \
                patch.object(task.IMessageTransport, 'send', side_effect=AssertionError('Transport forbidden')):
            task.main()
            cache = self.root / 'orch/news/cache' / run.name
            stages = [json.loads(row) for row in (cache / 'workpapers/stages.jsonl').read_text().splitlines()]
            self.assertEqual([row['event'] for row in stages], ['started', 'finished'])
            self.assertFalse((run / 'workpapers/stages.jsonl').exists())
            self.assertTrue((run / 'originals/coverage.txt').is_file())
            receipt = run / 'workpapers/notification.json'
            write(receipt, {'status': 'unknown', 'run_id': run.name})
            paths = [run / 'run.json', run / 'workpapers/review.json', receipt,
                     self.root / 'records/news/state.json',
                     self.root / 'output/news' / run.name / '自选股新闻汇总.md']
            before = {path: path.read_bytes() for path in paths}
            task.main()
            self.assertEqual({path: path.read_bytes() for path in paths}, before)
            self.assertFalse((run / 'workpapers/stages.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
