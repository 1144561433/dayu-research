"""Read-only validation of versioned valuation result artifacts."""
import argparse
import math
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from src.research_tools.artifacts import strict_json_loads

SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "schemas" / "valuation-result"
SUPPORTED_VERSIONS = {"1.0.0", "1.1.0", "1.2.0"}


def check_ranges(value, path):
    if isinstance(value, dict):
        if "low" in value and "high" in value and value["low"] > value["high"]:
            yield f"{path}: 区间下界大于上界"
        for key, item in value.items():
            yield from check_ranges(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from check_ranges(item, f"{path}[{index}]")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _unique_names(items, path):
    names = [item["name"] for item in items]
    if len(names) != len(set(names)):
        yield f"{path}: 名称须唯一"
    if any(not name.strip() or name != name.strip() for name in names):
        yield f"{path}: 名称不能为空白或含首尾空白"


def _check_value(actual, expected, path):
    if not _number(actual) or not math.isclose(
        actual, expected, rel_tol=1e-6, abs_tol=1e-6
    ):
        yield f"{path}: 与同一路径累计值 {expected:.12g} 不一致"


def _method_checks(method, price, path):
    annual = method["annual_returns"]
    opening = method["opening_net_per_unit"]
    point_inputs = _number(opening) and all(
        _number(entry[key])
        for entry in annual
        for key in ("cash_per_unit", "in_kind_per_unit")
    )
    if (len(annual) < 10 or not point_inputs) and not method["limitations"]:
        yield f"{path}.limitations: 年度路径不完整、含未知或区间时须说明范围及依据"
    estimates = [method[k] for k in ("fair_price_10y", "progress_3y", "progress_5y")]
    estimates.append(method["payback"]["years"])
    if any(isinstance(v, dict) for v in estimates) and not method["limitations"]:
        yield f"{path}.limitations: 区间结果须说明假设及端点依据"

    if not _number(opening):
        return
    for horizon, field in ((3, "progress_3y"), (5, "progress_5y"), (10, "fair_price_10y")):
        prefix = annual[:horizon]
        if len(prefix) != horizon or not all(
            _number(entry[key])
            for entry in prefix
            for key in ("cash_per_unit", "in_kind_per_unit")
        ):
            continue
        total = opening + math.fsum(
            entry["cash_per_unit"] + entry["in_kind_per_unit"] for entry in prefix
        )
        if horizon == 10:
            yield from _check_value(method[field], total, f"{path}.{field}")
        elif price is not None:
            yield from _check_value(method[field], total / price["value"], f"{path}.{field}")


def _v11_checks(result):
    scenarios = result["scenarios"]
    yield from _unique_names(scenarios, "$.scenarios")
    by_name = {scenario["name"]: scenario for scenario in scenarios}
    for i, scenario in enumerate(scenarios):
        path = f"$.scenarios[{i}]"
        methods = scenario["methods"]
        yield from _unique_names(methods, f"{path}.methods")
        if sum(method["primary"] for method in methods) != 1:
            yield f"{path}.methods: 须恰有一个主要方法"
        sensitivity = scenario.get("sensitivity")
        if sensitivity is not None:
            base = by_name.get(sensitivity["base_scenario"])
            if base is None or base is scenario or base.get("sensitivity") is not None:
                yield f"{path}.sensitivity.base_scenario: 须引用本文件内另一个非敏感性基准结果"
        for j, method in enumerate(methods):
            yield from _method_checks(method, result["comparison_price"], f"{path}.methods[{j}]")


def validate_result(result):
    """Return errors; v1.0.0 retains its original validation scope."""
    version = result.get("schema_version") if isinstance(result, dict) else None
    if not isinstance(version, str) or version not in SUPPORTED_VERSIONS:
        return ["$.schema_version: 不支持的估值结果契约版本"]
    schema = strict_json_loads((SCHEMA_ROOT / f"v{version}" / "schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    formats = FormatChecker()
    if not {"date", "date-time"}.issubset(formats.checkers):
        raise RuntimeError("缺少日期格式校验依赖，请按项目 requirements.txt 安装。")
    validator = Draft202012Validator(schema, format_checker=formats)
    errors = []
    for error in validator.iter_errors(result):
        message = error.message
        if error.json_path == "$.scenarios" and error.validator == "maxContains":
            message = "主估值（kind=central）最多一个，改选时请撤下原标记"
        errors.append(f"{error.json_path}: {message}")
    if errors:
        return errors
    errors.extend(check_ranges(result, "$"))
    for i, scenario in enumerate(result["scenarios"]):
        for j, method in enumerate(scenario["methods"]):
            years = [entry["year"] for entry in method["annual_returns"]]
            if years != list(range(1, len(years) + 1)):
                errors.append(f"$.scenarios[{i}].methods[{j}].annual_returns: 年度须从1连续排列")
    if not errors and version != "1.0.0":
        errors.extend(_v11_checks(result))
    return errors


def main():
    parser = argparse.ArgumentParser(description="按版本核对估值结果的结构、引用及可复算结果")
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    try:
        result = strict_json_loads(args.result.read_bytes())
        errors = validate_result(result)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"{args.result}: {error}\n")
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print(f"估值 JSON 校验通过（v{result['schema_version']}）：{args.result}")


if __name__ == "__main__":
    main()
