import contextlib
from datetime import datetime, timezone
import io
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wake_once
from test_ledger import ledger, legacy, due, reserve, receipt, THREAD, START, A


class WaitTests(unittest.TestCase):
    def test_wait_uses_bounded_sleep_and_queues_exactly_once(self):
        moments = [datetime(2026, 10, 26, 0, 0, tzinfo=timezone.utc),
                   datetime(2026, 10, 26, 0, 1, tzinfo=timezone.utc),
                   datetime(2026, 10, 26, 0, 1, 10, tzinfo=timezone.utc)]
        with patch.object(wake_once, "datetime") as clock, patch.object(wake_once.time, "sleep") as sleep, \
                patch.object(wake_once.subprocess, "run") as queue, contextlib.redirect_stdout(io.StringIO()):
            clock.fromisoformat.return_value = moments[-1]
            clock.now.side_effect = moments
            wake_once.main(["2026-10-26T08:01:10+08:00", "owner", "/bin/codex", "message"])
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [60, 10])
        queue.assert_called_once_with(["/bin/codex", "queue", "--thread", "owner", "--message", "message"],
                                      check=True, timeout=30)

    def test_naive_time_rejected_before_any_queue(self):
        with patch.object(wake_once.subprocess, "run") as queue:
            with self.assertRaises(ValueError):
                wake_once.main(["2026-10-26T08:00:00", "owner", "/bin/codex", "message"])
            queue.assert_not_called()

    def test_queue_failure_propagates(self):
        with patch.object(wake_once.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 30)), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.TimeoutExpired):
                wake_once.main(["2000-01-01T00:00:00+00:00", "owner", "/bin/codex", "message"])


