"""Read-only watchlist validation: JSON syntax, schema and identity uniqueness."""
import argparse
import json
from pathlib import Path
from jsonschema import Draft202012Validator

SCHEMA = json.loads(Path(__file__).with_name('schema.json').read_text(encoding='utf-8'))
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)


def validate_watchlist(data):
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '$'}: {e.message}" for e in VALIDATOR.iter_errors(data)]
    if errors:
        return errors
    company_ids, securities = {}, {}
    for index, company in enumerate(data.get('companies', [])):
        cid = company['company_id']
        if cid in company_ids:
            errors.append(f'companies/{index}/company_id: 重复公司ID {cid}（首次位于companies/{company_ids[cid]}）')
        company_ids[cid] = index
        for security in company['securities']:
            key = (security['market'], security['ticker'])
            if key in securities:
                errors.append(f'companies/{index}/securities: 证券 {key[0]}:{key[1]} 已属于 {securities[key]}')
            securities[key] = cid
    return errors


def parse_watchlist(content):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'JSON对象含重复键：{key}')
            result[key] = value
        return result
    data = json.loads(content, object_pairs_hook=unique_keys)
    errors = validate_watchlist(data)
    if errors:
        raise ValueError('\n'.join(errors))
    data.setdefault('companies', [])  # Website edits must preserve disabled.
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args()
    failed = False
    for path in args.files:
        try:
            data = parse_watchlist(path.read_bytes())
            print(f'校验通过：{path}；停用登记名 {len(data.get("disabled", []))} 个，兼容股票条目 {len(data["companies"])} 条')
        except (OSError, ValueError) as exc:
            failed = True
            print(f'校验失败：{path}\n{exc}')
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
