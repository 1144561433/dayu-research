import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from schemas.persistent_paths import record_path
from src.tasks.scheduler import ledger
from src.tasks.patrol.core import Control


class PersistentPathTests(unittest.TestCase):
    def test_submitted_package_keeps_task_and_nested_file_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            old = Path('output/review/task/图证/page.png')
            current = root / 'records/reviews/task/交审包/图证/page.png'
            current.parent.mkdir(parents=True)
            current.write_bytes(b'submitted')
            self.assertEqual(record_path(old, root).read_bytes(), b'submitted')
            self.assertEqual(record_path(root / old, root), current)
            self.assertEqual(record_path('output/report/file.md', root), root / 'output/report/file.md')

    def test_legacy_is_one_way_even_if_stale_copy_exists(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            old = root / 'orch/data/财报披露计划.json'
            new = root / 'records/disclosure/财报披露计划.json'
            old.parent.mkdir(parents=True)
            new.parent.mkdir(parents=True)
            old.write_text('stale')
            new.write_text('current')
            self.assertEqual(record_path(old, root).read_text(), 'current')
            old.unlink()
            self.assertEqual(record_path(old, root), new)

    def test_no_traversal_reinterpretation_or_foreign_project_mapping(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            self.assertEqual(record_path('orch/companies/../../data/f.json', root), root/'data/f.json')
            outside = root.parent / 'another-project/orch/companies/X.md'
            self.assertEqual(record_path(outside, root), outside)

    def test_immutable_scheduler_receipt_keeps_recorded_identity_without_orch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            old = root/'orch/workpapers/schedudle/runs/R/receipt.json'
            new = root/'records/scheduler/runs/R/receipt.json'
            value = {'manifest_path': 'orch/workpapers/schedudle/runs/R/manifest.json',
                     'delivery': {'state': 'unknown'}, 'cancelled': True}
            original = json.dumps(value).encode()
            new.parent.mkdir(parents=True)
            new.write_bytes(original)
            with patch.object(ledger, 'record_path', lambda path: record_path(path, root)):
                self.assertEqual(ledger.read_json(old), value)
                ledger.write_json(old, value, exclusive=True)
            self.assertEqual(new.read_bytes(), original)
            self.assertFalse((root/'orch').exists())

    def test_migrated_symlink_cannot_bypass_patrol_boundary(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            outside = root/'private'
            outside.mkdir()
            (root/'records/patrol').mkdir(parents=True)
            (root/'records/patrol/patrol_owner').symlink_to(outside, target_is_directory=True)
            for path in ('orch/workpapers/patrol_owner/control.json',
                         'records/patrol/patrol_owner/control.json'):
                with self.assertRaises(ValueError):
                    Control(path, 'owner', 'cycle', root)

    def test_stopped_patrol_can_read_migrated_control_not_restart(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            old = root/'orch/workpapers/patrol_owner/control.json'
            new = root/'records/patrol/patrol_owner/control.json'
            value = {'main_thread': 'owner', 'cycle_started_at': 'cycle',
                     'lifecycle': 'stopped', 'enabled': False,
                     'communications': {'message': {'state': 'unknown'}}}
            new.parent.mkdir(parents=True)
            new.write_text(json.dumps(value))
            ctl = Control(old, 'owner', 'cycle', root)
            self.assertEqual(ctl.read(stopped=True), value)
            with self.assertRaises(ValueError):
                ctl.read()
            ctl.update(lambda data: data.update(migration_checked=True), stopped=True)
            self.assertFalse(ctl.read(stopped=True)['enabled'])
            self.assertEqual(ctl.read(stopped=True)['communications'], value['communications'])
            self.assertFalse((root/'orch').exists())


if __name__ == '__main__':
    unittest.main()
