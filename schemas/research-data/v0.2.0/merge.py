"""Prepare an incremental candidate in orch; never publish or mark data reviewed."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

from validate import canonical, load_json, validate_bundles

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "schemas"))
from frozen_records import check_update


def prepare_update(current, incoming, replace_ids=(), *, authorized_ids=(), instruction_ref=None):
    """Reuse identical records, append new IDs, and require explicit corrections."""
    for label, packet in [("incoming", incoming), ("current", current)]:
        if label == "incoming" or packet is not None:
            errors = validate_bundles([(label, packet)])
            if errors:
                raise ValueError("\n".join(errors))
    replace_ids = set(replace_ids)
    if current is None:
        if replace_ids:
            raise ValueError("首次建包不能指定替换记录")
        check_update(None, incoming, authorized_ids, instruction_ref)
        return deepcopy(incoming)
    for key in ("subject", "source"):
        if canonical(current[key]) != canonical(incoming[key]):
            raise ValueError(f"{key} 信息不同；核对身份及元数据后再合并")

    existing = {record["id"]: record for record in current["records"]}
    incoming_ids = {record["id"] for record in incoming["records"]}
    if not replace_ids <= existing.keys() & incoming_ids:
        raise ValueError("指定替换的 ID 必须同时存在于当前包和增量包")
    merged = deepcopy(current)
    positions = {record["id"]: i for i, record in enumerate(merged["records"])}
    for record in incoming["records"]:
        record = deepcopy(record)
        identity = record["id"]
        if identity in existing and "freeze" not in record and "freeze" in existing[identity]:
            record["freeze"] = existing[identity]["freeze"]
        if identity not in existing:
            merged["records"].append(deepcopy(record))
        elif canonical(existing[identity]) == canonical(record):
            continue
        elif identity not in replace_ids:
            raise ValueError(f"记录内容冲突，完成纠错审核后显式指定替换：{identity}")
        else:
            merged["records"][positions[identity]] = deepcopy(record)
    errors = validate_bundles([("merged", merged)])
    if errors:
        raise ValueError("\n".join(errors))
    check_update(current, merged, authorized_ids, instruction_ref)
    return merged


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incoming", required=True, type=Path)
    parser.add_argument("--current", type=Path)
    parser.add_argument("--replace-id", action="append", default=[])
    parser.add_argument("--user-authorized-id", action="append", default=[])
    parser.add_argument("--user-instruction-ref")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--project-root", type=Path, default=PROJECT_ROOT)
    args = parser.parse_args(argv)
    try:
        workpapers = (args.project_root / "orch" / "workpapers").resolve()
        output = args.output.resolve()
        if not output.is_relative_to(workpapers):
            raise ValueError("候选包必须写入项目 orch/workpapers/ 下")
        current = load_json(args.current) if args.current else None
        if args.current is not None and current is None:
            raise ValueError("已指定的当前包不得为 null")
        incoming = load_json(args.incoming)
        candidate = prepare_update(current, incoming, args.replace_id,
                                   authorized_ids=args.user_authorized_id,
                                   instruction_ref=args.user_instruction_ref)
        encoded = json.dumps(candidate, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            stream.write(encoded)
        if canonical(load_json(output)) != canonical(candidate):
            raise ValueError("候选包读回不一致，停止使用并修复该文件")
    except (OSError, ValueError) as exc:
        print(f"增量候选包未完成：{exc}", file=sys.stderr)
        return 1
    print(f"已生成候选包：{output}。核对审核底稿及实际增量后再正式写入。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
