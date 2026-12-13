"""Validate one delivered valuation result without modifying it."""
import argparse
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from src.research_tools.artifacts import strict_json_loads


def check_ranges(value, path):
    if isinstance(value, dict):
        if "low" in value and "high" in value and value["low"] > value["high"]:
            yield f"{path}: 区间下界大于上界"
        for key, item in value.items():
            yield from check_ranges(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from check_ranges(item, f"{path}[{index}]")


def main():
    parser = argparse.ArgumentParser(description="核对估值 JSON 的结构、区间与年度顺序")
    parser.add_argument("result", type=Path)
    args = parser.parse_args()
    schema = strict_json_loads((HERE / "schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    formats = FormatChecker()
    if not {"date", "date-time"}.issubset(formats.checkers):
        parser.exit(1, "缺少日期格式校验依赖，请按项目 requirements.txt 安装。\n")
    validator = Draft202012Validator(schema, format_checker=formats)
    try:
        result = strict_json_loads(args.result.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{args.result}: {error}\n")
    errors = [f"{err.json_path}: {err.message}" for err in validator.iter_errors(result)]
    if not errors:
        errors.extend(check_ranges(result, "$"))
        for i, scenario in enumerate(result["scenarios"]):
            for j, method in enumerate(scenario["methods"]):
                years = [entry["year"] for entry in method["annual_returns"]]
                if years != list(range(1, len(years) + 1)):
                    errors.append(f"scenarios[{i}].methods[{j}].annual_returns: 年度须从 1 连续排列")
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print(f"估值 JSON 校验通过：{args.result}")


if __name__ == "__main__":
    main()
