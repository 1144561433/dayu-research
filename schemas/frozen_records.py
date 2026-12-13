"""Check record freeze constraints before a write; never write or grant approval."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复 JSON 字段：{key}")
        result[key] = value
    return result


def load_json(path):
    def invalid(value):
        raise ValueError(f"不允许非标准 JSON 数值：{value}")
    return json.loads(Path(path).read_text(encoding="utf-8"),
                      object_pairs_hook=_object, parse_constant=invalid)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _parts(packet):
    if packet is None:
        return {}, None
    if packet.get("kind") == "reading_notes":
        collections = [("notes", "id"), ("source_availability", "source_id")]
        # Coverage hashes are an index, not the note's contents or subject.
        excluded = {"notes", "source_availability", "covered_sources"}
    elif packet.get("kind") == "normalize" or "source" in packet:
        collections = [("records", "id")]
        excluded = {"records"}
    else:
        raise ValueError("仅支持原披露、Normalize 和读取附注数据包")
    result = {}
    for field, key in collections:
        for record in packet[field]:
            identity = record[key]
            if "freeze" in record and type(record["freeze"]) is not bool:
                raise ValueError(f"freeze 必须为布尔值：{identity}")
            location = (field, identity)
            if location in result:
                raise ValueError(f"重复记录标识：{field}/{identity}")
            result[location] = record
    shared = {k: v for k, v in packet.items() if k not in excluded}
    return result, shared


def check_update(current, candidate, authorized_ids=(), instruction_ref=None):
    """Compare complete packets; explicit scoped user authority is checked by caller."""
    old, old_shared = _parts(current)
    new, new_shared = _parts(candidate)
    locations = old.keys() | new.keys()
    fields = {}
    for field, identity in locations:
        fields.setdefault(identity, set()).add(field)
    authorized = set()
    for ref in authorized_ids:
        if isinstance(ref, str):
            matches = fields.get(ref, set())
            if len(matches) > 1:
                raise ValueError(f"授权 ID 属于多个集合，请明确集合：{ref}")
            location = (next(iter(matches), None), ref)
        elif (isinstance(ref, dict) and set(ref) == {"collection", "id"}
              and all(isinstance(value, str) for value in ref.values())):
            location = (ref["collection"], ref["id"])
        else:
            raise ValueError("冻结授权须指定 ID 或集合与 ID")
        if location not in locations:
            raise ValueError(f"授权 ID 不在本次数据包中：{ref}")
        authorized.add(location)
    if authorized and (not isinstance(instruction_ref, str) or not instruction_ref.strip()):
        raise ValueError("指定冻结变更授权 ID 时须提供用户原始指令入口")
    errors = []
    for key in locations:
        before, after = old.get(key), new.get(key)
        was_frozen = before is not None and before.get("freeze", False)
        now_frozen = after is not None and after.get("freeze", False)
        needs_authority = (
            (now_frozen and not was_frozen)
            or (was_frozen and (_canonical(before) != _canonical(after)
                                or _canonical(old_shared) != _canonical(new_shared)))
        )
        if needs_authority and key not in authorized:
            errors.append(f"冻结、修改冻结内容、删除或解冻须用户明确指令：{key[0]}/{key[1]}")
    if errors:
        raise ValueError("\n".join(sorted(errors)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current", type=Path)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--candidate", type=Path)
    target.add_argument("--delete-file", action="store_true")
    parser.add_argument("--user-authorized-id", action="append", default=[])
    parser.add_argument("--user-authorized-record", nargs=2, action="append", default=[],
                        metavar=("COLLECTION", "ID"))
    parser.add_argument("--user-instruction-ref")
    args = parser.parse_args(argv)
    try:
        if args.delete_file and not args.current:
            raise ValueError("删除检查须指定当前文件")
        current = load_json(args.current) if args.current else None
        candidate = load_json(args.candidate) if args.candidate else None
        authorized = args.user_authorized_id + [
            {"collection": field, "id": identity} for field, identity in args.user_authorized_record]
        check_update(current, candidate, authorized, args.user_instruction_ref)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"冻结变更检查未通过：{exc}", file=sys.stderr)
        return 1
    print("冻结变更检查通过；执行者仍须核对用户原始指令及其操作、记录范围，按各契约完成结构和引用校验。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
