import unittest
from unittest.mock import patch
from src.finance_display.current import save

class StoreTests(unittest.TestCase):
    def test_missing_review_cannot_publish(self):
        with patch('src.finance_display.current.validate'):
            with self.assertRaisesRegex(ValueError,'another candidate'):
                save('/tmp',{'company':'TEST'}, {})
    def test_structure_does_not_certify_finance(self):
        from src.finance_display import configuration as c
        value={'company':'TEST'}
        with patch('src.finance_display.current.validate'):
            with self.assertRaisesRegex(ValueError,'Incomplete review: financial'):
                save('/tmp',value,{'candidate_sha256':c.digest(value)})

    def test_correction_binds_version_and_blocks_read_or_republication(self):
        import tempfile
        from hashlib import sha256
        from pathlib import Path
        from src.finance_display import configuration, current
        from src.finance_display.page import render

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'data/_derived/finance_display/TEST/current.json'
            path.parent.mkdir(parents=True)
            raw = configuration.encoded({'company': 'TEST', 'financial_review': {'financial': {'passed': True}}})
            path.write_bytes(raw)
            original = sha256(raw).hexdigest()
            reason = '已核实同一笔付款重复扣除'
            with self.assertRaisesRegex(ValueError, 'changed'):
                current.mark_correction(root, 'TEST', 'stale', reason)
            result = current.mark_correction(root, 'TEST', original, reason)
            self.assertEqual(result, current.mark_correction(root, 'TEST', original, reason))
            with self.assertRaisesRegex(ValueError, '待纠错'):
                render(path, result['sha256'], root / 'page.html')
            with self.assertRaisesRegex(ValueError, 'identity'):
                current.load(path, original)
            self.assertFalse((root / 'page.html').exists())
            with self.assertRaisesRegex(ValueError, '候选'):
                current.save(root, configuration.loads(path.read_bytes()), {}, result['sha256'])

    def test_refreshing_expected_hash_cannot_rebase_a_stale_candidate(self):
        from src.finance_display import configuration, current
        value = {'company': 'TEST', 'basis_current_sha256': 'before'}
        review = {key: {'passed': True, 'evidence': '合成验证'} for key in
                  ('financial', 'coverage', 'forward', 'reverse')}
        review['candidate_sha256'] = configuration.digest(value)
        with patch.object(current, 'validate'):
            with self.assertRaisesRegex(ValueError, '基线'):
                current.save('/tmp', value, review, expected_current='newer')
