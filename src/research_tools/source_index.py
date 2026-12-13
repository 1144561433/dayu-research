"""Hash-bound mechanical HTML/iXBRL and PDF search candidates, never financial Raw.

Build once, then query with an explicit current source path. HTML text is decoded
DOM descendant text with no stripping, joining separators or numeric conversion.
HTML markup is parser serialization, NOT a byte-exact source quote. DOM row/cell
ordinals do not expand spans or assert visual columns. PDF lines reuse PDFSnapshot.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from lxml import etree, html

from . import pdf_backend
from .artifacts import within_directory, check_html_encoding, read_bytes_checked, read_json_checked, sha256_bytes, write_json_new
from .pdf import PDFSnapshot, _output, _pages

SCHEMA = "research-source-index/1"
KINDS = ("table", "row", "cell", "fact", "context", "unit", "continuation", "paragraph", "pdf_page", "pdf_line")
IX_NAMESPACES = {"http://www.xbrl.org/2013/inlineXBRL", "http://www.xbrl.org/2008/inlineXBRL"}
XBRLI = "http://www.xbrl.org/2003/instance"
PROJECT = Path(__file__).resolve().parents[2]


def _new_output(path):
    result = _output(path)
    if any(within_directory(result.resolve(), PROJECT / name) for name in ("orch/companies", "records/companies", "records/scheduler", "records/disclosure", "records/patrol", "records/news", "records/website", "v1_bak")):
        raise ValueError("Outputs must be new task workpapers, not company registers or archives")
    return result


def _engine(text_mode=None):
    return {"schema": SCHEMA, "lxml": list(etree.LXML_VERSION), "libxml": list(etree.LIBXML_VERSION),
            "pdf_parser": pdf_backend.parser_identity(text_mode) if text_mode is not None else None,
            "code_sha256": {name: sha256_bytes(Path(__file__).with_name(name).read_bytes())
                            for name in ("source_index.py", "artifacts.py", "pdf.py", "pdf_backend.py")}}


def _seal(index):
    """Accidental-edit detection; a checksum does not establish artifact authority."""
    body = {k: v for k, v in index.items() if k != "content_sha256"}
    return sha256_bytes(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _local(node):
    return node.tag.rsplit("}", 1)[-1].split(":")[-1].lower() if isinstance(node.tag, str) else ""


def _namespace(node):
    if node.tag.startswith("{"):
        return node.tag[1:].split("}", 1)[0]
    prefix = node.tag.split(":", 1)[0] if ":" in node.tag else None
    key = "xmlns:" + prefix if prefix else "xmlns"
    for ancestor in (node, *node.iterancestors()):
        if key in ancestor.attrib:
            return ancestor.get(key)
    return None


def _namespace_bindings(node):
    bindings = {}
    for ancestor in reversed((node, *node.iterancestors())):
        for key, value in ancestor.attrib.items():
            if key == "xmlns" or key.startswith("xmlns:"):
                bindings[key] = value
    return bindings


def _nearest(node, local):
    return next((a for a in node.iterancestors() if _local(a) == local), None)


def _html_records(content, encoding):
    parser = html.HTMLParser(encoding=encoding, no_network=True, recover=True, huge_tree=False)
    root = html.document_fromstring(content, parser=parser)
    errors = [{"level": e.level_name, "line": e.line, "column": e.column,
               "type": e.type_name, "message": e.message} for e in parser.error_log]
    if any(e["level"] == "FATAL" or any(term in e["message"].lower() for term in
           ("excessive depth", "resource limit", "invalid bytes", "invalid encoding")) for e in errors):
        raise ValueError("HTML parser reported truncation/encoding/resource failure; use a separate workflow")
    tree = root.getroottree()
    check_html_encoding(content, encoding, tree)
    nodes = [n for n in root.iter() if isinstance(n.tag, str)]
    node_ids = {n: f"html:{i}" for i, n in enumerate(nodes)}
    tables = [n for n in nodes if _local(n) == "table"]
    table_numbers = {n: i for i, n in enumerate(tables)}
    row_numbers, cell_numbers = {}, {}
    for table in tables:
        rows = [n for n in table.iterdescendants() if _local(n) == "tr" and _nearest(n, "table") is table]
        for ri, row in enumerate(rows):
            row_numbers[row] = ri
            for ci, cell in enumerate(n for n in row if _local(n) in ("td", "th")):
                cell_numbers[cell] = ci
    records = []
    for node in nodes:
        local, namespace = _local(node), _namespace(node)
        kind = ({"table": "table", "tr": "row", "td": "cell", "th": "cell"}.get(local))
        if namespace in IX_NAMESPACES:
            if local in ("nonfraction", "nonnumeric", "fraction", "tuple"):
                kind = "fact"
            elif local == "continuation":
                kind = "continuation"
        elif namespace == XBRLI and local in ("context", "unit"):
            kind = local
        if kind is None and local in ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
            kind = "paragraph"
        if kind is None:
            continue
        table = node if kind == "table" else _nearest(node, "table")
        row = node if kind == "row" else _nearest(node, "tr")
        cell = node if kind == "cell" else next((a for a in node.iterancestors() if _local(a) in ("td", "th")), None)
        if row is not None and _nearest(row, "table") is not table:
            row = None
        if cell is not None and _nearest(cell, "table") is not table:
            cell = None
        location = {"dom_path": tree.getpath(node), "source_line": node.sourceline,
                    "table_index": table_numbers.get(table), "row_index": row_numbers.get(row),
                    "cell_index": cell_numbers.get(cell)}
        record = {"record_id": node_ids[node], "kind": kind, "tag": node.tag, "namespace": namespace,
                  "location": location, "attributes": dict(node.attrib),
                  "text": "".join(node.itertext()), "diagnostics": [],
                  "ancestor_record_ids": [node_ids[a] for a in node.iterancestors() if a in node_ids]}
        if kind in ("fact", "context", "unit", "continuation"):
            record["namespace_bindings"] = _namespace_bindings(node)
            record["parsed_outer_html"] = etree.tostring(node, method="html", encoding="unicode", with_tail=False)
            record["in_ix_hidden"] = any(_local(a) == "hidden" and _namespace(a) in IX_NAMESPACES
                                          for a in node.iterancestors())
            # Preserve the whole context/unit tree, including dimensions and divide units.
            # Do not select a financial period, apply scale/sign/format, or join continuations.
        if kind == "cell":
            record["spans"] = {name: node.get(name) for name in ("rowspan", "colspan")}
            for name, value in record["spans"].items():
                if value is not None and (not value.isascii() or not value.isdigit() or
                                           int(value) < (0 if name == "rowspan" else 1)):
                    record["diagnostics"].append(f"invalid_{name}_attribute")
        records.append(record)
    by_id = defaultdict(list)
    for record in records:
        if record["attributes"].get("id"):
            by_id[record["attributes"]["id"]].append(record)
    for record in records:
        if record["attributes"].get("id") and len(by_id[record["attributes"]["id"]]) > 1:
            record["diagnostics"].append("duplicate_indexed_dom_id")
        if record["kind"] not in ("fact", "continuation"):
            continue
        refs = {}
        for attribute, target_kind in (("contextref", "context"), ("unitref", "unit"), ("continuedat", "continuation")):
            if attribute not in record["attributes"]:
                continue
            literal = record["attributes"][attribute]
            candidates = [r["record_id"] for r in by_id[literal] if r["kind"] == target_kind]
            refs[attribute] = {"literal": literal, "record_ids": candidates}
            if len(candidates) != 1:
                record["diagnostics"].append("missing_" + attribute if not candidates else "ambiguous_" + attribute)
        record["references"] = refs
    return records, {"encoding_requested": encoding, "encoding_parser_reported": tree.docinfo.encoding,
                     "parser_errors": errors, "dom_element_count": len(nodes), "table_count": len(tables),
                     "text_method": "decoded DOM descendant text; no executor whitespace normalization; HTML parser decodes entities and normalizes line endings; includes nested tables and ix:exclude; own tail excluded",
                     "markup_method": "lxml HTML serialization, not byte-exact source markup; HTML tag/attribute names lowercased",
                     "positions": "zero-based DOM table/row/direct-cell ordinals; no rowspan/colspan expansion or CSS layout",
                     "omissions": "Only table/tr/td/th, p/li/h1-h6 and declared inline-XBRL/context/unit structures are indexed. Text only in div/span/body (outside those indexed descendants) is not indexed. No JavaScript/CSS execution, browser visibility, inline transforms, continuation joining, XBRL validation or financial interpretation"}


def build_index(input_path, *, source_format, expected_sha256=None, pages=None,
                text_mode="default", encoding=None):
    """Return a candidate from one source byte snapshot; no files are written."""
    mode = text_mode if source_format == "pdf" else None
    engine = _engine(mode)
    if source_format not in ("html", "pdf"):
        raise ValueError("source_format must be explicitly html or pdf")
    if source_format == "html":
        if pages is not None or text_mode != "default":
            raise ValueError("pages and text_mode apply only to PDF")
        content, identity = read_bytes_checked(input_path, expected_sha256)
        records, scope = _html_records(content, encoding)
    else:
        if encoding is not None:
            raise ValueError("encoding applies only to HTML")
        records = []
        with PDFSnapshot(input_path, expected_sha256, text_mode=text_mode) as snapshot:
            indexed = snapshot.index(pages)
            identity = indexed["source"]
            scope = {"page_count": indexed["page_count"], "selected_physical_pages": [p["physical_page"] for p in indexed["pages"]],
                     "parser": indexed["parser"], "coordinate_system": indexed["coordinate_system"],
                     "parser_diagnostics": indexed["parser_diagnostics"],
                     "pages_without_native_text": [], "ocr": "not_performed"}
            for page in indexed["pages"]:
                number = page["physical_page"]
                page_id = f"pdf:{number}"
                location = {"physical_page": number, "original_rotation": page["original_rotation"]}
                records.append({"record_id": page_id, "kind": "pdf_page", "text": page["text"],
                                "location": {**location, "bbox": page["bounds"]}, "attributes": {},
                                "ancestor_record_ids": [], "native_text_status": page["native_text_status"]})
                if page["native_text_status"] == "no_native_text":
                    scope["pages_without_native_text"].append(number)
                for block in page["blocks"]:
                    for line in block["lines"]:
                        records.append({"record_id": f"{page_id}:{line['line_id']}", "kind": "pdf_line",
                                        "text": page["text"][line["start"]:line["end"]],
                                        "location": {**location, "bbox": line["bbox"], "line_id": line["line_id"],
                                                     "start": line["start"], "end": line["end"]},
                                        "attributes": {}, "ancestor_record_ids": [page_id]})
    result = {"schema": SCHEMA, "tool_status": "trial_candidate", "source_format": source_format,
              "source": identity, "engine": engine, "scope": scope, "records": records,
              "counts": dict(Counter(r["kind"] for r in records)),
              "diagnostics_summary": {"parser_message_count": len(scope.get("parser_errors", [])),
                                      "records_with_diagnostics": sum(bool(r.get("diagnostics")) for r in records),
                                      "no_indexed_records": not records,
                                      "pdf_parser_diagnostics": scope.get("parser_diagnostics"),
                                      "no_native_text_page_count": len(scope.get("pages_without_native_text", []))},
              "business_status": "not_reviewed; not Raw/Normalize/reading-notes; no approval or publication"}
    result["content_sha256"] = _seal(result)
    if _engine(mode) != engine:
        raise ValueError('Parser identity changed during indexing; restart and rebuild')
    return result


def save_index(index, output_path):
    """Publish only to a fresh task artifact path."""
    _validate(index)
    return write_json_new(_new_output(output_path), index)


def _validate(index):
    if not isinstance(index, dict) or index.get("schema") != SCHEMA or index.get("tool_status") != "trial_candidate":
        raise ValueError("Not a supported source-index candidate")
    mode = None
    if index.get("source_format") == "pdf":
        scope = index.get("scope")
        parser = scope.get("parser") if isinstance(scope, dict) else None
        if not isinstance(parser, dict) or parser != pdf_backend.parser_identity(parser.get("text_mode")):
            raise ValueError("Index PDF parser identity is stale; rebuild from the current source")
        mode = parser["text_mode"]
    if index.get("engine") != _engine(mode):
        raise ValueError("Index parser/code identity is stale; rebuild from the current source")
    if index.get("content_sha256") != _seal(index):
        raise ValueError("Index content checksum mismatch")
    if not isinstance(index.get("source"), dict) or not isinstance(index.get("records"), list):
        raise ValueError("Invalid source-index structure")
    ids = set()
    for row in index["records"]:
        if (not isinstance(row, dict) or row.get("kind") not in KINDS or
                not isinstance(row.get("record_id"), str) or row["record_id"] in ids or
                not isinstance(row.get("text"), str) or not isinstance(row.get("attributes"), dict) or
                not isinstance(row.get("location"), dict) or not isinstance(row.get("ancestor_record_ids"), list)):
            raise ValueError("Invalid or duplicate index record")
        ids.add(row["record_id"])


def load_index(index_path, input_path, *, expected_index_sha256=None, expected_source_sha256=None):
    """Validate cache and hash current explicit source; never silently reparse or refresh."""
    index, identity = read_json_checked(index_path, expected_index_sha256)
    _validate(index)
    _, current = read_bytes_checked(input_path, expected_source_sha256)
    if current["sha256"] != index["source"].get("sha256") or current["bytes"] != index["source"].get("bytes"):
        raise ValueError("Current source differs from cached source; rebuild in a new output path")
    return index, {"index_input": identity, "current_source": current,
                   "source_binding": "current source byte hash matches; parser cache is not a review conclusion"}


def _positive(value, label, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{label} must be an integer from 1 to {maximum}")


def query_index(index, *, text=None, kind=None, attribute=None, record_id=None, record_ids=None, within=None,
                table_index=None, limit=20, offset=0, preview_chars=240, full_records=False):
    """Exact case-sensitive substring/attribute search; count matching records, not occurrences.

    Search stored DOM text without normalization. Full records require explicit opt-in.
    Cached dicts are validated but current-source validation belongs to load_index().
    """
    _validate(index)
    _positive(limit, "limit", 1000)
    _positive(preview_chars, "preview_chars", 2000)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a nonnegative integer")
    if kind is not None and kind not in KINDS:
        raise ValueError("Unknown record kind")
    if text is not None and (not isinstance(text, str) or not text):
        raise ValueError("text must be a nonempty literal string")
    if table_index is not None and (isinstance(table_index, bool) or not isinstance(table_index, int) or table_index < 0):
        raise ValueError("table_index must be a nonnegative integer")
    if not isinstance(full_records, bool):
        raise ValueError("full_records must be boolean")
    for name, value in (("record_id", record_id), ("within", within)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{name} must be a nonempty record ID")
    if record_ids is not None:
        if (record_id is not None or not isinstance(record_ids, (list, tuple)) or
                not record_ids or not all(isinstance(key, str) and key for key in record_ids)):
            raise ValueError("Supply a nonempty sequence of record_ids instead of record_id")
        record_ids = set(record_ids)
    attribute = {} if attribute is None else attribute
    if not isinstance(attribute, dict) or any(not isinstance(k, str) or not k or not isinstance(v, str) for k, v in attribute.items()):
        raise ValueError("attribute must map literal names to literal strings")
    if within is not None and not any(r["record_id"] == within for r in index["records"]):
        raise ValueError("within must identify a record in this index")
    total, selected = 0, []
    for row in index["records"]:
        if ((kind is not None and row["kind"] != kind) or
                (record_id is not None and row["record_id"] != record_id) or
                (record_ids is not None and row["record_id"] not in record_ids) or
                (within is not None and within != row["record_id"] and within not in row["ancestor_record_ids"]) or
                (table_index is not None and row["location"].get("table_index") != table_index) or
                any(row["attributes"].get(k) != v for k, v in attribute.items()) or
                (text is not None and text not in row["text"])):
            continue
        if offset <= total < offset + limit:
            if full_records:
                selected.append(row)
            else:
                start = max(0, row["text"].find(text) - preview_chars // 4) if text else 0
                snippet = row["text"][start:start + preview_chars]
                location = {k: v[:preview_chars] if isinstance(v, str) else v for k, v in row["location"].items()}
                selected.append({"record_id": row["record_id"], "kind": row["kind"], "location": location,
                                 "location_truncated": any(isinstance(v, str) and len(v) > preview_chars for v in row["location"].values()),
                                 "text_preview": snippet, "text_characters": len(row["text"]), "preview_start": start,
                                 "preview_truncated": start > 0 or len(snippet) < len(row["text"])})
        total += 1
    return {"tool_status": "trial_candidate", "source": index["source"], "index_content_sha256": index["content_sha256"],
            "match_mode": "literal, case-sensitive; no whitespace or number normalization; matching record count",
            "query": {"text": text, "kind": kind, "attribute": attribute, "record_id": record_id, "within": within,
                      **({"record_ids": sorted(record_ids)} if record_ids is not None else {}),
                      "table_index": table_index}, "total_matches": total, "returned_matches": len(selected),
            "offset": offset, "limit": limit, "truncated": len(selected) < total,
            "has_more": offset + len(selected) < total, "full_records": full_records,
            "matches": selected, "indexed_counts": index["counts"],
            **({"text_identity": {"source_sha256": index["source"]["sha256"], "parser": index["scope"]["parser"]}}
               if index["source_format"] == "pdf" else {}),
            "diagnostics_summary": index["diagnostics_summary"], "scope_omissions": index["scope"].get("omissions", "Only selected physical pages; no OCR"),
            "business_status": index["business_status"]}


def _attributes(values):
    result = {}
    for value in values or []:
        key, equals, literal = value.partition("=")
        if not equals or not key or key in result:
            raise ValueError("Each --attribute must be a distinct NAME=literal pair")
        result[key] = literal
    return result


def _main(argv=None, receipt=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     epilog="Optional --receipt PATH writes a fresh invocation receipt.")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", allow_abbrev=False)
    build.add_argument("--format", choices=("html", "pdf"), required=True)
    build.add_argument("--pages", type=_pages)
    build.add_argument("--text-mode", choices=("default", "ignore_actualtext"), default="default")
    build.add_argument("--encoding")
    query = commands.add_parser("query", allow_abbrev=False)
    query.add_argument("--index", type=Path, required=True)
    query.add_argument("--expected-index-sha256")
    query.add_argument("--text")
    query.add_argument("--kind", choices=KINDS)
    query.add_argument("--attribute", action="append")
    query.add_argument("--record-id")
    query.add_argument("--within")
    query.add_argument("--table-index", type=int)
    query.add_argument("--limit", type=int, default=20)
    query.add_argument("--offset", type=int, default=0)
    query.add_argument("--preview-chars", type=int, default=240)
    query.add_argument("--full-records", action="store_true")
    for sub in (build, query):
        sub.add_argument("--input", type=Path, required=True, help="Explicit current original source, also required for cached queries")
        sub.add_argument("--expected-sha256")
        sub.add_argument("--output", type=Path, required=True)
    arguments = list(sys.argv[1:] if argv is None else argv)
    if receipt:
        # Exact option names only (abbreviations are disabled), including parse failures.
        for i, token in enumerate(arguments):
            flag, equals, value = token.partition("=")
            if flag in ("--input", "--index", "--output"):
                value = value if equals else arguments[i+1] if i+1 < len(arguments) else ""
                if value and not value.startswith("--"):
                    receipt.protect_paths([value])
    args = parser.parse_args(arguments)
    if receipt:
        receipt.expect_outputs([args.output])
    try:
        _new_output(args.output)
        if args.command == "build":
            result = build_index(args.input, source_format=args.format, expected_sha256=args.expected_sha256,
                                 pages=args.pages, text_mode=args.text_mode, encoding=args.encoding)
        else:
            index, binding = load_index(args.index, args.input, expected_index_sha256=args.expected_index_sha256,
                                        expected_source_sha256=args.expected_sha256)
            result = query_index(index, text=args.text, kind=args.kind, attribute=_attributes(args.attribute),
                                 record_id=args.record_id, within=args.within, table_index=args.table_index,
                                 limit=args.limit, offset=args.offset, preview_chars=args.preview_chars,
                                 full_records=args.full_records)
            result.update(binding)
        output = write_json_new(args.output, result)
        if receipt:
            receipt.saved(output)
        print(json.dumps({"output": output, "tool_status": "trial_candidate",
                          "diagnostics_summary": result["diagnostics_summary"],
                          **({"counts": result["counts"]} if args.command == "build" else
                             {k: result[k] for k in ("total_matches", "returned_matches", "truncated")})}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TypeError, LookupError, etree.LxmlError) as exc:
        print(f"source-index: {exc}", file=sys.stderr)
        return 2


def main(argv=None):
    from .invocations import run_cli
    arguments = list(sys.argv[1:] if argv is None else argv)
    # The shared receipt wrapper protects data/ and original sources. Apply this
    # tool's additional register/archive boundary even before argument failures.
    for i, token in enumerate(arguments):
        flag, equals, value = token.partition("=")
        if flag == "--receipt":
            value = value if equals else arguments[i+1] if i+1 < len(arguments) else ""
            if value and not value.startswith("--"):
                try:
                    _new_output(value)
                except (OSError, ValueError) as exc:
                    print(f"source-index receipt: {exc}", file=sys.stderr)
                    return 2
    return run_cli(_main, arguments, code_paths=[Path(__file__).with_name(name) for name in
                                           ("source_index.py", "artifacts.py", "pdf.py", "pdf_backend.py", "invocations.py")])


if __name__ == "__main__":
    raise SystemExit(main())
