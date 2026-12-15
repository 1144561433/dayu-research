"""Read-only checks of an explicitly listed review pack; never financial approval.

CLI: python -m src.research_tools.review_pack --manifest INPUT --output NEW.json
Output must be a new file under this project's orch/workpapers directory.

Manifest v1: {"manifest_version":"1", "subject_id":"entity_...", "files":[
  {"kind":"raw|normalize|reading_notes", "path":"relative-to-manifest.json",
   "sha256":"optional expected digest", "source_id":"optional raw source ID",
   "record_count":123, "record_ids":["optional exact expected inventory"]}]}
All optional expectations are checked, never inferred from filenames. Omit unused
kinds for partial work; absence is reported and is not proof of completeness.
Optional reported_source_ids lists independently established coverage IDs when
Raw includes supplements. Omission declares all supplied Raw as coverage.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import re
import sys
import time

from .artifacts import read_bytes_checked, sha256_bytes, strict_json_loads, write_json_new

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = {"raw": ("research-data", "0.2.0"), "normalize": ("normalize", "0.2.0"),
            "reading_notes": ("reading-notes", "0.1.0")}
LIMITATIONS = [
    "Only the explicitly supplied files and exact byte snapshots are inspected; no directory discovery or completeness inference.",
    "Structure, IDs, hashes and equal field strings do not establish source authority, financial meaning, extraction accuracy or user approval.",
    "No arithmetic, sign, tax, allocation, duplicate economic effect, statement tie-out, accounting basis or restatement review is performed.",
    "Raw period labels and units are preserved literally; no calendar inference, currency/scale conversion or semantic mapping is performed.",
    "Research choices, six-category review classification, fact_status truth and approval history require human review; no missing fact or amount becomes zero or a pending decision.",
    "Only explicitly declared reference_pointers are checked for local reachability; other free-text references, quotes and source authority are not authenticated.",
    "No input, data/, registry, publication or freeze state is written. Output is a workpaper candidate only.",
]


def _validators():
    modules, identities = {}, []
    for kind, (directory, version) in VERSIONS.items():
        base = ROOT / "schemas" / directory / ("v" + version)
        spec = importlib.util.spec_from_file_location("review_pack_" + kind, base / "validate.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules[kind] = module
        for name in ("validate.py", "schema.json"):
            _, identity = read_bytes_checked(base / name)
            identities.append(identity)
    return modules, identities


def _manifest(value):
    required = {"manifest_version", "subject_id", "files"}
    if (not isinstance(value, dict) or not required <= value.keys()
            or set(value) - required - {"reported_source_ids"}):
        raise ValueError("Manifest requires manifest_version, subject_id and files; optional reported_source_ids")
    if value["manifest_version"] != "1":
        raise ValueError("Only review-pack manifest_version 1 is supported")
    if not isinstance(value["subject_id"], str) or not re.fullmatch(
            r"entity_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", value["subject_id"]):
        raise ValueError("Manifest subject_id must be an explicit current entity ID")
    if not isinstance(value["files"], list):
        raise ValueError("Manifest files must be a list")
    if 'reported_source_ids' in value:
        ids = value['reported_source_ids']
        if (not isinstance(ids, list) or any(not isinstance(sid, str) or not sid for sid in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('reported_source_ids must be an independently declared unique list of source IDs')
    for entry in value["files"]:
        allowed = {"kind", "path", "sha256", "source_id", "record_count", "record_ids", "reference_pointers", "reference_base"}
        if not isinstance(entry, dict) or set(entry) - allowed or not {"kind", "path"} <= entry.keys():
            raise ValueError("Invalid manifest file entry or unknown field")
        if not isinstance(entry["kind"], str) or entry["kind"] not in VERSIONS or not isinstance(entry["path"], str) or not entry["path"].strip():
            raise ValueError("Each file requires a supported kind and nonempty path")
        if "reference_pointers" in entry:
            pointers = entry["reference_pointers"]
            if (not isinstance(pointers, list) or any(not isinstance(p, str) or not p.startswith("/")
                    or re.search(r"~(?![01])", p) for p in pointers) or len(set(pointers)) != len(pointers)):
                raise ValueError("reference_pointers must be unique RFC 6901 pointers")
        if "reference_base" in entry and ("reference_pointers" not in entry or
                not isinstance(entry["reference_base"], str) or not entry["reference_base"].strip()):
            raise ValueError("reference_base requires reference_pointers and a nonempty directory path")
        if "sha256" in entry and (not isinstance(entry["sha256"], str) or
                not re.fullmatch(r"[0-9a-fA-F]{64}", entry["sha256"])):
            raise ValueError("Manifest sha256 must have 64 hexadecimal characters")
        if "source_id" in entry and (entry["kind"] != "raw" or not isinstance(entry["source_id"], str)):
            raise ValueError("source_id expectation is only applicable to Raw")
        if "record_count" in entry and (type(entry["record_count"]) is not int or entry["record_count"] < 0):
            raise ValueError("record_count must be a nonnegative integer")
        if "record_ids" in entry and (not isinstance(entry["record_ids"], list) or
                any(not isinstance(i, str) or not i for i in entry["record_ids"]) or
                len(set(entry["record_ids"])) != len(entry["record_ids"])):
            raise ValueError("record_ids must be an explicit unique list of nonempty IDs")
    return value


class ReviewPackSnapshot:
    """In-run Raw lookup plus mechanical diagnostics, constructed by load_review_pack.

    Queries return detached copies of every match, never an automatically chosen
    record. An empty result describes only the explicitly supplied usable inputs.
    Financial meaning, completeness and approval are not established here.
    """

    def __init__(self, report, raw, *, raw_validation=None):
        self._report = report
        self._raw_validation = raw_validation
        # The diagnostic report intentionally inspects these packets so callers
        # can see the discrepancy. They must not become usable query inputs.
        excluded = {d["file"] for d in report["diagnostics"] if d["code"] in {
            "subject_mismatch", "source_manifest_mismatch", "record_count_mismatch",
            "record_inventory_mismatch"}}
        self._records, self._sources = _raw_indexes(
            item for item in raw if item[0]["manifest_index"] not in excluded)

    @property
    def report(self):
        """The existing review-pack report, detached from this snapshot."""
        return deepcopy(self._report)

    @property
    def record_ids(self):
        return tuple(self._records)

    @property
    def source_ids(self):
        return tuple(self._sources)

    def record_matches(self, record_id):
        """Return all {file, record} matches; file binds source ID and byte identity."""
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("record_id must be a nonempty string")
        return tuple(deepcopy({"file": info, "record": row})
                     for info, row in self._records.get(record_id, ()))

    def source_matches(self, source_id):
        """Return all {file, package} matches, including equal duplicate sources."""
        if not isinstance(source_id, str) or not source_id:
            raise ValueError("source_id must be a nonempty string")
        return tuple(deepcopy({"file": info, "package": package})
                     for info, package in self._sources.get(source_id, ()))


def _raw_indexes(raw):
    records, sources = defaultdict(list), defaultdict(list)
    for info, package, _ in raw:
        sources[package["source"]["id"]].append((info, package))
        for record in package["records"]:
            records[record["id"]].append((info, record))
    return records, sources


def load_review_pack(manifest_path, *, expected_sha256=None, previous=None):
    """Load once for repeated Raw queries and a full mechanical diagnostic report.

    Bad manifest raises ValueError. Individual file/schema/hash failures remain
    in snapshot.report, so one broken packet cannot conceal other packets.
    For consecutive drafts in one operation, pass the previous live snapshot
    to reuse Raw schema checks by content. All bytes, expectations, batch
    identities and references are checked anew. No files are written.
    """
    started = time.perf_counter()
    content, manifest_identity = read_bytes_checked(manifest_path, expected_sha256)
    manifest = _manifest(strict_json_loads(content))
    base = Path(manifest_identity["path"]).parent
    validators, validator_identities = _validators()
    implementation = read_bytes_checked(__file__)[1]
    raw_validation = None
    if previous is not None:
        if not isinstance(previous, ReviewPackSnapshot):
            raise TypeError("previous must be a live ReviewPackSnapshot")
        prior = previous._report
        if (prior["subject_id"] == manifest["subject_id"]
                and prior["implementation"] == implementation and prior["validators"] == validator_identities):
            raw_validation = previous._raw_validation
    if raw_validation is None:
        raw_validation = validators["raw"].ValidationSession()
    diagnostics, files, usable, reference_checks = [], [], [], []
    # Unvalidated IDs can explain blocked checks, never supply queryable facts.
    blocked_records, blocked_sources = defaultdict(set), defaultdict(set)
    blocked_inputs = {}

    def issue(code, message, *, severity="error", **context):
        diagnostics.append(dict(code=code, severity=severity, message=message, **context))

    seen_paths = {}
    for index, entry in enumerate(manifest["files"]):
        path = Path(entry["path"])
        path = path if path.is_absolute() else base / path
        info = {"manifest_index": index, "kind": entry["kind"], "declared_path": entry["path"],
                "schema_status": "not_checked", "hash_expectation": "not_supplied"}
        files.append(info)
        try:
            resolved = str(path.resolve(strict=True))
            if resolved in seen_paths:
                issue("duplicate_file", "Same resolved file listed more than once", file=index,
                      previous_file=seen_paths[resolved])
                previous = files[seen_paths[resolved]]
                info.update({key: previous[key] for key in ("path", "sha256", "bytes") if key in previous})
                info["schema_status"] = "skipped_duplicate_file"
                continue
            payload, identity = read_bytes_checked(path)
            info.update(identity)
            seen_paths[identity["path"]] = index
            if "sha256" in entry:
                info["hash_expectation"] = "equal" if identity["sha256"] == entry["sha256"].lower() else "mismatch"
                if info["hash_expectation"] == "mismatch":
                    issue("input_hash_changed", "Current bytes differ from the manifest expectation; excluded from reference checks",
                          file=index, expected=entry["sha256"].lower(), actual=identity["sha256"])
                    info["schema_status"] = "skipped_changed_input"
                    continue
            package = strict_json_loads(payload)
        except (OSError, ValueError) as exc:
            info["schema_status"] = "input_error"
            issue("input_unreadable", str(exc), file=index)
            continue
        if "reference_pointers" in entry:
            from .documents import check_json_references
            reference_path = Path(info["path"])
            if "reference_base" in entry:
                directory = Path(entry["reference_base"])
                directory = directory if directory.is_absolute() else base / directory
                reference_path = directory / reference_path.name
            checked = check_json_references(package, entry["reference_pointers"], document_path=reference_path)
            reference_checks.append({"file": index, **checked})
            for diagnostic in checked["issues"]:
                issue("review_reference_" + diagnostic["code"], "Explicit local review reference check failed",
                      file=index, pointer=diagnostic["pointer"], target=diagnostic.get("target"))
        kind = entry["kind"]
        version = package.get("schema_version") if isinstance(package, dict) else None
        if version != VERSIONS[kind][1]:
            info["schema_status"] = "not_applicable_version"
            issue("unsupported_schema_version", "Current validator is not applicable; no upgrade or fact classification attempted",
                  file=index, expected=VERSIONS[kind][1], actual=version)
            continue
        if kind == "raw":
            errors = raw_validation.validate_bundles([(str(path), package)])
        elif kind == "normalize":
            errors = validators[kind].validate_package(package)
        else:
            # Check the existing notes schema before cross-file processing. The
            # complete existing validator runs below on Raw byte snapshots.
            from jsonschema import Draft202012Validator, FormatChecker
            schema = validators[kind].load_json(validators[kind].HERE / "schema.json")
            errors = [f"{'/'.join(map(str, e.absolute_path)) or '$'}: {e.message}"
                      for e in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(package)]
        info["schema_status"] = "invalid" if errors else "valid"
        for error in errors:
            issue("schema_validation", error, file=index)
        if errors:
            if kind == "raw":
                blocked_inputs[index] = {"file": index, "reason": "schema_validation",
                                        "normalize_targets_blocked": 0, "normalize_sources_blocked": 0}
                source = package.get("source")
                if isinstance(source, dict) and isinstance(source.get("id"), str):
                    blocked_sources[source["id"]].add(index)
                rows = package.get("records")
                if isinstance(rows, list):
                    for row in rows:
                        if isinstance(row, dict) and isinstance(row.get("id"), str):
                            blocked_records[row["id"]].add(index)
            continue
        info["subject_id"] = package["subject"]["id"]
        info["subject_matches_manifest"] = info["subject_id"] == manifest["subject_id"]
        if not info["subject_matches_manifest"]:
            issue("subject_mismatch", "Packet subject does not match explicitly requested subject", file=index,
                  expected=manifest["subject_id"], actual=info["subject_id"])
        if kind == "raw":
            info["source_id"] = package["source"]["id"]
            if "source_id" in entry and entry["source_id"] != info["source_id"]:
                issue("source_manifest_mismatch", "Raw source ID differs from file manifest", file=index,
                      expected=entry["source_id"], actual=info["source_id"])
        rows = package["notes" if kind == "reading_notes" else "records"]
        ids = [r["id"] for r in rows]
        info["record_count"] = len(rows)
        if not rows:
            issue("empty_records", "No records to inspect in this packet", file=index, severity="warning")
        if "record_count" in entry and entry["record_count"] != len(rows):
            issue("record_count_mismatch", "Manifest count differs from actual packet", file=index,
                  expected=entry["record_count"], actual=len(rows))
        if "record_ids" in entry and set(entry["record_ids"]) != set(ids):
            issue("record_inventory_mismatch", "Manifest IDs differ from actual packet", file=index,
                  missing=sorted(set(entry["record_ids"]) - set(ids)), extra=sorted(set(ids) - set(entry["record_ids"])))
        usable.append((info, package, payload))

    groups = {kind: [item for item in usable if item[0]["kind"] == kind] for kind in VERSIONS}
    raw = groups["raw"]
    if not manifest["files"]:
        issue("empty_file_set", "No files selected; no review objects inspected")
    if not raw:
        issue("no_usable_raw", "No current, valid, unchanged Raw packets available for reference checks")
    # Batch validator supplies existing packet/source/record identity rules.
    for error in raw_validation.validate_bundles([(i["path"], p) for i, p, _ in raw]):
        issue("raw_batch_validation", error)

    records, sources = _raw_indexes(raw)
    reported = set(manifest.get("reported_source_ids", sources))
    for sid in sorted(reported - sources.keys()):
        issue("reported_source_missing", "Declared reported source is not in usable Raw", source_id=sid)
    zero_count = missing_count = 0
    for info, package, _ in raw:
        for record in package["records"]:
            if record["value"]["kind"] == "missing":
                missing_count += 1
            if record["value"]["kind"] == "decimal" and Decimal(record["value"]["decimal"]) == 0:
                zero_count += 1
    # Do not collapse even equal duplicate IDs. Conflicting or duplicate targets
    # cannot be selected automatically by dictionary overwrite or first match.
    for kind, entries in groups.items():
        seen = {}
        for info, package, _ in entries:
            for row in package["notes" if kind == "reading_notes" else "records"]:
                rid = row["id"]
                if rid in seen:
                    old_info, old_row = seen[rid]
                    issue("duplicate_id", "Repeated ID; equality does not authorize merging", kind=kind,
                          file=info["manifest_index"], previous_file=old_info["manifest_index"], record_id=rid,
                          content_equal=(row == old_row))
                else:
                    seen[rid] = (info, row)

    links, state_counts = [], Counter()
    unknown_amounts = 0
    for info, package, _ in groups["normalize"]:
        for record in package["records"]:
            rid, target = record["id"], record["target_record_id"]
            state_counts[f"adjust={str(record['adjust']).lower()},fact_status={record['fact_status']}"] += 1
            if record["amount"] is None:
                unknown_amounts += 1
            link = {"file": info["manifest_index"], "adjustment_id": rid, "target_record_id": target,
                    "target_status": "not_found", "comparisons": [],
                    "fact_status_declared": record["fact_status"], "adjust_declared": record["adjust"],
                    "execution_declared": record.get("execution"),
                    "amount_state": "null_not_zero" if record["amount"] is None else "explicit_amount"}
            links.append(link)
            matches = records.get(target, [])
            if len(matches) != 1:
                blockers = sorted(blocked_records[target]) if not matches else []
                link["target_status"] = "ambiguous" if matches else "blocked_invalid_input" if blockers else "not_found"
                if blockers:
                    link["blocking_files"] = blockers
                    for index in blockers:
                        blocked_inputs[index]["normalize_targets_blocked"] += 1
                issue("target_" + link["target_status"], "Normalize target cannot be resolved uniquely in supplied valid Raw",
                      record_id=rid, target_record_id=target, **({"blocking_files": blockers} if blockers else {}))
            else:
                target_info, target_row = matches[0]
                link.update(target_status="resolved", target_file=target_info["manifest_index"])
                if target_info["source_id"] not in reported:
                    link["target_status"] = "not_reported"
                    issue("target_not_reported", "Target is outside declared reported sources",
                          record_id=rid, target_record_id=target, source_id=target_info["source_id"])
                if info["subject_id"] != target_info["subject_id"]:
                    issue("target_subject_mismatch", "Normalize and Raw target subjects differ", record_id=rid, target_record_id=target)
                context = target_row["context"]
                period = context.get("period", {})
                wanted = record["period"]
                fields = ("instant",) if wanted["basis"] == "instant" else ("start", "end")
                comparisons = [("period." + f, wanted.get(f), period.get(f)) for f in fields]
                opposite = ("start", "end") if wanted["basis"] == "instant" else ("instant",)
                for field in opposite:
                    if period.get(field) is not None:
                        issue("target_period_kind_mismatch", "Raw contains a conflicting instant/duration field", record_id=rid, field=field, actual=period[field])
                if record["amount"] is not None:
                    comparisons += [("amount." + f, record["amount"][f], context.get(f)) for f in ("unit", "scale", "currency")]
                for field, expected, actual in comparisons:
                    status = "unknown" if actual is None else "equal" if expected == actual else "different"
                    link["comparisons"].append(dict(field=field, expected=expected, actual=actual, status=status))
                    if status != "equal":
                        issue("target_field_" + status, "Literal field comparison requires review; no conversion or semantic inference", severity="warning",
                              record_id=rid, target_record_id=target, field=field, expected=expected, actual=actual)
                link["period_basis_review"] = "not_checked_raw_has_no_structured_basis"
                if target_row["value"]["kind"] == "missing":
                    issue("target_value_missing", "Target value is missing, not zero", severity="warning", record_id=rid, target_record_id=target)
            for source in record["sources"]:
                sid = source["source_id"]
                if sid not in sources:
                    blockers = sorted(blocked_sources[sid])
                    if blockers:
                        for index in blockers:
                            blocked_inputs[index]["normalize_sources_blocked"] += 1
                        issue("source_blocked_invalid_input", "Source ID appears in invalid Raw; repair root input before reference checks",
                              record_id=rid, source_id=sid, blocking_files=blockers)
                    else:
                        issue("supplemental_source_unverified", "Source is outside supplied Raw; permissible supplemental evidence needs human identity/evidence review", severity="warning",
                              record_id=rid, source_id=sid, availability_declared="availability" in source)
                elif len(sources[sid]) != 1:
                    issue("source_ambiguous", "Normalize source ID resolves to more than one Raw packet", record_id=rid, source_id=sid)
                elif sources[sid][0][0]["subject_id"] != info["subject_id"]:
                    issue("source_subject_mismatch", "Normalize evidence source belongs to a different supplied subject", record_id=rid, source_id=sid)

    notes_checks = []
    # Reuse the exact parsed byte snapshots and their hashes, without temporary
    # files or another read of paths that may have changed since hashing.
    raw_bundles = [(i["path"], p) for i, p, _ in raw]
    raw_hashes = {i["path"]: i["sha256"] for i, _, _ in raw}
    for info, package, _ in groups["reading_notes"]:
        errors = validators["reading_notes"].validate_bound_bundles(
            package, raw_bundles, raw_hashes, reported_source_ids=manifest.get('reported_source_ids'),
            raw_validation_session=raw_validation)
        for error in errors:
            issue("reading_notes_validation", error, file=info["manifest_index"])
        notes_checks.append({"file": info["manifest_index"], "validator_errors": len(errors),
                             "raw_files_supplied": len(raw), "scope": "valid_current_unchanged_raw_snapshots_only"})
    counts = Counter(d["severity"] for d in diagnostics)
    summary = {
        "status": "diagnostics_present" if diagnostics else "selected_mechanical_checks_clear",
        "files_selected": len(files), "files_usable": len(usable),
        "kinds_absent": [k for k in VERSIONS if not any(f["kind"] == k for f in files)],
        "files_by_kind": dict(Counter(f["kind"] for f in files)),
        "records_in_usable_files": {k: sum(i["record_count"] for i, _, _ in g) for k, g in groups.items()},
        "diagnostics_by_severity": dict(counts), "diagnostics_by_code": dict(Counter(d["code"] for d in diagnostics)),
        "normalize_declared_states": dict(state_counts), "normalize_null_amounts": unknown_amounts,
        "raw_missing_values": missing_count, "raw_explicit_zero_decimal_values": zero_count,
        "invalid_raw_dependencies": list(blocked_inputs.values()),
        "research_decisions_and_business_approval": "not_checked",
    }
    report = {"kind": "review_pack_workpaper_candidate", "tool_version": "1", "generated_at": datetime.now(timezone.utc).isoformat(),
            "subject_id": manifest["subject_id"], "manifest": manifest_identity,
            "implementation": implementation, "validators": validator_identities,
            "summary": summary, "files": files, "normalize_target_checks": links,
            "reading_notes_checks": notes_checks, "local_reference_checks": reference_checks, "diagnostics": diagnostics,
            "limitations": LIMITATIONS, "elapsed_seconds": round(time.perf_counter() - started, 6)}
    return ReviewPackSnapshot(report, raw, raw_validation=raw_validation)


def inspect_review_pack(manifest_path, *, expected_sha256=None):
    """Return the existing diagnostic report without exposing the query snapshot."""
    return load_review_pack(manifest_path, expected_sha256=expected_sha256).report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--expected-sha256", help="Expected manifest SHA-256")
    parser.add_argument("--output", required=True, type=Path, help="New JSON under orch/workpapers/")
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        workpapers = (ROOT / "orch/workpapers").resolve()
        if not output.is_relative_to(workpapers) or output == workpapers:
            raise ValueError("Output must be a new workpaper file under this project's orch/workpapers/")
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("Output already exists; choose a new path")
        report = inspect_review_pack(args.manifest, expected_sha256=args.expected_sha256)
        write_json_new(args.output, report)
        print(json.dumps({"output": str(output), **report["summary"]}, ensure_ascii=False))
        return 1 if report["diagnostics"] else 0
    except (OSError, ValueError) as exc:
        print(f"Cannot inspect review pack: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
