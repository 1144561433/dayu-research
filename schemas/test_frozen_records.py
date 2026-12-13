"""Prevent unauthorized freezes, edits, metadata bypasses and deletions."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from jsonschema import Draft202012Validator
from frozen_records import check_update, load_json

HERE = Path(__file__).resolve().parent


class FreezeRules(unittest.TestCase):
    def setUp(self):
        self.packet = load_json(HERE / 'research-data/v0.2.0/examples/minimal.json')
        self.record = self.packet['records'][0]
        self.identity = self.record['id']

    def test_user_must_explicitly_authorize_freezing(self):
        candidate = deepcopy(self.packet)
        candidate['records'][0]['freeze'] = True
        with self.assertRaises(ValueError):
            check_update(self.packet, candidate)
        with self.assertRaises(ValueError):
            check_update(self.packet, candidate, [self.identity])
        check_update(self.packet, candidate, [self.identity], '用户原始冻结指令入口')
        with self.assertRaises(ValueError):
            check_update(None, candidate)

    def test_increment_does_not_require_unfreezing_other_records(self):
        self.record['freeze'] = True
        candidate = deepcopy(self.packet)
        extra = deepcopy(self.record)
        extra.update(id='data_11111111-1111-4111-8111-111111111111', freeze=False)
        candidate['records'].append(extra)
        check_update(self.packet, candidate)
        self.assertTrue(candidate['records'][0]['freeze'])

    def test_frozen_edits_removal_id_change_and_unlock_are_blocked(self):
        self.record['freeze'] = True
        for mode in ['value', 'context', 'remove_field', 'false', 'remove_record', 'rename', 'delete_file']:
            with self.subTest(mode=mode):
                candidate = deepcopy(self.packet)
                r = candidate['records'][0]
                if mode == 'value': r['value']['raw'] = 'changed'
                elif mode == 'context': r['context']['source_notes'] = ['changed']
                elif mode == 'remove_field': r.pop('freeze')
                elif mode == 'false': r['freeze'] = False
                elif mode == 'remove_record': candidate['records'].pop(0)
                elif mode == 'rename': r['id'] = 'data_11111111-1111-4111-8111-111111111111'
                elif mode == 'delete_file': candidate = None
                with self.assertRaises(ValueError):
                    check_update(self.packet, candidate)

    def test_shared_source_changes_cannot_bypass_frozen_content(self):
        self.record['freeze'] = True
        candidate = deepcopy(self.packet)
        candidate['source']['published_at'] = '2026-10-28'
        with self.assertRaises(ValueError):
            check_update(self.packet, candidate)
        check_update(self.packet, candidate, [self.identity], '用户明确修改该来源日期的指令')

    def test_scoped_authority_cannot_change_another_frozen_record(self):
        self.record['freeze'] = True
        extra = deepcopy(self.record)
        extra['id'] = 'data_11111111-1111-4111-8111-111111111111'
        self.packet['records'].append(extra)
        candidate = deepcopy(self.packet)
        candidate['records'][1]['label'] = 'changed'
        with self.assertRaises(ValueError):
            check_update(self.packet, candidate, [self.identity], '仅第一条记录修改')
        check_update(self.packet, candidate, [extra['id']], '第二条记录修改')

    def test_normalize_notes_and_availability_have_same_protection(self):
        for relative, field in [('normalize/v0.2.0/examples/adjustments.json', 'records'),
                                ('reading-notes/v0.1.0/examples/reading_notes.json', 'notes'),
                                ('reading-notes/v0.1.0/examples/reading_notes.json', 'source_availability')]:
            with self.subTest(field=field):
                before = load_json(HERE / relative)
                before[field][0]['freeze'] = True
                after = deepcopy(before)
                after[field].pop(0)
                with self.assertRaises(ValueError):
                    check_update(before, after)
                check_update(before, after, [before[field][0].get('id', before[field][0].get('source_id'))],
                             '用户明确删除本条冻结内容')

    def test_equal_note_and_availability_ids_need_independent_authority(self):
        old = load_json(HERE / 'reading-notes/v0.1.0/examples/reading_notes.json')
        sid = old['source_availability'][0]['source_id']
        old['notes'][0].update(id=sid, freeze=True)
        old['source_availability'][0]['freeze'] = True
        new = deepcopy(old)
        new['notes'][0]['summary'] = 'updated'
        new['source_availability'][0]['public_by'] = '2024-01-01'
        with self.assertRaisesRegex(ValueError, '多个集合'):
            check_update(old, new, [sid], '仅授权附注')
        note = {'collection': 'notes', 'id': sid}
        source = {'collection': 'source_availability', 'id': sid}
        with self.assertRaisesRegex(ValueError, 'source_availability'):
            check_update(old, new, [note], '仅授权附注')
        check_update(old, new, [source, note], '分别授权两处修改')
        with self.assertRaises(ValueError):
            check_update(old, new, [{'collection': 'invalid', 'id': sid}], '错误集合')

    def test_additive_schema_accepts_old_records_and_only_boolean_state(self):
        for directory, example, fields in [
            ('research-data/v0.2.0', 'minimal', ['records']),
            ('normalize/v0.2.0', 'adjustments', ['records']),
            ('reading-notes/v0.1.0', 'reading_notes', ['notes', 'source_availability'])]:
            packet = load_json(HERE / directory / 'examples' / (example + '.json'))
            validator = Draft202012Validator(load_json(HERE / directory / 'schema.json'))
            self.assertEqual([], list(validator.iter_errors(packet)))
            for field in fields:
                for state in [False, True]:
                    packet[field][0]['freeze'] = state
                    self.assertEqual([], list(validator.iter_errors(packet)))
                packet[field][0]['freeze'] = 'true'
                self.assertTrue(list(validator.iter_errors(packet)))
                packet[field][0].pop('freeze')

    def test_duplicate_freeze_field_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'duplicate.json'
            p.write_text('{"freeze":true,"freeze":false}')
            with self.assertRaises(ValueError):
                load_json(p)


if __name__ == '__main__':
    unittest.main()
