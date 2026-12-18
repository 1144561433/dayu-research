import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from test_ledger import ledger, due, reserve, receipt

# Path('/bin/codex').is_absolute() is False on Windows (no drive), and the ledger
# rejects non-absolute Codex paths, so anchor the fixture on each platform.
CODEX = os.path.abspath('/bin/codex')
PARENT_CODEX = os.path.abspath('/parent/codex')


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.previous = Path.cwd()
        os.chdir(self.temporary.name)
        _, self.manifest = reserve(due())
        ledger.write_json(self.manifest["manifest_path"], self.manifest, exclusive=True)
        self.receipt = receipt(self.manifest)
        ledger.write_json("child.json", {"manifest_path": self.manifest["manifest_path"],
                                       "child_agent_id": self.manifest["expected_child_agent_id"],
                                       "result": self.receipt})
        ledger.write_json("state.json", {"untouched": True})
        self.before = Path("state.json").read_bytes()
        self.wake_path = Path(self.manifest["receipt_path"]).with_name("completion_wake.json")
        self.which = patch.object(ledger.shutil, "which", return_value=CODEX)
        self.which.start()

    def tearDown(self):
        self.which.stop()
        os.chdir(self.previous)
        self.temporary.cleanup()

    def publish(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return ledger.main(["receipt", "--input", "child.json"])

    def test_receipt_exists_before_queue_and_duplicate_does_not_resend(self):
        def queued(argv, **kwargs):
            self.assertEqual(ledger.read_json(self.manifest["receipt_path"]), self.receipt)
            self.assertEqual(argv[:4], [CODEX, "queue", "--thread", self.manifest["parent_thread_id"]])
            self.assertTrue(argv[-1].startswith(f"发送方任务：{Path(self.manifest['task']).stem}；"))
            self.assertIn(f"所属调度父线程ID={self.manifest['parent_thread_id']}；", argv[-1])
            self.assertIn(f"子 Agent canonical handle={self.manifest['expected_child_agent_id']}；", argv[-1])
            self.assertIn(self.manifest["receipt_path"], argv[-1])
            self.assertNotIn("round returned", argv[-1])
            self.assertEqual(kwargs["timeout"], 30)
            return subprocess.CompletedProcess(argv, 0, "Queued message 00000000-0000-0000-0000-000000000001", "")
        with patch.object(ledger.subprocess, "run", side_effect=queued) as send:
            self.assertEqual(self.publish(), 0)
            original = Path(self.manifest["receipt_path"]).read_bytes()
            self.assertEqual(self.publish(), 0)
        send.assert_called_once()
        self.assertEqual(Path(self.manifest["receipt_path"]).read_bytes(), original)
        self.assertEqual(Path("state.json").read_bytes(), self.before)
        self.assertEqual(ledger.read_json(self.wake_path)["status"], "queued")

    def test_failure_keeps_receipt_and_retry_only_requeues_completion(self):
        failed = subprocess.CompletedProcess([], 1, "private output", "private error")
        success = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(ledger.subprocess, "run", side_effect=[failed, success]) as send:
            self.assertEqual(self.publish(), 1)
            self.assertEqual(ledger.read_json(self.manifest["receipt_path"]), self.receipt)
            self.assertEqual(self.publish(), 0)
        record = ledger.read_json(self.wake_path)
        self.assertEqual([a["status"] for a in record["attempts"]], ["failed", "queued"])
        self.assertEqual(send.call_count, 2)
        self.assertNotIn("private", self.wake_path.read_text())
        self.assertEqual(Path("state.json").read_bytes(), self.before)

    def test_timeout_preserves_unknown_and_original_receipt(self):
        with patch.object(ledger.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 30)):
            self.assertEqual(self.publish(), 1)
        self.assertEqual(ledger.read_json(self.wake_path)["status"], "unknown")
        self.assertEqual(ledger.read_json(self.manifest["receipt_path"]), self.receipt)

    def test_bad_child_identity_never_queues(self):
        payload = ledger.read_json("child.json")
        payload["child_agent_id"] = "/wrong"
        ledger.write_json("child.json", payload)
        with patch.object(ledger.subprocess, "run") as send, self.assertRaises(ValueError):
            self.publish()
        send.assert_not_called()
        self.assertFalse(Path(self.manifest["receipt_path"]).exists())

    def test_missing_executable_preserves_receipt(self):
        with patch.object(ledger.shutil, "which", return_value=None), patch.object(ledger.subprocess, "run") as send:
            self.assertEqual(self.publish(), 1)
        send.assert_not_called()
        self.assertEqual(ledger.read_json(self.wake_path)["attempts"][0]["error_type"], "CodexExecutableUnavailable")
        self.assertEqual(ledger.read_json(self.manifest["receipt_path"]), self.receipt)

    def test_manifest_pins_parent_executable(self):
        state = due()
        state["codex"] = PARENT_CODEX
        _, manifest = reserve(state)
        self.assertEqual(manifest["parent_codex"], PARENT_CODEX)
        state["codex"] = "relative/codex"
        with self.assertRaises(ValueError):
            reserve(state)

    def test_parallel_reports_queue_once(self):
        ledger.write_json(self.manifest["receipt_path"], self.receipt, exclusive=True)
        with patch.object(ledger.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as send:
            with ThreadPoolExecutor(max_workers=2) as pool:
                records = list(pool.map(lambda _: ledger.queue_completion(self.manifest, self.receipt), range(2)))
        send.assert_called_once()
        self.assertTrue(all(r["status"] == "queued" for r in records))

    def test_conflicting_wake_identity_is_preserved(self):
        ledger.write_json(self.manifest["receipt_path"], self.receipt, exclusive=True)
        ledger.write_json(self.wake_path, {"run_id": "other", "status": "queued"})
        with patch.object(ledger.subprocess, "run") as send, self.assertRaises(ValueError):
            ledger.queue_completion(self.manifest, self.receipt)
        send.assert_not_called()
        self.assertEqual(ledger.read_json(self.wake_path), {"run_id": "other", "status": "queued"})
