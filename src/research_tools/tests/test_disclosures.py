"""Synthetic, offline checks for trial disclosure mechanics; no live issuer tasks."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import importlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.research_tools import disclosures as d
from src.research_tools import capture


def sec_columns(accession="0000000001-24-000001", form="10-Q", report_date="2024-03-31"):
    return {"accessionNumber": [accession], "filingDate": ["2024-05-01"],
            "reportDate": [report_date], "form": [form], "primaryDocument": ["example.htm"]}


def hkex_page(links, total=None, loaded=None, more=False, language="E", encoded=False):
    rows = [{"FILE_LINK": link, "TITLE": f"Example {index}", "DATE_TIME": "01/05/2024 12:00"}
            for index, link in enumerate(links)]
    return {"result": json.dumps(rows) if encoded else rows,
            "recordCnt": len(rows) if total is None else total,
            "loadedRecord": len(rows) if loaded is None else loaded,
            "hasNextRow": more, "lang": language}


class CNINFOTests(unittest.TestCase):
    def args(self):
        return dict(name="synthetic-query-page-2", stock_code="123456", org_id="explicit-org",
                    column="sse", plate="sh", start_date="2024-01-01", end_date="2024-05-01",
                    page_num=2, page_size=30)

    def test_explicit_query_is_capture_compatible(self):
        target = d.cninfo_target(**self.args())
        self.assertEqual(target["method"], "POST")
        self.assertEqual(target["kind"], "json")
        self.assertEqual(target["data"]["stock"], "123456,explicit-org")
        self.assertEqual(target["data"]["seDate"], "2024-01-01~2024-05-01")
        self.assertEqual(target["data"]["pageNum"], 2)
        self.assertNotIn("reviewed", target)

    def test_invalid_or_missing_explicit_inputs_fail(self):
        cases = [("stock_code", "123"), ("org_id", ""), ("column", ""), ("plate", " "),
                 ("start_date", "2024-02-30"), ("start_date", "2025-01-01"),
                 ("end_date", "2024-5-1"), ("page_num", 0), ("page_num", True),
                 ("page_size", -1), ("name", "")]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                args = self.args()
                args[key] = value
                with self.assertRaises(ValueError):
                    d.cninfo_target(**args)


class SECTests(unittest.TestCase):
    def test_explicit_archive_url_canonicalizes_only_cik_padding(self):
        url = d.sec_archive_url(cik="0000000012", accession_number="0000000001-24-000001",
                                primary_document="example-2024.htm")
        self.assertEqual(url, "https://www.sec.gov/Archives/edgar/data/12/000000000124000001/example-2024.htm")

    def test_archive_url_rejects_unsafe_identity_and_paths(self):
        valid = dict(cik="12", accession_number="0000000001-24-000001", primary_document="example.htm")
        cases = [("cik", "0"), ("cik", "1/2"), ("cik", 12), ("accession_number", "2024Q1"),
                 ("primary_document", "../a.htm"), ("primary_document", "%2e%2e%2fa.htm"),
                 ("primary_document", "https://example.org/a"), ("primary_document", "a.htm?q=1"),
                 ("primary_document", "a\\b.htm"), ("primary_document", "."), ("primary_document", "")]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    d.sec_archive_url(**{**valid, field: value})

    def test_missing_history_is_explicit_not_complete(self):
        shard = {"name": "CIK0000000012-submissions-001.json", "filingFrom": "2020-01-01"}
        result = d.parse_sec_submissions({"filings": {"recent": sec_columns(), "files": [shard]}})
        self.assertEqual(result["unread_shards"], [shard])
        self.assertFalse(result["all_declared_shards_loaded"])
        self.assertEqual(result["business_coverage"], "unreviewed")

    def test_recent_history_preserve_revision_and_provenance(self):
        name = "CIK0000000012-submissions-001.json"
        result = d.parse_sec_submissions({"filings": {"recent": sec_columns(), "files": [{"name": name}]}},
                                         history={name: sec_columns("0000000001-24-000002", "10-Q/A")})
        self.assertTrue(result["all_declared_shards_loaded"])
        self.assertEqual([x["raw"]["form"] for x in result["records"]], ["10-Q", "10-Q/A"])
        self.assertEqual(result["records"][1]["source_payload"], name)
        self.assertEqual(result["unread_shards"], [])

    def test_duplicate_and_conflicting_accessions_are_kept(self):
        for history_form, expected in [("10-Q", "duplicate_accession"), ("10-Q/A", "conflicting_accession")]:
            with self.subTest(expected=expected):
                result = d.parse_sec_submissions({"filings": {"recent": sec_columns(), "files": [{"name": "history.json"}]}},
                                                 history={"history.json": sec_columns(form=history_form)})
                self.assertEqual(len(result["records"]), 2)
                self.assertIn(expected, [x["code"] for x in result["diagnostics"]])

    def test_empty_report_date_does_not_infer_a_period(self):
        result = d.parse_sec_submissions(sec_columns(report_date=""))
        self.assertEqual(result["records"][0]["raw"]["reportDate"], "")
        self.assertIsNone(result["all_declared_shards_loaded"])
        self.assertIn("empty_report_date", [x["code"] for x in result["diagnostics"]])

    def test_empty_primary_document_is_preserved_as_a_gap(self):
        columns = sec_columns()
        columns["primaryDocument"] = [""]
        result = d.parse_sec_submissions(columns)
        self.assertEqual(result["records"][0]["raw"]["primaryDocument"], "")
        self.assertIn("empty_primary_document", [x["code"] for x in result["diagnostics"]])

    def test_empty_payload_and_missing_shard_index_remain_unknown(self):
        columns = {key: [] for key in sec_columns()}
        result = d.parse_sec_submissions({"filings": {"recent": columns}})
        self.assertFalse(result["all_declared_shards_loaded"])
        self.assertEqual({x["code"] for x in result["diagnostics"]},
                         {"missing_shard_index", "empty_payload_not_disclosure_absence", "empty_recent_payload"})

    def test_each_history_shard_count_is_checked_before_merge(self):
        empty = {key: [] for key in sec_columns()}
        full = sec_columns("0000000001-24-000002")
        for history, expected, code in [(empty, 2, "empty_history_payload"),
                                        (full, 2, "history_filing_count_mismatch"),
                                        (full, 0, "history_filing_count_mismatch")]:
            with self.subTest(expected=expected, code=code):
                result = d.parse_sec_submissions({"filings": {"recent": sec_columns(),
                    "files": [{"name": "history.json", "filingCount": expected}]}},
                    history={"history.json": history})
                # Supplied/loaded describes bytes parsed, never content coverage.
                self.assertTrue(result["all_declared_shards_loaded"])
                codes = [item["code"] for item in result["diagnostics"]]
                self.assertIn(code, codes)
                self.assertIn("history_filing_count_mismatch", codes)
                counts = result["shard_row_counts"][0]
                self.assertFalse(counts["count_matches"])
                self.assertEqual(counts["actual_count"], len(history["form"]))
                self.assertEqual(len(result["records"]), 1 + len(history["form"]))

    def test_empty_recent_not_hidden_by_nonempty_history_and_unknown_count_not_guessed(self):
        empty = {key: [] for key in sec_columns()}
        result = d.parse_sec_submissions({"filings": {"recent": empty,
            "files": [{"name": "history.json"}]}}, history={"history.json": sec_columns()})
        codes = [item["code"] for item in result["diagnostics"]]
        self.assertIn("empty_recent_payload", codes)
        self.assertIn("history_filing_count_unavailable", codes)
        self.assertIsNone(result["shard_row_counts"][0]["count_matches"])

    def test_valid_declared_history_count_and_invalid_count_types(self):
        main = {"filings": {"recent": sec_columns(), "files": [{"name": "history.json", "filingCount": 1}]}}
        result = d.parse_sec_submissions(main, history={"history.json": sec_columns("0000000001-24-000002")})
        self.assertEqual(result["diagnostics"], [])
        self.assertTrue(result["shard_row_counts"][0]["count_matches"])
        for count in (True, -1, "1", 1.5, None):
            with self.subTest(count=count):
                bad = copy.deepcopy(main)
                bad["filings"]["files"][0]["filingCount"] = count
                with self.assertRaises(ValueError):
                    d.parse_sec_submissions(bad, history={"history.json": sec_columns()})

    def test_malformed_columns_fail_without_truncating(self):
        cases = []
        unequal = sec_columns()
        unequal["extra"] = []
        cases.append(unequal)
        missing = sec_columns()
        del missing["primaryDocument"]
        cases.append(missing)
        scalar = sec_columns()
        scalar["form"] = "10-Q"
        cases.extend([scalar, {"filings": []}])
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    d.parse_sec_submissions(payload)

    def test_undeclared_or_duplicate_shards_fail(self):
        main = {"filings": {"recent": sec_columns(), "files": []}}
        with self.assertRaises(ValueError):
            d.parse_sec_submissions(main, history={"unlisted.json": sec_columns()})
        main["filings"]["files"] = [{"name": "a.json"}, {"name": "a.json"}]
        with self.assertRaises(ValueError):
            d.parse_sec_submissions(main)


class HKEXTests(unittest.TestCase):
    def diagnose(self, pages, mode="single", language="E"):
        return d.diagnose_hkex_pages(pages, expected_language=language, page_mode=mode)

    def test_string_or_array_result_and_raw_rows_are_preserved(self):
        for encoded in [False, True]:
            payload = hkex_page(["/a.pdf"], encoded=encoded)
            result = self.diagnose([payload])
            self.assertTrue(result["supplied_response_coverage_complete"])
            self.assertEqual(result["records"][0]["TITLE"], "Example 0")
            self.assertEqual(result["query_identity_and_scope"], "unreviewed")

    def test_empty_truncated_and_wrong_language_never_complete(self):
        for payload in [hkex_page([]), hkex_page(["/a.pdf"], total=452, loaded=1, more=True),
                        hkex_page(["/a.pdf"], language="C"), hkex_page(["/a.pdf"], total=2),
                        hkex_page(["/a.pdf"], loaded=3)]:
            with self.subTest(payload=payload):
                result = self.diagnose([payload])
                self.assertFalse(result["supplied_response_coverage_complete"])
                self.assertTrue(result["diagnostics"])

    def test_disjoint_pages_require_sequence_and_unique_links(self):
        first = hkex_page(["/a.pdf"], total=2, loaded=1, more=True)
        last = hkex_page(["/b.pdf"], total=2, loaded=2)
        self.assertTrue(self.diagnose([first, last], "disjoint")["supplied_response_coverage_complete"])
        repeated = copy.deepcopy(last)
        repeated["result"] = first["result"]
        result = self.diagnose([first, repeated], "disjoint")
        self.assertFalse(result["supplied_response_coverage_complete"])
        self.assertIn("overlapping_or_repeated_page", [x["code"] for x in result["diagnostics"]])

    def test_cumulative_requires_strict_prefix_extension(self):
        first = hkex_page(["/a.pdf"], total=2, loaded=1, more=True)
        last = hkex_page(["/a.pdf", "/b.pdf"], total=2, loaded=2)
        self.assertTrue(self.diagnose([first, last], "cumulative")["supplied_response_coverage_complete"])
        for bad in [first, hkex_page(["/b.pdf", "/a.pdf"], total=2, loaded=2)]:
            result = self.diagnose([first, bad], "cumulative")
            self.assertFalse(result["supplied_response_coverage_complete"])

    def test_missing_link_duplicate_rows_changed_total_and_extra_page_fail_coverage(self):
        missing = hkex_page(["/a.pdf"])
        missing["result"][0].pop("FILE_LINK")
        inputs = [([missing], "single"), ([hkex_page(["/a.pdf", "/a.pdf"])], "single"),
                  ([hkex_page(["/a.pdf"], total=2, more=True), hkex_page(["/b.pdf"], total=3, loaded=2)], "disjoint"),
                  ([hkex_page(["/a.pdf"], total=2), hkex_page(["/b.pdf"], total=2, loaded=2)], "disjoint")]
        for pages, mode in inputs:
            with self.subTest(mode=mode, pages=pages):
                self.assertFalse(self.diagnose(pages, mode)["supplied_response_coverage_complete"])

    def test_malformed_envelopes_fail_closed(self):
        for key, value in [("result", "[{}"), ("result", "{}"), ("result", '[{"FILE_LINK":"a","FILE_LINK":"b"}]'),
                           ("recordCnt", True), ("loadedRecord", "1"), ("hasNextRow", "false")]:
            payload = hkex_page(["/a.pdf"])
            payload[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.diagnose([payload])
        with self.assertRaises(ValueError):
            self.diagnose([], "disjoint")
        with self.assertRaises(ValueError):
            self.diagnose([hkex_page([])], language="TC")


class AttachmentTests(unittest.TestCase):
    def response(self, content=b"%PDF-1.7\nsynthetic signature only", status=200):
        return Mock(status_code=status, content=content, url="https://example.org/attachment",
                    headers={"Content-Type": "application/pdf"})

    def run_stage(self, base, response=None, side_effect=None):
        with patch.object(capture, "http_capture", return_value=response, side_effect=side_effect) as request:
            result = d.stage_attachment(url="https://example.org/attachment", output=base / "file.pdf",
                                        record_path=base / "attempt.json", expected_format="pdf")
            request.assert_called_once_with({"url": "https://example.org/attachment", "method": "GET"})
        return result

    def test_ownership_of_attempt_and_retrieval_times(self):
        from datetime import datetime, timezone
        start = datetime(2026, 1, 1, 9, 59, 58, tzinfo=timezone.utc)
        end = start.replace(hour=10, minute=0, second=5)
        with tempfile.TemporaryDirectory() as tmp, patch.object(d, "datetime") as dt:
            dt.now.return_value = start
            def fetch(target):
                dt.now.return_value = end
                return self.response()
            result = self.run_stage(Path(tmp), side_effect=fetch)
            self.assertEqual(result["retrieved_at"], end.isoformat())
            self.assertEqual(result["started_at"], start.isoformat())

    def test_staging_is_only_signature_check_and_never_approved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            response = self.response()
            result = self.run_stage(base, response)
            self.assertEqual((base / "file.pdf").read_bytes(), response.content)
            self.assertEqual(result["status"], "staged_unreviewed")
            self.assertEqual(result["format_check"], "pdf_signature_only")
            self.assertEqual(result["review_status"], "unreviewed")
            self.assertEqual(result, json.loads((base / "attempt.json").read_text()))
            response.close.assert_called_once()

    def test_html_empty_and_partial_response_not_staged_as_pdf(self):
        for response in [self.response(b"<html>Access denied</html>"), self.response(b""), self.response(status=206),
                         self.response(status=403), self.response(status=500)]:
            with self.subTest(status=response.status_code, content=response.content), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                result = self.run_stage(base, response)
                self.assertEqual(result["status"], "failed")
                self.assertFalse((base / "file.pdf").exists())
                self.assertTrue((base / "attempt.json").exists())

    def test_missing_sec_identity_and_request_failure_keep_failure_record(self):
        for error in [capture.SECConfigurationError("SEC_USER_AGENT missing"), capture.requests.ConnectionError("offline")]:
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                result = self.run_stage(base, side_effect=error)
                self.assertEqual(result["status"], "failed")
                self.assertFalse((base / "file.pdf").exists())
                self.assertNotIn("SEC_USER_AGENT", (base / "attempt.json").read_text())

    def test_existing_sec_guard_blocks_before_any_http_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(capture, "sec_agent", return_value=""), patch.object(capture.requests.Session, "request") as request:
                result = d.stage_attachment(url="https://www.sec.gov/Archives/example.htm", output=base / "file.htm",
                                            record_path=base / "attempt.json", expected_format="bytes")
                request.assert_not_called()
            self.assertEqual(result["failure"], "sec_identity_configuration_missing")
            self.assertFalse((base / "file.htm").exists())

    def test_existing_output_or_record_blocks_before_request(self):
        for existing in ["file.pdf", "attempt.json"]:
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                (base / existing).write_text("preserve")
                with patch.object(capture, "http_capture") as request, self.assertRaises(FileExistsError):
                    d.stage_attachment(url="https://example.org/attachment", output=base / "file.pdf",
                                       record_path=base / "attempt.json", expected_format="pdf")
                request.assert_not_called()
                self.assertEqual((base / existing).read_text(), "preserve")

    def test_same_paths_and_credentials_fail_before_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(capture, "http_capture") as request:
            path = Path(tmp) / "same"
            for url in ["https://example.org/a", "https://user:password@example.org/a"]:
                with self.assertRaises(ValueError):
                    d.stage_attachment(url=url, output=path, record_path=path, expected_format="pdf")
            request.assert_not_called()


class CLITests(unittest.TestCase):
    def invoke(self, arguments):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return d.main(arguments)

    def test_cli_outputs_capture_array_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "targets.json"
            args = ["cninfo-target", "--name", "synthetic", "--stock-code", "123456", "--org-id", "explicit-org",
                    "--column", "sse", "--plate", "sh", "--start-date", "2024-01-01", "--end-date", "2024-05-01",
                    "--page-num", "1", "--page-size", "30", "--output", str(output)]
            self.assertEqual(self.invoke(args), 0)
            original = output.read_bytes()
            self.assertIsInstance(json.loads(original), list)
            with self.assertRaises(SystemExit) as error:
                self.invoke(args)
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(output.read_bytes(), original)

    def test_sec_and_hkex_cli_attach_exact_input_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source.json"
            source.write_text(json.dumps({"filings": {"recent": sec_columns(), "files": []}}))
            output = base / "parsed.json"
            self.assertEqual(self.invoke(["sec-parse", "--input", str(source), "--output", str(output)]), 0)
            result = json.loads(output.read_text())
            self.assertEqual(result["inputs"]["main"]["bytes"], len(source.read_bytes()))
            self.assertEqual(len(result["inputs"]["main"]["sha256"]), 64)
            source.write_text(json.dumps(hkex_page(["/a.pdf"])))
            hkout = base / "hkex.json"
            self.assertEqual(self.invoke(["hkex-parse", "--input", str(source), "--expected-language", "E",
                                          "--page-mode", "single", "--output", str(hkout)]), 0)
            self.assertEqual(json.loads(hkout.read_text())["inputs"][0]["path"], str(source.resolve()))

    def test_cli_invalid_json_hash_and_duplicate_history_do_not_write_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source.json"
            output = base / "parsed.json"
            source.write_text('{"filings":1,"filings":2}')
            with self.assertRaises(SystemExit):
                self.invoke(["sec-parse", "--input", str(source), "--output", str(output)])
            self.assertFalse(output.exists())
            source.write_text(json.dumps(sec_columns()))
            with self.assertRaises(SystemExit):
                self.invoke(["sec-parse", "--input", str(source), "--expected-sha256", "0" * 64, "--output", str(output)])
            self.assertFalse(output.exists())
            with self.assertRaises(SystemExit):
                self.invoke(["sec-parse", "--input", str(source), "--history", f"history.json={source}",
                             "--history", f"history.json={source}", "--output", str(output)])
            self.assertFalse(output.exists())

    def test_sec_url_cli_retains_explicit_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "url.json"
            self.assertEqual(self.invoke(["sec-url", "--cik", "0000000012", "--accession-number", "0000000001-24-000001",
                                          "--primary-document", "example.htm", "--output", str(output)]), 0)
            result = json.loads(output.read_text())
            self.assertEqual(result["inputs"]["cik"], "0000000012")
            self.assertEqual(result["issuer_identity"], "caller_asserted_unreviewed")

    def test_fetch_cli_returns_nonzero_for_failed_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with patch.object(capture, "http_capture", return_value=Mock(status_code=403, url="https://example.org/a", headers={})):
                status = self.invoke(["fetch-file", "--url", "https://example.org/a", "--output", str(base / "file.pdf"),
                                      "--record", str(base / "attempt.json"), "--expected-format", "pdf"])
            self.assertEqual(status, 2)
            self.assertFalse((base / "file.pdf").exists())
            self.assertEqual(json.loads((base / "attempt.json").read_text())["status"], "failed")

    def test_import_is_inert(self):
        with patch.object(capture, "http_capture", side_effect=AssertionError("network")), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("read")), \
             patch.object(Path, "mkdir", side_effect=AssertionError("mkdir")), \
             patch.object(Path, "write_bytes", side_effect=AssertionError("write")):
            importlib.reload(d)


if __name__ == "__main__":
    unittest.main()
