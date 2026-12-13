"""Diagnose saved CNINFO responses; no requests, issuer approval or auto-pagination."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re

from .artifacts import within_directory, read_json_checked, write_json_new


PROJECT = Path(__file__).resolve().parents[2]


def _integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def diagnose_pages(query, page_size, pages):
    """Keep every response row, including conflicts, and check supplied page coverage.

    ``pages`` contains explicit page_num and payload pairs. Query/page metadata
    is a caller assertion, not independent evidence of the HTTP request. Observed
    totalpages has inconsistent semantics, so only preserve it, never use it as
    a page count or disclosure-coverage proof.
    """
    if not isinstance(query, dict):
        raise ValueError("query must be the actual CNINFO request data")
    stock = query.get("stock")
    if not isinstance(stock, str) or not re.fullmatch(r"[0-9]{6},[A-Za-z0-9_-]+", stock):
        raise ValueError("query.stock must contain explicit stock-code,org-id")
    for field in ("column", "plate"):
        if not isinstance(query.get(field), str) or not query[field].strip():
            raise ValueError(f"query.{field} is required")
    if not isinstance(query.get("seDate"), str):
        raise ValueError("query.seDate must be YYYY-MM-DD~YYYY-MM-DD")
    dates = query["seDate"].split("~")
    if len(dates) != 2 or any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) for s in dates):
        raise ValueError("query.seDate must be YYYY-MM-DD~YYYY-MM-DD")
    start, end = map(date.fromisoformat, dates)
    if start > end:
        raise ValueError("query date range is inverted")
    if "pageNum" in query or "pageSize" in query:
        raise ValueError("Use explicit page_num/page_size outside the shared query")
    _integer(page_size, "page_size", 1)
    if not isinstance(pages, list) or not pages:
        raise ValueError("Supply at least one saved response")
    code, org = stock.split(",")
    records, diagnostics, summaries = [], [], []
    seen, numbers, declared_totals = {}, [], []

    def issue(code, **detail):
        diagnostics.append({"code": code, **detail})

    for page in pages:
        if not isinstance(page, dict):
            raise ValueError("Each page must be an object")
        if "page_size" in page:
            raise ValueError("page_size is shared by all pages; per-page page_size is not supported")
        number = _integer(page.get("page_num"), "page_num", 1)
        payload = page.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("Response must be an object")
        numbers.append(number)
        if "announcements" not in payload:
            raise ValueError("Response lacks announcements; not a recognized CNINFO response")
        rows = payload["announcements"]
        if rows is not None and (not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows)):
            raise ValueError("announcements must be null or a list of objects")
        rows = [] if rows is None else rows
        total = payload.get("totalAnnouncement")
        if total is not None:
            _integer(total, "totalAnnouncement")
            declared_totals.append(total)
        else:
            issue("total_unavailable", page_num=number)
        more = payload.get("hasMore")
        if type(more) is not bool:
            raise ValueError("hasMore must be a boolean")
        if not rows:
            issue("empty_response_not_disclosure_absence", page_num=number)
        if len(rows) > page_size:
            issue("rows_exceed_page_size", page_num=number, actual=len(rows))
        if more and len(rows) < page_size:
            issue("nonterminal_short_page", page_num=number, actual=len(rows))
        if total == 0 and (rows or more):
            issue("zero_total_conflict", page_num=number)
        summaries.append({"page_num": number, "row_count": len(rows), "has_more": more,
                          "total_announcement": total,
                          "raw_totalRecordNum": payload.get("totalRecordNum"),
                          "raw_totalpages": payload.get("totalpages"),
                          "announcements_was_null": payload["announcements"] is None})
        for index, row in enumerate(rows):
            records.append({"page_num": number, "row_index": index, "raw": row})
            if row.get("secCode") != code:
                issue("stock_code_mismatch_or_missing", page_num=number, row_index=index,
                      expected=code, actual=row.get("secCode"))
            if row.get("orgId") != org:
                issue("org_id_mismatch_or_missing", page_num=number, row_index=index,
                      expected=org, actual=row.get("orgId"))
            identifier = row.get("announcementId")
            if not isinstance(identifier, str) or not identifier.strip():
                issue("announcement_id_missing_or_invalid", page_num=number, row_index=index)
            elif identifier in seen:
                issue("duplicate_announcement" if seen[identifier] == row else "conflicting_announcement",
                      page_num=number, announcement_id=identifier)
            else:
                seen[identifier] = row
            if not isinstance(row.get("adjunctUrl"), str) or not row["adjunctUrl"].strip():
                issue("attachment_url_missing", page_num=number, row_index=index)
    if len(set(numbers)) != len(numbers):
        issue("duplicate_page_number")
    # Compare the finite supplied sequence; do not allocate a range up to an
    # untrusted page number or silently sort/mend a mistaken caller sequence.
    if numbers != list(range(1, len(numbers) + 1)):
        issue("pages_not_contiguous_from_one", supplied=numbers)
    if any(not p["has_more"] for p in summaries[:-1]):
        issue("response_after_terminal_page")
    if summaries[-1]["has_more"]:
        issue("terminal_page_not_supplied")
    if len(set(declared_totals)) > 1:
        issue("total_changed_between_pages", totals=declared_totals)
    if declared_totals and len(records) != declared_totals[0]:
        issue("total_row_count_mismatch", declared=declared_totals[0], supplied=len(records))
    empty_only = {"empty_response_not_disclosure_absence"}
    mechanical_complete = not any(d["code"] not in empty_only for d in diagnostics)
    return {"tool_status": "trial_candidate", "query": query, "page_size": page_size,
            "query_identity_and_scope": "caller_asserted_unreviewed", "business_coverage": "unreviewed",
            "supplied_response_coverage_complete": mechanical_complete,
            "pages": summaries, "records": records, "diagnostics": diagnostics,
            "summary": {"pages": len(pages), "rows": len(records), "unique_ids": len(seen),
                        "diagnostics": len(diagnostics)},
            "limitations": ["Counts do not establish issuer authority, query/date scope or disclosure absence.",
                            "Rows and publication times are preserved; no periods, URLs or dates are inferred.",
                            "totalpages is retained without assuming its meaning."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        output = Path(args.output).resolve()
        if any(within_directory(output, PROJECT / p) for p in ("data", "1财报", "v1_bak", "orch/companies", "records/companies", "records/scheduler", "records/disclosure", "records/patrol", "records/news", "records/website")):
            raise ValueError("Write diagnostics to a new task workpaper, not data, originals, backup or registry")
        manifest, identity = read_json_checked(args.manifest)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("pages"), list):
            raise ValueError("Manifest requires query, page_size and pages")
        inputs, pages = [], []
        base = Path(args.manifest).resolve().parent
        for page in manifest["pages"]:
            if not isinstance(page, dict) or not isinstance(page.get("path"), str) or not page["path"]:
                raise ValueError("Each page requires a nonempty response path")
            if "page_size" in page:
                raise ValueError("Put the shared page_size at the manifest top level, not inside pages")
            response, source = read_json_checked(base / page["path"], page.get("sha256"))
            inputs.append(source)
            pages.append({"page_num": page.get("page_num"), "payload": response})
        result = diagnose_pages(manifest.get("query"), manifest.get("page_size"), pages)
        result["inputs"] = {"manifest": identity, "responses": inputs}
        saved = write_json_new(args.output, result)
        print(json.dumps({**result["summary"], "report": saved,
                          "supplied_response_coverage_complete": result["supplied_response_coverage_complete"]}, ensure_ascii=False))
        return 1 if result["diagnostics"] else 0
    except (ValueError, OSError, TypeError) as exc:
        parser.exit(2, f"{type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
