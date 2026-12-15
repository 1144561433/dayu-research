import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger


THREAD = "scheduler-thread"
START = "2026-10-25T18:43:58+08:00"
A = "config/schedule/tasks/a.md"
B = "config/schedule/tasks/b.md"
ROOT = "orch/workpapers/schedudle/runs"


def legacy():
    return {
        "status": "running", "phase": "maintenance", "thread_id": THREAD,
        "started_at": START, "timezone": "Asia/Shanghai", "pid": 123,
        "next_wake": "2026-10-26T09:00:00+08:00",
        "last_processed_wake": "2026-10-26T08:00:00+08:00",
        "rules": [
            {"task": A, "expression": "0 * * * *", "effective_at": START,
             "last_processed_trigger": "2026-10-26T08:00:00+08:00"},
            {"task": B, "expression": "0 8,20 * * *", "effective_at": START,
             "last_processed_trigger": "2026-10-26T08:00:00+08:00"},
        ],
        "startup_tasks": [A], "history": [{"result": "unchanged"}],
    }


def due():
    return ledger.observe(ledger.migrate(legacy(), THREAD), "2026-10-26T20:00:00+08:00")


def reserve(state, task=A, run_id="a1", now="2026-10-26T20:01:00+08:00"):
    return ledger.reserve(state, task, now,
                          "# task\nComplete one round.", "/root", ROOT, run_id)


def receipt(manifest, outcome="completed", **changes):
    result = {
        "round_finished": True, "outcome": outcome,
        "finished_at": "2026-10-26T20:20:00+08:00", "summary": "round returned",
        "evidence": ["orch/task/audit.json"], "artifacts": [], "blockers": [],
        "parent_delivery": [],
    }
    result.update(changes)
    return ledger.make_receipt(manifest, manifest["expected_child_agent_id"], result)


