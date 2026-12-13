import contextlib
import copy
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_ledger import ledger, legacy, due, reserve, receipt, THREAD, A, B, ROOT


T = "2026-10-26T08:10:00+08:00"
R = "2026-10-26T08:11:00+08:00"
F = "2026-10-26T08:12:00+08:00"


def state():
    return ledger.migrate(legacy(), THREAD)


def book(s, identity="manual1", at=R, task=A):
    return ledger.reserve(s, task, at, "# task\n", "/root", ROOT, identity)


def finish(s, manifest, at=F, deliveries=None):
    s = ledger.bind(s, manifest["run_id"], manifest["expected_child_agent_id"])
    result = dict(round_finished=True, outcome="completed", finished_at=at,
                  summary="returned", evidence=["fixture-audit"], artifacts=[], blockers=[],
                  parent_delivery=deliveries or [])
    r = ledger.make_receipt(manifest, manifest["expected_child_agent_id"], result)
    return ledger.accept(s, r), r


class ManualTests(unittest.TestCase):
    def test_unavailable_scope_stays_queued_without_polling_or_obscuring_new_work(self):
        s = ledger.request_manual(ledger.stop(state(), T), A, "limited", T, "甲一项")
        s = ledger.check_manual(s, "limited", T, False, "仅支持整项")
        s = ledger.request_manual(ledger.migrate(s, THREAD), A, "limited", R, "甲一项")
        self.assertIsNone(ledger.next_wake(s, R))
        with self.assertRaises(ValueError):
            ledger.reserve(s, A, R, "task", "/root", ROOT, manual_ids=["limited"])
        other, manifest = book(ledger.request_manual(s, A, "other", R, "whole"))
        self.assertEqual([r["request_id"] for r in manifest["manual_requests"]], ["other"])
        with self.assertRaises(ValueError):
            ledger.check_manual(other, "other", R, False, "已派发")
        paused = ledger.check_manual(ledger.stop(s, R), "limited", F, True, "已支持")
        self.assertIsNone(ledger.next_wake(paused, F))
        ready = ledger.check_manual(s, "limited", F, True, "已支持")
        self.assertEqual(book(ready, at=F)[1]["manual_requests"][0]["scope"], "甲一项")

    def test_request_scope_survives_restart_and_selection(self):
        at = "2026-10-26T20:01:00+08:00"
        s = ledger.request_manual(due(), A, "one", at, "甲公告")
        s = ledger.request_manual(s, A, "two", at, "乙会议")
        s = ledger.migrate(s, THREAD)
        for scope in ("whole", " ", None, "乙会议"):
            with self.assertRaises(ValueError):
                ledger.request_manual(s, A, "one", at, scope)
        for options in ({}, {"manual_ids": ["one", "one"]}, {"manual_ids": ["bad"]},
                        {"include_automatic": "false"}, {"manual_ids": [], "include_automatic": False}):
            with self.assertRaises(ValueError):
                ledger.reserve(s, A, at, "task", "/root", ROOT, **options)
        before = s["parallel"]["tasks"][A]["pending"]
        s, first = ledger.reserve(s, A, at, "task", "/root", ROOT,
                                  manual_ids=["two"], include_automatic=False)
        self.assertEqual(ledger.triggers(first), [])
        self.assertEqual(first["manual_requests"], [{"request_id": "two", "requested_at": at, "scope": "乙会议"}])
        s, r = finish(ledger.migrate(s, THREAD), first, at)
        self.assertEqual(s["parallel"]["tasks"][A]["pending_manual"], ["one"])
        changed = copy.deepcopy(s)
        changed["parallel"]["manual_requests"]["two"]["scope"] = "whole"
        with self.assertRaises(ValueError):
            ledger.accept(changed, r)
        s, second = ledger.reserve(s, A, at, "task", "/root", ROOT, manual_ids=["one"])
        self.assertEqual(second["coverage"], before)
        self.assertEqual(second["manual_requests"][0]["scope"], "甲公告")

    def test_unresolved_legacy_scope_neither_wakes_nor_blocks_other_requests(self):
        s = ledger.request_manual(ledger.stop(state(), T), A, "old", T, "whole")
        del s["parallel"]["manual_requests"]["old"]["scope"]
        self.assertIsNone(ledger.next_wake(s, T))
        new = ledger.request_manual(s, A, "new", T, "whole")
        selected, m = book(new)
        self.assertEqual([item["request_id"] for item in m["manual_requests"]], ["new"])
        self.assertEqual(selected["parallel"]["tasks"][A]["pending_manual"], ["old"])
        self.assertIsNotNone(ledger.next_wake(selected, R))
        stopped = ledger.stop(s, R)
        restored = ledger.request_manual(stopped, A, "old", F, "甲", restore_evidence="original")
        self.assertEqual(restored["parallel"]["manual_requests"]["old"]["status"], "paused")
        self.assertIsNone(ledger.next_wake(restored, F))
        with self.assertRaises(ValueError):
            book(restored, at=F)

    def test_legacy_pending_requires_evidence_and_old_active_keeps_original_hash(self):
        s = ledger.request_manual(state(), A, "old", T, "whole")
        del s["parallel"]["manual_requests"]["old"]["scope"]
        with self.assertRaises(ValueError):
            book(s)
        with self.assertRaises(ValueError):
            ledger.request_manual(s, A, "old", R, "whole")
        s = ledger.request_manual(s, A, "old", R, "甲", restore_evidence="fixed-original")
        s, m = book(s)
        self.assertEqual(m["manual_requests"][0]["requested_at"], T)
        del s["parallel"]["manual_requests"]["old"]["scope"]
        del m["manual_requests"][0]["scope"]
        m.pop("manifest_sha256")
        m["manifest_sha256"] = ledger.digest(m)
        completed, _ = finish(ledger.migrate(s, THREAD), m)
        self.assertEqual(completed["parallel"]["runs"][m["run_id"]]["manifest"], m)

    def test_redelivery_preserves_first_request_and_terminal_identity(self):
        s = ledger.request_manual(state(), A, "request-1", T, scope="whole")
        self.assertEqual(ledger.request_manual(s, A, "request-1", F, scope="whole"), s)
        with self.assertRaises(ValueError):
            ledger.request_manual(s, B, "request-1", F, scope="whole")
        s, m = book(s)
        s, r = finish(s, m)
        self.assertEqual(ledger.request_manual(s, A, "request-1", F, scope="whole"), s)
        self.assertEqual(ledger.accept(s, r), s)
        self.assertEqual(s["parallel"]["manual_requests"]["request-1"]["status"], "finished")

    def test_pure_manual_without_enabled_rule_keeps_cron_watermarks(self):
        s = state()
        before = copy.deepcopy(s["parallel"]["rules"])
        manual_task = "config/schedule/tasks/manual-only.md"
        s = ledger.request_manual(s, manual_task, "request-1", T, scope="whole")
        s, m = book(s, task=manual_task)
        self.assertEqual(m["coverage"], {})
        self.assertEqual(m["startup"], [])
        self.assertEqual(m["manual_requests"], [{"request_id": "request-1", "requested_at": T, "scope": "whole"}])
        s, r = finish(s, m)
        self.assertEqual(r["manual_requests"], m["manual_requests"])
        self.assertEqual(s["parallel"]["rules"], before)
        self.assertEqual(s["last_processed_wake"], legacy()["last_processed_wake"])

    def test_busy_requests_go_to_next_round_and_pending_ids_coalesce(self):
        s = ledger.request_manual(state(), A, "first", T, scope="whole")
        s, first = book(s)
        for identity in ["second", "third"]:
            s = ledger.request_manual(s, A, identity, F, scope="whole")
        with self.assertRaises(ValueError):
            book(s, "overlap")
        self.assertEqual([x["request_id"] for x in first["manual_requests"]], ["first"])
        s, _ = finish(s, first, at="2026-10-26T08:13:00+08:00")
        s, second = book(s, "manual2", "2026-10-26T08:14:00+08:00")
        self.assertEqual([x["request_id"] for x in second["manual_requests"]], ["second", "third"])
        self.assertEqual(s["parallel"]["tasks"][A]["pending_manual"], [])

    def test_manual_cron_and_startup_merge_only_reserved_coverage(self):
        old = legacy()
        old["started_at"] = "2026-10-26T20:00:00+08:00"
        for rule in old["rules"]:
            rule.update(effective_at=old["started_at"], last_processed_trigger=None)
        s = ledger.migrate(old, THREAD, fresh_start=True)
        s = ledger.request_manual(s, A, "manual", "2026-10-26T20:01:00+08:00", scope="whole")
        s, m = book(s, at="2026-10-26T20:02:00+08:00")
        self.assertTrue(m["coverage"])
        self.assertEqual(m["startup"], [old["started_at"]])
        s = ledger.observe(s, "2026-10-26T21:00:00+08:00")
        s, _ = finish(s, m, "2026-10-26T21:01:00+08:00")
        identity = next(iter(m["coverage"]))
        self.assertEqual(s["parallel"]["rules"][identity]["last_processed_trigger"], old["started_at"])
        self.assertEqual(s["parallel"]["tasks"][A]["pending"][identity]["last"], "2026-10-26T21:00:00+08:00")

    def test_stop_pauses_existing_requests_and_new_request_runs_once(self):
        s = ledger.request_manual(due(), A, "before-stop", "2026-10-26T20:01:00+08:00", scope="whole")
        s = ledger.stop(s, "2026-10-26T20:02:00+08:00")
        cron = copy.deepcopy(s["parallel"]["tasks"][A]["pending"])
        self.assertIsNone(ledger.next_wake(s, "2026-10-26T20:02:00+08:00"))
        with self.assertRaises(ValueError):
            book(s, at="2026-10-26T20:03:00+08:00")
        s = ledger.request_manual(s, A, "after-stop", "2026-10-26T20:03:00+08:00", scope="whole")
        self.assertEqual(ledger.next_wake(s, "2026-10-26T20:03:00+08:00"), "2026-10-26T20:04:00+08:00")
        s, m = book(s, at="2026-10-26T20:04:00+08:00")
        self.assertEqual(m["coverage"], {})
        self.assertEqual(m["startup"], [])
        self.assertEqual([x["request_id"] for x in m["manual_requests"]], ["after-stop"])
        s, _ = finish(s, m, "2026-10-26T20:05:00+08:00")
        self.assertEqual(s["status"], "stopped")
        self.assertEqual(s["parallel"]["tasks"][A]["pending"], cron)
        self.assertEqual(s["parallel"]["manual_requests"]["before-stop"]["status"], "paused")
        self.assertIsNone(ledger.next_wake(s, "2026-10-26T20:06:00+08:00"))
        rules = [{k: r[k] for k in ("task", "expression")} for r in s["rules"]]
        s = ledger.start(s, rules, [A], "2026-10-26T21:00:00+08:00", "explicit start")
        self.assertEqual(s["parallel"]["manual_requests"]["before-stop"]["status"], "pending")

    def test_stop_preserves_active_run_but_pauses_queued_manual(self):
        s = ledger.request_manual(state(), A, "active", T, scope="whole")
        s, m = book(s)
        s = ledger.request_manual(s, A, "queued", F, scope="whole")
        s = ledger.stop(s, "2026-10-26T08:13:00+08:00")
        self.assertEqual(s["parallel"]["manual_requests"]["queued"]["status"], "paused")
        self.assertEqual(ledger.next_wake(s, "2026-10-26T08:13:00+08:00"), "2026-10-26T08:14:00+08:00")
        s, _ = finish(s, m, "2026-10-26T08:14:00+08:00")
        self.assertIsNone(ledger.next_wake(s, "2026-10-26T08:15:00+08:00"))

    def test_manual_parent_delivery_stays_durable_without_restarting_stopped_wait(self):
        s = ledger.stop(state(), "2026-10-26T08:05:00+08:00")
        s = ledger.request_manual(s, A, "notify", T, scope="whole")
        s, m = book(s)
        s, r = finish(s, m, deliveries=[{"action": "fixture-notification"}])
        d = ledger.unfinished_deliveries(s)[0]
        self.assertIsNone(ledger.next_wake(s, F))
        s = ledger.record_delivery(s, m["run_id"], d["delivery_id"], "unknown", F,
                                   ["fixture-intent"], "before action")
        self.assertEqual(ledger.accept(s, r), s)
        self.assertEqual(ledger.request_manual(s, A, "notify", F, scope="whole"), s)
        self.assertIsNone(ledger.next_wake(s, F))
        s = ledger.record_delivery(s, m["run_id"], d["delivery_id"], "completed",
                                   "2026-10-26T08:13:00+08:00", ["fixture-return"], "returned",
                                   {"status": "submitted"})
        self.assertEqual(ledger.accept(s, r), s)
        self.assertIsNone(ledger.next_wake(s, "2026-10-26T08:14:00+08:00"))

    def test_cancellation_is_terminal_and_does_not_terminate_dispatched_run(self):
        s = ledger.request_manual(state(), A, "cancel", T, scope="whole")
        s = ledger.stop(s, R)
        s = ledger.cancel_manual(s, "cancel", F, "task deleted")
        self.assertEqual(s["parallel"]["tasks"][A]["pending_manual"], [])
        self.assertEqual(ledger.cancel_manual(s, "cancel", F, "retry"), s)
        self.assertEqual(ledger.request_manual(s, A, "cancel", F, scope="whole"), s)
        s = ledger.request_manual(s, A, "new", F, scope="whole")
        s, _ = book(s, at="2026-10-26T08:13:00+08:00")
        with self.assertRaises(ValueError):
            ledger.cancel_manual(s, "new", "2026-10-26T08:14:00+08:00", "active")

    def test_removing_cron_does_not_revoke_explicit_manual_request(self):
        s = ledger.request_manual(state(), A, "manual", T, scope="whole")
        s = ledger.reconfigure(s, [], R, "remove cron only", startup_tasks=[])
        self.assertEqual(ledger.next_wake(s, R), F)
        s, m = book(s)
        s, _ = finish(s, m)
        self.assertIsNone(ledger.next_wake(s, F))

    def test_manual_identity_and_binding_tampering_are_rejected(self):
        s = ledger.request_manual(state(), A, "manual", T, scope="whole")
        with self.assertRaises(ValueError):
            book(s, at="2026-10-26T08:09:00+08:00")
        s, m = book(s)
        bound = ledger.bind(s, m["run_id"], m["expected_child_agent_id"])
        r = ledger.make_receipt(m, m["expected_child_agent_id"], {
            "round_finished": True, "outcome": "completed", "finished_at": F,
            "summary": "returned", "evidence": ["fixture"], "artifacts": [], "blockers": [], "parent_delivery": []})
        bad = copy.deepcopy(r)
        bad["manual_requests"][0]["request_id"] = "another"
        with self.assertRaises(ValueError):
            ledger.accept(bound, bad)
        bad_state = copy.deepcopy(bound)
        bad_state["parallel"]["manual_requests"]["manual"]["run_id"] = "another"
        with self.assertRaises(ValueError):
            ledger.accept(bad_state, r)
        for identity in ["", None, [], "a/b", " " * 3]:
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                ledger.request_manual(state(), A, identity, T, scope="whole")

    def test_old_manifest_receipt_hashes_and_migration_remain_compatible(self):
        s, m = reserve(due())
        r = receipt(m)
        self.assertNotIn("manual_requests", m)
        self.assertNotIn("manual_requests", r)
        self.assertEqual(m["manifest_sha256"], "e01c6b60ef1f0a935d8ae551f1ba81e1167f66c4d506fc60be55bb8506680b5b")
        self.assertEqual(ledger.digest(r), "829474b47b593f501602d0253a858b3c80ce495e1b930438070f17f3aecbcf2d")
        s["parallel"].pop("manual_requests")
        for task in s["parallel"]["tasks"].values():
            task.pop("pending_manual")
        original_run = copy.deepcopy(s["parallel"]["runs"])
        migrated = ledger.migrate(s, THREAD)
        self.assertEqual(migrated["parallel"]["runs"], original_run)
        self.assertEqual(ledger.migrate(migrated, THREAD), migrated)

    def test_cli_manual_request_reserve_receipt_accept_and_stale_guard(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            Path(A).parent.mkdir(parents=True)
            Path(A).write_text("# fixture task\n")
            ledger.write_json("state.json", state())

            def operation(name, values):
                current = ledger.read_json("state.json")
                ledger.write_json("input.json", {"expected_state_sha256": ledger.digest(current), **values})
                with contextlib.redirect_stdout(io.StringIO()):
                    ledger.main([name, "--state", "state.json", "--thread-id", THREAD, "--input", "input.json"])
                return ledger.read_json("state.json")

            s = operation("request-manual", {"scope": "whole", "task": A, "request_id": "cli", "now": T})
            operation("request-manual", {"scope": "whole", "task": A, "request_id": "cli", "now": F})
            self.assertEqual(ledger.read_json("state.json"), s)
            operation("check-manual", dict(request_id="cli", now=R, ready=False, basis="待核"))
            s = operation("check-manual", dict(request_id="cli", now=R, ready=True, basis="已核"))
            self.assertTrue(s["parallel"]["manual_requests"]["cli"]["dispatch_check"]["ready"])
            # Another legitimate task file must not become this run's instructions.
            with tempfile.NamedTemporaryFile(dir=Path(A).parent, suffix=".md") as other:
                with self.assertRaisesRegex(ValueError, "任务文件不一致"):
                    operation("reserve", {"task": A, "now": R, "definition_path": other.name,
                                          "parent_agent_path": "/root", "run_root": ROOT, "run_id": "wrong"})
                self.assertEqual(ledger.read_json("state.json"), s)
                self.assertFalse((Path(ROOT) / "wrong").exists())
            s = operation("reserve", {"task": A, "now": R, "definition_path": A,
                                      "parent_agent_path": "/root", "run_root": ROOT, "run_id": "cli1"})
            m = s["parallel"]["runs"]["cli1"]["manifest"]
            operation("bind", {"run_id": "cli1", "child_agent_id": m["expected_child_agent_id"]})
            result = dict(round_finished=True, outcome="completed", finished_at=F, summary="returned",
                          evidence=["fixture"], artifacts=[], blockers=[], parent_delivery=[])
            ledger.write_json("child.json", {"manifest_path": m["manifest_path"],
                                             "child_agent_id": m["expected_child_agent_id"], "result": result})
            before = Path("state.json").read_bytes()
            with patch.object(ledger, "queue_completion", return_value={"status": "queued"}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ledger.main(["receipt", "--input", "child.json"]), 0)
            self.assertEqual(Path("state.json").read_bytes(), before)
            s = operation("accept", {"receipt_path": m["receipt_path"]})
            self.assertEqual(s["parallel"]["manual_requests"]["cli"]["status"], "finished")
            with self.assertRaises(ValueError):
                ledger.main(["accept", "--state", "state.json", "--thread-id", THREAD, "--input", "input.json"])
            before = Path("state.json").read_bytes()
            with self.assertRaises(ValueError):
                operation("request-manual", {"scope": "whole", "task": B, "request_id": "missing-file", "now": F})
            self.assertEqual(Path("state.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
