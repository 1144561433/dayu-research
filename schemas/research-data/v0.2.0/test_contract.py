"""Synthetic contract and incremental-update tests, without financial claims."""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


validator = module("current_data_validator", "validate.py")
with patch.dict(sys.modules, {"validate": validator}):
    merger = module("current_data_merge", "merge.py")


def fixture(name="complete"):
    return validator.load_json(HERE / "examples" / f"{name}.json")


class ContractTests(unittest.TestCase):
    def test_session_revalidates_changes_and_always_checks_batch_identity(self):
        packet = fixture('minimal')
        session = validator.ValidationSession()
        with patch.object(session, '_validator', wraps=session._validator) as checked:
            self.assertEqual(session.validate_bundles([('first', packet)]), [])
            self.assertEqual(session.validate_bundles([('next', deepcopy(packet))]), [])
            errors = session.validate_bundles([('first', packet), ('second', packet)])
            self.assertTrue(any('重复记录 ID' in e for e in errors))
            self.assertEqual(checked.iter_errors.call_count, 1)
            packet['records'][0]['value'] = {'kind': 'decimal', 'raw': '0.23)', 'decimal': '0.23)'}
            errors = session.validate_bundles([('broken', packet)])
            self.assertEqual(checked.iter_errors.call_count, 2)
            self.assertEqual(len(errors), 1)
            self.assertIn('broken:records/0/value/decimal', errors[0])
            self.assertIn('kind=decimal', errors[0])
            self.assertIn('0.23)', errors[0])
            again = session.validate_bundles([('renamed', packet)])
            self.assertIn('renamed:records/0/value/decimal', again[0])
            self.assertEqual(checked.iter_errors.call_count, 2)

    def test_new_validation_session_reads_current_schema(self):
        packet = fixture('minimal')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'schema.json'
            schema = validator.load_json(HERE / 'schema.json')
            path.write_text(json.dumps(schema))
            with patch.object(validator, 'SCHEMA_PATH', path):
                self.assertEqual(validator.validate_bundles([('first', packet)]), [])
                schema['required'].append('newly_required')
                path.write_text(json.dumps(schema))
                errors = validator.validate_bundles([('second', packet)])
                self.assertTrue(any('newly_required' in e for e in errors))

    def test_non_json_types_do_not_alias_valid_cache_entries(self):
        packet = fixture('minimal')
        session = validator.ValidationSession()
        self.assertEqual(session.validate_bundles([('json', packet)]), [])
        packet['records'] = tuple(packet['records'])
        errors = session.validate_bundles([('python', packet)])
        self.assertTrue(any('array' in e for e in errors))
        self.assertFalse(validator._json_types_only({1: 'a'}))
        self.assertTrue(validator._json_types_only({'1': 'a'}))

    def test_incremental_source_records_reuse_existing_freeze(self):
        current = fixture('minimal')
        incoming = deepcopy(current)
        current['records'][0]['freeze'] = True
        result = merger.prepare_update(current, incoming)
        self.assertEqual(current, result)
        self.assertNotIn('freeze', incoming['records'][0])

    def test_replace_flag_does_not_override_freeze(self):
        current = fixture('minimal')
        current['records'][0]['freeze'] = True
        identity = current['records'][0]['id']
        incoming = deepcopy(current)
        incoming['records'][0]['label'] = '用户明确要求的修改'
        with self.assertRaises(ValueError):
            merger.prepare_update(current, incoming, [identity])
        result = merger.prepare_update(current, incoming, [identity],
                                       authorized_ids=[identity], instruction_ref='用户原始修改指令')
        self.assertTrue(result['records'][0]['freeze'])
        with self.assertRaises(ValueError):
            merger.prepare_update(None, incoming)

    def setUp(self):
        self.packet = fixture()

    def errors(self, packet=None):
        return validator.validate_bundles([("test", self.packet if packet is None else packet)])

    def test_examples_and_unknown_context_remain_unchanged(self):
        packets = []
        for path in sorted((HERE / "examples").glob("*.json")):
            packet = validator.load_json(path)
            original = deepcopy(packet)
            self.assertEqual(self.errors(packet), [])
            self.assertEqual(packet, original)
            packets.append((path.name, packet))
        self.assertEqual(validator.validate_bundles(packets), [])
        self.assertIsNone(fixture("minimal")["subject"]["name"])

    def test_direct_reported_rates_and_later_disclosure_are_separate(self):
        growth = self.packet["records"][1]
        self.assertEqual(growth["origin"], "source")
        self.assertEqual(growth["value"]["decimal"], "12.0")
        self.assertEqual(growth["context"]["unit"], "%")
        later = fixture("restated")
        old, new = self.packet["records"][2], later["records"][0]
        self.assertEqual(old["context"]["period"], new["context"]["period"])
        self.assertNotEqual(self.packet["source"]["id"], later["source"]["id"])
        self.assertNotEqual(old["value"], new["value"])

    def test_source_identity_does_not_require_evidence_package(self):
        self.assertEqual(self.errors(fixture("minimal")), [])
        self.packet["source"]["url"] = None
        self.assertEqual(self.errors(), [])
        del self.packet["source"]["id"]
        self.assertTrue(self.errors())

    def test_old_versions_evidence_and_audit_records_are_rejected(self):
        cases = [("version", 2), ("previous", {"id": "old"}),
                 ("review", {"result": "passed"}), ("provenance", {"locator": "p1"})]
        for name, value in cases:
            with self.subTest(field=name):
                packet = deepcopy(self.packet)
                packet["records"][0][name] = value
                self.assertTrue(self.errors(packet))
        for name, value in [("artifacts", []), ("inline_text", "原始凭据"), ("locator", "p1")]:
            with self.subTest(field=name):
                packet = deepcopy(self.packet)
                packet["source"][name] = value
                self.assertTrue(self.errors(packet))

    def test_exact_decimal_strings_do_not_lose_precision(self):
        value = self.packet["records"][0]["value"]
        value.update(raw="9007199254740993.123400", decimal="9007199254740993.123400")
        before = deepcopy(self.packet)
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.packet, before)
        value["decimal"] = 1.2
        self.assertTrue(self.errors())

    def test_missing_and_one_sided_range_preserve_original_expression(self):
        missing, threshold = self.packet["records"][3:5]
        self.assertEqual(missing["value"]["raw"], "—")
        self.assertNotIn("decimal", missing["value"])
        self.assertFalse(threshold["value"]["lower"]["inclusive"])
        del threshold["value"]["lower"]
        self.assertTrue(self.errors())

    def test_unknown_origin_and_malformed_typed_id_are_rejected(self):
        self.packet["records"][0]["origin"] = "verified"
        self.assertTrue(self.errors())
        self.packet = fixture()
        self.packet["records"][0]["id"] = "../../outside"
        self.assertTrue(self.errors())

    def test_duplicate_record_and_packet_are_rejected(self):
        self.packet["records"].append(deepcopy(self.packet["records"][0]))
        self.assertIn("重复记录 ID", "\n".join(self.errors()))
        packet = fixture()
        self.assertTrue(validator.validate_bundles([("one", packet), ("two", deepcopy(packet))]))

    def test_record_id_cannot_be_reused_for_another_source(self):
        other = fixture("restated")
        other["records"][0]["id"] = self.packet["records"][0]["id"]
        self.assertIn("重复记录 ID", "\n".join(validator.validate_bundles([
            ("one", self.packet), ("two", other)])))

    def test_conflicting_source_description_is_rejected(self):
        other = fixture("minimal")
        other["source"]["id"] = self.packet["source"]["id"]
        self.assertIn("来源信息冲突", "\n".join(validator.validate_bundles([
            ("one", self.packet), ("two", other)])))

    def test_empty_current_packet_can_preserve_identity_after_withdrawal(self):
        self.packet["records"] = []
        self.assertEqual(self.errors(), [])

    def test_dates_and_uris_are_validated(self):
        for field, value in [("published_at", "2026-02-30"), ("url", "not a URI")]:
            packet = deepcopy(self.packet)
            packet["source"][field] = value
            self.assertTrue(self.errors(packet))

    def test_format_dependency_failure_is_not_silently_ignored(self):
        with patch.object(validator, "FormatChecker", return_value=validator.FormatChecker(formats=[])):
            with self.assertRaisesRegex(ValueError, "缺少格式校验依赖"):
                self.errors()

    def test_loader_rejects_duplicate_keys_and_non_json_constants(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            for content in ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}']:
                path.write_text(content)
                with self.assertRaises(ValueError):
                    validator.load_json(path)

    def test_new_packet_and_repeat_are_idempotent_and_do_not_mutate(self):
        original = deepcopy(self.packet)
        self.assertEqual(merger.prepare_update(None, self.packet), original)
        self.assertEqual(merger.prepare_update(self.packet, deepcopy(self.packet)), original)
        self.assertEqual(self.packet, original)

    def test_increment_preserves_existing_records(self):
        current, incoming = deepcopy(self.packet), deepcopy(self.packet)
        current["records"] = current["records"][:2]
        incoming["records"] = incoming["records"][1:]
        self.assertEqual(merger.prepare_update(current, incoming), self.packet)

    def test_conflict_requires_explicit_reviewed_correction(self):
        incoming = deepcopy(self.packet)
        incoming["records"] = incoming["records"][:1]
        record = incoming["records"][0]
        record["value"] = {"kind": "decimal", "raw": "1201", "decimal": "1201"}
        with self.assertRaisesRegex(ValueError, "记录内容冲突"):
            merger.prepare_update(self.packet, incoming)
        merged = merger.prepare_update(self.packet, incoming, [record["id"]])
        self.assertEqual(len(merged["records"]), len(self.packet["records"]))
        self.assertEqual(merged["records"][0], record)
        self.assertEqual(self.packet["records"][0]["value"]["decimal"], "1200")

    def test_unknown_replace_id_or_different_source_is_rejected(self):
        with self.assertRaises(ValueError):
            merger.prepare_update(self.packet, deepcopy(self.packet), ["data_typo"])
        with self.assertRaises(ValueError):
            merger.prepare_update(None, self.packet, [self.packet["records"][0]["id"]])
        with self.assertRaises(ValueError):
            merger.prepare_update(self.packet, fixture("restated"))

    def test_merge_cli_only_creates_new_workpaper_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            incoming = root / "incoming.json"
            incoming.write_text(json.dumps(self.packet))
            output = root / "orch/workpapers/test/candidate.json"
            base = ["--incoming", str(incoming), "--project-root", str(root)]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(merger.main(base + ["--output", str(output)]), 0)
                original = output.read_bytes()
                self.assertEqual(merger.main(base + ["--output", str(output)]), 1)
                self.assertEqual(output.read_bytes(), original)
                forbidden = root / "data/packet.json"
                self.assertEqual(merger.main(base + ["--output", str(forbidden)]), 1)
                self.assertFalse(forbidden.exists())
                empty = root / "empty.json"
                empty.write_text("null")
                for inputs in (["--current", str(empty), "--incoming", str(incoming)], ["--incoming", str(empty)]):
                    dest = output.with_name("null.json")
                    self.assertEqual(merger.main(inputs + ["--project-root", str(root), "--output", str(dest)]), 1)
                    self.assertFalse(dest.exists())
                incoming.write_text('{"broken": true}')
                failed = root / "orch/workpapers/test/failed.json"
                self.assertEqual(merger.main(base + ["--output", str(failed)]), 1)
                self.assertFalse(failed.exists())


if __name__ == "__main__":
    unittest.main()
