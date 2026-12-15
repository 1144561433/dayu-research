"""Trial document diagnostics. No result establishes source or research approval.

Markdown uses CommonMark + tables, inert HTML parsing and the explicit heading
slug rule below. Counts model text and details/open only, not CSS or a browser.
Paragraph checks never infer language, remove page furniture or alter numbers.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, Comment
from markdown_it import MarkdownIt

from .artifacts import read_bytes_checked, read_json_checked, write_json_new


def _envelope(kind):
    return {"tool": "research_tools.documents", "maturity": "trial_candidate",
            "scope": "mechanical_diagnostics_only", "kind": kind, "issues": []}


def _issue(code, **details):
    return {"code": code, "severity": "error", **details}


def _markdown(text):
    md = MarkdownIt("commonmark", {"html": True}).enable("table")
    tokens = md.parse(text)
    return tokens, BeautifulSoup(md.renderer.render(tokens, md.options, {}), "html.parser")


def render_markdown_html(text):
    """CommonMark + tables used by document diagnostics; HTML remains untrusted."""
    return str(_markdown(text)[1])


def _text_soup(soup):
    # These are inertly parsed, never executed; they are not visible body text.
    for element in list(soup.select("script,style,template")):
        element.decompose()
    for comment in list(soup.find_all(string=lambda item: isinstance(item, Comment))):
        comment.extract()
    return soup


def _count(text):
    return sum(not char.isspace() for char in text)


def markdown_counts(text):
    """Count all rendered text and the default details view; preserve code/signs.

    Citation labels are ordinary visible text. No label, Chinese character,
    numeric sign or compatibility character is silently normalized away.
    """
    _, soup = _markdown(text)
    soup = _text_soup(soup)
    full_text = soup.get_text()
    closed = len(soup.select("details:not([open])"))
    # Inner first prevents an outer replacement from invalidating child nodes.
    for detail in reversed(soup.find_all("details")):
        if not detail.has_attr("open"):
            summary = detail.find("summary", recursive=False)
            detail.replace_with(summary.get_text() if summary else "Details")
    default_text = soup.get_text()
    return {"maturity": "trial_candidate", "scope": "mechanical_diagnostics_only",
            "full_visible_nonwhitespace": _count(full_text),
            "default_visible_nonwhitespace": _count(default_text),
            "closed_details": closed,
            "method": "CommonMark+tables; decoded text; Unicode whitespace excluded; "
                      "closed details keep summary (fallback Details), open details keep content; "
                      "code and visible citation labels retained; no CSS/layout simulation"}


def _html_chunks(tokens):
    for token in tokens:
        if token.type in {"html_block", "html_inline"}:
            yield token.content
        if token.children:
            yield from _html_chunks(token.children)


def _comments(tokens, policy):
    if policy not in {"allow", "forbid"}:
        raise ValueError("comment_policy must be allow or forbid")
    issues = []
    class Comments(HTMLParser):
        count = 0

        def handle_comment(self, data):
            self.count += 1
            if "<!--" in data:
                issues.append(_issue("nested_html_comment"))

    comments = Comments(convert_charrefs=False)
    # Code tokens are not included. The HTML parser also distinguishes quoted
    # attribute text from actual comments; it never executes the HTML.
    for chunk in _html_chunks(tokens):
        comments.feed(chunk)
    if comments.rawdata.startswith("<!--"):
        comments.count += 1
        issues.append(_issue("unclosed_html_comment"))
    comments.close()
    count = comments.count
    if count and policy == "forbid":
        issues.append(_issue("html_comments_forbidden", count=count))
    return count, issues


def _anchors(soup, *, headings):
    anchors = [str(tag["id"]) for tag in soup.find_all(id=True)]
    anchors.extend(str(tag["name"]) for tag in soup.find_all("a", attrs={"name": True})
                   if tag.get("name") != tag.get("id"))
    # The rule is diagnostic, not a promise about every Markdown viewer.
    # It mirrors this project's website heading ID rule (raw inline content).
    if headings:
        used = Counter()
        for raw in headings:
            stem = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", raw.lower()).strip("-") or "section"
            number = used[stem]
            used[stem] += 1
            anchors.append(stem + (f"-{number}" if number else ""))
    return anchors


def _heading_contents(tokens):
    return [tokens[index + 1].content for index, token in enumerate(tokens)
            if token.type == "heading_open" and index + 1 < len(tokens)]


def _local_fragment(path, fragment, cache):
    """Return an explicit check result; external targets are only read locally."""
    if fragment.startswith("page="):
        if path.suffix.lower() != ".pdf":
            return {"status": "invalid_pdf_page_target"}
        if not re.fullmatch(r"page=[1-9][0-9]*", fragment):
            return {"status": "invalid_pdf_page_fragment"}
        key = ("pdf", path)
        if key not in cache:
            from .pdf_backend import PDFDocument
            raw, identity = read_bytes_checked(path)
            pdf = PDFDocument(raw)
            try:
                cache[key] = (len(pdf), identity, pdf.diagnostics)
            finally:
                pdf.close()
        total, identity, diagnostics = cache[key]
        number = int(fragment[5:])
        return {"status": "checked" if number <= total else "pdf_page_out_of_range",
                "physical_page": number, "page_count": total, "target_identity": identity,
                "parser_diagnostics": diagnostics}
    key = ("anchors", path)
    if key not in cache:
        if path.suffix.lower() not in {".md", ".markdown", ".html", ".htm"}:
            return {"status": "not_checked_fragment_type"}
        raw, identity = read_bytes_checked(path)
        target_text = raw.decode("utf-8")
        if path.suffix.lower() in {".md", ".markdown"}:
            target_tokens, target_soup = _markdown(target_text)
        else:
            target_tokens, target_soup = [], BeautifulSoup(target_text, "html.parser")
        cache[key] = (set(_anchors(target_soup, headings=_heading_contents(target_tokens))), identity)
    anchors, identity = cache[key]
    return {"status": "checked" if fragment in anchors else "missing_anchor",
            "fragment": fragment, "target_identity": identity,
            "anchor_method": "explicit HTML id/name plus project website heading slug rule"}


def _local_reference(href, final, fragment_cache):
    row = {"target": href}
    try:
        url = urlsplit(href)
        if url.scheme.lower() in {"http", "https"} or url.netloc:
            row["status"] = "not_checked_remote"
            return row
        if url.scheme and url.scheme.lower() != "file":
            row["status"] = "not_checked_scheme"
            return row
        if url.query:
            row["query_status"] = "not_interpreted_local_query"
        raw_path = unquote(url.path)
        if "\x00" in raw_path:
            raise ValueError("NUL in local target")
        target = Path(raw_path) if raw_path else final
        if not target.is_absolute():
            target = final.parent / target
        target = target.resolve()
        row["resolved_path"] = str(target)
        # The supplied draft may be checked at its not-yet-created final path.
        if not (target == final and ("anchors", final) in fragment_cache) and not target.exists():
            row["status"] = "missing_local_target"
        elif url.fragment:
            row.update(_local_fragment(target, unquote(url.fragment), fragment_cache))
        else:
            row["status"] = "checked"
    except (ValueError, OSError, UnicodeError) as error:
        row.update(status="local_target_unreadable", error=str(error))
    except Exception as error:
        # PDF readers can raise format-specific exceptions for damaged files.
        row.update(status="local_target_unreadable", error=f"{type(error).__name__}: {error}")
    return row


def check_markdown(text, *, document_path, comment_policy="allow", image_reviews=None):
    """Diagnose text at its final path. Never fetch URLs or modify the document."""
    final = Path(document_path).resolve()
    tokens, soup = _markdown(text)
    result = _envelope("markdown")
    result.update(document_path=str(final), counts=markdown_counts(text), links=[])
    count, comment_issues = _comments(tokens, comment_policy)
    result.update(comment_count=count, comment_policy=comment_policy)
    result["issues"].extend(comment_issues)
    anchors = _anchors(soup, headings=_heading_contents(tokens))
    # Bound to this invocation and these bytes, never a process-wide/path cache.
    # Keep the list for duplicate diagnostics; membership needs only a set.
    fragment_cache = {("anchors", final): (set(anchors), None)}
    for anchor, number in Counter(anchors).items():
        if number > 1:
            result["issues"].append(_issue("duplicate_anchor", anchor=anchor, count=number))
    # Parsed attributes handle reference-style links, escapes and encoded paths.
    for tag in soup.select("picture source, img[srcset], img:not([src])"):
        result["issues"].append(_issue("unsupported_image_source", tag=tag.name))
    for tag in soup.select("a[href], img[src]"):
        attr = "href" if tag.name == "a" else "src"
        href = str(tag[attr])
        row = {"target": href, "label": tag.get_text(), "kind": "link" if attr == "href" else "image"}
        result["links"].append(row)
        row.update(_local_reference(href, final, fragment_cache))
        if row["status"] not in {"checked", "not_checked_fragment_type", "not_checked_remote", "not_checked_scheme"}:
            result["issues"].append(_issue(row["status"], target=href))
    if image_reviews is not None:
        binding = check_image_reviews(result["links"], image_reviews, document_path=final)
        result["image_review_bindings"] = binding
        result["issues"].extend(binding["issues"])
    result["limitations"] = ["Remote links were not contacted.",
                             "Counts do not model CSS, browser layout or font glyphs.",
                             "Heading fragments use the stated project slug rule; other viewers may differ.",
                             "No source identity, financial accuracy, semantic or visual approval is asserted."]
    return result


def check_json_references(value, pointers, *, document_path):
    """Check only explicit RFC 6901 pointers to URI/path strings, without IO writes.

    Relative paths use document_path.parent. No inference from other strings,
    no remote requests, no claim that referenced content supports a decision.
    """
    if (not isinstance(pointers, list) or any(not isinstance(p, str) or
            not p.startswith("/") or re.search(r"~(?![01])", p) for p in pointers)
            or len(set(pointers)) != len(pointers)):
        raise ValueError("pointers must be unique nonempty RFC 6901 JSON pointers")
    result = _envelope("json_references")
    result["references"] = []
    final, cache = Path(document_path).resolve(), {}
    for pointer in pointers:
        row = {"pointer": pointer}
        result["references"].append(row)
        try:
            target = value
            for token in pointer[1:].split("/"):
                key = token.replace("~1", "/").replace("~0", "~")
                if isinstance(target, list):
                    if not re.fullmatch(r"0|[1-9][0-9]*", key):
                        raise ValueError("Invalid array index")
                    target = target[int(key)]
                elif isinstance(target, dict):
                    target = target[key]
                else:
                    raise ValueError("Pointer traverses a scalar")
            if not isinstance(target, str) or not target.strip():
                raise ValueError("Selected reference must be a nonempty URI/path string")
            row.update(_local_reference(target, final, cache))
        except (KeyError, IndexError, ValueError) as error:
            row.update(status="invalid_reference_pointer_or_value", error=str(error))
        if row["status"] not in {"checked", "not_checked_remote", "not_checked_scheme", "not_checked_fragment_type"}:
            result["issues"].append(_issue(row["status"], pointer=pointer, target=row.get("target")))
    result["document_path"] = str(final)
    result["limitations"] = ["Only declared pointers checked; remote links not contacted; no content or business approval."]
    return result


def check_image_reviews(links, reviews, *, document_path):
    """Bind current image bytes to caller-supplied human review declarations.

    This checks identity and recorded status, not whether a human actually saw
    or correctly interpreted the image. It never changes renderer 'pending'.
    """
    if not isinstance(reviews, list):
        raise ValueError("image_reviews must be a list of path/sha256/status/reviewer/reviewed_at records")
    directory = Path(document_path).resolve().parent
    by_path = {}
    for row in reviews:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"].strip():
            raise ValueError("Each image review requires a nonempty local path")
        path = Path(row["path"])
        path = (directory / path).resolve() if not path.is_absolute() else path.resolve()
        if str(path) in by_path:
            raise ValueError("Duplicate image review path")
        if not isinstance(row.get("sha256"), str) or not re.fullmatch(r"[0-9a-fA-F]{64}", row["sha256"]):
            raise ValueError("Image review requires a SHA-256")
        if row.get("status") not in ("reviewed", "pending"):
            raise ValueError("Image review status must be reviewed or pending")
        if row["status"] == "reviewed" and any(not isinstance(row.get(k), str) or not row[k].strip()
                                                for k in ("reviewer", "reviewed_at")):
            raise ValueError("Reviewed image requires reviewer and reviewed_at")
        by_path[str(path)] = row
    result = {"issues": [], "images": [], "meaning": "Current-byte binding to declared review records only"}
    seen = set()
    for link in links:
        if link["kind"] != "image":
            continue
        path = link.get("resolved_path")
        key = path or link["target"]
        if key in seen:
            continue
        seen.add(key)
        item = {"target": link["target"], "path": path}
        result["images"].append(item)
        if path is None:
            item["status"] = "image_identity_not_checked"
        else:
            try:
                _, identity = read_bytes_checked(path)
                item["identity"] = identity
                row = by_path.get(path)
                item["status"] = ("image_review_missing" if row is None else
                                  "image_review_hash_mismatch" if identity["sha256"] != row["sha256"].lower() else
                                  "image_review_pending" if row["status"] != "reviewed" else "bound")
                if row:
                    item["review_record"] = row
            except (ValueError, OSError) as error:
                item.update(status="image_identity_unreadable", error=str(error))
        if item["status"] != "bound":
            result["issues"].append(_issue(item["status"], target=link["target"]))
    return result


def _ids(values, field):
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{field} must be a sequence")
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(f"{field} contains an empty or non-string ID")
    return list(values)


def _duplicates(ids):
    return [value for value, count in Counter(ids).items() if count > 1]


def check_translation_ids(expected_ids, translations):
    """Check IDs/order/nonempty text only. Caller explicitly selects expected IDs."""
    expected = _ids(expected_ids, "expected_ids")
    if isinstance(translations, dict):
        pairs = list(translations.items())
    elif isinstance(translations, (list, tuple)):
        if any(not isinstance(item, dict) or "id" not in item or "text" not in item for item in translations):
            raise ValueError("translation records require id and text")
        pairs = [(item["id"], item["text"]) for item in translations]
    else:
        raise ValueError("translations must be an ID map or a list of id/text records")
    actual = _ids([pair[0] for pair in pairs], "translation_ids")
    result = _envelope("translation_ids")
    result.update(expected_ids=expected, actual_ids=actual,
                  duplicate_expected_ids=_duplicates(expected), duplicate_translation_ids=_duplicates(actual),
                  missing_ids=list(dict.fromkeys(value for value in expected if value not in actual)),
                  extra_ids=list(dict.fromkeys(value for value in actual if value not in expected)),
                  order_matches=expected == actual)
    for key in ("duplicate_expected_ids", "duplicate_translation_ids", "missing_ids", "extra_ids"):
        if result[key]:
            result["issues"].append(_issue(key, ids=result[key]))
    if expected != actual:
        result["issues"].append(_issue("translation_id_sequence_differs"))
    for identity, value in pairs:
        if not isinstance(value, str) or not value.strip():
            result["issues"].append(_issue("empty_or_invalid_translation_text", id=identity))
    result["limitations"] = ["Expected IDs are caller-selected; language and translation meaning are not inferred.",
                             "Use strict JSON loading before passing a map to detect duplicate object keys."]
    return result


def check_paragraph_coverage(source_text, paragraphs, *, exclusions=(), whitespace="exact", separator=""):
    """Compare explicit source-minus-ranges with ordered paragraph text.

    Exclusion offsets are half-open Python Unicode character positions, not byte
    offsets; each requires the exact excluded text and a nonempty reason.
    """
    if not isinstance(source_text, str) or not isinstance(separator, str):
        raise ValueError("source_text and separator must be strings")
    if whitespace not in {"exact", "ignore"}:
        raise ValueError("whitespace must be exact or ignore")
    if not isinstance(paragraphs, (list, tuple)) or any(
            not isinstance(item, dict) or "id" not in item or not isinstance(item.get("text"), str)
            for item in paragraphs):
        raise ValueError("paragraphs must be a sequence of id/text records")
    ids = _ids([item["id"] for item in paragraphs], "paragraph_ids")
    if not isinstance(exclusions, (list, tuple)):
        raise ValueError("exclusions must be a sequence")
    ranges = []
    for record in exclusions:
        if not isinstance(record, dict):
            raise ValueError("exclusions require start, end, text and reason")
        start, end = record.get("start"), record.get("end")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(source_text):
            raise ValueError("exclusion character range is invalid")
        if not isinstance(record.get("reason"), str) or not record["reason"].strip():
            raise ValueError("exclusion reason is required")
        if source_text[start:end] != record.get("text"):
            raise ValueError("exclusion text does not match the source range")
        ranges.append({key: record[key] for key in ("start", "end", "text", "reason")})
    ranges.sort(key=lambda item: item["start"])
    cursor, retained = 0, []
    for record in ranges:
        if record["start"] < cursor:
            raise ValueError("exclusion ranges overlap")
        retained.append(source_text[cursor:record["start"]])
        cursor = record["end"]
    retained.append(source_text[cursor:])
    expected, rebuilt = "".join(retained), separator.join(item["text"] for item in paragraphs)
    normalize = (lambda value: value) if whitespace == "exact" else (lambda value: "".join(char for char in value if not char.isspace()))
    left, right = normalize(expected), normalize(rebuilt)
    result = _envelope("paragraph_coverage")
    result.update(coverage_equal=left == right, paragraph_ids=ids, duplicate_ids=_duplicates(ids),
                  source_sha256=hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
                  source_characters=len(source_text), compared_source_characters=len(left),
                  compared_paragraph_characters=len(right), exclusions=ranges,
                  whitespace=whitespace, separator=separator)
    # Equality of two empty strings is not evidence that text was available.
    if not source_text.strip():
        result["issues"].append(_issue("empty_source_text"))
    if not paragraphs:
        result["issues"].append(_issue("no_paragraph_records"))
    for paragraph in paragraphs:
        if not paragraph["text"].strip():
            result["issues"].append(_issue("empty_paragraph_text", id=paragraph["id"]))
    if not left.strip():
        result["issues"].append(_issue("no_comparable_source_text"))
    result["comparison_status"] = ("no_comparable_text" if not left.strip()
                                   else "equal" if left == right else "different")
    if result["duplicate_ids"]:
        result["issues"].append(_issue("duplicate_paragraph_ids", ids=result["duplicate_ids"]))
    if left != right:
        position = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), min(len(left), len(right)))
        result["issues"].append(_issue("paragraph_text_differs", compared_character_index=position,
                                         source_context=left[max(0, position-24):position+48],
                                         paragraph_context=right[max(0, position-24):position+48]))
    result["limitations"] = ["Only explicitly requested whitespace and excluded ranges are ignored.",
                             "No page-footer, language, speaker, financial or semantic inference is made."]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    markdown = commands.add_parser("markdown", help="Count and diagnose a Markdown snapshot at its final path")
    markdown.add_argument("input", type=Path)
    markdown.add_argument("--document-path", type=Path)
    markdown.add_argument("--comments", choices=("allow", "forbid"), default="allow")
    markdown.add_argument("--image-reviews", type=Path, help="Explicit human review records; hash/status binding only")
    paragraphs = commands.add_parser("paragraphs", help="Compare a text snapshot with explicit paragraph/translation maps")
    paragraphs.add_argument("input", type=Path, help="Original extracted UTF-8 text; never changed")
    paragraphs.add_argument("--paragraphs", type=Path, required=True, help="JSON list of id/text records")
    paragraphs.add_argument("--exclusions", type=Path, help="JSON list of start/end/text/reason records")
    paragraphs.add_argument("--translations", type=Path, help="JSON ID map or list of id/text records")
    paragraphs.add_argument("--translation-ids", type=Path, help="Explicit JSON array of IDs requiring translation")
    paragraphs.add_argument("--whitespace", choices=("exact", "ignore"), default="exact")
    paragraphs.add_argument("--separator", default="", help="Explicit text inserted between paragraph records")
    for command in (markdown, paragraphs):
        command.add_argument("--expected-sha256")
        command.add_argument("--report", type=Path, help="New JSON file only; no overwrite")
    args = parser.parse_args(argv)
    try:
        raw, identity = read_bytes_checked(args.input, args.expected_sha256)
        text = raw.decode("utf-8")
        inputs = [identity]
        if args.command == "markdown":
            reviews = None
            if args.image_reviews:
                reviews, review_identity = read_json_checked(args.image_reviews)
                if not isinstance(reviews, list):
                    raise ValueError("--image-reviews must contain a JSON list")
                inputs.append(review_identity)
            result = check_markdown(text, document_path=args.document_path or args.input,
                                    comment_policy=args.comments, image_reviews=reviews)
        else:
            def read(path):
                value, metadata = read_json_checked(path)
                inputs.append(metadata)
                return value
            records = read(args.paragraphs)
            result = check_paragraph_coverage(text, records,
                                             exclusions=read(args.exclusions) if args.exclusions else [],
                                             whitespace=args.whitespace, separator=args.separator)
            if args.translation_ids and not args.translations:
                raise ValueError("--translation-ids requires --translations")
            if args.translations:
                expected = read(args.translation_ids) if args.translation_ids else [item["id"] for item in records]
                translation_result = check_translation_ids(expected, read(args.translations))
                paragraph_ids = result["paragraph_ids"]
                selected, known = set(expected), set(paragraph_ids)
                unknown = list(dict.fromkeys(value for value in expected if value not in known))
                if unknown:
                    translation_result["issues"].append(_issue("expected_translation_ids_not_in_paragraphs", ids=unknown))
                elif expected != [key for key in paragraph_ids if key in selected]:
                    translation_result["order_matches"] = False
                    translation_result["issues"].append(_issue("expected_translation_ids_out_of_order"))
                result["translations"] = translation_result
                result["issues"].extend(translation_result["issues"])
            else:
                result["translations"] = {"status": "not_checked_not_requested"}
        result["input_identities"] = inputs
        if args.report:
            write_json_new(args.report, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if result["issues"] else 0
    except (ValueError, OSError, UnicodeError) as error:
        print(f"documents: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
