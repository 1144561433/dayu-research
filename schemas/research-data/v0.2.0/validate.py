"""Check current-data packets without computing or asserting financial accuracy."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
SCHEMA_PATH = HERE / "schema.json"


def is_non_company_source_type(source_type):
    """Recognize explicit non-company types; other types still need identity review."""
    return source_type.strip().casefold() in {
        'user_input', 'third_party', 'third_party_research', 'derived', 'research_output'}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复 JSON 字段：{key}")
        result[key] = value
    return result


def _constant(value):
    raise ValueError(f"不允许非标准 JSON 数值：{value}")


def loads_json(content):
    return json.loads(content,
                      object_pairs_hook=_object, parse_constant=_constant)


def load_json(path):
    return loads_json(Path(path).read_bytes())


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _schema_errors(error, kind=None):
    """Report failing leaves; select a declared discriminator branch only."""
    children = error.context
    if error.validator in {"oneOf", "anyOf"} and children:
        if isinstance(error.instance, dict) and "kind" in error.instance:
            branches = error.schema[error.validator]
            matches = [i for i, branch in enumerate(branches)
                       if branch.get("properties", {}).get("kind", {}).get("const") == error.instance["kind"]]
            if len(matches) == 1:
                children = [child for child in children if child.schema_path[0] == matches[0]]
                kind = error.instance["kind"]
        for child in children:
            yield from _schema_errors(child, kind)
        return
    path = "/".join(map(str, error.absolute_path)) or "<root>"
    # Paths and actual leaf values identify the failure without dumping a packet.
    reason = (f"{error.validator}: {error.validator_value!r}"
              if error.validator in {"type", "pattern", "enum", "const"}
              else f"{error.validator}: {error.message}")
    if len(reason) > 240:
        reason = reason[:240] + "…"
    value = repr(error.instance)
    if len(value) > 120:
        value = value[:120] + "…"
    yield f"{path}: {f'kind={kind}; ' if kind else ''}{reason}; value={value}"


def _json_types_only(value):
    # json.dumps also accepts tuples and converts non-string keys. Those are
    # not equivalent inputs to JSON Schema's Python type checker and must not
    # share cached results with genuine JSON arrays/objects.
    pending = [value]
    while pending:
        item = pending.pop()
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                return False
            pending.extend(item.values())
        elif type(item) is list:
            pending.extend(item)
        elif type(item) not in {str, int, float, bool, type(None)}:
            return False
    return True


class ValidationSession:
    """In-run structural validation cache, bound to one loaded schema.

    Reuse only inside one operation. Every call fingerprints complete packet
    content; mutations revalidate. Cross-packet identity checks always run.
    Cache entries are diagnostics, never accepted financial facts or approval.
    """

    def __init__(self):
        schema = load_json(SCHEMA_PATH)
        Draft202012Validator.check_schema(schema)
        checker = FormatChecker()
        missing = {"date", "date-time", "uri"} - checker.checkers.keys()
        if missing:
            raise ValueError(f"缺少格式校验依赖 {sorted(missing)}；安装本目录 requirements.txt")
        self._validator = Draft202012Validator(schema, format_checker=checker)
        self._structure = {}

    def validate_bundles(self, bundles):
        bundles = list(bundles)
        errors = []
        for label, bundle in bundles:
            try:
                # Let the JSON encoder reject cycles before the type walk.
                serialized = canonical(bundle)
                fingerprint = (hashlib.sha256(serialized.encode("utf-8")).hexdigest()
                               if _json_types_only(bundle) else None)
            except (TypeError, ValueError):
                # Non-JSON Python inputs still receive schema diagnostics.
                fingerprint = None
            if fingerprint is None or fingerprint not in self._structure:
                details = tuple(detail for error in self._validator.iter_errors(bundle)
                                for detail in _schema_errors(error))
                if fingerprint is not None:
                    self._structure[fingerprint] = details
            else:
                details = self._structure[fingerprint]
            errors.extend(f"{label}:{detail}" for detail in details)
        if errors:
            return errors
        return _identity_errors(bundles)


def validate_bundles(bundles):
    """Validate a supplied set of current packets; never mutate or infer facts."""
    return ValidationSession().validate_bundles(bundles)


def _identity_errors(bundles):
    errors = []
    packets, sources, records = {}, {}, {}
    for label, bundle in bundles:
        source_id = bundle["source"]["id"]
        key = (bundle["subject"]["id"], source_id)
        if key in packets:
            errors.append(f"{label}: 对象和来源的数据包重复，已见于 {packets[key]}：{key}")
        packets[key] = label
        description = canonical(bundle["source"])
        if source_id in sources and sources[source_id] != description:
            errors.append(f"{label}: 同一来源 ID 的来源信息冲突：{source_id}")
        sources[source_id] = description
        for record in bundle["records"]:
            identity = record["id"]
            if identity in records:
                errors.append(f"{label}: 重复记录 ID，已见于 {records[identity]}：{identity}")
            records[identity] = label
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        bundles = [(str(path), load_json(path)) for path in args.bundles]
        errors = validate_bundles(bundles)
    except (OSError, ValueError) as exc:
        print(f"无法完成校验：{exc}", file=sys.stderr)
        return 1
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    count = sum(len(bundle["records"]) for _, bundle in bundles)
    print(f"通过：{len(bundles)} 个数据包、{count} 条记录的结构与身份检查。"
          "来源真实性、文件哈希及审核结论须在中间态核验。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
