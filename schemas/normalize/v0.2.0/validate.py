"""Read-only Normalize structure checks; financial use belongs to the reader."""

import argparse
import json
import math
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker


def loads_json(content):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"重复 JSON 字段：{key}")
            result[key] = value
        return result

    def invalid_number(value):
        raise ValueError(f"不允许非有限 JSON 数值：{value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            invalid_number(value)
        return number

    return json.loads(content,
                      object_pairs_hook=unique_object, parse_constant=invalid_number,
                      parse_float=finite_float)


def load_json(path):
    return loads_json(Path(path).read_bytes())


SCHEMA = load_json(Path(__file__).with_name("schema.json"))
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def validate_package(package):
    if not {"date", "date-time"}.issubset(VALIDATOR.format_checker.checkers):
        return ["缺少日期格式检查器，请安装 jsonschema[format-nongpl]"]
    errors = [
        f"{'/'.join(map(str, error.absolute_path)) or '$'}: {error.message}"
        for error in VALIDATOR.iter_errors(package)
    ]
    if errors:
        return errors
    seen = set()
    for record in package["records"]:
        record_id = record["id"]
        if record_id in seen:
            errors.append(f"重复调整 ID: {record_id}")
        seen.add(record_id)
        if record["period"]["basis"] != "instant" and record["period"]["start"] > record["period"]["end"]:
            errors.append(f"期间开始晚于结束: {record_id}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    failed = False
    for path in args.files:
        try:
            errors = validate_package(load_json(path))
        except (OSError, ValueError) as exc:
            errors = [str(exc)]
        for error in errors:
            print(f"{path}: {error}")
        if errors:
            failed = True
        else:
            print(f"结构校验通过: {path}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
