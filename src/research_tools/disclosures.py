"""Trial disclosure helpers: explicit inputs, mechanical checks, no business approval.

Never import historical company scripts. Provider functions do not perform I/O.
The optional attachment CLI delegates HTTP and SEC identity policy to capture.py.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlencode

from .artifacts import read_json_checked, strict_json_loads, write_bytes_new, write_json_new


TRIAL_STATUS = "trial_candidate_not_company_validated"


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be a nonempty string without surrounding whitespace")
    return value


def _integer(value: Any, label: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{label} must be an integer >= {minimum}")
    return value


def _day(value: Any, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"{label} must be YYYY-MM-DD")
    date.fromisoformat(value)
    return value


def cninfo_target(*, name: str, stock_code: str, org_id: str, column: str,
                  plate: str, start_date: str, end_date: str,
                  page_num: int, page_size: int) -> dict:
    """Build one explicit public query target compatible with capture.py.

    Identifiers are caller assertions, not verified issuer mappings. This does
    not send requests, fetch further pages, or infer disclosure absence.
    """
    _text(name, "name")
    if not isinstance(stock_code, str) or not re.fullmatch(r"[0-9]{6}", stock_code):
        raise ValueError("stock_code must be an explicit six-digit CNINFO code")
    for label, value in (("org_id", org_id), ("column", column), ("plate", plate)):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(f"{label} must be an explicit nonempty identifier")
    _day(start_date, "start_date")
    _day(end_date, "end_date")
    if start_date > end_date:
        raise ValueError("start_date must not follow end_date")
    _integer(page_num, "page_num", 1)
    _integer(page_size, "page_size", 1)
    return {
        "name": name, "url": "https://www.cninfo.com.cn/new/hisAnnouncement/query",
        "method": "POST", "kind": "json",
        "trial_status": TRIAL_STATUS, "issuer_identity": "caller_asserted_unreviewed",
        "data": {
            "pageNum": page_num, "pageSize": page_size, "column": column,
            "tabName": "fulltext", "plate": plate, "stock": f"{stock_code},{org_id}",
            "searchkey": "", "secid": "", "category": "", "trade": "",
            "seDate": f"{start_date}~{end_date}", "sortName": "time",
            "sortType": "desc", "isHLtitle": "true",
        },
    }


def sec_archive_url(*, cik: str, accession_number: str, primary_document: str) -> str:
    """Format an Archives URL from explicit official metadata, never from a period."""
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{1,10}", cik) or int(cik) == 0:
        raise ValueError("cik must be a positive 1–10 digit string")
    if not isinstance(accession_number, str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession_number):
        raise ValueError("accession_number must have the official 10-2-6 digit shape")
    if not isinstance(primary_document, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", primary_document):
        raise ValueError("primary_document must be an explicit safe document basename")
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{accession_number.replace('-', '')}/{primary_document}")


def _sec_columns(payload: Any, source: str) -> list[dict]:
    if not isinstance(payload, dict):
        raise ValueError(f"{source}: SEC columns must be an object")
    required = {"accessionNumber", "filingDate", "reportDate", "form", "primaryDocument"}
    if not required.issubset(payload):
        raise ValueError(f"{source}: missing SEC columns: {sorted(required - payload.keys())}")
    if any(not isinstance(value, list) for value in payload.values()):
        raise ValueError(f"{source}: every SEC column must be an array")
    counts = {len(value) for value in payload.values()}
    if len(counts) != 1:
        raise ValueError(f"{source}: unequal SEC column lengths")
    records = []
    for index in range(len(payload["form"])):
        raw = {key: values[index] for key, values in payload.items()}
        if not isinstance(raw["accessionNumber"], str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", raw["accessionNumber"]):
            raise ValueError(f"{source}[{index}]: invalid accessionNumber")
        _text(raw["form"], "form")
        if not isinstance(raw["primaryDocument"], str):
            raise ValueError(f"{source}[{index}]: primaryDocument must be a string")
        _day(raw["filingDate"], "filingDate")
        if raw["reportDate"] != "":
            _day(raw["reportDate"], "reportDate")
        records.append({"source_payload": source, "row_index": index, "raw": raw})
    return records


def parse_sec_submissions(payload: Any, *, history: dict[str, Any] | None = None) -> dict:
    """Parse recent/history column arrays and report every declared unread shard.

    Keep duplicate or conflicting accessions as evidence. Loading all declared
    shards only describes supplied payloads, never company/period coverage.
    """
    if not isinstance(payload, dict):
        raise ValueError("SEC payload must be an object")
    history = {} if history is None else history
    if not isinstance(history, dict):
        raise ValueError("history must map declared shard names to payloads")
    diagnostics = []
    declared = []
    unread = []
    shard_row_counts = []
    if "filings" in payload:
        filings = payload["filings"]
        if not isinstance(filings, dict) or "recent" not in filings:
            raise ValueError("SEC filings must contain recent columns")
        records = _sec_columns(filings["recent"], "recent")
        if not records:
            diagnostics.append({"code": "empty_recent_payload"})
        if "files" not in filings:
            diagnostics.append({"code": "missing_shard_index", "message": "filings.files was not supplied"})
            all_loaded = False
        else:
            declared = filings["files"]
            if not isinstance(declared, list):
                raise ValueError("SEC filings.files must be an array")
            all_loaded = True
        names = []
        for shard in declared:
            if not isinstance(shard, dict) or not isinstance(shard.get("name"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.json", shard["name"]):
                raise ValueError("SEC shard metadata requires a safe explicit .json basename")
            if shard["name"] in names:
                raise ValueError("SEC shard index contains duplicate names")
            names.append(shard["name"])
            expected_count = (_integer(shard["filingCount"], "filingCount")
                              if "filingCount" in shard else None)
            if shard["name"] not in history:
                unread.append(dict(shard))
                all_loaded = False
                diagnostics.append({"code": "unread_history_shard", "name": shard["name"]})
            else:
                shard_records = _sec_columns(history[shard["name"]], shard["name"])
                actual_count = len(shard_records)
                shard_row_counts.append({"name": shard["name"], "declared_count": expected_count,
                                         "actual_count": actual_count,
                                         "count_matches": None if expected_count is None else expected_count == actual_count})
                if not shard_records:
                    diagnostics.append({"code": "empty_history_payload", "name": shard["name"]})
                if expected_count is None:
                    diagnostics.append({"code": "history_filing_count_unavailable", "name": shard["name"]})
                elif expected_count != actual_count:
                    diagnostics.append({"code": "history_filing_count_mismatch", "name": shard["name"],
                                        "expected": expected_count, "actual": actual_count})
                records.extend(shard_records)
        extra = set(history) - set(names)
        if extra:
            raise ValueError(f"Undeclared history shard inputs: {sorted(extra)}")
        input_kind = "submissions"
    else:
        if history:
            raise ValueError("Standalone history columns cannot declare additional shard inputs")
        records = _sec_columns(payload, "standalone_history")
        all_loaded = None
        input_kind = "history_shard"
        diagnostics.append({"code": "standalone_history_scope_unestablished"})
    seen = {}
    for record in records:
        accession = record["raw"]["accessionNumber"]
        if accession in seen:
            code = "duplicate_accession" if seen[accession] == record["raw"] else "conflicting_accession"
            diagnostics.append({"code": code, "accession_number": accession})
        else:
            seen[accession] = record["raw"]
        if not record["raw"]["reportDate"]:
            diagnostics.append({"code": "empty_report_date", "accession_number": accession})
        if not record["raw"]["primaryDocument"].strip():
            diagnostics.append({"code": "empty_primary_document", "accession_number": accession})
    if not records:
        diagnostics.append({"code": "empty_payload_not_disclosure_absence"})
    return {
        "trial_status": TRIAL_STATUS, "input_kind": input_kind,
        "records": records, "declared_shards": declared, "unread_shards": unread,
        "shard_row_counts": shard_row_counts,
        "all_declared_shards_loaded": all_loaded, "diagnostics": diagnostics,
        "business_coverage": "unreviewed",
    }


def hkex_target(*, name: str, stock_id: str, language: str, start_date: str,
                end_date: str, search_type: str, document_type: str,
                row_range: int, category: dict[str, str]) -> dict:
    """Build an explicit title-search GET; caller verifies issuer and parameters."""
    _text(name, "name"); _text(stock_id, "stock_id"); _text(search_type, "search_type")
    _day(start_date, "start_date"); _day(end_date, "end_date")
    _integer(row_range, "row_range", 1)
    if not isinstance(document_type, str):
        raise ValueError("document_type must be explicit, including an empty value")
    if start_date > end_date or language not in ("EN", "ZH"):
        raise ValueError("Invalid dates or language (EN/ZH)")
    if not isinstance(category, dict) or set(category) != {"t1code", "t2Gcode", "t2code"} or any(
            not isinstance(v, str) for v in category.values()):
        raise ValueError("Supply explicit t1code/t2Gcode/t2code strings, including empty values")
    query = {"sortDir": "0", "sortByOptions": "DateTime", "category": "0", "market": "SEHK",
             "stockId": stock_id, "documentType": document_type, "rowRange": row_range, "fromDate": start_date.replace("-", ""),
             "toDate": end_date.replace("-", ""), "title": "", "searchType": search_type,
             "lang": language, **category}
    return {"name": name, "method": "GET", "kind": "json", "query": query,
            "url": "https://www1.hkexnews.hk/search/titleSearchServlet.do?" + urlencode(query),
            "issuer_identity": "caller_asserted_unreviewed"}


def parse_hkex_title_search(payload: Any, *, expected_language: str) -> dict:
    """Parse the observed envelope; preserve source rows and diagnose one response."""
    if expected_language not in ("E", "C"):
        raise ValueError("expected_language must be the explicit response code E or C")
    if not isinstance(payload, dict) or "result" not in payload:
        raise ValueError("HKEX payload must be an object containing result")
    rows = strict_json_loads(payload["result"]) if isinstance(payload["result"], str) else payload["result"]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("HKEX result must decode to an array of objects")
    total = _integer(payload.get("recordCnt"), "recordCnt")
    loaded = _integer(payload.get("loadedRecord"), "loadedRecord")
    if type(payload.get("hasNextRow")) is not bool:
        raise ValueError("HKEX hasNextRow must be a boolean")
    diagnostics = []
    if payload.get("lang") != expected_language:
        diagnostics.append({"code": "language_mismatch", "actual": payload.get("lang"), "expected": expected_language})
    if not rows:
        diagnostics.append({"code": "empty_response_not_disclosure_absence"})
    if total < loaded or loaded < len(rows):
        diagnostics.append({"code": "inconsistent_counts"})
    links = set()
    for index, row in enumerate(rows):
        link = row.get("FILE_LINK")
        if not isinstance(link, str) or not link.strip():
            diagnostics.append({"code": "missing_file_link", "row_index": index})
        elif link in links:
            diagnostics.append({"code": "duplicate_file_link", "row_index": index, "file_link": link})
        else:
            links.add(link)
    return {"rows": rows, "record_count": total, "loaded_record": loaded,
            "has_next_row": payload["hasNextRow"], "language": payload.get("lang"),
            "diagnostics": diagnostics}


def diagnose_hkex_pages(payloads: list[Any], *, expected_language: str, page_mode: str) -> dict:
    """Check supplied responses in an explicitly asserted single/disjoint/cumulative mode.

    Counts cannot verify the stockId, requested date range, query identity, or
    source authority. A true supplied_response_coverage_complete is mechanical.
    """
    if page_mode not in ("single", "disjoint", "cumulative"):
        raise ValueError("page_mode must be single, disjoint, or cumulative")
    if not isinstance(payloads, list) or not payloads:
        raise ValueError("Supply at least one HKEX response")
    if page_mode == "single" and len(payloads) != 1:
        raise ValueError("single mode requires exactly one response")
    pages = [parse_hkex_title_search(item, expected_language=expected_language) for item in payloads]
    diagnostics = [{**issue, "page_index": index} for index, page in enumerate(pages)
                   for issue in page["diagnostics"]]
    total = pages[0]["record_count"]
    records = []
    previous_rows = []
    links_seen = set()
    for index, page in enumerate(pages):
        rows = page["rows"]
        if page["record_count"] != total:
            diagnostics.append({"code": "total_changed_between_pages", "page_index": index})
        if index < len(pages) - 1 and not page["has_next_row"]:
            diagnostics.append({"code": "page_after_terminal_response", "page_index": index})
        if page_mode == "cumulative":
            if index and (len(rows) <= len(previous_rows) or rows[:len(previous_rows)] != previous_rows):
                diagnostics.append({"code": "cumulative_rows_not_strictly_extended", "page_index": index})
            records = list(rows)
            previous_rows = rows
        else:
            for row in rows:
                link = row.get("FILE_LINK")
                if isinstance(link, str) and link:
                    if link in links_seen:
                        diagnostics.append({"code": "overlapping_or_repeated_page", "page_index": index, "file_link": link})
                    links_seen.add(link)
            records.extend(rows)
        if page["loaded_record"] != len(records):
            diagnostics.append({"code": "loaded_count_does_not_match_supplied_sequence", "page_index": index})
    if pages[-1]["has_next_row"]:
        diagnostics.append({"code": "more_rows_available"})
    if len(records) != total:
        diagnostics.append({"code": "record_count_not_covered", "expected": total, "supplied": len(records)})
    return {
        "trial_status": TRIAL_STATUS, "page_mode": page_mode, "expected_language": expected_language,
        "pages": pages, "records": records, "diagnostics": diagnostics,
        "supplied_response_coverage_complete": bool(records) and not diagnostics,
        "query_identity_and_scope": "unreviewed",
    }


def stage_attachment(*, url: str, output: str | Path, record_path: str | Path,
                     expected_format: str) -> dict:
    """Stage one explicit URL, without archives, browser fallback, or semantic approval.

    Both paths must be new. The two outputs are not a multi-file transaction:
    if a concurrent writer takes record_path after preflight, the byte artifact
    remains staged and the write error is raised. It is never rolled back.
    """
    from . import capture

    capture.allowed_url(url)
    if expected_format not in ("pdf", "bytes"):
        raise ValueError("expected_format must be pdf or bytes")
    output, record_path = Path(output), Path(record_path)
    if output.resolve() == record_path.resolve():
        raise ValueError("Artifact and record paths must differ")
    for path in (output, record_path):
        if os.path.lexists(path):
            raise FileExistsError(f"Output already exists: {path}")
    result = {"trial_status": TRIAL_STATUS, "requested_url": url,
              "started_at": datetime.now(timezone.utc).isoformat(), "retrieved_at": None,
              "expected_format": expected_format, "review_status": "unreviewed",
              "status": "failed", "artifact": None}
    response = None
    try:
        response = capture.http_capture({"url": url, "method": "GET"})
        content = response.content
        result["retrieved_at"] = datetime.now(timezone.utc).isoformat()
        result.update(http_status=response.status_code, final_url=response.url,
                      content_type=response.headers.get("Content-Type"))
        if response.status_code != 200:
            result["failure"] = "full_response_http_200_required"
        elif not content:
            result["failure"] = "empty_attachment"
        elif expected_format == "pdf" and not content.startswith(b"%PDF-"):
            result["failure"] = "pdf_signature_missing"
        else:
            result["artifact"] = write_bytes_new(output, content)
            result["status"] = "staged_unreviewed"
            result["format_check"] = "pdf_signature_only" if expected_format == "pdf" else "not_checked"
    except capture.SECConfigurationError:
        result["failure"] = "sec_identity_configuration_missing"
    except capture.requests.RequestException as exc:
        result["failure"] = "request_failed"
        result["error_type"] = type(exc).__name__
    except OSError:
        # Output errors must remain actionable; do not hide them as network failure.
        raise
    except Exception as exc:
        result["failure"] = "request_failed"
        result["error_type"] = type(exc).__name__
    finally:
        if response is not None:
            response.close()
    write_json_new(record_path, result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cninfo = commands.add_parser("cninfo-target", help="Write a one-element capture targets array")
    for field in ("name", "stock-code", "org-id", "column", "plate", "start-date", "end-date"):
        cninfo.add_argument("--" + field, required=True)
    cninfo.add_argument("--page-num", type=int, required=True)
    cninfo.add_argument("--page-size", type=int, required=True)
    cninfo.add_argument("--output", required=True)
    sec = commands.add_parser("sec-parse", help="Parse supplied submissions and declared history shards")
    sec.add_argument("--input", required=True)
    sec.add_argument("--expected-sha256")
    sec.add_argument("--history", action="append", default=[], metavar="NAME=PATH")
    sec.add_argument("--output", required=True)
    sec_url = commands.add_parser("sec-url", help="Format a URL from explicit SEC filing identity")
    for field in ("cik", "accession-number", "primary-document", "output"):
        sec_url.add_argument("--" + field, required=True)
    hkex = commands.add_parser("hkex-parse", help="Diagnose an explicit ordered sequence of saved responses")
    hkex.add_argument("--input", action="append", required=True)
    hkex.add_argument("--expected-language", choices=("E", "C"), required=True)
    hkex.add_argument("--page-mode", choices=("single", "disjoint", "cumulative"), required=True)
    hkex.add_argument("--output", required=True)
    attachment = commands.add_parser("fetch-file", help="Fetch one URL using the existing capture HTTP/SEC policy")
    attachment.add_argument("--url", required=True)
    attachment.add_argument("--output", required=True)
    attachment.add_argument("--record", required=True)
    attachment.add_argument("--expected-format", choices=("pdf", "bytes"), required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "cninfo-target":
            values = vars(args).copy()
            del values["command"]
            del values["output"]
            result = [cninfo_target(**values)]
        elif args.command == "sec-url":
            result = {"trial_status": TRIAL_STATUS, "issuer_identity": "caller_asserted_unreviewed",
                      "inputs": {"cik": args.cik, "accession_number": args.accession_number,
                                 "primary_document": args.primary_document},
                      "url": sec_archive_url(cik=args.cik, accession_number=args.accession_number,
                                             primary_document=args.primary_document)}
        elif args.command == "sec-parse":
            data, identity = read_json_checked(args.input, args.expected_sha256)
            history, identities = {}, {}
            for specification in args.history:
                name, separator, path = specification.partition("=")
                if not separator or not name or not path or name in history:
                    raise ValueError("--history requires unique NAME=PATH pairs")
                history[name], identities[name] = read_json_checked(path)
            result = parse_sec_submissions(data, history=history)
            result["inputs"] = {"main": identity, "history": identities}
        elif args.command == "hkex-parse":
            snapshots = [read_json_checked(path) for path in args.input]
            result = diagnose_hkex_pages([item[0] for item in snapshots],
                                         expected_language=args.expected_language, page_mode=args.page_mode)
            result["inputs"] = [item[1] for item in snapshots]
        else:
            result = stage_attachment(url=args.url, output=args.output, record_path=args.record,
                                      expected_format=args.expected_format)
            print(json.dumps({"status": result["status"], "record": str(Path(args.record).absolute())}))
            return 0 if result["status"] == "staged_unreviewed" else 2
        identity = write_json_new(args.output, result)
        print(json.dumps(identity, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        parser.exit(2, f"{type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
