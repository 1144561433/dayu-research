"""Contract tests using synthetic fixtures; no financial accuracy is asserted."""
from copy import deepcopy
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("research_data_validator", HERE / "validate.py")
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


def fixture(name="complete"):
    return validator.load_json(HERE / "examples" / f"{name}.json")


def record(bundle, identity, version=1):
    return next(r for r in bundle["records"] if (r["id"], r["version"]) == (identity, version))


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.bundle = fixture()

    def errors(self, bundle=None, **kwargs):
        return validator.validate_bundles([("test", self.bundle if bundle is None else bundle)], **kwargs)

    def assertRejected(self, fragment=None, bundle=None, **kwargs):
        errors = self.errors(bundle, **kwargs)
        self.assertTrue(errors, "invalid packet was accepted")
        if fragment:
            self.assertIn(fragment, "\n".join(errors))

    def test_examples_and_unknown_context_are_valid_and_unchanged(self):
        for name in ["complete", "minimal"]:
            with self.subTest(name=name):
                value = fixture(name)
                original = deepcopy(value)
                self.assertEqual(self.errors(value), [])
                self.assertEqual(value, original)
        data = fixture("minimal")["records"][1]["payload"]
        self.assertIsNone(data["subject"]["name"])
        self.assertEqual(data["context"]["period"], {"label": None})

    def test_reported_rates_and_two_disclosures_remain_distinct(self):
        self.assertEqual(self.errors(), [])
        growth = record(self.bundle, "data:reported-growth")["payload"]
        self.assertEqual(growth["provenance"]["origin"], "source")
        self.assertEqual(growth["value"]["decimal"], "12.0")
        self.assertEqual(growth["context"]["unit"], "%")
        old = record(self.bundle, "data:segment-old")["payload"]
        new = record(self.bundle, "data:segment-new")["payload"]
        self.assertEqual(old["context"]["period"], new["context"]["period"])
        self.assertNotEqual(old["value"], new["value"])
        self.assertNotEqual(old["provenance"], new["provenance"])

    def test_source_and_derived_provenance_cannot_be_mixed(self):
        provenance = record(self.bundle, "data:ni")["payload"]["provenance"]
        provenance["process"] = {"id": "process:normalize", "version": 1}
        self.assertRejected()

    def test_source_needs_preserved_evidence_not_just_a_url(self):
        source = record(self.bundle, "source:old")["payload"]
        del source["inline_text"]
        source["access"] = {"resource_url": "https://example.invalid/fictional-source"}
        self.assertRejected()

    def test_decimal_precision_and_raw_expression_are_retained(self):
        value = {"kind": "decimal", "raw": "9007199254740993.123400", "decimal": "9007199254740993.123400"}
        record(self.bundle, "data:ni")["payload"]["value"] = value
        original = deepcopy(self.bundle)
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.bundle, original)
        value["decimal"] = 1.5
        self.assertRejected()

    def test_range_requires_a_bound_but_allows_one_sided_value(self):
        value = record(self.bundle, "data:threshold")["payload"]["value"]
        self.assertEqual(self.errors(), [])
        self.assertEqual(value["lower"]["inclusive"], False)
        value.pop("lower")
        self.assertRejected()

    def test_missing_marker_does_not_become_zero(self):
        value = record(self.bundle, "data:dash")["payload"]["value"]
        self.assertEqual(self.errors(), [])
        self.assertEqual(value["kind"], "missing")
        self.assertEqual(value["raw"], "—")
        self.assertNotIn("decimal", value)

    def test_duplicate_record_in_one_packet_is_rejected(self):
        self.bundle["records"].append(deepcopy(self.bundle["records"][0]))
        self.assertRejected("重复记录键")

    def test_identical_dependencies_across_packets_are_allowed(self):
        self.assertEqual(validator.validate_bundles([
            ("first", self.bundle), ("second", deepcopy(self.bundle))
        ]), [])

    def test_conflicting_snapshot_across_packets_is_rejected(self):
        other = deepcopy(self.bundle)
        other["records"][0]["payload"]["inline_text"] = "不同原文"
        errors = validator.validate_bundles([("first", self.bundle), ("second", other)])
        self.assertIn("同一记录版本内容冲突", "\n".join(errors))

    def test_snapshot_comparison_distinguishes_boolean_from_number(self):
        self.bundle["records"][0]["extensions"] = {"value": True}
        other = deepcopy(self.bundle)
        other["records"][0]["extensions"]["value"] = 1
        errors = validator.validate_bundles([("first", self.bundle), ("second", other)])
        self.assertIn("同一记录版本内容冲突", "\n".join(errors))

    def test_dependencies_can_be_supplied_in_separate_packets(self):
        left, right = deepcopy(self.bundle), deepcopy(self.bundle)
        left["records"] = left["records"][:10]
        right["records"] = right["records"][10:]
        self.assertEqual(validator.validate_bundles([("left", left), ("right", right)]), [])
        self.assertTrue(self.errors(right))

    def test_exact_reference_version_is_required(self):
        citation = record(self.bundle, "data:ni")["payload"]["provenance"]["citations"][0]
        citation["source"]["version"] = 2
        self.assertRejected("缺少精确引用版本")

    def test_citation_must_point_to_source_kind(self):
        citation = record(self.bundle, "data:ni")["payload"]["provenance"]["citations"][0]
        citation["source"]["id"] = "data:adjustment"
        self.assertRejected("引用类型错误")

    def test_revision_preserves_identity_and_points_backward(self):
        revised = record(self.bundle, "data:ocr", 2)
        original = deepcopy(revised)
        for previous in [None, {"id": "data:ni", "version": 1}, {"id": "data:ocr", "version": 2}]:
            with self.subTest(previous=previous):
                revised.clear()
                revised.update(deepcopy(original))
                if previous is None:
                    del revised["previous"]
                else:
                    revised["previous"] = previous
                self.assertRejected()

    def test_record_identity_cannot_switch_kind(self):
        extra = deepcopy(record(self.bundle, "source:old"))
        extra.update(id="data:ni", version=2, previous={"id": "data:ni", "version": 1}, revision_note="虚构错误修订")
        self.bundle["records"].append(extra)
        self.assertRejected("同一 id 不能变更记录类型")

    def test_process_cannot_depend_on_its_own_output(self):
        record(self.bundle, "process:normalize")["payload"]["inputs"][0]["record"] = {"id": "data:derived-ni", "version": 1}
        self.assertRejected("派生依赖存在循环")

    def test_input_names_must_be_unambiguous(self):
        inputs = record(self.bundle, "process:normalize")["payload"]["inputs"]
        inputs[1]["name"] = inputs[0]["name"]
        self.assertRejected("处理输入名称重复")

    def test_decision_requires_user_evidence_and_review_reference(self):
        original = deepcopy(self.bundle)
        for field in ["instruction", "reviews"]:
            with self.subTest(field=field):
                self.bundle = deepcopy(original)
                del record(self.bundle, "decision:ni")["payload"][field]
                self.assertRejected()

    def test_validation_does_not_execute_formula_or_decision(self):
        record(self.bundle, "process:normalize")["payload"]["method"]["expression"] = "__import__('sys').exit('must not execute')"
        record(self.bundle, "data:derived-ni")["payload"]["value"] = {"kind": "decimal", "raw": "999", "decimal": "999"}
        original = deepcopy(self.bundle)
        self.assertEqual(self.errors(), [])  # Accuracy is the reviewer's responsibility.
        self.assertEqual(self.bundle, original)
        self.assertEqual(record(self.bundle, "data:user-ni")["payload"]["value"]["decimal"], "92")

    def test_mutual_links_are_not_computation_cycles(self):
        record(self.bundle, "data:ni")["links"] = [{"relation": "compared_with", "target": {"id": "data:adjustment", "version": 1}}]
        record(self.bundle, "data:adjustment")["links"] = [{"relation": "compared_with", "target": {"id": "data:ni", "version": 1}}]
        self.assertEqual(self.errors(), [])

    def test_opaque_extensions_are_not_guessed_as_references(self):
        self.bundle["records"][0]["extensions"] = {"raw_example": {"id": "not-a-reference", "version": 9}}
        self.assertEqual(self.errors(), [])

    def test_invalid_dates_are_rejected(self):
        for value in ["2026-02-30T00:00:00Z", "2026-10-23", "2026-10-23T10:00:00"]:
            with self.subTest(value=value):
                self.bundle["records"][0]["recorded_at"] = value
                self.assertRejected()

    def test_invalid_source_uri_is_rejected(self):
        record(self.bundle, "source:old")["payload"]["access"] = {"resource_url": "not a URI"}
        self.assertRejected()

    def test_missing_format_dependency_is_not_silently_ignored(self):
        with patch.object(validator, "FormatChecker", return_value=validator.FormatChecker(formats=[])):
            with self.assertRaisesRegex(ValueError, "缺少格式校验依赖"):
                self.errors()

    def test_strict_json_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            for raw in ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}']:
                with self.subTest(raw=raw):
                    path.write_text(raw, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        validator.load_json(path)

    def test_file_evidence_hash_missing_path_and_escape(self):
        source = record(self.bundle, "source:old")["payload"]
        del source["inline_text"]
        content = "纯虚构的测试凭据".encode("utf-8")
        artifact = {"path": "evidence.txt", "sha256": hashlib.sha256(content).hexdigest()}
        source["artifacts"] = [artifact]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / "evidence.txt").write_bytes(content)
            self.assertEqual(self.errors(check_files=True, project_root=root), [])
            artifact["sha256"] = "0" * 64
            self.assertRejected("SHA-256 不匹配", check_files=True, project_root=root)
            artifact["path"] = "missing.txt"
            self.assertRejected("无法读取", check_files=True, project_root=root)
            artifact["path"] = "../outside.txt"
            self.assertRejected("项目根目录内")
            artifact["path"] = str(root / "evidence.txt")
            self.assertRejected("项目根目录内")
            outside = Path(directory) / "outside.txt"
            outside.write_bytes(content)
            (root / "link.txt").symlink_to(outside)
            artifact["path"] = "link.txt"
            self.assertRejected("项目目录外", check_files=True, project_root=root)


if __name__ == "__main__":
    unittest.main()
