"""Bounded real subprocess dispatch; synthetic runners never load ASR models."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from src.research_tools import audio_batch
from src.research_tools.artifacts import write_json_new


RUNNER = '''import argparse, json, os, time
from pathlib import Path
p=argparse.ArgumentParser(); p.add_argument('--job'); p.add_argument('--output'); a=p.parse_args()
job=json.loads(Path(a.job).read_text()); output=Path(a.output); output.mkdir(exist_ok=True)
(output/'started.json').write_text(json.dumps({'pid':os.getpid(),'time':time.time()}))
time.sleep(job.get('delay',0.15))
(output/'ended.json').write_text(json.dumps({'time':time.time()}))
raise SystemExit(job.get('exit_code',0))
'''


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.runner = self.root / 'runner.py'; self.runner.write_text(RUNNER)

    def request(self, count=3, delay=0.15):
        jobs = []
        for index in range(count):
            identity = write_json_new(self.root / f'input-{index}.json',
                {'schema': 'audio_dual_job.v1', 'delay': delay, 'exit_code': 2 if index == 0 else 0})
            jobs.append({'job': identity['path'], 'sha256': identity['sha256'],
                         'workspace': str(self.root / f'work-{index}')})
        return {'schema': 'audio_dual_batch.v1', 'workers': 2, 'jobs': jobs,
                'runner': [sys.executable, str(self.runner)]}

    def test_interrupt_during_registration(self):
        from unittest.mock import Mock
        child=Mock(returncode=-15)
        child.poll.return_value=None
        def launch(*args,**kwargs):
            signal.raise_signal(signal.SIGINT)
            return child
        with patch.object(subprocess,'Popen',side_effect=launch),self.assertRaises(KeyboardInterrupt):
            audio_batch.run_batch(self.request(1),self.root/'batch')
        child.terminate.assert_called_once()
        child.wait.assert_called_once()

    def test_bounded_parallelism_failure_continues_and_workspace_can_resume(self):
        request = self.request()
        result = audio_batch.run_batch(request, self.root / 'batch')
        self.assertEqual([r['exit_code'] for r in result['jobs']], [2, 0, 0])
        self.assertEqual(result['process_status'], 'finished')
        self.assertEqual(result['content_review'], 'pending')
        intervals = []
        for row in result['jobs']:
            workspace = Path(row['workspace'])
            intervals.append((json.loads((workspace / 'started.json').read_text())['time'],
                              json.loads((workspace / 'ended.json').read_text())['time']))
        self.assertLess(max(intervals[0][0], intervals[1][0]), min(intervals[0][1], intervals[1][1]))
        self.assertGreaterEqual(intervals[2][0], min(intervals[0][1], intervals[1][1]))
        again = audio_batch.run_batch(request, self.root / 'batch-resume')
        self.assertEqual([r['workspace'] for r in again['jobs']], [r['workspace'] for r in result['jobs']])
        with self.assertRaises((ValueError, FileExistsError)):
            audio_batch.run_batch(request, self.root / 'batch')

    def test_hash_mismatch_and_nested_workspaces_rejected_before_dispatch(self):
        request = self.request()
        original = request['jobs'][0]['sha256']; request['jobs'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            audio_batch.run_batch(request, self.root / 'batch')
        self.assertFalse((self.root / 'batch').exists())
        request['jobs'][0]['sha256'] = original
        request['jobs'][1]['workspace'] = str(Path(request['jobs'][0]['workspace']) / 'nested')
        with self.assertRaisesRegex(ValueError, 'non-nested'):
            audio_batch.run_batch(request, self.root / 'batch')
        request['jobs'] = request['jobs'][:1]
        (self.root / 'alias').symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'non-nested'):
            audio_batch.run_batch(request, self.root / 'alias/work-0/batch')
        target = self.root / 'workspace-target'; target.mkdir()
        alias = self.root / 'workspace-alias'; alias.symlink_to(target, target_is_directory=True)
        request['jobs'][0]['workspace'] = str(alias)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            audio_batch.run_batch(request, self.root / 'batch')

    def test_batch_limit_changes_only_new_dispatches(self):
        output = self.root / 'batch'
        request = self.request(count=4)
        popen = subprocess.Popen

        def launch(command, **kwargs):
            child = popen(command, **kwargs)
            if command[-1].endswith('work-1'):
                (output / 'workers.limit').write_text('1\n')
            if command[-1].endswith('work-2'):
                (output / 'workers.limit').write_text('2')
            return child

        with patch.object(subprocess, 'Popen', side_effect=launch):
            jobs = audio_batch.run_batch(request, output)['jobs']
        self.assertEqual([job['worker_limit'] for job in jobs], [2, 2, 1, 2])
        self.assertGreaterEqual(jobs[2]['started_at'], max(j['finished_at'] for j in jobs[:2]))
        self.assertEqual([job['exit_code'] for job in jobs], [2, 0, 0, 0])

    def test_invalid_limit_drains_inflight_without_launching_more(self):
        output = self.root / 'batch'
        request = self.request(count=2)
        popen = subprocess.Popen

        def launch(command, **kwargs):
            (output / 'workers.limit').write_text('3')
            return popen(command, **kwargs)

        with patch.object(subprocess, 'Popen', side_effect=launch), self.assertRaisesRegex(ValueError, 'workers.limit'):
            audio_batch.run_batch(request, output)
        receipt = json.loads((output / 'receipt.json').read_text())
        self.assertTrue((self.root / 'work-0/ended.json').exists())
        self.assertEqual(receipt['process_status'], 'aborted')
        self.assertEqual(receipt['jobs'][1]['process_status'], 'not_started')

    def test_cli_reports_launch_failures_and_keeps_other_jobs_visible(self):
        request = self.request(); request['runner'] = [str(self.root / 'missing-runner')]
        path = self.root / 'request.json'; path.write_text(json.dumps(request))
        with redirect_stdout(StringIO()):
            code = audio_batch.main(['--request', str(path), '--output', str(self.root / 'batch')])
        self.assertEqual(code, 2)
        receipt = json.loads((self.root / 'batch/receipt.json').read_text())
        self.assertEqual([r['process_status'] for r in receipt['jobs']], ['launch_failed'] * 3)
        self.assertEqual(receipt['content_review'], 'pending')

    def test_unexpected_dispatch_error_is_aborted_and_children_are_reaped(self):
        request = self.request(delay=5)
        children = []
        popen = subprocess.Popen
        def launch(*args, **kwargs):
            child = popen(*args, **kwargs); children.append(child); return child
        sleep, failed = time.sleep, False
        def fail_dispatch_once(seconds):
            nonlocal failed
            if not failed:
                failed = True
                raise RuntimeError('dispatch failed')
            sleep(seconds)
        with patch.object(audio_batch.subprocess, 'Popen', side_effect=launch), \
             patch.object(audio_batch.time, 'sleep', side_effect=fail_dispatch_once), \
             self.assertRaisesRegex(RuntimeError, 'dispatch failed'):
            audio_batch.run_batch(request, self.root / 'batch')
        self.assertEqual(len(children), 2)
        self.assertTrue(all(child.poll() is not None for child in children))
        receipt = json.loads((self.root / 'batch/receipt.json').read_text())
        self.assertEqual(receipt['process_status'], 'aborted')
        self.assertEqual(receipt['jobs'][2]['process_status'], 'not_started')

    @unittest.skipUnless(os.name == 'posix', 'POSIX signal integration')
    def test_sigterm_stops_active_jobs_without_launching_waiting_job(self):
        request = self.request(delay=10)
        path = self.root / 'request.json'; path.write_text(json.dumps(request))
        child = subprocess.Popen([sys.executable, '-m', 'src.research_tools.audio_batch',
            '--request', str(path), '--output', str(self.root / 'batch')],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 5
            while not (self.root / 'work-1/started.json').exists() and time.monotonic() < deadline:
                if child.poll() is not None:
                    self.fail(child.communicate())
                time.sleep(0.02)
            self.assertTrue((self.root / 'work-1/started.json').exists())
            child.send_signal(signal.SIGTERM)
            child.communicate(timeout=5)
            self.assertEqual(child.returncode, 130)
            receipt = json.loads((self.root / 'batch/receipt.json').read_text())
            self.assertEqual(receipt['process_status'], 'interrupted')
            self.assertEqual(receipt['jobs'][2]['process_status'], 'not_started')
            self.assertFalse((self.root / 'work-2').exists())
            for index in (0, 1):
                pid = json.loads((self.root / f'work-{index}/started.json').read_text())['pid']
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
        finally:
            if child.poll() is None:
                child.terminate(); child.communicate(timeout=5)


if __name__ == '__main__':
    unittest.main()
