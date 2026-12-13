"""Read-only validation of disclosure plans and stable item identities."""
import argparse
import json
import math
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker


SCHEMA = json.loads(Path(__file__).with_name('schema.json').read_text(encoding='utf-8'))
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())


def validate_plan(data):
    if not {"date", "date-time"}.issubset(VALIDATOR.format_checker.checkers):
        return ["缺少日期格式检查器，请安装 jsonschema[format-nongpl]"]
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '$'}: {e.message}" for e in VALIDATOR.iter_errors(data)]
    if errors:
        return errors
    ids, targets = set(), set()
    for index, item in enumerate(data['items']):
        if item['id'] in ids:
            errors.append(f"items/{index}/id: 重复计划ID {item['id']}")
        ids.add(item['id'])
        key = (item['company']['directory'], item['period']['fiscal_year'],
               item['period']['fiscal_period'], item['target']['category'], item['target']['name'])
        if key in targets:
            errors.append(f'items/{index}: 公司、期间及目标重复')
        targets.add(key)
    return errors


def parse_json(content):
    """Decode JSON without discarding conflicting keys or nonfinite numbers."""
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'JSON对象含重复键：{key}')
            result[key] = value
        return result
    def invalid_number(value):
        raise ValueError(f'JSON不允许非有限数值：{value}')

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            invalid_number(value)
        return number

    return json.loads(content, object_pairs_hook=unique_keys,
                      parse_constant=invalid_number, parse_float=finite_float)


def parse_plan(content):
    data = parse_json(content)
    errors = validate_plan(data)
    if errors:
        raise ValueError('\n'.join(errors))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args()
    failed = False
    for path in args.files:
        try:
            data = parse_plan(path.read_bytes())
            print(f'校验通过：{path}；{len(data["items"])}条计划')
        except (OSError, ValueError) as exc:
            failed = True
            print(f'校验失败：{path}\n{exc}')
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
