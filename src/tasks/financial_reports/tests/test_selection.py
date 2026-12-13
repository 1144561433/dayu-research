import hashlib
import importlib.util
import json
import copy
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys

spec = importlib.util.spec_from_file_location('financial_run', Path(__file__).resolve().parents[1] / 'run.py')
task = importlib.util.module_from_spec(spec)
spec.loader.exec_module(task)


class SelectionTests(unittest.TestCase):
    def write_plan(self, path):
        example = Path(__file__).resolve().parents[4] / 'schemas/disclosure-plan/v0.1.0/example.json'
        data = json.loads(example.read_text())
        data['items'][0]['id'] = 'known'
        unknown = copy.deepcopy(data['items'][0])
        unknown.update(id='unknown', status='待确认日期', target={'category': 'P', 'name': '业绩演示'},
                       planned_release={'date': None, 'time_text': None, 'timezone': None})
        data['items'].append(unknown)
        path.write_text(json.dumps(data))
        return data

    def test_plan_change_day_boundary_and_due_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            data = self.write_plan(plan)
            previous = {'timezone': 'Asia/Shanghai', 'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()}, 'items': [
                {'item_id': 'known', 'target': 'known', 'eligibility_at': '2026-11-03T16:00:00-05:00'},
                {'item_id': 'unknown', 'target': 'unknown', 'last_date_check_day': '2026-10-25'}]}
            self.assertEqual(task.select(plan, previous, '2026-10-25T21:00:00+08:00', 'Asia/Shanghai')['status'], 'skipped')
            next_day = task.select(plan, previous, '2026-10-26T00:00:00+08:00', 'Asia/Shanghai')
            self.assertEqual(next_day['status'], 'needs_review')
            self.assertEqual(len(next_day['required_items']), 1)
            due = task.select(plan, previous, '2026-11-03T16:00:00-05:00', 'Asia/Shanghai')
            self.assertEqual(len(due['required_items']), 2)
            data['items'][0]['planned_release']['date'] = '2026-11-04'
            plan.write_text(json.dumps(data))
            self.assertEqual(task.select(plan, previous, '2026-10-25T21:00:00+08:00', 'Asia/Shanghai')['status'], 'needs_review')

    def test_scope_applies_after_full_audit_before_any_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'p.json'
            data = self.write_plan(plan)
            audit = {'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                     'timezone': 'Asia/Shanghai',
                     'items': [dict(item_id='known', eligibility_at='2026-11-03T16:00:00-05:00'),
                               dict(item_id='unknown', last_date_check_day='2026-12-12')]}
            def select(ids, previous=audit):
                return task.select(plan, previous, '2026-12-13T06:01:00+08:00', 'Asia/Shanghai', item_ids=ids)
            selected = select(['known'])
            self.assertEqual([r['item_id'] for r in selected['required_items']], ['known'])
            self.assertEqual(selected['selected_item_ids'], ['known'])
            self.assertEqual(len(select(None)['required_items']), 2)
            self.assertEqual(select(None, selected)['status'], 'needs_review')
            self.assertEqual(select(['known'], dict(audit, items=audit['items'][:1]))['items'], [])
            for bad in ([], ['missing'], ['known', 'known'], 'known'):
                with self.assertRaises(ValueError):
                    select(bad)
            data['items'][0]['status'] = '已完成'
            plan.write_text(json.dumps(data))
            audit['inputs']['plan_sha256'] = hashlib.sha256(plan.read_bytes()).hexdigest()
            audit['items'].pop(0)
            self.assertEqual([r['item_id'] for r in select(['unknown'])['required_items']], ['unknown'])

    def test_gate_kind_must_match_the_actual_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            self.write_plan(plan)
            today = {'last_date_check_day': '2026-11-05'}
            later = {'eligibility_at': '2026-11-06T12:00:00+08:00'}
            for wrong, gate in (('known', today), ('unknown', later)):
                rows = [{'item_id': name, **gate} for name in ('known', 'unknown')]
                previous = {'timezone': 'Asia/Shanghai', 'items': rows,
                            'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()}}
                result = task.select(plan, previous, '2026-11-05T12:00:00+08:00', 'Asia/Shanghai')
                self.assertEqual(result['status'], 'needs_review')
                self.assertEqual([row['item_id'] for row in result['required_items']], [wrong])

    def test_incomplete_or_duplicate_audit_cannot_skip(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            self.write_plan(plan)
            for ids in [['known'], ['known', 'known'], [None, None]]:
                with self.subTest(ids=ids):
                    previous = {'timezone': 'Asia/Shanghai', 'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                                'items': [{'item_id': i, 'last_date_check_day': '2026-10-26'} for i in ids]}
                    result = task.select(plan, previous, '2026-10-26T12:00:00+08:00', 'Asia/Shanghai')
                    self.assertEqual(result['status'], 'needs_review')

    def test_legacy_completed_goes_to_retirement_review_and_cancelled_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            data = self.write_plan(plan)
            data['items'][0]['status'] = '已完成'
            data['items'][1]['status'] = '已取消'
            plan.write_text(json.dumps(data))
            result = task.select(plan, {}, '2026-10-26T12:00:00+08:00', 'Asia/Shanghai')
            self.assertEqual(result['status'], 'needs_review')
            self.assertEqual([item['item_id'] for item in result['required_items']], ['known'])
            self.assertIn('退出', result['required_items'][0]['action'])
            data['items'] = data['items'][1:]
            plan.write_text(json.dumps(data))
            self.assertEqual(task.select(plan, {}, '2026-10-26T12:00:00+08:00', 'Asia/Shanghai')['status'], 'skipped')
            data['items'] = []
            plan.write_text(json.dumps(data))
            self.assertEqual(task.select(plan, {}, '2026-10-26T12:00:00+08:00', 'Asia/Shanghai')['status'], 'skipped')

    def test_released_item_ignores_old_date_gate_alongside_retirement(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            data = self.write_plan(plan)
            data['items'][0]['status'] = '已完成'
            data['items'][1]['status'] = '已披露待取得'
            plan.write_text(json.dumps(data))
            for gate in (None, '2026-10-27T12:00:00+08:00'):
                with self.subTest(gate=gate):
                    previous = {'timezone': 'Asia/Shanghai', 'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                                'items': [{'item_id': 'unknown', 'eligibility_at': gate, 'last_date_check_day': '2026-10-26'}]}
                    result = task.select(plan, previous, '2026-10-26T12:00:00+08:00', 'Asia/Shanghai')
                    self.assertEqual(result['status'], 'needs_review')
                    self.assertEqual([item['item_id'] for item in result['required_items']], ['known', 'unknown'])
                    self.assertIn('取得', result['required_items'][1]['action'])
                    self.assertEqual((result['known_future_skipped'], result['unknown_checked_today_skipped']), (0, 0))

    def test_invalid_plan_is_rejected_before_cached_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            plan.write_text('{"updated_at": "invalid", "items": []}')
            with self.assertRaises(ValueError):
                task.select(plan, {}, '2026-10-26T12:00:00+08:00', 'Asia/Shanghai')

    def test_timezone_change_cannot_reuse_same_calendar_date_from_other_zone(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            self.write_plan(plan)
            previous = {'timezone': 'Asia/Shanghai',
                'actual_check_at': '2026-10-26T00:30:00+08:00',
                'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                'items': [{'item_id': 'known', 'eligibility_at': '2026-11-03T16:00:00-05:00'},
                          {'item_id': 'unknown', 'last_date_check_day': '2026-10-26'}]}
            # The old check was October 25 in New York, despite its Shanghai date of 26.
            now = '2026-10-26T00:30:00-04:00'
            for old_zone in ('Asia/Shanghai', None):
                with self.subTest(old_zone=old_zone):
                    previous['timezone'] = old_zone
                    result = task.select(plan, previous, now, 'America/New_York')
                    self.assertEqual(result['status'], 'needs_review')
                    self.assertIn('时区', result['reason'])

    def test_unknown_date_daily_check_uses_configured_zone_across_dst(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            self.write_plan(plan)
            previous = {'timezone': 'America/New_York',
                'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                'items': [{'item_id': 'known', 'eligibility_at': '2026-11-03T16:00:00-05:00'},
                          {'item_id': 'unknown', 'last_date_check_day': '2026-11-01'}]}
            # Both occurrences of 01:30 on the fall-back day belong to the same check day.
            for moment in ('2026-11-01T05:30:00+00:00', '2026-11-01T06:30:00+00:00',
                           '2026-11-02T04:59:59+00:00'):
                with self.subTest(moment=moment):
                    result = task.select(plan, previous, moment, 'America/New_York')
                    self.assertEqual(result['status'], 'skipped')
            midnight = task.select(plan, previous, '2026-11-02T05:00:00+00:00', 'America/New_York')
            self.assertEqual(midnight['status'], 'needs_review')
            self.assertEqual([row['item_id'] for row in midnight['required_items']], ['unknown'])

    def test_invalid_timezone_is_rejected_even_for_empty_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory) / 'plan.json'
            data = self.write_plan(plan)
            data['items'] = []
            plan.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'IANA'):
                task.select(plan, {}, '2026-10-26T12:00:00+08:00', 'Not/A_Zone')

    def test_cli_manual_and_mixed_requests_keep_date_gates_and_source_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            plan = base / 'plan.json'
            self.write_plan(plan)
            previous = base / 'previous.json'
            previous.write_text(json.dumps({'timezone': 'America/New_York', 'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                'items': [{'item_id': 'known', 'eligibility_at': '2026-11-03T16:00:00-05:00'},
                          {'item_id': 'unknown', 'last_date_check_day': '2026-10-25'}]}))
            script = Path(__file__).resolve().parents[1] / 'run.py'
            command = [sys.executable, str(script), '--plan', str(plan), '--previous', str(previous),
                       '--at', '2026-10-25T21:00:00+08:00', '--timezone', 'America/New_York']
            restricted = base / 'restricted.json'
            manual = command + ['--output', str(restricted), '--manual-request-id', 'request']
            self.assertNotEqual(subprocess.run(manual, capture_output=True).returncode, 0)
            self.assertFalse(restricted.exists())
            self.assertEqual(subprocess.run(manual + ['--item-id', 'known'], capture_output=True).returncode, 0)
            self.assertEqual([i['item_id'] for i in json.loads(restricted.read_text())['items']], ['known'])
            for name, sources in [('manual', ['--manual-request-id', 'request-1', '--whole-plan']),
                                  ('mixed', ['--manual-request-id', 'request-2', '--trigger', '2026-10-25T20:00:00+08:00']),
                                  ('cron', ['--trigger', '2026-10-25T20:00:00+08:00'])]:
                with self.subTest(name=name):
                    output = base / (name + '.json')
                    result = subprocess.run([*command, '--output', str(output), *sources], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    data = json.loads(output.read_text())
                    self.assertEqual(data['status'], 'skipped')
                    self.assertEqual(data['timezone'], 'America/New_York')
                    self.assertEqual(data['known_future_skipped'], 1)
                    self.assertEqual(data['unknown_checked_today_skipped'], 1)
                    self.assertEqual(data['required_items'], [])
                    if name == 'manual':
                        self.assertEqual(data['covered_triggers'], [])
                        self.assertEqual(data['manual_request_ids'], ['request-1'])
                    elif name == 'mixed':
                        self.assertEqual(data['manual_request_ids'], ['request-2'])
                        self.assertEqual(data['covered_triggers'], ['2026-10-25T20:00:00+08:00'])
                    else:
                        self.assertNotIn('manual_request_ids', data)

    def test_startup_manifest_reaches_cli_without_inventing_cron_or_manual_identity(self):
        from src.tasks.scheduler import ledger
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            plan, previous = base / 'plan.json', base / 'previous.json'
            self.write_plan(plan)
            previous.write_text(json.dumps({'timezone': 'Asia/Shanghai',
                'inputs': {'plan_sha256': hashlib.sha256(plan.read_bytes()).hexdigest()},
                'items': [{'item_id': 'known', 'eligibility_at': '2026-11-03T16:00:00-05:00'},
                          {'item_id': 'unknown', 'last_date_check_day': '2026-10-25'}]}))
            started = '2026-10-25T20:00:00+08:00'
            target = 'config/schedule/tasks/财报到期下载.md'
            state = ledger.migrate({'thread_id': 'synthetic', 'status': 'running',
                'started_at': started, 'timezone': 'Asia/Shanghai', 'rules': [],
                'startup_tasks': [target]}, 'synthetic', fresh_start=True)
            state, manifest = ledger.reserve(state, target, started, '# Synthetic task',
                '/root', 'synthetic/runs', 'startup')
            self.assertEqual(manifest['coverage'], {})
            self.assertNotIn('manual_requests', manifest)
            script = Path(__file__).resolve().parents[1] / 'run.py'
            common = [sys.executable, str(script), '--plan', str(plan), '--previous', str(previous),
                      '--at', '2026-10-25T21:00:00+08:00', '--timezone', 'Asia/Shanghai']
            for name, extra in [('startup', []), ('mixed', ['--trigger', started, '--manual-request-id', 'manual-1'])]:
                output = base / (name + '.json')
                argv = common + ['--output', str(output), '--startup-at', manifest['startup'][0]] + extra
                result = subprocess.run(argv, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(output.read_text())
                self.assertEqual(data['startup_times'], manifest['startup'])
                self.assertEqual(data['status'], 'skipped')  # Startup must retain real date gates.
                self.assertEqual(data['known_future_skipped'], 1)
                self.assertEqual(data['unknown_checked_today_skipped'], 1)
                self.assertEqual(data['covered_triggers'], [started] if extra else [])
                self.assertEqual(data.get('manual_request_ids', []), ['manual-1'] if extra else [])
                original = output.read_bytes()
                self.assertNotEqual(subprocess.run(argv, capture_output=True, text=True).returncode, 0)
                self.assertEqual(output.read_bytes(), original)  # Resume reads the immutable prior selection.
            invalid = [ ['2026-10-25T20:00:00'], ['2026-10-25T22:00:00+08:00'],
                        [started, '2026-10-25T12:00:00+00:00'] ]
            for flag in ('--startup-at', '--trigger'):
                for index, times in enumerate(invalid):
                    output = base / (flag + str(index) + '.json')
                    args = [item for value in times for item in (flag, value)]
                    result = subprocess.run(common + ['--output', str(output)] + args, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
