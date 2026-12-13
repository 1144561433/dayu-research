import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('plan_update', HERE / 'update.py')
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)
NOW = '2026-11-02T10:00:00+08:00'


class PlanUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'plan.json'
        self.plan = json.loads((HERE / 'example.json').read_text())
        self.path.write_text(json.dumps(self.plan))

    def test_missing_plan_is_not_evidence_of_deletion(self):
        self.path.unlink()
        item = self.plan['items'][0]
        remove = {'id': item['id'], 'before': item, 'after': None}
        add = {'id': 'new', 'before': None, 'after': {**item, 'id': 'new'}}
        for changes in ([remove], [add, remove]):
            with self.assertRaises(ValueError):
                update.update_plan(self.path, changes, NOW)
            self.assertFalse(self.path.exists())
        update.update_plan(self.path, [add], NOW)
        remove = {'id': 'new', 'before': add['after'], 'after': None}
        for _ in range(2):
            self.assertEqual(update.update_plan(self.path, [remove], NOW)['items'], [])

    def test_completed_is_legacy_only_but_can_be_replayed_or_removed(self):
        before = self.plan['items'][0]
        legacy = {**before, 'status': '已完成'}
        saved = self.path.read_bytes()
        for prior, record in ((before, legacy), (None, {**legacy, 'id': 'new'})):
            with self.assertRaisesRegex(ValueError, '已完成'):
                update.update_plan(self.path, [{'id': record['id'], 'before': prior, 'after': record}], NOW)
            self.assertEqual(saved, self.path.read_bytes())
        self.path.write_text(json.dumps({**self.plan, 'items': [legacy]}))
        change = {'id': legacy['id'], 'before': before, 'after': legacy}
        self.assertEqual(update.update_plan(self.path, [change], NOW)['items'], [legacy])
        change.update(before=legacy, after=None)
        self.assertEqual(update.update_plan(self.path, [change], NOW)['items'], [])

    def test_concurrent_independent_updates_and_deletion_are_not_lost(self):
        # All writers prepare from the same original version, then race on disk.
        processes = []
        for index in range(5):
            item = copy.deepcopy(self.plan['items'][0])
            item.update(id=f'new-{index}')
            item['target']['name'] = f'Fictional target {index}'
            changes = [{'id': item['id'], 'before': None, 'after': item}]
            source = Path(self.tmp.name) / f'changes-{index}.json'
            source.write_text(json.dumps(changes))
            processes.append(subprocess.Popen([sys.executable, str(HERE / 'update.py'), '--plan', str(self.path),
                                               '--changes', str(source), '--at', NOW], stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        original = self.plan['items'][0]
        update.update_plan(self.path, [{'id': original['id'], 'before': original, 'after': None}], NOW)
        for process in processes:
            stdout, stderr = process.communicate(timeout=30)
            self.assertEqual(0, process.returncode, stderr.decode())
        result = json.loads(self.path.read_text())
        self.assertEqual({f'new-{i}' for i in range(5)}, {item['id'] for item in result['items']})

    def test_same_item_conflict_refuses_entire_change_and_identical_retry_is_safe(self):
        before = self.plan['items'][0]
        after = {**before, 'notes': 'checked A'}
        changes = [{'id': before['id'], 'before': before, 'after': after}]
        update.update_plan(self.path, changes, NOW)
        saved = self.path.read_bytes()
        update.update_plan(self.path, changes, NOW)
        self.assertEqual(saved, self.path.read_bytes())
        with self.assertRaisesRegex(ValueError, '条目已变化'):
            update.update_plan(self.path, [{'id': before['id'], 'before': before, 'after': None}], NOW)
        self.assertEqual(saved, self.path.read_bytes())

    def test_invalid_candidate_does_not_replace_plan(self):
        before = self.plan['items'][0]
        saved = self.path.read_bytes()
        with self.assertRaises(ValueError):
            update.update_plan(self.path, [{'id': before['id'], 'before': before, 'after': {'id': before['id']}}], NOW)
        self.assertEqual(saved, self.path.read_bytes())

    def test_rfc3339_case_offsets_and_invalid_time_preserve_order(self):
        before = self.plan['items'][0]
        changes = [{'id': before['id'], 'before': before, 'after': {**before, 'notes': 'checked'}}]
        for previous, now, expected in (
                ('2026-11-01t02:00:00z', NOW, '2026-11-02T10:00:00+08:00'),
                ('2026-11-02T02:00:00Z', '2026-11-03t02:00:00z', '2026-11-03T02:00:00+00:00'),
                ('2026-11-02T02:00:00Z', '2026-11-02T09:00:00+08:00', '2026-11-02T02:00:00+00:00')):
            with self.subTest(previous=previous, now=now):
                self.plan['updated_at'] = previous
                self.path.write_text(json.dumps(self.plan))
                result = update.update_plan(self.path, changes, now)
                self.assertEqual(expected, result['updated_at'])
                saved = self.path.read_bytes()
                update.update_plan(self.path, changes, now)
                self.assertEqual(saved, self.path.read_bytes())
        for invalid in ('2026-11-01T02:00:00', '2026-13-01T02:00:00Z', 'not a date'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                update.update_plan(self.path, changes, invalid)
            self.assertEqual(saved, self.path.read_bytes())

    def test_cli_rejects_duplicate_change_fields_without_replacing_plan(self):
        before = self.plan['items'][0]
        deletion = json.dumps([{'id': before['id'], 'before': before, 'after': None}])
        update_text = json.dumps([{'id': before['id'], 'before': before,
                                   'after': {**before, 'notes': 'new-note'}}])
        cases = {
            'after': deletion.replace('"after": null',
                                      '"after": ' + json.dumps(before) + ', "after": null'),
            'notes': update_text.replace('"notes": "new-note"',
                                         '"notes": "reviewed-note", "notes": "new-note"'),
        }
        saved = self.path.read_bytes()
        for field, content in cases.items():
            with self.subTest(field=field):
                source = Path(self.tmp.name) / f'duplicate-{field}.json'
                source.write_text(content)
                result = subprocess.run([sys.executable, str(HERE / 'update.py'),
                                         '--plan', str(self.path), '--changes', str(source), '--at', NOW],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f'JSON对象含重复键：{field}', result.stderr)
                self.assertEqual(saved, self.path.read_bytes())


if __name__ == '__main__':
    unittest.main()