class GuardedWaitTests(unittest.TestCase):
    wake = "2026-10-26T20:16:00+08:00"

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "state.json"
        self.state = ledger.migrate(legacy(), THREAD)
        self.state.update(pid=os.getpid(), next_wake=self.wake)

    def run_wait(self, state=None):
        if state is not None:
            self.path.write_text(json.dumps(state), encoding="utf-8")
        output = io.StringIO()
        with patch.object(wake_once.subprocess, "run") as queue, contextlib.redirect_stdout(output):
            wake_once.main([self.wake, THREAD, "/bin/codex", "message",
                            "--state", str(self.path), "--epoch", START])
        return queue, output.getvalue()

    def test_settled_current_wait_still_queues_to_restore_future_cron(self):
        queue, output = self.run_wait(self.state)
        queue.assert_called_once_with(["/bin/codex", "queue", "--thread", THREAD,
                                       "--message", "message"], check=True, timeout=30)
        self.assertIn("续跑消息已入队", output)
        self.assertEqual(json.loads(self.path.read_text()), self.state)

    def test_changed_target_without_replacement_wait_still_queues(self):
        for pid in (None, os.getpid()):
            with self.subTest(pid=pid):
                state = {**self.state, "next_wake": "2026-10-27T08:00:00+08:00", "pid": pid}
                queue, _ = self.run_wait(state)
                queue.assert_called_once()

    def test_verified_replacement_wait_cancels_old_wait(self):
        state = {**self.state, "next_wake": "2026-10-27T08:00:00+08:00", "pid": os.getpid() + 10000}
        queue, output = self.run_wait(state)
        queue.assert_not_called()
        self.assertIn("未入队", output)
        self.assertNotIn("续跑消息已入队", output)

    def test_same_target_with_other_pid_is_not_assumed_replaced(self):
        queue, _ = self.run_wait({**self.state, "pid": os.getpid() + 10000})
        queue.assert_called_once()

    def test_new_owner_or_epoch_cancels_old_cycle(self):
        for changes in ({"thread_id": "other"}, {"started_at": "2026-10-26T12:00:00+08:00"}):
            with self.subTest(changes=changes):
                queue, _ = self.run_wait({**self.state, **changes})
                queue.assert_not_called()

    def test_stopped_without_manual_work_cancels_but_manual_work_wakes(self):
        stopped = ledger.stop(self.state, "2026-10-26T20:17:00+08:00")
        queue, _ = self.run_wait(stopped)
        queue.assert_not_called()
        manual = ledger.request_manual(stopped, A, "manual_1", "2026-10-26T20:18:00+08:00", scope="whole")
        queue, _ = self.run_wait(manual)
        queue.assert_called_once()

    def test_pending_active_and_published_unaccepted_receipt_still_wake(self):
        active, manifest = reserve(due())
        active = ledger.bind(active, manifest["run_id"], manifest["expected_child_agent_id"])
        # A durable receipt alone cannot release active or settle its delivery.
        durable = self.path.with_name("receipt.json")
        durable.write_text(json.dumps(receipt(manifest)))
        for state in (due(), active):
            with self.subTest(active=state["parallel"]["tasks"][A]["active_run"]):
                state.update(pid=os.getpid(), next_wake=self.wake)
                queue, _ = self.run_wait(state)
                queue.assert_called_once()
                self.assertEqual(json.loads(self.path.read_text()), state)

    def test_returned_business_keeps_only_current_timer_recovery_or_verified_cron(self):
        old = legacy()
        old["rules"] = [{**old["rules"][0], "expression": "0 20 * * *"}]
        old["startup_tasks"] = []
        state, manifest = reserve(ledger.observe(ledger.migrate(old, THREAD), "2026-10-26T20:00:00+08:00"))
        state = ledger.bind(state, manifest["run_id"], manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=[{"action": "deliver"}]))
        for status in ("pending", "unknown"):
            with self.subTest(status=status):
                candidate = copy.deepcopy(state)
                candidate["parallel"]["runs"][manifest["run_id"]]["delivery"][0]["status"] = status
                candidate.update(pid=os.getpid(), next_wake=self.wake)
                target = ledger.next_wake(candidate, "2026-10-26T20:21:00+08:00")
                self.assertEqual(target, "2026-10-27T20:00:00+08:00")
                # Parent crashed before replacing its old timer: one recovery message.
                queue, _ = self.run_wait(candidate)
                queue.assert_called_once()
                self.assertEqual(json.loads(self.path.read_text()), candidate)
                # Once the parent installs the actual Cron, the old health timer cancels.
                replacement = {**candidate, "next_wake": target, "pid": os.getpid() + 10000}
                queue, _ = self.run_wait(replacement)
                queue.assert_not_called()
                # Stopped plus a retained delivery is no longer manual business work.
                stopped = ledger.stop(candidate, "2026-10-26T20:22:00+08:00")
                queue, _ = self.run_wait(stopped)
                queue.assert_not_called()

    def test_returned_startup_only_business_does_not_create_delivery_polling(self):
        old = legacy()
        old["rules"] = []
        state, manifest = reserve(ledger.migrate(old, THREAD, fresh_start=True))
        state = ledger.bind(state, manifest["run_id"], manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=[{"action": "deliver"}]))
        state.update(pid=os.getpid(), next_wake=self.wake)
        queue, _ = self.run_wait(state)
        queue.assert_called_once()
        self.assertIsNone(ledger.next_wake(state, "2026-10-26T20:21:00+08:00"))
        self.assertEqual(ledger.unfinished_deliveries(state)[0]["status"], "pending")

    def test_missing_corrupt_or_unsupported_ledger_queues_for_parent_check(self):
        unsupported = copy.deepcopy(self.state)
        unsupported["parallel"]["version"] = 999
        invalids = [None, "{broken", json.dumps({}), json.dumps(unsupported),
                    json.dumps({**self.state, "pid": "not a pid"})]
        for content in invalids:
            with self.subTest(content=content):
                self.path.unlink(missing_ok=True)
                if content is not None:
                    self.path.write_text(content)
                queue, output = self.run_wait()
                queue.assert_called_once()
                self.assertIn("发送前核对失败", output)
                self.assertEqual(self.path.read_text() if self.path.exists() else None, content)

    def test_guard_reads_latest_state_after_sleep(self):
        self.path.write_text(json.dumps(self.state))
        at = datetime.fromisoformat(self.wake)
        replacement = {**self.state, "next_wake": "2026-10-27T08:00:00+08:00", "pid": os.getpid() + 10000}
        with patch.object(wake_once, "datetime") as clock, \
                patch.object(wake_once.time, "sleep", side_effect=lambda _: self.path.write_text(json.dumps(replacement))), \
                patch.object(wake_once.subprocess, "run") as queue, contextlib.redirect_stdout(io.StringIO()):
            clock.fromisoformat.return_value = at
            clock.now.side_effect = [at.replace(second=0, minute=15), at, at]
            wake_once.main([self.wake, THREAD, "/bin/codex", "message",
                            "--state", str(self.path), "--epoch", START])
        queue.assert_not_called()

    def test_guard_options_are_validated_before_wait_or_queue(self):
        bad_options = [["--state", str(self.path)], ["--epoch", START],
                       ["--state", "relative.json", "--epoch", START]]
        for options in bad_options:
            with self.subTest(options=options), patch.object(wake_once.time, "sleep") as sleep, \
                    patch.object(wake_once.subprocess, "run") as queue, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    wake_once.main([self.wake, THREAD, "/bin/codex", "message", *options])
                sleep.assert_not_called()
                queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
