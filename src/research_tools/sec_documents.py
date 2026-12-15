"""Byte-preserving SEC submission catalog/extraction; no issuer or period inference."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import re
import sys

from .artifacts import read_bytes_checked, sha256_bytes, write_bytes_new, write_json_new


_BOUNDARY = re.compile(rb"<(/?)DOCUMENT>[ \t]*(?:\r?\n|$)")
_TEXT = re.compile(rb"<(/?)TEXT>[ \t]*(?:\r?\n|$)")
_TRANSPORT = re.compile(rb"<(/?)(XBRL|XML)>[ \t]*(?:\r?\n|$)")
_HEADER = re.compile(rb"(?m)^<(TYPE|SEQUENCE|FILENAME|DESCRIPTION)>([^\r\n]*)")


def _markers(pattern, raw, start=0, end=None):
    # Search by literal prefix, then check the line boundary only at matches.
    for match in pattern.finditer(raw, start, len(raw) if end is None else end):
        if match.start() == 0 or raw[match.start() - 1] == ord("\n"):
            yield match


def parse_submission(raw: bytes) -> dict:
    """Return exact half-open byte ranges, retaining malformed blocks as diagnostics.

    TEXT body includes the literal bytes between its delimiter lines. No newline
    trimming, decoding/re-encoding, XML unwrapping or HTML cleaning is performed.
    Header text uses Latin-1 solely as a reversible display of header bytes.
    """
    if not isinstance(raw, bytes):
        raise TypeError("raw must be bytes")
    documents, issues, opening = [], [], None
    starts = int(raw.startswith(b"<SEC-DOCUMENT>")) + raw.count(b"\n<SEC-DOCUMENT>")
    if starts != 1:
        issues.append({"code": "submission_start_not_unique"})
    if not re.search(rb"</SEC-DOCUMENT>[ \t\r\n]*\Z", raw):
        issues.append({"code": "submission_end_marker_missing"})
    for boundary in _markers(_BOUNDARY, raw):
        if not boundary[1]:
            if opening is not None:
                issues.append({"code": "unclosed_document", "offset": opening.start()})
            opening = boundary
            continue
        if opening is None:
            issues.append({"code": "orphan_document_close", "offset": boundary.start()})
            continue
        start, end = opening.start(), boundary.end()
        inner_start, inner_end = opening.end(), boundary.start()
        texts = list(_markers(_TEXT, raw, inner_start, inner_end))
        local_issues = []
        valid = len(texts) == 2 and not texts[0][1] and texts[1][1] == b"/"
        if not valid:
            local_issues.append("text_boundaries_not_unique_pair")
        header_end = texts[0].start() if texts else inner_end
        headers = {}
        for header in _HEADER.finditer(raw, inner_start, header_end):
            headers.setdefault(header[1].decode("ascii"), []).append(header[2].decode("latin-1"))
        for key in ("TYPE", "SEQUENCE", "FILENAME"):
            if len(headers.get(key, [])) != 1 or not headers[key][0].strip():
                local_issues.append(f"missing_or_duplicate_{key.lower()}")
        body = [texts[0].end(), texts[1].start()] if valid else None
        content = memoryview(raw)[slice(*body)] if body else b""
        item = {"index": len(documents), "document_range": [start, end],
                "document_sha256": sha256_bytes(memoryview(raw)[start:end]), "headers": headers,
                "text_range": body, "text_sha256": sha256_bytes(content) if body else None,
                "diagnostics": local_issues}
        typ = headers.get("TYPE", [])
        item["xbrl_attachment_candidate"] = len(typ) == 1 and typ[0].strip().upper().startswith("EX-101.")
        # The marker is discovery evidence only, not XBRL validity/coverage.
        item["inline_xbrl_marker"] = bool(re.search(rb"https?://www\.xbrl\.org/(?:2008|2013)/inlineXBRL", content))
        documents.append(item)
        opening = None
    if opening is not None:
        issues.append({"code": "unclosed_document", "offset": opening.start()})
    if not documents:
        issues.append({"code": "no_complete_documents"})
    names = {}
    for item in documents:
        for name in item["headers"].get("FILENAME", []):
            if name in names:
                issues.append({"code": "duplicate_filename", "filename": name,
                               "indices": [names[name], item["index"]]})
            else:
                names[name] = item["index"]
    return {"schema": "sec_document_catalog.v1", "source_sha256": sha256_bytes(raw),
            "source_bytes": len(raw), "documents": documents, "diagnostics": issues,
            "content_review": "pending", "limits": ["no_financial_classification_or_period_inference",
            "xbrl_markers_are_candidates_not_validation", "ranges_are_bytes_not_characters"]}


def _extract(raw, catalog, index, representation):
    if type(index) is not int or not 0 <= index < len(catalog["documents"]):
        raise ValueError("index does not identify a complete document")
    if representation not in ("document", "text"):
        raise ValueError("representation must be document or text")
    item = catalog["documents"][index]
    if item["diagnostics"]:
        raise ValueError(f"Selected document is ambiguous: {item['diagnostics']}")
    start, end = item[f"{representation}_range"]
    data = raw[start:end]
    return data, {"schema": "sec_document_extraction.v1", "source_sha256": catalog["source_sha256"],
                  "source_diagnostics": catalog["diagnostics"],
                  "source_bytes": len(raw), "document_index": index, "headers": item["headers"],
                  "representation": representation, "byte_range": [start, end],
                  "output_sha256": sha256_bytes(data), "output_bytes": len(data),
                  "method": "exact_byte_slice", "content_review": "pending"}


def extract_document(raw: bytes, index: int, *, representation: str) -> tuple[bytes, dict]:
    return _extract(raw, parse_submission(raw), index, representation)


def extract_documents(raw: bytes, selections) -> list[tuple[bytes, dict]]:
    """Take a selection list or a function producing it from a copy of this catalog."""
    catalog = parse_submission(raw)
    if callable(selections):
        selections = selections(deepcopy(catalog))
    if not isinstance(selections, list) or any(not isinstance(s, dict) or set(s) != {"index", "representation"} for s in selections):
        raise ValueError("Each selection must contain index and representation")
    return [_extract(raw, catalog, s["index"], s["representation"]) for s in selections]


def unwrap_xml_transport(text: bytes):
    """Derive a candidate only from a single matching pair of SEC wrapper lines.

    Input is the exact TEXT slice. Keep every byte between the delimiter lines,
    including the last newline. No XML parsing or claim of standalone identity.
    """
    if not isinstance(text, bytes):
        raise TypeError("text must be bytes")
    markers = list(_markers(_TRANSPORT, text))
    if not markers:
        return None
    if (len(markers) != 2 or markers[0].start() or markers[0][1] or not markers[1][1]
            or markers[0][2] != markers[1][2] or markers[1].end() != len(text)):
        raise ValueError("Ambiguous SEC XML transport boundaries")
    start, end = markers[0].end(), markers[1].start()
    payload = text[start:end]
    if not payload or payload.isspace():
        raise ValueError("Empty SEC XML transport payload")
    return payload, {"method": "remove_sec_transport_lines", "wrapper": markers[0][2].decode("ascii"),
                     "source_sha256": sha256_bytes(text), "source_bytes": len(text),
                     "byte_range": [start, end], "output_sha256": sha256_bytes(payload),
                     "output_bytes": len(payload), "content_review": "pending"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("catalog", "extract"))
    parser.add_argument("--input", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--index", type=int)
    parser.add_argument("--representation", choices=("document", "text"))
    parser.add_argument("--receipt")
    args = parser.parse_args(argv)
    try:
        from .media_common import check_output_path
        check_output_path(args.output)
        raw, identity = read_bytes_checked(args.input, args.expected_sha256)
        if args.command == "catalog":
            result = parse_submission(raw)
            result["source"] = identity
            write_json_new(args.output, result)
            return 1 if result["diagnostics"] or any(d["diagnostics"] for d in result["documents"]) else 0
        if args.index is None or not args.representation or not args.receipt:
            raise ValueError("extract requires --index, --representation and --receipt")
        check_output_path(args.receipt)
        if args.output == args.receipt:
            raise ValueError("Output and receipt must use different files")
        data, result = extract_document(raw, args.index, representation=args.representation)
        result.update(source=identity, output=write_bytes_new(args.output, data))
        write_json_new(args.receipt, result)
        return 0
    except (ValueError, OSError, TypeError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
