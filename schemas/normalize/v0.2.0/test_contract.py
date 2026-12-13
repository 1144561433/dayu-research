import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from validate import load_json, validate_package


EXAMPLE = json.loads((Path(__file__).parent / "examples/adjustments.json").read_text(encoding="utf-8"))


class NormalizeContractTests(unittest.TestCase):
    def test_loader_rejects_conflicting_fields_and_nonfinite_numbers(self):
        invalid = ('{"adjust":true,"adjust":false}',
                   '{"fact_status":"gap","fact_status":"complete"}',
                   '{"amount":{"value":"30","value":"20"}}',
                   '{"x":NaN}', '{"x":Infinity}', '{"x":1e999}')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'candidate.json'
            for content in invalid:
                with self.subTest(content=content):
                    path.write_text(content)
                    with self.assertRaises(ValueError):
                        load_json(path)

    def test_cli_rejects_duplicate_decision_in_otherwise_valid_packet(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'candidate.json'
            content = json.dumps(EXAMPLE).replace('"adjust": true',
                                                  '"adjust": true, "adjust": false', 1)
            path.write_text(content)
            result = subprocess.run([sys.executable, str(Path(__file__).with_name('validate.py')),
                                     str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn('重复 JSON 字段：adjust', result.stdout)
            self.assertNotIn('结构校验通过', result.stdout)

    def test_four_confirmed_classes_and_no_implicit_fact_default(self):
        for adjust in (True, False):
            for facts in ('complete', 'gap'):
                package = copy.deepcopy(EXAMPLE)
                package['records'][0].update(adjust=adjust, fact_status=facts)
                self.assertEqual(validate_package(package), [])
        package = copy.deepcopy(EXAMPLE)
        del package['records'][0]['fact_status']
        self.assertTrue(validate_package(package))
        for label in ('pending_research', 'judgment_unformed', 'unknown'):
            package['records'][0]['fact_status'] = label
            self.assertTrue(validate_package(package))
        package = copy.deepcopy(EXAMPLE); package['schema_version'] = '0.1.0'
        self.assertTrue(validate_package(package))

    def test_partial_or_unavailable_requires_explicit_fact_gap(self):
        for status in ('partial', 'unavailable'):
            package = copy.deepcopy(EXAMPLE)
            record = package['records'][0]
            record['execution'] = {'status': status, 'reason': 'unquantified', 'detail': '虚构缺口'}
            if status == 'unavailable': record.update(amount=None, direction=None)
            self.assertTrue(validate_package(package))
            record['fact_status'] = 'gap'
            self.assertEqual(validate_package(package), [])

    def test_partial_whole_derived_cash_and_retained(self):
        self.assertEqual(validate_package(EXAMPLE), [])

    def test_processing_reason_cannot_be_only_whitespace(self):
        package = copy.deepcopy(EXAMPLE)
        package['records'][0]['note'] = ' \n\t '
        self.assertTrue(validate_package(package))

    def test_unknown_amount_is_not_an_executable_adjustment(self):
        package = copy.deepcopy(EXAMPLE)
        package["records"][0]["amount"] = None
        self.assertTrue(validate_package(package))

    def test_confirmed_adjustment_can_preserve_unquantified_facts(self):
        package = copy.deepcopy(EXAMPLE)
        record = package['records'][0]
        record.update(fact_status='gap', amount=None, direction=None, execution={
            'status': 'unavailable', 'reason': 'unquantified', 'detail': '虚构已查未单列金额'})
        self.assertEqual(validate_package(package), [])
        for key, value in [('amount', EXAMPLE['records'][0]['amount']), ('direction', 'add')]:
            with self.subTest(key=key):
                invalid = copy.deepcopy(package)
                invalid['records'][0][key] = value
                self.assertTrue(validate_package(invalid))

    def test_partial_adjustment_requires_known_amount_and_direction(self):
        package = copy.deepcopy(EXAMPLE)
        record = package['records'][0]
        record['fact_status'] = 'gap'
        record['execution'] = {'status': 'partial', 'reason': 'unallocated',
                               'detail': '虚构已核30，剩余金额不能分配至本目标'}
        self.assertEqual(validate_package(package), [])
        for key in ('amount', 'direction'):
            with self.subTest(key=key):
                invalid = copy.deepcopy(package)
                invalid['records'][0][key] = None
                self.assertTrue(validate_package(invalid))

    def test_execution_is_factual_limitation_not_pending_research_or_retention(self):
        execution = {'status': 'partial', 'reason': 'unquantified', 'detail': '虚构已核部分'}
        invalid = [{k: v for k, v in execution.items() if k != missing} for missing in execution]
        invalid += [{**execution, key: value} for key, value in
                    [('status', 'pending'), ('reason', 'awaiting_user'), ('detail', '  '), ('extra', True)]]
        invalid += [None]
        for value in invalid:
            with self.subTest(execution=value):
                package = copy.deepcopy(EXAMPLE)
                package['records'][0]['execution'] = value
                self.assertTrue(validate_package(package))
        package = copy.deepcopy(EXAMPLE)
        package['records'][0].update(adjust=False, execution=execution)
        self.assertTrue(validate_package(package))

    def test_negative_magnitude_cannot_reverse_direction_twice(self):
        package = copy.deepcopy(EXAMPLE)
        package["records"][0]["amount"]["value"] = "-30"
        self.assertTrue(validate_package(package))

    def test_derived_amount_needs_its_explanation(self):
        package = copy.deepcopy(EXAMPLE)
        del package["records"][2]["amount"]["note"]
        self.assertTrue(validate_package(package))

    def test_duplicate_identity_and_reversed_period_are_invalid(self):
        package = copy.deepcopy(EXAMPLE)
        package["records"].append(copy.deepcopy(package["records"][0]))
        self.assertTrue(validate_package(package))
        package = copy.deepcopy(EXAMPLE)
        package["records"][0]["period"]["start"] = "2025-01-01"
        self.assertTrue(validate_package(package))

    def test_instant_balance_adjustment_is_not_a_duration(self):
        package = copy.deepcopy(EXAMPLE)
        package['records'][0]['period'] = {'label':'期末余额', 'basis':'instant', 'instant':'2025-12-31'}
        self.assertEqual(validate_package(package), [])
        package['records'][0]['period']['start'] = '2025-01-01'
        self.assertTrue(validate_package(package))
        package['records'][0]['period'] = {'label':'期末余额', 'basis':'instant', 'instant':'2025-02-30'}
        self.assertTrue(validate_package(package))

    def test_storage_preserves_sources_and_overlapping_periods(self):
        package = copy.deepcopy(EXAMPLE)
        other_source = copy.deepcopy(package["records"][0])
        other_source["id"] = "adjustment_00000000-0000-4000-8000-000000000105"
        other_source["target_record_id"] = "data_00000000-0000-4000-8000-000000000205"
        other_source["sources"][0]["source_id"] = "source_00000000-0000-4000-8000-000000000303"
        overlapping = copy.deepcopy(package["records"][0])
        overlapping["id"] = "adjustment_00000000-0000-4000-8000-000000000106"
        overlapping["target_record_id"] = "data_00000000-0000-4000-8000-000000000206"
        overlapping["period"] = {"label": "2024H1", "start": "2024-01-01", "end": "2024-06-30", "basis": "cumulative"}
        package["records"].extend([other_source, overlapping])
        self.assertEqual(validate_package(package), [])

    def test_supplemental_availability_requires_date_and_auditable_basis(self):
        evidence = {'public_by': '2026-11-06', 'basis': '虚构已核公开日期',
                    'reference': 'https://example.invalid/disclosure'}
        for stamp in ('2026-11-06', '2026-11-06T15:00:00Z', '2026-11-06t23:00:00+08:00'):
            with self.subTest(valid=stamp):
                package = copy.deepcopy(EXAMPLE)
                package['records'][0]['sources'][0]['availability'] = {**evidence, 'public_by': stamp}
                self.assertEqual(validate_package(package), [])
        invalid = [{k: v for k, v in evidence.items() if k != missing}
                   for missing in evidence]
        invalid += [{**evidence, 'public_by': stamp} for stamp in
                    ('2026-02-30', '2026-11-06T12:00:00', 'unknown')]
        invalid += [{**evidence, key: '  '} for key in ('basis', 'reference')]
        invalid += [{**evidence, 'guessed': True}, None]
        for item in invalid:
            with self.subTest(invalid=item):
                package = copy.deepcopy(EXAMPLE)
                package['records'][0]['sources'][0]['availability'] = item
                self.assertTrue(validate_package(package))


if __name__ == "__main__":
    unittest.main()
