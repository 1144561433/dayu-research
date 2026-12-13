"""Source-bound XBRL/iXBRL syntax candidates, not financial records or approval.

No taxonomy download, financial mapping, period selection or duplicate merging.
Numeric conversions are limited to the documented transformations; unsupported
facts retain their literal expression and explicit diagnostics.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from decimal import Decimal, InvalidOperation, localcontext
import json
from pathlib import Path
import re
import sys

from lxml import etree, html

from .artifacts import check_html_encoding, read_bytes_checked, sha256_bytes, write_json_new

XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
IX = {"http://www.xbrl.org/2013/inlineXBRL", "http://www.xbrl.org/2008/inlineXBRL"}
TRANSFORMS = {"http://www.xbrl.org/inlineXBRL/transformation/" + version
              for version in ("2010-04-20", "2011-07-31", "2015-02-26", "2020-02-12", "2022-02-16")}


def _qname(literal, node):
    if not literal:
        return None
    if literal.startswith("{"):
        return literal
    prefix, separator, name = literal.partition(":")
    uri = node.nsmap.get(prefix if separator else None)
    return "{" + uri + "}" + (name if separator else prefix) if uri else None


def _tag(node):
    if not isinstance(node.tag, str):
        return None, ""
    qname = _qname(node.tag, node)
    if qname and qname.startswith("{"):
        uri, local = qname[1:].split("}", 1)
        return uri, local.lower()
    return None, node.tag.lower()


def _content(node):
    parts = [node.text or ""]
    for child in node:
        if isinstance(child.tag, str) and not (_tag(child)[0] in IX and _tag(child)[1] == "exclude"):
            parts.append(_content(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _number(text, node, inline):
    fmt = node.get("format")
    literal = text.strip()
    if fmt:
        expanded = _qname(fmt, node)
        if not expanded or not expanded.startswith("{"):
            raise ValueError("unresolved_transform_qname")
        uri, name = expanded[1:].split("}", 1)
        if uri not in TRANSFORMS:
            raise ValueError("unsupported_transform_namespace")
        if name in {"zerodash", "numdash", "fixed-zero"}:
            if name == "fixed-zero":
                literal = "0"
            elif not re.fullmatch(r"[-—–−]", literal):
                raise ValueError("invalid_zero_dash_literal")
            else:
                literal = "0"
        elif name in {"numdotdecimal", "num-dot-decimal", "numcommadecimal", "num-comma-decimal"}:
            comma = name in {"numcommadecimal", "num-comma-decimal"}
            point, group = (",", ".") if comma else (".", ",")
            # Strict subset: arbitrary grouping / other transforms remain unsupported.
            compact = re.sub(r"[ \t\r\n\u00a0]", "", literal)
            pattern = r"(?:[0-9]+|[0-9]{1,3}(?:" + re.escape(group) + r"[0-9]{3})+)(?:" + re.escape(point) + r"[0-9]+)?"
            if not re.fullmatch(pattern, compact):
                raise ValueError("unsupported_numeric_literal_for_transform")
            literal = compact.replace(group, "").replace(point, ".")
        else:
            raise ValueError("unsupported_transform")
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", literal):
        raise ValueError("unsupported_numeric_literal")
    number = Decimal(literal)
    scale, sign = node.get("scale"), node.get("sign")
    if inline:
        if scale is not None and not re.fullmatch(r"[+-]?[0-9]+", scale):
            raise ValueError("invalid_scale")
        exponent = int(scale or "0")
        if abs(exponent) > 10000 or abs(number.as_tuple().exponent) > 10000:
            raise ValueError("numeric_expansion_limit")
        if sign == "-" and literal.startswith(("-", "+")):
            raise ValueError("conflicting_sign")
        if sign not in (None, "-"):
            raise ValueError("invalid_sign")
        with localcontext() as ctx:
            ctx.prec = max(28, len(number.as_tuple().digits) + abs(exponent) + 1)
            number = number.scaleb(exponent)
            if sign == "-":
                number = -number
    elif abs(number.as_tuple().exponent) > 10000:
        raise ValueError("numeric_expansion_limit")
    return format(number, "f")


def read_facts(input_path, *, source_format, expected_sha256=None, encoding=None):
    """Parse one explicit local byte snapshot. Return every fact, never pick winners."""
    if source_format not in {"xbrl", "ixbrl"}:
        raise ValueError("source_format must be xbrl or ixbrl")
    content, identity = read_bytes_checked(input_path, expected_sha256)
    inline = source_format == "ixbrl"
    if re.match(br"\s*<XBRL>\s*", content, re.I):
        raise ValueError("SEC XBRL wrapper requires an explicit byte-derived document and parent hash; not parsed as HTML")
    # iXBRL is XHTML. HTML tokenization folds the case of namespace prefixes.
    # Consult HTML metadata only for an undeclared XML encoding, never for QNames.
    charset = encoding
    if (inline and charset is None and not content.isascii()
            and not content.startswith((b'<?xml', b'\xef\xbb\xbf', b'\xff\xfe', b'\xfe\xff'))):
        metadata = html.document_fromstring(content, parser=html.HTMLParser(no_network=True)).getroottree()
        check_html_encoding(content, encoding, metadata)
        charset = metadata.docinfo.encoding
    parser = etree.XMLParser(encoding=charset, no_network=True, resolve_entities=False, load_dtd=False)
    root = etree.fromstring(content, parser=parser)
    tree = root.getroottree()
    if tree.docinfo.internalDTD and (not inline or tree.docinfo.internalDTD.entities()):
        raise ValueError("DTD-bearing XBRL is unsupported; no entity resolution performed")
    errors = [{"level": e.level_name, "line": e.line, "message": e.message} for e in parser.error_log]
    if any(e["level"] == "FATAL" or any(w in e["message"].lower() for w in
           ("excessive depth", "resource limit", "invalid bytes", "invalid encoding")) for e in errors):
        raise ValueError("Parser reported truncation or encoding failure")
    if not inline and _tag(root) != (XBRLI, "xbrl"):
        raise ValueError("Not an XBRL instance root")
    nodes = [n for n in root.iter() if isinstance(n.tag, str)]
    ids = defaultdict(list)
    for node in nodes:
        if node.get("id"):
            ids[node.get("id")].append(node)

    def location(node):
        return {"source_sha256": identity["sha256"], "dom_path": tree.getpath(node),
                "source_line": node.sourceline, "local_id": node.get("id")}

    def raw_node(node):
        return {"key": location(node), "attributes": dict(node.attrib),
                "namespace_bindings": {"" if k is None else k: v for k, v in node.nsmap.items()},
                "parsed_markup": etree.tostring(node, encoding="unicode", with_tail=False)}

    contexts, units = [], []
    for node in nodes:
        uri, tag = _tag(node)
        if uri != XBRLI or tag not in {"context", "unit"}:
            continue
        record = raw_node(node)
        if tag == "context":
            record["period"] = [{"element": _tag(n)[1], "text": _content(n)} for n in node.iterdescendants()
                                if _tag(n)[0] == XBRLI and _tag(n)[1] in {"instant", "startdate", "enddate", "forever"}]
            record["entity_identifiers"] = [{"text": _content(n), "scheme": n.get("scheme")}
                                            for n in node.iterdescendants() if _tag(n) == (XBRLI, "identifier")]
            record["dimensions"] = [{"kind": _tag(n)[1], "dimension": n.get("dimension"),
                                     "dimension_expanded": _qname(n.get("dimension"), n),
                                     "text": _content(n), "parsed_markup": etree.tostring(n, encoding="unicode", with_tail=False)}
                                    for n in node.iterdescendants() if _tag(n)[0] == XBRLDI]
            contexts.append(record)
        else:
            record["measures"] = [{"text": _content(n), "expanded": _qname(_content(n).strip(), n),
                                   "path": tree.getpath(n)} for n in node.iterdescendants() if _tag(n) == (XBRLI, "measure")]
            units.append(record)

    facts = []
    for node in nodes:
        uri, tag = _tag(node)
        if not ((inline and uri in IX and tag in {"nonfraction", "nonnumeric", "fraction"}) or
                (not inline and node.get("contextRef") is not None)):
            continue
        item = raw_node(node)
        item.update(name=node.get("name") if inline else node.tag,
                    name_expanded=_qname(node.get("name") if inline else node.tag, node),
                    literal_text="".join(node.itertext()), diagnostics=[], references={}, value=None)
        issues = item["diagnostics"]
        if node.get("id") and len(ids[node.get("id")]) != 1:
            issues.append("duplicate_local_id")
        if item["name_expanded"] is None:
            issues.append("unresolved_fact_qname")
        for attr, expected in (("contextRef", "context"), ("unitRef", "unit")):
            ref = node.get(attr)
            if ref is None:
                if attr == "contextRef":
                    issues.append("missing_contextRef")
                continue
            matches = ids.get(ref, [])
            item["references"][attr] = {"literal": ref, "matches": [location(n) for n in matches]}
            if len(matches) != 1 or _tag(matches[0]) != (XBRLI, expected):
                issues.append("missing_or_ambiguous_" + attr)
        chunks, current, visited = [], node, []
        while current is not None:
            if current in visited:
                issues.append("continuation_cycle")
                break
            visited.append(current)
            chunks.append(_content(current))
            ref = current.get("continuedAt")
            if ref is None:
                break
            matches = ids.get(ref, [])
            if len(matches) != 1 or not (_tag(matches[0])[0] in IX and _tag(matches[0])[1] == "continuation"):
                issues.append("missing_or_ambiguous_continuation")
                break
            current = matches[0]
        item["content_text"] = "".join(chunks)
        item["continuation_nodes"] = [location(n) for n in visited if n is not node]
        item["nil"] = node.get("{" + XSI + "}nil")
        numeric = (inline and tag != "nonnumeric") or (not inline and node.get("unitRef") is not None)
        if numeric and node.get("unitRef") is None:
            issues.append("missing_unitRef")
        try:
            if item["nil"] not in {None, "true", "false", "0", "1"}:
                raise ValueError("invalid_nil")
            if item["nil"] in {"true", "1"}:
                item["value_kind"] = "nil"
            elif (tag == "fraction" and inline) or (not inline and any(
                    _tag(child) in {(XBRLI, "numerator"), (XBRLI, "denominator")} for child in node)):
                raise ValueError("fraction_unsupported")
            elif any("continuation" in problem for problem in issues):
                raise ValueError("content_incomplete")
            elif numeric:
                item["value"] = _number(item["content_text"], node, inline)
                item["value_kind"] = "decimal"
            elif node.get("format") is not None:
                raise ValueError("nonnumeric_transform_unsupported")
            elif inline and node.get("escape") not in {None, "false", "0"}:
                raise ValueError("escaped_nonnumeric_unsupported")
            else:
                item["value_kind"], item["value"] = "text", item["content_text"]
        except (ValueError, InvalidOperation) as error:
            issues.append(str(error))
            item["value_kind"] = "unsupported"
        item["status"] = "diagnostics_present" if issues else "syntax_candidate"
        facts.append(item)
    return {"schema": "xbrl_facts.v1", "source": identity, "source_format": source_format,
            "encoding_requested": encoding, "encoding_parser_reported": tree.docinfo.encoding,
            "parser_errors": errors, "contexts": contexts, "units": units, "facts": facts,
            "counts": {"facts": len(facts), "contexts": len(contexts), "units": len(units),
                       "facts_with_diagnostics": sum(bool(f["diagnostics"]) for f in facts)},
            "implementation_sha256": sha256_bytes(Path(__file__).read_bytes()),
            "limitations": ["No taxonomy/type validation, financial meaning or source authority checked.",
                            "Parsed markup is not a byte-exact quote; local IDs are scoped to source bytes.",
                            "No fact deduplication or fiscal-period inference; unsupported transforms are explicit."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--format", choices=("xbrl", "ixbrl"), required=True)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--encoding")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        workpapers = (Path(__file__).resolve().parents[2] / "orch/workpapers").resolve()
        if not args.output.resolve().is_relative_to(workpapers) or args.output.resolve() == workpapers:
            raise ValueError("Output must be a new workpaper file under this checkout's orch/workpapers/")
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("Output already exists; choose a new path")
        result = read_facts(args.input, source_format=args.format, expected_sha256=args.expected_sha256, encoding=args.encoding)
        write_json_new(args.output, result)
        print(json.dumps({"output": str(args.output), **result["counts"]}))
        return 1 if result["counts"]["facts_with_diagnostics"] or not result["facts"] else 0
    except (ValueError, OSError, LookupError, etree.LxmlError) as error:
        print(f"xbrl: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