class LedgerTests(unittest.TestCase):
    def test_expand_frozen_windows_preserves_intermediate_hits_and_both_folds(self):
        for zone, start, end, expected in [
            ("Asia/Shanghai", "2026-12-11T05:00:00+08:00", "2026-12-13T06:01:00+08:00",
             [f"2026-12-{day}T06:00:00+08:00" for day in (11, 12, 13)]),
            ("America/New_York", "2026-11-01T00:00:00-04:00", "2026-11-01T02:00:00-05:00",
             ["2026-11-01T01:30:00-04:00", "2026-11-01T01:30:00-05:00"])]:
            expressions = ["0 6 * * *", "0 6 * * 0"] if zone == "Asia/Shanghai" else ["30 1 * * *"]
            s = ledger.reconfigure(ledger.migrate(legacy(), THREAD),
                                   [dict(task=A, expression=e) for e in expressions],
                                   start, "replace", timezone=zone)
            s, m = reserve(ledger.observe(s, end), now=end)
            self.assertEqual(len(m["coverage"]), len(expressions))
            self.assertEqual(ledger.triggers(m), expected)

    def test_dispatch_cannot_cover_a_future_trigger_or_startup(self):
        with self.assertRaises(ValueError):
            reserve(due(), now="2026-10-26T11:59:59+00:00")
        stopped = ledger.stop(due(), "2026-10-26T20:15:00+08:00")
        with self.assertRaises(ValueError):
            ledger.start(stopped, [], [A], "2026-10-26T20:14:00+08:00", "restart")
        restarted = ledger.start(stopped, [], [A], "2026-10-26T20:16:00+08:00", "restart")
        with self.assertRaises(ValueError):
            reserve(restarted)
        reserve(restarted, now="2026-10-26T12:16:00+00:00")

    def test_empty_receipt_fields_cannot_close_work(self):
        state, manifest = reserve(due())
        for changes in ({"summary": " "}, {"evidence": [""]}, {"evidence": [{}]},
                        {"parent_delivery": [None]}, {"parent_delivery": ["  "]},
                        {"parent_delivery": [{"action":"notify"}, {"action":"notify"}]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                receipt(manifest, **changes)
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=[{"action": "step"}]))
        with patch.object(ledger, "_new_deliveries", side_effect=AssertionError):
            delivery, = ledger.unfinished_deliveries(state)
        with self.assertRaises(ValueError):
            ledger.record_delivery(state, "a1", delivery["delivery_id"], "completed",
                                   "2026-10-26T20:21:00+08:00", [" "], "done", {"ok": True})
        attempted = ledger.record_delivery(state, "a1", delivery["delivery_id"], "unknown",
                                            "2026-10-26T20:23:00+08:00", ["intent"], "before send")
        with self.assertRaises(ValueError):
            ledger.record_delivery(attempted, "a1", delivery["delivery_id"], "pending",
                                   "2026-10-26T20:22:00+08:00", ["precheck"], "earlier check", retry_safe=True)

    def test_migration_preserves_every_legacy_field_and_is_idempotent(self):
        old = legacy()
        migrated = ledger.migrate(old, THREAD)
        self.assertEqual({k: v for k, v in migrated.items() if k != "parallel"}, old)
        self.assertEqual(ledger.migrate(migrated, THREAD), migrated)
        self.assertFalse(any(t["pending_startup"] for t in migrated["parallel"]["tasks"].values()))
        self.assertEqual(old, legacy())

    def test_migration_uses_one_task_path_for_startup_reservation_and_receipt(self):
        old = legacy()
        old["rules"] = [dict(old["rules"][0], task="./" + A, last_processed_trigger=None)]
        old["startup_tasks"] = [A, "./" + A]
        state = ledger.migrate(old, THREAD, fresh_start=True)
        self.assertEqual(list(state["parallel"]["tasks"]), [A])
        state = ledger.observe(state, "2026-10-26T20:00:00+08:00")
        state, manifest = reserve(state, "./" + A)
        self.assertEqual(manifest["task"], A)
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual(state["rules"][0]["last_processed_trigger"], "2026-10-26T20:00:00+08:00")
        self.assertEqual(state["rules"][0]["task"], "./" + A)
        old["rules"].append(dict(old["rules"][0], task=A))
        with self.assertRaisesRegex(ValueError, "重复规则"):
            ledger.migrate(old, THREAD, fresh_start=True)

    def test_migration_requires_owner_timezone_and_original_epoch(self):
        with self.assertRaises(ValueError):
            ledger.migrate(legacy(), "other-thread")
        old = legacy()
        del old["rules"][0]["effective_at"]
        with self.assertRaises(KeyError):
            ledger.migrate(old, THREAD)
        old = legacy()
        del old["rules"][0]["last_processed_trigger"]
        with self.assertRaises(ValueError):
            ledger.migrate(old, THREAD)

    def test_unexpandable_cron_cannot_strand_other_rules_or_block_its_removal(self):
        now = "2026-10-26T08:30:00+08:00"
        old = legacy()
        old["rules"][1]["expression"] = "0 0 31 2 *"
        with self.assertRaisesRegex(ValueError, "无法展开"):
            ledger.migrate(old, THREAD)
        old["rules"][1]["expression"] = "0 0 29 2 *"
        state = ledger.migrate(old, THREAD)
        rules = state["parallel"]["rules"]
        bad = next(x for x in rules.values() if x["task"] == B)
        bad["expression"] = "0 0 31 2 *"
        self.assertEqual(ledger.next_wake(state, now), "2026-10-26T09:00:00+08:00")
        result = ledger.reconfigure(state, [old["rules"][0]], "2026-10-26T09:01:00+08:00", "remove")
        self.assertTrue(result["parallel"]["tasks"][A]["pending"])
        self.assertFalse(any(r["enabled"] and r["task"] == B for r in result["parallel"]["rules"].values()))

    def test_due_collection_is_idempotent_and_does_not_commit(self):
        state = due()
        self.assertEqual(ledger.observe(state, "2026-10-26T20:00:00+08:00"), state)
        self.assertEqual(state["rules"][0]["last_processed_trigger"], "2026-10-26T08:00:00+08:00")
        coverage = next(iter(state["parallel"]["tasks"][A]["pending"].values()))
        self.assertEqual(coverage, {"first": "2026-10-26T09:00:00+08:00", "last": "2026-10-26T20:00:00+08:00"})

    def test_different_tasks_reserve_together_same_task_stays_exclusive(self):
        state, ma = reserve(due())
        state, mb = reserve(state, B, "b1")
        self.assertNotEqual(ma["expected_child_agent_id"], mb["expected_child_agent_id"])
        with self.assertRaises(ValueError):
            reserve(state, A, "a2")
        self.assertEqual(state["rules"][0]["last_processed_trigger"], legacy()["rules"][0]["last_processed_trigger"])

    def test_wake_is_available_while_children_run(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:01:00+08:00"), "2026-10-26T20:16:00+08:00")

    def daily_due(self):
        old = legacy()
        old["rules"][0]["expression"] = "0 8 * * *"
        old["startup_tasks"] = []
        return ledger.observe(ledger.migrate(old, THREAD), "2026-10-26T20:00:00+08:00")

    def test_distant_cron_does_not_hide_reserved_running_or_interrupted_child(self):
        for status in ("reserved", "running", "recovery_required"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as temporary:
                state, manifest = reserve(self.daily_due(), B, "b1")
                if status != "reserved":
                    state = ledger.bind(state, "b1", manifest["expected_child_agent_id"])
                if status == "recovery_required":
                    state = ledger.recovery_required(state, "b1", "daemon restarted")
                path = Path(temporary) / "state.json"
                ledger.write_json(path, state)
                restored = ledger.read_json(path)
                self.assertEqual(ledger.next_wake(restored, "2026-10-26T20:01:00+08:00"),
                                 "2026-10-26T20:16:00+08:00")
                self.assertEqual(restored, state)

    def test_reconciliation_wake_does_not_create_business_trigger_or_commit_coverage(self):
        state, manifest = reserve(self.daily_due(), B, "b1")
        state = ledger.bind(state, "b1", manifest["expected_child_agent_id"])
        snapshot = copy.deepcopy(state)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            params = Path(temporary) / "input.json"
            ledger.write_json(path, state)
            ledger.write_json(params, {"expected_state_sha256": ledger.digest(state),
                                       "now": "2026-10-26T20:01:00+08:00"})
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                ledger.main(["next-wake", "--state", str(path), "--thread-id", THREAD,
                             "--input", str(params)])
            wake = json.loads(output.getvalue())["next_wake"]
            self.assertEqual(wake, "2026-10-26T20:16:00+08:00")
            self.assertEqual(ledger.read_json(path), snapshot)
        observed = ledger.observe(state, wake)
        self.assertEqual(observed["last_processed_wake"], snapshot["last_processed_wake"])
        self.assertEqual(observed["rules"], snapshot["rules"])
        self.assertEqual(observed["parallel"]["startup_sessions"], snapshot["parallel"]["startup_sessions"])
        self.assertEqual(observed["parallel"]["runs"]["b1"]["manifest"], manifest)
        self.assertTrue(all(not task["pending"] and not task["pending_startup"]
                            for task in observed["parallel"]["tasks"].values()))
        with self.assertRaises(ValueError):
            reserve(observed, B, "b2")

    def test_real_cron_before_reconciliation_deadline_wins(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:58:00+08:00"),
                         "2026-10-26T21:00:00+08:00")

    def test_pending_work_is_rechecked_and_idle_schedule_returns_to_cron(self):
        state = self.daily_due()
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:01:00+08:00"),
                         "2026-10-26T20:16:00+08:00")
        state, manifest = reserve(state, B, "b1")
        state = ledger.bind(state, "b1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:21:00+08:00"),
                         "2026-10-27T08:00:00+08:00")

    def test_manual_and_startup_queues_are_rechecked_with_enabled_cron(self):
        state, manifest = reserve(self.daily_due(), B, "b1")
        state = ledger.bind(state, "b1", manifest["expected_child_agent_id"])
        idle = ledger.accept(state, receipt(manifest))
        queued = ledger.request_manual(idle, A, "manual_1", "2026-10-26T20:21:00+08:00", scope="whole")
        self.assertEqual(ledger.next_wake(queued, "2026-10-26T20:21:00+08:00"),
                         "2026-10-26T20:36:00+08:00")
        stopped = ledger.stop(idle, "2026-10-26T20:22:00+08:00")
        rules = [{key: rule[key] for key in ("task", "expression")} for rule in idle["rules"]]
        started = ledger.start(stopped, rules, [A], "2026-10-26T21:00:00+08:00", "user started")
        self.assertFalse(any(task["pending"] for task in started["parallel"]["tasks"].values()))
        self.assertEqual(ledger.next_wake(started, "2026-10-26T21:00:00+08:00"),
                         "2026-10-26T21:15:00+08:00")

    def test_finished_business_with_unsettled_delivery_returns_to_cron(self):
        state, manifest = reserve(self.daily_due(), B, "b1")
        state = ledger.bind(state, "b1", manifest["expected_child_agent_id"])
        result = receipt(manifest, parent_delivery=[{"action": "task-defined parent action"}])
        state = ledger.accept(state, result)
        delivery = ledger.unfinished_deliveries(state)[0]
        for status in ("pending", "unknown"):
            if status == "unknown":
                state = ledger.record_delivery(state, "b1", delivery["delivery_id"], "unknown",
                                               "2026-10-26T20:21:00+08:00", ["task/intent.json"],
                                               "persist before action")
            with self.subTest(status=status):
                before = copy.deepcopy(state)
                self.assertEqual(ledger.next_wake(state, "2026-10-26T20:21:00+08:00"),
                                 "2026-10-27T08:00:00+08:00")
                self.assertEqual(ledger.unfinished_deliveries(state)[0]["status"], status)
                self.assertEqual(state, before)
                self.assertEqual(ledger.accept(state, result), state)
        state = ledger.record_delivery(state, "b1", delivery["delivery_id"], "completed",
                                       "2026-10-26T20:22:00+08:00", ["task/receipt.json"],
                                       "task returned", task_result={"status": "submitted"})
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:22:00+08:00"),
                         "2026-10-27T08:00:00+08:00")

    def test_all_returned_outcomes_stop_reconciliation_after_last_of_two_tasks(self):
        for first in (A, B):
            for outcome in sorted(ledger.OUTCOMES):
                with self.subTest(first=first, outcome=outcome):
                    old = legacy()
                    old["rules"][0]["expression"] = "0 8,20 * * *"
                    old["startup_tasks"] = []
                    state = ledger.observe(ledger.migrate(old, THREAD), "2026-10-26T20:00:00+08:00")
                    manifests = {}
                    for task, identity in ((A, "a1"), (B, "b1")):
                        state, manifest = reserve(state, task, identity)
                        state = ledger.bind(state, identity, manifest["expected_child_agent_id"])
                        manifests[task] = manifest
                    for task in (first, B if first == A else A):
                        manifest = manifests[task]
                        result = receipt(manifest, outcome, parent_delivery=[{"action": "parent action"}])
                        state = ledger.accept(state, result)
                        if task == first:
                            delivery = ledger.unfinished_deliveries(state)[0]
                            state = ledger.record_delivery(state, manifest["run_id"], delivery["delivery_id"],
                                "unknown", "2026-10-26T20:21:00+08:00", ["fixture-intent"], "before action")
                            self.assertEqual(ledger.next_wake(state, "2026-10-26T20:21:00+08:00"),
                                             "2026-10-26T20:36:00+08:00")
                    before = copy.deepcopy(state)
                    self.assertTrue(all(run["status"] == "finished" for run in state["parallel"]["runs"].values()))
                    self.assertEqual({d["status"] for d in ledger.unfinished_deliveries(state)}, {"pending", "unknown"})
                    for at in ("20:21:00", "21:00:00", "23:59:00"):
                        self.assertEqual(ledger.next_wake(state, f"2026-10-26T{at}+08:00"),
                                         "2026-10-27T08:00:00+08:00")
                    self.assertEqual(state, before)
                    # Real new business remains eligible despite the old delivery backlog.
                    state = ledger.observe(state, "2026-10-27T08:01:00+08:00")
                    self.assertTrue(all(task["pending"] for task in state["parallel"]["tasks"].values()))
                    self.assertEqual(ledger.next_wake(state, "2026-10-27T08:01:00+08:00"),
                                     "2026-10-27T08:16:00+08:00")
                    self.assertEqual(ledger.unfinished_deliveries(state), ledger.unfinished_deliveries(before))
                    self.assertEqual(state["last_processed_wake"], before["last_processed_wake"])

    def test_cli_passive_delivery_keeps_receipt_and_watermark_without_reconciliation(self):
        state, manifest = reserve(self.daily_due(), B, "b1")
        state = ledger.bind(state, "b1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=[{"action": "parent action"}]))
        # Legacy receipts without independent delivery state are also passive unknowns.
        del state["parallel"]["runs"]["b1"]["delivery"]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            params = Path(temporary) / "input.json"
            ledger.write_json(path, state)
            before = path.read_bytes()
            for operation in ("deliveries", "next-wake"):
                payload = {"expected_state_sha256": ledger.digest(state)}
                if operation == "next-wake":
                    payload["now"] = "2026-10-26T20:21:00+08:00"
                ledger.write_json(params, payload)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    ledger.main([operation, "--state", str(path), "--thread-id", THREAD, "--input", str(params)])
                value = json.loads(output.getvalue())
                if operation == "deliveries":
                    self.assertEqual(value["deliveries"][0]["status"], "unknown")
                else:
                    self.assertEqual(value["next_wake"], "2026-10-27T08:00:00+08:00")
                self.assertEqual(path.read_bytes(), before)

    def test_later_triggers_coalesce_separately_and_commit_only_reserved_coverage(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.observe(state, "2026-10-26T23:10:00+08:00")
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual(state["rules"][0]["last_processed_trigger"], "2026-10-26T20:00:00+08:00")
        coverage = next(iter(state["parallel"]["tasks"][A]["pending"].values()))
        self.assertEqual(coverage, {"first": "2026-10-26T21:00:00+08:00", "last": "2026-10-26T23:00:00+08:00"})
        _, next_manifest = reserve(state, run_id="a2", now="2026-10-26T23:10:00+08:00")
        self.assertEqual(next_manifest["coverage"], state["parallel"]["tasks"][A]["pending"])

    def test_early_receipt_waits_for_actual_spawn_binding(self):
        state, manifest = reserve(due())
        result = receipt(manifest)
        with self.assertRaises(ValueError):
            ledger.accept(state, result)
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        self.assertIsNone(ledger.accept(state, result)["parallel"]["tasks"][A]["active_run"])

    def test_legacy_wake_does_not_rewind_when_older_coverage_returns_later(self):
        state, older = reserve(due(), B, "b1")
        state = ledger.observe(state, "2026-10-26T21:00:00+08:00")
        state, newer = ledger.reserve(state, A, "2026-10-26T21:01:00+08:00",
                                      "task A", "/root", ROOT, "a1")
        for manifest in (newer, older):
            state = ledger.bind(state, manifest["run_id"], manifest["expected_child_agent_id"])
            state = ledger.accept(state, receipt(manifest, finished_at="2026-10-26T21:10:00+08:00"))
            self.assertEqual(state["last_processed_wake"], "2026-10-26T21:00:00+08:00")

    def test_partial_blocked_and_failed_finished_rounds_release_task(self):
        for outcome in ("partial", "blocked", "failed"):
            with self.subTest(outcome=outcome):
                state, manifest = reserve(due())
                state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
                state = ledger.accept(state, receipt(manifest, outcome, blockers=["real gap"]))
                self.assertIsNone(state["parallel"]["tasks"][A]["active_run"])
                self.assertEqual(state["parallel"]["tasks"][A]["last_result"]["outcome"], outcome)

    def test_interruption_keeps_original_run_and_allows_resume(self):
        state, manifest = reserve(due())
        with self.assertRaises(ValueError):
            receipt(manifest, round_finished=False)
        state = ledger.recovery_required(state, "a1", "spawn response / receipt unknown")
        with self.assertRaises(ValueError):
            reserve(state, run_id="a2")
        state, _ = reserve(state, B, "b1")
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual(state["parallel"]["runs"]["a1"]["status"], "finished")

    def test_identity_manifest_and_coverage_are_checked(self):
        state, manifest = reserve(due())
        with self.assertRaises(ValueError):
            ledger.bind(state, "a1", "/root/unrelated")
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        for field, wrong in (("child_agent_id", "/root/unrelated"), ("manifest_sha256", "bad"), ("coverage", {})):
            changed = receipt(manifest)
            changed[field] = wrong
            with self.subTest(field=field), self.assertRaises(ValueError):
                ledger.accept(state, changed)

    def test_completion_receipt_is_idempotent_and_cannot_be_rewritten(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        result = receipt(manifest)
        state = ledger.accept(state, result)
        self.assertEqual(ledger.accept(state, result), state)
        changed = receipt(manifest, summary="changed")
        with self.assertRaises(ValueError):
            ledger.accept(state, changed)

    def test_reconfiguration_cancels_only_retired_pending_without_committing_it(self):
        state = due()
        unchanged = state["rules"][1]
        state = ledger.reconfigure(state, [{"task": B, "expression": unchanged["expression"]}],
                                   "2026-10-26T20:02:00+08:00", "user deleted task A", startup_tasks=[])
        task = state["parallel"]["tasks"][A]
        self.assertEqual(task["pending"], {})
        self.assertEqual(task["cancelled"][0]["last"], "2026-10-26T20:00:00+08:00")
        self.assertTrue(state["parallel"]["tasks"][B]["pending"])
        old_rule = next(r for r in state["parallel"]["rules"].values() if r["task"] == A)
        self.assertEqual(old_rule["last_processed_trigger"], "2026-10-26T08:00:00+08:00")
        self.assertFalse(old_rule["enabled"])
        self.assertEqual(state["rules"][0]["effective_at"], unchanged["effective_at"])

    def test_changed_rule_keeps_active_old_generation_and_serializes_new_pending(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.reconfigure(state, [{"task": A, "expression": "*/5 * * * *"}],
                                   "2026-10-26T20:02:00+08:00", "user changed frequency")
        state = ledger.observe(state, "2026-10-26T20:15:00+08:00")
        with self.assertRaises(ValueError):
            reserve(state, run_id="a2")
        state = ledger.accept(state, receipt(manifest))
        self.assertIsNone(state["rules"][0]["last_processed_trigger"])
        self.assertEqual(state["rules"][0]["effective_at"], "2026-10-26T20:02:00+08:00")
        self.assertTrue(state["parallel"]["tasks"][A]["pending"])

    def test_stop_preserves_active_pending_and_accepts_original_receipt(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.stop(state, "2026-10-26T21:10:00+08:00")
        self.assertTrue(state["parallel"]["tasks"][A]["pending"])
        self.assertIsNone(ledger.next_wake(state, "2026-10-26T21:10:00+08:00"))
        with self.assertRaises(ValueError):
            reserve(state, B, "b1")
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual(state["status"], "stopped")
        self.assertTrue(state["parallel"]["tasks"][A]["pending"])

    def test_fresh_start_merges_startup_and_cron_and_migration_never_replays_startup(self):
        old = legacy()
        old["started_at"] = "2026-10-26T20:00:00+08:00"
        for rule in old["rules"]:
            rule.update(effective_at=old["started_at"], last_processed_trigger=None)
        state = ledger.migrate(old, THREAD, fresh_start=True)
        state = ledger.observe(state, old["started_at"])
        state, manifest = reserve(state)
        self.assertTrue(manifest["startup"])
        self.assertTrue(manifest["coverage"])
        self.assertEqual(ledger.migrate(state, THREAD, fresh_start=True), state)
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual(state["parallel"]["tasks"][A]["pending_startup"], [])

    def test_cron_uses_configured_zone_and_dom_dow_or_semantics(self):
        idle = ledger.migrate(legacy(), THREAD)
        # 12:00 UTC is 20:00 Shanghai, including task B's evening trigger.
        state = ledger.observe(idle, "2026-10-26T12:00:00+00:00")
        self.assertTrue(state["parallel"]["tasks"][B]["pending"])
        self.assertEqual(ledger.next_wake(idle, "2026-10-26T12:01:00+00:00"), "2026-10-26T21:00:00+08:00")
        state = ledger.reconfigure(state, [{"task": A, "expression": "0 9 1 * 2"}],
                                   "2026-10-26T20:02:00+08:00", "rule change")
        # Tuesday October 27 matches even though it is not the first day.
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:03:00+08:00"), "2026-10-27T09:00:00+08:00")

    def test_second_fold_does_not_add_triggers_before_rule_activation(self):
        start = "2026-11-01T01:30:00-05:00"
        state = ledger.reconfigure(ledger.migrate(legacy(), THREAD),
                                   [{"task": A, "expression": "* * * * *"}],
                                   start, "new rule", timezone="America/New_York")
        state = ledger.observe(state, start)
        pending = state["parallel"]["tasks"][A]["pending"]
        self.assertEqual(list(pending.values()), [{"first": start, "last": start}])
        self.assertEqual(ledger.observe(state, start), state)

    def test_timezone_change_versions_rules_and_fall_dst_offsets_remain_distinct(self):
        state = ledger.migrate(legacy(), THREAD)
        state = ledger.reconfigure(state, [{"task": A, "expression": "30 1 * * *"}],
                                   "2026-10-31T12:00:00+00:00", "timezone changed",
                                   timezone="America/New_York")
        self.assertEqual(ledger.next_wake(state, "2026-11-01T04:00:00+00:00"), "2026-11-01T01:30:00-04:00")
        self.assertEqual(ledger.next_wake(state, "2026-11-01T05:31:00+00:00"), "2026-11-01T01:30:00-05:00")
        state = ledger.observe(state, "2026-11-01T05:45:00+00:00")
        state, manifest = ledger.reserve(state, A, "2026-11-01T05:46:00+00:00", "task",
                                         "/root", ROOT, "dst")
        state = ledger.observe(state, "2026-11-01T06:45:00+00:00")
        later = next(iter(state["parallel"]["tasks"][A]["pending"].values()))
        self.assertEqual(later, {"first": "2026-11-01T01:30:00-05:00", "last": "2026-11-01T01:30:00-05:00"})

    def test_new_start_preserves_old_pending_and_active_and_registers_startup_once(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.stop(state, "2026-10-26T21:10:00+08:00")
        old_pending = copy.deepcopy(state["parallel"]["tasks"][A]["pending"])
        rules = [{key: rule[key] for key in ("task", "expression")} for rule in state["rules"]]
        state = ledger.start(state, rules, [A], "2026-10-26T22:10:00+08:00", "user started new cycle")
        self.assertEqual(state["parallel"]["tasks"][A]["pending"], old_pending)
        self.assertEqual(state["parallel"]["tasks"][A]["active_run"], "a1")
        self.assertEqual(state["parallel"]["tasks"][A]["pending_startup"], ["2026-10-26T22:10:00+08:00"])
        self.assertTrue(all(rule["effective_at"] == "2026-10-26T22:10:00+08:00" for rule in state["rules"]))
        with self.assertRaises(ValueError):
            ledger.start(state, rules, [A], "2026-10-26T22:11:00+08:00", "duplicate running start")
        self.assertEqual(ledger.migrate(state, THREAD), state)

    def test_delete_or_replace_after_restart_cancels_all_carried_generations(self):
        for replacement in ([], [{"task": A, "expression": "*/5 * * * *"}]):
            with self.subTest(replacement=replacement):
                state = ledger.stop(due(), "2026-10-26T21:10:00+08:00")
                rules = [{key: rule[key] for key in ("task", "expression")} for rule in state["rules"]]
                state = ledger.start(state, rules, [], "2026-10-26T22:10:00+08:00", "new cycle")
                carried = copy.deepcopy(state["parallel"]["tasks"][A]["pending"])
                self.assertTrue(carried)
                self.assertTrue(all(not state["parallel"]["rules"][key]["enabled"] for key in carried))
                state = ledger.reconfigure(state, replacement, "2026-10-26T22:11:00+08:00",
                                           "user deleted or replaced task", startup_tasks=[])
                self.assertEqual(state["parallel"]["tasks"][A]["pending"], {})
                cancelled = {item["rule_id"]: item for item in state["parallel"]["tasks"][A]["cancelled"]}
                for identity, coverage in carried.items():
                    self.assertEqual(cancelled[identity]["first"], coverage["first"])
                    self.assertEqual(cancelled[identity]["last"], coverage["last"])
                    self.assertEqual(cancelled[identity]["reason"], "user deleted or replaced task")
                    self.assertEqual(state["parallel"]["rules"][identity]["last_processed_trigger"],
                                     "2026-10-26T08:00:00+08:00")
                with self.assertRaises(ValueError):
                    reserve(state, run_id="removed")

    def test_reserve_rejects_stale_cron_and_startup_authorization(self):
        state = due()
        for rule in state["parallel"]["rules"].values():
            if rule["task"] == A:
                rule["enabled"] = False
        with self.assertRaises(ValueError):
            reserve(state)
        old = legacy()
        old.update(rules=[], started_at="2026-10-26T20:00:00+08:00")
        state = ledger.migrate(old, THREAD, fresh_start=True)
        state["startup_tasks"] = []
        with self.assertRaises(ValueError):
            reserve(state)

    def test_startup_only_schedule_keeps_reconciliation_wait_while_child_is_active(self):
        old = legacy()
        old.update(rules=[], started_at="2026-10-26T20:00:00+08:00")
        state = ledger.migrate(old, THREAD, fresh_start=True)
        state, manifest = reserve(state)
        self.assertEqual(ledger.next_wake(state, "2026-10-26T20:01:00+08:00"), "2026-10-26T20:02:00+08:00")
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest))
        self.assertIsNone(ledger.next_wake(state, "2026-10-26T20:30:00+08:00"))
        self.assertEqual(state["last_processed_wake"], old["last_processed_wake"])

    def test_parent_delivery_survives_accept_then_interruption_without_cron(self):
        old = legacy()
        old.update(rules=[], started_at="2026-10-26T20:00:00+08:00")
        state, manifest = reserve(ledger.migrate(old, THREAD, fresh_start=True))
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        result = receipt(manifest, parent_delivery=[{"step": "task-defined parent action"}])
        state = ledger.accept(state, result)
        self.assertIsNone(state["parallel"]["tasks"][A]["active_run"])
        self.assertEqual(state["parallel"]["runs"]["a1"]["status"], "finished")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            ledger.write_json(path, state)
            state = ledger.read_json(path)  # Parent died after accept and before acting.
        delivery = ledger.unfinished_deliveries(state)[0]
        self.assertEqual(delivery["status"], "pending")
        self.assertIsNone(ledger.next_wake(state, "2026-10-26T20:20:00+08:00"))
        state = ledger.record_delivery(state, "a1", delivery["delivery_id"], "unknown",
                                       "2026-10-26T20:21:00+08:00", ["task/intent.json"], "persist before action")
        self.assertEqual(ledger.unfinished_deliveries(state)[0]["status"], "unknown")
        self.assertIsNone(ledger.next_wake(state, "2026-10-26T20:21:00+08:00"))
        self.assertEqual(ledger.accept(state, result), state)  # Duplicate business receipt preserves delivery progress.
        with self.assertRaises(ValueError):
            ledger.record_delivery(state, "a1", delivery["delivery_id"], "pending",
                                   "2026-10-26T20:22:00+08:00", ["task/unresolved.json"], "cannot blindly retry")
        completed = dict(run_id="a1", delivery_id=delivery["delivery_id"], status="completed",
                         now="2026-10-26T20:23:00+08:00", evidence=["task/return.json"],
                         reason="step returned under task contract",
                         task_result={"status": "submitted", "delivery_confirmed": False})
        state = ledger.record_delivery(state, **completed)
        self.assertEqual(ledger.record_delivery(state, **completed), state)
        self.assertEqual(ledger.unfinished_deliveries(state), [])
        self.assertIsNone(ledger.next_wake(state, "2026-10-26T20:24:00+08:00"))
        recorded = state["parallel"]["runs"]["a1"]["delivery"][0]
        self.assertFalse(recorded["task_result"]["delivery_confirmed"])
        self.assertEqual(len(recorded["events"]), 2)
        with self.assertRaises(ValueError):
            ledger.record_delivery(state, "a1", delivery["delivery_id"], "unknown",
                                   "2026-10-26T20:25:00+08:00", ["task/intent.json"], "prohibited replay")

    def test_unknown_delivery_retries_only_after_task_evidence_and_keeps_history(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=["parent step"]))
        delivery_id = ledger.unfinished_deliveries(state)[0]["delivery_id"]
        state = ledger.record_delivery(state, "a1", delivery_id, "unknown", "2026-10-26T20:21:00+08:00",
                                       ["task/intent.json"], "before action")
        state = ledger.record_delivery(state, "a1", delivery_id, "pending", "2026-10-26T20:22:00+08:00",
                                       ["task/proof_not_effected.json"], "task proves retry remains authorized",
                                       retry_safe=True)
        self.assertEqual(ledger.unfinished_deliveries(state)[0]["status"], "pending")
        self.assertEqual(len(state["parallel"]["runs"]["a1"]["delivery"][0]["events"]), 2)

    def test_unfinished_delivery_does_not_block_new_business_rounds_or_other_tasks(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=["parent step"]))
        delivery_id = ledger.unfinished_deliveries(state)[0]["delivery_id"]
        state = ledger.record_delivery(state, "a1", delivery_id, "unknown", "2026-10-26T20:21:00+08:00",
                                       ["task/intent.json"], "before action")
        state = ledger.observe(state, "2026-10-26T21:10:00+08:00")
        state, next_manifest = reserve(state, run_id="a2", now="2026-10-26T21:10:00+08:00")
        self.assertTrue(next_manifest["coverage"])
        state, _ = reserve(state, B, "b1")
        self.assertEqual(ledger.unfinished_deliveries(state)[0]["status"], "unknown")

    def test_legacy_delivery_migration_marks_missing_unknown_and_preserves_existing(self):
        state, manifest = reserve(due())
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=["parent step"]))
        del state["parallel"]["runs"]["a1"]["delivery"]
        state["parallel"]["runs"]["a1"]["custom"] = "preserved"
        self.assertEqual(ledger.unfinished_deliveries(state)[0]["status"], "unknown")
        migrated = ledger.migrate(state, THREAD)
        self.assertEqual(migrated["parallel"]["runs"]["a1"]["custom"], "preserved")
        self.assertEqual(ledger.unfinished_deliveries(migrated)[0]["status"], "unknown")
        delivery_id = ledger.unfinished_deliveries(migrated)[0]["delivery_id"]
        migrated = ledger.record_delivery(migrated, "a1", delivery_id, "completed", "2026-10-26T20:21:00+08:00",
                                          ["task/existing_receipt.json"], "verified task return",
                                          task_result={"status": "submitted", "confirmed": False})
        self.assertEqual(ledger.migrate(migrated, THREAD), migrated)

    def test_parent_delivery_cli_persists_each_step_and_queries_finished_rounds(self):
        old = legacy()
        old.update(rules=[], started_at="2026-10-26T20:00:00+08:00")
        state, manifest = reserve(ledger.migrate(old, THREAD, fresh_start=True))
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest, parent_delivery=["step one", "step two"]))
        first = ledger.unfinished_deliveries(state)[0]
        state = ledger.record_delivery(state, "a1", first["delivery_id"], "unknown",
                                       "2026-10-26T20:21:00+08:00", ["task/intent.json"], "before action")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            payload = Path(temporary) / "input.json"
            ledger.write_json(path, state)
            ledger.write_json(payload, {
                "expected_state_sha256": ledger.digest(state), "run_id": "a1",
                "delivery_id": first["delivery_id"], "status": "completed",
                "now": "2026-10-26T20:22:00+08:00", "evidence": ["task/return.json"],
                "reason": "step returned", "task_result": {"status": "task-defined return"},
            })
            args = ["--state", str(path), "--thread-id", THREAD, "--input", str(payload)]
            with contextlib.redirect_stdout(io.StringIO()):
                ledger.main(["delivery", *args])
            state = ledger.read_json(path)
            ledger.write_json(payload, {"expected_state_sha256": ledger.digest(state)})
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                ledger.main(["deliveries", *args])
            remaining = json.loads(output.getvalue())["deliveries"]
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["declaration"], "step two")
            self.assertEqual(state["parallel"]["runs"]["a1"]["status"], "finished")
            self.assertIsNone(ledger.next_wake(state, "2026-10-26T20:23:00+08:00"))

    def test_two_rules_for_one_task_keep_independent_coverage(self):
        old = legacy()
        old["rules"][1]["task"] = A
        state = ledger.observe(ledger.migrate(old, THREAD), "2026-10-26T20:00:00+08:00")
        state, manifest = reserve(state)
        self.assertEqual(len(manifest["coverage"]), 2)
        state = ledger.bind(state, "a1", manifest["expected_child_agent_id"])
        state = ledger.accept(state, receipt(manifest))
        self.assertEqual([r["last_processed_trigger"] for r in state["rules"]], ["2026-10-26T20:00:00+08:00"] * 2)

    def test_atomic_exclusive_files_are_idempotent_and_preserve_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "receipt.json"
            ledger.write_json(path, {"v": 1}, exclusive=True)
            ledger.write_json(path, {"v": 1}, exclusive=True)
            with self.assertRaises(ValueError):
                ledger.write_json(path, {"v": 2}, exclusive=True)
            self.assertEqual(ledger.read_json(path), {"v": 1})

    def test_cli_parent_hash_guard_and_child_receipt_never_writes_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            previous = Path.cwd()
            os.chdir(temporary)
            try:
                ledger.write_json("state.json", legacy())
                ledger.write_json("input.json", {"expected_state_sha256": "stale"})
                with self.assertRaises(ValueError):
                    ledger.main(["migrate", "--state", "state.json", "--thread-id", THREAD, "--input", "input.json"])
                self.assertEqual(ledger.read_json("state.json"), legacy())
                ledger.write_json("input.json", {"expected_state_sha256": ledger.digest(legacy())})
                with contextlib.redirect_stdout(io.StringIO()):
                    ledger.main(["migrate", "--state", "state.json", "--thread-id", THREAD, "--input", "input.json"])
                state, manifest = reserve(due())
                ledger.write_json(manifest["manifest_path"], manifest, exclusive=True)
                result = receipt(manifest)
                ledger.write_json("child.json", {"manifest_path": manifest["manifest_path"],
                                                 "child_agent_id": manifest["expected_child_agent_id"], "result": result})
                before = Path("state.json").read_bytes()
                with patch.object(ledger, "queue_completion", return_value={"status": "queued"}), contextlib.redirect_stdout(io.StringIO()):
                    ledger.main(["receipt", "--input", "child.json"])
                self.assertEqual(Path("state.json").read_bytes(), before)
                self.assertEqual(ledger.read_json(manifest["receipt_path"]), result)
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
