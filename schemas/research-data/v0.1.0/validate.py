"""Validate structure and versioned references, without changing or interpreting data.

No network calls, formula execution, accounting tie-outs, source ranking, or selection.
Use --check-files for local artifact existence and SHA-256 checks as well.
"""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
from pathlib import Path
import sys

from jsonschema import Draft202012Validator, FormatChecker

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[2]
SCHEMA_PATH = HERE / "schema.json"


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复 JSON 字段：{key}")
        result[key] = value
    return result


def _constant(value):
    raise ValueError(f"不允许非标准 JSON 数值：{value}")


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"),
                      object_pairs_hook=_object, parse_constant=_constant)


def key_of(reference):
    return reference["id"], reference["version"]


def references(record):
    """Yield only defined reference fields; never interpret opaque extensions."""
    def citations(items, prefix):
        for i, item in enumerate(items):
            yield f"{prefix}/{i}/source", item["source"], {"source"}

    if "previous" in record:
        yield "previous", record["previous"], {record["kind"]}
    for i, link in enumerate(record.get("links", [])):
        yield f"links/{i}/target", link["target"], None
        yield from citations(link.get("evidence", []), f"links/{i}/evidence")
    p = record["payload"]
    kind = record["kind"]
    if kind == "data":
        prov = p["provenance"]
        if prov["origin"] == "source":
            yield from citations(prov["citations"], "payload/provenance/citations")
        else:
            yield "payload/provenance/process", prov["process"], {"process"}
    elif kind == "process":
        for i, item in enumerate(p["inputs"]):
            yield f"payload/inputs/{i}/record", item["record"], {"data"}
        yield from citations(p["method"].get("implementation", []), "payload/method/implementation")
        yield from citations(p.get("evidence", []), "payload/evidence")
        for field, target_kind in [("reviews", "review"), ("decisions", "decision")]:
            for i, target in enumerate(p.get(field, [])):
                yield f"payload/{field}/{i}", target, {target_kind}
    elif kind == "review":
        for i, target in enumerate(p["targets"]):
            yield f"payload/targets/{i}", target, None
        yield from citations(p.get("evidence", []), "payload/evidence")
    elif kind == "decision":
        for i, target in enumerate(p["reviews"]):
            yield f"payload/reviews/{i}", target, {"review"}
        yield from citations([p["instruction"]], "payload/instruction")
        for i, target in enumerate(p.get("selected_data", [])):
            yield f"payload/selected_data/{i}", target, {"data"}


def artifacts(record):
    p = record["payload"]
    if record["kind"] == "source":
        yield from p.get("artifacts", [])
    elif record["kind"] == "data" and p["provenance"]["origin"] == "source":
        yield from p["provenance"].get("capture", {}).get("artifacts", [])


def _cycle_members(graph):
    # Iterative topological elimination avoids recursion limits for long histories.
    degree = {key: 0 for key in graph}
    for children in graph.values():
        for child in children:
            if child in degree:
                degree[child] += 1
    ready = deque(key for key, value in degree.items() if value == 0)
    while ready:
        key = ready.popleft()
        for child in graph[key]:
            if child in degree:
                degree[child] -= 1
                if degree[child] == 0:
                    ready.append(child)
    return [key for key, value in degree.items() if value > 0]


