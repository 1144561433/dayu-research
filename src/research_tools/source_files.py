"""Check explicit source-file records and formats; never certify financial coverage."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import sys
import tempfile
import wave
import zipfile

from .artifacts import within_directory, read_bytes_checked, read_json_checked, write_json_new
from .media_common import check_output_path, file_identity

SCHEMA = "source_files.v1"


def validate_records(value):
    """Validate the single versioned schema; legacy inputs require explicit mapping."""
    from jsonschema import Draft202012Validator
    schema_path = Path(__file__).resolve().parents[2] / "schemas/source-files/v0.1.0/schema.json"
    schema, _ = read_json_checked(schema_path)
    errors = list(Draft202012Validator(schema).iter_errors(value))
    if errors:
        first = errors[0]
        raise ValueError(f"source_files.v1 {list(first.absolute_path)}: {first.message}")
    return value


def check_records(value, *, project_root, temporary_roots=()):
    validate_records(value)
    root = Path(project_root).resolve(strict=True)
    if isinstance(temporary_roots, (str, bytes, Path)):
        raise ValueError("temporary_roots must be a sequence of paths")
    explicit_roots = [(root / "orch").resolve(), *[(root / p).resolve() for p in temporary_roots]]
    system_temp = Path(tempfile.gettempdir()).resolve()
    def is_temporary(path):
        # A project explicitly rooted under the OS temp directory still owns its
        # formal paths. Symlinks escaping it are classified by their actual target.
        return (any(within_directory(path, p) for p in explicit_roots)
                or (within_directory(path, system_temp) and not within_directory(path, root)))
    base = (root / value["path_base"]).resolve()
    diagnostics, files, ids = [], [], {}
    for r in value["files"]:
        if r["id"] in ids:
            diagnostics.append({"code": "duplicate_file_id", "id": r["id"]})
        ids.setdefault(r["id"], []).append(r)
    from graphlib import CycleError, TopologicalSorter
    graph = TopologicalSorter()
    for r in value["files"]:
        path = (base / r["path"]).resolve()
        if r["required_for_delivery"] and is_temporary(path):
            diagnostics.append({"code": "required_artifact_only_at_temporary_path", "id": r["id"], "path": str(path)})
        try:
            identity = file_identity(path)
            files.append({"id": r["id"], **identity})
            if identity["sha256"] != r["sha256"] or identity["bytes"] != r["bytes"]:
                diagnostics.append({"code": "file_identity_mismatch", "id": r["id"], "actual": identity})
        except (OSError, ValueError) as error:
            diagnostics.append({"code": "file_unreadable", "id": r["id"], "detail": str(error)})
        for ref in r.get("derived_from", []):
            matches = ids.get(ref["id"], [])
            if ref["id"] == r["id"] or len(matches) != 1 or matches[0]["sha256"] != ref["sha256"]:
                diagnostics.append({"code": "invalid_derivation_reference", "id": r["id"], "reference": ref})
            elif len(ids[r["id"]]) == 1:
                graph.add(r["id"], ref["id"])
        for check in r.get("checks", []):
            for identifier in check["evidence_ids"]:
                if len(ids.get(identifier, [])) != 1:
                    diagnostics.append({"code": "missing_or_ambiguous_check_evidence", "id": r["id"], "evidence_id": identifier})
                elif r["required_for_delivery"]:
                    evidence_path = (base / ids[identifier][0]["path"]).resolve()
                    if is_temporary(evidence_path):
                        diagnostics.append({"code": "required_check_evidence_at_temporary_path", "id": r["id"], "evidence_id": identifier})
    try:
        graph.prepare()
    except CycleError as error:
        diagnostics.append({"code": "derivation_cycle", "ids": error.args[1]})
    return {"schema": "source_files_check.v1", "files": files, "diagnostics": diagnostics,
            "mechanical_checks_passed": not diagnostics,
            "temporary_path_scope": {"system_temp": str(system_temp),
                "explicit_roots": [str(p) for p in explicit_roots], "project_root": str(root)},
            "business_review": "not_performed", "limits": ["does_not_verify_source_authority_period_or_content",
            "does_not_certify_performed_checks_or_task_completion", "only_explicit_records_checked"]}


def inspect_format(path, expected_format, *, expected_sha256=None):
    """Read one snapshot; format validity is independent of document completeness."""
    raw, identity = read_bytes_checked(path, expected_sha256)
    info = {}
    try:
        if expected_format == "pdf":
            from .pdf_backend import PDFDocument
            document = PDFDocument(raw)
            try:
                diagnostics = document.diagnostics
                info = {"pages": len(document), "parser_repaired": diagnostics['xref_reconstructed'],
                        "parser_diagnostics": diagnostics}
                if diagnostics['missing_eof']:
                    raise ValueError("PDF missing terminal %%EOF marker; source recheck required")
                if info['parser_repaired']:
                    raise ValueError("PDF required parser recovery; source recheck required")
                for number in range(1, len(document) + 1):
                    document.textmap(number, 'default')
            finally:
                document.close()
        elif expected_format in ("zip", "xlsx"):
            with zipfile.ZipFile(io.BytesIO(raw)) as package:
                bad = package.testzip()
                if bad is not None:
                    raise ValueError(f"ZIP CRC failed: {bad}")
                names = package.namelist()
                if expected_format == "xlsx" and not {"[Content_Types].xml", "xl/workbook.xml"} <= set(names):
                    raise ValueError("Not an OOXML spreadsheet package")
                info = {"members": len(names)}
        elif expected_format == "xml":
            from lxml import etree
            doc = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, no_network=True))
            info = {"root_tag": doc.tag, "xbrl_validation": "not_performed"}
        elif expected_format == "wav":
            with wave.open(io.BytesIO(raw), "rb") as wav:
                frames = wav.getnframes()
                size = len(wav.readframes(frames + 1))
                if not frames or size != frames * wav.getnchannels() * wav.getsampwidth():
                    raise ValueError("Empty or truncated WAV")
                info = {"duration_seconds": frames / wav.getframerate(), "channels": wav.getnchannels()}
        else:
            raise ValueError("Supported formats: pdf, zip, xlsx, xml, wav")
        status, error = "passed", None
    except Exception as exc:
        status, error = "failed", f"{type(exc).__name__}: {exc}"
    return {"schema": "source_format_check.v1", "file": identity, "expected_format": expected_format,
            "status": status, "details": info, "error": error, "content_review": "pending"}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    records = sub.add_parser("check")
    records.add_argument("--project-root", required=True)
    records.add_argument("--temporary-root", action="append", default=[], help="Additional task scratch root, relative to project-root or absolute; repeatable")
    inspect = sub.add_parser("inspect")
    inspect.add_argument("--format", required=True, choices=("pdf", "zip", "xlsx", "xml", "wav"))
    for s in (records, inspect):
        s.add_argument("--input", required=True); s.add_argument("--expected-sha256")
        s.add_argument("--output", required=True)
    a = p.parse_args(argv)
    try:
        check_output_path(a.output)
        if a.command == "check":
            v, identity = read_json_checked(a.input, a.expected_sha256)
            result = {**check_records(v, project_root=a.project_root, temporary_roots=a.temporary_root), "input": identity}
            failed = bool(result["diagnostics"])
        else:
            result = inspect_format(a.input, a.format, expected_sha256=a.expected_sha256)
            failed = result["status"] == "failed"
        write_json_new(a.output, result)
        print(json.dumps({"output": a.output, "mechanical_failure": failed}))
        return 1 if failed else 0
    except (OSError, ValueError, TypeError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
