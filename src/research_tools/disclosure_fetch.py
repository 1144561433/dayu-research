"""Bounded explicit CNINFO page collection linked to existing diagnostics."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys

from .artifacts import read_json_checked, strict_json_loads, write_bytes_new, write_json_new
from .capture import HTTPCaptureBatch
from .cninfo import diagnose_pages
from .media_common import check_output_path


def collect_cninfo(query, page_size, output, *, max_pages, fetch=None):
    """Save each received response before interpreting it; never flatten away rows.

    A new directory is required. Existing response sets can be diagnosed offline
    with cninfo; a fresh query is a distinct attempt, not a silent page merge.
    """
    if type(max_pages) is not int or not 1 <= max_pages <= 10000:
        raise ValueError("max_pages must be an explicit integer in 1..10000")
    # Reuse the query owner for validation; synthetic empty envelope is not a result.
    diagnose_pages(query, page_size, [{"page_num": 1, "payload": {
        "announcements": [], "totalAnnouncement": 0, "hasMore": False}}])
    output = check_output_path(output)
    output.mkdir(parents=True)
    request = {"schema": "cninfo_collection_request.v1", "query": query,
               "page_size": page_size, "max_pages": max_pages}
    write_json_new(output / "request.json", request)
    pages, attempts, failure = [], [], None
    stack = ExitStack()
    try:
        if fetch is None:
            fetch = stack.enter_context(HTTPCaptureBatch()).capture
        for number in range(1, max_pages + 1):
            target = {"name": f"page-{number}", "url": "https://www.cninfo.com.cn/new/hisAnnouncement/query",
                      "method": "POST", "kind": "json", "data": {**query, "pageNum": number, "pageSize": page_size}}
            response = fetch(target)
            try:
                saved = write_bytes_new(output / f"page-{number:05d}.body", response.content)
                attempt = {"request": target, "response": saved, "status": response.status_code,
                           "final_url": response.url, "content_type": response.headers.get("Content-Type"),
                           "content_encoding": response.headers.get("Content-Encoding"),
                           "declared_content_length": response.headers.get("Content-Length")}
                attempts.append(attempt)
                write_json_new(output / f"page-{number:05d}.receipt.json", attempt)
                if response.status_code != 200:
                    raise ValueError(f"CNINFO returned HTTP {response.status_code}")
                payload = strict_json_loads(response.content)
                candidate = {"page_num": number, "payload": payload}
                # Diagnose before accepting termination fields; no default False/zero.
                # Validate one actual page here; perform cross-page diagnosis
                # once at the end instead of rescanning all prior rows per page.
                result = diagnose_pages(query, page_size, [candidate])
                pages.append(candidate)
                if not payload["hasMore"]:
                    break
                # A malformed/nonterminal short page requires scope-specific follow-up.
                serious = [x for x in result["diagnostics"] if x["code"] not in (
                    "terminal_page_not_supplied", "total_row_count_mismatch", "pages_not_contiguous_from_one")]
                if serious:
                    break
            finally:
                response.close()
    except (OSError, ValueError, TypeError, RuntimeError) as error:
        failure = {"type": type(error).__name__, "message": str(error)}
    finally:
        stack.close()
    result = diagnose_pages(query, page_size, pages) if pages else None
    report = {"schema": "cninfo_collection.v1", "request": request, "attempts": attempts,
              "diagnosis": result, "failure": failure, "business_coverage": "unreviewed",
              "status": "failed" if failure else ("collected_unreviewed" if result and result[
                  "supplied_response_coverage_complete"] else "incomplete")}
    write_json_new(output / "report.json", report)
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--request", required=True)
    p.add_argument("--output", required=True)
    a = p.parse_args(argv)
    try:
        r, _ = read_json_checked(a.request)
        if not isinstance(r, dict) or set(r) != {"query", "page_size", "max_pages"}:
            raise ValueError("request must contain query, page_size and max_pages")
        result = collect_cninfo(r["query"], r["page_size"], a.output, max_pages=r["max_pages"])
        print(json.dumps({"status": result["status"], "report": str(Path(a.output) / "report.json")}))
        return 0 if result["status"] == "collected_unreviewed" else (2 if result["failure"] else 1)
    except (OSError, ValueError, TypeError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
