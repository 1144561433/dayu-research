"""Synthetic packs only; these cases carry no company financial conclusions."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.research_tools.artifacts import sha256_bytes
from src.research_tools.review_inputs import write_review_inputs
from src.research_tools.review_pack import ROOT, inspect_review_pack, load_review_pack, main

ENTITY = "entity_00000000-0000-4000-8000-000000000001"
OTHER = "entity_00000000-0000-4000-8000-000000000002"
SOURCE = "source_00000000-0000-4000-8000-000000000001"
DATA = "data_00000000-0000-4000-8000-000000000001"
ADJUSTMENT = "adjustment_00000000-0000-4000-8000-000000000001"


def synthetic_pack():
    """A modern three-file fixture with fully explicit, artificial context."""
    subject = {"id": ENTITY, "name": "Synthetic example, not a financial disclosure"}
    period = {"label": "2024FY", "start": "2024-01-01", "end": "2024-12-31"}
    raw = {"schema_version": "0.2.0", "subject": deepcopy(subject), "source": {
        "id": SOURCE, "title": "Synthetic annual report", "source_type": "company_filing",
        "publisher": {"name": subject["name"]}, "published_at": "2025-02-01",
        "url": "https://example.invalid/synthetic"}, "records": [{
        "id": DATA, "origin": "source", "label": "Synthetic expense",
        "value": {"kind": "decimal", "raw": "20", "decimal": "20"},
        "context": {"period": deepcopy(period), "unit": "USD", "scale": "1", "currency": "USD", "unknowns": []}}]}
    normalize = {"schema_version": "0.2.0", "kind": "normalize", "subject": deepcopy(subject), "records": [{
        "id": ADJUSTMENT, "item": "Synthetic adjustment", "period": {**period, "basis": "cumulative"},
        "adjust": True, "fact_status": "complete", "target_record_id": DATA,
        "amount": {"value": "5", "unit": "USD", "scale": "1", "currency": "USD", "origin": "source"},
        "direction": "subtract", "sources": [{"source_id": SOURCE, "name": "Synthetic annual report",
        "locator": "Synthetic note 1", "quote": "Synthetic only"}], "note": "Synthetic decision",
        "review_ref": "synthetic-review#1"}]}
    notes = {"schema_version": "0.1.0", "kind": "reading_notes", "subject": deepcopy(subject),
        "covered_sources": [{"source_id": SOURCE, "content_sha256": "0" * 64}],
        "notes": [{"id": "synthetic-note-1", "category": "其他使用限制", "record_ids": [DATA],
        "source_ids": [SOURCE], "summary": "Artificial example", "scope": "Artificial scope",
        "basis": [{"kind": "review_conclusion", "text": "Artificial", "reference": "synthetic-review#1"}]}],
        "source_availability": []}
    return {"raw": raw, "normalize": normalize, "reading_notes": notes}


class ReviewPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="review-pack-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.pack = synthetic_pack()

    def write_pack(self, pack=None, extras=()):
        pack = deepcopy(self.pack if pack is None else pack)
        entries = []
        for kind, value in pack.items():
            if kind == "reading_notes" and "raw" in pack:
                value["covered_sources"][0]["content_sha256"] = sha256_bytes((self.directory / "raw.json").read_bytes())
            path = self.directory / (kind + ".json")
            path.write_text(json.dumps(value))
            entries.append({"kind": kind, "path": path.name, "sha256": sha256_bytes(path.read_bytes()),
                            "record_count": len(value["notes" if kind == "reading_notes" else "records"])})
        entries += list(extras)
        self.manifest = {"manifest_version": "1", "subject_id": ENTITY, "files": entries}
        return self.write_manifest()

    def write_manifest(self):
        path = self.directory / "manifest.json"
        path.write_text(json.dumps(self.manifest))
        return path

    def codes(self, report):
        return {d["code"] for d in report["diagnostics"]}

    def draft(self, **changes):
        work = ROOT / "orch/workpapers"
        work.mkdir(parents=True, exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(folder.cleanup)
        raw = self.pack["raw"]
        args = dict(subject=raw["subject"], raw_files=[("annual.json", raw)],
                    reported_source_ids=[SOURCE], adjustments=self.pack["normalize"]["records"],
                    notes=self.pack["reading_notes"]["notes"], source_availability=[])
        return write_review_inputs(Path(folder.name) / "draft", **{**args, **changes})

    def test_draft_projects_companion_subject_and_binds_exact_bytes(self):
        raw = self.pack["raw"]
        raw["subject"]["identifiers"] = [{"scheme": "example", "value": "001"}]
        before = deepcopy(self.pack)
        path = self.draft()
        self.assertEqual(before, self.pack)
        manifest = json.loads(path.read_bytes())
        packets = {}
        for entry in manifest["files"]:
            content = (path.parent / entry["path"]).read_bytes()
            self.assertEqual(entry["sha256"], sha256_bytes(content))
            packets[entry["kind"]] = json.loads(content)
        self.assertEqual(packets["raw"], raw)
        self.assertEqual(packets["normalize"], self.pack["normalize"])
        self.assertEqual(packets["reading_notes"]["subject"], self.pack["reading_notes"]["subject"])
        self.assertEqual(packets["reading_notes"]["source_availability"], [])
        self.assertEqual(inspect_review_pack(path)["diagnostics"], [])

    def test_draft_preserves_declared_coverage_and_publication_evidence(self):
        raw = self.pack["raw"]
        raw["source"]["published_at"] = None
        extra = deepcopy(raw)
        extra["source"]["id"] = SOURCE[:-1] + "2"
        extra["records"][0]["id"] = DATA[:-1] + "2"
        self.pack["reading_notes"]["notes"][0]["source_ids"].append(extra["source"]["id"])
        evidence = [{"source_id": SOURCE, "public_by": "2025-02-03",
                     "basis": self.pack["reading_notes"]["notes"][0]["basis"]}]
        path = self.draft(raw_files=[("补充.json", extra), ("年报.json", raw)], source_availability=evidence)
        notes = json.loads((path.parent / "读取附注.json").read_bytes())
        self.assertEqual(notes["source_availability"], evidence)
        digest = sha256_bytes((path.parent / "Raw/年报.json").read_bytes())
        self.assertEqual(notes["covered_sources"], [{"source_id": SOURCE, "content_sha256": digest}])
        self.assertEqual(inspect_review_pack(path)["diagnostics"], [])
        self.assertIn("target_not_reported", self.codes(inspect_review_pack(self.draft(reported_source_ids=[]))))

    def test_draft_rejects_ambiguous_inputs_and_never_replaces_files(self):
        raw = self.pack["raw"]
        for bad in [dict(raw_files=[]), dict(reported_source_ids=["absent"]),
                    dict(reported_source_ids=[SOURCE, SOURCE]), dict(source_availability=None),
                    dict(subject={"id": OTHER, "name": "Other"}), dict(raw_files=[("../bad.json", raw)]),
                    dict(raw_files=[("one.json", raw), ("two.json", raw)])]:
            with self.subTest(keys=bad.keys()), self.assertRaises(ValueError):
                self.draft(**bad)
        path = self.draft()
        args = dict(subject=raw["subject"], raw_files=[("one.json", raw)], reported_source_ids=[SOURCE],
                    adjustments=[], notes=[], source_availability=[])
        with self.assertRaises(FileExistsError):
            write_review_inputs(path.parent, **args)
        with self.assertRaises(ValueError):
            write_review_inputs(self.directory / "outside", **args)

    def test_previous_reuses_only_raw_structure_and_rechecks_changed_inputs(self):
        first = load_review_pack(self.write_pack())
        session = first._raw_validation
        with patch.object(session, "_validator", wraps=session._validator) as checker:
            self.manifest["reported_source_ids"] = []
            second = load_review_pack(self.write_manifest(), previous=first)
            self.assertEqual(checker.iter_errors.call_count, 0)
            self.assertTrue({"target_not_reported", "reading_notes_validation"} <= self.codes(second.report))
            self.pack["raw"]["records"][0]["value"]["decimal"] = "bad"
            third = load_review_pack(self.write_pack(), previous=second)
            self.assertEqual(checker.iter_errors.call_count, 1)
            self.assertIn("schema_validation", self.codes(third.report))
            self.assertEqual(third.record_matches(DATA), ())
            self.assertEqual(first.report["diagnostics"], [])
            self.assertEqual(len(first.record_matches(DATA)), 1)

    def test_reformatted_raw_still_invalidates_old_notes_coverage(self):
        first = load_review_pack(self.write_pack())
        raw = self.directory / "raw.json"
        raw.write_bytes(raw.read_bytes() + b"\n")
        self.manifest["files"][0]["sha256"] = sha256_bytes(raw.read_bytes())
        path = self.write_manifest()
        report = load_review_pack(path, previous=first).report
        self.assertEqual(self.codes(report), {"reading_notes_validation"})
        self.assertEqual(report["diagnostics"], inspect_review_pack(path)["diagnostics"])

    def test_previous_never_supplies_files_or_bypasses_version_checks(self):
        from src.research_tools import review_pack
        path = self.write_pack()
        first = load_review_pack(path)
        with self.assertRaises(TypeError):
            load_review_pack(path, previous=first.report)
        validators, ids = review_pack._validators()
        ids[0]["sha256"] = "0" * 64
        with patch.object(review_pack, "_validators", return_value=(validators, ids)):
            self.assertIsNot(load_review_pack(path, previous=first)._raw_validation, first._raw_validation)
        (self.directory / "raw.json").write_text("changed")
        second = load_review_pack(path, previous=first)
        self.assertIn("input_hash_changed", self.codes(second.report))
        self.assertEqual(second.record_matches(DATA), ())
        self.manifest["subject_id"] = OTHER
        self.assertIsNot(load_review_pack(self.write_manifest(), previous=first)._raw_validation,
                         first._raw_validation)

    def test_opt_in_reference_check_uses_declared_base_and_hash_binding(self):
        self.pack['normalize']['records'][0]['review_ref'] = 'review.md#decision'
        self.pack['reading_notes']['notes'][0]['review_ref'] = 'missing.md'
        self.write_pack()
        evidence = self.directory / 'evidence'
        evidence.mkdir()
        (evidence / 'review.md').write_text('# Decision\n')
        self.manifest['files'][1].update(reference_pointers=['/records/0/review_ref'], reference_base='evidence')
        self.manifest['files'][2]['reference_pointers'] = ['/notes/0/review_ref']
        report = inspect_review_pack(self.write_manifest())
        self.assertEqual(report['local_reference_checks'][0]['references'][0]['status'], 'checked')
        self.assertIn('review_reference_missing_local_target', self.codes(report))
        (self.directory / 'normalize.json').write_text('{}')
        report = inspect_review_pack(self.write_manifest())
        self.assertEqual(len(report['local_reference_checks']), 1)
        self.assertIn('input_hash_changed', self.codes(report))

    def test_invalid_raw_explains_blocked_references_without_becoming_facts(self):
        self.pack['raw']['records'][0]['value']['decimal'] = '0.23)'
        snapshot = load_review_pack(self.write_pack())
        report = snapshot.report
        self.assertEqual(snapshot.record_matches(DATA), ())
        self.assertEqual(snapshot.source_matches(SOURCE), ())
        self.assertEqual(report['normalize_target_checks'][0]['target_status'], 'blocked_invalid_input')
        self.assertIn('target_blocked_invalid_input', self.codes(report))
        self.assertIn('source_blocked_invalid_input', self.codes(report))
        self.assertNotIn('target_not_found', self.codes(report))
        self.assertNotIn('supplemental_source_unverified', self.codes(report))
        self.assertEqual(report['summary']['invalid_raw_dependencies'], [{
            'file': 0, 'reason': 'schema_validation', 'normalize_targets_blocked': 1,
            'normalize_sources_blocked': 1}])
        root = next(d for d in report['diagnostics'] if d['code'] == 'schema_validation')
        self.assertIn('records/0/value/decimal', root['message'])
        self.assertIn('0.23)', root['message'])
        self.pack['raw']['records'][0]['value']['decimal'] = '20'
        fixed = load_review_pack(self.write_pack())
        self.assertEqual(fixed.report['diagnostics'], [])
        self.assertEqual(len(fixed.record_matches(DATA)), 1)

    def test_invalid_raw_malformed_id_inventory_does_not_break_other_checks(self):
        self.pack['raw']['source'] = None
        self.pack['raw']['records'] = [None, {'id': []}]
        report = inspect_review_pack(self.write_pack())
        self.assertIn('schema_validation', self.codes(report))
        self.assertIn('target_not_found', self.codes(report))
        self.assertIn('supplemental_source_unverified', self.codes(report))

    def test_each_raw_structure_is_checked_once_including_reading_notes(self):
        from src.research_tools import review_pack
        validators, identities = review_pack._validators()
        session = validators['raw'].ValidationSession()
        with patch.object(session, '_validator', wraps=session._validator) as structural, \
                patch.object(validators['raw'], 'ValidationSession', return_value=session), \
                patch.object(review_pack, '_validators', return_value=(validators, identities)):
            report = inspect_review_pack(self.write_pack())
        self.assertEqual(report['diagnostics'], [])
        self.assertEqual(structural.iter_errors.call_count, 1)

    def test_modern_full_pack_clear_and_snapshot_identity(self):
        report = inspect_review_pack(self.write_pack())
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["summary"]["status"], "selected_mechanical_checks_clear")
        self.assertEqual(report["summary"]["research_decisions_and_business_approval"], "not_checked")
        self.assertEqual(report["files"][0]["sha256"], self.manifest["files"][0]["sha256"])
        self.assertEqual(report["normalize_target_checks"][0]["target_status"], "resolved")
        self.assertTrue(all(c["status"] == "equal" for c in report["normalize_target_checks"][0]["comparisons"]))

    def test_repeated_queries_read_each_input_once_and_return_detached_values(self):
        from src.research_tools import review_pack
        manifest = self.write_pack()
        self.manifest["files"].append(self.manifest["files"][0])
        manifest = self.write_manifest()
        original = review_pack.read_bytes_checked
        reads = []
        def observe(path, *args, **kwargs):
            reads.append(str(Path(path).resolve()))
            return original(path, *args, **kwargs)
        with patch.object(review_pack, "read_bytes_checked", side_effect=observe):
            snapshot = load_review_pack(manifest)
            for _ in range(20):
                match, = snapshot.record_matches(DATA)
                self.assertEqual(match["file"]["source_id"], SOURCE)
                self.assertEqual(match["record"], self.pack["raw"]["records"][0])
            self.assertEqual(reads.count(str((self.directory / "raw.json").resolve())), 1)
            self.assertEqual(reads.count(str(manifest.resolve())), 1)
        self.assertIn("duplicate_file", self.codes(snapshot.report))
        match["record"]["value"]["decimal"] = "999"
        source, = snapshot.source_matches(SOURCE)
        source["package"]["source"]["id"] = "changed"
        report = snapshot.report
        report["diagnostics"].clear()
        (self.directory / "raw.json").write_text("changed live input")
        self.assertEqual(snapshot.record_matches(DATA)[0]["record"]["value"]["decimal"], "20")
        self.assertEqual(snapshot.source_matches(SOURCE)[0]["package"]["source"]["id"], SOURCE)
        self.assertIn("duplicate_file", self.codes(snapshot.report))
        self.assertEqual(snapshot.record_ids, (DATA,))
        self.assertEqual(snapshot.source_ids, (SOURCE,))
        self.assertEqual(snapshot.record_matches("not-selected"), ())

    def test_snapshot_preserves_conflicting_matches_without_first_match_selection(self):
        self.write_pack()
        second = deepcopy(self.pack["raw"])
        second["records"][0]["value"].update(raw="21", decimal="21")
        path = self.directory / "other.json"
        path.write_text(json.dumps(second))
        self.manifest["files"].append({"kind": "raw", "path": path.name})
        snapshot = load_review_pack(self.write_manifest())
        self.assertEqual([m["record"]["value"]["decimal"] for m in snapshot.record_matches(DATA)], ["20", "21"])
        self.assertEqual(len(snapshot.source_matches(SOURCE)), 2)
        self.assertIn("target_ambiguous", self.codes(snapshot.report))

    def test_snapshot_excludes_files_with_failed_declared_expectations(self):
        cases = [("source_id", "wrong", "source_manifest_mismatch"),
                 ("record_count", 2, "record_count_mismatch"),
                 ("record_ids", [], "record_inventory_mismatch"),
                 ("sha256", "0" * 64, "input_hash_changed")]
        for field, value, code in cases:
            with self.subTest(field=field):
                self.write_pack()
                self.manifest["files"][0][field] = value
                snapshot = load_review_pack(self.write_manifest())
                self.assertEqual(snapshot.record_matches(DATA), ())
                self.assertEqual(snapshot.source_ids, ())
                self.assertIn(code, self.codes(snapshot.report))
        self.pack["raw"]["subject"]["id"] = OTHER
        snapshot = load_review_pack(self.write_pack())
        self.assertEqual(snapshot.record_ids, ())
        self.assertIn("subject_mismatch", self.codes(snapshot.report))

    def test_snapshot_keeps_actual_context_missing_and_zero_without_inference(self):
        raw = self.pack["raw"]
        first = raw["records"][0]
        first["value"].update(raw="0", decimal="0")
        first["context"]["period"] = {"label": "2017Q1", "start": "2017-01-01", "end": "2017-03-31"}
        other = deepcopy(first)
        other["id"] = DATA[:-1] + "2"
        other["context"].update(unit="CNY", currency="CNY")
        other["value"] = {"kind": "missing", "raw": "-", "reason": "unknown"}
        raw["records"].append(other)
        snapshot = load_review_pack(self.write_pack({"raw": raw}))
        self.assertEqual(snapshot.record_matches(DATA)[0]["record"], first)
        self.assertEqual(snapshot.record_matches(other["id"])[0]["record"], other)
        self.assertEqual(snapshot.record_matches(first["label"]), ())
        for bad in (None, "", [], 1):
            with self.assertRaises(ValueError):
                snapshot.record_matches(bad)

    def test_empty_set_and_empty_packets_are_not_pass(self):
        self.manifest = {"manifest_version": "1", "subject_id": ENTITY, "files": []}
        self.assertIn("empty_file_set", self.codes(inspect_review_pack(self.write_manifest())))
        self.pack["raw"]["records"] = []
        self.assertIn("empty_records", self.codes(inspect_review_pack(self.write_pack())))

    def test_mixed_raw_coverage_is_declared_independently_from_note_references(self):
        supplement = deepcopy(self.pack['raw'])
        sid = 'source_00000000-0000-4000-8000-000000000099'
        rid = 'data_00000000-0000-4000-8000-000000000099'
        supplement['source']['id'] = sid
        supplement['records'][0]['id'] = rid
        path = self.directory/'supplement.json'
        path.write_text(json.dumps(supplement))
        self.pack['reading_notes']['notes'][0]['record_ids'].append(rid)
        self.write_pack(extras=[{'kind': 'raw', 'path': path.name}])
        self.manifest['reported_source_ids'] = [SOURCE]
        self.assertEqual([], inspect_review_pack(self.write_manifest())['diagnostics'])
        self.manifest['reported_source_ids'] = [SOURCE, sid]
        self.assertIn('reading_notes_validation', self.codes(inspect_review_pack(self.write_manifest())))
        self.manifest['reported_source_ids'] = ['unknown']
        self.assertIn('reading_notes_validation', self.codes(inspect_review_pack(self.write_manifest())))

    def test_reported_sources_apply_without_notes(self):
        self.pack.pop('reading_notes')
        self.write_pack()
        self.manifest['reported_source_ids'] = [SOURCE]
        self.assertEqual([], inspect_review_pack(self.write_manifest())['diagnostics'])
        for sources in ([], ['unknown']):
            self.manifest['reported_source_ids'] = sources
            report = inspect_review_pack(self.write_manifest())
            self.assertIn('target_not_reported', self.codes(report))
            if sources:
                self.assertIn('reported_source_missing', self.codes(report))

    def test_duplicate_id_across_files_cannot_resolve_target(self):
        self.write_pack()
        second = self.directory / "raw-copy.json"
        second.write_bytes((self.directory / "raw.json").read_bytes())
        self.manifest["files"].append({"kind": "raw", "path": second.name})
        report = inspect_review_pack(self.write_manifest())
        self.assertTrue({"duplicate_id", "target_ambiguous", "raw_batch_validation"} <= self.codes(report))
        self.assertTrue(next(d for d in report["diagnostics"] if d["code"] == "duplicate_id")["content_equal"])

    def test_conflicting_duplicate_normalize_id(self):
        self.write_pack()
        second = deepcopy(self.pack["normalize"])
        second["records"][0]["note"] = "Different synthetic text"
        path = self.directory / "normalize2.json"
        path.write_text(json.dumps(second))
        self.manifest["files"].append({"kind": "normalize", "path": path.name})
        report = inspect_review_pack(self.write_manifest())
        conflict = next(d for d in report["diagnostics"] if d["code"] == "duplicate_id")
        self.assertFalse(conflict["content_equal"])

    def test_wrong_subject_period_currency_and_unit(self):
        item = self.pack["normalize"]["records"][0]
        self.pack["normalize"]["subject"]["id"] = OTHER
        item["period"]["end"] = "2024-11-30"
        item["amount"].update(currency="CNY", unit="CNY", scale="1000")
        report = inspect_review_pack(self.write_pack())
        self.assertTrue({"subject_mismatch", "target_subject_mismatch", "target_field_different", "source_subject_mismatch"} <= self.codes(report))
        changed = {d.get("field") for d in report["diagnostics"] if d["code"] == "target_field_different"}
        self.assertEqual(changed, {"period.end", "amount.unit", "amount.currency", "amount.scale"})

    def test_unknown_context_missing_value_and_null_amount_are_not_zero(self):
        self.pack["raw"]["records"][0]["value"] = {"kind": "missing", "raw": "not disclosed", "reason": "unknown"}
        self.pack["raw"]["records"][0]["context"]["period"] = {"label": None}
        item = self.pack["normalize"]["records"][0]
        item.update(fact_status="gap", amount=None, direction=None,
                    execution={"status": "unavailable", "reason": "unquantified", "detail": "Synthetic fact gap"})
        report = inspect_review_pack(self.write_pack())
        self.assertTrue({"target_value_missing", "target_field_unknown"} <= self.codes(report))
        summary = report["summary"]
        self.assertEqual(summary["normalize_declared_states"], {"adjust=true,fact_status=gap": 1})
        self.assertEqual(summary["normalize_null_amounts"], 1)
        self.assertEqual(summary["raw_missing_values"], 1)
        self.assertEqual(summary["raw_explicit_zero_decimal_values"], 0)
        self.assertEqual(report["normalize_target_checks"][0]["amount_state"], "null_not_zero")

    def test_no_guess_of_pending_decision_or_missing_fact_status(self):
        del self.pack["normalize"]["records"][0]["fact_status"]
        report = inspect_review_pack(self.write_pack())
        self.assertIn("schema_validation", self.codes(report))
        self.assertEqual(report["summary"]["normalize_declared_states"], {})
        self.pack["normalize"]["records"][0]["fact_status"] = "pending_decision"
        self.assertIn("schema_validation", self.codes(inspect_review_pack(self.write_pack())))

    def test_explicit_gap_and_retain_remain_distinct(self):
        item = self.pack["normalize"]["records"][0]
        item.update(adjust=False, fact_status="gap", amount=None, direction=None)
        report = inspect_review_pack(self.write_pack())
        self.assertEqual(report["summary"]["normalize_declared_states"], {"adjust=false,fact_status=gap": 1})
        self.assertEqual(report["summary"]["research_decisions_and_business_approval"], "not_checked")
        self.assertNotIn("schema_validation", self.codes(report))

    def test_hash_change_excludes_packet_from_reference_resolution(self):
        path = self.write_pack()
        with (self.directory / "raw.json").open("a") as stream:
            stream.write("\n")
        report = inspect_review_pack(path)
        self.assertIn("input_hash_changed", self.codes(report))
        self.assertIn("target_not_found", self.codes(report))
        self.assertEqual(report["files"][0]["schema_status"], "skipped_changed_input")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            inspect_review_pack(path, expected_sha256="0" * 64)

    def test_notes_stale_hash_and_missing_target(self):
        self.write_pack()
        path = self.directory / "reading_notes.json"
        notes = json.loads(path.read_text())
        notes["covered_sources"][0]["content_sha256"] = "1" * 64
        notes["notes"][0]["record_ids"] = [DATA[:-1] + "9"]
        path.write_text(json.dumps(notes))
        del self.manifest["files"][2]["sha256"]
        report = inspect_review_pack(self.write_manifest())
        text = json.dumps(report["diagnostics"], ensure_ascii=False)
        self.assertIn("来源内容已变化", text)
        self.assertIn("目标记录", text)

    def test_notes_use_same_bytes_even_if_live_raw_changes(self):
        path = self.write_pack()
        from src.research_tools import review_pack
        original = review_pack.read_bytes_checked
        def read_then_change(file, *args, **kwargs):
            result = original(file, *args, **kwargs)
            if Path(file).name == "raw.json":
                Path(file).write_text("broken live file after snapshot")
            return result
        with patch.object(review_pack, "read_bytes_checked", side_effect=read_then_change):
            report = inspect_review_pack(path)
        self.assertEqual(report["diagnostics"], [])

    def test_old_version_not_upgraded(self):
        self.pack["normalize"]["schema_version"] = "0.1.0"
        del self.pack["normalize"]["records"][0]["fact_status"]
        self.write_pack()
        before = (self.directory / "normalize.json").read_bytes()
        report = inspect_review_pack(self.directory / "manifest.json")
        self.assertEqual(report["files"][1]["schema_status"], "not_applicable_version")
        self.assertEqual(report["summary"]["normalize_declared_states"], {})
        self.assertEqual(before, (self.directory / "normalize.json").read_bytes())

    def test_manifest_id_count_and_source_expectations(self):
        self.write_pack()
        self.manifest["files"][0].update(record_count=9, record_ids=[], source_id="wrong")
        report = inspect_review_pack(self.write_manifest())
        self.assertTrue({"record_count_mismatch", "record_inventory_mismatch", "source_manifest_mismatch"} <= self.codes(report))

    def test_duplicate_paths_and_strict_json(self):
        self.write_pack()
        self.manifest["files"].append(self.manifest["files"][0])
        self.assertIn("duplicate_file", self.codes(inspect_review_pack(self.write_manifest())))
        for bad in ('{"schema_version":"0.2.0","schema_version":"0.2.0"}', '{"x":1e999}', '{"x":NaN}'):
            path = self.directory / "raw.json"
            path.write_text(bad)
            self.manifest["files"] = [{"kind": "raw", "path": path.name}]
            self.assertIn("input_unreadable", self.codes(inspect_review_pack(self.write_manifest())))

    def test_supplement_source_requires_human_review_without_guessing(self):
        self.pack["normalize"]["records"][0]["sources"][0]["source_id"] = SOURCE[:-1] + "9"
        report = inspect_review_pack(self.write_pack())
        self.assertIn("supplemental_source_unverified", self.codes(report))
        self.assertNotIn("schema_validation", self.codes(report))

    def test_bad_manifest_types_fail_clearly(self):
        self.write_pack()
        self.manifest["files"][0]["kind"] = []
        with self.assertRaisesRegex(ValueError, "supported kind"):
            inspect_review_pack(self.write_manifest())

    def test_unavailable_amount_cannot_be_filled_with_zero(self):
        item = self.pack["normalize"]["records"][0]
        item.update(fact_status="gap", direction=None,
                    execution={"status": "unavailable", "reason": "unquantified", "detail": "Unknown amount"})
        item["amount"]["value"] = "0"
        report = inspect_review_pack(self.write_pack())
        self.assertIn("schema_validation", self.codes(report))
        self.assertEqual(report["summary"]["normalize_declared_states"], {})

    def test_missing_file_keeps_other_diagnostics_and_identity(self):
        self.write_pack()
        self.manifest["files"][0]["path"] = "not-present.json"
        report = inspect_review_pack(self.write_manifest())
        self.assertIn("input_unreadable", self.codes(report))
        self.assertEqual(report["files"][0]["schema_status"], "input_error")
        self.assertEqual(report["files"][1]["schema_status"], "valid")
        self.assertIn("sha256", report["files"][1])

    def test_cli_new_workpaper_only_and_no_overwrite(self):
        manifest = self.write_pack()
        workpapers = ROOT / "orch/workpapers"
        workpapers.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=workpapers, prefix="review-pack-test-") as work:
            target = Path(work) / "result.json"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--manifest", str(manifest), "--output", str(target)]), 0)
                before = target.read_bytes()
                self.assertEqual(main(["--manifest", str(manifest), "--output", str(target)]), 2)
                self.assertEqual(before, target.read_bytes())
                self.assertEqual(main(["--manifest", str(manifest), "--output", str(ROOT / "data/not-allowed.json")]), 2)
                self.assertFalse((ROOT / "data/not-allowed.json").exists())


if __name__ == "__main__":
    unittest.main()
