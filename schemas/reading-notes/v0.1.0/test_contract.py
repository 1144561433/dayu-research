"""Contract failures that could lose or misapply retained reading instructions."""
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('notes_validator', HERE / 'validate.py')
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


class ReadingNotesContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = []
        for name in ['original.json', 'comparison.json']:
            p = Path(self.tmp.name) / name
            shutil.copyfile(HERE / 'examples' / name, p)
            self.paths.append(p)
        self.notes = validator.load_json(HERE / 'examples/reading_notes.json')

    def errors(self):
        return validator.validate_package(self.notes, self.paths)

    def test_data_directory_checks_nested_packets(self):
        with patch('sys.stdout'), patch('sys.stderr'):
            args = [str(HERE / 'examples/reading_notes.json'), '--data-dir', self.tmp.name]
            self.assertEqual(0, validator.main(args))
            nested = Path(self.tmp.name) / 'annual'
            nested.mkdir()
            shutil.copy(self.paths[0], nested / 'duplicate.json')
            self.assertEqual(1, validator.main(args))

    def test_self_contained_example_without_orch(self):
        self.assertEqual([], self.errors())
        self.assertTrue(self.notes['notes'][0]['basis'][1]['text'])
        self.assertTrue(self.notes['source_availability'][0]['basis'])

    def test_missing_target_and_wrong_company_are_rejected(self):
        self.notes['notes'][0]['record_ids'][0] = 'data_11111111-1111-4111-8111-111111111111'
        self.notes['subject']['id'] = 'entity_11111111-1111-4111-8111-111111111111'
        e = '\n'.join(self.errors())
        self.assertIn('目标记录不在', e)
        self.assertIn('公司 ID 不一致', e)

    def test_selected_record_must_be_applicable_and_user_supported(self):
        self.notes['notes'][0]['record_ids'] = self.notes['notes'][0]['record_ids'][1:]
        self.notes['notes'][0]['basis'] = self.notes['notes'][0]['basis'][:1]
        e = '\n'.join(self.errors())
        self.assertIn('选定记录不属于', e)
        self.assertIn('缺少原始用户意见', e)

    def test_changed_packet_is_not_silently_treated_as_covered(self):
        with self.paths[0].open('a') as f:
            f.write('\n')
        self.assertIn('来源内容已变化', '\n'.join(self.errors()))

    def test_reconciliation_is_distinct_from_user_preference(self):
        note = self.notes['notes'][0]
        note['selection']['kind'] = 'reconciliation'
        note['basis'] = [b for b in note['basis'] if b['kind'] != 'user_instruction']
        note['basis'].append({'kind': 'company_disclosure', 'text': '虚构原表组成与合计',
                              'reference': '虚构公司披露'})
        note['basis'].append({'kind': 'review_conclusion', 'text': '虚构勾稽：所选合计与组成一致',
                              'reference': '虚构审核，不是真实公司依据'})
        self.assertEqual([], self.errors())
        note['basis'] = [b for b in note['basis'] if b['kind'] != 'company_disclosure']
        self.assertIn('勾稽裁决须同时', '\n'.join(self.errors()))

    def test_user_instruction_cannot_replace_reconciliation_evidence(self):
        note = self.notes['notes'][0]
        note['selection']['kind'] = 'reconciliation'
        note['basis'] = [b for b in note['basis'] if b['kind'] != 'review_conclusion']
        self.assertIn('勾稽裁决须同时', '\n'.join(self.errors()))

    def test_explicit_user_selection_keeps_legacy_instruction_requirement(self):
        note = self.notes['notes'][0]
        note['selection']['kind'] = 'user_selection'
        self.assertEqual([], self.errors())
        note['basis'] = [b for b in note['basis'] if b['kind'] != 'user_instruction']
        self.assertIn('缺少原始用户意见', '\n'.join(self.errors()))

    def test_unknown_selection_kind_is_not_silently_a_user_choice(self):
        for value in ('unknown', '', None, 1):
            with self.subTest(value=value):
                self.notes['notes'][0]['selection']['kind'] = value
                self.assertTrue(self.errors())

    def test_conflicting_current_selections_are_rejected_in_either_order(self):
        original = self.notes['notes'][0]
        other = copy.deepcopy(original)
        other['id'] = 'conflicting-reconciliation'
        other['selection']['kind'] = 'reconciliation'
        other['selection']['preferred_record_ids'] = original['record_ids'][1:]
        other['basis'] = [b for b in other['basis'] if b['kind'] == 'review_conclusion']
        other['basis'].append({'kind': 'company_disclosure', 'text': '虚构同申报候选及方程输入',
                               'reference': '虚构来源，非真实财务证据'})
        self.notes['notes'].append(other)
        self.assertIn('与当前选值', '\n'.join(self.errors()))
        self.notes['notes'].reverse()
        self.assertIn('与当前选值', '\n'.join(self.errors()))
        # Two compatible decisions do not create a conflict just by coexisting.
        other['selection']['preferred_record_ids'] = original['selection']['preferred_record_ids'][:]
        self.assertEqual([], self.errors())

    def test_content_and_hash_use_the_same_single_read(self):
        original_read = Path.read_bytes
        reads = {}
        def changing_read(path):
            if path not in self.paths:
                return original_read(path)
            reads[path] = reads.get(path, 0) + 1
            if reads[path] > 1:
                return b'{"records": "changed after first read"}'
            return original_read(path)
        with patch.object(Path, 'read_bytes', changing_read):
            self.assertEqual([], self.errors())
        self.assertEqual({p: 1 for p in self.paths}, reads)

    def test_snapshot_parser_keeps_duplicate_and_nonstandard_number_checks(self):
        for content in (b'{"records": [], "records": []}', b'{"value": NaN}'):
            with self.subTest(content=content):
                with patch.object(Path, 'read_bytes', return_value=content):
                    with self.assertRaises(ValueError):
                        self.errors()

    def test_incomplete_coverage_and_duplicate_note(self):
        self.notes['covered_sources'].pop()
        self.notes['notes'].append(copy.deepcopy(self.notes['notes'][0]))
        e = '\n'.join(self.errors())
        self.assertIn('来源覆盖不一致', e)
        self.assertIn('重复附注 ID', e)

    def test_invalid_availability_date_and_dangling_source(self):
        self.notes['source_availability'][0]['public_by'] = '2026-02-30'
        self.assertTrue(self.errors())
        self.notes['source_availability'][0]['public_by'] = '2026-02-28'
        self.notes['source_availability'][0]['source_id'] = 'source_11111111-1111-4111-8111-111111111111'
        self.assertIn('公开时间依据引用未知来源', '\n'.join(self.errors()))

    def test_source_level_gap_allowed_but_cannot_be_unscoped(self):
        note = self.notes['notes'][1]
        note['record_ids'] = []
        note['source_ids'] = [self.notes['covered_sources'][0]['source_id']]
        self.assertEqual([], self.errors())
        note['source_ids'] = []
        self.assertIn('须关联记录或来源', '\n'.join(self.errors()))

    def test_empty_notes_mean_reviewed_no_notes_only_with_coverage(self):
        self.notes['notes'] = []
        self.assertEqual([], self.errors())
        self.notes['covered_sources'].pop()
        self.assertTrue(self.errors())

    def test_duplicate_json_field_rejected(self):
        p = Path(self.tmp.name) / 'duplicate.json'
        p.write_text('{"notes": [], "notes": []}')
        with self.assertRaises(ValueError):
            validator.load_json(p)


if __name__ == '__main__':
    unittest.main()
