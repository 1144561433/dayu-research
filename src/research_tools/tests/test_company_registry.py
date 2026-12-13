"""Registration contracts use fictional identity/state, never company research."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from src.research_tools.company_registry import parse_registry


def example():
    return {
        'schema_version': '0.1.0',
        'company': {'name': '示例公司', 'identifiers': ['EXAMPLE']},
        'operations': {op: {'status': '待核实', 'date': None, 'gap': '待核实', 'reference': None}
                       for op in ('下载', '业绩摘要', '定性分析', '电话会梳理', '数据提取', '展示', '估值')},
    }


class CompanyRegistryTests(unittest.TestCase):
    def test_current_state_accepts_unknown_and_real_date(self):
        value = example()
        value['operations']['下载'].update(status='已完成', date='2024-02-29', gap=None,
                                        reference='records/reviews/example/completion.json')
        self.assertEqual(parse_registry(json.dumps(value)), value)

    def test_registration_names_must_be_reusable_as_exact_file_and_exclusion_keys(self):
        value = example()
        for name in (' 示例', '示例 ', '示\n例', '示例\n', '示/例', ''):
            with self.subTest(name=name), self.assertRaises(ValueError):
                value['company']['name'] = name
                parse_registry(json.dumps(value))
        value['company']['name'] = '示例 甲'
        self.assertEqual(parse_registry(json.dumps(value)), value)

    def test_rejects_history_results_invalid_states_dates_and_operations(self):
        cases = [
            lambda v: v.update(history=[]),
            lambda v: v['operations'].pop('估值'),
            lambda v: v['operations'].update(自由操作={}),
            lambda v: v['operations']['估值'].update(status='已完成；旧结果 SECRET'),
            lambda v: v['operations']['估值'].update(price=123),
            lambda v: v['operations']['估值'].update(date='2026-02-30'),
            lambda v: v['operations']['估值'].update(date='2026-1-1'),
            lambda v: v['operations']['估值'].update(gap='x' * 161),
            lambda v: v['operations']['估值'].update(reference='records/../secret'),
        ]
        for mutate in cases:
            with self.subTest(mutate=mutate):
                value = example()
                mutate(value)
                with self.assertRaises(ValueError) as ctx:
                    parse_registry(json.dumps(value))
                self.assertNotIn('SECRET', str(ctx.exception))

    def test_strict_json_rejects_duplicate_keys_and_nonfinite_values(self):
        for content in ('{"x":1,"x":2}', '{"x":NaN}', b'\xff'):
            with self.subTest(content=content), self.assertRaises(ValueError) as caught:
                parse_registry(content)
            self.assertTrue(caught.exception.__suppress_context__)

    def test_cli_checks_identity_is_read_only_and_processes_all_files(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory) / '示例公司.json'
            wrong = Path(directory) / '另一个主体.json'
            text = json.dumps(example(), ensure_ascii=False)
            good.write_text(text)
            wrong.write_text(text)
            result = subprocess.run(
                [sys.executable, '-m', 'src.research_tools.company_registry', str(wrong), str(good)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn('校验失败', result.stdout)
            self.assertIn('校验通过', result.stdout)
            self.assertEqual(good.read_text(), text)
            self.assertEqual(wrong.read_text(), text)


if __name__ == '__main__':
    unittest.main()
