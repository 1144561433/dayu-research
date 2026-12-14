"""Contract tests using fictional valuation paths, never company data."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from src.research_tools.valuation_result import validate_result


def example():
    method = {
        "name": "收入法", "primary": True, "opening_net_per_unit": -2,
        "fair_price_10y": 39, "payback": {"status": "estimated", "years": 5.25},
        "progress_3y": .55, "progress_5y": .95,
        "annual_returns": [
            {"year": year, "cash_per_unit": 4, "in_kind_per_unit": int(year == 2)}
            for year in range(1, 11)
        ],
        "limitations": [],
    }
    base = {
        "name": "原有业务延续", "kind": "central", "scope": "whole_company",
        "conditions": "虚构路径，仅供契约测试。", "methods": [method],
    }
    test = copy.deepcopy(base)
    test.update(name="第十年增加净回收", kind="upside", sensitivity={
        "base_scenario": base["name"],
        "changes": [{"assumption": "第十年新增净回收", "baseline": "0元/股", "tested": "5元/股"}],
    })
    test["methods"][0]["annual_returns"][-1]["cash_per_unit"] += 5
    test["methods"][0]["fair_price_10y"] += 5
    return {
        "schema_version": "1.2.0", "ticker": "EXAMPLE", "market": "EXAMPLE",
        "security_unit": "每普通股", "currency": "USD", "valuation_date": "2026-12-02",
        "information_cutoff": "2026-12-02T10:00:00+08:00",
        "comparison_price": {"value": 20, "as_of": "2026-12-01", "source": "虚构测试报价"},
        "report_path": "example.md", "workpaper_path": "example-workpaper.md",
        "conclusion": "虚构测试数据", "limitations": [], "scenarios": [base, test],
    }


class ValuationResultTests(unittest.TestCase):
    def test_complete_paths_keep_negative_opening_and_in_kind_return(self):
        self.assertEqual(validate_result(example()), [])

    def test_one_or_no_central_scenario_independent_of_primary_methods(self):
        data = example()
        base = data["scenarios"][0]
        data["scenarios"] = [
            dict(copy.deepcopy(base), name=f"组合{i}", kind="conditional")
            for i in range(1, 9)
        ]
        self.assertEqual(validate_result(data), [])
        first, second = data["scenarios"][2:4]
        first["kind"] = "central"
        data["scenarios"].reverse()
        self.assertEqual(validate_result(data), [])
        second["kind"] = "central"
        self.assertTrue(any("kind=central" in e for e in validate_result(data)))
        first["kind"] = "conditional"
        self.assertEqual(validate_result(data), [])
        second["kind"] = "conditional"
        self.assertEqual(validate_result(data), [])

    def test_partial_result_cannot_be_the_company_central_scenario(self):
        data = example()
        base = data["scenarios"][0]
        base.update(scope="partial", scope_detail="仅含一项业务")
        data["scenarios"] = [base]
        self.assertTrue(any("$.scenarios[0].kind" in e for e in validate_result(data)))
        base["kind"] = "conditional"
        self.assertEqual(validate_result(data), [])

    def test_v11_keeps_its_original_central_and_method_rules(self):
        data = example()
        data["schema_version"] = "1.1.0"
        extra = copy.deepcopy(data["scenarios"][0])
        extra["name"] = "旧版另一条件"
        data["scenarios"].append(extra)
        self.assertEqual(validate_result(data), [])
        extra["methods"][0]["primary"] = False
        self.assertTrue(any("主要方法" in e for e in validate_result(data)))

    def test_sensitivity_cannot_inherit_baseline_cash_or_only_export_delta(self):
        data = example()
        data["scenarios"][1]["methods"][0]["fair_price_10y"] = 5
        self.assertTrue(any("fair_price_10y" in e for e in validate_result(data)))

    def test_sensitivity_reference_must_be_a_real_independent_base(self):
        for target in ("不存在", "第十年增加净回收"):
            with self.subTest(target=target):
                data = example()
                data["scenarios"][1]["sensitivity"]["base_scenario"] = target
                self.assertTrue(any("base_scenario" in e for e in validate_result(data)))
        data = example()
        extra = copy.deepcopy(data["scenarios"][1])
        extra["name"] = "再次变化"
        extra["sensitivity"]["base_scenario"] = data["scenarios"][1]["name"]
        data["scenarios"].append(extra)
        self.assertTrue(any("base_scenario" in e for e in validate_result(data)))

    def test_sensitivity_changes_are_required(self):
        data = example()
        data["scenarios"][1]["sensitivity"]["changes"] = []
        self.assertTrue(validate_result(data))

    def test_result_names_and_primary_method_are_unambiguous(self):
        for case in ("scenario", "method", "no_primary", "two_primary", "whitespace"):
            with self.subTest(case=case):
                data = example()
                scenario = data["scenarios"][0]
                if case == "scenario":
                    data["scenarios"][1]["name"] = scenario["name"]
                elif case in ("method", "two_primary"):
                    added = copy.deepcopy(scenario["methods"][0])
                    added["name"] = "其他方法" if case == "two_primary" else added["name"]
                    added["primary"] = case == "two_primary"
                    scenario["methods"].append(added)
                elif case == "no_primary":
                    scenario["methods"][0]["primary"] = False
                else:
                    scenario["name"] += " "
                self.assertTrue(validate_result(data))

    def test_known_sums_and_progress_cannot_be_changed_independently(self):
        for field in ("fair_price_10y", "progress_3y", "progress_5y"):
            with self.subTest(field=field):
                data = example()
                data["scenarios"][0]["methods"][0][field] += .1
                self.assertTrue(any(field in e for e in validate_result(data)))

    def test_missing_price_still_allows_absolute_value(self):
        data = example()
        data["comparison_price"] = None
        for scenario in data["scenarios"]:
            method = scenario["methods"][0]
            method.update(progress_3y=None, progress_5y=None,
                          payback={"status": "unknown", "years": None, "note": "无比较价"})
        self.assertEqual(validate_result(data), [])

    def test_partial_cash_stays_partial_with_a_reason(self):
        data = example()
        method = data["scenarios"][0]["methods"][0]
        method["annual_returns"] = method["annual_returns"][:3]
        method.update(progress_5y=None, fair_price_10y=None)
        self.assertTrue(any("limitations" in e for e in validate_result(data)))
        method["limitations"] = ["仅能支持前三年，其后未知。"]
        self.assertEqual(validate_result(data), [])
        method["annual_returns"][1]["year"] = 4
        self.assertTrue(any("年度须从1连续排列" in e for e in validate_result(data)))

    def test_unknown_cash_is_not_assumed_zero(self):
        data = example()
        method = data["scenarios"][0]["methods"][0]
        method["annual_returns"][0]["cash_per_unit"] = None
        method.update(progress_3y=None, progress_5y=None, fair_price_10y=None,
                      limitations=["第一年现金未知，累计结果不能估。"])
        self.assertEqual(validate_result(data), [])

    def test_intervals_are_not_summed_as_joint_endpoint_paths(self):
        data = example()
        method = data["scenarios"][0]["methods"][0]
        for entry in method["annual_returns"]:
            entry["cash_per_unit"] = {"low": 2, "high": 6}
        method.update(fair_price_10y={"low": 30, "high": 45},
                      progress_3y={"low": .3, "high": .8},
                      progress_5y={"low": .8, "high": 1.2},
                      limitations=["年度界限并不同时发生；累计区间另由底稿的成对路径核验。"])
        self.assertEqual(validate_result(data), [])
        method["fair_price_10y"] = {"low": 45, "high": 30}
        self.assertTrue(any("区间下界" in e for e in validate_result(data)))

    def test_known_terminated_rights_can_have_explicit_zero_years(self):
        data = example()
        method = data["scenarios"][0]["methods"][0]
        for entry in method["annual_returns"][3:]:
            entry.update(cash_per_unit=0, in_kind_per_unit=0)
        method.update(fair_price_10y=11, progress_5y=.55,
                      payback={"status": "not_recoverable", "years": None, "note": "原股权利终止"},
                      limitations=["第3年结束后原股权利终止，其后贡献明确为零。"])
        self.assertEqual(validate_result(data), [])

    def test_old_version_keeps_original_validation_scope(self):
        data = example()
        data["schema_version"] = "1.0.0"
        data["scenarios"] = data["scenarios"][:1]
        data["scenarios"][0]["methods"][0]["annual_returns"] = []
        self.assertEqual(validate_result(data), [])

    def test_invalid_versions_and_dates_are_rejected(self):
        for value in (None, [], "2.0.0"):
            data = example()
            data["schema_version"] = value
            self.assertTrue(validate_result(data))
        data = example()
        data["valuation_date"] = "2026-02-31"
        self.assertTrue(validate_result(data))

    def test_cli_is_read_only_and_uses_declared_version(self):
        root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.json"
            content = json.dumps(example(), ensure_ascii=False)
            path.write_text(content)
            result = subprocess.run(
                [sys.executable, str(root / "schemas/valuation-result/validate.py"), str(path)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("v1.2.0", result.stdout)
            self.assertEqual(path.read_text(), content)


if __name__ == "__main__":
    unittest.main()
