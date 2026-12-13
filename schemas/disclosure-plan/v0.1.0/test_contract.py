import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).parent
spec = importlib.util.spec_from_file_location('plan_validation', ROOT / 'validate.py')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


class PlanContractTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads((ROOT / 'example.json').read_text())

    def test_example_and_empty_plan(self):
        self.assertEqual(contract.validate_plan(self.plan), [])
        self.plan['items'] = []
        self.assertEqual(contract.validate_plan(self.plan), [])

    def test_missing_date_time_checker_cannot_pass(self):
        checker = contract.VALIDATOR.format_checker
        with patch.dict(checker.checkers):
            del checker.checkers['date-time']
            self.assertTrue(contract.validate_plan(self.plan))

    def test_unknown_uses_null_and_dates_are_real(self):
        item = self.plan['items'][0]
        item['planned_release'] = {'date': None, 'time_text': None, 'timezone': None}
        item['status'] = '待确认日期'
        self.assertEqual(contract.validate_plan(self.plan), [])
        for value in ['未知', '2026-02-30', '']:
            with self.subTest(value=value):
                item['planned_release']['date'] = value
                self.assertTrue(contract.validate_plan(self.plan))

    def test_duplicate_id_and_target_are_rejected(self):
        other = copy.deepcopy(self.plan['items'][0])
        self.plan['items'].append(other)
        self.assertTrue(any('重复计划ID' in x for x in contract.validate_plan(self.plan)))
        other['id'] = 'another-id'
        self.assertTrue(any('目标重复' in x for x in contract.validate_plan(self.plan)))
        other['target'] = {'category': 'M', 'name': '主电话会文字稿'}
        self.assertEqual(contract.validate_plan(self.plan), [])

    def test_duplicate_json_keys_and_extra_fields_are_rejected(self):
        with self.assertRaisesRegex(ValueError, '重复键'):
            contract.parse_plan('{"items": [], "items": []}')
        self.plan['items'][0]['eligibility_at'] = '2026-11-03T00:00:00+08:00'
        self.assertTrue(contract.validate_plan(self.plan))

    def test_json_decoder_rejects_nonfinite_constants_and_overflow(self):
        for content in ('{"value":NaN}', '{"value":Infinity}', '{"value":-Infinity}',
                        '{"value":1e999}', '{"value":-1e999}'):
            with self.subTest(content=content), self.assertRaisesRegex(ValueError, '非有限'):
                contract.parse_json(content)


if __name__ == '__main__':
    unittest.main()