def validate_bundles(bundles, *, check_files=False, project_root=PROJECT_ROOT):
    """bundles: (display_name, parsed_json) pairs; return errors, never mutate."""
    schema = load_json(SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)
    checker = FormatChecker()
    missing = {"date", "date-time", "uri"} - checker.checkers.keys()
    if missing:
        raise ValueError(f"缺少格式校验依赖 {sorted(missing)}；请安装本目录 requirements.txt")
    validator = Draft202012Validator(schema, format_checker=checker)
    errors = []
    for label, bundle in bundles:
        for error in validator.iter_errors(bundle):
            path = "/".join(str(part) for part in error.absolute_path) or "<root>"
            # Avoid dumping an entire source packet in the error message.
            reason = error.message if error.validator not in {"oneOf", "anyOf"} else "不满足该位置的类型/必填字段组合"
            errors.append(f"{label}:{path}: {reason}")
    if errors:
        return errors  # Structural errors cannot safely be traversed as records.

    index = {}
    snapshots = {}
    kinds = {}
    for label, bundle in bundles:
        local = set()
        for record in bundle["records"]:
            key = key_of(record)
            if key in local:
                errors.append(f"{label}: 重复记录键 {key}")
            local.add(key)
            # Python equality conflates JSON booleans and numbers (True == 1).
            snapshot = json.dumps(record, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":"), allow_nan=False)
            if key in snapshots and snapshot != snapshots[key]:
                errors.append(f"{label}: 同一记录版本内容冲突 {key}")
            else:
                index[key] = record
                snapshots[key] = snapshot
            if record["id"] in kinds and kinds[record["id"]] != record["kind"]:
                errors.append(f"{label}: 同一 id 不能变更记录类型 {record['id']}")
            kinds[record["id"]] = record["kind"]

    graph = {key: set() for key in index}
    root = Path(project_root).resolve()
    for key, record in index.items():
        for location, target, expected in references(record):
            target_key = key_of(target)
            if target_key not in index:
                errors.append(f"{key}/{location}: 缺少精确引用版本 {target_key}")
            elif expected and index[target_key]["kind"] not in expected:
                errors.append(f"{key}/{location}: 引用类型错误，要求 {sorted(expected)}，得到 {index[target_key]['kind']}")
            if target_key == key:
                errors.append(f"{key}/{location}: 不允许直接引用自身")

        previous = record.get("previous")
        if previous and (previous["id"] != record["id"] or previous["version"] >= record["version"]):
            errors.append(f"{key}: previous 必须是同一 id 的较早版本")
        p = record["payload"]
        if record["kind"] == "process":
            names = [item["name"] for item in p["inputs"]]
            if len(names) != len(set(names)):
                errors.append(f"{key}: 处理输入名称重复")
            graph[key].update(key_of(item["record"]) for item in p["inputs"])
        elif record["kind"] == "data" and p["provenance"]["origin"] == "derived":
            graph[key].add(key_of(p["provenance"]["process"]))

        for artifact in artifacts(record):
            relative = Path(artifact["path"])
            if relative.is_absolute() or ".." in relative.parts:
                errors.append(f"{key}: 原件/衍生文件路径必须位于项目根目录内：{relative}")
                continue
            if check_files:
                path = (root / relative).resolve()
                if not path.is_relative_to(root):
                    errors.append(f"{key}: 文件解析到项目目录外：{relative}")
                    continue
                try:
                    digest = hashlib.sha256()
                    with path.open("rb") as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(chunk)
                    if digest.hexdigest().lower() != artifact["sha256"].lower():
                        errors.append(f"{key}: 文件 SHA-256 不匹配：{relative}")
                except OSError as exc:
                    errors.append(f"{key}: 无法读取原件/衍生文件 {relative}: {exc}")

    blocked = _cycle_members(graph)
    if blocked:
        errors.append(f"派生依赖存在循环，涉及或受其影响的记录：{sorted(blocked)}")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", nargs="+", type=Path)
    parser.add_argument("--check-files", action="store_true")
    parser.add_argument("--project-root", type=Path, default=PROJECT_ROOT)
    args = parser.parse_args(argv)
    try:
        bundles = [(str(path), load_json(path)) for path in args.bundles]
        errors = validate_bundles(bundles, check_files=args.check_files, project_root=args.project_root)
    except (OSError, ValueError) as exc:
        print(f"无法完成校验：{exc}", file=sys.stderr)
        return 1
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    count = sum(len(bundle["records"]) for _, bundle in bundles)
    file_count = sum(1 for _, bundle in bundles for record in bundle["records"] for _ in artifacts(record))
    if args.check_files:
        file_note = f"，已检查 {file_count} 处文件引用及哈希" if file_count else "；本次没有文件引用，来源使用内嵌文本"
    else:
        file_note = "；未检查引用文件及哈希"
    print(f"通过：{len(bundles)} 个数据包、{count} 条记录的结构与引用{file_note}。未作会计审核或数值真实性判断。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
